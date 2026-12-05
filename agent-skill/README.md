# A skill for the agents

AI agents that should run the rack get a short instruction text (a "skill") and the command
line. One template serves all of them; each agent's copy carries its own name, the
addresses it can reach and the way it calls the tool.

| File | What it is |
|---|---|
| `SKILL.template.md` | the text, with placeholders for name, addresses, call, what to do when nothing answers, extra note. It is the one we use, so it names our phones and their quirks; adapt those lines |
| `build_skills.py` | writes `dist/<agent>/phone-cluster/` with `SKILL.md`, `scripts/phone-cluster.py` (copy of `dashboard/backend/cluster_cli.py`) and `references/AGENT-API.md`. Edit the `AGENTS` table for your agents |
| `merge_block.py` | puts a block between two marker lines into a file, or replaces the block that is there. For agents whose skill list is full: add the text as a section of a skill they already have |
| `install_linux_agent.sh` | on an agent's Linux host: skill folder, a `phone-cluster` launcher, name and addresses in `~/.config/phone-cluster/` |
| `add_hermes_memory.sh` | adds or replaces one entry in a Hermes agent's memory file, under its lock and within its size limit |

An agent's name must be known to the interface: the defaults are in
`dashboard/backend/agent_api.py` (`DEFAULT_ACTORS`), and `state/agent-actors.json` on the
controller replaces the list when it exists. The name is a label for the journal, not a secret.
