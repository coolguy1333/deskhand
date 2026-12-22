#!/bin/bash
# End-to-end test through the real hotscribe service with recorded speech instead of the mic.
#   tests/e2e.sh <wav> [tap]     "tap" = quick tap first, then the clip (the no-wake-word way)
# Nothing is really typed: the shim writes would-be keystrokes to $OUT. Don't press G4 while this runs.
# Runs against a real running daemon on your own desktop; some checks assume optional pieces (Audio Mixer
# channels, a soundboard, Spotifast playlists, a touchscreen, Steam games) and fail without them.
set -u
WAV=$1; TAP=${2:-}
OUT=${OUT:-/tmp/vc-e2e-typed.txt}; : > "$OUT"
D=/run/user/$(id -u)/systemd/user/hotscribe.service.d
mkdir -p "$D"
cleanup() { rm -f "$D/vc-test.conf"; rmdir "$D" 2>/dev/null; systemctl --user daemon-reload; }
trap cleanup EXIT
printf '[Service]\nEnvironment="HOTSCRIBE_TEST_AUDIO_CMD=ffmpeg -loglevel quiet -re -i %s -f s16le -ac 1 -ar 16000 -"\nEnvironment=VC_SHIM_DRYRUN=%s\n' "$WAV" "$OUT" > "$D/vc-test.conf"
systemctl --user daemon-reload
conf() { printf '[Service]\nEnvironment="HOTSCRIBE_TEST_AUDIO_CMD=ffmpeg -loglevel quiet -re -i %s -f s16le -ac 1 -ar 16000 -"\nEnvironment=VC_SHIM_DRYRUN=%s\n' "$1" "$OUT" > "$D/vc-test.conf"; systemctl --user daemon-reload; }
if [ -n "$TAP" ]; then
  conf "$(dirname "$WAV")/silence.wav"     # a real tap has no speech in it
  hotscribe start; sleep 0.2; hotscribe stop
  for _ in $(seq 40); do [ "$(systemctl --user show -p ActiveState --value hotscribe.service)" = inactive ] && break; sleep 0.05; done
  conf "$WAV"
fi
hotscribe start
sleep 1
for _ in $(seq 300); do [ "$(systemctl --user show -p ActiveState --value hotscribe.service)" = inactive ] && break; sleep 0.1; done
sleep 0.5
echo "typed: $(tr '\n' '|' < "$OUT")"
