"""Memory (things to remember about the user) and screen tools (look, click, pointer, keys)."""
import json
import os
import re
import shutil
import subprocess
import time

from . import config, llm
from .tools import fail, ok, tool

MEMORY = os.path.join(config.STATE_DIR, "memory.json")
VC_SCREEN = os.path.join(config.ROOT, "bin", "vc-screen")
SCREENS = ("left", "main", "touch")


# ---------------------------------------------------------------------------------------------- memory
def memories():
    """-> [{"t": time, "text": str}]"""
    d = config.read_json(MEMORY, [])
    return [m for m in d if isinstance(m, dict) and m.get("text")] if isinstance(d, list) else []


def memory_texts(limit=40):
    return [m["text"] for m in memories()[-limit:]]


def _words(s):
    return set(re.sub(r"[^a-z0-9 ]+", " ", s.lower()).split())


@tool("remember", "Save a fact or preference about the user for later.", fact="one clear sentence")
def remember(app, fact="", **_):
    fact = " ".join(str(fact).split()).strip()
    fact = re.sub(r"^(remember|note|keep in mind)( that)?\s+", "", fact, flags=re.I)
    if len(fact) < 4:
        return fail("What should I remember?")
    fact = fact[:1].upper() + fact[1:300]
    mem = memories()
    for m in mem:                            # the same thing again replaces the old wording
        a, b = _words(m["text"]), _words(fact)
        if a and b and len(a & b) / len(a | b) > 0.75:
            m.update(text=fact, t=time.time())
            break
    else:
        mem.append({"t": time.time(), "text": fact})
    config.write_json(MEMORY, mem[-200:])
    app.emit_state()
    return ok("I'll remember that.", fact)


@tool("forget", "Remove a saved memory.", what="a few words of the memory, or 'everything'")
def forget(app, what="", **_):
    mem = memories()
    if not mem:
        return fail("I don't have anything remembered")
    w = _words(what) - {"that", "the", "my", "about", "i", "a", "forget", "thing", "you", "remember"}
    if re.search(r"\b(everything|all of it|all)\b", what.lower()):
        def put_back():
            config.write_json(MEMORY, mem)
            app.emit_state()
        config.write_json(MEMORY, [])
        app.emit_state()
        return ok(f"Forgot all {len(mem)} things. Say undo to bring them back.", undo=put_back)
    scored = sorted(((len(w & _words(m["text"])), i) for i, m in enumerate(mem)), reverse=True)
    if not w or scored[0][0] == 0:
        return fail("I couldn't find that in what I remember")
    gone = mem.pop(scored[0][1])
    config.write_json(MEMORY, mem)
    app.emit_state()
    return ok("Forgotten.", gone["text"])


@tool("memories", "Say what the assistant remembers about the user.")
def memories_tool(app, **_):
    mem = memory_texts(200)
    if not mem:
        return ok("Nothing yet. Tell me to remember something and I will.")
    if len(mem) <= 4:
        return ok(" ".join(m.rstrip(".") + "." for m in mem), "\n".join(mem))
    return ok(f"I remember {len(mem)} things. The latest: " + " ".join(m.rstrip(".") + "." for m in mem[-3:]),
              "\n".join(mem))


# ---------------------------------------------------------------------------------------------- screen
def vc_screen(*args, shots=None, timeout=40):
    env = dict(os.environ)
    if shots:
        env["VC_SCREEN_DIR"] = shots
    try:
        return subprocess.run([VC_SCREEN, *[str(a) for a in args]], capture_output=True, text=True, timeout=timeout,
                              env=env)
    except (OSError, subprocess.TimeoutExpired) as e:
        return subprocess.CompletedProcess(args, 1, "", str(e))


def live_screens():
    """The screens that are on right now: usually left, main, touch; just 'remote' when they are connected remotely."""
    r = vc_screen("screens")
    names = [l.split(":")[0] for l in r.stdout.splitlines() if ":" in l]
    return names or list(SCREENS)


def which_screens(screen, text=""):
    live = live_screens()
    if set(live) != set(SCREENS):
        return live if len(live) == 1 or (screen or "").lower().strip() not in live else [screen.lower().strip()]
    s = (screen or "").lower().strip()
    t = f"{s} {text}".lower()
    if s in SCREENS:
        return [s]
    if re.search(r"\b(left|side|vertical|portrait)\b", t):
        return ["left"]
    if re.search(r"\b(touch\w*|small|bottom|little|deck)\b", t):
        return ["touch"]
    if re.search(r"\b(main|big|middle|center|centre|primary)\b", t):
        return ["main"]
    return list(SCREENS)


