# Veilkit guide

[English](GUIDE.md) | [한국어](GUIDE.ko.md) · [README](README.md)

Detailed options and behavior. Start with the [README](README.md) for installation and the quickstart.

## Keysets

SQLite keysets use AES-256-GCM by default. Install `[encryption]` and supply a 32-byte random key. For later restoration, retain the masked text, keyset ID, and database. Keep the key separately in an OS keychain or secrets manager.

`SQLiteKeysetStore(path, plaintext=True)` explicitly opts into plaintext. Keyset stores written by veilkit 0.3 or earlier cannot be opened by 0.4. Opening one raises `ValueError` and leaves its keysets unchanged.

To rotate the key, encrypt a plaintext store, or move keysets between SQLite and RocksDB, open both 0.4 stores and call `copy_keysets(source, destination)`, for example `copy_keysets(SQLiteKeysetStore(old_path, key=old_key), SQLiteKeysetStore(new_path, key=new_key))`. The destination must be empty. The copy is all or nothing, keeps every token restorable, skips expired keysets, and returns the number copied. Copying an encrypted store into a plaintext one requires `allow_plaintext=True`.

`[rocksdb]` adds an encrypted, single-instance-per-directory backend. Use `unveil_with_spans` for offsets and `veilkit.prose.ProsePolisher` for optional grammar repair in rewritten prose.

`unveil_with_spans(...).report.unrestored` lists the tokens that restoration left in the text, with offsets in the restored string and a reason: `missing` for a token this keyset cannot restore as text, `other_keyset` for a token from another keyset, and `malformed` for a damaged token. The report never contains original values. `report.complete` is true when nothing was left. Version 0.4 removed the 0.3 names `detect_pii`, `pseudonymize`, `restore`, `restore_with_spans`, `PiiMatch`, `DetectionPolicy`, `PII_KINDS`, and `PseudonymizedText`/`PseudonymizedFile`, as well as `mode="pii"`.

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

Length mode supports `unveil_with_spans` and the CSV, DOCX, ENV, HWPX, JSON/JSONL, Markdown, PPTX, XLSX, and XLSX bulk adapters. For documents, it saves the entire original file, including metadata, in the keyset and restores it byte for byte. For non-text XLSX cells, it counts characters in the parsed value's string representation or formula.

Markdown rejects a mask that would change the CommonMark structure. For example, a run of `X` characters can match an existing reference label and create a link. Key mode can handle that case and supports optional prose repair. Images use the pixel-region API below.

## LLM text requests

Use `veilkit.llm.ConversationVeil` and `veil_request` for text-based Anthropic Messages, OpenAI Responses, and Chat Completions. One conversation reuses tokens across turns and can restore them from streamed text with `StreamUnveiler`. `ConversationVeil()` applies the universal rules; pass `ConversationVeil(policy=Policy.kr())` or another policy to add regional formats.

Run `python -m veilkit.gateway --help` to configure a loopback gateway. It forwards the client's authentication and masks text based on VeilKit's detection policy. The gateway applies the universal rules unless `--regions KR,US` or `Gateway(..., policy=Policy.kr())` adds regions. By default it replaces image, PDF, file and audio blocks with a text notice such as `[VeilKit: image omitted]`, so the model knows an attachment was left out. `--attachments reject` refuses those requests, as earlier releases did. `--attachments mask` needs the `image` and `pdf` extras and runs Tesseract OCR on inline PNG, JPEG, WebP and PDF data, covers the values VeilKit would mask in text, and sends a new PNG or image-only PDF. It omits attachments that it cannot check, or when masking fails. `veil_request` takes the same choice as `attachments=` and an OCR `recognizer=`. It accepts what Claude Code adds during tool use: `caller` set to `{"type": "direct"}`, `tool_addition` and `tool_removal` blocks in their exact shapes, `tool_reference` results from tool search, and the Anthropic web search tool with the results that the upstream issued in the same conversation. Claude Code defaults to display restoration and uses its local hook, which also restores a token split across display batches. The OpenAI default is `tools`: the model's text keeps tokens and function call arguments come back restored, so Codex runs local tools with the original values; `--mode none` keeps tokens everywhere and `--mode full` also restores text.

