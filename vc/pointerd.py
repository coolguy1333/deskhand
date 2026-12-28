"""The assistant's virtual pointer + keyboard, kept alive between vc-screen runs.

vc-screen used to create a new uinput device for every action and wait 0.3 s for KWin to notice it. This small
process keeps one device and writes the events vc-screen sends it, so an action starts at once. It runs as the user
unit vc-pointer (started on demand by vc-screen), and quits after IDLE seconds without use, removing the device.

Protocol: SOCK_SEQPACKET at $XDG_RUNTIME_DIR/deskhand/pointer.sock. One JSON message
{"size": [W, H], "ev": [[type, code, value], ...]} -> b"ok" once the events are written (or b"err: …").
The absolute range is the whole desktop (W x H); a different size recreates the device.
"""
import json
import os
import socket
import sys
import time

RUN = os.path.join(os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}", "deskhand")
SOCK = os.path.join(RUN, "pointer.sock")
IDLE = 300
DEV_WAIT = float(os.environ.get("VC_DEV_WAIT", "0.3"))    # KWin needs a moment to notice a new device
NAME = os.environ.get("VC_POINTER_NAME", "deskhand pointer")


class Device:
    def __init__(self):
        self.ui, self.size = None, None
        self.down = set()                                # every key and button held right now

    def ensure(self, w, h):
        from evdev import AbsInfo, UInput, ecodes as e
        if self.ui is not None and self.size == (w, h):
            return
        self.close()
        keys = [c for n, c in e.ecodes.items() if n.startswith("KEY_") and isinstance(c, int) and c < 249]
        cap = {e.EV_KEY: [e.BTN_LEFT, e.BTN_RIGHT, e.BTN_MIDDLE] + keys,
               e.EV_ABS: [(e.ABS_X, AbsInfo(0, 0, w - 1, 0, 0, 0)), (e.ABS_Y, AbsInfo(0, 0, h - 1, 0, 0, 0))],
               e.EV_REL: [e.REL_WHEEL, e.REL_HWHEEL]}
        self.ui = UInput(cap, name=NAME, vendor=0x1209, product=0x5643)
        self.size = (w, h)
        time.sleep(DEV_WAIT)

    def write(self, events):
        for t, c, v in events:
            t, c, v = int(t), int(c), int(v)
            self.ui.write(t, c, v)
            if t == 1:                                   # EV_KEY
                (self.down.add if v else self.down.discard)(c)

    def release_all(self):
        """Never leave a button or key held (a client that died mid-click)."""
        if self.ui is None:
            return
        from evdev import ecodes as e
        try:
            # whatever is down, not only modifiers (an Esc cut off half way repeated for 5 minutes)
            for c in self.down | {e.BTN_LEFT, e.BTN_RIGHT, e.BTN_MIDDLE, e.KEY_LEFTCTRL, e.KEY_LEFTSHIFT, e.KEY_LEFTALT,
                                  e.KEY_LEFTMETA, e.KEY_RIGHTCTRL, e.KEY_RIGHTSHIFT, e.KEY_RIGHTALT}:
                self.ui.write(e.EV_KEY, c, 0)
            self.ui.syn()
            self.down.clear()
        except OSError:
            pass

    def close(self):
        if self.ui is not None:
            self.release_all()
            time.sleep(0.05)
            try:
                self.ui.close()
            except OSError:
                pass
        self.ui, self.size = None, None
        self.down.clear()


def serve():
    os.makedirs(RUN, exist_ok=True)
    try:
        os.unlink(SOCK)
    except OSError:
        pass
    old = os.umask(0o077)
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET)
    srv.bind(SOCK)
    os.umask(old)
    srv.listen(4)
    srv.settimeout(IDLE)
    dev = Device()
    try:
        while True:
            try:
                conn, _ = srv.accept()
            except socket.timeout:
                return                                   # idle: go away, the device with it
            with conn:
                conn.settimeout(30)
                while True:
                    try:
                        msg = conn.recv(1 << 20)
                    except (OSError, socket.timeout):
                        break
                    if not msg:
                        break
                    try:
                        m = json.loads(msg)
                        dev.ensure(*[int(v) for v in m["size"]])
                        dev.write(m.get("ev", []))
                        conn.send(b"ok")
                    except Exception as err:  # noqa: BLE001
                        try:
                            conn.send(f"err: {err}".encode()[:500])
                        except OSError:
                            break
                dev.release_all()                        # the client is gone: nothing stays pressed
    finally:
        dev.close()
        try:
            os.unlink(SOCK)
        except OSError:
            pass


if __name__ == "__main__":
    if "--sock" in sys.argv:                             # tests: a private socket
        SOCK = sys.argv[sys.argv.index("--sock") + 1]
    serve()