def _shots(names):
    """Take pictures into a fresh folder. -> (folder, {name: path}) ; the caller deletes the folder."""
    if config.blanked():
        return None, "BLANKED"
    folder = os.path.join(config.RUN_DIR, f"look-{time.time_ns()}")
    os.makedirs(folder, mode=0o700, exist_ok=True)
    r = vc_screen("shot", "all" if len(names) != 1 else names[0], shots=folder)
    paths = {n: os.path.join(folder, f"{n}.png") for n in names if os.path.exists(os.path.join(folder, f"{n}.png"))}
    if r.returncode or not paths:
        shutil.rmtree(folder, ignore_errors=True)
        return None, (r.stderr or "no picture").strip()[-200:]
    return folder, paths


LOOK_SYSTEM = """You are the eyes of the user's desktop voice assistant. You are given pictures of their screens: \
'left' is the side monitor, 'main' is the big monitor, 'touch' is a small touchscreen (if there is one). Read \
the picture files with the Read tool, then answer their question about what is on them. If small text matters and \
is hard to read, you may run `{vc} shot <screen> --box X Y W H` (picture pixels) for a sharp close-up and Read it.
Your answer is read aloud. Format it EXACTLY as:
SPOKEN: <the answer in one to three short plain sentences, with the actual words, names and numbers they need>
DETAIL: <anything longer: the full text of an error, a list, steps. Plain text.>"""

LOCAL_LOOK_SYSTEM = """You look at pictures of the user's screens and answer their question about them. Your answer is \
read aloud. Format EXACTLY as:
SPOKEN: <the answer in one to three short plain sentences, with the actual words, names and numbers they need>
DETAIL: <anything longer: the full text of an error, a list, steps. Plain text.>"""

CLICK_SYSTEM = """You find things on screenshots. You are given pictures of the user's screens ('left' vertical \
monitor, 'main' big monitor, 'touch' small touchscreen strip). Read the picture files with the Read tool, find \
what they want to click, and reply with ONE JSON object and nothing else:
{"found": true, "screen": "<left|main|touch>", "x": <pixel in that picture>, "y": <pixel>, "label": "<what it is, 2-5 words>"}
x,y is the centre of the thing in that screen's own picture. If it is not visible anywhere reply
{"found": false, "label": "<what you see instead, under 12 words>"}"""


@tool("screen_look", "Look at the screens and answer a question about what is on them.",
      question="the question", screen="left | main | touch | all")
def screen_look(app, question="", screen="", **_):
    names = which_screens(screen, question)
    folder, paths = _shots(names)
    if not folder:
        return fail("Your screens are blanked, so there is nothing to see. Say unblank first." if paths == "BLANKED"
                    else "I couldn't take a picture of the screen", paths)
    try:
        files = "\n".join(f"- {n}: {p}" for n, p in paths.items())
        text, _sid, err = llm.claude(
            f"Screen pictures:\n{files}\n\n{app.background()}Their question: {question or 'What is on my screen?'}",
            model=app.cfg["screen_model"], system=LOOK_SYSTEM.format(vc=VC_SCREEN), tools="Read,Bash",
            allowed=f"Read Bash({VC_SCREEN}:*)", timeout=120, cwd=folder, name="Voice: screen look")
        if err and not llm.cloud_ok() and llm.local_ready(app.cfg):
            # Claude is out: the local model can read screens too (pictures in the order listed)
            try:
                text = llm.local_chat(
                    app.cfg, f"The pictures are their screens, in this order: {', '.join(paths)}.\n\n"
                    f"Their question: {question or 'What is on my screen?'}\n\nRead the text exactly; if something is "
                    "too small or unclear to read, say so instead of guessing.",
                    system=LOCAL_LOOK_SYSTEM, images=list(paths.values()), timeout=120)
                err = None
            except Exception as e:  # noqa: BLE001
                err = f"{err}; local model: {e}"
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    if err:
        return fail("I couldn't read the screen", err)
    spoken, detail = llm.split_spoken(text)
    return ok(spoken, detail)


@tool("screen_click", "Find something visible on screen and click it.", target="what to click",
      screen="left | main | touch | all", button="left | right | double")
