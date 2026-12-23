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
the pictures, then answer their question about what is on them. If small text is too small to read, say so instead \
of guessing.
Your answer is read aloud. Format it EXACTLY as:
SPOKEN: <the answer in one to three short plain sentences, with the actual words, names and numbers they need>
DETAIL: <anything longer: the full text of an error, a list, steps. Plain text.>"""

LOCAL_LOOK_SYSTEM = """You look at pictures of the user's screens and answer their question about them. Your answer is \
read aloud. Format EXACTLY as:
SPOKEN: <the answer in one to three short plain sentences, with the actual words, names and numbers they need>
DETAIL: <anything longer: the full text of an error, a list, steps. Plain text.>"""

CLICK_SYSTEM = """You find things on screenshots. You are given pictures of the user's screens ('left' vertical \
monitor, 'main' big monitor, 'touch' small touchscreen strip). Find \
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
        text, err = llm.see(f"{app.background()}Their question: {question or 'What is on my screen?'}", paths,
                            system=LOOK_SYSTEM, model=app.cfg["screen_model"], timeout=90)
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
        text, err = llm.see(f"The user wants to click: {target}", paths, system=CLICK_SYSTEM,
                            model=app.cfg["screen_model"], timeout=60)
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


VC_DRIVE = os.path.join(config.ROOT, "bin", "vc-drive")
DRIVE_LOG = os.path.join(config.STATE_DIR, "logs", "drive.log")


def _drive(app, args, label, on_user_screen=True, watch=False):
    """Run vc-drive in the background: its SAY lines and its ending are spoken. On their screen (on_user_screen=True): one at a
    time, Escape twice stops it. On an agent desk (on_user_screen=False, ): several at once, each on a free desk, never
    in their way; watch=True puts that desk on their screen."""
    import threading
    if not hasattr(app, "desk_drives"):
        app.desk_drives = {}                     # pid -> {"desk", "goal", "started"}

    def go():
        t0 = time.time()
        end = ""
        try:
            with open(DRIVE_LOG, "a") as lf:
                lf.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} === {label}: {' '.join(args)}\n")
                p = subprocess.Popen([VC_DRIVE] + args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                     stdin=subprocess.DEVNULL, start_new_session=True)
                if on_user_screen:
                    app.drive_proc = p
                else:
                    app.desk_drives[p.pid] = {"desk": None, "goal": args[-1][:120], "started": time.time()}
                for line in p.stdout:
                    line = line.rstrip()
                    lf.write(f"{time.strftime('%H:%M:%S')} {line}\n")
                    lf.flush()
                    key, _, rest = line.partition(": ")
                    if key == "DESK" and not on_user_screen:
                        app.desk_drives.get(p.pid, {})["desk"] = rest.strip()
                        if watch:
                            subprocess.Popen([os.path.join(config.ROOT, "bin", "vc-desk"), "show"],
                                             env=dict(os.environ, VC_DESK=rest.strip()), stdout=subprocess.DEVNULL,
                                             stderr=subprocess.DEVNULL, start_new_session=True)
                    elif key == "SAY":
                        app.say(rest)
                    elif key in ("DONE", "NEEDS_USER", "STUCK"):
                        end = line
                        app.last_detail = rest
                        if key == "DONE":
                            app.say(rest)
                        elif key == "NEEDS_USER":
                            app.say(rest if rest.rstrip().endswith("?") else f"I need you for this: {rest}")
                        else:
                            app.say(f"I got stuck: {rest}")
                p.wait()
                lf.write(f"{time.strftime('%H:%M:%S')} --- ended after {time.time() - t0:.1f} s {end[:20]}\n")
        except Exception as e:  # noqa: BLE001
            app.say("The screen task failed.")
            try:
                with open(DRIVE_LOG, "a") as lf:
                    lf.write(f"failed: {type(e).__name__}: {e}\n")
            except OSError:
                pass
        finally:
            if on_user_screen:
                app.drive_proc = None
            else:
                app.desk_drives.pop(getattr(locals().get("p"), "pid", None), None)

    threading.Thread(target=go, daemon=True).start()


def _drive_screen(screen, text):
    names = which_screens(screen, text)
    return names[0] if len(names) == 1 else "all"


@tool("screen_do", "Click-and-type work done by fast hands (about 1-2 s a step) with a smart supervisor that can "
      "look things up: fill in a form, change a setting, work through a website or web app, play a browser game, "
      "a few dialogs. where=screen: on THEIR screen in what is already open there (it borrows their mouse; pauses when "
      "the user uses it). where=desk: on a free agent desk of its own (own browser, own mouse, never in their way; several "
      "can run at once). For files, the terminal, servers or investigating, use agent instead.",
      task="what to do, standing on its own (for a desk: include the web address or app if known)",
      where="screen | desk", screen="left | main | touch | all (only for where=screen, if the user said)",
      watch="yes if the user wants to watch a desk task on their screen")
def screen_do(app, task="", screen="", where="", watch="", **_):
    if not task:
        return fail("What should I do on the screen?")
    desk = str(where or "").lower() in ("desk", "background", "agent desk", "own desk")
    if desk:
        _drive(app, ["--desk", "auto", "--steps", "400", task], "screen_do desk", on_user_screen=False,
               watch=str(watch).lower() in ("yes", "true", "1"))
        return {"ok": True, "say": "On it, on a desk of its own.", "silent": False}
    if getattr(app, "drive_proc", None) is not None:
        return fail("I'm still busy on your screen. Press Escape twice to stop that first.")
    _drive(app, ["--screen", _drive_screen(screen, task), task], "screen_do")
    return {"ok": True, "say": "", "silent": True}


@tool("screen_stop", "Stop screen tasks (the fast click-and-type ones), on their screen and/or on the agent desks.",
      which="screen | desks | all")
def screen_stop(app, which="all", **_):
    w = str(which or "all").lower()
    n = 0
    if w in ("screen", "all") and getattr(app, "drive_proc", None) is not None:
        try:
            app.drive_proc.terminate()
            n += 1
        except OSError:
            pass
    if w in ("desks", "desk", "all"):
        for pid in list(getattr(app, "desk_drives", {}) or {}):
            try:
                os.kill(pid, 15)
                n += 1
            except OSError:
                pass
    return ok(f"Stopped {n}." if n else "No screen tasks are running.") if n else fail("No screen tasks are running")


@tool("screen_show", "SHOW them something on their screen without touching anything: circle or point at where a "
      "button, setting or piece of text is, or mark the steps to do something ('show me where the export button "
      "is', 'how do I turn on dark mode here', 'point at the error'). Draws circles/arrows with labels that fade.",
      question="what to show, in their words", screen="left | main | touch | all (leave out if the user did not say)")
def screen_show(app, question="", screen="", **_):
    if not question:
        return fail("What should I show you?")
    _drive(app, ["--show", "--screen", _drive_screen(screen, question), "--steps", "6", question], "screen_show")
    return {"ok": True, "say": "", "silent": True}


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
