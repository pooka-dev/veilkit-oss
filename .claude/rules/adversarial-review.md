# Adversarial Review

Perform at least one independent review before completion. Give a separate session or agent the change scope, task goal, acceptance criteria, and relevant current spec. Use a fresh context so the implementation explanation does not bias the review. Include the diff or a readable patch and the paths to new files.

## Review Checklist

1. Read the diff, the affected calling code, public interfaces, and existing data contracts. Review against the task's completion criteria and current spec. When the spec changes, check both the existing contract and the new requirements.
2. Check the applicable normal, error, and edge cases. Review permissions, sensitive data, cancellation, retries, concurrency, and regressions for existing callers and data. For UI changes, check relevant loading, empty and error states, accessibility, and screen sizes.
3. Link each finding to the affected path and a reproducible condition. Read the repository as needed and include the command and conditions for any checks that still need to run.
4. Use the format below. If you found no defects in the scope you reviewed, say so.

```text
## Findings
[blocking|major|minor] <file:line> <summary>
  Condition <input or state>
  Impact <effect on users or callers>
  Evidence <call path, spec, or check result>

## Verification Needed
- <unverified condition and how to check it>

## Review Scope
- <contracts, boundaries, security, specs, and regressions checked>
```

A `blocking` finding prevents shipping, such as an unmet completion criterion, failure in a core path, unauthorized access, or data loss. A `major` finding affects an actual usage path. A `minor` finding affects a limited input or path.

## Implementation Follow-up

Accept, dispute, or defer each finding and record evidence in the open task's checkpoints. Verify accepted findings after fixing them. Support disputed findings with code, tests, or the spec. Link follow-up work for deferred findings outside the task scope. Resolve all shipping blockers.

Recheck fixes in an independent context. Once all blockers are resolved, record `passed (YYYY-MM-DD, rounds N)` in `review`. If review was unavailable, record why and what remains in the open task. At completion, update the current spec with any user-facing exceptions and link lasting decisions and verification evidence from the relevant ADR or verification document.
