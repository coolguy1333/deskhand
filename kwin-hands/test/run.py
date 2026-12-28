"""Runs inside the nested KWin (test/nested.sh): does an agent's click reach its window while the user's pointer, focus and
clicks stay the user's? Exits 1 on the first failure."""
import json, os, subprocess, sys, tempfile, threading, time
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
from vc import kwinbus
import dbus
from dbus.mainloop.glib import DBusGMainLoop
DBusGMainLoop(set_as_default=True)
assert "wayland-vch" == os.environ.get("WAYLAND_DISPLAY"), "only in the nested test desktop"
HERE = os.path.dirname(os.path.abspath(__file__)); D = tempfile.mkdtemp(); b = dbus.SessionBus()
user = dbus.Interface(b.get_object("org.kde.KWin", "/VcUser"), "org.deskhand.User")
hands = dbus.Interface(b.get_object("org.kde.KWin", "/VcHands"), "org.deskhand.Hands")
act = lambda o: str(hands.Act(json.dumps(o), timeout=12))
user.Plug()                                  # the nested desktop has no devices of its own
procs, bad = [], []
def client(name, plat):
    procs.append(subprocess.Popen([sys.executable, HERE + "/client.py", name, f"{D}/{name}"], env=dict(os.environ, QT_QPA_PLATFORM=plat, DISPLAY=X)))
def log(name):
    time.sleep(.25); s = open(f"{D}/{name}").read().split("\n")[:-1]; open(f"{D}/{name}", "w").close(); return s
def ok(what, cond, info=""):
    print(("PASS " if cond else "FAIL ") + what, "" if cond else info); cond or bad.append(what)
