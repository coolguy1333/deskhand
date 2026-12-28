#!/bin/sh
# Build the window mirror (Qt 6 Quick, CMake; at run time Plasma's own QML modules org.kde.pipewire and
# org.kde.taskmanager) and allow it to copy window pictures: KWin lets only the program named in this .desktop file
# do that. Deleting ~/.local/share/applications/vc-window-mirror.desktop takes the permission away again.
set -e
here="$(realpath "$(dirname "$0")")"
data="${XDG_DATA_HOME:-$HOME/.local/share}"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
cmake -S "$here" -B "$tmp" -DCMAKE_BUILD_TYPE=Release > /dev/null
cmake --build "$tmp"
install -Dm755 "$tmp/vc-window-mirror" "$data/deskhand/mirror/vc-window-mirror"
mkdir -p "$data/applications"
cat > "$data/applications/vc-window-mirror.desktop" <<X
[Desktop Entry]
Type=Application
Name=Windows for OBS
Comment=Deskhand: shows chosen windows to OBS (KWin lets this program copy any window's picture)
Exec=$data/deskhand/mirror/vc-window-mirror
NoDisplay=true
X-KDE-Wayland-Interfaces=zkde_screencast_unstable_v1
X
if command -v kbuildsycoca6 > /dev/null; then kbuildsycoca6 > /dev/null 2>&1 || true; fi
echo "built $data/deskhand/mirror/vc-window-mirror"
