"""bin/vc-agent-view (the Claude-Code-style Watch live window): parsing, folding, pictures, wrapping, keys, mouse,
slash commands, subagents. Run: python3 -m unittest tests.test_agent_view   (never talks to the daemon or a terminal)"""
import base64
import importlib.machinery
import importlib.util
import io
import json
import os
import re
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
loader = importlib.machinery.SourceFileLoader("vc_agent_view", os.path.join(HERE, "..", "bin", "vc-agent-view"))
spec = importlib.util.spec_from_loader("vc_agent_view", loader)
vv = importlib.util.module_from_spec(spec)
loader.exec_module(vv)
vv.daemon = lambda msg: {}
vv.CFG_FILE = os.path.join(tempfile.mkdtemp(), "agent-view.json")     # never the user's real settings
P = vv.plain


def png(w=200, h=100):
    from PIL import Image
    b = io.BytesIO()
    Image.new("RGB", (w, h), (217, 119, 87)).save(b, "PNG")
    return base64.b64encode(b.getvalue()).decode()


def view(images=False, detail=False):
    v = vv.View("abc123", False)
    v.S.tty = False
    v.S.cols, v.S.rows, v.S.cw, v.S.ch, v.S.images = 100, 40, 8.0, 16.0, images
    v.detail = detail
    v.agent = {"status": "running"}
    v.opened = []
    v.open_image = lambda img: v.opened.append(img.no)
    return v


def tool(tid, name, inp):
    return {"type": "assistant", "message": {"id": "m" + tid, "model": "claude-sonnet-5-5", "content": [
        {"type": "tool_use", "id": tid, "name": name, "input": inp}], "usage": {"output_tokens": 50}}}


def result(tid, content, err=False, tur=None):
    d = {"type": "user", "message": {"content": [
        {"type": "tool_result", "tool_use_id": tid, "content": content, "is_error": err}]}}
    if tur:
        d["toolUseResult"] = tur
    return d


def text(s):
    return {"type": "assistant", "message": {"id": "t" + s[:5], "content": [{"type": "text", "text": s}]}}


def rows(v):
    return [P(r) if isinstance(r, str) else r for r in v.t.rows()[0]]


class Parse(unittest.TestCase):
    def test_enter_waits_for_dictation(self):
        """Enter in the middle of fast typing: one whole message, not two halves"""
        rest = [b"r tu", b"rn.", b""]
        self.assertEqual(vv.View.enter_last(b"end you\r", lambda: rest.pop(0)), b"end your turn.\r")
        self.assertEqual(vv.View.enter_last(b"done\r", lambda: b""), b"done\r")

    def test_enter_mid_typing_through_a_terminal(self):
        import pty, threading, time
        for gap, want in ((0.003, ["please end your turn."]), (0.12, ["ab", "cd"])):
            m, sl = pty.openpty()
            v, sent = view(), []
            v.send = lambda t, now=False, sent=sent: sent.append(t)
            old, sys.stdin = sys.stdin, os.fdopen(sl, "r")
            try:
                th = threading.Thread(target=v.keys, daemon=True)
                th.start()
                time.sleep(0.15)
                for c in ("please end you\rr turn." if gap < 0.1 else "ab\rcd\r"):
                    os.write(m, c.encode())
                    time.sleep(gap)
                time.sleep(0.6)
                os.write(m, b"\x04")
                time.sleep(0.1)
                os.write(m, b"\x04")
                th.join(2)
            finally:
                sys.stdin.close()
                sys.stdin = old
                os.close(m)
            self.assertEqual(sent, want)

    def test_job_prompt_keeps_only_his_words(self):
        v = view()
        v.t.add({"type": "user", "message": {"content": "Background stuff\n\nThe user's request: check the backups"}})
        self.assertEqual(v.t.entries[0]["text"], "check the backups")

    def test_came_back_wrapper_is_removed(self):
        v = view()
        v.t.add({"type": "user", "message": {"content": 'The user came back to this task and said: "do it now"\nCarry on '
                                                         'from where you left off, taking that into account.'}})
        self.assertEqual(v.t.entries[0]["text"], "do it now")

    def test_compaction_summary_is_one_line(self):
        v = view()
        v.t.add({"type": "user", "message": {"content": "This session is being continued from a previous "
                                                         "conversation that ran out of context. Summary: ..."}})
        self.assertEqual(v.t.entries[0]["k"], "end")

    def test_image_result_is_kept(self):
        v = view()
        v.t.add(tool("t1", "Read", {"file_path": "/tmp/x.png"}))
        v.t.add(result("t1", [{"type": "image", "source": {"type": "base64", "data": png()}}]))
        self.assertEqual(v.t.entries[0]["img_no"], [1])
        self.assertIn(1, v.t.imgs)

    def test_tokens_count_once_per_message(self):
        v = view()
        d = tool("t1", "Bash", {"command": "ls"})
        v.t.add(d)
        v.t.add(d)                    # Claude Code writes one line per content block, same usage on each
        self.assertEqual(v.t.turn_tokens, 50)

    def test_reminders_are_stripped(self):
        v = view()
        v.t.add(tool("t1", "Bash", {"command": "ls"}))
        v.t.add(result("t1", "a\n<system-reminder>secret stuff</system-reminder>"))
        self.assertEqual(v.t.entries[0]["res"], "a")


