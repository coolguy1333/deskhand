"""Helpers for bin/vc-drive:

- watch():   wait for something WITHOUT a model call per look: cheap screenshots are compared in the driver,
             and the model is asked again only when the watched area changes (or stops changing), or time is up.
- Ledger:    a small file of items (levels, maps, files, ...) with wins/losses, kept by the driver, not the model:
             the model reports results, the driver counts and enforces "don't replay a won item" and
             "move on after N losses".
- profile(): optional per-game rules and checks (only Bloons TD 6 for now): blocked actions, placement check,
             spend rule, per-map opening notes.
"""
import json
import os
import re
import time


# ------------------------------------------------------------------ cheap watching

def _small(path, box=None):
    """-> a small grayscale numpy array of the picture (or of box = [x, y, w, h] in picture pixels)."""
    import numpy as np
    from PIL import Image
    im = Image.open(path).convert("L")
    if box:
        x, y, w, h = (int(v) for v in box)
        im = im.crop((max(x, 0), max(y, 0), min(x + w, im.width), min(y + h, im.height)))
    f = 8 if im.width * im.height > 200_000 else (4 if im.width * im.height > 20_000 else 1)
    if f > 1:
        im = im.resize((max(im.width // f, 1), max(im.height // f, 1)))
    return np.asarray(im, dtype=np.int16)


def diff(a, b):
    """Fraction of pixels (0..1) that differ clearly between two small arrays."""
    import numpy as np
    if a.shape != b.shape:
        return 1.0
    return float(np.mean(np.abs(a - b) > 24))


def watch(look, picture, seconds, box=None, until="change", threshold=None, every=0.8, stop=lambda: False):
    """Wait up to `seconds` with cheap looks only.
    look() takes a new picture; picture() -> its path.
    until="change": return as soon as the area differs from how it looked at the start by more than threshold
                    (default 3% of the box, 15% of the whole picture: bloons or a spinner moving is less than that).
    until="still":  return as soon as the area has stopped changing for about 2 s (a load or animation finished).
    -> (reason, seconds waited, looks)"""
    seconds = min(max(float(seconds), 1.0), 180.0)
    thr = threshold if threshold is not None else (0.03 if box else 0.15)
    t0 = time.time()
    try:
        base = _small(picture(), box)
    except (OSError, ValueError, TypeError):
        return "could not read the picture", 0.0, 0
    prev, quiet_since, looks = base, None, 0
    while time.time() - t0 < seconds:
        if stop():
            return "stopped", time.time() - t0, looks
        time.sleep(every)
        if not look():
            return "could not take a picture", time.time() - t0, looks
        looks += 1
        try:
            now = _small(picture(), box)
        except (OSError, ValueError, TypeError):
            continue
        if until == "still":
            if diff(now, prev) < 0.005:
                quiet_since = quiet_since or time.time()
                if time.time() - quiet_since >= 2.0:
                    return "it stopped changing", time.time() - t0, looks
            else:
                quiet_since = None
        elif diff(now, base) > thr:
            return "it changed", time.time() - t0, looks
        prev = now
    return "time was up (nothing you watched for happened)", time.time() - t0, looks


# ------------------------------------------------------------------ the ledger

def _key(item):
    return " ".join(str(item).lower().replace("’", "'").split())


class Ledger:
    """{key: {"name", "won", "wins", "losses", "notes": [...]}} in a JSON file (or in memory when path is None)."""

    def __init__(self, path=None, max_tries=3):
        self.path, self.max_tries, self.items = path, max_tries, {}
        if path and os.path.exists(path):
            try:
                with open(path) as f:
                    self.items = json.load(f)
            except (OSError, ValueError):
                self.items = {}

    def save(self):
        if not self.path:
            return
        tmp = self.path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(self.items, f, indent=1)
        os.replace(tmp, self.path)

    def get(self, item):
        k = _key(item)
        return self.items.setdefault(k, {"name": str(item).strip(), "won": False, "wins": 0, "losses": 0,
                                         "notes": []})

    def record(self, item, result):
        """result: won | lost | skipped. -> a line for the hands (and the log)."""
        if not str(item).strip():
            return ""
        e, r = self.get(item), str(result).lower()
        if r.startswith("won") or r == "win":
            e["won"], e["wins"] = True, e["wins"] + 1
            line = f"LEDGER: {e['name']} won (wins {e['wins']}, losses {e['losses']})."
        elif r.startswith("lost") or r == "loss":
            e["losses"] += 1
            line = f"LEDGER: {e['name']} lost ({e['losses']} loss{'es' if e['losses'] != 1 else ''})."
            if not e["won"] and e["losses"] >= self.max_tries and e["losses"] % self.max_tries == 0:
                line += (f" RULE: that is {e['losses']} losses: MOVE ON to the next item now; come back to it only "
                         "after every other item is done.")
        else:
            e.setdefault("skipped", 0)
            e["skipped"] = e.get("skipped", 0) + 1
            line = f"LEDGER: {e['name']} skipped."
        self.save()
        return line

    def note(self, item, text, cap=12):
        e = self.get(item)
        if text not in e["notes"]:
            e["notes"] = (e["notes"] + [text])[-cap:]
            self.save()

    def check_start(self, item):
        """The hands are starting/playing `item`: -> a warning line if they should not, else ''."""
        k = _key(item)
        e = self.items.get(k)
        if not e:
            return ""
        if e["won"]:
            return (f"LEDGER: {e['name']} is ALREADY WON. Do not replay it: go back and pick an item that is not won "
                    "(if you are in the middle of it and the goal needs it again, say why in see).")
        if e["losses"] >= self.max_tries and self._others_left(k):
            return (f"LEDGER: {e['name']} has lost {e['losses']} times. Leave it for now and do the other items first.")
        return ""

    def _others_left(self, k):
        return any(not v["won"] and v["losses"] < self.max_tries for kk, v in self.items.items() if kk != k)

    def summary(self, limit=60):
        if not self.items:
            return "LEDGER: nothing recorded yet."
        won = [v["name"] for v in self.items.values() if v["won"]]
        tried = [f"{v['name']} ({v['losses']} lost)" for v in self.items.values() if not v["won"] and v["losses"]]
        out = [f"LEDGER (kept by the driver; trust it over your memory): WON {len(won)}: " +
               (", ".join(won[-limit:]) or "none")]
        if tried:
            out.append("NOT WON YET, with losses: " + ", ".join(tried) +
                       f" (after {self.max_tries} losses: move on, come back at the end)")
        return "\n".join(out)


# ------------------------------------------------------------------ game profiles

def _num(v):
    if v is None:
        return None
    m = re.search(r"-?\d[\d,]*", str(v))
    return int(m.group(0).replace(",", "")) if m else None


class Profile:
    """No game: nothing extra."""
    name = ""
    rules = ""

    def __init__(self, ledger):
        self.ledger = ledger

    def item(self, state):
        return ""

    def filter(self, acts, state):
        return acts, []

    def after(self, acts, before, after):
        return []


class BTD6(Profile):
    """Bloons TD 6 at 1920x1080 (what a long test run learned; optional map notes in
    ~/.claude/skills/btd6-player/maps.md)."""
    name = "btd6"
    UPGRADES = (1768, 44)          # top-right: a monkey's permanent upgrade tree (XP / Monkey Money)
    CANCEL = (1598, 118)           # the red X of a held shop card
    SPEND_AT = 1000
    rules = """
BLOONS TD 6 RULES (the driver checks these):
- Every turn, fill "state": {"screen":"menu|map_select|difficulty|in_map|victory|defeat|other",
  "map":"<exact map name as the game writes it>", "difficulty":"easy|medium|hard", "round":<n>, "cash":<n>,
  "lives":<n>, "saving_for":"<the tower/upgrade you are saving up for, if any>", "saving_cost":<its price>}.
  Leave out what you cannot read. Read the map name from the game's own text, not from memory.
- When a map ends, also send "record": {"item":"<map> / <difficulty>", "result":"won"|"lost"}: on the Victory
  screen "won", on the Defeat screen "lost". Only once per ending.
- Which maps are won: trust the LEDGER the driver shows you. For a map not in it, open it: the difficulty picker
  shows a medal on each difficulty already won (the map-list thumbnails are easy to misread).
- Never press Esc during a map (it opens the pause menu); to drop a held monkey card click its red X near
  (1598,118) or empty ground. Never click the top-right UPGRADES button (1768,44) during a map.
- Cash piling up loses games: once you can afford the next tower or upgrade, buy it. Saving up for something
  big is fine: say so in saving_for / saving_cost, and buy it as soon as cash reaches the price."""

    def __init__(self, ledger):
        super().__init__(ledger)
        self.rich_turns = 0
        self.shown_map = None
        self.maps_md = self._load_maps()

    @staticmethod
    def _load_maps():
        p = os.path.expanduser("~/.claude/skills/btd6-player/maps.md")
        try:
            with open(p) as f:
                text = f.read()
        except OSError:
            return {}
        out = {}
        for part in re.split(r"\n(?=### )", text):
            m = re.match(r"### ([^(\n*]+)", part)
            if m:
                out[_key(m.group(1))] = part.strip()[:1500]
        return out

    def item(self, state):
        m = str(state.get("map") or "").strip()
        if not m:
            return ""
        diff_ = str(state.get("difficulty") or "easy").strip().lower()
        return f"{m} / {diff_}"

    @staticmethod
    def _in_map(state):
        return str(state.get("screen", "")).lower() == "in_map" or state.get("round") is not None

    def filter(self, acts, state):
        if not self._in_map(state):
            return acts, []
        keep, why = [], []
        for a in acts:
            d = str(a.get("do", "")).lower()
            if d == "key" and "esc" in str(a.get("keys") or a.get("key") or "").lower():
                why.append("Esc was NOT pressed (it opens the pause menu in a map): use the card's red X near "
                           "(1598,118) or empty ground")
                continue
            if d == "click" and abs(float(a.get("x", 0)) - self.UPGRADES[0]) < 60 and \
                    abs(float(a.get("y", 0)) - self.UPGRADES[1]) < 40:
                why.append("the click on the top-right UPGRADES button was NOT done (not during a map)")
                continue
            keep.append(a)
        return keep, why

    @staticmethod
    def placement(acts):
        """-> (x, y) of the ground click when the actions pick a shop card and then click the map, else None."""
        card = False
        for a in acts:
            if str(a.get("do", "")).lower() != "click":
                continue
            x, y = float(a.get("x", 0)), float(a.get("y", 0))
            if x >= 1690 and 150 <= y <= 1000:
                card = True
            elif card and x < 1650:
                return int(x), int(y)
        return None

    def after(self, acts, before, after):
        """before = state the hands saw when they chose acts; after = state they report from the next picture."""
        out = []
        it = self.item(after)
        if it and self._in_map(after) and _key(it) != self.shown_map:
            self.shown_map = _key(it)
            notes = self.maps_md.get(_key(after.get("map", "")))
            if notes:
                out.append("NOTES FROM EARLIER RUNS ON THIS MAP (spots that worked, what lost):\n" + notes)
            bad = self.ledger.get(it)["notes"] if it else []
            if bad:
                out.append("Spots that did NOT take a monkey here before: " + "; ".join(bad))
        spot = self.placement(acts)
        c0, c1 = _num(before.get("cash")), _num(after.get("cash"))
        # only a fair test right after the click: a watch or a long wait lets the round pay out meanwhile
        #
        waited = sum(float(a.get("seconds", 1) or 0) for a in acts if str(a.get("do", "")).lower() == "wait")
        if any(str(a.get("do", "")).lower() == "watch" for a in acts) or waited > 2:
            spot = None
        if spot and c0 is not None and c1 is not None and c1 >= c0:
            out.append(f"PLACEMENT CHECK: cash did not drop (${c0} -> ${c1}), so the monkey at {spot[0]},{spot[1]} "
                       "probably did NOT get placed (bad spot). If a card is still held, click its red X near "
                       "(1598,118), then choose clearly open ground somewhere else.")
            if it:
                self.ledger.note(it, f"{spot[0]},{spot[1]}")
        goal_for = str(after.get("saving_for") or "").strip()
        cost = _num(after.get("saving_cost")) if goal_for else None
        # saving up for something named: only nudge once cash covers its price; no plan: nudge from SPEND_AT
        limit = cost if cost else (None if goal_for else self.SPEND_AT)
        if self._in_map(after) and c1 is not None and limit is not None and c1 >= limit:
            self.rich_turns += 1
            if self.rich_turns >= 2:
                out.append(f"SPEND RULE: you can afford {goal_for} (${cost}) now, with ${c1}: buy it next."
                           if cost else
                           f"SPEND RULE: ${c1} has sat unspent for {self.rich_turns} turns with no saving plan. "
                           "Buy something next (an upgrade on your best tower or a new tower that covers the "
                           "track), or say what you are saving for in saving_for / saving_cost.")
        else:
            self.rich_turns = 0
        return out


def profile(name, goal, ledger):
    n = (name or "").lower()
    if n in ("btd6", "bloons") or (not n and re.search(r"\bbloons\b|\bbtd ?6\b", goal, re.I)):
        return BTD6(ledger)
    return Profile(ledger)
