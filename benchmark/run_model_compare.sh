#!/bin/sh
# Brings a downloaded model onto the Pixel and runs the same evaluation for it and for Mistral 7B.
# Usage: run_model_compare.sh NEW_MODEL.gguf EXPECTED_SHA256
set -u
ROOT="$HOME/.local/share/phone-cluster"
NEW="$1"; SHA="$2"
OLD="Mistral-7B-Instruct-v0.3-Q4_K_M.gguf"
DASH="python3 -B $ROOT/benchmark/tools/dash.py"
T=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["Pixel9Pro"])' "$ROOT/state/registry.json")
HOST=${T%:*}
say() { echo "$(date +%T) $*"; }

if [ -f "$ROOT/models-incoming/$NEW.part" ]; then
  got=$(sha256sum "$ROOT/models-incoming/$NEW.part" | cut -c1-64)
  [ "$got" = "$SHA" ] || { say "checksum differs: $got"; exit 2; }
  mv "$ROOT/models-incoming/$NEW.part" "$ROOT/models/$NEW"
  say "checksum ok, model in the catalogue folder"
fi
[ -f "$ROOT/models/$NEW" ] || { say "model file missing"; exit 2; }

$DASH post /api/pool/stop '{"model_id":"SmolLM2-135M-Instruct-Q4_K_M.gguf"}' | cut -c1-80
$DASH wait 120 | tail -1 | cut -c1-160

say "pushing to the Pixel"
adb -s "$T" push "$ROOT/models/$NEW" "/sdcard/Android/data/com.distai.app/files/models/$NEW" 2>&1 | tail -1 | cut -c1-160
adb -s "$T" shell "ls -la /sdcard/Android/data/com.distai.app/files/models/ | cut -c20-120"

systemctl --user restart phone-dashboard.service
say "dashboard restarted to read the catalogue"
sleep 75

evaluate() {  # model file, label, output name
  $DASH action model.load "$1" | cut -c1-200
  $DASH wait 600 | tail -2 | cut -c1-260
  state=$($DASH state)
  echo "$state" | cut -c1-260
  case "$state" in *'"state": "active"'*"$1"*) ;; *) say "not loaded: $1"; return 1;; esac
  free=$(adb -s "$T" shell grep MemAvailable /proc/meminfo | tr -d '\r')
  say "loaded $1 ($free)"
  python3 -B "$ROOT/benchmark/model_eval.py" "$HOST:8080" --label "$2" --max-tokens 400 --out "$ROOT/benchmark/$3" 2>&1 | cut -c1-330
  $DASH action model.unload "$1" | cut -c1-120
  $DASH wait 120 | tail -1 | cut -c1-160
}

evaluate "$NEW" "Qwythos 9B Q4_K" "eval-qwythos-pixel-20261204.json"
evaluate "$OLD" "Mistral 7B Q4_K_M" "eval-mistral-pixel-20261204.json"
# Mistral stays loaded, as it was this morning.
$DASH action model.load "$OLD" | cut -c1-120
$DASH wait 600 | tail -1 | cut -c1-200
say "ALL DONE"
