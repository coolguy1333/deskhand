"""OBS control over its built-in WebSocket server (obs-websocket v5), plus the voice tools that use it.

Going live (Twitch or whatever service OBS is set to) only happens after a spoken/panel yes. A friend's Discord
stream can be put into the recording/stream: popped out in Discord, captured as a PipeWire window capture, black
bars cropped, placed in a corner. Stdlib only (no websocket package needed). Turn on OBS's WebSocket server first
(Tools → WebSocket Server Settings); its password is read from OBS's own config, never stored here.
"""
import base64
import hashlib
import json
import os
import re
import socket
import struct
import subprocess
import threading
import time

from . import config
from .tools import fail, launch, ok, run, tool

OBS_DIR = os.path.expanduser("~/.config/obs-studio")
WS_CONF = os.path.join(OBS_DIR, "plugin_config", "obs-websocket", "config.json")


def _profile_dir():
    """The OBS profile in use (user.ini [Basic] ProfileDir; older OBS keeps it in global.ini)."""
    for ini in ("user.ini", "global.ini"):
        try:
            sect = ""
            for line in open(os.path.join(OBS_DIR, ini), encoding="utf-8", errors="replace"):
                line = line.strip()
                if line.startswith("["):
                    sect = line
                elif sect == "[Basic]" and line.startswith("ProfileDir="):
                    return line.split("=", 1)[1]
        except OSError:
            pass
    profiles = os.path.join(OBS_DIR, "basic", "profiles")
    names = sorted(os.listdir(profiles)) if os.path.isdir(profiles) else []
    return names[0] if names else "Untitled"


def service_file():
    return os.path.join(OBS_DIR, "basic", "profiles", _profile_dir(), "service.json")


FRIEND = "Discord stream"            # the OBS source that shows a friend's Discord stream
CAPTURE_KIND = "pipewire-screen-capture-source"
WINDOWS = "Windows for OBS"           # the OBS source of vc/obs_windows.py
OLD_FRIEND = os.environ.get("DESKHAND_OBS_OLD_SOURCE", "")   # optional: an existing capture to adopt and rename


class OBSError(Exception):
    pass


def ws_conf():
    return config.read_json(WS_CONF, {}) or {}


RUN_DIR = os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
LAUNCH_STAMP = os.path.join(RUN_DIR, "deskhand-obs-launched")
_launch_lock = threading.Lock()


def obs_running():
    """OBS is open, or one of our launches is still starting it ("start recording with X's stream" once launched
    OBS twice in the same second; the second copy lost the WebSocket port and nothing could control it)."""
    if run(["pgrep", "-x", "obs"]).returncode == 0:
        return True
    try:
        return time.time() - os.path.getmtime(LAUNCH_STAMP) < 20
    except OSError:
        return False


def launch_obs(args):
    """Start OBS once (args after "obs"). -> False when it is already open/starting."""
    with _launch_lock:
        if obs_running():
            return False
        hide_friend_in_config()
        with open(LAUNCH_STAMP, "w"):
            pass
        launch(["obs", *args])
        return True


