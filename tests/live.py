#!/usr/bin/python3
"""Live test: sends real commands to the running daemon and prints what came back.

It speaks aloud and briefly changes volumes/brightness; everything it touches is put back at the end.
Usage: tests/live.py [group ...]   groups: basic audio screen music timers apps custom power ask

Runs against a real running daemon on your own desktop; some checks assume optional pieces (Audio Mixer
channels, a soundboard, Spotifast playlists, a touchscreen, Steam games) and fail without them.
"""
import json
import os
import socket
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from vc import config, tools  # noqa: E402

SOCK = config.SOCKET


class Client:
    pending = None

    def __init__(self):
        self.s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.s.connect(SOCK)
        self.buf = b""
        self.s.sendall(b'{"op":"subscribe"}\n')
        self.wait(lambda e: e.get("event") == "state", 5)
        self.pending = None
        self.results = []

    def send(self, msg):
        self.s.sendall(json.dumps(msg).encode() + b"\n")

    def wait(self, pred, timeout=40):
        import select
        end = time.time() + timeout
        while time.time() < end:
            while b"\n" in self.buf:
                line, self.buf = self.buf.split(b"\n", 1)
                try:
                    ev = json.loads(line)
                except ValueError:
                    continue
                if ev.get("event") == "pending":
                    self.pending = ev.get("pending")
                if pred(ev):
                    return ev
            r, _, _ = select.select([self.s], [], [], max(0.05, min(1.0, end - time.time())))
            if r:
                data = self.s.recv(65536)
                if not data:
                    return None
                self.buf += data
        return None

    def do(self, text, expect=None, timeout=40, want_ok=True, tool=None):
        self.send({"op": "command", "text": text, "via": "typed"})
        ev = self.wait(lambda e: e.get("event") == "history" and e["entry"]["heard"] == text, timeout)
        h = ev["entry"] if ev else None
        good = bool(h) and (want_ok is None or h["ok"] == want_ok) and (tool is None or h["tool"] == tool) and \
            (expect is None or expect.lower() in (h["say"] + " " + h["detail"]).lower())
        self.results.append(good)
        print(f"{'PASS' if good else 'FAIL'}  {text!r}\n      -> " +
              (f"[{h['tool']} via {h['via']}] {h['say']!r}" + (f"  ({h['detail'][:70]!r})" if h["detail"] else "")
               if h else "no reply"), flush=True)
        time.sleep(0.6)
        return h

    def answer(self, yes):
        self.send({"op": "confirm", "yes": yes})
        return self.wait(lambda e: e.get("event") == "history" and e["entry"]["tool"] == "confirm", 15)


def main():
    groups = sys.argv[1:] or ["basic", "audio", "screen", "music", "timers", "apps", "custom", "power", "ask"]
    c = Client()
    snap = tools.audio_snapshot()
    bright = {o: tools.brightness_of(o) for o in [m["output"] for m in config.load()["monitors"].values() if m.get("output")]}
    night = (tools._kwin_night("Active", "false"), tools._kwin_night("Mode"))
    try:
        if "basic" in groups:
            c.do("what can you do", tool="help")
            c.do("what time is it", "it's", tool="time")
            c.do("what's the date", tool="date")
            c.do("what's the weather", "feels like", tool="weather")
            c.do("good morning", tool="briefing")
            c.do("say that again", tool="repeat")
            c.do("note that this is a voice control test note", "noted", tool="note")
            c.do("read my notes", "test note", tool="notes_read")
        if "audio" in groups:
            c.do("what's my chat volume", "chat is at", tool="volume_query")
            c.do("set soundboard to 40 on headphones", "soundboard on headphones is at 40")
            c.do("a little more", "is at 50")
            c.do("too much", "is at 40")
            c.do("turn the soundboard up by 15 percent on my headphones", "is at 55")
            c.do("undo that", "put back")
            c.do("mute the soundboard", "soundboard muted")
            c.do("unmute the soundboard", "soundboard unmuted")
            c.do("turn the game down a lot", tool="volume")
            c.do("turn chat up a little and turn chat down a little", tool="several")
            c.do("can you make the browser a tad quieter in my headset", tool="volume")
            c.do("reset my audio", "defaults", tool="audio_default")
        if "screen" in groups:
            c.do("how bright are my monitors", "left is at", tool="brightness_query")
            c.do("dim the left monitor to 30", "30")
            c.do("make my big screen a bit brighter", tool="brightness")
            c.do("turn the brightness up on the touchscreen", want_ok=False)
            c.do("night mode on", "night mode on")
            c.do("turn off night mode", "night mode off")
            c.do("take a screenshot", "saved", tool="screenshot")
        if "music" in groups:
            before = tools.now_playing()
            c.do("what's playing", tool="now_playing", want_ok=bool(before and before["title"]))
            c.do("what are my daily mixes", "daily mix", tool="playlist_list")
            c.do("what kind of playlist is workout", "workout", tool="playlist_describe")
            c.do("shuffle on", "shuffle is on", tool="spotify_mode")
            c.do("turn off shuffle", "shuffle is off", tool="spotify_mode")
            if before and before["status"] == "Playing":
                c.do("pause the music", tool="media")
                c.do("resume", tool="media")
        if "timers" in groups:
            c.do("remind me in 9 minutes to finish the voice test", "9 minutes", tool="timer")
            c.do("how long is left", "left", tool="timer_list")
            c.do("cancel the voice test reminder", "cancelled", tool="timer_cancel")
            c.do("set an alarm for 11:58 pm", "11:58", tool="alarm")
            c.do("cancel my alarm", "cancelled", tool="timer_cancel")
            c.do("set a timer", "how long", want_ok=False)
            c.do("3 seconds", "3 seconds", tool="timer")
            time.sleep(5)
        if "apps" in groups:
            c.do("open kcalc", "opening", tool="open")
            time.sleep(3)
            c.do("close kcalc", "closed", tool="close_app")
            c.do("open flibbertigibbet", want_ok=False)
        if "custom" in groups:
            c.do("put audio into banana mode", "banana mode", want_ok=False, tool="unknown_mode")
            c.do("banana mode should mute the soundboard and set soundboard to 45 on headphones", tool="command_create")
            c.answer(True)
            time.sleep(1.5)
            c.do("can you go into banana mode", "banana mode", tool="custom")
            c.do("what's my soundboard volume on headphones", "45")
            c.send({"op": "custom_delete", "name": "banana mode"})
            c.do("reset my audio", "defaults")
        if "power" in groups:
            c.do("shut down my computer", tool="power")
            time.sleep(1)
            ok_ = bool(c.pending and "shut down" in c.pending["say"])
            c.results.append(ok_)
            print(f"{'PASS' if ok_ else 'FAIL'}  power asks first: {c.pending and c.pending['say']!r}")
            c.answer(False)
        if "ask" in groups:
            c.do("how many feet are in a mile", "5,280", timeout=120, tool="ask")
            c.do("look up the current version of the linux kernel", timeout=150, tool="ask")
            c.do("is everything up in my homelab", timeout=180, tool="ask")
            c.do("what was i working on in claude today", timeout=150, tool="claude_recap")
            c.do("how's the agent doing", tool="agent_status")
    finally:
        if snap:
            tools.audio_apply(snap)
        for o, v in bright.items():
            if v is not None:
                tools.run(["kscreen-doctor", f"output.{o}.brightness.{v}"])
        tools._set_night(*night)
        c.send({"op": "hush"})
    print(f"\n{sum(c.results)}/{len(c.results)} passed")


if __name__ == "__main__":
    main()
