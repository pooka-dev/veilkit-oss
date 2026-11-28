# Testing

- Check the repository documentation, build configuration, and CI for test commands and where to run them. Start with checks closest to the change. Expand coverage when the work affects public contracts or integration paths.
- Add tests that verify completion criteria or exercise a real regression path. For bug fixes, reproduce the failure where possible and rerun the same check after the fix.
- Test through entry points that expose observable behavior. Control networking, time, randomness, and external system results using mechanisms supported by the project. For important state changes, check persisted state as well as the results of failures and retries.
- Use reproducible test data free of production data and credentials. Run checks that require services in an isolated environment.
- Record commands, results, and reproduction conditions in the open task. At completion, link necessary evidence from the relevant spec, ADR, verification document, or pull request. If a tool or environment is unavailable, state what was verified and what remains.
