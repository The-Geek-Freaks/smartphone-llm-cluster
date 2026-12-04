#!/bin/sh
# Evaluates one model on a phone with a model server started from the adb shell, that is outside the core
# group Android gives the app, from a cool start, and logs heat and clock caps alongside.
# usage: run_shell_eval.sh DEVICE SERVER_ON_PHONE MODEL_FILE LABEL OUT_PREFIX [THREADS] [MASK] [PORT] [START_DECI]
#   SERVER_ON_PHONE  e.g. /data/local/tmp/llama-server-master   (its file name must contain "llama-server")
#   MODEL_FILE       name of a file in the app's model folder on the phone
#   OUT_PREFIX       writes OUT_PREFIX.json (answers and speeds) and OUT_PREFIX.thermal.log
# The server is stopped again at the end. Nothing is loaded through the dashboard while this runs.
set -u
ROOT="$HOME/.local/share/phone-cluster"
HERE="$(cd "$(dirname "$0")" && pwd)"
D="$1"; BIN="$2"; MODEL="$3"; LABEL="$4"; OUT="$5"; TH="${6:-4}"; MASK="${7:-f0}"; PORT="${8:-8082}"; START="${9:-362}"
T=$(python3 -B -c 'import json,sys; print(json.load(open(sys.argv[1]))[sys.argv[2]])' "$ROOT/state/registry.json" "$D")
HOST=${T%:*}
MP="/sdcard/Android/data/com.distai.app/files/models/$MODEL"
NAME=${BIN##*/}
sh_() { timeout 25 adb -s "$T" shell "$@" </dev/null 2>&1 | tr -d '\r'; }
temp() { sh_ "dumpsys battery | grep -m1 temperature" | tr -dc 0-9; }
[ -n "$(sh_ "ls $MP 2>/dev/null")" ] || { echo "model file is not on the phone: $MP"; exit 3; }
[ -n "$(sh_ "ls $BIN 2>/dev/null")" ] || { echo "server is not on the phone: $BIN"; exit 3; }
# Free the phone's memory if the dashboard has a model on it; another phone's model is left alone.
if python3 -B "$HERE/tools/dash.py" state | python3 -B -c 'import json,sys
s=json.load(sys.stdin); sys.exit(0 if s.get("state") == "active" and sys.argv[1] in (s.get("devices") or []) else 1)' "$D"; then
  python3 -B "$HERE/tools/dash.py" post /api/cluster/stop '{}' 180 | cut -c1-60
fi
sh_ "pkill -f $NAME" >/dev/null
sleep 2
echo "$(date +%T) starting $NAME with $MODEL, -t $TH mask $MASK, free before: $(sh_ "grep MemAvailable /proc/meminfo" | tr -s ' ')"
adb -s "$T" shell "export HOME=/data/local/tmp TMPDIR=/data/local/tmp; nohup $BIN -m $MP -c 2048 -np 1 -t $TH -tb $TH --cpu-strict 1 -C $MASK --host 0.0.0.0 --port $PORT > /data/local/tmp/$NAME.log 2>&1 &" </dev/null >/dev/null 2>&1
i=0; while [ "$i" -lt 150 ]; do curl -s -m 2 -o /dev/null -w '%{http_code}' "http://$HOST:$PORT/health" | grep -q 200 && break; i=$((i+1)); sleep 2; done
if [ "$i" -ge 150 ]; then echo "$(date +%T) server not ready after 5 minutes:"; sh_ "tail -6 /data/local/tmp/$NAME.log" | cut -c1-200; sh_ "pkill -f $NAME"; exit 4; fi
echo "$(date +%T) ready, free now: $(sh_ "grep MemAvailable /proc/meminfo" | tr -s ' ')"
i=0; while [ "$(temp)" -gt "$START" ] && [ "$i" -lt 180 ]; do i=$((i+1)); sleep 5; done
echo "$(date +%T) battery $(temp) (start line $START)"
( while :; do
    echo "$(date +%T) $(sh_ 'echo batt=$(dumpsys battery | grep -m1 temperature | tr -dc 0-9) th=$(dumpsys thermalservice 2>/dev/null | grep -m1 "Thermal Status" | tr -dc 0-9) cap=$(cat /sys/devices/system/cpu/cpu0/cpufreq/scaling_max_freq)/$(cat /sys/devices/system/cpu/cpu4/cpufreq/scaling_max_freq)/$(cat /sys/devices/system/cpu/cpu7/cpufreq/scaling_max_freq) now=$(cat /sys/devices/system/cpu/cpu4/cpufreq/scaling_cur_freq)/$(cat /sys/devices/system/cpu/cpu7/cpufreq/scaling_cur_freq)')"
    sleep 15
  done ) > "$OUT.thermal.log" 2>&1 &
SAMPLER=$!
sh "$HERE/tools/phone_probe.sh" "$T" "$HOST:$PORT" "$LABEL short probe" 24 | grep -vE "^busiest" | tr "\n" " "; echo
# EVAL_ARGS in the environment replaces the default limit, e.g. EVAL_ARGS="--max-tokens 1200 --only code_lesen,uebersetzen --timeout 1500"
python3 -B "$HERE/model_eval.py" "$HOST:$PORT" --label "$LABEL" ${EVAL_ARGS:---max-tokens 400} --out "$OUT.json" > "$OUT.log" 2>&1
echo "$(date +%T) evaluation exit=$?"
kill "$SAMPLER" 2>/dev/null
sh_ "pkill -f $NAME" >/dev/null
python3 -B -c 'import json,sys
d=json.load(open(sys.argv[1])); s=d.get("summary", d)
print({k: s.get(k) for k in ("label","passed","tasks","errors","decode_tps_median","prompt_tps_median","seconds_total","output_tokens_total")})' "$OUT.json" 2>&1 | cut -c1-300
echo "heat during the run: first $(head -1 "$OUT.thermal.log" | cut -c1-90) | last $(tail -1 "$OUT.thermal.log" | cut -c1-90)"
