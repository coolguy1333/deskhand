"""Sleep when an upload is done (12-20, the user asked: "I usually upload stuff and go to bed, then I want my computer to
go to sleep").

"Put the PC to sleep when my upload is done" = tool `sleep_after` -> one timer of kind "sleepwatch" (timers.json, so
it survives a daemon restart). Their request IS the go-ahead for the suspend: nothing asks again in the night.

How it knows the upload is done:
- The network: every 30 s the bytes sent + received on the default-route interface(s) are sampled. While the upload runs the
  rate is high; "idle" = the last 4 minutes averaged under max(64 KB/s, 10 % of the typical busy rate).
- A short read-only check agent (title "Check-in: upload sleep", so it gets no desk/panel card and is never "the
  agent they mean") LOOKS at their screens: once at the start (finds the upload, says how far along it is), then when
  the network goes idle, and once an hour as a safety net. It answers SLEEPWATCH: DONE / RUNNING / FAILED /
  NOT_FOUND / CANT_SEE.
- DONE -> one minute's warning (spoken if they are not away, plus a notification) -> `systemctl suspend`.
  FAILED -> no sleep, they are told. CANT_SEE / NOT_FOUND later on -> sleeps only after 15 min of idle network.
  Claude sessions still actively working (voice agents, their Claude Code tabs; not ones hung or waiting on a
  question) -> waits for them, up to 4 h. Gives up after 24 h.
- "...and blank my screens" = blank=True: the screens go black now (the vc-blank-screen unit); at the end they come
  back, the session is locked and the PC sleeps. Plain "blank my screens" said separately
  works too: whatever blank is up is ended (its inhibitor would block the suspend), then lock + suspend.
- While it watches, `kde-inhibit --power` (unit vc-sleepwatch-inhibit) stops KDE's own idle sleep from cutting the
  upload off. Screen lock / blanking are left alone (blanked screens are taken out of the agents' pictures by
  vc-screen, so the check still sees the upload under the black).
"""
import json
import os
import re
import statistics
import subprocess
import threading
import time

from . import config, llm

KIND = "sleepwatch"
TITLE = "Check-in: upload sleep"
TICK = 30
IDLE_WINDOW = 240            # seconds of low traffic that count as "the upload stopped"
IDLE_FLOOR = 64 * 1024       # bytes/s
BUSY_MIN = 256 * 1024        # a minute above this = the upload is running (used to learn its typical rate)
CHECK_GAP = 600              # at least this long between screen checks while the network says idle
SAFETY_CHECK = 3600          # a look at least this often anyway
UNSEEN_IDLE = 900            # can't see the screen: sleep after this long of idle network
WARN = 60                    # warning before the suspend
WAIT_BUSY = 4 * 3600         # Claude sessions still working: wait at most this long for them
TOOL_QUIET = 1800            # a session running a command but silent this long counts as hung, not working
TURN_QUIET = 180             # a session mid-turn whose transcript is untouched this long is waiting/hung
GIVE_UP = 24 * 3600
INHIBIT_UNIT = "vc-sleepwatch-inhibit"
VERDICT = re.compile(r"SLEEPWATCH:\s*\**\s*(DONE|RUNNING|FAILED|NOT_FOUND|CANT_SEE)", re.I)


def log(msg):
    # (not daemon.log: the daemon runs as __main__, importing vc.daemon here would load a second copy)
    try:
        with open(config.LOG, "a") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + "sleep watch: " + msg + "\n")
    except OSError:
        pass


# ---------------------------------------------------------------- network
def _ifaces():
    try:
        out = subprocess.run(["ip", "-j", "route", "show", "default"], capture_output=True, text=True,
                             timeout=5).stdout
        devs = {r.get("dev") for r in json.loads(out or "[]") if r.get("dev")}
    except (OSError, ValueError, subprocess.SubprocessError):
        devs = set()
    return devs


