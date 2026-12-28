"""agents that must wait come back by themselves (COME_BACK / TO) and set reminders (REMIND_USER).
Nothing here starts Claude, writes real state or speaks."""
import os
import sys
import tempfile
import time
import types
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from vc import agents, config, daemon, llm, tools  # noqa: E402

REPORT = """Sliced the benchy and sent it to the P1S. It's printing now, about 48 minutes left.
SPOKEN: The benchy is printing on the P1S, about 48 minutes to go.
COME_BACK: in 55 minutes
TO: check the P1S benchy print and tell them whether it finished or failed
REMIND_USER: in 55 minutes | Take the benchy off the P1S bed"""


class Parse(unittest.TestCase):
    def test_lines_are_read_and_taken_out(self):
        cb, rem, text = agents.parse_followups(REPORT)
        self.assertEqual(cb, {"when": "in 55 minutes",
                              "todo": "check the P1S benchy print and tell them whether it finished or failed"})
        self.assertEqual(rem, [{"when": "in 55 minutes", "text": "Take the benchy off the P1S bed"}])
        self.assertNotIn("COME_BACK", text)
        self.assertNotIn("REMIND_USER", text)
        self.assertTrue(text.endswith("about 48 minutes to go."))      # SPOKEN stays last, so it is read right

    def test_never_and_none(self):
        self.assertEqual(agents.parse_followups("done\nCOME_BACK: never")[0], "never")
        self.assertEqual(agents.parse_followups("All done.\nSPOKEN: Done.")[:2], (None, []))

    def test_markdown_around_the_lines(self):
        cb, _rem, _ = agents.parse_followups("x\n**COME_BACK:** at 3:15 pm\n**TO:** look again")
        self.assertEqual(cb, {"when": "at 3:15 pm", "todo": "look again"})

    def test_hint_only_for_unfinished_sounding_reports(self):
        for t in ("Upload started, about 2 hours left.", "It's still printing.", "I'll check back once it lands.",
                  "Try again in an hour, the API is rate limited."):
            self.assertTrue(agents.LATER_HINT.search(t), t)
        for t in ("Updated the container to 2.3.1 and restarted it.", "Done. Volume is at 40 percent."):
            self.assertFalse(agents.LATER_HINT.search(t), t)

    def test_no_hint_no_claude_call(self):
        with mock.patch.object(llm, "quick") as q:
            self.assertEqual(agents.infer_followups({}, "update x", "Updated it, all good."), (None, []))
            q.assert_not_called()


class When(unittest.TestCase):
    def test_forms(self):
        self.assertEqual(tools.when_seconds("in 40 minutes")[0], 2400)
        self.assertEqual(tools.when_seconds("an hour and a half")[0], 5400)
        self.assertTrue(0 < tools.when_seconds("at 3:15 pm")[0] <= 86400)
        self.assertEqual(tools.when_seconds("soon"), (None, None))


class Schedule(unittest.TestCase):
    """daemon.App.schedule_followups / _agent_back on a stand-in app (no real timers file, no Claude)."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="vc-comeback-")
        for obj, name, val in ((agents, "AGENT_LOG", "agents.log"), (agents, "SAVED", "agents.json"),
                               (config, "LOG", "daemon.log")):
            p = mock.patch.object(obj, name, os.path.join(self.tmp, val))
            p.start()
            self.addCleanup(p.stop)
        self.app = types.SimpleNamespace(timers=[])
        self.app.add_timer = lambda sec, label="", kind="timer", at="", **x: self.app.timers.append(
            dict(id=str(len(self.app.timers)), due=time.time() + sec, label=label, kind=kind, at=at, total=sec, **x))
        resumed = self.resumed = []
        mgr = types.SimpleNamespace(save=lambda: None, changed=lambda *a, **k: None)
        self.agent = types.SimpleNamespace(id="abc123", title="Print a benchy", task="print a benchy", m=mgr,
                                           back_at=0, back_todo="", back_n=0, status="done",
                                           work=self.tmp, inbox=os.path.join(self.tmp, "inbox.txt"),
                                           resume=lambda p: resumed.append(p))
        self.app.agents = types.SimpleNamespace(get=lambda aid: self.agent if aid == "abc123" else None)

    def sched(self, cb, rem=()):
        self.agent.followups = (cb, list(rem))
        return daemon.App.schedule_followups(self.app, self.agent)

    def test_come_back_and_reminder(self):
        said = self.sched({"when": "in 55 minutes", "todo": "check the print"},
                          [{"when": "in 55 minutes", "text": "Take the benchy off the P1S bed"}])
        kinds = sorted(t["kind"] for t in self.app.timers)
        self.assertEqual(kinds, ["agent_back", "timer"])
        self.assertIn("check back in 55 minutes", said)
        self.assertIn("remind you at", said)
        self.assertIn("to take the benchy", said)
        self.assertGreater(self.agent.back_at, time.time())

    def test_new_come_back_replaces_old_and_never_cancels(self):
        self.sched({"when": "in 10 minutes", "todo": "a"})
        self.sched({"when": "in 20 minutes", "todo": "b"})
        backs = [t for t in self.app.timers if t["kind"] == "agent_back"]
        self.assertEqual([t["todo"] for t in backs], ["b"])
        said = self.sched("never")
        self.assertEqual([t for t in self.app.timers if t["kind"] == "agent_back"], [])
        self.assertEqual(self.agent.back_at, 0)
        self.assertIn("won't check back", said)

    def test_due_timer_resumes_same_session(self):
        self.sched({"when": "in 10 minutes", "todo": "check the print"})
        t = self.app.timers.pop()
        with mock.patch.object(llm, "cloud_ok", return_value=True):
            daemon.App._agent_back(self.app, t)
        self.assertEqual(len(self.resumed), 1)
        self.assertIn("check the print", self.resumed[0])
        self.assertEqual(self.agent.back_at, 0)

    def test_busy_agent_waits_and_stopped_agent_does_not_come_back(self):
        self.sched({"when": "in 10 minutes", "todo": "check"})
        t = self.app.timers.pop()
        self.agent.status = "running"
        daemon.App._agent_back(self.app, t)
        self.assertEqual(len(self.app.timers), 1)          # tried again in 2 minutes
        self.assertEqual(self.resumed, [])
        self.agent.status, self.agent.back_at = "stopped", 0   # the user stopped it meanwhile
        daemon.App._agent_back(self.app, self.app.timers.pop())
        self.assertEqual(self.resumed, [])

    def test_cap(self):
        self.agent.back_n = 30
        said = self.sched({"when": "in 10 minutes", "todo": "x"})
        self.assertEqual(self.app.timers, [])
        self.assertIn("30 times", said)

    def test_a_brand_new_agent_can_come_back(self):
        """Its very first COME_BACK used to crash: only agents restored after a daemon restart had back_at."""
        mgr = types.SimpleNamespace(save=lambda: None, changed=lambda *a, **k: None)
        with mock.patch.object(config, "STATE_DIR", self.tmp):
            a = agents.Agent(mgr, "watch the upload", "sonnet")
        self.assertEqual(daemon.App.schedule_followups(self.app, a), "")          # nothing asked for
        a.followups = ({"when": "in 2 hours", "todo": "look again"}, [])
        self.assertIn("check back", daemon.App.schedule_followups(self.app, a))
        self.assertGreater(a.back_at, time.time() + 7000)
        self.assertEqual([t["kind"] for t in self.app.timers], ["agent_back"])


if __name__ == "__main__":
    unittest.main()
