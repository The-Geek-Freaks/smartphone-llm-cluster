#!/bin/sh
# Read-only: for every registered phone, is the DistAI app running, which build is installed, and does its
# status port answer? usage: fleet_app_state.sh
ROOT="$HOME/.local/share/phone-cluster"
python3 -B -c 'import json,sys
for k,v in json.load(open(sys.argv[1])).items():
    if v: print(k, v)' "$ROOT/state/registry.json" | while read -r D T; do
  HOST=${T%:*}
  PORT=$(timeout 8 adb -s "$T" shell run-as com.distai.app cat files/ports.json 2>/dev/null </dev/null | python3 -B -c 'import json,sys
try: print(json.load(sys.stdin).get("status", 50053))
except Exception: print(50053)')
  pid=$(timeout 8 adb -s "$T" shell pidof com.distai.app 2>/dev/null </dev/null | tr -d "\r")
  apk=$(timeout 10 adb -s "$T" shell 'sha256sum $(pm path com.distai.app | head -1 | cut -d: -f2)' 2>/dev/null </dev/null | cut -c1-8)
  st=$(curl -s -m 4 "http://$HOST:$PORT/status" | python3 -B -c 'import json,sys
try:
    s=json.load(sys.stdin); print("worker=%s coord=%s replica=%s allowed=%s" % (s.get("worker"), bool(s.get("coordinator")), bool(s.get("replica")), s.get("allowedCpus")))
except Exception: print("no answer")')
  echo "$D | adb $T | apk $apk | pid ${pid:-none} | port $PORT | $st"
done
