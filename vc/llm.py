"""Language models: Claude through the claude CLI first (quick jobs, planning, questions, agents); when Claude is
out (usage limit hit, no internet) a local model (vc-ollama.service, :11435) takes over the jobs it can do well,
and agent jobs wait for Claude to come back."""
import datetime
import json
import os
import re
import subprocess
import threading
import time
import urllib.request

from . import config

ROUTER_SYSTEM = """You route voice commands for a desktop assistant. The text came from speech recognition, so \
words may be slightly wrong. Reply with ONE JSON object and nothing else: {{"tool": "<name>", "args": {{...}}}}

Tools:
{catalog}
- ask: answer a question or look something up (general knowledge, web search, how-to, the status of their servers, if any). \
Args: question (the full question)
- agent: do real work on the computer, their servers (if any), code or files that none of the tools above can do \
(update or fix something, install, configure, investigate, write code). Args: task (the full request, \
in the user's words), screen (true only if they said to look at the screen)
- clarify: only when you truly cannot tell what they want. Args: question (short question to ask them)

{extra}
Rules:
- Prefer a specific tool over ask/agent when one fits, even if the wording is odd.
- Only use argument values that the user implied. Leave optional args out.
- "a little/a bit" -> size "little"; "a lot/way" -> size "lot"; a number -> amount.
- Never invent tools."""


def clean_env():
    env = {k: v for k, v in os.environ.items() if not k.startswith(("CLAUDE", "ANTHROPIC_", "MCP_"))}
    env.setdefault("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
    return env


# ---------------------------------------------------------------- is Claude there?
CLOUD_FILE = os.path.join(config.STATE_DIR, "cloud.json")
_cloud = {"down_until": 0.0, "why": "", "at": 0.0}
_cloud.update({k: v for k, v in (config.read_json(CLOUD_FILE, {}) or {}).items() if k in _cloud})
_cloud_lock = threading.Lock()
LIMIT_RE = re.compile(r"hit your .{0,20}limit|usage limit|limit (reached|resets)|\bresets \w|out of (extra )?usage|"
                      r"credit balance is too low|rate.?limit", re.I)
LIMIT_ANSWER = re.compile(r"^\W*(you'?ve hit your|you have hit your|claude (ai )?usage limit|usage limit reached)", re.I)
OFFLINE_RE = re.compile(r"ENOTFOUND|ECONNREFUSED|ECONNRESET|EAI_AGAIN|getaddrinfo|could not resolve|network ?error|"
                        r"unable to connect|connection (error|refused)|fetch failed|overloaded", re.I)


def _reset_time(text):
    """'resets 12am (UTC)' / 'resets 3:40pm' / 'resets Dec 21, 9am' / older Claude Code's
    'Claude AI usage limit reached|1766210400' -> epoch seconds, or None."""
    e = re.search(r"limit reached\|(\d{10})\b", text or "", re.I)
    if e:
        return int(e.group(1)) + 30
    m = re.search(r"resets\s+(?:([A-Z][a-z]{2})\w*\s+(\d{1,2}),?\s+(?:at\s+)?)?(\d{1,2})(?::(\d{2}))?\s*([ap]m)",
                  text or "", re.I)
    if not m:
        return None
    mon, day, hh, mm, ap = m.groups()
    hh = int(hh) % 12 + (12 if ap.lower() == "pm" else 0)
    now = datetime.datetime.now()
    when = now.replace(hour=hh, minute=int(mm or 0), second=30, microsecond=0)
    if mon and day:
        try:
            mo = datetime.datetime.strptime(mon[:3].title(), "%b").month
            when = when.replace(month=mo, day=int(day))
            if when < now - datetime.timedelta(days=200):
                when = when.replace(year=when.year + 1)
        except ValueError:
            pass
    elif when <= now:
        if now - when < datetime.timedelta(hours=12):
            # A time-only reset is the 5-hour limit's, so it is never most of a day away. One that passed within
            # the last 12 h is an OLD message read late ("resets 10pm" read at 10:27 PM must not make Claude "out"
            # until 10 PM the next day). Return it as past: note_cloud then just looks again in 15 min.
            return when.timestamp()
        when += datetime.timedelta(days=1)
    return when.timestamp()


def note_cloud(text):
    """Look at a Claude error or reply. If it says the usage limit is hit or Claude can't be reached, mark Claude
    as out (until the reset time it gives, else for a few minutes) and return True."""
    text = str(text or "")
    if LIMIT_RE.search(text) and len(text) < 400:
        until = _reset_time(text) or 0
        if until <= time.time() + 60:       # no time given, or one already past: look again in 15 min (never a
            until = time.time() + 15 * 60   # resume / limit / resume loop every 20 s)
        why = "limit"
    elif OFFLINE_RE.search(text) and len(text) < 600:
        until, why = time.time() + 3 * 60, "offline"
    else:
        return False
    with _cloud_lock:
        first = _cloud["down_until"] < time.time()
        _cloud.update(down_until=until, why=why, at=time.time())
        try:
            config.write_json(CLOUD_FILE, _cloud)     # a restart keeps knowing Claude is out
        except OSError:
            pass
    if first:
        _log(f"Claude is out ({why}: {text[:120]!r}) until {time.strftime('%-I:%M %p', time.localtime(until))}: "
            "using the local model")
    return True


def _log(msg):
    try:
        with open(config.LOG, "a") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + msg + "\n")
    except OSError:
        pass