class Render(unittest.TestCase):
    def test_group_summary_like_claude_code(self):
        v = view()
        for d in (tool("t1", "Read", {"file_path": "/etc/hosts"}), result("t1", "x"),
                  {"type": "assistant", "message": {"id": "th", "content": [{"type": "thinking", "thinking": ""}]}},
                  tool("t2", "Bash", {"command": "ls"}), result("t2", "boom", err=True), text("Done.")):
            v.t.add(d)
        r = rows(v)
        self.assertIn("  Read 1 file, ran 1 shell command · 1 failed", r)     # thinking did not split the group
        self.assertFalse(any("Thinking" in x for x in r if isinstance(x, str)))

    def test_running_command_shows_description_and_clock(self):
        v = view()
        v.t.add(tool("t1", "Bash", {"command": "sleep 100", "description": "Wait a bit"}))
        r = " ".join(x for x in rows(v) if isinstance(x, str))
        self.assertIn("● Wait a bit", r)
        self.assertIn("$ sleep 100", r)

    def test_picture_is_drawn_and_sliced(self):
        v = view(images=True)
        v.t.add(tool("t1", "Read", {"file_path": "/tmp/x.png"}))
        v.t.add(result("t1", [{"type": "image", "source": {"type": "base64", "data": png(800, 400)}}]))
        lines, own = v.t.rows()
        slots = [x for x in lines if isinstance(x, tuple)]
        self.assertTrue(slots)
        img = slots[0][0]
        self.assertEqual(len(slots), img.rows)
        self.assertEqual(own[lines.index(slots[0])], ("img", img))
        self.assertTrue(img.seq(0, img.rows - 1).startswith(f"\033_Ga=t,f=100,i={img.kid},"))
        band = img.place(3, 4)                                              # a band of two rows, no upload
        self.assertIn("r=2,", band)
        self.assertIn(f"y={round(3 * img.ch)},", band)
        self.assertNotIn("f=100", band)

    def test_scrolling_a_picture_never_deletes_or_resends_it(self):
        """Flicker: every wheel step deleted all pictures (a=d,d=A) and sent a new crop; now it is uploaded
        once and only its placement moves (same placement id = replaced in place, no blank frame)."""
        v = view(images=True)
        v.t.add(tool("t1", "Read", {"file_path": "/tmp/x.png"}))
        v.t.add(result("t1", [{"type": "image", "source": {"type": "base64", "data": png(800, 400)}}]))
        lines, _ = v.t.rows()
        S = v.S
        S.tty, S.desk, S.rows = True, False, 30
        out = io.StringIO()
        real, vv.sys.stdout = vv.sys.stdout, out
        try:
            frames = []
            for off in range(0, 8):
                out.seek(0), out.truncate()
                S.draw((["text"] * 10 + lines)[off:off + S.rows])
                frames.append(out.getvalue())
        finally:
            vv.sys.stdout = real
        allout = "".join(frames)
        self.assertEqual(allout.count("a=t,"), 1)                          # uploaded once
        self.assertNotIn("d=A", allout)
        self.assertTrue(all("a=p," in f for f in frames[1:]))              # moved every step
        self.assertNotIn("d=i", allout)                                    # still on screen: never removed
        out.seek(0), out.truncate()
        vv.sys.stdout = out
        try:
            S.draw(["text"] * S.rows)                                      # scrolled away: placement removed
        finally:
            vv.sys.stdout = real
        self.assertIn("a=d,d=i,", out.getvalue())

    def test_no_picture_support_gives_a_line(self):
        v = view(images=False)
        v.t.add(tool("t1", "Read", {"file_path": "/tmp/x.png"}))
        v.t.add(result("t1", [{"type": "image", "source": {"type": "base64", "data": png()}}]))
        r = rows(v)
        self.assertFalse(any(isinstance(x, tuple) for x in r))
        self.assertTrue(any("[Image #1]" in x for x in r))

    def test_detail_view_and_error(self):
        v = view(detail=True)
        v.t.add(tool("t1", "Bash", {"command": "ls /nope"}))
        v.t.add(result("t1", "Exit code 2\nls: cannot access", err=True))
        r = rows(v)
        self.assertIn("● Bash(ls /nope)", r)
        self.assertIn("  ⎿  Error: Exit code 2", r)

    def test_edit_uses_claude_codes_patch(self):
        v = view()
        v.t.add(tool("t1", "Edit", {"file_path": "/tmp/a.txt", "old_string": "hello", "new_string": "goodbye"}))
        v.t.add(result("t1", "ok", tur={"structuredPatch": [{"oldStart": 1, "newStart": 1, "lines": [
            "-hello world", "+goodbye world", " second line"]}]}))
        r = rows(v)
        self.assertIn("  ⎿  Added 1 line, removed 1 line", r)
        self.assertTrue(any(x.startswith("     1 -hello world") for x in r))
        self.assertTrue(any(x.startswith("     1 +goodbye world") for x in r))

    def test_rows_never_wider_than_the_terminal(self):
        long = "word " * 80 + "x" * 300 + " 🔊 émoji 漢字"
        for w in (30, 57, 100):
            for r in vv.wrap(vv.md(long), w, first=[("● ", "")], rest=[("  ", "")]):
                self.assertLessEqual(vv.width(P(r)), w)


