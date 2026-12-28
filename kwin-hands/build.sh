#!/bin/sh
# Build the KWin plugin (must be rebuilt for every new KWin version: KWin refuses one built for another).
#   build.sh [folder]    -> folder/vchands.so (default: build/ next to this file)
# Install: see README, "Agents that don't take your mouse".
set -e
OUT="$(realpath -m "${1:-$(dirname "$0")/build}")"
mkdir -p "$OUT"
cd "$(dirname "$0")"
F="-std=c++23 -O2 -fPIC -Wall -I/usr/include/kwin $(pkg-config --cflags Qt6Core Qt6Gui Qt6DBus Qt6Quick Qt6Widgets wayland-server epoxy libdrm xkbcommon) -I/usr/include/KF6/KCoreAddons -I/usr/include/KF6/KConfig -I/usr/include/KF6/KConfigCore -I/usr/include/KF6/KConfigGui -I/usr/include/KF6/KWindowSystem -DVULKAN_HPP_NO_EXCEPTIONS=1 -DVULKAN_HPP_ASSERT_ON_RESULT=void -DVULKAN_HPP_NO_SPACESHIP_OPERATOR=1 -DVULKAN_HPP_TYPESAFE_CONVERSION=1 -DVULKAN_HPP_HANDLES_MOVE_EXCHANGE=1"
"$(pkg-config --variable=libexecdir Qt6Core)/moc" -I/usr/include/kwin -I/usr/include/qt6 vchands.cpp -o "$OUT/vchands.moc"
# shellcheck disable=SC2046,SC2086
g++ $F "-I$OUT" -shared vchands.cpp -o "$OUT/vchands.so" -lkwin -lxcb $(pkg-config --libs Qt6Core Qt6Gui Qt6DBus) -Wl,--no-undefined
echo "built $OUT/vchands.so for KWin $(sed -n 's/.*KWIN_PLUGIN_VERSION_STRING "\(.*\)"/\1/p' /usr/include/kwin/config-kwin.h)"
