# Agent Work

Keep only pending or in-progress tasks in local `agent-work/`. Continue work on the same objective or its review fixes in the same file and with the same ID.

## Task Files

- Keep epics in `agent-work/YYMM-<slug>/` and link their open tasks in the `README.md` table. Keep one-off tasks in `agent-work/misc/`.
- Use `agent-work/_templates/task.md` for the goal, scope, acceptance criteria, and checkpoints. Use the filename format `YYMMDD_NNN_<slug>.md` and match the `id` to the filename stem. Check open tasks, Git history, and ADR references before choosing a sequence number for that date.
- Use `pending` or `progress` for `status`. Update the same file when work starts or review findings are addressed.
- For work that requires a person's account or permissions, copy `agent-work/_templates/manual-task.md` into `agent-work/manual-task/` and set `owner`. Once the owner verifies the result and evidence, apply the same completion and shipping process.

## Checkpoints

- Give each checkpoint a unique number such as `CP-01` and describe a verifiable outcome. Use the task template's checkpoint heading and evidence format. Mark verified items `[x]` and record the command result or relevant path on the next line.
- Run `sh agent-work/checkpoint.sh <task-file>` when starting or resuming, after changing checkpoints, and before handing off. Reopen items whose evidence the change invalidated. At handoff, use the template's resume notes section to record the next step and why work is waiting.
- Keep credentials and real personal data out of verification records.

## Shipping

Apply [ship-task](../../.agents/skills/ship-task/SKILL.md). Record the user-facing contract in the [current spec](current-spec.md) and lasting technical decisions and their rationale in the [ADR](adr.md). Link raw measurements and reproduction commands from the relevant verification document. Include these documentation changes in the [independent review](adversarial-review.md).

Once the completion criteria are met and `sh agent-work/checkpoint.sh --ready <task-file>` passes, remove the entry from the open task table and delete the task file. For a task that is being closed without completion, preserve any lasting decisions in the ADR before removing the entry and file. Delete an epic index when the epic has no open tasks or backlog. Follow the [authorization rules](commit-pr.md) for commits, pushes, and pull requests.
