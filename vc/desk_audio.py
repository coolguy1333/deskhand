"""The user never hears an agent desk. Every new sound stream is checked: when its program runs on an agent desk
(its DISPLAY is one of the desks' :77-:88, or it was given the desks' silent output), the stream is MUTED and moved
to the silent output. Muting sticks to the stream, so it holds even when a mixer app moves the stream onto one of
its channels."""
import json
import os
import subprocess
import threading
import time

from . import config

SILENT = "vc_desk_silent"
MUTE_TOOL = os.path.join(config.ROOT, "bin", "vc-desk-mute")
DESK_DISPLAYS = {f":{76 + n}" for n in range(1, config.MAX_DESKS + 1)}
_done = set()


def _environ(pid):
    try:
        with open(f"/proc/{int(pid)}/environ", "rb") as f:
            raw = f.read()
    except (OSError, ValueError, TypeError):
        return {}
    out = {}
    for item in raw.split(b"\0"):
        k, _, v = item.partition(b"=")
        if k in (b"DISPLAY", b"PULSE_SINK"):
            out[k.decode()] = v.decode(errors="replace")
    return out


def from_desk(pid):
    e = _environ(pid)
    disp = e.get("DISPLAY", "").split(".")[0]
    return disp in DESK_DISPLAYS or e.get("PULSE_SINK") == SILENT


def _client_pids():
    try:
        r = subprocess.run(["pactl", "-f", "json", "list", "clients"], capture_output=True, text=True, timeout=5)
        return {str(c["index"]): (c.get("properties") or {}).get("application.process.id")
                for c in json.loads(r.stdout or "[]")}
    except (OSError, ValueError, subprocess.SubprocessError):
        return {}


def sweep():
    """Mute + move every stream from a desk. -> how many were handled now."""
    try:
        r = subprocess.run(["pactl", "-f", "json", "list", "sink-inputs"], capture_output=True, text=True, timeout=5)
        inputs = json.loads(r.stdout or "[]")
    except (OSError, ValueError, subprocess.SubprocessError):
        return 0
    clients = None
    n = 0
    for i in inputs:
        p = i.get("properties") or {}
        pid = p.get("application.process.id")
        if not pid:
            clients = clients if clients is not None else _client_pids()
            pid = clients.get(str(i.get("client")))
        if not pid or not from_desk(pid):
            continue
        idx = str(i["index"])
        if not i.get("mute"):
            subprocess.run(["pactl", "set-sink-input-mute", idx, "1"], capture_output=True, timeout=5)
            n += 1
        if idx not in _done:
            subprocess.run([MUTE_TOOL], capture_output=True, timeout=10)
            subprocess.run(["pactl", "move-sink-input", idx, SILENT], capture_output=True, timeout=5)
            _done.add(idx)
    return n


def watch():
    """(daemon thread) Sweep on every new or changed sound stream, and every 5 s as a backstop."""
    while True:
        try:
            sweep()
            p = subprocess.Popen(["pactl", "subscribe"], stdout=subprocess.PIPE, text=True)
            last = time.time()
            for line in p.stdout:
                if "sink-input" in line and ("'new'" in line or "'change'" in line):
                    sweep()
                    last = time.time()
                elif time.time() - last > 5:
                    sweep()
                    last = time.time()
            p.wait()
        except Exception:  # noqa: BLE001
            pass
        time.sleep(3)


def start():
    threading.Thread(target=watch, daemon=True, name="desk-audio").start()
    threading.Thread(target=_backstop, daemon=True, name="desk-audio-tick").start()


def _backstop():
    while True:
        time.sleep(5)
        try:
            sweep()
        except Exception:  # noqa: BLE001
            pass