def read_tx():
    """Bytes sent + received so far on the interfaces that reach the internet (tunnels like tailscale0 ride on
    them). Both directions, so "when the Steam download is done" works as well as uploads."""
    devs = _ifaces()
    total, seen = 0, False
    try:
        with open("/proc/net/dev") as f:
            for line in f.readlines()[2:]:
                name, data = line.split(":", 1)
                name = name.strip()
                if devs and name not in devs:
                    continue
                if not devs and (name == "lo" or name.startswith(("tailscale", "docker", "veth", "virbr", "br-", "tun"))):
                    continue
                f_ = data.split()
                total += int(f_[0]) + int(f_[8])
                seen = True
    except (OSError, ValueError, IndexError):
        return None
    return total if seen else None


def rate(samples, window, now=None):
    """Average bytes/s over the last `window` seconds, or None when there is not enough history yet."""
    if len(samples) < 2:
        return None
    now = now or samples[-1][0]
    old = [s for s in samples if s[0] >= now - window]
    first = old[0] if old else samples[-2]
    if first is samples[-1]:
        first = samples[-2]
    span = samples[-1][0] - first[0]
    if span < window * 0.8:
        return None
    return max(0.0, (samples[-1][1] - first[1]) / span)


def threshold(t):
    busy = t.get("busy") or []
    return max(IDLE_FLOOR, 0.1 * statistics.median(busy)) if busy else IDLE_FLOOR


def mbps(x):
    return "unknown" if x is None else f"{x / 1e6:.2f} MB/s"


# ---------------------------------------------------------------- keep KDE from sleeping the PC under the upload
def inhibit(on):
    active = subprocess.run(["systemctl", "--user", "is-active", "--quiet", INHIBIT_UNIT]).returncode == 0
    if on and not active:
        rd = os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
        subprocess.run(["systemd-run", "--user", "--collect", "--quiet", f"--unit={INHIBIT_UNIT}",
                        "-E", f"XDG_RUNTIME_DIR={rd}",
                        "-E", f"DBUS_SESSION_BUS_ADDRESS={os.environ.get('DBUS_SESSION_BUS_ADDRESS', f'unix:path={rd}/bus')}",
                        "-E", f"WAYLAND_DISPLAY={os.environ.get('WAYLAND_DISPLAY', 'wayland-0')}",
                        "kde-inhibit", "--power", "sleep", str(GIVE_UP + 3600)],
                       capture_output=True, timeout=15)
    elif not on and active:
        subprocess.run(["systemctl", "--user", "stop", INHIBIT_UNIT], capture_output=True, timeout=15)


# ---------------------------------------------------------------- the watch
def watches(app):
    return [t for t in app.timers if t.get("kind") == KIND]


def start(app, what="the upload", blank=False):
    """The tool: begin watching (replaces an earlier watch). Returns what to say."""
    what = (what or "the upload").strip()
    app.cancel_timers(kind=KIND)
    now = time.time()
    tx = read_tx()
    tid = app.add_timer(TICK, f"Sleep after {what}", kind=KIND, what=what, started=now, phase="find",
                        samples=[[now, tx]] if tx is not None else [], busy=[], last_check=0, idle_since=0,
                        agent="", unseen=0, blank=bool(blank))
    inhibit(True)
    t = next(x for x in app.timers if x["id"] == tid)
    _check(app, t, "find")
    log(f"started for {what!r}" + (" (screens blanked)" if blank else ""))
    return tid


def stop(app, why=""):
    n = app.cancel_timers(kind=KIND)
    inhibit(False)
    if n:
        log("stopped" + (f": {why}" if why else ""))
    return n


def housekeep(app):
    """Every 30 s from the timer loop: no watch left = no inhibitor left (also after timer_cancel)."""
    if not watches(app):
        inhibit(False)