X = sys.argv[1]; kwpid = int(b.get_object('org.freedesktop.DBus', '/').GetConnectionUnixProcessID('org.kde.KWin', dbus_interface='org.freedesktop.DBus'))
def active(): return (kwinbus.script("out(workspace.activeWindow ? workspace.activeWindow.caption : '-')") or ["-"])[0]
def click(x, y, b=272, press=60): return [{"t": "move", "x": x + 6, "y": y + 6}, {"t": "wait", "ms": 40}, {"t": "move", "x": x, "y": y}, {"t": "wait", "ms": 60}, {"t": "down", "b": b}, {"t": "wait", "ms": press}, {"t": "up", "b": b}, {"t": "wait", "ms": 30}]
try:
    client("way", "wayland"); client("x11", "xcb"); client("mine", "wayland"); client("minex", "xcb"); time.sleep(3)
    P = {"way": (0, 0), "x11": (0, 450), "mine": (700, 0), "minex": (700, 450)}
    kwinbus.script("const P=%s; for (const w of workspace.windowList()) if (P[w.caption]) { w.noBorder = true; w.frameGeometry = {x:P[w.caption][0],y:P[w.caption][1],width:500,height:400}; }" % json.dumps(P))
    time.sleep(.6)
    for me, (hx, hy) in (("mine", (900, 200)), ("minex", (900, 650))):
        kwinbus.script(f"for (const w of workspace.windowList()) if (w.caption == '{me}') workspace.activeWindow = w;")
        user.Move(hx, hy); time.sleep(.3)
        for tgt in ("way", "x11"):
            tx, ty = P[tgt][0] + 100, P[tgt][1] + 120; tag = f"[{me} -> {tgt}] "
            for n in P: log(n)
            r = act({"steps": click(tx, ty)}); t = log(tgt); h = log(me)
            ok(tag + "click arrives at the right place", r.startswith("ok") and "press 100,120 LeftButton" in t and "release 100,120 LeftButton" in t, (r, t))
            ok(tag + "pointer did not move", user.Pos() == f"{hx},{hy}", user.Pos())
            ok(tag + "focus did not move", active() == me and "DEACTIVATE" not in h and "ACTIVATE" not in t, (active(), h, t))
            ok(tag + "the user's window got no click", not any(x.startswith(("press", "release")) for x in h), h)
            user.Move(hx + 5, hy + 5); h = log(me); ok(tag + "the user's window hears the user's mouse again", any(x.startswith("move") for x in h), h)
            user.Button(272, True); user.Button(272, False); h = log(me); ok(tag + "the user's own click still lands", any(x.startswith(("press", "dbl")) for x in h) and any(x.startswith("release") for x in h), h)
            user.Move(hx, hy)
            # the user moves (inside the user's window, across the target and back) all through a drag of the agent
            for n in P: log(n)
            stop = [0]; res = []
            steps = [{"t": "move", "x": tx, "y": ty}, {"t": "down"}] + [s for i in range(1, 21) for s in ({"t": "move", "x": tx + i * 5, "y": ty + i * 5}, {"t": "wait", "ms": 20})] + [{"t": "up"}]
            th = threading.Thread(target=lambda: res.append(subprocess.run(["gdbus", "call", "--session", "-d", "org.kde.KWin", "-o", "/VcHands", "-m", "org.deskhand.Hands.Act", json.dumps({"steps": steps})], capture_output=True, text=True).stdout)); th.start()
            pts = [(hx, hy), (tx + 300, ty + 200), (hx + 40, hy), (10, 440)]; i = 0
            while th.is_alive(): user.Move(*pts[i % 4]); i += 1; time.sleep(.015)
            user.Move(hx, hy); t = log(tgt); h = log(me)
            mv = [x for x in t if x.startswith("move")]; a, z = next((i for i, x in enumerate(t) if x.startswith("press")), 0), next((i for i, x in enumerate(t) if x.startswith("release")), 0)
            ok(tag + "drag right while the user moves about", "ok" in res[0] and t[a] == "press 100,120 LeftButton" and t[z] == "release 200,220 LeftButton" and f"move {tx+300-P[tgt][0]},{ty+200-P[tgt][1]}" not in t[a:z], (res, t[a:z+1]))
            # the user clicks in the middle of an agent's long press
            for n in P: log(n)
            res = []; th = threading.Thread(target=lambda: res.append(subprocess.run(["gdbus", "call", "--session", "-d", "org.kde.KWin", "-o", "/VcHands", "-m", "org.deskhand.Hands.Act", json.dumps({"steps": click(tx, ty, press=700)})], capture_output=True, text=True).stdout)); th.start()
            time.sleep(.45); user.Button(272, True); user.Button(272, False); th.join(); t = log(tgt); h = log(me)
            ok(tag + "the user's click in the middle wins", "cut short" in res[0] and any(x.startswith(("press", "dbl")) for x in h) and sum(x.startswith(("press", "dbl")) for x in t) == 1 and any(x.startswith("release") for x in t), (res, t, h))
            # the user clicks the agent's window themselves, right after the agent did: it must become the user's
            for gap in (0, .1, .4, 1):
                act({"steps": click(tx, ty)}); time.sleep(gap); user.Move(tx, ty); user.Button(272, True); user.Button(272, False); time.sleep(.5)
                ok(tag + f"the user clicks it directly {gap} s later: it is the user's", active() == tgt, active())
                user.Move(hx, hy); user.Button(272, True); user.Button(272, False); time.sleep(.3); ok(tag + "and back", active() == me, active())
            for n in P: log(n)
            r = act({"steps": [{"t": "move", "x": tx, "y": ty}, {"t": "wait", "ms": 40}] + [{"t": "wheel", "n": 1}] * 3 + [{"t": "wait", "ms": 60}]}); t = log(tgt); ok(tag + "scroll", sum(int(x.split()[-1]) for x in t if x.startswith("wheel")) == -360, (r, t))
        for n in P: log(n)
        wid = act({"steps": [{"t": "move", "x": 100, "y": 120}]})[3:]
        for n in P: log(n)
        ks = [[42, 1], [35, 1], [35, 0], [42, 0], [23, 1], [23, 0], [29, 1], [30, 1], [30, 0], [29, 0]]
        r = act({"win": wid, "keys": ks}); t = log("way"); h = log(me)
        ok(f"[{me}] keys reach the Wayland window", r.startswith("ok") and [x.split()[1] for x in t if x.startswith("key") and "0x100002" not in x] == ["'H'", "'i'", "'\\x01'"], (r, t))
        user.Key(48, True); user.Key(48, False); h2 = log(me)
        ok(f"[{me}] the user's keyboard still the user's", active() == me and any("'b'" in x for x in h2) and not any(x.startswith("key") for x in h), (active(), h, h2))
        # the same into an X11 window, while the user types
        wid = act({"steps": [{"t": "move", "x": 100, "y": 570}]})[3:]; time.sleep(.5)
        for n in P: log(n)
        res = []; big = ks[:6] + [[0, 60]] + ks[6:]
        th = threading.Thread(target=lambda: res.append(subprocess.run(["gdbus", "call", "--session", "-d", "org.kde.KWin", "-o", "/VcHands", "-m", "org.deskhand.Hands.Act", json.dumps({"win": wid, "keys": big})], capture_output=True, text=True).stdout)); th.start()
        typed = ""
        for c, ch in ((30, "a"), (31, "S"), (32, "d"), (33, "F")) * 6:
            up = ch.isupper(); up and user.Key(42, True); user.Key(c, True); time.sleep(.012); user.Key(c, False); up and user.Key(42, False); typed += ch; time.sleep(.012)
        th.join(); time.sleep(.3); t = log("x11"); h = log(me)
        got = [x.split()[1] for x in t if x.startswith("key") and "0x100002" not in x]
        ok(f"[{me}] keys reach the X11 window", "ok" in res[0] and got == ["'H'", "'i'", "'\\x01'"], (res, t))
        hg = "".join(x.split()[1].strip("'") for x in h if x.startswith("key") and "0x100002" not in x)
        ok(f"[{me}] everything the user typed meanwhile is in the user's window, in order", hg == typed, (hg, typed))
        ok(f"[{me}] still the active window", active() == me and kwinbus.script("for (const w of workspace.windowList()) if (w.demandsAttention) out(w.caption)") == [], active())
        user.Key(48, True); user.Key(48, False); ok(f"[{me}] the user's keyboard still the user's (2)", any("'b'" in x for x in log(me)))
        # the user switches windows in the middle of the agent's typing: the rest must go nowhere, least of all to the user
        for n in P: log(n)
        other = "minex" if me == "mine" else "mine"; res = []
        slow = [k for c in range(16, 26) for k in ([c, 1], [0, 30], [c, 0], [0, 30])]
        th = threading.Thread(target=lambda: res.append(subprocess.run(["gdbus", "call", "--session", "-d", "org.kde.KWin", "-o", "/VcHands", "-m", "org.deskhand.Hands.Act", json.dumps({"win": wid, "keys": slow})], capture_output=True, text=True).stdout)); th.start(); time.sleep(.45)
        ok(f"[{me}] a second job meanwhile is told to wait", act({"steps": click(100, 120)}) == "err: busy" and act({"win": wid, "keys": ks}) == "err: busy")
        user.Move(900, 650 if me == "mine" else 200); user.Button(272, True); user.Button(272, False); th.join(); user.Key(48, True); user.Key(48, False); time.sleep(.2)
        a, o = log(me), log(other); ok(f"[{me}] the user switches windows while the agent types", "cut short" in res[0] and active() == other and [x.split()[1] for x in a + o if x.startswith("key")] == ["'b'"], (res, active(), a, o))
        user.Move(hx, hy); user.Button(272, True); user.Button(272, False); time.sleep(.2)
        # an agent opens a menu in a Wayland window; the user keeps typing in the user's; then the agent picks from it by key
        for n in P: log(n)
        act({"steps": [{"t": "move", "x": 300, "y": 300}, {"t": "down", "b": 275}, {"t": "wait", "ms": 40}, {"t": "up", "b": 275}]}); time.sleep(.5)
        for c in (30, 31): user.Key(c, True); user.Key(c, False)
        h = log(me); ok(f"[{me}] the user types while the agent has a menu open", [x.split()[1] for x in h if x.startswith("key")] == ["'a'", "'s'"], h)
        # (that made Qt close the menu, as any program may when the keyboard leaves it.) Undisturbed, keys reach a menu:
        act({"steps": [{"t": "move", "x": 300, "y": 300}, {"t": "down", "b": 275}, {"t": "wait", "ms": 40}, {"t": "up", "b": 275}]}); time.sleep(.5); log("way")
        wid = act({"win": kwinbus.script("for (const w of workspace.windowList()) if (w.caption == 'way') out(w.internalId)")[0], "keys": [[108, 1], [108, 0], [108, 1], [108, 0], [28, 1], [28, 0]]}); t = log("way")
        ok(f"[{me}] the agent picks from its menu by key", "menu two" in t, (wid, t))
        user.Key(48, True); user.Key(48, False); ok(f"[{me}] and the user still types in the user's", any("'b'" in x for x in log(me)))
    r = act({"steps": click(100, 120, b=274)}); ok("a window that closes on the press is a click that worked", r.startswith("ok"), r); time.sleep(.5)
    act({"steps": click(100, 570)}); subprocess.run(["pkill", "-KILL", "-P", str(kwpid), "Xwayland"]); time.sleep(1); ok("Xwayland crashes right after a click: KWin lives", user.Pos() != "")
    r = act({"steps": click(900, 200)}); ok("and clicks still work", r.startswith("ok"), r)
    user.Button(272, True); t0 = time.time(); r = act({"steps": click(100, 100)}); user.Button(272, False)
    user.Move(900, 200); ok("waits while the user holds a button, then says busy", r == "err: busy", r)
    ok("empty place", act({"steps": click(1500, 420)}).startswith("err: no window"), "")
    res = []
    procs[0].kill(); r = act({"steps": click(100, 120)}); ok("window that just died: no crash", True); time.sleep(.5); ok("KWin alive", active() != "")
finally:
    for p in procs: p.kill()
print("FAILED: " + ", ".join(bad) if bad else "all passed"); sys.exit(bool(bad))
