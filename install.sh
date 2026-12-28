#!/usr/bin/env bash
# deskhand installer, for the current user. Safe to re-run. It never runs sudo:
# when something needs root it prints the command for you to run.
#
#   ./install.sh                 copy the app to ~/.local/share/deskhand/app (from a system package:
#                                use /usr/share/deskhand as is), link `deskhand` into ~/.local/bin,
#                                write the systemd user unit, the login autostart entry and the menu entry,
#                                write example settings, and hook into hotscribe's typing command
#   ./install.sh --in-place      run from this folder instead of copying it (for a git clone you develop in)
#   ./install.sh --tts           also set up the voice: a Python venv with kokoro-onnx + the Kokoro model files
#                                (~340 MB) in ~/.local/share/deskhand/tts
#   ./install.sh --local-model   also set up the offline fallback: a private ollama on :11435 (needs ollama
#                                installed) and pull the local model (qwen3.5:9b, ~6.6 GB)
#   ./install.sh --recording-guard  also run a small service that undoes deleting a video while OBS still records it
#   ./install.sh --no-hotscribe  don't touch hotscribe's config (you wire the typing command yourself)
#   ./install.sh --no-autostart  don't start deskhand at login
#   ./install.sh --check         only check what is installed and what is missing
#   ./install.sh --uninstall     remove the links, units and menu entries this script made and unhook
#                                hotscribe (settings, memory and logs in ~/.config / ~/.local/state stay)
#
# Paths: settings in ~/.config/deskhand, state and logs in ~/.local/state/deskhand,
# voices and the local model in ~/.local/share/deskhand.
set -euo pipefail

SRC=$(cd "$(dirname "$(readlink -f "$0")")" && pwd)
XDG_CONFIG_HOME=${XDG_CONFIG_HOME:-$HOME/.config}
XDG_DATA_HOME=${XDG_DATA_HOME:-$HOME/.local/share}
CONFIG_DIR=$XDG_CONFIG_HOME/deskhand
DATA_DIR=$XDG_DATA_HOME/deskhand
BIN_DIR=$HOME/.local/bin
UNIT_DIR=$XDG_CONFIG_HOME/systemd/user
AUTOSTART=$XDG_CONFIG_HOME/autostart/deskhand.desktop
MENU=$XDG_DATA_HOME/applications/deskhand.desktop
HOTSCRIBE_CONFIG=$XDG_CONFIG_HOME/hotscribe/config.env
TTS_DIR=$DATA_DIR/tts
# Kokoro voice model files (kokoro-onnx's own release), checked against these sums
KOKORO_URL=https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0
KOKORO_SUMS=(
  "kokoro-v1.0.onnx 7d5df8ecf7d4b1878015a32686053fd0eebe2bc377234608764cc0ef3636a6c5"
  "voices-v1.0.bin bca610b8308e8d99f32e6fe4197e7ec01679264efed0cac9140fe9c29f1fbf7d"
)
KOKORO_ONNX_VERSION=0.6.1
LOCAL_MODEL=qwen3.5:9b

usage() { awk 'NR == 1 { next } /^#/ { sub(/^# ?/, ""); print; next } { exit }' "$0"; }
say()  { printf '%s\n' "$*"; }
warn() { printf 'warning: %s\n' "$*" >&2; }
die()  { printf 'error: %s\n' "$*" >&2; exit 1; }

mode=install inplace=0 tts=0 localmodel=0 hotscribe=1 autostart=1 guard=0
for arg in "$@"; do
  case $arg in
    --in-place) inplace=1 ;;
    --tts) tts=1 ;;
    --local-model) localmodel=1 ;;
    --recording-guard) guard=1 ;;
    --no-hotscribe) hotscribe=0 ;;
    --no-autostart) autostart=0 ;;
    --check) mode=check ;;
    --uninstall) mode=uninstall ;;
    -h|--help) usage; exit 0 ;;
    *) usage >&2; exit 2 ;;
  esac
done

[[ $EUID -ne 0 ]] || die "run this as your own user, not root (it sets up per-user services)"