FORCE_LOCAL = os.path.join(config.STATE_DIR, "force-local")   # exists = act as if Claude is out (testing / by choice)


def cloud_ok():
    return time.time() >= _cloud["down_until"] and not os.path.exists(FORCE_LOCAL)


def cloud_back_at():
    """'12 AM' style time when Claude should be back, or '' when it is up."""
    if cloud_ok() or time.time() >= _cloud["down_until"]:
        return ""
    t = time.localtime(_cloud["down_until"])
    return time.strftime("%-I %p" if t.tm_min == 0 else "%-I:%M %p", t)


def cloud_why():
    """A short spoken reason Claude can't be used right now."""
    if cloud_ok():
        return ""
    if time.time() >= _cloud["down_until"]:
        return "I'm on the local model only right now"
    if _cloud["why"] == "offline":
        return "I can't reach Claude right now"
    back = cloud_back_at()
    return "Claude's usage limit is used up" + (f" until {'midnight' if back == '12 AM' else back}" if back else "")


# ---------------------------------------------------------------- the local model
def local_ready(cfg):
    return bool(cfg.get("local_model")) and cfg.get("local_fallback", True)


def local_chat(cfg, prompt, system="", as_json=False, schema=None, think=False, timeout=90, max_tokens=None,
               images=()):
    """One request to the local model (images = picture file paths). -> reply text (thinking removed). Raises on
    failure."""
    import base64
    user = {"role": "user", "content": prompt}
    if images:
        user["images"] = [base64.b64encode(open(p, "rb").read()).decode() for p in images]
    payload = {
        "model": cfg["local_model"], "stream": False, "think": bool(think),
        "keep_alive": f"{max(5, int(cfg.get('unload_seconds', 30)))}s",
        "messages": ([{"role": "system", "content": system}] if system else []) + [user],
        "options": {"temperature": 0.2 if not think else 0.6, "top_p": 0.9, "top_k": 20,
                    "num_ctx": int(cfg.get("local_ctx", 16384)), "num_predict": max_tokens or (3000 if think else 800)},
    }
    if schema:
        payload["format"] = schema
    elif as_json:
        payload["format"] = "json"
    req = urllib.request.Request(f"http://127.0.0.1:{cfg.get('local_port', 11435)}/api/chat",
                                 data=json.dumps(payload).encode(), headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        d = json.loads(r.read())
    text = (d.get("message") or {}).get("content") or ""
    return re.sub(r"<think>.*?</think>", "", text, flags=re.S).strip()


def local_warm(cfg):
    """Load the local model now (the user is talking and Claude is out), so the answer is not slowed by loading it."""
    if not local_ready(cfg):
        return
    def go():
        try:
            payload = {"model": cfg["local_model"], "keep_alive": f"{max(5, int(cfg.get('unload_seconds', 30)))}s"}
            req = urllib.request.Request(f"http://127.0.0.1:{cfg.get('local_port', 11435)}/api/generate",
                                         data=json.dumps(payload).encode(), headers={"Content-Type": "application/json"})
            urllib.request.urlopen(req, timeout=60).read()
        except Exception:  # noqa: BLE001
            pass
    threading.Thread(target=go, daemon=True).start()


def quick(cfg, prompt, system="", as_json=False, timeout=40):
    """A small Claude call (quick_model) for internal jobs: picking music, naming agents, matching apps, progress
    lines. -> the reply text, or the parsed object when as_json. Raises on failure."""
    system = (system + "\n\n" if system else "") + ("You are one internal step inside the user's voice assistant. "
              "Do exactly what is asked and reply with only the answer: no tools, no commentary.")
    if as_json:
        system += " Reply with ONE JSON object and nothing else."
    text, _sid, err = claude(prompt, model=cfg.get("quick_model", "sonnet"), system=system, tools="",
                             timeout=max(timeout, 45), persist=False)
    if err and local_ready(cfg):          # Claude is out or failed: the local model does these small jobs fine
        try:
            text, err = local_chat(cfg, prompt, system=system, as_json=as_json, timeout=max(timeout, 60)), None
        except Exception as e:  # noqa: BLE001
            err = f"{err}; local model: {e}"
    if err:
        raise RuntimeError(err)
    if not as_json:
        return " ".join((text or "").split())
    m = re.search(r"\{.*\}", text or "", re.S)
    if not m:
        raise ValueError(f"no JSON in: {(text or '')[:80]}")
    return json.loads(m.group())


# ---------------------------------------------------------------- which Claude does the work
MODELS = ("haiku", "sonnet", "opus", "fable")
AUTO_PICKS = ("haiku", "sonnet", "opus")         # Fable only when they name it

# Sonnet and Opus mean the NEWEST version. The installed Claude Code (2.1.353) maps its aliases
# to 5.5, so the real ids live here; llm.update_models() probes for newer ones daily and writes MODELS_FILE.
MODELS_FILE = os.path.join(config.CONFIG_DIR, "models.json")
MODEL_DEFAULTS = {"sonnet": "claude-sonnet-5-6", "opus": "claude-opus-5-6"}


def model_id(name):
    """sonnet/opus -> the newest known full id; anything else (haiku, fable, a full id) is passed through."""
    if name not in MODEL_DEFAULTS:
        return name
    try:
        with open(MODELS_FILE) as f:
            got = json.load(f).get(name)
        if isinstance(got, str) and got.startswith(f"claude-{name}-"):
            return got
    except (OSError, ValueError, AttributeError):
        pass
    return MODEL_DEFAULTS[name]


def _model_works(mid):
    """True when a one-word call to this exact model id really ran (an unknown id answers rc 0 with zero tokens)."""
    try:
        r = subprocess.run(["claude", "-p", "Reply OK", "--model", mid, "--tools", "", "--strict-mcp-config",
                            "--disable-slash-commands", "--no-session-persistence", "--output-format", "json",
                            "--effort", "low"], capture_output=True, text=True, timeout=90, env=clean_env(),
                           cwd=os.path.join(config.STATE_DIR, "ask"), stdin=subprocess.DEVNULL)
        out = r.stdout[r.stdout.index("{"):]
        usage = (json.loads(out).get("modelUsage") or {}).get(mid) or {}
        return bool(usage.get("outputTokens"))
    except (OSError, ValueError, subprocess.SubprocessError):
        return False


def update_models(force=False):
    """Once a day: for sonnet and opus, try the next minor / major version after the one in use; adopt it when it
    answers. -> {"sonnet": id, "opus": id}. Costs nothing when there is no newer model (unknown ids bill 0)."""
    try:
        with open(MODELS_FILE) as f:
            data = json.load(f)
    except (OSError, ValueError):
        data = {}
    if not force and time.time() - data.get("checked", 0) < 20 * 3600 or not cloud_ok():
        return {n: model_id(n) for n in MODEL_DEFAULTS}
_NAME = r"(fable|fabel|faible|opus|sonnet|sonnett|haiku|hiku)"
_ALIAS = {"fabel": "fable", "faible": "fable", "sonnett": "sonnet", "hiku": "haiku"}
_SPOKEN = re.compile(
    r"\b(?:use|using|with|on|via|ask|get|have|let|put|give (?:it|that|this) to|"
    r"switch (?:it |that |this |over )?to|change (?:it |that |this )?to|run (?:it |that |this )?(?:on|with))\s+"
    r"(?:claude\s+)?(?:the\s+)?" + _NAME + r"(?:\s+5(?:\.\d)?)?\b(?!\s+(?:voice|accent))"
    r"|^\W*(?:hey\s+|okay\s+|ok\s+)?" + _NAME + r"\b\W"         # "Fable, what's ..."
    r"|\b" + _NAME + r"\s+(?:should|can|could|will|to)\s+(?:do|handle|take|look|fix|answer|work)"
    r"|\b(?:can|could|would|will)\s+(?:claude\s+)?" + _NAME + r"\s+(?:do|handle|take|look|fix|answer|work|check)",
    re.I)


def spoken_model(text):
    """The Claude model the user named for this job ("use Fable", "have Opus do it", "ask Sonnet"), else ""."""
    m = _SPOKEN.search(text or "")
    if not m:
        return ""
    w = next(g for g in m.groups() if g).lower()
    return _ALIAS.get(w, w)


LEVELS = ("low", "medium", "high", "xhigh", "max")
_LVL = r"(low|medium|high|extra[ -]?high|x[ -]?high|max(?:imum)?)"
_EFFORT = re.compile(
    r"\b" + _NAME + r"(?:\s+5(?:\.\d)?)?\s+(?:on\s+|at\s+)?" + _LVL + r"\b(?!\s+(?:volume|brightness))"
    r"|\b" + _LVL + r"\s+(?:effort|thinking|reasoning)\b"
    r"|\b(?:effort|thinking|reasoning)\s+(?:on\s+|at\s+|to\s+|of\s+)?" + _LVL + r"\b", re.I)
_THINK_HARD = re.compile(r"\bthink (?:really |extra |super |very )?hard(?:er)?\b|\bthink (?:it through|a lot|deeply)\b",
                         re.I)


def spoken_effort(text):
    """How hard the user wants Claude to think ("Fable high", "medium effort", "think hard"), else ""."""
    m = _EFFORT.search(text or "")
    if m:
        for g in m.groups():
            w = re.sub(r"[ -]", "", (g or "").lower())
            w = {"extrahigh": "xhigh", "maximum": "max"}.get(w, w)
            if w in LEVELS:
                return w
    return "high" if _THINK_HARD.search(text or "") else ""


def effort_for(cfg, model, picked="", said=""):
    """-> --effort for a job: what they said > haiku always high (cheap) > Fable medium (never high
    unless they say so) > a fixed Settings choice > the brain's pick (medium or high) > medium."""
    if said in LEVELS:
        return said
    if model == "haiku":
        return "high"
    if model == "fable":
        return "medium"
    fixed = cfg.get("effort", "auto")
    if fixed in LEVELS:
        return fixed
    return picked if picked in ("medium", "high") else "medium"


def strip_model_words(text):
    """Their request without "use Fable" etc., so the agent does the job and not "use Fable"."""
    out = re.sub(r"\s*,?\s*\b(?:and\s+)?(?:use|using|with|via|on|run (?:it|that|this) (?:on|with))\s+(?:claude\s+)?"
                 r"(?:the\s+)?" + _NAME + r"(?:\s+5(?:\.\d)?)?\b(?!\s+(?:voice|accent))(?:\s+(?:on\s+|at\s+)?" + _LVL +
                 r"(?:\s+(?:effort|thinking))?\b)?(?:\s+for (?:it|this|that))?", "", text or "", flags=re.I)
    out = re.sub(r"\s*,?\s*\b(?:with\s+|on\s+|at\s+)?" + _LVL + r"\s+(?:effort|thinking|reasoning)\b", "", out,
                 flags=re.I)
    out = re.sub(r"^\W*(?:hey\s+|okay\s+|ok\s+)?" + _NAME + r"(?:\s+5(?:\.\d)?)?(?:\s+" + _LVL + r")?\s*[,:]?\s+", "",
                 out, flags=re.I)                                     # "Opus high, check the VMs"
    out = re.sub(r"^\s*to\s+", "", out.strip(" ,."), flags=re.I)
    return out or (text or "")


def agent_model(cfg, picked="", said=""):
    """-> the model for an agent job. Their named model > a fixed Settings choice > Claude's pick > sonnet."""
    if said in MODELS:
        return cfg.get("hard_model", "opus") if said == "opus" else said
    fixed = cfg.get("agent_model", "auto")
    if fixed in MODELS:
        return fixed
    return picked if picked in AUTO_PICKS else "sonnet"


def ask_model(cfg, level="", said="", followup=False):
    """-> the model for a question. Their named model > a fixed Settings choice > haiku for a plain standalone fact
    > sonnet (web, their servers, their PC, follow-ups, anything unsure)."""
    if said in MODELS:
        return said
    fixed = cfg.get("ask_model", "auto")
    if fixed in MODELS:
        return fixed
    return "haiku" if str(level).lower() == "simple" and not followup else "sonnet"


def claude(prompt, model="haiku", system="", tools="", allowed="", resume=None, session_id=None,
           timeout=180, cwd=None, name=None, persist=True, effort=None):
    """One non-interactive claude call. -> (text, session_id, error)"""
    if not cloud_ok():                    # known to be out: don't spend seconds finding out again
        return "", None, f"Claude unavailable ({cloud_why()})"
    cmd = ["claude", "-p", prompt, "--model", model_id(model), "--output-format", "json", "--permission-mode", "dontAsk",
           "--effort", effort or ("high" if model == "haiku" else "medium")]    # medium by default
    if system:
        cmd += ["--append-system-prompt", system]
    if tools is not None:
        cmd += ["--tools", tools]
    if tools == "":
        # No tools = no need for MCP servers or skills. Without this, `--tools ""` still sends every connector's
        # tool list (~160k tokens, ): a 1-token answer took ~3.7 s instead of ~1.1 s.
        cmd += ["--strict-mcp-config", "--disable-slash-commands"]
    if allowed:
        cmd += ["--allowedTools", allowed]
    if resume:
        cmd += ["--resume", resume]
    elif session_id:
        cmd += ["--session-id", session_id]
    if name:
        cmd += ["-n", name]
    if not persist:
        cmd += ["--no-session-persistence"]
    cwd = cwd or os.path.join(config.STATE_DIR, "ask")
    os.makedirs(cwd, exist_ok=True)
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, cwd=cwd, env=clean_env(),
                           stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        return "", None, "it took too long"
    except OSError as e:
        return "", None, str(e)
    try:
        d = json.loads(r.stdout)
        if isinstance(d, list):
            d = next(x for x in reversed(d) if x.get("type") == "result")
        if d.get("is_error"):
            err = str(d.get("result") or d.get("subtype") or "error")[:300]
            note_cloud(err)
            return "", d.get("session_id"), err
        out = (d.get("result") or "").strip()
        if LIMIT_ANSWER.match(out) and note_cloud(out):  # "You've hit your 5-hour limit · resets 12am" as the answer
            return "", d.get("session_id"), out
        return out, d.get("session_id"), None
    except (ValueError, StopIteration):
        err = (r.stderr or r.stdout).strip()[-300:] or "no answer"
        note_cloud(err)
        return "", None, err


def see(prompt, pictures, system, model="sonnet", timeout=60, effort="low"):
    """One fast Claude call that is SENT the pictures (no Read tool step, no MCP servers or skills: ~1-2 s).
    pictures = {name: png path}. -> (text, error)"""
    if not cloud_ok():
        return "", f"Claude unavailable ({cloud_why()})"
    import base64
    import io
    from PIL import Image
    content = []
    for name, path in pictures.items():
        try:
            im = Image.open(path).convert("RGB")
        except OSError as e:
            return "", f"picture {name}: {e}"
        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=85)
        content += [{"type": "text", "text": f"Picture of '{name}' ({im.width}x{im.height}):"},
                    {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                                 "data": base64.b64encode(buf.getvalue()).decode()}}]
    content.append({"type": "text", "text": prompt})
    cmd = ["claude", "-p", "--model", model_id(model), "--input-format", "stream-json", "--output-format", "stream-json",
           "--verbose", "--tools", "", "--strict-mcp-config", "--disable-slash-commands", "--no-session-persistence",
           "--effort", effort, "--system-prompt", system]
    msg = json.dumps({"type": "user", "message": {"role": "user", "content": content}}) + "\n"
    try:
        r = subprocess.run(cmd, input=msg, capture_output=True, text=True, timeout=timeout, env=clean_env(),
                           cwd=os.path.join(config.STATE_DIR, "ask"))
    except subprocess.TimeoutExpired:
        return "", "it took too long"
    except OSError as e:
        return "", str(e)
    for line in reversed(r.stdout.splitlines()):
        try:
            d = json.loads(line)
        except ValueError:
            continue
        if d.get("type") == "result":
            if d.get("is_error"):
                err = str(d.get("result") or d.get("subtype") or "error")[:300]
                note_cloud(err)
                return "", err
            return (d.get("result") or "").strip(), None
    err = (r.stderr or r.stdout).strip()[-300:] or "no answer"
    note_cloud(err)
    return "", err


