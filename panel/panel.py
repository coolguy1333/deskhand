#!/usr/bin/python3
"""deskhand panel: a small black touch window for the touchscreen.

Three tabs: Now (what it heard, what it said, what is running), Activity (one list of every request, agent task
and Claude session, each opening to show what was done and how, plus Claude usage), Settings (everything that
can be set, what it remembers, your commands, the logs).
"""
import json
import os
import re
import subprocess
import sys
import time

import shiboken6
from PySide6.QtCore import QByteArray, QEvent, Qt, QTimer
from PySide6.QtGui import QAction, QColor, QFont, QIcon, QPainter, QPixmap
from PySide6.QtNetwork import QLocalSocket
from PySide6.QtWidgets import (QApplication, QFrame, QGridLayout, QHBoxLayout, QLabel, QLineEdit, QMenu, QPushButton,
                               QScrollArea, QScroller, QScrollerProperties, QStackedWidget, QSystemTrayIcon,
                               QVBoxLayout, QWidget)

ROOT_BIN = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "bin")
sys.path.insert(0, os.path.dirname(ROOT_BIN))
from vc.config import blank_units, load as load_settings, touch_output  # noqa: E402  the touchscreen the panel lives on (setting touch_output)
KEY = str(load_settings().get("talk_key") or "the talk key")     # the key you hold, as the panel names it
SOCK = os.path.join(os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}", "deskhand", "daemon.sock")
# black background; cream text and Claude's terracotta accent
BG, CARD, LINE, TEXT, DIM, ACCENT, WARN, BAD, GOOD, PURPLE, BLUE = (
    "#000000", "#141413", "#2b2a27", "#f5f4ed", "#9c988f", "#d97757", "#e8b34b", "#e5675f", "#8fbf7f", "#c9a7e8",
    "#9cb4d8")
STATUS = {"idle": ("Ready", DIM), "dictating": ("Dictating", BLUE), "listening": ("Listening", ACCENT),
          "thinking": ("Thinking", WARN), "working": ("Working", PURPLE), "offline": ("Not running", BAD)}
VOICES = [("Fable", "kokoro:bm_fable"), ("Lewis", "kokoro:bm_lewis"), ("Daniel", "kokoro:bm_daniel"),
          ("George", "kokoro:bm_george"), ("Alan", "piper:alan"),
          ("Northern", "piper:en_GB-northern_english_male-medium"),
          ("Fable + Lewis", "kokoro:bm_fable*0.7+bm_lewis*0.3"),
          ("Fable + Daniel", "kokoro:bm_fable*0.7+bm_daniel*0.3")]
CLAUDE = [("Haiku", "haiku"), ("Sonnet", "sonnet"), ("Opus", "opus"), ("Fable", "fable")]

# Sized for fingers: every control is at least 44 px tall, lists scroll by dragging, nothing needs a popup
QSS = f"""
* {{ color: {TEXT}; font-family: "Inter", "Noto Sans", sans-serif; font-size: 10.5pt; }}
QWidget#root {{ background: {BG}; }}
QScrollArea, QScrollArea > QWidget > QWidget {{ background: transparent; border: none; }}
QFrame#card {{ background: {CARD}; border: 1px solid {LINE}; border-radius: 12px; }}
QFrame#ask {{ background: #2a2110; border: 1px solid {WARN}; border-radius: 12px; }}
QFrame#bar {{ background: {BG}; border-top: 1px solid {LINE}; }}
QLabel#dim {{ color: {DIM}; font-size: 9pt; }}
QLabel#mono {{ color: {DIM}; font-family: "JetBrains Mono", "Noto Sans Mono", monospace; font-size: 8pt; }}
QLabel#h {{ color: {DIM}; font-size: 8.5pt; font-weight: 600; letter-spacing: 1px; }}
QLabel#sec {{ color: {ACCENT}; font-size: 9pt; font-weight: 700; letter-spacing: 1px; padding-top: 8px; }}
QLabel#big {{ font-size: 12.5pt; }}
QLabel#status {{ font-size: 12.5pt; font-weight: 600; }}
QPushButton {{ background: {CARD}; border: 1px solid {LINE}; border-radius: 10px; padding: 6px 10px;
              min-height: 32px; }}
QPushButton:pressed {{ background: {ACCENT}; color: #1f1e1d; border-color: {ACCENT}; }}
QPushButton#tab {{ border: none; background: transparent; color: {DIM}; padding: 0; font-size: 10pt;
                  font-weight: 600; min-height: 52px; border-radius: 0; border-top: 3px solid transparent; }}
QPushButton#tab:pressed {{ background: {CARD}; color: {TEXT}; }}
QPushButton#tab:checked {{ color: {ACCENT}; border-top: 3px solid {ACCENT}; }}
QPushButton#yes {{ background: {ACCENT}; color: #1f1e1d; border-color: {ACCENT}; font-weight: 700;
                  font-size: 12pt; min-height: 46px; }}
QPushButton#no {{ font-weight: 700; font-size: 12pt; min-height: 46px; }}
QPushButton#chip {{ padding: 4px 6px; }}
QPushButton#chip:checked {{ border-color: {ACCENT}; color: {ACCENT}; background: #1f1410; }}
QPushButton#danger {{ color: {BAD}; padding: 4px 12px; min-width: 44px; }}
QLineEdit {{ background: {CARD}; border: 1px solid {LINE}; border-radius: 10px; padding: 6px 10px;
            min-height: 32px; }}
QLineEdit:focus {{ border-color: {ACCENT}; }}
QScrollBar:vertical {{ width: 4px; background: transparent; }}
QScrollBar::handle:vertical {{ background: {LINE}; border-radius: 2px; min-height: 30px; }}
QScrollBar::add-line, QScrollBar::sub-line {{ height: 0; }}
"""


LONG = re.compile(r"\S{24,}")


def soften(text, rich=False):
    """Give long unbroken strings (URLs, paths, 'OSOSOS…') places to wrap, so no label is wider than the panel."""
    def brk(m):
        w = m.group()
        return re.sub(r"([/\\._\-=&?,:]|(?<=[^\s/]{16}))", "\\1\u200b", w) if len(w) >= 24 else w
    if not text:
        return text
    if rich:                                         # only the text between tags
        return re.sub(r"(^|>)([^<]+)", lambda m: m.group(1) + LONG.sub(brk, m.group(2)), text)
    return LONG.sub(brk, text)


class Label(QLabel):
    def setText(self, text):
        super().setText(soften(text, self.textFormat() == Qt.RichText) if self.wordWrap() else text)


def label(text="", name=None, wrap=True, rich=False):
    l = Label()
    l.setWordWrap(wrap)
    l.setTextInteractionFlags(Qt.NoTextInteraction)
    if rich:
        l.setTextFormat(Qt.RichText)
    else:
        l.setTextFormat(Qt.PlainText)
    if name:
        l.setObjectName(name)
    l.setText(text)
    return l


def esc(s):
    return str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def card(name="card"):
    f = QFrame()
    f.setObjectName(name)
    lay = QVBoxLayout(f)
    lay.setContentsMargins(12, 9, 12, 9)
    lay.setSpacing(4)
    return f, lay


class VScroll(QScrollArea):
    """Scrolls up and down only: the content is always exactly as wide as the panel, so a finger can never drag it
    sideways (long text would make it wider and the touch scroller would move it left and right)."""
    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        if self.widget():
            self.widget().setFixedWidth(self.viewport().width())

    def scrollContentsBy(self, dx, dy):
        super().scrollContentsBy(0, dy)
        if self.horizontalScrollBar().value():
            self.horizontalScrollBar().setValue(0)


def scroller():
    inner = QWidget()
    lay = QVBoxLayout(inner)
    lay.setContentsMargins(8, 8, 8, 8)
    lay.setSpacing(6)
    lay.addStretch(1)
    sa = VScroll()
    sa.setWidgetResizable(True)
    sa.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
    sa.setWidget(inner)
    # drag anywhere with a finger to scroll, with a flick carrying on; a tap still reaches the buttons
    QScroller.grabGesture(sa.viewport(), QScroller.TouchGesture)
    sc = QScroller.scroller(sa.viewport())
    pr = sc.scrollerProperties()
    pr.setScrollMetric(QScrollerProperties.HorizontalOvershootPolicy, QScrollerProperties.OvershootAlwaysOff)
    pr.setScrollMetric(QScrollerProperties.DragStartDistance, 0.004)
    sc.setScrollerProperties(pr)
    return sa, lay


