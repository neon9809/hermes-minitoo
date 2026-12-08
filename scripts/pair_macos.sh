#!/usr/bin/env bash
# pair_macos.sh — one-time macOS pairing of a Divoom speaker as an A2DP sink, from the terminal
# (no System Settings clicking). BLE control needs no pairing; this is only for playing sounds.
#
#   usage: scripts/pair_macos.sh [MAC]          MAC omitted → picked from a 10 s inquiry by name
#   env:   MINITOO_AUDIO_NAME (default "Divoom") — the classic name is "<Model>-Audio"
#
# Needs:  brew install blueutil switchaudio-osx      (the skill venv, or python3, for ca_volume.py)
# Needs:  Bluetooth permission for the calling app — macOS prompts once the first time anything
#         touches Bluetooth, and the call BLOCKS until the prompt is answered (it does not error).
#         Run this from Terminal.app so the prompt is attributed to Terminal. A Hermes gateway
#         tree inherits the grant given to /usr/bin/osascript (its LaunchAgent wrapper).
#
# What it does
#   1. blueutil --pair (Just Works, no PIN)
#   2. connect until Services shows A2DP — right after pairing the first connect only brings up
#      ACL/AVRCP; a disconnect/connect cycle is what makes A2DP appear (bluetoothd logs
#      "No audio device was found for a2dpHandle 0")
#   3. keep the Mac's previous default output device (macOS switches it to a newly paired speaker)
#   4. pin the speaker's CoreAudio volume to 20 % (= 3/15 on the speaker). CoreAudio pushes its
#      per-device volume over AVRCP absolute volume whenever the A2DP stream opens, so this — not
#      the protocol's BD 34 — is the setting that sticks.
set -euo pipefail
MAC="${1:-${MINITOO_MAC:-}}"
NAME="${MINITOO_AUDIO_NAME:-Divoom}"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PY="$HERE/../.venv/bin/python"; [[ -x "$PY" ]] || PY=python3

command -v blueutil >/dev/null || { echo "missing blueutil: brew install blueutil" >&2; exit 1; }
has_a2dp() { system_profiler SPBluetoothDataType 2>/dev/null | grep -i -A12 "$NAME" | grep -q "A2DP"; }
wait_a2dp() { for _ in $(seq 1 12); do has_a2dp && return 0; sleep 1; done; return 1; }
norm() { echo "$1" | tr 'A-Z' 'a-z'; }

if [[ -z "$MAC" ]]; then
  echo "no MAC given — inquiring 10 s for a device named \"${NAME}…-Audio\" (power the speaker on first) ..."
  MAC="$(blueutil --inquiry 10 2>/dev/null | grep -i "name: \"$NAME" | head -1 | sed -E 's/^address: ([^,]+),.*/\1/')"
  [[ -n "$MAC" ]] || { echo "no \"$NAME\" device in range — power it on (pairing mode), or pass its MAC" >&2; exit 2; }
  echo "found $MAC"
fi
MAC_L="$(norm "$MAC")"

before=""
if command -v SwitchAudioSource >/dev/null; then before="$(SwitchAudioSource -c 2>/dev/null || true)"; fi

if blueutil --paired 2>/dev/null | grep -q "$MAC_L"; then
  echo "already paired: $MAC"
else
  echo "pairing $MAC ..."
  blueutil --pair "$MAC"
fi

if has_a2dp; then
  echo "A2DP already up"
else
  blueutil --connect "$MAC" >/dev/null 2>&1 || true
  if ! wait_a2dp; then
    echo "A2DP not yet up — reconnecting once (post-pairing quirk)"
    blueutil --disconnect "$MAC" >/dev/null 2>&1 || true
    sleep 2
    blueutil --connect "$MAC" >/dev/null 2>&1 || true
    wait_a2dp || { echo "A2DP did not come up — is the speaker on and not held by the phone app?" >&2; exit 3; }
  fi
fi
system_profiler SPBluetoothDataType 2>/dev/null | grep -i -A12 "$NAME" | grep -i "services" | head -1

if command -v SwitchAudioSource >/dev/null; then
  cur="$(SwitchAudioSource -c 2>/dev/null || true)"
  if [[ -n "$before" && "$before" != *"$NAME"* && "$cur" != "$before" ]]; then
    SwitchAudioSource -t output -s "$before" >/dev/null
    SwitchAudioSource -t system -s "$before" >/dev/null
    echo "default output restored: $before"
  fi
fi
"$PY" "$HERE/ca_volume.py" "$NAME" 0.2 | head -1
echo "done — BLE (control) needs no pairing; run minitoo.py info to verify"