def tick(app, t):
    """The watch timer is due (every 30 s)."""
    now = time.time()
    t["due"] = now + TICK
    tx = read_tx()
    s = t.setdefault("samples", [])
    if tx is not None:
        if s and tx < s[-1][1]:          # counter reset (interface came back): start over
            s.clear()
        s.append([now, tx])
    t["samples"] = [x for x in s if x[0] >= now - 1200]
    r1, r4 = rate(t["samples"], 60), rate(t["samples"], IDLE_WINDOW)
    if r1 is not None and r1 > BUSY_MIN:
        t["busy"] = (t.get("busy") or [])[-119:] + [r1]
    idle = r4 is not None and r4 < threshold(t)
    if idle:
        t["idle_since"] = t.get("idle_since") or now - IDLE_WINDOW
    else:
        t["idle_since"] = 0
    phase = t.get("phase")
    if phase == "countdown":
        return _countdown(app, t, now)
    if now - t.get("started", now) > GIVE_UP:
        stop(app, "gave up after 24 h")
        tell(app, f"I've been watching {t['what']} for a day and it never finished, so I stopped watching and "
                  "didn't put the PC to sleep.")
        return
    if t.get("agent") and _agent_busy(app, t["agent"]):
        return
    if phase == "watch":
        since = now - (t.get("last_check") or 0)
        if idle and since >= CHECK_GAP:
            _check(app, t, "confirm", r1, r4)
        elif since >= SAFETY_CHECK:
            _check(app, t, "periodic", r1, r4)


def _agent_busy(app, aid):
    a = app.agents.get(aid)
    return bool(a and a.status in ("starting", "running", "waiting"))


def _check(app, t, why, r1=None, r4=None):
    """Start a short read-only agent that looks at the screens and gives a verdict."""
    if not llm.cloud_ok():
        # no Claude: go by the network alone
        t["last_check"] = time.time()
        if why != "find" and t.get("idle_since") and time.time() - t["idle_since"] >= UNSEEN_IDLE:
            _begin_countdown(app, t, f"{t['what']} looks finished: nothing has been uploading for "
                                     f"{int((time.time() - t['idle_since']) // 60)} minutes.")
        elif why == "find":
            t["phase"] = "watch"
        return
    what = t["what"]
    busy = t.get("busy") or []
    prompt = (
        f"This is one check for a 'sleep when it's done' watch the user asked for: when {what} on this PC finishes, the "
        "PC goes to sleep. Your ONLY job is to LOOK and decide whether it is still going, finished, or failed. "
        "Strictly read-only: `vc-screen shot all` (and `vc-screen windows`) to see their screens; read-only commands "
        "such as pgrep/ps are fine. NEVER click, type, scroll, raise, open or close anything, never use the agent "
        "desk, and never suspend the PC yourself (the assistant does that from your verdict). Be quick: a minute "
        "or two. Where uploads show: Google Drive's upload box (bottom right of the Drive page in Firefox, e.g. "
        "'3 uploads complete' or 'Uploading 5 items'), other sites' progress bars, a browser's downloads panel, "
        "rclone/rsync/scp output in a terminal, Steam, OBS, etc. The window may be on any of the three screens.\n"
        f"Network traffic of this PC (sent + received): last minute {mbps(r1)}, last 4 minutes {mbps(r4)}"
        + (f"; it was about {mbps(statistics.median(busy))} while busy" if busy else "") + ".\n"
        + ("This is the FIRST look: find the upload and say what it is (where, how many files, how far along, time "
           "left if shown). " if why == "find" else
           "The network has gone quiet, so it may have just finished. " if why == "confirm" else
           "This is an hourly safety look. ")
        + "Decide:\n"
        "- DONE: the screen shows it finished (all uploaded / complete / 100 %).\n"
        "- RUNNING: it is still going (or paused/retrying but not given up).\n"
        "- FAILED: it shows an error / failed / cancelled and is not retrying.\n"
        "- NOT_FOUND: you can see their screens but no upload or sign of one anywhere.\n"
        "- CANT_SEE: the screens are locked, black, or the window it is in is hidden behind others.\n"
        "End your reply with the line `SLEEPWATCH: <one of those words>` and then `SPOKEN: <one short sentence "
        "for text-to-speech, e.g. \"Your Drive upload is at 12 of 40 files, about an hour left.\">`.")
    try:
        a = app.agents.launch(f"Check {what} for the sleep watch", "haiku" if why != "find" else llm.agent_model(app.cfg),
                              screen=True, title=TITLE, prompt=prompt, effort="medium" if why == "find" else None)
    except Exception as e:  # noqa: BLE001
        log(f"check failed to start: {e}")
        t["last_check"] = time.time()
        return
    t["agent"], t["check"], t["last_check"] = a.id, why, time.time()
    app._save_timers()
    log(f"{why} check started: agent {a.id}")