class OBS:
    """Tiny obs-websocket v5 client: OBS().call("GetStreamStatus") -> responseData dict."""

    def __init__(self, host="127.0.0.1", port=None, password=None, timeout=5):
        c = ws_conf()
        self.port = int(port or c.get("server_port") or 4455)
        self.password = password if password is not None else c.get("server_password", "")
        self.timeout = timeout
        self.sock = None
        self.n = 0
        self._connect(host)

    # -- websocket framing (client frames are masked; server frames are not)
    def _connect(self, host):
        try:
            s = socket.create_connection((host, self.port), timeout=self.timeout)
        except OSError as e:
            raise OBSError(f"OBS's WebSocket server isn't answering on port {self.port}: {e}") from e
        s.settimeout(self.timeout)
        key = base64.b64encode(os.urandom(16)).decode()
        s.sendall((f"GET / HTTP/1.1\r\nHost: {host}:{self.port}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                   f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n"
                   "Sec-WebSocket-Protocol: obswebsocket.json\r\n\r\n").encode())
        head = b""
        while b"\r\n\r\n" not in head:
            chunk = s.recv(4096)
            if not chunk:
                raise OBSError("OBS closed the connection during the handshake")
            head += chunk
        if b" 101 " not in head.split(b"\r\n", 1)[0]:
            raise OBSError("OBS refused the WebSocket handshake")
        self.sock, self._buf = s, head.split(b"\r\n\r\n", 1)[1]
        hello = self._recv_json()
        ident = {"rpcVersion": 1, "eventSubscriptions": 0}
        auth = (hello.get("d") or {}).get("authentication")
        if auth:
            secret = base64.b64encode(hashlib.sha256((self.password + auth["salt"]).encode()).digest())
            ident["authentication"] = base64.b64encode(
                hashlib.sha256(secret + auth["challenge"].encode()).digest()).decode()
        self._send_json({"op": 1, "d": ident})
        msg = self._recv_json()
        if msg.get("op") != 2:
            raise OBSError("OBS didn't accept the login (wrong WebSocket password?)")

    def _read(self, n):
        while len(self._buf) < n:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise OBSError("OBS closed the connection")
            self._buf += chunk
        out, self._buf = self._buf[:n], self._buf[n:]
        return out

    def _recv_frame(self):
        b1, b2 = self._read(2)
        op, ln = b1 & 0x0F, b2 & 0x7F
        if ln == 126:
            ln = struct.unpack(">H", self._read(2))[0]
        elif ln == 127:
            ln = struct.unpack(">Q", self._read(8))[0]
        mask = self._read(4) if b2 & 0x80 else None
        data = self._read(ln)
        if mask:
            data = bytes(c ^ mask[i % 4] for i, c in enumerate(data))
        return b1 & 0x80, op, data

    def _recv_json(self):
        parts = []
        while True:
            fin, op, data = self._recv_frame()
            if op == 8:
                raise OBSError("OBS closed the connection: " + data[2:].decode(errors="replace"))
            if op == 9:                                    # ping -> pong
                self._send(data, 0xA)
                continue
            if op in (0, 1, 2):
                parts.append(data)
                if fin:
                    return json.loads(b"".join(parts).decode())

    def _send(self, payload, op=0x1):
        mask = os.urandom(4)
        n = len(payload)
        head = bytes([0x80 | op])
        if n < 126:
            head += bytes([0x80 | n])
        elif n < 65536:
            head += bytes([0x80 | 126]) + struct.pack(">H", n)
        else:
            head += bytes([0x80 | 127]) + struct.pack(">Q", n)
        self.sock.sendall(head + mask + bytes(c ^ mask[i % 4] for i, c in enumerate(payload)))

    def _send_json(self, obj):
        self._send(json.dumps(obj).encode())

    def call(self, req, data=None):
        self.n += 1
        rid = str(self.n)
        msg = {"op": 6, "d": {"requestType": req, "requestId": rid}}
        if data:
            msg["d"]["requestData"] = data
        self._send_json(msg)
        while True:
            m = self._recv_json()
            if m.get("op") == 7 and m["d"].get("requestId") == rid:
                st = m["d"].get("requestStatus", {})
                if not st.get("result"):
                    raise OBSError(f"{req} failed: {st.get('comment') or st.get('code')}")
                return m["d"].get("responseData") or {}

    def call_on_frame(self, req, data=None):
        """Like call(), but OBS runs it on its graphics thread (a SERIAL_FRAME batch). Needed for anything that
        makes a PipeWire capture ask the desktop. A plain request runs on a Qt pool thread, GDBus then waits for the
        portal's answer on that thread's own event loop, which nobody runs, so the share box NEVER opened while OBS
        was running (only at its start). On the graphics thread the answer goes to the main loop and the box opens."""
        self.n += 1
        rid = str(self.n)
        self._send_json({"op": 8, "d": {"requestId": rid, "haltOnFailure": True, "executionType": 1,
                                        "requests": [{"requestType": req, "requestData": data or {}}]}})
        while True:
            m = self._recv_json()
            if m.get("op") == 9 and m["d"].get("requestId") == rid:
                res = (m["d"].get("results") or [{}])[0]
                st = res.get("requestStatus", {})
                if not st.get("result"):
                    raise OBSError(f"{req} failed: {st.get('comment') or st.get('code')}")
                return res.get("responseData") or {}

    def close(self):
        try:
            self._send(b"\x03\xe8", 0x8)
            self.sock.close()
        except OSError:
            pass

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()


# ---------------------------------------------------------------------------------------------- helpers
def connect(start=False, wait=None):
    """-> OBS client. start=True opens OBS (minimised to tray, no recording) when it is closed.
    OBS can take ~30 s to open its WebSocket (browser sources), so waiting after a start is 60 s, not 25:
    "start recording with X's stream" failed with "couldn't reach OBS" because the recording had just launched it."""
    wait = wait if wait is not None else (60 if start else 25)
    if not ws_conf().get("server_enabled"):
        raise OBSError("OBS's WebSocket server is turned off (Tools → WebSocket Server Settings)")
    if not obs_running():
        if not start:
            raise OBSError("OBS isn't running")
        launch_obs(["--minimize-to-tray", "--disable-shutdown-check"])
    end = time.time() + wait
    while True:
        try:
            return OBS()
        except OBSError:
            if time.time() > end:
                raise
            time.sleep(0.7)


def current_scene(o):
    return o.call("GetCurrentProgramScene")["currentProgramSceneName"]


def find_item(o, scene, name):
    for it in o.call("GetSceneItemList", {"sceneName": scene})["sceneItems"]:
        if name and it["sourceName"] == name:
            return it
    return None


def find_items(o, scene, names):
    """Every scene item that shows one of these sources."""
    return [it for it in o.call("GetSceneItemList", {"sceneName": scene})["sceneItems"] if it["sourceName"] in names]


def set_shown(o, scene, item, on):
    o.call("SetSceneItemEnabled", {"sceneName": scene, "sceneItemId": item, "sceneItemEnabled": bool(on)})


def _scene_file():
    """The saved scene collection OBS opens with."""
    try:
        with open(os.path.join(OBS_DIR, "user.ini")) as f:
            ini = f.read()
    except OSError:
        ini = ""
    m = re.search(r"^SceneCollectionFile=(.+)$", ini, re.M)
    name = m.group(1).strip() if m else "Untitled.json"
    return os.path.join(OBS_DIR, "basic", "scenes", name if name.endswith(".json") else name + ".json")


