"""vc/borrow.py: typing while an agent acts. No real device is touched: keyboards are pipes, the replay keyboard a list."""
import os
import struct
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from vc import borrow  # noqa: E402


class Keyboard:
    def __init__(self, path="kbd"):
        self.path = path
        self.fd, self.w = os.pipe()
        self.down, self.grabbed = set(), False

    def press(self, code):
        """Down and up, as one key press."""
        for v in (1, 0):
            os.write(self.w, struct.pack("iii", 1, code, v) + struct.pack("iii", 0, 0, 0))

    def read(self):
        raw = os.read(self.fd, 12 * 64)
        return [types.SimpleNamespace(type=t, code=c, value=v) for t, c, v in struct.iter_unpack("iii", raw)]

    def active_keys(self):
        return list(self.down)

    def grab(self):
        self.grabbed = True

    def ungrab(self):
        self.grabbed = False

    def close(self):
        pass


class Replay:
    def __init__(self, kbd, out):
        self.kbd, self.out = kbd, out

    def write(self, t, c, v):
        if t == 1 and v == 1:
            self.out.append((c, self.kbd.grabbed))

    def syn(self):
        pass

    def close(self):
        pass


class Typing(unittest.TestCase):
    def setUp(self):
        self.k, self.out = Keyboard(), []
        ui = types.SimpleNamespace(from_device=lambda d, name: Replay(d, self.out))
        for p in (mock.patch.object(borrow, "_his_devices", lambda with_mouse=True: [self.k]),
                  mock.patch.dict(sys.modules, {"evdev": types.SimpleNamespace(
                      UInput=ui, ecodes=types.SimpleNamespace(EV_KEY=1, EV_MSC=4, KEY_ESC=1))})):
            p.start()
            self.addCleanup(p.stop)

    def test_keys_pressed_during_the_replay_stay_in_order(self):
        h = borrow.Hold()
        h.__enter__()
        for c in (20, 21):
            self.k.press(c)
        time.sleep(0.05)
        threading.Timer(0.08, self.k.press, (25,)).start()       # while the replay keyboard is being set up
        h.__exit__(None, None, None)
        self.assertEqual([c for c, _ in self.out], [20, 21, 25])
        self.assertTrue(all(g for _, g in self.out))             # all of it before the real keyboard was let go
        self.assertFalse(self.k.grabbed)

    def test_an_agent_waits_for_a_pause_in_the_typing(self):
        stop = time.time() + 0.6

        def typist():
            while time.time() < stop:
                self.k.press(30)
                time.sleep(0.1)
        with mock.patch.object(borrow, "idle_ms", lambda: 100), mock.patch.object(borrow, "TYPING_GAP", 0.3):
            t = threading.Thread(target=typist)
            t.start()
            h = borrow.Hold(typing=True)
            h.__enter__()
            self.assertGreaterEqual(time.time(), stop + 0.1)
            t.join()
            h.__exit__(None, None, None)
        self.assertEqual(self.out, [])                           # those keys went to the user's window by themselves

    def test_a_moving_mouse_is_not_typing(self):
        with mock.patch.object(borrow, "idle_ms", lambda: 100):
            t = time.time()
            with borrow.Hold(typing=True):
                self.assertLess(time.time() - t, 0.5)

    def test_no_wait_when_nobody_types(self):
        with mock.patch.object(borrow, "idle_ms", lambda: 60_000):
            t = time.time()
            h = borrow.Hold(typing=True)
            h.__enter__()
            self.assertLess(time.time() - t, 0.2)
            h.__exit__(None, None, None)


class GivesTheFocusBack(unittest.TestCase):
    def desk(self, late):
        """Fake windows: "users" has the focus, the agent clicks in "game"; late = the game takes it once more."""
        self.focus, self.given = "users", []

        def activate(wid):
            self.given.append(wid)
            self.focus = "game" if late and len(self.given) == 1 else wid
            return True
        for p in (mock.patch.object(borrow, "active", lambda: {"id": self.focus}),
                  mock.patch.object(borrow, "activate", activate),
                  mock.patch.object(borrow, "new_burst", lambda: "1"), mock.patch.object(borrow.Borrow, "_watch", lambda s: None),
                  mock.patch.object(borrow, "idle_ms", lambda: 3_600_000)):       # nobody at the keyboard for an hour
            p.start()
            self.addCleanup(p.stop)
        b = borrow.Borrow(hold=False, typing=True)
        with b:
            self.focus = "game"
        b.recheck()
        return b

    def test_even_when_the_user_only_watches(self):
        self.desk(late=False)
        self.assertEqual((self.focus, self.given), ("users", ["users"]))

    def test_again_when_the_game_takes_it_late(self):
        self.desk(late=True)
        self.assertEqual((self.focus, self.given), ("users", ["users", "users"]))


class LateFocus(unittest.TestCase):
    def setUp(self):
        self.focus, self.on_it = "game", False
        d = tempfile.mkdtemp()

        def activate(w):
            self.focus = w
            return True
        for p in (mock.patch.object(borrow, "BURST_FILE", os.path.join(d, "last-burst")),
                  mock.patch.object(borrow, "active", lambda: {"id": self.focus}),
                  mock.patch.object(borrow, "activate", activate),
                  mock.patch.object(borrow, "_over", lambda w: self.on_it)):
            p.start()
            self.addCleanup(p.stop)

    def test_a_game_that_takes_it_a_second_later(self):
        self.focus = "users"
        threading.Timer(0.2, lambda: setattr(self, "focus", "game")).start()
        borrow.give_back_late("users", "game", borrow.new_burst(), late=0.5)
        self.assertEqual(self.focus, "users")

    def test_never_during_the_next_burst(self):
        old = borrow.new_burst()
        time.sleep(0.001)
        borrow.new_burst()
        borrow.give_back_late("users", "game", old, late=0.3)
        self.assertEqual(self.focus, "game")

    def test_the_user_went_there(self):
        self.on_it = True
        borrow.give_back_late("users", "game", borrow.new_burst(), late=0.3)
        self.assertEqual(self.focus, "game")


class OwnDevices(unittest.TestCase):
    def test_the_assistants_own_pointer_is_never_held(self):
        def dev(name, phys):
            return types.SimpleNamespace(name=name, phys=phys)
        self.assertTrue(borrow._ours(dev("deskhand pointer", "py-evdev-uinput")))
        self.assertTrue(borrow._ours(dev("voice-control replay", "")))
        self.assertFalse(borrow._ours(dev("A Keyboard", "usb-0000:00:00.0-1/input0")))


if __name__ == "__main__":
    unittest.main()
