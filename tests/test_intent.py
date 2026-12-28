"""Matcher tests: python3 -m unittest discover -s tests"""
import os
import sys
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from vc import intent, tools  # noqa: E402

CASES = {
    "remember that i like chat at 60": ("remember", {}),
    "forget the thing about chat": ("forget", {}),
    "how much claude have i used today": ("claude_usage", {}),
    "i don't like this song": ("media", {"action": "next"}),
    "what do you remember about me": ("memories", {}),
    "what song is this": ("now_playing", {}),
    "what's the music volume": ("volume_query", {"target": "Music"}),
    "turn music down everywhere": ("volume", {"target": "Music", "mix": "all", "direction": "down"}),
    "turn up my chat on my headphones by 20 percent": ("volume", {"target": "Chat", "mix": "Headphones", "direction": "up", "amount": 20}),
    "turn chat up a little": ("volume", {"target": "Chat", "direction": "up", "size": "little"}),
    "set music to 40 on the speaker": ("volume", {"target": "Music", "mix": "Speaker", "direction": "set", "amount": 40}),
    "mute my mic": ("mute", {"target": "Mic", "state": "on"}),
    "skip this song": ("media", {"action": "next"}),
    "pause the music": ("media", {"action": "pause"}),
    "play Get Lucky by Daft Punk": ("music_play", {"request": "get lucky by daft punk"}),
    "play the hamilton soundtrack": ("music_play", {}),
    "play my Workout playlist": ("music_play", {"request": "my workout playlist"}),
    "mute myself on discord": ("discord", {"action": "mute"}),
    "deafen myself": ("discord", {"action": "deafen"}),
    "dim my left monitor to 30": ("brightness", {"which": "left", "direction": "set", "amount": 30}),
    "make the big monitor a bit brighter": ("brightness", {"which": "big", "direction": "up", "size": "little"}),
    "turn off night mode": ("night_mode", {"state": "off"}),
    "set a timer for 20 minutes": ("timer", {"duration": "20 minutes"}),
    "set an alarm for 4.23": ("alarm", {"at": "4.23"}),
    "remind me at 5 to call dad": ("alarm", {"label": "call dad"}),
    "remind me in 10 minutes to check the print": ("timer", {"label": "check the print"}),
    "will it snow tomorrow": ("weather", {"when": "tomorrow"}),
    "update the discord bot": ("agent", {}),
    "can you prompt an agent to update the discord bot": ("agent", {}),
    "look up who won the packers game": ("ask", {}),
    "what was i working on in claude today": ("claude_recap", {"when": "today"}),
    "reset my audio": ("audio_default", {"action": "restore"}),
    "save these as my default audio levels": ("audio_default", {"action": "save"}),
    "put audio into game mode": ("unknown_mode", {"name": "game"}),
    "undo that": ("undo", {}),
    "set a pizza timer for 10 minutes": ("timer", {"duration": "10 minutes", "label": "pizza"}),
    "start a 10 minute timer for the pizza": ("timer", {"duration": "10 minute", "label": "pizza"}),
    "set a timer for 6 minutes called laundry": ("timer", {"duration": "6 minutes", "label": "laundry"}),
    "cancel the pizza timer": ("timer_cancel", {"label": "pizza"}),
    "cancel my alarm": ("timer_cancel", {"kind": "alarm"}),
    "play the vine boom sound": ("soundboard", {"name": "vine boom", "action": "play"}),
    "play the sound of silence": ("music_play", {}),
    "stop the sounds": ("soundboard", {"action": "stop"}),
    "shuffle on": ("spotify_mode", {"what": "shuffle", "state": "on"}),
    "repeat this song": ("spotify_mode", {"what": "repeat", "state": "track"}),
    "rewind 10 seconds": ("spotify_seek", {"seconds": -10}),
    "turn on noise suppression": ("mixer_fx", {"effect": "noise suppression", "state": "on"}),
    "turn off the speaker": ("mute", {"target": "Speaker", "state": "on"}),
    "turn my mic off": ("mute", {"target": "Mic", "state": "on"}),
    "turn off the music": ("media", {"action": "pause"}),
    "blank my screens": ("blank_screens", {"state": "on"}),
    "turn off my monitors": ("blank_screens", {"state": "on"}),
    "unblank the screens": ("blank_screens", {"state": "off"}),
    "turn the brightness up on the touchscreen": ("brightness", {"which": "touchscreen"}),
    "shut down my computer": ("power", {"action": "shutdown"}),
    "put my computer to sleep": ("power", {"action": "sleep"}),
    "silent mode": ("silent_mode", {"state": "on"}),
    "you can talk again": ("silent_mode", {"state": "off"}),
    "what can you do": ("help", {}),
    "note that the printer needs filament": ("note", {"text": "the printer needs filament"}),
    "read my notes": ("notes_read", {}),
    "how's the agent doing": ("agent_status", {}),
    "good morning": ("briefing", {}),
    "how bright are my monitors": ("brightness_query", {}),
    "yes": ("confirm", {"answer": True}),
}


