"""bin/vc-screen: an agent's key only goes into a window it picked. Nothing is pressed: every hand is a stub."""
import importlib.machinery
import importlib.util
import os
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
loader = importlib.machinery.SourceFileLoader("vc_screen_keys", os.path.join(HERE, "..", "bin", "vc-screen"))
spec = importlib.util.spec_from_loader("vc_screen_keys", loader)
vs = importlib.util.module_from_spec(spec)
loader.exec_module(vs)


class Keys(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.mkdtemp()
        self.target = os.path.join(tmp, "screen-target")
        self.pressed = []
        s = self.s = vs.Session({})
        s.begin = s.show_here = s.note_before = lambda *a, **k: None
        s.last_screen = lambda: "main"
        s.take = lambda cmd: None
        s.pointer = lambda: mock.Mock(combo=self.pressed.append)
        for p in (mock.patch.object(vs, "TARGET", self.target), mock.patch.object(vs.hands, "available", lambda: False),
                  mock.patch.dict(os.environ, {"VC_SCREEN_DIR": os.path.join(tmp, "screen")})):
            p.start()
            self.addCleanup(p.stop)

    def test_refused_before_any_click(self):
        with self.assertRaises(SystemExit):
            self.s.run("key", ["esc"], set())
        self.assertEqual(self.pressed, [])
        self.assertFalse(os.path.exists(self.target))

    def test_pressed_once_a_window_is_picked(self):
        with open(self.target, "w") as f:
            f.write("{window-id}")
        self.s.run("key", ["esc"], set())
        self.assertEqual(self.pressed, ["esc"])

    def test_pressed_after_a_click_in_the_same_run(self):
        self.s.clicked = True
        self.s.run("key", ["esc"], set())
        self.assertEqual(self.pressed, ["esc"])

    def test_desktop_shortcut_needs_no_window(self):
        self.s.run("key", ["alt+tab"], set())
        self.assertEqual(self.pressed, ["alt+tab"])

    def test_the_users_own_request_is_not_limited(self):
        del os.environ["VC_SCREEN_DIR"]
        self.s.run("key", ["esc"], set())
        self.assertEqual(self.pressed, ["esc"])

    def test_a_refusal_does_not_adopt_the_users_window(self):
        b = mock.MagicMock(after={"id": "theirs"}, target=None)
        self.s.bor = b
        self.s.end(save=False)
        self.assertFalse(os.path.exists(self.target))
        self.s.bor = b
        self.s.end()                                      # only moved or scrolled: that picks nothing either
        self.assertFalse(os.path.exists(self.target))


class OnlyIn(unittest.TestCase):
    """--in: a click meant for a game that had closed must not land in the window behind it."""
    GAME = '{"cls": "steam_app_1", "title": "The Game"}'
    OTHER = '{"cls": "org.kde.konsole", "title": "Agent: The work"}'

    def session(self, *tops, only="steam_app_1"):
        s = vs.Session({})
        s.only, s.done = only, []
        s.end = lambda save=True: s.done.append(("end", save))
        self.asked = []
        p = mock.patch.object(vs, "kwin", lambda js: self.asked.append(js) or list(tops))
        p.start()
        self.addCleanup(p.stop)
        return s

    def test_right_window(self):
        self.session(self.GAME).guard([(1, 2)])
        self.session(self.GAME, only="the game").guard([(1, 2)])
        self.assertEqual(len(self.asked), 1)

    def test_refused_and_everything_handed_back(self):
        s = self.session(self.OTHER)
        with self.assertRaises(SystemExit):
            s.guard([(1, 2)])
        self.assertEqual((s.done, s.refused), ([("end", False)], True))

    def test_both_ends_of_a_drag(self):
        with self.assertRaises(SystemExit):
            self.session(self.GAME, self.OTHER).guard([(1, 2), (3, 4)])

    def test_keys_need_the_focus(self):
        with mock.patch.object(vs.borrow, "active", lambda: {"id": "x", "cls": "firefox", "title": "Mail"}):
            with self.assertRaises(SystemExit):
                self.session().guard()
            self.session(only="firefox").guard()

    def test_not_asked_without_a_name(self):
        self.session(self.OTHER, only="").guard([(1, 2)])
        self.assertEqual(self.asked, [])


if __name__ == "__main__":
    unittest.main()