def on_agent_done(app, a):
    """An agent finished. True if it was one of ours (then it is handled here and nothing else speaks for it)."""
    t = next((x for x in watches(app) if x.get("agent") == a.id), None)
    if t is None:
        return a.title == TITLE          # a check from a watch that was cancelled meanwhile: stay quiet
    t["agent"] = ""
    text = a.report or ""
    m = VERDICT.findall(text + "\n" + (a.spoken or ""))
    v = m[-1].upper() if m else "CANT_SEE"
    said = (a.spoken or "").strip()
    why, now, what = t.get("check"), time.time(), t["what"]
    log(f"{why} check {a.id}: {v} ({said[:120]})")
    idle_for = now - t["idle_since"] if t.get("idle_since") else 0
    r1 = rate(t.get("samples") or [], 60)
    if v == "DONE":
        _begin_countdown(app, t, (said.rstrip(".") + "." if said else f"{what.capitalize()} is done."))
    elif v == "FAILED":
        stop(app, "upload failed")
        tell(app, (said.rstrip(".") + ". " if said else f"{what.capitalize()} failed. ")
             + "So I didn't put the PC to sleep.")
    elif v == "RUNNING":
        t["phase"], t["unseen"] = "watch", 0
        if why == "find":
            tell(app, (said.rstrip(".") + ". " if said else "") + "I'll put the PC to sleep when it's done.",
                 always=True)
    elif why == "find":                       # NOT_FOUND / CANT_SEE at the start
        if r1 is not None and r1 > threshold(t):
            t["phase"] = "watch"
            tell(app, "I can't see the upload on your screens, but something is uploading, so I'll go by the "
                      "network and put the PC to sleep once it stops.", always=True)
        else:
            stop(app, "nothing found")
            tell(app, "I couldn't find an upload going on, so I won't put the PC to sleep. Tell me again once "
                      "it's started.", always=True)
    else:                                    # later: can't confirm by looking; the network decides
        t["phase"] = "watch"
        t["unseen"] = (t.get("unseen") or 0) + 1
        if idle_for >= UNSEEN_IDLE:
            _begin_countdown(app, t, f"Nothing has been uploading for {int(idle_for // 60)} minutes, so {what} "
                                     "looks finished, though I couldn't see it on screen.")
        else:
            t["last_check"] = now - CHECK_GAP + 300      # look again in about 5 minutes
    app._save_timers()
    return True


def _begin_countdown(app, t, msg):
    t["phase"], t["sleep_at"], t["waited"] = "countdown", time.time() + WARN, 0
    app._save_timers()
    tell(app, msg + " Putting the PC to sleep in a minute. Say cancel the sleep to stop it.", always=False)
    log(f"countdown: {msg}")


def _countdown(app, t, now):
    if now < t.get("sleep_at", 0):
        return
    busy = claude_busy(app)
    if busy and now - t.setdefault("started_wait", now) < WAIT_BUSY:
        names = ", ".join(busy)
        if names != t.get("waiting_for"):
            log(f"waiting for {len(busy)} Claude session(s) still working before sleeping: {names}")
            t["waiting_for"] = names
        t["sleep_at"] = now + 60
        return
    if busy:
        log(f"still busy after {WAIT_BUSY // 3600} h, sleeping anyway: {', '.join(busy)}")
    stop(app, "suspending")
    msg = f"{t['what'].capitalize()} finished; the PC went to sleep at {time.strftime('%-I:%M %p')}."
    app.record("(sleep watch)", "power", {"action": "sleep"}, {"ok": True, "say": msg}, "timer")
    _notify(msg)
    log("suspending now")
    threading.Thread(target=_suspend, daemon=True).start()




