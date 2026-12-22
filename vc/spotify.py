"""Spotify through the Spotifast player: its command line plays things, its cache lists the playlists.

No Spotify developer app or login is needed.
"""
import collections
import glob
import html
import json
import os
import re
import time
import urllib.request

from . import config, llm
from .tools import _norm as tools_norm
from .tools import best, fail, now_playing, ok, run, tool

CACHE = os.path.expanduser("~/.cache/spotifast")
SUMMARIES = os.path.join(config.STATE_DIR, "playlist-summaries.json")


def _load(sub):
    files = glob.glob(os.path.join(CACHE, sub, "*.json"))
    if not files:
        return None
    try:
        return json.load(open(max(files, key=os.path.getmtime)))["data"]
    except (OSError, ValueError, KeyError):
        return None


def _clean(desc):
    return html.unescape(re.sub(r"<[^>]+>", "", desc or "")).strip()


def playlists():
    """Every playlist Spotifast knows: the library plus the made-for-you rows. -> list of dicts"""
    out, seen = [], set()
    home = _load("home") or {}
    for group, key in (("daily", "made_for_you"), ("mix", "top_mixes")):
        for p in home.get(key) or []:
            if p.get("uri") and p["uri"] not in seen and (p.get("name") or "").strip():
                seen.add(p["uri"])
                out.append({"name": p["name"].strip(), "uri": p["uri"], "id": p["id"],
                            "desc": _clean(p.get("description")), "group": group, "owner": "Spotify"})
    for p in _load("library") or []:
        if p.get("uri") and p["uri"] not in seen and ":playlist:" in p["uri"] and (p.get("name") or "").strip():
            seen.add(p["uri"])
            owner = (p.get("owner") or {})
            spot = owner.get("id") == "spotify"
            name = p["name"].strip()
            group = "daily" if re.match(r"daily mix|daylist|discover weekly|release radar|on repeat", name, re.I) \
                else "mix" if spot else "mine"
            out.append({"name": name, "uri": p["uri"], "id": p["id"], "desc": _clean(p.get("description")),
                        "group": group, "owner": owner.get("display_name") or owner.get("id") or ""})
    return out


def _cached_tracks(pl):
    rows = []
    for f in glob.glob(os.path.join(CACHE, "playlists", "*", pl["id"] + ".rows.*")):
        try:
            for r in json.load(open(f)):
                it = r.get("item") or {}
                if it.get("name"):
                    rows.append((it["name"], ", ".join(a["name"] for a in it.get("artists", []))))
        except (OSError, ValueError):
            pass
    return rows


def tracks_of(pl):
    """[(title, artists)] for a playlist: Spotifast's cache, else Spotify's public page, else (private
    playlists Spotifast hasn't opened yet) have Spotifast open it, which fills the cache."""
    rows = _cached_tracks(pl)
    if rows:
        return rows
    rows = _public_tracks(pl)
    if rows:
        return rows
    if run(["pgrep", "-x", "spotifast"]).returncode == 0:
        run(["spotifast", pl["uri"]], timeout=8)
        for _ in range(12):
            time.sleep(0.5)
            rows = _cached_tracks(pl)
            if rows:
                return rows
    return []


def _public_tracks(pl):
    try:
        req = urllib.request.Request(f"https://open.spotify.com/embed/playlist/{pl['id']}",
                                     headers={"User-Agent": "Mozilla/5.0"})
        page = urllib.request.urlopen(req, timeout=10).read().decode("utf-8", "replace")
        m = re.search(r'<script id="__NEXT_DATA__" type="application/json">(.*?)</script>', page, re.S)
        ent = json.loads(m.group(1))["props"]["pageProps"]["state"]["data"]["entity"]
        return [(t["title"], t["subtitle"]) for t in ent.get("trackList", [])]
    except Exception:  # noqa: BLE001  offline, private playlist, page changed
        return []


def find_playlist(name):
    pls = playlists()
    n = re.sub(r"\b(my|the|playlist|mix called)\b", " ", name.lower())
    n = " ".join(n.split())
    words = {"one": "1", "two": "2", "three": "3", "four": "4", "five": "5", "six": "6", "to": "2", "too": "2",
             "for": "4"}
    m = re.match(r"daily mix (\w+)$", n)
    if m:
        n = "daily mix " + words.get(m.group(1), m.group(1))
    names = [p["name"] for p in pls]
    hit = best(n, names, 0.55)
    return next((p for p in pls if p["name"] == hit), None), pls


