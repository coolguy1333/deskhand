"""Sleep after the upload: network idle detection, verdicts from the check agent, countdown, cancel.
python3 -m unittest discover -s tests   (nothing real: no agents, no suspend, no systemctl, temp log)
"""
import os
import sys
import tempfile
import time
import types
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from vc import config, intent, sleepwatch as sw, tools  # noqa: E402


class FakeAgent(types.SimpleNamespace):
    pass


class FakeApp:
    """Just enough of the daemon: timers, agents, say/record."""

    def __init__(self):
        self.timers, self.said, self.launched, self.records = [], [], [], []
        self.agents = types.SimpleNamespace(launch=self._launch, get=self._get, running=self._running)
        self._agents = []
        self.away = False
        self.cfg = {}

    def _launch(self, task, model, screen=False, title=None, prompt=None, effort=None):
        a = FakeAgent(id=f"a{len(self._agents)}", title=title, status="running", report="", spoken="",
                      model=model, prompt=prompt)
        self._agents.append(a)
        self.launched.append(a)
        return a

    def _get(self, aid):
        return next((a for a in self._agents if a.id == aid), None)

    def _running(self):
        return [a for a in self._agents if a.status in ("starting", "running", "waiting")]

    def add_timer(self, seconds, label="", kind="timer", at="", **extra):
        tid = f"t{len(self.timers)}"
        self.timers.append({"id": tid, "due": time.time() + seconds, "label": label, "kind": kind, **extra})
        return tid

    def cancel_timers(self, label="", kind=""):
        n = len(self.timers)
        self.timers = [t for t in self.timers if not (t.get("kind") == kind or (label and label in t["label"]))]
        return n - len(self.timers)

    def _save_timers(self):
        pass

    def say(self, text):
        self.said.append(text)

    def _user_away(self):
        return self.away

    def record(self, *a):
        self.records.append(a)


