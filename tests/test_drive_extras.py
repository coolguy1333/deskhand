"""vc/drive_extras: cheap watching, the ledger, the Bloons TD 6 profile."""
import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from vc import drive_extras as dx  # noqa: E402
from PIL import Image, ImageDraw  # noqa: E402


class Pictures:
    """A fake screen: frame i is drawn by draw(i, ImageDraw); look() moves to the next frame."""

    def __init__(self, draw, size=(640, 360)):
        self.dir = tempfile.mkdtemp()
        self.draw, self.size, self.i = draw, size, 0
        self.path = os.path.join(self.dir, "desk.png")
        self._save()

    def _save(self):
        im = Image.new("RGB", self.size, (40, 120, 40))
        self.draw(self.i, ImageDraw.Draw(im))
        im.save(self.path)

    def look(self):
        self.i += 1
        self._save()
        return True


class Watch(unittest.TestCase):
    def test_small_movement_does_not_wake_it(self):
        # a few small "bloons" moving along: under the whole-picture threshold -> runs to the time limit
        p = Pictures(lambda i, d: d.ellipse((20 + 10 * i, 100, 40 + 10 * i, 120), fill=(255, 0, 0)))
        why, secs, looks = dx.watch(p.look, lambda: p.path, 2, every=0.1)
        self.assertIn("time was up", why)
        self.assertGreater(looks, 5)

    def test_big_change_wakes_it(self):
        # a Victory panel covers most of the picture from frame 4
        p = Pictures(lambda i, d: i >= 4 and d.rectangle((60, 40, 580, 320), fill=(250, 220, 60)))
        why, secs, looks = dx.watch(p.look, lambda: p.path, 10, every=0.05)
        self.assertEqual(why, "it changed")
        self.assertEqual(looks, 4)

    def test_box_change_wakes_it(self):
        # only a small counter changes, inside the watched box
        p = Pictures(lambda i, d: i >= 3 and d.rectangle((500, 10, 560, 40), fill=(255, 255, 255)))
        why, _, looks = dx.watch(p.look, lambda: p.path, 10, box=[480, 0, 160, 60], every=0.05)
        self.assertEqual(why, "it changed")
        self.assertEqual(looks, 3)

    def test_until_still(self):
        # a progress bar grows until frame 5, then stays
        p = Pictures(lambda i, d: d.rectangle((20, 300, 20 + 60 * min(i, 5), 320), fill=(255, 255, 255)))
        why, secs, _ = dx.watch(p.look, lambda: p.path, 10, box=[0, 280, 640, 60], until="still", every=0.1)
        self.assertEqual(why, "it stopped changing")
        self.assertLess(secs, 4)

    def test_stop(self):
        p = Pictures(lambda i, d: None)
        why, _, _ = dx.watch(p.look, lambda: p.path, 10, every=0.05, stop=lambda: p.i >= 2)
        self.assertEqual(why, "stopped")


class LedgerTest(unittest.TestCase):
    def setUp(self):
        self.path = os.path.join(tempfile.mkdtemp(), "ledger.json")

    def test_counts_persist_and_rules(self):
        led = dx.Ledger(self.path, max_tries=3)
        self.assertIn("won", led.record("Spa Pits / easy", "won"))
        led.record("Sulfur Springs / easy", "lost")
        led.record("Sulfur Springs / easy", "lost")
        led.record("Cubism / easy", "lost")
        third = led.record("Sulfur  springs / Easy", "lost")       # same item, spelled differently
        self.assertIn("MOVE ON", third)
        again = dx.Ledger(self.path, max_tries=3)                  # read back from the file
        self.assertIn("ALREADY WON", again.check_start("spa pits / easy"))
        self.assertIn("Leave it for now", again.check_start("Sulfur Springs / easy"))
        self.assertEqual(again.check_start("Cubism / easy"), "")
        self.assertIn("Spa Pits", again.summary())
        self.assertIn("Sulfur Springs / easy (3 lost)", again.summary())

    def test_last_item_left_may_be_retried(self):
        led = dx.Ledger(None, max_tries=3)
        for _ in range(3):
            led.record("Hard map", "lost")
        led.record("Easy map", "won")
        self.assertEqual(led.check_start("Hard map"), "")         # nothing else left: keep trying


class BTD6Test(unittest.TestCase):
    def setUp(self):
        self.p = dx.BTD6(dx.Ledger(None))

    def test_profile_picked_from_goal(self):
        self.assertEqual(dx.profile("", "Play Bloons TD 6 and win", dx.Ledger(None)).name, "btd6")
        self.assertEqual(dx.profile("", "book a flight", dx.Ledger(None)).name, "")

    def test_blocks_esc_and_upgrades_only_in_a_map(self):
        acts = [{"do": "key", "keys": "esc"}, {"do": "click", "x": 1770, "y": 46}, {"do": "click", "x": 900, "y": 500}]
        keep, why = self.p.filter(acts, {"screen": "in_map", "round": 5})
        self.assertEqual(keep, [acts[2]])
        self.assertEqual(len(why), 2)
        keep, why = self.p.filter(acts, {"screen": "menu"})
        self.assertEqual(keep, acts)

    def test_placement_check_and_bad_spot_memory(self):
        acts = [{"do": "click", "x": 1826, "y": 355}, {"do": "click", "x": 485, "y": 870}]
        st0 = {"screen": "in_map", "map": "Spa Pits", "difficulty": "easy", "round": 3, "cash": 650}
        self.p.after([], {}, st0)
        out = self.p.after(acts, st0, dict(st0, cash=660))
        self.assertTrue(any("PLACEMENT CHECK" in x and "485,870" in x for x in out))
        self.assertIn("485,870", self.p.ledger.get("Spa Pits / easy")["notes"])
        out = self.p.after(acts, st0, dict(st0, cash=450))
        self.assertFalse(any("PLACEMENT CHECK" in x for x in out))
        # a watch after the click: the round paid out meanwhile, so no verdict
        out = self.p.after(acts + [{"do": "watch", "seconds": 60}], st0, dict(st0, cash=900))
        self.assertFalse(any("PLACEMENT CHECK" in x for x in out))

    def test_spend_rule_after_two_rich_turns(self):
        st = {"screen": "in_map", "map": "Logs", "round": 20, "cash": "$1,500"}
        self.assertFalse(any("SPEND" in x for x in self.p.after([], st, st)))
        self.assertTrue(any("SPEND" in x for x in self.p.after([], st, st)))
        self.p.after([], st, dict(st, cash=200))
        self.assertEqual(self.p.rich_turns, 0)

    def test_saving_up_is_left_alone_until_affordable(self):
        st = {"screen": "in_map", "map": "Logs", "round": 20, "cash": 1500,
              "saving_for": "Juggernaut", "saving_cost": "$1,530"}
        for _ in range(3):
            self.assertFalse(any("SPEND" in x for x in self.p.after([], st, st)))
        rich = dict(st, cash=1600)
        self.p.after([], rich, rich)
        out = self.p.after([], rich, rich)
        self.assertTrue(any("afford Juggernaut" in x for x in out))

    def test_saving_without_a_price_is_not_nagged(self):
        st = {"screen": "in_map", "map": "Logs", "round": 20, "cash": 3000, "saving_for": "Super Monkey"}
        for _ in range(3):
            self.assertFalse(any("SPEND" in x for x in self.p.after([], st, st)))


if __name__ == "__main__":
    unittest.main()
