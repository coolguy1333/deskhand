"""vc/hands.py: what goes to a window through the KWin plugin and what still needs the old way. No KWin is touched."""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from vc import hands  # noqa: E402


class Text(unittest.TestCase):
    def test_letters_and_shift(self):
        self.assertEqual(hands.text_keys("aB"), [[30, 1], [30, 0], [42, 1], [48, 1], [48, 0], [42, 0]])

    def test_every_key_comes_up_again(self):
        for text in ("".join(chr(c) for c in range(32, 127)), "a\tb\n"):
            down = []
            for c, v in hands.text_keys(text):
                down.append(c) if v else down.remove(c)
            self.assertEqual(down, [])

    def test_not_on_the_keyboard(self):
        for ch in "é€日İ":
            with self.assertRaises(hands.Fallback):
                hands.text_keys("ok" + ch)


class Combos(unittest.TestCase):
    def test_window_shortcut(self):
        ks = [k for k in hands.combo_keys(["KEY_LEFTCTRL", "KEY_S"]) if k[0]]
        self.assertEqual(ks, [[29, 1], [31, 1], [31, 0], [29, 0]])

    def test_desktop_shortcuts_go_the_old_way(self):
        for names in (["KEY_LEFTMETA"], ["KEY_LEFTALT", "KEY_TAB"], ["KEY_LEFTALT", "KEY_F4"], ["KEY_SYSRQ"],
                      ["KEY_LEFTCTRL", "KEY_LEFTALT", "KEY_T"]):
            with self.assertRaises(hands.Fallback):
                hands.combo_keys(names)


class Answers(unittest.TestCase):
    def run_with(self, *answers):
        with mock.patch.object(hands, "_call", side_effect=list(answers)) as c, mock.patch.object(hands.time, "sleep"):
            try:
                return hands.click(1, 2), c.call_count
            except (hands.Busy, hands.Fallback) as e:
                return type(e), c.call_count

    def test_answers(self):
        self.assertEqual(self.run_with("ok {w}"), ("{w}", 1))
        self.assertEqual(self.run_with("err: busy", "ok {w}"), ("{w}", 2))
        self.assertEqual(self.run_with(*["err: busy"] * 3), (hands.Busy, 3))
        self.assertEqual(self.run_with("err: cut short: the user used the mouse"), (hands.Busy, 1))    # may have counted: never twice
        self.assertEqual(self.run_with("err: the window closed"), (hands.Busy, 1))       # not onto what is under it
        self.assertEqual(self.run_with("err: title bar"), (hands.Fallback, 1))
        self.assertEqual(self.run_with("err: the screen is locked"), (hands.Busy, 1))

    def test_keys_need_a_window(self):
        with self.assertRaises(hands.Fallback):
            hands.keys(None, [[30, 1], [30, 0]])

    def test_long_text_in_pieces_and_never_twice(self):
        ks = hands.text_keys("a" * 100)
        with mock.patch.object(hands, "_call", side_effect=["ok {w}", "ok {d}", "ok {d}", "ok {d}"]) as c:
            self.assertEqual(hands.keys("{w}", ks), "{d}")
            self.assertEqual([k for x in c.call_args_list for k in x[0][0]["keys"]], ks)
        with mock.patch.object(hands, "_call", side_effect=["ok {w}", "err: that window is gone"]), \
                self.assertRaises(hands.Busy):
            hands.keys("{w}", ks)


class SlowGame(unittest.TestCase):
    """A game at 18 fps looks at the mouse and keys every 55 ms: a shorter press is never seen."""
    def test_presses_last_longer_than_a_frame(self):
        import importlib.machinery
        import importlib.util
        import time
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        for tool, cls in (("vc-screen", "Pointer"), ("vc-desk", "Desk")):
            ld = importlib.machinery.SourceFileLoader(tool.replace("-", "_") + "_slow", os.path.join(root, "bin", tool))
            m = importlib.util.module_from_spec(importlib.util.spec_from_loader(ld.name, ld))
            ld.exec_module(m)
            C = getattr(m, cls)
            p, seen = C.__new__(C), []
            p.button = lambda code, down, seen=seen: seen.append((down, time.monotonic()))
            p.click(1, 2)
            for a, b in ((0, 1), (2, 3)):
                self.assertTrue(seen[a][0] and not seen[b][0])
                self.assertGreater(seen[b][1] - seen[a][1], 0.08, tool)
            self.assertLess(seen[2][1] - seen[0][1], 0.35, "still a double click")


if __name__ == "__main__":
    unittest.main()
