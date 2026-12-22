"""Agent questions that are more than yes/no: NEEDS_ANSWER / OPTIONS / PICK / REASON parsing, matching a spoken or
typed reply to the options, what the agent is told, and the Watch-live question box.
Run: python3 -m unittest tests.test_questions   (never starts Claude or talks to the daemon)"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from vc import agents  # noqa: E402
from tests.test_limits import Isolated  # noqa: E402
from tests.test_agent_view import P, view, vv  # noqa: E402

PRINTERS = ["Printer A", "Printer mini", "Printer XL"]
FILES = ["photos", "videos", "music"]


class Parse(unittest.TestCase):
    def test_choice(self):
        q = agents.parse_question("Sliced it.\nNEEDS_ANSWER: Which printer should I use?\n"
                                  "OPTIONS: Printer A | Printer mini | Printer XL\nREASON: All three are idle.\n")
        self.assertEqual(q, {"what": "Which printer should I use?", "why": "All three are idle.", "kind": "choice",
                             "options": PRINTERS})

    def test_several_numbered_options(self):
        q = agents.parse_question("NEEDS_ANSWER: Which folders should I keep?\nOPTIONS: 1. photos | 2. videos | "
                                  "3. music\nPICK: several\nREASON: The disk is full.")
        self.assertEqual((q["kind"], q["options"]), ("multi", FILES))

    def test_open_question(self):
        q = agents.parse_question("NEEDS_ANSWER: What should I call the repo?\nREASON: You didn't say.")
        self.assertEqual((q["kind"], q["options"]), ("text", []))

    def test_one_option_is_an_open_question(self):
        q = agents.parse_question("NEEDS_ANSWER: Name for the build?\nOPTIONS: nightly\nREASON: x")
        self.assertEqual(q["kind"], "text")

    def test_permission_is_still_yes_no(self):
        q = agents.parse_question("NEEDS_PERMISSION: Delete the old backups\nREASON: The disk is full.\n")
        self.assertEqual(q, {"what": "Delete the old backups", "why": "The disk is full.", "kind": "yesno"})

    def test_last_question_wins(self):
        q = agents.parse_question("NEEDS_PERMISSION: Delete stuff\nREASON: x\nlater...\n"
                                  "NEEDS_ANSWER: Which one?\nOPTIONS: a | b\nREASON: y")
        self.assertEqual(q["kind"], "choice")

    def test_nothing(self):
        self.assertIsNone(agents.parse_question("All done.\nSPOKEN: Done."))


class Match(unittest.TestCase):
    def test_single(self):
        for said, want in [("2", ["Printer mini"]), ("the second one", ["Printer mini"]), ("printer a", ["Printer A"]),
                           ("the mini", ["Printer mini"]), ("printer mini please", ["Printer mini"]), ("the last one", ["Printer XL"]),
                           ("first", ["Printer A"]), ("one", ["Printer A"]), ("the xl", ["Printer XL"])]:
            with self.subTest(said=said):
                self.assertEqual(agents.match_options(said, PRINTERS), want)

    def test_not_a_plain_pick(self):
        for said in ("not printer a", "printer a but load PETG instead of PLA first", "yes", "turn the volume down",
                     "first and third", ""):
            with self.subTest(said=said):
                self.assertEqual(agents.match_options(said, PRINTERS), [])

    def test_several(self):
        for said, want in [("photos and music", ["photos", "music"]), ("first and third", ["photos", "music"]),
                           ("1 3", ["photos", "music"]), ("all of them", FILES), ("everything", FILES),
                           ("both", [])]:
            with self.subTest(said=said):
                self.assertEqual(agents.match_options(said, FILES, multi=True), want)
        self.assertEqual(agents.match_options("both of them", ["a", "b"], multi=True), ["a", "b"])


class Answers(Isolated):
    def waiting(self, aid, kind="choice", options=PRINTERS):
        a = self.agent(aid, status="waiting")
        a.status = "waiting"
        a.ask = {"what": "Which printer should I use?", "why": "x", "kind": kind, "options": options}
        return a

    def test_finish_waits_on_the_question(self):
        a = self.agent("f1", status="running")
        a._finish("Sliced.\nNEEDS_ANSWER: Which printer should I use?\nOPTIONS: Printer A | Printer mini\nREASON: Both idle.", "")
        self.assertEqual(a.status, "waiting")
        self.assertEqual(a.ask["options"], ["Printer A", "Printer mini"])

    def test_choose(self):
        a = self.waiting("c1")
        a.choose(["Printer mini"])
        self.assertIn('They picked: "Printer mini"', self.resumed[-1][1])

    def test_choose_by_number_and_several(self):
        a = self.waiting("c2", "multi", FILES)
        a.choose([1, "3"])
        self.assertIn('They picked these: "photos", "music"', self.resumed[-1][1])

    def test_spoken_reply_that_names_an_option_is_a_pick(self):
        a = self.waiting("c3")
        a.answer(None, "the second one")
        self.assertIn('They picked: "Printer mini"', self.resumed[-1][1])

    def test_own_words_pass_through(self):
        a = self.waiting("c4")
        a.answer(None, "printer a but load PETG first")
        self.assertIn('own words: "printer a but load PETG first"', self.resumed[-1][1])

    def test_yes_to_a_choice_is_their_words_not_permission(self):
        a = self.waiting("c5")
        a.answer(True)
        self.assertIn('own words: "yes"', self.resumed[-1][1])
        self.assertNotIn("said YES", self.resumed[-1][1])

    def test_yes_no_unchanged(self):
        a = self.waiting("c6", "yesno", None)
        a.ask = {"what": "Delete the old backups", "why": "x"}          # saved before kinds existed
        a.answer(True)
        self.assertIn("The user said YES to: Delete the old backups", self.resumed[-1][1])


class WatchLive(unittest.TestCase):
    def v(self, kind, options):
        v = view()
        v.agent = {"status": "waiting", "ask": {"what": "Which one?", "why": "x", "kind": kind, "options": options}}
        v.last_status = "waiting"
        self.calls = []
        self.old, vv.daemon = vv.daemon, lambda msg: self.calls.append(msg) or {"ok": True}
        self.addCleanup(lambda: setattr(vv, "daemon", self.old))
        return v

    def test_box_lists_options(self):
        v = self.v("choice", PRINTERS)
        text = "\n".join(P(x) for x in v.bottom()[0] if isinstance(x, str))
        for o in ("1. Printer A", "2. Printer mini", "3. Printer XL", "Question"):
            self.assertIn(o, text)

    def test_number_picks(self):
        v = self.v("choice", PRINTERS)
        v.handle("3")
        self.assertEqual(self.calls, [{"op": "agent_answer", "id": "abc123", "picks": ["Printer XL"],
                                       "via": "watch window"}])

    def test_arrows_then_enter(self):
        v = self.v("choice", PRINTERS)
        v.handle("\x1b[B\x1b[B\x1b[B\x1b[B\r")              # wraps round: 0 -> 1 -> 2 -> 0 -> 1
        self.assertEqual(self.calls[-1]["picks"], ["Printer mini"])

    def test_multi_ticks_then_sends(self):
        v = self.v("multi", FILES)
        v.handle("1")
        v.handle("3")
        text = "\n".join(P(x) for x in v.bottom()[0] if isinstance(x, str))
        self.assertIn("[✓] photos", text)
        self.assertIn("[ ] videos", text)
        v.handle("\r")
        self.assertEqual(self.calls[-1]["picks"], ["photos", "music"])

    def test_typed_words_still_go_as_a_message(self):
        v = self.v("choice", PRINTERS)
        v.handle("use printer a but with PETG\r")
        self.assertEqual(self.calls[-1]["op"], "agent_tell")

    def test_open_question_enter_on_empty_does_nothing(self):
        v = self.v("text", [])
        v.handle("\r")
        self.assertEqual(self.calls, [])


if __name__ == "__main__":
    unittest.main()
