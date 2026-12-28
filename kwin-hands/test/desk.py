"""Nested KWin only: does a rootful Xwayland (an agent desk) take the user's focus when it starts? Without quiet() it does."""
import contextlib, os, subprocess, sys, tempfile, time
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
from vc import hands, kwinbus
assert "wayland-vch" == os.environ.get("WAYLAND_DISPLAY")


@contextlib.contextmanager
def hold(js):
    """Keep a KWin script loaded, so its signal handlers stay connected."""
    with tempfile.NamedTemporaryFile("w", suffix=".js") as f:
        f.write(js); f.flush()
        scr = b.get_object("org.kde.KWin", "/Scripting"); i = "org.kde.kwin.Scripting"
        sid = int(scr.loadScript(f.name, "hands-test", signature="ss", dbus_interface=i))
        b.get_object("org.kde.KWin", f"/Scripting/Script{sid}").run(dbus_interface="org.kde.kwin.Script")
    try: yield
    finally: scr.unloadScript("hands-test", dbus_interface=i)


b = kwinbus.bus(); js = "function out(s){callDBus('%s','/deskhand/out','org.deskhand.Out','Line','w',String(s));} workspace.windowActivated.connect(w=>out(w?w.caption:'-'));" % b.get_unique_name()
p = [subprocess.Popen([sys.executable, os.path.dirname(os.path.abspath(__file__)) + "/client.py", "mine", "/dev/null"], env=dict(os.environ, QT_QPA_PLATFORM="wayland"))]; time.sleep(2); bad = 0
with hold(js):
    for q, n in ((0, 1), (1, 1), (1, 2), (0, 1)):
        kwinbus._lines["w"] = []
        for i in range(n):
            q and hands.quiet(); p.append(subprocess.Popen(["Xwayland", f":{90 + len(p)}", "-geometry", "300x200", "-decorate", "-ac", "-noreset"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
        kwinbus._pump(lambda: False, 2.5); got = [x for x in kwinbus._lines["w"] if "Xwayland" in x]; good = bool(got) != bool(q); bad += not good
        print("PASS" if good else "FAIL", f"quiet={q} desks={n}", "took the focus:", got); kwinbus.script("for (const w of workspace.windowList()) if (w.caption=='mine') workspace.activeWindow=w")
[x.kill() for x in p]; sys.exit(bool(bad))
