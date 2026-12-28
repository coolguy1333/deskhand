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


class PointerGoesHome(unittest.TestCase):
    """The user's pointer ends where their own hand left it."""
    SCR = {"left": {"x": 0, "y": 0, "w": 1000, "h": 1000, "f": 1}, "main": {"x": 1000, "y": 0, "w": 2000, "h": 1000, "f": 1}}

    def setUp(self):
        test = self
        self.at, self.pressed = [400, 500], []

        class P:
            e = mock.Mock()

            def move(self, x, y):
                test.at[:] = [x, y]

            def click(self, code, times=1):
                test.pressed.append(tuple(test.at))

            def close(self):
                pass
        s = self.s = vs.Session(self.SCR)
        s.begin = s.note_before = lambda *a, **k: None
        s.point = lambda *a, **k: False
        s._finish = lambda picture: self.seen.append(tuple(self.at))
        self.seen = []
        bor = mock.MagicMock(agent=True, after=None, target=None)
        bor.hidden_by_mine.return_value = False

        def take(cmd):
            s.bor, s.took = bor, 1e12
        s.take = take
        s.pointer = lambda: setattr(s, "p", s.p or P()) or s.p
        for q in (mock.patch.object(vs, "cursor", lambda: list(self.at)), mock.patch.object(vs, "ghost", lambda *a, **k: None),
                  mock.patch.object(vs, "to_global", lambda scr, n, x, y: (scr[n]["x"] + int(x), int(y))),
                  mock.patch.object(vs, "save_target", lambda w: None),
                  mock.patch.dict(os.environ, {"VC_SCREEN_DIR": "/nonexistent/screen"})):
            q.start()
            self.addCleanup(q.stop)
        os.environ.pop("VC_KEEP_POINTER", None)

    def test_after_a_click(self):
        self.s.run("click", ["main", "50", "60"], set())
        self.s.finish()
        self.assertEqual((self.pressed, self.at), ([(1050, 60)], [400, 500]))

    def test_after_hovering_and_the_picture_shows_the_hover(self):
        self.s.run("move", ["main", "50", "60"], set())
        self.s.finish()
        self.assertEqual((self.seen, self.at), ([(1050, 60)], [400, 500]))

    def push(self, dx, dy):
        """The user's hand moves the mouse while the agent's pointer waits to press."""
        def guard(points=None, wid=None):
            self.at[0] += dx
            self.at[1] += dy
        self.s.guard = guard

    def test_the_users_movement_is_kept_and_the_click_still_hits(self):
        self.push(-94, 65)
        self.s.run("click", ["main", "500", "300"], set())
        self.s.finish()
        self.assertEqual((self.pressed, self.at), ([(1500, 300)], [306, 565]))

    def test_never_off_the_desktop(self):
        self.push(-900, 0)
        self.s.run("click", ["main", "1500", "300"], set())
        self.s.finish()
        self.assertEqual(self.at, [0, 500])

    def test_after_hovering_and_waiting(self):
        with mock.patch.object(vs.time, "sleep", lambda t: None):
            self.s.run("move", ["main", "50", "60"], set())
            self.s.run("wait", ["1"], set())
            self.s.finish()
        self.assertEqual((self.seen, self.at), ([(1050, 60)], [400, 500]))

    def test_a_named_window_has_the_focus_before_the_pointer_arrives(self):
        self.s.only, order = "game", []
        real = self.s.place
        self.s.place = lambda x, y: order.append("pointer") or real(x, y)
        with mock.patch.object(vs, "kwin", lambda js: ['{"cls": "game", "title": "", "id": "w1"}']), \
                mock.patch.object(vs.borrow, "activate", lambda w: order.append(w)):
            self.s.run("click", ["main", "50", "60"], set())
        self.assertEqual((order[:2], self.pressed), (["w1", "pointer"], [(1050, 60)]))

    def test_given_back_during_a_wait(self):
        with mock.patch.object(vs.time, "sleep", lambda t: self.seen.append(tuple(self.at)) if t == 7 else None):
            self.s.run("click", ["main", "50", "60"], set())
            self.s.run("wait", ["7"], set())
        self.assertEqual(self.seen, [(400, 500)])


if __name__ == "__main__":
    unittest.main()