class Matcher(unittest.TestCase):
    def test_cases(self):
        for text, (tool, args) in CASES.items():
            with self.subTest(text=text):
                m = intent.match(text, {"profiles": ["Default"]})
                self.assertIsNotNone(m, text)
                self.assertEqual(m[0], tool)
                for k, v in args.items():
                    self.assertEqual(m[1].get(k), v, f"{text}: {k}")

    def test_not_commands(self):
        for text in ("how tall is the eiffel tower", "who made the game portal", "what is a noise gate",
                     "restart the bot", "turn off the lights"):
            self.assertIsNone(intent.match(text, {}), text)

    def test_wake_word(self):
        w = ["computer", "jarvis"]
        self.assertEqual(intent.strip_wake("Computer, turn it up", w), (True, "turn it up"))
        self.assertEqual(intent.strip_wake("Hey Jarvis mute my mic", w), (True, "mute my mic"))
        self.assertTrue(intent.strip_wake("Jervis, skip", w)[0])
        for text in ("computers are cool", "the computer is on", "Travis play music", "Okay"):
            self.assertFalse(intent.strip_wake(text, w)[0], text)

    def test_times(self):
        self.assertEqual(tools.parse_duration("an hour and a half"), 5400)
        for text, want in (("half an hour", 1800), ("two and a half hours", 9000), ("forty five minutes", 2700),
                           ("a minute and a half", 90), ("1 hour 30 minutes", 5400), ("10", 600), ("a", None)):
            self.assertEqual(tools.parse_duration(text), want, text)
        self.assertEqual(tools.parse_duration("90 seconds"), 90)
        self.assertEqual(tools.parse_clock("7 in the morning")[1], "7:00 a.m.")
        self.assertEqual(tools.parse_clock("423 pm")[1], "4:23 p.m.")

    def test_alarm_says_the_right_day(self):
        """just after midnight, 11:58 pm is today, however many hours away; 12:10 am at 11 pm is tomorrow"""
        said = {}
        for now, at in ((time.mktime((2030, 5, 6, 0, 44, 0, 0, 0, -1)), "11:58 pm"),
                        (time.mktime((2030, 5, 6, 23, 0, 0, 0, 0, -1)), "12:10 am")):
            clock = mock.Mock(wraps=time)
            clock.time.return_value = now
            clock.localtime.side_effect = lambda t=None, now=now: time.localtime(now if t is None else t)
            with mock.patch.object(tools, "time", clock):
                said[at] = tools.alarm(mock.Mock(), at=at)["say"]
        self.assertEqual(said, {"11:58 pm": "Alarm set for 11:58 p.m.", "12:10 am": "Alarm set for 12:10 a.m. tomorrow"})

    def test_cancel_an_alarm_by_its_time(self):
        from vc.daemon import App
        def left(label, kind=""):
            d = mock.Mock(agents=mock.Mock(agents=[]), timers=[{"kind": "alarm", "label": "", "at": "11:57 p.m."}, {"kind": "alarm", "label": "", "at": "7:00 a.m."},
                                  {"kind": "agent_back", "label": "Back: print", "at": "11:57 a.m."}, {"kind": "timer", "label": "pizza"}])
            App.cancel_timers(d, label, kind)
            return [t.get("at") or t["label"] for t in d.timers]
        self.assertEqual(left("11 57", "alarm"), ["7:00 a.m.", "11:57 a.m.", "pizza"])
        self.assertEqual(left("7 am", "alarm"), ["11:57 p.m.", "11:57 a.m.", "pizza"])
        self.assertEqual(left("pizza"), ["11:57 p.m.", "7:00 a.m.", "11:57 a.m."])
        self.assertEqual(len(left("7 minute", "timer")), 4)

    def test_cancelled_check_back_is_forgotten_by_its_agent(self):
        from vc.daemon import App
        a, b = mock.Mock(id="a1", back_at=9.0, back_todo="x"), mock.Mock(id="b2", back_at=9.0, back_todo="y")
        d = mock.Mock(agents=mock.Mock(agents=[a, b]), timers=[
            {"kind": "agent_back", "label": "Back: print", "at": "2:11 a.m.", "agent": "a1"},
            {"kind": "agent_back", "label": "Back: upload", "at": "3:00 a.m.", "agent": "b2"}])
        self.assertEqual(App.cancel_timers(d, "print"), 1)
        self.assertEqual((a.back_at, a.back_todo, b.back_at), (0, "", 9.0))

    def test_timer_list_names_an_agent_once(self):
        app = mock.Mock()
        app.list_timers.return_value = [{"kind": "agent_back", "label": "Back: Check the print", "at": "2:11 a.m.", "due": 0}]
        self.assertEqual(tools.timer_list(app)["say"], "Check the print checks back at 2:11 a.m.")


if __name__ == "__main__":
    unittest.main()
