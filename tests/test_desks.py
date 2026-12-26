"""Agent desks: which desk an agent's vc-desk calls land on, and when an idle desk is shut down.
python3 -m unittest discover -s tests   (nothing real is started or stopped: subprocess is faked)
"""
import importlib.machinery
import importlib.util
import os
import sys
import tempfile
import time
import types
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from vc import config, daemon, llm  # noqa: E402


def load_desk(env):
    with mock.patch.dict(os.environ, env, clear=False):
        for k in ("VC_DESK", "VC_AGENT_WORK"):
            if k not in env:
                os.environ.pop(k, None)
        l = importlib.machinery.SourceFileLoader("vc_desk_t", os.path.join(ROOT, "bin", "vc-desk"))
        m = importlib.util.module_from_spec(importlib.util.spec_from_loader("vc_desk_t", l))
        l.exec_module(m)
        return m.DESK


class PickDesk(unittest.TestCase):
    def setUp(self):
        self.work = tempfile.mkdtemp(prefix="vc-desk-t-")

    def test_plain_vc_desk(self):
        self.assertEqual(load_desk({"VC_DESK": "3"}), 3)
        self.assertEqual(load_desk({}), 1)

    def test_agent_gets_its_given_desk_even_if_it_sets_another(self):
        with open(os.path.join(self.work, "desk"), "w") as f:
            f.write("1")
        self.assertEqual(load_desk({"VC_DESK": "2", "VC_AGENT_WORK": self.work}), 1)

    def test_agent_without_desk_file_keeps_old_behaviour(self):
        self.assertEqual(load_desk({"VC_DESK": "2", "VC_AGENT_WORK": self.work}), 2)


class IdleCheck(unittest.TestCase):
    """desk_idle_check on a fake daemon with fake agents; 'used' = seconds since the desk was last used."""

    def run_check(self, agents_, used, shown=False, cloud=True):
        run = tempfile.mkdtemp(prefix="vc-run-t-")
        with open(os.path.join(run, "desk-used"), "w"):
            pass
        os.utime(os.path.join(run, "desk-used"), (time.time() - used, time.time() - used))
        stopped = []

        def fake_run(cmd, **kw):
            if cmd[-1] == "stop":
                stopped.append(kw["env"]["VC_DESK"])
            rc = 0 if ("is-active" in cmd and shown) else 3
            return types.SimpleNamespace(returncode=rc, stdout="@%d" % (time.time() - 7200), stderr="")
        d = types.SimpleNamespace(agents=types.SimpleNamespace(agents=agents_))
        for k in ("DESK_GRACE", "DESK_WAITING_KEEP", "DESK_STALLED_KEEP"):
            setattr(d, k, getattr(daemon.App, k))
        with mock.patch.object(config, "RUN_DIR", run), mock.patch.object(daemon.subprocess, "run", fake_run), \
                mock.patch.object(llm, "cloud_ok", return_value=cloud), mock.patch.object(daemon, "log"):
            daemon.App.desk_idle_check(d)
        return stopped

    def agent(self, status, alive=True, ended=None, desk=1):
        return types.SimpleNamespace(status=status, desk=desk, title="Job", ended=ended, _alive=lambda: alive)

    def test_working_agent_keeps_it(self):
        self.assertEqual(self.run_check([self.agent("running")], used=3 * 3600), [])

    def test_dead_running_agent_does_not(self):
        self.assertEqual(self.run_check([self.agent("running", alive=False, ended=0)], used=600), ["1"])

    def test_stalled_by_limit_closes_after_15_min(self):
        self.assertEqual(self.run_check([self.agent("running")], used=600, cloud=False), [])
        self.assertEqual(self.run_check([self.agent("running")], used=1000, cloud=False), ["1"])

    def test_waiting_agent_keeps_it_an_hour(self):
        self.assertEqual(self.run_check([self.agent("waiting")], used=1800), [])
        self.assertEqual(self.run_check([self.agent("waiting")], used=4000), ["1"])

    def test_finished_agent_two_minute_grace(self):
        self.assertEqual(self.run_check([self.agent("done", ended=time.time() - 60)], used=600), [])
        self.assertEqual(self.run_check([self.agent("done", ended=time.time() - 300)], used=600), ["1"])

    def test_shown_to_him_is_kept(self):
        self.assertEqual(self.run_check([], used=9999, shown=True), [])

    def test_other_desks_agent_does_not_keep_it(self):
        self.assertEqual(self.run_check([self.agent("running", desk=2)], used=600), ["1"])


