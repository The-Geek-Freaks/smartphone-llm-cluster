#!/bin/sh
# Dashboard deploy helper. Usage: lb_deploy.sh BATCH stage|test|install|rollback-check|verify|agent-service|rollback
# The folders of a batch carry the day it was made; to act on an older batch set DEPLOY_DATE=YYYYMMDD.
# Files to deploy are expected in /tmp/lb_incoming (backend files flat, static files under static/, build_page.py at top).
set -u
BATCH="${1:?batch name}"; shift
R="$HOME/.local/share/phone-cluster/dashboard"
DATE="${DEPLOY_DATE:-$(date +%Y%m%d)}"
S="$R/.stage-$BATCH-$DATE"
B="$R/backend/rollback-$BATCH-$DATE"
IN=/tmp/lb_incoming
SUITES="test_app_keeper test_front_keeper test_phone_signals test_server test_server_ui test_server_pool test_ui_contract test_cluster_adapter test_thermal_policy test_balancer test_replica_pool test_question_route test_phone_exec test_oci_image test_workloads test_agent_api test_agent_service test_server_agent test_cluster_cli"

case "${1:-}" in
stage)
    rm -rf "$S"; mkdir -p "$S/backend"
    cp -a "$R/static" "$S/static"
    cp -a "$R"/backend/*.py "$R"/backend/*.json "$S/backend/" 2>/dev/null
    cp -a "$R/design-v3-source" "$S/design-v3-source"
    cp "$R/build_page.py" "$S/build_page.py"
    for f in "$IN"/*.py "$IN"/*.json; do [ -f "$f" ] || continue; [ -f "$f" ] && [ "$(basename "$f")" != build_page.py ] && cp "$f" "$S/backend/"; done
    [ -f "$IN/build_page.py" ] && cp "$IN/build_page.py" "$S/build_page.py"
    for f in "$IN"/static/*; do [ -f "$f" ] && cp "$f" "$S/static/"; done
    # The page must be reproducible from the untouched design on this machine too.
    cp "$S/static/index.html" "$S/index.sent.html"
    ( cd "$S" && python3 -B build_page.py >/dev/null && cmp static/index.html index.sent.html && echo "page rebuilt here: identical" ) || { echo "page build differs"; exit 2; }
    ( cd "$S" && sha256sum backend/server.py backend/ui_contract.py backend/balancer.py backend/replica_pool.py backend/agent_api.py backend/workloads.py backend/phone_exec.py backend/oci_image.py static/live.js static/index.html 2>/dev/null | cut -c1-16,65- )
    ;;
test)
    cd "$S/backend" || exit 2
    python3 -B -m unittest $SUITES > /tmp/lb_stage_tests.log 2>&1
    echo "tests_exit=$?"
    tail -4 /tmp/lb_stage_tests.log
    ;;
install)
    for u in phone-optimization.service phone-preservation.service; do
        st=$(systemctl --user is-active "$u" 2>/dev/null)
        case "$st" in active|activating) echo "busy: $u is $st"; exit 3;; esac
    done
    mkdir -p "$B/static"
    # What the files to be replaced look like now; rollback-check compares against this.
    : > "$B/MANIFEST.sha256"
    for f in "$IN"/*.py "$IN"/*.json; do [ -f "$f" ] || continue; n=$(basename "$f"); [ "$n" = build_page.py ] && continue; [ -f "$R/backend/$n" ] && ( cd "$R/backend" && sha256sum "$n" ) >> "$B/MANIFEST.sha256"; done
    for f in "$IN"/*.py "$IN"/*.json; do [ -f "$f" ] || continue;
        n=$(basename "$f"); [ "$n" = build_page.py ] && continue
        if [ -f "$R/backend/$n" ]; then cp -p "$R/backend/$n" "$B/$n" && cmp "$R/backend/$n" "$B/$n" || { echo "rollback copy failed: $n"; exit 4; }; else echo "$n" >> "$B/NEW_FILES"; fi
    done
    cp -p "$R/build_page.py" "$B/build_page.py"
    for f in "$IN"/static/*; do [ -f "$f" ] || continue; n=$(basename "$f"); cp -p "$R/static/$n" "$B/static/$n" && cmp "$R/static/$n" "$B/static/$n" || { echo "rollback copy failed: static/$n"; exit 4; }; done
    echo "rollback copy verified: $B"
    for f in "$IN"/*.py "$IN"/*.json; do [ -f "$f" ] || continue; n=$(basename "$f"); [ "$n" = build_page.py ] && continue; cp "$S/backend/$n" "$R/backend/$n" || exit 5; done
    cp "$S/build_page.py" "$R/build_page.py"
    for f in "$IN"/static/*; do [ -f "$f" ] || continue; n=$(basename "$f"); cp "$S/static/$n" "$R/static/$n" || exit 5; done
    systemctl --user restart phone-dashboard.service
    sleep 5
    echo "service=$(systemctl --user is-active phone-dashboard.service)"
    ( cd "$R" && sha256sum backend/server.py backend/ui_contract.py backend/balancer.py backend/replica_pool.py static/live.js static/index.html | cut -c1-16,65- )
    ;;
rollback-check)
    # Proof that the rollback set gives back exactly the files that were there before the install,
    # without touching the installed ones: the saved copies are hashed against the list made before.
    [ -s "$B/MANIFEST.sha256" ] || { echo "no manifest in $B"; exit 6; }
    ( cd "$B" && sha256sum -c MANIFEST.sha256 > /tmp/lb_rollback_check.log 2>&1 ); code=$?
    echo "rollback_check_exit=$code files=$(wc -l < "$B/MANIFEST.sha256") new_files=$( [ -f "$B/NEW_FILES" ] && wc -l < "$B/NEW_FILES" || echo 0 )"
    [ $code -eq 0 ] || tail -3 /tmp/lb_rollback_check.log
    rm -f /tmp/lb_rollback_check.log
    ;;
agent-service)
    # The second program: the agents' interface on its own port, independent of the dashboard.
    U="$HOME/.config/systemd/user/phone-agent-api.service"
    [ -f "$R/backend/phone-agent-api.service" ] || { echo "unit file missing in backend"; exit 7; }
    [ -f "$U" ] || touch "$B/AGENT_UNIT_NEW" 2>/dev/null
    cp "$R/backend/phone-agent-api.service" "$U" && systemctl --user daemon-reload && systemctl --user enable phone-agent-api.service >/dev/null 2>&1
    systemctl --user restart phone-agent-api.service
    sleep 4
    echo "agent_service=$(systemctl --user is-active phone-agent-api.service) enabled=$(systemctl --user is-enabled phone-agent-api.service)"
    journalctl --user -u phone-agent-api.service -n 3 --no-pager 2>/dev/null | cut -c1-200
    ;;
verify)
    H="Host: 192.168.1.10:47832"
    for p in / /classic /live.js /api/health /api/snapshot /api/ui/snapshot /api/pool/state /api/cluster/state; do
        printf '%s %s\n' "$(curl -s -m 10 -o /dev/null -w '%{http_code}' -H "$H" "http://192.168.1.10:47832$p")" "$p"
    done
    printf '%s tailnet /api/health\n' "$(curl -s -m 10 -o /dev/null -w '%{http_code}' -H 'Host: 100.64.0.10:47832' http://100.64.0.10:47832/api/health)"
    for port in 47832 47833; do
        for p in /api/agent /api/agent/devices /api/agent/services /api/agent/catalog /api/ui/snapshot; do
            printf '%s :%s %s (as agent)\n' "$(curl -s -m 15 -o /dev/null -w '%{http_code}' -H 'X-Cluster-Actor: claude-desktop' "http://192.168.1.10:$port$p")" "$port" "$p"
        done
        printf '%s :%s /api/agent (no name)\n' "$(curl -s -m 10 -o /dev/null -w '%{http_code}' "http://192.168.1.10:$port/api/agent")" "$port"
    done
    journalctl --user -u phone-dashboard.service -n 3 --no-pager 2>/dev/null | cut -c1-160
    ;;
rollback)
    for f in "$B"/*.py "$B"/*.json; do [ -f "$f" ] || continue; n=$(basename "$f"); [ "$n" = build_page.py ] && cp -p "$f" "$R/build_page.py" || cp -p "$f" "$R/backend/$n"; done
    for f in "$B"/static/*; do [ -f "$f" ] || continue; cp -p "$f" "$R/static/$(basename "$f")"; done
    # A standby program that this batch brought is stopped again; its files stay, the old server does not load them.
    if [ -f "$B/AGENT_UNIT_NEW" ]; then systemctl --user disable --now phone-agent-api.service >/dev/null 2>&1; echo "agent_service=$(systemctl --user is-active phone-agent-api.service)"; fi
    systemctl --user restart phone-dashboard.service
    sleep 5
    echo "service=$(systemctl --user is-active phone-dashboard.service)"
    ;;
*) echo "usage: $0 BATCH stage|test|install|rollback-check|verify|agent-service|rollback"; exit 1;;
esac
