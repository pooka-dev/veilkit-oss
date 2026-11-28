# Architecture Decision Record

Record decisions that future maintainers need to understand in local `docs/adr/`. This includes module boundaries, public contracts, storage formats, migrations, major dependencies, operating practices, and deliberate trade-offs.

1. Copy `docs/adr/_template.md` to `docs/adr/NNNN-<slug>.md`. Check that the number is available and add the record to the index.
2. For each decision, record the context, choice, alternatives and reasons for rejecting them, benefits, costs, and follow-up work. Link the current spec and verification evidence. Record related task IDs in `Refs` and keep those references traceable in Git.
3. When replacing an accepted decision, identify the superseded record in the new ADR and update the old record's status to `Superseded`.

Reference the task's ADR in the task file's `adr` field and in the `ADR:` trailer of an authorized shipping commit. If there is no decision to record, explain why in the task file.
