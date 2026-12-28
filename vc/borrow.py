"""Act in one window without taking the computer away from the user.

An agent (or dictation) types into ITS window, even when the user has clicked somewhere else since. For each short burst:
  1. wait for a gap in their typing (no key or button held), then hold their keyboard and mouse: whatever they press
     meanwhile is kept, not lost;
  2. make the target window active, click / type there;
  3. give them back their own window (when they were using the computer) and their pointer;
  4. let go, and replay what they pressed meanwhile into THEIR window.
A burst takes a fraction of a second; a watchdog lets go after HOLD_MAX seconds whatever happens, and the kernel
drops a grab by itself if the process dies.
"""
import os
import select
import subprocess
import sys
import threading
import time

HOLD_MAX = 25.0
TYPING_GAP = 0.9      # s without a key press before an agent may take the focus: never in the middle of a sentence
TYPING_PEEK = 0.25    # s: how long it looks whether somebody is typing at all
TYPING_WAIT = 20.0    # s: the longest an action waits for that
_DEVS = os.path.join(os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}", "deskhand", "his-keyboards")
RUN = os.path.join(os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}", "deskhand")


# ------------------------------------------------------------------ windows (KWin scripting)
def kwin(js):
    """Run a KWin script; -> the lines it out()-ed."""
    try:                                    # straight over D-Bus (~1-10 ms instead of ~80-150 ms)
        from vc import kwinbus
        return kwinbus.script(js)
    except Exception:  # noqa: BLE001
        pass
    os.makedirs(RUN, exist_ok=True)
    name = "vcb" + str(time.time_ns())
    path = os.path.join(RUN, name + ".js")
    with open(path, "w") as f:
        f.write("function out(s) { print('VCB:%s:' + s); }\n" % name + js + "\nout('__end');\n")
    since = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(time.time() - 1))
    try:
        sid = subprocess.run(["qdbus6", "org.kde.KWin", "/Scripting", "org.kde.kwin.Scripting.loadScript", path, name],
                             capture_output=True, text=True, timeout=5).stdout.strip()
        subprocess.run(["qdbus6", "org.kde.KWin", f"/Scripting/Script{sid}", "org.kde.kwin.Script.run"],
                       capture_output=True, timeout=5)
        tag, rows = f"VCB:{name}:", []
        for _ in range(40):
            time.sleep(0.02)
            j = subprocess.run(["journalctl", "--user", "-t", "kwin_wayland", "--since", since, "-o", "cat", "--no-pager"],
                               capture_output=True, text=True, timeout=5)
            rows = [l.split(tag, 1)[1] for l in j.stdout.splitlines() if tag in l]
            if rows and rows[-1] == "__end":
                break
        subprocess.Popen(["qdbus6", "org.kde.KWin", "/Scripting", "org.kde.kwin.Scripting.unloadScript", name],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return [r for r in rows if r != "__end"]
    except (OSError, subprocess.SubprocessError):
        return []
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass


def active():
    """-> {"id", "cls", "title"} of the window with keyboard focus, or None."""
    rows = kwin("var w = workspace.activeWindow; if (w) out(w.internalId + '\\t' + w.resourceClass + '\\t' + w.caption);")
    if not rows:
        return None
    p = (rows[0].split("\t") + ["", "", ""])[:3]
    return {"id": p[0], "cls": p[1], "title": p[2]}


def activate(wid):
    """Give keyboard focus to the window with this id. -> True if it still exists."""
    if not wid:
        return False
    rows = kwin("var l = workspace.windowList(); for (var i = 0; i < l.length; i++) { if (String(l[i].internalId) == "
                f"'{wid}') {{ workspace.activeWindow = l[i]; out('ok'); break; }} }}")
    return rows == ["ok"]


HIS_INPUT = os.path.join(RUN, "his-input")
ESC_ESC = os.path.join(RUN, "esc-esc")      # touched when the user presses Escape twice: stop what acts on their screen
ESC_GAP = 0.6
_esc_at = [0.0]


def note_key(code, value):
    """Watch for Escape pressed twice within ESC_GAP s (only WHEN Esc went down is kept). -> True on the second."""
    if code != 1 or value != 1:                     # KEY_ESC down
        return False
    now = time.time()
    if now - _esc_at[0] <= ESC_GAP:
        _esc_at[0] = 0.0
        try:
            with open(ESC_ESC, "w"):
                pass
        except OSError:
            pass
        return True
    _esc_at[0] = now
    return False


def esc_esc_since(t):
    """The user pressed Escape twice after time t."""
    try:
        return os.path.getmtime(ESC_ESC) > t
    except OSError:
        return False


def watch_his_input():
    """(deskhand daemon thread) Touch HIS_INPUT whenever the user uses their own keyboard or mouse: only WHEN, never
    what. KDE's idle time cannot tell: an agent's clicks reset it too."""
    import evdev
    while True:
        try:
            devs = {d.fd: d for d in _his_devices()}
            last, listed = 0.0, time.time()
            while devs and time.time() - listed < 60:          # look for new devices every minute
                r, _, _ = select.select(list(devs), [], [], 30)
                for fd in r:
                    try:
                        for ev in devs[fd].read():
                            if ev.type == 1:            # EV_KEY: only Escape-twice is looked for
                                note_key(ev.code, ev.value)
                    except OSError:
                        devs.pop(fd, None)
                if r and time.time() - last > 1:
                    last = time.time()
                    with open(HIS_INPUT, "w"):
                        pass
            for d in devs.values():
                d.close()
            if devs:
                continue                   # a minute is up: list again (straight away)
        except Exception:  # noqa: BLE001
            pass
        time.sleep(10)                     # no devices / an error: look again in a bit
        continue


def idle_ms():
    """How long since THE USER last used their keyboard or mouse."""
    try:
        return int((time.time() - os.path.getmtime(HIS_INPUT)) * 1000)
    except OSError:
        pass
    try:
        r = subprocess.run(["qdbus6", "org.freedesktop.ScreenSaver", "/ScreenSaver",
                            "org.freedesktop.ScreenSaver.GetSessionIdleTime"], capture_output=True, text=True, timeout=3)
        return int(r.stdout.strip())
    except (OSError, ValueError, subprocess.SubprocessError):
        return 10 ** 9


# ------------------------------------------------------------------ the user's keyboard and mouse
def _ours(d):
    """The assistant's own virtual pointer / keyboard. It was held like the user's keyboards: its click then came out late, from
    the replay, after the user got the focus back (missed clicks, and the game taking the focus again)."""
    return d.phys == "py-evdev-uinput" or d.name.lower().startswith(("voice-control", "deskhand"))


def _his_devices(with_mouse=True):
    """The user's physical keyboards (and mice) (never the touchscreen, ydotool, gkeybind or streaming devices)."""
    import evdev
    from evdev import ecodes as e
    if not with_mouse:                    # the keyboards are looked up once (0.25 s) and remembered
        try:
            paths = open(_DEVS).read().split()
            if paths and time.time() - os.path.getmtime(_DEVS) < 600:
                devs = [evdev.InputDevice(p) for p in paths]
                for d in devs:
                    if _ours(d):
                        d.close()
                return [d for d in devs if d.fd >= 0]
        except OSError:
            pass
    out = []
    for p in evdev.list_devices():
        try:
            d = evdev.InputDevice(p)
        except OSError:
            continue
        caps = d.capabilities()
        keys = caps.get(e.EV_KEY, [])
        kbd = e.KEY_A in keys and e.KEY_SPACE in keys
        mouse = e.BTN_LEFT in keys and e.EV_REL in caps
        if not (kbd or (mouse and with_mouse)) or not d.phys or _ours(d) or "touch" in d.name.lower() or \
                e.EV_ABS in caps and not kbd:
            d.close()
            continue
        out.append(d)
    if not with_mouse:
        try:
            with open(_DEVS, "w") as f:
                f.write("\n".join(d.path for d in out))
        except OSError:
            pass
    return out


class Hold:
    """with Hold(): their keyboard and mouse are held for the block; what they pressed is replayed afterwards."""

    def __init__(self, wait_gap=1.5, typing=False):
        self.wait_gap, self.typing = wait_gap, typing
        self.devs, self.clones, self.buf = [], {}, []
        self._stop = threading.Event()
        self._lock = threading.Lock()

    def __enter__(self):
        try:
            from evdev import UInput
            self.devs = _his_devices(with_mouse=False)     # only their KEYBOARD is held: their mouse stays theirs
        except Exception:  # noqa: BLE001  no evdev / no permission: act without holding
            self.devs = []
            return self
        if self.typing and idle_ms() < (TYPING_GAP + 1.5) * 1000:   # (the user's last input is noted once a second)
            self._wait_for_pause()
        # wait for a gap: never cut in while they hold a key or button (mid-word, mid-drag)
        end = time.time() + self.wait_gap
        while time.time() < end and any(self._held(d) for d in self.devs):
            time.sleep(0.03)
        self._uinput = UInput
        grabbed = []
        for d in self.devs:
            try:
                d.grab()
                grabbed.append(d)
            except OSError:
                d.close()
        self.devs = grabbed
        self.t0 = time.time()
        self.thread = threading.Thread(target=self._read, daemon=True)
        self.thread.start()
        return self

    def _wait_for_pause(self):
        """Until no key was pressed for TYPING_GAP s. The agent's click used to take the focus between two letters."""
        fds = {d.fd: d for d in self.devs}
        end = time.time() + TYPING_WAIT
        quiet = time.time() + TYPING_PEEK           # no key in this time: nobody is typing (the mouse may be moving)
        while fds and time.time() < min(end, quiet):
            r, _, _ = select.select(list(fds), [], [], max(0.0, min(end, quiet) - time.time()))
            for fd in r:
                try:
                    if any(ev.type == 1 for ev in fds[fd].read()):
                        quiet = time.time() + TYPING_GAP
                except OSError:
                    fds.pop(fd, None)

    @staticmethod
    def _held(d):
        try:
            return bool(d.active_keys())
        except OSError:
            return False

    def _read(self):
        from evdev import ecodes as e
        fds = {d.fd: d for d in self.devs}
        while fds and not self._stop.is_set():
            if time.time() - self.t0 > HOLD_MAX:          # watchdog: never keep their input
                self._release()
                return
            r, _, _ = select.select(list(fds), [], [], 0.1)
            for fd in r:
                d = fds[fd]
                try:
                    for ev in d.read():
                        if ev.type == e.EV_KEY and ev.value == 2:     # key repeat: the compositor makes its own
                            continue
                        if ev.type == e.EV_MSC:
                            continue
                        if ev.type == e.EV_KEY and ev.code == e.KEY_ESC:
                            if note_key(ev.code, ev.value):    # Escape twice while held: stop, don't replay
                                with self._lock:
                                    self.buf = [b for b in self.buf if not (b[1] == e.EV_KEY and b[2] == e.KEY_ESC)]
                                self.esc_esc = True
                                continue
                        with self._lock:
                            self.buf.append((d.path, ev.type, ev.code, ev.value))
                except OSError:
                    fds.pop(fd, None)

    def _release(self):
        with self._lock:
            for d in self.devs:
                try:
                    d.ungrab()
                except OSError:
                    pass

    def _take_buf(self):
        """Replay what was pressed so far, in order, into the user's window. -> True when there was something"""
        with self._lock:
            buf, self.buf = self.buf, []
        if not buf:
            return False
        new = False
        for d in self.devs:                                 # a replay keyboard only when the user typed meanwhile
            if d.path not in self.clones and any(p == d.path for p, *_ in buf):
                try:
                    self.clones[d.path] = self._uinput.from_device(d, name="deskhand replay")
                    new = True
                except Exception:  # noqa: BLE001
                    pass
        if new:
            time.sleep(0.15)                                # let the compositor take the new device
        for path, t, c, v in buf:
            ui = self.clones.get(path)
            if ui:
                ui.write(t, c, v)
                if t == 0:                                  # EV_SYN
                    time.sleep(0.004)
        for ui in self.clones.values():
            ui.syn()
        return True

    def __exit__(self, *exc):
        if not self.devs:
            return False
        # replay first, let go after: keys pressed during the replay used to overtake the ones before them
        end = time.time() + 2
        while time.time() < end and (self._take_buf() or self.clones and any(self._held(d) for d in self.devs)):
            time.sleep(0.01)
        self._stop.set()
        self.thread.join(1)
        self._release()
        if self._take_buf():                                # the last few milliseconds
            time.sleep(0.05)
        if self.clones:
            time.sleep(0.1)
        for ui in self.clones.values():
            try:
                ui.close()
            except OSError:
                pass
        for d in self.devs:
            try:
                d.close()
            except OSError:
                pass
        return False


# ------------------------------------------------------------------ never while the user is using it
QUIET = 15            # seconds without their keyboard / mouse before an agent may touch their screens
WAIT_MAX = 90         # how long one action waits for that (an agent's command must not hang)


def dictating():
    """True while the talk key is held: hotscribe runs a hotscribe-stream process only for the length of a press."""
    for pid in os.listdir("/proc"):
        if pid.isdigit():
            try:
                with open(f"/proc/{pid}/cmdline", "rb") as f:
                    if b"hotscribe-stream" in f.read(300):
                        return True
            except OSError:
                pass
    return False


def he_is_busy():
    """-> why the user is busy, or "" when the computer is free for an agent."""
    if dictating():
        return "dictating"
    idle = idle_ms() / 1000
    if idle < QUIET:
        return "using the keyboard or mouse"
    return ""


def wait_until_free(limit=WAIT_MAX):
    """Wait until the user has left the keyboard and mouse alone for QUIET seconds. -> "" when free, else why not."""
    end = time.time() + limit
    why = he_is_busy()
    while why and time.time() < end:
        time.sleep(1)
        why = he_is_busy()
    return why


# ------------------------------------------------------------------ the whole thing
class Borrow:
    """with Borrow(target_id): focus is in target (if given) during the block; afterwards the user gets their window back
    if they were using the computer. .after = the window that had focus at the end of the block (save it as the next
    target)."""

    def __init__(self, target=None, hold=True, typing=False):
        self.target, self.hold, self.agent = target, Hold(typing=typing) if hold else None, typing
        self.mine = self.after = None
        self.stamp = ""
        self.missed = False

    def __enter__(self):
        self.stamp = new_burst() if self.agent else ""
        self.busy = self.agent or idle_ms() < 60_000      # an agent always gives the focus back
        if self.hold:
            self.hold.__enter__()
        self.mine = active()
        if self.target and (not self.mine or self.mine["id"] != self.target):
            self.missed = not activate(self.target)        # gone: what is typed now would land in the user's window
            if not self.missed:
                time.sleep(0.08)
        return self

    def hidden_by_mine(self):
        """Would the user's own window, once back on top, cover part of the window that has focus now?"""
        if not self.mine:
            return False
        rows = kwin("var a = workspace.activeWindow, l = workspace.windowList(); for (var i = 0; i < l.length; i++) { var w = l[i]; "
                    f"if (a && w !== a && String(w.internalId) == '{self.mine['id']}') {{ var p = a.frameGeometry, q = w.frameGeometry; "
                    "if (p.x < q.x + q.width && q.x < p.x + p.width && p.y < q.y + q.height && q.y < p.y + p.height) out('yes'); } }")
        return rows == ["yes"]

    def __exit__(self, *exc):
        try:
            self.after = active()
            if self.busy and self.mine and self.after and self.after["id"] != self.mine["id"]:
                activate(self.mine["id"])                  # their window back
                time.sleep(0.05)
        finally:
            if self.hold:
                self.hold.__exit__(*exc)
        return False

    def recheck(self):
        """A moment after an agent's burst: a window that reacts late (a game) can take the focus again."""
        now = active() if self.mine and self.after else None
        if now and now["id"] != self.mine["id"] and now["id"] in (self.after["id"], self.target):
            activate(self.mine["id"])
        if now:
            self._watch()

    def _watch(self):
        """For LATE more seconds, in a process of its own (the action itself is over): see give_back_late."""
        try:
            subprocess.Popen([sys.executable, "-m", "vc.borrow", "late", self.mine["id"], self.after["id"], self.stamp],
                             cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))), stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        except OSError:
            pass


