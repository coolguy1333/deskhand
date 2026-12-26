"""Everything deskhand can do directly (no AI): one function per tool.

Each tool takes (app, **args) and returns a dict:
  say     short sentence to speak            detail  longer text for the panel (optional)
  ok      False when it failed               undo    zero-argument function that reverses it (optional)
"""
import difflib
import glob
import json
import os
import re
import socket
import subprocess
import time
import urllib.parse
import urllib.request

from . import config, plainaudio, sleepwatch

TOOLS = {}


def tool(_name, _desc, **params):
    def deco(fn):
        TOOLS[_name] = {"fn": fn, "desc": _desc, "params": params}
        return fn
    return deco


def run(cmd, timeout=8, **kw):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, **kw)
    except (OSError, subprocess.TimeoutExpired) as e:
        return subprocess.CompletedProcess(cmd, 1, "", str(e))


def launch(cmd, wait=None):
    """Start a program outside the daemon's own unit, so restarting deskhand never closes it.

    Output goes nowhere: a launched app that kept our pipe open used to look like a hang.
    wait=seconds returns the launcher's exit code (for short-lived launchers such as gtk-launch)."""
    full = ["systemd-run", "--user", "--scope", "--quiet", "--collect", "--slice=app.slice", "--"] + list(cmd)
    try:
        p = subprocess.Popen(full, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, start_new_session=True)
    except OSError:
        return 1
    if wait is None:
        return 0
    try:
        return p.wait(wait)
    except subprocess.TimeoutExpired:
        return 0                               # still running = it started


def _norm(s):
    return " ".join(re.sub(r"[^a-z0-9']+", " ", s.lower()).split())


def best(name, options, cutoff=0.6):
    """The option that sounds most like name (case and punctuation ignored), or None."""
    n = _norm(name or "")
    if not n:
        return None
    low = {}
    for o in options:
        k = _norm(o)
        if k:                                # a nameless option can never be what was asked for
            low.setdefault(k, o)
    if n in low:
        return low[n]
    near = lambda ks: max(ks, key=lambda k: difflib.SequenceMatcher(None, n, k).ratio())  # noqa: E731
    hits = [k for k in low if n in k.split() or k in n.split()]
    if not hits and len(n) > 3:
        hits = [k for k in low if (n in k or k in n) and len(k) > 2]
    if hits:
        return low[near(hits)]
    m = difflib.get_close_matches(n, list(low), n=1, cutoff=cutoff)
    return low[m[0]] if m else None


def ok(say, detail="", undo=None):
    return {"ok": True, "say": say, "detail": detail, "undo": undo}


def fail(say, detail=""):
    return {"ok": False, "say": say, "detail": detail}


# ---------------------------------------------------------------- sound
# With Audio Mixer (github.com/coolguy1333/Audio-Mixer) running, its channels and mixes are used. Without it,
# plain PipeWire/PulseAudio through pactl (vc/plainaudio.py): default output, default mic, or the streams of an app.
def mixer_socket():
    return os.path.join(os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}", "audio-mixer.sock")


def plain_audio():
    """True when sound goes through pactl instead of Audio Mixer."""
    return not os.path.exists(mixer_socket())


def mixer(msg):
    path = mixer_socket()
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(5)
    try:
        s.connect(path)
        s.sendall(json.dumps(msg).encode() + b"\n")
        buf = b""
        while b"\n" not in buf:
            chunk = s.recv(65536)
            if not chunk:
                break
            buf += chunk
        return json.loads(buf.split(b"\n")[0] or b"{}")
    except (OSError, ValueError) as e:
        if not os.path.exists(path):
            return {"error": "that needs the Audio Mixer app, which isn't running"}
        return {"error": f"the audio mixer isn't answering ({e})"}
    finally:
        s.close()


CHANNEL_ALIASES = {"discord": "Chat", "voice chat": "Chat", "call": "Chat", "spotify": "Music", "song": "Music",
                   "songs": "Music", "game": "Games", "gaming": "Games", "firefox": "Browser", "youtube": "Browser",
                   "video": "Browser", "microphone": "Mic", "sounds": "Soundboard", "sound board": "Soundboard",
                   "notifications": "System"}
MIX_ALIASES = {"headset": "Headphones", "headphone": "Headphones", "cans": "Headphones", "ears": "Headphones",
               "speakers": "Speaker", "soundbar": "Speaker", "sound bar": "Speaker", "recording": "Record",
               "stream": "Record"}


DEFAULT_MIX = "Headphones"      # Audio Mixer: the mix a channel change goes to when none is named (setting default_mix)


def audio_label(name, mixn, kind):
    if kind == "channel" and name != "Mic":
        return f"{name} on {mixn}" if mixn and mixn != DEFAULT_MIX else name if mixn else f"{name} everywhere"
    return name


def mixer_names():
    st = mixer({"cmd": "state"})
    if st.get("error"):
        return st, [], []
    return st, [c["name"] for c in st["channels"]], [m["name"] for m in st["mixes"]]


def resolve_audio(target, mix):
    """-> (state, kind, target name, mix name or None, error)"""
    st, chans, mixes = mixer_names()
    if st.get("error"):
        return st, None, None, None, st["error"]
    t = (target or "").lower().strip()
    m = (mix or "").lower().strip()
    everywhere = m in ("all", "everywhere", "master", "overall")
    mix_name = best(MIX_ALIASES.get(m, m), mixes) if m and not everywhere else None
    if not t or t in ("everything", "all", "volume", "master", "it", "sound", "audio"):
        # "turn it up" with no target: the mix they named, else headphones
        return st, "mix", mix_name or (config.load().get("default_mix") or DEFAULT_MIX), None, None
    t = CHANNEL_ALIASES.get(t, t)
    ch = best(t, chans, 0.7)
    default_mix = config.load().get("default_mix") or DEFAULT_MIX
    if ch and not (best(MIX_ALIASES.get(t, t), mixes, 0.85) and ch == "Mic" and t != "mic"):
        if not mix_name and not everywhere and ch != "Mic" and default_mix in mixes:
            mix_name = default_mix          # "turn music down" means in the headphones unless they say otherwise
        return st, "channel", ch, mix_name, None
    mx = best(MIX_ALIASES.get(t, t), mixes, 0.7)
    if mx:
        return st, "mix", mx, None, None
    return st, None, None, None, f"I don't have a channel or mix called {target}"


def current_level(st, kind, name, mix):
    if kind == "mix":
        return next(m for m in st["mixes"] if m["name"] == name)
    ch = next(c for c in st["channels"] if c["name"] == name)
    if mix:
        mid = next(m["id"] for m in st["mixes"] if m["name"] == mix)
        return st["cells"][mid][ch["id"]]
    return ch


def amount_of(app, amount, size):
    if amount not in (None, ""):
        return int(float(amount))
    return app.cfg["steps"].get(size or "normal", app.cfg["steps"]["normal"])


