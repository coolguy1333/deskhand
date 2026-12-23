"""Who is on which agent desk: agents (agents.json) and fast screen tasks (vc-drive, $RUN/drive/<pid>).
One place, so a screen task never lands on an agent's desk and an agent never gets a desk a screen task is using."""
import json
import os

from . import config

DRIVES = os.path.join(config.RUN_DIR, "drive")
AGENTS_SAVED = os.path.join(config.STATE_DIR, "agents.json")


def _alive(pid):
    try:
        os.kill(int(pid), 0)
        return True
    except (OSError, ValueError, TypeError):
        return False


def drives():
    """-> [{pid, where, desk, goal, ...}] for screen tasks that are still running (stale files are removed)."""
    out = []
    for name in os.listdir(DRIVES) if os.path.isdir(DRIVES) else []:
        path = os.path.join(DRIVES, name)
        try:
            d = json.load(open(path))
        except (OSError, ValueError):
            continue
        if _alive(d.get("pid")):
            out.append(d)
        else:
            try:
                os.unlink(path)
            except OSError:
                pass
    return out


def drive_desks():
    return {int(d["desk"]) for d in drives() if d.get("where") == "desk" and d.get("desk")}


def agent_desks():
    """Desks of agents that are starting, running or waiting (from the daemon's saved list)."""
    try:
        saved = json.load(open(AGENTS_SAVED))
    except (OSError, ValueError):
        return set()
    return {int(a.get("desk") or 1) for a in saved if a.get("status") in ("starting", "running", "waiting")}


def free_desk(exclude=()):
    """-> a desk number nobody is using, or None. Takes the highest free one: agents take the lowest, so the two
    rarely even meet."""
    busy = in_use() | agent_desks() | set(exclude)
    for n in range(config.desk_limit(), 0, -1):
        if n not in busy:
            return n
    return None


def game_desks():
    """Desks with one of their Steam games on them (bin/vc-game-wrap writes $RUN/desk-game-<n>: pid appid)."""
    out = set()
    for n in range(1, config.MAX_DESKS + 1):
        path = os.path.join(config.RUN_DIR, f"desk-game-{n}")
        try:
            pid = open(path).read().split()[0]
        except (OSError, IndexError):
            continue
        if _alive(pid):
            out.add(n)
        else:
            try:
                os.unlink(path)
            except OSError:
                pass
    return out


def in_use():
    """Desks something is on right now besides agents: screen tasks and games."""
    return drive_desks() | game_desks()
