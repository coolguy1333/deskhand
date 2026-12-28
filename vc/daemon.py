"""deskhand daemon: decides whether a talk-key press is dictation or a command, then runs commands.

Talks to: the ydotool shim (every piece of dictated text passes through here), the panel, and the CLI,
all over one unix socket with JSON lines.
"""
import asyncio
import difflib
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
import types
import urllib.request

from . import agents, brain, config, extras, intent, llm, sessions, tools, usage
from . import borrow, sleepwatch, stall
from . import spotify  # noqa: F401  registers its tools
from . import obs, obs_windows  # noqa: F401  registers their tools (streaming, a Discord stream, windows/tabs in OBS)
from .tools import TOOLS, fail, ok, tool

SETTABLE = ("wake_words", "hold_mode", "double_press", "voice_enabled", "voice", "voice_speed", "agent_model",
            "hard_model", "ask_model", "effort", "screen_model", "plan_model", "quick_model", "brain", "context_minutes", "agent_screen", "agent_updates", "agent_desks", "suggest_after",
            "steps")
TAP_MAX = 0.6           # a press shorter than this with no words is a "tap"
TAP_GAP = 1.5           # tap, then hold within this many seconds = command
FOLLOWUP = 75           # seconds a previous command stays as context
ANSWER_WINDOW = 30      # after the assistant asks something, the next press within this is the answer


def log(msg):
    line = time.strftime("%Y-%m-%d %H:%M:%S ") + msg
    try:
        with open(config.LOG, "a") as f:
            f.write(line + "\n")
    except OSError:
        pass


