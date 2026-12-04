#!/bin/sh
# Switches Bluetooth on where the adb shell may not do it itself (Android 9 to 11: "Need BLUETOOTH ADMIN
# permission"): opens the system's own "an app wants to turn on Bluetooth" prompt and taps its positive
# button. usage: bt_on_by_prompt.sh DEVICE [show]      ("show" only lists the prompt's buttons)
set -u
ROOT="$HOME/.local/share/phone-cluster"
D="$1"; MODE="${2:-tap}"
# A phone listed in state/never-wake.json has a screen that must stay dark (Pixel 9 Pro: defective panel).
if python3 -B -c 'import json,sys
try: sys.exit(0 if sys.argv[2] in json.load(open(sys.argv[1])) else 1)
except Exception: sys.exit(1)' "$ROOT/state/never-wake.json" "$D"; then echo "$D: screen must stay dark (state/never-wake.json), not touched"; exit 5; fi
T=$(python3 -B -c 'import json,sys; print(json.load(open(sys.argv[1]))[sys.argv[2]])' "$ROOT/state/registry.json" "$D")
sh_() { timeout 20 adb -s "$T" shell "$@" </dev/null 2>&1 | tr -d '\r'; }
[ "$(sh_ settings get global bluetooth_on)" = "1" ] && { echo "$D: Bluetooth is already on"; exit 0; }
sh_ "input keyevent KEYCODE_WAKEUP; sleep 1; wm dismiss-keyguard; sleep 1; am start -a android.bluetooth.adapter.action.REQUEST_ENABLE >/dev/null 2>&1; sleep 3"
echo "$D: window in front: $(sh_ "dumpsys window windows | grep -m1 mCurrentFocus" | sed -E 's/.* ([^ ]+)\}$/\1/')"
sh_ "uiautomator dump /sdcard/herd-ui.xml >/dev/null 2>&1"
XML=$(timeout 15 adb -s "$T" exec-out cat /sdcard/herd-ui.xml </dev/null 2>/dev/null)
sh_ "rm -f /sdcard/herd-ui.xml"
TAP=$(printf '%s' "$XML" | python3 -B -c '
import re,sys
xml=sys.stdin.read()
buttons=[]
for m in re.finditer(r"<node [^>]*>", xml):
    n=m.group(0)
    text=re.search(r"text=\"([^\"]*)\"", n); cls=re.search(r"class=\"([^\"]*)\"", n); b=re.search(r"bounds=\"\[(\d+),(\d+)\]\[(\d+),(\d+)\]\"", n); rid=re.search(r"resource-id=\"([^\"]*)\"", n)
    if text and b and cls and cls.group(1).endswith("Button") and text.group(1).strip():
        x1,y1,x2,y2=map(int,b.groups()); buttons.append((text.group(1), rid.group(1) if rid else "", (x1+x2)//2, (y1+y2)//2))
for t,r,x,y in buttons: print("button:", repr(t), r, x, y, file=sys.stderr)
yes=("zulassen","allow","erlauben","ja","yes","ok","aktivieren","turn on","einschalten")
pick=[b for b in buttons if b[1].endswith("button1")] or [b for b in buttons if b[0].strip().lower() in yes]
if pick: print(pick[0][2], pick[0][3])
')
[ "$MODE" = show ] && { sh_ "input keyevent KEYCODE_BACK"; exit 0; }
[ -n "$TAP" ] || { echo "$D: no positive button found in the prompt"; sh_ "input keyevent KEYCODE_BACK"; exit 2; }
sh_ "input tap $TAP; sleep 5"
on=$(sh_ settings get global bluetooth_on)
echo "$D: tapped at $TAP, bluetooth_on=$on"
sh_ "input keyevent KEYCODE_HOME; input keyevent KEYCODE_SLEEP"
[ "$on" = "1" ]