def not_running():
    """-> (spoken, detail) for a music command when the Spotifast player can't take it."""
    import shutil
    if shutil.which("spotifast"):
        return "Spotifast isn't running", "Start the Spotifast player and ask again."
    return ("Music commands need the Spotifast player", "Searching, playlists, likes, shuffle and seeking go "
            "through Spotifast's command line (spotifast on the AUR / its releases). Play, pause and skip work "
            "with any player.")


def _spotifast(*args, timeout=20):
    if run(["pgrep", "-x", "spotifast"]).returncode:
        return None
    return run(["spotifast", *args], timeout=timeout)


@tool("spotify_play", "Search Spotify and play a song, artist or album.", query="what to play (title and artist)",
      kind="track | artist | album")
def spotify_play(app, query="", kind="track", own=True, **_):
    if not query:
        return fail("What should I play?")
    kind = kind if kind in ("track", "artist", "album", "playlist") else "track"
    if kind == "track" and own:              # one of the user's own playlists by that name comes first
        mine = playlists()
        hit = best(query, [p["name"] for p in mine], 0.84)
        if hit and len(query) > 3:
            pl = next(p for p in mine if p["name"] == hit)
            r = _spotifast("play-uri", pl["uri"])
            if r is not None and r.returncode == 0:
                return ok(f"Playing your playlist {pl['name']}", pl["desc"])
    before = now_playing()
    r = _spotifast("play-search", "--kind", kind, *query.split())
    if r is None:
        return fail(*not_running())
    if r.returncode:
        return fail(f"I couldn't find {query}", (r.stderr or r.stdout).strip()[-200:])
    np = None
    for _ in range(12):
        time.sleep(0.4)
        np = now_playing()
        if np and np["title"] and (not before or np["url"] != before["url"]):
            break
    if not np or not np["title"]:
        return ok(f"Playing {query}")
    artists = np["artist"].split(", ")
    who = ", ".join(artists[:2]) + (" and others" if len(artists) > 2 else "")
    title = re.sub(r"\s+[-(].{25,}$", "", np["title"])
    if kind == "album" and np["album"]:
        return ok(f"Playing the album {np['album']}", f"{np['title']} — {np['artist']} ({np['album']})")
    return ok(f"Playing {title} by {who}", f"{np['title']} — {np['artist']} ({np['album']})")


MUSIC_SYSTEM = """You decide what to play on Spotify from a spoken request. The speech-to-text may mishear words.
You get the listener's own playlists (numbered) and the request. Think about what they most likely mean, then reply
with JSON only:
{"why": "<8 words>", "action": "my_playlist" | "track" | "artist" | "album" | "find_playlist", "index": <playlist number, only for my_playlist>, "query": "<Spotify search words, for the other actions>"}

How to choose:
- If the request names, or nearly names, one of their playlists, use my_playlist. "some workout music" with a playlist "Workout" means that playlist.
- A genre, mood or activity ("some jazz", "something chill", "music for studying"): use my_playlist when one of theirs clearly fits by its name or description; otherwise find_playlist with the genre or mood as the query.
- "some <artist>", "songs by <artist>", or a band or musician's name alone: artist, with the artist's correct full name. Never answer an artist request with a playlist.
- A specific song (often "<title> by <artist>"): track, query "<title> <artist>".
- An album, soundtrack or cast recording: album.
- Pick a "Daily Mix" only when they ask for a daily mix, or name an artist listed in its description together with a genre.
- "Random music", "anything", "surprise me", "whatever": pick one of THEIR playlists yourself (a Daily Mix or one \
they made), a different one from any already tried.
- Fix obvious mishearings using what you know about music ("beetles" is The Beatles). Never invent a playlist number."""
LAST_MUSIC = {"request": "", "picked": []}


def _music_think(cfg, request, pls, avoid=(), with_lists=True):
    """Ask the local model what the request means. -> dict or None"""
    listing = "\n".join(f"{i}: {p['name']}" + (f" — {p['desc'][:50]}" if p["desc"] else "") +
                        (" [made by them]" if p["group"] == "mine" else "") for i, p in enumerate(pls[:160]))
    user = (f"Their playlists:\n{listing}\n\n" if with_lists else "Their playlists: (none fit; do not use my_playlist)\n\n")
    user += f'Request: "{request}"'
    if with_lists:
        want = _stems(request)
        near = sorted(((len(want & _stems(p["name"])), -i) for i, p in enumerate(pls[:160])), reverse=True)[:5]
        near = [f"{-i}: {pls[-i]['name']}" for n, i in near if n]
        if near:
            user += "\nTheir playlists whose NAME shares words with the request (strong candidates unless they " \
                    "clearly asked for one song, artist or album): " + "; ".join(near)
    if avoid:
        user += "\nThese were already tried and were WRONG, choose something else: " + "; ".join(avoid)
    try:
        out = llm.quick(cfg, user, system=MUSIC_SYSTEM, as_json=True, timeout=25)
        return out if isinstance(out, dict) else None
    except Exception:  # noqa: BLE001  model not running, GPU busy, bad JSON
        return None