@tool("volume", "Change the volume of a mixer channel (System, Music, Browser, Chat, Games, Soundboard, Mic) or a "
      "whole mix (Headphones, Speaker, Mic, Record). A channel changes in the Headphones mix unless another mix is "
      "named; mix 'all' changes the channel's master level in every mix.",
      target="channel or mix name", mix="optional: Speaker, Record, or all (default Headphones)", direction="up | down | set",
      amount="number 0-100 (percent points, or the level for set); omit if not said",
      size="little | normal | lot when no number was said")
def volume(app, target="", mix="", direction="set", amount=None, size="normal", **_):
    if plain_audio():
        return plain_volume(app, target, direction, amount, size)
    st, kind, name, mixn, err = resolve_audio(target, mix)
    if err:
        return fail(err)
    cur = current_level(st, kind, name, mixn)["vol"]
    if direction == "set" and amount in (None, ""):
        return fail("What level?")
    n = amount_of(app, amount, size)
    new = n if direction == "set" else cur + (n if direction == "up" else -n)
    new = max(0, min(100, new))
    label = audio_label(name, mixn, kind)

    def apply(v):
        msg = {"cmd": kind, "id": name, "vol": v}
        if mixn:
            msg["mix"] = mixn
        return mixer(msg)
    if new == cur:
        return ok(f"{label} is already at {cur}")
    r = apply(new)
    if r.get("error"):
        return fail(r["error"])
    return ok(f"{label} is at {new}", f"{label}: {cur} → {new}", undo=lambda: apply(cur))


def plain_volume(app, target, direction, amount, size):
    """volume without Audio Mixer (pactl)."""
    kind, ids, label, err = plainaudio.resolve(target)
    if err:
        return fail(err)
    if direction == "set" and amount in (None, ""):
        return fail("What level?")
    cur = plainaudio.level(kind, ids)[0]
    n = amount_of(app, amount, size)
    new = max(0, min(100, n if direction == "set" else cur + (n if direction == "up" else -n)))
    if new == cur:
        return ok(f"{label} is already at {cur}")
    err = plainaudio.set_volume(kind, ids, new)
    if err:
        return fail(f"I couldn't change {label}", err)
    return ok(f"{label} is at {new}", f"{label}: {cur} → {new}", undo=lambda: plainaudio.set_volume(kind, ids, cur))


@tool("mute", "Mute or unmute a mixer channel or mix. target 'Mic' mutes the microphone everywhere.",
      target="channel or mix name", mix="optional: Headphones or Speaker", state="on | off | toggle")
def mute(app, target="", mix="", state="toggle", **_):
    if plain_audio():
        kind, ids, label, err = plainaudio.resolve(target)
        if err:
            return fail(err)
        cur = plainaudio.level(kind, ids)[1]
        new = (not cur) if state == "toggle" else state == "on"
        err = plainaudio.set_mute(kind, ids, new)
        return fail(f"I couldn't change {label}", err) if err else \
            ok(f"{label} {'muted' if new else 'unmuted'}", undo=lambda: plainaudio.set_mute(kind, ids, cur))
    st, kind, name, mixn, err = resolve_audio(target, mix)
    if err:
        return fail(err)
    if name == "Mic":
        kind, mixn = ("mix", None) if kind == "mix" else ("channel", None)
    cur = current_level(st, kind, name, mixn)["mute"]
    new = (not cur) if state == "toggle" else state == "on"
    label = audio_label(name, mixn, kind)

    def apply(v):
        msg = {"cmd": kind, "id": name, "mute": v}
        if mixn:
            msg["mix"] = mixn
        return mixer(msg)
    r = apply(new)
    if r.get("error"):
        return fail(r["error"])
    return ok(f"{label} {'muted' if new else 'unmuted'}", undo=lambda: apply(cur))


@tool("volume_query", "Say the current volume of a channel or mix.", target="channel or mix name",
      mix="optional mix")
def volume_query(app, target="", mix="", **_):
    if plain_audio():
        kind, ids, label, err = plainaudio.resolve(target)
        if err:
            return fail(err)
        vol, muted = plainaudio.level(kind, ids)
        return ok(f"{label} is at {vol}" + (", and muted" if muted else ""))
    st, kind, name, mixn, err = resolve_audio(target, mix)
    if err:
        return fail(err)
    lv = current_level(st, kind, name, mixn)
    label = audio_label(name, mixn, kind)
    return ok(f"{label} is at {lv['vol']}" + (", and muted" if lv["mute"] else ""))


@tool("mixer_profile", "Switch the audio mixer to a saved profile (e.g. game mode, default).", name="profile name")
def mixer_profile(app, name="", **_):
    st = mixer({"cmd": "state"})
    if st.get("error"):
        return fail(st["error"])
    p = best(re.sub(r"\b(mode|profile)\b", "", name).strip() or name, st.get("profiles", []), 0.55)
    if not p:
        have = ", ".join(st.get("profiles", [])) or "none"
        return fail(f"There's no mixer profile called {name}", f"Profiles: {have}")
    prev = st.get("profile")
    r = mixer({"cmd": "profile", "name": p})
    if r.get("error"):
        return fail(r["error"])
    return ok(f"Audio is on {p}", undo=(lambda: mixer({"cmd": "profile", "name": prev})) if prev else None)


AUDIO_DEFAULT = os.path.join(config.CONFIG_DIR, "audio-default.json")


def audio_snapshot():
    """Every level and mute in the mixer, by name."""
    st = mixer({"cmd": "state"})
    if st.get("error"):
        return None
    names = {c["id"]: c["name"] for c in st["channels"]}
    snap = {"channels": {c["name"]: {"vol": c["vol"], "mute": c["mute"]} for c in st["channels"]},
            "mixes": {m["name"]: {"vol": m["vol"], "mute": m["mute"]} for m in st["mixes"]}, "cells": {}}
    for m in st["mixes"]:
        cells = st.get("cells", {}).get(m["id"], {})
        snap["cells"][m["name"]] = {names[cid]: {"vol": v["vol"], "mute": v["mute"]}
                                    for cid, v in cells.items() if cid in names}
    return snap


def audio_apply(snap):
    n = 0
    for name, v in snap.get("channels", {}).items():
        n += "error" not in mixer({"cmd": "channel", "id": name, "vol": v["vol"], "mute": v["mute"]})
    for name, v in snap.get("mixes", {}).items():
        n += "error" not in mixer({"cmd": "mix", "id": name, "vol": v["vol"], "mute": v["mute"]})
    for mix, cells in snap.get("cells", {}).items():
        for ch, v in cells.items():
            n += "error" not in mixer({"cmd": "channel", "id": ch, "mix": mix, "vol": v["vol"], "mute": v["mute"]})
    return n


@tool("audio_default", "Put every audio level and mute back to the saved default levels, or save the current "
      "levels as the new default.", action="restore | save")
def audio_default(app, action="restore", **_):
    now = audio_snapshot()
    if now is None:
        return fail("The audio mixer isn't answering")
    if action == "save":
        old = config.read_json(AUDIO_DEFAULT, None)
        config.write_json(AUDIO_DEFAULT, now)
        return ok("Saved. These are your default audio levels now.",
                  undo=(lambda: config.write_json(AUDIO_DEFAULT, old)) if old else None)
    snap = config.read_json(AUDIO_DEFAULT, None)
    if not snap:
        return fail("There are no default levels saved yet. Say: save these as my default audio levels.")
    audio_apply(snap)
    return ok("Audio is back to your defaults", undo=lambda: audio_apply(now))


