# Current Spec

Record behavior observable by users and callers in local `docs/specs/`. Also document public installation, usage, and supported scope in the [README](../../README.md).

- Verify the contract against code, configuration, tests, and actual results. Document applicable inputs, outputs, state transitions, errors, limits, required permissions, and dependencies.
- When behavior changes, update the relevant spec and link its path in the task file's `spec` field. If the spec needs no update, record why.
- For a new spec, use the most relevant module, flow, or screen template from local `docs/specs/_templates/` and add it to the index. Put the actual source paths in `code`.
- For UI changes, document the reproduction steps, target environment, and relevant state. When visual verification is required, link screenshots or evidence from the actual run and record any coverage gaps.
- Document confirmed edge cases and current limitations in the corresponding sections of the spec. Keep the spec aligned with the latest implementation. Use Git to inspect changes over time and link decision rationale from the ADR.
