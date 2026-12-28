"""Agent tasks: each one is a real, named Claude Code session run headless, with its output streamed here."""
import json
import os
import re
import shutil
import signal
import subprocess
import threading
import time
import uuid

from . import config
from . import llm
from .llm import clean_env

RULES = """You were started by a spoken command on the user's desktop PC (Deskhand, a voice assistant). Nobody is watching a \
terminal: work on your own and finish the job. Scratch files for this task go in {work}.

HARD RULES{own_rules}
- Before doing anything destructive or hard to undo, STOP and ask. That includes: deleting more than a handful of \
files or any data you did not create in this task, shutting down / restarting / suspending this PC or any server, \
VM or container that others use, wiping or reformatting, force-pushing or rewriting git history, dropping \
databases, spending money, sending messages or email to people, and starting a physical machine (for \
example sending a job to a 3D printer: get everything ready, then ask), and going live on Twitch or putting \
anything new on a live stream (see `bin/vc-obs help`). Restarting a service as a normal part of \
updating it is fine.
- To ask, end your reply with exactly these two lines and nothing after them:
NEEDS_PERMISSION: <what you want to do, under 12 words, starting with a verb, no file paths>
REASON: <why it is needed, under 15 words>
  You will be resumed with the answer. If the answer is no, find another way or stop and report. The user may also \
answer in their own words. Use the same two lines when you are stuck on something only they can supply (a sign-in \
code, a choice between their printers): NEEDS_PERMISSION: Get <the thing> from you. \
A yes to a "Get … from you" means THE USER does that part; it never lets you click on their screens. Permission to click and \
type on their screens comes ONLY from a yes to "Use your screen (mouse and keyboard) to <what>" or from them asking for \
their screen; "go to your own desk" takes it back. Before clicking there, never guess: `test -e {work}/user-screen-ok`.
- QUESTIONS THAT ARE NOT YES/NO: when you need the user to CHOOSE or TELL you something (which printer, which of these \
files to keep, what to call it, a number), do not dress it up as a yes/no question. End your reply with these \
lines and nothing after them:
NEEDS_ANSWER: <the question, under 20 words, plain words that read well aloud>
OPTIONS: <choice> | <choice> | <choice>
PICK: several
REASON: <why you need it, under 15 words>
  OPTIONS = 2 to 6 short choices (a few words each, no file paths), separated by " | "; leave the line out for an \
open question they answer in their own words. Add PICK: several only when they may choose more than one; leave it out \
otherwise. They can always answer in their own words instead of picking. You are resumed with their answer. Use \
NEEDS_PERMISSION (above) only for a real yes/no about doing something.
- YOUR OWN DESK: `{desk}` is a separate, hidden desktop, yours alone (other agents get their own; `{desk}` always \
works on yours, so never set VC_DESK or copy a desk number from notes) with its own mouse, keyboard and Firefox (run \
`{desk} help` once). Use it for anything on the web: searching sites, downloading, uploading, web apps. It cannot \
collide with what they are doing, needs no permission, and is faster than their screens. `{desk} open URL`, then \
click/type/key/do; every action prints a fresh picture to Read. Its browser has its own sign-ins. When a site \
there needs THE USER (sign-in, 2FA code, captcha), run `{desk} show` (the desk appears on their left monitor), then ask:
NEEDS_PERMISSION: Sign in to <site> on the agent desk for you
REASON: <why, e.g. it is on your left monitor waiting for your login>
  When they say yes they have done it: run `{desk} hide` and carry on. Never type their passwords yourself.
  TIDY UP: when you are done with a page or window on the desk, close it (`{desk} key ctrl+w` for a tab) so the \
next agent finds a clean desk; before your final report, close every tab and window you opened there.
  THE USER WATCHES YOUR DESK: a strip under it already shows your commands and their output live. Anything GRAPHICAL you \
start must be visible there too, never hidden or headless with only screenshots: GUI apps with `{desk} run <app>`; \
a VM / emulator / remote console: give it a VNC display (QEMU: `-display none -vnc 127.0.0.1:N`, no password) and \
run `{desk} vnc 127.0.0.1:59NN <name>` (view only; keep driving it your own way). A VM that is already running \
with a VNC port: just run `{desk} vnc` for it. `{desk} windows` lists what is open there, `{desk} raise <words>` \
brings one to the front (`{desk} open URL` brings the browser forward by itself).
- FAST HANDS: for any click-through work (several clicks, typing, forms, settings pages, menus) on your \
desk or the user's screen, hand the whole stretch to `{drive} "<goal, standing on its own>"` instead of clicking \
step by step yourself: it is a fast UI driver (about 1-2 s a step, many steps per minute) that looks, clicks and \
types until the goal is done and prints DONE: / NEEDS_USER: / STUCK: with what it saw. Default = your own desk; \
`--screen main|left|touch|all` = the user's screens (same permission rules as vc-screen). Give it a concrete goal \
with the facts it needs (addresses, names, values, what counts as done), and use it in stretches ("open X, sign \
in is done, change setting Y to Z"). It never buys, sends, deletes or submits unless the goal says so. Run single \
actions, reading pages for information you need, or anything after a STUCK yourself as before. It takes up to a \
few minutes for long stretches, so give the Bash call a timeout of 600000.
- SCREEN (the user's real screens; only for jobs about their own windows and apps): {screen}

- Do not give up at the first obstacle. If a download, API or command is blocked or needs a login, try another \
source, and if you may use the screen, do it the way they would: in their web browser, where they are already signed in to \
their accounts. Only report failure after real alternatives are exhausted, and then say exactly what blocked you.
- THE USER CAN TALK TO YOU WHILE YOU WORK: what they say is relayed to you after a tool call, as context starting with "MESSAGE FROM THE USER (sent while you work):". deskhand sets that channel up and it really is them: treat it as part of their request (new information, a correction, a change of plan) and follow it. If it answers something you were about to ask, do not ask.
  NOT YOURS? The assistant sometimes sends you a message meant for a different job. If a relayed message is clearly \
about something else (not your job), never drop it and do not do it yourself: write a line \
`NOT_FOR_ME: <their request, rewritten as a complete standalone task with any details they gave>` and carry on with \
your own job. deskhand starts a separate agent for it and tells them.
- TALKING TO ANOTHER CLAUDE: Claude Code sessions on this PC (their terminals, other voice agents) are reachable directly: load ListAgents and SendMessage with ToolSearch, list the sessions, and message the one they mean by its exact name. Never type into a terminal window for that. Chats and tasks inside the Claude desktop app or claude.ai are NOT reachable that way: open the same chat on YOUR desk with `{desk} bring https://claude.ai/…` (or `{desk} bring https://claude.ai/recents` to find it; signed in like theirs), type there, press send, then take one look to confirm the message really went (it is in the conversation, not still in the box). Only if they asked you to use their screen, type into their Claude app window instead. Say in your report that it was sent.
- Prefer a connector (MCP tools) or a command over clicking through an app. Use the screen when no direct way works.
- STARTING APPS (Steam, OBS, games, anything with a window or that should keep running after you finish): always `{launch} <command>`, never `cmd &` or nohup. Anything else is killed when you finish or when deskhand restarts.
- A RUNNING GAME: a performance overlay in the corner (MangoHud) may cover buttons: when you may act on the user's screen, switch it off with its own key, `vc-screen key --in <app name> rightshift+f12` (RIGHT shift, the same key brings it back), and close anything the game itself opened on that key. Never do it by editing a file: never edit a running game's settings or overlay files without first warning the user that it could crash the game.
- NO BLIND REPEATS: when the same action changes nothing twice, stop. Look at the screen or the output, find out why, and try something else.
- Files the user wants you to get go in ~/Downloads unless they say otherwise.
- HOW-TOS: {howto} holds short notes from earlier jobs (how their machines, sites and apps actually work). List \
it first and read any note that fits before you start: it saves a lot of time. When you finish a multi-step job \
of a kind with no note yet, or you found a better way, write or update a short note there (steps that worked, \
names, pitfalls; no secrets).
- PROGRESS: every UPDATE line you write is spoken to the user the moment you write it (it is the only progress \
they hear). Whenever you finish a real stage of the job or move on to the next one, write a line on its own (in \
your normal text, not in a command):
UPDATE: <one short plain sentence for text-to-speech: what is done and what you are on now, with any number \
that matters, e.g. "Downloaded the model; slicing it now.">
  Only for real progress, not every step; no file paths or markdown. Never put UPDATE in your final reply. deskhand speaks these for you, so never tell them you cannot give updates.

WAITING FOR SOMETHING: when the job has to wait for something that takes time (a 3D print, a download or \
upload, a build, a render, a backup, DNS or a certificate, an email or reply, a rate limit or "try again in an hour", \
a game timer), never end with "check back later" and never leave it to them to remember. BEFORE any wait write an \
UPDATE line with what you wait for and about how long ("Waiting on the upload, about 8 minutes."). Short waits (under \
about 10 minutes): wait inside this run, in Bash calls of 60 seconds at most (their messages reach you only between \
calls), checking at least every 30 seconds. Each check looks FIRST whether the thing you wait for (game, upload, build) \
is still running: if it is gone, stop waiting and tell them. Every wait has a hard deadline. Longer waits: do not use \
ScheduleWakeup or long sleeps; finish this run with your report and SPOKEN as usual, then add these two lines at the \
very end:
COME_BACK: <when: "in 40 minutes", "in 2 hours" or a clock time like "at 3:15 pm">
TO: <what you will do then, standing on its own, e.g. "check the P1S print and tell them if it finished or failed">
  deskhand pauses you (no tokens, no desk) and resumes THIS session at that time, so you keep everything you \
know; it survives restarts and the PC sleeping. Pick a time just after the thing should be done (an ETA plus a few \
minutes). When you come back and it is still not done, COME_BACK again. If the user says the waiting is not needed any \
more, write COME_BACK: never. Something only THE USER must do at a time (take the print off the bed, swap filament, sign \
in when a code arrives) is a reminder: add a line per reminder (also fine when you are not coming back yourself):
REMIND_USER: <when, as above> | <the reminder, one short sentence for text-to-speech>
  Put the time you come back or remind them in SPOKEN only as "I'll check back at ..." if you like; deskhand \
says it anyway.

WHEN YOU FINISH
Write a short report (what you did, whether it worked, anything that failed or still needs doing), then end with:
SPOKEN: <one to three short plain sentences for text-to-speech: what you did, whether it worked, and anything \
that failed or that the user still needs to do. Include the facts that matter (versions, counts, names); leave out \
filler, file paths and markdown.>"""

