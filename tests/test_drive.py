"""vc-drive's action translation and JSON parsing, and Escape-twice detection."""
import importlib.machinery
import importlib.util
import os
import sys
import tempfile
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
_loader = importlib.machinery.SourceFileLoader("vc_drive", os.path.join(ROOT, "bin", "vc-drive"))
_spec = importlib.util.spec_from_loader("vc_drive", _loader)
drive = importlib.util.module_from_spec(_spec)
_loader.exec_module(drive)

from vc import borrow  # noqa: E402


class FakeSurface(drive.Surface):
    def __init__(self, screen):          # no vc-screen call
        self.screen, self.cli, self.pictures = screen, "x", {}
        self.names = ["left", "main", "touch"]


class Parts(unittest.TestCase):
    def test_screen_actions_get_the_screen(self):
        s = FakeSurface("main")
        self.assertEqual(s._part({"do": "click", "x": 10.4, "y": 20}), ["click", "main", "10", "20"])
        self.assertEqual(s._part({"do": "click", "x": 1, "y": 2, "button": "double"}),
                         ["click", "main", "1", "2", "--double"])
        self.assertEqual(s._part({"do": "scroll", "x": 1, "y": 2, "clicks": -3}), ["scroll", "main", "1", "2", "-3"])
        self.assertEqual(s._part({"do": "type", "text": "a, b"}), ["type", "a, b"])
        self.assertEqual(s._part({"do": "key", "keys": "ctrl+l"}), ["key", "ctrl+l"])
        self.assertIsNone(s._part({"do": "open", "url": "https://x"}))      # desk only

    def test_all_uses_named_screen_else_main(self):
        s = FakeSurface("all")
        self.assertEqual(s._part({"do": "click", "x": 1, "y": 2, "screen": "left"})[:2], ["click", "left"])
        self.assertEqual(s._part({"do": "click", "x": 1, "y": 2})[:2], ["click", "main"])

    def test_desk(self):
        s = FakeSurface(None)
        self.assertEqual(s._part({"do": "click", "x": 5, "y": 6}), ["click", "5", "6"])
        self.assertEqual(s._part({"do": "open", "url": "https://x"}), ["open", "https://x"])
        self.assertEqual(s._part({"do": "wait", "seconds": 99}), ["wait", "10"])
        self.assertIsNone(s._part({"do": "click", "x": "abc", "y": 1}))

    def test_parse(self):
        self.assertEqual(drive.parse('sure {"done": true}'), {"done": True})
        self.assertIsNone(drive.parse("no json"))


class EscEsc(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.old = borrow.ESC_ESC
        borrow.ESC_ESC = os.path.join(self.tmp, "esc-esc")
        borrow._esc_at[0] = 0.0

    def tearDown(self):
        borrow.ESC_ESC = self.old

    def test_twice_quickly(self):
        t = time.time() - 1
        self.assertFalse(borrow.note_key(1, 1))
        self.assertFalse(borrow.note_key(1, 0))          # key up never counts
        self.assertTrue(borrow.note_key(1, 1))
        self.assertTrue(borrow.esc_esc_since(t))
        self.assertFalse(borrow.note_key(1, 1))          # a third press starts over

    def test_slow_or_other_keys(self):
        borrow.note_key(1, 1)
        borrow._esc_at[0] -= 1.0                         # the first press was a second ago
        self.assertFalse(borrow.note_key(1, 1))
        self.assertFalse(borrow.note_key(30, 1))         # 'a'
        self.assertFalse(os.path.exists(borrow.ESC_ESC))


if __name__ == "__main__":
    unittest.main()


class Streaming(unittest.TestCase):
    def test_actions_only_when_complete(self):
        self.assertIsNone(drive.actions_so_far('{"actions":[{"do":"type","text":"a ] b"},{"do":"cli'))
        self.assertEqual(drive.actions_so_far('{"actions":[{"do":"type","text":"a ] b"}],"se'),
                         [{"do": "type", "text": "a ] b"}])
        self.assertEqual(drive.actions_so_far('{"actions":[{"do":"key","keys":"\\\\"}], "see"'), [{"do": "key", "keys": "\\"}])
        self.assertIsNone(drive.actions_so_far('{"see":"x'))