class Layout(unittest.TestCase):
    def frame(self, v):
        got = {}
        v.S.draw = lambda lines, cursor=None: got.update(lines=lines, cursor=cursor)
        v.refresh()
        return got

    def test_bar_is_pinned_while_scrolled(self):
        v = view()
        for i in range(200):
            v.t.add(text(f"line number {i}"))
        f = self.frame(v)
        self.assertEqual(len(f["lines"]), 40)
        self.assertIn("line number 199", P(f["lines"][v.vh - 1]))
        v.handle("\x1b[<64;5;5M" * 4)                       # wheel up
        f = self.frame(v)
        self.assertEqual(v.t.scroll, 12)
        self.assertTrue(any("Jump to bottom" in P(x) for x in f["lines"][v.vh:]))
        self.assertTrue(P(f["lines"][-3]).startswith("❯ "))  # input still on the same rows
        v.t.add(text("a new line arrives"))                 # reading further up: the view does not jump
        top = P(self.frame(v)["lines"][0])
        v.t.add(text("and another"))
        self.assertEqual(P(self.frame(v)["lines"][0]), top)

    def test_click_unfolds_a_group_and_opens_pictures(self):
        v = view(images=True)
        v.agent = {"status": "done"}
        v.t.add(tool("t1", "Bash", {"command": "echo hi"}))
        v.t.add(result("t1", "hi"))
        v.t.add(tool("t2", "Read", {"file_path": "/tmp/x.png"}))
        v.t.add(result("t2", [{"type": "image", "source": {"type": "base64", "data": png(400, 200)}}]))
        f = self.frame(v)
        y = next(i for i, x in enumerate(f["lines"]) if isinstance(x, str) and "Ran 1 shell command" in P(x))
        v.handle(f"\x1b[<0;5;{y + 1}M\x1b[<0;5;{y + 1}m")
        f = self.frame(v)
        self.assertTrue(any(isinstance(x, str) and "● Bash(echo hi)" in P(x) for x in f["lines"]))
        y = next(i for i, x in enumerate(f["lines"]) if isinstance(x, tuple))
        v.handle(f"\x1b[<0;9;{y + 1}M\x1b[<0;9;{y + 1}m")
        self.assertEqual(v.opened, [1])

    def test_queued_messages_show_above_the_bar(self):
        with tempfile.TemporaryDirectory() as d:
            v = view()
            v.agent = {"status": "running", "work": d}
            open(os.path.join(d, "inbox.txt"), "w").write("check the backups too\n\nand tell me when done\n\n")
            self.assertTrue(v.read_inbox())
            bot = [P(x) for x in v.bottom()[0]]
            self.assertTrue(any("❯ check the backups too" in x for x in bot))
            self.assertTrue(any("2 messages queued" in x for x in bot))

    def test_spinner_says_thinking(self):
        v = view()
        v.agent = {"status": "running", "effort": "high"}
        v.t.add(text("hello"))
        v.t.last_ts -= 30
        self.assertIn("deep in thought with high effort", P(v.spinner()))
        v.t.add(tool("t1", "Bash", {"command": "sleep 5"}))
        self.assertNotIn("thought", P(v.spinner()))