@tool("soundboard", "Play or stop a soundboard sound.", name="sound name (empty with stop = stop all)",
      action="play | stop")
def soundboard(app, name="", action="play", **_):
    if action == "stop" and not name:
        mixer({"cmd": "soundboard", "action": "stop_all"})
        return ok("Stopped")
    st = mixer({"cmd": "state"})
    if st.get("error"):
        return fail(st["error"])
    s = best(name, [x["name"] for x in st.get("soundboard", [])], 0.5)
    if not s:
        return fail(f"I couldn't find a sound called {name}")
    r = mixer({"cmd": "soundboard", "action": action, "id": s})
    return fail(r["error"]) if r.get("error") else ok("" if action == "play" else "Stopped", f"{action}: {s}")


# ---------------------------------------------------------------- media (MPRIS)
def mpris_player():
    r = run(["busctl", "--user", "list", "--no-legend"])
    names = [l.split()[0] for l in r.stdout.splitlines() if l.startswith("org.mpris.MediaPlayer2.")]
    for pref in ("spotifast", "spotify"):
        for n in names:
            if pref in n.lower():
                return n
    return names[0] if names else None


def mpris(method, *args, player=None):
    p = player or mpris_player()
    if not p:
        return None
    return run(["busctl", "--user", "call", p, "/org/mpris/MediaPlayer2", "org.mpris.MediaPlayer2.Player",
                method, *args])


def now_playing():
    p = mpris_player()
    if not p:
        return None
    r = run(["busctl", "--user", "--json=short", "get-property", p, "/org/mpris/MediaPlayer2",
             "org.mpris.MediaPlayer2.Player", "Metadata"])
    s = run(["busctl", "--user", "--json=short", "get-property", p, "/org/mpris/MediaPlayer2",
             "org.mpris.MediaPlayer2.Player", "PlaybackStatus"])
    try:
        md = {k: v["data"] for k, v in json.loads(r.stdout)["data"].items()}
        status = json.loads(s.stdout)["data"]
    except (ValueError, KeyError):
        return None
    artist = md.get("xesam:artist") or []
    return {"title": md.get("xesam:title", ""), "artist": ", ".join(artist) if isinstance(artist, list) else artist,
            "album": md.get("xesam:album", ""), "url": md.get("xesam:url", ""), "track": md.get("mpris:trackid", ""),
            "status": status}


@tool("media", "Control music playback.", action="playpause | play | pause | next | previous | restart")
def media(app, action="playpause", **_):
    method = {"playpause": "PlayPause", "play": "Play", "pause": "Pause", "next": "Next", "skip": "Next",
              "previous": "Previous", "back": "Previous"}.get(action)
    if action == "restart":
        np = now_playing()
        r = mpris("SetPosition", "ox", np["track"] or "/", "0") if np else None
    elif method == "Previous":
        before = now_playing()
        r = mpris(method)
        if r is not None and not r.returncode and before:
            time.sleep(0.6)                  # the player restarts the song first when it is past the opening seconds:
            after = now_playing()            # "previous" means the song before, so go back once more
            if after and after["url"] == before["url"]:
                r = mpris(method)
    else:
        r = mpris(method) if method else None
    if r is None:
        return fail("No music player is running")
    if r.returncode:
        return fail("The music player didn't respond", r.stderr.strip())
    if action in ("next", "skip", "previous", "back"):
        time.sleep(0.7)
        np = now_playing()
        if np and np["title"]:
            return ok("", f"Now playing: {np['title']} — {np['artist']}")
    return ok("")


@tool("now_playing", "Say what song is playing.")
def now_playing_tool(app, **_):
    np = now_playing()
    if not np or not np["title"]:
        return fail("Nothing is playing")
    artists = np["artist"].split(", ")
    who = ", ".join(artists[:2]) + (" and others" if len(artists) > 2 else "")
    return ok(f"{np['title']} by {who}", f"{np['title']} — {np['artist']} ({np['album']})")


FX = {"noise suppression": "denoise", "noise cancelling": "denoise", "noise cancellation": "denoise",
      "denoise": "denoise", "noise gate": "gate", "gate": "gate", "compressor": "comp", "compression": "comp",
      "equalizer": "eq", "eq": "eq", "limiter": "limiter", "low cut": "lowcut", "de-esser": "deess",
      "loudness": "loud"}


@tool("mixer_fx", "Turn an audio effect on or off for a channel or mix (noise suppression, noise gate, compressor, "
      "equalizer, limiter). Default target is Mic.", effect="effect name", target="channel or mix (default Mic)",
      state="on | off | toggle")
def mixer_fx(app, effect="", target="Mic", state="toggle", **_):
    fx = FX.get(effect.lower().strip()) or FX.get(best(effect, list(FX), 0.6) or "")
    if not fx:
        return fail(f"I don't know an effect called {effect}")
    st, kind, name, _mix, err = resolve_audio(target or "Mic", "")
    if err:
        return fail(err)
    r = mixer({"cmd": "fx", "target": name, "effect": fx, "on": {"on": True, "off": False}.get(state, "toggle")})
    if r.get("error"):
        return fail(r["error"])
    nice = next(k for k, v in FX.items() if v == fx)
    word = {"on": "on", "off": "off"}.get(state, "toggled")
    return ok(f"{nice.capitalize()} {word} for {name}",
              undo=lambda: mixer({"cmd": "fx", "target": name, "effect": fx,
                                  "on": {"on": False, "off": True}.get(state, "toggle")}))


NOTES = os.path.expanduser("~/Documents/voice-notes.md")


@tool("note", "Save a short note the user dictates.", text="the note")
def note(app, text="", **_):
    if not text.strip():
        return fail("What should the note say?")
    new = not os.path.exists(NOTES)
    with open(NOTES, "a") as f:
        if new:
            f.write("# Voice notes\n\n")
        f.write(f"- {time.strftime('%Y-%m-%d %H:%M')} — {text.strip()}\n")
    return ok("Noted", text.strip())


@tool("notes_read", "Read back the most recent notes.", count="how many (default 3)")
def notes_read(app, count=3, **_):
    try:
        lines = [l[2:].strip() for l in open(NOTES) if l.startswith("- ")]
    except OSError:
        lines = []
    if not lines:
        return ok("You don't have any notes yet")
    try:
        n = max(1, min(5, int(count)))
    except (TypeError, ValueError):
        n = 3
    last = lines[-n:]
    spoken = ". ".join(l.split(" — ", 1)[-1] for l in last)
    return ok(f"Your last {len(last)} note{'s' * (len(last) != 1)}: {spoken}", "\n".join(lines[-15:]))


