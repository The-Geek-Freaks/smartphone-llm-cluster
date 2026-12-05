"""Build the phone-cluster skill for each agent from one template.

    python -B agent-skill/build_skills.py            writes agent-skill/dist/<agent>/phone-cluster/

Each folder holds SKILL.md (the template with that agent's name, addresses and way to call
the tool), scripts/phone-cluster.py (a copy of dashboard/backend/cluster_cli.py) and
references/AGENT-API.md (a copy of dashboard/AGENT-API.md). Edit AGENTS for your own agents.
"""
import shutil
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
AGENTS = {
    # An agent that runs on the controller itself.
    'main-agent': {
        'call': 'phone-cluster',
        'reach': ('You run on the controller itself: `http://192.168.1.10:47832` (dashboard) and\n'
                  '`http://192.168.1.10:47833` (agent interface). Your name is in `~/.config/phone-cluster/actor`.'),
        'direct': ('this is your machine, the tool works without any program: `phone-cluster --direct status`\n'
                   '   (also `services`, `shell ...`, `reconcile`), then `systemctl --user start phone-dashboard.service phone-agent-api.service`.'),
        'note': '',
    },
    # An agent on another machine without a login on the controller.
    'helper': {
        'call': 'phone-cluster',
        'reach': ('This machine reaches the controller over the network only; the addresses are listed in\n'
                  '`~/.config/phone-cluster/urls`, your name is in `~/.config/phone-cluster/actor`.'),
        'direct': 'you have no login on the controller. Tell the operator, or ask the agent that runs there.',
        'note': '',
    },
}


def build(out=None):
    out = Path(out) if out else HERE / 'dist'
    template = (HERE / 'SKILL.template.md').read_text(encoding='utf-8')
    made = []
    for agent, cfg in AGENTS.items():
        folder = out / agent / 'phone-cluster'
        if folder.exists():
            shutil.rmtree(folder)
        (folder / 'scripts').mkdir(parents=True)
        (folder / 'references').mkdir()
        text = (template.replace('{CLI_CALL}', cfg['call']).replace('{ACTOR}', agent).replace('{REACH}', cfg['reach'])
                .replace('{DIRECT}', cfg['direct']).replace('{NOTE}', cfg['note']))
        (folder / 'SKILL.md').write_text(text, encoding='utf-8', newline='\n')
        shutil.copyfile(ROOT / 'dashboard' / 'backend' / 'cluster_cli.py', folder / 'scripts' / 'phone-cluster.py')
        shutil.copyfile(ROOT / 'dashboard' / 'AGENT-API.md', folder / 'references' / 'AGENT-API.md')
        made.append(str(folder))
    return made


if __name__ == '__main__':
    for path in build():
        print(path)
