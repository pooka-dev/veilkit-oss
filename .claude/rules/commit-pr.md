# Commit & Pull Request

Commits and pull requests should show the purpose of the change and how it was verified. Commit, push, or open a pull request within the scope the user authorized.

## Commits

Use [Conventional Commits](https://www.conventionalcommits.org/). Add a scope where applicable. Signal a breaking public contract change with `!` or `BREAKING CHANGE:`.

```text
fix(config): keep the previous value after a failed reload

Refs: <task-id>
Spec: <docs/specs path or none>
ADR: <ADR number or none>
```

- Put the task ID in `Refs:`. Link the shipping records in `Spec:` and `ADR:`. Use `none` where there is no change to record.
- Include the relevant code, current spec, and decisions in the authorized commit. Review the staged diff and preserve these references when squashing.
- Keep local checks enabled and preserve the history of shared branches.

## Pull Requests

- Use the target repository's branch and merge policies. Format pull request titles like commit titles.
- Use the [pull request template](../../.github/pull_request_template.md) to record the changes, task ID, relevant spec and ADR links, verification results, and any outstanding checks.