# ---------------------------------------------------------------- Discord (Vesktop)
@tool("discord", "Discord voice controls. Mute and deafen are toggles.", action="mute | deafen | leave")
def discord(app, action="mute", **_):
    act = {"mute": "toggleMute", "unmute": "toggleMute", "deafen": "toggleDeafen", "undeafen": "toggleDeafen",
           "leave": "disconnectFromVoiceChannel", "disconnect": "disconnectFromVoiceChannel"}.get(action)
    if not act:
        return fail("I can mute, deafen, or leave voice in Discord")
    if run(["pgrep", "-x", "vesktop"]).returncode and run(["pgrep", "-f", "/opt/vesktop/vesktop"]).returncode:
        import shutil
        return fail("Discord isn't running" if shutil.which("vesktop") else
                    "Discord voice controls need the Vesktop Discord client",
                    "They use Vesktop's --run-shortcut; the official Discord app has no command line for them.")
    r = run(["vesktop", "--run-shortcut", act], timeout=6)
    if r.returncode:
        return fail("Discord didn't respond", (r.stderr or r.stdout).strip()[-300:])
    undo = None if act.startswith("disconnect") else (lambda: run(["vesktop", "--run-shortcut", act], timeout=6))
    return ok({"toggleMute": "Toggled your Discord mute", "toggleDeafen": "Toggled Discord deafen",
               "disconnectFromVoiceChannel": "Left the voice channel"}[act], undo=undo)


# ---------------------------------------------------------------- monitors
def kscreen():
    r = run(["kscreen-doctor", "-j"])
    try:
        return {o["name"]: o for o in json.loads(r.stdout)["outputs"]}
    except (ValueError, KeyError):
        return {}


def brightness_of(output):
    r = run(["kscreen-doctor", "-o"])
    txt = re.sub(r"\x1b\[[0-9;]*m", "", r.stdout)
    m = re.search(rf"Output: \d+ {re.escape(output)}\b.*?Brightness control: supported, set to (\d+)%", txt, re.S)
    return int(m.group(1)) if m else None


def which_monitors(app, which):
    mons = app.cfg["monitors"]
    w = (which or "").lower().strip()
    w = re.sub(r"\b(monitor|screen|display|one|my|the)s?\b", "", w).strip()
    if w in ("", "all", "both", "every", "everything"):
        return list(mons)
    for key, m in mons.items():
        if best(w, [key] + m["names"], 0.7):
            return [key]
    return []


@tool("brightness", "Monitor brightness. which: left (the side monitor) or main (the big one), or all. The "
      "touchscreen is never changed.", which="left | main | all", direction="up | down | set",
      amount="number 0-100; omit if not said", size="little | normal | lot")
def brightness(app, which="all", direction="set", amount=None, size="normal", **_):
    keys = which_monitors(app, which)
    if not keys:
        return fail("I leave the touchscreen's brightness alone" if "touch" in str(which) else
                    f"I only change the left and main monitors, not {which}")
    if direction == "set" and amount in (None, ""):
        return fail("What brightness?")
    n = amount_of(app, amount, size)
    before, after = {}, {}
    for k in keys:
        out = app.cfg["monitors"][k]["output"]
        if out in app.cfg["never_touch_outputs"]:
            continue
        cur = brightness_of(out)
        if cur is None:
            continue
        new = n if direction == "set" else cur + (n if direction == "up" else -n)
        before[out], after[k] = cur, max(0, min(100, new))
        run(["kscreen-doctor", f"output.{out}.brightness.{after[k]}"])
    if not after:
        return fail("I couldn't read the monitor brightness")

    def undo():
        for out, v in before.items():
            run(["kscreen-doctor", f"output.{out}.brightness.{v}"])
    vals = set(after.values())
    say = (f"Brightness is at {vals.pop()}" if len(vals) == 1 else
           ", ".join(f"{k} at {v}" for k, v in after.items()))
    return ok(say, undo=undo)


@tool("brightness_query", "Say how bright the monitors are set.")
def brightness_query(app, **_):
    vals = {k: brightness_of(m["output"]) for k, m in app.cfg["monitors"].items()}
    vals = {k: v for k, v in vals.items() if v is not None}
    if not vals:
        return fail("I couldn't read the monitor brightness")
    return ok(", ".join(f"{k} is at {v}" for k, v in vals.items()))


def _kwin_night(key, default=""):
    return run(["kreadconfig6", "--file", "kwinrc", "--group", "NightColor", "--key", key]).stdout.strip() or default


def _set_night(active, mode):
    run(["kwriteconfig6", "--file", "kwinrc", "--group", "NightColor", "--key", "Active", active])
    if mode:
        run(["kwriteconfig6", "--file", "kwinrc", "--group", "NightColor", "--key", "Mode", mode])
    else:
        run(["kwriteconfig6", "--file", "kwinrc", "--group", "NightColor", "--key", "Mode", "--delete"])
    run(["qdbus6", "org.kde.KWin", "/KWin", "reconfigure"])


@tool("night_mode", "Night mode (warm screen colours): on, off, or auto to go back to the normal schedule.",
      state="on | off | auto | toggle")
def night_mode(app, state="toggle", **_):
    saved = os.path.join(config.STATE_DIR, "night-original.json")
    cur = (_kwin_night("Active", "false"), _kwin_night("Mode"))
    if not os.path.exists(saved):
        config.write_json(saved, {"active": cur[0], "mode": cur[1]})
    orig = config.read_json(saved, {"active": "false", "mode": ""})
    warm = run(["qdbus6", "org.kde.KWin", "/org/kde/KWin/NightLight", "org.kde.KWin.NightLight.running"]
               ).stdout.strip() == "true"
    if state == "toggle":
        state = "off" if warm else "on"
    if state == "on":
        _set_night("true", "Constant")
        say = "Night mode on"
    elif state == "off":
        _set_night("false", cur[1])
        say = "Night mode off"
    else:
        _set_night(orig["active"], orig["mode"])
        say = "Night mode is back on its schedule"
    return ok(say, undo=lambda: _set_night(*cur))


# ---------------------------------------------------------------- screen, apps
@tool("lock", "Lock the screen.")
def lock(app, **_):
    run(["loginctl", "lock-session"])
    return ok("")


@tool("blank_screens", "Black out the monitors now. The PC stays awake; 'unblank' (or Enter) brings them back.",
      state="on | off")
def blank_screens(app, state="on", **_):
    unit = config.BLANK_UNIT + ".service"
    units = config.blank_units(app.cfg)
    active = [u for u in units if run(["systemctl", "--user", "is-active", u]).stdout.strip() == "active"]
    if state == "off" or (state == "toggle" and active):
        if active:
            run(["systemctl", "--user", "stop", *active])
        return ok("")
    if active:
        return ok("")
    blank_py = os.path.join(config.ROOT, "bin", "vc-blank")
    env = {k: os.environ.get(k, d) for k, d in (("WAYLAND_DISPLAY", "wayland-1"),
                                               ("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}"))}
    bus = os.environ.get("DBUS_SESSION_BUS_ADDRESS", f"unix:path={env['XDG_RUNTIME_DIR']}/bus")
    # one known unit, so "unblank" (or a hotkey script that stops it) brings the screens back
    r = run(["systemd-run", "--user", "--collect", "--quiet", f"--unit={unit[:-8]}",
             "-E", f"WAYLAND_DISPLAY={env['WAYLAND_DISPLAY']}", "-E", "QT_QPA_PLATFORM=wayland",
             "-E", f"XDG_RUNTIME_DIR={env['XDG_RUNTIME_DIR']}", "-E", f"DBUS_SESSION_BUS_ADDRESS={bus}",
             "systemd-inhibit", "--what=idle:sleep", "--who=deskhand", "--why=Screens blanked by voice",
             "kde-inhibit", "--power", "--screenSaver", "python3", blank_py])
    return fail("The screens didn't blank", r.stderr.strip()[-200:]) if r.returncode else \
        ok("Screens off. Say unblank, or press Enter, to bring them back.")


