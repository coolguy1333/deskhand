"""context pass: 'later' schedules a request, 'ignore' stays silent, context_brief lists what was said aloud."""
import os
import sys
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from vc import daemon, tools  # noqa: E402


class FakeApp:
    def __init__(self):
        self.timers = []

    def add_timer(self, seconds, label="", kind="timer", at="", **extra):
        self.timers.append({"due": time.time() + seconds, "label": label, "kind": kind, "at": at, **extra})
        return "t1"

    def cancel_timer(self, tid):
        self.timers = []


class Later(unittest.TestCase):
    def test_at_clock_time(self):
        app = FakeApp()
        r = tools.TOOLS["later"]["fn"](app, request="Restart all my agents", at="3:15 am")
        self.assertTrue(r["ok"])
        t = app.timers[0]
        self.assertEqual((t["kind"], t["request"]), ("do", "Restart all my agents"))
        self.assertIn("restart all my agents", r["say"])

    def test_after_duration(self):
        app = FakeApp()
        r = tools.TOOLS["later"]["fn"](app, request="Turn the music down", after="20 minutes")
        self.assertTrue(r["ok"])
        self.assertAlmostEqual(app.timers[0]["due"] - time.time(), 1200, delta=5)

    def test_needs_a_time(self):
        self.assertFalse(tools.TOOLS["later"]["fn"](FakeApp(), request="x")["ok"])


class Relay(unittest.TestCase):
    def test_the_words_are_not_repeated(self):
        app = daemon.App.__new__(daemon.App)
        app.last, app.cfg = None, {"profiles": []}
        said = "Tell the player to scroll the menus."

        def msg(meant):
            step = {"tool": "agent_tell", "args": {"message": meant, "which": "Player"}, "words": said}
            return app.plan_step(step, said, None, True)[1]["message"]
        self.assertEqual(msg(said + "\n(Meaning: some menus scroll.)"), said + "\n(Meaning: some menus scroll.)")
        self.assertEqual(msg("Scroll the menus, please."), said + "\n(Meaning: Scroll the menus, please.)")
        self.assertEqual(msg(said), said)


class Ignore(unittest.TestCase):
    def test_silent(self):
        r = tools.TOOLS["ignore"]["fn"](None, why="dictation slip")
        self.assertTrue(r["ok"] and r["silent"] and not r["say"])


class Brief(unittest.TestCase):
    def test_said_aloud_and_dictation(self):
        app = daemon.App.__new__(daemon.App)
        now = time.time()
        app.said_aloud = [(now - 30, "Tests pass. Release tonight?", "Test All Apps"), (now - 900, "stale words", "you")]
        app.last_dictation = (now - 5, "Konsole")
        app._names = (now, "")
        b = app.context_brief()
        self.assertIn('agent "Test All Apps"', b)
        self.assertNotIn("stale words", b)
        self.assertIn('into the window "Konsole"', b)


if __name__ == "__main__":
    unittest.main()
