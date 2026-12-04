#!/bin/sh
# One short speed probe of the model server on a phone, together with the state that decides its speed:
# screen state, the core group Android allows the server (cpuset), its thread and mask arguments, heat,
# clock caps, and on which cores the busiest threads really ran during the request.
# usage: phone_probe.sh ADB_SERIAL HOST:PORT [LABEL] [TOKENS] [PROMPT_FILE]
S="$1"; HP="$2"; LABEL="${3:-probe}"; N="${4:-32}"; PF="${5:-}"
echo "== $LABEL $(date +%T)"
adb -s "$S" shell '
  p=$(pgrep -f "llamaserver|llama-server" | head -1)
  echo "screen=$(dumpsys power 2>/dev/null | grep -m1 -o "mWakefulness=[A-Za-z]*" | cut -d= -f2) pid=$p cpuset=$(cat /proc/$p/cpuset 2>/dev/null) allowed=$(grep Cpus_allowed_list /proc/$p/status 2>/dev/null | cut -f2)"
  echo "args: $(tr "\0" " " < /proc/$p/cmdline | grep -oE "(-t|-tb|-C|--poll|-np|--cpu-strict) [0-9a-fx]+" | tr "\n" " ")"
  echo "thermal_status=$(dumpsys thermalservice 2>/dev/null | grep -m1 "Thermal Status" | tr -dc 0-9) battery_decidegC=$(dumpsys battery | grep -m1 temperature | tr -dc 0-9)"
  echo "freq_cap_khz cpu0/4/7: $(cat /sys/devices/system/cpu/cpu0/cpufreq/scaling_max_freq) $(cat /sys/devices/system/cpu/cpu4/cpufreq/scaling_max_freq) $(cat /sys/devices/system/cpu/cpu7/cpufreq/scaling_max_freq)"
' </dev/null 2>&1
( sleep 4; adb -s "$S" shell '
  p=$(pgrep -f "llamaserver|llama-server" | head -1)
  echo "busiest threads (TID core %cpu) after 4 s:"; ps -T -p $p -o TID,PSR,PCPU 2>/dev/null | tail -n +2 | sort -k3 -nr | head -5 | tr "\n" ";"; echo
  echo "freq_now_khz: $(cat /sys/devices/system/cpu/cpu*/cpufreq/scaling_cur_freq | tr "\n" " ")"
' </dev/null 2>&1 ) &
python3 -B -c '
import json,sys
prompt = open(sys.argv[2], encoding="utf-8").read() if len(sys.argv) > 2 and sys.argv[2] else "Explain how rain forms in clouds."
print(json.dumps({"prompt": prompt, "n_predict": int(sys.argv[1]), "temperature": 0, "cache_prompt": False, "ignore_eos": True}))
' "$N" "$PF" | curl -s -m 300 -H "Content-Type: application/json" -d @- "http://$HP/completion" | python3 -B -c '
import json,sys
try:
    t=json.load(sys.stdin)["timings"]
    print("decode tok/s %.2f (%d tokens) | prompt tok/s %.1f (%d tokens)" % (t["predicted_per_second"], t["predicted_n"], t["prompt_per_second"], t["prompt_n"]))
except Exception as e:
    print("no result:", type(e).__name__, e)
'
wait