def _stems(text):
    skip = {"play", "some", "music", "song", "songs", "playlist", "my", "the", "a", "put", "on", "something", "for",
            "that", "thing", "mix", "of", "and", "to", "from", "by", "me", "please", "little", "bit", "stuff"}
    return {w[:4] for w in re.sub(r"[^a-z0-9 ]+", " ", text.lower()).split() if w not in skip and len(w) > 2}


def _fits(request, pl):
    """Does the playlist's name or description share a word with the request? Stops a random pick."""
    return bool(_stems(request) & _stems(pl["name"] + " " + pl["desc"]))


@tool("music_play", "Play music from a request in the user's own words: a song, artist, album, genre, mood, or one "
      "of their playlists. Works out which is meant.", request="what they asked to hear, in their words")
def music_play(app, request="", again=0, **_):
    request = " ".join((request or "").split()).strip(" .!?")
    if again and LAST_MUSIC["request"]:      # "not that one": same request, but not what was already tried
        request = LAST_MUSIC["request"]
    elif not request:
        return fail("What should I play?")
    else:
        LAST_MUSIC.update(request=request, picked=[])
    pls = playlists()
    plain = re.sub(r"^(some|my|the|a|a bit of|a little)\s+|\s+(playlist|mix|music|songs|stuff)$", "", request.lower())
    plain = re.sub(r"^(some|my|the)\s+", "", plain).strip()
    explicit = re.search(r"\b(song|track|album|by)\b", request.lower())
    pick = None
    if not again and not explicit:           # says the name of one of their playlists: no thinking needed
        hit = best(plain, [p["name"] for p in pls], 0.9)
        if hit and tools_norm(hit) == tools_norm(plain):
            pick = {"action": "my_playlist", "pl": next(p for p in pls if p["name"] == hit), "why": "named it"}
    if not pick and re.search(r"\b(random|anything|surprise me|whatever|you (pick|choose)|dealer'?s choice)\b",
                              request.lower()) and len(request.split()) <= 7:
        import random                        # "anything": one of theirs, never the same twice running
        pool = [p for p in pls if p["group"] in ("daily", "mine") and p["name"] not in LAST_MUSIC["picked"]]
        np = now_playing()
        if pool:
            pick = {"action": "my_playlist", "pl": random.choice(pool), "why": "you said anything, so I picked one"}
    if not pick:
        out = _music_think(app.cfg, request, pls, LAST_MUSIC["picked"])
        if out and out.get("action") == "my_playlist":
            i = out.get("index")
            pl = pls[i] if isinstance(i, int) and 0 <= i < len(pls) else None
            anything = bool(re.search(r"\b(random|anything|surprise|whatever|you (pick|choose)|something good)\b",
                                      request.lower()))
            if pl and (anything or _fits(request, pl)) and pl["name"] not in LAST_MUSIC["picked"]:
                pick = {"action": "my_playlist", "pl": pl, "why": out.get("why", "")}
            else:                            # a pick with nothing in common with the request: think again without them
                out = _music_think(app.cfg, request, pls, LAST_MUSIC["picked"], with_lists=False)
        if not pick and out and out.get("action") in ("track", "artist", "album", "find_playlist") and out.get("query"):
            q = re.sub(r"\bby\s*(?=[A-Z])|\bby\b", " ", str(out["query"]))
            q = re.sub(r"^(some|a|the best)\s+", "", " ".join(q.split()), flags=re.I)
            pick = {"action": out["action"], "query": q, "why": out.get("why", "")}
            if f"{pick['action']} {q}" in LAST_MUSIC["picked"]:
                return fail("I'm out of other ideas for that. Tell me the exact song, artist or playlist.")
    if not pick:                             # no model: the old word rules
        low = request.lower()
        kind = ("artist" if re.search(r"^(some |songs by |music by |anything by )", low) else
                "album" if re.search(r"\b(album|soundtrack|ost|score|cast recording|ep)\b", low) else "track")
        q = re.sub(r"^(some |songs by |music by |anything by |the song |the album |the artist )", "", low)
        pick = {"action": kind, "query": re.sub(r"\b(the )?album\b", "", q).strip() or low, "why": "no model",
                "own": True}
    if pick["action"] == "my_playlist":
        pl = pick["pl"]
        LAST_MUSIC["picked"].append(pl["name"])
        r = _spotifast("play-uri", pl["uri"])
        if r is None:
            return fail(*not_running())
        if r.returncode:
            return fail(f"{pl['name']} wouldn't play", (r.stderr or r.stdout).strip()[-200:])
        mine = "your playlist " if pl["group"] == "mine" else ""
        return ok(f"Playing {mine}{pl['name']}", f"{pl['desc']}\nWhy: {pick['why']}".strip())
    LAST_MUSIC["picked"].append(f"{pick['action']} {pick['query']}")
    if pick["action"] == "find_playlist":
        r = _spotifast("play-search", "--kind", "playlist", *pick["query"].split())
        if r is None:
            return fail(*not_running())
        if r.returncode:
            return fail(f"I couldn't find a playlist for {pick['query']}", (r.stderr or r.stdout).strip()[-200:])
        return ok(f"Playing a {pick['query']} playlist from Spotify", f"Why: {pick['why']}")
    res = spotify_play(app, query=pick["query"], kind=pick["action"], own=pick.get("own", False))
    res["detail"] = (res.get("detail") or "") + f"\nUnderstood as {pick['action']}: {pick['query']} ({pick['why']})"
    return res