def screen_click(app, target="", screen="", button="left", **_):
    if not target:
        return fail("What should I click?")
    names = which_screens(screen, target)
    folder, paths = _shots(names)
    if not folder:
        return fail("Your screens are blanked, so there is nothing to see. Say unblank first." if paths == "BLANKED"
                    else "I couldn't take a picture of the screen", paths)
    try:
        files = "\n".join(f"- {n}: {p}" for n, p in paths.items())
        text, _sid, err = llm.claude(f"Screen pictures:\n{files}\n\nHe wants to click: {target}",
                                     model=app.cfg["screen_model"], system=CLICK_SYSTEM, tools="Read",
                                     allowed="Read", timeout=90, cwd=folder, name="Voice: screen click")
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    if err and not llm.cloud_ok():
        return fail(f"{llm.cloud_why()}, and clicking on things I see needs Claude", err)
    if err:
        return fail("I couldn't look at the screen", err)
    try:
        d = json.loads(re.search(r"\{.*\}", text, re.S).group(0))
    except (AttributeError, ValueError):
        return fail("I couldn't work out where that is", text[:300])
    if len(paths) == 1:
        d["screen"] = next(iter(paths))
    if not d.get("found") or d.get("screen") not in paths:
        return fail(f"I can't see {target} on screen", str(d.get("label") or ""))
    args = ["click", d["screen"], d["x"], d["y"], "--no-shot"]
    b = str(button or "").lower()
    if "right" in b:
        args.append("--right")
    elif "double" in b:
        args.append("--double")
    r = vc_screen(*args)
    if r.returncode:
        return fail("The click didn't work", (r.stderr or r.stdout).strip()[-200:])
    return ok(f"Clicked {d.get('label') or target}", f"{d['screen']} screen at {d['x']},{d['y']}")


@tool("pointer", "Mouse actions that need no looking: click where the pointer is, scroll, or move it to a screen.",
      action="click | double_click | right_click | scroll_down | scroll_up | move", screen="left | main | touch",
      amount="scroll steps")
def pointer(app, action="click", screen="", amount=None, **_):
    a = str(action or "").lower().replace(" ", "_")
    r = vc_screen("pos")
    here = r.stdout.split()
    if r.returncode or len(here) != 3:
        return fail("I couldn't find the mouse pointer", (r.stderr or r.stdout).strip()[-200:])
    if a == "move":
        names = which_screens(screen)
        if len(names) != 1:
            return fail("Which screen: left, main or the touchscreen?")
        size = {l.split(":")[0]: l.split("picture ")[1].split()[0].split("x")
                for l in vc_screen("screens").stdout.splitlines() if "picture" in l}
        w, h = size.get(names[0], ("800", "450"))
        r = vc_screen("move", names[0], int(w) // 2, int(h) // 2)
        say = f"The pointer is on the {names[0]} screen"
    elif a in ("click", "double_click", "right_click", "left_click"):
        flags = ["--double"] if a == "double_click" else ["--right"] if a == "right_click" else []
        r = vc_screen("click", *here, *flags, "--no-shot")
        say = "Clicked"
    elif a in ("scroll_down", "scroll_up", "scroll"):
        try:
            n = max(1, min(40, int(float(amount)))) if amount not in (None, "") else 5
        except (TypeError, ValueError):
            n = 5
        r = vc_screen("scroll", *here, n if a != "scroll_up" else -n, "--no-shot")
        say = ""
    else:
        return fail(f"I don't know the mouse action {action}")
    if r.returncode:
        return fail("That didn't work", (r.stderr or r.stdout).strip()[-200:])
    return ok(say)


@tool("press_key", "Press a key or shortcut (enter, escape, ctrl+s, alt+tab...).", keys='like "ctrl+s"')
def press_key(app, keys="", **_):
    k = str(keys or "").lower().strip()
    k = re.sub(r"\s*(plus|\+)\s*", "+", k)
    k = re.sub(r"\b(the|key|button|press|hit)\b", "", k).strip().replace(" ", "+" if "+" in k else "")
    if not k:
        return fail("Which key?")
    if re.search(r"alt\+f4|ctrl\+alt\+(del|delete|backspace)|sysrq", k):
        def yes():
            r = vc_screen("key", k, "--no-shot")
            return ok("Done") if not r.returncode else fail("That didn't work", r.stderr.strip()[-200:])
        app.loop.call_soon_threadsafe(app.ask_user, "key", f"Press {k.replace('+', ' ')}? That can close things.",
                                      yes, lambda: ok("Okay, I won't."), f"Key: {k}")
        return {"ok": True, "say": "", "silent": True, "detail": k}
    r = vc_screen("key", k, "--no-shot")
    if r.returncode:
        return fail("I couldn't press that", (r.stderr or r.stdout).strip()[-200:])
    return ok("")


@tool("type_text", "Type the given text where the cursor is.", text="the text")
def type_text(app, text="", **_):
    if not str(text).strip():
        return fail("What should I type?")
    r = vc_screen("type", str(text), "--no-shot", timeout=120)
    if r.returncode:
        return fail("I couldn't type that", (r.stderr or r.stdout).strip()[-200:])
    return ok("")