class Subagents(unittest.TestCase):
    def test_subagent_shows_under_its_call_and_opens(self):
        with tempfile.TemporaryDirectory() as d:
            main = os.path.join(d, "sess.jsonl")
            sub = os.path.join(d, "sess", "subagents")
            os.makedirs(sub)
            with open(main, "w") as f:
                f.write(json.dumps(tool("call1", "Agent", {"description": "Bug audit", "prompt": "go"})) + "\n")
            with open(os.path.join(sub, "agent-a1.meta.json"), "w") as f:
                json.dump({"description": "Bug audit", "toolUseId": "call1", "finished": False}, f)
            with open(os.path.join(sub, "agent-a1.jsonl"), "w") as f:
                f.write(json.dumps(tool("s1", "Bash", {"command": "npm test"})) + "\n")
            v = view()
            v.t.path = main
            self.assertTrue(v.poll())
            r = rows(v)
            self.assertIn("● Agent(Bug audit)", r)
            self.assertTrue(any("Bash(npm test)" in x for x in r))
            self.assertTrue(any("Running…" in x and "1 tool use" in x for x in r))
            lines, own = v.t.rows()
            act = own[r.index("● Agent(Bug audit)")]
            self.assertEqual(act[0], "sub")
            v.S.draw = lambda *a, **k: None
            v.refresh()
            v.vis_own, v.vh = own, 100
            v.click(3, r.index("● Agent(Bug audit)"))
            self.assertIs(v.cur, act[1])
            v.handle("\x1b")
            self.assertIs(v.cur, v.t)