class App:
    def __init__(self):
        config.ensure_dirs()
        self.cfg = config.load()
        self.loop = None
        self.subs = set()                 # panel connections (asyncio writers)
        self.status = "idle"              # idle dictating listening thinking working speaking
        self.press = None
        self.last_tap = 0.0
        self.said_aloud = []            # (time, text, who): what was just SPOKEN, their short replies may answer it
        self.last_dictation = (0.0, "")  # (time, window title) of their last dictation press
        self.press_started_at = 0.0
        self.heard_at = 0.0
        self.unit_state = "inactive"
        self.last = None                  # (tool, args, time, text)
        self.undo_fn = None
        self.last_say = ""
        self.last_detail = ""
        self.pending = None               # {"kind", "say", "yes": fn, "no": fn, "detail"}
        self.pending_queue = []
        self.expect_until = 0.0           # the assistant asked something: next press is the answer until then
        self.unanswered = None            # (tool, args) that failed for a missing detail ("What level?")
        self.history = []
        self.timers = config.read_json(os.path.join(config.STATE_DIR, "timers.json"), [])
        self.agents = agents.Manager(self._agent_changed)
        self.agents.on_redirect = self._agent_redirect
        self.tts_proc = None
        self.tts_lock = threading.Lock()
        self.play_proc = None
        self.speech_q = None
        self.speaking_enabled = True
        self._hist_id = 0
        self.how = None
        self._progress_busy = False       # a progress update is being worked out
        self._stall_busy = False
        self._load_history()

    # ------------------------------------------------------------------ events / state
    def emit(self, ev):
        if self.loop is None:
            return
        data = (json.dumps(ev) + "\n").encode()

        def send():
            for w in list(self.subs):
                try:
                    w.write(data)
                except Exception:  # noqa: BLE001
                    self.subs.discard(w)
        self.loop.call_soon_threadsafe(send)

    def set_status(self, status, text=""):
        self.status = status
        self.emit({"event": "status", "status": status, "text": text})

    def state(self):
        cmds = config.load_commands()
        return {"event": "state", "status": self.status, "history": self.history[-60:],
                # the last 12, plus every one still at work however long ago it started
                "agents": [a.public() for i, a in enumerate(self.agents.agents)
                           if i >= len(self.agents.agents) - 12 or a.status in ("starting", "running", "waiting")],
                "timers": self.timers, "pending": self._pending_public(),
                "settings": {k: self.cfg[k] for k in SETTABLE},
                "custom": cmds["custom"], "learned": len(cmds["learned"]),
                "learned_list": [{"phrase": k, "tool": v.get("tool", "")} for k, v in cmds["learned"].items()],
                "memories": extras.memories()[-200:]}

    @staticmethod
    def tidy():
        """Screenshots are never kept: clear any a crash left behind, and agent scratch folders after 30 days."""
        import shutil
        try:
            llm.update_models()                   # "sonnet"/"opus" follow the newest model by themselves
        except Exception as e:  # noqa: BLE001
            log(f"model check failed: {type(e).__name__}: {e}")
        for d in os.listdir(config.RUN_DIR):
            if d.startswith("look-") or d == "screen":
                shutil.rmtree(os.path.join(config.RUN_DIR, d), ignore_errors=True)
        tts = os.path.join(config.CACHE_DIR, "tts")       # spoken sentences: kept 14 days after last use
        for fn in (os.listdir(tts) if os.path.isdir(tts) else []):
            try:
                if time.time() - os.path.getmtime(os.path.join(tts, fn)) > 14 * 86400:
                    os.unlink(os.path.join(tts, fn))
            except OSError:
                pass
        base = os.path.join(config.STATE_DIR, "agents")
        for d in os.listdir(base):
            full = os.path.join(base, d)
            try:
                if time.time() - os.path.getmtime(full) > 30 * 86400:
                    shutil.rmtree(full, ignore_errors=True)
                    continue
            except OSError:
                continue
            for root, _dirs, files in os.walk(full):
                for fn in files:
                    if fn.lower().endswith((".png", ".jpg", ".jpeg", ".webp")):
                        try:
                            os.unlink(os.path.join(root, fn))
                        except OSError:
                            pass

    def emit_state(self):
        if self.loop:
            self.loop.call_soon_threadsafe(lambda: self.emit(self.state()))

    def recent_lines(self, n=8):
        """The last few exchanges, for follow-ups. -> list of one-line strings, oldest first"""
        cut = time.time() - 60 * float(self.cfg.get("context_minutes", 20))
        out = []
        for h in [h for h in self.history if h["t"] >= cut][-n:]:
            if h["heard"].startswith("(agent finished)"):
                out.append(f"(an agent task finished: {h['heard'][17:].strip()}) You said: \"{h['say'][:200]}\"")
            elif not h["heard"].startswith("("):
                did = "" if h["tool"] in ("reply", "ask", "clarify") else f" -> you ran {h['tool']} {json.dumps(h['args'])[:120]}"
                out.append(f"The user said: \"{h['heard'][:160]}\"{did} -> You said: \"{h['say'][:220]}\""
                           + ("" if h["ok"] else " (it failed)"))
        return out

    def background(self):
        """Memory and the recent conversation, as a block of text for Claude prompts."""
        mem, rec = extras.memory_texts(), self.recent_lines()
        out = ""
        if mem:
            out += "What you remember about the user:\n" + "\n".join(f"- {m}" for m in mem) + "\n\n"
        if rec:
            out += ("Recent conversation with the user (oldest first; they may be following up on it):\n"
                    + "\n".join(rec) + "\n\n")
        ags = self.agents.recent(int(self.cfg.get("context_minutes", 20)) * 3)[:3]
        if ags:
            out += "Recent agent tasks (each is a Claude Code session you can read with its id if you need more):\n"
            for a in ags:
                out += (f"- \"{a.title}\" ({a.status}, session {a.session}, folder {a.work})\n  Asked: {a.task[:300]}\n"
                        + (f"  Result: {a.report[:900]}\n" if a.report else "")
                        + (f"  They later said to it: {' / '.join(w for _t, w in a.told[-3:])}\n" if a.told else ""))
            out += "\n"
        return out

    def _pending_public(self):
        p = self.pending
        if not p:
            return None
        return {"kind": p["kind"], "say": p["say"], "detail": p.get("detail", ""),
                "qkind": p.get("qkind", "yesno"), "options": list(p.get("options") or []),
                "question": p.get("question", "")}


    def _load_history(self):
        try:
            with open(config.HISTORY) as f:
                lines = f.readlines()[-60:]
            self.history = []
            for l in lines:
                try:
                    self.history.append(json.loads(l))
                except ValueError:
                    continue
            self._hist_id = max((h.get("id", 0) for h in self.history), default=0)
        except (OSError, ValueError):
            self.history = []

    def record(self, heard, tool_name, args, res, via):
        self._hist_id += 1
        h = {"id": self._hist_id, "t": time.time(), "heard": heard, "tool": tool_name, "args": args,
             "say": res.get("say", ""), "detail": res.get("detail", ""), "ok": bool(res.get("ok")), "via": via}
        how = self.how if self.how and heard.startswith(self.how.get("text", "\0")) else None
        if how:
            self.how = None
        if how and not heard.startswith("("):
            h["how"] = how                   # what the brain thought and the steps it chose
        self.history.append(h)
        self.history = self.history[-200:]
        try:
            with open(config.HISTORY, "a") as f:
                f.write(json.dumps(h) + "\n")
        except OSError:
            pass
        self.emit({"event": "history", "entry": h})
        return h

    def last_answer(self):
        return (self.last_detail or self.last_say or "").strip()

    # ------------------------------------------------------------------ speech
    def _tts_file(self, text):
        voice, speed = self.cfg["voice"], self.cfg["voice_speed"]
        key = hashlib.sha1(f"{voice}|{speed}|{text}".encode()).hexdigest()[:20]
        path = os.path.join(config.CACHE_DIR, "tts", key + ".wav")
        if os.path.exists(path):
            try:
                os.utime(path)                    # used: tidy() keeps it
            except OSError:
                pass
            return path
        py = os.path.join(config.SHARE_DIR, "tts", "venv", "bin", "python")
        if not os.path.exists(py):                # no voice installed (install.sh --tts): answers stay on the panel
            if not getattr(self, "_no_tts_logged", False):
                self._no_tts_logged = True
                log(f"no voice engine at {py}: run install.sh --tts for spoken answers")
            return None
        with self.tts_lock:
            for attempt in (1, 2):
                if self.tts_proc is None or self.tts_proc.poll() is not None:
                    self.tts_proc = subprocess.Popen([py, os.path.join(config.ROOT, "vc", "tts_server.py")],
                                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                                     stderr=subprocess.DEVNULL, text=True)
                try:
                    self.tts_proc.stdin.write(json.dumps({"text": text, "voice": voice, "speed": speed,
                                                          "out": path}) + "\n")
                    self.tts_proc.stdin.flush()
                    import select
                    if not select.select([self.tts_proc.stdout], [], [], 90)[0]:
                        raise OSError("the voice engine did not answer in 90 s")
                    res = json.loads(self.tts_proc.stdout.readline() or "{}")
                    if res.get("ok"):
                        return path
                    log(f"tts error: {res.get('error')}")
                    return None
                except (OSError, ValueError) as e:
                    log(f"tts engine problem (attempt {attempt}): {e}")
                    try:
                        self.tts_proc.kill()          # never leave a stuck engine (and its model) behind
                    except (OSError, AttributeError):
                        pass
                    self.tts_proc = None
        return None

    @staticmethod
    def speakable(text):
        t = re.sub(r"https?://\S+", "", text)
        t = re.sub(r"[*_`#>\[\]]", "", t)
        t = t.replace("→", " to ").replace("—", ", ").replace("&", " and ")
        t = " ".join(t.split())
        if len(t) > 420:                     # complete but not endless: whole sentences up to ~400 characters
            out = ""
            for part in re.split(r"(?<=[.!?])\s+", t):
                if out and len(out) + len(part) > 400:
                    break
                out = (out + " " + part).strip()
            t = (out if len(out) <= 460 else out[:420].rsplit(" ", 1)[0] + ".") + " The rest is in the panel."
        return t

    def say(self, text, who="you"):
        """Queue a sentence to be spoken (also remembered for 'say that again'). who = whose words they are
        ("you" = the assistant, else an agent's title), so their next "yeah" / "no" can go to whoever spoke."""
        text = self.speakable(text or "")
        if not text:
            return
        self.said_aloud = (self.said_aloud + [(time.time(), text, who)])[-12:]
        self.last_say = text
        self.emit({"event": "say", "text": text})
        if self.cfg["voice_enabled"] and self.speech_q is not None:
            self.loop.call_soon_threadsafe(self.speech_q.put_nowait, text)
        elif text.rstrip().endswith("?"):
            self.expect_until = time.time() + ANSWER_WINDOW

    async def _speech_worker(self):
        while True:
            text = await self.speech_q.get()
            try:
                path = await asyncio.to_thread(self._tts_file, text)
            except Exception as e:  # noqa: BLE001  never go mute for good
                log(f"tts failed: {type(e).__name__}: {e}")
                path = None
            if not path:
                continue
            while self.press is not None:          # never talk over the user
                await asyncio.sleep(0.15)
            try:
                self.play_proc = await asyncio.create_subprocess_exec(
                    "paplay", "--client-name=deskhand", "--property=media.role=notification", path,
                    stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
                await self.play_proc.wait()
            except OSError as e:
                log(f"playback failed: {e}")
            self.play_proc = None
            if text.rstrip().endswith("?") or (self.pending and self.pending.get("say") == text):
                self.expect_until = time.time() + ANSWER_WINDOW     # counted from when it finished asking

    def hush(self):
        while self.speech_q is not None and not self.speech_q.empty():
            self.speech_q.get_nowait()
        p = self.play_proc
        if p and p.returncode is None:
            try:
                p.terminate()
            except ProcessLookupError:
                pass

    # ------------------------------------------------------------------ timers
    def _save_timers(self):
        config.write_json(os.path.join(config.STATE_DIR, "timers.json"), self.timers)
        self.emit({"event": "timers", "timers": self.timers})

    def add_timer(self, seconds, label="", kind="timer", at="", **extra):
        tid = f"{time.time_ns():x}"[-8:]
        self.timers.append({"id": tid, "due": time.time() + seconds, "label": label, "total": seconds,
                            "kind": kind, "at": at, **extra})
        self._save_timers()
        return tid

    def cancel_timer(self, tid):
        self.timers = [t for t in self.timers if t["id"] != tid]
        self._save_timers()

    def cancel_timers(self, label="", kind=""):
        said = "" if re.search(r"second|minute|hour", label, re.I) else re.sub(r"\D", "", label)    # "the 11:57 alarm"

        def hit(t):
            if label:
                at = re.sub(r"\D", "", t.get("at") or "")
                return label.lower() in t["label"].lower() or \
                    bool(said and at and at in (said, said + "00") and kind in ("", t.get("kind", "timer")))
            return not kind or t.get("kind", "timer") == kind
        keep = [t for t in self.timers if not hit(t)]
        n = len(self.timers) - len(keep)
        gone = {t.get("agent") for t in self.timers if t.get("kind") == "agent_back"} - \
            {t.get("agent") for t in keep if t.get("kind") == "agent_back"}
        for a in [a for a in self.agents.agents if a.id in gone]:    # it no longer plans to come back either
            a.back_at, a.back_todo = 0, ""
            a.m.save()
        self.timers = keep
        self._save_timers()
        return n

    def list_timers(self):
        return sorted(self.timers, key=lambda t: t["due"])

    async def _press_watchdog(self):
        """A press must never stay open: if hotscribe is idle but we still think the key is down, close it."""
        while True:
            await asyncio.sleep(1)
            p = self.press
            if p and self.unit_state in ("inactive", "failed") and time.time() - p.get("touched", p["t0"]) > 2:
                log("watchdog: closing a press that never ended")
                try:
                    self.finish_press()
                except Exception as e:  # noqa: BLE001
                    self.press = None
                    log(f"watchdog: closing the press failed: {type(e).__name__}: {e}")

    DESK_GRACE = 120          # after the last agent on it finished: time to see the result
    DESK_WAITING_KEEP = 3600  # its agent waits for the user (often a sign-in ON the desk): kept this long unused
    DESK_STALLED_KEEP = 900   # its agent is alive but Claude is out (don't sit idle for hours)

    def desk_idle_check(self):
        """Each agent desk (and its browser, with every tab) is shut down when nobody uses it.
        Kept: while the user has it on their screen (vc-desk-view), and while its agent is really at work (process alive and
        Claude up; the desk shows ALL of its work). A waiting agent keeps it 1 h unused, an agent stalled by
        Claude's limit 15 min; otherwise it closes 2 min after its last agent finished and nothing used it."""
        now = time.time()
        for n in range(1, config.MAX_DESKS + 1):
            sfx = "" if n == 1 else f"-{n}"
            used = os.path.join(config.RUN_DIR, f"desk-used{sfx}")
            try:
                idle = now - os.path.getmtime(used)
            except OSError:
                continue
            if subprocess.run(["systemctl", "--user", "is-active", "--quiet", f"vc-desk-view{sfx}.service"]
                              ).returncode == 0:
                continue                                       # the user is looking at it
            try:
                from . import desks
                if n in desks.in_use():
                    continue                                   # a screen task or a game is on it
            except Exception:  # noqa: BLE001
                pass
            mine = [a for a in self.agents.agents if (getattr(a, "desk", None) or 1) == n]
            working = [a for a in mine if a.status == "starting" or (a.status == "running" and a._alive())]
            waiting = [a for a in mine if a.status == "waiting"]
            if working and llm.cloud_ok():
                continue
            if working:
                keep, why = self.DESK_STALLED_KEEP, f"{working[0].title[:40]} is stalled while Claude is out"
            elif waiting:
                keep, why = self.DESK_WAITING_KEEP, f"{waiting[0].title[:40]} is waiting for you"
            else:
                ended = max([a.ended or 0 for a in mine] or [0])
                idle = min(idle, now - ended)
                keep, why = self.DESK_GRACE, "no agent working on it"
            if idle <= keep:
                continue
            try:
                up = now - int(subprocess.run(
                    ["systemctl", "--user", "show", f"vc-desk{sfx}.service", "-p", "ActiveEnterTimestamp", "--value",
                     "--timestamp=unix"], capture_output=True, text=True, timeout=10).stdout.strip().lstrip("@"))
            except (ValueError, subprocess.SubprocessError):
                up = 0
            env = dict(os.environ, VC_DESK=str(n))
            subprocess.run([os.path.join(config.ROOT, "bin", "vc-desk"), "stop"], capture_output=True, timeout=30,
                           env=env)
            try:
                os.unlink(used)
            except OSError:
                pass
            log(f"agent desk {n} stopped: {why}, unused {int(idle // 60)} min"
                + (f", it was up {int(up // 3600)} h {int(up % 3600 // 60)} min" if up > 0 else ""))

    # ------------------------------------------------------------------ progress updates
    def _user_away(self):
        """Screens blanked ("blank my screens") or the session locked: nobody to talk to."""
        if config.blanked(self.cfg):
            return True
        r = subprocess.run(["gdbus", "call", "--session", "--dest", "org.freedesktop.ScreenSaver", "--object-path",
                            "/ScreenSaver", "--method", "org.freedesktop.ScreenSaver.GetActive"],
                           capture_output=True, text=True, timeout=5)
        return "true" in r.stdout

    def _busy_talking(self):
        """True while the user is talking to the assistant or it is talking / waiting on them."""
        p = self.play_proc
        return bool(self.press or self.pending or self.status in ("listening", "thinking", "dictating", "speaking")
                    or (p and p.returncode is None) or (self.speech_q and not self.speech_q.empty())
                    or (self.last and time.time() - self.last[2] < 25))

    def watch_esc_esc(self):
        """(thread) Escape pressed twice = stop whatever is acting on their screens right now (an
        emergency stop): fast drives on their screens, and agents that clicked or typed on their
        screens in the last 90 s lose that permission and are told to stop and wait. Esc twice with nothing acting
        does nothing (the user presses Esc for their own reasons all the time)."""
        seen = time.time() - 15             # pressed while the daemon was restarting: still counts
        while True:
            time.sleep(0.15)
            if not borrow.esc_esc_since(seen):
                continue
            seen = time.time()
            try:
                self.on_esc_esc()
            except Exception as e:  # noqa: BLE001
                log(f"escape twice failed: {type(e).__name__}: {e}")

    def on_esc_esc(self):
        stopped = []
        drives = os.path.join(borrow.RUN, "drive")
        for name in os.listdir(drives) if os.path.isdir(drives) else []:
            try:
                d = json.load(open(os.path.join(drives, name)))
                if d.get("where") != "desk":
                    os.kill(int(d["pid"]), signal.SIGTERM)
                    stopped.append(f"screen task \"{str(d.get('goal'))[:40]}\"")
            except (OSError, ValueError, KeyError):
                pass
        for a in self.agents.running():
            try:
                acted = os.path.getmtime(os.path.join(a.work, "acted-on-user-screen"))
            except OSError:
                continue
            if not a.his_screen or time.time() - acted > 90:
                continue
            a.revoke_his_screen()
            msg = ("The user pressed Escape twice: that is their STOP for anything acting on their screen. Stop what you were "
                   "doing there right now, do NOT click or type on their screens again, and wait for them. Say briefly "
                   "what state you left things in.")
            if a.status == "running" and a.pid and a._alive():
                a._interrupt(msg)
            else:
                a._tell_later(msg)
            stopped.append(f"agent {a.title}")
        if stopped:
            self.hush()
            self.say("Stopped.")
            log("escape twice: stopped " + ", ".join(stopped))
        else:
            log("escape twice: nothing was acting on their screens")

    def progress_check(self):
        """Speak an agent's own UPDATE line (the green 🔊 one) as soon as it writes it (Settings → agent_updates on/off).

        Nothing on a timer and no made-up summaries: only what the agent itself said. An update that arrives while
        the user is talking or a question is open waits until that is over; when they are away (screens blanked /
        locked) it is dropped, so there is no backlog when they come back."""
        if self._progress_busy or not self.cfg.get("agent_updates", 3):
            return
        due = [a for a in self.agents.agents if a.status == "running" and a.note]
        if not due or self._busy_talking():
            return
        self._progress_busy = True
        try:
            away = self._user_away()
            several = len([x for x in self.agents.agents if x.status in ("running", "waiting")]) > 1
            for a in sorted(due, key=lambda x: x.last_update):
                note, _ = a.take_update()
                if not note or away:
                    continue
                text = note.strip().rstrip("?") or note
                if several:
                    text = f"{a.title}: {text}"
                a.spoke(text)
                log(f"progress update [{a.id}]: {text}")
                self.say(text, who=a.title)
        except Exception as e:  # noqa: BLE001  an update is never worth crashing over
            log(f"progress update failed: {e}")
        finally:
            self._progress_busy = False

    def stall_check(self):
        """Look at agents that have been silent for 3 minutes; speak only when one looks stuck (vc/stall.py)."""
        if self._stall_busy:
            return
        self._stall_busy = True
        try:
            for a in [x for x in self.agents.agents if x.status == "running"]:
                quiet = stall.silent_for(a)
                if quiet < stall.SILENT:
                    a.stall_next = 0
                    continue
                if time.time() < getattr(a, "stall_next", 0):
                    continue
                a.stall_next = time.time() + stall.AGAIN
                text = stall.check(a, self.cfg)
                if not text or a.status != "running" or stall.silent_for(a) < stall.SILENT:
                    continue
                if self._busy_talking():
                    a.stall_next = 0                       # tell the user when the talking is over
                    continue
                a.stall_next = time.time() + 1800          # once per silence is enough
                log(f"stall check [{a.id}]: {text}")
                if not self._user_away():
                    self.say(f"{a.title}: {text}", who=a.title)
        except Exception as e:  # noqa: BLE001
            log(f"stall check failed: {type(e).__name__}: {e}")
        finally:
            self._stall_busy = False

    def _run_checkin(self, t):
        """A repeating check-in is due: schedule the next one, then start a short agent that looks and speaks."""
        now = time.time()
        every = max(60, int(t.get("every") or 300))
        if t.get("until") and now + every > t["until"]:
            self.timers = [x for x in self.timers if x is not t]
            t = dict(t, last=True)
        else:
            t["due"] = max(t["due"] + every, now + 30) if now - t["due"] > every else t["due"] + every
        task = t.get("task") or t.get("label") or "the job they asked about"
        busy = [a for a in self.agents.running() if a.title.startswith("Check-in:") and a.title != sleepwatch.TITLE]
        if busy:
            log(f"check-in skipped, previous one still running: {task}")
            self._save_timers()
            return
        prompt = (f"This is a scheduled check-in the user set up (every {tools.spoken_duration(every)}): {task}. "
                  "Look quickly and read-only (use the how-to notes: they say where to look, e.g. a "
                  "machine's web page on the agent desk, or a connector if one is available). Do NOT start, stop or change "
                  "anything. Report each active job in one short sentence: what it is, how far along, time left, "
                  "any problem. If a job just finished or failed, say so first. If nothing is running, say that in "
                  "one sentence. Keep the whole report under 40 words and end with SPOKEN: <that sentence>. If there "
                  "is nothing left to check on (nothing running or queued), put the line NOTHING_ACTIVE before "
                  "SPOKEN: the check-ins then stop by themselves."
                  + (" This is the last scheduled check-in." if t.get("last") else ""))
        try:
            self.agents.launch(task, llm.agent_model(self.cfg), screen=False,
                               title="Check-in: " + agents.short_title(task, words=3, limit=24), prompt=self.background() + prompt)
        except Exception as e:  # noqa: BLE001
            log(f"check-in launch failed: {e}")
        self._save_timers()

    def cloud_back(self):
        """Claude was out (usage limit / offline) and should be back: paused agents carry on, saved jobs start."""
        back, saved = self.agents.resume_limit_paused()
        jobs = [j for j in config.read_json(QUEUED, []) if time.time() - j.get("t", 0) < 24 * 3600]
        config.write_json(QUEUED, [])
        started = []
        for j in jobs:
            try:
                r = t_agent(self, task=j["task"], screen=j.get("screen", False), model=j.get("model", ""),
                            named=j.get("named", False), effort=j.get("effort", ""),
                            said_effort=j.get("said_effort", False),
                            title=j.get("title", ""))
                if r.get("ok"):
                    started.append(j["task"])
            except Exception as e:  # noqa: BLE001
                log(f"saved job failed to start: {e}")
        if saved:
            log(f"Claude is back: {len(saved)} agent(s) paused over a day saved for later: "
                + ", ".join(f"{a.id} {a.title!r}" for a in saved))
        if back or started or saved:
            log(f"Claude is back: resumed {len(back)} paused agent(s), started {len(started)} saved job(s)")
            parts = []
            if back:
                parts.append("picking " + (back[0].title.rstrip(".") if len(back) == 1 else f"{len(back)} jobs")
                             + " back up")
            if started:
                parts.append(f"starting {'the job' if len(started) == 1 else f'{len(started)} jobs'} you saved")
            msg = ("Claude's back: " + " and ".join(parts) + ".") if parts else "Claude's back."
            if saved:
                name = saved[0].title.rstrip(".")
                msg += (f" {name} was paused over a day, so I saved it for later. Tell it to carry on whenever you want."
                        if len(saved) == 1 else f" {len(saved)} jobs were paused over a day, so I saved them for later. "
                        "Tell one to carry on whenever you want.")
            self.say(msg)

    async def _timer_worker(self):
        n = 0
        cloud_was_ok = [llm.cloud_ok()]
        while True:
            await asyncio.sleep(1)
            n += 1
            try:
                self._timer_tick(n, cloud_was_ok)
            except Exception as e:  # noqa: BLE001  one bad timer must never stop every timer, alarm and check-in
                log(f"timer loop error: {type(e).__name__}: {e}")

    def _timer_tick(self, n, cloud_was_ok):
        if n % 3600 == 0:
            threading.Thread(target=self.tidy, daemon=True).start()
        if n % 15 == 0:
            threading.Thread(target=obs_windows.tidy, daemon=True).start()
        if n % 30 == 0:
            threading.Thread(target=self.desk_idle_check, daemon=True).start()
            threading.Thread(target=self.stall_check, daemon=True).start()
            threading.Thread(target=sleepwatch.housekeep, args=(self,), daemon=True).start()
        if n % 20 == 0:
            now_ok = llm.cloud_ok()
            if now_ok and not cloud_was_ok[0]:
                threading.Thread(target=self.cloud_back, daemon=True).start()
            cloud_was_ok[0] = now_ok
        if n % 2 == 0 and not self._progress_busy and any(x.status == "running" and x.note for x in self.agents.agents):
            threading.Thread(target=self.progress_check, daemon=True).start()
        due = [t for t in self.timers if (t.get("due") or 0) <= time.time()]
        for t in due:
            try:
                if t.get("kind") == "checkin":
                    self._run_checkin(t)
                    continue
                if t.get("kind") == sleepwatch.KIND:      # "sleep when my upload is done"
                    sleepwatch.tick(self, t)
                    continue
                if t.get("kind") == "agent_back":         # an agent planned to come back now
                    self.timers = [x for x in self.timers if x is not t]
                    self._agent_back(t)
                    continue
                if t.get("kind") == "do":                 # "at 3:15 restart all my agents": run it now
                    self.timers = [x for x in self.timers if x is not t]
                    req = str(t.get("request") or t.get("label") or "")
                    log(f"scheduled request due: {req[:120]}")
                    if req:
                        self.loop.call_soon_threadsafe(
                            lambda r=req: asyncio.ensure_future(self.handle(r, via="scheduled")))
                    continue
                self.timers = [x for x in self.timers if x is not t]     # (a tool thread may have replaced the list)
                late = time.time() - t["due"] > 120
                msg = (f"Reminder: {t['label']}" if t.get("label") else
                       f"It's {t.get('at')}. This is your alarm." if t.get("kind") == "alarm" else
                       f"Your {tools.spoken_duration(t['total'])} timer is done")
                if late:
                    msg += " (this was due while I was off)"
                self.say(msg)
                subprocess.Popen(["notify-send", "-a", "Deskhand", "-i", "alarm-symbolic", msg],
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                self.record("(timer)", "timer_done", {}, ok(msg), "timer")
            except Exception as e:  # noqa: BLE001  a damaged timer is dropped, not retried every second
                self.timers = [x for x in self.timers if x is not t]
                log(f"dropped a timer that failed ({type(e).__name__}: {e}): {str(t)[:200]}")
        if due:
            self._save_timers()

    # ------------------------------------------------------------------ talk-key presses
    def on_unit_state(self, st):
        prev, self.unit_state = self.unit_state, st
        if st in ("activating", "active") and self.press is not None and (
                prev == "deactivating" or self.press["released"]):
            # pressed again before the last press had finished stopping (a quick double press): systemd
            # goes straight from stopping to starting, so close the old press here
            self.finish_press()
        if st in ("activating", "active") and self.press is None:
            if not llm.cloud_ok():
                llm.local_warm(self.cfg)     # Claude is out: load the local model while they are still talking
            now = time.time()
            double = bool(self.cfg["double_press"]) and now - self.last_tap < TAP_GAP
            self.last_tap = 0.0
            if self.cfg.get("hold_mode", "command") == "command":
                forced = not double          # a plain hold talks to the assistant; tap, then hold dictates
                mode = "cmd" if forced else "dictate"
            else:
                forced = double or now < self.expect_until
                mode = "cmd" if forced else None
            self.expect_until = 0.0
            self.press = {"t0": now, "mode": mode, "chunks": [], "held": "", "forced": forced, "released": None}
            self.press_started_at = now
            self.hush()
            if forced:
                self.set_status("listening", "")
            else:
                self.set_status("dictating")
        elif st == "deactivating" and self.press and not self.press["released"]:
            self.press["released"] = time.time()
        elif st in ("inactive", "failed") and self.press is not None and prev != st:
            self.finish_press()

    def on_chunk(self, text):
        """Called for every piece of text hotscribe wants to type. -> reply for the shim"""
        p = self.press
        if p is None:                       # typed outside a press (e.g. the tail after release): treat as its own
            p = self.press = {"t0": time.time(), "mode": None, "chunks": [], "held": "", "forced": False,
                              "released": time.time(), "orphan": True}
        p["touched"] = time.time()
        if p["mode"] == "cmd":
            p["chunks"].append(text)
            self.set_status("listening", "".join(p["chunks"]).strip())
            return {"action": "swallow"}
        if p["mode"] == "dictate":
            return {"action": "type"}
        full = p["held"] + text
        is_cmd, rest = intent.strip_wake(full, self.cfg["wake_words"])
        if is_cmd:
            p["mode"], p["chunks"], p["held"] = "cmd", [rest], ""
            self.set_status("listening", rest)
            return {"action": "swallow"}
        if intent.only_prefix(full):
            p["held"] = full
            return {"action": "swallow"}
        p["mode"], p["held"] = "dictate", ""
        return {"action": "type", "text": full} if full != text else {"action": "type"}

    def finish_press(self):
        p, self.press = self.press, None
        if p is None:
            return
        end = p["released"] or time.time()
        if p["mode"] == "cmd":
            text = " ".join("".join(p["chunks"]).split()).lstrip(" ,.;:!?-")
            if p["forced"]:                 # tap-then-hold: the wake word is optional
                _, text = intent.strip_wake(text, self.cfg["wake_words"]) if text else (False, text)
            if text:
                asyncio.ensure_future(self.handle(text, via="voice"))
                return
            quick = (end - p["t0"] < TAP_MAX) if p["released"] else (time.time() - p["t0"] < 1.5)
            log(f"press ended: mode=cmd held={end - p['t0']:.2f}s nothing heard tap={quick}")
            if quick and p["forced"] and self.cfg.get("hold_mode", "command") == "command":
                self.last_tap = time.time()  # a tap: the next hold is dictation
            else:
                self.emit({"event": "note", "text": "I didn't catch anything."})
            self.set_status(self._idle_status())
            return
        if p["held"]:                       # only said "hey"/"okay": that was dictation after all
            subprocess.Popen([config.REAL_YDOTOOL, "type", "--key-delay", "3", "--escape=0", "--", p["held"]],
                             start_new_session=True)
        # A tap: no words, and released quickly (when the release was never seen as its own state,
        # the whole start-to-stop took under 1.5 s)
        quick = (end - p["t0"] < TAP_MAX) if p["released"] else (time.time() - p["t0"] < 1.5)
        log(f"press ended: mode={p['mode']} held={end - p['t0']:.2f}s tap={quick and p['mode'] is None}")
        if p["mode"] == "dictate" or (p["mode"] is None and p["chunks"]):
            self.note_dictation()
        if p["mode"] is None and not p["held"] and quick and not p.get("orphan"):
            self.last_tap = time.time()
        self.set_status(self._idle_status())

    def note_dictation(self):
        """Remember when and into which window the user last dictated (for the brain: a stray fragment right before or
        after dictating was probably meant for that window, not for the assistant)."""
        def go():
            try:
                w = borrow.active() or {}
            except Exception:  # noqa: BLE001
                w = {}
            self.last_dictation = (time.time(), str(w.get("title") or w.get("cls") or "")[:80])
        threading.Thread(target=go, daemon=True).start()

    def _idle_status(self):
        return "working" if any(a.status in ("starting", "running") for a in self.agents.agents) else "idle"

    # ------------------------------------------------------------------ local model
    def context(self):
        if self.last and time.time() - self.last[2] < FOLLOWUP:
            return self.last
        return None

    def profiles(self):
        st = tools.mixer({"cmd": "state"})
        return st.get("profiles", []) if isinstance(st, dict) else []

    def match_custom(self, text):
        t = intent.norm(text)
        cmds = config.load_commands()
        if t in cmds["learned"]:
            return "learned", cmds["learned"][t]
        bestc, score = None, 0.0
        for c in cmds["custom"]:
            for ph in [c["name"]] + c.get("phrases", []):
                p = intent.norm(ph)
                if not p:
                    continue
                r = difflib.SequenceMatcher(None, t, p).ratio()
                if re.search(rf"\b{re.escape(p)}\b", t) and len(p) > 4:
                    r = max(r, 0.9)
                core = re.sub(r"\b(mode|command|profile)\b", "", p).strip()
                if core and len(core) > 3 and re.search(rf"\b{re.escape(core)}\b.*\bmode\b|\bmode\b.*\b{re.escape(core)}\b", t):
                    r = max(r, 0.88)
                if r > score:
                    bestc, score = c, r
        return ("custom", bestc) if score >= 0.8 else (None, None)

    def router_extra(self):
        cmds = config.load_commands()
        names = ", ".join(c["name"] for c in cmds["custom"]) or "(none)"
        return (f"Mixer profiles: {', '.join(self.profiles()) or '(none)'}.\n"
                f"- custom: run one of the user's own commands. Args: name. Available: {names}\n"
                "Monitors: left = the side one, main = the big one."
                + (f" Home: {self.cfg['weather']['name']}." if (self.cfg.get("weather") or {}).get("name") else "")
                + "\n"
                + obs_windows.brief() + self.agents_brief() + self.context_brief())

    def context_brief(self):
        """what was just said ALOUD and by whom, whether the user was
        just dictating somewhere else, and the names the user uses for their things."""
        out = []
        now = time.time()
        said = [(t, x, w) for t, x, w in self.said_aloud if now - t < 600][-5:]
        if said:
            rows = []
            for t, x, w in said:
                by = "you" if w == "you" else f'agent "{w}" (through you)'
                rows.append(f'- {int(now - t)} s ago, {by}: "{x[:220]}"')
            out.append("JUST SAID ALOUD (oldest first; their short replies usually answer or react to the LAST one):\n"
                       + "\n".join(rows))
        dt, title = self.last_dictation
        if dt and now - dt < 180:
            out.append(f'THE USER WAS DICTATING (typing by voice) {int(now - dt)} s ago into the window "{title or "unknown"}". '
                       "A plain hold of their key talks to you; tap-then-hold dictates. The user sometimes slips and says the "
                       "first words of a dictation to you.")
        names = self.names_brief()
        if names:
            out.append(names)
        return ("\n".join(out) + "\n") if out else ""

    _names = (0.0, "")

    def names_brief(self):
        """Names the user uses for their things, from the agents' how-to notes and their Claude Code sessions (cached 10 min)."""
        t, txt = self._names
        if time.time() - t < 600:
            return txt
        items = []
        hd = os.path.join(config.SHARE_DIR, "howto")
        try:
            for fn in sorted(os.listdir(hd)):
                if fn.endswith(".md"):
                    with open(os.path.join(hd, fn)) as f:
                        first = f.readline().strip().lstrip("# ").strip()
                    if first:
                        items.append(first[:90])
        except OSError:
            pass
        try:
            idx = config.read_json(os.path.join(config.STATE_DIR, "sessions-index.json"), {})
            recent = sorted((e for e in idx.values() if isinstance(e, dict) and e.get("title")
                             and time.time() - e.get("mtime", 0) < 3 * 86400 and not str(e["title"]).startswith("Voice")),
                            key=lambda e: -e.get("mtime", 0))[:15]
            sess = [e["title"][:60] for e in recent]
        except Exception:  # noqa: BLE001
            sess = []
        txt = ""
        if items:
            txt += "THINGS THE USER WORKS WITH (agents' how-to notes; the user refers to these by name): " + "; ".join(items) + "\n"
        if sess:
            txt += "THEIR RECENT CLAUDE CODE SESSIONS (terminal chats the user dictates into): " + "; ".join(sess) + "\n"
        self._names = (time.time(), txt)
        return txt

    def agents_brief(self):
        """What the agents are up to, for the brain: so 'carry on' or 'it's in the plan' go to the right one."""
        rec = self.agents.recent(int(self.cfg.get("context_minutes", 20)) * 3)
        shelf = self.agents.shelved()[:6]
        tail = ("\nSAVED FOR LATER (Claude's usage limit paused these for over a day; agent_tell with the exact title "
                "brings one back, carrying on in its own session):\n" + "\n".join(
                    f"- \"{d.get('title', '')}\": paused {time.strftime('%b %-d', time.localtime(d.get('ended') or d.get('shelved_at') or 0))}"
                    f" (job: {d.get('task', '')[:120]})" for d in shelf) + "\n") if shelf else ""
        if not rec:
            return "AGENTS: none running or recently finished.\n" + tail
        out = ["AGENTS (newest first; the user may be talking to or about one of these):"]
        for a in rec[:7]:
            mins = int(((a.ended or time.time()) - a.started) // 60)
            if a.status in ("starting", "running"):
                st = f"WORKING NOW, {mins} min in; last step: {(a.updates[-1][1] if a.updates else (a.log or ['starting'])[-1])[:140]}"
            elif a.status == "waiting":
                st = f"WAITING for their answer to: {(a.ask or {}).get('what', '')}"
            else:
                ago = int((time.time() - (a.ended or time.time())) // 60)
                st = f"{a.status} {ago} min ago; it said: {(a.spoken or a.report)[:200]}"
                if getattr(a, "back_at", 0):
                    st += (f"; COMES BACK BY ITSELF at {time.strftime('%-I:%M %p', time.localtime(a.back_at))} to: "
                           f"{a.back_todo[:120]} (cancel = tell it the waiting is not needed)")
            out.append(f"- \"{a.title}\": {st}\n  (job: {a.task[:160]})")
        return "\n".join(out) + "\n" + tail

    def pick_agent(self, which="", text=""):
        """The agent the user means: named by a few words of its job, else the one working now, else the latest."""
        rec = self.agents.recent(max(120, int(self.cfg.get("context_minutes", 20)) * 3))
        shelf = self.agents.shelved()
        if not rec and not shelf:
            return None
        stop = {"the", "a", "an", "agent", "task", "job", "that", "this", "one", "it", "to", "for", "and", "of", "my",
                "on", "in", "you", "did", "can", "is", "me", "i", "just", "your", "with", "do", "be", "as", "what"}

        def words(t):
            return {x for x in re.findall(r"[a-z0-9]+", t.lower()) if x not in stop and len(x) > 1}

        def hits(w, have):
            return sum(1 for x in w if any(same(x, y) for y in have)) / max(1, len(w))

        def same(x, y):           # print ~ printer ~ printing, app ~ apps; never carry ~ card
            if x == y:
                return True
            if min(len(x), len(y)) >= 3 and (x.startswith(y) or y.startswith(x)) and min(len(x), len(y)) >= 0.5 * max(len(x), len(y)):
                return True
            return len(x) >= 5 and len(y) >= 5 and difflib.SequenceMatcher(None, x, y).ratio() >= 0.8

        def score(a, w):          # its title counts most: the brain copies the title it was shown
            return (2 * hits(w, words(a.title)) + hits(w, words(a.task + " " + a.spoken))) / 3
        wn = " ".join((which or "").lower().split()).strip(" .\"'")
        if wn:                    # the exact title (what the brain is told to give)
            exact = [a for a in rec if " ".join(a.title.lower().split()) == wn] or \
                [a for a in rec if wn in a.title.lower() or (len(a.title) > 12 and a.title.lower() in wn)]
            if exact:
                return exact[0]
        for key, need in ((which, 0.5), (text, 0.34)):      # their name for it, else the words they said
            w = words(key or "")
            if not w:
                continue
            ranked = sorted(rec, key=lambda a: (-score(a, w), a.status not in ("starting", "running", "waiting"),
                                                -a.started))
            if rec and score(ranked[0], w) >= need:
                return ranked[0]     # a tie goes to the live / newest of the tied ones, never to an unrelated one
        # one saved for later (paused by the usage limit over a day) only when they clearly name it
        if shelf:
            ns = [types.SimpleNamespace(id=d.get("id"), title=d.get("title", ""), task=d.get("task", ""),
                                        spoken=d.get("spoken", "")) for d in shelf]
            hit = next((n for n in ns if wn and " ".join(n.title.lower().split()) == wn), None)
            for key in (which, text):
                w = words(key or "")
                if hit or not w:
                    continue
                best = max(ns, key=lambda n: score(n, w))
                if score(best, w) >= 0.5:
                    hit = best
            if hit:
                a = self.agents.unshelve(hit.id)
                if a:
                    return a
        if not rec:
            return None
        live = [a for a in rec if a.status in ("starting", "running", "waiting")]
        return live[0] if live else rec[0]

    def name_agent(self, a):
        """Give an agent a short, speakable name for the job (2 to 4 words)."""
        prefix = re.match(r"^(Check-in|Continue):\s*", a.title)
        prefix = prefix.group(0) if prefix else ""
        base = a.task.split("\n(The user's words")[0]
        if prefix:      # keep the prefix the rest of the code relies on, just shorten what follows
            a.title = prefix + agents.short_title(re.sub(r"^(Continue):\s*", "", base), words=3, limit=24)
            a.m.changed(a)
            return

        def go():
            try:
                t = llm.quick(self.cfg, "Name this job with 2 to 4 plain words, like a short title someone would say "
                              "out loud (e.g. \"Fix DNS\", \"Print card case\", \"Move repos\", \"Approval request\"). "
                              "No more than 4 words, no punctuation. Reply with the title only.\n\nJob: " + base[:600],
                              timeout=20).strip("\"'. ")
                if 1 <= len(t.split()) <= 4 and len(t) <= 30:
                    a.title = t[:1].upper() + t[1:]
                else:
                    a.title = agents.short_title(t or base)
                a.m.changed(a)
            except Exception as e:  # noqa: BLE001
                log(f"naming agent failed: {e}")
                if agents.is_long_title(a.title):
                    a.title = agents.short_title(base)
                    a.m.changed(a)
        a.title = agents.short_title(base) if agents.is_long_title(a.title) else a.title
        threading.Thread(target=go, daemon=True).start()

    def watch_agent(self, a):
        """Open a terminal that follows the agent live. It only reads, so closing it never stops the agent."""
        view = os.path.join(config.ROOT, "bin", "vc-agent-view")
        title = f"Agent: {a.title[:50]}"
        return tools.launch(["konsole", "--separate", "--hide-menubar", "-p", f"tabtitle={title}",
                             "-e", view, a.id]) == 0

    def agent_for_question(self, text, live_only=False):
        """A recent agent whose job this question is about (it knows the answer), or None."""
        rec = self.agents.recent(max(20, int(self.cfg.get("context_minutes", 20))))
        if live_only:
            rec = [a for a in rec if a.status in ("starting", "running", "waiting")]
        stop = {"the", "a", "an", "is", "are", "was", "why", "what", "how", "did", "does", "do", "my", "it", "that",
                "this", "you", "your", "to", "of", "on", "in", "for", "and", "can", "still", "now", "there"}
        w = {x for x in re.findall(r"[a-z0-9]+", text.lower()) if x not in stop and len(x) > 2}
        if not w or not rec:
            return None

        def score(a):
            have = set(re.findall(r"[a-z0-9]+", (a.title + " " + a.task + " " + a.spoken + " " + a.report[:1500]).lower()))
            return sum(1 for x in w if any(x == y or difflib.SequenceMatcher(None, x, y).ratio() >= 0.8 for y in have)) / len(w)
        best = max(rec, key=score)
        return best if score(best) >= (0.3 if live_only else 0.5) else None

    def drop_agent_question(self, a):
        """The user answered an agent another way: its yes/no question on the panel is no longer open."""
        kind = "agent:" + a.id
        self.pending_queue = [q for q in self.pending_queue if q["kind"] != kind]
        if self.pending and self.pending["kind"] == kind:
            self.pending = None
            self.emit({"event": "pending", "pending": None})
            if self.pending_queue:
                self._ask(self.pending_queue.pop(0))

    def route(self, text):
        """Loose phrasing -> {"tool","args"} via Claude."""
        ctx = self.context()
        ctx_s = f"{ctx[3]!r} -> {ctx[0]} {json.dumps(ctx[1])}" if ctx else ""
        return llm.claude_route(self.cfg, text, tools.catalog(), self.router_extra(), ctx_s), "Claude"

    @staticmethod
    def tidy_args(name, args, text):
        """Trust the exact words for numbers and names over the model's guess."""
        t = intent.norm(text)
        args = {k: v for k, v in args.items() if v not in (None, "", "null")}
        if name in ("volume", "brightness"):
            d, n, size = intent.direction_amount(t)
            if n is not None:
                args["amount"] = n
            elif "amount" in args and not re.search(r"\d", t):
                args.pop("amount")
            if d and (args.get("direction") not in ("up", "down", "set") or (d == "set" and n is not None)):
                args["direction"] = d
            if size != "normal":
                args["size"] = size
            args.setdefault("direction", d or "set")
        if name in ("volume", "mute", "volume_query"):
            ch, mix = intent.audio_target(t)
            if ch:
                args["target"] = ch
            if mix:
                args["mix"] = mix
        return args

    # ------------------------------------------------------------------ running things
    @staticmethod
    def no_keycodes(text):
        """Terminal key codes typed into a window ('^[OS' = F4, which some keyboards send with a G-key) are never words."""
        t = re.sub(r"\x1b(\[[0-9;?]*[ -/]*[@-~]|O.|.)?", "", text)
        t = re.sub(r"(OS){3,}", " ", t)                  # the same, after the escape was eaten on the way
        return t.strip()

    @staticmethod
    def garbage(text):
        """Speech recognition sometimes hears noise as 'OSOSOSOS…' or 'you you you you…'."""
        t = re.sub(r"\W", "", text.lower())
        if len(t) < 12:
            return False
        return bool(re.fullmatch(r"(.{1,6}?)\1{5,}.{0,6}", t)) or len(set(t)) <= 4

    async def handle(self, text, via="voice"):
        text = " ".join(self.no_keycodes(text).split())
        if self.garbage(text):
            log(f"ignored garbled speech ({via}): {text[:60]}")
            self.emit({"event": "note", "text": "I didn't catch that."})
            self.set_status(self._idle_status())
            return
        # a misheard wake word ("Hey Q, …" / "Q, open Steam" / "QopenSteam") or "Claude, …": the user addressing the
        # assistant, not part of the request
        text = re.sub(r"^(?:(?:hey|okay|ok|also|so)[,.]?\s+)?(?:q|cue|queue|claude)[,.]\s*", "", text, flags=re.I) or text
        text = re.sub(r"\bQ(?=(?:open|play|turn|set|start|stop|close|check)[A-Za-z])", "", text)
        text = re.sub(r"\b(open|play|close)(Steam|Discord|Spotify|Firefox)\b", r"\1 \2", text)
        log(f"heard ({via}): {text}")
        if via == "voice":
            self.heard_at = time.time()
        self.set_status("thinking", text)
        self.emit({"event": "heard", "text": text})
        try:
            await self._handle(text, via)
        except Exception as e:  # noqa: BLE001  one bad command must never kill the daemon
            log(f"error handling {text!r}: {type(e).__name__}: {e}")
            res = fail("Something went wrong with that one", f"{type(e).__name__}: {e}")
            self.say(res["say"])
            self.record(text, "error", {}, res, via)
        self.set_status(self._idle_status())

    async def _handle(self, text, via):
        ctx = self.context()
        m = intent.match(text, {"profiles": [], "last": (ctx[0], ctx[1]) if ctx else None})
        # 1. answers to something we asked
        if (self.pending and self.pending.get("options") and self.pending.get("words")
                and time.time() - self.pending["at"] < 180
                and agents.match_options(text, self.pending["options"], self.pending.get("qkind") == "multi")):
            return await self.reply_pending(text)       # "the second one", "printer b", "both" for an agent's choice
        if self.pending and m and m[0] == "confirm":
            return await self.resolve_pending(m[1]["answer"], text)
        if (self.pending and self.pending.get("words") and m is None
                and time.time() - self.pending["at"] < 180):
            return await self.reply_pending(text)       # a spoken answer in words to an agent's question
        if m and m[0] == "confirm":
            m = None
        # 1b. the answer to "What level?" / "How long?" / "What should I play?"
        ua, self.unanswered = self.unanswered, None
        if ua and time.time() - ua[2] < 60 and (m is None or m[0] in ("volume", "brightness", "timer", "alarm")
                                                 and len(text.split()) <= 4):
            name, args = ua[0], dict(ua[1])
            n = intent.number(intent.norm(text))
            if name in ("volume", "brightness") and n is not None:
                args.update(direction="set", amount=n)
            elif name == "timer":
                args["duration"] = text
            elif name == "alarm":
                args["at"] = text
            elif name == "spotify_play":
                args["query"] = text
            elif name == "agent":
                args["task"] = text
            else:
                name = None
            if name:
                return await self.run_tool(name, args, text, "answer")
        # 2. "<name> mode should ..." / "when I say <name>, ..." defines a command by voice
        nt = intent.norm(text)
        d = re.match(r"^(?:the )?(.+? (?:mode|command)) (?:should|means|is when you|needs to|will|is) (.+)$", nt) or \
            re.match(r"^when(?:ever)? i say (.+?) (?:you should |i want you to |it should |then )?(.+)$", nt)
        if d and len(d.group(1).split()) <= 5:
            name = re.sub(r" command$", "", d.group(1).strip())
            steps = [x.strip() for x in re.split(r"\s*(?:,| and then | then | and )\s*", d.group(2)) if x.strip()]
            return self.propose_command(name, [{"text": x} for x in steps], text)
        # 3. the user's own commands and learned phrasings
        kind, hit = await asyncio.to_thread(self.match_custom, text)
        if kind == "learned":
            return await self.run_tool(hit["tool"], hit.get("args", {}), text, "learned")
        if kind == "custom":
            return await self.run_custom(hit, text)
        # 4. built-in matcher (with the real profile list for "X mode")
        if m and m[0] == "unknown_mode":
            m = intent.match(text, {"profiles": await asyncio.to_thread(self.profiles),
                                    "last": (ctx[0], ctx[1]) if ctx else None})
        hint = m if m and m[0] not in ("unknown_mode", "confirm") else None
        # 4a. reflexes that must never wait or be second-guessed
        if hint and hint[0] == "music_play" and hint[1].get("again"):
            return await self.run_tool("music_play", hint[1], text, "reflex")   # "not that one" after music
        if hint and hint[0] in ("stop", "undo", "repeat", "silent_mode", "type_last", "copy_last") and \
                len(text.split()) <= 6:
            return await self.run_tool(hint[0], hint[1], text, "reflex")
        # 4b. short, plain device commands stay instant: no need to wait seconds for Claude to plan "volume up"
        if hint and hint[0] in self.INSTANT and len(text.split()) <= 7 and " and " not in text.lower() \
                and not self.agent_followup(text):
            return await self.run_tool(hint[0], hint[1], text, "reflex")
        # 5. the brain: Claude thinks about what was meant and plans the steps
        if self.cfg.get("brain", True):
            t0 = time.time()
            plan = await asyncio.to_thread(self.think, text, hint)
            if plan and not plan["steps"] and self.OFFER.search(plan.get("reply", "")):
                # it promised or offered instead of acting ("I'll ask the agent…", "want me to…?"): make it act
                log(f"brain offered instead of acting: {plan['reply']!r}; planning again")
                again = await asyncio.to_thread(self.think, text, hint,
                                                f'You were about to reply "{plan["reply"]}". That does nothing. Act '
                                                "now: choose the tool step(s) that do it (agent_tell, agent, ask…).")
                if again and again["steps"]:
                    plan = again
            if plan:
                plan["ms"] = int((time.time() - t0) * 1000)
                return await self.run_plan(plan, text, hint, via,
                                           unknown_mode=m[1] if m and m[0] == "unknown_mode" else None)
        return await self._handle_without_brain(text, via, m)

    ABOUT_ME = re.compile(r"voice.?control|\b(the|this|my) (voice )?assistant\b|\bthe panel\b|\bagent (desk|screen)\b|"
                          r"\b(make|have) (sure )?(all )?(the )?agents\b|\bagents (always|never|should)\b|"
                          r"\btabs?\b.{0,40}\bagents?\b|\bagents?\b.{0,40}\b(tabs?|windows?)\b", re.I)
    CHANGE_ME = ("\n\nThis is a change to deskhand, the voice assistant in " + config.ROOT + " (read its "
                 "README first). Make the change, test it, and ask before restarting deskhand.")

    INSTANT = ("volume", "mute", "media", "brightness", "timer", "time", "date")

    OFFER = re.compile(r"\b(i'?ll|i will|i can|i could|want me to|shall i|should i|say the word|let me know if|"
                       r"i can'?t tell|i'?d need|would you like)\b", re.I)

    def last_question(self):
        """The question the assistant asked in the last 90 s (their next words may answer it)."""
        h = next((h for h in reversed(self.history) if not h["heard"].startswith("(")), None)
        if h and time.time() - h["t"] < 90 and (h.get("say") or "").rstrip().endswith("?"):
            return h["say"], h["heard"]
        return "", ""

    def think(self, text, hint, nudge=""):
        np = tools.now_playing()
        playing = f"{np['title']} by {np['artist']} ({np.get('status', '')})" if np and np.get("title") else ""
        return brain.decide(self.cfg, tools, text, hint=hint, recent=self.recent_lines(),
                            memories=extras.memory_texts(), extra=self.router_extra(), playing=playing,
                            asked=self.last_question()[0], nudge=nudge)

    CONTINUE = re.compile(
        r"\b(continue|carry on|keep (going|at it|working)|just keep|go ahead|start going|get going|resume|"
        r"pick (it|that|this) (back )?up|you (didn'?t|never|forgot|missed|haven'?t)|didn'?t (ever )?(actually )?send|"
        r"send it|finish (it|that|the)|the agent|(you'?re|you are) (good|clear|free) to|good to (go|start)|"
        r"start (on )?(that|it|this)|go for it|proceed|do it now|tell (it|the agent)|let (it|the agent) know|"
        r"you('ll| will)? need|you can find|it'?s (all )?in the|should be in the|info(rmation)? (you|is))\b", re.I)

    def agent_followup(self, text, plan=None):
        """Is this said TO an agent (more info, a correction, 'carry on') rather than a new request?"""
        a = self.pick_agent()
        if not a:
            return False
        if a.status in ("done", "failed", "stopped") and time.time() - (a.ended or 0) > 60 * max(
                20, int(self.cfg.get("context_minutes", 20))):
            return False
        think = (plan or {}).get("think", "").lower()
        if re.search(r"\b(previous|that|the|last|running|current) (agent|task|job)\b|\bcontinu", think):
            return True
        if re.match(r"^\s*(what|how|why|when|where|who|which|is|are|can you see|do you see)\b", text, re.I) and \
                not re.search(r"\b(agent|you('re| are) (doing|working))\b", text, re.I):
            return False                    # a question to the assistant itself
        return bool(self.CONTINUE.search(text))

    @staticmethod
    def named_model(text, said, picked=""):
        """The Claude model they named for this job, if any: the word rules, or the brain's reading of their words when
        that model's name really is in them (a misheard "get Fable on this")."""
        m = llm.spoken_model(text) or llm.spoken_model(said)
        p = str(picked or "").lower()
        if not m and p in llm.MODELS and re.search({"fable": r"\bfab(le|el)\b|\bfaible\b", "opus": r"\bopus\b",
                                                    "sonnet": r"\bsonn?ett?\b", "haiku": r"\bhaiku\b"}[p], text, re.I):
            m = p
        return m

    def plan_step(self, step, text, hint, alone):
        """Check one step from the brain and settle its arguments. -> (tool, args) or None"""
        name, args, words = step["tool"], dict(step["args"]), step["words"].strip()
        name = {"spotify_play": "music_play", "playlist_play": "music_play", "open_app": "open",
                "launch_game": "open", "question": "ask", "search": "ask", "task": "agent"}.get(name, name)
        if name not in TOOLS and name not in ("clarify", "custom"):
            return None
        part = text if alone else (words or text)
        if alone and hint and hint[0] == name:
            merged = dict(hint[1])           # the matcher read the exact numbers and names: keep them,
            for k in ("target", "which", "name", "label"):   # but "it" is whatever the brain worked out from context
                if not merged.get(k) and args.get(k):
                    merged[k] = args[k]
            if name in ("ask", "agent"):        # which Claude and how hard it thinks: only the brain decides that
                named = self.named_model(text, text, args.get("model"))
                pick = str(args.get("model") or "").lower()
                said_eff = llm.spoken_effort(text)
                eff = str(args.get("effort") or "").lower()
                merged.update(model=named or (pick if pick in llm.AUTO_PICKS and name == "agent" else ""),
                              named=bool(named), effort=said_eff or (eff if eff in ("medium", "high") else ""),
                              said_effort=bool(said_eff))
                if name == "ask":
                    merged["level"] = str(args.get("level") or "")
            return name, merged
        m2 = intent.match(part, {"profiles": [], "last": None}) if not alone and words else None
        if m2 and m2[0] == name:
            return name, dict(m2[1])
        if name == "ask":
            said = text if alone else part
            meant = str(args.get("question") or "").strip()
            args = {"question": said if not meant or meant.lower() in said.lower() or len(said.split()) > 12
                    else f"{meant}\n(The user's words: \"{said}\")",
                    "level": str(step["args"].get("level") or ""),
                    "model": self.named_model(text, said, step["args"].get("model")),
                    "effort": llm.spoken_effort(text) or llm.spoken_effort(said) or
                    (str(step["args"].get("effort") or "").lower() if str(step["args"].get("effort") or "").lower()
                     in ("medium", "high") else ""), "said_effort": bool(llm.spoken_effort(text + " " + said))}
        elif name == "agent":
            said = text if alone else part
            meant = str(args.get("task") or "").strip()
            task = said if not meant or meant.lower() in said.lower() else f"{meant}\n(The user's words: \"{said}\")"
            named = self.named_model(text, said, args.get("model"))
            picked = str(args.get("model") or "").lower()
            said_eff = llm.spoken_effort(text) or llm.spoken_effort(said)
            eff = str(args.get("effort") or "").lower()
            args = {"task": task, "screen": bool(args.get("screen")), "title": meant[:60],
                    "model": named or (picked if picked in llm.AUTO_PICKS else ""), "named": bool(named),
                    "effort": said_eff or (eff if eff in ("medium", "high") else ""), "said_effort": bool(said_eff)}
        elif name == "music_play":
            req = str(args.get("request") or "").strip() or part
            args = {"request": re.sub(r"^\s*(please )?(play|put on|throw on|listen to)\s+", "", req, flags=re.I)}
        elif name in ("screen_look", "screen_click"):
            args.setdefault("question" if name == "screen_look" else "target", part)
        elif name == "agent_tell":
            said = text if alone else part
            meant = str(args.get("message") or "").strip()
            msg = said if not meant or meant.lower() in said.lower() else \
                meant if meant.lower().startswith(said.lower()) else f"{said}\n(Meaning: {meant})"
            args = {"message": msg, "which": str(args.get("which") or "")}
        return name, self.tidy_args(name, args, part) if name in TOOLS else args

    # tools that only report something: fine to run for a question
    LOOKUPS = {"ask", "agent_tell", "agent", "clarify", "custom", "weather", "time", "date", "volume_query",
               "brightness_query", "now_playing", "timer_list", "agent_status", "claude_recap", "claude_usage",
               "memories", "notes_read", "screen_look", "playlist_list", "playlist_describe", "help", "briefing",
               "agent_watch", "repeat"}
    # done by the local model, these must be what the user meant: confirm first
    LOCAL_CONFIRM = {"agent_stop": "stop {what}", "close_app": "close {what}", "power": "{what} the PC",
                     "blank_screens": "blank your screens", "lock": "lock the screen"}

    def local_rails(self, plan, text, hint):
        """The local model stands in for Claude: keep its plan to what they clearly asked for."""
        low = text.lower()
        steps = plan["steps"]
        asking = intent.is_question(text) and not re.search(r"\b(can|could|will|would) you\b|\bplease\b", low)
        if not steps and plan.get("reply") and (intent.is_question(text) or len(text.split()) > 8):
            # a reply of its own to a real question or request: it may be made up. Questions go to ask (which says
            # so when it needs Claude); anything else is a job.
            if self.agent_followup(text) or self.agent_for_question(text, live_only=True):
                plan["steps"] = [{"tool": "agent_tell", "args": {}, "words": text}]
            else:
                plan["steps"] = [{"tool": "ask" if intent.is_question(text) else "agent", "args": {}, "words": text}]
            steps = plan["steps"]
        for st in steps:
            if st["tool"] == "ask" and len(steps) == 1:
                st["args"], st["words"] = {"question": text}, text     # their words, never its rewording
            if asking and st["tool"] not in self.LOOKUPS and not (hint and hint[0] == st["tool"]):
                st["tool"], st["args"] = "ask", {"question": text}   # a question never does things to their PC
        if len(steps) == 1 and steps[0]["tool"] in self.LOCAL_CONFIRM and not (hint and hint[0] == steps[0]["tool"]):
            st = steps[0]
            asked, _ = self.last_question()
            if not (asked and re.match(r"^\s*(yes|yeah|yep|sure|do it|go ahead|ok(ay)?)\b", low)):
                a = st["args"]
                what = (a.get("name") or a.get("action") or
                        ((self.pick_agent(a.get("which", "")) or type("x", (), {"title": "the agent"})).title
                         if st["tool"] == "agent_stop" and a.get("which") != "all" else "all the agents"))
                q = "Do you want me to " + self.LOCAL_CONFIRM[st["tool"]].format(what=str(what).rstrip(".")) + "?"
                plan["steps"] = [{"tool": "clarify", "args": {"question": q}, "words": text}]
        return plan

    async def went_on(self, text):
        """A short unclear utterance, and the user pressed their key again within ~3 s of saying it: the user was starting to
        dictate (or re-said it properly). Don't ask "X to what?" out loud then."""
        if len(text.split()) > 14 or not self.heard_at:
            return False
        wait = self.heard_at + 3.0 - time.time()
        if wait > 0:
            await asyncio.sleep(wait)
        return self.press_started_at > self.heard_at or self.press is not None

    async def run_plan(self, plan, text, hint, via, unknown_mode=None):
        low = text.lower()
        if plan.get("by") and plan["by"] == self.cfg.get("local_model"):
            plan = self.local_rails(plan, text, hint)
        in_obs = ("obs_discord_stream", "obs_window")
        used = {st["tool"] for st in plan["steps"]}
        together = "obs_record" in used and len(used) > 1 and used <= {"obs_record", *in_obs}   # "record
        # with/including/and X's stream" is one ask with two steps: the brain only plans both when the stream is named
        if len(plan["steps"]) > 1 and not together and not re.search(
                r"\b(and|then|also|plus|after that|both|everything)\b|,", low):
            plan["steps"] = plan["steps"][:1]        # one request, one step: no extras they did not ask for
        if not hint and re.match(r"^(how (do|can|would|should) (i|you|we)|how to|why (do|does|is|are|did)|what does)\b",
                                 low) and plan["steps"] and plan["steps"][0]["tool"] not in ("ask", "screen_look"):
            plan["steps"] = [{"tool": "ask", "args": {}, "words": text}]   # asking how is not asking it to do it
        for st in plan["steps"]:                     # "how do I ..." is a question, not a job
            if st["tool"] == "agent" and intent.is_question(text) and not re.search(
                    r"\b(can|could|will|would) you\b|\bplease\b|\b(fix|install|update|set up|do it)\b", low):
                st["tool"] = "ask"
            if st["tool"] == "discord" and not re.search(r"\b(mute|unmute|deafen|undeafen|leave|disconnect|hang up|"
                                                         r"drop( the)? call|mic)\b", low):
                st["tool"], st["args"] = "agent", {"task": text, "screen": True}
            if st["tool"] == "ask" and re.search(r"\b(an|the|your|a claude) agent\b|\bagents? (to|check|look|do|find)\b", low):
                st["tool"] = "agent"                 # they asked for an agent by name
            if st["tool"] == "ask" and hint and hint[0] == "agent" and not intent.is_question(text):
                st["tool"] = "agent"                 # an instruction to do something is a job
            # talking to an agent that is working, waiting, or just finished: pass it on, never start a stranger
            alone = len(plan["steps"]) == 1
            if st["tool"] in ("note", "remember") and self.agent_for_question(text, live_only=True):
                st["tool"], st["args"] = "agent_tell", {}          # "the containers should be X": info for its job
            # (an "agent" step whose task Claude wrote out as a full standalone job is a new job: trust it)
            own_task = st["tool"] == "agent" and len(str((st.get("args") or {}).get("task", "")).split()) >= 14
            if st["tool"] in ("agent", "ask", "screen_look", "clarify", "open") and not own_task and \
                    self.agent_followup(text if alone else (st.get("words") or text), plan if alone else None):
                st["tool"], st["args"] = "agent_tell", {}
            # a change to the assistant itself never goes to an agent busy with something else (e.g. "make
            # agents close their windows" must not go to an unrelated backups agent and get lost)
            if st["tool"] == "agent_tell" and self.ABOUT_ME.search(text + " " + plan.get("think", "")):
                to = self.pick_agent((st.get("args") or {}).get("which", ""), text)
                if not to or "deskhand" not in (to.task + " " + to.title).lower():
                    st["tool"], st["args"] = "agent", {"task": text + self.CHANGE_ME}
        steps = [x for x in (self.plan_step(s, text, hint, len(plan["steps"]) == 1) for s in plan["steps"]) if x]
        adds = any(n in in_obs and (a.get("action") or "add") == "add" for n, a in steps)
        # "record with X's stream" = stream FIRST, then record (only an add starts the recording itself)
        if adds and any(n == "obs_record" and (a.get("action") or "start") == "start" for n, a in steps):
            steps = [(n, dict(a, record=True) if n in in_obs and (a.get("action") or "add") == "add" else a) for n, a in steps
                     if not (n == "obs_record" and (a.get("action") or "start") == "start")]
        if hint and hint[0] in ("remember", "forget", "memories", "note", "timer", "alarm", "timer_cancel", "power",
                                "undo", "repeat", "lock", "briefing", "help") and len(steps) == 1 and steps[0][0] != hint[0] \
                and not (steps[0][0] == "later" and hint[0] in ("timer", "alarm")):   # "at 3:15 do X" is not an alarm
            steps = [(hint[0], dict(hint[1]))]       # wording the matcher never gets wrong
        if unknown_mode and [n for n, _ in steps] in (["mixer_profile"], ["clarify"], ["custom"]):
            steps = [("unknown_mode", dict(unknown_mode))]   # "X mode" that does not exist yet: offer to make it
        how = {"text": text, "think": plan["think"], "ms": plan["ms"], "by": plan.get("by") or self.cfg.get("plan_model", "sonnet"),
               "steps": [f"{n} {json.dumps(a)}" for n, a in steps], "guess": hint[0] if hint else ""}
        log(f"brain ({plan['ms']} ms): {plan['think']} -> {how['steps'] or plan['reply']!r}")
        if plan["steps"] and not steps:      # it named tools that do not exist
            if hint:
                steps = [(hint[0], dict(hint[1]))]
            else:
                steps = [("ask", {"question": text})]
            how["steps"] = [f"{n} {json.dumps(a)}" for n, a in steps]
        if not steps and hint and hint[0] in ("briefing", "help", "memories", "timer_list", "now_playing"):
            steps = [(hint[0], dict(hint[1]))]
            how["steps"] = [f"{n} {json.dumps(a)}" for n, a in steps]
        if not steps and self.agent_followup(text, plan):   # "got it" to words meant for an agent: pass them on
            steps = [("agent_tell", {"message": text, "which": ""})]
            how["steps"] = [f"agent_tell {json.dumps(steps[0][1])}"]
        if not steps:
            self.how = how
            self.say(plan["reply"])
            return self.record(text, "reply", {}, ok(plan["reply"]), "brain")
        if len(steps) == 1:
            name, args = steps[0]
            self.how = how
            if name == "clarify":
                q = str(args.get("question") or "What did you mean?")
                if await self.went_on(text):
                    log(f'not asking "{q[:60]}": the user pressed again right after (a slip into dictation)')
                    return self.record(text, "ignore", {"why": "the user pressed again right away"},
                                       {"ok": True, "say": "", "detail": f"Would have asked: {q}"}, "brain")
                self.say(q)
                self.expect_until = time.time() + ANSWER_WINDOW
                return self.record(text, "clarify", {}, ok(q), "brain")
            if name == "custom":
                c = next((c for c in config.load_commands()["custom"]
                          if c["name"].lower() == str(args.get("name", "")).lower()), None)
                if c:
                    return await self.run_custom(c, text)
                name, args = "ask", {"question": text}
            h = await self.run_tool(name, args, text, "brain")
            if h and h["ok"] and not hint and name not in ("ask", "agent", "reply", "remember", "screen_look",
                                                           "screen_click", "music_play"):
                self.maybe_suggest(text, name, args)
            return h
        says, good, lines = [], True, []
        for name, args in steps:
            if name in ("clarify", "custom"):
                continue
            h = await self.run_tool(name, args, f"{text} [{name}]", "brain", quiet=True, keep=False)
            good = good and bool(h and h["ok"])
            if h:
                lines.append(f"{'✓' if h['ok'] else '✕'} {name}: {h['say'] or ('done' if h['ok'] else 'failed')}")
                if h["say"]:
                    says.append(h["say"])
        said = ". ".join(x.rstrip(".") for x in says)
        self.say(said) if said else self.chime(good)
        self.how = how
        return self.record(text, "several", {"count": len(steps)},
                           {"ok": good, "say": said, "detail": "\n".join(lines)}, "brain")

    async def _handle_without_brain(self, text, via, m):
        """The old way, used when the local model is off or not answering: keyword matcher, then a model."""
        ctx = self.context()
        # 4b. two or three commands in one breath: "turn chat up and skip this song"
        parts = [x.strip() for x in re.split(r"\s*(?:,\s*)?\b(?:and then|then|and also|and)\b\s*", text) if x.strip()]
        if 1 < len(parts) <= 4 and (not m or m[0] not in ("agent", "ask", "note", "timer", "alarm", "spotify_play",
                                                           "music_play", "playlist_play", "claude_continue", "command_create")):
            profs = await asyncio.to_thread(self.profiles)
            ms = [intent.match(x, {"profiles": profs, "last": None}) for x in parts]
            simple = ("volume", "mute", "media", "brightness", "night_mode", "discord", "spotify_mode", "open",
                      "close_app", "mixer_profile", "audio_default", "screenshot", "lock", "mixer_fx",
                      "spotify_play", "playlist_play", "music_play", "timer", "alarm", "spotify_like")
            if all(x and x[0] in simple for x in ms):
                says, good = [], True
                for part, (nm, ar) in zip(parts, ms):
                    h = await self.run_tool(nm, ar, part, "matcher", quiet=True)
                    good = good and bool(h and h["ok"])
                    if h and h["say"]:
                        says.append(h["say"])
                self.say(". ".join(x.rstrip(".") for x in says)) if says else self.chime(good)
                return self.record(text, "several", {"count": len(parts)},
                                   {"ok": good, "say": ". ".join(x.rstrip(".") for x in says), "detail": ""}, "matcher")
        if m:
            if m[0] == "agent":             # keep the user's exact words (paths, names, capitals)
                m = ("agent", dict(m[1], title=m[1].get("task", ""), task=text))
            return await self.run_tool(m[0], m[1], text, "matcher")
        # 5. plain questions go straight to the answer model
        if intent.is_question(text) and not re.search(r"\b(can|could|will|would) you\b", text.lower()):
            return await self.run_tool("ask", {"question": text}, text, "question")
        # 6. everything else: let a model pick
        r, how = await asyncio.to_thread(self.route, text)
        if not r:
            res = fail("I couldn't work out what you meant", "Neither the local model nor Claude answered.")
            self.say(res["say"])
            return self.record(text, "none", {}, res, via)
        name, args = r["tool"], r["args"]
        if name == "clarify":
            q = args.get("question") or "What did you mean?"
            self.say(q)
            return self.record(text, "clarify", {}, ok(q), how)
        if name == "custom":
            c = next((c for c in config.load_commands()["custom"]
                      if c["name"].lower() == str(args.get("name", "")).lower()), None)
            if c:
                return await self.run_custom(c, text)
            name, args = "ask", {"question": text}
        if name not in TOOLS:
            name, args = "ask", {"question": text}
        if name == "agent":
            args["task"] = text                      # the user's own words, not a paraphrase
        elif name == "ask":
            args["question"] = text
        args = self.tidy_args(name, args, text)
        h = await self.run_tool(name, args, text, how)
        if h and h["ok"] and name not in ("ask", "agent"):
            self.maybe_suggest(text, name, args)
        return h

    async def run_tool(self, name, args, text, via, quiet=False, keep=True):
        if name not in TOOLS:
            res = fail(f"I don't know how to do {name}")
        else:
            self.set_status("working" if name in ("agent",) else "thinking", text)
            try:
                res = await asyncio.to_thread(TOOLS[name]["fn"], self, **args)
            except TypeError as e:
                res = fail("I didn't get all of that", str(e))
        if res.get("undo"):
            self.undo_fn = res["undo"]
        if not res.get("ok") and str(res.get("say", "")).rstrip().endswith("?"):
            self.unanswered = (name, args, time.time())
        if name not in ("repeat", "stop", "undo", "confirm", "type_last", "copy_last", "command_create"):
            self.last = (name, args, time.time(), text)
            self.last_detail = res.get("detail") or ""
        say = res.get("say") or ""
        if not quiet:
            if say:
                self.say(say)
            elif not res.get("silent"):
                self.chime(res.get("ok", True))
        public = {k: v for k, v in res.items() if k != "undo"}
        if not keep:
            return {"ok": bool(public.get("ok")), "say": public.get("say", ""), "detail": public.get("detail", "")}
        return self.record(text, name, args, public, via)

    def chime(self, good=True):
        snd = "/usr/share/sounds/ocean/stereo/" + ("completion-success.oga" if good else "completion-fail.oga")
        if self.cfg["voice_enabled"] and os.path.exists(snd):
            subprocess.Popen(["paplay", "--volume=38000", snd], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    async def run_custom(self, c, text):
        results = []
        for step in c.get("steps", []):
            if "tool" in step:
                h = await self.run_tool(step["tool"], step.get("args", {}), f"{c['name']}: {step['tool']}",
                                        "custom", quiet=True)
            else:
                m = intent.match(step["text"], {"profiles": self.profiles(), "last": None})
                if not m or m[0] in ("unknown_mode", "confirm"):
                    r, _ = await asyncio.to_thread(self.route, step["text"])
                    m = (r["tool"], self.tidy_args(r["tool"], r["args"], step["text"])) if r and r["tool"] in TOOLS \
                        else None
                if not m:
                    results.append(False)
                    continue
                h = await self.run_tool(m[0], m[1], f"{c['name']}: {step['text']}", "custom", quiet=True)
            results.append(bool(h and h["ok"]))
        good = all(results) and results
        say = c.get("say") or (f"{c['name']} is on" if "mode" in c["name"].lower() else "Done")
        res = ok(say) if good else fail(f"Part of {c['name']} didn't work", "See the steps above in history.")
        self.say(res["say"])
        return self.record(text, "custom", {"name": c["name"]}, res, "custom")

    # ------------------------------------------------------------------ confirmations
    def ask_user(self, kind, say, yes, no=None, detail="", words=None, qkind="yesno", options=None, question="",
                 choose=None):
        """words: optional fn(text) for an answer that is more than yes or no (typed in the panel or spoken).
        qkind "choice" / "multi" / "text" with options and choose(picks) for questions that are not yes/no."""
        item = {"kind": kind, "say": self.speakable(say), "yes": yes, "no": no, "detail": detail,
                "at": time.time(), "words": words, "qkind": qkind, "options": list(options or []),
                "question": question, "choose": choose}
        if self.pending:                    # one question at a time; the rest wait their turn
            self.pending_queue.append(item)
            return
        self._ask(item)

    def _ask(self, item):
        item["at"] = time.time()
        self.pending = item
        self.say(item["say"])
        self.emit({"event": "pending", "pending": self._pending_public()})

    async def resolve_pending(self, answer, text="(button)"):
        p = self.pending
        if not p:
            return
        if text != "(button)" and time.time() - p["at"] > 180:
            # a spoken "yes" long after the question could be about something else: ask again first
            self._ask(p)
            return
        self.pending = None
        self.emit({"event": "pending", "pending": None})
        fn = p["yes"] if answer else p.get("no")
        res = ok("Okay" if answer else "Okay, I won't")
        if fn:
            try:
                out = fn()
                if asyncio.iscoroutine(out):
                    out = await out
            except Exception as e:  # noqa: BLE001
                log(f"answer handler failed ({p['kind']}): {type(e).__name__}: {e}")
                out = fail("That didn't work", f"{type(e).__name__}: {e}")
            if isinstance(out, dict):
                res = out
        if res.get("say"):
            self.say(res["say"])
        self.record(text, "confirm", {"answer": answer, "about": p["kind"]}, res, "confirm")
        if self.pending_queue and not self.pending:
            self._ask(self.pending_queue.pop(0))

    async def choose_pending(self, picks):
        """Options tapped on the panel (or picked in a terminal) for the question on screen."""
        p = self.pending
        picks = [x for x in (picks or []) if str(x).strip()]
        if not p or not picks or not p.get("choose"):
            return
        self.pending = None
        self.emit({"event": "pending", "pending": None})
        res = p["choose"](picks) or ok("Okay")
        if res.get("say"):
            self.say(res["say"])
        self.record("(picked) " + ", ".join(map(str, picks)), "confirm", {"answer": picks, "about": p["kind"]}, res,
                    "confirm")
        if self.pending_queue and not self.pending:
            self._ask(self.pending_queue.pop(0))

    async def reply_pending(self, text):
        """An answer in words to the question on screen (typed in the panel)."""
        p = self.pending
        text = (text or "").strip()
        if not p or not text:
            return
        m = intent.match(text, {"profiles": [], "last": None})
        plain = m and m[0] == "confirm" and len(text.split()) <= 3
        if plain or not p.get("words"):
            if m and m[0] == "confirm":
                return await self.resolve_pending(m[1]["answer"], "(button)")
            await self.resolve_pending(False, "(button)")      # not an answer: drop the question, do what they typed
            return await self.handle(text, via="typed")
        self.pending = None
        self.emit({"event": "pending", "pending": None})
        res = p["words"](text) or ok("Okay")
        if res.get("say"):
            self.say(res["say"])
        self.record(text, "confirm", {"answer": text, "about": p["kind"]}, res, "confirm")
        if self.pending_queue and not self.pending:
            self._ask(self.pending_queue.pop(0))

    # ------------------------------------------------------------------ commands the assistant creates
    def propose_command(self, name, steps, text, phrases=None):
        name = name.strip() or "that"
        lines = []
        for s in steps:
            lines.append(s["text"] if "text" in s else f"{s['tool']} {json.dumps(s.get('args', {}))}")
        detail = f"Name: {name}\nSay: \"{name}\"" + \
            ("".join(f', "{p}"' for p in (phrases or []))) + "\nDoes:\n" + "\n".join("  • " + l for l in lines)

        def yes():
            cmds = config.load_commands()
            cmds["custom"] = [c for c in cmds["custom"] if c["name"].lower() != name.lower()]
            cmds["custom"].append({"name": name, "phrases": phrases or [], "steps": steps, "created": time.time()})
            config.save_commands(cmds)
            self.emit(self.state())
            return ok(f"Saved. Say {name} any time.")
        self.ask_user("command", f"Should I save {name} as a command? The details are in the panel.", yes,
                      detail=detail)
        return self.record(text, "command_create", {"name": name}, ok("", detail), "matcher")

    def maybe_suggest(self, text, name, args):
        """After the same loose request a few times, offer to make it a command."""
        if name in ("agent", "agent_tell", "agent_watch", "ask", "note", "remember", "screen_look", "clarify", "reply"):
            return                       # one-off jobs and messages are never commands
        key = name + " " + json.dumps(args, sort_keys=True)
        cmds = config.load_commands()
        if key in cmds["declined"] or self.pending:
            return
        entry = cmds["counts"].setdefault(key, {"n": 0, "phrases": []})
        entry["n"] += 1
        if intent.norm(text) not in entry["phrases"]:
            entry["phrases"].append(intent.norm(text))
        config.save_commands(cmds)
        if entry["n"] < int(self.cfg["suggest_after"]):
            return
        phrases = entry["phrases"][-4:]

        def yes():
            c = config.load_commands()
            for p in phrases:
                c["learned"][p] = {"tool": name, "args": args}
            c["counts"].pop(key, None)
            config.save_commands(c)
            return ok("Done. That will be instant from now on.")

        def no():
            c = config.load_commands()
            c["declined"].append(key)
            c["counts"].pop(key, None)
            config.save_commands(c)
            return ok("Okay, I won't ask about that one again.")
        self.ask_user("suggest", "You ask for that a lot. Would you like me to make that a command?", yes, no,
                      detail="Phrases:\n" + "\n".join("  • " + p for p in phrases) +
                      f"\nDoes: {name} {json.dumps(args)}")

    # ------------------------------------------------------------------ agents
    def _agent_redirect(self, a, task):
        """An agent got a message that was meant for something else: start a separate agent so it is not lost."""
        def go():
            r = t_agent(self, task=task)
            self.say(f"That last request wasn't for {a.title}, so I started a separate agent on it.")
            self.record(f"(handed back by {a.title}) {task}", "agent", {"task": task}, r, "agent")
        self.loop.call_soon_threadsafe(go)

    def ask_agent_question(self, a):
        """An agent's question that is more than yes or no: pick one, pick several, or say/type an answer.
        Spoken with its options; the panel shows them as buttons, Watch live as a list; a spoken or typed
        reply that names options ("the second one", "printer b", "both") counts as picking them."""
        q = a.ask
        opts = q.get("options") or []
        what = q["what"].rstrip()
        if not re.search(r"[.?!]$", what):
            what += "?"
        if opts:
            listed = ", ".join(opts[:-1]) + (", or " if len(opts) > 2 else " or ") + opts[-1]
            say = f"{a.title.rstrip('.')} asks: {what} {listed}." + (" You can pick more than one." if q["kind"] == "multi" else "")
        else:
            say = f"{a.title.rstrip('.')} asks: {what}"
        self.ask_user("agent:" + a.id, say,
                      lambda: (a.answer(True), ok("Okay, I've passed that on."))[1],
                      lambda: (a.answer(False), ok("Okay, I've passed that on."))[1],
                      words=lambda t: (a.answer(None, t), ok("Okay, I've passed that on."))[1],
                      detail=f"{a.title}\nAsks: {q['what']}" + (f"\nWhy: {q['why']}" if q.get("why") else ""),
                      qkind=q["kind"], options=opts, question=q["what"],
                      choose=lambda picks: (a.choose(picks), ok("Okay, I've passed that on."))[1])

    def schedule_followups(self, a):
        """An agent finished with COME_BACK / REMIND_USER (or its report said the job goes on later, ): a timer
        resumes the same session then (kind agent_back), reminders are ordinary labelled timers.
        -> a short sentence to add to what is said ("I'll check back at 3:15 p.m."), or "" """
        cb, rem = getattr(a, "followups", (None, [])) or (None, [])
        a.followups = (None, [])
        said = []
        if cb == "never" or (cb and a.back_at):
            self.timers = [t for t in self.timers if not (t.get("kind") == "agent_back" and t.get("agent") == a.id)]
            if cb == "never" and a.back_at:
                said.append("I won't check back on it.")
            a.back_at, a.back_todo = 0, ""
        if isinstance(cb, dict):
            sec, nice = tools.when_seconds(cb["when"])
            if not sec:
                sec, nice = tools.when_seconds("in 30 minutes")     # it wants to come back but the time is garbled
                log(f"agent {a.id} COME_BACK time not understood: {cb['when']!r}; using 30 minutes")
            sec = min(max(60, int(sec)), 3 * 86400)
            if (a.back_n or 0) >= 30:
                log(f"agent {a.id} wanted a 31st come-back: not scheduled")
                said.append("It wanted to check back again, but it has already checked back 30 times, so I stopped it there.")
            else:
                a.back_at, a.back_todo, a.back_n = time.time() + sec, cb.get("todo") or a.task, (a.back_n or 0) + 1
                self.add_timer(sec, "Back: " + a.title.rstrip("."), kind="agent_back", at=nice, agent=a.id,
                               todo=a.back_todo, when=cb["when"])
                agents.agent_log(a, f"=== COMES BACK at {nice} (in {tools.spoken_duration(sec)}) to: {a.back_todo}")
                said.append(f"I'll check back at {nice}." if sec >= 3600 or not nice else
                            f"I'll check back in {tools.spoken_duration(sec)}.")
        for r in rem or []:
            sec, nice = tools.when_seconds(r["when"])
            if not sec:
                log(f"agent {a.id} REMIND_USER time not understood: {r!r}")
                continue
            text = r["text"].strip().rstrip(".")
            self.add_timer(min(max(60, int(sec)), 7 * 86400), text, kind="timer", at=nice, agent=a.id)
            agents.agent_log(a, f"=== REMINDS HIM at {nice}: {text}")
            said.append(f"I'll remind you at {nice} to {text[:1].lower() + text[1:]}." if re.match(
                r"(?:take|swap|check|put|plug|unplug|sign|turn|change|load|empty|start|stop|grab|pick|go|move)\b", text, re.I)
                else f"I'll remind you at {nice}: {text}.")
        a.m.save()
        return " ".join(said)

    def _agent_back(self, t):
        """A come-back timer is due: the same agent session carries on with what it planned."""
        a = self.agents.get(t.get("agent") or "")
        if not a:
            log(f"come-back for a gone agent dropped: {t.get('label')}")
            return
        if a.status in ("starting", "running", "waiting") or not a.back_at:
            # at work again (the user talked to it) or the user stopped it: the planned look is kept for when it is idle again,
            # unless it was cancelled
            if a.back_at and a.status in ("starting", "running", "waiting"):
                self.add_timer(120, t.get("label", ""), kind="agent_back", at=t.get("at", ""), agent=a.id,
                               todo=t.get("todo", ""), when=t.get("when", ""))
            return
        late = int((time.time() - t["due"]) // 60)
        todo = t.get("todo") or a.back_todo or a.task
        a.back_at, a.back_todo = 0, ""
        agents.agent_log(a, f"=== COMING BACK as planned ({late} min late)" if late > 2 else "=== COMING BACK as planned")
        log(f"agent {a.id} comes back: {todo[:120]}")
        if not llm.cloud_ok():           # Claude is out: it picks up as soon as Claude is back
            a.status, a.limit_paused = "stopped", True
            with open(a.inbox, "a") as f:
                f.write(f"(Your planned check-back is due: {todo})\n\n")
            a.m.changed(a)
            return
        a.resume(f"It is now {time.strftime('%-I:%M %p on %a %b %-d')}. You planned to come back now "
                 f"({t.get('when') or 'at this time'}) to: {todo}\n"
                 + (f"This is {late} minutes later than planned (the PC was asleep or deskhand was off).\n"
                    if late > 2 else "")
                 + "Check the current state first, then do it. Finish as usual (report, then SPOKEN); if it still "
                   "needs more time, end with COME_BACK / TO again. The user hears your SPOKEN line, so say how it ended.")

    def _agent_changed(self, a, finished):
        self.emit({"event": "agent", "agent": a.public()})
        if not finished:
            return

        def done():
            if a.status in ("done", "failed", "stopped") and sleepwatch.on_agent_done(self, a):
                self.set_status(self._idle_status())
                return
            if a.status == "waiting" and a.ask and a.ask.get("kind", "yesno") != "yesno":
                self.ask_agent_question(a)
            elif a.status == "waiting" and a.ask:
                self.ask_user("agent:" + a.id,
                              f"The agent needs permission to {a.ask['what'][:1].lower() + a.ask['what'][1:].rstrip('.')}"
                              f". {a.ask['why'].rstrip('.')}. Yes or no?",
                              lambda: (a.answer(True), ok("Okay, it's carrying on."))[1],
                              lambda: (a.answer(False), ok("Okay, I've told it no."))[1],
                              words=lambda t: (a.answer(None, t), ok("Okay, I've passed that on."))[1],
                              detail=f"{a.title}\nWants to: {a.ask['what']}\nWhy: {a.ask['why']}")
            elif a.status in ("done", "failed") and a.title.startswith("Check-in:") and "NOTHING_ACTIVE" in a.report:
                n = self.cancel_timers(label="Check-in: " + a.task, kind="checkin")
                self.say((a.spoken or "Nothing is running.").rstrip(".") + "."
                         + (" I've stopped the check-ins." if n else ""))
            elif a.status in ("done", "failed"):
                later = self.schedule_followups(a) if a.status == "done" else ""
                self.say(((a.spoken or "That task is finished.").rstrip() + (" " + later if later else "")).strip(),
                         who=a.title)
                self.last_detail = a.report
                self.record(f"(agent finished) {a.title}", "agent_done", {"id": a.id},
                            {"ok": a.status == "done", "say": a.spoken, "detail": a.report[-1500:]}, "agent")
            self.set_status(self._idle_status())
        self.loop.call_soon_threadsafe(done)

    # ------------------------------------------------------------------ socket server
    async def client(self, reader, writer):
        try:
            while True:
                line = await reader.readline()
                if not line:
                    break
                try:
                    msg = json.loads(line)
                except ValueError:
                    continue
                reply = await self.request(msg, writer)
                if reply is not None:
                    writer.write((json.dumps(reply) + "\n").encode())
                    await writer.drain()
        except (ConnectionError, asyncio.IncompleteReadError):
            pass
        finally:
            self.subs.discard(writer)
            try:
                writer.close()
            except Exception:  # noqa: BLE001
                pass

    async def request(self, msg, writer):
        op = msg.get("op")
        if op == "chunk":
            return self.on_chunk(msg.get("text", ""))
        if op == "subscribe":
            self.subs.add(writer)
            return self.state()
        if op == "state":
            return self.state()
        if op == "command":
            asyncio.ensure_future(self.handle(msg.get("text", ""), via=msg.get("via", "typed")))
            return {"ok": True}
        if op == "confirm":
            if msg.get("picks"):
                await self.choose_pending(msg["picks"])
                return {"ok": True}
            if msg.get("text"):
                asyncio.ensure_future(self.reply_pending(msg["text"]))
                return {"ok": True}
            await self.resolve_pending(bool(msg.get("yes")))
            return {"ok": True}
        if op == "agent_watch":
            a = self.agents.get(msg.get("id"))
            return {"ok": bool(a and self.watch_agent(a))}
        if op == "agent_send_queued":              # Watch-live Ctrl+Enter on an empty box: queued messages go now
            a = self.agents.get(msg.get("id"))
            if not a:
                return {"ok": False}
            how = a.send_queued_now()
            return {"ok": True, "how": how,
                    "say": "Stopped its current step; it has your queued messages now." if how == "interrupted"
                    else "Nothing queued to send right now."}
        if op == "agent_answer":                   # Watch live / the terminal picked options of its question
            a = self.agents.get(msg.get("id"))
            picks = [x for x in (msg.get("picks") or []) if str(x).strip()]
            if not (a and picks and a.status == "waiting" and a.ask):
                return {"ok": False, "say": "It isn't waiting on a question."}
            self.drop_agent_question(a)
            a.choose(picks)
            self.record("(picked) " + ", ".join(map(str, picks)), "agent_tell", {"which": a.title},
                        ok("Passed on as your answer."), msg.get("via", "typed"))
            return {"ok": True, "say": "That's its answer."}
        if op == "agent_tell":
            a = self.agents.get(msg.get("id"))
            text = " ".join(self.no_keycodes(str(msg.get("text") or "")).split())
            if not (a and text):
                return {"ok": False}
            self.drop_agent_question(a)
            how = a.tell(text, now=bool(msg.get("now")))
            said = {"resumed": f"Back to {a.title[:45]}.", "interrupted": f"Stopped its step and gave it that now.",
                    "answered": "Passed on as your answer.",
                    "queued": f"Claude's out right now, so {a.title[:45]} gets that when it's back."
                    }.get(how, f"Passed that to {a.title[:45]}.")
            self.record(text, "agent_tell", {"message": text, "which": a.title}, ok(said), msg.get("via", "typed"))
            return {"ok": True, "say": {"running": "It gets that after its current step.", "answered": "That's its answer.",
                                        "resumed": "It's picking the job back up with that.",
                                        "interrupted": "Stopped its current step; it has your message now.",
                                        "queued": "Claude's out right now; it gets that when Claude's back."
                                        }.get(how, "Passed on.")}
        if op == "agent_set":                      # Watch-live /model and /effort: used from its next run on
            a = self.agents.get(msg.get("id"))
            if not a:
                return {"ok": False, "error": "no such agent"}
            m, e = str(msg.get("model") or "").lower(), str(msg.get("effort") or "").lower()
            if m and m not in ("haiku", "sonnet", "opus", "fable"):
                return {"ok": False, "error": "model must be haiku, sonnet, opus or fable"}
            if e and e not in ("low", "medium", "high", "xhigh", "max"):
                return {"ok": False, "error": "effort must be low, medium, high, xhigh or max"}
            if m:
                a.model = m
            if e:
                a.effort = e
            log(f"agent {a.id} set from {msg.get('via', 'socket')}: model={a.model} effort={a.effort}")
            self.agents.save()
            self.agents.changed(a)
            return {"ok": True, "model": a.model, "effort": a.effort, "status": a.status}
        if op == "agent_stop":
            a = self.agents.get(msg.get("id"))
            log(f"agent stop requested from {msg.get('via', 'socket')}: {msg.get('id')} "
                f"({a.title if a else 'unknown'}, {a.status if a else '-'})")
            if a:
                a.stop()
            return {"ok": bool(a)}
        if op == "tool":
            name = msg.get("name")
            if name in TOOLS:
                asyncio.ensure_future(self.run_tool(name, msg.get("args") or {}, f"(panel) {name}", "panel"))
            return {"ok": name in TOOLS}
        if op == "dictation_settings":
            tools.launch([shutil.which("hotscribe") or os.path.expanduser("~/.local/bin/hotscribe"), "settings"])
            return {"ok": True}
        if op == "hush":
            self.hush()
            return {"ok": True}
        if op == "settings":
            self.cfg = config.save({k: v for k, v in msg.get("set", {}).items() if k in SETTABLE})
            if not self.cfg["voice_enabled"]:
                self.hush()
            if msg.get("test"):
                self.say("This is how I sound. Chat on headphones is at seventy.")
            self.emit(self.state())
            return {"ok": True}
        if op == "wrong":
            h = next((x for x in self.history if x["id"] == msg.get("id")), None)
            fix = (msg.get("correct") or "").strip()
            if not h or not fix:
                return {"ok": False}
            m = intent.match(fix, {"profiles": await asyncio.to_thread(self.profiles), "last": None})
            if not m or m[0] in ("confirm", "unknown_mode"):
                r, _ = await asyncio.to_thread(self.route, fix)
                m = (r["tool"], self.tidy_args(r["tool"], r["args"], fix)) if r and r["tool"] in TOOLS else None
            if not m:
                return {"ok": False, "error": "I couldn't understand the correction either."}
            cmds = config.load_commands()
            cmds["learned"][intent.norm(h["heard"])] = {"tool": m[0], "args": m[1]}
            config.save_commands(cmds)
            asyncio.ensure_future(self.run_tool(m[0], m[1], h["heard"], "corrected"))
            return {"ok": True}
        if op == "memory_delete":
            mem = [x for x in extras.memories() if x.get("t") != msg.get("t")]
            config.write_json(extras.MEMORY, mem)
            self.emit(self.state())
            return {"ok": True}
        if op == "memory_add":
            if str(msg.get("text") or "").strip():
                await asyncio.to_thread(extras.remember, self, msg["text"])
            return {"ok": True}
        if op == "learned_delete":
            cmds = config.load_commands()
            cmds["learned"].pop(msg.get("phrase"), None)
            config.save_commands(cmds)
            self.emit(self.state())
            return {"ok": True}
        if op == "usage":
            return {"event": "usage", "usage": await asyncio.to_thread(usage.summary)}
        if op == "open_log":
            path = {"agents": agents.AGENT_LOG, "daemon": config.LOG,
                    "history": config.HISTORY}.get(msg.get("which"), os.path.dirname(config.LOG))
            if not os.path.exists(path):
                open(path, "a").close()
            tools.launch(["xdg-open", path])
            return {"ok": True}
        if op == "agent_log":
            a = self.agents.get(msg.get("id"))
            return {"event": "agent_log", "id": msg.get("id"), "log": a.log[-200:] if a else [],
                    "report": a.report if a else ""}
        if op == "custom_delete":
            cmds = config.load_commands()
            cmds["custom"] = [c for c in cmds["custom"] if c["name"] != msg.get("name")]
            config.save_commands(cmds)
            self.emit(self.state())
            return {"ok": True}
        if op == "custom_save":
            c = msg.get("command") or {}
            if not c.get("name") or not c.get("steps"):
                return {"ok": False}
            cmds = config.load_commands()
            cmds["custom"] = [x for x in cmds["custom"] if x["name"].lower() != c["name"].lower()] + [c]
            config.save_commands(cmds)
            self.emit(self.state())
            return {"ok": True}
        if op == "playlists":
            pls = await asyncio.to_thread(spotify.playlists)
            return {"event": "playlists", "playlists": [{k: p[k] for k in ("name", "uri", "desc", "group")}
                                                         for p in pls]}
        if op == "play_uri":
            r = await asyncio.to_thread(spotify._spotifast, "play-uri", msg.get("uri", ""))
            return {"ok": bool(r and r.returncode == 0)}
        if op == "sessions":
            es = await asyncio.to_thread(sessions.refresh)
            return {"event": "sessions", "sessions": [{"id": e["id"], "title": e["title"], "mtime": e["mtime"],
                                                       "n": e["n"], "cwd": e["cwd"]} for e in es[:40]]}
        return {"error": "unknown op"}

    # ------------------------------------------------------------------ startup
    def watch_unit(self):
        """Follow hotscribe.service on the session bus (runs a GLib loop in its own thread)."""
        from gi.repository import Gio, GLib

        def run():
            bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
            mgr = ("org.freedesktop.systemd1", "/org/freedesktop/systemd1", "org.freedesktop.systemd1.Manager")
            try:
                bus.call_sync(*mgr, "Subscribe", None, None, Gio.DBusCallFlags.NONE, 3000, None)
            except GLib.Error:
                pass
            path = bus.call_sync(*mgr, "LoadUnit", GLib.Variant("(s)", ("hotscribe.service",)), None,
                                 Gio.DBusCallFlags.NONE, 3000, None).unpack()[0]

            def changed(_c, _s, _p, _i, _sig, params):
                iface, props, _inv = params.unpack()
                if iface == "org.freedesktop.systemd1.Unit" and "ActiveState" in props:
                    self.loop.call_soon_threadsafe(self.on_unit_state, props["ActiveState"])
            bus.signal_subscribe("org.freedesktop.systemd1", "org.freedesktop.DBus.Properties",
                                 "PropertiesChanged", path, None, Gio.DBusSignalFlags.NONE, changed)
            GLib.MainLoop().run()
        threading.Thread(target=run, daemon=True).start()

    async def main(self):
        self.loop = asyncio.get_running_loop()
        self.speech_q = asyncio.Queue()
        if os.path.exists(config.SOCKET):
            os.unlink(config.SOCKET)
        server = await asyncio.start_unix_server(self.client, path=config.SOCKET)
        os.chmod(config.SOCKET, 0o600)
        self.watch_unit()
        asyncio.ensure_future(self._speech_worker())
        asyncio.ensure_future(self._timer_worker())
        asyncio.ensure_future(self._press_watchdog())
        threading.Thread(target=sessions.refresh, daemon=True).start()
        stop = asyncio.Event()
        for s in (signal.SIGTERM, signal.SIGINT):
            self.loop.add_signal_handler(s, stop.set)
        threading.Thread(target=self.tidy, daemon=True).start()
        log("daemon started")
        for a in self.agents.waiting():          # its question was lost with the old daemon: ask it again
            if time.time() - a.started < 3 * 3600 and a.ask:
                self._agent_changed(a, True)
        for a in self.agents.recent(24 * 60, checkins=True):        # agents named after their first words get a proper job name
            if agents.is_long_title(a.title) or a.title.lower().startswith(a.task.lower()[:30]):
                self.name_agent(a)
        threading.Thread(target=borrow.watch_his_input, daemon=True).start()
        threading.Thread(target=self.watch_esc_esc, daemon=True).start()
        try:
            from . import desk_audio
            desk_audio.start()                 # the user never hears an agent desk
        except Exception as e:  # noqa: BLE001
            log(f"desk audio guard failed to start: {e}")
        kept = self.agents.reattach()
        if kept:
            log(f"following {len(kept)} agent(s) that kept running through the restart: {', '.join(x.id for x in kept)}")
        back = self.agents.resume_cut_off() if llm.cloud_ok() else []
        if llm.cloud_ok() and (any(getattr(x, "limit_paused", False) for x in self.agents.agents)
                               or config.read_json(QUEUED, [])):
            threading.Thread(target=self.cloud_back, daemon=True).start()
        if back:
            log(f"resumed {len(back)} agent(s) cut off by the restart: {', '.join(x.id for x in back)}")
        async with server:
            await stop.wait()
            # agents are NOT stopped: they run in their own scopes and the next daemon follows them again
            self.agents.save()
            for p in (self.tts_proc,):
                if p and p.poll() is None:
                    p.terminate()
            log("daemon stopped")
            os._exit(0)                      # leaving the block would wait for the panel to hang up first


APP = None


# ---------------------------------------------------------------------- tools that need the daemon
@tool("stop", "Stop talking / cancel what is being said.")
def t_stop(app, **_):
    app.loop.call_soon_threadsafe(app.hush)
    return {"ok": True, "say": "", "silent": True}


@tool("silent_mode", "Turn spoken replies off or on (answers still show in the panel).", state="on | off")
def t_silent(app, state="on", **_):
    quiet = state != "off"
    app.cfg["voice_enabled"] = not quiet
    config.save({"voice_enabled": not quiet})
    if quiet:
        app.loop.call_soon_threadsafe(app.hush)
    app.loop.call_soon_threadsafe(app.emit, app.state())
    return ok("" if quiet else "I'm talking again", "Silent mode on: replies only show here." if quiet else "")


@tool("repeat", "Say the last reply again.")
def t_repeat(app, **_):
    return ok(app.last_say) if app.last_say else fail("I haven't said anything yet")


@tool("undo", "Undo the last volume, mute, brightness or similar change.")
def t_undo(app, **_):
    fn, app.undo_fn = app.undo_fn, None
    if not fn:
        return fail("There's nothing to undo")
    fn()
    return ok("Put back")


@tool("confirm", "Answer yes or no to a question the assistant asked.", answer="true | false")
def t_confirm(app, answer=True, **_):
    return fail("I wasn't waiting for an answer")


@tool("unknown_mode", "internal")
def t_unknown_mode(app, name="", **_):
    return fail(f"I don't have a {name} mode yet. Tell me what it should do, like: {name} mode should set chat "
                "to sixty and open Steam.")


@tool("open", "Open an app or start a game by name.", name="app or game name")
def t_open(app, name="", **_):
    if re.fullmatch(r"\s*(on |up |in )?(it|that|this|them|those|these|the thing|something|stuff)?\s*", name or "", re.I):
        return fail("Open what?")                # "start on that" is not an app called "on that"
    f = re.sub(r"\b(my|the|folder|directory|files?)\b", " ", name.lower()).split()
    if len(f) == 1 and re.search(r"\b(folder|directory|files)\b", name.lower()) or \
            (len(f) == 1 and f[0] in ("downloads", "documents", "pictures", "videos", "music", "desktop", "home")):
        want = f[0]
        path = config.HOME if want == "home" else next(
            (os.path.join(config.HOME, d) for d in sorted(os.listdir(config.HOME))
             if d.lower() == want and os.path.isdir(os.path.join(config.HOME, d))), None)
        if path:
            tools.launch(["xdg-open", path])
            return ok(f"Opening {os.path.basename(path) or 'your home folder'}")
    apps, games = tools.desktop_apps(), tools.steam_games()
    n = tools.app_alias(app, name)
    n = re.sub(r"^(the|my|a)\s+|\s+(app|application|program|game)$", "", n.strip(), flags=re.I)
    # only a name that really is the name: "calculator" must never start "Parcel Simulator"
    kind = pick = None
    for k, names in (("app", list(apps)), ("game", list(games))):
        hit = tools.best(n, names, 0.86)
        if hit and (tools._norm(hit) == tools._norm(n) or tools._norm(n) in tools._norm(hit).split()
                    or difflib.SequenceMatcher(None, tools._norm(n), tools._norm(hit)).ratio() >= 0.86):
            kind, pick = k, hit
            break
    if not pick:      # not an exact name: think about which one is meant
        listing = "APPS:\n" + "\n".join(sorted(apps)) + "\n\nGAMES:\n" + "\n".join(sorted(games))
        try:
            d = llm.quick(app.cfg, f"{listing}\n\nThe user wants to open: \"{name}\". Which ONE installed app or game above "
                          "do they mean? It may be described by what it does (\"calculator\" = KCalc, \"browser\" = "
                          "Firefox) or be slightly misheard. Copy the name exactly from the list. If nothing above is "
                          "what they mean, say none. Reply as JSON: "
                          "{\"kind\": \"app\" | \"game\" | \"none\", \"name\": \"<exact name>\"}", as_json=True, timeout=25)
            if d.get("kind") == "app" and d.get("name") in apps:
                kind, pick = "app", d["name"]
            elif d.get("kind") == "game" and d.get("name") in games:
                kind, pick = "game", d["name"]
        except Exception:  # noqa: BLE001
            pass
    if not pick:
        return fail(f"I couldn't find an app or a game called {name}")
    if kind == "app":
        return fail(f"{pick} didn't open") if tools.launch(["gtk-launch", apps[pick]], wait=6) else ok(f"Opening {pick}")
    tools.launch(["steam", f"steam://rungameid/{games[pick]}"])
    return ok(f"Starting {pick}")


@tool("power", "Shut down, restart or suspend THIS PC. Always asks first.", action="shutdown | restart | sleep")
def t_power(app, action="sleep", **_):
    verb = {"shutdown": "shut down", "restart": "restart", "sleep": "put to sleep"}.get(action)
    if not verb:
        return fail("I can shut down, restart or sleep the PC")
    cmd = {"shutdown": ["systemctl", "poweroff"], "restart": ["systemctl", "reboot"],
           "sleep": ["systemctl", "suspend"]}[action]
    running = len(app.agents.running())
    why = ("Anything unsaved will be lost" if action != "sleep" else "Everything pauses until you wake it") + \
        (f", and {running} agent task{'s are' if running != 1 else ' is'} still running" if running else "")

    def yes():
        subprocess.Popen(cmd)
        return ok("")
    app.loop.call_soon_threadsafe(
        app.ask_user, "power", f"You asked me to {verb} the PC. {why}. Say yes to go ahead.", yes, None, why)
    return {"ok": True, "say": "", "silent": True}


@tool("command_create", "Save the last thing the assistant did as a named command.", name="what to call it")
def t_command_create(app, name="", **_):
    if not app.last:
        return fail("Do the thing first, then ask me to make it a command")
    lname, largs, _, ltext = app.last
    nm = name or ltext
    app.loop.call_soon_threadsafe(app.propose_command, nm, [{"tool": lname, "args": largs}], f"make {nm} a command",
                                  [intent.norm(ltext)] if name else [])
    return {"ok": True, "say": "", "silent": True}


@tool("ask", "Answer a question or look something up on the web.", question="the question")
def t_ask(app, question="", web=False, level="", model="", effort="", said_effort=False, **_):
    ctx = app.context()
    follow = bool(ctx and ctx[0] == "ask")
    named = llm.spoken_model(question)
    model = llm.ask_model(app.cfg, level=level, said=named or (model if model in llm.MODELS else ""),
                          followup=follow)
    s_eff = llm.spoken_effort(question) or (effort if said_effort else "")
    effort = llm.effort_for(app.cfg, model, picked=effort, said=s_eff)
    timer = threading.Timer(4.0, lambda: app.say("One moment."))
    timer.start()
    try:
        spoken, detail, err = llm.ask(app.cfg, question, followup=follow, background=app.background(), model=model,
                                      effort=effort)
    finally:
        timer.cancel()
    if err:
        return fail("I couldn't get an answer", err)
    if "NEEDS_AGENT" in (spoken + detail):   # Claude says this needs hands on the PC: pass it to an agent
        if app.agent_followup(question):
            return t_agent_tell(app, message=question)
        a = app.agent_for_question(question)      # "why is Steam closed?" right after an agent restarted Steam
        if a:
            a.tell(question)
            return ok(f"Asking {a.title.rstrip('.')[:45]}; it did that job.", f"Agent {a.id} gets the question.")
        r = t_agent(app, task=question)
        if r.get("say"):
            r["say"] = "That needs a look at the PC, so an agent is on it."
        return r
    return ok(spoken, detail)


QUEUED = os.path.join(config.STATE_DIR, "queued-jobs.json")


@tool("agent", "Start a Claude agent to do a task on the computer (or their servers, if any).", task="what to do",
      screen="true if it should look at the screen")
def t_agent(app, task="", screen=False, model="", title="", named=False, effort="", said_effort=False, **_):
    if not task:
        return fail("What should the agent do?")
    # which Claude: the one they named > a fixed Settings choice > the brain's pick for this job > sonnet
    said = llm.spoken_model(task) or (model if named and model in llm.MODELS else "")
    model = llm.agent_model(app.cfg, picked=model, said=said)
    s_eff = llm.spoken_effort(task) or (effort if said_effort else "")
    effort = llm.effort_for(app.cfg, model, picked=effort, said=s_eff)
    if said or s_eff:
        task = llm.strip_model_words(task)
    if not llm.cloud_ok():
        # agents are Claude: a local model doing real work on their PC and servers is how stupid things happen.
        # Save the job and start it the moment Claude is back.
        jobs = config.read_json(QUEUED, [])
        jobs.append({"task": task, "screen": bool(screen), "model": model, "named": True, "title": title,
                     "effort": effort, "said_effort": True,
                     "t": time.time()})
        config.write_json(QUEUED, jobs)
        log(f"Claude is out: job saved for later: {task[:120]}")
        return ok(f"{llm.cloud_why()}. I've saved that job and I'll start it as soon as Claude's back.",
                  f"Saved for when Claude is back ({llm.cloud_back_at() or 'soon'}): {task}")
    low = task.lower()
    said_screen = bool(re.search(r"\b(screens?|monitors?|click\w*|mouse|pointer|cursor|look at|what you see|"
                                 r"window|scroll\w*|drag\w*)\b", low))
    title = agents.short_title(title or task)
    prompt = app.background() + "The user's request: " + task
    raw_title = True      # always ask Claude for a proper 2-4 word name; the quick one above shows meanwhile
    if said_screen or app.cfg.get("agent_screen", "allow") == "allow":
        # they asked for it in so many words, or Settings lets agents use the screen whenever a job needs it
        a = app.agents.launch(task, model, screen=True, title=title, prompt=prompt, effort=effort)
        if raw_title:
            app.name_agent(a)
        return ok("On it. I'll look at the screen for this one." if said_screen else "Starting that now.", f"Agent {a.id} ({model}, {effort} effort, may use the screen): {task}")
    # they did not mention the screen: start without it. If the agent finds it really needs to look, it asks them.
    a = app.agents.launch(task, model, title=title, prompt=prompt, effort=effort)
    if raw_title:
        app.name_agent(a)
    return ok("Starting that now.", f"Agent {a.id} ({model}, {effort} effort): {task}")


@tool("agent_tell", "internal", message="their words", which="a few words naming the agent's job, if they said")
def t_agent_tell(app, message="", which="", **_):
    a = app.pick_agent(which, message)
    if not a:
        return t_agent(app, task=message)
    if not message:
        return fail("What should I tell it?")
    app.drop_agent_question(a)
    said, s_eff = llm.spoken_model(message), llm.spoken_effort(message)
    if said or s_eff:            # "have Fable carry on with that", "Opus high": every run from now uses that
        a.model = llm.agent_model(app.cfg, said=said) if said else a.model
        a.effort = llm.effort_for(app.cfg, a.model, said=s_eff)
        agents.agent_log(a, f"=== now {a.model}, {a.effort} effort (they asked)")
        said = said or s_eff
    # a working agent switched to another model carries on at once on that model (its current step is cut short)
    how = a.tell(message, now=bool(said) and a.status == "running")
    name = a.title.rstrip(".")
    if len(name) > 45:
        name = name[:45].rsplit(" ", 1)[0]
    if said:
        return ok(f"{name} is on {a.model.title()} {a.effort} now.",
                  f"Agent {a.id} carries on with {a.model}, {a.effort} effort.")
    if how == "resumed":
        return ok(f"Okay, back to {name}.", f"Agent {a.id} carries on in the same session.")
    if how == "queued":
        return ok(f"{llm.cloud_why()}. {name} gets that when Claude's back.",
                  f"Agent {a.id} gets your words when it resumes.")
    return ok(f"Passed that to {name}.", f"Agent {a.id} ({a.title}) gets it "
              + ("as its answer." if how == "answered" else "after its current step."))


@tool("agent_watch", "Open a terminal window showing live what an agent is doing (closing it does not stop the "
      "agent).", which="a few words of the agent's job, if they said")
def t_agent_watch(app, which="", **_):
    a = app.pick_agent(which)
    if not a:
        return fail("There's no agent to watch")
    if not app.watch_agent(a):
        return fail("I couldn't open the terminal")
    return ok(f"Showing {a.title.rstrip('.')[:45]}.")


@tool("panel", "Show or hide the assistant's own panel (its UI window).", state="show | hide")
def t_panel(app, state="show", **_):
    show = str(state).lower() not in ("hide", "off", "close", "false")
    app.emit({"event": "panel", "show": show})
    return ok("")


@tool("agent_desk", "Show, hide or stop the agents' own desk (their separate hidden desktop and browser).",
      state="show | hide | stop", desk="which desk number, if they said")
def t_agent_desk(app, state="show", desk=None, **_):
    s = str(state).lower()
    s = "stop" if s in ("stop", "close", "quit", "off") else "hide" if s == "hide" else "show"
    want = next((a for a in app.agents.agents if a.status == "waiting" and getattr(a, "desk", None)), None) or \
        next((a for a in reversed(app.agents.agents) if a.status in ("running", "starting") and getattr(a, "desk", None)), None)
    drv = [d for d in (getattr(app, "desk_drives", {}) or {}).values() if d.get("desk")]
    if not want and drv:                     # a fast screen task on a desk counts too (the newest)
        want = type("D", (), {"desk": int(max(drv, key=lambda d: d["started"])["desk"])})()
    try:
        n = int(desk) if desk else (want.desk if want else 1)
    except (TypeError, ValueError):
        n = want.desk if want else 1
    env = dict(os.environ, VC_DESK=str(n))
    r = subprocess.run([os.path.join(config.ROOT, "bin", "vc-desk"), s], capture_output=True, text=True, timeout=30,
                       env=env)
    if r.returncode or "not found" in r.stdout:
        return fail("I couldn't do that with the agent desk", (r.stderr or r.stdout).strip()[-200:])
    return ok({"show": "The agent desk is open on your screen.", "hide": "", "stop": "Agent desk closed."}[s])


@tool("claude_usage", "Say how much Claude has been used on this PC today and this week (replies, tokens).")
def t_usage(app, **_):
    u = usage.summary(max_age=20)
    say, detail = usage.spoken(u)
    lim = u.get("limits") or {}
    if lim.get("rows"):                      # plan limits first: that is what "how much is left" means
        say = usage.limits_line(lim) + " " + say
        detail = "\n".join(f"{r['name']}: {r['used']}% used, {r['left']}% left, resets {r['resets']}"
                           for r in lim["rows"]) + "\n\n" + detail
    if lim.get("warning"):
        detail += "\n\n" + lim["warning"]
    return ok(say, detail + "\n(Limits from Claude Code's /usage; the rest counted from session files on this PC.)")


@tool("agent_stop", "Stop running agent tasks.", which="last | all")
def t_agent_stop(app, which="last", **_):
    run_ = app.agents.running()
    if not run_:
        return fail("No agents are running")
    for a in (run_ if which == "all" else run_[-1:]):
        a.stop()
    return ok(("Stopped" if which != "all" else f"Stopped {len(run_)}") + ". Say carry on to pick it back up.")


@tool("claude_recap", "Summarise what the user has been working on in Claude.", when="today | yesterday | week")
def t_recap(app, when="today", **_):
    spoken, detail, es = sessions.recap(app.cfg, when if when in ("today", "yesterday", "week") else "today")
    app.emit({"event": "sessions_changed"})
    return ok(spoken, detail)


@tool("claude_continue", "Continue an earlier Claude session, picked by description.",
      what="which session (a few words)", task="what to do next, if said")
def t_continue(app, what="", task="", **_):
    e = sessions.find(what)
    if not e:
        return fail(f"I couldn't find a Claude session about {what}")
    if time.time() - e["mtime"] < 900 and not _.get("sure"):
        # used in the last 15 minutes: probably still open in a terminal, so two copies would work on the same files
        def yes():
            return t_continue(app, what=what, task=task, sure=True)
        app.loop.call_soon_threadsafe(
            app.ask_user, "continue", f"{e['title'][:60]} was active a few minutes ago and may still be running. "
            "Start a second copy of it anyway?", yes, lambda: ok("Okay, I'll leave it alone."),
            f"Session: {e['title']}\nA copy would work on the same files at the same time.")
        return {"ok": True, "say": "", "silent": True, "detail": e["title"]}
    prompt = task or ("Continue where this left off. First check the current state of things, then carry on with "
                      "whatever was still unfinished. If nothing was left to do, say so.")
    copy = subprocess.run(["claude", "-p", "Reply with OK only.", "--resume", e["id"], "--fork-session",
                           "--model", "haiku", "--output-format", "json", "--tools", "",
                           "--permission-mode", "dontAsk"], capture_output=True, text=True, timeout=180,
                          cwd=e["cwd"] if os.path.isdir(e["cwd"]) else config.HOME, env=llm.clean_env(),
                          stdin=subprocess.DEVNULL)
    try:
        d = json.loads(copy.stdout)
        sid = (d if isinstance(d, dict) else d[-1])["session_id"]
    except (ValueError, KeyError, IndexError):
        return fail("I found it but couldn't reopen it", (copy.stderr or copy.stdout)[-300:])
    app.agents.launch(f"Continue: {e['title']}", llm.agent_model(app.cfg), resume=sid,
                      title="Continue: " + agents.short_title(e["title"], words=3, limit=24), prompt=prompt, cwd=e["cwd"])
    return ok(f"Picking up {e['title']}.", f"Session {e['id']} (copied to {sid} so the original is untouched)")


@tool("agent_status", "Say what the running agent tasks are doing.")
def t_agent_status(app, **_):
    live = app.agents.running()
    if not live:
        done = [a for a in app.agents.agents if a.status in ("done", "failed")]
        if done:
            a = done[-1]
            return ok(f"Nothing is running. The last one, {a.title}, {'finished' if a.status == 'done' else 'failed'}. "
                      + (a.spoken or ""), a.report[-1200:])
        return ok("No agents are running")
    parts = []
    for a in live[-3:]:
        mins = int((time.time() - a.started) // 60)
        doing = "is waiting for your answer" if a.status == "waiting" else \
            f"has been running {mins} minute{'s' * (mins != 1)}"
        parts.append(f"{a.title} {doing}")
    detail = "\n\n".join(f"{a.title}\n" + "\n".join(a.log[-6:]) for a in live)
    return ok(". ".join(parts), detail)


@tool("briefing", "A short rundown: time, weather, timers and running agents.")
def t_briefing(app, **_):
    bits = [TOOLS["time"]["fn"](app)["say"]]
    w = TOOLS["weather"]["fn"](app)
    if w["ok"]:
        bits.append(w["say"])
    ts = app.list_timers()
    if ts:
        bits.append(f"{len(ts)} timer{'s' * (len(ts) != 1)} or alarm{'s' * (len(ts) != 1)} set")
    live = app.agents.running()
    if live:
        bits.append(f"{len(live)} agent task{'s' * (len(live) != 1)} running")
    return ok(". ".join(b.rstrip(".") for b in bits))


HELP = """Just hold the talk key and say what you want in your own words. Tap it first, then hold, to dictate text instead.
Sound: "turn chat up a little", "music to 40" (headphones unless you name the speaker), "mute my mic",
  "I can't hear my friends", "reset my audio", "turn on noise suppression", "play the <name> sound"
Music: "play something upbeat", "something chill", "play <song> by <artist>", "anything", "not that one", "skip",
  "go back a song", "what's playing", "shuffle on", "like this song", "skip ahead 30 seconds"
Discord: "mute me on Discord", "deafen", "leave the call"
Screens: "dim the left monitor to 30", "night mode on", "blank my screens", "take a screenshot", "lock"
Looking and clicking: "what's on my left monitor", "read me that error", "click the join voice button",
  "scroll down", "press enter", "type hello", "move Steam to the main monitor", "close this window"
Time: "set a timer for 20 minutes", "alarm for 7 am", "remind me at 5 to …", "how long is left"
Questions: anything; it uses Claude and the web, and follows up ("and tomorrow?"), "is my website up?"
Jobs: "update my website", "find that video from November", "fix the error on my screen" start a Claude agent;
  "how's the agent doing", "stop the agent", "what was I working on today", "continue the … session"
Memory: "remember that …", "what do you remember about me", "forget the thing about …"
Apps: "open the calculator", "open my downloads folder", "close Firefox", "start recording"
Claude: "how much Claude have I used today"
Yours: "game mode should set chat to 60 and open Steam", "make that a command"
Also: "undo", "say that again", "stop", "type that", "copy that", "silent mode", "you can talk again",
  several at once: "turn chat up and skip this song" """


@tool("help", "Explain what the assistant can do.")
def t_help(app, **_):
    return ok("Just say what you want. I can run your sound, music, monitors, timers and apps, look at your "
              "screens and click things, answer questions, remember things, and start Claude agents. Examples "
              "are in the panel.", HELP)


def main():
    global APP
    APP = App()
    try:
        asyncio.run(APP.main())
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    sys.exit(main())
