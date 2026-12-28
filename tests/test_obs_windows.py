"""Windows and tabs in OBS corners: which one the user means, places, and leaving nothing behind."""
import os
import tempfile
import unittest
import urllib.request
from types import SimpleNamespace
from unittest import mock

from vc import obs, obs_windows as W

APP = SimpleNamespace(cfg={"monitors": {"left": {"output": "HDMI-A-2"}, "main": {"output": "DP-1"}}})


def win(i, cls, title, **k):
    return dict({"id": i, "cls": cls, "title": title, "min": False, "below": False, "active": False, "skip": False}, **k)


WINS = [win("s", "steam", "Steam"), win("p", "spotifast", "AJR - Bummerland"), win("c", "steam_app_289070", "Sid Meier's Civilization VI"),
        win("m", W.TITLE, W.TITLE), win("f", "firefox", "Cats - YouTube — Mozilla Firefox", active=True)]
TABS = [{"title": "Inbox", "url": "https://mail.example.com/", "selected": False, "window": 0},
        {"title": "Cats - YouTube", "url": "https://www.youtube.com/watch?v=1", "selected": True, "window": 0}]


class Finds(unittest.TestCase):
    def setUp(self):
        for p in (mock.patch.object(W, "windows", lambda: WINS), mock.patch.object(W.tabs, "tabs", lambda: TABS),
                  mock.patch("vc.llm.quick", side_effect=RuntimeError)):
            p.start()
            self.addCleanup(p.stop)

    def test_apps(self):
        for said, i in (("Spotify", "p"), ("the Steam window", "s"), ("civilization", "c"), ("firefox", "f"), ("this window", "f")):
            self.assertEqual(W.find(APP, said).get("uuid"), i, said)

    def test_tabs_and_addresses(self):
        self.assertEqual(W.find(APP, "the YouTube tab")["url"], TABS[1]["url"])
        self.assertEqual(W.find(APP, "youtube")["kind"], "tab")
        self.assertEqual(W.find(APP, "this tab")["url"], TABS[1]["url"])
        self.assertEqual(W.find(APP, "twitch.tv/someone")["url"], "https://twitch.tv/someone")

    def test_screens_and_nothing(self):
        self.assertEqual(W.find(APP, "left", "screen")["output"], "HDMI-A-2")
        self.assertIsInstance(W.find(APP, "zebra calculator"), str)
        self.assertIsInstance(W.find(APP, W.TITLE, "window"), str)       # never the mirror itself

    def test_which_one_in_obs(self):
        a, b = ({"name": n, "said": s} for n, s in (("Spotifast", "Spotify"), ("Cats - YouTube", "youtube")))
        self.assertEqual(W.choose([a, b], "the YouTube tab"), ([b], ""))
        self.assertEqual(W.choose([a, b], "everything"), ([a, b], ""))
        self.assertEqual(W.choose([a], ""), ([a], ""))
        self.assertTrue(W.choose([a, b], "")[1])


class Pieces(unittest.TestCase):
    def test_page_serves_only_its_key_and_waits(self):
        p = W._Page("https://example.com/x")
        self.addCleanup(p.close)
        get = lambda u: urllib.request.urlopen(u).read().decode()        # noqa: E731
        self.assertIn(p.title, get(p.address))
        self.assertEqual(get(p.address + "/go"), "")
        p.go = True
        self.assertEqual(get(p.address + "/go"), "https://example.com/x")
        with self.assertRaises(urllib.error.HTTPError):
            get(p.address.rsplit("/", 1)[0] + "/other")

    def test_toolbar_is_measured(self):
        import numpy as np
        f = np.zeros((810, 1280, 3), np.int16) + 30
        f[90:, :] = (122, 63, 168)
        self.assertEqual(W._flat(f), (0, 90, 1280, 810))

    def test_live_asks_first(self):
        asked = []
        fake = mock.MagicMock()
        fake.call.side_effect = lambda r, d=None: {"outputActive": True, "currentProgramSceneName": "S"}
        app = SimpleNamespace(cfg={}, loop=SimpleNamespace(call_soon_threadsafe=lambda f: f()),
                              ask_user=lambda *a, **k: asked.append(a))
        with mock.patch.object(W, "connect", lambda **k: fake), mock.patch.object(W, "_add") as add:
            self.assertTrue(W.obs_window(app, "add", "Spotify")["silent"])
        self.assertEqual((len(asked), add.called), (1, False))

    def test_closed_obs_gives_windows_back(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(W, "STATE", os.path.join(d, "w.json")), \
                mock.patch.object(obs, "obs_running", lambda: False), mock.patch.object(obs, "hide_friend_in_config"), \
                mock.patch.object(W, "_give_back") as back, mock.patch.object(W, "_mirror") as m:
            W._save([{"item": 1, "scene": "S", "name": "x", "uuid": "u"}], "tok")
            W.tidy()
            self.assertEqual((W._load(), W._file()["token"], back.call_count), ([], "tok", 1))
            m.assert_called_with({"quit": True})


if __name__ == "__main__":
    unittest.main()
