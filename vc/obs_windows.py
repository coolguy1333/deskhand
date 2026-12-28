"""Any window, browser tab or screen in a corner of the OBS recording/stream. Friends' Discord streams are in obs.py.

How: mirror/ (a small Qt program, built once with mirror/build.sh) keeps ONE hidden see-through window, "Windows for OBS", with 4
slots of 1280x720. A slot shows a live copy of a window by KWin's window id, so never the wrong one. OBS captures only
that window: the user OKs it in the share box once and KDE remembers. (Capturing each app itself would ask again whenever
its title changes, and KDE's "closest title" may restore another window of the same app.)
A tab: capturing the user's Firefox window would show whatever tab the user goes to next, so the page is opened a second time in a
Firefox window of its own, kept behind everything, with the toolbar cropped off.
"""
import json
import math
import os
import re
import secrets
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import config, obs, tabs
from .obs import OBSError, and_list, connect, parse_corner, parse_size, size_words
from .tools import APP_ALIASES, best, fail, launch, ok, run, tool

INPUT = "Windows for OBS"                 # the OBS source
NEW = INPUT + " (new)"
TITLE = "Windows for OBS"                 # the mirror's window. Never rename it: KDE remembers the user's OK by this title
SLOTS, SW, SH = 4, 1280, 720
MIRROR = os.path.join(config.SHARE_DIR, "mirror", "vc-window-mirror")      # built by mirror/build.sh
RUN = os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
SOCK = os.path.join(RUN, "vc-window-mirror.sock")
STATE = os.path.join(config.STATE_DIR, "obs-windows.json")
PAGE = "Page for OBS"
BROKEN = re.compile(r"^(Problem loading page|Server Not Found|Blocked Page|Unable to connect|Secure Connection Failed|"
                    r"Warning: Potential Security Risk|The connection (has timed out|was reset|was interrupted))", re.I)
HIDDEN = (TITLE,)      # never offered as "a window"
_state = threading.RLock()


# ---------------------------------------------------------------------------------------------- what is in OBS now
def _file():
    return config.read_json(STATE, {}) or {}


def _load():
    return [e for e in _file().get("items", []) if isinstance(e, dict) and "item" in e]


def _save(entries, token=None):
    token = token or _file().get("token", "")
    os.makedirs(os.path.dirname(STATE), exist_ok=True)
    with open(STATE + ".tmp", "w") as f:
        json.dump({"items": entries, "token": token}, f, indent=1)
    os.replace(STATE + ".tmp", STATE)


def _same(a, b):
    return a["item"] == b["item"] and a["scene"] == b["scene"]


def _remember(e):
    with _state:
        _save([x for x in _load() if not _same(x, e)] + [e])


def windows():
    """The user's windows, bottom to top: [{id, cls, title, min, below, active}]."""
    from . import kwinbus
    rows = kwinbus.script(
        "for (const w of workspace.stackingOrder) { if (w.normalWindow && !w.deleted) out(JSON.stringify({id: String(w.internalId), "
        "cls: String(w.resourceClass), title: String(w.caption), min: w.minimized, below: w.keepBelow, active: w.active, "
        "skip: w.skipTaskbar})); }")
    return [json.loads(r) for r in rows]


def shown(o):
    """What shows in OBS right now. Things the user hid or deleted in OBS, and windows that were closed, drop out."""
    with _state:
        entries, keep, cache = _load(), [], {}
        if not entries:
            return []
        try:
            open_ids = {w["id"] for w in windows()}
        except Exception:  # noqa: BLE001  (KWin didn't answer: don't throw things out for that)
            open_ids = None
        for e in entries:
            if e["scene"] not in cache:
                try:
                    cache[e["scene"]] = {i["sceneItemId"]: i for i in obs.find_items(o, e["scene"], (INPUT,))}
                except OBSError:
                    cache[e["scene"]] = {}
            it = cache[e["scene"]].get(e["item"])
            if it and it["sceneItemEnabled"] and (not e["uuid"] or open_ids is None or e["uuid"] in open_ids):
                keep.append(e)
            else:
                _drop(o, e)
        if keep != entries:
            _save(keep)
            _push(keep)
        return keep


