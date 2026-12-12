"""Wave 5: serialized review plans for text, document units, and OCR regions."""

from __future__ import annotations

import json
import re
import sqlite3
import tempfile
import unittest
from io import BytesIO
from pathlib import Path

import docx as python_docx
from openpyxl import Workbook, load_workbook
from PIL import Image
from pypdf import PdfWriter

from veilkit import (
    Match,
    Policy,
    ReviewAddition,
    ReviewApproval,
    ReviewPlan,
    ReviewRegion,
    SQLiteKeysetStore,
    env,
    image,
    ocr,
    unveil,
    veil,
)
from veilkit.review import analyze, apply, approve, redact
from veilkit import json as vk_json
from veilkit.documents import csv, docx, pdf

_TEXT = "Mail ann@example.org and bob@example.org, call 010-1234-5678."
_ORIGINALS = ("ann@example.org", "bob@example.org", "010-1234-5678")


def _docx(*paragraphs: str) -> bytes:
    document = python_docx.Document()
    for paragraph in paragraphs:
        document.add_paragraph(paragraph)
    output = BytesIO()
    document.save(output)
    return output.getvalue()


def _png() -> bytes:
    output = BytesIO()
    Image.new("RGB", (120, 60), "white").save(output, format="PNG")
    return output.getvalue()


def _pdf() -> bytes:
    writer = PdfWriter()
    writer.add_blank_page(width=200, height=100)
    output = BytesIO()
    writer.write(output)
    return output.getvalue()


def _recognize(_png: bytes):
    return [ocr.Word("ann@example.org", (10, 10, 50, 20), 0, 0.9)]


class ReviewJsonTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.store = SQLiteKeysetStore(Path(self._tmp.name) / "ks.db", plaintext=True)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_text_plan_round_trips_as_json_without_source_text(self) -> None:
        plan = analyze(_TEXT, policy_version="rules-1", policy=Policy.kr())
        self.assertEqual([c.kind for c in plan.candidates], ["EMAIL", "EMAIL", "PHONE"])
        approval = approve(
            ReviewPlan.from_json(plan.to_json()),
            keep=["c2"],
            add=[Match(0, 4, "WORD")],
        )
        serialized = approval.to_json()
        for original in (*_ORIGINALS, "Mail"):
            self.assertNotIn(original, plan.to_json())
            self.assertNotIn(original, serialized)
        result = apply(
            _TEXT,
            ReviewApproval.from_json(serialized.encode()),
            self.store,
            policy_version="rules-1",
            policy=Policy.kr(),
        )
        self.assertIn("bob@example.org", result.text)
        self.assertNotIn("ann@example.org", result.text)
        self.assertEqual(
            [(o.id, o.decision) for o in result.outcomes],
            [("m1", "veil"), ("c1", "veil"), ("c2", "keep"), ("c3", "veil")],
        )
        for outcome in result.outcomes:
            if outcome.decision == "keep":
                self.assertEqual(
                    result.text[outcome.output_start : outcome.output_end], "bob@example.org"
                )
        self.assertEqual(unveil(result.text, result.keyset_id, self.store), _TEXT)

    def test_keep_and_add_adjust_a_boundary(self) -> None:
        text = "Ref: synthetic ann@example.org"
        plan = analyze(text, policy_version="v1")
        (candidate,) = plan.candidates
        approval = approve(
            plan,
            keep=[candidate.id],
            add=[Match(candidate.start - 10, candidate.end, "CUSTOM")],
        )
        result = apply(text, approval, self.store, policy_version="v1")
        self.assertNotIn("synthetic", result.text)
        self.assertEqual(
            [o.decision for o in result.outcomes], ["veil", "keep"]
        )

    def test_invalid_decisions_are_rejected_before_writing(self) -> None:
        plan = analyze(_TEXT, policy_version="v1")
        for keep, add in (
            (["c9"], []),
            (["c1", "c1"], []),
            ([], [Match(0, 10, "X")]),
            ([], [Match(0, 4, " ")]),
        ):
            with self.subTest(keep=keep, add=add), self.assertRaises(ValueError):
                approve(plan, keep=keep, add=add)
        tokened = veil("ann@example.org", self.store).text + " tail"
        plan = analyze(tokened, policy_version="v1")
        approval = approve(plan, add=[Match(2, 12, "X")])
        with self.assertRaises(ValueError):
            apply(tokened, approval, self.store, policy_version="v1")

    def test_apply_rechecks_input_policy_options_and_json_shape(self) -> None:
        plan = analyze(_TEXT, policy_version="v1", policy=Policy.kr())
        approval = approve(plan)
        for source, version, policy, message in (
            (_TEXT + " ", "v1", Policy.kr(), "input"),
            (_TEXT, "v2", Policy.kr(), "version"),
            (_TEXT, "v1", Policy.us(), "fingerprint"),
            (_TEXT, "v1", None, "fingerprint"),
        ):
            with self.subTest(message), self.assertRaisesRegex(ValueError, message):
                apply(source, approval, self.store, policy_version=version, policy=policy)
        table = b"name,email\nA,ann@example.org\n"
        table_plan = analyze(table, media_type="csv", policy_version="v1", options={"header": True})
        with self.assertRaisesRegex(ValueError, "options"):
            apply(table, approve(table_plan), self.store, policy_version="v1")
        data = json.loads(approval.to_json())
        for change in (
            lambda d: d.update(extra=1),
            lambda d: d["plan"].update(format_version=1),
            lambda d: d["plan"]["candidates"][0].update(end=0),
            lambda d: d["plan"]["candidates"][0].update(text="ann@example.org"),
            lambda d: d["plan"]["candidates"][0].update(id="c7"),
            lambda d: d["plan"].update(input_sha256="0" * 63),
        ):
            broken = json.loads(json.dumps(data))
            change(broken)
            with self.subTest(broken=broken), self.assertRaises(ValueError):
                ReviewApproval.from_dict(broken)
        with self.assertRaises(ValueError):
            ReviewPlan.from_json('{"format": 1, "format": 2}')
        with self.assertRaises(ValueError):
            ReviewPlan.from_json('{"x": NaN}')

    def test_seal_key_binds_plan_and_approval(self) -> None:
        key = b"synthetic-seal-key-0123456789abcdef"
        plan = analyze(_TEXT, policy_version="v1", seal_key=key)
        with self.assertRaises(ValueError):
            approve(plan)
        with self.assertRaises(ValueError):
            approve(plan, seal_key=b"other-synthetic-key-0123456789")
        approval = approve(plan, seal_key=key)
        tampered = json.loads(approval.to_json())
        tampered["keep"] = ["c1"]
        with self.assertRaises(ValueError):
            apply(
                _TEXT,
                ReviewApproval.from_dict(tampered),
                self.store,
                policy_version="v1",
                seal_key=key,
            )
        with self.assertRaises(ValueError):
            apply(_TEXT, approval, self.store, policy_version="v1")
        result = apply(_TEXT, approval, self.store, policy_version="v1", seal_key=key)
        for original in _ORIGINALS[:2]:
            self.assertNotIn(original, result.text)
        with self.assertRaises(ValueError):
            analyze(_TEXT, policy_version="v1", seal_key=b"short")

    def test_docx_units_labels_and_repeat_propagation(self) -> None:
        source = _docx("Contact ann@example.org", "Again ann@example.org and bob@example.org")
        plan = analyze(source, media_type="docx", policy_version="v1")
        self.assertEqual(
            [(c.unit, c.part, c.location) for c in plan.candidates],
            [(0, "body", "p1.1"), (1, "body", "p2.1"), (1, "body", "p2.1")],
        )
        result = apply(source, approve(plan, keep=["c2"]), self.store, policy_version="v1")
        self.assertEqual(
            [o.decision for o in result.outcomes], ["veil", "propagated", "veil"]
        )
        texts = [p.text for p in python_docx.Document(BytesIO(result.data)).paragraphs]
        self.assertFalse(any("example.org" in text for text in texts))
        restored = docx.unveil(result.data, result.keyset_id, self.store)
        self.assertEqual(
            [p.text for p in python_docx.Document(BytesIO(restored)).paragraphs],
            ["Contact ann@example.org", "Again ann@example.org and bob@example.org"],
        )

    def test_document_all_mode_and_xlsx_keep(self) -> None:
        source = _docx("first line", "second line")
        plan = analyze(source, media_type="docx", policy_version="v1", mode="all")
        self.assertEqual([c.sources for c in plan.candidates], [("whole",), ("whole",)])
        result = apply(source, approve(plan), self.store, policy_version="v1")
        texts = [p.text for p in python_docx.Document(BytesIO(result.data)).paragraphs]
        self.assertFalse(any("line" in text for text in texts))

        workbook = Workbook()
        sheet = workbook.active
        for row in (["Email"], ["ann@example.org"], ["bob@example.org"]):
            sheet.append(row)
        output = BytesIO()
        workbook.save(output)
        plan = analyze(output.getvalue(), media_type="xlsx", policy_version="v1")
        self.assertEqual([c.location for c in plan.candidates], ["A2", "A3"])
        result = apply(output.getvalue(), approve(plan, keep=["c1"]), self.store, policy_version="v1")
        values = [cell.value for cell in load_workbook(BytesIO(result.data)).active["A"]]
        self.assertEqual(values[:2], ["Email", "ann@example.org"])
        self.assertNotIn("bob@example.org", values)

    def test_env_and_json_units_use_field_names_without_putting_them_in_the_plan(self) -> None:
        policy = Policy(packs=("secrets",))
        source = b"PASSWORD=Synthetic123\nEMAIL=ann@example.org\n"
        plan = analyze(source, media_type="env", policy_version="v1", policy=policy)
        self.assertEqual(
            [(c.kind, c.location, c.start, c.end) for c in plan.candidates],
            [("SECRET", None, 0, 12), ("EMAIL", None, 0, 15)],
        )
        result = apply(source, approve(plan, keep=["c2"]), self.store, policy_version="v1", policy=policy)
        self.assertNotIn(b"Synthetic123", result.data)
        self.assertIn(b"ann@example.org", result.data)
        self.assertEqual(env.unveil(result.data, result.keyset_id, self.store), source)

        document = b'{"password":"Synthetic123","note":"ann@example.org"}'
        plan = analyze(document, media_type="json", policy_version="v1", policy=policy)
        self.assertEqual([c.location for c in plan.candidates], [None, None])
        self.assertNotIn("password", plan.to_json())
        result = apply(
            document,
            approve(plan, add=[ReviewAddition("CUSTOM", unit=0, start=0, end=4)], keep=["c1"]),
            self.store,
            policy_version="v1",
            policy=policy,
        )
        self.assertNotIn(b"ann@example.org", result.data)
        self.assertNotIn(b"Synt", result.data)
        self.assertEqual(vk_json.unveil(result.data, result.keyset_id, self.store), document)

    def test_csv_options_must_match(self) -> None:
        table = b"name,email\nA,ann@example.org\nB,bob@example.org\n"
        plan = analyze(table, media_type="csv", policy_version="v1", options={"header": True})
        self.assertEqual([c.location for c in plan.candidates], ["R2C2", "R3C2"])
        result = apply(
            table, approve(plan, keep=["c1"]), self.store, policy_version="v1", options={"header": True}
        )
        self.assertIn(b"ann@example.org", result.data)
        self.assertNotIn(b"bob@example.org", result.data)
        with self.assertRaises(ValueError):
            analyze(table, media_type="csv", policy_version="v1", options={"column_policies": {}})

    def test_image_and_pdf_regions(self) -> None:
        source = _png()
        plan = analyze(source, media_type="image", policy_version="v1", recognizer=_recognize)
        (candidate,) = plan.candidates
        self.assertEqual((candidate.kind, candidate.sources), ("EMAIL", ("ocr",)))
        self.assertIsNone(candidate.region.page)
        approval = approve(
            ReviewPlan.from_json(plan.to_json()),
            add=[ReviewAddition("CUSTOM", region=ReviewRegion(60, 30, 80, 40))],
        )
        result = apply(source, ReviewApproval.from_json(approval.to_json()), self.store, policy_version="v1")
        with Image.open(BytesIO(result.data)) as masked:
            self.assertNotEqual(masked.convert("RGB").getpixel((70, 35)), (255, 255, 255))
        self.assertEqual(image.unveil(result.data, result.keyset_id, self.store), source)
        with self.assertRaises(ValueError):
            approve(plan, add=[ReviewAddition("X", region=ReviewRegion(5, 5, 5, 9))])
        with self.assertRaises(ValueError):
            analyze(source, media_type="image", policy_version="v1")

        source = _pdf()
        plan = analyze(source, media_type="pdf", policy_version="v1", recognizer=_recognize)
        (candidate,) = plan.candidates
        self.assertEqual(candidate.region.page, 0)
        kept = apply(source, approve(plan, keep=["c1"]), self.store, policy_version="v1")
        self.assertEqual([o.decision for o in kept.outcomes], ["keep"])
        self.assertEqual((kept.data, kept.keyset_id), (source, None))
        result = apply(source, approve(plan), self.store, policy_version="v1")
        self.assertEqual([r.mode for r in result.page_reports], ["raster"])
        self.assertEqual(pdf.unveil(result.data, result.keyset_id, self.store), source)