def clear(lay, keep_stretch=True):
    while lay.count() > (1 if keep_stretch else 0):
        it = lay.takeAt(0)
        w = it.widget()
        if w:
            w.deleteLater()
        elif it.layout():
            clear(it.layout(), keep_stretch=False)


def add(lay, w):
    """Put a widget or layout above the stretch at the end of a page."""
    (lay.insertWidget if isinstance(w, QWidget) else lay.insertLayout)(lay.count() - 1, w)
    return w


class Chips(QWidget):
    """A grid of big buttons where one is picked: a drop-down list without the tiny pop-up."""

    def __init__(self, options, per_row, on_pick):
        super().__init__()
        self.grid = QGridLayout(self)
        self.grid.setContentsMargins(0, 0, 0, 0)
        self.grid.setSpacing(6)
        self.per_row, self.on_pick, self.buttons = per_row, on_pick, {}
        for text, value in options:
            self.add(text, value)

    def add(self, text, value):
        b = QPushButton(text)
        b.setObjectName("chip")
        b.setCheckable(True)
        b.clicked.connect(lambda _=False, v=value: (self.pick(v), self.on_pick(v)))
        n = len(self.buttons)
        self.grid.addWidget(b, n // self.per_row, n % self.per_row)
        self.buttons[value] = b

    def pick(self, value):
        if value is not None and not isinstance(value, (dict, list)) and value not in self.buttons:
            self.add(str(value)[:18], value)
        for v, b in self.buttons.items():
            b.setChecked(v == value)


class Stepper(QWidget):
    """[ − ]  value  [ + ] for a number."""

    def __init__(self, lo, hi, step, on_change, unit=""):
        super().__init__()
        self.lo, self.hi, self.step, self.on_change, self.unit, self.value = lo, hi, step, on_change, unit, lo
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(6)
        minus, plus = QPushButton("−"), QPushButton("+")
        self.text = label("", "big", wrap=False)
        self.text.setAlignment(Qt.AlignCenter)
        for b, d in ((minus, -1), (plus, 1)):
            b.setFixedWidth(72)
            b.clicked.connect(lambda _=False, d=d: self.bump(d))
        lay.addWidget(minus)
        lay.addWidget(self.text, 1)
        lay.addWidget(plus)
        self.set(lo)

    def set(self, v):
        try:
            self.value = max(self.lo, min(self.hi, int(v)))
        except (TypeError, ValueError):
            return
        self.text.setText(f"{self.value}{self.unit}")

    def bump(self, d):
        self.set(self.value + d * self.step)
        self.on_change(self.value)


def dot_icon(color, size=64):
    pm = QPixmap(size, size)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    p.setBrush(QColor("#1a1a18"))
    p.setPen(Qt.NoPen)
    p.drawRoundedRect(2, 2, size - 4, size - 4, 14, 14)
    p.setBrush(QColor(color))
    for i, h in enumerate((18, 34, 46, 28, 14)):          # a little waveform
        p.drawRoundedRect(11 + i * 9, (size - h) // 2, 5, h, 2.5, 2.5)
    p.end()
    return QIcon(pm)


def ago(t):
    d = time.time() - t
    if d < 60:
        return "now"
    if d < 3600:
        return f"{int(d // 60)}m"
    if d < 86400:
        return f"{int(d // 3600)}h"
    return time.strftime("%b %-d", time.localtime(t))


def clock(t):
    return time.strftime("%-I:%M %p" if time.time() - t < 86400 else "%b %-d, %-I:%M %p", time.localtime(t))


def trunc(t, n):
    t = " ".join(str(t or "").split())
    return t if len(t) <= n else t[:n - 1].rstrip(" ,.;:") + "…"


def dur(a):
    secs = int((a.get("ended") or time.time()) - a["started"])
    return "<1m" if secs < 60 else f"{secs // 60}m" if secs < 3600 else f"{secs // 3600}h {secs % 3600 // 60}m"


LIVE = ("starting", "running", "waiting")
STATUS_WORD = {"running": "working", "starting": "starting", "waiting": "needs you", "done": "done",
               "failed": "failed", "stopped": "stopped"}


def status_word(a):
    """'done', 'working', … or 'back at 3:15' for a finished agent that comes back by itself."""
    if a.get("back_at") and a["back_at"] > time.time() and a["status"] not in LIVE:
        return "back at " + time.strftime("%-I:%M", time.localtime(a["back_at"]))
    return STATUS_WORD.get(a["status"], a["status"])


def where_text(a, now_only=True):
    w = (a.get("here") if now_only else None) or (a.get("where") or [])[-3:]
    return " + ".join(dict.fromkeys(w)) if w else ""          # 'a + b', never 'a + b + b'


def short(n):
    return f"{n / 1e6:.1f}M" if n >= 1e6 else f"{n / 1e3:.0f}k" if n >= 1000 else str(n)


VIA = {"brain": "the local model thought about it", "matcher": "keyword match (local model was off)",
       "reflex": "instant reflex", "learned": "a phrasing you corrected before", "custom": "one of your commands",
       "answer": "your answer to my question", "typed": "typed", "panel": "a panel button",
       "corrected": "your correction", "question": "sent straight to Claude", "local model": "local model",
       "Haiku": "Claude Haiku", "agent": "agent", "timer": "timer"}
AGENT_COLOR = {"running": PURPLE, "starting": PURPLE, "waiting": WARN, "done": GOOD, "failed": BAD, "stopped": DIM}


class Panel(QWidget):
    def __init__(self):
        super().__init__()
        self.setObjectName("root")
        self.setWindowTitle("Deskhand")
        # Docked (frameless, placed on the touchscreen) only when a touchscreen is set up (setting touch_output);
        # otherwise a normal window you move and size yourself, and the desktop remembers where you put it.
        self.docked = bool(touch_output())
        self.setWindowFlag(Qt.FramelessWindowHint, self.docked)
        self.resize(331, 450)
        self.state = {}
        self.agents = {}
        self.card_refs, self.agent_shape, self.last_touch = {}, None, 0.0
        QApplication.instance().installEventFilter(self)
        self.stop_armed = {}                 # agent id -> when Stop was tapped once
        self.layout_jump = 0.0
        self.sessions = []
        self.usage = None
        self.buf = b""
        self.filter = "all"
        self.opened = None                # key of the activity row that is open

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        head = QWidget()
        hl = QHBoxLayout(head)
        hl.setContentsMargins(14, 6, 8, 2)
        self.dot = label("●", wrap=False)
        col = QVBoxLayout()
        col.setSpacing(0)
        self.status = label("Connecting…", "status", wrap=False)
        self.hint = label("", "dim", wrap=False)
        col.addWidget(self.status)
        col.addWidget(self.hint)
        self.voice_btn = QPushButton("🔊")
        self.voice_btn.setFixedSize(56, 44)
        self.voice_btn.clicked.connect(self.toggle_voice)
        hl.addWidget(self.dot)
        hl.addLayout(col, 1)
        hl.addWidget(self.voice_btn)
        from PySide6.QtWidgets import QSizePolicy
        for w in (self.status, self.hint):   # let the texts give way, never widen the panel
            w.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.voice_btn.setFixedSize(46, 44)
        hide = QPushButton("✕")           # comes back from the tray icon, "show the panel", or when it asks something
        hide.setFixedSize(44, 44)
        hide.setToolTip("Hide the panel")
        hide.clicked.connect(self.hide)
        hl.addWidget(hide)
        root.addWidget(head)

        self.stack = QStackedWidget()
        root.addWidget(self.stack, 1)
        self.pages, self.areas = {}, {}
        for key in ("now", "activity", "desk", "settings"):
            sa, lay = scroller()
            self.pages[key], self.areas[key] = lay, sa
            self.stack.addWidget(sa)

        # a fixed strip above the tabs: quick buttons on Now, a type-a-request box on Activity
        self.quick = QWidget()
        ql = QHBoxLayout(self.quick)
        ql.setContentsMargins(8, 4, 8, 6)
        ql.setSpacing(6)
        for text, msg in (("Quiet", {"op": "hush"}),
                          ("Undo", {"op": "command", "text": "undo that", "via": "typed"}),
                          ("Mic", {"op": "tool", "name": "mute", "args": {"target": "Mic", "state": "toggle"}}),
                          ("Reset audio", {"op": "tool", "name": "audio_default", "args": {"action": "restore"}})):
            b = QPushButton(text)
            b.clicked.connect(lambda _=False, m=msg: self.send(m))
            ql.addWidget(b, 3 if len(text) > 6 else 2)
        root.addWidget(self.quick)
        self.cmd = QLineEdit()
        self.cmd.setPlaceholderText("Type a request and press Enter…")
        self.cmd.returnPressed.connect(lambda: (self.send({"op": "command", "text": self.cmd.text(), "via": "typed"}),
                                                self.cmd.clear()))
        self.cmd_row = QWidget()
        cl = QHBoxLayout(self.cmd_row)
        cl.setContentsMargins(8, 4, 8, 6)
        cl.addWidget(self.cmd)
        self.cmd_row.hide()
        root.addWidget(self.cmd_row)

        bar = QFrame()
        bar.setObjectName("bar")
        tl = QHBoxLayout(bar)
        tl.setContentsMargins(0, 0, 0, 0)
        tl.setSpacing(0)
        self.tabs = {}
        for key, text in (("now", "Now"), ("activity", "Activity"), ("desk", "Desk"), ("settings", "Settings")):
            b = QPushButton(text)
            b.setObjectName("tab")
            b.setCheckable(True)
            b.clicked.connect(lambda _=False, k=key: self.show_tab(k))
            tl.addWidget(b, 1)
            self.tabs[key] = b
        root.addWidget(bar)
        self.tabs["now"].setChecked(True)

        self.build_now()
        self.build_desk()
        self.build_settings()

        self.sock = QLocalSocket(self)
        self.sock.readyRead.connect(self.on_data)
        self.sock.disconnected.connect(self.on_gone)
        self.sock.errorOccurred.connect(lambda _e: self.on_gone())
        self.retry = QTimer(self)
        self.retry.setInterval(2000)
        self.retry.timeout.connect(self.connect_daemon)
        self.retry.start()
        self.tick = QTimer(self)
        self.tick.setInterval(1000)
        self.tick.timeout.connect(self.draw_timers)
        self.tick.start()
        self.connect_daemon()
        # go dark while the screens are blanked (it would otherwise stay lit on top of the black)
        self.blank_hidden = False
        self.blank_tick = QTimer(self)
        self.blank_tick.setInterval(3000)
        self.blank_tick.timeout.connect(self.check_blank)
        self.blank_tick.start()

        # docked: follow the touchscreen when screens come and go
        if self.docked:
            for sig in (QApplication.instance().screenAdded, QApplication.instance().screenRemoved):
                sig.connect(lambda *_: QTimer.singleShot(1500, self.place))

        self.tray = QSystemTrayIcon(dot_icon(ACCENT), self)
        menu = QMenu()
        for text, fn in (("Show / hide panel", self.toggle), ("Stop talking", lambda: self.send({"op": "hush"})),
                         ("Quit panel", QApplication.quit)):
            a = QAction(text, self)
            a.triggered.connect(fn)
            menu.addAction(a)
        self.tray.setContextMenu(menu)
        self.tray.setToolTip("Deskhand")
        self.tray.activated.connect(lambda r: self.toggle() if r == QSystemTrayIcon.Trigger else None)
        self.tray.show()

    # ---------------------------------------------------------------- plumbing
    def check_blank(self):
        try:
            blanked = subprocess.run(["systemctl", "--user", "is-active", "--quiet", *blank_units()],
                                     timeout=1).returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            return
        if blanked and self.isVisible():
            self.blank_hidden = True
            self.hide()
        elif not blanked and self.blank_hidden:
            self.blank_hidden = False
            self.show()

    def place(self):
        """Docked only: put the panel in the top-right corner of the touchscreen (setting touch_output). When that
        screen isn't there (e.g. a remote session), the window stays where it is. Not docked: never moved."""
        if not self.docked:
            return
        js = ('var p = null; workspace.windowList().forEach(function (w) { '
              'if (w.resourceClass == "deskhand-panel" && w.normalWindow) p = w; }); '
              'if (p) { var t = null; workspace.screens.forEach(function (o) { if (o.name == "%s") t = o; }); '
              'if (t) p.frameGeometry = {x: t.geometry.x + t.geometry.width - 331, y: t.geometry.y, width: 331, '
              'height: Math.min(450, t.geometry.height)}; }') % touch_output().replace('"', '')
        try:
            path = os.path.join(os.environ.get("XDG_RUNTIME_DIR", "/tmp"), "deskhand", "panel-place.js")
            with open(path, "w") as f:
                f.write(js)
            subprocess.Popen(["sh", "-c",
                              'n=vc-panel-place; qdbus6 org.kde.KWin /Scripting org.kde.kwin.Scripting.unloadScript $n; '
                              'id=$(qdbus6 org.kde.KWin /Scripting org.kde.kwin.Scripting.loadScript "$0" $n) && '
                              'qdbus6 org.kde.KWin /Scripting/Script$id org.kde.kwin.Script.run; sleep 0.5; '
                              'qdbus6 org.kde.KWin /Scripting org.kde.kwin.Scripting.unloadScript $n', path],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError:
            pass

    def showEvent(self, e):
        super().showEvent(e)
        QTimer.singleShot(250, self.place)

    def toggle(self):
        self.setVisible(not self.isVisible())

    def closeEvent(self, e):
        e.ignore()
        self.hide()

    def connect_daemon(self):
        if self.sock.state() == QLocalSocket.UnconnectedState:
            self.sock.connectToServer(SOCK)
            if self.sock.waitForConnected(300):
                self.buf = b""
                self.send({"op": "subscribe"})
                self.send({"op": "sessions"})

    def on_gone(self):
        self.set_status("offline")

    def send(self, msg):
        if self.sock.state() == QLocalSocket.ConnectedState:
            self.sock.write(QByteArray((json.dumps(msg) + "\n").encode()))
            self.sock.flush()

    def on_data(self):
        self.buf += bytes(self.sock.readAll())
        while b"\n" in self.buf:
            line, self.buf = self.buf.split(b"\n", 1)
            try:
                self.on_event(json.loads(line))
            except ValueError:
                pass

    def show_tab(self, key):
        for k, b in self.tabs.items():
            b.setChecked(k == key)
        self.stack.setCurrentIndex(("now", "activity", "desk", "settings").index(key))
        if key == "desk":
            self.draw_desk()
        self.quick.setVisible(key == "now")
        self.cmd_row.setVisible(key == "activity")
        if key == "activity":
            self.send({"op": "sessions"})
            self.send({"op": "usage"})
            self.draw_activity()

    # ---------------------------------------------------------------- events
    def on_event(self, ev):
        e = ev.get("event")
        on_activity = self.tabs["activity"].isChecked()
        if e == "state":
            self.state = ev
            for a in ev.get("agents", []):
                self.agents[a["id"]] = a
            self.set_status(ev.get("status", "idle"))
            self.draw_pending(ev.get("pending"))
            self.draw_agents()
            self.draw_timers()
            self.sync_settings()
            last = next((h for h in reversed(ev.get("history") or []) if not h["heard"].startswith("(")), None)
            if last:
                self.show_entry(last)
            if on_activity:
                self.activity_later()
        elif e == "status":
            self.set_status(ev["status"])
            if ev["status"] in ("listening", "thinking") and ev.get("text"):
                self.heard.setText(ev["text"])
        elif e == "heard":
            self.heard.setText(ev["text"])
            self.reply.setText("…")
            self.reply.setStyleSheet("")
            self.reply_detail.hide()
            self.how.hide()
        elif e in ("say", "note"):
            self.reply.setText(ev["text"])
        elif e == "history":
            self.state.setdefault("history", []).append(ev["entry"])
            self.show_entry(ev["entry"])
            if on_activity:
                self.draw_activity()
        elif e == "pending":
            self.draw_pending(ev.get("pending"))
        elif e == "panel":
            self.setVisible(bool(ev.get("show")))
        elif e == "agent":
            self.agents[ev["agent"]["id"]] = ev["agent"]
            self.draw_agents()
            if on_activity and self.filter in ("all", "agents"):
                self.activity_later()
        elif e == "timers":
            self.state["timers"] = ev["timers"]
            self.draw_timers()
        elif e == "sessions":
            self.sessions = ev["sessions"]
            if on_activity and self.filter == "claude":
                self.draw_activity()
        elif e == "usage":
            self.usage = ev["usage"]
            if on_activity and self.filter == "claude":
                self.draw_activity()

    def set_status(self, st):
        text, color = STATUS.get(st, (st.title(), DIM))
        self.status.setText(text)
        self.dot.setStyleSheet(f"color: {color}; font-size: 13pt;")
        if hasattr(self, "tray"):
            self.tray.setIcon(dot_icon(color if st != "idle" else ACCENT))

    # ---------------------------------------------------------------- now
    def build_now(self):
        now = self.pages["now"]
        self.ask_card, al = card("ask")
        self.ask_text = label("", "big")
        self.ask_detail = label("", "dim")
        row = QHBoxLayout()
        yes, no = QPushButton("Yes"), QPushButton("No")
        yes.setObjectName("yes")
        no.setObjectName("no")
        yes.clicked.connect(lambda: self.tap_ok() and self.send({"op": "confirm", "yes": True}))
        no.clicked.connect(lambda: self.tap_ok() and self.send({"op": "confirm", "yes": False}))
        row.addWidget(yes)
        row.addWidget(no)
        al.addWidget(self.ask_text)
        al.addWidget(self.ask_detail)
        self.ask_yn = QWidget()               # yes/no questions
        self.ask_yn.setLayout(row)
        row.setContentsMargins(0, 0, 0, 0)
        al.addWidget(self.ask_yn)
        self.ask_opts = QWidget()             # an agent's choices: one tap picks; "pick several" = toggles + Send
        self.ask_opts_grid = QGridLayout(self.ask_opts)
        self.ask_opts_grid.setContentsMargins(0, 0, 0, 0)
        self.ask_opts_grid.setSpacing(6)
        self.ask_opt_buttons, self.ask_shape = [], None
        al.addWidget(self.ask_opts)
        self.ask_multi_send = QPushButton("Send")
        self.ask_multi_send.setObjectName("yes")
        self.ask_multi_send.clicked.connect(self.send_picks)
        al.addWidget(self.ask_multi_send)
        self.ask_multi_send.hide()
        row2 = QHBoxLayout()                 # or answer in words: "yes but use the other printer", a code, ...
        self.ask_reply = QLineEdit()
        self.ask_reply.setPlaceholderText("Or type a reply…")
        send = QPushButton("Send")

        def reply():
            t = self.ask_reply.text().strip()
            if t:
                self.send({"op": "confirm", "text": t})
                self.ask_reply.clear()
        self.ask_reply.returnPressed.connect(reply)
        send.clicked.connect(reply)
        row2.addWidget(self.ask_reply, 1)
        row2.addWidget(send)
        al.addLayout(row2)
        self.ask_card.hide()
        # one card for the last exchange: what you said (small), what it said (big)
        c, l = card()
        self.heard = label(f"Hold {KEY} and talk.", "dim")
        self.reply = label("", "big")
        self.reply_detail = label("", "dim")      # kept for older code paths; details live in Activity
        self.how = label("", "dim")
        self.reply_detail.hide()
        self.how.hide()
        l.addWidget(self.heard)
        l.addWidget(self.reply)
        c.mouseReleaseEvent = lambda _e: self.open_row(None, jump="all")
        self.agent_box = QVBoxLayout()
        self.agent_box.setSpacing(6)
        self.timer_box = QVBoxLayout()
        self.timer_box.setSpacing(6)
        for w in (self.ask_card, c, self.agent_box, self.timer_box):
            add(now, w)

    def tap_ok(self):
        """False for a tap that lands just after the panel jumped (it was meant for what used to be there)."""
        return time.time() - getattr(self, "layout_jump", 0) >= 0.8

    def build_desk(self):
        """One card per running desk (each agent gets its own): whose it is, a live picture, show / hide / close."""
        lay = self.pages["desk"]
        add(lay, label("AGENT DESKS", "h"))
        add(lay, label("Each agent gets its own hidden desk with its own browser, so they never touch your screens "
                       "or each other. Show one when a site needs you to sign in.", "dim"))
        self.desk_box = QVBoxLayout()
        self.desk_box.setSpacing(8)
        add(lay, self.desk_box)
        self.desk_cards, self.desk_shape, self.desk_seen, self.desk_turn = {}, None, {}, 0
        self.desk_tick = QTimer(self)
        self.desk_tick.setInterval(1200)
        self.desk_tick.timeout.connect(self.draw_desk)
        self.desk_tick.start()

    @staticmethod
    def desk_files(n):
        run, sfx = os.path.dirname(SOCK), ("" if n == 1 else f"-{n}")
        return os.path.join(run, f"desk-used{sfx}"), os.path.join(run, f"desk-preview{sfx}.png")

    def desks_running(self):
        return [n for n in range(1, 13) if os.path.exists(f"/tmp/.X11-unix/X{76 + n}")]   # up to 12 desks

    def desk_owner(self, n):
        return next((a for a in sorted(self.agents.values(), key=lambda a: -a["started"])
                     if a["status"] in LIVE and (a.get("desk") or 1) == n), None)

    def draw_desk(self):
        if not self.tabs["desk"].isChecked() or not self.isVisible():
            return
        running = self.desks_running()
        owners = {n: self.desk_owner(n) for n in running}
        shape = tuple((n, o["id"] if o else None, o["status"] if o else None) for n, o in owners.items())
        if shape != self.desk_shape:               # which desks / whose: rebuild the cards (rarely)
            self.desk_shape = shape
            clear(self.desk_box, keep_stretch=False)
            self.desk_cards = {}
            if not running:
                c, l = card()
                l.addWidget(label("No desks are running.", "big"))
                l.addWidget(label("Each working agent gets one: it shows everything the agent does (browser, "
                                  "commands, servers and VMs) and closes 2 minutes after the agent is done.", "dim"))
                self.desk_box.addWidget(c)
            for n in running:
                o = owners[n]
                c, l = card()
                top = QHBoxLayout()
                top.addWidget(label(f"<b>Desk {n}</b>", rich=True), 1)
                when = label("", "dim", wrap=False)
                top.addWidget(when, 0, Qt.AlignTop)
                l.addLayout(top)
                if o:
                    color = AGENT_COLOR.get(o["status"], DIM)
                    l.addWidget(label(f"<span style='color:{color}'>●</span> {esc(trunc(o['title'], 60))}"
                                      + (f" <span style='color:{WARN}'>· needs you</span>" if o["status"] == "waiting"
                                         else ""), rich=True))
                else:
                    l.addWidget(label("No agent is using it now.", "dim"))
                pic = QLabel()
                pic.setAlignment(Qt.AlignCenter)
                pic.setMinimumHeight(120)
                pic.setStyleSheet(f"background: #0d0d0c; border-radius: 8px;")
                l.addWidget(pic)
                steps = label("", "mono")             # its latest steps, readable (the picture is small)
                steps.setVisible(False)
                l.addWidget(steps)
                row = QHBoxLayout()
                row.setSpacing(6)
                for text, st in (("Show", "show"), ("Hide", "hide"), ("Close", "stop")):
                    b = QPushButton(text)
                    if st == "stop":
                        b.setObjectName("danger")
                    b.clicked.connect(lambda _=False, s_=st, n_=n: self.tap_ok() and self.send(
                        {"op": "tool", "name": "agent_desk", "args": {"state": s_, "desk": n_}}))
                    row.addWidget(b, 1)
                l.addLayout(row)
                if o:
                    c.mouseReleaseEvent = lambda _e, i=o["id"]: self.open_row(f"a{i}", jump="agents")
                self.desk_box.addWidget(c)
                self.desk_cards[n] = (when, pic, steps)
        if not running:
            return
        # refresh one desk's picture per tick, in turn (each refresh is a small screenshot of that desk)
        self.desk_turn = (self.desk_turn + 1) % len(running)
        n = running[self.desk_turn]
        subprocess.Popen([os.path.join(ROOT_BIN, "vc-desk"), "preview"], stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=dict(os.environ, VC_DESK=str(n)))
        for n, (when, pic, steps) in self.desk_cards.items():
            used, path = self.desk_files(n)
            o = owners.get(n)
            last = [trunc(x, 70) for x in (o.get("log") or [])[-4:]] if o else []
            steps.setText("\n".join(last))
            steps.setVisible(bool(last))
            try:
                ago = time.time() - os.path.getmtime(used)
                when.setText("in use now" if ago < 60 else f"used {int(ago // 60)} min ago")
            except OSError:
                when.setText("")
            try:
                m = os.path.getmtime(path)
            except OSError:
                m = 0
            if m and m != self.desk_seen.get(n):
                self.desk_seen[n] = m
                pm = QPixmap(path)
                if not pm.isNull():
                    img = pm.toImage()
                    blank = all(img.pixel(x * img.width() // 7, y * img.height() // 7) & 0xFFFFFF == 0
                                for x in range(1, 7) for y in range(1, 7))
                    if blank:
                        pic.setPixmap(QPixmap())
                        pic.setText("Nothing open on it")
                        pic.setStyleSheet(f"background: #0d0d0c; border-radius: 8px; color: {DIM};")
                    else:
                        pic.setText("")
                        pic.setPixmap(pm.scaledToWidth(min(290, self.width() - 40), Qt.SmoothTransformation))

    def show_entry(self, h):
        if h["heard"].startswith("(agent finished)") or h["tool"] in ("agent_done",):
            return                            # finished agents show in the agent list, not as the last exchange
        if not h["heard"].startswith("("):
            self.heard.setText("You: " + trunc(h["heard"], 140))
        self.reply.setText(trunc(h.get("say") or ("Done" if h.get("ok") else "That didn't work"), 260))
        self.reply.setStyleSheet("" if h.get("ok") else f"color: {BAD};")

    def draw_options(self, p):
        """Yes/No for a permission question; the agent's choices as big buttons otherwise; nothing but the reply
        box for an open question."""
        qkind, opts = p.get("qkind") or "yesno", list(p.get("options") or [])
        shape = (p.get("kind"), qkind, tuple(opts), p.get("question"))
        self.ask_yn.setVisible(qkind == "yesno")
        self.ask_reply.setPlaceholderText({"yesno": "Or type a reply…", "text": "Type your answer…"}.get(
            qkind, "Or type your own answer…"))
        if shape == self.ask_shape:
            return
        self.ask_shape = shape
        for b in self.ask_opt_buttons:
            b.setParent(None)
            b.deleteLater()
        self.ask_opt_buttons = []
        multi = qkind == "multi"
        per_row = 1 if any(len(o) > 16 for o in opts) else 2
        for i, o in enumerate(opts):
            b = QPushButton(trunc(o, 44))
            b.setToolTip(o)
            b.setObjectName("chip" if multi else "no")
            b.setMinimumHeight(46)
            if multi:
                b.setCheckable(True)
                b.toggled.connect(lambda _on: self.ask_multi_send.setText(
                    f"Send ({sum(x.isChecked() for x in self.ask_opt_buttons)})"))
            else:
                b.clicked.connect(lambda _=False, v=o: self.tap_ok() and self.send({"op": "confirm", "picks": [v]}))
            b.setProperty("opt", o)
            self.ask_opts_grid.addWidget(b, i // per_row, i % per_row)
            self.ask_opt_buttons.append(b)
        self.ask_opts.setVisible(bool(opts))
        self.ask_multi_send.setVisible(multi)
        self.ask_multi_send.setText("Send (0)")

    def send_picks(self):
        if not self.tap_ok():
            return
        picks = [b.property("opt") for b in self.ask_opt_buttons if b.isChecked()]
        if picks:
            self.send({"op": "confirm", "picks": picks})

    def draw_pending(self, p):
        if bool(p) != self.ask_card.isVisible():
            self.layout_jump = time.time()      # everything below moved: a tap now may land on the wrong button
        if not p:
            self.ask_card.hide()
            self.ask_shape = None
            return
        self.draw_options(p)
        open_q = (p.get("qkind") or "yesno") != "yesno" and p.get("question")
        self.ask_text.setText(trunc(p["question"] if open_q else p["say"], 200))   # the choices are the buttons
        self.ask_detail.setText(trunc(p.get("detail", "").split("\n")[0], 90))   # which agent; the rest is in Activity
        self.ask_card.show()
        self.show_tab("now")
        self.areas["now"].verticalScrollBar().setValue(0)
        self.show()

    def stop_agent(self, aid, btn, text):
        """Stopping an agent kills its work: it takes two taps, and never a tap right after the panel jumped
        (tapping No on a question can hide the card, and the next tap would land on Stop and kill an agent)."""
        now = time.time()
        if now - getattr(self, "layout_jump", 0) < 0.8:
            return
        if self.stop_armed.get(aid, 0) > now - 3:
            self.stop_armed.pop(aid, None)
            self.send({"op": "agent_stop", "id": aid, "via": "panel"})
            return
        self.stop_armed[aid] = now
        try:
            btn.setText("Tap again to stop")
            QTimer.singleShot(3000, lambda: btn.setText(text) if shiboken6.isValid(btn) else None)
        except RuntimeError:
            pass

    def agent_buttons(self, a, lay, big=False):
        row = QHBoxLayout()
        row.setSpacing(6)
        w = QPushButton("Watch live")
        w.clicked.connect(lambda _=False, i=a["id"]: self.tap_ok() and self.send({"op": "agent_watch", "id": i}))
        row.addWidget(w, 1)
        if a["status"] in LIVE:
            text = "Stop this agent" if big else "Stop"
            b = QPushButton("Tap again to stop" if self.stop_armed.get(a["id"], 0) > time.time() - 3 else text)
            b.setObjectName("danger")
            b.clicked.connect(lambda _=False, i=a["id"], btn=b, t=text: self.stop_agent(i, btn, t))
            row.addWidget(b, 1)
        lay.addLayout(row)

    def agent_card(self, a):
        c, l = card()
        color = AGENT_COLOR.get(a["status"], DIM)
        top = QHBoxLayout()
        t = label(f"<span style='color:{color}'>●</span> <b>{esc(trunc(a['title'], 34))}</b>", rich=True)
        top.addWidget(t, 1)
        d = label(dur(a), "dim", wrap=False)
        top.addWidget(d, 0, Qt.AlignTop)
        l.addLayout(top)
        info = label(self.card_info(a), "dim")
        l.addWidget(info)
        if a["status"] == "waiting" and a.get("ask"):
            l.addWidget(label(f"<span style='color:{WARN}'>Asks: {esc(trunc(a['ask'].get('what'), 140))}</span>",
                              rich=True))
            latest = None
        else:
            latest = label(self.card_latest(a))
            l.addWidget(latest)
        self.card_refs[a["id"]] = (d, info, latest)
        self.agent_buttons(a, l)
        c.mouseReleaseEvent = lambda _e, i=a["id"]: self.open_row(f"a{i}", jump="agents")
        return c

    def draw_hint(self):
        """Under the status: what the agents are doing, else how to talk."""
        live = [a for a in self.agents.values() if a["status"] in LIVE]
        wait = sum(a["status"] == "waiting" for a in live)
        if live:
            text = f"{len(live) - wait} agent{'s' if len(live) - wait != 1 else ''} working" if len(live) > wait else ""
            if wait:
                text += (" · " if text else "") + f"{wait} need{'s' if wait == 1 else ''} you"
        else:
            text = getattr(self, "hint_default", f"Hold {KEY} to talk")
        if self.hint.text() != text:
            self.hint.setText(text)
            self.hint.setStyleSheet(f"color: {WARN};" if live and wait else "")

    @staticmethod
    def card_info(a):
        info = [(a.get("model", "").title() + (f" {a['effort']}" if a.get("effort") else "")),
                status_word(a)]
        here = where_text(a)
        if here:
            info.append("on " + here)
        return " · ".join(x for x in info if x)

    @staticmethod
    def card_latest(a):
        latest = (a.get("updates") or [[0, ""]])[-1][1] or next(
            (x for x in reversed(a.get("log") or []) if not x.startswith("▸")), "") or (a.get("log") or ["…"])[-1]
        return trunc(latest, 105)

    def draw_agents(self):
        ags = sorted(self.agents.values(), key=lambda a: -a["started"])
        live = [a for a in ags if a["status"] in LIVE]
        done = [a for a in ags if a["status"] not in LIVE and time.time() - (a.get("ended") or 0) < 900
                and not a["title"].startswith("Check-in:")][:2]        # check-ins speak; they need no card
        self.draw_hint()
        # Only rebuild the cards when the list itself changes. A new step only changes some text: change it in
        # place. (Rebuilding on every step made the panel flicker and jump, and a tap could land on a card that
        # had just been replaced.)
        shape = tuple((a["id"], a["status"], a["title"], str((a.get("ask") or {}).get("what"))) for a in live) + \
            tuple((a["id"], a["status"], a["title"]) for a in done)
        if shape == getattr(self, "agent_shape", None):
            for a in live:
                refs = self.card_refs.get(a["id"])
                if not refs:
                    continue
                d, info, latest = refs
                for w, text in ((d, dur(a)), (info, self.card_info(a)), (latest, latest and self.card_latest(a))):
                    if w is not None and shiboken6.isValid(w) and w.text() != text:
                        w.setText(text)
            return
        self.agent_shape = shape
        self.card_refs = {}
        clear(self.agent_box, keep_stretch=False)
        if live:
            n_wait = sum(a["status"] == "waiting" for a in live)
            head = f"AGENTS · {len(live) - n_wait} working" + (f" · {n_wait} need you" if n_wait else "")
            self.agent_box.addWidget(label(head, "h"))
            for a in sorted(live, key=lambda a: (a["status"] != "waiting", -a["started"])):
                self.agent_box.addWidget(self.agent_card(a))
        if done:
            self.agent_box.addWidget(label("JUST FINISHED", "h"))
            for a in done:
                mark = {"done": f"<span style='color:{GOOD}'>✓</span>", "failed": f"<span style='color:{BAD}'>✕</span>"}.get(
                    a["status"], f"<span style='color:{DIM}'>■</span>")
                c, l = card()
                l.addWidget(label(f"{mark} <b>{esc(trunc(a['title'], 36))}</b>", rich=True))
                l.addWidget(label(trunc(a.get("spoken") or a["status"], 80), "dim"))
                c.mouseReleaseEvent = lambda _e, i=a["id"]: self.open_row(f"a{i}", jump="agents")
                self.agent_box.addWidget(c)

    def draw_timers(self):
        ts = self.state.get("timers") or []
        if self.timer_box.count() != len(ts):
            clear(self.timer_box, keep_stretch=False)
            for _ in ts:
                c, l = card()
                l.addWidget(label("", "big"))
                self.timer_box.addWidget(c)
        for i, t in enumerate(sorted(ts, key=lambda t: t["due"])):
            left = max(0, int(t["due"] - time.time()))
            txt = f"⏱ {left // 3600:d}:{left % 3600 // 60:02d}:{left % 60:02d}" if left >= 3600 else \
                f"⏱ {left // 60:d}:{left % 60:02d}"
            w = self.timer_box.itemAt(i).widget()
            w.findChild(QLabel).setText(txt + (f"  {t['label']}" if t["label"] else ""))

    # ---------------------------------------------------------------- activity: requests + agents + Claude
    def open_row(self, key, jump=None):
        self.opened = None if self.opened == key and not jump else key
        if jump:
            self.filter = jump
            self.show_tab("activity")
        else:
            self.draw_activity()

    def activity_later(self):
        """Redraw Activity because something changed in the background: at most every 5 s, and not while the user is
        touching, scrolling or typing (a redraw under their finger moved what they were about to tap)."""
        if getattr(self, "activity_due", False):
            return
        self.activity_due = True

        def go():
            busy = time.time() - self.last_touch < 4 or self.cmd.hasFocus() or \
                QScroller.scroller(self.areas["activity"].viewport()).state() != QScroller.Inactive
            if busy:
                QTimer.singleShot(1500, go)
                return
            self.activity_due = False
            if self.tabs["activity"].isChecked():
                self.draw_activity()
        QTimer.singleShot(5000 if time.time() - getattr(self, "activity_drawn", 0) < 5 else 300, go)

    def eventFilter(self, obj, ev):
        if ev.type() in (QEvent.MouseButtonPress, QEvent.TouchBegin, QEvent.Wheel):
            self.last_touch = time.time()
        return False

    def set_filter(self, f):
        self.filter, self.opened = f, None
        if f == "claude":
            self.send({"op": "usage"})
            self.send({"op": "sessions"})
        self.draw_activity()
        self.areas["activity"].verticalScrollBar().setValue(0)

    def draw_activity(self):
        self.activity_drawn = time.time()
        lay = self.pages["activity"]
        bar = self.areas["activity"].verticalScrollBar()
        keep = bar.value()
        clear(lay)
        chips = Chips([("All", "all"), ("You", "said"), ("Agents", "agents"), ("Claude", "claude")], 4,
                      self.set_filter)
        chips.pick(self.filter)
        add(lay, chips)
        hist = self.state.get("history") or []
        rows = []

        def noise(h):                          # button presses, timers, panel taps: not worth a row
            return h["heard"].startswith("(") or h["tool"] in ("agent_done", "confirm") and h["heard"] == "(button)"
        if self.filter in ("all", "said"):
            rows += [(h["t"], self.row_said, h) for h in hist[-80:] if not noise(h)
                     and not (self.filter == "all" and (h["tool"] == "agent" or re.match(
                         r"Agent [0-9a-f]{6} \(", h.get("detail") or "")))]     # the agent's own row says it
        if self.filter in ("all", "agents"):
            rows += [(a["started"] if a["status"] not in LIVE else 9e12, self.row_agent, a) for a in self.agents.values()]
        if self.filter == "claude":
            add(lay, self.usage_card())
            rows += [(s["mtime"], self.row_session, s) for s in self.sessions[:30]]
        rows.sort(key=lambda r: -r[0])
        section = None
        today = time.strftime("%Y%m%d")
        yday = time.strftime("%Y%m%d", time.localtime(time.time() - 86400))
        for t, fn, x in rows[:70]:
            if t >= 9e12:
                sec = "RUNNING"
            else:
                d = time.strftime("%Y%m%d", time.localtime(t))
                sec = ("LAST HOUR" if time.time() - t < 3600 else "TODAY") if d == today else \
                    "YESTERDAY" if d == yday else "EARLIER"
            if sec != section:
                section = sec
                add(lay, label(sec, "h"))
            add(lay, fn(x))
        if not rows:
            add(lay, label("Nothing here yet.", "dim"))
        if self.filter == "agents":
            b = QPushButton("Open the full agent log file")
            b.clicked.connect(lambda: self.send({"op": "open_log", "which": "agents"}))
            add(lay, b)
        QTimer.singleShot(0, lambda: bar.setValue(keep))

    def usage_card(self):
        c, l = card()
        l.addWidget(label("CLAUDE USAGE", "h"))
        u = self.usage
        if not u:
            l.addWidget(label("Adding it up…", "dim"))
            return c
        lim = u.get("limits") or {}
        for r in lim.get("rows") or []:          # plan limits, from Claude Code's own /usage
            col = GOOD if r["used"] < 60 else WARN if r["used"] < 85 else BAD
            n = round(r["used"] * 12 / 100)
            l.addWidget(label(f"<b>{esc(r['name'])}</b>: <span style='color:{col}'>{r['used']}% used</span> · "
                              f"<b>{r['left']}% left</b>", rich=True))
            l.addWidget(label(f"<span style='color:{col}'>{'█' * n}</span><span style='color:{LINE}'>{'█' * (12 - n)}"
                              f"</span>" + (f"  <span style='color:{DIM}'>resets {esc(r['resets'])}</span>"
                                            if r.get("resets") else ""), rich=True))
        if lim.get("warning"):
            m = re.search(r"between (\S+) and (\S+)", lim["warning"])
            when = f"between {m.group(1)[5:]} and {m.group(2)[5:]}" if m else "soon"
            l.addWidget(label(f"<span style='color:{WARN}'>⚠ This PC's Claude sign-in ends {when}. Run "
                              f"<b>claude auth login</b> before then, or agents and questions stop working.</span>",
                              rich=True))
        if lim.get("rows"):
            l.addWidget(label("ON THIS PC", "h"))
        t, w, vt, vw = u["today"], u["week"], u["voice_today"], u["voice_week"]
        l.addWidget(label(f"Today: {t['messages']} replies · {short(t['out'])} tokens written", "big"))
        l.addWidget(label(f"{u['sessions_today']} sessions today · {short(t['in'] + t['cache_write'])} new tokens read · "
                          f"{short(t['cache_read'])} from cache", "dim"))
        l.addWidget(label(f"Last 7 days: {w['messages']} replies · {short(w['out'])} written · "
                          f"{short(w['in'] + w['cache_write'])} new read", "dim"))
        l.addWidget(label(f"This assistant: {vt['messages']} replies today ({short(vt['out'])} written), "
                          f"{vw['messages']} in 7 days", "dim"))
        if u.get("models"):
            l.addWidget(label("Today by model: " + " · ".join(f"{k} {short(v)}" for k, v in list(u["models"].items())[:4]),
                              "dim"))
        l.addWidget(label("Limits from Claude Code's /usage (whole account); the rest is counted from the session "
                          "files on this PC.", "dim"))
        return c

    def row_said(self, h):
        key = f"h{h['id']}"
        c, l = card()
        mark = "" if h["ok"] else f"<span style='color:{BAD}'>✕ </span>"
        top = QHBoxLayout()
        top.addWidget(label(f"{mark}<b>{esc(trunc(h['heard'], 90 if self.opened != key else 2000))}</b>", rich=True), 1)
        top.addWidget(label(clock(h["t"]).split(",")[-1].strip(), "dim", wrap=False), 0, Qt.AlignTop)
        l.addLayout(top)
        say = h.get("say") or ("Done" if h["ok"] else "That didn't work")
        l.addWidget(label(say if self.opened == key else trunc(say, 130), "dim"))
        if self.opened == key:
            if h.get("detail"):
                l.addWidget(label("DETAILS", "h"))
                l.addWidget(label(h["detail"][:1500], "dim"))
            how = h.get("how") or {}
            lines = [f"Understood by: {how.get('by') or VIA.get(h['via'], h['via'])}"
                     + (f" in {how.get('ms', 0) / 1000:.1f} s" if how.get("ms") else "")]
            if how.get("think"):
                lines.append(f"It thought: {how['think']}")
            l.addWidget(label("\n".join(lines), "dim"))
            steps = how.get("steps") or [f"{h['tool']} {json.dumps(h.get('args') or {})}"]
            l.addWidget(label("\n".join(f"▸ {s}" for s in steps)[:900], "mono"))
            if not h["heard"].startswith("("):
                fix = QLineEdit()
                fix.setPlaceholderText("Wrong? Type what it should have done…")
                fix.returnPressed.connect(lambda f=fix, i=h["id"]: (self.send({"op": "wrong", "id": i,
                                                                             "correct": f.text()}), f.clear()))
                l.addWidget(fix)
                again = QPushButton("Run it again")
                again.clicked.connect(lambda _=False, t=h["heard"]: self.send(
                    {"op": "command", "text": t, "via": "typed"}))
                l.addWidget(again)
        c.mouseReleaseEvent = lambda _e, k=key: self.open_row(k)
        return c

    def row_agent(self, a):
        key = f"a{a['id']}"
        if self.opened != key:
            c = self.agent_card(a) if a["status"] in LIVE else None
            if c is None:
                c, l = card()
                color = AGENT_COLOR.get(a["status"], DIM)
                top = QHBoxLayout()
                top.addWidget(label(f"<span style='color:{color}'>●</span> <b>{esc(trunc(a['title'], 46))}</b>",
                                    rich=True), 1)
                top.addWidget(label(f"{status_word(a)} · {dur(a)}", "dim", wrap=False),
                              0, Qt.AlignTop)
                l.addLayout(top)
                l.addWidget(label(trunc(a.get("spoken") or a.get("report") or "", 140), "dim"))
            c.mouseReleaseEvent = lambda _e, k=key: self.open_row(k)
            return c
        c, l = card()
        color = AGENT_COLOR.get(a["status"], DIM)
        l.addWidget(label(f"<span style='color:{color}'>●</span> <b>{esc(a['title'])}</b>", rich=True))
        l.addWidget(label(f"{a.get('model', '').title()}{(' ' + a['effort']) if a.get('effort') else ''} · {status_word(a)} · {dur(a)} · "
                          f"started {clock(a['started'])}", "dim"))
        if a.get("where"):
            l.addWidget(label("Worked on: " + ", ".join(a["where"]), "dim"))
        self.agent_buttons(a, l, big=True)
        tell = QLineEdit()
        tell.setPlaceholderText("Tell it something…" if a["status"] in LIVE else "Tell it to carry on with…")
        tell.returnPressed.connect(lambda f=tell, i=a["id"]: (self.send({"op": "agent_tell", "id": i, "text": f.text()}),
                                                              f.clear()) if f.text().strip() else None)
        l.addWidget(tell)
        if a.get("ask") and a["status"] == "waiting":
            l.addWidget(label("IT ASKS", "h"))
            l.addWidget(label(f"{a['ask'].get('what')}\nWhy: {a['ask'].get('why')}", "dim"))
        l.addWidget(label("THE JOB", "h"))
        l.addWidget(label(a["task"][:600], "dim"))
        if a.get("told"):
            l.addWidget(label("YOU TOLD IT", "h"))
            l.addWidget(label("\n".join(f"{clock(t)}  {w}" for t, w in a["told"])[:1500], "dim"))
        if a.get("updates"):
            l.addWidget(label("UPDATES", "h"))
            l.addWidget(label("\n".join(f"{clock(t)}  {u}" for t, u in a["updates"])[:1500], "dim"))
        if a.get("report"):
            l.addWidget(label("RESULT", "h"))
            l.addWidget(label(a["report"][:2500], "dim"))
        if a.get("log"):
            l.addWidget(label("LAST STEPS", "h"))
            l.addWidget(label("\n".join(a["log"][-20:])[:2500], "mono"))
        c.mouseReleaseEvent = lambda _e, k=key: self.open_row(k)
        return c

    def row_session(self, s):
        key = f"s{s['id']}"
        c, l = card()
        l.addWidget(label(f"<span style='color:{BLUE}'>● CLAUDE</span> <b>{esc(s['title'][:90])}</b> "
                          f"<span style='color:{DIM}'>· {ago(s['mtime'])}</span>", rich=True))
        if self.opened == key:
            l.addWidget(label(f"Last used {clock(s['mtime'])} · {s['n']} messages\n"
                              f"Folder: {s['cwd'].replace(os.path.expanduser('~'), '~')}", "dim"))
            words = " ".join(s["title"].split()[:5])
            for text, cmd in (("Have an agent carry on with this", f"continue the {words} session"),
                              ("Summarise what I did today", "what was I working on in Claude today")):
                b = QPushButton(text)
                b.clicked.connect(lambda _=False, t=cmd: self.send({"op": "command", "text": t, "via": "typed"}))
                l.addWidget(b)
        c.mouseReleaseEvent = lambda _e, k=key: self.open_row(k)
        return c

    # ---------------------------------------------------------------- settings
    def build_settings(self):
        lay = self.pages["settings"]
        S = self.save
        self.s = {}

        def sec(text):
            add(lay, label(text, "sec"))

        def sub(text):
            add(lay, label(text, "dim"))

        def chips(key, options, per_row, test=False):
            w = Chips(options, per_row, lambda v: S({key: v}, test=test))
            self.s[key] = w
            return add(lay, w)

        sec(f"THE {KEY.upper()} KEY")
        sub(f"Holding {KEY} down:")
        chips("hold_mode", [("Talks to me", "command"), ("Types what I say", "dictate")], 2)
        sub(f"Tapping {KEY} first, then holding, does the other one:")
        chips("double_press", [("On", True), ("Off", False)], 2)
        sub(f"Wake words (only needed while holding {KEY} types; comma separated):")
        self.s_wake = QLineEdit()
        self.s_wake.editingFinished.connect(lambda: S({"wake_words": [
            w.strip().lower() for w in self.s_wake.text().split(",") if w.strip()]}))
        add(lay, self.s_wake)
        b = QPushButton("Dictation settings (mic, speech model)")
        b.clicked.connect(lambda: self.send({"op": "dictation_settings"}))
        add(lay, b)

        sec("VOICE")
        chips("voice_enabled", [("Speak replies", True), ("Silent", False)], 2)
        sub("Which voice:")
        chips("voice", VOICES, 2, test=True)
        sub("Speaking speed:")
        chips("voice_speed", [("Slow", 0.9), ("Normal", 1.0), ("Fast", 1.15), ("Faster", 1.3)], 4, test=True)
        b = QPushButton("Play a sample")
        b.clicked.connect(lambda: S({}, test=True))
        add(lay, b)

        sec("THINKING")
        sub("A local model thinks about every request before acting:")
        chips("brain", [("On", True), ("Off (keywords)", False)], 2)
        sub("How far back a follow-up can refer:")
        chips("context_minutes", [("5 min", 5), ("20 min", 20), ("1 hour", 60), ("4 hours", 240)], 4)
        sub("Agents may look at the screen and use the orange pointer:")
        chips("agent_screen", [("Whenever needed", "allow"), ("Ask me first", "ask")], 2)
        sub("Say an agent's progress updates out loud as it writes them:")
        chips("agent_updates", [("On", 3), ("Off", 0)], 2)
        sub("Agent desks at once (each working agent gets its own; more agents than this share):")
        chips("agent_desks", [("4", 4), ("6", 6), ("8", 8), ("12", 12)], 4)
        sub("Model that works out what you mean:")
        chips("plan_model", [("Sonnet", "sonnet"), ("Haiku", "haiku")], 2)

        sec("CLAUDE")
        sub("Auto: Claude picks per job (Haiku for plain facts and tiny chores, Sonnet for normal ones, Opus for heavy "
            "coding and big server work). Fable only when you say “use Fable”, “ask Fable” or “have Fable do it”; "
            "naming any model works the same.")
        for key, text, opts in (("ask_model", "Questions and web lookups:", [("Auto", "auto")] + CLAUDE),
                                ("agent_model", "Agent tasks:", [("Auto", "auto")] + CLAUDE),
                                ("hard_model", "Agent tasks when I say “use Opus”:", CLAUDE),
                                ("screen_model", "Looking at my screens:", CLAUDE)):
            sub(text)
            chips(key, opts, 3 if len(opts) == 5 else 4)
        sub("How hard Claude thinks (Haiku always thinks hard; Fable stays medium unless you say “Fable high”):")
        chips("effort", [("Auto", "auto"), ("Medium", "medium"), ("High", "high")], 3)

        sec("VOLUME AND BRIGHTNESS STEPS")
        self.s_steps = {}
        for size, text in (("little", "“A little” changes it by:"), ("normal", "A plain “turn it up” changes it by:"),
                           ("lot", "“A lot” changes it by:")):
            sub(text)
            st = Stepper(1, 60, 1, lambda _v: S({"steps": {k: w.value for k, w in self.s_steps.items()}}), "%")
            self.s_steps[size] = st
            add(lay, st)

        sec("YOUR COMMANDS")
        sub("Offer to save a command after I ask the same odd thing this many times:")
        self.s_suggest = Stepper(2, 10, 1, lambda v: S({"suggest_after": int(v)}), "×")
        add(lay, self.s_suggest)
        self.custom_box = QVBoxLayout()
        self.custom_box.setSpacing(6)
        add(lay, self.custom_box)

        sec("WHAT I REMEMBER ABOUT YOU")
        self.mem_add = QLineEdit()
        self.mem_add.setPlaceholderText("Add something to remember, then Enter…")
        self.mem_add.returnPressed.connect(lambda: (self.send({"op": "memory_add", "text": self.mem_add.text()}),
                                                    self.mem_add.clear()))
        add(lay, self.mem_add)
        self.mem_box = QVBoxLayout()
        self.mem_box.setSpacing(6)
        add(lay, self.mem_box)

        sec("AUDIO")
        for text, action in (("Save the current levels as my default", "save"),
                             ("Put audio back to my default", "restore")):
            b = QPushButton(text)
            b.clicked.connect(lambda _=False, a=action: self.send(
                {"op": "tool", "name": "audio_default", "args": {"action": a}}))
            add(lay, b)

        sec("LOGS")
        for text, which in (("Agent log (everything agents did)", "agents"), ("Assistant log", "daemon"),
                            ("History file", "history"), ("Open the logs folder", "folder")):
            b = QPushButton(text)
            b.clicked.connect(lambda _=False, w=which: self.send({"op": "open_log", "which": w}))
            add(lay, b)

    def sync_settings(self):
        s = self.state.get("settings") or {}
        for key, w in self.s.items():
            w.pick(s.get(key))
        if not self.s_wake.hasFocus():
            self.s_wake.setText(", ".join(s.get("wake_words", [])))
        for size, w in self.s_steps.items():
            w.set((s.get("steps") or {}).get(size, w.value))
        self.s_suggest.set(s.get("suggest_after", 3))
        self.voice_btn.setText("🔊" if s.get("voice_enabled", True) else "🔇")
        cmd = s.get("hold_mode", "command") == "command"
        self.hint_default = f"Hold {KEY} to talk" if cmd else f"Hold {KEY} to type"
        self.draw_hint()

        clear(self.custom_box, keep_stretch=False)
        custom = self.state.get("custom") or []
        if not custom:
            self.custom_box.addWidget(label("None of your own yet. Say “game mode should set chat to 60 and open "
                                            "Steam”, or “make that a command”.", "dim"))
        for cmd in custom:
            steps = [x.get("text") or f"{x.get('tool')} {json.dumps(x.get('args', {}))}" for x in cmd.get("steps", [])]
            self.custom_box.addWidget(self.del_row(cmd["name"], " → ".join(steps)[:300],
                                                   {"op": "custom_delete", "name": cmd["name"]}))
        for ln in self.state.get("learned_list") or []:
            self.custom_box.addWidget(self.del_row(f"“{ln['phrase']}”", f"you corrected this to: {ln['tool']}",
                                                   {"op": "learned_delete", "phrase": ln["phrase"]}))
        clear(self.mem_box, keep_stretch=False)
        mem = self.state.get("memories") or []
        if not mem:
            self.mem_box.addWidget(label("Nothing yet. Say “remember that …”, or tell me how you like things.", "dim"))
        for m in reversed(mem):
            self.mem_box.addWidget(self.del_row(m["text"], time.strftime("%b %-d", time.localtime(m.get("t", 0))),
                                                {"op": "memory_delete", "t": m.get("t")}))

    def del_row(self, title, sub, msg):
        c, l = card()
        top = QHBoxLayout()
        top.addWidget(label(title), 1)
        d = QPushButton("Delete")
        d.setObjectName("danger")
        d.clicked.connect(lambda _=False, m=msg: self.send(m))
        top.addWidget(d)
        l.addLayout(top)
        if sub:
            l.addWidget(label(sub, "dim"))
        return c

    def save(self, changes, test=False):
        self.send({"op": "settings", "set": changes, "test": test})

    def toggle_voice(self):
        cur = (self.state.get("settings") or {}).get("voice_enabled", True)
        self.save({"voice_enabled": not cur})


def main():
    app = QApplication(sys.argv)
    app.setApplicationName("deskhand-panel")
    app.setDesktopFileName("deskhand-panel")
    app.setQuitOnLastWindowClosed(False)
    app.setStyleSheet(QSS)
    app.setFont(QFont("Noto Sans", 10))
    w = Panel()
    if "--hidden" not in sys.argv:
        w.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
