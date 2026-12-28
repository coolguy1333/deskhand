# How Deskhand works

This is a tour of the inside of Deskhand for contributors: how a spoken request travels through the
pieces, where each feature lives in the code, and how to test changes. The code is the source of truth; file
names below are relative to the repository root. The Python package is `vc` and the helper scripts are `bin/vc-*`: short
internal names from the project's first name (voice-control); the command you run is `deskhand`.

## Talking to it

You press the talk key (G4 by default; bound in your hotkey tool to hotscribe). **Hold the talk key and talk =
the assistant** (nothing is typed). **Tap it, then hold = dictation** (hotscribe types what you say). Setting
`hold_mode` swaps the two; then a dictation that starts with a wake word ("Computer …" / "Jarvis …", setting
`wake_words`) is a request. After the assistant asks a question, your next press is the answer.

## Request flow

    talk key -> hotscribe (records, whisper) -> shim/ydotool -> vc.daemon
      dictation -> the real ydotool types it
      request   -> 1. a yes/no to a pending question, your own commands, corrections you taught it
                   2. the brain plans one or more tool steps (see below)
                   3. the tools run; questions go to Claude, jobs go to a Claude agent
                   4. if no model is reachable at all, the keyword matcher (vc/intent.py) decides alone

- `shim/ydotool` is hotscribe's typing command (`HOTSCRIBE_TYPE_CMD` in `~/.config/hotscribe/config.env`, set
  by `install.sh`). It asks the daemon about every piece of text; if the daemon is down it types as usual.
- `vc/daemon.py`: press state machine, request handling, speech queue, timers, the socket server the CLI and the
  panel talk to.