class ReviewJsonRound1Tests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.store = SQLiteKeysetStore(Path(self._tmp.name) / "ks.db", plaintext=True)

    def test_json_empty_strings_and_jsonl_physical_lines(self) -> None:
        source = b'{"nickname": "", "tags": ["", "x"], "email": "ann@example.org"}'
        plan = analyze(source, media_type="json", policy_version="v1")
        result = apply(source, approve(plan), self.store, policy_version="v1")
        self.assertNotIn(b"ann@example.org", result.data)
        self.assertEqual(vk_json.unveil(result.data, result.keyset_id, self.store), source)
        lines = b'{"a": "ann@example.org"}\n\n{"bob@example.org": "carl@example.org"}\n'
        plan = analyze(lines, media_type="json", policy_version="v1")
        self.assertEqual([c.part for c in plan.candidates], ["line:1", "line:3"])
        self.assertNotIn("bob@example.org", plan.to_json())

    def test_candidate_ranges_outside_their_unit_are_rejected_before_writing(self) -> None:
        cases = (
            ("Mail ann@example.org", None, {"start": 30, "end": 35}),
            (b'{"email": "ann@example.org"}', "json", {"end": 16}),
            (b"EMAIL=\"ann@example.org\"\n", "env", {"end": 16}),
        )
        for source, media_type, change in cases:
            with self.subTest(media_type=media_type):
                plan = analyze(source, media_type=media_type, policy_version="v1")
                data = json.loads(approve(plan, keep=["c1"] if media_type else []).to_json())
                data["plan"]["candidates"][0].update(change)
                data["keep"] = []
                with self.assertRaisesRegex(ValueError, "outside its unit"):
                    apply(source, ReviewApproval.from_dict(data), self.store, policy_version="v1")
        with sqlite3.connect(Path(self._tmp.name) / "ks.db") as db:
            tables = [row[0] for row in db.execute("select name from sqlite_master where type='table'")]
            self.assertTrue(tables)
            self.assertEqual(sum(db.execute(f'select count(*) from "{t}"').fetchone()[0] for t in tables), 0)

    def test_office_kept_outcome_follows_the_output(self) -> None:
        def run(paragraphs, pattern):
            source = _docx(*paragraphs)

            def detector(text):
                return [Match(*m.span(), "NAME") for m in re.finditer(pattern, text)]

            plan = analyze(source, media_type="docx", policy_version="v1", detector=detector)
            result = apply(
                source, approve(plan, keep=["c2"]), self.store, policy_version="v1", detector=detector
            )
            texts = [p.text for p in python_docx.Document(BytesIO(result.data)).paragraphs]
            return [o.decision for o in result.outcomes], texts

        decisions, texts = run(["Owner Kim", "Cc Kimberly"], r"Kim(?:berly)?")
        self.assertEqual(decisions, ["veil", "keep"])
        self.assertIn("Cc Kimberly", texts)
        decisions, texts = run(["Owner Kim Minsu", "Signed Kim\u00a0Minsu"], r"Kim\sMinsu")
        self.assertEqual(decisions, ["veil", "propagated"])
        self.assertFalse(any("Minsu" in text for text in texts))

    def test_xlsx_numbers_are_rejected(self) -> None:
        workbook = Workbook()
        workbook.active.append(["Account"])
        workbook.active.append([1234567890123])
        output = BytesIO()
        workbook.save(output)
        for kwargs in ({"numbers": True}, {"policy": Policy(numbers=True)}):
            with self.subTest(kwargs=kwargs), self.assertRaisesRegex(ValueError, "numbers"):
                analyze(output.getvalue(), media_type="xlsx", policy_version="v1", **kwargs)