@tool("screenshot", "Take a screenshot of all screens and save it to Pictures/Screenshots.")
def screenshot(app, **_):
    d = os.path.expanduser("~/Pictures/Screenshots")
    os.makedirs(d, exist_ok=True)
    path = os.path.join(d, time.strftime("voice-%Y-%m-%d_%H-%M-%S.png"))
    r = run(["spectacle", "-b", "-n", "-f", "-o", path], timeout=15)
    if r.returncode or not os.path.exists(path):
        return fail("The screenshot didn't work", r.stderr.strip()[-200:])
    return ok("Screenshot saved", path)


def desktop_apps():
    apps = {}
    dirs = [os.path.expanduser("~/.local/share/applications"), "/usr/share/applications",
            "/var/lib/flatpak/exports/share/applications"]
    for d in dirs:
        for f in glob.glob(os.path.join(d, "*.desktop")):
            name = nodisplay = None
            try:
                with open(f, errors="replace") as fh:
                    sect = ""
                    for line in fh:
                        line = line.strip()
                        if line.startswith("["):
                            sect = line
                        elif sect == "[Desktop Entry]":
                            if line.startswith("Name=") and name is None:
                                name = line[5:]
                            elif line == "NoDisplay=true":
                                nodisplay = True
            except OSError:
                continue
            if name and not nodisplay:
                apps.setdefault(name, os.path.basename(f)[:-8])
    return apps


# Spoken name -> the app's name in its .desktop file. Add your own in settings "app_aliases"
# (e.g. {"discord": "Vesktop", "spotify": "Spotifast"}); anything else is matched against your installed apps.
APP_ALIASES = {"browser": "Firefox", "files": "Dolphin",
               "file manager": "Dolphin", "terminal": "Konsole", "settings": "System Settings",
               "system monitor": "System Monitor", "obs": "OBS Studio", "mixer": "Audio Mixer",
               "audio mixer": "Audio Mixer"}


def app_alias(app, name):
    """A spoken app name -> the name in its .desktop file (APP_ALIASES + settings "app_aliases")."""
    k = str(name or "").lower().strip()
    return {**APP_ALIASES, **{str(a).lower(): v for a, v in (app.cfg.get("app_aliases") or {}).items()}}.get(k, name)


@tool("open_app", "Open an installed application by name.", name="app name")
def open_app(app, name="", **_):
    apps = desktop_apps()
    n = app_alias(app, name)
    a = best(n, list(apps), 0.72)
    if not a:
        return fail(f"I couldn't find an app called {name}")
    return fail(f"{a} didn't open") if launch(["gtk-launch", apps[a]], wait=6) else ok(f"Opening {a}")


def kwin_script(js):
    """Run a snippet inside KWin and return what it print()s."""
    path = os.path.join(config.RUN_DIR, f"kwin-{time.time_ns()}.js")
    name = "vc" + str(time.time_ns())
    with open(path, "w") as f:
        f.write("function out(s) { print('VCJS:' + s); }\n" + js)
    since = time.strftime("%Y-%m-%d %H:%M:%S")
    try:
        r = run(["qdbus6", "org.kde.KWin", "/Scripting", "org.kde.kwin.Scripting.loadScript", path, name])
        sid = r.stdout.strip()
        run(["qdbus6", "org.kde.KWin", f"/Scripting/Script{sid}", "org.kde.kwin.Script.run"])
        time.sleep(0.4)
        run(["qdbus6", "org.kde.KWin", "/Scripting", "org.kde.kwin.Scripting.unloadScript", name])
        j = run(["journalctl", "--user", "-t", "kwin_wayland", "--since", since, "-o", "cat", "--no-pager"])
        return [l.split("VCJS:", 1)[1] for l in j.stdout.splitlines() if "VCJS:" in l]
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass


def pick_window(app, name, rows):
    """Which open window does the user mean? rows = [[class, caption, ...]]. -> window class or None"""
    n = app_alias(app, name).lower().strip()
    classes = sorted({r[0] for r in rows})
    hit = best(n, classes, 0.6) or best(n, [c.split(".")[-1] for c in classes], 0.6)
    if hit:
        return next(c for c in classes if c == hit or c.split(".")[-1] == hit)
    hit = next((r[0] for r in rows if n and n in r[1].lower()), None)
    if hit:
        return hit
    from . import llm                      # described rather than named ("the calculator"): think about it
    listing = "\n".join(f"{i}: {r[0]} — {r[1][:60]}" for i, r in enumerate(rows))
    try:
        i = llm.quick(app.cfg, f"Open windows (number: app — title):\n{listing}\n\nWhich window is \"{name}\"? "
                      "Reply as JSON: {\"index\": <number, or -1 if none of them>}", as_json=True, timeout=20).get("index")
        return rows[i][0] if isinstance(i, int) and 0 <= i < len(rows) else None
    except Exception:  # noqa: BLE001
        return None


@tool("window_move", "Move an app's window to another screen (or the window that has focus if no app is named).",
      name="app name, or empty for the focused window", screen="left | main | touch")
def window_move(app, name="", screen="", **_):
    out = {"left": app.cfg["monitors"]["left"]["output"], "main": app.cfg["monitors"]["main"]["output"],
           "touch": app.cfg.get("touch_output") or ""}.get(str(screen).lower().strip())
    if not out:
        return fail("Which screen: left, main or the touchscreen?")
    n = app_alias(app, name).lower().strip()
    n = "" if re.search(r"\b(this|current|active|focused|window)\b", n) and len(n.split()) <= 3 else n
    lines = kwin_script('for (const w of workspace.windowList()) { if (w.normalWindow) '
                        'out(w.resourceClass + "|" + w.caption + "|" + (w.active ? 1 : 0)); }')
    rows = [l.split("|") for l in lines if l.count("|") >= 2]
    if n:
        target = pick_window(app, name, rows)
        if not target:
            return fail(f"{name} doesn't have a window open")
        pick = "w.resourceClass == %s" % json.dumps(target)
    else:
        target = next((r[0] for r in rows if r[-1] == "1"), None)
        if not target:
            return fail("No window has focus")
        pick = "w.active"
    r = kwin_script('const o = workspace.screens.find(s => s.name == %s); let n = 0; if (o) { for (const w of '
                    'workspace.windowList()) { if (w.normalWindow && %s) { const max = w.width >= '
                    'workspace.clientArea(KWin.MaximizeArea, w).width - 4; if (max) w.setMaximize(false, false); '
                    'workspace.sendClientToScreen(w, o); if (max) w.setMaximize(true, true); n++; } } } out("" + n);'
                    % (json.dumps(out), pick))
    if not r or r[-1] == "0":
        return fail("I couldn't move that window")
    return ok(f"Moved {name or 'it'} to the {screen} screen", undo=None)