class Keys(unittest.TestCase):
    def test_ctrl_o_in_kitty_mode_toggles_detail(self):
        v = view()
        v.handle("\x1b[111;5u")
        self.assertTrue(v.detail)

    def test_f4_from_g4_is_not_escape(self):
        v = view()
        sent = []
        v.send = lambda *a, **k: sent.append(a)
        v.handle("\x1bOS")
        v.handle("hi")
        self.assertEqual(sent, [])
        self.assertEqual(v.text, "hi")

    def test_a_stopped_subagent_is_not_running(self):
        with tempfile.TemporaryDirectory() as d:
            sub, err = os.path.join(d, "agent-a1.jsonl"), os.path.join(d, "stderr-7.txt")
            for p in (sub, err):
                open(p, "w").close()
            now = time.time()
            v = view()
            v.agent = {"status": "running", "work": d, "run_n": 7}
            os.utime(err, (now - 60, now - 60))
            self.assertFalse(v.sub_gone(sub))                 # wrote since this run began
            os.utime(sub, (now - 90, now - 90))
            self.assertTrue(v.sub_gone(sub))                  # left over from an earlier run
            os.utime(err, (now - 9000, now - 9000))
            self.assertFalse(v.sub_gone(sub))
            os.utime(sub, (now - 2000, now - 2000))
            self.assertTrue(v.sub_gone(sub))                  # stopped in this run: quiet for a long time
            v.agent["status"] = "done"
            os.utime(sub, None)
            self.assertTrue(v.sub_gone(sub))

    def test_held_escape_stops_once(self):
        """A stuck Esc sent 3746 stops in 5 minutes."""
        from unittest import mock
        v = view()
        sent, clock = [], [100.0]
        v.send = lambda *a, **k: sent.append(a)
        with mock.patch.object(vv.time, "monotonic", lambda: clock[0]):
            for wait in [0, 0.6] + [0.08] * 300:
                clock[0] += wait
                v.handle("\x1b")
            self.assertEqual(len(sent), 1)
            v.agent = {"status": "waiting"}               # still held when it asks something: that is not a "no"
            clock[0] += 0.08
            v.handle("\x1b")
            self.assertEqual(len(sent), 1)
            v.agent = {"status": "running"}
            clock[0] += 2                                 # let go, pressed again later: a real second stop
            v.handle("\x1b")
            self.assertEqual(len(sent), 2)

    def test_ctrl_c_clears_then_twice_quits(self):
        v = view()
        v.text, v.pos = "abc", 3
        self.assertFalse(v.handle("\x03"))
        self.assertEqual(v.text, "")
        self.assertFalse(v.handle("\x03"))
        self.assertTrue(v.handle("\x03"))

    def test_shift_enter_is_a_new_line(self):
        v = view()
        v.handle("a\x1b[13;2ub")
        self.assertEqual(v.text, "a\nb")

    def test_ctrl_enter_on_empty_box_sends_queued_messages_now(self):
        v = view()
        v.inbox = ["check the logs first"]
        v.read_inbox = lambda: False
        calls = []
        old, vv.daemon = vv.daemon, lambda msg: calls.append(msg) or {"ok": True, "how": "interrupted", "say": "ok"}
        try:
            v.handle("\x1b[13;5u")                      # Ctrl+Enter (kitty keys), nothing typed
        finally:
            vv.daemon = old
        self.assertEqual(calls, [{"op": "agent_send_queued", "id": "abc123"}])

    def test_ctrl_enter_with_text_still_sends_that_text_now(self):
        v = view()
        v.inbox = ["older one"]
        v.read_inbox = lambda: False
        calls = []
        old, vv.daemon = vv.daemon, lambda msg: calls.append(msg) or {"ok": True}
        try:
            v.handle("stop\x1b[13;5u")
        finally:
            vv.daemon = old
        self.assertEqual([c["op"] for c in calls], ["agent_tell"])
        self.assertTrue(calls[0]["now"])

    def test_queued_hint_mentions_ctrl_enter(self):
        v = view()
        v.inbox = ["check the logs first"]
        self.assertTrue(any("ctrl+enter to send now" in P(x) for x in v.bottom()[0]))


class Slash(unittest.TestCase):
    def test_menu_matches_like_claude_code(self):
        v = view()
        v.text = "/mo"
        self.assertEqual(v.matches()[0][0], "model")
        v.text = "/model opus"
        self.assertEqual(v.matches(), [])           # menu closes once arguments start

    def test_help_and_unknown_and_not_here(self):
        v = view()
        v.slash("/help")
        v.slash("/compact")
        v.slash("/nonsense")
        E = v.t.entries
        self.assertEqual([e["k"] for e in E], ["local"] * 3)
        self.assertIn("isn't available", E[1]["lines"][0][0])
        self.assertEqual(E[2]["unknown"], "Unknown command: /nonsense")

    def test_enter_runs_the_highlighted_command(self):
        v = view()
        ran = []
        v.c_status = lambda cmd, arg: ran.append(cmd)
        v.handle("/stat\r")
        self.assertEqual(ran, ["/status"])
        self.assertEqual(v.text, "")

    def test_tab_completes(self):
        v = view()
        v.handle("/eff\t")
        self.assertEqual(v.text, "/effort ")

    def test_slash_is_never_sent_as_a_message(self):
        v = view()
        sent = []
        v.send = lambda *a, **k: sent.append(a)
        v.handle("/todos\r")
        self.assertEqual(sent, [])

    def test_exit_closes(self):
        v = view()
        self.assertTrue(v.handle("/exit\r"))
        self.assertEqual(v.switch_to, "")

    def test_stop_needs_two(self):
        v = view()
        calls = []
        old, vv.daemon = vv.daemon, lambda msg: calls.append(msg) or {"ok": True}
        try:
            v.slash("/stop")
            self.assertEqual(calls, [])
            v.slash("/stop")
            self.assertEqual(calls[0]["op"], "agent_stop")
        finally:
            vv.daemon = old

    def test_image_command_opens_newest(self):
        v = view()
        v.t.add(tool("t1", "Read", {"file_path": "/tmp/x.png"}))
        v.t.add(result("t1", [{"type": "image", "source": {"type": "base64", "data": png()}}]))
        v.slash("/image")
        self.assertEqual(v.opened, [1])


