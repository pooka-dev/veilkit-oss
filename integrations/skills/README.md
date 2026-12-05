# Agent skills

Skills for coding agents that use VeilKit to keep real data out of the model's context.

| Skill | What it does |
| --- | --- |
| [`xlsx-dashboard`](xlsx-dashboard/SKILL.md) | Masks an Excel sheet except its header, lets the agent build a dashboard from the masked data, then swaps the real data in locally. |

## Install

Each skill is a folder with a `SKILL.md` and its scripts. Copy or link the folder where your agent looks for skills:

| Agent | Project scope | User scope |
| --- | --- | --- |
| Claude Code | `.claude/skills/xlsx-dashboard/` | `~/.claude/skills/xlsx-dashboard/` |
| Codex and other agents that read `.agents/skills` | `.agents/skills/xlsx-dashboard/` | see your agent's documentation |

```sh
mkdir -p .claude/skills
ln -s "$PWD/integrations/skills/xlsx-dashboard" .claude/skills/xlsx-dashboard
```

The scripts need Python 3.11+ with `veilkit[xlsx,encryption]`.

## Test

```sh
cd integrations/skills/xlsx-dashboard
python3 -m unittest -v test_veil_dashboard
```
