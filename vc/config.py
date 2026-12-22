"""Paths and settings for voice-control."""
import json
import os
import subprocess
import threading

HOME = os.path.expanduser("~")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _xdg(var, default):
    v = os.environ.get(var)
    return v if v and os.path.isabs(v) else os.path.join(HOME, default)


CONFIG_DIR = os.path.join(_xdg("XDG_CONFIG_HOME", ".config"), "voice-control")
STATE_DIR = os.path.join(_xdg("XDG_STATE_HOME", os.path.join(".local", "state")), "voice-control")
SHARE_DIR = os.path.join(_xdg("XDG_DATA_HOME", os.path.join(".local", "share")), "voice-control")
CACHE_DIR = os.path.join(_xdg("XDG_CACHE_HOME", ".cache"), "voice-control")
HOWTO_DIR = os.path.join(SHARE_DIR, "howto")              # short notes agents read and write (see README)
AGENT_RULES = os.path.join(CONFIG_DIR, "agent-rules.md")  # your own extra rules for every agent (optional)
RUN_DIR = os.path.join(os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}", "voice-control")
SOCKET = os.path.join(RUN_DIR, "daemon.sock")
SETTINGS = os.path.join(CONFIG_DIR, "settings.json")
COMMANDS = os.path.join(CONFIG_DIR, "commands.json")      # custom commands + learned phrasings
HISTORY = os.path.join(STATE_DIR, "history.jsonl")
LOG = os.path.join(STATE_DIR, "logs", "daemon.log")
REAL_YDOTOOL = "/usr/bin/ydotool"

DEFAULTS = {
    "wake_words": ["computer", "jarvis"],
    "hold_mode": "command",               # holding G4: "command" = talk to the assistant (tap, then hold = dictation)
                                          #             "dictate" = dictation (wake word or tap-then-hold = assistant)
    "double_press": True,                 # tap-then-hold does the other thing
    "brain": True,                        # a local model thinks about every request before anything runs
    "agent_screen": "allow",              # allow: agents may look/click when a job needs it; ask: only after asking
    # 12-21 (user asked: 5 agents ran out of 4 desks): how many agent desks may run at once, one per working agent.
    # Each is display :76+N. MAX_DESKS is the hard cap the scripts accept (:77-:88).
    "agent_desks": 8,
    "agent_updates": 3,                   # minutes between spoken progress updates from a working agent (0 = off)
    "context_minutes": 20,                # how far back a follow-up can refer
    "screen_model": "sonnet",             # the Claude model that looks at screenshots
    "voice_enabled": True,
    "voice": "kokoro:bm_fable",           # others: kokoro:bm_lewis, kokoro:bm_daniel, kokoro:bm_george, piper:alan
    "voice_speed": 1.0,
    # 12-19 (user asked): "auto" = Claude picks per job. Agents: haiku for tiny chores, sonnet for normal jobs, opus
    # for heavy coding/debugging/big server work. Questions: haiku only for plain standalone facts (tested 20 vs
    # sonnet: right on all of those, but it failed web lookups and context follow-ups), sonnet for the rest.
    # Fable is never picked by itself: only when he names it ("use Fable", "have Fable do it", "ask Fable").
    "agent_model": "auto",
    "hard_model": "opus",                 # what "use Opus" means
    "effort": "auto",                     # auto: medium, or high when the brain says the job needs it
    "ask_model": "auto",
    # 12-18: everything moved to Claude (the old qwen3.5:4b sent requests to the wrong places).
    # 12-19: a bigger local model is back ONLY for when Claude is out (usage limit / no internet): it plans with
    # thinking on and a schema of real tool names, answers general questions it is sure of, reads screens. Agent
    # jobs are never given to it: they are saved and start when Claude is back (vc-ollama.service on :11435).
    "local_model": "qwen3.5:9b",
    "local_fallback": True,
    "local_think": False,                 # thinking made it ~30 s a request; the plan's "think" field is enough
    "local_port": 11435,
    "unload_seconds": 30,                 # the local model leaves the GPU this long after its last request
    "quick_model": "sonnet",              # small jobs: picking music, naming agents, matching apps, progress lines
    "plan_model": "sonnet",               # the brain that decides what every request means
    # Where you live, for the weather tool (Open-Meteo, no key needed). Empty = the weather tool says it isn't set up.
    "weather": {"name": "", "lat": None, "lon": None},
    # Your monitors by KDE output name (see `kscreen-doctor -o`). "left" and "main" are the names the assistant
    # and agents use; "names" are the words you might say for each. Empty outputs are filled in at start from the
    # connected screens (the primary/biggest = main, the next = left).
    "monitors": {
        "left": {"output": "", "names": ["left", "side", "vertical", "portrait", "second"]},
        "main": {"output": "", "names": ["main", "big", "middle", "center", "primary", "gaming"]},
    },
    "touch_output": "",                   # a small touchscreen for the panel, if you have one (e.g. "DP-3")
    "never_touch_outputs": [],            # outputs whose brightness is never changed (the touch_output always is)
    # Read-only MCP tools a spoken question may use without asking, e.g. ["mcp__claude_ai_Status"] for a status
    # connector you added on claude.ai. Web search always works.
    "ask_mcp": [],
    # SSH host aliases agents may use, shown on the panel as where an agent works: {"alias": "Display name"}
    "ssh_hosts": {},
    "extra_blank_units": [],              # your own screen-blanker user units (see blank_units below)
    # The key you hold to talk (shown in help and agent rules). The key itself is bound in your hotkey tool.
    "talk_key": "G4",
    "steps": {"little": 10, "normal": 15, "lot": 30},
    "suggest_after": 3,                   # same loose request this many times -> offer to make a command
    "spotify_client_id": "",
}