def _edit_scene_file(change):
    """OBS closed: load the saved scene collection, change(d) -> True if changed, write it back atomically."""
    path = _scene_file()
    try:
        with open(path) as f:
            d = json.load(f)
    except (OSError, ValueError):
        return False
    if not change(d):
        return False
    with open(path + ".deskhand-tmp", "w") as f:
        json.dump(d, f, indent=4)
    if run(["pgrep", "-x", "obs"]).returncode == 0:             # opened this very second: leave its file alone
        os.unlink(path + ".deskhand-tmp")
        return False
    os.replace(path + ".deskhand-tmp", path)
    return True


def hide_friend_in_config():
    """OBS closed (pgrep, not obs_running: that also counts a launch still starting): mark the Discord-stream capture
    hidden in the saved scene collection, so OBS never opens showing whatever window it last captured (it once
    opened recording the WHOLE Discord window). The windows of vc/obs_windows.py are taken out: left in, OBS would ask
    for their window at every start."""
    if run(["pgrep", "-x", "obs"]).returncode == 0:
        return False

    def change(d):
        ours = (WINDOWS, WINDOWS + " (new)")
        left = [x for x in d.get("sources", []) if x.get("name") not in ours]
        changed = len(left) != len(d.get("sources", []))
        d["sources"] = left
        for src in left:
            if src.get("id") != "scene":
                continue
            items = src.get("settings", {}).get("items", [])
            if any(it.get("name") in ours for it in items):
                src["settings"]["items"] = [it for it in items if it.get("name") not in ours]
                changed = True
            for it in src.get("settings", {}).get("items", []):
                if it.get("name") and it.get("name") in (FRIEND, OLD_FRIEND) and it.get("visible"):
                    it["visible"] = False
                    changed = True
        return changed
    return _edit_scene_file(change)


def hide_stale_friend(o):
    """OBS open: hide the Discord-stream capture unless a Discord pop-out exists for it to show."""
    try:
        if popouts(discord_windows()):
            return False
    except Exception:  # noqa: BLE001  (KWin unreachable: hiding is the safe side)
        pass
    changed = False
    for scene in [x["sceneName"] for x in o.call("GetSceneList")["scenes"]]:
        for name in (FRIEND, OLD_FRIEND):
            it = find_item(o, scene, name)
            if it and it["sceneItemEnabled"]:
                o.call("SetSceneItemEnabled", {"sceneName": scene, "sceneItemId": it["sceneItemId"],
                                               "sceneItemEnabled": False})
                changed = True
    return changed


def has_stream_key():
    s = (config.read_json(service_file(), {}) or {}).get("settings", {})
    return bool(s.get("key")), s.get("service") or "the stream service"


def friend_source(o, scene):
    """-> scene item of the Discord-stream capture, creating it (window capture) if there is none."""
    names = {i["inputName"] for i in o.call("GetInputList")["inputs"]}
    if OLD_FRIEND and FRIEND not in names and OLD_FRIEND in names:
        o.call("SetInputName", {"inputName": OLD_FRIEND, "newInputName": FRIEND})
        names.add(FRIEND)
    it = find_item(o, scene, FRIEND)
    if it:
        return it, False
    if FRIEND in names:                                   # exists in another scene: add a reference here
        sid = o.call("CreateSceneItem", {"sceneName": scene, "sourceName": FRIEND, "sceneItemEnabled": False})
        return {"sceneItemId": sid["sceneItemId"], "sceneItemEnabled": False}, False
    # brand new: PipeWire window capture; the desktop's "pick a window" box opens on their screen
    r = o.call("CreateInput", {"sceneName": scene, "inputName": FRIEND, "inputKind": "pipewire-screen-capture-source",
                               "inputSettings": {}, "sceneItemEnabled": False})
    v = o.call("GetVideoSettings")
    o.call("SetSceneItemTransform", {"sceneName": scene, "sceneItemId": r["sceneItemId"], "sceneItemTransform": {
        "boundsType": "OBS_BOUNDS_SCALE_INNER", "boundsWidth": v["baseWidth"], "boundsHeight": v["baseHeight"],
        "positionX": 0, "positionY": 0}})
    return {"sceneItemId": r["sceneItemId"], "sceneItemEnabled": False}, True


def status():
    with connect() as o:
        s, r = o.call("GetStreamStatus"), o.call("GetRecordStatus")
        scene = current_scene(o)
        it = find_item(o, scene, FRIEND) or (OLD_FRIEND and find_item(o, scene, OLD_FRIEND))
        return {"streaming": s["outputActive"], "stream_time": s.get("outputTimecode"),
                "recording": r["outputActive"], "record_time": r.get("outputTimecode"), "scene": scene,
                "discord_stream_shown": bool(it and it["sceneItemEnabled"])}


def _err(e, what):
    return fail(f"I couldn't {what}", str(e))


def _do_go_live():
    try:
        with connect(start=True) as o:
            if o.call("GetStreamStatus")["outputActive"]:
                return ok("You're already live")
            o.call("StartStream")
            service = has_stream_key()[1]
            for _ in range(20):                             # wait until the service accepts it (or give up after ~10 s)
                time.sleep(0.5)
                if o.call("GetStreamStatus")["outputActive"]:
                    return ok(f"You're live on {service}")
            return fail("OBS tried to go live but the stream didn't connect", "Check OBS for an error message.")
    except OBSError as e:
        return _err(e, "start the stream")


# ---------------------------------------------------------------------------------------------- voice tools
@tool("obs_stream", "Go live (Twitch or whatever OBS streams to) with OBS (start), end the stream (stop), or say whether the user is live (status). "
      "Starting ALWAYS asks them yes or no first; never start a stream any other way.", action="start | stop | status")
