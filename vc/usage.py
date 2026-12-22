"""Claude usage on this PC, added up from Claude Code's own session files (no network, nothing leaves the PC)."""
import glob
import json
import os
import re
import time

from . import config

PROJECTS = os.path.join(config.HOME, ".claude", "projects")
_cache = {"at": 0.0, "data": None, "files": {}}
ZERO = {"messages": 0, "in": 0, "out": 0, "cache_write": 0, "cache_read": 0}


def _voice_sessions():
    try:
        with open(os.path.join(config.STATE_DIR, "logs", "agents.log")) as f:
            return set(re.findall(r"session=([0-9a-f-]{36})", f.read()))
    except OSError:
        return set()


def _scan(path):
    """-> list of (time, model, voice_cwd, session, in, out, cache_write, cache_read), one per reply"""
    rows, seen = [], set()
    sid = os.path.basename(path)[:-6]
    try:
        with open(path, errors="replace") as f:
            for line in f:
                if '"usage"' not in line or '"assistant"' not in line:
                    continue
                try:
                    d = json.loads(line)
                except ValueError:
                    continue
                m = d.get("message") or {}
                u = m.get("usage")
                if d.get("type") != "assistant" or not isinstance(u, dict) or m.get("id") in seen:
                    continue
                seen.add(m.get("id"))
                try:
                    t = time.mktime(time.strptime(d["timestamp"][:19], "%Y-%m-%dT%H:%M:%S")) - time.timezone
                except (KeyError, ValueError):
                    continue
                cwd = d.get("cwd") or ""
                voice = cwd.startswith((config.STATE_DIR, config.RUN_DIR))
                rows.append((t, str(m.get("model") or "?"), voice, sid, int(u.get("input_tokens") or 0),
                             int(u.get("output_tokens") or 0), int(u.get("cache_creation_input_tokens") or 0),
                             int(u.get("cache_read_input_tokens") or 0)))
    except OSError:
        pass
    return rows


def summary(max_age=120):
    """-> {"today": {...}, "week": {...}, "voice_today": {...}, "voice_week": {...}, "models": {name: out tokens},
           "sessions_today": n, "at": time}"""
    if _cache["data"] and time.time() - _cache["at"] < max_age:
        return _cache["data"]
    now = time.time()
    lt = time.localtime(now)
    midnight = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, 0, 0, 0, 0, 0, -1))
    week = now - 7 * 86400
    voice_ids = _voice_sessions()
    out = {k: dict(ZERO) for k in ("today", "week", "voice_today", "voice_week")}
    models, sess = {}, set()
    files = {}
    for path in glob.glob(os.path.join(PROJECTS, "*", "*.jsonl")) + glob.glob(os.path.join(PROJECTS, "*", "*", "*", "*.jsonl")):
        try:
            mt = os.path.getmtime(path)
        except OSError:
            continue
        if mt < week:
            continue
        old = _cache["files"].get(path)
        rows = old[1] if old and old[0] == mt else _scan(path)
        files[path] = (mt, rows)
        for t, model, voice, sid, i, o, cw, cr in rows:
            if t < week:
                continue
            voice = voice or sid in voice_ids
            for key in (["week"] + (["today"] if t >= midnight else []) + (["voice_week"] if voice else [])
                        + (["voice_today"] if voice and t >= midnight else [])):
                b = out[key]
                b["messages"] += 1
                b["in"] += i
                b["out"] += o
                b["cache_write"] += cw
                b["cache_read"] += cr
            if t >= midnight:
                sess.add(sid)
                name = re.sub(r"^claude-|-\d{8}$", "", model)
                if not name.startswith("<"):
                    models[name] = models.get(name, 0) + o
    out.update(models=dict(sorted(models.items(), key=lambda kv: -kv[1])), sessions_today=len(sess), at=now)
    out["limits"] = limits()
    _cache.update(at=now, data=out, files=files)
    return out


# ---------------------------------------------------------------- plan limits (12-19, user asked)
# Claude Code's own `/usage` (what the user sees typing /usage): the 5-hour session, the week, the Fable week, with reset
# times. No model call, ~2 s; cached so the panel's refreshes don't run it each time.
_limits = {"at": 0.0, "data": None}
_LIMIT_RE = re.compile(r"^(Current session|Current week \(([^)]+)\)):\s*(\d+)% used(.*)$", re.M)


def limits(max_age=90):
    """-> {"rows": [{"name", "used", "left", "resets"}], "warning": str, "at": t} or None when /usage did not answer."""
    import subprocess
    now = time.time()
    if _limits["data"] is not None and now - _limits["at"] < max_age:
        return _limits["data"]
    env = {k: v for k, v in os.environ.items() if not k.startswith(("CLAUDE", "ANTHROPIC_", "MCP_"))}
    try:
        r = subprocess.run(["claude", "-p", "/usage", "--no-session-persistence"], capture_output=True, text=True,
                           timeout=40, cwd=config.HOME, env=env, stdin=subprocess.DEVNULL)
        text = (r.stdout or "") + "\n" + (r.stderr or "")
    except (OSError, subprocess.TimeoutExpired):
        text = ""
    rows = []
    for m in _LIMIT_RE.finditer(text):
        which = (m.group(2) or "").strip()
        name = "5-hour session" if m.group(1) == "Current session" else \
            "This week" if which == "all models" else f"This week, {which}"
        used = int(m.group(3))
        rs = re.search(r"resets ([^(·]+)", m.group(4))
        rows.append({"name": name, "used": used, "left": max(0, 100 - used),
                     "resets": rs.group(1).strip() if rs else ""})
    warn = next((ln.strip() for ln in text.splitlines() if ln.startswith("Warning:") and "sign-in" in ln), "")
    data = {"rows": rows, "warning": warn, "at": now} if rows or warn else None
    _limits.update(at=now, data=data if data else _limits["data"])
    return _limits["data"]


def limits_line(lim):
    """One short sentence for speech."""
    if not lim or not lim["rows"]:
        return ""
    parts = [f"{r['name'].lower()} {r['used']} percent used, {r['left']} left" for r in lim["rows"][:2]]
    return "Plan limits: " + "; ".join(parts) + "."


def short(n):
    return f"{n / 1e6:.1f}M" if n >= 1e6 else f"{n / 1e3:.0f}k" if n >= 1000 else str(n)


def spoken(u):
    t, w, v = u["today"], u["week"], u["voice_today"]
    top = next(iter(u["models"]), "")
    say = (f"Today: {t['messages']} Claude replies across {u['sessions_today']} sessions, {short(t['out'])} tokens "
           f"written" + (f", mostly {top}" if top else "") + f". This assistant used {v['messages']} of those. "
           f"Last seven days: {w['messages']} replies, {short(w['out'])} tokens written.")
    lines = [f"Today      {t['messages']} replies · {short(t['out'])} out · {short(t['in'] + t['cache_write'])} new in · "
             f"{short(t['cache_read'])} cached in",
             f"7 days     {w['messages']} replies · {short(w['out'])} out · {short(w['in'] + w['cache_write'])} new in · "
             f"{short(w['cache_read'])} cached in",
             f"Assistant  {v['messages']} replies today · {u['voice_week']['messages']} in 7 days"]
    lines += [f"{name}: {short(o)} out today" for name, o in list(u["models"].items())[:4]]
    return say, "\n".join(lines)