def _suspend():
    """A blank is ended first (the blank unit holds a sleep inhibitor that would block the suspend), and then the
    session is locked; otherwise a plain suspend, like the power tool."""
    blanked = [u for u in config.blank_units()
               if subprocess.run(["systemctl", "--user", "is-active", "--quiet", u]).returncode == 0]
    if blanked:
        subprocess.run(["systemctl", "--user", "stop", *blanked], capture_output=True, timeout=30)
        time.sleep(5)
        sess = subprocess.run(["loginctl", "show-user", os.environ.get("USER", ""), "-p", "Display", "--value"],
                              capture_output=True, text=True, timeout=10).stdout.strip()
        if subprocess.run(["loginctl", "lock-session", sess], capture_output=True, timeout=10).returncode:
            subprocess.run(["qdbus6", "org.freedesktop.ScreenSaver", "/ScreenSaver", "Lock"], capture_output=True,
                           timeout=10)
        time.sleep(5)
    subprocess.Popen(["systemctl", "suspend"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def _last_turn_ended(path):
    """The session's last message is Claude's, finished (end_turn): it is idle, not working."""
    try:
        with open(path, "rb") as f:
            f.seek(0, 2)
            f.seek(max(0, f.tell() - 400_000))
            lines = f.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return True
    for line in reversed(lines):
        try:
            d = json.loads(line)
        except ValueError:
            continue
        if d.get("type") in ("assistant", "user"):
            return d["type"] == "assistant" and (d.get("message") or {}).get("stop_reason") == "end_turn"
    return True


def claude_busy(app):
    """Claude Code sessions on this PC that are really working right now (12-20, the user asked: stay awake for active
    sessions, not for ones that are hung). Working = running a command that has not gone silent for 30 min, or in
    the middle of a turn with its transcript written in the last 3 min. Idle tabs, ones waiting on a question or
    a permission prompt, and stuck ones don't count. Our own screen checks are left out."""
    import glob
    now = time.time()
    ours = {getattr(a, "session", None) for a in getattr(app.agents, "agents", []) if a.title == TITLE}
    names = {getattr(a, "session", None): a.title for a in getattr(app.agents, "agents", [])}
    try:
        pids = subprocess.run(["pgrep", "-x", "claude"], capture_output=True, text=True, timeout=5).stdout.split()
    except (OSError, subprocess.SubprocessError):
        return []
    busy = []
    for pid in pids:
        try:
            with open(os.path.expanduser(f"~/.claude/sessions/{pid}.json")) as f:
                info = json.load(f)
        except (OSError, ValueError):
            continue
        sid = info.get("sessionId")
        if not sid or sid in ours:
            continue
        paths = glob.glob(os.path.expanduser(f"~/.claude/projects/*/{sid}.jsonl"))
        if not paths:
            continue
        quiet = now - os.path.getmtime(paths[0])
        kids = subprocess.run(["pgrep", "-P", pid], capture_output=True, text=True, timeout=5).stdout.split()
        if (kids and quiet < TOOL_QUIET) or (quiet < TURN_QUIET and not _last_turn_ended(paths[0])):
            busy.append(names.get(sid) or os.path.basename(info.get("cwd") or "") or f"claude {pid}")
    return busy


def tell(app, msg, always=False):
    """Say it unless they are away (screens blanked / locked: probably asleep); always leave a notification."""
    _notify(msg)
    try:
        app.record("(sleep watch)", "sleep_after", {}, {"ok": True, "say": msg}, "timer")
    except Exception:  # noqa: BLE001
        pass
    try:
        if always or not app._user_away():
            app.say(msg)
    except Exception as e:  # noqa: BLE001
        log(f"could not say it: {e}")


def _notify(msg):
    subprocess.Popen(["notify-send", "-a", "Voice Control", "-i", "system-suspend", "Sleep after upload", msg],
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def describe(t):
    """For timer_list."""
    if t.get("phase") == "countdown":
        return f"The PC goes to sleep in {max(0, int(t.get('sleep_at', 0) - time.time()))} seconds"
    return f"I'm watching {t['what']} and will put the PC to sleep when it's done"