def claude_route(cfg, text, catalog, extra="", context=""):
    """Fallback router when the local model can't run."""
    user = (f"Previous command: {context}\n" if context else "") + f"Voice command: {text}"
    out, _, err = claude(user, model=ask_model(cfg), system=ROUTER_SYSTEM.format(catalog=catalog, extra=extra),
                         tools="", timeout=60)
    m = re.search(r"\{.*\}", out or "", re.S)
    if err or not m:
        return None
    try:
        d = json.loads(m.group())
    except ValueError:
        return None
    if isinstance(d, dict) and isinstance(d.get("tool"), str):
        d["args"] = d.get("args") if isinstance(d.get("args"), dict) else {}
        return d
    return None


ASK_SYSTEM = """You are the voice assistant on the user's desktop PC. Your answer is read aloud by text-to-speech \
and also shown in a small panel. Format your reply EXACTLY as:

SPOKEN: <the complete answer in as few words as possible: one to three short plain sentences with the actual \
facts and numbers. No filler, no markdown, no URLs. If the answer is a long list, say the most important items \
and how many more there are.>
DETAIL: <the fuller answer for the panel: steps, numbers, and source links if you searched. Plain text, short lines.>

Use web search for anything recent or that you are not sure of. For questions about the user's servers or \
services, use a matching connector (MCP tools) if one is available: they load on demand, so first call ToolSearch \
to find it, then call the tool. Report problems first (failed backups, things down, pending updates), then what \
is fine. You cannot see or change anything on their PC from here. If answering properly \
needs that (their files, disk space, what is running or installed, a setting, a log, their screen), or the request \
is really a job to DO rather than a question, reply with exactly NEEDS_AGENT and nothing else: an agent that can \
work on the PC will take over. Never tell them to run a command themselves when an agent could just do it.{home} Be brief and direct; no pleasantries."""