def obs_stream(app, action="start", **_):
    action = (action or "start").lower()
    if action == "status":
        if not obs_running():
            return ok("OBS isn't open, so you're not live")
        try:
            st = status()
        except OBSError as e:
            return _err(e, "check OBS")
        bits = ["You're live" + (f", {st['stream_time'].split('.')[0]} in" if st["streaming"] else "")
                if st["streaming"] else "You're not live"]
        bits.append("recording" if st["recording"] else "not recording")
        return ok(", ".join(bits) + ".")
    if action == "stop":
        if not obs_running():
            return ok("OBS isn't open, so you're not live")
        try:
            with connect() as o:
                if not o.call("GetStreamStatus")["outputActive"]:
                    return ok("You weren't live")
                o.call("StopStream")
            return ok("Stream ended")
        except OBSError as e:
            return _err(e, "stop the stream")
    has_key, service = has_stream_key()
    if not has_key:
        return fail(f"OBS has no stream key for {service}", "Add it in OBS → Settings → Stream first.")
    if obs_running():
        try:
            with connect() as o:
                if o.call("GetStreamStatus")["outputActive"]:
                    return ok("You're already live")
        except OBSError as e:
            return _err(e, "reach OBS")

    def yes():
        res = _do_go_live()
        return res

    def no():
        return ok("Okay, not going live")
    app.loop.call_soon_threadsafe(lambda: app.ask_user(
        "obs_stream", f"Go live on {service} now? Yes or no.", yes, no,
        detail="Everything in your OBS scene goes public: your screen, mic and anything shown on it."))
    return {"ok": True, "say": "", "silent": True, "detail": "Asked them yes or no before going live"}


# ---------------------------------------------------------------------------------------------- Discord stream
# pop the stream out in Discord by itself, crop the black bars off, and put it in a corner:
# top left by default, about a third of the screen ("not much any bigger"); another corner/size when the user says so.
VC_DRIVE = os.path.join(config.ROOT, "bin", "vc-drive")
VC_SCREEN = os.path.join(config.ROOT, "bin", "vc-screen")
DISCORD_CLASSES = ("vesktop", "discord", "equibop", "webcord", "armcord")
CORNERS = {"top left": 5, "top right": 6, "bottom left": 9, "bottom right": 10,   # OBS alignment bits
           "top middle": 4, "bottom middle": 8, "middle left": 1, "middle right": 2, "middle": 0}
SPOTS = ("top left", "top right", "bottom left", "bottom right")   # where something goes when no place is named
_adding = threading.Lock()          # one add at a time (it may wait for the user to pick a window)
MARGIN = 20


def parse_corner(s):
    """'the bottom right corner' / 'top middle' / 'left side' -> a key of CORNERS (default top left)."""
    s = re.sub(r"[^a-z ]", " ", (s or "").lower())
    v = "bottom" if re.search(r"\b(bottom|lower|down)\b", s) else "top" if re.search(r"\b(top|upper|up)\b", s) else ""
    h = "right" if re.search(r"\bright\b", s) else "left" if re.search(r"\bleft\b", s) else ""
    if re.search(r"\b(middle|center|centre|centered|side)\b", s):
        return f"{v} middle" if v and not h else f"middle {h}" if h and not v else f"{v} {h}" if v else "middle"
    return f"{v or 'top'} {h or 'left'}"


def parse_size(s):
    """'third' / 'quarter' / 'half' / '40%' / '0.3' -> fraction of the canvas width (default 1/3)."""
    s = (s or "").lower().strip()
    words = {"third": 1 / 3, "quarter": 0.25, "fourth": 0.25, "fifth": 0.2, "half": 0.5, "small": 0.25,
             "smaller": 0.25, "big": 0.4, "bigger": 0.4, "large": 0.4}
    for w, f in words.items():
        if w in s:
            return f
    m = re.search(r"(\d+(?:\.\d+)?)\s*(%|percent)?", s)
    if m:
        f = float(m.group(1))
        f = f / 100 if (m.group(2) or f > 1) else f
        if 0.05 <= f <= 1:
            return f
    return 1 / 3


def discord_windows():
    """-> [{"id", "cls", "caption", "w", "h"}] normal Discord/Vesktop windows, bottom to top."""
    from . import kwinbus
    js = ("for (const w of workspace.stackingOrder) { if (!w.normalWindow) continue; "
          "out(JSON.stringify({id: String(w.internalId), cls: String(w.resourceClass), caption: String(w.caption), "
          "w: w.frameGeometry.width, h: w.frameGeometry.height, min: w.minimized})); }")
    out = []
    for line in kwinbus.script(js):
        try:
            d = json.loads(line)
        except ValueError:
            continue
        if d["cls"].lower() in DISCORD_CLASSES:
            out.append(d)
    return out


def popouts(wins):
    """Pop-out windows = every Discord window but the main one. The main one's title is "Discord | #channel |
    Server" (a pop-out's title has no " | "); with no such title, the biggest window is the main one."""
    if len(wins) < 2:
        return []
    main = [w for w in wins if " | " in w["caption"]] or [max(wins, key=lambda w: w["w"] * w["h"])]
    return [w for w in wins if w not in main and not w.get("min")]


