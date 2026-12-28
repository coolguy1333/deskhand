# Deskhand

**Talk to your Linux desktop.** Hold a key, say what you want, let go. Deskhand turns the volume
down, plays the right playlist, moves a window, sets a timer, answers a question out loud, or hands a real
job ("find that video from November and upload it", "why is my website down?") to a
[Claude Code](https://docs.anthropic.com/en/docs/claude-code) agent that works on its own hidden desktop
while you keep using yours.

It is built for **KDE Plasma 6 on Wayland** and sits on top of
[hotscribe](https://github.com/coolguy1333/hotscribe) (hold-a-key speech to text with whisper.cpp).

- **Hold the talk key and speak** = a request to the assistant. **Tap, then hold** = plain dictation
  (hotscribe types it). You can swap the two, or use wake words ("Computer, …", "Jarvis, …").
- **It thinks, it doesn't pattern-match:** every request goes to a planner (Claude) with the recent
  conversation and what it remembers about you, and becomes one or more tool steps. Short device commands
  (volume, mute, media, brightness, timers) skip the planner and are instant.
- **Answers out loud**, short but complete, with a local text-to-speech voice (Kokoro); details show on a
  small touch-friendly panel.
- **Agents do the heavy lifting:** a job becomes a named, headless Claude Code session with clear rules:
  it asks before anything destructive, gives spoken progress updates, and you can talk to it while it works
  ("carry on", "it's in the Downloads folder", "stop").
- **Agents never fight you for the mouse:** each gets its own hidden desktop (rootful Xwayland + its own
  Firefox profile) with a live activity strip you can watch. Clicking on *your* screens is off unless you
  ask for it.
- **Works when Claude is out:** if the usage limit is hit or the internet is down, an optional local model
  (ollama) plans and answers what it safely can; agent jobs are saved and start when Claude is back.

## What you can say

```
Sound    "turn chat up a little", "music to 40", "mute my mic", "I can't hear my friends"
Music    "play something upbeat", "something chill", "play <song> by <artist>", "not that one", "skip"
Screens  "dim the left monitor to 30", "night mode on", "blank my screens", "take a screenshot", "lock"
Looking  "what's on my left monitor", "read me that error", "move Steam to the main monitor"
Time     "set a timer for 20 minutes", "alarm for 7 am", "remind me at 5 to call back"
Asking   anything: it uses Claude and the web, and follows up ("and tomorrow?")
Jobs     "fix the error on my screen", "update my website", "how's the agent doing", "stop the agent"
Memory   "remember that …", "what do you remember about me", "forget the thing about …"
Apps     "open the calculator", "open my downloads folder", "close Firefox", "start recording"
Yours    "game mode should set chat to 60 and open Steam", "make that a command"
Sleep    "put the PC to sleep when my upload is done"
Hands    "fill in this form on my screen", "show me where the export button is", "do it on a desk"
Later    "at 3:15 restart my agents", "tell me when the print is done" (agents come back by themselves)
Stream   "go live" (always asks yes or no first), "end the stream", "am I live?"
Friends  "add Sam's Discord stream to my recording", "move it to the bottom right", "make it a quarter"
```

Sound works with plain PipeWire/PulseAudio (`pactl`): the default output, the default mic, or the
streams of an app ("music" = Spotify and other players, "chat" = Discord, Teams, Zoom…, "browser", "games").
A few tools talk to specific apps and say so when the app isn't there:

- [Audio Mixer](https://github.com/coolguy1333/Audio-Mixer), if it runs, adds separate mixes (headphones,
  speakers, recording), profiles ("game mode"), effects and a soundboard.
- Music search, your playlists, likes, shuffle and seeking use the Spotifast player's command line;
  play/pause/skip work with any player (MPRIS).
- Discord mute/deafen/leave uses the Vesktop client (the official app has no command line for it).
- Games come from your Steam library. A game whose Steam launch options start with `bin/vc-game-wrap` can
  also run on a hidden agent desk (`vc-desk game <name>`), so an agent or a screen task can play it without
  touching your screens; it is silent there and goes back to your own screen settings afterwards.
- Streaming and recording use OBS through its WebSocket server (turn it on in OBS: Tools → WebSocket Server
  Settings). "Go live" always asks yes or no first. "Add <friend>'s Discord stream" pops the stream out in
  Discord/Vesktop, captures that window, crops the black bars (bars are one exact colour in every frame; video
  never is) and puts it in a corner, top left at a third of the screen unless you say otherwise.
- "Put Spotify in the bottom left of my recording", "add the YouTube tab top right", "add my left screen", "make it
  smaller", "take it out": up to four windows, Firefox tabs, web pages or screens in OBS, also while it records or
  streams. Build its small helper once with `mirror/build.sh` (Qt 6 and CMake; it lets that helper copy the picture of
  any window). The first time, pick "Windows for OBS" in the desktop's share box and leave "don't ask again" ticked.
- `install.sh --recording-guard` sets up a small service that puts a video back if it is deleted, or moved to the
  trash, while OBS is still recording it (otherwise OBS doesn't notice, and all of it is gone when the recording stops).

## Requirements

| What | Why | Needed? |
| --- | --- | --- |
| Linux with KDE Plasma 6 (Wayland), systemd user session, PipeWire | window control (KWin scripts), screens (`kscreen-doctor`, `qdbus6`), sound (`paplay`) | yes |
| Python 3.11+ with PySide6, python-xlib, python-evdev, Pillow | daemon, panel, agent desks, pointer overlay | yes |
| [hotscribe](https://github.com/coolguy1333/hotscribe) + `ydotool` | speech to text on the held key, typing | yes |
| [Claude Code](https://docs.anthropic.com/en/docs/claude-code) CLI (`claude`), signed in | planner, questions, agents (uses your Claude plan) | yes |
| Xwayland, Firefox, alacritty, konsole | agent desks, their live activity strip, the "watch live" window | for agents |
| python-dbus, python-gobject, numpy | fast screen pictures and window control straight from KWin, waiting for the screen to settle | recommended |
| `layer-shell-qt`, `wl-clipboard`, `libnotify`, `spectacle` | the assistant's own pointer, copy, notifications, screenshots (spectacle only when KWin's own can't be used) | optional |
| ollama | offline fallback model (`install.sh --local-model`) | optional |

A hotkey that runs hotscribe while held: hotscribe's README shows how (for Logitech G-keys it ships a
gkeybind setup; any tool that runs a command on key down and key up works).

## Install

### From a release (any distro)

Download `deskhand-vX.Y.Z-linux.tar.gz` from the
[latest release](https://github.com/coolguy1333/deskhand/releases/latest), then:

```sh
tar -xzf deskhand-v*-linux.tar.gz
cd deskhand-v*/
./install.sh --check     # shows what is installed and what is missing
./install.sh --tts       # installs it for your user, with the Kokoro voice (~340 MB)
deskhand start
```

### Debian / Ubuntu

```sh
sudo apt install ./deskhand_X.Y.Z_all.deb
deskhand-install --tts
deskhand start
```

### Arch / CachyOS / Manjaro

Each release has a `PKGBUILD` with the checksum filled in:

```sh
mkdir deskhand && cd deskhand
curl -LO https://github.com/coolguy1333/deskhand/releases/latest/download/PKGBUILD
makepkg -si
deskhand-install --tts
deskhand start
```

### From a git clone (to hack on it)

```sh
git clone https://github.com/coolguy1333/deskhand.git
cd deskhand
./install.sh --in-place --tts
```

### What `install.sh` does

It never uses sudo. For your user it:

- copies the app to `~/.local/share/deskhand/app` (a package's `/usr/share/deskhand` or an
  `--in-place` clone is used as is) and links `deskhand` into `~/.local/bin`;
- writes the systemd user unit `deskhand.service`, a menu entry and a login autostart entry
  (`--no-autostart` to skip);
- writes `~/.config/deskhand/settings.json` and `agent-rules.md` from the examples if they don't exist;
- points hotscribe's typing command (`HOTSCRIBE_TYPE_CMD` in `~/.config/hotscribe/config.env`) at
  Deskhand's shim, keeping a backup (`--no-hotscribe` to skip). The shim asks the daemon about each
  piece of dictated text; if the daemon isn't running, text is typed as usual, so dictation never breaks;
- `--tts`: a Python venv with kokoro-onnx and the Kokoro model files (checksums verified);
- `--local-model`: a private `ollama serve` on 127.0.0.1:11435 (`vc-ollama.service`) and the local model.

`./install.sh --uninstall` removes the links, units and menu entries and unhooks hotscribe; your settings,
memory and logs stay.

## Set it up for you

Everything personal lives in your own files, never in the code:

- **`~/.config/deskhand/settings.json`**: overrides for the defaults in [`vc/config.py`](vc/config.py).
  The useful ones to start with (see [`examples/settings.example.json`](examples/settings.example.json)):
  - `talk_key`: what the panel and help call the key you hold (default `G4`).
  - `monitors`: your screens by KDE output name (`kscreen-doctor -o`), as `left` and `main`, with the words
    you might use for each. Left empty, they are filled from the connected screens. `touch_output`: a small
    touchscreen for the panel, if you have one (its brightness is never changed).
  - `weather`: `name`, `lat`, `lon`, `units` (`imperial` or `metric`) for "what's the weather".
  - `ssh_hosts`: `{"alias": "Display name"}` so the panel can show where an agent is working.
  - `ask_mcp`: read-only MCP tools (e.g. a status connector you added in Claude) a spoken question may use.
  - `app_aliases`: spoken name → the app's name in its `.desktop` file (e.g. `{"discord": "Vesktop"}`).
  - `agent_desks`: how many agents may each have their own hidden desk at once (default 4; each is an
    Xwayland with its own Firefox).
  - `voice`, `voice_speed`, `wake_words`, `hold_mode`, models and effort: most are also on the panel's
    Settings tab.
- **`~/.config/deskhand/agent-rules.md`**: your own hard rules, added to every agent's instructions
  (for example "never reboot the servers", "always ask before starting a 3D print").
- **`~/.local/share/deskhand/howto/`**: short notes agents read before a job and write after one
  (how your printer, sites and apps actually work). They get better at your setup over time.
- **Memory**: "remember that …" stores facts in `~/.local/state/deskhand/memory.json`.

## Using it

```sh
deskhand start                      # start the daemon (systemd user service) and the panel
deskhand do "set chat to 60"        # run a request without speaking
deskhand watch                      # live events
deskhand state                      # the daemon's state as JSON
deskhand stop
```

The panel is a normal window: put it wherever you like and the desktop remembers it. Only if you set
`touch_output` (a small touchscreen) does it dock itself, frameless, in that screen's top-right corner.
It has three tabs: **Now** (what it heard and said, running agents with "Watch live" and Stop, timers),
**Activity** (every request, agent and Claude session today and before) and **Settings**. "Watch live"
opens a Claude Code look-alike terminal that follows the agent's session: you can scroll it, read its
screenshots, see its subagents, and type to the agent (Enter = after its current step, Ctrl+Enter = now,
Esc = interrupt).

### Safety

- Shutting down, restarting, sleeping, closing apps and similar ask first and say why.
- Agents must stop and ask (`NEEDS_PERMISSION:` + `REASON:`, asked aloud, answered yes/no) before anything
  destructive or hard to undo: deleting data, force-pushing, spending money, sending messages, starting a
  physical machine, restarting shared servers.
- Questions that are not yes/no (`NEEDS_ANSWER:` with optional `OPTIONS: a | b | c`, `PICK: several`,
  `REASON:`): pick one, pick several, or answer in your own words. They are read out with their choices, shown
  as buttons on the panel and as a list in the Watch-live window (arrows or a number, space to tick, Enter),
  and `deskhand questions` / `deskhand answer [ID] 2` answer them from a terminal. Saying "the second one",
  an option's name, "both" or "all of them" counts as picking.
- Agents work on their own hidden desks. `bin/vc-agent-guard` (a Claude Code PreToolUse hook) blocks any
  input tool aimed at your real screens unless you asked for your screen in so many words; looking is fine,
  and pictures are deleted when the job ends.
- Going live on a stream always asks yes or no first, from the voice tool and from agents (`vc-obs stream start`
  refuses without `--user-said-yes`), and adding a friend's stream while you are live asks too.
- Fast screen tasks and agents that act on your screens stop when you press Escape twice. Without the KWin plugin
  below, a screen task also pauses whenever you touch your mouse or keyboard and carries on once you leave them alone.
- Everything on an agent desk is muted: you never hear a desk.
- Agents run Claude Code with `--permission-mode auto`; the rules they get are in
  [`vc/agents.py`](vc/agents.py) (`RULES`) plus your `agent-rules.md`.

### Agents that don't take your mouse (optional KWin plugin)

When you let an agent use your screen, it normally borrows your pointer and focus for a moment. With the small KWin
plugin in [`kwin-hands/`](kwin-hands) its clicks, drags, scrolling and keys go straight into the window it works in:
your pointer does not move, your window keeps the focus, and you can keep working. Wayland and X11 windows both work.

It needs a Plasma Wayland session and KWin's headers (part of `kwin` on Arch; written for and tested with KWin 6.8):

```sh
kwin-hands/build.sh ~/.cache/deskhand-hands     # from a package: /usr/share/deskhand/kwin-hands/build.sh
sudo install -Dm755 ~/.cache/deskhand-hands/vchands.so /usr/lib/qt6/plugins/kwin/plugins/vchands.so
qdbus6 org.kde.KWin /Plugins org.kde.KWin.Plugins.LoadPlugin vchands     # or log in again; prints true
```

**Build and install it again after every KWin update**: KWin refuses a plugin made for another version, and Deskhand
then goes back to borrowing the pointer. To turn it off: the last command with `UnloadPlugin`.

Any program in your session can ask the plugin to click, so install it only if you trust what runs as your user.
Title bars, the bare desktop, desktop shortcuts (alt+tab, super), characters that are not on a US keyboard and drag and
drop between Wayland programs still borrow the real pointer or focus. While an agent has a Wayland menu open, your
first click only closes that menu; and a menu you have open may close when an agent types into an X11 window.

## How it works

```
talk key -> hotkey tool -> hotscribe (records, whisper.cpp) -> shim/ydotool -> vc.daemon
  dictation -> the real ydotool types it
  request   -> 1. a yes/no to a pending question, your own commands, phrasings it learned
               2. the planner (Claude; the local model while Claude is out) -> tool steps
               3. tools run; questions go to Claude (web + your MCP tools); jobs go to agents
```

Details for contributors: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

| Path | What |
| --- | --- |
| `vc/daemon.py` | press state machine, request handling, speech queue, timers, socket server |
| `vc/brain.py`, `vc/intent.py` | the planner prompt and parsing; the keyword matcher (hint and fallback) |
| `vc/tools.py`, `vc/spotify.py`, `vc/extras.py` | the tools: sound, media, screens, apps, windows, timers, music, memory, looking |
| `vc/agents.py` | agent jobs as Claude Code sessions, their rules, inbox, restarts |
| `vc/llm.py` | `claude -p` calls, the local fallback, usage-limit handling |
| `bin/vc-desk`, `bin/vc-desk-view` | the agents' hidden desktops, and a viewer to pull one onto your screen |
| `bin/vc-screen`, `bin/vc-cursor` | pictures of your screens and exact input; the assistant's own pointer |
| `vc/hands.py`, `kwin-hands/` | the agents' own hand: clicks and keys into a window without your pointer or focus |
| `bin/vc-agent-view` | the "watch live" window |
| `bin/vc-drive`, `vc/drive_extras.py` | fast hands: a warm Claude session that sees each picture and sends several clicks/keys at once (~1 s a step), with a "boss" model checking in parallel, cheap watching, a won/lost ledger and optional per-game rules |
| `vc/desks.py`, `vc/desk_audio.py`, `bin/vc-desk-mute` | who is on which agent desk; keeping desks silent |
| `bin/vc-game-wrap`, `bin/vc-unity-prefs` | Steam games on an agent desk |
| `vc/obs.py`, `bin/vc-obs` | OBS: stream, record, friends' Discord streams (pop out, capture, crop, place) |
| `vc/obs_windows.py`, `mirror/` | any window, tab or screen in a corner of the recording |
| `bin/vc-recording-guard` | keeps a video that is still being recorded from being lost by a delete |
| `panel/panel.py` | the touch panel and tray icon |

Settings are in `~/.config/deskhand/`, state and logs in `~/.local/state/deskhand/`
(`history.jsonl`, `memory.json`, `logs/daemon.log`, `logs/agents.log`, `agents/<id>/` scratch folders kept
30 days), voices and the local model in `~/.local/share/deskhand/`.

## Development

```sh
python3 -m unittest discover -s tests          # unit tests (no daemon, no sound, no Claude calls)
packaging/build-release.sh                     # build and check the release files into dist/
tests/say.py "turn chat up" "what did I ask"   # against a running daemon: prints what it decided and why
python3 tests/plan_eval.py                     # dry run: what the planner picks for every test phrase
```

`tests/live*.py` and `tests/e2e.sh` drive a real running daemon (they change volume and brightness and put
them back); run them only on your own desktop.

`kwin-hands/test/nested.sh` builds the KWin plugin and tests it in a private, invisible KWin with a simulated user.

Commits follow [Conventional Commits](https://www.conventionalcommits.org/) (`feat:`, `fix:`, `docs:` …);
PR titles and commit messages are checked in CI. Pull requests are welcome.

## Releases

Releases are automatic: every change merged into `main` updates one release pull request
(next version + changelog, by [release-please](https://github.com/googleapis/release-please)). Merging it
tags `vX.Y.Z`, publishes the GitHub release and attaches the Linux files: the tarball, the `.deb`, a
ready `PKGBUILD` and `SHA256SUMS`. See [CHANGELOG.md](CHANGELOG.md).

## License

[PolyForm Noncommercial 1.0.0](LICENSE): free to use, change and share for noncommercial purposes.
Selling it or any commercial use needs written permission first.

## Sonnet and Opus follow the newest model
Older Claude Code builds map their `sonnet`/`opus` aliases to an older release, so every `claude` call goes through
`llm.model_id()`: `sonnet` -> `claude-sonnet-5-6`, `opus` -> `claude-opus-5-6` (haiku/fable unchanged). Once a day
`llm.update_models()` tries the next minor and major id with a one-word call and saves the newest one that really answers
in `models.json` in the config folder (delete it to return to `llm.MODEL_DEFAULTS`). Tests: tests/test_models.py.