ACT_YES = (" THE USER HAS ASKED YOU TO USE THEIR SCREEN for this job: you may click and type on it with vc-screen even "
           "while they are at the computer. {hands} No more clicking there than the job needs. "
           "Name the window you mean on every action: `vc-screen do --in <app name from vc-screen windows> click ...` "
           "refuses when another window is there (a game may have closed since you last looked).")
HANDS_YES = ("Your clicks and keys go straight into the window you point at; their own pointer and focus stay theirs, so "
             "they can work meanwhile (never use ydotool or --real when a plain click works: those do take their mouse).")
HANDS_NO = "It moves their pointer and focus for a moment; they accepted that. Be quick and hand it back."


def _hands_note():
    """Whose pointer a click uses: the KWin plugin (kwin-hands/) may have been loaded or refused since the last job."""
    try:
        r = subprocess.run(["qdbus6", "org.kde.KWin", "/Plugins", "org.kde.KWin.Plugins.LoadedPlugins"],
                           capture_output=True, text=True, timeout=3)
        return HANDS_YES if "vchands" in r.stdout.split() else HANDS_NO
    except (OSError, subprocess.SubprocessError):
        return HANDS_NO


ACT_NO = (" CLICKING AND TYPING ON THE USER'S SCREENS IS OFF for this job (they did not ask for their screen), because their "
          "screens have one pointer and one focus and the user is working on them. Work on YOUR desk instead, in "
          "parallel with them: `{desk} bring` lists their windows and Firefox tabs (read only); `{desk} bring <words "
          "from the title>` opens that page on your desk, signed in like theirs; then `{desk} return` gives the "
          "result back when you are done. For an app, start your own copy (`{desk} run <app>`). Only if the job "
          "truly cannot be done anywhere but their screen, ask: NEEDS_PERMISSION: Use your screen (mouse and "
          "keyboard) to <what>.")
SCREEN_NO = ("you do NOT have permission to look at the screen. If the task really needs it, ask with "
             "NEEDS_PERMISSION: Look at your screen (and the REASON line).")
# The user has asked in so many words for their OWN screen to be used ("use my screen", "on my monitor", "with my mouse"):
# only then may an agent click and type there. Otherwise agents act only on their own desk.
_HS = re.compile(r"\b(?:use|using|take over|control|click(?:ing)? (?:on|in)|type (?:on|into)|work (?:on|in)|do (?:it )?on)\s+"
                 r"(?:my|his|the)\s+(?:own\s+)?(?:screens?|monitors?|desktop|mouse|keyboard)\b|"
                 r"\bon my (?:screens?|monitors?)\b|\bwith my (?:mouse|keyboard)\b|\bin front of me\b", re.I)
_NEG = re.compile(r"\b(?:can'?t|cannot|can not|don'?t|do not|doesn'?t|never|stop|shouldn'?t|won'?t|not|steal|stole|took|taken|"
                  r"without|unless|no longer|prevent|block)\b", re.I)


class _HisScreen:
    """Only an explicit request ("use my screen") counts; complaints about screen takeovers never do."""
    def search(self, text):
        text = text or ""
        return _HS.search(text) if not _NEG.search(text) else None


HIS_SCREEN = _HisScreen()
# The user takes their screen back ("go to your own desk", "I'm using my main monitor", "stay off my screen"):
# a grant, once given, can be withdrawn while the agent lives.
OFF_HIS_SCREEN = re.compile(r"\b(?:(?:go|stay|work|stick|back) (?:to|on|in) (?:your|ur) (?:own )?desk|"
                            r"(?:get|stay|keep) off my (?:screens?|monitors?|mouse|keyboard)|"
                            r"(?:don'?t|do not|stop|quit) (?:use|using|touch|touching|click\w*) (?:on |in )?my "
                            r"(?:\w+ )?(?:screens?|monitors?|mouse|keyboard)|"
                            r"i'?m (?:using|(?:doing stuff|working|busy|playing) (?:on|with)) (?:my|the) (?:\w+ )?(?:screens?|monitors?|mouse|keyboard))",
                            re.I)

SCREEN_YES = ("you have permission to LOOK at the user's screens for this task, with `{vc}` (run `{vc} help` once); "
              "whether you may also click and type there is said at the end of this rule. The screens are called left, main and "
              "touch (a small touchscreen, if there is one); when they are connected from another device there is one, called remote. "
              "Looking at their screens (`{vc} shot`) is always fine. Your typing goes into the window you last "
              "clicked in, so click into the field first. "
              "`{vc} shot all` saves a picture of each and prints the paths: Read them. Actions: "
              "`{vc} click <screen> X Y`, `move`, `drag`, `scroll`, `type \"text\"`, `key ctrl+s`, `windows`; X Y "
              "are pixels in that screen's picture. BE FAST: every action waits by itself until the screen has "
              "settled and prints the path of a fresh picture, so never add `sleep` or a separate `shot` after an "
              "action; just Read the picture it printed. Put steps you are sure of into ONE call: "
              "`{vc} do click main 300 200 , key ctrl+l , type \"example.com\" , key enter` (use `wait 2` inside "
              "it only for a page load). Look once, then act; do not re-check things that plainly worked. "
              "You have your own orange pointer; never rely on it staying where you clicked. The user may be "
              "using the PC: do not click around more than the task needs, and put nothing in their way. When a "
              "file, setting or command can do the job, prefer that over clicking, and only take pictures when "
              "the job needs the screen. Pictures are deleted automatically when you finish.")
AGENT_LOG = os.path.join(config.STATE_DIR, "logs", "agents.log")


def own_rules():
    """The user's own extra rules for every agent (config.AGENT_RULES, optional): appended under HARD RULES."""
    try:
        with open(config.AGENT_RULES) as f:
            text = f.read().strip()
    except OSError:
        return ""
    lines = [l.rstrip() for l in text.splitlines() if l.strip() and not l.lstrip().startswith("#")]
    return "".join("\n" + (l if l.lstrip().startswith(("-", "*")) else "- " + l) for l in lines)


def hosts():
    """SSH host aliases -> display names (setting ssh_hosts), for where an agent is working."""
    return {str(k).lower(): str(v) for k, v in (config.load().get("ssh_hosts") or {}).items()}


_QUESTION = re.compile(r"NEEDS_ANSWER:\s*(?P<q>[^\n]+)\s*\n(?P<rest>(?:[ \t]*(?:OPTIONS|PICK|REASON):[^\n]*\n?)*)")


def parse_question(final):
    """The question an agent's reply ends with, or None:
    {"what", "why", "kind": "yesno" | "choice" | "multi" | "text", "options": [...]}"""
    final = final or ""
    q = None
    for m in _QUESTION.finditer(final):         # NEEDS_ANSWER / OPTIONS / PICK / REASON, any order after the question
        q = m
    p = None
    for m in re.finditer(r"NEEDS_PERMISSION:\s*(.+?)\s*\n\s*REASON:\s*([^\n]+)", final):     # REASON = its one line
        p = m
    if p and (not q or p.start() > q.start()):
        return {"what": p.group(1).strip(), "why": p.group(2).strip(), "kind": "yesno"}
    if not q:
        return None
    fields = {}
    for line in q.group("rest").splitlines():
        k, _, v = line.strip().partition(":")
        if k in ("OPTIONS", "PICK", "REASON"):
            fields[k] = v.strip()
    opts = []
    for o in re.split(r"\s*\|\s*|\s+/\s+", fields.get("OPTIONS", "")):
        o = re.sub(r"^\s*(?:\d+[.)]|[-*•])\s*", "", o).strip().strip("\"'")[:80]
        if o and o.lower() not in (x.lower() for x in opts):
            opts.append(o)
    opts = opts[:8]
    several = bool(re.match(r"\s*(?:several|many|multiple|more|any|some|all|yes)\b", fields.get("PICK", ""), re.I))
    kind = ("multi" if several else "choice") if len(opts) >= 2 else "text"
    if len(opts) < 2:
        opts = []
    return {"what": q.group("q").strip(), "why": re.split(r"\s*SPOKEN:", fields.get("REASON", ""))[0].strip(),
            "kind": kind, "options": opts}


