"""Nested KWin only: the real vc-screen, end to end, with the old way (the user's real devices) cut off: it must never be needed
for a window, and must be asked for a title bar, alt+tab and an empty place."""
import contextlib, importlib.machinery, importlib.util, io, json, os, subprocess, sys, tempfile, time
assert "wayland-vch" == os.environ.get("WAYLAND_DISPLAY"), "only in the nested test desktop"
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(os.path.dirname(HERE)); sys.path.insert(0, ROOT); X = sys.argv[1]
l = importlib.machinery.SourceFileLoader("vcs", ROOT + "/bin/vc-screen"); V = importlib.util.module_from_spec(importlib.util.spec_from_loader("vcs", l)); l.exec_module(V)
old = []
class P:
    from evdev import ecodes as e
    def __init__(self, scr): pass
    def __getattr__(self, n): return lambda *a, **k: old.append(n)
class B:
    after, missed, target = None, False, None
    def __init__(self, **k): old.append("borrow")
    def __enter__(self): return self
    def __exit__(self, *a): return False
V.Pointer, V.borrow.Borrow, V.ghost = P, B, lambda *a, **k: None
V.screens = lambda: {"main": {"output": "Virtual-0", "x": 0, "y": 0, "w": 1600, "h": 900, "f": 1.0, "pw": 1600, "ph": 900}}
V.subprocess = type("S", (), {k: getattr(subprocess, k) for k in ("PIPE", "DEVNULL", "Popen")} | {"run": staticmethod(lambda a, **k: old.append("ydotool") if "ydotool" in a[0] else subprocess.run(a, **k))})
def vc(*a):
    old.clear(); sys.argv = ["vc-screen", *a]; o = io.StringIO()
    with contextlib.redirect_stdout(o), contextlib.redirect_stderr(o):
        try: V.main()
        except SystemExit: pass
    return o.getvalue()
user = V.hands  # plugin
from vc import kwinbus
H = kwinbus.bus().get_object("org.kde.KWin", "/VcUser"); h = lambda n, *a: getattr(H, n)(*a, dbus_interface="org.deskhand.User"); h("Plug")
D = tempfile.mkdtemp(); bad = []
ps = [subprocess.Popen([sys.executable, HERE + "/client.py", n, f"{D}/{n}"], env=dict(os.environ, QT_QPA_PLATFORM=p, DISPLAY=X)) for n, p in (("way", "wayland"), ("x11", "xcb"), ("mine", "wayland"))]; time.sleep(3)
pos = {"way": (0, 0), "x11": (0, 460), "mine": (800, 0)}
kwinbus.script("const P=%s; for (const w of workspace.windowList()) if (P[w.caption]) w.frameGeometry={x:P[w.caption][0],y:P[w.caption][1],width:500,height:430}; for (const w of workspace.windowList()) if (w.caption=='mine') workspace.activeWindow=w;" % json.dumps(pos)); time.sleep(.5); h("Move", 1000., 200.)
def log(n): time.sleep(.3); s = open(f"{D}/{n}").read().split("\n")[:-1]; open(f"{D}/{n}", "w").close(); return s
def ok(w, c, i=""): print(("PASS " if c else "FAIL ") + w, "" if c else i); c or bad.append(w)
steady = lambda: h("Pos") == "1000,200" and kwinbus.script("out(workspace.activeWindow.caption)") == ["mine"]
try:
    for n in ("way", "x11"):
        x, y = pos[n][0] + 200, pos[n][1] + 200; [log(k) for k in pos]
        r = vc("click", "main", str(x), str(y)); t = log(n); ok(n + " click", "ok" in r and not old and any(e.startswith("press") for e in t) and steady(), (r, old, t))
        r = vc("click", "main", str(x), str(y), "--double"); t = log(n); ok(n + " double", any(e.startswith("dbl") for e in t) and not old, (r, t))
        r = vc("click", "main", str(x), str(y), "--right"); t = log(n); ok(n + " right", any("press" in e and "Right" in e for e in t), (r, t))
        r = vc("type", 'Hi, "Bob"! {x_1} ~a/b\\c'); t = log(n); got = "".join(eval(e.split(" ", 1)[1].rsplit(" ", 1)[0]) for e in t if e.startswith("key")); ok(n + " type", got == 'Hi, "Bob"! {x_1} ~a/b\\c' and not old, (r, got, old))
        r = vc("do", "click", "main", str(x), str(y), ",", "key", "ctrl+s", "enter", ",", "type", "ok"); t = log(n); ok(n + " do click+keys", [e.split()[-1] for e in t if e.startswith("key")] == ["0x1000021", "0x53", "0x1000004", "0x4f", "0x4b"] and not old, (r, t, old))
        r = vc("drag", "main", str(x), str(y), str(x + 80), str(y + 60)); t = log(n); ok(n + " drag", any(e.startswith("press") for e in t) and any(e.startswith("release") for e in t) and not old, (r, t))
        r = vc("scroll", "main", str(x), str(y), "-2"); t = log(n); ok(n + " scroll", sum(int(e.split()[-1]) for e in t if e.startswith("wheel")) in ((240,) if n == "way" else (120, 240)), (r, t))   # (Qt on X11 swallows the first tick after an enter)
        if os.environ.get("SCROLL"):
            for k in (-2, 2, -3, 3, -1, 1, -2, 2): vc("scroll", "main", str(x), str(y), str(k)); print(k, [e for e in log(n) if e.startswith("wheel")])
        r = vc("move", "main", str(x), str(y)); ok(n + " move", any(e.startswith(("move", "enter")) for e in log(n)) and not old, r)
        g = log("mine"); ok(n + " the user's pointer and focus never moved, nothing reached the user's window", steady() and not any(e.startswith(("press", "key", "wheel")) for e in g), (h("Pos"), kwinbus.script("out(workspace.activeWindow.caption)"), g))
    vc("click", "main", "250", "8"); ok("title bar goes the old way", "borrow" in old, old)
    vc("key", "alt+tab"); ok("alt+tab goes the old way", "borrow" in old and "combo" in old, old)
    vc("type", "é"); ok("a character not on the keyboard goes the old way", "ydotool" in old, old)
    vc("click", "main", "1590", "890"); ok("empty desktop goes the old way", "borrow" in old, old)
    vc("click", "main", "200", "200", "--real"); ok("--real goes the old way", "click" in old and not any(e.startswith("press") for e in log("way")), old)
    r = vc("do", "click", "main", "250", "8", ",", "click", "main", "200", "200"); ok("old then new in one go", "ok" in r and any(e.startswith("press") for e in log("way")), r)
finally:
    [p.kill() for p in ps]
print("FAILED: " + ", ".join(bad) if bad else "all passed"); sys.exit(bool(bad))