def _drop(o, e):
    """Take one out: its scene item, and its window goes back to how it was (a tab's own window closes)."""
    if o:
        try:
            o.call("RemoveSceneItem", {"sceneName": e["scene"], "sceneItemId": e["item"]})
        except OBSError:
            pass
    _give_back(e)


def _give_back(e):
    from . import kwinbus
    js = ("w.closeWindow();" if e.get("own") else
          "w.keepBelow = %s; w.minimized = true;" % json.dumps(e["was_below"]) if e.get("was_min") else "")
    if js and e.get("uuid"):
        try:
            kwinbus.script("for (const w of workspace.windowList()) if (String(w.internalId) === %s) { %s }"
                           % (json.dumps(e["uuid"]), js))
        except Exception:  # noqa: BLE001
            pass


def names(e):
    return [x for x in (e["name"], e.get("said"), e.get("app"), e.get("host")) if x]


def choose(entries, what):
    """Which of the things in OBS the user means -> (entries, error to say)."""
    if re.fullmatch(r"\s*(all|both|everything|every (window|tab)|all of (them|it)|them( all)?|all (the )?(windows|tabs))\s*",
                    what or "", re.I):
        return entries, ""
    have = f"I have {and_list(e['name'] for e in entries)}." if entries else "No windows are in OBS right now."
    if what:
        q = _plain(what)
        top = max(entries, key=lambda e: obs.match_name(q, names(e)), default=None)
        if top and obs.match_name(q, names(top)):
            return [top], ""
        hit = tabs.best(entries, q, lambda e: " ".join(names(e)))
        return ([hit], "") if hit else ([], f"{what} isn't in OBS. {have}")
    if len(entries) == 1:
        return entries, ""
    return [], f"Which one? {have}" if entries else have


def corners():
    return {e["corner"]: e["name"] for e in _load()}


def brief():
    """One line for the planner (from the file, no OBS call)."""
    e = _load()
    if not e or not obs.obs_running():
        return ""
    return ("WINDOWS / TABS IN OBS NOW (obs_window; use these names as what): "
            + "; ".join(f'{x["name"]} ({x["corner"]}, {size_words(x["size"])})' for x in e) + "\n")


def tidy():
    """Now and then from the daemon: OBS was closed -> hidden windows go; a shown window was closed -> its place is free."""
    if not _load() or obs._adding.locked():
        return
    if obs.obs_running():
        try:
            with connect(wait=2) as o:
                shown(o)
        except OBSError:
            pass
        return
    with _state:
        obs.hide_friend_in_config()
        for e in _load():
            _give_back(e)
        _save([])
        _mirror({"quit": True})


# ---------------------------------------------------------------------------------------------- the mirror window
def _mirror(req, timeout=5):
    """One request to the mirror program. -> its state, or None when it isn't running."""
    s = socket.socket(socket.AF_UNIX)
    s.settimeout(timeout)
    try:
        s.connect(SOCK)
        s.sendall((json.dumps(req) + "\n").encode())
        out = b""
        while True:
            c = s.recv(65536)
            if not c:
                return json.loads(out or b"{}")
            out += c
    except (OSError, ValueError):
        return None
    finally:
        s.close()


def _push(entries, extra=None):
    """Tell the mirror everything it should show. extra: {slot: {...}} not in the file yet. -> its state or None"""
    slots = [{} for _ in range(SLOTS)]
    for e in entries:
        slots[e["slot"]] = {"uuid": e["uuid"], "output": e.get("output", ""), "crop": e.get("crop") or [0, 0, 0, 0],
                            **_align(e["corner"])}
    for i, d in (extra or {}).items():
        slots[i] = d
    return _mirror({"slots": slots})


def _align(corner):
    return {"h": "right" if "right" in corner else "left" if "left" in corner else "middle",
            "v": "bottom" if "bottom" in corner else "top" if "top" in corner else "middle"}


