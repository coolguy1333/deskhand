"""Sound without Audio Mixer (vc/plainaudio.py): pactl is faked, nothing on this PC changes."""
import json
import os
import subprocess
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from vc import plainaudio as pa  # noqa: E402

STREAMS = [
    {"index": 7, "properties": {"application.name": "Spotify", "application.process.binary": "spotify"},
     "volume": {"front-left": {"value_percent": "40%"}}, "mute": False},
    {"index": 9, "properties": {"application.name": "Firefox", "application.process.binary": "firefox"},
     "volume": {"front-left": {"value_percent": "80%"}}, "mute": True},
]


class FakePactl:
    def __init__(self):
        self.calls = []

    def __call__(self, cmd, **_):
        self.calls.append(cmd[1:])
        out = ""
        if cmd[1:] == ["-f", "json", "list", "sink-inputs"]:
            out = json.dumps(STREAMS)
        elif cmd[1] == "get-sink-volume":
            out = "Volume: front-left: 32768 /  50% / -18.06 dB,   front-right: 32768 /  50% / -18.06 dB"
        elif cmd[1] == "get-sink-mute":
            out = "Mute: no"
        elif cmd[1] == "get-source-mute":
            out = "Mute: yes"
        elif cmd[1] == "get-source-volume":
            out = "Volume: mono: 45875 /  70% / -9.29 dB"
        return subprocess.CompletedProcess(cmd, 0, out, "")


class PlainAudio(unittest.TestCase):
    def setUp(self):
        self.fake = FakePactl()
        p = mock.patch.object(pa.subprocess, "run", self.fake)
        p.start()
        self.addCleanup(p.stop)

    def test_master_and_mic(self):
        kind, ids, label, err = pa.resolve("")
        self.assertEqual((kind, ids, label, err), ("sink", ["@DEFAULT_SINK@"], "Volume", None))
        self.assertEqual(pa.level(kind, ids), (50, False))
        kind, ids, label, err = pa.resolve("my mic")
        self.assertEqual((kind, label), ("source", "Mic"))
        self.assertEqual(pa.level(kind, ids), (70, True))

    def test_channel_words_find_app_streams(self):
        kind, ids, label, err = pa.resolve("music")
        self.assertEqual((kind, [i["id"] for i in ids], label, err), ("streams", [7], "Music", None))
        kind, ids, label, err = pa.resolve("youtube")
        self.assertEqual([i["id"] for i in ids], [9])
        self.assertEqual(pa.level(kind, ids), (80, True))
        kind, ids, label, err = pa.resolve("firefox")
        self.assertEqual(([i["id"] for i in ids], label), ([9], "Firefox"))

    def test_nothing_playing(self):
        kind, ids, label, err = pa.resolve("chat")
        self.assertIsNone(kind)
        self.assertIn("Nothing called chat", err)

    def test_set_commands(self):
        kind, ids, _, _ = pa.resolve("music")
        self.assertIsNone(pa.set_volume(kind, ids, 200))
        self.assertIn(["set-sink-input-volume", "7", "150%"], self.fake.calls)
        self.assertIsNone(pa.set_mute("source", ["@DEFAULT_SOURCE@"], True))
        self.assertIn(["set-source-mute", "@DEFAULT_SOURCE@", "1"], self.fake.calls)


if __name__ == "__main__":
    unittest.main()
