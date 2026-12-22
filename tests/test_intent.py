"""Matcher tests: python3 -m unittest discover -s tests"""
import os
import sys
import unittest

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


if __name__ == "__main__":
    unittest.main()
