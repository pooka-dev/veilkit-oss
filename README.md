# Veilkit

[English](README.md) | [한국어](README.ko.md)

Veilkit is a local Python library for veiling text, documents, and images. It masks selected text with scoped tokens or same-length replacements and covers selected image regions. Keysets support restoration of the original values or files.

Veilkit is in early development (`0.x`). Public APIs may change.

## Install

Use Python 3.11 or later. For a versioned wheel, follow the [release installation instructions](RELEASING.md#build-and-release-on-github). From a repository checkout, run:

```sh
python -m venv .venv
source .venv/bin/activate
python -m pip install './packages/veilkit[encryption]'
```

On Windows PowerShell, activate the environment with `.\.venv\Scripts\Activate.ps1`. Install `./packages/veilkit` for the standard-library text core, or install `./packages/veilkit[all]` for the base format adapters and keyset encryption. Extras can be combined, for example `./packages/veilkit[encryption,docx,hwpx]`.

For a checkout-free install of current development source, run `python -m pip install "veilkit[encryption] @ https://github.com/pooka-dev/veilkit-oss/archive/refs/heads/develop.zip#subdirectory=packages/veilkit"` inside an activated environment. Pin a full commit SHA in the archive URL when you need reproducible installs. [Versioned installs](RELEASING.md)

The core, format adapters, and `[all]` use the CPU. Rule-based detection runs locally with the standard library. Optional language and OCR engines are prepared separately for those workflows.

## Run the quickstart

Save this as `quickstart.py`.

```python
from pathlib import Path
from secrets import token_bytes
from tempfile import TemporaryDirectory

from veilkit import SQLiteKeysetStore, detect, unveil, veil

source = "연락처 010-0000-0000, demo@example.com"
assert [match.kind for match in detect(source)] == ["PHONE", "EMAIL"]
key = token_bytes(32)

with TemporaryDirectory() as directory:
    db = Path(directory) / "keysets.sqlite3"
    masked = veil(source, SQLiteKeysetStore(db, key=key))
    assert "010-0000-0000" not in masked.text and "demo@example.com" not in masked.text
    print(masked.text)

    reopened = SQLiteKeysetStore(db, key=key)
    assert unveil(masked.text, masked.keyset_id, reopened) == source
    print("Exact restoration verified")
```

```sh
python -X utf8 quickstart.py
```

SQLite keysets use AES-256-GCM by default. Install `[encryption]` and supply a 32-byte random key. For later restoration, retain the masked text, keyset ID, and database. Keep the key separately in an OS keychain or secrets manager.

`SQLiteKeysetStore(path, plaintext=True)` explicitly opts into plaintext and can reopen legacy plaintext files. Use `migrate_keyset_store(old_path, new_path, key=key)` to copy a legacy database to a new encrypted file while preserving keyset IDs.

`[rocksdb]` adds an encrypted, single-instance-per-directory backend. Use `unveil_with_spans` for offsets and `veilkit.prose.ProsePolisher` for optional grammar repair in rewritten prose.

`detect_pii`, `pseudonymize`, `restore`, and `restore_with_spans` remain available as compatibility aliases. The reversible file adapters also accept both names, and `unveil` can use existing keysets.

### Key and length modes

Use `token_mode` to choose how `veil` represents values and how `unveil` restores them. `mode` and `policy` select what to veil.

| `token_mode` | Masking and restoration |
| --- | --- |
| `"key"` (default) | Replaces values with scoped tokens. Intact tokens can be restored after the surrounding text is edited or moved. |
| `"length"` | Replaces each selected span with the same number of `X` characters. Pass the original masked text or file bytes, the keyset ID, and `token_mode="length"` to restore it. |

```python
text = "Contact: demo@example.org"
masked = veil(text, store, token_mode="length")
assert len(masked.text) == len(text)
assert unveil(masked.text, masked.keyset_id, store, token_mode="length") == text
```

Length mode counts characters with Python's `len`. The masked output retains information about the length of the hidden text. Both modes use the same keyset store and its encryption settings.

Length mode supports `unveil_with_spans` and the CSV, DOCX, HWPX, Markdown, XLSX, and XLSX bulk adapters. For documents, it saves the entire original file, including metadata, in the keyset and restores it byte for byte. For non-text XLSX cells, it counts characters in the parsed value's string representation or formula.

Markdown rejects a mask that would change the CommonMark structure. For example, a run of `X` characters can match an existing reference label and create a link. Key mode can handle that case and supports optional prose repair. Images use the pixel-region API below.

## LLM text requests

Use `veilkit.llm.ConversationVeil` and `veil_request` for text-based Anthropic Messages, OpenAI Responses, and Chat Completions. One conversation reuses tokens across turns and can restore them from streamed text with `StreamUnveiler`.

Run `python -m veilkit.gateway --help` to configure a loopback gateway. It forwards the client's authentication, masks text based on VeilKit's detection policy, and rejects unsupported attachment blocks. Claude Code defaults to display restoration and uses its local hook. Codex defaults to leaving tokens in the response. The API-key example and synthetic gateway fixtures are included. Existing subscription login compatibility requires a live client check. [Claude Code](integrations/claude-code/README.md) · [Codex](integrations/codex/README.md)

## Local keysets for AI chat

Install `veilkit[encryption]` and create a `LocalKeysetSession` in the local app for each chat room. Give the masking code `task.writer` and the local restoration code `task.reader`. The model gets the masked content. Each task uses its own random AES-256-GCM key, and Veilkit keeps the key and ciphertext in the creating process's memory. Task handles are scoped to their task and intended for trusted app components. Use process permissions separately when running untrusted code. [OWASP Cryptographic Storage guidance](https://cheatsheetseries.owasp.org/cheatsheets/Cryptographic_Storage_Cheat_Sheet.html)

```python
from veilkit import LocalKeysetSession, unveil, veil

room = LocalKeysetSession()

async def complete_turn(prompt, ask_model):
    with room.task(ttl_seconds=180) as task:
        masked = veil(prompt, task.writer)
        reply = await ask_model(masked.text)
        return unveil(reply, masked.keyset_id, task.reader)

# Connect room.close to the local application's room-close event.
```

| App event | Keyset action |
| --- | --- |
| A task succeeds and its output has been restored | The task context calls `finish()`. The default `retention="task"` destroys the keyset. `retention="room"` ends writes and retains reads for the remainder of the task's lifetime. |
| A request fails or is cancelled | The task context destroys the keysets on exception. For external cancellation handlers, call `task.destroy()`. |
| User closes the room | Call `room.close()` to destroy all its active and retained task keysets. The room context also calls it on exit. |
| The TTL expires | A local timer clears the task when the process can run. Reads and writes also check the deadline. `ttl_seconds` defaults to 900 and starts at task creation. Connect `room.purge_expired()` to the app's resume event to catch up after suspension. |

On destruction, Veilkit revokes further reads and writes and releases the in-memory key and ciphertext. A restore that already loaded its values can still return, so the app should discard in-flight responses after cancellation. On systems with fork hooks, a Python forked child clears inherited keyset references. Already restored values, chat history, operating-system swap and dumps, and existing persistent store copies have separate lifecycles. [NIST media sanitization guidance](https://csrc.nist.gov/pubs/sp/800/88/r2/final)

By default, the task stores only selected text or cell values, span offsets for length-mode text, or the covered pixels in `image.veil(..., restore_mode="pixels")`. Document length mode and `image.veil(..., restore_mode="original")` require `room.task(allow_file_snapshots=True)` because byte-exact recovery uses the complete source file. `KeysetClosedError` signals a closed or expired task when an app attempts to use it.

## Choose what to veil

Calls without a policy use the built-in rules for email, Korean phone and registration numbers, payment cards, IPv4 and IPv6, and context-based Korean account and passport matches. Pass a reusable `DetectionPolicy` to select more rules in an application.

The Korean phone rules include `070` internet numbers and hyphenated `15xx`, `16xx`, and `18xx` national service numbers. These formats also apply when the policy includes `KR`. [Korean detection measurements](PERFORMANCE.md#korean-phone-and-financial-detection)

```python
from veilkit import DetectionPolicy, detect, unveil, veil

policy = DetectionPolicy(
    regions=("KR", "EU", "US", "UK", "CA", "AU"),
    languages=("en", "ko"),
    word_level="low",
)
text = "Name: Avery Example; 생년월일: 2000-02-29; Amount: 42.50"
matches = detect(text, policy=policy)
masked = veil(text, store, policy=policy)
assert unveil(masked.text, masked.keyset_id, store) == text
```

- `regions` selects identifier formats and defaults to `("KR",)`. `languages` selects the form labels and word rules and defaults to English and Korean. For example, `regions=("EU",), languages=("ko",)` applies EU identifier rules and recognizes Korean field labels.
- `kinds` selects the categories to detect. Use the exported `PII_KINDS` to discover the available values. For example, `kinds={"NAME", "ADDRESS", "DATE_OF_BIRTH"}` masks those categories, and an empty collection yields no matches in detection mode.
- `numbers=True` in either the policy or the call adds numbers written with Unicode decimal digits, including signed values, grouped decimals, and exponent notation. The default preserves ordinary quantities for analysis.
- Supply `dictionary=DictionaryMatcher([...])` for known names, addresses, and organization-specific identifiers. Install `veilkit[dictionary]`. The existing `nouns=True` option adds Korean nouns.

### Korean prose candidates

Use `detect(text, policy=DetectionPolicy(korean_prose=True))` to propose `NAME`, `ORG`, and `ADDRESS` spans for human review in Korean notices and meeting minutes. The option defaults to `False` and is active when the policy includes the `KR` region and the `ko` language. It uses local rules for common three-syllable names in specific contexts, contiguous organization names with recognized suffixes, and numbered Korean addresses with administrative clues. It requires no model or extra package.

The candidates use half-open offsets into the original Python string and stop at existing Veilkit tokens. Established field and identifier rules take precedence over overlapping proposals. Caller-supplied detectors keep the existing merge behavior. Use manual review for ambiguous names, institutions, and addresses. [Synthetic evaluation and reproduction](benchmarks/ko_prose/README.ko.md)

### Word levels

| `word_level` | Additional text that is veiled |
| --- | --- |
| `none` | No additional word-based spans |
| `low` | Names in supported forms of address and introductions, such as `Dr. Avery Example` or `예시봄 씨` |
| `medium` | The low level plus proper nouns tagged by the relevant local analyzer |
| `high` | The medium level plus common nouns and Korean dependent nouns |
| `xhigh` | All matched Latin-script and Hangul words in the selected languages |

`medium` and `high` use local part-of-speech analysis for the selected languages. For Korean, install `kiwipiepy`. For English, install `nltk` and provision the model with `python -m nltk.downloader averaged_perceptron_tagger_eng`. Detection uses the installed models locally. Model tags depend on the surrounding text. For AI calculation and summarization, start with structured fields or `low` and enable broader word and number masking where the application needs it. [Kiwi documentation](https://bab2min.github.io/kiwipiepy/) · [NLTK tagging documentation](https://www.nltk.org/api/nltk.tag.html)

### Identifier and field coverage

| Region | Selected formats |
| --- | --- |
| `KR` | Korean phone, resident registration, business registration, and contextual account, card, and passport rules |
| `EU` | EU and EEA IBAN lengths and checksums, supported international phone formats, labeled Irish PPSN, and Spanish DNI and NIE checksums |
| `US` | Social Security numbers and North American phone numbers |
| `UK` | UK phones and postcodes, National Insurance numbers, labeled NHS numbers, and GB IBANs |
| `CA` | Canadian postcodes, North American phones, and labeled Social Insurance numbers |
| `AU` | Australian phones and labeled tax file numbers |

Korean bank and card issuer names can supply context on either side of a number. A strong bank cue or an explicit account label enables space-separated account numbers. An adjacent issuer name shares the masked span with the number, while Korean particles stay visible. A 16-digit number that fails Luhn is recognized as a card only beside a strong card cue. [KDPII baseline and evaluation](benchmarks/kdpii/README.ko.md)

Use `DetectionPolicy(korean_finance=True)` in the KR region to enable the expanded account and card rules in text and document masking. They use number groups, nearby issuers and payment networks, and preserve explicit account fields. An explicit expiration date or quantity can stay visible when it follows a complete card number and the combined digits fail Luhn. The option defaults to `False` and uses built-in rules with no extra dependencies. [Public API accuracy and timing](PERFORMANCE.md#korean-phone-and-financial-detection)

Select `US`, `CA`, or `AU` to use regional bank and credit union names for account detection. `UK` and `EU` use common account and routing cues. English cues are enabled by the selected regions and leave the default Korean profile unchanged. [Lexicon sources and rebuild](scripts/lexicons/README.md)

The shared rules cover email, payment cards, IPv4, IPv6, and MAC addresses. English and Korean form labels cover names, addresses, birth dates and places, account and personal IDs, locations, and online identifiers such as cookies and device IDs. Label values extend to the next field or record separator, so commas inside a postal address stay with that value. Add field separators between phone numbers and nearby quantities, and apply whole-value veiling to selected fields after parsing when the output needs to remain serialized JSON.

The EU policy also enables labeled health, genetic and biometric data, racial or ethnic origin, political opinions, religious or philosophical beliefs, union membership, sex life, sexual orientation, and criminal records. Set `sensitive_fields=True` for other regions or `False` to disable those label rules. GDPR considers whether a person can be identified directly or indirectly, including through other data. Reversible pseudonymization retains that ability through the keyset. [GDPR Articles 4, 9 and 10 and Recital 30](https://eur-lex.europa.eu/eli/reg/2016/679/oj/eng/) · [European Commission guidance](https://commission.europa.eu/law/law-topic/data-protection/data-protection-explained_en)

Detection covers the documented formats and labels. For sensitive narrative, application-specific identifiers, or structured fields whose values have no labels, supply a dictionary or veil the relevant content in full. [NIST guidance on identifying personal information](https://csrc.nist.gov/pubs/sp/800/122/final)

The default email rule recognizes a subset of dotted Unicode mailboxes without a DNS lookup. IPv6 detection preserves brackets, ports and CIDR suffixes outside the address span. Default detection also leaves zone IDs outside the span. An explicit `DetectionPolicy` includes valid zone IDs in the IP match. Use brackets around an isolated `::` or delimit addresses from adjacent prose.

Install `[phone]` and pass `detector=PhoneMatcher("GB")` to add national formats for that region and explicit international numbers. `PhoneMatcher()` adds international numbers that start with `+`. Existing rules still apply. The separate libphonenumber qualification passed the UK geographic subset. It rejected the Ofcom drama mobile block. [Detection measurements](PERFORMANCE.md#international-detection)

Pass an optional callable yielding `PiiMatch(start, end, kind)` to `detect`, `veil`, or a text-based document adapter as `detector=`. It receives the original text unit, using half-open Python string offsets. A policy's explicit `kinds` also filters callback results. An overlapping match merges with the existing detections. A callback span that crosses a stored token boundary raises `ValueError`.

### Load masking rules from your application database

Store the regex source and XLSX scope per user, organization, or template. Load the rule for the authorized scope and compile the pattern once before passing a detector to VeilKit. This example assumes that the application has already loaded `rule`, validated it, and opened a VeilKit keyset store.

```python
import re

from veilkit import PiiMatch
from veilkit.documents import xlsx

# Example record loaded from the application database.
rule = {
    "pattern": r"\bCUST-[0-9]{6}\b",
    "sheet": "Customers",
    "rows": [2, 1000],
    "columns": [2, 2],
}
pattern = re.compile(rule["pattern"])

def detector(text):
    for match in pattern.finditer(text):
        if match.start() < match.end():
            yield PiiMatch(match.start(), match.end(), "CUSTOM")

scope = {
    "sheet": rule["sheet"],
    "rows": tuple(rule["rows"]),
    "columns": tuple(rule["columns"]),
}
preview = xlsx.preview(source_bytes, **scope, detector=detector)
result = xlsx.veil(source_bytes, store, **scope, detector=detector)
```

The rule scans B2:B1000 on `Customers`. Preview reports the cell address and offsets. For a position-only rule that covers every populated cell in the range, use `mode="all_cells"` with the default openpyxl engine. In PII mode, identical identifiers detected in scope may also be masked elsewhere in the workbook.

The application database stores rules and their revisions. Keep the result's `keyset_id` with the masked output and retain the corresponding keyset for restoration. Restoration uses that keyset after the app edits a rule. Validate regex syntax and limit execution time for patterns supplied by users.

### Review text before veiling

Call `analyze_text` to get candidates without a keyset, then approve the exact ranges. An approval veils the candidates by default. Use `keep` to retain individual occurrences and `add` to cover missing ranges. Call `apply_text_review` when VeilKit manages the keyset and restoration.

```python
from veilkit import PiiMatch, analyze_text, apply_text_review, approve_text_review, unveil

source = "🙂 demo@example.org / demo@example.org / Example Office"
revision = "text-review-v1"
plan = analyze_text(source, policy_version=revision)
second = plan.candidates[1]
office = source.index("Example Office")
approval = approve_text_review(
    source, plan, policy_version=revision,
    keep=[(second.start, second.end)],
    add=[PiiMatch(office, len(source), "ORG")],
)
masked = apply_text_review(source, approval, store, policy_version=revision)
assert masked.keyset_id is not None
assert unveil(masked.text, masked.keyset_id, store) == source
```

Each returned span includes its original range, output range, kind, `sources`, `decision`, and key-mode `ordinal` where applicable. Both sets of offsets are half-open Python string indices. Convert each range against its own string for UTF-16 consumers. The result uses `keyset_id=None` when there are no replacements, including when every candidate is kept.

The `sources` tuple records contributions from `builtin` detection, the caller's `custom` detector, `whole` mode, or a `manual` addition. Overlapping detections use the existing detection merge rules. Keep ranges must exactly match candidates. Manual additions must be disjoint from all candidates and each other. Adjacent ranges are allowed. The default `mode="pii"` protects existing Veilkit tokens. `mode="all"` covers the entire nonempty input, including prior tokens.

Keep the plan and approval in the local process. Pass the current application policy revision through analysis, approval, and application or projection. Update it when detection configuration, dictionaries, or models change. Changed text, a stale policy revision, conflicting ranges, or a missing approval fails before keyset writes. Applying uses the approved ranges without detecting again. Use the chosen `token_mode` for restoration. In key mode, retain the earlier keyset IDs when reviewing already-veiled text.

#### Project with your own replacements

`project_text_review` is unreleased. It is available from a `develop` checkout and the next canary prerelease. Use it when the application supplies replacements or manages its own tokens.

```python
from veilkit import project_text_review

projection = project_text_review(
    source,
    approval,
    policy_version=revision,
    replace=lambda original, candidate: f"[{candidate.kind}]",
)
assert projection.text == "🙂 [EMAIL] / demo@example.org / [ORG]"
```

`replace(original, candidate)` receives the original substring and its `TextReviewCandidate` once per veiled occurrence in source order. Return a string, including an empty string to delete that range. Kept ranges and untouched text pass through. `TextReviewProjection` contains `text` and `spans` with the same source and output coordinate contract. Every span has `ordinal=None`.

Projection rechecks the original text, policy revision, plan format, and approval integrity before calling `replace`. It raises `TextReviewValidationError` (a `ValueError`) for failed validation, including an empty or non-string `policy_version`. It raises `TypeError` for an invalid `text`, `approval`, or `replace` argument or a replacement that returns a non-string. Exceptions raised by `replace` propagate unchanged. VeilKit uses the callback's strings regardless of the plan's `token_mode` and processes the projection in memory without keyset or temporary-file writes. The caller owns any persistence or restoration and any callback side effects.

To migrate an adapter that issues its own tokens, pass its token issuer as `replace` and use `projection.text` as the result. If the adapter assembles output from several segments, use each veiled span's output offsets to recover the exact replacement from `projection.text`.

## Formats and options

| Format | Install | Scope |
| --- | --- | --- |
| XLSX | `[xlsx]` | Scoped cell editing. A native wheel adds `engine="umya"` and `veilkit.documents.xlsx_bulk` for values-only export. |
| DOCX | `[docx]` | Text in supported paragraphs, tables, headers and footers. |
| PPTX | `[pptx]` | Editable slide, table and speaker-note text. |
| HWPX | `[hwpx]` | Native OWPML section text and stale preview cleanup. |
| PDF | `[pdf]` | Detected text on supported digital pages or explicit regions on any supported page. Output is image-only. |
| CSV and Markdown | Native format wheel | Scoped CSV fields and literal CommonMark prose. |
| Image | `[image]` | Explicit pixel regions with reversible veiling or permanent redaction. |

Korean grammar repair also uses Kiwi. PDF and image OCR can return candidate regions for review. Binary HWP is unsupported. [Native XLSX build](native/xlsx/README.md) · [Native CSV, Markdown and PNG build](native/formats/README.md)

Import a format adapter from `veilkit.documents`. For DOCX, call `docx.veil(path.read_bytes(), store)`, write `result.data`, and retain `result.keyset_id`. Call `docx.unveil(result.data, result.keyset_id, store)` with the same store. Existing imports such as `from veilkit import docx` continue to work.

Pass the same `policy` to the text, DOCX, HWPX, CSV, Markdown, XLSX, and XLSX bulk adapters in `mode="pii"`. To veil content independently of detection, use `mode="all"`. For plain text `detect` reports an `ALL` span and `veil` masks the entire nonempty string. DOCX and HWPX veil text groups bounded by document controls. Markdown veils literal prose and keeps markup, punctuation, symbols, and spacing at text boundaries. CSV and XLSX veil whole fields or text cells in scope. Restore with the result and its keyset.

For PowerPoint, import `pptx` from `veilkit.documents` and use `pptx.veil(data, store)` and `pptx.unveil(result.data, result.keyset_id, store)` in key mode. Text split across formatting runs is matched within a paragraph. Embedded pictures retain their original bytes. Presentations containing Office Math equations, charts, SmartArt or other non-table graphic frames raise `ValueError`. Links, comments and descriptive metadata can still contain sensitive information. Package thumbnails and cached title lists are removed.

Markdown policies require the current native formats wheel to detect through inline emphasis. [Native build instructions](native/formats/README.md)

### Repeated originals in Office documents

DOCX, HWPX and XLSX masking now uses a document-wide set of originals by default. If a detector finds `정하늘` in one paragraph, a later or earlier `결재 정하늘` receives the same token. The writer checks repetitions in text runs, Word comments and notes, HWPX section text, worksheet cells and shared strings, supported text properties and user attributes. HWPX previews are removed. In XLSX, sheet, row, column and header settings control initial detection. A detected identity can therefore also be masked in a header or on an unselected sheet. Whole-unit and typed-cell selection (`all`, `all_cells`) and generic `NUMBER` selection stay local to their original scope. Numeric identifiers detected by a PII rule or explicitly identified by a custom detector still propagate. The serialized candidate is checked before any keyset is saved. Residue in inspected text, including an identifying value in a recognized formula, numeric cell or external relationship target, raises `ValueError`.

Applications with their own token format can build one matcher after collecting the document's detected values. Pass each logical text unit in its original form. `spans` reports recognized matches. Use `residues` during replacement to cover Korean names joined to titles, words or identifiers, then inspect the plain gaps between validated tokens in the serialized copy. Locations are half-open Python string offsets in the supplied unit.

```python
from veilkit import KnownValueMatcher, ValueNormalization

matcher = KnownValueMatcher(["정하늘"], normalization=ValueNormalization())
text = "결재 정\u200b하늘"
assert matcher.spans(text) == ((3, 7),)
assert matcher.residues(text) == ((3, 7),)
matcher.reject_residue("결재 [PERSON_1]")
```

Matching folds case and Unicode compatibility forms, skips default-ignorable code points and accepts extra code points through `ValueNormalization(ignored_characters=...)`. Whitespace runs compare as one space. For a two-syllable Korean value, `spans` requires a left word boundary and either a right boundary or a recognized ending such as `김수님께서`. `residues` flags the complete two-syllable value anywhere, including in `팀장김구`, `故김구` or `김구1` when `김구` is known. Office masking uses these ranges for every detected category. A detected `이사` also masks the matching syllables in ordinary words such as `이사회` and `상임이사`. Values of three or more Korean syllables can match within longer strings. Latin names and short originals such as `Li` match on word boundaries. An exact standalone repetition is replaced and verified by the same rule. Numeric matches respect existing number boundaries. Distinct spellings that normalize to the same key receive individually restorable tokens. Ambiguous words can be masked throughout a document once detected.

When document-wide repeat masking runs, automatic mail links and HTTP(S) links use URI-escaped copies of the same tokens as document text. Masking covers the mailbox, path, query and fragment, including literal URI spellings, up to four layers of percent escapes and Unicode spellings of punycode labels. The adapter checks percent-encoded bytes as UTF-8, CP949 (including EUC-KR), Latin-1 and Windows-1252. It checks each link with `+` treated as a literal plus and as a space. A supported link with no known value keeps its original spelling. A sequence that requires Latin-1 or Windows-1252 fallback is rejected if it contains control characters other than tab or line breaks. The adapter also raises `ValueError` before saving a keyset for percent-encoded NUL, legacy `%uXXXX` escapes, deeper encoding, invalid punycode, ambiguous overlaps or cuts inside an encoded label or escape. An intact relationship in the same part restores the original spelling of its target, including the original percent-encoded bytes. The keyset stores the replaced spellings and a digest of the masked target. A changed target or relationship ID leaves that link's tokens in place. A known value in an unsupported scheme or in the HTTP(S) authority causes a link-specific error.

Names percent-encoded in unsupported character sets such as Shift_JIS, GBK, Big5, KOI8-R or ISO-8859 variants other than Latin-1 can remain in links without a warning, even when the name was detected in the document. In the reviewed examples, the ISO-8859-7 link began passing through after the Western decoders were added. The other unsupported examples already passed through.

Existing keysets keep their storage format. Use the updated adapters to restore new tokens in comments, notes and properties. Preview continues to report initial detections. This behavior applies to `docx`, `hwpx` and `xlsx` (including its umya engine). The separate XLSX bulk exporter and PPTX adapter use their own masking contracts. Directly embedded chart workbooks with an `.xlsx` member under `embeddings/` receive a one-level residue check on their supported workbook text and external relationship targets. A surviving known value there causes rejection. Embedded chart workbooks can still contain new identities that were never detected in the parent, as well as unsupported text. Embedded `.xlsm` and `.docx` files, OLE objects, deeper embedded packages, arbitrary binary parts, preview images and extension schemas can retain plaintext after verification. [Adapter coverage and regression measurements](benchmarks/office_repeats/README.ko.md)

### Preview editable document matches

`docx.preview(data)`, `hwpx.preview(data)`, and `xlsx.preview(data)` use the format's text reader and support the same detection options as `veil(..., mode="pii")`. They return `TextMatch(part, unit, start, end, kind)` records with half-open Python string offsets within the reported unit. Preview leaves file output and keyset creation to `veil`. Use fixed categories in custom detectors because previews report the detector's `kind` value.

DOCX uses `body`, `header:N` or `footer:N` parts, where `N` counts header or footer parts from 1 in package order. It is not the `headerN.xml` file number or a section's header type. HWPX reports the section member path. In both formats, a unit like `p2.1` means the first editable text group in the second paragraph of that part. XLSX uses the default openpyxl reader, reports the one-based sheet position (`sheet:1`) and cell address (`A2`), and accepts the same sheet, row, column and header selection as the default writer.

### Redact a PDF

Install `./packages/veilkit[pdf,encryption]` and import `pdf` from `veilkit.documents`. Call `pdf.page_kinds(data)` for one `"text"` or `"no-text"` classification per page. Use `pdf.redact(data)` for text detection with an optional `policy` or `detector`. Automatic mode requires supported text-only page content. It can call a custom detector again after removing matched text objects. Use explicit regions for scans and pages with images, vector graphics, marked content, or unsupported fonts. For example, pass `regions=[pdf.Region(0, 40, 80, 240, 105)]`. Regions use zero-based page numbers and displayed page coordinates in PDF units (normally points), measured from the top left.

`pdf.redact` returns a fresh image-only PDF at a scale of two pixels per page unit (normally 144 DPI). It drops searchable text, source metadata, interactive forms, annotations, and attachments. Automatic mode relies on extracted text matching what the page shows. Use explicit regions when a font's Unicode mapping differs from the visible glyphs or the layout splits identifiers in the extracted text. Automatic mode removes entire matched PDF text objects before rendering, so nearby public text can also disappear when it shares the same object. Review the masked pages before sharing.

`pdf.veil(data, store, ...)` produces the same protected artifact and saves the complete original to a store that permits file snapshots. Call `pdf.unveil(result.data, result.keyset_id, store)` to recover the exact original. Encrypted PDFs are unsupported. Input and output are limited to 16 MiB each, with additional page, text, and raster limits.

### Review OCR regions

Install `[image]` for image OCR and `[pdf,image]` for PDF OCR. With Tesseract and the selected language data on the machine, call `pdf.preview_ocr(data, recognizer=ocr.Tesseract())` or `image.preview_ocr(data, recognizer=ocr.Tesseract())`. Import `ocr` from `veilkit`. For Korean forms, install both language models and select `ocr.Tesseract(languages="eng+kor")`. Pass `policy=DetectionPolicy(languages=("ko",))` to look for labeled Korean fields. For fields spread across a form, try `page_segmentation=11` on the recognizer and review the resulting regions. A custom recognizer can accept a normalized PNG and yield `ocr.Word` values in reading order.

Each result contains the kind, a region and optional confidence on a 0–1 scale. Custom detectors should use fixed categories for `kind`. PDF regions use displayed page units and zero-based page numbers. Image regions use orientation-corrected pixels. After reviewing the regions, pass the selected ones to `redact` or `veil` for the same source bytes. PDF `pages` selects pages for OCR. PDF output still processes the entire file under the document limits. An empty list of matches can also mean OCR missed the text. PDF preview adds four rendered pixels of padding by default. Increase `padding` for fuzzy edges or reduce it when labels sit close to values. Image preview adds two pixels by default. For images, pass `padding=0` to `redact` or `veil` to apply the reviewed bounds as-is.

### Veil XLSX data rows

```python
from veilkit.documents import xlsx

masked = xlsx.veil(source_xlsx, store, mode="all_cells", header_rows=1)
restored = xlsx.unveil(masked.data, masked.keyset_id, store)
```

With the default openpyxl engine, `mode="all_cells"` veils every populated cell below the headers, including numbers, dates, booleans, errors, and formulas. Set `header_rows=0` and omit `sheet`, `rows`, and `columns` to include the first row and every worksheet. `unveil` restores the value and its cell type from each complete token. Where needed, it adjusts the number format to preserve the restored type. Review comments, links, validation dropdowns, chart caches, and other workbook metadata separately before sharing.

`mode="all"` covers whole text cells. In detection mode, `numbers=True` also veils numeric cells with openpyxl when the policy includes the `NUMBER` category. The optional umya and bulk engines apply detection options to text cells.

### Veil and restore an image

Install `veilkit[image,encryption]` and use an encrypted store as in the quickstart. Supply the source image bytes and bounding boxes you want to cover.

```python
from veilkit import image

regions = [image.Region(left=20, top=30, right=120, bottom=60)]
masked = image.veil(source_image, store, regions=regions)
assert image.unveil(masked.data, masked.keyset_id, store) == source_image
```

`image.parse(source_image)` returns an oriented RGB image for choosing coordinates. Bounds use a top-left origin and exclude the right and bottom pixels. Veiling adds two pixels of padding by default. PNG, JPEG, and WebP inputs are limited to one frame, 16 MiB, and 20 megapixels. The optional Rust pixel engine supports single-frame, 8-bit RGB and RGBA PNGs. [Pillow orientation operation](https://pillow.readthedocs.io/en/stable/reference/ImageOps.html#PIL.ImageOps.exif_transpose) · [Native format build](native/formats/README.md)

`image.veil` returns a fresh PNG. With `restore_mode="original"` (the default), it saves the complete source file, including its metadata, for byte-exact recovery. With `restore_mode="pixels"`, it saves the covered pixel colors and their positions, including padding, and `image.unveil` produces a normalized RGB PNG. Both modes use the exact masked PNG bytes and the keyset ID for restoration. Use `image.redact` for a permanent mask that only returns a PNG.

## Performance

See the [performance report](PERFORMANCE.md) for macOS P95 latency, CPU-only memory measurements, and the workloads behind them.

## Develop

```sh
uv run --locked --package veilkit --all-extras python scripts/test_python.py
uv build --package veilkit
```

The test command installs the locked development dependencies, including Kiwi, NLTK, and the independent PowerPoint reader. The first run downloads a pinned English POS model, verifies its SHA-256, and caches it in the active Python environment. For native adapter tests, build the [format](native/formats/README.md) and [XLSX](native/xlsx/README.md) wheels and install them in the same environment with `uv pip install` before rerunning the tests.

The synthetic privacy corpus uses 500 cases by default, covering every value variant and text context for each detection scenario. Set `VEILKIT_FULL_CORPUS=1` to run all 10,000 combinations through detection and the available encrypted round-trip tests. The Linux release job enables this setting with the built distributions installed and asserts a minimum of 10,000 cases.

The [synthetic English and Korean test set](packages/veilkit/tests/fixtures/detection_policy.json) records text, policy options, and expected spans. It covers regional formats, label and level selection, invalid identifiers, and preservation of ordinary values. The tests verify the exact veil and unveil round trip for each case. Cases marked `requires_models` use the installed English and Korean taggers.

Run `uv run --locked --package veilkit --all-extras python scripts/review_pdf_corpus.py experiments/pdf-corpus` to generate and verify 50 text PDFs and 50 image-only PDFs.

With Tesseract installed, run `uv run --locked --package veilkit --all-extras python scripts/review_ocr_corpus.py experiments/pdf-corpus --output experiments/pdf-corpus/ocr-review.json` to measure remaining sensitive pixels and changes to public text across the 50 image-only samples.

### Code layout

| Area | Where to start |
| --- | --- |
| Document parsers | [`veilkit.documents`](packages/veilkit/src/veilkit/documents) contains CSV, DOCX, HWPX, Markdown, and XLSX adapters. Each parses and rewrites its format by applying text edits. XLSX package checks live in [`_xlsx_validation.py`](packages/veilkit/src/veilkit/documents/_xlsx_validation.py). |
| Masking | [`veilkit.masking`](packages/veilkit/src/veilkit/masking.py) detects spans, assigns tokens, and saves originals. [Image masking](packages/veilkit/src/veilkit/image/masking.py) applies pixel regions. |
| Text and document restoration | [`veilkit.restoration`](packages/veilkit/src/veilkit/restoration.py) resolves scoped tokens against the keyset. The store handles keyset authentication and decryption through [`_keyset_crypto.py`](packages/veilkit/src/veilkit/_keyset_crypto.py). |
| Image parsing | [`veilkit.image.parsing`](packages/veilkit/src/veilkit/image/parsing.py) decodes and normalizes pixels and defines region coordinates. |
| Image restoration | [`veilkit.image.restoration`](packages/veilkit/src/veilkit/image/restoration.py) matches the veiled PNG to its keyset and restores the source file or covered pixels. |
| Local keysets | [`veilkit.keyset_session`](packages/veilkit/src/veilkit/keyset_session.py) manages task lifetime and access. [`_memory_keysets.py`](packages/veilkit/src/veilkit/_memory_keysets.py) keeps authenticated ciphertext in memory. |

The optional Rust implementations are in [`native/formats/src`](native/formats/src) for CSV, Markdown, and PNG and [`native/xlsx/src`](native/xlsx/src) for XLSX.

## Releases

Build and release instructions for GitHub, TestPyPI and PyPI are in the [release guide](RELEASING.md).

## License

Veilkit is [MIT licensed](LICENSE). Optional Python dependencies are installed separately under their own terms. The native wheels include notices for their Rust dependencies. [Third-party licenses](THIRD_PARTY_NOTICES.md)