class Base(unittest.TestCase):
    def setUp(self):
        d = tempfile.mkdtemp(prefix="vc-sw-t-")
        self.patches = [mock.patch.object(config, "LOG", os.path.join(d, "daemon.log")),
                        mock.patch.object(sw, "inhibit", lambda on: self.inh.append(on)),
                        mock.patch.object(sw, "_notify", lambda msg: None),
                        mock.patch.object(sw.llm, "cloud_ok", lambda: True),
                        mock.patch.object(sw.subprocess, "Popen", self.popen),
                        mock.patch.object(sw, "_suspend", lambda: self.cmds.append(["systemctl", "suspend"])),
                        mock.patch.object(sw, "claude_busy", lambda app: list(self.busy)),
                        mock.patch.object(sw.llm, "agent_model", lambda cfg, **k: "sonnet")]
        self.busy = []
        self.inh, self.cmds, self.tx = [], [], 0
        for p in self.patches:
            p.start()
        self.clock = 1_000_000.0
        self.patches.append(mock.patch.object(sw.time, "time", lambda: self.clock))
        self.patches[-1].start()
        self.patches.append(mock.patch.object(sw, "read_tx", lambda: self.tx))
        self.patches[-1].start()
        self.app = FakeApp()

    def tearDown(self):
        for p in self.patches:
            p.stop()

    def popen(self, cmd, **kw):
        self.cmds.append(cmd)

    def run_for(self, seconds, bps):
        """Network sends bps for `seconds`, ticking every 30 s."""
        for _ in range(int(seconds // 30)):
            self.clock += 30
            self.tx += int(bps * 30)
            for t in list(self.app.timers):
                if t["kind"] == sw.KIND:
                    sw.tick(self.app, t)

    def finish(self, verdict, spoken=""):
        a = self.app.launched[-1]
        a.status, a.report, a.spoken = "done", f"Looked.\nSLEEPWATCH: {verdict}", spoken
        return sw.on_agent_done(self.app, a)

    def watch(self):
        return next((t for t in self.app.timers if t["kind"] == sw.KIND), None)

    def suspended(self):
        return ["systemctl", "suspend"] in self.cmds


class Flow(Base):
    def test_full_night(self):
        sw.start(self.app, "your Drive upload")
        self.assertEqual(len(self.app.launched), 1)                  # first look straight away
        self.assertTrue(self.inh[-1])                                # KDE idle sleep held off
        self.assertTrue(self.finish("RUNNING", "Your Drive upload is at 3 of 40 files."))
        self.assertIn("sleep when it's done", self.app.said[-1])
        self.run_for(3600, 5e6)                                      # an hour of 5 MB/s
        self.assertEqual(len(self.app.launched), 2)                  # the hourly safety look
        self.finish("RUNNING")
        self.run_for(660, 2000)                                      # it stops (looks are >= 10 min apart)
        self.assertEqual(len(self.app.launched), 3)                  # network quiet -> confirm look
        self.finish("DONE", "All 40 files are uploaded.")
        self.assertEqual(self.watch()["phase"], "countdown")
        self.assertFalse(self.suspended())
        self.run_for(90, 0)
        self.assertTrue(self.suspended())
        self.assertIsNone(self.watch())
        self.assertFalse(self.inh[-1])

    def test_failed_never_sleeps(self):
        sw.start(self.app, "your upload")
        self.finish("RUNNING")
        self.run_for(660, 0)
        self.assertEqual(len(self.app.launched), 2)
        self.finish("FAILED", "Drive says 2 uploads failed.")
        self.run_for(600, 0)
        self.assertFalse(self.suspended())
        self.assertIsNone(self.watch())
        self.assertIn("didn't put the PC to sleep", self.app.said[-1])

    def test_still_running_when_network_dips(self):
        sw.start(self.app, "your upload")
        self.finish("RUNNING")
        self.run_for(1200, 5e6)
        self.run_for(300, 0)
        n = len(self.app.launched)
        self.finish("RUNNING")
        self.run_for(300, 0)                                         # no new look within 10 min of the last
        self.assertEqual(len(self.app.launched), n)
        self.run_for(330, 0)
        self.assertEqual(len(self.app.launched), n + 1)
        self.assertFalse(self.suspended())

    def test_cant_see_sleeps_only_after_long_quiet(self):
        sw.start(self.app, "your upload")
        self.finish("RUNNING")
        self.run_for(600, 5e6)
        self.run_for(300, 0)
        self.finish("CANT_SEE")                                      # locked screen: only ~5 min quiet so far
        self.assertNotEqual(self.watch()["phase"], "countdown")
        for _ in range(4):
            self.run_for(330, 0)
            if self.app.launched[-1].status == "running":
                self.finish("CANT_SEE")
            if self.watch() and self.watch()["phase"] == "countdown":
                break
        self.assertEqual(self.watch()["phase"], "countdown")
        self.run_for(90, 0)
        self.assertTrue(self.suspended())

    def test_nothing_found_at_start(self):
        self.tx = 0
        sw.start(self.app, "your upload")
        self.finish("NOT_FOUND")
        self.assertIsNone(self.watch())
        self.assertIn("couldn't find", self.app.said[-1])

    def test_not_seen_but_network_busy_at_start(self):
        sw.start(self.app, "your upload")
        self.run_for(90, 5e6)
        self.finish("CANT_SEE")
        self.assertEqual(self.watch()["phase"], "watch")
        self.assertIn("go by the network", self.app.said[-1])

    def test_waits_for_working_claude_sessions(self):
        sw.start(self.app, "your upload")
        self.finish("DONE")
        self.busy = ["Fix the printer"]
        self.run_for(1800, 0)
        self.assertFalse(self.suspended())
        self.busy = []
        self.run_for(90, 0)
        self.assertTrue(self.suspended())

    def test_busy_forever_sleeps_after_cap(self):
        sw.start(self.app, "your upload")
        self.finish("DONE")
        self.busy = ["Stuck loop"]
        self.run_for(sw.WAIT_BUSY + 300, 0)
        self.assertTrue(self.suspended())

    def test_cancel(self):
        sw.start(self.app, "your upload")
        r = tools.timer_cancel(self.app, label="the sleep")
        self.assertIn("won't put the PC to sleep", r["say"])
        self.assertIsNone(self.watch())
        self.assertFalse(self.inh[-1])
        self.assertTrue(self.finish("DONE"))                         # its leftover check stays quiet
        self.assertFalse(self.suspended())

    def test_spoken_away_only_notifies_countdown(self):
        sw.start(self.app, "your upload")
        self.finish("RUNNING")
        self.app.away = True
        n = len(self.app.said)
        self.run_for(300, 0)
        self.finish("DONE")
        self.assertEqual(len(self.app.said), n)                     # asleep: no talking in the night

    def test_unrelated_agent_not_handled(self):
        a = FakeAgent(id="zz", title="Fix the printer", status="done", report="", spoken="")
        self.assertFalse(sw.on_agent_done(self.app, a))


class Words(unittest.TestCase):
    def test_matcher(self):
        for t, tool in [("when my upload is done put the computer to sleep", "sleep_after"),
                        ("put my computer to sleep once the google drive upload finishes", "sleep_after"),
                        ("sleep the pc after the download is done", "sleep_after"),
                        ("don't put the computer to sleep after the upload", "timer_cancel"),
                        ("put the computer to sleep", "power"),
                        ("blank my screens then put the pc to sleep once this upload is done", "sleep_after")]:
            self.assertEqual(intent.match(t)[0], tool, t)

    def test_blank_flag(self):
        self.assertTrue(intent.match("blank my screens then put the pc to sleep once this upload is done")[1]["blank"])
        self.assertFalse(intent.match("when my upload is done put the computer to sleep")[1]["blank"])

    def test_rate(self):
        s = [[0, 0], [30, 300], [60, 600], [240, 2400]]
        self.assertAlmostEqual(sw.rate(s, 240), 10)
        self.assertIsNone(sw.rate(s[:2], 240))


if __name__ == "__main__":
    unittest.main()


class Sessions(unittest.TestCase):
    """claude_busy on fake transcripts: working vs idle vs hung."""

    def make(self, last, age, kids):
        import json
        home = tempfile.mkdtemp(prefix="vc-sw-home-")
        os.makedirs(f"{home}/.claude/sessions")
        os.makedirs(f"{home}/.claude/projects/p")
        with open(f"{home}/.claude/sessions/4242.json", "w") as f:
            json.dump({"sessionId": "s1", "cwd": "/home/x/Projects/thing"}, f)
        tp = f"{home}/.claude/projects/p/s1.jsonl"
        with open(tp, "w") as f:
            f.write(json.dumps({"type": "user", "message": {}}) + "\n")
            f.write(json.dumps({"type": "assistant", "message": {"stop_reason": last}}) + "\n")
        os.utime(tp, (time.time() - age, time.time() - age))

        def fake_run(cmd, **kw):
            out = "4242\n" if cmd[:2] == ["pgrep", "-x"] else ("999\n" if kids else "")
            return types.SimpleNamespace(stdout=out, returncode=0)
        app = types.SimpleNamespace(agents=types.SimpleNamespace(agents=[]))
        with mock.patch.dict(os.environ, {"HOME": home}), mock.patch.object(sw.subprocess, "run", fake_run):
            return sw.claude_busy(app)

    def test_states(self):
        self.assertEqual(self.make("tool_use", 20, kids=True), ["thing"])      # running a command
        self.assertEqual(self.make("tool_use", 60, kids=False), ["thing"])     # mid-turn, just wrote
        self.assertEqual(self.make("end_turn", 20, kids=False), [])            # finished its turn: idle
        self.assertEqual(self.make("tool_use", 900, kids=False), [])           # waiting on a prompt / hung
        self.assertEqual(self.make("tool_use", 3600, kids=True), [])           # command silent an hour: hung