`ConversationVeil(numeric_mode="preserve_type", numeric_keys=("amount", "*_id"))` and `--numeric-args preserve_type --numeric-keys amount,*_id` send sensitive numbers in tool-call data, and numbers under matching keys, as conversation-scoped synthetic numbers of the same type, sign, digit count and decimal places instead of failing the request. They are restored only as JSON numbers in tool-call inputs, never in text. Arithmetic on synthetic numbers and numbers the model copies into strings, such as shell commands, are not restored, so use this mode for tools that take JSON numeric arguments. Known values repeat in later conversation text for the kinds in `repeat_kinds`; the default leaves out `veilkit.llm.CONTEXTUAL_KINDS` such as `CURRENCY` and `DATE`. The gateway also accepts `--packs`, `--glossary PATH` (`term` or `term<TAB>KIND` per line), `--allow PATH`, `--token-mode semantic` and `--repeat-kinds EMAIL,DATE` (or `none`). A value restored from its token is masked again in later request text, whatever its kind, if the client sends it back. `ConversationVeil.restore_with_report(text)` reports the conversation's tokens left unrestored, and synthetic numbers left in the text as `synthetic_number`, without original values. The API-key example and synthetic gateway fixtures are included. Existing subscription login compatibility requires a live client check. [Claude Code](integrations/claude-code/README.md) · [Codex](integrations/codex/README.md)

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

Calls without a policy and `Policy()` apply the universal rules: email, IPv4 and IPv6 addresses, MAC addresses, Luhn-valid card numbers that start with 2–6 or 9, EU, EEA and UK IBANs, phone numbers written with a `+` country code, account numbers that follow a cue such as `account`, `acct`, or `계좌` within 24 characters, passport numbers in the Korean `M12345678` form after `passport` or `여권`, and English and Korean form labels. Other passport numbers need a label such as `Passport:`. Add a region for its national identifiers and local phone formats with `Policy.kr()`, `Policy.us()`, `Policy.uk()`, `Policy.eu()`, `Policy.ca()`, `Policy.au()`, or `Policy.for_regions("KR", "US")`. Each preset accepts the other `Policy` options, such as `Policy.kr(korean_prose=True)`.

