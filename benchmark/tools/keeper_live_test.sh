#!/bin/sh
# Live check of the dashboard's app keeper: stops the cluster app on one phone that carries no model and
# watches the page snapshot until the app answers again. usage: keeper_live_test.sh DEVICE [SECONDS]
ROOT="$HOME/.local/share/phone-cluster"
D="$1"; LIMIT="${2:-120}"
T=$(python3 -B -c 'import json,sys; print(json.load(open(sys.argv[1]))[sys.argv[2]])' "$ROOT/state/registry.json" "$D")
HOST=${T%:*}
PORT=$(timeout 8 adb -s "$T" shell run-as com.distai.app cat files/ports.json 2>/dev/null </dev/null | python3 -B -c 'import json,sys
try: print(json.load(sys.stdin).get("status", 50053))
except Exception: print(50053)')
busy=$(curl -s -m 5 "http://$HOST:$PORT/status" | python3 -B -c 'import json,sys
s=json.load(sys.stdin); print(int(bool(s.get("coordinator") or s.get("replica") or (s.get("workerClients") or 0))))')
[ "$busy" = "0" ] || { echo "$D carries a model or serves a coordinator: not touched"; exit 3; }
echo "$(date +%T) stopping the app on $D ($T)"
timeout 10 adb -s "$T" shell am force-stop com.distai.app </dev/null
start=$(date +%s); seen_down=0
while [ $(( $(date +%s) - start )) -lt "$LIMIT" ]; do
  code=$(curl -s -m 3 -o /dev/null -w '%{http_code}' "http://$HOST:$PORT/status")
  notes=$(curl -s -m 8 http://192.168.1.10:47832/api/ui/snapshot | python3 -B -c 'import json,sys
try: print(" | ".join(a.get("text","")+" ["+a.get("time","")+"]" for a in json.load(sys.stdin).get("alerts",[]) if "Cluster-App" in a.get("text","")) or "-")
except Exception as e: print("snapshot unreadable:", type(e).__name__)')
  echo "$(date +%T) app status http $code | page: $notes"
  [ "$code" != "200" ] && seen_down=1
  if [ "$seen_down" = 1 ] && [ "$code" = "200" ]; then
    case "$notes" in *"neu gestartet"*) echo "recovered after $(( $(date +%s) - start )) s"; exit 0;; esac
  fi
  sleep 4
done
echo "not recovered within $LIMIT s"; exit 1
