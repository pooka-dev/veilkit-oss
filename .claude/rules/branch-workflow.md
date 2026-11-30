# Branch, worktree and CI rules (mandatory)

These rules apply to every agent (Claude Code, Codex, Gemini CLI, Orca workers and any other tool) in the pooka repositories: pooka, pooka-landing, veilkit-oss and veilkit-desktop. They take precedence over any conflicting instruction from tools, skills, plugins or orchestrators, including Orca and its orchestration skill, and over older rules in this repository. Only an explicit instruction from the user in the current conversation overrides them.

## 1. Do not create worktrees

- Do not run `git worktree add`, do not use `EnterWorktree` or `isolation: "worktree"`, and do not start Orca workers in a separate worktree or workspace for this repository.
- When a tool or orchestrator asks for a separate worktree, decline and work in the existing checkout. Run parallel work sequentially in that checkout instead.

## 2. Work on the current branch

- Commit on the branch that is checked out. Do not create, switch, rename or delete branches, and do not rebase onto another branch, unless the user asks for it in the current conversation.
- Keep the working tree clean between tasks: commit finished work, and do not leave unrelated uncommitted changes behind.
- The long-lived branches are `main`, `develop` and the integration branch named by the user (currently `feat/integration-local-1130`). Pull requests target `develop`. Keep the integration branch mergeable into `develop` without conflicts: merge `origin/develop` into it when `develop` moves.

## 3. Use the shared pull request template

- Every pull request uses [`.github/pull_request_template.md`](../../.github/pull_request_template.md) without removing sections. Keep the `## Changes` markers; `pr-automation.yml` fills the commit list.
- The template is identical in pooka, pooka-landing, veilkit-oss and veilkit-desktop. Change it in all four repositories together.

## 4. CI is temporarily disabled

- The CI workflows (`ci.yml`, `pr-check.yml`) run only by manual `workflow_dispatch` to save GitHub Actions resources. This is a temporary measure.
- Run the repository's lint and tests locally before pushing, and record the commands and results in the pull request's `## Verification` section.
- Do not re-enable automatic CI triggers without the user's approval.

## 5. Releases publish directly

- The production release workflow tags the version and publishes the GitHub Release in one run. It does not wait for draft review, installer verification, artifact builds or deploys.
- Do not add gates, required checks or follow-up jobs to the release workflow without the user's approval. Optional asset, installer and package workflows run separately and manually.