def _screen_of(cls_words):
    """Which of their screens (left/main/touch) a window is on, from vc-screen's window list."""
    r = run([VC_SCREEN, "windows"], timeout=10)
    for line in r.stdout.splitlines():
        if any(f"[{c}]" in line.lower() for c in cls_words):
            m = re.search(r"— (left|main|touch) at", line)
            if m:
                return m.group(1)
    return "all"


def _drive(goal, screen, steps=30, timeout=150):
    r = run([VC_DRIVE, "--screen", screen, "--steps", str(steps), goal], timeout=timeout)
    last = [ln for ln in r.stdout.splitlines() if re.match(r"(DONE|NEEDS_USER|STUCK|STOPPED)", ln)]
    return r.returncode, (last[-1] if last else r.stdout[-300:])


def screenshot(o, name, width=None):
    """-> numpy RGB array of the source by itself (no scene crop)."""
    import io

    import numpy as np
    from PIL import Image
    d = {"sourceName": name, "imageFormat": "png"}
    if width:
        d["imageWidth"] = int(width)
    data = o.call("GetSourceScreenshot", d)["imageData"].split(",", 1)[1]
    return np.asarray(Image.open(io.BytesIO(base64.b64decode(data))).convert("RGB")).astype(np.int16)


def bars(frames, tol=1, need=0.995, max_cut=0.48, edge=3):
    """Bars around the picture -> (left, top, right, bottom) in pixels.

    a bar is ONE exact colour (Discord draws it as solid pixels), while video is never perfectly
    one colour over a whole row, even in a dark scene. So: the bar colour is the colour the corners share; an edge
    row/column is a bar only if nearly every pixel is exactly that colour (tol 1 for rounding) in EVERY frame (a
    scene that fades to black for one frame is not cut). Then up to `edge` more lines of the blended seam between
    bar and picture are trimmed. frames: one RGB array or a list of same-size arrays."""
    import numpy as np
    if not isinstance(frames, (list, tuple)):
        frames = [frames]
    h, w, _ = frames[0].shape
    if h < 8 or w < 8:
        return 0, 0, 0, 0
    first = frames[0]
    corners = [tuple(first[y, x]) for y, x in ((0, 0), (0, w - 1), (h - 1, 0), (h - 1, w - 1))]
    ref = np.array(max(set(corners), key=corners.count), np.int16)
    if not all((np.abs(f[y, x] - ref) <= tol).all() for f in frames
               for y, x in ((0, 0), (0, w - 1), (h - 1, 0), (h - 1, w - 1)) if tuple(first[y, x]) == tuple(ref)):
        return 0, 0, 0, 0

    def is_bar(line_of):
        return all((np.abs(line_of(f) - ref).max(axis=-1) <= tol).mean() >= need for f in frames)

    def dist(f, line):
        return float(np.abs(line(f) - ref).max(axis=-1).mean())

    def run(n, max_n, line):
        i = 0
        while i < max_n * max_cut and is_bar(lambda f: line(f, i)):
            i += 1
        j = 0                                              # blended seam: a line clearly "between" bar and picture
        while i and j < edge and i + 1 < max_n * max_cut and all(
                dist(f, lambda g: line(g, i)) < 0.6 * dist(f, lambda g: line(g, i + 1)) for f in frames):
            i, j = i + 1, j + 1
        return i

    top = run(0, h, lambda f, i: f[i])
    bottom = run(0, h, lambda f, i: f[h - 1 - i])
    t2, b2 = top, h - bottom

    left = run(0, w, lambda f, i: f[t2:b2, i])
    right = run(0, w, lambda f, i: f[t2:b2, w - 1 - i])
    return left, top, right, bottom


def place(o, scene, item_id, corner="top left", size=1 / 3, crop=True):
    """Crop the bars off the Discord stream and put it in a corner at size x the canvas. -> (crop, box) or raises."""
    v = o.call("GetVideoSettings")
    cw, ch = v["baseWidth"], v["baseHeight"]
    tr = o.call("GetSceneItemTransform", {"sceneName": scene, "sceneItemId": item_id})["sceneItemTransform"]
    sw, sh = tr.get("sourceWidth") or 0, tr.get("sourceHeight") or 0
    cut = (tr.get("cropLeft", 0), tr.get("cropTop", 0), tr.get("cropRight", 0), tr.get("cropBottom", 0))
    try:
        import numpy  # noqa: F401  (finding the bars needs it; without it the stream is placed uncropped)
    except ImportError:
        crop = False
    if crop and sw and sh:
        frames = []                                    # full size (shrinking blurs the edge), 3 frames 0.4 s apart
        for i in range(3):
            if i:
                time.sleep(0.4)
            frames.append(screenshot(o, FRIEND))
        frames = [f for f in frames if f.shape == frames[0].shape]
        l, t, r, b = bars(frames)
        sx, sy = sw / frames[0].shape[1], sh / frames[0].shape[0]
        cut = (round(l * sx), round(t * sy), round(r * sx), round(b * sy))
    corner = corner if corner in CORNERS else "top left"
    bw, bh = round(cw * size), round(ch * size)
    x = MARGIN if "left" in corner else cw - MARGIN if "right" in corner else cw / 2
    y = MARGIN if "top" in corner else ch - MARGIN if "bottom" in corner else ch / 2
    o.call("SetSceneItemTransform", {"sceneName": scene, "sceneItemId": item_id, "sceneItemTransform": {
        "cropLeft": cut[0], "cropTop": cut[1], "cropRight": cut[2], "cropBottom": cut[3],
        "boundsType": "OBS_BOUNDS_SCALE_INNER", "boundsWidth": bw, "boundsHeight": bh,
        "boundsAlignment": CORNERS[corner], "alignment": CORNERS[corner],
        "positionX": x, "positionY": y, "rotation": 0}})
    return cut, (corner, bw, bh)