@tool("spotify_queue", "Add a song to the play queue.", query="song to queue")
def spotify_queue(app, query="", **_):
    return fail("I can't add to the queue yet. The Spotify player has no queue command, but I can play it now.",
                "Spotifast's command line has play, search and like, but nothing for the queue.")


@tool("spotify_like", "Save the song that is playing to Liked Songs (asking again removes it).")
def spotify_like(app, **_):
    r = _spotifast("like")
    if r is None:
        return fail(*not_running())
    if r.returncode:
        return fail("That didn't work", (r.stderr or r.stdout).strip()[-200:])
    np = now_playing()
    out = (r.stdout or "").strip()
    return ok("Removed from your liked songs" if re.search(r"remov|unsav|unlik", out, re.I) else "Saved to your liked songs",
              np["title"] if np else "", undo=lambda: _spotifast("like"))


@tool("spotify_mode", "Shuffle or repeat. what: shuffle | repeat. state: on | off (repeat also: track).",
      what="shuffle | repeat", state="on | off | track | toggle")
def spotify_mode(app, what="shuffle", state="toggle", **_):
    if what == "repeat":
        arg = {"on": ["context"], "off": ["off"], "track": ["track"], "song": ["track"]}.get(state, [])
    else:
        what, arg = "shuffle", ([state] if state in ("on", "off") else [])
    r = _spotifast(what, *arg)
    if r is None:
        return fail(*not_running())
    if r.returncode:
        return fail("That didn't work", (r.stderr or r.stdout).strip()[-200:])
    raw = _spotifast("now-playing", "--raw")
    now = ""
    if raw is not None and raw.returncode == 0:
        f = raw.stdout.strip().split("\t")
        if len(f) >= 9:
            now = f[7] if what == "shuffle" else {"context": "on", "track": "on for this song"}.get(f[8], f[8])
    return ok(f"{what.capitalize()} is {now}" if now else f"{what.capitalize()} changed")


@tool("spotify_seek", "Jump forward or back in the current song.", seconds="how many seconds (negative = back)")
def spotify_seek(app, seconds=30, **_):
    try:
        sec = int(float(seconds))
    except (TypeError, ValueError):
        return fail("How far should I skip?")
    r = _spotifast("seek", "--", str(sec)) if sec < 0 else _spotifast("seek", str(sec))
    if r is None:
        return fail(*not_running())
    return fail("That didn't work", (r.stderr or r.stdout).strip()[-200:]) if r.returncode else ok("")


@tool("playlist_list", "List the user's Spotify playlists (filter 'daily' for the daily / made-for-you mixes).",
      filter="daily | mine | all")