def _settle(win_id, theirs, size):
    """Behind everything, unfocused, this size, on the biggest screen that isn't scaled (a scaled
    window is captured in other pixels)."""
    from . import kwinbus
    obs.tuck_away(win_id, theirs, size)
    kwinbus.script("const s = workspace.screens.filter(x => x.devicePixelRatio === 1).sort((a, b) => b.geometry.width * "
                   "b.geometry.height - a.geometry.width * a.geometry.height)[0]; if (s) for (const w of workspace.windowList()) "
                   "if (String(w.internalId) === %s) { const g = w.frameGeometry; w.frameGeometry = {x: s.geometry.x, "
                   "y: s.geometry.y, width: %d, height: %d}; }" % (json.dumps(win_id), *size))


def _start_mirror(theirs):
    """-> the mirror's window {id, caption}, started and tucked behind everything, or None."""
    if _mirror({}) is None:
        launch([MIRROR])
    for _ in range(40):
        w = next((w for w in windows() if w["title"] == TITLE), None)
        if w and _mirror({}) is not None:
            _settle(w["id"], theirs, [SW * 2, SH * 2])
            return {"id": w["id"], "caption": TITLE}
        time.sleep(0.25)
    return None


# ---------------------------------------------------------------------------------------------- what does the user mean
def _plain(s):
    s = re.sub(r"\b(the|my|a|an|window|windows|tab|tabs|app|page|website|site|browser tab)\b", " ", (s or ""), flags=re.I)
    return " ".join(s.split()) or (s or "").strip()


def _address(s):
    """'youtube.com/watch?v=1' / 'https://…' -> a web address, else ''."""
    s = (s or "").strip()
    if re.fullmatch(r"https?://\S+", s, re.I):
        return s
    return "https://" + s if re.fullmatch(r"[a-z0-9-]+(\.[a-z0-9-]+)*\.[a-z]{2,}(:\d+)?(/\S*)?", s, re.I) else ""


def _app_name(w):
    c = w["cls"]
    if c.startswith("steam_app_") or not c:
        return w["title"][:40]
    c = c.split(".")[-1] if "." in c and not c.endswith(".py") else c.removesuffix(".py")
    return re.sub(r"[_-]+", " ", c).strip().title() if c.islower() else c


def _as_window(w):
    return {"kind": "window", "name": _app_name(w), "app": w["cls"], "uuid": w["id"], "min": w["min"], "below": w["below"]}


def _as_tab(url, title=""):
    host = re.sub(r"^https?://(www\.)?|[/?#].*$", "", url)
    return {"kind": "tab", "name": (title or host)[:40].strip(), "url": url, "host": host, "uuid": ""}


def _is_firefox(cls):
    return "firefox" in cls.lower()


