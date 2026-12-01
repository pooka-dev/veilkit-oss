# Changelog

## Unreleased

- DOCX, HWPX and XLSX now mask repeated known values across supported text, including unselected XLSX text cells. Whole-cell and generic numeric selections stay scoped. Short standalone identities are replaced on word boundaries. Office adapters also mask complete two-syllable Korean originals inside words and identifiers. Reversible mailto and HTTP(S) tokens cover query spaces written as `+`, multiple percent-encoding layers and Unicode values written as punycode labels. A known value remaining in inspected text, including a directly embedded chart workbook's supported text, causes rejection before keyset persistence. Added `KnownValueMatcher` and `ValueNormalization` for caller-owned document vaults. [Behavior and compatibility](GUIDE.md#repeated-originals-in-office-documents)

- Added position-based text review: `analyze_text`, `approve_text_review`, and `apply_text_review` report source and output spans, accept per-occurrence `keep` and manual `add` ranges, and reject stale or changed approvals before keyset writes. [Review text before veiling](GUIDE.md#review-text-before-veiling)
- Added opt-in Korean prose candidates for `NAME`, `ORG`, and `ADDRESS` with `DetectionPolicy(korean_prose=True)`. The option defaults to `False` and needs the `KR` region and `ko` language. Policies pickled by 0.1.0 load with the option off. [Korean prose candidates](GUIDE.md#korean-prose-candidates)
- Added `docx.preview`, `hwpx.preview`, and `xlsx.preview`, which return `TextMatch` locations and categories without writing a keyset. [Preview editable document matches](GUIDE.md#preview-editable-document-matches)
- Added `pdf.preview_ocr` and `image.preview_ocr` with `veilkit.ocr.Tesseract` to return candidate OCR regions for review before masking. Tesseract is installed separately. [Review OCR regions](GUIDE.md#review-ocr-regions)
- Added experimental `veilkit.acceleration` for opt-in device checks of local NER and OCR engines. No default path imports it, so importing Veilkit does not probe devices. Its API may change before a stable release.
- Added `[pdf]` and `veilkit.documents.pdf` for image-only PDF redaction with exact restoration from a file snapshot. [Redact a PDF](GUIDE.md#redact-a-pdf)
- Added `veilkit.project_text_review` for approved text reviews with caller-supplied replacements. It returns a `TextReviewProjection` with source and output spans without creating a keyset. Invalid or stale approvals raise `TextReviewValidationError` from `project_text_review`. [API and migration example](GUIDE.md#project-with-your-own-replacements)
