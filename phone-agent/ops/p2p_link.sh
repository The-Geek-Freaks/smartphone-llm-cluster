#!/bin/sh
# Wi-Fi Direct link between cluster phones (agent app 9), next to their normal WLAN.
#   p2p_link.sh install APK "DEVICE ..."        install the agent where older than 9 and grant what Wi-Fi Direct needs
#   p2p_link.sh up OWNER "CLIENT ..." [2|5|auto] the owner opens the group, the clients join it
#   p2p_link.sh state "DEVICE ..."              role, addresses and frequency per phone
#   p2p_link.sh ping FROM TO                    round trip FROM -> TO over the direct link and over the home WLAN
#   p2p_link.sh off "DEVICE ..."                leave the group
# The group's name and passphrase are in state/p2p-credentials.json on the controller host (created on first use, mode 600).
# Phones in state/never-wake.json are handled like the others: nothing here touches a screen.
set -u
ROOT="$HOME/.local/share/phone-cluster"
PKG=com.herd.phoneagent; SVC="$PKG/.P2pLinkService"
CRED="$ROOT/state/p2p-credentials.json"
transport() { python3 -B -c 'import json,sys; print(json.load(open(sys.argv[1]))[sys.argv[2]])' "$ROOT/state/registry.json" "$1"; }
sh_() { T="$1"; shift; timeout 20 adb -s "$T" shell "$@" </dev/null 2>&1 | tr -d '\r'; }
state_json() { timeout 8 adb -s "$1" exec-out run-as $PKG cat files/herd/p2p-state.json </dev/null 2>/dev/null; }
field() { python3 -B -c 'import json,sys
try: print(json.load(sys.stdin).get(sys.argv[1], ""))
except Exception: print("")' "$1"; }
creds() {
  [ -f "$CRED" ] || ( umask 077; python3 -B -c 'import json,secrets,string,sys
alphabet=string.ascii_letters+string.digits
json.dump({"name":"DIRECT-hc-herd","pass":"".join(secrets.choice(alphabet) for _ in range(20))}, open(sys.argv[1],"w"))' "$CRED" )
  NAME=$(python3 -B -c 'import json,sys; print(json.load(open(sys.argv[1]))["name"])' "$CRED")
  PASS=$(python3 -B -c 'import json,sys; print(json.load(open(sys.argv[1]))["pass"])' "$CRED")
}
show() {
  for D in $1; do
    T=$(transport "$D")
    echo "$D: $(state_json "$T" | python3 -B -c 'import json,sys
try:
    s=json.load(sys.stdin); print("wanted=%s formed=%s owner=%s if=%s own=%s group_owner=%s freq=%s clients=%s attempts=%s err=%s" % tuple(s.get(k) for k in ("wanted","group_formed","is_owner","interface","own_address","owner_address","frequency_mhz","clients","attempts","last_error")))
except Exception: print("no state file")') | wlan: $(sh_ "$T" "dumpsys wifi | grep -m1 mWifiInfo" | grep -oE 'Frequency: [0-9]+MHz' | head -1)"
  done
}
case "${1:-}" in
install)
  APK="$2"
  for D in $3; do
    T=$(transport "$D"); api=$(sh_ "$T" getprop ro.build.version.sdk)
    ver=$(sh_ "$T" "dumpsys package $PKG 2>/dev/null | grep versionCode | head -1" | sed -E 's/.*versionCode=([0-9]+).*/\1/')
    if [ "${ver:-0}" -lt 9 ] 2>/dev/null; then echo "$D: install -> $(timeout 150 adb -s "$T" install -r "$APK" </dev/null 2>&1 | tail -1 | cut -c1-100)"; fi
    if [ "$api" -ge 33 ] 2>/dev/null; then p=NEARBY_WIFI_DEVICES; else p=ACCESS_FINE_LOCATION; fi
    r=$(sh_ "$T" pm grant $PKG android.permission.$p | head -1 | cut -c1-100)
    echo "$D: api $api, grant $p ${r:-ok}"
  done
  ;;
up)
  OWNER="$2"; CLIENTS="$3"; BAND="${4:-2}"; creds
  T=$(transport "$OWNER")
  echo "$OWNER: $(sh_ "$T" am start-foreground-service -n $SVC -a $PKG.p2p.GROUP_ON --es name "$NAME" --es pass "$PASS" --es band "$BAND" | tail -1 | cut -c1-90)"
  sleep 10
  for D in $CLIENTS; do
    T=$(transport "$D")
    echo "$D: $(sh_ "$T" am start-foreground-service -n $SVC -a $PKG.p2p.JOIN --es name "$NAME" --es pass "$PASS" --es band "$BAND" | tail -1 | cut -c1-90)"
  done
  sleep 20
  show "$OWNER $CLIENTS"
  ;;
state) show "$2" ;;
ping)
  A=$(transport "$2"); B=$(transport "$3")
  to=$(state_json "$B" | field own_address)
  [ -n "$to" ] || { echo "$3 has no address on the direct link"; exit 2; }
  for run in 1 2; do
    echo "direct  $2 -> $3 ($to): $(sh_ "$A" "ping -c 30 -i 0.2 -s 1400 $to | tail -2" | grep -oE '[0-9]+% packet loss|= [0-9./]+' | tr '\n' ' ')"
    echo "home    $2 -> $3 (${B%:*}): $(sh_ "$A" "ping -c 30 -i 0.2 -s 1400 ${B%:*} | tail -2" | grep -oE '[0-9]+% packet loss|= [0-9./]+' | tr '\n' ' ')"
  done
  ;;
off)
  for D in $2; do T=$(transport "$D"); echo "$D: $(sh_ "$T" am start-foreground-service -n $SVC -a $PKG.p2p.OFF | tail -1 | cut -c1-90)"; done
  sleep 6; show "$2"
  ;;
*) echo "usage: $0 install APK \"DEVICES\" | up OWNER \"CLIENTS\" [band] | state \"DEVICES\" | ping FROM TO | off \"DEVICES\""; exit 1 ;;
esac