# Where the app lives: a system package installs it read-only under /usr/share/deskhand and is used as is.
if [[ $SRC == /usr/* || $inplace == 1 ]]; then
  APP=$SRC
else
  APP=$DATA_DIR/app
fi

# --------------------------------------------------------------------------- checks
# command | what it is for | required (1) or optional (0)
DEPS=(
  "python3|runs everything|1"
  "claude|Claude Code CLI: the brain, questions and agents (npm i -g @anthropic-ai/claude-code, then sign in)|1"
  "hotscribe|speech to text on a held key (github.com/coolguy1333/hotscribe)|1"
  "systemd-run|user services and app scopes|1"
  "qdbus6|talking to KWin (Qt 6 tools)|1"
  "kscreen-doctor|screen list and brightness (KDE)|1"
  "paplay|playing the spoken answers (PulseAudio/PipeWire utils)|1"
  "pactl|volume and mute without Audio Mixer (same package as paplay)|1"
  "ydotool|typing dictated text (hotscribe's typing tool)|1"
  "Xwayland|the agents' own hidden desks|0"
  "firefox|the browser on the agents' desks|0"
  "alacritty|the live activity strip under each agent desk|0"
  "konsole|the \"watch live\" agent window|0"
  "wl-copy|copying text from the agent window (wl-clipboard)|0"
  "notify-send|desktop notifications (libnotify)|0"
  "spectacle|\"take a screenshot\"|0"
  "kde-inhibit|keeping the PC awake while the screens are blanked|0"
  "spotifast|music commands (Spotifast player CLI)|0"
  "ollama|offline fallback model (--local-model)|0"
)
PYMODS=(
  "PySide6|the panel, the pointer overlay and the desk viewer (pyside6 / python3-pyside6.*)|1"
  "Xlib|the agent desks (python-xlib / python3-xlib)|1"
  "evdev|noticing your own keyboard and mouse use (python-evdev / python3-evdev)|1"
  "PIL|screen pictures (python-pillow / python3-pil)|1"
  "numpy|sound level checks and waiting for the screen to settle (python-numpy / python3-numpy)|0"
  "dbus|fast screenshots and window control from KWin, else slower spectacle (python-dbus / python3-dbus)|0"
  "gi|the same, with dbus (python-gobject / python3-gi)|0"
)

check() {
  local missing=0 row cmd why req
  say "Programs:"
  for row in "${DEPS[@]}"; do
    IFS='|' read -r cmd why req <<< "$row"
    if command -v "$cmd" > /dev/null 2>&1; then
      say "  ok       $cmd"
    elif [[ $req == 1 ]]; then
      say "  MISSING  $cmd  ($why)"; missing=1
    else
      say "  -        $cmd  (optional: $why)"
    fi
  done
  say "Python modules (system python3):"
  for row in "${PYMODS[@]}"; do
    IFS='|' read -r cmd why req <<< "$row"
    if python3 -c "import $cmd" > /dev/null 2>&1; then
      say "  ok       $cmd"
    elif [[ $req == 1 ]]; then
      say "  MISSING  $cmd  ($why)"; missing=1
    else
      say "  -        $cmd  (optional: $why)"
    fi
  done
  if python3 -c 'import PySide6.QtQuick' > /dev/null 2>&1 && [[ ! -d /usr/lib/qt6/qml/org/kde/layershell && ! -d /usr/lib/x86_64-linux-gnu/qt6/qml/org/kde/layershell ]]; then
    say "  -        layer-shell-qt  (optional: the assistant's own pointer overlay)"
  fi
  if [[ -x $TTS_DIR/venv/bin/python ]]; then say "Voice: installed ($TTS_DIR)"; else say "Voice: not set up (run ./install.sh --tts)"; fi
  if [[ -f $HOTSCRIBE_CONFIG ]] && grep -q "^HOTSCRIBE_TYPE_CMD=.*deskhand" "$HOTSCRIBE_CONFIG"; then
    say "hotscribe: hooked"
  else
    say "hotscribe: not hooked yet"
  fi
  return $missing
}

# --------------------------------------------------------------------------- hotscribe hook
hotscribe_hook() {
  local cmd="$APP/shim/ydotool type --key-delay 3 --escape=0 --"
  if [[ ! -f $HOTSCRIBE_CONFIG ]]; then
    warn "no $HOTSCRIBE_CONFIG yet: install hotscribe first (its install.sh writes it), then re-run this"
    return 0
  fi
  cp -p "$HOTSCRIBE_CONFIG" "$HOTSCRIBE_CONFIG.before-deskhand"
  if grep -q '^HOTSCRIBE_TYPE_CMD=' "$HOTSCRIBE_CONFIG"; then
    sed -i "s|^HOTSCRIBE_TYPE_CMD=.*|HOTSCRIBE_TYPE_CMD=\"$cmd\"|" "$HOTSCRIBE_CONFIG"
  else
    printf '\n# deskhand: every dictated piece of text goes past the assistant first\nHOTSCRIBE_TYPE_CMD="%s"\n' "$cmd" >> "$HOTSCRIBE_CONFIG"
  fi
  say "hotscribe now types through deskhand (old config saved as config.env.before-deskhand)"
}

hotscribe_unhook() {
  [[ -f $HOTSCRIBE_CONFIG ]] || return 0
  if grep -q '^HOTSCRIBE_TYPE_CMD=.*deskhand' "$HOTSCRIBE_CONFIG"; then
    sed -i '/^# deskhand: every dictated piece/d; /^HOTSCRIBE_TYPE_CMD=.*deskhand/d' "$HOTSCRIBE_CONFIG"
    say "hotscribe types by itself again"
  fi
}

# --------------------------------------------------------------------------- voice (Kokoro)
setup_tts() {
  mkdir -p "$TTS_DIR"
  if [[ ! -x $TTS_DIR/venv/bin/python ]]; then
    python3 -m venv "$TTS_DIR/venv" || die "python3 -m venv failed (Debian/Ubuntu: apt install python3-venv)"
  fi
  "$TTS_DIR/venv/bin/python" -m pip install --quiet --upgrade pip
  "$TTS_DIR/venv/bin/python" -m pip install --quiet "kokoro-onnx==$KOKORO_ONNX_VERSION"
  local row f sum
  for row in "${KOKORO_SUMS[@]}"; do
    read -r f sum <<< "$row"
    if [[ ! -s $TTS_DIR/$f ]]; then
      say "downloading $f"
      curl -fL --retry 3 -o "$TTS_DIR/$f.part" "$KOKORO_URL/$f"
      echo "$sum  $TTS_DIR/$f.part" | sha256sum -c --quiet - || { rm -f "$TTS_DIR/$f.part"; die "$f: checksum mismatch"; }
      mv "$TTS_DIR/$f.part" "$TTS_DIR/$f"
    fi
  done
  "$TTS_DIR/venv/bin/python" -c 'import kokoro_onnx' || die "kokoro-onnx did not install"
  say "voice ready (Kokoro). Other voices: Settings tab of the panel. Piper voices: pip install piper-tts into"
  say "  $TTS_DIR/venv and put <voice>.onnx + .onnx.json next to the Kokoro files"
}

# --------------------------------------------------------------------------- offline fallback (ollama)
setup_local_model() {
  local ollama
  ollama=$(command -v ollama) || die "ollama is not installed (https://ollama.com/download), so --local-model can't be set up"
  mkdir -p "$UNIT_DIR" "$DATA_DIR/ollama"
  sed "s|@OLLAMA@|$ollama|" "$APP/systemd/vc-ollama.service" > "$UNIT_DIR/vc-ollama.service"
  systemctl --user daemon-reload
  systemctl --user enable --now vc-ollama.service
  say "pulling $LOCAL_MODEL into $DATA_DIR/ollama (this is big)"
  OLLAMA_HOST=127.0.0.1:11435 "$ollama" pull "$LOCAL_MODEL"
}

# --------------------------------------------------------------------------- install / uninstall
install_app() {
  if [[ $APP != "$SRC" ]]; then
    mkdir -p "$APP"
    # a clean copy: what the release ships, nothing left over from an older version
    local tmp
    tmp=$(mktemp -d "$DATA_DIR/app.new.XXXXXX")
    cp -a "$SRC/bin" "$SRC/vc" "$SRC/panel" "$SRC/shim" "$SRC/kwin-hands" "$SRC/mirror" "$SRC/systemd" "$SRC/desktop" "$SRC/examples" \
          "$SRC/install.sh" "$SRC/VERSION" "$SRC/README.md" "$SRC/LICENSE" "$tmp/"
    [[ -d $SRC/docs ]] && cp -a "$SRC/docs" "$tmp/"
    rm -rf "$APP.old"
    mv "$APP" "$APP.old" && mv "$tmp" "$APP" && rm -rf "$APP.old"
    say "app copied to $APP"
  fi
  mkdir -p "$BIN_DIR" "$UNIT_DIR" "$CONFIG_DIR" "$DATA_DIR/howto" "$(dirname "$MENU")"
  chmod 700 "$CONFIG_DIR"
  if [[ $APP != /usr/* ]]; then
    ln -sfn "$APP/bin/deskhand" "$BIN_DIR/deskhand"
  fi
  local exe
  exe=$(command -v deskhand || echo "$BIN_DIR/deskhand")
  sed "s|@APP@|$APP|" "$APP/systemd/deskhand.service" > "$UNIT_DIR/deskhand.service"
  systemctl --user daemon-reload 2>/dev/null || warn "systemctl --user daemon-reload failed (no user session?)"
  sed "s|^Exec=.*|Exec=$exe start|" "$APP/desktop/deskhand.desktop" > "$MENU"
  if [[ $autostart == 1 ]]; then
    mkdir -p "$(dirname "$AUTOSTART")"
    cp "$MENU" "$AUTOSTART"
  else
    rm -f "$AUTOSTART"
  fi
  [[ -f $CONFIG_DIR/settings.json ]] || install -m 600 "$APP/examples/settings.example.json" "$CONFIG_DIR/settings.json"
  [[ -f $CONFIG_DIR/agent-rules.md ]] || install -m 600 "$APP/examples/agent-rules.example.md" "$CONFIG_DIR/agent-rules.md"
  [[ -f $DATA_DIR/howto/README.md ]] || install -m 644 "$APP/examples/howto/README.md" "$DATA_DIR/howto/README.md"
  [[ $hotscribe == 1 ]] && hotscribe_hook
  [[ $tts == 1 ]] && setup_tts
  [[ $localmodel == 1 ]] && setup_local_model
  # (asked for now, or set up earlier: keep its path right)
  if [[ $guard == 1 || -f $UNIT_DIR/vc-recording-guard.service ]]; then
    sed "s|@APP@|$APP|" "$APP/systemd/vc-recording-guard.service" > "$UNIT_DIR/vc-recording-guard.service"
    systemctl --user daemon-reload 2>/dev/null || true
    [[ $guard == 0 ]] || systemctl --user enable --now vc-recording-guard.service
  fi
  say ""
  check || warn "some required programs are missing (above); deskhand won't fully work until they are installed"
  say ""
  say "Done. Next:"
  say "  1. edit $CONFIG_DIR/settings.json (your monitors, home for the weather, the talk key's name)"
  say "     and $CONFIG_DIR/agent-rules.md (your own rules for every agent)"
  say "  2. deskhand start      (starts the daemon and opens the panel; it also starts at login)"
  [[ -x $TTS_DIR/venv/bin/python ]] || say "  3. ./install.sh --tts     for spoken answers"
}

uninstall_app() {
  systemctl --user stop deskhand.service 2>/dev/null || true
  systemctl --user disable --now vc-ollama.service 2>/dev/null || true
  systemctl --user disable --now vc-recording-guard.service 2>/dev/null || true
  rm -f "$UNIT_DIR/deskhand.service" "$UNIT_DIR/vc-ollama.service" "$UNIT_DIR/vc-recording-guard.service" "$AUTOSTART" "$MENU"
  if [[ -L $BIN_DIR/deskhand ]]; then rm -f "$BIN_DIR/deskhand"; fi
  systemctl --user daemon-reload 2>/dev/null || true
  hotscribe_unhook
  rm -f "$XDG_DATA_HOME/applications/vc-window-mirror.desktop" "$DATA_DIR/mirror/vc-window-mirror"
  if [[ $APP == "$DATA_DIR/app" && -d $APP ]]; then rm -rf "$APP"; fi
  say "removed. Settings ($CONFIG_DIR), state (~/.local/state/deskhand) and voices ($DATA_DIR) were kept."
}

case $mode in
  check) check ;;
  uninstall) uninstall_app ;;
  install) install_app ;;
esac