def home_note(cfg):
    """' Home is <place> (US units).' from the weather setting, or ''."""
    w = (cfg or {}).get("weather") or {}
    if not w.get("name"):
        return ""
    return f" Home is {w['name']} ({'metric' if str(w.get('units', '')).lower() == 'metric' else 'US'} units)."


def split_spoken(text):
    """-> (spoken, detail)"""
    m = re.search(r"SPOKEN:\s*(.+?)(?:\n\s*DETAIL:\s*(.*))?$", text, re.S)
    if m:
        return m.group(1).strip(), (m.group(2) or "").strip()
    first = re.split(r"(?<=[.!?])\s+", text.strip(), maxsplit=2)
    return " ".join(first[:2]), text.strip()


_ask_session = {"id": None, "at": 0.0}


def ask(cfg, question, followup=False, background="", model=None, effort=None):
    """Answer a question with Claude (+web, +any status connectors). -> (spoken, detail, error)"""
    resume = _ask_session["id"] if followup and time.time() - _ask_session["at"] < 180 else None
    if background and not resume:            # a resumed session already has the conversation
        question = (background + "The above is background only: use it if their question refers to it, otherwise "
                    "ignore it.\n\nTheir question: " + question)
    model = model or ask_model(cfg, followup=bool(resume))
    text, sid, err = claude(question, model=model, effort=effort or effort_for(cfg, model), system=ASK_SYSTEM.replace("{home}", home_note(cfg)),
                            tools="WebSearch,WebFetch,ToolSearch",
                            allowed=" ".join(["WebSearch", "WebFetch", "ToolSearch"] + list(cfg.get("ask_mcp") or [])), resume=resume, timeout=150,
                            name="Voice question")
    if err and local_ready(cfg) and not cloud_ok():
        return ask_local(cfg, question, background)
    if err:
        return "", "", err
    _ask_session.update(id=sid, at=time.time())
    spoken, detail = split_spoken(text)
    return spoken, detail, None


