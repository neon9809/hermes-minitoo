#!/usr/bin/env bash
# install.sh — turn a Divoom MiniToo into a Hermes Agent status display on this Mac.
#
#   ./install.sh            speaker powered on, not held by the Divoom phone app
#
# Steps: venv → Homebrew tools → ~/.hermes/minitoo-status.json (with the discovered BLE UUID)
#        → A2DP pairing → LaunchAgent (io.github.neon9809.minitoo-status) → Hermes hooks.outbound.
# Every step is idempotent; re-run after `git pull` to upgrade (kickstart restarts the daemon).
#
# Two things only a real terminal can do: the macOS Bluetooth permission prompt (the first call
# blocks until you click Allow — it is attributed to whatever app runs this script) and
# `launchctl bootstrap`. Never run this from inside a Hermes session; its guard blocks both.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
LABEL="io.github.neon9809.minitoo-status"
HERMES_HOME="${HERMES_HOME:-$HOME/.hermes}"
CFG="$HERMES_HOME/minitoo-status.json"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
AUDIO_NAME="${MINITOO_AUDIO_NAME:-Divoom MiniToo-Audio}"
EVENTS='["pre_llm_call","post_llm_call","on_human_input_request","on_human_input_resolved","on_session_end","agent_loop_stopped"]'

say() { printf '\n\033[1;36m==>\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33m!\033[0m %s\n' "$*" >&2; }

[[ "$(uname -s)" == "Darwin" ]] || { echo "install.sh is macOS-only. The BLE library (scripts/minitoo.py) also works on Linux — see SKILL.md." >&2; exit 1; }

# 1. Python venv (kept inside the repo so a Hermes upgrade that swaps its own python cannot break it)
PY="$HERE/.venv/bin/python"
if [[ ! -x "$PY" ]]; then
  say "creating .venv"
  if command -v uv >/dev/null; then
    BASE_PY="$(command -v python3.13 || command -v python3.12 || command -v python3.11 || command -v python3)"
    [[ -x "$BASE_PY" ]] || { echo "need python ≥ 3.10 on PATH" >&2; exit 1; }
    uv venv --python "$BASE_PY" "$HERE/.venv"
    uv pip install --python "$PY" bleak pillow numpy sounddevice
  else
    python3 -m venv "$HERE/.venv"
    "$PY" -m pip install --upgrade pip >/dev/null
    "$PY" -m pip install bleak pillow numpy sounddevice
  fi
fi

# 2. Command-line helpers (blueutil: classic pairing/A2DP; SwitchAudioSource: restore default output)
if command -v brew >/dev/null; then
  for t in blueutil switchaudio-osx; do
    brew list "$t" >/dev/null 2>&1 || { say "brew install $t"; brew install "$t"; }
  done
else
  warn "Homebrew not found — install blueutil yourself (https://github.com/toy/blueutil) or A2DP sounds will not work"
fi

# 3. Config (never overwrite an existing one)
if [[ ! -f "$CFG" ]]; then
  mkdir -p "$HERMES_HOME"
  cp "$HERE/minitoo-status.example.json" "$CFG"
  say "wrote $CFG"
fi

# 4. Discover the speaker's CoreBluetooth UUID into the config. This is the call that triggers
#    the macOS Bluetooth permission prompt; it blocks until you answer it.
say "looking for the speaker — power it on; click Allow on the Bluetooth prompt"
if UUID="$("$PY" "$HERE/scripts/minitoo.py" discover 2>/dev/null | awk '{print $1; exit}')"; [[ -n "${UUID:-}" && "$UUID" != "no" ]]; then
  "$PY" - "$CFG" "$UUID" "$AUDIO_NAME" <<'EOF'
import json, pathlib, sys
p = pathlib.Path(sys.argv[1])
cfg = json.loads(p.read_text("utf-8")) if p.exists() else {}
cfg.setdefault("speaker", {})
cfg["speaker"]["ble_uuid"] = sys.argv[2]
cfg["speaker"]["audio_name"] = sys.argv[3]
p.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", "utf-8")
print(f"speaker.ble_uuid = {sys.argv[2]}  → {p}")
EOF
else
  warn "speaker not found — left ble_uuid empty (the daemon discovers by name on every connect)"
fi

# 5. A2DP pairing (sounds). BLE control works without it.
if command -v blueutil >/dev/null; then
  say "pairing A2DP (Just Works, no PIN)"
  "$HERE/scripts/pair_macos.sh" || warn "pairing did not complete — BLE control still works; re-run install.sh to retry"
fi

# 6. LaunchAgent (rendered from the template; restart if already loaded)
mkdir -p "$HOME/Library/LaunchAgents" "$HERMES_HOME/logs"
PORT="$("$PY" -c 'import json,sys; print(json.load(open(sys.argv[1])).get("listen",{}).get("port",8765))' "$CFG")"
if lsof -nP -iTCP:"$PORT" -sTCP:LISTEN >/dev/null 2>&1; then
  OWNER="$(launchctl list 2>/dev/null | awk '$3 ~ /minitoo/ {print $3}' | head -1)"
  warn "something already listens on 127.0.0.1:$PORT (probably an older minitoo-status LaunchAgent${OWNER:+ : $OWNER})."
  warn "stop it first:  launchctl bootout gui/$(id -u)/<label>   then re-run ./install.sh"
  exit 1
fi
sed -e "s|__LABEL__|$LABEL|g" -e "s|__HOME__|$HOME|g" -e "s|__REPO__|$HERE|g" \
    "$HERE/packaging/minitoo-status.plist.tmpl" > "$PLIST"
plutil -lint "$PLIST" >/dev/null
launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
launchctl bootstrap "gui/$(id -u)" "$PLIST"
say "LaunchAgent $LABEL loaded (logs: $HERMES_HOME/logs/minitoo-status.log)"

# 7. Hermes: push lifecycle events to the daemon (gateway reads hooks.outbound only at startup)
if command -v hermes >/dev/null; then
  say "wiring Hermes hooks.outbound"
  hermes config set hooks.outbound "[{\"name\":\"minitoo-status\",\"url\":\"http://127.0.0.1:8765/hermes-events\",\"events\":$EVENTS,\"timeout\":3}]"
  warn "restart the gateway so it picks the hook up:   hermes gateway restart"
else
  warn "hermes CLI not found — add this to Hermes' config.yaml yourself:"
  echo "hooks:
  outbound:
    - name: minitoo-status
      url: http://127.0.0.1:8765/hermes-events
      events: $(echo "$EVENTS" | tr -d '"' | tr ',' ' ')
      timeout: 3"
fi

sleep 8
say "daemon state"
"$PY" "$HERE/scripts/minitoo.py" status || warn "daemon not reachable yet — check the log"
echo
echo "Done. Send Hermes a message: the panel should show 正在思考, then 已完成 with a chime."
