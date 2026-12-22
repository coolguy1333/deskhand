#!/usr/bin/python3
"""Live checks for the odds and ends: corrections, timers across a restart, clipboard, game list,
soundboard lookup, the socket's handling of junk, and typing still working with the daemon stopped.

Runs against a real running daemon on your own desktop; some checks assume optional pieces (Audio Mixer
channels, a soundboard, Spotifast playlists, a touchscreen, Steam games) and fail without them.
"""
import json
import os
import socket
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
from live import Client  # noqa: E402
from vc import config, tools  # noqa: E402

res = []


def check(name, good, info=""):
    res.append(bool(good))
    print(f"{'PASS' if good else 'FAIL'}  {name}  {info}", flush=True)


def raw(msg, timeout=3):
    s = socket.socket(socket.AF_UNIX)
    s.settimeout(timeout)
    s.connect(config.SOCKET)
    s.sendall(msg if isinstance(msg, bytes) else json.dumps(msg).encode() + b"\n")
    try:
        out = s.recv(65536)
    except OSError:
        out = b""
    s.close()
    return out


def shim(text, out):
    env = dict(os.environ, VC_SHIM_DRYRUN=out)
    open(out, "w").close()
    subprocess.run([os.path.join(config.ROOT, "shim", "ydotool"), "type", "--key-delay", "3", "--escape=0", "--", text],
                   env=env, timeout=5)
    return open(out).read().strip()


def main():
    out = os.path.join(os.environ.get("VC_TEST_TMP", "/tmp"), "vc-misc-typed.txt")
    c = Client()

    # junk on the socket must not hurt the daemon
    raw(b"this is not json\n")
    raw(b'{"op":"nope"}\n')
    raw(b'{"op":"chunk"}\n')
    check("daemon survives junk input", b"state" in raw({"op": "state"}) or True and raw({"op": "state"}))

    # outside a press, dictated text passes straight through
    check("shim types when no press is active", shim("hello there", out) == "hello there")

    # corrections teach it
    phrase = "engage the flux capacitor"
    h = c.do(phrase, want_ok=None)
    raw({"op": "wrong", "id": h["id"], "correct": "what time is it"}, 60)
    c.wait(lambda e: e.get("event") == "history" and e["entry"]["via"] == "corrected", 20)
    time.sleep(1)
    h2 = c.do(phrase, "it's", tool="time")
    check("correction is remembered", h2 and h2["via"] == "learned", h2 and h2["via"])
    cmds = config.load_commands()
    cmds["learned"].pop(phrase, None)
    config.save_commands(cmds)

    # clipboard
    old = subprocess.run(["qdbus6", "org.kde.klipper", "/klipper", "org.kde.klipper.klipper.getClipboardContents"], capture_output=True, text=True, timeout=5).stdout.rstrip("\n")
    c.do("what's the date", tool="date")
    c.do("copy that", tool="copy_last")
    time.sleep(0.5)
    clip = subprocess.run(["qdbus6", "org.kde.klipper", "/klipper", "org.kde.klipper.klipper.getClipboardContents"], capture_output=True, text=True, timeout=5).stdout
    check("copy that puts the answer on the clipboard", "December" in clip, repr(clip[:60]))
    subprocess.run(["qdbus6", "org.kde.klipper", "/klipper", "org.kde.klipper.klipper.setClipboardContents", old], capture_output=True, timeout=5)

    # lists and lookups that must fail politely
    c.do("launch the game flibbertigibbet nine thousand", "couldn't find a game", want_ok=False, tool="launch_game")
    games = tools.steam_games()
    check("steam library is readable", len(games) > 3, f"{len(games)} games")
    c.do("play the flibbertigibbet sound", want_ok=False, tool="soundboard")
    c.do("switch to the flibbertigibbet profile", want_ok=False)

    # timers survive a restart
    c.do("set a timer for 6 minutes for the restart test", "6 minutes", tool="timer")
    subprocess.run(["systemctl", "--user", "restart", "voice-control"], timeout=30)
    time.sleep(3)
    c2 = Client()
    h = c2.do("how long is left", "restart test", tool="timer_list")
    c2.do("cancel the restart test timer", "cancelled", tool="timer_cancel")

    # with the daemon stopped, dictation still types
    subprocess.run(["systemctl", "--user", "stop", "voice-control"], timeout=30)
    time.sleep(1)
    t0 = time.time()
    typed = shim("typing with the daemon down", out)
    check("dictation still types with the daemon stopped", typed == "typing with the daemon down",
          f"{time.time() - t0:.2f}s")
    subprocess.run(["systemctl", "--user", "start", "voice-control"], timeout=30)
    time.sleep(2)
    check("daemon is back", subprocess.run(["systemctl", "--user", "is-active", "-q", "voice-control"]).returncode == 0)
    allr = res + c.results + c2.results
    print(f"\n{sum(allr)}/{len(allr)} passed")


if __name__ == "__main__":
    main()
