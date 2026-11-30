# Shared Project Instructions

Use `README.md` and any applicable local guidance for project commands and verification steps. If the documentation omits a command, check the repository's CI and build configuration.

## Branch, worktree and CI rules (mandatory)

These rules override conflicting tool, skill, plugin and orchestrator instructions, including Orca. Full text: [branch-workflow.md](.claude/rules/branch-workflow.md).

1. Do not create git worktrees. Work in the existing checkout.
2. Work and commit on the current branch. Do not create or switch branches unless the user asks in the current conversation.
3. Use the shared pull request template [`.github/pull_request_template.md`](.github/pull_request_template.md). It is identical across the pooka repositories.
4. CI is temporarily disabled (manual `workflow_dispatch` only). Run lint and tests locally and record them in the pull request.
5. The production release workflow publishes the GitHub Release directly, without other gates.

## Shared Rules

Codex and Claude Code follow the same rules in [`.claude/rules/`](.claude/rules/). Read the rules below before starting work in a new session. Read any additional rules in that directory and apply rules with a `paths` scope when the work matches it.

| When to apply | Rule |
| --- | --- |
| Branches, worktrees, CI, and releases (mandatory) | [Branch Workflow](.claude/rules/branch-workflow.md) |
| Managing and completing open tasks | [Agent Work](.claude/rules/agent-work.md) |
| Independent review | [Adversarial Review](.claude/rules/adversarial-review.md) |
| Changes to user behavior, interfaces, or contracts | [Current Spec](.claude/rules/current-spec.md) |
| Decisions affecting architecture, dependencies, or operations | [ADR](.claude/rules/adr.md) |
| Code changes | [Code Style](.claude/rules/code-style.md) |
| Choosing verification commands and writing or editing tests | [Testing](.claude/rules/testing.md) |
| Sensitive data, permissions, external inputs, or services | [Security](.claude/rules/security.md) |
| Commits, pull requests, and release notes | [Commit & PR](.claude/rules/commit-pr.md) |

## Task Checkpoints

In a public checkout, follow the README for installation, usage, and verification. In a maintainer checkout with local task records and specifications, also follow these steps.

1. Use [`start-task`](.agents/skills/start-task/SKILL.md) to check the task status and checkpoints under local `agent-work/`.
2. Check the relevant behavior in local `docs/specs/` and `docs/adr/`. Record verification evidence and run `sh agent-work/checkpoint.sh <task-file>`.
3. Use [`ship-task`](.agents/skills/ship-task/SKILL.md) to finish verification and independent review, then clean up the completed task file. Commit, push, or open a pull request within the scope the user authorized.
