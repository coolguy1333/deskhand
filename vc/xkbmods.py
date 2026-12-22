"""Modifier keys for the agent desks (12-20).

Since Xwayland 26.1 (upgraded 12-18), a modifier key pressed through XTest on a desk (rootful Xwayland) no longer
changes the keyboard state: Shift+2 arrives as "2", Ctrl+W as "w". That broke the user's typing through the desk viewer
(capitals and @ in a password were lost) and every `vc-desk key ctrl+…` an agent sends. Setting the modifier state
with XkbLockModifiers still works, so whoever presses or releases a modifier key on a desk also calls press()/release()
here, and the matching modifier is locked while it is held and unlocked when it is let go.
"""
import ctypes
import ctypes.util

XKB_USE_CORE_KBD = 0x100
CAPS, NUM = 0x02, 0x10          # Lock and Mod2: toggles (press once = on, again = off), not held


class Mods:
    def __init__(self, display_name, modmap):
        """display_name like ':77'; modmap = python-xlib Display.get_modifier_mapping() of that desk."""
        self.x = ctypes.CDLL(ctypes.util.find_library("X11") or "libX11.so.6")
        self.x.XOpenDisplay.restype = ctypes.c_void_p
        self.x.XOpenDisplay.argtypes = [ctypes.c_char_p]
        self.x.XkbLockModifiers.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_uint, ctypes.c_uint]
        self.x.XSync.argtypes = [ctypes.c_void_p, ctypes.c_int]
        self.dpy = self.x.XOpenDisplay(display_name.encode())
        self.mask = {}                      # keycode -> modifier mask
        for i, codes in enumerate(modmap):
            for c in codes:
                if c:
                    self.mask.setdefault(c, 1 << i)
        self.held = {}                      # mask -> keycodes holding it
        self.locked = 0

    def is_mod(self, code):
        return bool(self.dpy) and code in self.mask

    def _set(self, mask, on):
        self.locked = (self.locked | mask) if on else (self.locked & ~mask)
        self.x.XkbLockModifiers(self.dpy, XKB_USE_CORE_KBD, mask, mask if on else 0)
        self.x.XSync(self.dpy, 0)          # in force before the next key goes out on the other connection

    def press(self, code):
        m = self.mask.get(code)
        if not m or not self.dpy:
            return
        if m in (CAPS, NUM):
            self._set(m, not (self.locked & m))
            return
        self.held.setdefault(m, set()).add(code)
        self._set(m, True)

    def release(self, code):
        m = self.mask.get(code)
        if not m or not self.dpy or m in (CAPS, NUM):
            return
        codes = self.held.get(m, set())
        codes.discard(code)
        if not codes:
            self._set(m, False)

    def clear(self):
        """Let go of every held modifier (Caps/Num Lock stay as they are)."""
        self.held.clear()
        if self.dpy:
            keep = self.locked & (CAPS | NUM)
            self.x.XkbLockModifiers(self.dpy, XKB_USE_CORE_KBD, 0xff & ~(CAPS | NUM), 0)
            self.x.XSync(self.dpy, 0)
            self.locked = keep
