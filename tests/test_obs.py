"""obs tools: going live must always ask first."""
import os
import unittest
from unittest import mock

from vc import obs


class Loop:
    def call_soon_threadsafe(self, f):
        f()


class App:
    loop = Loop()

    def __init__(self):
        self.asked = []

    def ask_user(self, kind, say, yes, no=None, detail="", **_):
        self.asked.append((kind, say, yes, no))


class FakeOBS:
    def __init__(self, live=False):
        self.live, self.calls = live, []

    def call(self, req, data=None):
        self.calls.append(req)
        if req == "GetStreamStatus":
            return {"outputActive": self.live}
        if req == "StartStream":
            self.live = True
        return {}

    def close(self):
        pass

    __enter__ = lambda self: self          # noqa: E731
    __exit__ = lambda self, *a: None        # noqa: E731


class GoLive(unittest.TestCase):
    def setUp(self):
        self.fake = FakeOBS()
        p = [mock.patch.object(obs, "connect", lambda **k: self.fake),
             mock.patch.object(obs, "obs_running", lambda: True),
             mock.patch.object(obs, "has_stream_key", lambda: (True, "Twitch")),
             mock.patch.object(obs.time, "sleep", lambda s: None)]
        for x in p:
            x.start()
            self.addCleanup(x.stop)

    def test_start_only_asks(self):
        app = App()
        res = obs.obs_stream(app, "start")
        self.assertTrue(res["silent"])
        self.assertEqual(len(app.asked), 1)
        self.assertNotIn("StartStream", self.fake.calls)

    def test_yes_goes_live_no_does_not(self):
        app = App()
        obs.obs_stream(app, "start")
        _, _, yes, no = app.asked[0]
        no()
        self.assertNotIn("StartStream", self.fake.calls)
        self.assertEqual(yes()["say"], "You're live on Twitch")
        self.assertIn("StartStream", self.fake.calls)

    def test_already_live_no_question(self):
        self.fake.live = True
        app = App()
        self.assertEqual(obs.obs_stream(app, "start")["say"], "You're already live")
        self.assertEqual(app.asked, [])

    def test_no_key(self):
        with mock.patch.object(obs, "has_stream_key", lambda: (False, "Twitch")):
            app = App()
            self.assertFalse(obs.obs_stream(app, "start")["ok"])
            self.assertEqual(app.asked, [])


class Placement(unittest.TestCase):
    def test_bars_letterbox(self):
        import numpy as np
        img = np.zeros((500, 800, 3), np.int16)
        img[70:430, 80:720] = (np.random.RandomState(1).rand(360, 640, 3) * 200 + 30).astype(np.int16)
        self.assertEqual(obs.bars(img), (80, 70, 80, 70))

    def test_bars_none_and_dark_scene(self):
        import numpy as np
        full = (np.random.RandomState(2).rand(300, 400, 3) * 200 + 30).astype(np.int16)
        self.assertEqual(obs.bars(full), (0, 0, 0, 0))
        black = np.zeros((300, 400, 3), np.int16)          # all black: never cut more than 45% a side
        self.assertTrue(all(c <= 0.48 * 400 + 1 for c in obs.bars(black)))

    def test_exact_colour_beats_dark_video(self):
        import numpy as np
        R = np.random.RandomState(0)
        f = np.zeros((500, 800, 3), np.int16)
        f[70:430, 80:720] = (R.rand(360, 640, 3) * 6).astype(np.int16)     # nearly black scene, never one exact colour
        self.assertEqual(obs.bars(f), (80, 70, 80, 70))

    def test_seam_and_one_black_frame(self):
        import numpy as np
        R = np.random.RandomState(1)
        g = np.zeros((500, 800, 3), np.int16)
        g[70:430, 80:720] = (R.rand(360, 640, 3) * 200 + 30).astype(np.int16)
        g[69, 80:720] = 60                                                     # blended line between bar and picture
        self.assertEqual(obs.bars(g), (80, 69 + 1, 80, 70))
        a = (R.rand(300, 400, 3) * 200 + 30).astype(np.int16)
        a[:20] = 0                                                             # fade to black in one frame only
        b = (R.rand(300, 400, 3) * 200 + 30).astype(np.int16)
        self.assertEqual(obs.bars([a, b]), (0, 0, 0, 0))

    def test_grey_bars(self):
        import numpy as np
        k = np.zeros((500, 800, 3), np.int16) + np.array([30, 31, 34])
        k[:, 150:650] = (np.random.RandomState(2).rand(500, 500, 3) * 200 + 30).astype(np.int16)
        self.assertEqual(obs.bars(k), (150, 0, 150, 0))

    def test_corner_and_size(self):
        self.assertEqual(obs.parse_corner(""), "top left")
        self.assertEqual(obs.parse_corner("the bottom right corner"), "bottom right")
        self.assertEqual(obs.parse_corner("top-right"), "top right")
        self.assertAlmostEqual(obs.parse_size(""), 1 / 3)
        self.assertEqual(obs.parse_size("a quarter"), 0.25)
        self.assertEqual(obs.parse_size("40%"), 0.4)

    def test_popouts(self):
        main = {"caption": "(1) Discord | #memes | My Server", "w": 1080, "h": 960}
        pop = {"caption": "Discord", "w": 800, "h": 450}
        self.assertEqual(obs.popouts([main]), [])
        self.assertEqual(obs.popouts([main, pop]), [pop])
        self.assertEqual(obs.popouts([dict(main, caption="Discord"), pop]), [pop])