@tool("close_app", "Close the windows of an application.", name="app name")
def close_app(app, name="", **_):
    n = app_alias(app, name).lower()
    if not n or re.search(r"\b(this|current|active|focused|that window|looking at|in front|window)\b", n) and \
            len(n.split()) <= 5 and not best(n, list(APP_ALIASES), 0.8):
        r = kwin_script('const w = workspace.activeWindow; if (w && w.normalWindow) { out(w.resourceClass + "|" + '
                        'w.caption); if (!/deskhand|audio_mixer|plasmashell/.test(w.resourceClass)) '
                        'w.closeWindow(); }')
        if not r:
            return fail("No window has focus")
        cls, cap = (r[-1].split("|", 1) + [""])[:2]
        if re.search(r"deskhand|audio_mixer|plasmashell", cls):
            return fail("I'll leave that one open")
        return ok(f"Closed {cap[:40] or cls}")
    lines = kwin_script('for (const w of workspace.windowList()) { if (w.normalWindow) '
                        'out(w.resourceClass + "|" + w.caption); }')
    target = pick_window(app, name, [l.split("|", 1) for l in lines if "|" in l])
    if not target:
        return fail(f"{name} doesn't have a window open")
    if "deskhand" in target or "audio_mixer" in target:
        return fail("I'll leave that one open")
    kwin_script('for (const w of workspace.windowList()) { if (w.resourceClass == %s && w.normalWindow) '
                'w.closeWindow(); }' % json.dumps(target))
    return ok(f"Closed {name}")


def steam_games():
    games = {}
    libs = set()
    for vdf in glob.glob(os.path.expanduser("~/.local/share/Steam/steamapps/libraryfolders.vdf")) + \
            glob.glob(os.path.expanduser("~/.steam/steam/steamapps/libraryfolders.vdf")):
        try:
            libs.update(re.findall(r'"path"\s+"([^"]+)"', open(vdf, errors="replace").read()))
        except OSError:
            pass
    for lib in libs:
        for mf in glob.glob(os.path.join(lib, "steamapps", "appmanifest_*.acf")):
            try:
                t = open(mf, errors="replace").read()
            except OSError:
                continue
            a, n = re.search(r'"appid"\s+"(\d+)"', t), re.search(r'"name"\s+"([^"]+)"', t)
            if a and n and not re.search(r"Proton|Steam Linux Runtime|Steamworks|SteamVR", n.group(1)):
                games[n.group(1)] = a.group(1)
    return games


@tool("launch_game", "Start a Steam game by name.", name="game name")
def launch_game(app, name="", **_):
    games = steam_games()
    g = best(name, list(games), 0.55)
    if not g:
        return fail(f"I couldn't find a game called {name}", "Installed: " + ", ".join(sorted(games)))
    launch(["steam", f"steam://rungameid/{games[g]}"])
    return ok(f"Starting {g}")


@tool("obs_record", "Start or stop an OBS recording.", action="start | stop")
def obs_record(app, action="start", **_):
    from . import obs                      # through OBS's WebSocket when it is open (no more closing OBS)
    res = obs.record(action)
    if res:
        return res
    running = run(["pgrep", "-x", "obs"]).returncode == 0
    if action == "start":
        if running:
            return fail("OBS is already open, so I can't start a recording from here",
                        "OBS only takes --startrecording when it launches. Close OBS and ask again, or turn on "
                        "its WebSocket server (Tools → WebSocket Server Settings) and tell me.")
        if not obs.launch_obs(["--startrecording", "--minimize-to-tray"]):   # hides a stale Discord capture too
            return fail("OBS is still starting", "Ask again in a few seconds.")
        return ok("Recording")
    if not running:
        return fail("OBS isn't running")
    # SIGINT makes OBS stop the recording cleanly and quit
    run(["pkill", "-INT", "-x", "obs"])
    return ok("Recording stopped", "OBS was closed to finish the recording file.")


# ---------------------------------------------------------------- info
@tool("time", "Say the time.")
def time_tool(app, **_):
    return ok(time.strftime("It's %-I:%M %p").replace("AM", "a.m.").replace("PM", "p.m."))


@tool("date", "Say today's date.")
def date_tool(app, **_):
    return ok(time.strftime("It's %A, %B %-d"))


WMO = {0: "clear", 1: "mostly clear", 2: "partly cloudy", 3: "overcast", 45: "foggy", 48: "foggy", 51: "light drizzle",
       53: "drizzle", 55: "heavy drizzle", 56: "freezing drizzle", 57: "freezing drizzle", 61: "light rain",
       63: "rain", 65: "heavy rain", 66: "freezing rain", 67: "freezing rain", 71: "light snow", 73: "snow",
       75: "heavy snow", 77: "snow grains", 80: "showers", 81: "showers", 82: "heavy showers", 85: "snow showers",
       86: "heavy snow showers", 95: "thunderstorms", 96: "thunderstorms with hail", 99: "thunderstorms with hail"}


@tool("weather", "Weather at home (the place set in settings).", when="now | today | tomorrow")
def weather(app, when="now", **_):
    w = app.cfg["weather"]
    if w.get("lat") is None or w.get("lon") is None:
        return fail("I don't know where home is yet: set weather name, lat and lon in the settings file")
    metric = str(w.get("units") or "").lower() == "metric"
    q = urllib.parse.urlencode({
        "latitude": w["lat"], "longitude": w["lon"], "timezone": "auto", "forecast_days": 2,
        "temperature_unit": "celsius" if metric else "fahrenheit", "wind_speed_unit": "kmh" if metric else "mph",
        "precipitation_unit": "mm" if metric else "inch",
        "current": "temperature_2m,apparent_temperature,weather_code,wind_speed_10m",
        "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max,snowfall_sum"})
    try:
        with urllib.request.urlopen("https://api.open-meteo.com/v1/forecast?" + q, timeout=8) as r:
            d = json.load(r)
    except (OSError, ValueError) as e:
        return fail("I couldn't get the weather", str(e))
    c, day = d["current"], d["daily"]
    i = 1 if when == "tomorrow" else 0
    hi, lo = round(day["temperature_2m_max"][i]), round(day["temperature_2m_min"][i])
    sky = WMO.get(day["weather_code"][i], "mixed")
    rain = day["precipitation_probability_max"][i]
    snow = day["snowfall_sum"][i]
    extra = (f", about {snow:.0f} {'cm' if metric else 'inch' + ('es' if round(snow) != 1 else '')} of snow"
             if snow and snow >= (1 if metric else 0.5) else
             f", {rain} percent chance of precipitation" if rain and rain >= 30 else "")
    if when == "tomorrow":
        say = f"Tomorrow: {sky}, high {hi}, low {lo}{extra}"
    else:
        say = (f"It's {round(c['temperature_2m'])} and {WMO.get(c['weather_code'], 'mixed')}, feels like "
               f"{round(c['apparent_temperature'])}. High {hi}, low {lo}{extra}")
    return ok(say, f"{w.get('name') or 'home'} — wind {round(c['wind_speed_10m'])} {'km/h' if metric else 'mph'}")


