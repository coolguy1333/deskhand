#!/bin/sh
# Build the test-only plugin (the user's simulated mouse and keyboard). -> build/vcfakeuser.so
here="$(realpath "$(dirname "$0")")"
tmp="$(mktemp)"
sed "s#vchands#vcfakeuser#g; s#^cd .*#cd '$here'#" "$here/../build.sh" > "$tmp"
sh "$tmp" "$here/build"
r=$?
rm -f "$tmp"
exit $r
