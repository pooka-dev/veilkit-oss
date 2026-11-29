# Changelog

## Unreleased

- Added `veilkit.project_text_review` for approved text reviews with caller-supplied replacements. It returns a `TextReviewProjection` with source and output spans without creating a keyset. `TextReviewValidationError` reports invalid or stale approvals. [API and migration example](README.md#project-with-your-own-replacements)