def find(app, what, kind=""):
    """What the user named -> {"kind": window|tab|screen, "name", ...} or a sentence saying why not."""
    said, kind = (what or "").strip(), (kind or "").lower().strip()
    if not kind:
        kind = "tab" if re.search(r"\b(tab|page|website)\b", said, re.I) else "window" if re.search(
            r"\bwindow\b", said, re.I) else ""
    q = _plain(said)
    if kind == "screen":
        m = app.cfg["monitors"]
        s = said.lower()
        k = "left" if "left" in s else "touch" if "touch" in s else "main" if re.search(r"main|middle|big|right", s) else ""
        out = config.touch_output(app.cfg) if k == "touch" else (m.get(k) or {}).get("output", "")
        return {"kind": "screen", "name": f"your {k} screen" if k != "touch" else "the touchscreen", "output": out,
                "uuid": ""} if out else "Which screen: left, main or the touchscreen?"
    ours = {e["uuid"] for e in _load() if e.get("own")}            # (tabs' own windows; not skipTaskbar: other panels may be)
    wins = [w for w in windows() if w["title"] not in HIDDEN and w["id"] not in ours
            and not w["title"].startswith("Xwayland on :")]
    open_tabs = [] if kind == "window" else [t for t in tabs.tabs() if t["url"].startswith(("http://", "https://"))]
    if re.fullmatch(r"(this|that|it|this one|current|active|focused|what i'?m (looking at|on))?", q, re.I):
        w = next((w for w in wins if w["active"]), None)
        if not w:
            return "Which window or tab?"
        if kind == "tab":
            t = _is_firefox(w["cls"]) and next((t for t in open_tabs if t["selected"] and t["title"]
                                                and w["title"].startswith(t["title"])), None)
            return _as_tab(t["url"], t["title"]) if t else "You're not on a Firefox tab I can open. Which one?"
        return _as_window(w)
    if _address(said):
        return _as_tab(_address(said))
    top = list(reversed(wins))                                     # the one the user used last first
    if kind != "tab":                                              # an app by its name
        n = APP_ALIASES.get(q.lower(), q)
        byname = {}
        for w in top:
            for k in (w["cls"], w["cls"].split(".")[-1], _app_name(w)):
                byname.setdefault(k, w)
        hit = best(n, list(byname), 0.72)
        if hit:
            same = [w for w in top if w["cls"] == byname[hit]["cls"]]
            return _as_window(next((w for w in same if w["active"]), same[0]))
    if open_tabs:
        ranked = sorted(open_tabs, key=lambda t: not t["selected"])   # among equals, the tab the user is on
        t = tabs.best(ranked, q, lambda t: t["title"] + " " + t["url"])
        if t:
            return _as_tab(t["url"], t["title"])
    if kind != "tab":
        w = tabs.best(top, q, lambda w: w["title"])
        if w:
            return _as_window(w)
    from . import llm                                              # described rather than named: think about it
    things = ([] if kind == "tab" else [_as_window(w) for w in top]) + [_as_tab(t["url"], t["title"]) for t in open_tabs]
    if things:
        titles = ([] if kind == "tab" else [f"window: {w['cls']} — {w['title'][:60]}" for w in top]) + [
            f"browser tab: {t['title'][:60]} ({_as_tab(t['url'])['host']})" for t in open_tabs]
        try:
            i = llm.quick(app.cfg, "Open windows and tabs:\n" + "\n".join(f"{i}: {t}" for i, t in enumerate(titles))
                          + f"\n\nWhich one is \"{said}\"? Reply as JSON: {{\"index\": <number, or -1 if none of them>}}",
                          as_json=True, timeout=20).get("index")
            if isinstance(i, int) and 0 <= i < len(things):
                return things[i]
        except Exception:  # noqa: BLE001
            pass
    return f"I don't see {said or 'that'} open" + (" as a Firefox tab." if kind == "tab" else ".")