class ClosedOBS(unittest.TestCase):
    def test_windows_are_taken_out_and_the_rest_stays(self):
        import json
        import tempfile
        item = lambda n: {"name": n, "visible": True}                      # noqa: E731
        d = {"sources": [{"id": "scene", "name": "S", "settings": {"items": [item("Mic"), item(obs.WINDOWS), item(obs.FRIEND)]}},
                         {"id": obs.CAPTURE_KIND, "name": obs.WINDOWS}, {"id": "x", "name": "Mic"}]}
        with tempfile.TemporaryDirectory() as t:
            p = os.path.join(t, "s.json")
            with open(p, "w") as f:
                json.dump(d, f)
            with mock.patch.object(obs, "_scene_file", lambda: p), \
                    mock.patch.object(obs, "run", lambda *a, **k: mock.Mock(returncode=1)):
                self.assertTrue(obs.hide_friend_in_config())
                self.assertFalse(obs.hide_friend_in_config())
            with open(p) as f:
                d = json.load(f)
        self.assertEqual([x["name"] for x in d["sources"]], ["S", "Mic"])
        self.assertEqual([(i["name"], i["visible"]) for i in d["sources"][0]["settings"]["items"]],
                         [("Mic", True), (obs.FRIEND, False)])

    def test_places(self):
        for said, c in (("the bottom right corner", "bottom right"), ("top middle", "top middle"), ("left side", "middle left"),
                        ("", "top left")):
            self.assertEqual(obs.parse_corner(said), c)


if __name__ == "__main__":
    unittest.main()


class StreamCapture(unittest.TestCase):
    """The Discord-stream capture must never show the wrong window, and OBS must only be started once."""

    class Tr:
        def __init__(self, w, h):
            self.w, self.h = w, h

        def call(self, req, data=None):
            return {"sceneItemTransform": {"sourceWidth": self.w, "sourceHeight": self.h}}

    def test_capture_of_the_main_window_is_rejected(self):
        pop = {"id": "p", "w": 1080, "h": 608}
        main = {"id": "m", "w": 1080, "h": 640}         # nearly the same shape: only the size tells them apart
        self.assertTrue(obs._source_matches(self.Tr(1080, 608), "s", 1, pop, [pop, main]))
        self.assertFalse(obs._source_matches(self.Tr(1080, 640), "s", 1, pop, [pop, main]))

    def test_saved_capture_is_hidden_before_obs_opens(self):
        import json
        import os
        import tempfile
        d = tempfile.mkdtemp()
        path = os.path.join(d, "Untitled.json")
        with open(path, "w") as f:
            json.dump({"sources": [{"id": "scene", "settings": {"items": [
                {"name": obs.FRIEND, "visible": True}, {"name": "Game", "visible": True}]}}]}, f)
        with mock.patch.object(obs, "_scene_file", return_value=path), \
                mock.patch.object(obs, "run", return_value=mock.Mock(returncode=1)):
            self.assertTrue(obs.hide_friend_in_config())
            self.assertFalse(obs.hide_friend_in_config())          # already hidden: file left alone
        items = json.load(open(path))["sources"][0]["settings"]["items"]
        self.assertEqual([i["visible"] for i in items], [False, True])

    def test_obs_is_launched_once(self):
        import os
        import tempfile
        stamp = os.path.join(tempfile.mkdtemp(), "launched")
        launched = []
        with mock.patch.object(obs, "LAUNCH_STAMP", stamp), \
                mock.patch.object(obs, "run", return_value=mock.Mock(returncode=1)), \
                mock.patch.object(obs, "hide_friend_in_config"), \
                mock.patch.object(obs, "launch", side_effect=launched.append):
            self.assertTrue(obs.launch_obs(["--minimize-to-tray"]))
            self.assertFalse(obs.launch_obs(["--startrecording"]))  # a second ask in the same second
        self.assertEqual(launched, [["obs", "--minimize-to-tray"]])
