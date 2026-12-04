#!/bin/sh
# Thread settings for a model server started from the adb shell (outside the app's core group): for each
# THREADS:MASK it starts the server, waits until the phone is equally cool, probes twice, stops it.
# usage: shell_server_ab.sh DEVICE SERVER_ON_PHONE MODEL_FILE "T:MASK T:MASK ..." [START_DECI] [TOKENS] [PORT]
set -u
ROOT="$HOME/.local/share/phone-cluster"
HERE="$(cd "$(dirname "$0")" && pwd)"
D="$1"; BIN="$2"; MODEL="$3"; SETTINGS="$4"; START="${5:-365}"; TOKENS="${6:-24}"; PORT="${7:-8082}"
T=$(python3 -B -c 'import json,sys; print(json.load(open(sys.argv[1]))[sys.argv[2]])' "$ROOT/state/registry.json" "$D")
HOST=${T%:*}; NAME=${BIN##*/}
MP="/sdcard/Android/data/com.distai.app/files/models/$MODEL"
sh_() { timeout 25 adb -s "$T" shell "$@" </dev/null 2>&1 | tr -d '\r'; }
temp() { sh_ "dumpsys battery | grep -m1 temperature" | tr -dc 0-9; }
for s in $SETTINGS; do
  th=${s%%:*}; mask=${s#*:}
  sh_ "pkill -f $NAME" >/dev/null; sleep 2
  if [ "$mask" = none ]; then pin=""; else pin="--cpu-strict 1 -C $mask"; fi
  adb -s "$T" shell "export HOME=/data/local/tmp TMPDIR=/data/local/tmp; nohup $BIN -m $MP -c 2048 -np 1 -t $th -tb $th $pin --host 0.0.0.0 --port $PORT > /data/local/tmp/$NAME.log 2>&1 &" </dev/null >/dev/null 2>&1
  i=0; while [ "$i" -lt 150 ]; do curl -s -m 2 -o /dev/null -w '%{http_code}' "http://$HOST:$PORT/health" | grep -q 200 && break; i=$((i+1)); sleep 2; done
  [ "$i" -lt 150 ] || { echo "== setting $s: server not ready: $(sh_ "tail -2 /data/local/tmp/$NAME.log" | cut -c1-160)"; continue; }
  i=0; while [ "$(temp)" -gt "$START" ] && [ "$i" -lt 72 ]; do i=$((i+1)); sleep 5; done
  for n in 1 2; do
    sh "$HERE/phone_probe.sh" "$T" "$HOST:$PORT" "setting $s probe $n" "$TOKENS" "$HERE/probe_prompt_long.txt" | grep -vE "^args" | tr "\n" " " | sed -E "s/pid=[0-9]+ //; s/thermal_status=/th=/; s/battery_decidegC=/batt=/; s/freq_cap_khz cpu0\/4\/7: /cap: /; s/freq_now_khz: /now: /; s/busiest threads \(TID core %cpu\) after 4 s: /threads: /"; echo
  done
done
sh_ "pkill -f $NAME" >/dev/null
echo "server stopped"