def load_desk_module():
    l = importlib.machinery.SourceFileLoader("vc_desk_m", os.path.join(ROOT, "bin", "vc-desk"))
    m = importlib.util.module_from_spec(importlib.util.spec_from_loader("vc_desk_m", l))
    l.exec_module(m)
    return m


class ReturnLater(unittest.TestCase):
    """Pages go back to the user's Firefox only while they are away, and sign-in pages never."""

    def setUp(self):
        self.m = load_desk_module()

    def test_signin_pages_are_recognised(self):
        for u in ("https://login.microsoftonline.com/common/oauth2/authorize", "https://accounts.google.com/x",
                  "https://example.com/login?next=/", "https://team.cloudflareaccess.com/cdn-cgi/access/login"):
            self.assertTrue(self.m.SIGNIN_RE.search(u), u)
        for u in ("https://example.com/campus/portal/home", "https://github.com/owner/repo/pull/3"):
            self.assertFalse(self.m.SIGNIN_RE.search(u), u)

    def test_waits_until_screen_is_away(self):
        calls = []
        away = iter([False, False, True])
        with mock.patch.object(self.m, "screen_away", lambda: next(away)), \
                mock.patch.object(self.m.time, "sleep", lambda s: None), \
                mock.patch.object(self.m.subprocess, "run", lambda a, **k: calls.append(a)):
            self.m.return_later("https://example.com/page")
        self.assertEqual(calls, [["firefox", "--new-tab", "https://example.com/page"]])

    def test_idle_alone_is_not_away(self):
        with mock.patch("vc.config.blanked", return_value=False), \
                mock.patch.object(self.m.subprocess, "run",
                                  return_value=mock.Mock(stdout="(false,)\n")):
            self.assertFalse(self.m.screen_away())


if __name__ == "__main__":
    unittest.main()


class DeskFor(unittest.TestCase):
    """Agents never share a desk: the limit is the agent_desks setting."""

    def pick(self, n_agents, limit):
        from vc import agents as agents_mod
        m = agents_mod.Manager.__new__(agents_mod.Manager)
        m.agents = []
        got = []
        with mock.patch.object(config, "desk_limit", lambda cfg=None: limit), \
                mock.patch.object(config, "RUN_DIR", tempfile.mkdtemp(prefix="vc-run-t-")):
            for _ in range(n_agents):
                a = types.SimpleNamespace(status="running", desk=None)
                a.desk = m.desk_for(a)
                m.agents.append(a)
                got.append(a.desk)
        return got

    def test_six_agents_six_desks(self):
        self.assertEqual(self.pick(6, 8), [1, 2, 3, 4, 5, 6])

    def test_more_agents_than_desks_share(self):
        got = self.pick(5, 4)
        self.assertEqual(got[:4], [1, 2, 3, 4])
        self.assertIn(got[4], (1, 2, 3, 4))

    def test_vc_desk_accepts_desk_8(self):
        self.assertEqual(load_desk({"VC_DESK": "8"}), 8)
        self.assertEqual(load_desk({"VC_DESK": "99"}), 12)

    def test_setting_clamped(self):
        self.assertEqual(config.desk_limit({"agent_desks": 50}), 12)
        self.assertEqual(config.desk_limit({"agent_desks": "x"}), 4)
        self.assertEqual(config.desk_limit({}), 4)