def active_window():
    """-> internalId of the window the user is in now (or "")."""
    from . import kwinbus
    try:
        out = kwinbus.script("const a = workspace.activeWindow; out(a ? String(a.internalId) : '');")
    except Exception:  # noqa: BLE001
        return ""
    return out[0] if out else ""


def tuck_away(win_id, back_to="", size=None):
    """Keep a captured window BEHIND the user's windows (it must never sit in front of their stuff) and give focus back
    to the window they were in. Not minimised: a minimised window stops drawing, so OBS would freeze.
    size (w, h): one of our own hidden windows: that exact size (KWin first cuts a new window down to the screen; the part
    past the edge is captured like the rest), and out of the taskbar. -> True when KWin found the window."""
    from . import kwinbus
    js = ("let hit = false; for (const w of workspace.windowList()) { const id = String(w.internalId); "
          "if (id === %r) { w.keepAbove = false; w.keepBelow = true; hit = true; const g = w.frameGeometry, s = %s; "
          "if (s) w.skipTaskbar = w.skipSwitcher = w.skipPager = true; if (s && (g.width !== s[0] || g.height !== s[1])) "
          "w.frameGeometry = {x: g.x, y: g.y, width: s[0], height: s[1]}; } } "
          "for (const w of workspace.windowList()) { if (String(w.internalId) === %r && !w.minimized) "
          "{ workspace.activeWindow = w; } } out(hit ? 'ok' : 'none');"
          % (win_id, json.dumps(size), back_to))
    try:
        return kwinbus.script(js) == ["ok"]
    except Exception:  # noqa: BLE001
        return False


def pickable(win_id, on=True):
    """The share picker only lists taskbar windows: show our hidden window to it while OBS picks (on=True),
    then hide it from the taskbar/switcher again. """
    from . import kwinbus
    v = "false" if on else "true"
    try:
        kwinbus.script("for (const w of workspace.windowList()) if (String(w.internalId) === %r) "
                       "{ w.skipTaskbar = %s; w.skipSwitcher = %s; w.skipPager = %s; }" % (win_id, v, v, v))
    except Exception:  # noqa: BLE001
        pass


def tuck_away_focus(back_to):
    """Only the second half of tuck_away: focus back to the window the user was in."""
    tuck_away("", back_to)


def norm(s):
    return re.sub(r"[\W_]+", "", (s or "").lower())


def match_name(who, names):
    """How well what the user said fits one of these names: 4 same, 3 starts with, 2 contains, 0 no."""
    w, best = norm(who), 0
    for n in map(norm, names):
        if w and n:
            best = max(best, 4 if n == w else 3 if n.startswith(w) or w.startswith(n) else 2 if w in n or n in w else 0)
    return best


def size_words(f):
    for v, w in ((1 / 3, "a third"), (0.25, "a quarter"), (0.5, "half"), (0.2, "a fifth"), (0.4, "two fifths")):
        if abs(f - v) < 0.004:
            return w
    return f"{round(f * 100)} percent"


def and_list(xs):
    xs = [str(x) for x in xs]
    return " and ".join(xs) if len(xs) < 3 else ", ".join(xs[:-1]) + " and " + xs[-1]


def free_corner(taken):
    return next((c for c in SPOTS if c not in taken), "middle")


def _park(o, scene, item):
    """Enabled but far off the canvas: PipeWire only sends pictures to a source that is being shown."""
    cw = o.call("GetVideoSettings")["baseWidth"]
    o.call("SetSceneItemTransform", {"sceneName": scene, "sceneItemId": item,
                                     "sceneItemTransform": {"positionX": cw * 4, "positionY": 0}})
    set_shown(o, scene, item, True)


def _wait_for_pick(app, win, theirs):
    pickable(win["id"], True)
    app.say(f"In the share box, pick the window called {win['caption']} and leave the "
            "don't-ask-again box ticked. That's needed just this once.")
    end = time.time() + 180
    while share_dialog_open() and time.time() < end:
        time.sleep(0.5)
    pickable(win["id"], False)
    tuck_away(win["id"], theirs)
    return not share_dialog_open()


def friend_corner(o, scene):
    """Where the friend's stream is, or None when it isn't showing."""
    it = find_item(o, scene, FRIEND)
    if not it or not it["sceneItemEnabled"]:
        return None
    tr = o.call("GetSceneItemTransform", {"sceneName": scene, "sceneItemId": it["sceneItemId"]})["sceneItemTransform"]
    return {v: k for k, v in CORNERS.items()}.get(tr.get("alignment"))


def share_dialog_open():
    """Is the desktop portal's "choose what to share" box open?"""
    from . import kwinbus
    try:
        return bool(kwinbus.script("for (const w of workspace.stackingOrder) "
                                   "if (/portal/i.test(w.resourceClass) && /Shar/i.test(w.caption)) out('y');"))
    except Exception:  # noqa: BLE001
        return False