# ---------------------------------------------------------------------------------------------- a tab in its own window
class _Page:
    """A one-time page on this PC only: one flat colour (so the toolbar can be measured and cropped), then the real page."""

    def __init__(self, url):
        self.key, self.go, page = secrets.token_urlsafe(12), False, self
        self.title = f"{PAGE} {self.key[:6]}"

        class H(BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path == f"/{page.key}":
                    body, kind = (f"<!doctype html><meta charset=utf-8><meta name=referrer content=no-referrer><title>{page.title}"
                                  "</title><style>html,body{margin:0;height:100%;background:#7a3fa8;cursor:none}</style><script>"
                                  "setInterval(async()=>{const r=await fetch(location.pathname+'/go');const u=await r.text();"
                                  "if(u)location.replace(u)},200)</script>"), "text/html; charset=utf-8"
                elif self.path == f"/{page.key}/go":
                    body, kind = url if page.go else "", "text/plain; charset=utf-8"
                else:
                    return self.send_error(404)
                b = body.encode()
                self.send_response(200)
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(len(b)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(b)

            def log_message(self, *a):
                pass

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.srv.daemon_threads = True
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.address = f"http://127.0.0.1:{self.srv.server_port}/{self.key}"

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()


def _flat(f):
    """The big one-colour area around the middle of a picture -> (left, top, right, bottom) edges in pixels, or None."""
    import numpy as np
    h, w, _ = f.shape
    same = np.abs(f - f[h // 2, w // 2]).max(axis=-1) <= 6
    if f[h // 2, w // 2].max() < 20:                               # nothing there yet
        return None
    cols, rows = same[h // 2], same[:, w // 2]
    left = w // 2 - int(np.argmin(cols[:w // 2 + 1][::-1])) + 1 if not cols[:w // 2 + 1].all() else 0
    right = w // 2 + int(np.argmin(cols[w // 2:])) if not cols[w // 2:].all() else w
    top = h // 2 - int(np.argmin(rows[:h // 2 + 1][::-1])) + 1 if not rows[:h // 2 + 1].all() else 0
    bottom = h // 2 + int(np.argmin(rows[h // 2:])) if not rows[h // 2:].all() else h
    return (left, top, right, bottom) if same[top:bottom, left:right].mean() > 0.97 else None


def _open_tab(o, e, page, others, theirs):
    """Opens the page in its own Firefox window behind everything, measures the toolbar, then loads the real page.
    Fills in e["uuid"], e["crop"]. -> error text or ''"""
    from . import kwinbus
    before = {w["id"] for w in windows()}
    js = ("const theirs = %s; workspace.windowAdded.connect(w => { if (!/firefox/i.test(String(w.resourceClass))) return; "
          "w.keepBelow = true; w.skipTaskbar = true; w.skipSwitcher = true; w.skipPager = true; "
          "for (const x of workspace.windowList()) if (String(x.internalId) === theirs && !x.minimized) workspace.activeWindow = x; });"
          % json.dumps(theirs))
    with kwinbus.hold(js):                                         # behind and unfocused from its very first frame
        launch(["firefox", "--new-window", page.address])
        win, end = None, time.time() + 25
        while not win and time.time() < end:
            time.sleep(0.2)
            win = next((w for w in windows() if page.title in w["title"]), None)
    for w in windows():                                            # the user opened a Firefox window just then: give it back
        if w["id"] not in before and _is_firefox(w["cls"]) and not (win and w["id"] == win["id"]) and w["skip"]:
            obs.pickable(w["id"], True)
            kwinbus.script("for (const w of workspace.windowList()) if (String(w.internalId) === %s) w.keepBelow = false;"
                           % json.dumps(w["id"]))
    if not win:
        return "Firefox didn't open the page."
    e.update(uuid=win["id"], own=True)
    _settle(win["id"], theirs, [SW, SH + 90])
    slot = {e["slot"]: {"uuid": win["id"], "h": "left", "v": "top"}}
    _push(others, slot)
    end, last = time.time() + 12, None
    while time.time() < end:                                       # until two measurements agree
        time.sleep(0.4)
        st = _push(others, slot)["slots"][e["slot"]]
        if not st["ready"] or st["w"] <= 0:
            continue
        k = min(SW / st["w"], SH / st["h"])
        pic = _picture(o, INPUT, e["slot"])[:max(1, int(st["h"] * k)), :max(1, int(st["w"] * k))]
        box = _flat(pic)
        if box and (box[2] - box[0]) * (box[3] - box[1]) > 0.6 * pic.shape[0] * pic.shape[1] and (box, st["h"]) == last:
            ph, pw = pic.shape[:2]
            cut = [box[0], box[1], pw - box[2], ph - box[3]]
            e["crop"] = [math.ceil(c / k) + 1 if c > 1 else 0 for c in cut]
            break
        last = (box, st["h"])
    else:
        return "I couldn't find the page inside the Firefox window."
    c = e["crop"]
    _settle(win["id"], theirs, [SW + c[0] + c[2], SH + c[1] + c[3]])     # so the page itself is exactly 1280x720
    page.go = True
    end = time.time() + 15
    while time.time() < end:
        t = next((w["title"] for w in windows() if w["id"] == win["id"]), None)
        if t is None:
            return "the Firefox window closed again."
        if PAGE not in t:
            title = tabs.firefox_title(t).strip()
            if BROKEN.search(title):
                return "the page didn't load."
            if title and not re.search(r"^(Mozilla )?Firefox$", title) and e["name"] == e.get("host"):
                e["name"] = title[:40]
            time.sleep(1.0)
            return ""
        time.sleep(0.3)
    return f"{e['name']} didn't load."


# ---------------------------------------------------------------------------------------------- OBS side
def _picture(o, source, slot):
    f = obs.screenshot(o, source)
    h, w, _ = f.shape
    x, y = (slot % 2) * w // 2, (slot // 2) * h // 2
    return f[y:y + h // 2, x:x + w // 2]


def _sees(o, source, slot, color, wait=5.0):
    import numpy as np
    want, end = np.array([int(color[i:i + 2], 16) for i in (1, 3, 5)], np.int16), time.time() + wait
    while True:
        try:
            if (np.abs(_picture(o, source, slot) - want).max(axis=-1) <= 14).mean() > 0.95:
                return True
        except (OBSError, ValueError):
            pass
        if time.time() > end:
            return False
        time.sleep(0.25)


def _place(o, e):
    v = o.call("GetVideoSettings")
    cw, ch, c = v["baseWidth"], v["baseHeight"], e["corner"]
    x = obs.MARGIN if "left" in c else cw - obs.MARGIN if "right" in c else cw / 2
    y = obs.MARGIN if "top" in c else ch - obs.MARGIN if "bottom" in c else ch / 2
    col, row = e["slot"] % 2, e["slot"] // 2
    tr = o.call("GetSceneItemTransform", {"sceneName": e["scene"], "sceneItemId": e["item"]})["sceneItemTransform"]
    w, h = round((tr.get("sourceWidth") or SW * 2) / 2), round((tr.get("sourceHeight") or SH * 2) / 2)
    o.call("SetSceneItemTransform", {"sceneName": e["scene"], "sceneItemId": e["item"], "sceneItemTransform": {
        "cropLeft": col * w, "cropRight": (1 - col) * w, "cropTop": row * h, "cropBottom": (1 - row) * h,
        "boundsType": "OBS_BOUNDS_SCALE_INNER", "boundsWidth": round(cw * e["size"]), "boundsHeight": round(ch * e["size"]),
        "boundsAlignment": obs.CORNERS[c], "alignment": obs.CORNERS[c], "positionX": x, "positionY": y, "rotation": 0}})


def _inputs(o):
    return {i["inputName"] for i in o.call("GetInputList")["inputs"]}


def _capture(o, app, scene, slot, color, win, theirs):
    """A parked scene item showing the mirror's window, proven by the colour in this slot. Uses the capture OBS has; if that
    is dead, a new one takes over for everything. Works while recording or live. -> item id, or None (wrong window picked)"""
    if INPUT in _inputs(o):
        item = o.call("CreateSceneItem", {"sceneName": scene, "sourceName": INPUT, "sceneItemEnabled": False})["sceneItemId"]
        obs._park(o, scene, item)
        if _sees(o, INPUT, slot, color):
            return item
        o.call("RemoveSceneItem", {"sceneName": scene, "sceneItemId": item})
    token, item = _file().get("token", ""), None
    for t in ([token, ""] if token else [""]):
        if NEW in _inputs(o):
            o.call("RemoveInput", {"inputName": NEW})
            time.sleep(0.5)
        item = o.call_on_frame("CreateInput", {
            "sceneName": scene, "inputName": NEW, "inputKind": obs.CAPTURE_KIND, "sceneItemEnabled": False,
            "inputSettings": {"RestoreToken": t} if t else {}})["sceneItemId"]
        obs._park(o, scene, item)
        picked = False
        for _ in range(32):
            if obs.share_dialog_open():
                picked = obs._wait_for_pick(app, win, theirs)
                break
            if o.call("GetSceneItemTransform", {"sceneName": scene, "sceneItemId": item})["sceneItemTransform"].get("sourceWidth"):
                break
            time.sleep(0.25)
        if _sees(o, NEW, slot, color):
            break
        if picked or not t:
            o.call("RemoveInput", {"inputName": NEW})
            return None
    else:
        o.call("RemoveInput", {"inputName": NEW})
        return None
    with _state:                                                   # everything else moves over to the new capture
        entries = _load()
        for e in entries:
            new = o.call("CreateSceneItem", {"sceneName": e["scene"], "sourceName": NEW, "sceneItemEnabled": False})["sceneItemId"]
            e["item"] = new
            _place(o, e)
            obs.set_shown(o, e["scene"], new, True)
        if INPUT in _inputs(o):
            o.call("RemoveInput", {"inputName": INPUT})
        for i in range(20):
            try:
                o.call("SetInputName", {"inputName": NEW, "newInputName": INPUT})
                break
            except OBSError:
                if i == 19:
                    raise
                time.sleep(0.25)
        _save(entries, o.call("GetInputSettings", {"inputName": INPUT})["inputSettings"].get("RestoreToken"))
    return item


def _add(app, what, kind, corner, size, scene, then_record=False):
    """Runs in its own thread; speaks how it went."""
    try:
        with obs._adding:
            _add_one(app, what, kind, corner, size, scene)
    except OBSError as e:
        app.say(f"OBS got stuck adding {what}: {e}")
    except Exception as e:  # noqa: BLE001  (a thread: nobody else would ever hear about it)
        app.say(f"Something went wrong adding {what}: {e}")
        raise
    finally:
        if then_record:
            r = obs.record("start") or {}
            if r.get("say") != "Already recording":
                app.say(r.get("say") or "I couldn't start the recording")


def _add_one(app, what, kind, corner, size, scene):
    from . import kwinbus
    theirs = obs.active_window()
    t = find(app, what, kind)
    if isinstance(t, str):
        return app.say(t)
    if not os.path.exists(MIRROR):
        return app.say("The window mirror isn't built yet, so I can't add windows. Run mirror/build.sh once.")
    e, page, o = None, None, connect(start=True)
    try:
        entries = shown(o)
        same = next((x for x in entries if x["kind"] == t["kind"] and (
            x.get("url") == t["url"] if t["kind"] == "tab" else (x["uuid"], x.get("output", "")) == (t["uuid"], t.get("output", "")))), None)
        if same:                                                   # it is in already: just put it where the user says
            return app.say(_move(o, [same], corner or same["corner"], size or same["size"]))
        used = {x["slot"] for x in entries}
        slot = next((i for i in range(SLOTS) if i not in used), None)
        if slot is None:
            return app.say(f"All {SLOTS} places are taken: {and_list(x['name'] for x in entries)}. Take one out first.")
        win = _start_mirror(theirs)
        if not win:
            return app.say("The window mirror didn't start.")
        friends = {obs.friend_corner(o, scene)}
        taken = {x["corner"]: x["name"] for x in entries}
        e = {k: v for k, v in t.items() if k not in ("min", "below")}
        e.update(said=_plain(what), slot=slot, scene=scene, item=None, corner=corner or obs.free_corner(friends | set(taken)),
                 size=size or 1 / 3, crop=[0, 0, 0, 0], at=time.time())
        color = "#%02x%02x%02x" % tuple(40 + b % 176 for b in os.urandom(3))
        _push(entries, {slot: {"mark": color}})
        e["item"] = _capture(o, app, scene, slot, color, win, theirs)
        if not e["item"]:
            return app.say(f"OBS didn't get the window called {TITLE}, so I left everything as it was. Say it again to pick once more.")
        entries = _load()                                          # (a new capture gave them new items)
        if t["kind"] == "tab":
            page = _Page(t["url"])
            err = _open_tab(o, e, page, entries, theirs)
            if err:
                return app.say(f"I couldn't add {e['name']}: {err}")
        elif t.get("min"):                                         # a minimised window stops drawing: open it behind the others
            kwinbus.script("for (const w of workspace.windowList()) if (String(w.internalId) === %s) "
                           "{ w.keepBelow = true; w.minimized = false; }" % json.dumps(t["uuid"]))
            e.update(was_min=True, was_below=t["below"])
            obs.tuck_away_focus(theirs)
        _push(entries + [e])
        end = time.time() + 6
        while not (_mirror({}) or {"slots": [{}] * SLOTS})["slots"][slot].get("ready"):
            if time.time() > end:
                return app.say(f"I couldn't get a picture of {e['name']}.")
            time.sleep(0.2)
        time.sleep(0.3)
        _place(o, e)
        _remember(e)
        done, e = e, None                                          # nothing to undo any more
        rec, live = o.call("GetRecordStatus")["outputActive"], o.call("GetStreamStatus")["outputActive"]
        into = " and ".join(w for w, on in (("the stream", live), ("your recording", rec)) if on)
        name = done["name"][0].upper() + done["name"][1:]
        app.say(f"{name} is in {into or 'OBS (not recording yet)'}, {done['corner']}, {size_words(done['size'])} of the screen"
                + (f", on top of {taken[done['corner']]}" if done["corner"] in taken else "") + ".")
    finally:
        try:
            if e:                                                  # failed half way: leave nothing behind
                if e["item"]:
                    _drop(o, e)
                else:
                    _give_back(e)
                _push(_load())
        finally:
            if page:
                page.close()
            o.close()


def _move(o, mine, corner, size):
    with _state:
        for e in mine:
            e["corner"], s = corner or e["corner"], size
            e["size"] = (min(1.0, e["size"] * 1.25) if s == "bigger" else max(0.1, e["size"] * 0.8) if s == "smaller"
                         else s or e["size"])
            _place(o, e)
            _remember(e)
        _push(_load())
    e = mine[-1]
    return f"{and_list(x['name'] for x in mine)} is {e['corner']}, {size_words(e['size'])}"


@tool("obs_window", "Any open window, browser tab, web address or whole screen in a corner of the user's OBS recording/stream, "
      "live, up to 4 at once (besides friends' Discord streams, which are obs_discord_stream). Works WHILE the user records or is "
      "live; nothing stops. add = put it in (default: first free corner, a third of the screen); move = another place "
      "and/or size; remove = take it out (what = all for everything); list. One step per thing.",
      action="add | move | remove | list", what="the app, window or tab in the user's words (\"Spotify\", \"the YouTube tab\", "
      "\"this window\"), a web address, or left | main | touch for a screen",
      kind="tab | window | screen (only if the user said so)",
      corner="top left | top right | bottom left | bottom right | top middle | bottom middle | middle left | "
             "middle right | middle (only if the user said)",
      size="optional: third (default) | quarter | half | bigger | smaller | a percent of the screen width")
def obs_window(app, action="add", what="", kind="", corner="", size="", record=False, **_):
    action, what = (action or "add").lower(), (what or "").strip()
    if action != "add" and not obs.obs_running():
        return ok("OBS isn't open, so no windows are in it")
    rel = re.search(r"\b(bigger|larger|smaller)\b", size or "", re.I)
    c = parse_corner(corner) if corner else None
    s = (("smaller" if rel.group(1).lower() == "smaller" else "bigger") if rel and action != "add"
         else parse_size(size) if size else None)
    try:
        o = connect(start=True)
    except OBSError as e:
        return obs._err(e, "reach OBS")
    try:
        if action == "add":
            scene = obs.current_scene(o)

            def go():
                threading.Thread(target=_add, args=(app, what, kind, c, s, scene, record), daemon=True).start()
                return ok("Adding it")
            if o.call("GetStreamStatus")["outputActive"]:
                app.loop.call_soon_threadsafe(lambda: app.ask_user(
                    "obs_window", f"You're live. Put {what or 'this window'} on the live stream? Yes or no.",
                    go, lambda: ok("Okay, left it out")))
                return {"ok": True, "say": "", "silent": True, "detail": "Asked first because the user is live"}
            go()
            return ok(f"Adding {what or 'this window'}")
        with _state:
            entries = shown(o)
            if action == "list":
                return ok("In OBS: " + and_list(f"{e['name']} {e['corner']} at {size_words(e['size'])}" for e in entries)
                          if entries else "No windows are in OBS right now.")
            mine, err = choose(entries, what)
            if err or not mine:
                return fail(err or "No windows are in OBS right now.")
            if action != "remove":
                return ok(_move(o, mine, c, s))
            for e in mine:
                _drop(o, e)
            left = [e for e in entries if e not in mine]
            _save(left)
            _push(left)
            if not left and not obs._adding.locked():              # nothing left: no capture OBS would ask about next time
                if INPUT in _inputs(o):
                    o.call("RemoveInput", {"inputName": INPUT})
                _mirror({"quit": True})
            return ok(f"Took out {and_list(e['name'] for e in mine)}")
    except OBSError as e:
        return obs._err(e, f"{action} {what or 'that window'}")
    finally:
        o.close()
