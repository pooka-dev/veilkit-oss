# Changelog

## Unreleased

- DOCX, HWPX and XLSX now mask repeated known values across supported text, including unselected XLSX text cells. Whole-cell and generic numeric selections stay scoped. Short standalone identities are replaced on word boundaries. Office adapters also mask complete two-syllable Korean originals inside words and identifiers. Reversible mailto and HTTP(S) tokens cover query spaces written as `+`, multiple percent-encoding layers and Unicode values written as punycode labels. A known value remaining in inspected text, including a directly embedded chart workbook's supported text, causes rejection before keyset persistence. Added `KnownValueMatcher` and `ValueNormalization` for caller-owned document vaults. [Behavior and compatibility](README.md#repeated-originals-in-office-documents)

- Added position-based text review: `analyze_text`, `approve_text_review`, and `apply_text_review` report source and output spans, accept per-occurrence `keep` and manual `add` ranges, and reject stale or changed approvals before keyset writes. [Review text before veiling](README.md#review-text-before-veiling)
- Added opt-in Korean prose candidates for `NAME`, `ORG`, and `ADDRESS` with `DetectionPolicy(korean_prose=True)`. The option defaults to `False` and needs the `KR` region and `ko` language. Policies pickled by 0.1.0 load with the option off. [Korean prose candidates](README.md#korean-prose-candidates)
- Added `docx.preview`, `hwpx.preview`, and `xlsx.preview`, which return `TextMatch` locations and categories without writing a keyset. [Preview editable document matches](README.md#preview-editable-document-matches)
- Added `pdf.preview_ocr` and `image.preview_ocr` with `veilkit.ocr.Tesseract` to return candidate OCR regions for review before masking. Tesseract is installed separately. [Review OCR regions](README.md#review-ocr-regions)
- Added experimental `veilkit.acceleration` for opt-in device checks of local NER and OCR engines. No default path imports it, so importing Veilkit does not probe devices. Its API may change before a stable release.
- Added `[pdf]` and `veilkit.documents.pdf` for image-only PDF redaction with exact restoration from a file snapshot. [Redact a PDF](README.md#redact-a-pdf)
- Added `veilkit.project_text_review` for approved text reviews with caller-supplied replacements. It returns a `TextReviewProjection` with source and output spans without creating a keyset. Invalid or stale approvals raise `TextReviewValidationError` from `project_text_review`. [API and migration example](README.md#project-with-your-own-replacements)
- Office packages are rejected when Python's `zipfile` changes a member name, such as a backslash on Windows or a name with a NUL byte.
- The core wheel ships `py.typed`, so type checkers use Veilkit's annotations.
- Widened optional dependency ranges: `cryptography>=44.0.1` and `Pillow>=13.0` without an upper bound, `pypdfium2>=5.1.0,<6`, `phonenumberslite>=9.0.0,<10` and `pyahocorasick>=2.1.0,<3`. Pillow stays at 13.0 because earlier releases have known image decoder advisories.
- CSV output from `veilkit-native-formats` keeps the input's line ending and a missing final newline instead of always writing CRLF. [Native formats](native/formats/README.md)
- Release builds add Linux ARM64, macOS universal2 and Windows x64 native wheels, and **Publish to PyPI** can upload `veilkit-native-formats` and `veilkit-native-xlsx`. A missing native wheel error names the matching `pip install` command. [Publishing](RELEASING.md#publish-the-python-core-to-a-package-index)