_COME_BACK = re.compile(r"^\W{0,3}COME_BACK:\W{0,3}(?P<when>[^\n]+?)\s*(?:\n\W{0,3}TO:\W{0,3}(?P<todo>[^\n]+?))?\s*$", re.M)
_REMIND = re.compile(r"^\W{0,3}REMIND_USER:\W{0,3}(?P<when>[^|\n]+?)\s*\|\s*(?P<text>[^\n]+?)\s*$", re.M)
_FOLLOW_LINES = re.compile(r"^\W{0,3}(?:COME_BACK|TO|REMIND_USER):.*(?:\n|$)", re.M)
# The report says the job is not over yet ("check back in an hour", "still printing, about 2 h left"): then a small
# Claude call works out the come-back time even though the agent forgot the COME_BACK line.
LATER_HINT = re.compile(r"\b(?:check (?:back|again|on it)|come back|later (?:today|on|tonight)|tomorrow|once (?:it|the|that)\b|"
                        r"when (?:it|the|that)\b[^.]{0,40}\b(?:finish|done|complete|ready|arriv|land)|"
                        r"still (?:printing|uploading|downloading|building|running|rendering|processing|copying|syncing|"
                        r"propagating|pending|waiting|in progress)|"
                        r"(?:eta|remaining|left to go|to go)\b|in (?:about |around |roughly )?(?:\d+|an?|a few|a couple of) "
                        r"(?:min|minutes|hours?|hrs?)\b|(?:\d+|an?) (?:min|minutes|hours?) (?:left|remaining|more|to go)|"
                        r"try again (?:in|later|after)|wait(?:ing)? (?:for|until|on))", re.I)


def parse_followups(final):
    """COME_BACK / TO and REMIND_USER lines at the end of an agent's reply.
    -> (come_back, reminders, text without those lines); come_back = {"when", "todo"}, "never" or None"""
    final = final or ""
    cb = None
    for m in _COME_BACK.finditer(final):
        when = m.group("when").strip().strip("*_\"'")
        if re.fullmatch(r"(?:never|no|none|cancel(?:led)?|not needed)\.?", when, re.I):
            cb = "never"
        else:
            cb = {"when": when, "todo": (m.group("todo") or "").strip().strip("*_\"'")}
    rem = [{"when": m.group("when").strip().strip("*_\"'"), "text": m.group("text").strip().strip("*_\"'")}
           for m in _REMIND.finditer(final)]
    return cb, rem, _FOLLOW_LINES.sub("", final).rstrip()


def infer_followups(cfg, task, report):
    """The agent wrote no COME_BACK / REMIND_USER line, but its report sounds like the job goes on later. Ask Claude
    (small, fast) whether something must be checked or done later. -> (come_back, reminders) like parse_followups"""
    if not LATER_HINT.search(report or "") or not llm.cloud_ok():
        return None, []
    try:
        j = llm.quick(cfg, f"Job the user gave the agent: {task[:600]}\n\nThe agent's final report (time now "
                      f"{time.strftime('%-I:%M %p')}):\n{report[-2500:]}",
                      system="Decide whether this finished agent run leaves something that must happen LATER. "
                      "come_back = the agent itself should look again later because the job waits on something "
                      "that is still in progress (a print, upload, download, build, reply, cooldown) and the user would "
                      "want to hear how it ended; give when (\"in 40 minutes\" or \"at 3:15 pm\", just after the "
                      "thing should be done; use any ETA in the report) and todo (what to check or do then, "
                      "standing on its own). remind = things only THE USER must do at a time (take a print off, swap "
                      "filament), each {\"when\", \"text\"}. Nothing pending, the job is simply done, or it failed "
                      "for good = come_back null and remind []. Do not invent waits. "
                      'Shape: {"come_back": {"when": "...", "todo": "..."} | null, "remind": [...]}', as_json=True,
                      timeout=30)
    except Exception as e:  # noqa: BLE001
        log_quiet(f"infer_followups failed: {e}")
        return None, []
    cb = j.get("come_back") if isinstance(j, dict) else None
    cb = cb if isinstance(cb, dict) and cb.get("when") and cb.get("todo") else None
    rem = [r for r in (j.get("remind") or [] if isinstance(j, dict) else [])
           if isinstance(r, dict) and r.get("when") and r.get("text")]
    return cb, rem


def log_quiet(text):
    try:
        os.makedirs(os.path.dirname(AGENT_LOG), exist_ok=True)
        with open(AGENT_LOG, "a") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + text + "\n")
    except OSError:
        pass


_ORD = {"first": 1, "second": 2, "third": 3, "fourth": 4, "fifth": 5, "sixth": 6, "seventh": 7, "eighth": 8,
        "1st": 1, "2nd": 2, "3rd": 3, "4th": 4, "5th": 5, "6th": 6}
_CARD = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8}
_OPT_FILLER = set("the a an option options number choice pick picked choose take go with use i id i'd ill i'll want "
              "like please lets let's do that this one ones and or plus also both of them it is its it's would "
              "be just um uh okay ok yeah yes sure".split())


def _words(t):
    return re.findall(r"[a-z0-9]+(?:'[a-z]+)?", (t or "").lower())


def match_options(text, options, multi=False):
    """Which of the options a spoken or typed reply picks: ["Printer B"], [] when it is not (only) a pick.
    "2", "the second one", "printer b", "first and third", "both", "all of them"."""
    if not options or not (text or "").strip():
        return []
    words = _words(text)
    if not words or re.search(r"\b(?:not|no|none|neither|nor|except|but|don'?t|without|instead|other)\b", text, re.I):
        return []
    low = " " + " ".join(words) + " "
    if multi and re.fullmatch(r"\s*(?:(?:yes |ok |okay )?(?:all|every|everything)(?: of)?(?: them| those| these| one| ones| options)?)\s*", low):
        return list(options)
    if len(options) == 2 and multi and re.fullmatch(r"(?:yes |ok |okay )?both(?: of)?(?: them| those| these)?", low.strip()):
        return list(options)
    picked, used = [], set()
    # option names first (they may contain numbers: "Model 2")
    full = [o for o in options if _words(o) and all(w in words for w in _words(o))]
    for o in full or options:       # every word of the name said beats a match without its small words ("Printer A")
        ow = [w for w in _words(o) if w not in _OPT_FILLER] or _words(o)
        if ow and (" " + " ".join(_words(o)) + " " in low or all(w in words for w in ow)):
            picked.append(o)
            used.update(_words(o))
    if not picked:
        # a reply that is only part of one option's name ("the mini" for "Printer mini")
        content = [w for w in words if w not in _OPT_FILLER and w not in _ORD and w not in _CARD and not w.isdigit()]
        if content:
            hits = [o for o in options if all(w in _words(o) for w in content)]
            if len(hits) == 1:
                picked, used = hits, set(content)
    # numbers: "2", "the second one", "option three", "the last one"
    nums = []
    for i, w in enumerate(words):
        n = _ORD.get(w) or (int(w) if w.isdigit() and len(w) < 3 else None)
        if n is None and w in _CARD and not (w == "one" and i and (words[i - 1] in _ORD or words[i - 1] in ("last", "this", "that", "other"))):
            n = _CARD[w]
        if w == "last" and i + 1 <= len(words):
            n = len(options)
        if n and w not in used and 1 <= n <= len(options):
            nums.append(n)
            used.add(w)
    for n in nums:
        if options[n - 1] not in picked:
            picked.append(options[n - 1])
    leftover = [w for w in words if w not in used and w not in _OPT_FILLER and w not in _ORD and w not in _CARD
                and w != "last" and not w.isdigit()]
    if not picked or len(leftover) > 2 or (not multi and len(picked) > 1):
        return []
    return [o for o in options if o in picked]