def restart_for_pick():
    """Close OBS (not recording), forget the Discord-stream window choice, start it: the share box opens.
    OBS's "Reload" button on a PipeWire capture only reconnects PipeWire and never asks the portal again, and KDE
    does not restore WINDOW captures across OBS starts, so a fresh start is the only way to get the share box."""
    run(["pkill", "-TERM", "-x", "obs"])
    for _ in range(40):
        if run(["pgrep", "-x", "obs"]).returncode != 0:
            break
        time.sleep(0.5)

    def change(d):
        hit = False
        for src in d.get("sources", []):
            if src.get("name") == FRIEND:
                src.setdefault("settings", {})["RestoreToken"] = ""
                hit = True
        return hit
    _edit_scene_file(change)
    o = connect(start=True)
    for _ in range(20):
        if share_dialog_open():
            break
        time.sleep(0.5)
    return o


def _source_matches(o, scene, item_id, win, others=()):
    """Does the capture show that window? (same shape, give or take its title bar). Also False when the capture is
    closer in size to another Discord window (the main one): that showed ALL of Discord in the corner."""
    tr = o.call("GetSceneItemTransform", {"sceneName": scene, "sceneItemId": item_id})["sceneItemTransform"]
    sw, sh = tr.get("sourceWidth") or 0, tr.get("sourceHeight") or 0
    if not (sw and sh and win and win["w"] and win["h"]):
        return False
    off = lambda w: abs(sw - w["w"]) + abs(sh - w["h"])          # noqa: E731
    if any(w["id"] != win["id"] and w["w"] and off(w) < off(win) for w in others):
        return False
    return abs(sw / sh - win["w"] / win["h"]) / (win["w"] / win["h"]) < 0.06


def _bring_in_then_record(app, who, corner, size, scene, action):
    """Recording WITH the stream: set the stream up first (that may restart OBS for the window pick,
    which can't happen mid-recording), then start recording whatever happened, and say so."""
    try:
        _bring_in(app, who, corner, size, scene, action)
    finally:
        r = record("start")
        app.say((r or {}).get("say") or "I couldn't start the recording")


def _bring_in(app, *a):
    with _adding:
        _bring_in_one(app, *a)


def _bring_in_one(app, who, corner, size, scene, action):
    """Pop out -> capture -> crop -> corner. Runs in its own thread; speaks how it went."""
    whose = f"{who}'s stream" if who else "the stream"
    say = lambda s: app.say(s)                                     # noqa: E731
    try:
        wins = discord_windows()
    except Exception:  # noqa: BLE001
        wins = []
    if not wins:
        return say("Discord isn't open, so I can't get the stream.")
    theirs = active_window()                               # give focus back here when done
    pops = popouts(wins)
    if not pops:
        goal = (f"In Discord (the {wins[0]['cls'].title()} app), pop {whose} (a screen share / Go Live stream) out "
                "into its own window. If it is not being watched yet, click "
                + (f"{who}'s" if who else "the") + " stream (the LIVE badge next to their name in the voice "
                "channel) and press Watch Stream first. Then move the pointer over the stream and click the Pop Out "
                "button in its controls (a box with an arrow, near full screen). Do nothing else: do not join, leave "
                "or mute anything and do not type. Done when the stream shows in a separate pop-out window.")
        code, last = _drive(goal, _screen_of(DISCORD_CLASSES))
        pops = popouts(discord_windows())
        if not pops:
            return say(f"I couldn't pop {whose} out of Discord. Is someone streaming in your call? "
                       + (last.split(":", 1)[-1].strip()[:160] if code else ""))
    win = pops[-1]
    tuck_away(win["id"], theirs)
    o = connect(start=True)
    try:
        it, new = friend_source(o, scene)
        iid = it["sceneItemId"]
        cw = o.call("GetVideoSettings")["baseWidth"]       # park it off the canvas while checking which window
        park = {"sceneName": scene, "sceneItemId": iid,    # it shows (place() moves it in)
                "sceneItemTransform": {"positionX": cw * 4, "positionY": 0}}
        o.call("SetSceneItemTransform", park)
        o.call("SetSceneItemEnabled", {"sceneName": scene, "sceneItemId": iid, "sceneItemEnabled": True})
        time.sleep(2.5)                                    # the capture restarts from its saved window choice
        if new or action == "pick" or not _source_matches(o, scene, iid, win, discord_windows()):
            # The share box only opens when OBS starts (see restart_for_pick), and the user picks the window
            # themselves: a click helper waited forever while they were busy, and the main Discord window is easy
            # to pick by mistake, so the result is checked below.
            if not share_dialog_open():
                if o.call("GetRecordStatus")["outputActive"] or o.call("GetStreamStatus")["outputActive"]:
                    o.call("SetSceneItemEnabled", {"sceneName": scene, "sceneItemId": iid, "sceneItemEnabled": False})
                    return say(f"OBS needs a fresh start to pick {whose}, and it's recording or live right now. "
                               "Stop it first, then ask again.")
                o.close()
                o = restart_for_pick()
                scene = current_scene(o)
                iid = friend_source(o, scene)[0]["sceneItemId"]
                park.update(sceneName=scene, sceneItemId=iid)
            say(f"In the share box, pick the window called {win['caption']}, not the main Discord window.")
            end = time.time() + 180
            while share_dialog_open() and time.time() < end:
                time.sleep(1)
            tuck_away(win["id"], theirs)
            o.call("SetSceneItemTransform", park)
            o.call("SetSceneItemEnabled", {"sceneName": scene, "sceneItemId": iid, "sceneItemEnabled": True})
            time.sleep(2.0)
            if not _source_matches(o, scene, iid, win, discord_windows()):
                o.call("SetSceneItemEnabled", {"sceneName": scene, "sceneItemId": iid, "sceneItemEnabled": False})
                return say(f"That wasn't the {win['caption']} window, so I hid it. Say add the Discord stream again "
                           "to pick once more.")
        time.sleep(1.0)                                    # Discord's hover controls fade before measuring bars
        cut, (c, bw, _) = place(o, scene, iid, corner, size)
        rec = o.call("GetRecordStatus")["outputActive"]
        live = o.call("GetStreamStatus")["outputActive"]
        where = " and ".join(w for w, on in (("the stream", live), ("your recording", rec)) if on)
        frac = {1 / 3: "a third", 0.25: "a quarter", 0.5: "half", 0.2: "a fifth", 0.4: "two fifths"}.get(
            size, f"{round(size * 100)} percent")
        say(f"{whose[0].upper() + whose[1:]} is in {where or 'OBS (not recording yet)'}, {c}, {frac} of the "
            "screen" + (", black bars cropped" if any(cut) else "") + ".")
    except OBSError as e:
        say(f"OBS got stuck adding {whose}: {e}")
    finally:
        o.close()


