---
name: start-task
description: Create or resume an open task and verify its checkpoints.
---

# Start Task

1. Read the [task rules](../../../.claude/rules/agent-work.md). Check the current repository changes and open tasks.
2. If local `agent-work/` is available, reuse the file and ID for the same objective. Start new tasks from the templates in `agent-work/_templates/`. When work begins, set the file's `status` to `progress` and update its epic table entry if one exists. In a public checkout, follow the verification instructions in the [README](../../../README.md).
3. Compare the task's resume notes and checkpoints with the actual changes, the current spec, and the ADR. Reopen any checkpoint whose evidence is out of date, run `sh agent-work/checkpoint.sh <task-file>`, and continue from the first incomplete step.
