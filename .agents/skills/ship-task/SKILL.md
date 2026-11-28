---
name: ship-task
description: Verify an open task, complete independent review, and fold the results into the current spec and ADR.
---

# Ship Task

1. Read the [task rules](../../../.claude/rules/agent-work.md). Run the checks that apply to the task and update any local task checkpoints.
2. Update the [current spec](../../../.claude/rules/current-spec.md) with the final user-facing behavior and its exceptions. Record lasting decisions and their rationale in the [ADR](../../../.claude/rules/adr.md). Link verification results from the relevant spec, ADR, reproducible measurement report, or authorized pull request.
3. Follow the [review rules](../../../.claude/rules/adversarial-review.md). Give a reviewer in a fresh context the diff or a readable patch, paths to new files, change scope, completion criteria, and the final spec and ADR. Resolve blockers and rerun the affected checks. Keep the same task file while checkpoints or reviews remain open.
4. If the local task file exists, check its `## Acceptance` criteria and evidence, then run `sh agent-work/checkpoint.sh --ready <task-file>`. Verify the permanent documents and links, remove the entry from the open task table, and delete the task file. Follow the [authorization rules](../../../.claude/rules/commit-pr.md) for commits, pushes, and pull requests.
