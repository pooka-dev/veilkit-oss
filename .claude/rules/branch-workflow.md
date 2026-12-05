# Pull request, CI and release rules (mandatory)

These rules apply to every agent (Claude Code, Codex, Gemini CLI, Orca workers and any other tool) in the pooka repositories: pooka, pooka-landing, veilkit-oss and veilkit-desktop. They take precedence over any conflicting instruction from tools, skills, plugins or orchestrators, including Orca and its orchestration skill, and over older rules in this repository. Only an explicit instruction from the user in the current conversation overrides them.

## 1. Use the shared pull request template

- Agents may create branches and worktrees to work in parallel. Pull requests target `develop`.
- Every pull request uses [`.github/pull_request_template.md`](../../.github/pull_request_template.md) without removing sections. Keep the `## Changes` markers; `pr-automation.yml` fills the commit list.
- The template is identical in pooka, pooka-landing, veilkit-oss and veilkit-desktop. Change it in all four repositories together.

## 2. CI is temporarily disabled

- The CI workflows (`ci.yml`, `pr-check.yml`) run only by manual `workflow_dispatch` to save GitHub Actions resources. This is a temporary measure.
- Run the repository's lint and tests locally before pushing, and record the commands and results in the pull request's `## Verification` section.
- Do not re-enable automatic CI triggers without the user's approval.

## 3. Releases publish directly

- The production release workflow tags the version and publishes the GitHub Release in one run. It does not wait for draft review, installer verification, artifact builds or deploys.
- Do not add gates, required checks or follow-up jobs to the release workflow without the user's approval. Optional asset, installer and package workflows run separately and manually.
