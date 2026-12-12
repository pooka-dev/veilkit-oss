"""Check labeled detection and encrypted round trips on synthetic records."""

import csv
import re
import unittest
from collections import Counter
from importlib.util import find_spec
from io import BytesIO, StringIO
from os import environ
from pathlib import Path
from tempfile import TemporaryDirectory

from veilkit import Policy, SQLiteKeysetStore, detect, veil, unveil_with_spans

if __package__:
    from .privacy_corpus import _CONTEXTS, corpus
else:
    from privacy_corpus import _CONTEXTS, corpus


_FULL_CORPUS = environ.get("VEILKIT_FULL_CORPUS") == "1"
# The corpus holds South Korean identifiers.
_KR = Policy.kr()
_MIN_CORPUS_CASES = int(environ.get("VEILKIT_MIN_CORPUS_CASES", "0"))


class DetectionCorpusTests(unittest.TestCase):
    def test_labeled_spans(self):
        checked = 0
        for checked, case in enumerate(corpus(full=_FULL_CORPUS), start=1):
            with self.subTest(case=case.name):
                matches = detect(case.text, policy=_KR)
                self.assertEqual(
                    [(m.start, m.end, m.kind) for m in matches], list(case.spans())
                )
        self.assertGreaterEqual(checked, _MIN_CORPUS_CASES, "Privacy corpus case count")
        if _MIN_CORPUS_CASES:
            print(f"Privacy corpus cases checked: {checked}")

    def test_unique_inputs_and_labels(self):
        cases = list(corpus(full=_FULL_CORPUS))
        factor = 20 if _FULL_CORPUS else 1
        self.assertEqual(len(cases), 520 * factor)
        self.assertEqual(len({case.name for case in cases}), len(cases))
        self.assertEqual(len({case.text for case in cases}), len(cases))
        self.assertEqual(
            Counter(len(list(case.spans())) for case in cases),
            {0: 160 * factor, 1: 320 * factor, 3: 40 * factor},
        )

    def test_sample_covers_every_value_and_context_per_family(self):
        values = {}
        contexts = {}
        for case in corpus():
            family, value, context = re.fullmatch(r"(.+)_([0-9]{2})_(.+)", case.name).groups()
            values.setdefault(family, set()).add(value)
            contexts.setdefault(family, set()).add(context)
        self.assertEqual(len(values), 26)
        expected_values = {f"{index:02d}" for index in range(20)}
        expected_contexts = {name for name, _, _ in _CONTEXTS}
        for family in values:
            with self.subTest(family=family):
                self.assertEqual(values[family], expected_values)
                self.assertEqual(contexts[family], expected_contexts)


@unittest.skipUnless(find_spec("cryptography"), "Install veilkit[encryption]")
class EncryptedCorpusTests(unittest.TestCase):
    def setUp(self):
        self.db = Path(self.enterContext(TemporaryDirectory())) / "corpus.sqlite3"
        self.key = bytes(range(32))
        self.cases = list(corpus(full=_FULL_CORPUS))
        self.assertGreaterEqual(len(self.cases), _MIN_CORPUS_CASES, "Encrypted corpus case count")

    def store(self):
        return SQLiteKeysetStore(self.db, key=self.key)

    def test_text_round_trip_with_reopened_keysets(self):
        # Separate records beyond the detector's keyword window.
        separator = "\n" + "─" * 32 + "\n"
        for first in range(0, len(self.cases), 100):
            batch = self.cases[first:first + 100]
            with self.subTest(first=batch[0].name, last=batch[-1].name):
                source = separator.join(case.text for case in batch)
                result = veil(source, self.store(), policy=_KR)
                ordinals = {}
                expected = separator.join(
                    case.masked(result.keyset_id, ordinals) for case in batch
                )
                self.assertEqual(result.text, expected)
                restored = unveil_with_spans(result.text, result.keyset_id, self.store())
                self.assertEqual(restored.text, source)
                offset = 0
                spans = []
                for case in batch:
                    for start, end, _ in case.spans():
                        spans.append((offset + start, offset + end, case.text[start:end]))
                    offset += len(case.text) + len(separator)
                actual = [(s.start, s.end, s.original) for s in restored.spans]
                self.assertEqual(actual, spans)

    def check_table(self, adapter, encode, decode, *, document_repeats=False):
        header = ("case", "header@example.test", "unchanged")
        rows = [header]
        rows.extend((c.name, c.text, "public@example.test") for c in self.cases)
        result = adapter.veil(encode(rows), self.store(), columns=(2, 2), policy=_KR)
        masked = decode(result.data)
        restored = decode(adapter.unveil(result.data, result.keyset_id, self.store()))
        self.assertEqual(len(masked), len(rows))
        self.assertEqual(len(restored), len(rows))
        self.assertEqual(masked[0], header)
        self.assertEqual(restored[0], header)
        ordinals = {}
        for i, case in enumerate(self.cases, start=1):
            with self.subTest(case=case.name):
                expected = case.masked(result.keyset_id, ordinals)
                if document_repeats and "_outside_window_" in case.name:
                    # The same workbook has an in-window account/passport row.
                    value = case.parts[1].split()[-1]
                    token = f"[[veilkit:{result.keyset_id}:{ordinals[value]}]]"
                    expected = expected.replace(value, token)
                self.assertEqual(masked[i], (case.name, expected, "public@example.test"))
                self.assertEqual(restored[i], rows[i])

    @unittest.skipUnless(find_spec("openpyxl"), "Install veilkit[xlsx]")
    def test_xlsx_scoped_round_trip(self):
        from openpyxl import Workbook, load_workbook
        from veilkit import xlsx

        def encode(rows):
            book = Workbook(write_only=True)
            sheet = book.create_sheet()
            for row in rows:
                sheet.append(row)
            data = BytesIO()
            book.save(data)
            return data.getvalue()

        def decode(data):
            book = load_workbook(BytesIO(data), read_only=True)
            try:
                return list(book.active.values)
            finally:
                book.close()

        self.check_table(xlsx, encode, decode, document_repeats=True)

    @unittest.skipUnless(find_spec("veilkit_native_formats"), "Install the native format wheel")
    def test_csv_scoped_round_trip(self):
        from veilkit import csv as adapter

        def encode(rows):
            output = StringIO(newline="")
            csv.writer(output).writerows(rows)
            return output.getvalue().encode()

        def decode(data):
            return [tuple(row) for row in csv.reader(StringIO(data.decode(), newline=""))]

        self.check_table(adapter, encode, decode)
