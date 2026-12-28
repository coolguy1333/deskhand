"""Claude usage-limit handling: python3 -m unittest discover -s tests

The messages below are example messages in Claude Code's format (a run that ends with one of them is paused, not
marked FAILED).
Nothing here starts Claude or touches the real state: every file goes to a temporary folder.
"""
import datetime
import json
import os
import sys
import tempfile
import time
import types
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from vc import agents, config, daemon, llm  # noqa: E402

REAL = [
    "You've hit your 5-hour limit · resets 12am (UTC)",
    "You've hit your 5-hour limit · resets 1:10am (UTC) · out of usage credits",
    "You've hit your 5-hour limit · resets 6:10am (UTC) · out of usage credits",
    "You've hit your weekly limit · resets Dec 4, 3am (UTC) · out of usage credits",
]
OLDER = ["Claude AI usage limit reached|1766210400", "You're out of extra usage · resets 3:40pm"]


def fake_now(y, mo, d, h, mi):
    class FakeDT(datetime.datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(y, mo, d, h, mi)
    return types.SimpleNamespace(datetime=FakeDT, timedelta=datetime.timedelta)


def ts(y, mo, d, h, mi, s=30):
    return datetime.datetime(y, mo, d, h, mi, s).timestamp()


class Isolated(unittest.TestCase):
    """Every state file in a temp folder; Claude never started; llm's 'is Claude out' state restored after."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="vc-limits-")
        self.cloud = dict(llm._cloud)
        for obj, name, val in ((agents, "SAVED", "agents.json"), (agents, "SHELVED", "shelved.json"),
                               (agents, "AGENT_LOG", "agents.log"), (llm, "CLOUD_FILE", "cloud.json"),
                               (config, "LOG", "daemon.log"), (config, "RUN_DIR", "run")):
            p = mock.patch.object(obj, name, os.path.join(self.tmp, val))
            p.start()
            self.addCleanup(p.stop)
        os.makedirs(config.RUN_DIR, exist_ok=True)
        self.resumed = []
        p = mock.patch.object(agents.Agent, "start", lambda a, prompt: self.resumed.append((a.id, prompt)))
        p.start()
        self.addCleanup(p.stop)
        self.m = agents.Manager(lambda a, finished: None)

    def tearDown(self):
        llm._cloud.clear()
        llm._cloud.update(self.cloud)

    def agent(self, aid, title="Deploy Turbo Rumble", status="stopped", ended=None, **extra):
        d = {"id": aid, "task": f"{title} please", "title": title, "model": "sonnet", "session": f"sess-{aid}",
             "started": (ended or time.time()) - 600, "ended": ended or time.time(), "status": status,
             "work": os.path.join(self.tmp, "agents", aid), "cwd": self.tmp, **extra}
        a = agents.Agent.restore(self.m, d)
        self.m.agents.append(a)
        return a


class Detect(Isolated):
    def test_real_messages_are_limits(self):
        for msg in REAL + OLDER:
            with self.subTest(msg=msg):
                self.assertTrue(llm.LIMIT_RE.search(msg))
                self.assertTrue(llm.note_cloud(msg))
                self.assertFalse(llm.cloud_ok())
                llm._cloud["down_until"] = 0

    def test_real_answers_start_like_a_limit(self):
        for msg in REAL:
            self.assertTrue(llm.LIMIT_ANSWER.match(msg), msg)

    def test_ordinary_text_is_not_a_limit(self):
        for msg in ("I fixed the backup job and deployed v2.3.0.", "Rate the song five stars",
                    "The printer is at 40 percent, about 25 minutes left."):
            self.assertFalse(llm.note_cloud(msg), msg)


class ResetTime(unittest.TestCase):
    def at(self, now, text):
        with mock.patch.object(llm, "datetime", fake_now(*now)):
            return llm._reset_time(text)

    def test_later_today(self):
        self.assertEqual(self.at((2026, 12, 19, 10, 0), OLDER[1]), ts(2026, 12, 19, 15, 40))

    def test_after_midnight(self):
        self.assertEqual(self.at((2026, 12, 19, 23, 40), REAL[1]), ts(2026, 12, 20, 1, 10))
        self.assertEqual(self.at((2026, 12, 19, 23, 40), REAL[0]), ts(2026, 12, 20, 0, 0))

    def test_weekly_with_a_date(self):
        self.assertEqual(self.at((2026, 12, 1, 9, 0), REAL[3]), ts(2026, 12, 4, 3, 0))

    def test_weekly_into_next_year(self):
        self.assertEqual(self.at((2026, 12, 30, 9, 0), "You've hit your weekly limit · resets Jan 2, 9am"),
                         ts(2027, 1, 2, 9, 0))

    def test_older_epoch_form(self):
        self.assertEqual(llm._reset_time(OLDER[0]), 1766210400 + 30)

    def test_no_time_given(self):
        self.assertIsNone(llm._reset_time("Credit balance is too low"))

    def test_old_message_read_after_its_reset(self):
        # "resets 10pm" read at 10:27 PM is stale, not tomorrow 10 PM
        msg = "You've hit your 5-hour limit · resets 10pm (UTC)"
        self.assertEqual(self.at((2026, 12, 20, 22, 27), msg), ts(2026, 12, 20, 22, 0))


class StaleNote(Isolated):
    """Isolated: note_cloud writes cloud.json and the log (run unisolated it would write the REAL ones)."""
    def test_stale_message_only_waits_a_little(self):
        msg = "You've hit your 5-hour limit · resets 10pm (UTC)"
        with mock.patch.object(llm, "datetime", fake_now(2026, 12, 20, 22, 27)), \
                mock.patch.object(llm.time, "time", return_value=ts(2026, 12, 20, 22, 27, 0)):
            self.assertTrue(llm.note_cloud(msg))
            self.assertLessEqual(llm._cloud["down_until"], ts(2026, 12, 20, 22, 42, 0) + 1)


class StreamResults(Isolated):
    """One `claude -p` run can print several results (a background task wakes the session after one)."""

    def follow(self, results):
        import json as _json
        a = self.agent("s1", status="running")
        os.makedirs(a.work, exist_ok=True)
        a.run_n, a.proc, a.pid = 1, None, 0
        a.stream = os.path.join(a.work, "stream-1.jsonl")
        with open(a.stream, "w") as f:
            for text, is_err in results:
                f.write(_json.dumps({"type": "result", "result": text, "is_error": is_err}) + "\n")
        got = []
        with mock.patch.object(agents.Agent, "_finish", lambda self_, final, err: got.append((final, err))), \
                mock.patch.object(agents, "pid_is_agent", return_value=False):
            a._follow()
        return got[0]

    def test_later_success_clears_earlier_limit(self):
        final, err = self.follow([(REAL[0], True), ("All done.\nSPOKEN: Done.", False)])
        self.assertEqual(err, "")
        self.assertTrue(final.startswith("All done."))

    def test_limit_as_last_result_still_counts(self):
        final, err = self.follow([("Step one done.", False), (REAL[0], True)])
        self.assertEqual(err, REAL[0])


class Finish(Isolated):
    """How an agent's run ends when Claude Code reports the limit (result event: is_error true, result = message)."""

    def test_limit_pauses_instead_of_failing(self):
        for msg in REAL:
            with self.subTest(msg=msg):
                a = self.agent("a" + str(REAL.index(msg)), status="running")
                a._finish(msg, msg)
                self.assertEqual(a.status, "stopped")
                self.assertTrue(a.limit_paused)
                self.assertIn("paused", a.spoken)
                llm._cloud["down_until"] = 0

    def test_limit_only_in_the_error(self):
        a = self.agent("b1", status="running")
        a._finish("", "You're out of extra usage · resets 3:40pm")
        self.assertTrue(a.limit_paused)

    def test_other_errors_still_fail(self):
        a = self.agent("b2", status="running")
        a._finish("", "API Error: 500 internal server error")
        self.assertEqual(a.status, "failed")
        self.assertFalse(a.limit_paused)

    def test_report_that_mentions_limits_is_done(self):
        a = self.agent("b3", status="running")
        a._finish("I raised the upload size limit and deployed it.\nSPOKEN: Done, the limit is higher now.", "")
        self.assertEqual(a.status, "done")


class Resume(Isolated):
    def test_paused_today_carries_on(self):
        a = self.agent("c1", ended=time.time() - 2 * 3600, limit_paused=True)
        back, saved = self.m.resume_limit_paused()
        self.assertEqual([x.id for x in back], ["c1"])
        self.assertEqual(saved, [])
        self.assertFalse(a.limit_paused)
        self.assertEqual(self.resumed[0][0], "c1")
        self.assertIn("usage limit ran out", self.resumed[0][1])

    def test_paused_over_a_day_is_saved_not_dropped(self):
        a = self.agent("c2", title="Set Up iOS Testing", ended=time.time() - 30 * 3600, limit_paused=True)
        with open(a.inbox, "w") as f:
            f.write("use the bigger disk\n\n")
        back, saved = self.m.resume_limit_paused()
        self.assertEqual(back, [])
        self.assertEqual([x.id for x in saved], ["c2"])
        self.assertNotIn(a, self.m.agents)
        self.assertEqual(self.resumed, [])
        rows = self.m.shelved()
        self.assertEqual(rows[0]["id"], "c2")
        self.assertEqual(rows[0]["session"], "sess-c2")
        self.assertEqual(rows[0]["inbox"], ["use the bigger disk"])
        # still there after a restart, however old
        self.assertEqual(agents.Manager(lambda *_: None).shelved()[0]["id"], "c2")

    def test_saved_one_comes_back_when_told(self):
        self.agent("c3", title="Set Up iOS Testing", ended=time.time() - 30 * 3600, limit_paused=True)
        self.m.resume_limit_paused()
        a = self.m.unshelve("c3")
        self.assertIn(a, self.m.agents)
        self.assertEqual(self.m.shelved(), [])
        self.assertEqual(a.session, "sess-c3")
        self.assertEqual(a.tell("carry on with that"), "resumed")
        prompt = self.resumed[-1][1]
        self.assertIn("saved for later", prompt)
        self.assertIn("carry on with that", prompt)

    def test_old_paused_agents_survive_a_restart(self):
        self.agent("c4", ended=time.time() - 3 * 86400, limit_paused=True).started = time.time() - 4 * 86400
        self.m.save()
        again = agents.Manager(lambda *_: None)
        self.assertEqual([a.id for a in again.agents if a.limit_paused], ["c4"])


class PickSaved(Isolated):
    """'carry on with the iOS testing job' finds a saved-for-later agent; vague words never wake one."""

    def app(self):
        return types.SimpleNamespace(agents=self.m, cfg={})

    def test_named_one_is_taken_back(self):
        self.agent("d1", title="Set Up iOS Testing", ended=time.time() - 30 * 3600, limit_paused=True)
        self.m.resume_limit_paused()
        a = daemon.App.pick_agent(self.app(), "iOS testing")
        self.assertIsNotNone(a)
        self.assertEqual(a.id, "d1")
        self.assertEqual(self.m.shelved(), [])

    def test_vague_words_leave_it_saved(self):
        self.agent("d2", title="Set Up iOS Testing", ended=time.time() - 30 * 3600, limit_paused=True)
        self.m.resume_limit_paused()
        self.assertIsNone(daemon.App.pick_agent(self.app(), "", "carry on"))
        self.assertEqual(len(self.m.shelved()), 1)


class SendQueuedNow(Isolated):
    """Watch-live Ctrl+Enter on an empty box: what is queued in inbox.txt is sent as an interrupt."""

    def test_queued_messages_become_one_interrupt(self):
        a = self.agent("q1", pid=4242)
        a.status = "running"                    # restore() demotes it without a live stream file
        os.makedirs(a.work, exist_ok=True)
        with open(a.inbox, "w") as f:
            f.write("check the logs first\n\nthen restart it\n\n")
        got = []
        with mock.patch.object(agents.Agent, "_alive", lambda self: True), \
                mock.patch.object(agents.Agent, "_interrupt", lambda self, w: got.append(w) or "interrupted"):
            self.assertEqual(a.send_queued_now(), "interrupted")
        self.assertEqual(got, ["check the logs first / then restart it"])
        self.assertFalse(os.path.exists(a.inbox))

    def test_nothing_queued_or_not_running_leaves_inbox(self):
        a = self.agent("q2", pid=4242)
        a.status = "running"
        os.makedirs(a.work, exist_ok=True)
        with mock.patch.object(agents.Agent, "_alive", lambda self: True):
            self.assertEqual(a.send_queued_now(), "nothing")
        b = self.agent("q3", status="stopped")
        os.makedirs(b.work, exist_ok=True)
        with open(b.inbox, "w") as f:
            f.write("later\n\n")
        self.assertEqual(b.send_queued_now(), "nothing")
        self.assertTrue(os.path.exists(b.inbox))


class UncheckedActions(Isolated):
    """A finished run is finished, also when auto mode could not check some of its actions."""
    NOTE = ("Auto mode could not check some actions Claude tried, so they did not run: Bash (4 calls). To run them, try "
            "again or use another permission mode. [auto_mode_unchecked]")
    ASKS = ("All fixed.\n\nNEEDS_ANSWER: Should I update now?\nOPTIONS: Yes | Not yet\nREASON: The new code needs it.")

    def run_with(self, **change):
        a = self.agent("u1")
        a.status, a.ended, a.run_n = "running", None, 1
        os.makedirs(a.work, exist_ok=True)
        a.stream = os.path.join(a.work, "stream-1.jsonl")
        ev = {"type": "result", "subtype": "success", "is_error": True, "terminal_reason": "completed",
              "stop_reason": "end_turn", "api_error_status": None, "result": self.ASKS, "errors": [self.NOTE], **change}
        with open(a.stream, "w") as f:
            f.write(json.dumps(ev) + "\n")
        with mock.patch.object(agents, "infer_followups", lambda *x: (None, [])), \
                mock.patch.object(agents.Agent, "_alive", lambda s: False):
            self.assertIsNone(a._follow())
        return a

    def test_the_question_is_asked(self):
        a = self.run_with()
        self.assertEqual((a.status, a.ask["options"]), ("waiting", ["Yes", "Not yet"]))
        self.assertIn("Bash (4 calls)", a.report)

    def test_a_report_is_done(self):
        a = self.run_with(result="It works.\nSPOKEN: It works.")
        self.assertEqual((a.status, a.spoken), ("done", "It works."))
        self.assertIn("did not run", a.report)

    def test_real_errors_still_fail(self):
        for change in ({"errors": ["API Error: 500"]}, {"errors": [self.NOTE, "API Error: 500"]}, {"errors": []},
                       {"subtype": "error_during_execution"}, {"terminal_reason": "aborted"}, {"api_error_status": 529},
                       {"result": ""}):
            with self.subTest(change=change):
                self.assertEqual(self.run_with(**change).status, "failed")

    def test_a_usage_limit_still_pauses(self):
        a = self.run_with(result=REAL[0])
        self.assertEqual((a.status, a.limit_paused), ("stopped", True))


class Interrupts(Isolated):
    """A stuck Esc interrupted one agent thousands of times and its follower thread died of recursion."""

    def running(self, aid):
        a = self.agent(aid, pid=4242)
        a.status = "running"
        os.makedirs(a.work, exist_ok=True)
        return a

    def test_thousands_of_carry_ons_do_not_recurse(self):
        a = self.running("i1")
        n = [0]

        def once(self_, prompt):
            n[0] += 1
            self_._urgent = f"message {n[0]}" if n[0] < 3000 else None
            return self_._finish("All done.\nSPOKEN: Done.", "")
        with mock.patch.object(agents.Agent, "_run_once", once):
            a._run("go")
        self.assertEqual(n[0], 3000)
        self.assertEqual(a.status, "done")

    def test_same_stop_over_and_over_is_one_interrupt(self):
        a = self.running("i2")
        with mock.patch.object(agents.Agent, "_alive", lambda s: True), \
                mock.patch.object(agents.os, "killpg") as kill, mock.patch.object(agents.threading, "Thread"):
            for _ in range(500):
                self.assertEqual(a.tell("Stop what you're doing", now=True), "interrupted")
        self.assertEqual(kill.call_count, 1)
        self.assertEqual(len(a.told), 1)

    def test_different_words_while_being_cut_are_all_kept(self):
        a = self.running("i3")
        with mock.patch.object(agents.Agent, "_alive", lambda s: True), \
                mock.patch.object(agents.os, "killpg") as kill, mock.patch.object(agents.threading, "Thread"):
            a.tell("stop", now=True)
            a.tell("use the red plate", now=True)
        self.assertEqual(kill.call_count, 1)
        prompt = a._finish("", "cut")
        self.assertIn("stop / use the red plate", prompt)
        self.assertIsNone(a._urgent)



class ScreenPermissionAfterRestart(unittest.TestCase):
    """The permission to use the real screens outlives a daemon restart, for the same job only."""

    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.saved = os.path.join(d.name, "agents.json")
        for p in (mock.patch.object(agents.config, "STATE_DIR", d.name), mock.patch.object(agents, "SAVED", self.saved),
                  mock.patch.object(agents, "agent_log", lambda *a: None)):
            p.start()
            self.addCleanup(p.stop)
        self.m = agents.Manager(lambda *a: None)

    def job(self, status="waiting", task="tidy the folder", **kw):
        a = agents.Agent(self.m, task, "sonnet")
        a.status, a.screen, a.his_screen = status, True, True
        for k, v in kw.items():
            setattr(a, k, v)
        open(self.flag(a), "w").close()
        self.m.agents.append(a)
        self.m.save()
        return a

    def flag(self, a):
        return os.path.join(a.work, "user-screen-ok")

    def restarted(self, a):
        """-> the same agent after a restart; its flag file must always agree with it"""
        b = agents.Manager(lambda *x: None).get(a.id)
        self.assertEqual(b.his_screen, os.path.exists(self.flag(b)))
        return b

    def test_kept_while_the_job_goes_on(self):
        for kw in ({}, {"status": "running"}, {"status": "done", "back_at": time.time() + 600},
                   {"status": "failed", "limit_paused": True}):
            self.assertTrue(self.restarted(self.job(**kw)).his_screen, kw)

    def test_kept_by_a_run_that_carries_on_through_the_restart(self):
        a = self.job("running", pid=1)
        a.stream = os.path.join(a.work, "run.jsonl")
        open(a.stream, "w").close()
        self.m.save()
        b = self.restarted(a)
        self.assertEqual((b.status, b.his_screen), ("running", True))

    def test_over_when_the_job_is_over(self):
        for status in ("done", "failed", "stopped"):
            self.assertFalse(self.restarted(self.job(status)).his_screen, status)

    def test_taken_back_stays_taken_back(self):
        a = self.job(task="do it on my screen")
        a.revoke_his_screen()
        self.assertFalse(self.restarted(a).his_screen)

    def test_one_missing_half_is_enough_to_end_it(self):
        a = self.job()
        os.unlink(self.flag(a))                         # taken back, the daemon died before saving
        self.assertFalse(self.restarted(a).his_screen)
        b = self.job()
        b.his_screen = False                            # only a leftover file
        self.m.save()
        self.assertFalse(self.restarted(b).his_screen)

    def test_stop_ends_it(self):
        a = self.job(task="do it on my screen")
        a.stop()
        self.assertFalse(a.his_screen)
        self.assertFalse(self.restarted(a).his_screen)

    def test_a_word_ends_it_and_a_restart_does_not_bring_it_back(self):
        a = self.job("running")
        with mock.patch.object(a, "_tell_later", return_value="running"):
            a.tell("go to your own desk")
        self.assertFalse(self.restarted(a).his_screen)

    def test_another_job_gets_nothing(self):
        self.job()
        other = agents.Agent(self.m, "something else", "sonnet")
        self.assertFalse(other.his_screen or os.path.exists(self.flag(other)))


if __name__ == "__main__":
    unittest.main()
