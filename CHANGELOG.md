# Changelog

## Unreleased

- Added `veilkit.project_text_review` for approved text reviews with caller-supplied replacements. It returns a `TextReviewProjection` with source and output spans without creating a keyset. Invalid or stale approvals raise `TextReviewValidationError` from `project_text_review`. [API and migration example](README.md#project-with-your-own-replacements)