@tool("obs_discord_stream", "A friend's Discord stream (screen share) in their OBS recording/stream. add = pops the "
      "stream out in Discord by itself, captures that window, crops the black bars and puts it in a corner (default "
      "top left, a third of the screen); pick = choose the window again (wrong window/black); move = another corner "
      "or size without re-adding ('move it to the bottom right', 'make it a quarter'); fit = crop the bars again; "
      "remove = take it out. Don't use agent for these.",
      action="add | pick | move | fit | remove", who="optional friend's name",
      corner="top left | top right | bottom left | bottom right (only if the user said)",
      size="optional: third (default) | quarter | half | a percent of the screen width")
def obs_discord_stream(app, action="add", who="", corner="", size="", record=False, **_):
    action = (action or "add").lower()
    whose = f"{who}'s stream" if who else "the Discord stream"
    Whose = whose[0].upper() + whose[1:]
    if action in ("remove", "hide", "stop") and not obs_running():
        return ok("OBS isn't open, so it's not in anything")
    try:
        o = connect(start=True)
    except OBSError as e:
        return _err(e, "reach OBS")
    try:
        scene = current_scene(o)
        it = find_item(o, scene, FRIEND) or (OLD_FRIEND and find_item(o, scene, OLD_FRIEND))
        if action in ("remove", "hide", "stop"):
            if not it or not it["sceneItemEnabled"]:
                return ok(f"{Whose} wasn't showing")
            o.call("SetSceneItemEnabled", {"sceneName": scene, "sceneItemId": it["sceneItemId"],
                                           "sceneItemEnabled": False})
            return ok(f"Took {whose} out")
        if action in ("move", "fit", "resize", "crop"):
            if not it or not it["sceneItemEnabled"]:
                return fail(f"{Whose} isn't in OBS right now", "Say 'add the Discord stream' first.")
            tr = o.call("GetSceneItemTransform", {"sceneName": scene, "sceneItemId": it["sceneItemId"]})[
                "sceneItemTransform"]
            cur = {v: k for k, v in CORNERS.items()}.get(tr.get("alignment"), "top left")
            cur_size = round((tr.get("boundsWidth") or 0) / o.call("GetVideoSettings")["baseWidth"], 3) or 1 / 3
            c = parse_corner(corner) if corner else cur
            s = parse_size(size) if size else cur_size
            cut, _ = place(o, scene, it["sceneItemId"], c, s, crop=action in ("fit", "crop"))
            return ok(f"Moved it to the {c}" if action == "move" else "Cropped and placed it",
                      f"crop {cut}, {round(s * 100)}% wide")
        c, s = parse_corner(corner) if corner else "top left", parse_size(size)
        live = o.call("GetStreamStatus")["outputActive"]

        def go():
            threading.Thread(target=_bring_in_then_record if record else _bring_in,
                             args=(app, who, c, s, scene, action), daemon=True).start()
            return ok("Getting it")
        if live:
            app.loop.call_soon_threadsafe(lambda: app.ask_user(
                "obs_discord_stream", f"You're live. Put {whose} on the live stream too? Yes or no.",
                go, lambda: ok("Okay, left it out")))
            return {"ok": True, "say": "", "silent": True, "detail": "Asked first because the user is live"}
        go()
        return ok(f"Getting {whose}", "Pops it out in Discord, captures it, crops it, puts it in the corner.")
    except OBSError as e:
        return _err(e, f"add {whose}")
    finally:
        o.close()


def record(action):
    """Start/stop recording through the WebSocket when OBS is open. -> result dict, or None to fall back."""
    if not obs_running() or not ws_conf().get("server_enabled"):
        return None
    try:
        with connect() as o:
            on = o.call("GetRecordStatus")["outputActive"]
            if action == "start":
                if on:
                    return ok("Already recording")
                hide_stale_friend(o)
                o.call("StartRecord")
                return ok("Recording")
            if not on:
                return ok("OBS wasn't recording")
            out = o.call("StopRecord").get("outputPath", "")
            return ok("Recording stopped", f"Saved {out}" if out else "")
    except OBSError:
        return None
