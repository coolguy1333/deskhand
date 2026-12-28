"""Talk to KWin over D-Bus in-process (ideas from DeskDive's KWin backend).

  script(js)        run a KWin script; -> the lines it out()-ed. The script sends them straight back over D-Bus
                    (callDBus to this process), so no qdbus6 processes and no journalctl polling (~5-15 ms
                    instead of ~80-150 ms).
  grab(output)      a picture of one screen through KWin's ScreenShot2 interface -> QImage at the screen's
                    logical size (~5-10 ms instead of ~650 ms for a spectacle run).

Every caller keeps its old way as a fallback: anything here may raise, and then they do it the slow way.
"""
import contextlib
import os
import threading
import time

_lock = threading.Lock()
_bus = None
_lines = {}          # tag -> [lines]
_done = set()
SERVICE, IFACE = "org.kde.KWin", "org.kde.kwin.Scripting"


def bus():
    global _bus
    if _bus is None:
        import dbus
        import dbus.service
        from dbus.mainloop.glib import DBusGMainLoop
        _bus = dbus.SessionBus(mainloop=DBusGMainLoop())

        class Out(dbus.service.Object):
            @dbus.service.method("org.deskhand.Out", in_signature="ss", out_signature="")
            def Line(self, tag, s):
                if s == "__end":
                    _done.add(str(tag))
                else:
                    _lines.setdefault(str(tag), []).append(str(s))

        Out(_bus, "/deskhand/out")
    return _bus


def _pump(until, timeout):
    from gi.repository import GLib
    ctx, end = GLib.MainContext.default(), time.monotonic() + timeout
    while not until() and time.monotonic() < end:
        if not ctx.iteration(False):
            time.sleep(0.002)


def script(js, timeout=3.0):
    """Run js in KWin with out(s) available; -> list of strings. Raises when KWin cannot be reached."""
    import dbus
    with _lock:
        b = bus()
        tag = "vck" + str(time.time_ns())
        run = os.path.join(os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}", "deskhand")
        os.makedirs(run, exist_ok=True)
        path = os.path.join(run, tag + ".js")
        me = b.get_unique_name()
        with open(path, "w") as f:
            f.write("function out(s) { callDBus(%r, '/deskhand/out', 'org.deskhand.Out', 'Line', %r, String(s)); }\n"
                    % (me, tag) + "try {\n" + js + "\n} finally { out('__end'); }\n")
        scripting = dbus.Interface(b.get_object(SERVICE, "/Scripting"), IFACE)
        try:
            sid = int(scripting.loadScript(path, tag, signature="ss"))
            if sid < 0:
                raise RuntimeError("KWin refused the script")
            b.get_object(SERVICE, f"/Scripting/Script{sid}").run(dbus_interface="org.kde.kwin.Script")
            _pump(lambda: tag in _done, timeout)
            if tag not in _done:
                raise TimeoutError("KWin script did not finish")
            return _lines.pop(tag, [])
        finally:
            _done.discard(tag)
            _lines.pop(tag, None)
            try:
                scripting.unloadScript(tag)
            except Exception:  # noqa: BLE001
                pass
            try:
                os.unlink(path)
            except OSError:
                pass


def grab(output, timeout=3.0):
    """-> QImage (logical size, no pointer drawn) of the screen called output (e.g. 'DP-1')."""
    import dbus
    from PySide6.QtGui import QImage
    b = bus()
    r, w = os.pipe()
    try:
        res = b.get_object(SERVICE, "/org/kde/KWin/ScreenShot2").CaptureScreen(
            output, {"include-cursor": False, "native-resolution": False}, dbus.types.UnixFd(w),
            dbus_interface="org.kde.KWin.ScreenShot2", timeout=timeout)
    except BaseException:
        os.close(r)
        raise
    finally:
        os.close(w)
    try:
        if str(res.get("type", "raw")) != "raw":
            raise RuntimeError("unexpected picture type")
        width, height, stride = int(res["width"]), int(res["height"]), int(res["stride"])
        need, buf, end = stride * height, bytearray(), time.monotonic() + timeout
        import select
        while len(buf) < need and time.monotonic() < end:
            if not select.select([r], [], [], max(0.0, end - time.monotonic()))[0]:
                break
            chunk = os.read(r, need - len(buf))
            if not chunk:
                break
            buf += chunk
    finally:
        os.close(r)
    if len(buf) < need:
        raise RuntimeError("short picture")
    img = QImage(bytes(buf), width, height, stride, QImage.Format(int(res["format"])))
    return img.copy()                       # own the pixels (the buffer above goes away)


@contextlib.contextmanager
def hold(js):
    """Keep a KWin script loaded (its signal handlers stay connected) for as long as the with-block runs."""
    import dbus
    with _lock:
        b = bus()
        tag = "vch" + str(time.time_ns())
        d = os.path.join(os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}", "deskhand")
        os.makedirs(d, exist_ok=True)
        path = os.path.join(d, tag + ".js")
        with open(path, "w") as f:
            f.write(js)
        scripting = dbus.Interface(b.get_object(SERVICE, "/Scripting"), IFACE)
        try:
            sid = int(scripting.loadScript(path, tag, signature="ss"))
            if sid >= 0:
                b.get_object(SERVICE, f"/Scripting/Script{sid}").run(dbus_interface="org.kde.kwin.Script")
        finally:
            os.unlink(path)
    try:
        yield
    finally:
        with _lock:
            scripting.unloadScript(tag)