# ---------------------------------------------------------------- timers (the daemon keeps them)
_ONES = {w: i for i, w in enumerate("zero one two three four five six seven eight nine ten eleven twelve thirteen "
                                    "fourteen fifteen sixteen seventeen eighteen nineteen".split())}
_TENS = {"twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90}
_UNITS = r"(hours?|hrs?|minutes?|mins?|seconds?|secs?)"


def words_to_digits(text):
    """'forty five minutes' -> '45 minutes' (leaves every other word alone)."""
    toks, out, i = str(text).lower().replace("-", " ").split(), [], 0
    while i < len(toks):
        w = toks[i]
        if w in _TENS:
            v = _TENS[w]
            if i + 1 < len(toks) and 0 < _ONES.get(toks[i + 1], 0) < 10:
                v += _ONES[toks[i + 1]]
                i += 1
            out.append(str(v))
        elif w in _ONES:
            out.append(str(_ONES[w]))
        else:
            out.append(w)
        i += 1
    return " ".join(out)


def parse_duration(text):
    """'20 minutes', 'an hour and a half', 'half an hour', 'two and a half hours' -> seconds (or None)."""
    t = re.sub(r"\bish\b", "", words_to_digits(text)).strip()
    if re.fullmatch(r"\d+(\.\d+)?", t.strip()):
        return int(float(t) * 60) or None            # a bare number means minutes
    t = re.sub(r"\bhalf (?:an?|1|of an?) hour\b", "30 minutes", t)
    t = re.sub(r"\bhalf (?:a|1) minute\b", "30 seconds", t)
    t = re.sub(r"\b(?:a )?quarter (?:of )?(?:an?|1) hour\b", "15 minutes", t)
    t = re.sub(r"\b(?:a )?couple (?:of )?", "2 ", t)
    t = re.sub(r"\b(?:a )?few ", "3 ", t)
    t = re.sub(rf"\b(\d+(?:\.\d+)?) and a half {_UNITS}", lambda m: f"{float(m.group(1)) + 0.5} {m.group(2)}", t)
    t = re.sub(rf"\b(an?|\d+(?:\.\d+)?) {_UNITS} and a half\b",
               lambda m: f"{(1 if m.group(1) in ('a', 'an') else float(m.group(1))) + 0.5} {m.group(2)}", t)
    total = 0.0
    for num, unit in re.findall(rf"(\d+(?:\.\d+)?|\ban?)\s*{_UNITS}\b", t):
        n = 1.0 if num in ("a", "an") else float(num)
        total += n * (3600 if unit[0] == "h" else 60 if unit[0] == "m" else 1)
    for num, unit in re.findall(r"\b(\d+(?:\.\d+)?) ?([hms])\b", t):        # "90 s", "5 m"
        total += float(num) * {"h": 3600, "m": 60, "s": 1}[unit]
    return int(total) or None


def when_seconds(text):
    """'in 40 minutes', '2 hours', 'at 3:15 pm', '15:10' -> (seconds from now, spoken clock time) or (None, None)."""
    t = (text or "").strip().lower()
    if re.search(r"\d[:.]\d\d|\b(?:am|pm|a\.m\.?|p\.m\.?|o'?clock|noon|midnight)\b|^\s*at\b", t) and not \
            re.search(r"\b(?:min|mins|minutes|hours?|hrs?|seconds?)\b", t):
        return parse_clock(t)
    sec = parse_duration(re.sub(r"^\s*(?:in|after|about|around|roughly|another)\s+", "", t))
    if not sec:
        return None, None
    return sec, time.strftime("%-I:%M %p", time.localtime(time.time() + sec)).replace("AM", "a.m.").replace("PM", "p.m.")


def spoken_duration(sec):
    sec = int(round(sec))
    h, m, s = sec // 3600, sec % 3600 // 60, sec % 60
    parts = [f"{h} hour{'s' * (h != 1)}" if h else "", f"{m} minute{'s' * (m != 1)}" if m else "",
             f"{s} second{'s' * (s != 1)}" if s and not h else ""]
    return " ".join(p for p in parts if p) or "0 seconds"


@tool("timer", "Set a timer or reminder. label is what to remind about (empty for a plain timer).",
      duration="how long, e.g. '20 minutes'", label="what it is for")
def timer(app, duration="", label="", **_):
    sec = parse_duration(duration)
    if not sec:
        return fail("How long should the timer be?")
    tid = app.add_timer(sec, label)
    return ok(f"{spoken_duration(sec)}, starting now", undo=lambda: app.cancel_timer(tid))


def parse_clock(text):
    """'4:23', '4.23', '423', '5 pm', '7 in the morning', 'noon' -> seconds from now to the next such time."""
    t = str(text).lower().replace("a.m.", "am").replace("p.m.", "pm").replace("o'clock", "")
    if "noon" in t or "midday" in t:
        h, m, ap = 12, 0, "pm"
    elif "midnight" in t:
        h, m, ap = 12, 0, "am"
    else:
        mt = re.search(r"\b(\d{1,2})[:. ]?(\d{2})\s*(am|pm)?\b", t) or \
            re.search(r"\b(\d{1,2})()\s*(am|pm)?\b", t)
        if not mt:
            return None, None
        h, m, ap = int(mt.group(1)), int(mt.group(2) or 0), mt.group(3)
        if not ap:
            ap = ("am" if re.search(r"\b(morning)\b", t) else
                  "pm" if re.search(r"\b(afternoon|evening|tonight|night)\b", t) else None)
    if h > 23 or m > 59:
        return None, None
    now = time.localtime()
    cands = []
    for hour in ([h % 12 + (12 if ap == "pm" else 0)] if ap and h <= 12 else [h] if h > 12 else [h % 12, h % 12 + 12]):
        target = time.mktime((now.tm_year, now.tm_mon, now.tm_mday, hour, m, 0, 0, 0, -1))
        if target <= time.time() + 5:
            target += 86400
        cands.append(target)
    due = min(cands)
    return due - time.time(), time.strftime("%-I:%M %p", time.localtime(due)).replace("AM", "a.m.").replace("PM", "p.m.")


@tool("alarm", "Set an alarm or reminder for a clock time (e.g. 4:23, 7 am).", at="the time, as said",
      label="what it is for, if said")
def alarm(app, at="", label="", **_):
    sec, nice = parse_clock(at)
    if not sec:
        return fail("What time should the alarm be?")
    tid = app.add_timer(sec, label, kind="alarm", at=nice)
    day = "" if sec < 20 * 3600 and time.localtime(time.time() + sec).tm_mday == time.localtime().tm_mday else " tomorrow"
    return ok(f"{'Reminder' if label else 'Alarm'} set for {nice}{day}", undo=lambda: app.cancel_timer(tid))


@tool("later", "Do something LATER by itself, at a clock time or after a while: 'at 3:15 restart all my agents', "
      "'in 20 minutes turn the music down', 'at 7 tell the website agent to carry on'. Then it runs exactly as if the user had "
      "said it. (A plain reminder to HIM is alarm/timer, not this.)",
      request="what to do then, written so it stands on its own", at="clock time, if the user gave one",
      after="how long from now, if the user gave that instead")
def later(app, request="", at="", after="", **_):
    if not request:
        return fail("What should I do then?")
    if at:
        sec, nice = parse_clock(at)
    else:
        sec = parse_duration(after)
        nice = time.strftime("%-I:%M %p", time.localtime(time.time() + (sec or 0))).replace("AM", "a.m.").replace("PM", "p.m.")
    if not sec:
        return fail("When should I do that?")
    tid = app.add_timer(sec, request, kind="do", at=nice, request=request)
    day = "" if time.localtime(time.time() + sec).tm_mday == time.localtime().tm_mday else " tomorrow"
    return ok(f"Okay, at {nice}{day} I'll {request[:1].lower() + request[1:].rstrip('.')}.",
              undo=lambda: app.cancel_timer(tid))


@tool("ignore", "Do nothing and say nothing: for words that were not meant for you (the start of a dictation the user "
      "meant to type somewhere else, talking to someone in the room or on a call, a stray fragment) and for a plain "
      "acknowledgment ('okay', 'thanks', 'sounds good', 'amen') of something you or an agent just said that needs "
      "no answer.", why="a few words: why nothing is done")
def ignore(app, why="", **_):
    return {"ok": True, "say": "", "silent": True, "detail": f"Not acted on: {why}"}


@tool("checkin", "Start repeating spoken check-ins: every so often an agent looks at something and says how it is "
      "going (e.g. 'check on the build every 5 minutes'). You CAN do this.", task="what to check on, in their words",
      every="how often, e.g. '5 minutes'", duration="optional: how long to keep going, e.g. '2 hours'")
def checkin(app, task="", every="5 minutes", duration="", **_):
    sec = parse_duration(every) or 300
    sec = max(60, sec)
    task = (task or "").strip()
    if not task:
        return fail("What should I check on?")
    until = 0
    d = parse_duration(duration) if duration else None
    if d:
        until = time.time() + d
    app.cancel_timers(label="Check-in: " + task, kind="checkin")      # same check-in again = replace it
    tid = app.add_timer(sec, "Check-in: " + task, kind="checkin", every=sec, task=task, until=until)
    return ok(f"I'll check on {task} every {spoken_duration(sec)}" + (f" for {spoken_duration(d)}" if d else "")
              + f", starting in {spoken_duration(sec)}", undo=lambda: app.cancel_timer(tid))


@tool("sleep_after", "Put this PC to sleep when an upload (Google Drive, any site, rclone, Steam...) or other "
      "transfer on it finishes ('when my upload is done put the computer to sleep', 'sleep when the upload "
      "finishes'). It watches the network and looks at the screens, and sleeps only when it is really done (never "
      "if it failed). Their request is the go-ahead: it does not ask again. Cancel = timer_cancel kind 'sleepwatch'.",
      what="what to wait for, in their words, e.g. 'the Google Drive upload' (default 'the upload')",
      blank="true if they also want the screens blanked now ('blank my screens and sleep when the upload is done')")
def sleep_after(app, what="", blank=False, **_):
    what = re.sub(r"^(my|the|your|this|that)\s+", "", (what or "").strip(" .").strip(), flags=re.I) or "upload"
    what = "your " + what
    blank = blank in (True, "true", "yes", "on", 1)
    sleepwatch.start(app, what, blank=blank)
    if blank:
        blank_screens(app, "on")
    return ok(f"Okay. I'll watch {what} and put the PC to sleep once it's done"
              + (", and I'm blanking your screens now." if blank else ". I'm looking for it now."),
              undo=lambda: (sleepwatch.stop(app, "undone"), blank and blank_screens(app, "off")))


@tool("timer_cancel", "Cancel timers, alarms and check-ins (all, or the one matching label; kind 'checkin' for "
      "check-ins; kind 'sleepwatch' = don't sleep after the upload).", label="optional label")
def timer_cancel(app, label="", kind="", **_):
    if kind == "sleepwatch" or re.search(r"\bsleep|\bsuspend|upload", label or "", re.I):
        # "cancel the sleep", "don't put it to sleep after the upload"
        n = sleepwatch.stop(app, "cancelled")
        return ok("Okay, I won't put the PC to sleep." if n else "I wasn't going to put the PC to sleep")
    if re.search(r"check.?ins?\b", label or "", re.I):      # "stop the check-ins": every check-in, whatever its label
        label, kind = "", "checkin"
    n = app.cancel_timers(label, kind)
    return ok(f"Cancelled {n}" if n > 1 else "Cancelled" if n else "There are no timers or alarms set")


@tool("timer_list", "Say how long is left on the timers.")
def timer_list(app, **_):
    ts = app.list_timers()
    if not ts:
        return ok("No timers are running")
    return ok(". ".join((f"Alarm at {t['at']}" if t.get("kind") == "alarm" else
                         f"Check-in in {spoken_duration(max(0, t['due'] - time.time()))}" if t.get("kind") == "checkin" else
                         sleepwatch.describe(t) if t.get("kind") == "sleepwatch" else
                         f"{t['label'].replace('Back: ', '', 1)} checks back at {t.get('at')}" if t.get("kind") == "agent_back" else
                         f"{spoken_duration(max(0, t['due'] - time.time()))} left")
                        + (f" for {t['label']}" if t["label"] and t.get("kind") != "sleepwatch" else "") for t in ts))


# ---------------------------------------------------------------- last answer
@tool("type_last", "Type the last answer where the cursor is.")
def type_last(app, **_):
    text = app.last_answer()
    if not text:
        return fail("There's nothing to type yet")
    clean = text.encode("ascii", "ignore").decode()
    run([config.REAL_YDOTOOL, "type", "--key-delay", "3", "--escape=0", "--", clean], timeout=60)
    return ok("")


@tool("copy_last", "Copy the last answer to the clipboard.")
def copy_last(app, **_):
    text = app.last_answer()
    if not text:
        return fail("There's nothing to copy yet")
    try:
        subprocess.run(["wl-copy"], input=text, text=True, timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        r = run(["qdbus6", "org.kde.klipper", "/klipper", "org.kde.klipper.klipper.setClipboardContents", text])
        if r.returncode:
            return fail("I couldn't reach the clipboard")
    return ok("Copied")


def catalog():
    """Tool list for the language models."""
    lines = []
    for name, t in TOOLS.items():
        if t["desc"] == "internal" or name in ("confirm", "ask", "agent"):
            continue
        ps = ", ".join(f"{k} ({v})" for k, v in t["params"].items())
        lines.append(f"- {name}: {t['desc']}" + (f" Args: {ps}" if ps else ""))
    return "\n".join(lines)
