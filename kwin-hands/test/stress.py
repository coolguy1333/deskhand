"""Nested KWin only: windows die and appear, the user moves/clicks/types at random, agents click/drag/type at random. KWin must
live, and at the end the user's pointer, click and keys must work and nothing may be stuck."""
import json, os, random, subprocess, sys, threading, time, tempfile
import dbus
assert "wayland-vch" == os.environ.get("WAYLAND_DISPLAY")
HERE = os.path.dirname(os.path.abspath(__file__)); D = tempfile.mkdtemp(); X = sys.argv[1]; end = time.time() + float(sys.argv[2])
b = dbus.SessionBus(); user = dbus.Interface(b.get_object("org.kde.KWin", "/VcUser"), "org.deskhand.User"); user.Plug()
R = random.Random(7); stats = {}
def client(i, pl): return subprocess.Popen([sys.executable, HERE + "/client.py", f"c{i}", f"{D}/c{i}"], env=dict(os.environ, QT_QPA_PLATFORM=pl, DISPLAY=X), stderr=subprocess.DEVNULL)
def agent(seed):
    r = random.Random(seed); bus = dbus.SessionBus(private=True); h = dbus.Interface(bus.get_object("org.kde.KWin", "/VcHands"), "org.deskhand.Hands"); ids = [""]
    while time.time() < end:
        x, y = r.randrange(1600), r.randrange(900)
        if r.random() < .6: o = {"steps": [{"t": "move", "x": x, "y": y}, {"t": "wait", "ms": 30}, {"t": "down"}, {"t": "move", "x": x + r.randrange(-300, 300), "y": y + 50}, {"t": "wait", "ms": r.randrange(120)}, {"t": "up", "b": r.choice([272, 273])}, {"t": "wheel", "n": 1}]}
        else: o = {"win": r.choice(ids[-6:]), "keys": [[42, 1], [30, 1], [0, r.randrange(80)], [30, 0], [31, 1]]}
        try: a = str(h.Act(json.dumps(o), timeout=15))
        except dbus.DBusException as e: a = "EXC " + str(e)[:60]
        if a.startswith("ok "): ids.append(a[3:]); a = "ok"
        stats[a] = stats.get(a, 0) + 1
ths = [threading.Thread(target=agent, args=(i,)) for i in range(2)]; [t.start() for t in ths]
cs = [client(i, ("wayland", "xcb")[i % 2]) for i in range(5)]; n = 5; t = time.time()
while time.time() < end:
    q = R.random()
    if q < .8: user.Move(R.randrange(1600), R.randrange(900))
    elif q < .9: user.Button(272, True); time.sleep(R.random() * .05); user.Button(272, False)
    else: user.Key(48, True); user.Key(48, False)
    time.sleep(.008)
    if time.time() - t > .9: t = time.time(); c = cs.pop(R.randrange(5)); c.kill(); c.wait(); cs.append(client(n, R.choice(("wayland", "xcb")))); n += 1
[x.join() for x in ths]; [c.kill() for c in cs]; time.sleep(1); print(stats, n, "windows"); c = client(999, "wayland"); time.sleep(1.5)
from dbus.mainloop.glib import DBusGMainLoop
user.Move(800, 450)
sys.path.insert(0, HERE + "/../.."); from vc import kwinbus
dbus.set_default_main_loop(DBusGMainLoop()); kwinbus._bus = None
user.Button(272, True); user.Button(272, False); user.Key(48, True); user.Key(48, False); time.sleep(.4); print(open(f"{D}/c999").read().split("\n")); c.kill()
