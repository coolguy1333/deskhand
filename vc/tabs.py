"""What is open on THE USER'S screens, read without touching them (12-18): their windows (KWin) and their Firefox tabs (the
session file Firefox writes every few seconds). Used by `vc-desk bring`, so an agent can copy a page onto its own
desk and work there in parallel with them instead of taking their mouse and keyboard."""
import glob
import json
import os
import re

from . import borrow


# ------------------------------------------------------------------ Firefox session files (mozlz4)
def _lz4_block(src):
    dst = bytearray()
    i, n = 0, len(src)
    while i < n:
        tok = src[i]
        i += 1
        lit = tok >> 4
        if lit == 15:
            while True:
                b = src[i]
                i += 1
                lit += b
                if b != 255:
                    break
        dst += src[i:i + lit]
        i += lit
        if i >= n:
            break
        off = src[i] | (src[i + 1] << 8)
        i += 2
        ml = tok & 15
        if ml == 15:
            while True:
                b = src[i]
                i += 1
                ml += b
                if b != 255:
                    break
        ml += 4
        start = len(dst) - off
        if off >= ml:
            dst += dst[start:start + ml]
        else:
            for k in range(ml):
                dst.append(dst[start + k])
    return bytes(dst)


def read_session(path):
    with open(path, "rb") as f:
        raw = f.read()
    if raw[:8] != b"mozLz40\0":
        raise ValueError("not a Firefox session file")
    return json.loads(_lz4_block(raw[12:]))


def his_session_file():
    files = glob.glob(os.path.expanduser("~/.config/mozilla/firefox/*/sessionstore-backups/recovery.jsonlz4")) + \
        glob.glob(os.path.expanduser("~/.mozilla/firefox/*/sessionstore-backups/recovery.jsonlz4"))
    return max(files, key=os.path.getmtime) if files else None


def tabs(path=None):
    """-> [{"title", "url", "selected", "window"}] of every open tab in that session (their Firefox by default)."""
    path = path or his_session_file()
    if not path:
        return []
    try:
        s = read_session(path)
    except (OSError, ValueError):
        return []
    out = []
    for wi, w in enumerate(s.get("windows", [])):
        sel = w.get("selected", 1) - 1
        for ti, t in enumerate(w.get("tabs", [])):
            ents = t.get("entries") or []
            if not ents:
                continue
            e = ents[max(0, min(len(ents), t.get("index", len(ents))) - 1)]
            out.append({"title": e.get("title") or e.get("url", ""), "url": e.get("url", ""),
                        "selected": ti == sel, "window": wi})
    return out


# ------------------------------------------------------------------ the user's windows
def windows():
    """-> [{"id", "app", "pid", "title"}] of the user's normal windows (not the agents' desks, not the panel)."""
    rows = borrow.kwin("var l = workspace.windowList(); for (var i = 0; i < l.length; i++) { var w = l[i]; "
                       "if (w.normalWindow && !w.skipTaskbar) out(w.internalId + '\\t' + w.resourceClass + '\\t' + "
                       "w.pid + '\\t' + w.caption); }")
    out = []
    for r in rows:
        p = (r.split("\t", 3) + ["", "", "", ""])[:4]
        if p[3].startswith("Xwayland on :"):
            continue
        out.append({"id": p[0], "app": p[1], "pid": int(p[2]) if p[2].isdigit() else 0, "title": p[3]})
    return out


def words(s):
    return set(re.findall(r"[a-z0-9]+", s.lower()))


def best(items, query, key):
    """The item whose text matches the query best (all of its words, or most of them). -> item or None."""
    q = words(query)
    if not q:
        return None
    scored = []
    for it in items:
        text = key(it)
        if query.lower() in text.lower():
            scored.append((2.0, it))
            continue
        w = words(text)
        hit = len(q & w) / len(q)
        if hit >= 0.6:
            scored.append((hit, it))
    scored.sort(key=lambda x: -x[0])
    return scored[0][1] if scored else None


def firefox_title(caption):
    return re.sub(r"\s+[—-]\s+(Mozilla )?Firefox( Private Browsing)?$", "", caption)