class ReviewNamespaceAndRedactTests(unittest.TestCase):
    def test_functions_live_in_the_review_namespace(self) -> None:
        import veilkit
        import veilkit.review as review

        for name in ("analyze", "approve", "apply"):
            self.assertFalse(hasattr(veilkit, name))
            self.assertNotIn(name, veilkit.__all__)
            self.assertIn(name, review.__all__)
        self.assertIn("redact", review.__all__)
        self.assertIs(review.ReviewPlan, ReviewPlan)

    def test_text_and_documents_are_redacted_without_a_keyset(self) -> None:
        text = "Mail ann@example.org or bob@example.org"
        plan = analyze(text, policy_version="v1")
        approval = approve(plan, keep=["c2"], add=[ReviewAddition("WORD", unit=0, start=0, end=4)])
        result = redact(text, ReviewApproval.from_json(approval.to_json()), policy_version="v1")
        self.assertEqual(result.text, "XXXX XXXXXXXXXXXXXXX or bob@example.org")
        self.assertIsNone(result.keyset_id)
        self.assertEqual(
            [(o.id, o.decision) for o in result.outcomes], [("m1", "veil"), ("c1", "veil"), ("c2", "keep")]
        )
        labeled = redact(text, approve(plan), policy_version="v1", options={"style": "label"})
        self.assertEqual(labeled.text, "Mail [EMAIL] or [EMAIL]")
        with self.assertRaisesRegex(ValueError, "input has changed"):
            redact(text + " ", approval, policy_version="v1")
        with self.assertRaises(ValueError):
            redact(text, approval, policy_version="v1", options={"engine": "python-docx"})

        source = _docx("Owner ann@example.org", "cc ann@example.org bob@example.org")
        plan = analyze(source, media_type="docx", policy_version="v1")
        result = redact(source, approve(plan, keep=["c3"]), policy_version="v1")
        texts = [p.text for p in python_docx.Document(BytesIO(result.data)).paragraphs]
        self.assertFalse(any("ann@example.org" in t for t in texts))
        self.assertTrue(any("bob@example.org" in t for t in texts))
        self.assertIsNone(result.keyset_id)

        document = b'{"email": "ann@example.org", "nickname": ""}'
        plan = analyze(document, media_type="json", policy_version="v1")
        self.assertEqual(
            redact(document, approve(plan), policy_version="v1").data,
            b'{"email": "XXXXXXXXXXXXXXX", "nickname": ""}',
        )

    def test_regions_are_redacted_without_a_keyset(self) -> None:
        source = _png()
        plan = analyze(source, media_type="image", policy_version="v1", recognizer=_recognize)
        result = redact(source, approve(plan), policy_version="v1", options={"style": "box"})
        self.assertIsNone(result.keyset_id)
        with Image.open(BytesIO(result.data)) as masked:
            self.assertNotEqual(masked.convert("RGB").getpixel((30, 15)), (255, 255, 255))
        kept = redact(source, approve(plan, keep=["c1"]), policy_version="v1")
        self.assertEqual(kept.data, source)

        source = _pdf()
        plan = analyze(source, media_type="pdf", policy_version="v1", recognizer=_recognize)
        result = redact(source, approve(plan), policy_version="v1")
        self.assertIsNone(result.keyset_id)
        self.assertTrue(result.data.startswith(b"%PDF"))
        self.assertNotEqual(result.data, source)
        with self.assertRaises(ValueError):
            redact(source, approve(plan), policy_version="v1", options={"restore_mode": "original"})


if __name__ == "__main__":
    unittest.main()
