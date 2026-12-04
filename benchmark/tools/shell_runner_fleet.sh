#!/bin/sh
# How fast is a model when the app's own model server is started from the adb shell instead of by the app?
# Started that way it is not held in the core group Android gives the app. For each phone: find the app's
# server binary, pick the cores with the highest capacity, start, probe three times, stop.
# usage: shell_runner_fleet.sh MODEL_FILE "DEVICE DEVICE ..." [TOKENS] [PORT]
set -u
ROOT="$HOME/.local/share/phone-cluster"
HERE="$(cd "$(dirname "$0")" && pwd)"
MODEL="$1"; DEVICES="$2"; TOKENS="${3:-300}"; PORT="${4:-8082}"
for D in $DEVICES; do
  T=$(python3 -B -c 'import json,sys; print(json.load(open(sys.argv[1]))[sys.argv[2]])' "$ROOT/state/registry.json" "$D")
  HOST=${T%:*}
  sh_() { timeout 25 adb -s "$T" shell "$@" </dev/null 2>&1 | tr -d '\r'; }
  SP=$(timeout 8 adb -s "$T" shell run-as com.distai.app cat files/ports.json 2>/dev/null </dev/null | python3 -B -c 'import json,sys
try: print(json.load(sys.stdin).get("status", 50053))
except Exception: print(50053)')
  variant=$(curl -s -m 4 "http://$HOST:$SP/status" | python3 -B -c 'import json,sys
try: print(json.load(sys.stdin).get("variant") or "")
except Exception: print("")')
  dir=$(sh_ "pm path com.distai.app | head -1 | cut -d: -f2 | sed 's#/base.apk##'")
  BIN="$dir/lib/arm64/libllamaserver_$variant.so"
  MP="/sdcard/Android/data/com.distai.app/files/models/$MODEL"
  if [ -z "$variant" ] || [ -z "$(sh_ "ls $BIN 2>/dev/null")" ] || [ -z "$(sh_ "ls $MP 2>/dev/null")" ]; then echo "#### $D: no server binary ($variant) or no model file, skipped"; continue; fi
  pick=$(sh_ 'for c in /sys/devices/system/cpu/cpu[0-9]*; do echo "${c##*cpu} $(cat $c/cpu_capacity 2>/dev/null || cat $c/cpufreq/cpuinfo_max_freq 2>/dev/null)"; done' | python3 -B -c 'import sys
rows=[l.split() for l in sys.stdin if len(l.split())==2 and l.split()[1].isdigit()]
top=max(int(v) for _,v in rows)
big=[int(c) for c,v in rows if int(v)*2>=top]
print(len(big), "%x" % sum(1<<c for c in big))')
  th=${pick% *}; mask=${pick#* }
  echo "#### $D $(date +%T): $BIN, -t $th mask $mask"
  sh_ "pkill -f libllamaserver_.*--port.$PORT" >/dev/null
  adb -s "$T" shell "export HOME=/data/local/tmp TMPDIR=/data/local/tmp; nohup $BIN -m $MP -c 2048 -np 1 -t $th -tb $th --cpu-strict 1 -C $mask --host 0.0.0.0 --port $PORT > /data/local/tmp/shell-runner.log 2>&1 &" </dev/null >/dev/null 2>&1
  i=0; while [ "$i" -lt 60 ]; do curl -s -m 2 -o /dev/null -w '%{http_code}' "http://$HOST:$PORT/health" | grep -q 200 && break; i=$((i+1)); sleep 2; done
  if [ "$i" -ge 60 ]; then echo "not ready: $(sh_ "tail -2 /data/local/tmp/shell-runner.log" | cut -c1-200)"; sh_ "pkill -f libllamaserver_.*--port.$PORT" >/dev/null; continue; fi
  for n in 1 2 3; do
    curl -s -m 240 -H "Content-Type: application/json" -d "{\"prompt\":\"Explain how rain forms in clouds.\",\"n_predict\":$TOKENS,\"temperature\":0,\"cache_prompt\":false,\"ignore_eos\":true}" "http://$HOST:$PORT/completion" | python3 -B -c '
import json,sys
try:
    t=json.load(sys.stdin)["timings"]; print("shell-run probe: decode tok/s %.2f (%d tokens) | prompt tok/s %.1f" % (t["predicted_per_second"], t["predicted_n"], t["prompt_per_second"]))
except Exception as e: print("no result:", type(e).__name__)'
  done
  echo "screen=$(sh_ "dumpsys power | grep -m1 -o 'mWakefulness=[A-Za-z]*'") caps=$(sh_ 'cat /sys/devices/system/cpu/cpu0/cpufreq/scaling_max_freq /sys/devices/system/cpu/cpu4/cpufreq/scaling_max_freq /sys/devices/system/cpu/cpu7/cpufreq/scaling_max_freq 2>/dev/null' | tr '\n' ' ')"
  sh_ "pkill -f libllamaserver_.*--port.$PORT" >/dev/null
done
echo "#### done $(date +%T)"