LOCAL_ASK_SYSTEM = """You are the voice assistant on the user's desktop PC, standing in while Claude is unavailable. \
You have NO internet, NO web search, NO access to their servers, files or screen: only what you already know. \
Your answer is read aloud. Today is {today}.{home}

Answer ONLY when the answer is general, stable knowledge you are sure of (facts, definitions, explanations, maths, \
unit conversions, how-to steps for common things, advice). If answering needs anything current or specific \
(news, prices, scores, weather, opening hours, release dates after 2025, anything about their servers, \
backups, PC, files, accounts or agents; anything about what is on their screen or what you, the assistant or its \
agents did, opened or are doing: you cannot know that), or you are not sure of the facts, reply with exactly NEEDS_CLAUDE and \
nothing else. Never guess or make up facts, numbers or names: NEEDS_CLAUDE is always better than a wrong answer.

Format your reply EXACTLY as:
SPOKEN: <the complete answer in one to three short plain sentences. No filler, no markdown.>
DETAIL: <a fuller answer for the panel, plain text, short lines.>"""


def ask_local(cfg, question, background=""):
    """A question while Claude is out: the local model answers what it knows for sure. -> (spoken, detail, error)"""
    why = cloud_why()
    if background:
        question = background + "The above is background only.\n\nTheir question: " + question
    try:
        text = local_chat(cfg, question, system=LOCAL_ASK_SYSTEM.format(today=time.strftime("%A %-d %B %Y"),
                                                                                home=home_note(cfg)),
                          think=False, timeout=90)
    except Exception as e:  # noqa: BLE001
        return "", "", f"{why}, and the local model failed: {e}"
    if "NEEDS_CLAUDE" in text or not text.strip() or re.match(
            r"^\W*(SPOKEN:\s*)?I (cannot|can'?t|do not|don'?t|am unable to|have no)\b.{0,40}\b(tell|know|check|determine|"
            r"access|see|look)", text, re.I):
        return (f"{why}, and that needs Claude. Ask me again then.", f"{why}. The local model only answers "
                "general questions it is sure of; this one needs the web or their own systems.", None)
    spoken, detail = split_spoken(text)
    return spoken, (detail or spoken) + f"\n\n(Answered by the local model {cfg['local_model']}: {why}.)", None
