"""Nested KWin only: a Windows program (Wine Notepad, WINEPREFIX set by the caller) is worked in while the user types elsewhere."""
import json, os, subprocess, sys, time
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
import dbus
from dbus.mainloop.glib import DBusGMainLoop
DBusGMainLoop(set_as_default=True)
from vc import kwinbus
assert "wayland-vch" == os.environ.get("WAYLAND_DISPLAY")
HERE = os.path.dirname(os.path.abspath(__file__)); X, OUT = sys.argv[1:3]
b = dbus.SessionBus(); user = dbus.Interface(b.get_object("org.kde.KWin", "/VcUser"), "org.deskhand.User"); user.Plug()
h = dbus.Interface(b.get_object("org.kde.KWin", "/VcHands"), "org.deskhand.Hands"); act = lambda o: str(h.Act(json.dumps(o), timeout=12))
click = lambda x, y: act({"steps": [{"t": "move", "x": x, "y": y}, {"t": "wait", "ms": 60}, {"t": "down"}, {"t": "wait", "ms": 60}, {"t": "up"}, {"t": "wait", "ms": 40}]})
wins = lambda: [r.split("|") for r in kwinbus.script("for (const w of workspace.stackingOrder) {const g=w.clientGeometry; if (w.caption) out([w.caption,w.internalId,g.x,g.y,g.width,g.height,w.active].join('|'))}")]
act_name = lambda: [w[0] for w in wins() if w[6] == "true"]
for plat in ("wayland", "xcb"):
    log = f"/tmp/mine-{plat}"; open(log, "w").close()
    p = [subprocess.Popen(["wine", "notepad"], env=dict(os.environ, DISPLAY=X), stderr=subprocess.DEVNULL)]; time.sleep(5)
    p.append(subprocess.Popen([sys.executable, HERE + "/client.py", "mine", log], env=dict(os.environ, QT_QPA_PLATFORM=plat, DISPLAY=X))); time.sleep(2)
    kwinbus.script("for (const w of workspace.windowList()) if (w.caption=='mine') {w.frameGeometry={x:1000,y:100,width:500,height:400}; workspace.activeWindow=w}"); user.Move(1200, 300); time.sleep(.5)
    n = [w for w in wins() if "Notepad" in w[0]][0]; nx, ny = float(n[2]), float(n[3]); grab = lambda k: kwinbus.grab("Virtual-0").save(f"{OUT}-{plat}-{k}.png")
    print(plat, "click text", click(nx + 200, ny + 200), act_name()); time.sleep(.6); print("  later", act_name())
    print(" type", act({"win": n[1], "keys": [[42, 1], [35, 1], [35, 0], [42, 0], [23, 1], [23, 0]]}), act_name()); time.sleep(.5)
    print(" File menu", click(nx + 16, ny + 10), act_name()); time.sleep(.6); grab(1)
    print(" Open...", click(nx + 45, ny + 50), act_name()); time.sleep(1.2); print("  later", act_name(), [w[0] for w in wins()])
    print(" type in the dialog", act({"win": n[1], "keys": [[45, 1], [45, 0], [21, 1], [21, 0]]}), act_name()); time.sleep(.5); grab(2)
    user.Key(48, True); user.Key(48, False); time.sleep(.3); print(" the user's b:", "key 'b' 0x42" in open(log).read(), "pointer", user.Pos(), "lost focus:", open(log).read().count("DEACT"))
    [q.kill() for q in p]; subprocess.run(["wineserver", "-k"]); time.sleep(1)