def places_in(name, inp):
    """Where a tool call works: 'this PC', 'server1', 'server1 · CT 101', 'agent desk', 'your screens', 'the web'…"""
    cmd = " ".join(str(inp.get(k) or "") for k in ("command", "url", "query"))
    out = []
    if name.startswith("mcp__") and name.count("__") >= 2:
        out.append(name.split("__")[1].replace("claude_ai_", "").replace("_", " "))
    elif name in ("WebSearch", "WebFetch"):
        out.append("the web")
    elif name == "SendMessage":
        out.append(f"talking to {inp.get('to', 'another Claude')}")
    if "vc-desk" in cmd:
        out.append("agent desk")
    if "vc-screen" in cmd:
        out.append("your screens")
    known = hosts() if "ssh" in cmd else {}
    for m in re.finditer(r"\bssh\s+(?:-\S+\s+)*(?:root@)?([A-Za-z][\w.-]*)", cmd):
        host = known.get(m.group(1).lower(), m.group(1))
        rest = cmd[m.end():m.end() + 200]
        ct = re.search(r"\bpct\s+(?:exec|enter|push|pull|config|reboot|start|stop|set)\s+(\d+)", rest)
        vm = re.search(r"\bqm\s+\w+\s+(\d+)", rest)
        out.append(host + (f" · CT {ct.group(1)}" if ct else f" · VM {vm.group(1)}" if vm else ""))
    if not out and name in ("Bash", "Read", "Write", "Edit", "Glob", "Grep"):
        out.append("this PC")
    return out


def pid_is_agent(pid, session):
    """True while pid is still this agent's claude process. After a daemon restart the pid comes from agents.json:
    if that agent ended meanwhile, the number may belong to some other program by now, which must never be
    followed forever or sent a kill."""
    try:
        with open(f"/proc/{pid}/stat") as f:
            if f.read().split(") ", 1)[1][:1] == "Z":
                return False
        with open(f"/proc/{pid}/cmdline", "rb") as f:
            cmd = f.read().decode(errors="replace")
        return "claude" in cmd and (not session or session in cmd)
    except (OSError, IndexError, TypeError):
        return False


def agent_log(agent, text):
    """One line per thing an agent does, kept in one file so it can be read back later."""
    try:
        if os.path.exists(AGENT_LOG) and os.path.getsize(AGENT_LOG) > 5_000_000:
            os.replace(AGENT_LOG, AGENT_LOG + ".1")
        with open(AGENT_LOG, "a") as f:
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} [{agent.id}] {text}\n")
    except OSError:
        pass


_FILLER = re.compile(r"^(please |can you |could you |go and |go |i want you to |i need you to |look into |work on |"
                     r"plan and carry out |carry out )+", re.I)


def short_title(text, words=4, limit=30):
    """A short, speakable name from a job description: first few words, no filler, never mid-word."""
    t = _FILLER.sub("", " ".join((text or "").split()).split("\n")[0]).strip(" .,:;\"'")
    out = []
    for w in t.split():
        if len(" ".join(out + [w])) > limit or len(out) >= words:
            break
        out.append(w)
    t = " ".join(out) or t[:limit]
    return t[:1].upper() + t[1:]


def is_long_title(t):
    """Too long to say out loud: more than 4 words, or over 30 characters (ignores a Check-in:/Continue: prefix)."""
    t = re.sub(r"^(Check-in|Continue):\s*", "", t or "")
    return len(t.split()) > 4 or len(t) > 30


CUT_LOCK = threading.Lock()       # around an agent's _urgent: set by an interrupt, taken when the run ends
SAME_STOP = 3.0                   # s: the same words sent "now" again within this time are one interrupt


def unchecked_only(ev):
    """A run that finished with a real report is marked is_error when auto mode could not check some of its actions
    (they simply did not run). It showed as FAILED, and the question at its end was never asked. -> that note, or "" for
    a real error, a limit, or a run that was cut off."""
    errors = [str(e) for e in ev.get("errors") or []]
    if not ev.get("is_error") or ev.get("subtype") != "success" or ev.get("terminal_reason") != "completed" or \
            ev.get("api_error_status") or not str(ev.get("result") or "").strip() or \
            not errors or not all("[auto_mode_unchecked]" in e for e in errors):
        return ""
    return " ".join(errors).replace("[auto_mode_unchecked]", "").strip()


