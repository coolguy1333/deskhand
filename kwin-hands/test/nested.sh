#!/bin/bash
# Test the plugin in a private, invisible KWin with its own D-Bus: nothing here can reach the real desktop.
#   kwin-hands/test/nested.sh [run.py|screen.py|desk.py|stress.py 60|wine.py /tmp/pictures]...   (default: run screen desk stress)
set -e
here="$(cd "$(dirname "$0")" && pwd)"
"$here/../build.sh"
"$here/build.sh"
R="$(mktemp -d /tmp/vch.XXXX)"              # short: socket paths may not be longer than ~100 characters
finish() {
    pkill -TERM -P "$kw" 2>/dev/null || true
    sleep 1
    fusermount3 -uz "$R/run/doc" 2>/dev/null || true       # the document portal of the private D-Bus
    rm -rf "$R"
}
kw=0
trap finish EXIT
mkdir -p "$R/run" "$R/home/.config" "$R/plug/kwin/plugins"
chmod 700 "$R/run"
cp "$here"/../build/*.so "$here"/build/*.so "$R/plug/kwin/plugins/"
cat > "$R/env" <<X
export HOME=$R/home XDG_RUNTIME_DIR=$R/run XDG_CONFIG_HOME=$R/home/.config XDG_DATA_HOME=$R/home/.local/share \
 XDG_CACHE_HOME=$R/home/.cache XDG_STATE_HOME=$R/home/.local/state XDG_CURRENT_DESKTOP=KDE XDG_SESSION_TYPE=wayland \
 KWIN_WAYLAND_NO_PERMISSION_CHECKS=1 KWIN_SCREENSHOT_NO_PERMISSION_CHECKS=1 PULSE_SERVER=unix:/nonexistent
unset VC_AGENT_WORK VC_SCREEN_DIR VC_AGENT_INBOX SESSION_MANAGER XAUTHORITY WAYLAND_DISPLAY DISPLAY
X
# shellcheck disable=SC2016
printf '#!/bin/bash\necho "$DISPLAY" > %s/x\nwhile [ -d %s ]; do sleep 1; done\n' "$R" "$R" > "$R/child"
chmod +x "$R/child"
start() {
    rm -f "$R/x"
    (
        # shellcheck disable=SC1091
        . "$R/env"
        # shellcheck disable=SC2016
        exec dbus-run-session -- bash -c 'echo "$DBUS_SESSION_BUS_ADDRESS" > "$1/bus"; QT_PLUGIN_PATH="$1/plug" exec kwin_wayland \
            --virtual --width 1600 --height 900 --socket wayland-vch --no-lockscreen --xwayland "$1/child"' _ "$R" \
            > "$R/kwin.log" 2>&1
    ) &
    kw=$!
    for _ in $(seq 60); do [ -s "$R/x" ] && break; sleep 0.25; done
    sleep 1.5
}
[ $# -gt 0 ] || set -- run.py screen.py desk.py "stress.py 40"
bad=0
for t in "$@"; do
    echo "== $t"
    start
    read -r name arg <<< "$t"
    (
        # shellcheck disable=SC1091
        . "$R/env"
        DBUS_SESSION_BUS_ADDRESS="$(cat "$R/bus")" WAYLAND_DISPLAY=wayland-vch \
            timeout 170 python3 "$here/$name" "$(cat "$R/x")" ${arg:+"$arg"} 2>&1 | grep -v 'user scope bus' | { grep -v '^PASS' || true; }
        exit "${PIPESTATUS[0]}"
    ) || { bad=1; echo "FAILED: $name"; }
    pgrep -P "$kw" > /dev/null || { bad=1; echo "KWIN DIED"; tail -20 "$R/kwin.log"; }
    pkill -TERM -P "$kw" || true
    wait "$kw" 2>/dev/null || true
done
exit $bad