- `vc/tools.py`: sound (Audio Mixer's socket when it runs, else `vc/plainaudio.py` = plain `pactl`), media, Discord, monitors, apps, windows, timers, weather… `vc/spotify.py`: music
  (understands requests against your playlists). `vc/extras.py`: memory (remember / forget) and screen tools
  (look, click, pointer, keys).
- `vc/llm.py`: `claude -p` calls (`quick()` for small internal jobs on `quick_model`) and the local model.
  `vc/usage.py`: Claude usage counted from `~/.claude/projects`. `vc/sessions.py`: index of Claude sessions.
- `vc/tts_server.py`: speech (Kokoro, or Piper) in its own venv. `panel/panel.py`: the panel and tray icon (a normal window; docked frameless on the touchscreen only when
  `touch_output` is set).

## The brain (planner)

`vc/brain.py` holds the planner prompt and parsing. Claude (`plan_model`, Sonnet by default) reads the request,
the recent conversation (`context_minutes`), memory, the running and recently finished agents and a keyword
guess from `vc/intent.py`, and plans tool steps (about 3 s). Short plain device commands (volume, mute, media,
brightness, timer, time) skip it and run instantly. When Claude is out, the local model plans instead (see
"Local fallback"). Every request and what the brain thought is logged to `history.jsonl`.

## Questions

Questions go to Claude with web search; `ask_model` picks the model (see "Model and effort"). A spoken question
may also use the read-only MCP tools listed in setting `ask_mcp` (for example a status connector you added on
claude.ai). A question that needs the PC itself is passed on to an agent. The weather tool uses Open-Meteo for
the place in setting `weather` (`name`, `lat`, `lon`, `units`: imperial or metric).

## Agents

`vc/agents.py` runs each job as a real, named Claude Code session, headless, with its output streamed back.
Titles are 2-4 words (`agents.short_title`; Claude names them via `name_agent`).

**Rules.** Every agent gets the `RULES` prompt in `vc/agents.py`: ask before anything destructive (with
`NEEDS_PERMISSION:` / `REASON:` lines), use its own desk for the web, start apps through `bin/vc-launch`, write
`UPDATE:` lines for progress and end with a `SPOKEN:` summary. Your own extra rules go in
`~/.config/deskhand/agent-rules.md` (see `examples/agent-rules.example.md`); each non-comment line becomes
one more HARD RULE. How-to notes that agents read before a job and write after one live in
`~/.local/share/deskhand/howto`.

**Progress.** Each `UPDATE:` line an agent writes (the green 🔊 line in Watch live) is spoken as soon as it
appears (`agent_updates`: on by default, 0 = off). Nothing on a timer and no model-made summaries: only what the
agent itself said. An update that arrives while you are talking to the assistant or a question is open waits
until that is over; while the screens are blanked or locked it is dropped, so there is no backlog when you come
back. The latest one shows under the agent in the panel.

**Talking to a running agent.** "Carry on", "you never sent it", "it's all in the plan" go to the agent you mean
(the brain sees running and recently finished ones), never to a new one. A working agent gets your words after
its next tool call: they wait in `<work>/inbox.txt` and `bin/vc-agent-inbox`, a Claude Code PostToolUse hook,
delivers them as context starting with "MESSAGE FROM THE USER (sent while you work):". A finished agent picks the
same session back up. If a relayed message is clearly for another job, the agent writes
`NOT_FOR_ME: <standalone task>` and the daemon starts a separate agent on it and says so, so nothing is lost.
Requests to change the assistant itself always start an agent. Garbled speech ("OSOSOS…") is ignored.

**Restarts.** Each agent runs in its own systemd scope (`systemd-run --user --scope`) and writes its events to
`<work>/stream-N.jsonl`, which the daemon follows. Agents are kept in `~/.local/state/deskhand/agents.json`
(pid + stream), so restarting deskhand does not stop them: the new daemon follows them again. A run that was
cut off carries on with a summary of where it was (`Agent.handover()`). Stop = kill the agent's process group.

### Agent desks

Each working agent gets its own hidden desktop (`bin/vc-desk`): an Xwayland display with its own pointer,
keyboard and Firefox, so it never collides with what you are doing.

- Setting `agent_desks` (default 4; panel Settings → Thinking, chips 4/6/8/12; hard cap `config.MAX_DESKS` = 12).
  Desk N is display `:76+N` (`:77`–`:88`), units `vc-desk[-N]`, `vc-desk-firefox[-N]`. `Manager.desk_for` sets
  `VC_DESK` per run; if all are taken, the least recently used one is shared.
- Desk 1 uses the main desk Firefox profile (`~/.local/share/deskhand/desk/firefox`); desks 2+ start from a
  copy of it (no caches), and their cookies go back into the main profile when they close (`pending-cookies/`,
  merged when desk 1's browser is not running). The desk Firefox never restores old tabs, and `vc-desk open URL`
  reuses the current tab (`--new-tab` only when needed).
- A desk is 1920x1400: the top 1920x1080 (16:9) is the agent's workspace (shots and clicks); below it a live activity
  strip (`vc-agent-view <id> --desk` in alacritty, unit `vc-desk-activity[-N]`, started by
  `Agent.show_on_desk()`) shows every command, SSH and VM step and its output. Anything graphical an agent starts
  must be visible there: `vc-desk run <app>`, or `vc-desk vnc HOST:PORT [name]` (`bin/vc-desk-vnc`, view-only,
  reconnects) for VMs. `vc-desk windows` lists what is open, `raise <words>` brings one forward.
- Desks are silent: their programs get a null sink (`bin/vc-desk-mute`) and `vc/desk_audio.py` mutes any stream
  whose process runs on a desk display. `vc-desk game <name|appid>` restarts a desk without the strip (exactly
  1920x1080) and starts a Steam game there through `bin/vc-game-wrap` (no vsync wait, 60 fps cap, no overlays;
  Unity games get their own screen settings back afterwards via `bin/vc-unity-prefs`).
- Idle rule (`desk_idle_check` in `vc/daemon.py`): a desk closes 2 min after its last agent finished and nothing
  used it; it is kept while its agent really works, up to 1 h while the agent waits for you (often a sign-in on
  the desk), 15 min while the agent is stalled because Claude is out, and always while you are viewing it.
- `vc-desk show` opens `bin/vc-desk-view` (unit `vc-desk-view[-N]`, window "Agent desk N") as a normal, resizable
  window; the desk is scaled to fit with black bars. It opens where you last left it
  (`~/.local/state/deskhand/desk-view.json`, ignored if that spot is no longer on a screen), else the top
  half of your left monitor. A grabber thread with its own X connection uses the DAMAGE extension and fetches only
  changed rectangles (up to 60 fps, plus a full check every 3 s). Gotcha: python-xlib copies extension event
  classes, so `isinstance(e, damage.DamageNotify)` is always False; compare the class name.
- Modifiers: Shift/Ctrl/Alt/Caps pressed through XTest on a desk do nothing on current Xwayland, so
  `vc/xkbmods.py` holds them with `XkbLockModifiers`; `vc-desk` (agent typing) and `vc-desk-view` (your keyboard
  through the viewer) both use it.

### Watch live

The panel's "Watch live" (or "show me what the agent is doing") opens `bin/vc-agent-view <id>` in Konsole: a
fullscreen look-alike of the Claude Code terminal UI that follows the agent's own session file and only reads, so
closing it never stops the agent. The panel also shows where each agent is working right now (an SSH host, its
desk, your screens), worked out from its commands; SSH aliases get display names from setting `ssh_hosts`
(e.g. `{"srv1": "server1 · CT 101"}`).

- Rendering: logo header, `❯` prompts, `●` text/tool lines, `⎿` results, read/search/shell steps folded into one
  line, Edit shown as a numbered red/green patch, spinner with time and tokens. Alt screen with its own
  scrolling: the message bar (spinner, queued messages, permission box, `/` menu, input, footer) is pinned to the
  bottom; the conversation scrolls above (wheel, PgUp/PgDn, Shift+↑↓, ctrl+Home/End). One painter thread; only
  changed rows are sent.
- Mouse (SGR 1000/1006): click a picture to open it full size, a folded step to unfold it, an Agent call to see
  that subagent's conversation (`<session>/subagents/agent-<id>.jsonl` + `.meta.json`). Dragging selects and
  copies with wl-copy. Pictures use the kitty graphics protocol (Konsole/kitty) and are cropped with PIL when half
  off screen; the desk strip shows "[Image #N]".
- Queued messages (`<work>/inbox.txt`) show as grey `❯` rows above the input.
- Keys: Enter = deliver after the current step; Ctrl+Enter = interrupt now (on an empty box: send the queued
  messages now, daemon op `agent_send_queued` → `Agent.send_queued_now()`); Esc = interrupt, leave a subagent or
  close the menu (held down it counts once); Shift+Enter = new line; ctrl+o = detailed transcript; ctrl+c clears, twice closes.
- Slash commands (Tab completes): /help, /agents, /subagents, /resume, /status, /model, /effort (daemon op
  `agent_set`, from the agent's next run), /todos, /context, /cost, /usage, /image, /desk [hide], /export, /copy,
  /stop (twice within 10 s), /clear, /exit, /config. Your skills in `~/.claude/skills` are listed too and sent to
  the agent as "run my /x skill". `!command` runs in bash in the agent's folder (2 min limit, the agent is not
  told); `@` opens a file picker. Window settings live in `~/.config/deskhand/agent-view.json`.

### Permissions and the guard

- An agent's `vc-screen key` is refused until it has clicked in a window (desktop shortcuts are exempt), so a key
  never lands in whatever you have focused. `vc/pointerd.py` releases every held key when its client goes away.
- An agent that ends with `NEEDS_PERMISSION:` / `REASON:` lines (parsed in `vc/agents.py`) is asked aloud; your
  answer resumes it.
- `NEEDS_ANSWER:` / `OPTIONS:` / `PICK:` / `REASON:` asks something that is not yes/no (`parse_question()` gives
  `ask["kind"]` = `choice`, `multi` or `text`). The daemon reads the question and its options out
  (`ask_agent_question()`); `match_options()` turns a spoken or typed reply such as "the second one" or "both"
  into picks (`Agent.choose()`), anything else goes to the agent as your own words. The panel answers with the
  `confirm` op and `picks`; Watch live and `deskhand answer` use the `agent_answer` op.
- A yes to "Get … from you" means you do that part yourself. Only a yes to "Use your screen (mouse and keyboard)
  to …", or you asking for your screen, puts a flag file in the agent's folder that lets it click and type on
  your real screens; "go to your own desk" or "I'm using my main monitor" takes it back. Every resume tells the
  agent plainly whether that is on or off. The permission outlives a daemon restart for that one
  job while it is still going (running, asking, cut off, paused by a usage limit, coming back). It needs both the
  saved state and the flag file, so taking it back, Escape twice or stopping the agent also holds across a restart. Setting `agent_screen` (`allow` / `ask`) decides whether agents may
  look at your screens without asking.
- `bin/vc-agent-guard` (a PreToolUse hook) blocks, without that flag, only commands that would actually drive
  your screens (ydotool, xdotool off-desk, wtype, dotool, kdotool, `vc-screen click/type/key/drag/scroll/move/do`),
  not mentions of them in `which`, grep or notes.

## Screens and the pointer

- Screens come from setting `monitors` (`left` and `main`, each a KDE output name plus the words you might say for
  it) and `touch_output` (an optional small touchscreen for the panel). Empty outputs are filled in at start from
  `kscreen-doctor` (the primary/biggest = main, the next = left). `never_touch_outputs` are never dimmed.
- `bin/vc-screen`: pictures of the screens plus exact mouse and keyboard control through a virtual pointer on
  `/dev/uinput`; agents use it too (`vc-screen help`). Each action waits until the screen settles and prints a
  fresh picture. Screenshots are never kept: they go to a temporary folder and are deleted when the look, click
  or agent is done. Looking at the screen happens only when the request is about the screen.
  Speed: pictures come straight from KWin's `org.kde.KWin.ScreenShot2` (one screen at a time, ~5-10 ms) and KWin
  scripts answer over D-Bus (`vc/kwinbus.py`, python-dbus + python-gobject); without those it falls back to
  spectacle and `journalctl`. The virtual pointer stays alive between actions in the on-demand user unit
  `vc-pointer` (`vc/pointerd.py`, quits after 5 minutes unused), so no action waits for a new device. "Settled"
  means: something changed (or 0.6 s passed) and then nothing changed for 0.25 s, ignoring places that were
  already moving before the action (a playing video). After the picture a `change on '<screen>':` line says how
  much changed and whether it changed around the pointer, so an agent sees at once when a click missed.
  `vc-desk` does the same on the agent desks; their Firefox draws in software (`gfx.webrender.software`) because
  Xwayland paces GPU frames of a hidden window at ~1 per 0.7 s, which made every page react late.
- `vc/hands.py` + `kwin-hands/vchands.cpp`: Wayland has one pointer and one focus, so acting in a window without taking
  yours needs something inside KWin. The optional plugin (D-Bus `org.kde.KWin /VcHands`, `Act(json)`) lends the seat's
  pointer focus to the window under the agent's point for about 0.3 s, sends the click there and gives the focus back
  to the window under your pointer; nothing is activated or raised. Your own click or scroll ends the loan at once.
  Keys go to native Wayland windows in one go; an X11 window gets the X focus for about 0.2 s, and what you type
  meanwhile is held and delivered to your window in order. `hands.py` raises `Fallback` when only the borrowed real
  pointer (`vc/borrow.py`) can do it, and `Busy` when nothing more may be tried (never a click twice). `--real` skips
  the plugin. `kwin-hands/test/nested.sh` runs its tests in a private, invisible KWin; never install `vcfakeuser`.
- `bin/vc-cursor`: the assistant's orange pointer (layer-shell overlay). Every `shot` shows it "Looking" in the
  middle of the screen; typing shows it too. Its windows are KWin `excludeFromCapture` (script
  `vc-cursor-exclude`, by pid), so it is never in a picture. Not shown while the screens are blanked.
- "Blank my screens" runs `bin/vc-blank` (a black, cursorless window on every monitor; Enter exits) as user unit
  `vc-blank-screen`, inside `systemd-inhibit`. Your own blankers can be listed in `extra_blank_units` so they
  count as "blanked" too. `vc-screen` takes blank windows out of captures, so agents still see under the black.

### Right window, focus and mouse back

Without the KWin plugin an agent borrows the real pointer and focus for a moment.

- **Name the window:** `vc-screen do --in <app name or title words> click ... , key ...` (or `VC_SCREEN_IN`). Right before each
  press it checks that this window is on top there (for keys: has the focus), which takes 1 to 2 ms. If not, it refuses,
  names what is there and leaves out the rest of the chain. The window gets the focus before the pointer arrives and the
  pointer stays 0.07 s after the click, because games drop clicks otherwise.
- **Typing:** an agent looks for 0.25 s whether you type, then waits for a 0.9 s pause (at most 20 s). Your keyboard is held only
  for the burst, and what you press meanwhile is replayed in order. The assistant's own virtual pointer is never held.
- **Focus:** always given back, between the steps of a long chain too. `python3 -m vc.borrow late` gives it back for 1.5 s
  more when a game takes it again. It stops at the next burst, or when your own pointer is on that window.
- **Mouse:** goes back to where your hand left it, movement during the action included. After a hover the picture comes first.
- `VC_SETTLE_QUIET=0.1` takes the picture sooner, which suits games.

## Fast hands (`bin/vc-drive`)

Click-through work (forms, settings pages, menus, a browser game) goes to `vc-drive "<goal>"` instead of an agent
clicking step by step. It keeps one warm `claude -p` session open with stream-json input, sends every picture
inline (no Read step), and gets back JSON with several actions at once, which run through `vc-screen --serve` /
`vc-desk --serve` (kept-running helpers, so each action skips start-up). Actions start as soon as the `actions`
list has streamed in. All of vc-screen's permission rules still apply.

- Hands = Haiku by default (`drive_model`), Sonnet takes over after two misses in a row. A boss (Sonnet or Opus,
  `--boss`) reviews every few steps in a background thread, sets the next sub-goal, looks things up on the web and
  must agree before the hands may say done / needs the user / stuck.
- `watch`: the driver takes pictures without asking the model until a box changes, stops changing, or time is up.
- `--ledger FILE` counts items won/lost/skipped (levels, files…), warns on repeats and moves on after
  `--max-tries`. `--game <name>` adds optional per-game rules (`vc/drive_extras.py`; one example profile).
- On the user's screens it pauses while they touch the mouse or keyboard and drops actions decided meanwhile;
  Escape twice stops it (and interrupts agents that acted on those screens in the last 90 s).
- Run by the user or the daemon it uses a free agent desk by default (`--desk auto`); several can run at once.
  `vc/desks.py` knows who is on which desk (agents, drives, games), so desks are never shared by accident.
- The voice tools are `screen_do` (where = screen | desk), `screen_show` (only draws circles/arrows/labels on the
  screen, never clicks) and `screen_stop`.

## Context the planner gets

Besides the recent conversation and memories, `daemon.context_brief()` adds: what was just said ALOUD and by
whom (so "yeah" answers the agent that just spoke, not the assistant), whether the user was dictating into another
window a moment ago (a stray fragment is ignored instead of asking "what?"), and the user's own names for things
(the H1 titles of the agents' how-to notes and recent Claude Code session titles). Tools `ignore` (stay silent)
and `later` ("at 3:15 restart my agents" runs the request at that time) come with it.

## Jobs that have to wait

An agent whose job has to wait (a print, an upload, a build) ends with `COME_BACK: <when>` + `TO: <what then>`
and/or `REMIND_USER: <when> | <text>`. The daemon turns them into timers (`agent_back` resumes the SAME session
with its todo; reminders are spoken). A report that sounds unfinished without those lines gets them inferred by a
small Claude call. The panel shows "back at 3:15" on such an agent.

### Waiting and stuck agents

- Agents say what they wait for before they wait, look at least every 30 seconds whether that thing is still running, and set a
  deadline. They do not repeat an action that changed nothing twice.
- `vc/stall.py` looks at an agent that has shown no sign of life for 3 minutes (subagents count). Real work is never mentioned.
  For a command that only waits, the small model gets checked facts (matching processes, age of watched files, running
  Steam games) and says whether it waits for something that is gone. Only then is it spoken, once per silence. No answer
  from Claude for 10 minutes is spoken too.
- Claude Code marks a finished run as an error when auto mode could not check some of its actions.
  `agents.unchecked_only` treats such a run as finished, asks its question, and adds a note to the report. Real errors still
  fail, and usage limits still pause.

## OBS

`vc/obs.py` is a small obs-websocket v5 client (stdlib only; the password comes from OBS's own config). Tools:
`obs_stream` (start asks yes/no first, every time; stop; status), `obs_record` (through the WebSocket when OBS is
open) and `obs_discord_stream`: pop the friend's stream out in Discord with `vc-drive`, find the pop-out window
with a KWin script, capture it in a PipeWire source called "Discord stream" (if the shape doesn't match, the
window picker is reopened and `vc-drive` picks the pop-out), crop the bars and place it. `bars()` treats an edge
line as bar only if ~all of it is exactly the corner colour in every one of three full-size frames, then trims
the blended seam; `place()` uses scale-inner bounds of a fraction of the canvas, aligned to a corner.
`bin/vc-obs` is the same from a terminal (going live needs `--user-said-yes`).

`vc/obs_windows.py` (`obs_window`): windows, tabs and screens. `mirror/` is ONE hidden see-through window ("Windows for
OBS", 4 slots of 1280x720) that shows live copies of windows by KWin id. OBS captures only that window, so the share box
is needed once; each thing is a scene item cropped to its slot. Before a slot is used it is painted one random colour and
OBS must show it, so a wrong pick changes nothing. A tab is opened a second time in its own Firefox window behind
everything, with the toolbar measured and cropped off. New captures go through `OBS.call_on_frame()`: a normal request
runs on a thread where the desktop's answer never arrives, so the share box would not open. `tidy()` (every 15 s) cleans
up after a closed OBS or window. State: `obs-windows.json` in the state folder.

## Local fallback when Claude is out

- `vc-ollama.service` (user unit, set up by `install.sh --local-model`): a private `ollama serve` on
  127.0.0.1:11435 (`local_port`) with `local_model` (qwen3.5:9b, about 6.6 GB). It is loaded only while used and
  leaves the GPU `unload_seconds` (30) after the last request; a talk-key press preloads it while Claude is out.
- `vc/llm.py`: a Claude error or answer like "You've hit your 5-hour limit · resets 12am" marks Claude out until
  that time (`cloud.json`, survives restarts); offline errors mark it out for 3 min. While out, Claude is not
  tried at all. `touch ~/.local/state/deskhand/force-local` acts as if Claude is out (remove to undo).
- Planner: local model with thinking off (`local_think`; on costs ~30 s) and a JSON schema that allows only real
  tool names (~1 s). `local_rails()` in `vc/daemon.py`: questions never run actions, its own replies to real
  questions become `ask`, `ask` keeps your exact words, and agent_stop/close_app/power/blank/lock ask first.
- Questions: it answers only stable general knowledge, else says it needs Claude (never guesses).
  `screen_look` works locally (vision); `screen_click` does not.
- Agents never run on the local model: new jobs are saved (`queued-jobs.json`) and start when Claude is back;
  agents the limit cut off are marked `limit_paused` and resume with a handover plus anything you said meanwhile.

## Model and effort

- `agent_model` / `ask_model` default to `auto`: the brain picks per job (agent arg `model`: haiku = tiny
  chore, sonnet = normal, opus = heavy coding/debugging/big server work; ask arg `level`: "simple" = standalone
  fact → Haiku, else Sonnet). Web lookups and follow-ups stay on Sonnet. Research, price checks, document and
  spreadsheet edits and writing stay on Sonnet however long the job is; Opus only when the core of the job is
  code, debugging or risky server work. `hard_model` is what "use Opus" means.
- Fable is used only when you name it ("use Fable", "ask Fable", "have Fable do it"): `llm.spoken_model()` plus
  `App.named_model()` (the brain's reading counts only if the name is in your words). "Switch the voice to fable"
  is not a model request.
- Effort (`--effort`), `llm.effort_for()`: your words ("Opus high", "think hard") > Haiku always high > Fable
  medium unless you say otherwise > setting `effort` > the brain's pick (medium/high) > medium. The brain picks
  high only for tricky debugging, a large or delicate code change or risky server work, never for length alone. Every
  `llm.claude()` call passes `--effort`.
- Telling a running agent "use Fable high for that" switches its model/effort and restarts its current step.
- Plan limits: `usage.limits()` runs `claude -p /usage` (no model call, ~2 s, cached 90 s) for the 5-hour,
  weekly and Fable weekly use and resets, plus the sign-in expiry warning. Shown in the panel's CLAUDE USAGE
  card and spoken by the `claude_usage` tool.

## Sleep after an upload

"Put the PC to sleep when my upload is done" (any wording; downloads too) = tool `sleep_after`
(`vc/sleepwatch.py`). Your request is the go-ahead: nothing asks again later.

- One timer of kind `sleepwatch` (`timers.json`, survives restarts), ticked every 30 s: it samples bytes sent and
  received on the default-route interface; idle = the last 4 min under max(64 KB/s, 10 % of the typical busy
  rate).
- Short read-only check agents (title "Check-in: upload sleep") look at your screens and end with
  `SLEEPWATCH: DONE|RUNNING|FAILED|NOT_FOUND|CANT_SEE`: at the start, when the network goes quiet, and hourly.
- DONE → 1 min warning (spoken unless you are away; always a notification) → waits while any Claude Code session
  is really working (up to 4 h; idle, waiting and hung sessions don't count) → suspend. FAILED → no sleep.
  CANT_SEE / NOT_FOUND later → sleeps after 15 min of quiet network. Gives up after 24 h.
- "…and blank my screens" = `blank: true`: screens go black now; at the end any blank is stopped (its inhibitor
  would block suspend), the session is locked, then the PC suspends.
- While watching, unit `vc-sleepwatch-inhibit` (`kde-inhibit --power`) stops KDE's idle sleep from cutting the
  upload. Cancel with "don't put it to sleep" (`timer_cancel` kind `sleepwatch`).

## Safety

Shutting down, restarting, sleeping, alt+F4 and similar ask first and say why. Agents must ask before anything
destructive (plus your own rules in `agent-rules.md`). An agent that decides by itself it needs to look at your
screen asks first. Continuing a Claude session that was active in the last 15 minutes asks first, since it may
still be open in a terminal.

## Where files live

- App: `~/.local/share/deskhand/app` (or `/usr/share/deskhand` from a package; `install.sh --in-place`
  runs from a clone). `install.sh` writes the user unit `~/.config/systemd/user/deskhand.service`, the
  `~/.local/bin/deskhand` link, the login autostart entry and the menu entry.
- Settings, custom commands, agent rules: `~/.config/deskhand/` (`settings.json`; see
  `examples/settings.example.json`).
- State: `~/.local/state/deskhand/`: `history.jsonl`, `memory.json`, `agents.json`, `timers.json`,
  `cloud.json`, `logs/daemon.log`, `logs/agents.log` (every step every agent took), and `agents/<time-id>/`
  (agent scratch folders, removed after 30 days).
- Data: `~/.local/share/deskhand/`: `tts/` (the voice venv and Kokoro model, `install.sh --tts`),
  `ollama/` (local model store), `howto/`, `desk/` (desk Firefox profiles).
- Runtime: `$XDG_RUNTIME_DIR/deskhand/` (screenshots, desk state).

## Testing and dev commands

    deskhand do "set chat to 60"                  # run a request without speaking
    tests/say.py "turn chat up" "what did I just ask"  # same, and prints what it decided and why
    deskhand watch                                # live events
    systemctl --user restart deskhand             # after editing code (agents keep running)
    python3 -m unittest discover -s tests              # unit tests (no daemon needed, silent)
    python3 tests/plan_eval.py                         # dry run: what the brain picks for every test phrase
    tests/e2e.sh clip.wav [tap]                        # through the real hotscribe service with recorded speech
    tests/live.py, live_agents.py, live_misc.py        # live suites; they change volume etc. and restore it

Unit tests include `tests/test_intent.py`, `test_agent_view.py`, `test_desks.py`, `test_limits.py` and
`test_sleepwatch.py`; nothing real is started or stopped by them.
