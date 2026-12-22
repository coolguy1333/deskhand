"""What the user has been doing in Claude: an index over the Claude Code transcripts on this PC.

Covers sessions from the terminal and from the Claude desktop app (both are saved under ~/.claude/projects).
"""
import glob
import json
import os
import re
import time

from . import config, llm

PROJECTS = os.path.expanduser("~/.claude/projects")
INDEX = os.path.join(config.STATE_DIR, "sessions-index.json")
OWN_DIRS = (os.path.join(config.STATE_DIR, "ask"),)


def _text(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return " ".join(b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text")
    return ""


def _scan(path):
    """Read one transcript -> index entry (None for empty or our own question sessions)."""
    title, cwd, first, last_ts, prompts, last_answer, entry = "", "", "", "", [], "", ""
    try:
        with open(path, errors="replace") as f:
            for line in f:
                if '"type":"ai-title"' in line or '"type":"user"' in line or '"type":"assistant"' in line \
                        or '"type":"custom-title"' in line:
                    try:
                        o = json.loads(line)
                    except ValueError:
                        continue
                    t = o.get("type")
                    if t in ("ai-title", "custom-title"):
                        title = o.get("aiTitle") or o.get("customTitle") or title
                    elif t == "user" and not o.get("isSidechain") and not o.get("isMeta"):
                        txt = _text(o.get("message", {}).get("content"))
                        txt = re.sub(r"<(system-reminder|pasted_content|command-[a-z-]+|local-command-[a-z-]+)[^>]*>.*?"
                                     r"</\1[^>]*>", " ", txt, flags=re.S)
                        txt = " ".join(txt.split())
                        if txt and not txt.startswith(("<", "[Request interrupted", "Caveat:")):
                            prompts.append(txt[:300])
                            first = first or txt[:200]
                        cwd = o.get("cwd") or cwd
                        entry = o.get("entrypoint") or entry
                        last_ts = o.get("timestamp") or last_ts
                    elif t == "assistant" and not o.get("isSidechain"):
                        txt = _text(o.get("message", {}).get("content")).strip()
                        if txt:
                            last_answer = txt[-600:]
                        last_ts = o.get("timestamp") or last_ts
    except OSError:
        return None
    if not prompts or cwd.startswith(OWN_DIRS):
        return None
    return {"id": os.path.basename(path)[:-6], "title": title or first[:60], "cwd": cwd, "first": first,
            "prompts": prompts[-12:], "n": len(prompts), "last_answer": last_answer, "entry": entry,
            "mtime": os.path.getmtime(path)}


def refresh():
    """Update the index for transcripts that changed. -> list of entries, newest first"""
    idx = config.read_json(INDEX, {})
    out = {}
    for path in glob.glob(os.path.join(PROJECTS, "*", "*.jsonl")):
        sid = os.path.basename(path)[:-6]
        try:
            mt = os.path.getmtime(path)
        except OSError:
            continue
        old = idx.get(sid)
        if old and abs(old.get("mtime", 0) - mt) < 1:
            out[sid] = old
            continue
        if time.time() - mt > 45 * 86400 and not old:
            continue
        e = _scan(path)
        if e:
            out[sid] = e
        else:
            out[sid] = {"id": sid, "mtime": mt, "skip": True}
    config.write_json(INDEX, out)
    return sorted((e for e in out.values() if not e.get("skip")), key=lambda e: -e["mtime"])


def window(when):
    now = time.time()
    lt = time.localtime(now)
    midnight = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, 0, 0, 0, 0, 0, -1))
    if when == "yesterday":
        return midnight - 86400, midnight
    if when == "week":
        return now - 7 * 86400, now
    return midnight, now


def recap(cfg, when="today"):
    """-> (spoken, detail, entries)"""
    lo, hi = window(when)
    es = [e for e in refresh() if lo <= e["mtime"] <= hi and not e["title"].startswith("Voice question")]
    label = {"today": "today", "yesterday": "yesterday", "week": "this week"}[when]
    if not es:
        return f"I don't see any Claude sessions from {label}.", "", []
    detail = "\n".join(f"{time.strftime('%a %-I:%M %p', time.localtime(e['mtime']))} — {e['title']} "
                       f"({e['n']} message{'s' * (e['n'] != 1)})" for e in es[:25])
    material = "\n\n".join(f"Session: {e['title']}\nYou asked: " + " | ".join(e["prompts"][-5:]) +
                           f"\nLast reply ended: {e['last_answer'][-300:]}" for e in es[:12])
    text, _, err = llm.claude(
        f"Here are the user's Claude sessions from {label}:\n\n{material}\n\nGive a spoken recap in at most three "
        "short plain sentences: each thing they worked on and where it was left. No filler. Speak to them as 'you'. "
        "No markdown, no lists.", model=llm.ask_model(cfg), tools="", timeout=90, name="Voice question")
    if err or not text:
        text = f"You had {len(es)} Claude sessions {label}: " + ", ".join(e["title"] for e in es[:4]) + "."
    return text.strip(), detail, es


def find(what):
    """Best session for a spoken description. -> entry or None"""
    es = refresh()[:150]
    q = set(re.findall(r"[a-z0-9]{3,}", what.lower())) - {"the", "thing", "from", "that", "session", "chat", "last",
                                                         "night", "yesterday", "earlier", "about", "with"}
    if not q:
        return es[0] if es else None
    scored = []
    for i, e in enumerate(es):
        hay = (e["title"] + " " + " ".join(e["prompts"])).lower()
        title = e["title"].lower()
        s = sum(3 if w in title else 1 for w in q if w in hay)
        if s:
            scored.append((s - i * 0.02, e))
    return max(scored, key=lambda x: x[0])[1] if scored else None
