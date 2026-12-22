"""Sound control without Audio Mixer: plain PipeWire / PulseAudio through `pactl`.

Used by the volume, mute and volume_query tools when no Audio Mixer socket exists. Targets:
- nothing / "volume" / "master" / "speakers" / "headphones": the default output
- "mic" / "microphone": the default input
- a channel or app name ("music", "chat", "spotify", "firefox", "game"): every playing stream whose
  application name or program matches (APP_GROUPS turns the mixer's channel names into programs)
"""
import json
import re
import subprocess

MASTER = {"", "everything", "all", "volume", "master", "it", "sound", "audio", "system", "speaker", "speakers",
          "headphones", "headphone", "headset", "output"}
MIC = {"mic", "microphone", "my mic", "input"}
# channel words -> programs that usually play them (matched against application.name / process binary)
APP_GROUPS = {
    "music": ["spotify", "spotifast", "rhythmbox", "elisa", "strawberry", "clementine", "lollypop", "amarok", "mpv",
              "vlc", "audacious", "tidal", "deezer", "cider"],
    "chat": ["discord", "vesktop", "webcord", "teams", "zoom", "skype", "mumble", "teamspeak", "element", "slack",
             "signal", "telegram"],
    "browser": ["firefox", "chrom", "brave", "vivaldi", "opera", "edge", "librewolf", "zen"],
    "games": ["steam", "wine", "proton", "lutris", "heroic", "gamescope", ".exe"],
}
ALIASES = {"discord": "chat", "voice chat": "chat", "call": "chat", "song": "music", "songs": "music",
           "game": "games", "gaming": "games", "youtube": "browser", "video": "browser"}


def _run(*args):
    return subprocess.run(["pactl", *args], capture_output=True, text=True, timeout=5)


def available():
    try:
        return _run("info").returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _percent(text):
    m = re.search(r"(\d+)%", text or "")
    return int(m.group(1)) if m else 0


def _streams():
    try:
        r = _run("-f", "json", "list", "sink-inputs")
        items = json.loads(r.stdout or "[]")
    except (OSError, ValueError, subprocess.SubprocessError):
        return []
    out = []
    for i in items:
        p = i.get("properties") or {}
        name = " ".join(str(p.get(k) or "") for k in ("application.name", "application.process.binary",
                                                    "media.name")).lower()
        vols = list((i.get("volume") or {}).values())
        out.append({"id": i.get("index"), "name": name, "app": p.get("application.name") or "",
                    "vol": _percent(vols[0].get("value_percent")) if vols else 0, "mute": bool(i.get("mute"))})
    return out


def resolve(target):
    """-> (kind, ids, label, error); kind = sink | source | streams"""
    t = re.sub(r"^(the|my)\s+", "", (target or "").lower().strip())
    if t in MASTER:
        return "sink", ["@DEFAULT_SINK@"], "Volume", None
    if t in MIC:
        return "source", ["@DEFAULT_SOURCE@"], "Mic", None
    t = ALIASES.get(t, t)
    words = APP_GROUPS.get(t, [t])
    found = [s for s in _streams() if any(w in s["name"] for w in words)]
    if not found:
        return None, [], t, f"Nothing called {target} is playing right now"
    return "streams", found, t.capitalize() if t in APP_GROUPS else (found[0]["app"] or t), None


def level(kind, ids):
    """-> (volume 0-150, muted) of the first target"""
    if kind == "streams":
        return ids[0]["vol"], ids[0]["mute"]
    vol = _run(f"get-{kind}-volume", ids[0]).stdout
    mute = _run(f"get-{kind}-mute", ids[0]).stdout
    return _percent(vol), "yes" in mute.lower()


def set_volume(kind, ids, v):
    v = max(0, min(150, int(v)))
    for i in ids:
        r = _run("set-sink-input-volume", str(i["id"]), f"{v}%") if kind == "streams" else \
            _run(f"set-{kind}-volume", i, f"{v}%")
        if r.returncode:
            return r.stderr.strip() or "pactl failed"
    return None


def set_mute(kind, ids, m):
    for i in ids:
        r = _run("set-sink-input-mute", str(i["id"]), "1" if m else "0") if kind == "streams" else \
            _run(f"set-{kind}-mute", i, "1" if m else "0")
        if r.returncode:
            return r.stderr.strip() or "pactl failed"
    return None
