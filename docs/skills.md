# Skills and context for AI agents

[Русская версия](ru/skills.md)

A schema tells an agent which columns exist. It does not tell it which orders to exclude from revenue. DPM keeps such instructions next to the contract, releases them with it and checks them against the schema.

DPM calls no model and needs no network for this. It works with any agent that can read files.

## Add a skill to a contract

A skill follows the open [Agent Skills format](https://agentskills.io/specification): a directory with a `SKILL.md`.

```text
contracts/orders/orders/v1/
├── manifest.yaml
└── skills/daily-revenue/SKILL.md
```

```yaml
# manifest.yaml
skills:
  - file: "./skills/daily-revenue/SKILL.md"
```

```markdown
---
name: daily-revenue
description: Calculate daily revenue. Use for questions about sales by day.
metadata:
  dpm-fields: order_id total_amount currency placed_at
---

1. Select the period by `placed_at`.
2. Group by day and `currency`, then sum `total_amount`.
```

`dpm-fields` lists the columns the skill relies on, separated by spaces. Nested columns use a dot, as in `address.city`. See the [complete example](../examples/orders/orders/skills/daily-revenue/SKILL.md).

## What is checked

| Finding | Reason |
| --- | --- |
| `invalid_skill`, error | `name` or `description` breaks the format; there are no instructions; a listed field is not in the schema; a referenced file is missing or outside the contract |
| `skill_advice`, warning | `dpm-fields` is empty or omits a column mentioned in backticks; `allowed-tools` pre-approves tools |

All files in the skill directory belong to the release, except hidden files and `__pycache__`. Changing any of them needs at least a patch version. Files must be UTF-8 text.

DPM does not run scripts and does not judge whether the instructions are correct or safe. Review a skill like code: an agent will follow it.

## Give an agent the whole contract

```bash
dpm context contracts/orders/orders/v1 --output orders.md
dpm context contracts/orders/orders/v1 --ref COMMIT --format json
```

The result contains the owner, rules for calculations, fields with units, limitations, terms, SLA promises, the list of skills and the runbook. With `--ref` it names the commit, so an answer can be traced to an exact version. SLA values are promises, not the current state of the data.

The file repeats what the contract says, including the runbook and contacts. Check who may see them before sending it to an external model.

## Help an agent edit contracts

```bash
dpm init --agent-skill
```

This adds `.agents/skills/dpm-contracts/SKILL.md`: how to create a contract, fix a failed check and move to a new major version. It tells the agent not to guess business meaning or weaken rules to pass a check. If your agent reads another directory, such as `.claude/skills/`, copy the skill there. An existing file is never overwritten.
