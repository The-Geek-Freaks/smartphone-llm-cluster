#!/bin/sh
# Installs the phone-cluster skill for an agent on a Linux host that reaches the controller
# over the tailnet. Run on that host, in the folder that holds the built skill folder
# "phone-cluster" (from agent-skill/dist/<agent>/).
#   sh install_linux_agent.sh ACTOR SKILLS-DIR
#   e.g. sh install_linux_agent.sh helper ~/.hermes/skills/infrastructure
# Writes: SKILLS-DIR/phone-cluster/, ~/.local/bin/phone-cluster, ~/.config/phone-cluster/{actor,urls}.
# Existing files of the same name are kept as *.before-phone-cluster once.
set -eu
ACTOR="${1:?actor}"; DIR="${2:?skills directory}"
HERE=$(cd "$(dirname "$0")" && pwd)
[ -f "$HERE/phone-cluster/SKILL.md" ] || { echo "no built skill next to this script"; exit 1; }
[ -d "$DIR" ] || { echo "skills directory missing: $DIR"; exit 1; }
rm -rf "$DIR/phone-cluster"
cp -r "$HERE/phone-cluster" "$DIR/phone-cluster"
rm -f "$DIR/phone-cluster/section.md"
mkdir -p "$HOME/.local/bin" "$HOME/.config/phone-cluster"
W="$HOME/.local/bin/phone-cluster"
[ -e "$W" ] && [ ! -e "$W.before-phone-cluster" ] && cp -p "$W" "$W.before-phone-cluster"
printf '#!/bin/sh\n# The command line for the operator'"'"'s phone cluster. See the phone-cluster skill.\nexec python3 -B "%s/phone-cluster/scripts/phone-cluster.py" "$@"\n' "$DIR" > "$W"
chmod 755 "$W"
echo "$ACTOR" > "$HOME/.config/phone-cluster/actor"
printf '# the controller, over the tailnet\nhttp://100.64.0.10:47833\nhttp://100.64.0.10:47832\n' > "$HOME/.config/phone-cluster/urls"
echo "installed for $ACTOR in $DIR/phone-cluster"
"$W" status | tr -d '\n' | cut -c1-200
echo