class Extras(unittest.TestCase):
    def test_drag_selects_and_copies(self):
        v = view()
        v.S.draw = lambda *a, **k: None
        v.t.add(text("alpha beta gamma"))
        v.refresh()
        y = next(i for i, x in enumerate(v.frame) if isinstance(x, str) and "alpha" in P(x))
        got = []
        old, vv.to_clipboard = vv.to_clipboard, lambda t: got.append(t)
        try:
            v.handle(f"\x1b[<0;3;{y + 1}M\x1b[<32;12;{y + 1}M\x1b[<0;12;{y + 1}m")
        finally:
            vv.to_clipboard = old
        self.assertEqual(got, ["alpha beta"])
        self.assertEqual(P(vv.hilite("\033[1mabc\033[0mdef", 1, 4)), "abcdef")
        self.assertIn("\033[7m", vv.hilite("abcdef", 1, 4))

    def test_clipboard_klipper_first_then_wl_copy(self):
        from types import SimpleNamespace as NS
        from unittest import mock
        sent, ran = [], []
        good = NS(SessionBus=lambda: NS(call_blocking=lambda *a, **k: sent.append(a[-1][0])))

        def missing(*a, **k):
            raise FileNotFoundError("wl-copy")
        with mock.patch.dict(sys.modules, {"dbus": good}), mock.patch.object(vv.subprocess, "run", missing):
            self.assertIsNone(vv.to_clipboard("héllo\n-x"))
        self.assertEqual(sent, ["héllo\n-x"])
        with mock.patch.dict(sys.modules, {"dbus": None}):
            with mock.patch.object(vv.subprocess, "run", lambda c, **k: ran.append((c, k["input"]))):
                self.assertIsNone(vv.to_clipboard("a"))
            with mock.patch.object(vv.subprocess, "run", missing):
                self.assertIn("isn't installed", vv.to_clipboard("a"))
        self.assertEqual(ran, [(["wl-copy"], "a")])

    def test_bang_runs_a_shell_command_and_is_not_sent(self):
        v = view()
        sent = []
        v.send = lambda *a, **k: sent.append(a)
        v.handle("!echo hi-there\r")
        e = v.t.entries[-1]
        for _ in range(100):
            if not e.get("busy"):
                break
            vv.time.sleep(0.05)
        self.assertEqual(sent, [])
        self.assertEqual(e["lines"], [("hi-there", "")])
        self.assertTrue(any(x.startswith("! echo hi-there") for x in rows(v)))

    def test_at_picks_a_file(self):
        with tempfile.TemporaryDirectory() as d:
            open(os.path.join(d, "README.md"), "w").close()
            os.mkdir(os.path.join(d, "src"))
            v = view()
            v.t.cwd = d
            v.handle("see @re")
            self.assertEqual(v.files(), ["README.md"])
            self.assertTrue(any("+ README.md" in P(x) for x in v.bottom()[0]))
            v.handle("\r")                                # Enter picks, it does not send
            self.assertEqual(v.text, "see @README.md ")
            v.handle("@s\t")
            self.assertEqual(v.text, "see @README.md @src/")

    def test_config_dialog_changes_and_saves(self):
        v = view()
        v.handle("/config\r")
        self.assertEqual(v.dialog["title"], "Settings")
        v.handle("\x1b[B\x1b[B\r")                      # Detailed transcript
        self.assertTrue(v.detail)
        v.handle("\x1b[B\x1b[B\r")                      # Picture size
        self.assertEqual(v.cfg["picture_size"], "medium")
        self.assertEqual(json.load(open(vv.CFG_FILE))["picture_size"], "medium")
        v.handle("\x1b")
        self.assertIsNone(v.dialog)
        os.remove(vv.CFG_FILE)

    def test_model_picker_sets_the_model(self):
        v = view()
        calls = []
        old, vv.daemon = vv.daemon, lambda msg: calls.append(msg) or {"ok": True, "model": msg.get("model")}
        try:
            v.handle("/model\r")
            v.handle("3")
        finally:
            vv.daemon = old
        self.assertEqual((calls[0]["op"], calls[0]["model"]), ("agent_set", "opus"))
        self.assertIsNone(v.dialog)


if __name__ == "__main__":
    unittest.main()
