#!/usr/bin/env bash
# Builds the Linux release files in dist/ and checks them:
#   deskhand-vX.Y.Z-linux.tar.gz  the app (bin/, vc/, panel/, shim/, kwin-hands/, mirror/, systemd/, desktop/, examples/, docs/,
#                                      install.sh, README.md, LICENSE, VERSION); unpack and run ./install.sh
#   deskhand_X.Y.Z_all.deb        Debian/Ubuntu package: the app in /usr/share/deskhand,
#                                      /usr/bin/deskhand and /usr/bin/deskhand-install
#   PKGBUILD                           packaging/PKGBUILD with the version and checksum filled in (Arch)
#   SHA256SUMS                         checksums of the tarball and the .deb
# Usage: packaging/build-release.sh [vX.Y.Z]   (default: VERSION; must match it)
# The tarball holds the committed files of HEAD (git archive), so modes are kept and stray local files
# never ship. The .deb is put together with ar + tar (no dpkg needed), owned by root, reproducible.
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")/.."

die() { echo "build-release: $*" >&2; exit 1; }

current=$(tr -d '[:space:]' < VERSION)
version=${1:-$current}
version=${version#v}
[[ $version =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || die "bad version '$version'"
[[ $version == "$current" ]] || die "asked for $version but VERSION says $current"

name=deskhand-v$version
tarball=$name-linux.tar.gz
deb=deskhand_${version}_all.deb
contents=(bin vc panel shim kwin-hands mirror systemd desktop examples docs install.sh README.md LICENSE VERSION)
required=(bin/deskhand bin/vc-desk bin/vc-screen bin/vc-agent-view bin/vc-agent-guard bin/vc-agent-inbox
          bin/vc-launch bin/vc-cursor bin/vc-desk-view bin/vc-desk-vnc bin/vc-blank bin/vc-drive bin/vc-obs
          bin/vc-desk-mute bin/vc-game-wrap bin/vc-unity-prefs shim/ydotool
          vc/daemon.py vc/agents.py vc/config.py vc/tts_server.py panel/panel.py
          kwin-hands/build.sh kwin-hands/vchands.cpp kwin-hands/vchands.json
          mirror/build.sh mirror/main.cpp mirror/mirror.qml vc/obs_windows.py bin/vc-recording-guard
          systemd/vc-recording-guard.service
          systemd/deskhand.service systemd/vc-ollama.service desktop/deskhand.desktop
          examples/settings.example.json examples/agent-rules.example.md examples/howto/README.md
          install.sh README.md LICENSE VERSION)
executables=(bin/deskhand bin/vc-desk bin/vc-screen bin/vc-agent-view bin/vc-agent-guard bin/vc-agent-inbox
             bin/vc-launch bin/vc-cursor bin/vc-desk-view bin/vc-desk-vnc bin/vc-blank bin/vc-drive bin/vc-obs
             bin/vc-desk-mute bin/vc-game-wrap bin/vc-unity-prefs shim/ydotool kwin-hands/build.sh mirror/build.sh bin/vc-recording-guard install.sh)
# SOURCE_DATE_EPOCH: the commit time, so the .deb is the same every time it is built from the same commit
export SOURCE_DATE_EPOCH=${SOURCE_DATE_EPOCH:-$(git log -1 --format=%ct)}

rm -rf dist
mkdir -p dist
git -c tar.umask=0022 archive --format=tar --prefix="$name/" HEAD -- "${contents[@]}" | gzip -9n > "dist/$tarball"
sum=$(sha256sum "dist/$tarball" | cut -d' ' -f1)
sed -e "s/^pkgver=.*/pkgver=$version/" -e "s/^sha256sums=.*/sha256sums=('$sum')/" packaging/PKGBUILD > dist/PKGBUILD

# --- the .deb ---------------------------------------------------------------------
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
tar -xzf "dist/$tarball" -C "$tmp"
root=$tmp/$name
pkg=$tmp/deb
mkdir -p "$pkg/usr/share/deskhand" "$pkg/usr/bin" "$pkg/usr/share/applications" \
         "$pkg/usr/share/doc/deskhand" "$pkg/DEBIAN"
cp -a "$root/bin" "$root/vc" "$root/panel" "$root/shim" "$root/kwin-hands" "$root/mirror" "$root/systemd" "$root/desktop" "$root/examples" \
      "$root/docs" "$root/install.sh" "$root/VERSION" "$pkg/usr/share/deskhand/"
install -m644 "$root/desktop/deskhand.desktop" "$pkg/usr/share/applications/deskhand.desktop"
install -m644 "$root/README.md" "$pkg/usr/share/doc/deskhand/README.md"
install -m644 "$root/LICENSE" "$pkg/usr/share/doc/deskhand/copyright"
ln -s /usr/share/deskhand/install.sh "$pkg/usr/bin/deskhand-install"
ln -s /usr/share/deskhand/bin/deskhand "$pkg/usr/bin/deskhand"
size=$(du -sk --exclude=DEBIAN "$pkg" | cut -f1)
sed -e "s/@VERSION@/$version/" -e "s/@SIZE@/$size/" packaging/debian-control > "$pkg/DEBIAN/control"
(cd "$pkg" && find usr -type f -print0 | sort -z | xargs -0 md5sum > DEBIAN/md5sums)
find "$pkg" -exec touch -h -d "@$SOURCE_DATE_EPOCH" {} +
tarflags=(--owner=0 --group=0 --numeric-owner --sort=name --mtime="@$SOURCE_DATE_EPOCH" --format=gnu)
(cd "$pkg/DEBIAN" && tar "${tarflags[@]}" -czf "$tmp/control.tar.gz" ./control ./md5sums)
(cd "$pkg" && tar "${tarflags[@]}" --exclude=./DEBIAN -czf "$tmp/data.tar.gz" ./usr)
printf '2.0\n' > "$tmp/debian-binary"
(cd "$tmp" && ar rcD "$OLDPWD/dist/$deb" debian-binary control.tar.gz data.tar.gz)
(cd dist && sha256sum "$tarball" "$deb" > SHA256SUMS)

# --- checks ------------------------------------------------------------------------
[[ $(tar -tzf "dist/$tarball" | cut -d/ -f1 | sort -u) == "$name" ]] || die "tarball must contain only $name/"
expected=$(git ls-files -- "${contents[@]}" | sort)
actual=$(cd "$root" && find . -type f -o -type l | sed 's|^\./||' | sort)
[[ $expected == "$actual" ]] || die "tarball contents differ from the committed files:
$(diff <(echo "$expected") <(echo "$actual") || true)"
for f in "${required[@]}"; do [[ -f $root/$f ]] || die "missing $f"; done
for f in "${executables[@]}"; do [[ -x $root/$f ]] || die "$f is not executable"; done
[[ $(tr -d '[:space:]' < "$root/VERSION") == "$version" ]] || die "VERSION in the tarball is not $version"
grep -q "^pkgver=$version\$" dist/PKGBUILD || die "PKGBUILD pkgver not set"
grep -q "^sha256sums=('$sum')\$" dist/PKGBUILD || die "PKGBUILD checksum not set"
(cd dist && sha256sum -c --quiet SHA256SUMS)
"$root/install.sh" --help > /dev/null || die "install.sh --help failed"
bash -n "$root/install.sh" && bash -n "$root/bin/vc-agent-inbox" && sh -n "$root/bin/vc-launch"
for f in "$root"/vc/*.py "$root/panel/panel.py" "$root/shim/ydotool" "$root"/bin/vc-agent-guard "$root"/bin/vc-agent-view \
         "$root"/bin/vc-cursor "$root"/bin/vc-desk "$root"/bin/vc-desk-view "$root"/bin/vc-desk-vnc "$root"/bin/vc-screen \
         "$root"/bin/vc-blank "$root"/bin/deskhand; do
  python3 -c 'import ast, sys; ast.parse(open(sys.argv[1]).read())' "$f" || die "$f does not parse"
done
python3 -I "$root/bin/deskhand" --help > /dev/null || die "deskhand --help failed"
python3 -I -c 'import json, sys; json.load(open(sys.argv[1]))' "$root/examples/settings.example.json" \
  || die "settings.example.json is not valid JSON"
if command -v desktop-file-validate > /dev/null; then desktop-file-validate "$root/desktop/deskhand.desktop"; fi
# the .deb: ar members in the right order, control fields filled in, the app and both commands inside
[[ $(ar t "dist/$deb" | tr '\n' ' ') == "debian-binary control.tar.gz data.tar.gz " ]] || die ".deb members wrong"
mkdir "$tmp/chk"
(cd "$tmp/chk" && ar x "$OLDPWD/dist/$deb" && tar -xzf control.tar.gz ./control && tar -tvzf data.tar.gz > list)
grep -q "^Version: $version\$" "$tmp/chk/control" || die ".deb Version not set"
grep -q "^Installed-Size: [0-9]" "$tmp/chk/control" || die ".deb Installed-Size not set"
grep -q ' ./usr/bin/deskhand -> /usr/share/deskhand/bin/deskhand$' "$tmp/chk/list" || die ".deb has no /usr/bin/deskhand"
grep -Eq '^-rwxr-xr-x (root/root|0/0) .* \./usr/share/deskhand/install\.sh$' "$tmp/chk/list" \
  || die ".deb install.sh not root-owned/executable"
if grep -Ev '^[^ ]+ (root/root|0/0) ' "$tmp/chk/list"; then die ".deb has files not owned by root"; fi
if command -v dpkg-deb > /dev/null; then dpkg-deb --info "dist/$deb" > /dev/null && dpkg-deb --contents "dist/$deb" > /dev/null; fi

echo "built and checked:"
ls -l dist
