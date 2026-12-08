#!/usr/bin/env bash
# a2dp_play.sh — play a WAV file through the Divoom MiniToo over Bluetooth A2DP from a headless
# Linux box (NAS/server, no desktop session). Uses PipeWire + WirePlumber as the A2DP *source*.
#
#   usage: a2dp_play.sh [--mac AA:BB:CC:DD:EE:FF] [--volume 0.2] [--dev-vol 2] file.wav
#   --volume   PipeWire sink volume 0..1  (AVRCP absolute volume: 0.35 shows as 5/15 on the speaker)
#   --dev-vol  speaker volume 0-15 via the Divoom protocol (raw BD 34), applied before playing
#
# Requirements (Debian 12): apt install pipewire-audio libspa-0.2-bluetooth wireplumber  (use -t bookworm-backports)
# plus python3 + bleak for --dev-vol and auto-discovery (scripts/minitoo.py).
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
MAC="${MINITOO_MAC:-}"; VOL="0.2"; DEVVOL=""; WAV=""
while [[ $# -gt 0 ]]; do
  case "$1" in
    --mac) MAC="$2"; shift 2 ;;
    --volume) VOL="$2"; shift 2 ;;
    --dev-vol) DEVVOL="$2"; shift 2 ;;
    -h|--help) sed -n '2,12p' "$0"; exit 0 ;;
    *) WAV="$1"; shift ;;
  esac
done
[[ -n "$WAV" && -f "$WAV" ]] || { echo "usage: a2dp_play.sh [--mac ..] [--volume 0..1] [--dev-vol 0-15] file.wav" >&2; exit 2; }
command -v pw-cat >/dev/null || { echo "pw-cat missing: apt install pipewire-audio libspa-0.2-bluetooth wireplumber" >&2; exit 1; }

# 1. headless PipeWire/WirePlumber (no logind seat => use the systemwide profile so the bluez5 monitor runs)
RUN="/run/pipewire-$(id -un)"; mkdir -p "$RUN"
export XDG_RUNTIME_DIR="$RUN" PIPEWIRE_RUNTIME_DIR="$RUN"
if [[ ! -f /etc/wireplumber/wireplumber.conf.d/99-systemwide.conf ]]; then
  if [[ "$(id -u)" == 0 ]]; then
    mkdir -p /etc/wireplumber/wireplumber.conf.d && cp "$HERE/wireplumber-systemwide.conf" /etc/wireplumber/wireplumber.conf.d/99-systemwide.conf
    echo "installed /etc/wireplumber/wireplumber.conf.d/99-systemwide.conf (headless Bluetooth monitor)"
  else
    echo "WARNING: /etc/wireplumber/wireplumber.conf.d/99-systemwide.conf missing and not root — Bluetooth monitor may stay inactive" >&2
  fi
fi
pgrep -x pipewire    >/dev/null || { setsid nohup pipewire    >"$RUN/pipewire.log"    2>&1 & }
sleep 1
pgrep -x wireplumber >/dev/null || { setsid nohup wireplumber >"$RUN/wireplumber.log" 2>&1 & }
for _ in $(seq 1 15); do wpctl status >/dev/null 2>&1 && break; sleep 1; done

# 2. find the speaker (BLE advertisement name starts with "Divoom") if no MAC was given
if [[ -z "$MAC" ]]; then
  # preferred: bleak discovery (prints "MAC  Name"); fallback: bluetoothctl scan + cached device list
  MAC="$("${MINITOO_PYTHON:-python3}" "$HERE/minitoo.py" discover 2>/dev/null | awk '/^([0-9A-F]{2}:){5}[0-9A-F]{2}/{print $1; exit}' || true)"
  if [[ -z "$MAC" ]]; then
    timeout 12 bluetoothctl scan on >/dev/null 2>&1 || true
    MAC="$(bluetoothctl devices 2>/dev/null | grep -i 'Divoom' | head -1 | awk '{print $2}' || true)"
  fi
  [[ -n "$MAC" ]] || { echo "no Divoom device found — power it on / pass --mac" >&2; exit 3; }
  echo "discovered $MAC"
fi
HCI="$(ls /sys/class/bluetooth 2>/dev/null | head -1)"
DEV="/org/bluez/${HCI:-hci0}/dev_$(echo "$MAC" | tr ':' '_')"

# 3. make sure the D-Bus device object exists, then force the BR/EDR A2DP profile connection.
#    (plain `bluetoothctl connect` only attaches BLE because the device is discovered via LE adverts)
busctl introspect org.bluez "$DEV" >/dev/null 2>&1 && bluetoothctl info "$MAC" 2>/dev/null | grep -q "^Device $MAC" || {
  # temporary (unbonded) device objects vanish from bluetoothd after a while — rediscover
  for _ in $(seq 1 12); do
    timeout 6 bluetoothctl scan on >/dev/null 2>&1 || true
    bluetoothctl info "$MAC" 2>/dev/null | grep -q "^Device $MAC" && break
  done
}
bluetoothctl info "$MAC" 2>/dev/null | grep -q "^Device $MAC" || { echo "device $MAC not discovered (powered on?)" >&2; exit 3; }
if ! hcitool con 2>/dev/null | grep -q "ACL $MAC"; then
  # 1) attach BLE first (bluetoothctl connect). Without this the speaker drops the A2DP link ~1 s
  #    after it comes up. 2) force the BR/EDR A2DP profile via D-Bus (retry while bluetoothd is busy).
  timeout 30 bluetoothctl connect "$MAC" >/dev/null 2>&1 || true
  sleep 3
  for _ in 1 2 3 4; do
    timeout 45 busctl call org.bluez "$DEV" org.bluez.Device1 ConnectProfile s 0000110b-0000-1000-8000-00805f9b34fb 2>&1 && break
    hcitool con 2>/dev/null | grep -q "ACL $MAC" && break
    sleep 3
  done
fi

# 4. wait for the PipeWire sink
SINK=""
for _ in $(seq 1 20); do
  SINK="$(wpctl status 2>/dev/null | awk '/Sinks:/{f=1;next} /Sources:|Filters:/{f=0} f && /Divoom/{for(i=1;i<=NF;i++) if($i ~ /^[0-9]+\.$/) print $i}' | tr -d '.' | head -1)"
  [[ -n "$SINK" ]] && break
  sleep 1
done
[[ -n "$SINK" ]] || { echo "A2DP sink did not appear (check $RUN/wireplumber.log)" >&2; exit 4; }
if [[ -n "$DEVVOL" ]]; then
  "${MINITOO_PYTHON:-python3}" "$HERE/minitoo.py" --mac "$MAC" raw bd 34 "$(printf '%02x' "$DEVVOL")" >/dev/null 2>&1 \
    || echo "warn: could not set device volume (needs python3 + bleak, or set MINITOO_PYTHON)" >&2
fi
wpctl set-volume "$SINK" "$VOL"
echo "playing $WAV -> sink $SINK (volume $VOL)"
timeout 120 pw-cat -p "$WAV" --target "$SINK"