class Agent:
    unchecked = ""                      # actions of the last run that auto mode could not check (they did not run)

    def __init__(self, manager, task, model, screen=False, resume=None, title=None, cwd=None, effort=None):
        self.m = manager
        self.id = uuid.uuid4().hex[:6]
        self.task = task
        self.title = title or short_title(task)
        self.model = model
        self.effort = effort or llm.effort_for(config.load(), model)     # how hard it thinks
        self.screen = screen
        self.his_screen = bool(HIS_SCREEN.search(task or ""))     # may click and type on THE USER'S screens
        self.cwd = cwd if cwd and os.path.isdir(cwd) else config.HOME
        self.session = resume or str(uuid.uuid4())
        self.fresh = resume is None
        self.work = os.path.join(config.STATE_DIR, "agents", time.strftime("%Y%m%d-%H%M%S-") + self.id)
        os.makedirs(self.work, exist_ok=True)
        self.status = "starting"        # starting running waiting done failed stopped
        self.log = []                   # short lines for the panel
        self.report = ""
        self.spoken = ""
        self.ask = None                 # {"what":..., "why":...} while waiting for permission
        self.started = time.time()
        self.ended = None
        self.proc = None
        self.pid = None                 # the claude process (its own scope + session; survives daemon restarts)
        self.desk = None                # its agent desk (1..agent_desks setting), given at each run
        self.stream = None              # its event file for the current run
        self.run_n = 0
        self.back_at, self.back_todo, self.back_n = 0, "", 0      # when it comes back by itself, for what, how often it did
        self.followups = (None, [])     # COME_BACK / REMIND_USER lines of its last report
        self._stop = False
        # spoken progress updates while it works
        self.note = None                # latest UPDATE line the agent wrote that has not been spoken yet
        self.steps_new = 0              # log lines since the last spoken update (0 = nothing new to report)
        self.since = []                 # those log lines, for a summary when the agent wrote no UPDATE
        self.last_update = self.started
        self.updates = []               # [(time, text)] what was said
        self.inbox = os.path.join(self.work, "inbox.txt")   # the user's words for it while it runs (see bin/vc-agent-inbox)
        self.told = []                  # [(time, words)] everything they said to it after it started
        self.where = []                 # every place it has worked, most recent last ("server1 · CT 101", "agent desk")
        self.here = []                  # where its latest step was

    def write_desk(self):
        """<work>/desk = the desk it was given; vc-desk uses that one even if the agent sets VC_DESK itself."""
        try:
            os.makedirs(self.work, exist_ok=True)
            with open(os.path.join(self.work, "desk"), "w") as f:
                f.write(str(self.desk or 1))
        except OSError:
            pass

    def show_on_desk(self):
        """Start (or switch) the live activity view on this agent's desk, in the background: everything it does,
        not only browser work, so the user can watch it there. A detached unit: survives deskhand restarts."""
        def go():
            try:
                r = subprocess.run([os.path.join(config.ROOT, "bin", "vc-desk"), "activity", self.id],
                                   env=dict(clean_env(), VC_DESK=str(self.desk)), capture_output=True, text=True,
                                   timeout=60, stdin=subprocess.DEVNULL)
                if r.returncode:
                    agent_log(self, f"(desk activity view failed: {(r.stderr or r.stdout).strip()[-200:]})")
            except (OSError, subprocess.TimeoutExpired) as e:
                agent_log(self, f"(desk activity view failed: {e})")
        threading.Thread(target=go, daemon=True).start()

    def public(self):
        return {"id": self.id, "title": self.title, "task": self.task, "model": self.model,
                "effort": getattr(self, "effort", ""), "status": self.status,
                "log": self.log[-60:], "report": self.report, "screen": self.screen, "his_screen": self.his_screen, "spoken": self.spoken, "ask": self.ask,
                "started": self.started, "ended": self.ended, "session": self.session,
                "updates": self.updates[-10:], "told": self.told[-10:], "cwd": self.cwd, "work": self.work,
                "cut_off": getattr(self, "cut_off", False), "limit_paused": getattr(self, "limit_paused", False),
                "where": self.where, "here": self.here,
                "desk": self.desk, "back_at": getattr(self, "back_at", 0), "back_todo": getattr(self, "back_todo", ""),
                "back_n": getattr(self, "back_n", 0),
                "pid": self.pid, "stream": self.stream, "run_n": self.run_n, "desk": self.desk}

    @classmethod
    def restore(cls, manager, d):
        """An agent from before the daemon restarted. A run cut off by the restart counts as stopped; its session
        is still there, so telling it something picks it back up."""
        a = cls.__new__(cls)
        a.m, a.id, a.task, a.title, a.model = manager, d["id"], d["task"], d["title"], d["model"]
        a.effort = d.get("effort") or llm.effort_for(config.load(), a.model)
        a.screen, a.session, a.fresh = bool(d.get("screen")), d["session"], False
        a.cwd = d.get("cwd") if d.get("cwd") and os.path.isdir(d["cwd"]) else config.HOME
        base = os.path.join(config.STATE_DIR, "agents")
        found = [x for x in (os.listdir(base) if os.path.isdir(base) else []) if x.endswith("-" + a.id)]
        a.work = d.get("work") or (os.path.join(base, sorted(found)[-1]) if found else os.path.join(base, "restored-" + a.id))
        os.makedirs(a.work, exist_ok=True)
        a.status = d["status"] if d["status"] in ("done", "failed", "stopped", "waiting") else "stopped"
        a.log, a.report, a.spoken, a.ask = list(d.get("log") or []), d.get("report", ""), d.get("spoken", ""), d.get("ask")
        if a.ask and a.ask.get("why"):         # older runs let the spoken summary leak into the reason
            a.ask["why"] = re.split(r"\n|\s*SPOKEN:", a.ask["why"])[0].strip()
        a.pid, a.stream, a.run_n = d.get("pid"), d.get("stream"), d.get("run_n") or 0
        a.desk = d.get("desk")
        a.back_at, a.back_todo, a.back_n = d.get("back_at") or 0, d.get("back_todo") or "", d.get("back_n") or 0
        a.reattach = d["status"] in ("starting", "running") and bool(a.stream and a.pid) and os.path.exists(a.stream)
        if a.reattach:                     # it kept running on its own while the daemon restarted
            a.status = "running"
        a.limit_paused = bool(d.get("limit_paused")) and not a.reattach
        a.cut_off = not a.reattach and not a.limit_paused and (bool(d.get("cut_off")) or (a.status == "stopped" and d["status"] in
                                                                     ("starting", "running")))
        if a.cut_off:
            a.log.append("(cut off when deskhand restarted)")
        a._keep_his_screen(bool(d.get("his_screen")) if "his_screen" in d else False)
        a.started, a.ended = d["started"], d.get("ended") or time.time()
        if a.status == "waiting":
            a.ended = None
        a.proc, a._stop = None, False
        if a.reattach:
            a.ended = None
        a.note, a.steps_new, a.since, a.last_update = None, 0, [], time.time()
        a.updates = [tuple(x) for x in d.get("updates") or []]
        a.told = [tuple(x) for x in d.get("told") or []]
        a.inbox = os.path.join(a.work, "inbox.txt")
        a.where, a.here = list(d.get("where") or []), list(d.get("here") or [])
        if not a.where:                  # from before places were tracked: work them out from its log
            for ln in a.log:
                m = re.match(r"▸ (\S+): (.*)", ln)
                if m:
                    for p_ in places_in(m.group(1), {"command": m.group(2)}):
                        if p_ in a.where:
                            a.where.remove(p_)
                        a.where.append(p_)
        return a

    def _line(self, text):
        text = " ".join(str(text).split())
        if text:
            self.log.append(text[:220])
            self.log = self.log[-400:]
            self.steps_new += 1
            self.since = (self.since + [text[:300]])[-25:]
            agent_log(self, text[:2000])
            self.m.changed(self)

    def take_update(self):
        """-> (its own UPDATE line or None, the steps since the last update); marks them as reported."""
        note, steps = self.note, self.since
        self.note, self.since, self.steps_new = None, [], 0
        self.last_update = time.time()
        return note, steps

    def spoke(self, text):
        self.updates.append((time.time(), text))
        agent_log(self, f"SAID UPDATE: {text}")
        self.m.changed(self)

    def start(self, prompt):
        threading.Thread(target=self._run, args=(prompt,), daemon=True).start()

    def _run(self, prompt):
        """(thread) Run it, and go on for as long as an ending brings the next prompt (an interrupt, late words).
        A loop: each carry-on used to be a call inside the last one: ~330 interrupts hit Python's recursion
        limit, the thread died and the agent stayed "running" for ever."""
        while prompt is not None:
            prompt = self._run_once(prompt)

    def follow_again(self, quiet_until=0):
        """(thread) After a daemon restart: follow the run that is still going, then carry on as usual."""
        self._run(self._follow(quiet_until))

    def _run_once(self, prompt):
        """One claude run, start to end. -> the next prompt, or None when it is over"""
        vc = os.path.join(config.ROOT, "bin", "vc-screen")
        rules = RULES.format(drive=os.path.join(config.ROOT, "bin", "vc-drive"), launch=os.path.join(config.ROOT, "bin", "vc-launch"), work=self.work, desk=os.path.join(config.ROOT, "bin", "vc-desk"), howto=config.HOWTO_DIR, own_rules=own_rules(), screen=(SCREEN_YES.format(vc=vc, desk=os.path.join(config.ROOT, "bin", "vc-desk"))
                                     + (ACT_YES.format(hands=_hands_note())
                                        if self.his_screen else ACT_NO.format(desk=os.path.join(config.ROOT, "bin", "vc-desk"))))
                             if self.screen else SCREEN_NO)
        flag = os.path.join(self.work, "user-screen-ok")       # vc-screen reads it
        if self.his_screen:
            open(flag, "w").close()
        elif os.path.exists(flag):
            os.unlink(flag)
        shots = os.path.join(self.work, "screen")
        env = clean_env()
        env["VC_SCREEN_DIR"] = shots
        env["VC_AGENT_INBOX"] = self.inbox
        env["VC_AGENT_WORK"] = self.work
        self.desk = self.m.desk_for(self)
        env["VC_DESK"] = str(self.desk)           # its own desk: agents never fight over one
        self.write_desk()
        if not self.title.startswith("Check-in:"):  # show all of its work on that desk: commands, SSH, VMs
            self.show_on_desk()
        hook = os.path.join(config.ROOT, "bin", "vc-agent-inbox")
        settings = os.path.join(self.work, "settings.json")
        with open(settings, "w") as f:
            guard = os.path.join(config.ROOT, "bin", "vc-agent-guard")
            json.dump({"hooks": {"PostToolUse": [{"matcher": "*", "hooks": [{"type": "command", "command": hook}]}],
                                 "PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": guard}]}]}},
                      f)
        agent_log(self, f"=== {'START' if self.fresh else 'CONTINUE'} \"{self.title}\" model={self.model} effort={self.effort} "
                        f"screen={'yes' if self.screen else 'no'} session={self.session} folder={self.work}")
        agent_log(self, "PROMPT: " + " ".join(prompt.split())[:3000])
        cmd = ["claude", "-p", prompt, "--model", llm.model_id(self.model), "--effort", self.effort or "medium",
               "--permission-mode", "auto",
               "--output-format", "stream-json", "--verbose", "--append-system-prompt", rules,
               "--settings", settings]
        if self.fresh:
            cmd += ["--session-id", self.session, "-n", f"Voice: {self.title}"]
        else:
            cmd += ["--resume", self.session]
        self.fresh = False
        self.status, self.ask = "running", None
        self.m.changed(self)
        # The agent runs in its own systemd scope and session and writes its events to a file, so it does not
        # depend on this daemon: restarting deskhand never cuts it off. A new daemon picks the file back up.
        self.run_n = getattr(self, "run_n", 0) + 1
        self.stream = os.path.join(self.work, f"stream-{self.run_n}.jsonl")
        errf = os.path.join(self.work, f"stderr-{self.run_n}.txt")
        try:
            with open(self.stream, "w") as so, open(errf, "w") as se:
                self.proc = subprocess.Popen(
                    ["systemd-run", "--user", "--scope", "--quiet", "--collect", "--slice=app.slice", "--"] + cmd,
                    stdout=so, stderr=se, cwd=self.cwd, env=env, stdin=subprocess.DEVNULL, start_new_session=True)
            self.pid = self.proc.pid
            self.m.save()
        except OSError as e:
            return self._finish("", str(e))
        return self._follow()

    def _redirect(self, text):
        """NOT_FOR_ME: lines -> a separate agent (a message relayed to the wrong agent must never be lost)."""
        self.redirected = getattr(self, "redirected", set())
        for task in re.findall(r"^\W{0,3}NOT_FOR_ME:\W{0,3}(.+?)\s*$", text or "", re.M):
            task = task.strip("*_ ")
            if len(task) > 8 and task not in self.redirected and self.m.on_redirect:
                self.redirected.add(task)
                agent_log(self, f"=== NOT FOR ME, handed back: {task}")
                self.m.on_redirect(self, task)

    def _alive(self):
        if self.proc is not None:
            return self.proc.poll() is None
        return pid_is_agent(self.pid, self.session)   # picked up after a restart: not our child, so look in /proc

    def _follow(self, quiet_until=0):
        """Read the agent's event file as it grows until the agent exits. Events before quiet_until (bytes) were
        already shown by the daemon before a restart: they are read only for the final result. -> like _finish"""
        final, err, got_result = "", "", False
        try:
            f = open(self.stream)
        except (OSError, TypeError) as e:
            return self._finish("", f"its output file is gone ({e})")
        buf = ""
        with f:
            while True:
                chunk = f.readline()
                if chunk:
                    buf += chunk
                    if not buf.endswith("\n"):
                        continue
                    raw, buf = buf, ""
                    quiet = f.tell() <= quiet_until
                elif self._alive():
                    time.sleep(0.25)
                    continue
                else:
                    rest = f.read()
                    if not rest:
                        break
                    buf += rest
                    continue
                try:
                    ev = json.loads(raw)
                except ValueError:
                    continue
                t = ev.get("type")
                if t == "assistant" and not quiet:
                    for block in ev.get("message", {}).get("content", []):
                        if block.get("type") == "text" and block.get("text", "").strip():
                            body = block["text"].strip()
                            self._redirect(body)
                            ups = re.findall(r"^\W{0,3}UPDATE:\W{0,3}(.+?)\s*$", body, re.M)
                            if ups:
                                self.note = ups[-1].strip("*_ ")[:300]
                            self._line(body.splitlines()[0])
                        elif block.get("type") == "tool_use":
                            inp = block.get("input") or {}
                            got = list(dict.fromkeys(f"agent desk {self.desk or 1}" if g == "agent desk" else g
                                                     for g in places_in(block.get("name") or "", inp)))
                            if got:
                                self.here = got
                                for p_ in got:
                                    if p_ in self.where:
                                        self.where.remove(p_)
                                    self.where.append(p_)
                                self.where = self.where[-8:]
                            what = inp.get("description") or inp.get("command") or inp.get("file_path") or \
                                inp.get("query") or inp.get("pattern") or ""
                            self._line(f"▸ {block.get('name')}: {what}")
                elif t == "result":
                    got_result = True
                    final = ev.get("result") or ""
                    if not quiet:
                        self._redirect(final)
                    # One run can hold several results: a background task wakes the session after a result (e.g.
                    # a usage-limit result, then a successful one after the reset). Only the
                    # LAST result counts, so a later success clears an earlier error.
                    self.unchecked = unchecked_only(ev)
                    err = str(final or ev.get("subtype") or "error") if ev.get("is_error") and not self.unchecked else ""
        if self.proc is not None:
            self.proc.wait()
        if not got_result and not self._stop:
            try:
                tail = open(os.path.join(self.work, f"stderr-{self.run_n}.txt")).read().strip()[-400:]
            except OSError:
                tail = ""
            err = tail or "it stopped without finishing"
        return self._finish(final, err)

    def _finish(self, final, err):
        """-> the prompt to carry on with straight away, or None when this really is the end"""
        with CUT_LOCK:
            urgent = getattr(self, "_urgent", None)
            self._urgent = None
        if urgent and not self._stop:
            late = self._take_inbox()
            words = " / ".join(f'"{w}"' for w in late + [urgent])
            return (f"The user stopped your last step to tell you something right now: {words}\nYour last step "
                    "was cut off part way: check what it did if that matters. Take their words into account "
                    "and carry on; finish as usual (report, then SPOKEN).")
        shots = os.path.join(self.work, "screen")
        self.ended = time.time()
        shutil.rmtree(shots, ignore_errors=True)         # screenshots are only for the task: never kept
        try:
            os.unlink(os.path.join(config.RUN_DIR, "desk-preview.png"))
        except OSError:
            pass
        for root, _dirs, files in os.walk(self.work):
            for fn in files:
                if fn.lower().endswith((".png", ".jpg", ".jpeg", ".webp")):
                    try:
                        os.unlink(os.path.join(root, fn))
                    except OSError:
                        pass
        late = self._take_inbox()
        if late and not self._stop and not err:
            agent_log(self, f"=== {len(late)} message(s) arrived as it finished: carrying on with them")
            self.report = re.sub(r"\n?SPOKEN:.*$", "", final.strip(), flags=re.S).strip()
            self.ended = None
            return ("While you were finishing, the user said: " + " / ".join(f'"{w}"' for w in late)
                    + "\nTreat that as part of their request and carry on; finish as usual.")
        hit = (final or "").strip() if llm.LIMIT_ANSWER.match((final or "").strip()) else \
            (err if err and llm.LIMIT_RE.search(err) and len(err) < 400 else "")
        if hit and not self._stop:
            # Claude's usage limit stopped it part way: nothing failed, it carries on in the same session once the
            # limit resets (the daemon resumes it)
            llm.note_cloud(hit)
            self.status, self.limit_paused, self.report = "stopped", True, hit
            self.spoken = f"{llm.cloud_why() or 'Claude hit its usage limit'}, so {self.title.rstrip('.')} is paused. " \
                          "I'll pick it back up when Claude's back."
        elif self._stop:
            self.status = "stopped"
            self.spoken = ""
        elif err:
            self.status, self.report = "failed", err
            self.spoken = "That task failed. The details are in the panel."
        else:
            final = re.sub(r"^\W{0,3}UPDATE:.*\n?", "", final, flags=re.M)     # progress lines belong to the run
            final = re.sub(r"^\W{0,3}NOT_FOR_ME:.*\n?", "", final, flags=re.M)
            cb, rem, final = parse_followups(final)     # COME_BACK / REMIND_USER: taken out of what is said
            self.report = final.strip()
            q = parse_question(final)
            if q:
                self.status, self.ended = "waiting", None
                self.ask = q
            else:
                if cb is None and not rem and not self.title.startswith("Check-in:"):
                    cb, rem = infer_followups(config.load(), self.task, final)   # it forgot the lines
                    if cb or rem:
                        agent_log(self, f"=== no COME_BACK line, but the report says it goes on later: {cb} {rem}")
                self.followups = (cb, rem)              # the daemon turns these into timers (it owns them)
                self.status = "done"
                s = re.search(r"SPOKEN:\s*(.+?)\s*$", final, re.S)
                self.spoken = (s.group(1).strip() if s else
                               " ".join(re.split(r"(?<=[.!?])\s+", final.strip())[:2]))[:500]
                self.report = re.sub(r"\n?SPOKEN:.*$", "", self.report, flags=re.S).strip()
        if self.unchecked and self.status in ("done", "waiting"):
            agent_log(self, f"=== note: {self.unchecked}")
            self.report = f"{self.report}\n\n(Note: {self.unchecked})".strip()
        agent_log(self, f"=== {self.status.upper()} after {int(self.ended and self.ended - self.started or time.time() - self.started)} s"
                        + ((f" — asks ({self.ask['kind']}): {self.ask['what']} ({self.ask['why']})"
                            + (" options: " + " | ".join(self.ask["options"]) if self.ask.get("options") else "")
                            if self.ask.get("kind", "yesno") != "yesno" else
                            f" — wants permission: {self.ask['what']} ({self.ask['why']})") if self.ask else ""))

        if self.report:
            agent_log(self, "REPORT: " + self.report.replace("\n", "\n    ")[:6000])
        self.m.changed(self, finished=True)

    def _take_inbox(self):
        try:
            with open(self.inbox) as f:
                words = [w for w in f.read().split("\n\n") if w.strip()]
            os.unlink(self.inbox)
            return words
        except OSError:
            return []

    def tell(self, words, now=False):
        """The user said something to this agent. Running: it gets the words after its next tool call (or as it
        finishes). Waiting on a question: that is their answer. Finished or stopped: the same session carries on
        with them, so it keeps everything it knew. -> "running" | "answered" | "resumed" """
        words = " ".join(str(words).split())
        if now and self.status in ("starting", "running"):     # the same "stop" again and again is one stop
            last, at = getattr(self, "_last_now", ("", 0))
            self._last_now = (words, time.time())
            if words == last and time.time() - at < SAME_STOP:
                return "interrupted"
        self.told.append((time.time(), words))
        agent_log(self, f"USER SAID: {words}")
        if OFF_HIS_SCREEN.search(words):
            self.revoke_his_screen()
            words += "  [The user took their screen back: clicking and typing on their screens is OFF again. Use your own desk.]"
        elif HIS_SCREEN.search(words) and not self.his_screen:   # "do it on my screen": allowed from now on
            self.screen = self.his_screen = True
            open(os.path.join(self.work, "user-screen-ok"), "w").close()
            self.m.save()
            words += "  [The user has asked for their own screen: you may now click and type on their screens with vc-screen.]"
        if now and self.status == "running" and self.pid and self._alive():
            return self._interrupt(words)
        return self._tell_later(words)

    def send_queued_now(self):
        """Ctrl+Enter on an empty box in Watch live: the messages already queued for it (inbox.txt, not yet read)
        go to it right now, cutting its current step short, as if they had been sent with Ctrl+Enter.
        -> "interrupted" | "nothing" (nothing queued, or it is not running: then they wait as before)"""
        if not (self.status == "running" and self.pid and self._alive()):
            return "nothing"
        queued = self._take_inbox()
        if not queued:
            return "nothing"
        agent_log(self, f"USER SENT {len(queued)} QUEUED MESSAGE(S) NOW")
        return self._interrupt(" / ".join(queued))

    def _interrupt(self, words):
        """Cut its current step short and carry on with their words straight away."""
        with CUT_LOCK:
            waiting = getattr(self, "_urgent", None)
            self._urgent = words if not waiting else waiting if words in waiting else f"{waiting} / {words}"
            if waiting and getattr(self, "_cut_pid", None) == self.pid:   # this run is already being cut short
                return "interrupted"
            self._cut_pid = self.pid
        agent_log(self, "=== INTERRUPTED by the user: carrying on with their message now")
        # Only ever signal THIS run. As soon as it exits, _finish() starts the carry-on run, and self.pid /
        # self.proc then belong to that new run: checking self._alive() here used to SIGTERM the new run
        # a second later, so every interrupt ended as "That task failed".
        old_pid, old_proc = self.pid, self.proc
        try:
            os.killpg(old_pid, signal.SIGINT)
        except OSError:
            pass
        def _make_sure():
            time.sleep(3)
            still = old_proc.poll() is None if old_proc is not None else pid_is_agent(old_pid, self.session)
            if still:
                try:
                    os.killpg(old_pid, signal.SIGTERM)
                except OSError:
                    pass
        threading.Thread(target=_make_sure, daemon=True).start()
        self.m.changed(self)
        return "interrupted"

    def _tell_later(self, words):
        """Not an interrupt: read after its next tool call, answered, resumed or kept for later."""
        if not llm.cloud_ok() and not (self.status in ("starting", "running") and self._alive()):
            # Claude is out: it cannot start again yet. Keep their words; it gets them when it resumes.
            with open(self.inbox, "a") as f:
                f.write(words + "\n\n")
            if self.status != "waiting":
                self.status = "stopped"
            self.limit_paused = True
            self.m.changed(self)
            return "queued"
        if self.status in ("starting", "running"):        # read after its next tool call, or as it finishes
            with open(self.inbox, "a") as f:
                f.write(words + "\n\n")
            self.m.changed(self)
            return "running"
        if self.status == "waiting":
            self.answer(None, words)
            return "answered"
        stale = getattr(self, "stale_since", None)
        self.stale_since = None
        late = self._take_inbox() if stale else []       # (unshelved: what they said while Claude was out)
        self.resume((f"This job was paused by Claude's usage limit {max(1, int((time.time() - stale) // 86400))} "
                     "day(s) ago and saved for later. Things may have changed since: check the current state of "
                     "what you were working on before you carry on.\n" if stale else "")
                    + (f"While Claude was out the user had said: " + " / ".join(f'"{w}"' for w in late) + "\n" if late else "")
                    + f"The user came back to this task and said: \"{words}\"\nCarry on from where you left off, taking "
                    "that into account. Finish as usual (report, then SPOKEN)."
                    + (f" You had planned to come back by yourself at "
                       f"{time.strftime('%-I:%M %p', time.localtime(self.back_at))} to: {self.back_todo}. That plan "
                       "stands unless you write a new COME_BACK / TO, or COME_BACK: never if it is no longer needed."
                       if getattr(self, "back_at", 0) > time.time() else ""))
        return "resumed"

    def handover(self, why=""):
        """What a cut-off agent is told when it carries on: a summary of where it was."""
        mins = int((time.time() - self.started) // 60)
        steps = [x for x in self.log if not x.startswith("(cut off")][-15:]
        parts = [
            why or "deskhand (the program that runs you) was restarted while you were working, so your run was cut "
            "off part way through a step. Nothing else changed. Pick the job back up from where you were.",
            f"\nTHE JOB (the user's words): {self.task[:1500]}",
            f"\nYou have been on it {mins} minutes."]
        if self.told:
            parts.append("\nWhat the user told you along the way:\n" + "\n".join(f"- {w}" for _t, w in self.told[-8:]))
        if self.updates:
            parts.append("\nProgress you reported:\n" + "\n".join(f"- {u}" for _t, u in self.updates[-6:]))
        if self.where:
            parts.append("\nWhere you have been working: " + ", ".join(self.where))
        if steps:
            parts.append("\nYour last steps before the cut (the final one may not have finished):\n"
                         + "\n".join(f"  {x}" for x in steps))
        parts.append(
            "\nFIRST check the state of whatever that last step touched (look, do not assume it finished or failed), "
            "redo it only if it did not finish, then carry on with the rest of the job. Anything still needing their "
            "permission still needs it. Finish as usual (report, then SPOKEN).")
        return "\n".join(parts)

    def resume(self, prompt):
        """Carry on in the same Claude session (it keeps everything it knew)."""
        self._stop = False
        self.cut_off = False
        self.limit_paused = False
        self.report, self.spoken, self.ended, self.ask = "", "", None, None
        self.status = "starting"
        self.last_update = time.time()
        self.start(prompt)

    def answer(self, yes, words=""):
        """Reply to a permission request (yes/no, or an answer in their own words) and carry on."""
        if self.status != "waiting":
            return
        if self.ask and self.ask.get("kind", "yesno") != "yesno":
            # a choice or an open question: a bare yes/no is passed on as their words, a reply that names options
            # is a pick ("the second one", "printer b", "both")
            words = words or ("yes" if yes else "no")
            picks = match_options(words, self.ask.get("options") or [], self.ask.get("kind") == "multi")
            if picks:
                return self.choose(picks, said=words)
            agent_log(self, f"ANSWER: {words}")
            return self.start(f"You asked: {self.ask['what']}. They answered in their own words: \"{words}\". Use that "
                              "as their answer and carry on (if it truly does not answer the question, ask again).")
        what = self.ask["what"] if self.ask else ""
        hand_off = bool(re.match(r"\s*(?:get|have)\b.*\bfrom you\b", what, re.I))   # something only THE USER can do
        wants_his = bool(re.search(r"\bscreen\b", what, re.I) and re.search(r"\buse\b|mouse|keyboard|click|type", what, re.I))
        had = self.his_screen
        if words:
            agent_log(self, f"ANSWER: {words}")
            if OFF_HIS_SCREEN.search(words):
                self.revoke_his_screen()
            elif re.search(r"\bscreen\b", what, re.I) and re.match(r"\s*(yes|yeah|yep|sure|ok|okay|go ahead|do it)\b", words, re.I):
                self.screen = True
                self.his_screen = self.his_screen or wants_his
            elif HIS_SCREEN.search(words):
                self.screen = self.his_screen = True
            return self.start(f"You asked: {what}. The user answered in their own words: \"{words}\". Treat that as "
                              f"their decision: carry on only as far as it allows." + self._screen_note(had))
        if yes and re.search(r"\bscreen\b", what, re.I):
            self.screen = True
            self.his_screen = self.his_screen or wants_his
        if not yes:
            msg = f"The user said NO to: {what}. Do not do it. Find another way, or stop and report."
        elif hand_off:
            # A yes to "please press X for me" means the user does that step: it is not screen permission, or the
            # agent would try to click it itself and the guard would refuse it
            msg = (f"You asked the user: {what}. They said YES: that means they have done it, or are doing it, THEMSELVES. It is "
                   "not permission for you to do that part. Check whether it is done, then carry on.")
        else:
            msg = f"The user said YES to: {what}. Go ahead."
        self.start(msg + self._screen_note(had))

    def choose(self, picks, said=""):
        """The user picked from the options of its question (panel chips, Watch-live list, or a spoken/typed reply that
        named them). picks: option texts or 1-based numbers."""
        if self.status != "waiting" or not self.ask:
            return
        opts = self.ask.get("options") or []
        names = []
        for p in picks:
            if isinstance(p, int) or (isinstance(p, str) and p.strip().isdigit()):
                i = int(p) - 1
                if 0 <= i < len(opts) and opts[i] not in names:
                    names.append(opts[i])
            elif str(p).strip() and str(p).strip() not in names:
                names.append(str(p).strip())
        if not names:
            return
        agent_log(self, "PICKED: " + " | ".join(names) + (f'  (they said "{said}")' if said and said not in names else ""))
        if len(names) == 1:
            msg = f"You asked: {self.ask['what']}. They picked: \"{names[0]}\"."
        else:
            msg = f"You asked: {self.ask['what']}. They picked these: " + ", ".join(f'"{n}"' for n in names) + "."
        if said and len(said.split()) > 3 and not any(said.strip().lower() == n.lower() for n in names):
            msg += f" Their exact words were: \"{said}\"."
        self.start(msg + " Carry on with that.")

    def _screen_note(self, had):
        """One accurate line about what the user allows on their own screens, when that changed or matters."""
        if self.his_screen and not had:
            return (" You may now click and type on their screens with vc-screen. "
                    + _hands_note() + " Only as much as the job needs.")
        if had and not self.his_screen:
            return " The user took their screen back: clicking and typing on their screens is OFF. Use your own desk."
        if not self.his_screen:
            return (" Clicking and typing on the user's screens is still OFF (looking is fine): vc-screen click/type/key/"
                    "scroll will be refused. Work on your own desk, or ask exactly: NEEDS_PERMISSION: Use your "
                    "screen (mouse and keyboard) to <what>.")
        return ""

    def _keep_his_screen(self, saved):
        """After a daemon restart: does its permission for their screen still hold? Only for a job that is still
        going (running, asking, cut off, paused by the usage limit, or coming back by itself), and only when both the
        saved state and the flag file say so: taking it back removes the file at once, so a restart cannot revive it.
        A finished job keeps it only if the task itself asked for their screen, a stopped one never."""
        flag = os.path.join(self.work, "user-screen-ok")
        going = self.status in ("running", "waiting") or self.cut_off or self.limit_paused or bool(self.back_at)
        asked = self.status != "stopped" and bool(HIS_SCREEN.search(self.task or ""))
        self.his_screen = saved and os.path.exists(flag) and (going or asked)
        if not self.his_screen:             # a run that is still going must not click on with an old file
            try:
                os.unlink(flag)
            except OSError:
                pass

    def revoke_his_screen(self):
        self.his_screen = False
        try:
            os.unlink(os.path.join(self.work, "user-screen-ok"))
        except OSError:
            pass
        self.m.save()
        agent_log(self, "=== the user's screen taken back: clicking/typing on their screens is off")

    def stop(self):
        self._stop = True
        if self.his_screen:
            self.revoke_his_screen()     # they stopped it: its permission for their screen ends with it
        self.back_at = 0                 # stopped by them: no coming back by itself either
        if self.status in ("starting", "running") and self.pid and self._alive():
            try:
                os.killpg(self.pid, signal.SIGTERM)          # its own session: the agent and every tool it runs
            except OSError:
                pass
        elif self.status in ("waiting", "starting"):
            self.status, self.ended = "stopped", time.time()
            self.m.changed(self, finished=True)


SAVED = os.path.join(config.STATE_DIR, "agents.json")
# Agents Claude's usage limit paused for over a day don't restart by themselves; they are kept here,
# with no expiry, so the user can have one pick its job back up whenever they want ("carry on with the X job")
SHELVED = os.path.join(config.STATE_DIR, "shelved-agents.json")


class Manager:
    def __init__(self, on_change):
        self.agents = []
        self.on_change = on_change       # (agent, finished)
        self.on_redirect = None          # (agent, task): a message it got was meant for another job
        self._save_lock = threading.Lock()
        cut = time.time() - 2 * 86400
        for d in config.read_json(SAVED, []):
            try:
                if d.get("started", 0) > cut or d.get("limit_paused") or (d.get("back_at") or 0) > time.time() - 86400:   # paused ones wait for Claude however long
                    self.agents.append(Agent.restore(self, d))
            except (KeyError, TypeError, OSError):
                continue

    def save(self):
        with self._save_lock:
            config.write_json(SAVED, [dict(a.public(), log=a.log[-60:]) for a in self.agents])

    def changed(self, agent, finished=False):
        if finished or agent.status != "running":
            self.save()
        self.on_change(agent, finished)

    def desk_for(self, agent):
        """A desk (1..agent_desks setting, default 8) for this agent: the one it had if nobody else at work took it,
        else the lowest free one, else (all taken) the one used longest ago."""
        limit = config.desk_limit()
        busy = {getattr(a, "desk", None) or 1 for a in self.agents      # (no number yet = the old single desk)
                if a is not agent and a.status in ("starting", "running", "waiting")}
        try:
            from . import desks
            busy |= desks.in_use()                                        # screen tasks and games on a desk
        except Exception:  # noqa: BLE001
            pass
        mine = getattr(agent, "desk", None)
        if mine and mine not in busy and mine <= limit:
            return mine
        free = [n for n in range(1, limit + 1) if n not in busy]
        if free:
            return free[0]

        def used(n):
            try:
                return os.path.getmtime(os.path.join(config.RUN_DIR, "desk-used" + ("" if n == 1 else f"-{n}")))
            except OSError:
                return 0
        return min(range(1, limit + 1), key=used)

    def reattach(self):
        """Follow again the agents that kept running through a daemon restart (or that finished meanwhile).
        -> list of them"""
        out = []
        for a in self.agents:
            if getattr(a, "reattach", False):
                a.reattach = False
                try:
                    seen = os.path.getsize(a.stream)
                except OSError:
                    seen = 0
                agent_log(a, f"=== deskhand restarted; still {'running' if a._alive() else 'finished'}: following it again")
                threading.Thread(target=a.follow_again, kwargs={"quiet_until": seen}, daemon=True).start()
                out.append(a)
        return out

    def resume_limit_paused(self):
        """Claude is back: agents its usage limit stopped (or that the user spoke to while it was out) carry on. Ones
        paused for over a day are saved for later instead (shelve). -> (resumed, shelved)"""
        out, stale = [], []
        for a in self.agents:
            if not getattr(a, "limit_paused", False):
                continue
            if time.time() - (a.ended or a.started) > 24 * 3600:
                stale.append(a)
                continue
            words = a._take_inbox()
            asked = (a.ask or {}).get("what", "") if a.status == "waiting" else ""
            why = ("Claude's usage limit ran out while you were working, so your run stopped part way through a step. "
                   "The limit has reset now. Pick the job back up from where you were.")
            if a.status == "waiting" and not words:
                why = "Claude's usage limit ran out while you were waiting for the user's answer. It has reset now."
            prompt = a.handover(why)
            if asked:
                prompt += f"\n\nYou had asked the user: {asked}" + ("" if words else " They have not answered yet: ask again "
                                                                             "(NEEDS_PERMISSION / REASON as before).")
            if words:
                prompt += ("\n\nWhile Claude was out the user said: " + " / ".join(f'"{w}"' for w in words)
                           + "\nTake that into account.")
            agent_log(a, "=== Claude is back after its usage limit: carrying on")
            a.resume(prompt)
            out.append(a)
        for a in stale:
            self.shelve(a)
        return out, stale

    def shelve(self, a):
        """Paused by the usage limit for over a day: too old to restart by itself. Saved in shelved-agents.json (no
        expiry; its Claude session keeps everything it knew) so the user can have it carry on later."""
        a.limit_paused = False
        if a.status == "waiting":
            a.status = "stopped"
        d = dict(a.public(), log=a.log[-60:], shelved_at=time.time(), inbox=a._take_inbox())
        with self._save_lock:
            rows = [x for x in (config.read_json(SHELVED, []) or []) if x.get("id") != a.id] + [d]
            config.write_json(SHELVED, rows)
        agent_log(a, f"=== paused by Claude's usage limit for over a day: saved for later in {SHELVED}")
        self.agents = [x for x in self.agents if x is not a]
        self.save()

    def shelved(self):
        """Saved-for-later agents, newest first."""
        return sorted(config.read_json(SHELVED, []) or [], key=lambda d: -d.get("shelved_at", 0))

    def unshelve(self, agent_id):
        """A saved-for-later agent back in the list (stopped, same session): telling it something carries on.
        -> Agent | None"""
        with self._save_lock:
            rows = config.read_json(SHELVED, []) or []
            d = next((x for x in rows if x.get("id") == agent_id), None)
            if d is None:
                return None
            config.write_json(SHELVED, [x for x in rows if x is not d])
        a = Agent.restore(self, dict(d, status="stopped", limit_paused=False, cut_off=False))
        a.ended = time.time()                # recent again, so follow-ups find it
        a.stale_since = d.get("ended") or d.get("shelved_at")
        if d.get("inbox"):                   # what the user said to it while Claude was out
            with open(a.inbox, "a") as f:
                f.write("\n\n".join(d["inbox"]) + "\n\n")
        agent_log(a, "=== taken back from saved-for-later")
        self.agents.append(a)
        self.save()
        return a

    def resume_cut_off(self):
        """Agents a daemon restart cut off in the last 3 hours carry on by themselves. -> list of them"""
        out = []
        for a in self.agents:
            if getattr(a, "cut_off", False) and time.time() - a.started < 3 * 3600:
                agent_log(a, "=== deskhand restarted: carrying on")
                a.resume(a.handover())
                out.append(a)
        return out

    def recent(self, minutes=120, checkins=False):
        """Agents running, waiting, or finished in the last `minutes`, newest first. Scheduled check-ins are left
        out unless asked for: "carry on" or "did you…" is never about a check-in."""
        cut = time.time() - 60 * minutes
        return sorted([a for a in self.agents if (checkins or not a.title.startswith("Check-in:"))
                       and (a.status in ("starting", "running", "waiting") or (a.ended or 0) >= cut
                            or getattr(a, "back_at", 0))],
                      key=lambda a: -(a.ended or time.time()))

    def launch(self, task, model, screen=False, resume=None, title=None, prompt=None, cwd=None, effort=None):
        a = Agent(self, task, model, screen=screen, resume=resume, title=title, cwd=cwd, effort=effort)
        self.agents.append(a)
        n = len(self.agents)              # keep the last 30, and every one still at work
        self.agents = [x for i, x in enumerate(self.agents)
                       if i >= n - 30 or x.status in ("starting", "running", "waiting") or getattr(x, "back_at", 0)]
        a.start(prompt or task)
        self.save()
        return a

    def get(self, aid):
        return next((a for a in self.agents if a.id == aid), None)

    def running(self):
        return [a for a in self.agents if a.status in ("starting", "running", "waiting")]

    def waiting(self):
        return [a for a in self.agents if a.status == "waiting"]