LATE = 1.5            # s after a burst in which a window may still take the focus by itself
BURST_FILE = os.path.join(RUN, "last-burst")


def new_burst():
    """A burst begins: whatever still watches over the last one stops. -> its stamp"""
    stamp = str(time.time_ns())
    try:
        with open(BURST_FILE, "w") as f:
            f.write(stamp)
    except OSError:
        pass
    return stamp


def _over(wid):
    """Is the pointer on this window?"""
    return kwin("for (const w of workspace.windowList()) if (String(w.internalId) === '%s') { const g = w.frameGeometry, "
                "c = workspace.cursorPos; if (c.x >= g.x && c.y >= g.y && c.x < g.x + g.width && c.y < g.y + g.height) "
                "out('yes'); }" % wid) == ["yes"]


def give_back_late(mine, theirs, stamp, late=None):
    """A game took the focus back a second after a click; the next click then took the game for the user's window and
    nobody gave the focus back. Until the next burst begins: that window has the focus again -> back to the user's own."""
    end = time.time() + (LATE if late is None else late)
    while time.time() < end:
        try:
            if open(BURST_FILE).read() != stamp:
                return
        except OSError:
            return
        if (active() or {}).get("id") == theirs != mine:
            if _over(theirs):                       # the user's own pointer is on it: they went there themselves
                return
            activate(mine)
        time.sleep(0.08)


if __name__ == "__main__" and sys.argv[1:2] == ["late"]:
    give_back_late(*sys.argv[2:5])
