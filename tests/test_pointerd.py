"""vc/pointerd.py: the resident virtual pointer. The test device is grabbed (EVIOCGRAB) the moment it appears, so
KWin never sees its events: nothing on the real screens moves."""
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
NAME = "vc-pointerd-test-%d" % os.getpid()


def find_dev():
    import evdev
    for p in evdev.list_devices():
        d = evdev.InputDevice(p)
        if d.name == NAME:
            return d
        d.close()


@unittest.skipUnless(os.access("/dev/uinput", os.W_OK), "needs /dev/uinput")
class PointerD(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.sock_path = os.path.join(self.tmp, "p.sock")
        env = dict(os.environ, VC_POINTER_NAME=NAME, VC_DEV_WAIT="0")
        self.proc = subprocess.Popen([sys.executable, "-m", "vc.pointerd", "--sock", self.sock_path], cwd=ROOT,
                                     env=env)
        for _ in range(100):
            if os.path.exists(self.sock_path):
                break
            time.sleep(0.02)
        self.s = socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        self.s.connect(self.sock_path)

    def tearDown(self):
        self.s.close()
        self.proc.terminate()
        self.proc.wait(5)

    def send(self, ev, size=(1000, 800)):
        self.s.send(json.dumps({"size": list(size), "ev": ev}).encode())
        return self.s.recv(600)

    def test_events_arrive_and_device_is_reused(self):
        from evdev import ecodes as e
        self.assertEqual(self.send([]), b"ok")          # creates the device
        dev = None
        for _ in range(50):
            dev = find_dev()
            if dev:
                break
            time.sleep(0.02)
        self.assertIsNotNone(dev)
        dev.grab()                                       # keep it away from KWin
        try:
            self.assertEqual(dev.absinfo(e.ABS_X).max, 999)
            path = dev.path
            self.assertEqual(self.send([[e.EV_ABS, e.ABS_X, 123], [e.EV_ABS, e.ABS_Y, 45], [e.EV_SYN, 0, 0],
                                        [e.EV_KEY, e.BTN_LEFT, 1], [e.EV_SYN, 0, 0]]), b"ok")
            got = []
            end = time.time() + 2
            while time.time() < end and (e.EV_KEY, e.BTN_LEFT, 1) not in got:
                ev = dev.read_one()
                if ev:
                    got.append((ev.type, ev.code, ev.value))
                else:
                    time.sleep(0.005)
            self.assertIn((e.EV_ABS, e.ABS_X, 123), got)
            self.assertIn((e.EV_KEY, e.BTN_LEFT, 1), got)
            # same size: same device (no 0.3 s wait for a new one)
            self.assertEqual(self.send([]), b"ok")
            self.assertEqual(find_dev().path, path)
            # the client goes away mid-click: the button must not stay held
            self.s.close()
            end, released = time.time() + 2, False
            while time.time() < end and not released:
                ev = dev.read_one()
                if ev and (ev.type, ev.code, ev.value) == (e.EV_KEY, e.BTN_LEFT, 0):
                    released = True
                elif not ev:
                    time.sleep(0.005)
            self.assertTrue(released)
            self.s = socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET)
            self.s.connect(self.sock_path)
        finally:
            try:
                dev.ungrab()
            except OSError:
                pass

    def test_a_key_cut_off_half_way_comes_up(self):
        """The client was killed between Esc down and Esc up; Esc repeated until the 5-minute idle exit."""
        from evdev import ecodes as e
        self.assertEqual(self.send([]), b"ok")
        dev = None
        for _ in range(50):
            dev = find_dev()
            if dev:
                break
            time.sleep(0.02)
        self.assertIsNotNone(dev)
        dev.grab()
        try:
            self.assertEqual(self.send([[e.EV_KEY, e.KEY_ESC, 1], [e.EV_SYN, 0, 0]]), b"ok")
            self.assertIn(e.KEY_ESC, dev.active_keys())
            self.s.close()
            end = time.time() + 2
            while time.time() < end and dev.active_keys():
                time.sleep(0.005)
            self.assertEqual(dev.active_keys(), [])
        finally:
            try:
                dev.ungrab()
            except OSError:
                pass

    def test_bad_message(self):
        self.s.send(b"not json")
        self.assertTrue(self.s.recv(600).startswith(b"err"))


if __name__ == "__main__":
    unittest.main()