The `KR` rules include `070` internet numbers and hyphenated `15xx`, `16xx`, and `18xx` national service numbers. [Korean detection measurements](PERFORMANCE.md#korean-phone-and-financial-detection)

```python
from veilkit import Policy, detect, unveil, veil

policy = Policy.for_regions(
    "KR", "EU", "US", "UK", "CA", "AU",
    languages=("en", "ko"),
    word_level="low",
)
text = "Name: Avery Example; 생년월일: 2000-02-29; Amount: 42.50"
matches = detect(text, policy=policy)
masked = veil(text, store, policy=policy)
assert unveil(masked.text, masked.keyset_id, store) == text
```

- `regions` adds regional rules to the universal rules and defaults to none. `languages` selects the form labels, the word rules, and Korean contact labels around email addresses, and defaults to English and Korean. For example, `Policy.eu(languages=("ko",))` applies EU identifier rules and recognizes Korean field labels. `korean_prose` and `korean_finance` need the `KR` region, and `korean_prose` also needs the `ko` language. A policy that enables them without these raises `ValueError`.
- `kinds` selects the categories to detect. `BUILTIN_KINDS` lists the categories of the built-in detectors. A custom detector can add its own names, such as `PROJECT_CODE`: uppercase ASCII letters, digits, and underscores that start with a letter, up to 64 characters. VeilKit checks only the format, so a misspelled built-in name such as `EMIAL` matches nothing; compare your selection with `BUILTIN_KINDS` and your detector's kinds. For example, `kinds={"NAME", "ADDRESS", "DATE_OF_BIRTH"}` masks those categories, and an empty collection yields no matches in detection mode.
- `builtins=False` turns off every built-in detector. Only `dictionary=` and `detector=` matches remain. Such a policy rejects options that need a built-in detector (`word_level`, `numbers`, `korean_prose`, `korean_finance`, `sensitive_fields=True`, and nonempty `packs`), and `detect` rejects `nouns=True` or `numbers=True` with it.
- `priority=("PROJECT_CODE", "EMAIL")` decides the kind of overlapping matches. A listed kind wins over every unlisted kind, and an earlier entry wins over a later one. Unlisted kinds keep the built-in order. Overlapping matches still merge into one masked range. In the built-in order, a value after a form label such as `사번:` or `Account number:`, and an account number with an attached Korean bank name or account label, keep their kind when a format-only rule matches the same digits, such as a US Social Security number or a Korean registration number. A US bank name or an English routing cue such as `sort code` changes the kind only for national ID formats: a phone-shaped number after it stays `PHONE` and is still masked. A number right after `account` or `acct` is `ACCOUNT`. A valid card number ranks with these labeled values, so it stays `CARD` after a form label such as `Account number` or next to a bank name. When the card is merged with a match of a kind ranked above cards (a resident registration number, business registration number or national ID format that the policy detects, an IBAN, or an email address or `Email` field), the card number gives way: a form-label value or attached account number in the merged range decides the kind, otherwise that stronger kind does. With `Policy.kr()`, `Account number: 9001011234563` is `ACCOUNT` and `9001011234563` alone is `RRN`.
- `numbers=True` in either the policy or the call adds numbers written with Unicode decimal digits, including signed values, grouped decimals, and exponent notation. The default preserves ordinary quantities for analysis.
- `packs` opts into built-in non-PII detection packs (`PACK_NAMES = ("secrets", "business_finance", "url", "date", "code")`, default `()`). For example, `Policy(packs=("secrets", "business_finance"))` detects API keys, JWTs, PEM private keys, credential URLs, currencies, percentages, fiscal periods, and contract IDs alongside universal rules; `packs` cannot be combined with `builtins=False`.
- Structured and tabular extensions: use `veilkit.json` (JSON/JSONL with subtree-matching `include_paths`/`exclude_paths`, quoted keys such as `$["a.b"]`, and `numeric_mode="preserve_type"`) and `veilkit.env` (`.env` with `include_keys`/`exclude_keys`). `veilkit.csv` supports custom `delimiter`, `preview()`, header column names, non-contiguous `rows`/`columns`, and `column_policies`. `veilkit.xlsx` (`engine="openpyxl"`) adds header column names, non-contiguous `rows`/`columns`, explicit `cells` (including `$B$2` and `Sheet!A2`), `column_policies`, and sheet-scoped opt-in `mask_charts=True`. In both CSV and XLSX, a 2-tuple `(start, end)` selects an inclusive 1-based range while a list/set (e.g. `[1, 3]`) selects discrete 1-based indices. JSON and `.env` values are detected together with their field name, so label rules such as `password=` in the `secrets` pack or `SSN:` apply, and only the value is replaced. `veilkit.json` replaces only the literals it changes, so layout and number spellings stay byte-identical after `unveil`. With the default `numeric_mode="token"`, a number that detection matches, or every selected number with `mode="all"`, becomes a string token that `unveil` turns back into the original number; a shared `VeilSession` rejects such numbers. `veilkit.markdown` adds opt-in `code_blocks`, `inline_code`, `links`, `tables`, and `frontmatter` flags (all default `False`; single-shot keysets auto-restore recorded surfaces on `unveil`, while shared `VeilSession` callers pass matching surface flags explicitly).
- Supply `dictionary=DictionaryMatcher([...])` for known names, addresses, and organization-specific identifiers. Install `veilkit[dictionary]`. The existing `nouns=True` option adds Korean nouns.

### Korean prose candidates

Use `detect(text, policy=Policy.kr(korean_prose=True))` to propose `NAME`, `ORG`, and `ADDRESS` spans for human review in Korean notices and meeting minutes. The option defaults to `False` and needs the `KR` region and the `ko` language. It uses local rules for common three-syllable names in specific contexts, contiguous organization names with recognized suffixes, and numbered Korean addresses with administrative clues. It requires no model or extra package.

The candidates use half-open offsets into the original Python string and stop at existing Veilkit tokens. Established field and identifier rules take precedence over overlapping proposals. Caller-supplied detectors keep the existing merge behavior. Use manual review for ambiguous names, institutions, and addresses. [Synthetic evaluation and reproduction](benchmarks/ko_prose/README.ko.md)

### Word levels

| `word_level` | Additional text that is veiled |
| --- | --- |
| `none` | No additional word-based spans |
| `low` | Names in supported forms of address and introductions, such as `Dr. Avery Example` or `예시봄 씨` |
| `medium` | The low level plus proper nouns tagged by the relevant local analyzer |
| `high` | The medium level plus common nouns and Korean dependent nouns |
| `xhigh` | All matched Latin-script and Hangul words in the selected languages |

`medium` and `high` use local part-of-speech analysis for the selected languages. For Korean, install `veilkit[ko]`. For English, install `veilkit[en]` and provision the model with `python -m nltk.downloader averaged_perceptron_tagger_eng`. Detection uses the installed models locally. Model tags depend on the surrounding text. For AI calculation and summarization, start with structured fields or `low` and enable broader word and number masking where the application needs it. [Kiwi documentation](https://bab2min.github.io/kiwipiepy/) · [NLTK tagging documentation](https://www.nltk.org/api/nltk.tag.html)

### Identifier and field coverage

| Region | Selected formats |
| --- | --- |
| Universal, always on | Email, IPv4, IPv6, MAC, Luhn-valid cards that start with 2–6 or 9, EU, EEA and UK IBAN lengths and checksums, phone numbers with a `+` country code, cue-based account and passport numbers, form labels, and labeled national IDs such as `주민등록번호:`, `사업자등록번호:`, `SSN:`, `NINO:`, `NHS number:`, `SIN:`, `TFN:`, `PPSN:`, `DNI:`, and `NIE:` with valid formats, also when other text follows the first ID in the value |
| `KR` | Korean phone, resident registration, and business registration numbers, and Korean bank and card issuer context |
| `EU` | Supported European phone formats and Spanish DNI and NIE checksums |
| `US` | Social Security numbers, North American phone numbers, and US bank and credit union names |
| `UK` | UK phones and postcodes and National Insurance numbers |
| `CA` | Canadian postcodes and North American phones |
| `AU` | Australian phones |

A number with a `+` country code ends at the last group of digits that keeps 10 to 15 digits, and not inside a following decimal such as `42.50`. A following group of digits separated by a space can join the masked number, even with some regional phone formats. Separate phone numbers from nearby quantities with a field separator such as `;`.

With `KR`, Korean bank and card issuer names can supply context on either side of a number. A strong bank cue or an explicit account label enables space-separated account numbers. An adjacent issuer name shares the masked span with the number, while Korean particles stay visible. With `KR`, a 16-digit number that fails Luhn is recognized as a card only beside a strong card cue. The same applies to a Luhn-valid number that does not start with 2–6 or 9, the first digits that card networks use, such as a 13-digit millisecond timestamp. Without `KR`, neither kind of number is a card. [KDPII baseline and evaluation](benchmarks/kdpii/README.ko.md)

Use `Policy.kr(korean_finance=True)` to enable the expanded account and card rules in text and document masking. They use number groups, nearby issuers and payment networks, and preserve explicit account fields. An explicit expiration date or quantity can stay visible when it follows a complete card number and the combined digits fail Luhn. The option defaults to `False` and uses built-in rules with no extra dependencies. [Public API accuracy and timing](PERFORMANCE.md#korean-phone-and-financial-detection)

Select `US` to use US bank and credit union names for account detection. `UK`, `EU`, `CA`, and `AU` use common account and routing cues such as `sort code`, `BSB`, and `transit number`. English cues apply only to the selected regions. Names that read as ordinary words, such as initials or credit union names without an institution word, support an account number only together with an attached account or institution cue. [Lexicon sources and rebuild](scripts/lexicons/README.md)

English and Korean form labels cover names, addresses, birth dates and places, account and personal IDs, locations, and online identifiers such as cookies and device IDs. Label values extend to the next field or record separator, so commas inside a postal address stay with that value. Add field separators between phone numbers and nearby quantities, and apply whole-value veiling to selected fields after parsing when the output needs to remain serialized JSON.

The EU policy also enables labeled health, genetic and biometric data, racial or ethnic origin, political opinions, religious or philosophical beliefs, union membership, sex life, sexual orientation, and criminal records. Set `sensitive_fields=True` for other regions or `False` to disable those label rules. GDPR considers whether a person can be identified directly or indirectly, including through other data. Reversible pseudonymization retains that ability through the keyset. [GDPR Articles 4, 9 and 10 and Recital 30](https://eur-lex.europa.eu/eli/reg/2016/679/oj/eng/) · [European Commission guidance](https://commission.europa.eu/law/law-topic/data-protection/data-protection-explained_en)

Detection covers the documented formats and labels. For sensitive narrative, application-specific identifiers, or structured fields whose values have no labels, supply a dictionary or veil the relevant content in full. [NIST guidance on identifying personal information](https://csrc.nist.gov/pubs/sp/800/122/final)

The default email rule recognizes a subset of dotted Unicode mailboxes without a DNS lookup. IPv6 detection preserves brackets, ports and CIDR suffixes outside the address span and includes valid zone IDs in it. Use brackets around an isolated `::` or delimit addresses from adjacent prose.

Install `[phone]` and pass `detector=PhoneMatcher("GB")` to add national formats for that region and explicit international numbers. `PhoneMatcher()` adds international numbers that start with `+`. Existing rules still apply. The separate libphonenumber qualification passed the UK geographic subset. It rejected the Ofcom drama mobile block. [Detection measurements](PERFORMANCE.md#international-detection)

Pass an optional callable yielding `Match(start, end, kind)` to `detect`, `veil`, or a text-based document adapter as `detector=`. It receives the original text unit, using half-open Python string offsets. A policy's explicit `kinds` also filters callback results. An overlapping match merges with the existing detections, and the policy's `priority` decides the merged kind. A callback span that crosses a stored token boundary raises `ValueError`.

### Load masking rules from your application database

Store the regex source and XLSX scope per user, organization, or template. Load the rule for the authorized scope and compile the pattern once before passing a detector to VeilKit. This example assumes that the application has already loaded `rule`, validated it, and opened a VeilKit keyset store.

```python
import re

from veilkit import Match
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
            yield Match(match.start(), match.end(), "CUSTOM")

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
from veilkit import Match, analyze_text, apply_text_review, approve_text_review, unveil

source = "🙂 demo@example.org / demo@example.org / Example Office"
revision = "text-review-v1"
plan = analyze_text(source, policy_version=revision)
second = plan.candidates[1]
office = source.index("Example Office")
approval = approve_text_review(
    source, plan, policy_version=revision,
    keep=[(second.start, second.end)],
    add=[Match(office, len(source), "ORG")],
)
masked = apply_text_review(source, approval, store, policy_version=revision)
assert masked.keyset_id is not None
assert unveil(masked.text, masked.keyset_id, store) == source
```

Each returned span includes its original range, output range, kind, `sources`, `decision`, and key-mode `ordinal` where applicable. Both sets of offsets are half-open Python string indices. Convert each range against its own string for UTF-16 consumers. The result uses `keyset_id=None` when there are no replacements, including when every candidate is kept.

The `sources` tuple records contributions from `builtin` detection, the caller's `custom` detector, `whole` mode, or a `manual` addition. Overlapping detections use the existing detection merge rules. Keep ranges must exactly match candidates. Manual additions may overlap kept candidates, so keeping a candidate and adding a wider or shifted range adjusts its boundary. The ranges that will be veiled, which are manual additions and candidates that are not kept, must be disjoint. Adjacent ranges are allowed. A kept candidate under a manual addition reports the output range of the token that replaced it. The default `mode="detect"` protects existing Veilkit tokens. `mode="all"` covers the entire nonempty input, including prior tokens.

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

### Review documents with a JSON plan

`veilkit.review.analyze`, `approve`, and `apply` keep the review between two processes, such as a command line run and a review screen. The plan and approval serialize to JSON with candidate IDs, positions or regions, kinds, and sources, but never the source text.

```python
from pathlib import Path

from veilkit import ReviewAddition, ReviewApproval
from veilkit.review import analyze, apply, approve

plan = analyze(data, media_type="docx", policy_version="rules-7")
Path("plan.json").write_text(plan.to_json())
# The review screen loads the plan, shows candidates by part and location, and records decisions.
approval = approve(plan, keep=["c2"], add=[ReviewAddition("PROJECT", unit=0, start=0, end=6)])
Path("approval.json").write_text(approval.to_json())
result = apply(data, ReviewApproval.from_json(Path("approval.json").read_text()), store, policy_version="rules-7")
```

`media_type` is `text` (for `str` input), `docx`, `hwpx`, `pptx`, `xlsx`, `csv`, `markdown`, `json`, `env`, `pdf`, or `image`. Text and document candidates name a text `unit` (its index in the adapter's rewrite order) and a half-open range in that unit, with `part` and `location` labels when the adapter reports them. JSON keys and `.env` variable names are source text, so those candidates carry only `part` (`json`, `line:N` for the physical JSONL line, or `env`). PDF and image analysis needs `recognizer=` and produces OCR regions; their manual additions are `ReviewAddition(kind, region=ReviewRegion(...))`. Candidate IDs are `c1`, `c2`, … in plan order, and manual additions are reported as `m1`, `m2`, … in approval order.

`apply` does not detect again. Pass the same detection arguments and unit options as `analyze`: it checks the input SHA-256, the `policy_version`, a fingerprint of the policy and detection arguments, a digest of the unit options (`options=`), that every candidate and addition lies inside its unit, overlaps between the ranges that will be veiled, and existing token bounds before writing a keyset. Custom detectors and matchers are fingerprinted by type only, so change `policy_version` when their rules change. Pass `seal_key=` (at least 16 bytes) to `analyze`, `approve`, and `apply` or `redact` to add and verify an HMAC-SHA256 seal when another process or user could edit the JSON.

Each `ReviewOutcome` reports `veil`, `keep`, or `propagated`. DOCX, HWPX, PPTX, and XLSX mask every repeat of a veiled value in the document, including spacing, width and word-boundary variants, so `apply` compares the output with the input and reports `propagated` for a kept candidate whose range changed. Text results include output offsets and key-mode ordinals. When nothing is veiled, `apply` returns the input unchanged with `keyset_id=None`. `veilkit.review.redact(source, approval, policy_version=...)` runs the same checks and applies the approval one way, without a keyset: text and document units take `style`, `label`, `preserve_newlines` and `width` in `options=`, and PDF and image regions take their adapter's `redact` options. Its result has `keyset_id=None`. The functions live in `veilkit.review` so their general names do not collide with other imports; the `Review*` classes are also exported from `veilkit`. Review does not support `column_policies`, JSON `numeric_mode`, XLSX `numeric_mode`/`date_mode`, or XLSX with `numbers` enabled, because numeric cells are not text units; PDF review writes a raster PDF that covers only the approved regions.

## Formats and options

| Format | Install | Scope |
| --- | --- | --- |
| XLSX | `[xlsx]` | Scoped cell editing. `veilkit-native-xlsx` adds `engine="umya"` and `veilkit.documents.xlsx_bulk` for values-only export. |
| DOCX | `[docx]` | Text in supported paragraphs, tables, headers and footers. |
| PPTX | `[pptx]` | Editable slide, table and speaker-note text. |
| HWPX | `[hwpx]` | Native OWPML section text and stale preview cleanup. |
| PDF | `[pdf]` | Detected text on supported digital pages or explicit regions on any supported page. Output is image-only. |
| CSV and Markdown | Core + optional `veilkit-native-formats` | Scoped CSV/TSV fields (custom delimiters, column names, discrete rows/columns, per-column policies) and CommonMark prose with opt-in code blocks, inline code, links, GFM tables, and frontmatter. |
| JSON / JSONL | Core (`veilkit.json`) | Key-preserving JSON/JSONL leaf masking with subtree path filters and optional type-preserving numeric bijection. |
| `.env` | Core (`veilkit.env`) | Syntax-preserving `KEY=VALUE` masking with glob key filters, quotes, multiline values, and inline comments. |
| Image | `[image]` | Explicit pixel regions with reversible veiling or permanent redaction. |

Korean grammar repair also uses Kiwi. PDF and image OCR can return candidate regions for review. Binary HWP is unsupported. [Native XLSX build](native/xlsx/README.md) · [Native CSV, Markdown and PNG build](native/formats/README.md)

Import a format adapter from `veilkit.documents`. For DOCX, call `docx.veil(path.read_bytes(), store)`, write `result.data`, and retain `result.keyset_id`. Call `docx.unveil(result.data, result.keyset_id, store)` with the same store. Existing imports such as `from veilkit import docx` continue to work.

Pass the same `policy` to the text, DOCX, HWPX, CSV, Markdown, XLSX, and XLSX bulk adapters in `mode="detect"`. To veil content independently of detection, use `mode="all"`. For plain text `detect` reports an `ALL` span and `veil` masks the entire nonempty string. DOCX and HWPX veil text groups bounded by document controls. Markdown veils literal prose and keeps markup, punctuation, symbols, and spacing at text boundaries. CSV and XLSX veil whole fields or text cells in scope. Restore with the result and its keyset.

For PowerPoint, import `pptx` from `veilkit.documents` and use `pptx.veil(data, store)` and `pptx.unveil(result.data, result.keyset_id, store)` in key mode. Text split across formatting runs is matched within a paragraph. Embedded pictures retain their original bytes. Presentations containing Office Math equations, charts, SmartArt or other non-table graphic frames raise `ValueError`. Links, comments and descriptive metadata can still contain sensitive information. Package thumbnails and cached title lists are removed.

Markdown detection reads text across inline emphasis, with or without a policy, and requires the current native formats wheel. Emphasis inside a word joins the word, so `prefix*user@example.org*suffix` veils all three parts and keeps the `*` markers. [Native build instructions](native/formats/README.md)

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

Use the updated adapters to restore new tokens in comments, notes and properties. Preview continues to report initial detections. This behavior applies to `docx`, `hwpx` and `xlsx` (including its umya engine). The separate XLSX bulk exporter and PPTX adapter use their own masking contracts. Directly embedded chart workbooks with an `.xlsx` member under `embeddings/` receive a one-level residue check on their supported workbook text and external relationship targets. A surviving known value there causes rejection. Embedded chart workbooks can still contain new identities that were never detected in the parent, as well as unsupported text. Embedded `.xlsm` and `.docx` files, OLE objects, deeper embedded packages, arbitrary binary parts, preview images and extension schemas can retain plaintext after verification. [Adapter coverage and regression measurements](benchmarks/office_repeats/README.ko.md)

#### Repeats outside a whole-unit selection

`mode="all"` masks whole units only inside the selection. Add `repeat_all=True` to `docx`, `hwpx`, `pptx` or `xlsx` (openpyxl and umya) `veil` or `redact` to mask the same values elsewhere in the file with the same token, such as unselected cells, sheets and slides, comments, properties, link targets and chart caches: `veilkit.xlsx.veil(data, store, columns=["Name"], mode="all", repeat_all=True)`. Each masked unit is masked without its surrounding whitespace and joins the file's known values when it has at least two letters or digits. The option needs `mode="all"`, and `xlsx_bulk` rejects it. Values in formulas (including conditional formatting), sheet names, defined names, pivot caches, Word field codes and chart references are not rewritten; the call raises `ValueError` instead. On large workbooks the option can double time and triple memory. Use a narrow selection: in DOCX, HWPX and PPTX `mode="all"` masks every paragraph, so labels such as "Page" also become known values and can make the call fail.

### Veil a file name

`veilkit.veil_filename(name, store)` veils values in one file name with semantic tokens and keeps the extension (and a `.tar` before it). Detection treats `_` as a space. `veil_filename("Minutes ann@example.org.pdf", store)` returns a `VeiledText` with `Minutes VK_1a2b3c4d_EMAIL_1.pdf`, and `veilkit.unveil(result.text, result.keyset_id, store)` returns the original. A value joined to letters, digits or `_` takes the whole run, so with a detector that finds `Kim Minsu`, `Kim_Minsu_contract.docx` becomes `VK_…_PERSON_1.docx`. The last dot always starts the extension, so in `ann@example.co.uk` only `ann@example.co` is veiled and `.uk` stays. Names with path separators, control characters, `.` or `..`, key-mode token profiles and results over 255 UTF-8 bytes raise `ValueError`. Pass a semantic `VeilSession` as `store` to share a keyset with the document.

### Preview editable document matches

`docx.preview(data)`, `hwpx.preview(data)`, `pptx.preview(data)`, `xlsx.preview(data)`, `csv.preview(data)`, `json.preview(data)`, and `env.preview(data)` use each format's text reader and support the same detection options as `veil(..., mode="detect")`. They return `TextMatch(part, unit, start, end, kind)` records with half-open Python string offsets within the reported unit. Preview leaves file output and keyset creation to `veil`. Use fixed categories in custom detectors because previews report the detector's `kind` value.

DOCX uses `body`, `header:N` or `footer:N` parts, where `N` counts header or footer parts from 1 in package order. It is not the `headerN.xml` file number or a section's header type. HWPX reports the section member path. In both formats, a unit like `p2.1` means the first editable text group in the second paragraph of that part. XLSX uses the default openpyxl reader, reports the one-based sheet position (`sheet:1`) and cell address (`A2`), and accepts the same sheet, row, column and header selection as the default writer.

### Redact a PDF

Install `./packages/veilkit[pdf,encryption]` and import `pdf` from `veilkit.documents`. Call `pdf.page_kinds(data)` for one `"text"` or `"no-text"` classification per page. Use `pdf.redact(data)` for text detection with an optional `policy` or `detector`. Automatic mode requires supported text-only page content. It can call a custom detector again after removing matched text objects. Use explicit regions for scans and pages with images, vector graphics, marked content, or unsupported fonts. For example, pass `regions=[pdf.Region(0, 40, 80, 240, 105)]`. Regions use zero-based page numbers and displayed page coordinates in PDF units (normally points), measured from the top left.

`pdf.redact` returns a fresh image-only PDF at a scale of two pixels per page unit (normally 144 DPI). It drops searchable text, source metadata, interactive forms, annotations, and attachments. Automatic mode relies on extracted text matching what the page shows. Use explicit regions when a font's Unicode mapping differs from the visible glyphs or the layout splits identifiers in the extracted text. Automatic mode removes entire matched PDF text objects before rendering, so nearby public text can also disappear when it shares the same object. Review the masked pages before sharing.

`pdf.veil(data, store, ...)` produces the same protected artifact and saves the complete original to a store that permits file snapshots. Call `pdf.unveil(result.data, result.keyset_id, store)` to recover the exact original. Encrypted PDFs are unsupported. Input and output are limited to 16 MiB each, with additional page, text, and raster limits.

### Review OCR regions

Install `[image]` for image OCR and `[pdf,image]` for PDF OCR. With Tesseract and the selected language data on the machine, call `pdf.preview_ocr(data, recognizer=ocr.Tesseract())` or `image.preview_ocr(data, recognizer=ocr.Tesseract())`. Import `ocr` from `veilkit`. For Korean forms, install both language models and select `ocr.Tesseract(languages="eng+kor")`. Korean field labels are on by default. Pass `policy=Policy.kr()` to add Korean resident registration, business registration and phone formats. For fields spread across a form, try `page_segmentation=11` on the recognizer and review the resulting regions. A custom recognizer can accept a normalized PNG and yield `ocr.Word` values in reading order.

Each result contains the kind, a region and optional confidence on a 0–1 scale. Custom detectors should use fixed categories for `kind`. PDF regions use displayed page units and zero-based page numbers. Image regions use orientation-corrected pixels. After reviewing the regions, pass the selected ones to `redact` or `veil` for the same source bytes. PDF `pages` selects pages for OCR. PDF output still processes the entire file under the document limits. An empty list of matches can also mean OCR missed the text. PDF preview adds four rendered pixels of padding by default. Increase `padding` for fuzzy edges or reduce it when labels sit close to values. Image preview adds two pixels by default. For images, pass `padding=0` to `redact` or `veil` to apply the reviewed bounds as-is.

### Veil XLSX data rows

```python
from veilkit.documents import xlsx

masked = xlsx.veil(source_xlsx, store, mode="all_cells", header_rows=1)
restored = xlsx.unveil(masked.data, masked.keyset_id, store)
```

With the default openpyxl engine, `mode="all_cells"` veils every populated cell below the headers, including numbers, dates, booleans, errors, and formulas. Set `header_rows=0` and omit `sheet`, `rows`, and `columns` to include the first row and every worksheet. `unveil` restores the value and its cell type from each complete token. Where needed, it adjusts the number format to preserve the restored type. Review comments, links, validation dropdowns, chart caches, and other workbook metadata separately before sharing.

`mode="all"` covers whole text cells. In detection mode, `numbers=True` also veils numeric cells with openpyxl when the policy includes the `NUMBER` category. The optional umya and bulk engines apply detection options to text cells. `xlsx_bulk.veil` raises `ValueError` when the call or policy selects numbers, because it exports text cells only and would leave numeric cells unchanged.

### Veil and restore an image

Install `veilkit[image,encryption]` and use an encrypted store as in the [quickstart](README.md#run-the-quickstart). Supply the source image bytes and bounding boxes you want to cover.

```python
from veilkit import image

regions = [image.Region(left=20, top=30, right=120, bottom=60)]
masked = image.veil(source_image, store, regions=regions)
assert image.unveil(masked.data, masked.keyset_id, store) == source_image
```

`image.parse(source_image)` returns an oriented RGB image for choosing coordinates. Bounds use a top-left origin and exclude the right and bottom pixels. Veiling adds two pixels of padding by default. PNG, JPEG, and WebP inputs are limited to one frame, 16 MiB, and 20 megapixels. The optional Rust pixel engine supports single-frame, 8-bit RGB and RGBA PNGs. [Pillow orientation operation](https://pillow.readthedocs.io/en/stable/reference/ImageOps.html#PIL.ImageOps.exif_transpose) · [Native format build](native/formats/README.md)

`image.veil` returns a fresh PNG. With `restore_mode="original"` (the default), it saves the complete source file, including its metadata, for byte-exact recovery. With `restore_mode="pixels"`, it saves the covered pixel colors and their positions, including padding, and `image.unveil` produces a normalized RGB PNG. Both modes use the exact masked PNG bytes and the keyset ID for restoration. Use `image.redact` for a permanent mask that only returns a PNG.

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
| Document parsers | [`veilkit.documents`](packages/veilkit/src/veilkit/documents) contains CSV, DOCX, ENV, HWPX, JSON/JSONL, Markdown, PDF, PPTX, and XLSX adapters. Each parses and rewrites its format by applying text edits. XLSX package checks live in [`_xlsx_validation.py`](packages/veilkit/src/veilkit/documents/_xlsx_validation.py). |
| Masking | [`veilkit.masking`](packages/veilkit/src/veilkit/masking.py) detects spans, assigns tokens, and saves originals. [Image masking](packages/veilkit/src/veilkit/image/masking.py) applies pixel regions. |
| Text and document restoration | [`veilkit.restoration`](packages/veilkit/src/veilkit/restoration.py) resolves scoped tokens against the keyset. The store handles keyset authentication and decryption through [`_keyset_crypto.py`](packages/veilkit/src/veilkit/_keyset_crypto.py). |
| Image parsing | [`veilkit.image.parsing`](packages/veilkit/src/veilkit/image/parsing.py) decodes and normalizes pixels and defines region coordinates. |
| Image restoration | [`veilkit.image.restoration`](packages/veilkit/src/veilkit/image/restoration.py) matches the veiled PNG to its keyset and restores the source file or covered pixels. |
| Local keysets | [`veilkit.keyset_session`](packages/veilkit/src/veilkit/keyset_session.py) manages task lifetime and access. [`_memory_keysets.py`](packages/veilkit/src/veilkit/_memory_keysets.py) keeps authenticated ciphertext in memory. |

The optional Rust implementations are in [`native/formats/src`](native/formats/src) for CSV, Markdown, and PNG and [`native/xlsx/src`](native/xlsx/src) for XLSX.
