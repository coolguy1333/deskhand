"""Is a silent agent stuck?

Most silences of a few minutes are real work, but an agent can also sit in `sleep 240` waiting for a game that has crashed.
After SILENT seconds without a sign of life this looks at what the agent is doing, and only when something looks wrong is
there a sentence to say. Never a timed "still working"."""
import glob
import json
import os
import re
import time

from vc import llm

SILENT = 180          # s without anything new from the agent or its subagents
NO_ANSWER = 600       # s without anything while no tool runs: Claude itself does not answer (long thinking is less)
AGAIN = 300           # s before the same silence is looked at again after it looked fine
_TICK = os.sysconf("SC_CLK_TCK")
_WAITERS = re.compile(r"^(sleep|tail|inotifywait|bash|sh|zsh|dash|timeout|cat|grep)$")


def silent_for(a, now=None):
    """Seconds since the agent or one of its subagents wrote anything."""
    last = a.started
    files = [a.stream] if a.stream else []
    files += glob.glob(os.path.join(os.path.expanduser("~/.claude/projects"), "*", a.session, "subagents", "*.jsonl"))
    for p in files:
        try:
            last = max(last, os.path.getmtime(p))
        except OSError:
            pass
    return (now or time.time()) - last


def open_tools(stream):
    """The tool calls of the main agent that have no result yet: [{"name", "input"}]"""
    try:
        with open(stream, "rb") as f:
            f.seek(0, 2)
            f.seek(max(0, f.tell() - 2_000_000))
            lines = f.read().decode("utf-8", "replace").splitlines()
    except (OSError, TypeError):
        return []
    calls = {}
    for line in lines:
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        if not isinstance(ev, dict) or ev.get("parent_tool_use_id"):
            continue
        content = (ev.get("message") or {}).get("content") if isinstance(ev.get("message"), dict) else None
        for c in content if isinstance(content, list) else []:
            if c.get("type") == "tool_use":
                calls[c.get("id")] = {"name": c.get("name"), "input": c.get("input") or {}}
            elif c.get("type") == "tool_result":
                calls.pop(c.get("tool_use_id"), None)
    return list(calls.values())


def _procs():
    out = {}
    for d in os.listdir("/proc"):
        if not d.isdigit():
            continue
        try:
            with open(f"/proc/{d}/stat") as f:
                raw = f.read()
            name, rest = raw[raw.index("(") + 1:raw.rindex(")")], raw[raw.rindex(")") + 2:].split()
            out[int(d)] = {"name": name, "ppid": int(rest[1]), "cpu": int(rest[11]) + int(rest[12])}
        except (OSError, ValueError, IndexError):
            pass
    return out


def command_tree(pid, procs=None):
    """The processes of the shell command(s) an agent is running: {pid: {"name", "cpu"}} (not its always-on helpers)."""
    procs = procs or _procs()
    kids = {}
    for p, v in procs.items():
        kids.setdefault(v["ppid"], []).append(p)
    out = {}

    def add(p):
        out[p] = procs[p]
        for k in kids.get(p, []):
            add(k)
    for k in kids.get(pid, []):
        if procs[k]["name"] in ("bash", "sh", "zsh", "dash", "fish"):
            add(k)
    return out


def only_waiting(pid, look=2.0):
    """True: its command does nothing but wait (sleep, tail -f...). False: something in it works. None: no command."""
    one = command_tree(pid)
    if not one:
        return None
    if any(not _WAITERS.match(v["name"]) for v in one.values()):
        return False
    time.sleep(look)
    two = command_tree(pid)
    used = sum(v["cpu"] - one[p]["cpu"] for p, v in two.items() if p in one)
    return used / _TICK < 0.2 * look


def facts(command):
    """What the things named in a waiting command look like right now: processes it greps for, files it watches."""
    out = []
    for m in re.finditer(r"\bpgrep\s+(?:-\w+\s+)*(?:'([^']+)'|\"([^\"]+)\"|([^\s;|&)]+))", command):
        pat = next(x for x in m.groups() if x)
        try:
            rx = re.compile(pat, re.I)
        except re.error:
            continue
        hits = 0
        for d in os.listdir("/proc"):
            try:
                if d.isdigit():
                    with open(f"/proc/{d}/cmdline", "rb") as f:
                        text = f.read().replace(b"\0", b" ").decode("utf-8", "replace")
                    hits += bool(rx.search(text)) and "pgrep" not in text
            except OSError:
                pass
        out.append(f"processes matching {pat!r}: {hits}")
    for p in dict.fromkeys(re.findall(r"(?:~|/)[\w@%+.,:/~-]{4,}", command)):
        path = os.path.expanduser(p.rstrip(".,:"))
        if os.path.isdir(path) or path.startswith(("/usr/", "/bin/", "/dev/")):
            continue
        try:
            out.append(f"file {p}: last written {int(time.time() - os.path.getmtime(path))} s ago")
        except OSError:
            if "/" in p[1:]:
                out.append(f"file {p}: does not exist")
    return out[:12]


def games():
    """The Steam games that are running, as one line (an agent often waits for something in a game)."""
    found = set()
    for d in os.listdir("/proc"):
        try:
            if d.isdigit():
                with open(f"/proc/{d}/cmdline", "rb") as f:
                    text = f.read().replace(b"\0", b" ").decode("utf-8", "replace")
                if "SteamLaunch AppId=" in text:
                    found.add(text.split("/common/")[-1].split("/")[0].strip())
        except OSError:
            pass
    return "Steam games running now: " + (", ".join(sorted(found)) or "none")


def check(a, cfg, quick=None):
    """-> a sentence to say when this silent agent looks stuck, else "" (also when it simply works on)."""
    quiet = silent_for(a)
    if a.status != "running" or not a.pid or quiet < SILENT:
        return ""
    minutes = max(3, int(quiet // 60))
    tools = open_tools(a.stream)
    if not tools:
        return f"it has had no answer from Claude for {minutes} minutes." if quiet >= NO_ANSWER else ""
    bash = [t for t in tools if t["name"] == "Bash"]
    if not bash or only_waiting(a.pid) is not True:
        return ""                                  # a build, a test, a download, a web tool: real work
    command = str(bash[-1]["input"].get("command") or "")
    known = facts(command) + [games()]
    steps = "\n".join(str(x)[:200] for x in list(getattr(a, "log", []))[-6:])
    try:
        j = (quick or llm.quick)(
            cfg, f"An agent's job: {a.task[:600]}\nIt has been silent for {minutes} minutes. Its command, which only waits:\n"
                 f"{command[:1500]}\nWhat that is for: {str(bash[-1]['input'].get('description') or '?')[:200]}\n"
                 f"Its last steps:\n{steps}\nChecked just now:\n" + "\n".join(known),
            system="You decide whether an agent waits for something that can no longer happen: the program, game, upload or "
                   "build it waits for is gone, or the file it watches stopped changing long ago. Then it is stuck, even when "
                   "the command itself (a sleep) will end by itself: the waiting is pointless. Say stuck only when the checked "
                   "facts show it. The facts do not touch what it waits for, or in doubt: not stuck. "
                   'Shape: {"stuck": true|false, "what": "<under 15 plain words: what it waits for and what is wrong>"}',
            as_json=True, timeout=30)
    except Exception:  # noqa: BLE001  no verdict: say nothing
        return ""
    what = str(j.get("what") or "").strip().rstrip(".") if isinstance(j, dict) and j.get("stuck") is True else ""
    return f"it has been waiting for {minutes} minutes, and that looks stuck: {what}." if what else ""
