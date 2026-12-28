"""The agents' own hand on the user's screens: clicks, drags, scrolls and keys go straight to a window through the KWin
plugin kwin-hands/ (D-Bus /VcHands), so THE USER'S pointer never moves and the user's window keeps the focus.

  available()            the plugin is loaded in the running KWin
  quiet()                the next hidden desk starts without taking the user's focus
  click / drag / scroll / hover (desktop coordinates), keys(window id, ...)   -> the window's id
Everything raises Fallback when only the old way (borrowing the user's real pointer) can do it: a title bar, the bare desktop,
a KWin shortcut, no plugin; and Busy when the user was using the mouse in that very moment (nothing was left half done)."""
import contextlib
import json
import time

LEFT, RIGHT, MIDDLE = 272, 273, 274
PRESS = 90              # ms a button or a single key stays down: games look once a frame, at 18 fps that is 55 ms
OLD_WAY = {"title bar", "no window there", "drag and drop", "the first step must be a move", "D-Bus only"}
_there = None


class Fallback(Exception):
    pass


class Busy(Exception):
    pass


def _call(o, timeout=12.0):
    from vc import kwinbus
    import dbus
    try:
        obj = kwinbus.bus().get_object("org.kde.KWin", "/VcHands", introspect=False)
        return str(obj.Act(json.dumps(o), dbus_interface="org.deskhand.Hands", timeout=timeout))
    except dbus.DBusException as e:
        if "NoReply" in e.get_dbus_name() or "Timeout" in e.get_dbus_name():
            raise Busy("no answer from the desktop: look at the screen before trying again") from e
        raise Fallback(f"no plugin ({e.get_dbus_name()})") from e


def available():
    global _there
    if _there is None:
        try:
            _there = _call({"steps": []}, 2.0).startswith("err: ")     # (also "locked" and "busy": it is there)
        except Exception:  # noqa: BLE001  no plugin, no D-Bus: the old way
            _there = False
    return _there


def reset():
    """(--serve) KWin may have been restarted or the plugin loaded since: look again."""
    global _there
    _there = None


def _act(o, tries=3):
    for i in range(tries):
        r = _call(o)
        if r.startswith("ok"):
            return r[3:]
        if r == "err: busy" and i + 1 < tries:          # nothing was pressed yet: safe to do again
            time.sleep(0.3)
            continue
        if r == "err: busy":
            break
        why = r.removeprefix("err: ")
        if why in OLD_WAY:
            raise Fallback(why)
        # everything else may have half happened, or has nothing to act on: never repeat it with the user's real mouse
        raise Busy(why + ("" if "locked" in why else ": look at the screen before trying again"))
    raise Busy("the user was using the mouse or keyboard")


def _move(x, y):
    return {"t": "move", "x": float(x), "y": float(y)}


def _wait(ms):
    return {"t": "wait", "ms": int(ms)}


def _arrive(x, y):
    """Two small moves, and time for a slow game to see where the pointer is."""
    return [_move(x + 3, y + 3), _wait(30), _move(x, y), _wait(PRESS)]


def hover(x, y, ms=300):
    return _act({"steps": _arrive(x, y) + [_wait(ms)]})


def click(x, y, button=LEFT, times=1):
    s = _arrive(x, y)
    for i in range(times):
        s += [_wait(50)] * bool(i) + [{"t": "down", "b": button}, _wait(PRESS), {"t": "up", "b": button}]
    return _act({"steps": s + [_wait(30)]})


def drag(x0, y0, x1, y1, n=20):
    s = _arrive(x0, y0) + [{"t": "down", "b": LEFT}, _wait(120)]
    for i in range(1, n + 1):
        s += [_move(x0 + (x1 - x0) * i / n, y0 + (y1 - y0) * i / n), _wait(15)]
    return _act({"steps": s + [_wait(120), {"t": "up", "b": LEFT}, _wait(30)]})


def scroll(x, y, clicks):
    s = _arrive(x, y)
    for _ in range(min(60, abs(clicks))):
        s += [{"t": "wheel", "n": 1 if clicks > 0 else -1}, _wait(20)]
    return _act({"steps": s + [_wait(40)]})


def quiet(cls="xwayland"):
    """The next new window of that class must not take the user's focus (vc-desk, just before it starts a desk)."""
    if available():
        with contextlib.suppress(Exception):
            _call({"quiet": cls}, 2.0)


# ---------------------------------------------------------------- keys (US layout, like ydotool in the old way)
_ROWS = {2: "1234567890-=", 16: "qwertyuiop[]", 30: "asdfghjkl;'`", 43: "\\zxcvbnm,./"}
_SHIFTED = dict(zip("!@#$%^&*()_+{}:\"~|<>?", "1234567890-=[];'`\\,./"))
CODE = {ch: base + i for base, row in _ROWS.items() for i, ch in enumerate(row)}
CODE.update({" ": 57, "\n": 28, "\t": 15})
SHIFT = 42
KWIN_KEYS = {"KEY_LEFTMETA", "KEY_RIGHTMETA", "KEY_SYSRQ"}       # shortcuts of the desktop itself, not of a window


def text_keys(text):
    """-> [[code, 1|0], ...]; Fallback when a character is not on the keyboard."""
    out = []
    for ch in text:
        low = _SHIFTED.get(ch) or ch.lower()
        if low not in CODE or (ch != low and ch not in _SHIFTED and not ("A" <= ch <= "Z")):
            raise Fallback(f"no key for {ch!r}")
        shift = ch != low
        out += [[SHIFT, 1]] * shift + [[CODE[low], 1], [CODE[low], 0]] + [[SHIFT, 0]] * shift
    return out


def combo_keys(names):
    """names: evdev names (KEY_LEFTCTRL, KEY_S) -> key list, held long enough for a game."""
    from evdev import ecodes as e
    ns = set(names)
    if ns & KWIN_KEYS or ("KEY_LEFTALT" in ns and ns & {"KEY_F4", "KEY_TAB", "KEY_SPACE", "KEY_F2", "KEY_F3"}) or \
            {"KEY_LEFTCTRL", "KEY_LEFTALT"} <= ns:
        raise Fallback("a shortcut of the desktop")
    codes = [e.ecodes[n] for n in names]
    out = []
    for c in codes:
        out += [[c, 1], [0, 15]]
    out += [[0, PRESS]]
    for c in reversed(codes):
        out += [[c, 0], [0, 15]]
    return out


def keys(window, ks):
    """Into that window (or the dialog it has open). Long text goes in pieces: the user's own keys wait while one is sent."""
    if not window:
        raise Fallback("no window clicked yet")
    piece, down = [], 0
    for i, k in enumerate(ks):
        piece.append(k)
        down += (1 if k[1] else -1) if k[0] else 0
        if down == 0 and len(piece) >= 60 or i + 1 == len(ks):
            try:
                window = _act({"win": window, "keys": piece})
            except (Fallback, Busy) as e:
                if i + 1 > len(piece):              # part of it is in: never start over the old way
                    raise Busy("only the first part was typed: look before going on") from e
                raise
            piece = []
    return window
