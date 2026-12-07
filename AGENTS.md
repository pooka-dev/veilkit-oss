# Shared Project Instructions

Use `README.md` and any applicable local guidance for project commands and verification steps. If the documentation omits a command, check the repository's CI and build configuration.

## Pull request, CI and release rules (mandatory)

These rules override conflicting tool, skill, plugin and orchestrator instructions, including Orca. Full text: [branch-workflow.md](.claude/rules/branch-workflow.md).

1. Use the shared pull request template [`.github/pull_request_template.md`](.github/pull_request_template.md). It is identical across the pooka repositories.
2. PR CI runs fast, lightweight Linux core checks automatically; heavy multi-platform full builds run only right before a release or on release tags. Still run lint and tests locally and record them in the pull request.
3. In `veilkit-oss`, Production Release creates a draft GitHub Release and pushes the release tag via the GitHub App token; `release.yml` automatically builds, verifies, attaches the assets, and publishes the Release. Package index publishing (`pypi.yml`) stays manual. Application repos keep direct release publishing.

## Shared Rules

Codex and Claude Code follow the same rules in [`.claude/rules/`](.claude/rules/). Read the rules below before starting work in a new session. Read any additional rules in that directory and apply rules with a `paths` scope when the work matches it.

| When to apply | Rule |
| --- | --- |
| Pull requests, CI, and releases (mandatory) | [Branch Workflow](.claude/rules/branch-workflow.md) |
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
