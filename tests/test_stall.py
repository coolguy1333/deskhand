"""vc/stall.py: a silent agent is looked at, and only a stuck one is mentioned."""
import json
import os
import subprocess
import sys
import tempfile
import time
import types
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from vc import stall  # noqa: E402


class Stall(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.a = types.SimpleNamespace(stream=os.path.join(self.dir, "stream-1.jsonl"), started=time.time() - 9999,
                                       session="no-such-session", status="running", pid=os.getpid(), task="Watch the game")

    def stream(self, *events, age=200):
        with open(self.a.stream, "w") as f:
            for e in events:
                f.write(json.dumps(e) + "\n")
        os.utime(self.a.stream, (time.time() - age,) * 2)

    @staticmethod
    def call(cid, command, **kw):
        return {"type": "assistant", "message": {"content": [
            {"type": "tool_use", "id": cid, "name": "Bash", "input": {"command": command}}]}, **kw}

    @staticmethod
    def result(cid):
        return {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": cid, "content": "ok"}]}}

    def shell(self, script):
        p = subprocess.Popen(["bash", "-c", script])
        self.addCleanup(lambda: (p.kill(), p.wait()))
        time.sleep(0.3)

    def test_open_tools(self):
        self.stream(self.call("1", "ls"), self.result("1"), self.call("2", "sleep 9"),
                    self.call("3", "x", parent_tool_use_id="2"))
        self.assertEqual([t["input"]["command"] for t in stall.open_tools(self.a.stream)], ["sleep 9"])

    def test_not_silent_yet(self):
        self.stream(self.call("1", "sleep 240"), age=20)
        self.assertEqual(stall.check(self.a, {}, quick=self.fail), "")

    def test_waiting_for_something_that_is_gone(self):
        command = "while ! pgrep -f no-such-game-639x; do sleep 30; done"
        self.stream(self.call("1", command))
        self.shell("sleep 30; true")
        asked = []

        def quick(cfg, prompt, **kw):
            asked.append(prompt)
            return {"stuck": True, "what": "the game it watches is closed"}
        said = stall.check(self.a, {}, quick=quick)
        self.assertIn("the game it watches is closed", said)
        self.assertIn("'no-such-game-639x': 0", asked[0])

    def test_a_wait_that_is_fine_or_unclear_says_nothing(self):
        self.stream(self.call("1", "sleep 240"))
        self.shell("sleep 30; true")
        for answer in ({"stuck": False, "what": "x"}, {}, None, {"stuck": "yes", "what": "x"}):
            self.assertEqual(stall.check(self.a, {}, quick=lambda *a, **k: answer), "")

    def test_real_work_is_never_asked_about(self):
        self.stream(self.call("1", "make"))
        self.shell("python3 -c 'import time; time.sleep(30)'; true")
        self.assertEqual(stall.check(self.a, {}, quick=self.fail), "")

    def test_a_busy_shell_is_real_work(self):
        self.stream(self.call("1", "loop"))
        self.shell("while :; do :; done")
        self.assertEqual(stall.check(self.a, {}, quick=self.fail), "")

    def test_no_answer_from_claude(self):
        self.stream(self.call("1", "ls"), self.result("1"), age=300)
        self.assertEqual(stall.check(self.a, {}), "")                       # thinking for a while is normal
        self.stream(self.call("1", "ls"), self.result("1"), age=700)
        self.assertIn("no answer from Claude for 11 minutes", stall.check(self.a, {}))

    def test_a_subagent_that_writes_is_a_sign_of_life(self):
        self.stream(self.call("1", "x"))
        with mock.patch.object(stall.glob, "glob", lambda p: [__file__]), \
                mock.patch.object(stall.os.path, "getmtime", lambda p: time.time() - (3 if p == __file__ else 900)):
            self.assertLess(stall.silent_for(self.a), 10)

    def test_facts_about_files(self):
        p = os.path.join(self.dir, "game.log")
        open(p, "w").close()
        os.utime(p, (time.time() - 500,) * 2)
        f = " ".join(stall.facts(f"tail -f {p} /nope/missing.log"))
        self.assertRegex(f, r"game\.log: last written 50\d s ago")
        self.assertIn("missing.log: does not exist", f)


if __name__ == "__main__":
    unittest.main()