MAX_DESKS = 12

_lock = threading.Lock()


def desk_limit(cfg=None):
    """How many agent desks may run at once (setting agent_desks, 1..MAX_DESKS)."""
    try:
        n = int((cfg or load()).get("agent_desks") or DEFAULTS["agent_desks"])
    except (TypeError, ValueError):
        n = DEFAULTS["agent_desks"]
    return max(1, min(MAX_DESKS, n))


BLANK_UNIT = "vc-blank-screen"       # the user unit "blank my screens" starts (bin/vc-blank inside systemd-inhibit)


def blank_units(cfg=None):
    """Units that mean "the screens are blanked": ours, plus any of your own blankers (setting extra_blank_units,
    e.g. a script on a hotkey that runs its own black window as a user unit)."""
    extra = (cfg or load()).get("extra_blank_units") or []
    return [BLANK_UNIT] + [str(u) for u in extra if u and u != BLANK_UNIT]


def blanked(cfg=None):
    """True while any blank unit is active."""
    try:
        return subprocess.run(["systemctl", "--user", "is-active", "--quiet", *blank_units(cfg)],
                              timeout=5).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def screen_names(cfg=None):
    """{KDE output name: our name} for the screens set up in settings (left, main, touch)."""
    cfg = cfg or load()
    out = {}
    for k, m in (cfg.get("monitors") or {}).items():
        if isinstance(m, dict) and m.get("output"):
            out[m["output"]] = k
    if cfg.get("touch_output"):
        out[cfg["touch_output"]] = "touch"
    return out


def touch_output(cfg=None):
    return (cfg or load()).get("touch_output") or ""


def ensure_dirs():
    for d in (CONFIG_DIR, STATE_DIR, SHARE_DIR, CACHE_DIR, RUN_DIR, os.path.dirname(LOG),
              os.path.join(STATE_DIR, "agents"), os.path.join(CACHE_DIR, "tts")):
        os.makedirs(d, mode=0o700, exist_ok=True)


def _read(path, default):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def _write(path, data):
    tmp = path + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(data, f, indent=2)
    os.replace(tmp, path)


_detected = None


def detect_outputs():
    """Connected screens from kscreen-doctor, biggest first, the touch output left out (cached per process)."""
    global _detected
    if _detected is None:
        _detected = []
        try:
            r = subprocess.run(["kscreen-doctor", "-j"], capture_output=True, text=True, timeout=8)
            outs = [o for o in json.loads(r.stdout).get("outputs", []) if o.get("enabled")]
            outs.sort(key=lambda o: (not o.get("primary"), -(o["size"]["width"] * o["size"]["height"])))
            _detected = [o["name"] for o in outs]
        except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
            pass
    return _detected


def load():
    """Settings with every default filled in."""
    cfg = json.loads(json.dumps(DEFAULTS))
    user = _read(SETTINGS, {})
    for k, v in user.items():
        if isinstance(v, dict) and isinstance(cfg.get(k), dict):
            cfg[k].update(v)
        else:
            cfg[k] = v
    mons = cfg.get("monitors") or {}
    if any(isinstance(m, dict) and not m.get("output") for m in mons.values()):
        taken = {m.get("output") for m in mons.values() if isinstance(m, dict)} | {cfg.get("touch_output")}
        free = [o for o in detect_outputs() if o not in taken]
        for key in ("main", "left"):
            m = mons.get(key)
            if isinstance(m, dict) and not m.get("output") and free:
                m["output"] = free.pop(0)
    nt = list(cfg.get("never_touch_outputs") or [])
    if cfg.get("touch_output") and cfg["touch_output"] not in nt:
        nt.append(cfg["touch_output"])
    cfg["never_touch_outputs"] = nt
    return cfg


def save(changes):
    with _lock:
        user = _read(SETTINGS, {})
        user.update(changes)
        _write(SETTINGS, user)
    return load()


def load_commands():
    d = _read(COMMANDS, {})
    d.setdefault("custom", [])        # {name, phrases:[...], steps:[{tool, args}], say}
    d.setdefault("learned", {})       # normalized phrase -> {tool, args}
    d.setdefault("declined", [])      # suggestion keys the user said no to
    d.setdefault("counts", {})        # suggestion key -> times asked
    return d


def save_commands(d):
    with _lock:
        _write(COMMANDS, d)


def read_json(path, default):
    return _read(path, default)


def write_json(path, data):
    with _lock:
        _write(path, data)