def playlist_list(app, filter="", **_):
    pls = playlists()
    if not pls:
        return fail("I couldn't read your playlists. Open Spotify once so it refreshes them.")
    daily = [p for p in pls if p["group"] == "daily"]
    mine = [p for p in pls if p["group"] == "mine"]
    mixes = [p for p in pls if p["group"] == "mix"]
    detail = "\n".join(f"{p['name']}" + (f" — {p['desc'][:70]}" if p["desc"] else "")
                       for p in (daily if filter == "daily" else daily + mine + mixes))
    app.emit({"event": "playlists"})
    if filter == "daily":
        if not daily:
            return fail("I don't see any daily mixes right now")
        names = [p["name"] for p in daily]
        nums = sorted(int(m.group(1)) for n in names if (m := re.match(r"daily mix (\d+)$", n, re.I)))
        others = [n for n in names if not re.match(r"daily mix \d+$", n, re.I)][:3]
        parts = ([f"Daily Mix {nums[0]} to {nums[-1]}"] if len(nums) > 1 else [f"Daily Mix {n}" for n in nums]) + others
        return ok("You have " + ", ".join(parts) + ". What's in each is in the panel.", detail)
    return ok(f"You have {len(mine)} playlists, {len(daily)} daily mixes and {len(mixes)} Spotify mixes. "
              "The list is in the panel.", detail)


def describe(cfg, pl):
    """One or two sentences on what a playlist is like. Cached."""
    cache = config.read_json(SUMMARIES, {})
    if pl["uri"] in cache and time.time() - cache[pl["uri"]]["at"] < (86400 if pl["group"] == "daily" else 30 * 86400):
        return cache[pl["uri"]]["text"]
    tr = tracks_of(pl)
    artists = collections.Counter(a.split(",")[0].strip() for _, a in tr if a)
    top = [a for a, _ in artists.most_common(5)]
    text = ""
    if tr:
        sample = "; ".join(f"{t} by {a}" for t, a in tr[:40])
        try:
            text = llm.quick(cfg, f"Playlist \"{pl['name']}\" ({pl['desc']}). Tracks: {sample}\n\nIn ONE plain sentence "
                             "of at most 16 words, say what kind of music this playlist is (genre, mood, era) and "
                             "name two or three of its main artists. No preamble.", timeout=30)
        except Exception:  # noqa: BLE001
            text = ""
    if not text:
        text = (pl["desc"] + ". " if pl["desc"] else "") + \
            (f"Mostly {', '.join(top[:3])}." if top else "I couldn't read its tracks.")
    if tr:                                   # never remember a failure
        cache[pl["uri"]] = {"text": text, "at": time.time(), "name": pl["name"]}
        config.write_json(SUMMARIES, cache)
    return text


@tool("playlist_describe", "Say what kind of playlist one of the user's playlists is.", name="playlist name")
def playlist_describe(app, name="", **_):
    pl, _ = find_playlist(name)
    if not pl:
        return fail(f"I couldn't find a playlist called {name}")
    text = describe(app.cfg, pl)
    return (fail if "couldn't read" in text else ok)(f"{pl['name']}: {text}")


@tool("playlist_play", "Play one of the user's playlists by name, or pick one by vibe (e.g. chill, upbeat).",
      name="playlist name", vibe="mood or style when no name was given")
def playlist_play(app, name="", vibe="", **_):
    pl, pls = find_playlist(name) if name else (None, playlists())
    if not pl and (vibe or name):
        want = vibe or name
        hit = [p for p in pls if re.search(rf"\b{re.escape(want.lower())}", (p["name"] + " " + p["desc"]).lower())]
        if hit:
            pl = hit[0]
        else:
            listing = "\n".join(f"{i}: {p['name']} — {p['desc'][:60]}" for i, p in enumerate(pls[:120]))
            try:
                pl = pls[int(llm.quick(app.cfg, f"Playlists:\n{listing}\n\nWhich one best fits \"{want}\"? "
                                       "Reply as JSON: {\"index\": <number>}", as_json=True, timeout=30)["index"])]
            except Exception:  # noqa: BLE001
                pl = None
    if not pl:                               # not one of theirs: search Spotify for a playlist
        want = name or vibe
        r = _spotifast("play-search", "--kind", "playlist", *want.split())
        if r is None:
            return fail(*not_running())
        if r.returncode:
            return fail(f"I couldn't find a playlist for {want}", (r.stderr or r.stdout).strip()[-200:])
        return ok(f"That's not one of yours, so I'm playing the top Spotify playlist for {want}")
    r = _spotifast("play-uri", pl["uri"])
    if r is None:
        return fail(*not_running())
    if r.returncode:
        return fail(f"{pl['name']} wouldn't play", (r.stderr or r.stdout).strip()[-200:])
    return ok(f"Playing {pl['name']}", pl["desc"])
