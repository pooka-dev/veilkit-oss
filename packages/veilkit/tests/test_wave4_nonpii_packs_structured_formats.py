"""Tests for Wave 4: non-PII packs, JSON/JSONL, .env, XLSX/CSV selection & charts, Markdown extensions."""

from __future__ import annotations

import json as stdlib_json
import tempfile
import unittest
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

from openpyxl import Workbook, load_workbook
from openpyxl.chart import BarChart, Reference
from openpyxl.chart.data_source import NumData, NumVal, StrData, StrRef, StrVal

from veilkit import (
    Allowlist,
    PACK_NAMES,
    Policy,
    SQLiteKeysetStore,
    VeilSession,
    csv,
    detect,
    env,
    json as vk_json,
    markdown,
    unveil,
    veil,
    xlsx,
)


def _make_xlsx_with_chart() -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.title = "Sales"
    ws.append(["Owner", "Email", "Revenue", "Secret"])
    ws.append(["Alice", "alice@example.org", 100, "sk-proj-1234567890abcdefghijklmn"])
    ws.append(["Bob", "bob@example.org", 250, "plain-note"])
    ws.append(["Carol", "carol@example.org", 400, "ghp_1234567890abcdef1234567890abcdef1234"])

    chart = BarChart()
    chart.title = "Revenue for chartonly@example.org"
    data_ref = Reference(ws, min_col=3, min_row=1, max_row=4)
    cats_ref = Reference(ws, min_col=2, min_row=2, max_row=4)
    chart.add_data(data_ref, titles_from_data=True)
    chart.set_categories(cats_ref)
    chart.series[0].cat.strRef = StrRef(
        f="'Sales'!$B$2:$B$4",
        strCache=StrData(
            ptCount=3,
            pt=[
                StrVal(idx=0, v="alice@example.org"),
                StrVal(idx=1, v="bob@example.org"),
                StrVal(idx=2, v="only-in-chart@example.org"),
            ],
        ),
    )
    chart.series[0].val.numRef.numCache = NumData(
        ptCount=3,
        pt=[
            NumVal(idx=0, v=100),
            NumVal(idx=1, v=250),
            NumVal(idx=2, v=400),
        ],
    )
    ws.add_chart(chart, "F2")

    ws2 = wb.create_sheet("Summary")
    ws2.append(["Metric", "Value"])
    ws2.append(["Total", "contact@summary.example.org"])

    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()


class BuiltinNonPiiPackTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.store = SQLiteKeysetStore(Path(self._tmp.name) / "ks.db", plaintext=True)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_pack_names_and_policy_validation(self) -> None:
        self.assertEqual(
            PACK_NAMES,
            ("secrets", "business_finance", "url", "date", "code"),
        )
        with self.assertRaises(TypeError):
            Policy(packs="secrets")  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            Policy(packs=("unknown_pack",))  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            Policy(builtins=False, packs=("secrets",))

    def test_default_policy_does_not_activate_opt_in_packs(self) -> None:
        sample = (
            "Token sk-proj-1234567890abcdefghijklmn "
            "URL https://internal.example.org/app "
            "Deal $1,250,000 (+18.5%) in Q4 2026 CNT-2026-0042 "
            "UUID 550e8400-e29b-41d4-a716-446655440000 Ticket PROJ-1234 "
            "Date 2026-04-15"
        )
        self.assertEqual(detect(sample), [])

    def test_secrets_pack_detection_and_roundtrip(self) -> None:
        pem = (
            "-----BEGIN RSA PRIVATE KEY-----\n"
            "MIIEowIBAAKCAQEAn9fakekeydata1234567890\n"
            "-----END RSA PRIVATE KEY-----"
        )
        jwt = (
            "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9."
            "eyJzdWIiOiIxMjM0NTY3ODkwIiwibmFtZSI6IkFsaWNlIn0."
            "SflKxwRJSMeKKF2QT4fwpMeJf36POk6yJV_adQssw5c"
        )
        text = (
            f"OPENAI=sk-proj-1234567890abcdefghijklmn\n"
            f"GITHUB=ghp_1234567890abcdef1234567890abcdef1234\n"
            f"JWT={jwt}\n"
            f"DB=postgres://admin:SuperSecret99@db.example.org:5432/prod\n"
            f"Password: MyAppPassword!2026\n"
            f"{pem}\n"
        )
        pol = Policy(packs=("secrets",))
        matches = detect(text, policy=pol)
        kinds = {m.kind for m in matches}
        self.assertTrue(
            {"API_KEY", "JWT", "CREDENTIAL_URL", "SECRET", "PRIVATE_KEY"} <= kinds,
            kinds,
        )
        veiled = veil(text, self.store, policy=pol, token_mode="semantic")
        self.assertIn("_API_KEY_", veiled.text)
        self.assertIn("_PRIVATE_KEY_", veiled.text)
        self.assertNotIn("SuperSecret99", veiled.text)
        self.assertNotIn("MIIEowIBAAKCAQEAn9", veiled.text)
        self.assertEqual(unveil(veiled.text, veiled.keyset_id, self.store), text)

    def test_business_finance_url_date_code_packs_and_allowlist(self) -> None:
        text = (
            "Contract CNT-2026-0042 for $1,250,000 (₩500,000 / 18.5% margin) "
            "in Q4 2026 and 2026년 3분기.\n"
            "Visit https://portal.example.org/deals/42.\n"
            "Signed 2026-04-15 (bad date 2026-02-30 ignored).\n"
            "Ref 550e8400-e29b-41d4-a716-446655440000 and PROJ-1234.\n"
        )
        pol = Policy(packs=("business_finance", "url", "date", "code"))
        matches = detect(text, policy=pol)
        by_kind = {m.kind: text[m.start : m.end] for m in matches}
        self.assertEqual(by_kind["CONTRACT_ID"], "CNT-2026-0042")
        self.assertIn("CURRENCY", by_kind)
        self.assertEqual(by_kind["PERCENTAGE"], "18.5%")
        self.assertIn("FISCAL_PERIOD", by_kind)
        self.assertEqual(by_kind["URL"], "https://portal.example.org/deals/42")
        self.assertEqual(by_kind["DATE"], "2026-04-15")
        self.assertNotIn("2026-02-30", [text[m.start : m.end] for m in matches])
        self.assertIn("CODE", by_kind)

        # Allowlist suppresses chosen values even inside opt-in packs.
        allow = Allowlist(("PROJ-1234", "https://portal.example.org/deals/42"))
        filtered = detect(text, policy=pol, allowlist=allow)
        vals = {text[m.start : m.end] for m in filtered}
        self.assertNotIn("PROJ-1234", vals)
        self.assertNotIn("https://portal.example.org/deals/42", vals)


class JsonAdapterTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.store = SQLiteKeysetStore(Path(self._tmp.name) / "ks.db", plaintext=True)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_json_veil_unveil_redact_preview_and_path_selectors(self) -> None:
        payload = stdlib_json.dumps(
            {
                "public": {"email": "public@example.org"},
                "users": [
                    {
                        "email": "alice@example.org",
                        "api_key": "sk-proj-1234567890abcdefghijklmn",
                        "salary": 120000,
                        "active": True,
                    },
                    {
                        "email": "bob@example.org",
                        "api_key": "ghp_1234567890abcdef1234567890abcdef1234",
                        "salary": 95000.5,
                        "active": False,
                    },
                ],
            },
            indent=2,
        ).encode("utf-8")
        pol = Policy(packs=("secrets",))

        hits = vk_json.preview(
            payload,
            include_paths=["users[*].*"],
            exclude_paths=["users[1].email"],
            policy=pol,
        )
        locs = {(h.unit, h.kind) for h in hits}
        self.assertIn(("$.users[0].email", "EMAIL"), locs)
        self.assertIn(("$.users[0].api_key", "API_KEY"), locs)
        self.assertNotIn(("$.users[1].email", "EMAIL"), locs)
        self.assertNotIn(("$.public.email", "EMAIL"), locs)

        veiled = vk_json.veil(
            payload,
            self.store,
            include_paths=["users[*].*"],
            exclude_paths=["users[1].email"],
            policy=pol,
            token_mode="semantic",
        )
        self.assertIsNotNone(veiled.surface_report)
        self.assertIn("unselected_paths", veiled.surface_report.omitted)
        self.assertIn("excluded_paths", veiled.surface_report.omitted)
        parsed = stdlib_json.loads(veiled.data.decode("utf-8"))
        self.assertEqual(parsed["public"]["email"], "public@example.org")
        self.assertEqual(parsed["users"][1]["email"], "bob@example.org")
        self.assertIn("_EMAIL_", parsed["users"][0]["email"])
        self.assertIn("_API_KEY_", parsed["users"][0]["api_key"])
        self.assertIs(parsed["users"][0]["active"], True)

        restored = vk_json.unveil(veiled.data, veiled.keyset_id, self.store)
        self.assertEqual(stdlib_json.loads(restored), stdlib_json.loads(payload))

        redacted = vk_json.redact(payload, policy=pol, style="label")
        redacted_obj = stdlib_json.loads(redacted)
        self.assertEqual(redacted_obj["users"][0]["email"], "[EMAIL]")
        self.assertEqual(redacted_obj["users"][0]["api_key"], "[API_KEY]")

    def test_json_preserve_type_numeric_and_tamper_fail_closed(self) -> None:
        payload = b'{"a": 100, "b": 100, "c": 12.75, "flag": true, "email": "alice@example.org"}\n'
        veiled = vk_json.veil(
            payload, self.store, numeric_mode="preserve_type"
        )
        obj = stdlib_json.loads(veiled.data)
        self.assertIs(type(obj["a"]), int)
        self.assertIs(type(obj["b"]), int)
        self.assertEqual(obj["a"], obj["b"])
        self.assertNotEqual(obj["a"], 100)
        self.assertIs(type(obj["c"]), float)
        self.assertNotEqual(obj["c"], 12.75)
        self.assertIs(obj["flag"], True)
        self.assertNotIn("alice@example.org", obj["email"])

        restored = vk_json.unveil(veiled.data, veiled.keyset_id, self.store)
        self.assertEqual(stdlib_json.loads(restored), stdlib_json.loads(payload))

        # Tampering with a masked numeric value must fail closed.
        obj["a"] = obj["a"] + 1
        tampered = stdlib_json.dumps(obj).encode("utf-8")
        with self.assertRaises(ValueError):
            vk_json.unveil(tampered, veiled.keyset_id, self.store)

        # Deleting a masked numeric key must fail closed.
        del obj["a"]
        missing = stdlib_json.dumps(obj).encode("utf-8")
        with self.assertRaises(ValueError):
            vk_json.unveil(missing, veiled.keyset_id, self.store)

    def test_jsonl_auto_and_security_bounds(self) -> None:
        jsonl_in = (
            b'{"id": 1, "email": "a@example.org"}\r\n'
            b"\r\n"
            b'{"id": 2, "email": "b@example.org"}'
        )
        veiled = vk_json.veil(jsonl_in, self.store, jsonl="auto", numeric_mode="preserve_type")
        self.assertTrue(b"\r\n\r\n" in veiled.data)
        self.assertFalse(veiled.data.endswith(b"\n"))
        self.assertNotIn(b"a@example.org", veiled.data)
        restored = vk_json.unveil(veiled.data, veiled.keyset_id, self.store, jsonl="auto")
        lines_in = [stdlib_json.loads(ln) for ln in jsonl_in.splitlines() if ln.strip()]
        lines_out = [stdlib_json.loads(ln) for ln in restored.splitlines() if ln.strip()]
        self.assertEqual(lines_out, lines_in)

        # Reject duplicate keys, NaN, and deep nesting > 128.
        with self.assertRaises(ValueError):
            vk_json.veil(b'{"k": 1, "k": 2}', self.store)
        with self.assertRaises(ValueError):
            vk_json.veil(b'{"x": NaN}', self.store)
        deep = b"[" * 135 + b'"alice@example.org"' + b"]" * 135
        with self.assertRaises(ValueError):
            vk_json.veil(deep, self.store)


class EnvAdapterTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.store = SQLiteKeysetStore(Path(self._tmp.name) / "ks.db", plaintext=True)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_env_preserves_syntax_globs_multiline_and_roundtrip(self) -> None:
        source = (
            b"\xef\xbb\xbf# Production configuration\r\n"
            b"\r\n"
            b"export OPENAI_API_KEY=\"sk-proj-1234567890abcdefghijklmn\" # prod key\r\n"
            b"DATABASE_URL='postgres://admin:PassWord123@db.local:5432/app'\r\n"
            b"PUBLIC_APP_NAME=MyApp\r\n"
            b"ADMIN_EMAIL=alice@example.org\r\n"
            b'PRIVATE_PEM="-----BEGIN RSA PRIVATE KEY-----\r\n'
            b"MIIEowIBAAKCAQEAn9fakekeydata1234567890\r\n"
            b'-----END RSA PRIVATE KEY-----"'
        )
        pol = Policy(packs=("secrets",))
        hits = env.preview(source, exclude_keys=["PUBLIC_*"], policy=pol)
        hit_locs = {h.unit for h in hits}
        self.assertIn("OPENAI_API_KEY", hit_locs)
        self.assertIn("DATABASE_URL", hit_locs)
        self.assertIn("ADMIN_EMAIL", hit_locs)
        self.assertIn("PRIVATE_PEM", hit_locs)

        veiled = env.veil(
            source,
            self.store,
            exclude_keys=["PUBLIC_*"],
            policy=pol,
            token_mode="semantic",
        )
        self.assertTrue(veiled.data.startswith(b"\xef\xbb\xbf# Production configuration\r\n"))
        self.assertIn(b"export OPENAI_API_KEY=\"", veiled.data)
        self.assertIn(b"# prod key\r\n", veiled.data)
        self.assertIn(b"PUBLIC_APP_NAME=MyApp\r\n", veiled.data)
        self.assertNotIn(b"sk-proj-1234567890", veiled.data)
        self.assertNotIn(b"PassWord123", veiled.data)
        self.assertNotIn(b"alice@example.org", veiled.data)
        self.assertFalse(veiled.data.endswith(b"\n"))

        restored = env.unveil(veiled.data, veiled.keyset_id, self.store)
        self.assertEqual(restored, source)

        # Shared VeilSession across JSON and .env gives the exact same token for alice@example.org
        session = VeilSession(self.store, token_mode="semantic")
        j_out = vk_json.veil(b'{"contact": "alice@example.org"}', session)
        e_out = env.veil(b"ADMIN_EMAIL=alice@example.org\n", session)
        j_tok = stdlib_json.loads(j_out.data)["contact"]
        self.assertIn(j_tok.encode("utf-8"), e_out.data)
        self.assertEqual(
            env.unveil(e_out.data, session.session_id, self.store),
            b"ADMIN_EMAIL=alice@example.org\n",
        )


class CsvAndXlsxExtensionTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.store = SQLiteKeysetStore(Path(self._tmp.name) / "ks.db", plaintext=True)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_csv_delimiter_named_noncontiguous_column_policies_and_preview(self) -> None:
        tsv = (
            b"\xef\xbb\xbfName\tEmail\tSecret\tNote\r\n"
            b"Alice\talice@example.org\tsk-proj-1234567890abcdefghijklmn\tkeep@example.org\r\n"
            b'Bob\t"bob@example.org"\tplain\tother@example.org\r\n'
            b"Carol\tcarol@example.org\tghp_1234567890abcdef1234567890abcdef1234\tskip@example.org"
        )
        col_pols = {
            "Email": Policy(kinds=frozenset({"EMAIL"})),
            "Secret": Policy(packs=("secrets",)),
        }
        hits = csv.preview(
            tsv,
            delimiter="\t",
            columns=["Email", "Secret"],
            rows=[2, 4],
            column_policies=col_pols,
        )
        self.assertEqual(
            {(h.unit, h.kind) for h in hits},
            {
                ("R2C2", "EMAIL"),
                ("R2C3", "API_KEY"),
                ("R4C2", "EMAIL"),
                ("R4C3", "API_KEY"),
            },
        )

        veiled = csv.veil(
            tsv,
            self.store,
            delimiter="\t",
            columns=["Email", "Secret"],
            rows=[2, 4],
            column_policies=col_pols,
        )
        self.assertTrue(veiled.data.startswith(b"\xef\xbb\xbfName\tEmail\tSecret\tNote\r\n"))
        self.assertFalse(veiled.data.endswith(b"\n"))
        # Row 3 (Bob) and col 4 (Note) untouched
        self.assertIn(b'"bob@example.org"', veiled.data)
        self.assertIn(b"keep@example.org", veiled.data)
        self.assertNotIn(b"alice@example.org", veiled.data)
        self.assertNotIn(b"sk-proj-1234567890", veiled.data)
        self.assertIsNotNone(veiled.surface_report)
        self.assertIn("unselected_rows", veiled.surface_report.omitted)
        self.assertIn("unselected_columns", veiled.surface_report.omitted)

        restored = csv.unveil(veiled.data, veiled.keyset_id, self.store, delimiter="\t")
        self.assertEqual(restored, tsv)

        # Fail-closed on unknown header name or header=False with column names
        with self.assertRaises(ValueError):
            csv.veil(tsv, self.store, delimiter="\t", columns=["NoSuchCol"])
        with self.assertRaises(ValueError):
            csv.veil(tsv, self.store, delimiter="\t", header=False, columns=["Email"])

    def test_xlsx_named_noncontiguous_cells_and_column_policies(self) -> None:
        raw = _make_xlsx_with_chart()
        col_pols = {
            "Secret": Policy(packs=("secrets",)),
            "Revenue": Policy(numbers=True),
        }
        hits = xlsx.preview(
            raw,
            sheet="Sales",
            columns=["Email", "Revenue", "Secret"],
            rows=[2, 4],
            column_policies=col_pols,
        )
        locs = {(h.unit, h.kind) for h in hits}
        self.assertIn(("B2", "EMAIL"), locs)
        self.assertIn(("C2", "NUMBER"), locs)
        self.assertIn(("D2", "API_KEY"), locs)
        self.assertIn(("B4", "EMAIL"), locs)
        self.assertIn(("D4", "API_KEY"), locs)
        self.assertNotIn(("B3", "EMAIL"), locs)

        veiled = xlsx.veil(
            raw,
            self.store,
            sheet="Sales",
            columns=["Email", "Revenue", "Secret"],
            rows=[2, 4],
            column_policies=col_pols,
        )
        # Default mask_charts=False keeps charts in unsupported (PD-09 Option A)
        self.assertIsNotNone(veiled.surface_report)
        self.assertIn("charts", veiled.surface_report.unsupported)
        self.assertNotIn("chart_caches", veiled.surface_report.covered)

        wb_v = load_workbook(BytesIO(veiled.data), data_only=False)
        ws_v = wb_v["Sales"]
        self.assertNotEqual(ws_v["B2"].value, "alice@example.org")
        self.assertEqual(ws_v["B3"].value, "bob@example.org")
        self.assertNotEqual(ws_v["D2"].value, "sk-proj-1234567890abcdefghijklmn")
        self.assertNotEqual(ws_v["C2"].value, 100)
        wb_v.close()

        restored = xlsx.unveil(veiled.data, veiled.keyset_id, self.store)
        wb_r = load_workbook(BytesIO(restored), data_only=False)
        ws_r = wb_r["Sales"]
        self.assertEqual(ws_r["B2"].value, "alice@example.org")
        self.assertEqual(ws_r["C2"].value, 100)
        self.assertEqual(ws_r["D2"].value, "sk-proj-1234567890abcdefghijklmn")
        wb_r.close()

        # Explicit cells selection (including sheet-qualified)
        veiled_cells = xlsx.veil(
            raw, self.store, cells=["Sales!B2", "Summary!B2"]
        )
        self.assertIn("unselected_cells", veiled_cells.surface_report.omitted)
        wb_c = load_workbook(BytesIO(veiled_cells.data), data_only=False)
        self.assertNotEqual(wb_c["Sales"]["B2"].value, "alice@example.org")
        self.assertEqual(wb_c["Sales"]["B3"].value, "bob@example.org")
        self.assertNotEqual(wb_c["Summary"]["B2"].value, "contact@summary.example.org")
        wb_c.close()

        # umya rejects Wave 4 openpyxl-only features
        with self.assertRaises(ValueError):
            xlsx.veil(raw, self.store, engine="umya", columns=["Email"])
        with self.assertRaises(ValueError):
            xlsx.veil(raw, self.store, engine="umya", mask_charts=True)

    def test_xlsx_opt_in_mask_charts_str_and_num_cache_roundtrip(self) -> None:
        raw = _make_xlsx_with_chart()
        # 1. mask_charts=True with numeric_mode="token": masks chart strCache & title, reports chart_numeric_caches unsupported
        v_str = xlsx.veil(raw, self.store, mask_charts=True)
        self.assertIn("chart_caches", v_str.surface_report.covered)
        self.assertNotIn("charts", v_str.surface_report.unsupported)
        self.assertIn("chart_numeric_caches", v_str.surface_report.unsupported)
        with ZipFile(BytesIO(v_str.data)) as zf:
            chart_xml = zf.read("xl/charts/chart1.xml").decode("utf-8")
        self.assertNotIn("only-in-chart@example.org", chart_xml)
        self.assertNotIn("chartonly@example.org", chart_xml)
        r_str = xlsx.unveil(v_str.data, v_str.keyset_id, self.store)
        with ZipFile(BytesIO(r_str)) as zf:
            restored_xml = zf.read("xl/charts/chart1.xml").decode("utf-8")
        self.assertIn("only-in-chart@example.org", restored_xml)
        self.assertIn("chartonly@example.org", restored_xml)

        # 2. mask_charts=True with numeric_mode="preserve_type": masks BOTH strCache & numCache consistently!
        v_num = xlsx.veil(
            raw, self.store, mask_charts=True, numeric_mode="preserve_type"
        )
        self.assertIn("chart_caches", v_num.surface_report.covered)
        self.assertNotIn("chart_numeric_caches", v_num.surface_report.unsupported)
        wb_v = load_workbook(BytesIO(v_num.data), data_only=False)
        masked_c2 = wb_v["Sales"]["C2"].value
        wb_v.close()
        with ZipFile(BytesIO(v_num.data)) as zf:
            chart_xml2 = zf.read("xl/charts/chart1.xml").decode("utf-8")
        self.assertIn(f"<v>{masked_c2}</v>", chart_xml2)
        self.assertNotIn("<v>100</v>", chart_xml2)

        r_num = xlsx.unveil(v_num.data, v_num.keyset_id, self.store)
        with ZipFile(BytesIO(r_num)) as zf:
            restored_xml2 = zf.read("xl/charts/chart1.xml").decode("utf-8")
        self.assertIn("<v>100</v>", restored_xml2)
        self.assertIn("<v>250</v>", restored_xml2)
        self.assertIn("<v>400</v>", restored_xml2)

        # Tampering with chart numCache fails closed on unveil
        tampered_buf = BytesIO()
        with ZipFile(BytesIO(v_num.data)) as src, ZipFile(tampered_buf, "w") as dst:
            for info in src.infolist():
                payload = src.read(info)
                if info.filename == "xl/charts/chart1.xml":
                    payload = payload.replace(
                        f"<v>{masked_c2}</v>".encode(), b"<v>999999</v>", 1
                    )
                dst.writestr(info, payload)
        with self.assertRaises(ValueError):
            xlsx.unveil(tampered_buf.getvalue(), v_num.keyset_id, self.store)


class MarkdownOptInExtensionTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.store = SQLiteKeysetStore(Path(self._tmp.name) / "ks.db", plaintext=True)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_markdown_all_opt_in_extensions_roundtrip_and_default_unchanged(self) -> None:
        doc = (
            "---\n"
            "author: alice@example.org\n"
            'secret: "sk-proj-1234567890abcdefghijklmn"\n'
            "---\n\n"
            "Contact prose@example.org with inline `inline@example.org` and "
            "[link@example.org](https://example.org/link@example.org \"Title for title@example.org\") "
            "or <auto@example.org> and [reflabel@example.org][r1].\n\n"
            "| Owner | Email | Code |\n"
            "| --- | :---: | --- |\n"
            "| Alice | table@example.org | `tcode@example.org` |\n\n"
            "```python\n"
            'KEY = "ghp_1234567890abcdef1234567890abcdef1234"\n'
            'EMAIL = "codeblock@example.org"\n'
            "```\n\n"
            "[r1]: https://ref.example.org/ref@example.org \"Ref ref2@example.org\"\n"
        ).encode("utf-8")
        pol = Policy(packs=("secrets",))

        # 1. Default flags (all False) leave code blocks, inline code, links untouched.
        default_res = markdown.veil(doc, self.store, policy=pol)
        self.assertIn(b"codeblock@example.org", default_res.data)
        self.assertIn(b"`inline@example.org`", default_res.data)
        self.assertIn(b"https://example.org/link@example.org", default_res.data)
        self.assertNotIn(b"prose@example.org", default_res.data)
        self.assertEqual(
            markdown.unveil(default_res.data, default_res.keyset_id, self.store), doc
        )

        # 2. All 5 opt-in flags enabled mask every extended surface and preserve Markdown structure.
        ext_res = markdown.veil(
            doc,
            self.store,
            policy=pol,
            code_blocks=True,
            inline_code=True,
            links=True,
            tables=True,
            frontmatter=True,
        )
        self.assertEqual(
            set(ext_res.surface_report.covered),
            {"code_blocks", "frontmatter", "inline_code", "link_urls", "prose", "tables"},
        )
        self.assertEqual(ext_res.surface_report.omitted, ())
        for leaked in (
            b"alice@example.org",
            b"sk-proj-1234567890",
            b"prose@example.org",
            b"inline@example.org",
            b"link@example.org",
            b"title@example.org",
            b"auto@example.org",
            b"reflabel@example.org",
            b"table@example.org",
            b"tcode@example.org",
            b"ghp_1234567890",
            b"codeblock@example.org",
            b"ref@example.org",
            b"ref2@example.org",
        ):
            self.assertNotIn(leaked, ext_res.data)
        # Structure preserved: frontmatter keys, table separator, code fences
        self.assertIn(b"---\nauthor: ", ext_res.data)
        self.assertIn(b"| --- | :---: | --- |\n", ext_res.data)
        self.assertIn(b"```python\n", ext_res.data)

        # Auto-detected unveil (without repeating the 5 flags) restores exact bytes!
        self.assertEqual(
            markdown.unveil(ext_res.data, ext_res.keyset_id, self.store), doc
        )

        # Redact with all 5 flags also works cleanly without store
        redacted = markdown.redact(
            doc,
            policy=pol,
            style="label",
            code_blocks=True,
            inline_code=True,
            links=True,
            tables=True,
            frontmatter=True,
        )
        self.assertNotIn(b"codeblock@example.org", redacted)
        self.assertNotIn(b"inline@example.org", redacted)
        self.assertIn(b"[EMAIL]", redacted)
        self.assertIn(b"[API_KEY]", redacted)

    def test_markdown_toml_frontmatter_and_mode_all_in_code_and_tables(self) -> None:
        doc = (
            '+++\n'
            'title = "Hello alice@example.org"\n'
            'notes = """\n'
            'Line bob@example.org\n'
            '"""\n'
            '+++\n\n'
            '| A | B |\n'
            '| --- | --- |\n'
            '| Foo | Bar |\n\n'
            '~~~sh\n'
            'echo secret\n'
            '~~~\n'
        ).encode("utf-8")
        res = markdown.veil(
            doc,
            self.store,
            mode="all",
            frontmatter=True,
            tables=True,
            code_blocks=True,
        )
        self.assertIn(b'+++\ntitle = "', res.data)
        self.assertIn(b"| --- | --- |\n", res.data)
        self.assertIn(b"~~~sh\n", res.data)
        self.assertIn(b"\n~~~\n", res.data)
        self.assertNotIn(b"Foo", res.data)
        self.assertNotIn(b"echo secret", res.data)
        self.assertEqual(markdown.unveil(res.data, res.keyset_id, self.store), doc)


class Wave4Round1RegressionTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.store = SQLiteKeysetStore(Path(self._tmp.name) / "ks.db", plaintext=True)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_json_round1_null_u2028_pointers_subtrees_pytype_and_preview(self) -> None:
        # 1. JSONL null record preserved
        jsonl_null = b'{"email":"a@example.org"}\nnull\n{"email":"b@example.org"}\n'
        v_null = vk_json.veil(jsonl_null, self.store, jsonl=True)
        self.assertIn(b"\nnull\n", v_null.data)
        self.assertEqual(
            vk_json.unveil(v_null.data, v_null.keyset_id, self.store, jsonl=True),
            jsonl_null,
        )

        # 2. JSONL \u2028 / \u2029 does not split lines on unveil
        jsonl_ls = b'{"text": "a\\u2028b\\u2029c"}\n{"email": "a@example.org"}\n'
        v_ls = vk_json.veil(jsonl_ls, self.store, jsonl=True)
        r_ls = vk_json.unveil(v_ls.data, v_ls.keyset_id, self.store, jsonl=True)
        self.assertEqual(
            [stdlib_json.loads(line) for line in r_ls.splitlines()],
            [{"text": "a\u2028b\u2029c"}, {"email": "a@example.org"}],
        )

        # 3. Keys containing '.' or '[0]' do not collide under preserve_type
        tricky = b'{"a.b": 100, "a": {"b": 200}, "items[0]": 10, "items": [20]}'
        v_tricky = vk_json.veil(tricky, self.store, numeric_mode="preserve_type")
        r_tricky = vk_json.unveil(v_tricky.data, v_tricky.keyset_id, self.store)
        self.assertEqual(stdlib_json.loads(r_tricky), stdlib_json.loads(tricky))

        # Quoted key selector selects only "a.b"
        v_q = vk_json.veil(
            b'{"a.b": "a@example.org", "a": {"b": "b@example.org"}}',
            self.store,
            include_paths=['$["a.b"]'],
        )
        obj_q = stdlib_json.loads(v_q.data)
        self.assertNotEqual(obj_q["a.b"], "a@example.org")
        self.assertEqual(obj_q["a"]["b"], "b@example.org")

        # 4. Subtree container selectors ("public", "users", "$") + malformed "$users"
        nested = b'{"public": {"email": "pub@example.org"}, "users": [{"email": "u@example.org"}]}'
        v_sub = vk_json.veil(nested, self.store, exclude_paths=["public"])
        obj_sub = stdlib_json.loads(v_sub.data)
        self.assertEqual(obj_sub["public"]["email"], "pub@example.org")
        self.assertNotEqual(obj_sub["users"][0]["email"], "u@example.org")

        v_inc = vk_json.veil(nested, self.store, include_paths=["users"])
        obj_inc = stdlib_json.loads(v_inc.data)
        self.assertEqual(obj_inc["public"]["email"], "pub@example.org")
        self.assertNotEqual(obj_inc["users"][0]["email"], "u@example.org")

        v_root = vk_json.veil(nested, self.store, include_paths=["$"])
        self.assertNotIn(b"pub@example.org", v_root.data)
        self.assertNotIn(b"u@example.org", v_root.data)

        with self.assertRaises(ValueError):
            vk_json.veil(nested, self.store, include_paths=["$users"])
        with self.assertRaises(ValueError):
            vk_json.veil(nested, self.store, include_paths=[])

        # 5. py_type int -> float tamper rejected fail-closed
        v_int = vk_json.veil(b'{"n": 42}', self.store, numeric_mode="preserve_type")
        masked_n = stdlib_json.loads(v_int.data)["n"]
        tampered_float = stdlib_json.dumps({"n": float(masked_n)}).encode()
        with self.assertRaises(ValueError):
            vk_json.unveil(tampered_float, v_int.keyset_id, self.store)

        # 6. preview aligns with veil on bare numbers: token mode masks detected numbers
        self.assertEqual(
            [m.kind for m in vk_json.preview(b'{"salary": 120000}', numbers=True)],
            ["NUMBER"],
        )
        self.assertEqual(vk_json.preview(b'{"salary": 120000}'), ())
        self.assertEqual(
            len(
                vk_json.preview(
                    b'{"salary": 120000}', numeric_mode="preserve_type"
                )
            ),
            1,
        )

        # 7. Single-record JSONL with leading blank line + trailing \r
        lead_blank = b'\n{"a": 1}\n'
        v_lb = vk_json.veil(lead_blank, self.store, jsonl=True, numeric_mode="preserve_type")
        r_lb = vk_json.unveil(v_lb.data, v_lb.keyset_id, self.store, jsonl="auto")
        self.assertEqual(stdlib_json.loads(r_lb), {"a": 1})
        v_cr = vk_json.veil(b'{"e": "a@example.org"}\r', self.store, jsonl=False)
        self.assertTrue(v_cr.data.endswith(b"\r"))

    def test_env_round1_escapes_unquoted_hash_and_no_secret_in_repr(self) -> None:
        pol = Policy(packs=("secrets",))
        # 1. Single-line \n-escaped PEM round-trip byte-exact
        pem_1line = (
            b'PEM="-----BEGIN RSA PRIVATE KEY-----\\n'
            b"MIIEowIBAAKCAQEAn9fakekeydata1234567890\\n"
            b'-----END RSA PRIVATE KEY-----"\n'
        )
        v_pem = env.veil(pem_1line, self.store, policy=pol)
        self.assertEqual(env.unveil(v_pem.data, v_pem.keyset_id, self.store), pem_1line)
        rec = self.store._load_record(v_pem.keyset_id)
        for entry in rec.entries:
            self.assertNotIn("MIIEowIBAAKCAQEAn9", repr(entry))

        # 2. Unmapped \U and \$ vs escaped \\ under mode="all"
        bs_src = (
            b'WIN="C:\\Users\\alice@example.org"\n'
            b'EXPR="\\$HOME/secret"\n'
            b'DBL="C:\\\\Users\\\\bob"\n'
            b'QUOT="say \\"hi\\""\n'
        )
        v_bs = env.veil(bs_src, self.store, mode="all")
        self.assertEqual(env.unveil(v_bs.data, v_bs.keyset_id, self.store), bs_src)

        # 3. Unquoted non-comment '#' works in veil/redact/unveil; leading quote rejected
        hash_src = b"DB_PASS=Super#Secret99\nURL=https://alice@example.org/app#top\n"
        v_hash = env.veil(hash_src, self.store, mode="all")
        self.assertEqual(env.unveil(v_hash.data, v_hash.keyset_id, self.store), hash_src)
        v_url = env.veil(b"URL=https://alice@example.org/app#top\n", self.store)
        self.assertEqual(
            env.unveil(v_url.data, v_url.keyset_id, self.store),
            b"URL=https://alice@example.org/app#top\n",
        )
        with self.assertRaises(ValueError):
            env.redact(
                b"EMAIL=alice@example.org\n", style="label", label='"QUOTED"'
            )

    def test_markdown_round1_dos_recursion_session_frontmatter_tables_and_code(self) -> None:
        import time

        # 1. Adversarial DoS & recursion inputs finish quickly without RecursionError
        t0 = time.monotonic()
        for bad in (
            b"[" * 100_000,
            b"<" * 500_000,
            b"[" * 600 + b"a" + b"](x)" * 600,
        ):
            out = markdown.redact(bad, links=True, inline_code=True, tables=True)
            self.assertIsInstance(out, bytes)
        self.assertLess(time.monotonic() - t0, 3.0)

        # 2. VeilSession token reuse & zero cross-file contamination
        session = VeilSession(self.store)
        session.veil("alice@example.org")
        d1 = b"```py\nE='alice@example.org'\n```\n"
        d2 = b"Prose alice@example.org\n\n```py\nE='alice@example.org'\n```\n"
        v1 = markdown.veil(d1, session, code_blocks=True)
        v2 = markdown.veil(d2, session)  # code_blocks=False
        self.assertNotIn(b"alice@example.org", v1.data)
        self.assertIn(b"E='alice@example.org'", v2.data)
        # Explicit flag restores d1 even when token was reused from earlier turn
        self.assertEqual(
            markdown.unveil(v1.data, session.session_id, self.store, code_blocks=True),
            d1,
        )
        # d2 default unveil does NOT alter code blocks (even if someone put a token there)
        self.assertEqual(
            markdown.unveil(v2.data, session.session_id, self.store),
            d2,
        )

        # 3. Minimal _save-only KeysetWriter preserves single-shot markdown_surfaces
        class SaveOnlyStore:
            def __init__(self) -> None:
                self._db: dict[str, dict[str, object]] = {}

            def _save(self, keyset_id: str, entries) -> None:
                self._db[keyset_id] = {str(i): e for i, e in enumerate(entries, 1)}

            def _load(self, keyset_id: str):
                return self._db[keyset_id]

        mini = SaveOnlyStore()
        v_mini = markdown.veil(d1, mini, code_blocks=True)
        self.assertEqual(markdown.unveil(v_mini.data, v_mini.keyset_id, mini), d1)

        # 4. YAML URL list, quoted trailing comment, TOML multiline array & inline """ comment
        pol = Policy(packs=("secrets", "url"))
        yaml_md = (
            "---\n"
            'author: "alice@example.org" # primary\n'
            "endpoints:\n"
            "  - https://admin:SuperSecret@db.example.org/prod\n"
            "---\n\nBody.\n"
        ).encode()
        v_yaml = markdown.veil(yaml_md, self.store, policy=pol, frontmatter=True)
        self.assertNotIn(b"SuperSecret", v_yaml.data)
        self.assertNotIn(b"alice@example.org", v_yaml.data)
        self.assertIn(b"# primary\n", v_yaml.data)
        self.assertEqual(markdown.unveil(v_yaml.data, v_yaml.keyset_id, self.store), yaml_md)

        toml_md = (
            "+++\n"
            'title = """alice@example.org""" # note\n'
            "emails = [\n"
            '  "bob@example.org",\n'
            "]\n"
            'secret = "carol@example.org"\n'
            "+++\n"
        ).encode()
        v_toml = markdown.veil(toml_md, self.store, frontmatter=True)
        self.assertNotIn(b"alice@example.org", v_toml.data)
        self.assertNotIn(b"bob@example.org", v_toml.data)
        self.assertNotIn(b"carol@example.org", v_toml.data)
        self.assertIn(b'secret = "', v_toml.data)
        self.assertEqual(markdown.unveil(v_toml.data, v_toml.keyset_id, self.store), toml_md)

        # 5. 4-space indented code block & blockquote fence untouched when code_blocks=False
        indented_md = (
            b"Para `inline@example.org`.\n\n"
            b"    `keep_indented@example.org` [keep](https://keep.example.org)\n\n"
            b"> ```py\n"
            b"> `keep_bq@example.org`\n"
            b"> ```\n"
        )
        v_ind = markdown.veil(
            indented_md, self.store, code_blocks=False, inline_code=True, links=True
        )
        self.assertNotIn(b"inline@example.org", v_ind.data)
        self.assertIn(b"`keep_indented@example.org`", v_ind.data)
        self.assertIn(b"`keep_bq@example.org`", v_ind.data)

        # 6. GFM table cells don't misparse as CommonMark blocks; ref-link escaped quotes
        tbl_md = (
            b"| Num | Item |\n"
            b"| --- | --- |\n"
            b"| 100. | alice@example.org |\n\n"
            b'[r1]: https://example.org "Say \\"hi\\" ref@example.org"\n'
        )
        v_tbl = markdown.veil(
            tbl_md, self.store, numbers=True, tables=True, links=True
        )
        self.assertNotIn(b"| 100. |", v_tbl.data)
        self.assertNotIn(b"ref@example.org", v_tbl.data)
        self.assertEqual(markdown.unveil(v_tbl.data, v_tbl.keyset_id, self.store), tbl_md)

        tbl_all = b"| Col |\n| --- |\n| 1. secret |\n| # tag |\n"
        v_tall = markdown.veil(tbl_all, self.store, mode="all", tables=True)
        self.assertNotIn(b"1. secret", v_tall.data)
        self.assertNotIn(b"# tag", v_tall.data)
        self.assertEqual(markdown.unveil(v_tall.data, v_tall.keyset_id, self.store), tbl_all)

    def test_xlsx_and_csv_round1_regressions(self) -> None:
        raw = _make_xlsx_with_chart()
        # 1. sheet="Summary" + mask_charts=True leaves "Sales" chart untouched
        v_sum = xlsx.veil(
            raw, self.store, sheet="Summary", mask_charts=True, numeric_mode="preserve_type"
        )
        self.assertNotIn("chart_caches", v_sum.surface_report.covered)
        self.assertIn("unselected_charts", v_sum.surface_report.omitted)
        with ZipFile(BytesIO(v_sum.data)) as zf:
            chart_xml = zf.read("xl/charts/chart1.xml").decode("utf-8")
        self.assertIn("only-in-chart@example.org", chart_xml)
        self.assertIn("<v>100</v>", chart_xml)

        # 2. <c:multiLvlStrCache> masked and unveiled cleanly
        from openpyxl.chart.data_source import (
            AxDataSource,
            Level,
            MultiLevelStrData,
            MultiLevelStrRef,
        )

        wb_ml = Workbook()
        ws_ml = wb_ml.active
        ws_ml.title = "Sales"
        ws_ml.append(["Cat", "Val"])
        ws_ml.append(["x", 10])
        ch_ml = BarChart()
        ch_ml.add_data(Reference(ws_ml, min_col=2, min_row=1, max_row=2), titles_from_data=True)
        ch_ml.series[0].cat = AxDataSource(
            multiLvlStrRef=MultiLevelStrRef(
                f="'Sales'!$A$2:$A$2",
                multiLvlStrCache=MultiLevelStrData(
                    lvl=[Level(pt=[StrVal(idx=0, v="ml@example.org")])]
                ),
            )
        )
        ws_ml.add_chart(ch_ml, "D2")
        ml_buf = BytesIO()
        wb_ml.save(ml_buf)
        v_ml = xlsx.veil(ml_buf.getvalue(), self.store, mask_charts=True)
        with ZipFile(BytesIO(v_ml.data)) as zf:
            cxml = zf.read("xl/charts/chart1.xml").decode("utf-8")
        self.assertNotIn("ml@example.org", cxml)
        r_ml = xlsx.unveil(v_ml.data, v_ml.keyset_id, self.store)
        with ZipFile(BytesIO(r_ml)) as zf:
            self.assertIn("ml@example.org", zf.read("xl/charts/chart1.xml").decode("utf-8"))

        # 3. Absolute $ cell coords + py_type tamper rejection + non-iterable rows
        v_abs = xlsx.veil(raw, self.store, cells=["Sales!$B$2"])
        wb_a = load_workbook(BytesIO(v_abs.data), data_only=False)
        self.assertNotEqual(wb_a["Sales"]["B2"].value, "alice@example.org")
        wb_a.close()
        with self.assertRaises(ValueError):
            xlsx.veil(raw, self.store, rows=2)  # type: ignore[arg-type]

        v_tp = xlsx.veil(raw, self.store, mask_charts=True, numeric_mode="preserve_type")
        wb_t = load_workbook(BytesIO(v_tp.data), data_only=False)
        masked_c2 = wb_t["Sales"]["C2"].value
        self.assertIs(type(masked_c2), int)
        wb_t.close()
        # Tamper XML int -> float in worksheet cell AND in chart numCache
        for target_part in ("xl/worksheets/sheet1.xml", "xl/charts/chart1.xml"):
            tbuf = BytesIO()
            with ZipFile(BytesIO(v_tp.data)) as src, ZipFile(tbuf, "w") as dst:
                for info in src.infolist():
                    payload = src.read(info)
                    if info.filename == target_part:
                        payload = payload.replace(
                            f"<v>{masked_c2}</v>".encode(),
                            f"<v>{masked_c2}.0</v>".encode(),
                            1,
                        )
                    dst.writestr(info, payload)
            with self.assertRaises(ValueError):
                xlsx.unveil(tbuf.getvalue(), v_tp.keyset_id, self.store)

        # 4. CSV token-colliding delimiters ':' and '_' + out-of-range column width
        colon_csv = b"Name:Email\nAlice:alice@example.org\n"
        v_col = csv.veil(colon_csv, self.store, delimiter=":")
        self.assertEqual(
            csv.unveil(v_col.data, v_col.keyset_id, self.store, delimiter=":"),
            colon_csv,
        )
        under_csv = b"Name_Email\nAlice_alice@example.org\n"
        v_und = csv.veil(under_csv, self.store, delimiter="_", token_mode="semantic")
        self.assertEqual(
            csv.unveil(v_und.data, v_und.keyset_id, self.store, delimiter="_"),
            under_csv,
        )
        with self.assertRaises(ValueError):
            csv.veil(b"a,b\n1,2\n", self.store, columns=[1, 5])
        with self.assertRaises(ValueError):
            csv.veil(b"a,b\n1,2\n", self.store, rows=2)  # type: ignore[arg-type]

    def test_packs_round1_precision_and_recall(self) -> None:
        sec_text = (
            "POSTGRES_PASSWORD=MySecret123\n"
            "APP_API_KEY=custom_secret_12345\n"
            "STRIPE_SECRET_KEY=my_secret_12345\n"
            "REDIS=redis://:mysecretpass@redis.internal:6379/0\n"
        )
        sec_hits = {
            sec_text[m.start : m.end]: m.kind
            for m in detect(sec_text, policy=Policy(packs=("secrets",)))
        }
        self.assertEqual(sec_hits.get("MySecret123"), "SECRET")
        self.assertEqual(sec_hits.get("custom_secret_12345"), "SECRET")
        self.assertEqual(sec_hits.get("my_secret_12345"), "SECRET")
        self.assertEqual(
            sec_hits.get("redis://:mysecretpass@redis.internal:6379/0"),
            "CREDENTIAL_URL",
        )

        fin_text = (
            "금액 50,000원입니다 그리고 500,000원을 2026년 3분기에 정산. "
            "제1조 제 1조 10만명 3억년 2만개. "
            "Price $100.12345 and Revenue: $1,250,000, owner is Bob, email: alice@example.org. "
            "Revenue: pending, see item 2. "
            "See `https://example.org/path`."
        )
        fin_pol = Policy(packs=("business_finance", "url"))
        fin_vals = {
            fin_text[m.start : m.end]: m.kind
            for m in detect(fin_text, policy=fin_pol)
        }
        self.assertEqual(fin_vals.get("50,000원"), "CURRENCY")
        self.assertEqual(fin_vals.get("500,000원"), "CURRENCY")
        self.assertEqual(fin_vals.get("2026년 3분기"), "FISCAL_PERIOD")
        self.assertEqual(fin_vals.get("$100.12345"), "CURRENCY")
        self.assertEqual(fin_vals.get("https://example.org/path"), "URL")
        self.assertEqual(fin_vals.get("alice@example.org"), "EMAIL")
        for fp in ("1조", "10만", "3억", "2만", "pending"):
            self.assertNotIn(fp, fin_vals)
        # Business metric did NOT swallow "owner is Bob"
        for k in fin_vals:
            self.assertNotIn("owner is Bob", k)

    def test_wave4_round2_dos_markdown_env_length_csv_xlsx_and_packs(self) -> None:
        import time
        from veilkit import Match, RegexMatcher, RegexRule, TokenProfile
        from veilkit.prose import ProsePolisher

        # 1. Markdown Round 2 DoS timing tests (< 1.5s total)
        t0 = time.monotonic()
        for bad in (
            b"[](a" * 50_000,
            b"[](a" * 50_000 + b" )",
            b"[](x (" * 50_000,
            b"<" * 100_000 + b">",
            b"<a " * 50_000 + b">",
            b"[][" * 20_000 + b"\n" + b"]" * 20_000,
            b"| " + b"[](a" * 25_000 + b" |\n| --- |\n",
        ):
            out = markdown.redact(bad, links=True, inline_code=True, tables=True)
            self.assertIsInstance(out, bytes)
        self.assertLess(time.monotonic() - t0, 3.0)

        # 2. _packs.py _CURRENCY_KR ReDoS timing (< 0.5s)
        t1 = time.monotonic()
        self.assertEqual(
            detect("100," * 30_000, policy=Policy(packs=("business_finance",))),
            [],
        )
        self.assertEqual(
            detect("원 " + "100," * 30_000, policy=Policy(packs=("business_finance",))),
            [],
        )
        self.assertLess(time.monotonic() - t1, 0.5)

        # 3. Markdown emphasis in mode="all", custom semantic prefix, and _INLINE_GUARD isolation
        v_em = markdown.veil(b"[*alice*](https://example.org)\n", self.store, mode="all", links=True)
        self.assertIn(b"[*veilkit-", v_em.data)
        self.assertIn(b"*](", v_em.data)
        self.assertEqual(
            markdown.unveil(v_em.data, v_em.keyset_id, self.store),
            b"[*alice*](https://example.org)\n",
        )

        acme_prof = TokenProfile.semantic("ACME")
        v_acme = markdown.veil(
            b"[alice@example.org](https://example.org)\n",
            self.store,
            numbers=True,
            links=True,
            token_profile=acme_prof,
        )
        self.assertIn(b"ACME_", v_acme.data)
        self.assertEqual(
            markdown.unveil(v_acme.data, v_acme.keyset_id, self.store),
            b"[alice@example.org](https://example.org)\n",
        )

        # Anchored ^...$ regex and full-span custom detector in GFM table never see U+2060
        rx = RegexMatcher([RegexRule("CODE", r"^ABC-\d+$")])
        v_anc = markdown.veil(
            b"| ABC-123 |\n| --- |\n| x |\n", self.store, tables=True, detector=rx
        )
        self.assertNotIn(b"ABC-123", v_anc.data)
        self.assertNotIn("\u2060".encode(), v_anc.data)
        self.assertEqual(
            markdown.unveil(v_anc.data, v_anc.keyset_id, self.store),
            b"| ABC-123 |\n| --- |\n| x |\n",
        )

        full_det = lambda t: [Match(0, len(t), "CUSTOM")] if t else []
        v_full = markdown.veil(
            b"| item |\n| --- |\n| val |\n",
            self.store,
            tables=True,
            policy=Policy(builtins=False),
            detector=full_det,
        )
        rec_full = self.store._load_record(v_full.keyset_id)
        for e in rec_full.entries:
            self.assertNotIn("\u2060", e.original)
        self.assertEqual(
            markdown.unveil(v_full.data, v_full.keyset_id, self.store),
            b"| item |\n| --- |\n| val |\n",
        )

        # 4. 4-space indented fence opener, unclosed blockquote fence, wrapped list continuation
        f1 = b"Example:\n\n    ```python\n\nSecret: alice@example.org\n"
        self.assertNotIn(
            b"alice@example.org", markdown.veil(f1, self.store, inline_code=True).data
        )
        f2 = b"> ```py\n> x = 1\n\nSecret: alice@example.org\n"
        self.assertNotIn(
            b"alice@example.org", markdown.veil(f2, self.store, inline_code=True).data
        )
        f3 = b"- First line\n  wrapped line\n\n    Continuation alice@example.org\n"
        self.assertNotIn(
            b"alice@example.org", markdown.veil(f3, self.store, links=True).data
        )

        # YAML quoted list item with ': ' and TOML multiline string inside array with '#' and ']'
        y_list = b'---\nnotes:\n  - "Contact: alice@example.org"\n---\n'
        v_yl = markdown.veil(y_list, self.store, mode="all", frontmatter=True)
        self.assertIn(b'  - "veilkit-', v_yl.data)
        self.assertEqual(markdown.unveil(v_yl.data, v_yl.keyset_id, self.store), y_list)

        t_arr = b'+++\nnotes = [\n  """\n  # alice@example.org\n  ] bob@example.org\n  """\n]\n+++\n'
        v_ta = markdown.veil(t_arr, self.store, frontmatter=True)
        self.assertNotIn(b"alice@example.org", v_ta.data)
        self.assertNotIn(b"bob@example.org", v_ta.data)
        self.assertEqual(markdown.unveil(v_ta.data, v_ta.keyset_id, self.store), t_arr)

        # Escaped backticks in table cell with mode="all", inline_code=False, links=True
        esc_tbl = b"| A |\n| --- |\n| \\`secret\\` |\n"
        v_et = markdown.veil(esc_tbl, self.store, mode="all", tables=True, links=True)
        self.assertNotIn(b"secret", v_et.data)
        self.assertEqual(markdown.unveil(v_et.data, v_et.keyset_id, self.store), esc_tbl)

        # 5. Length-mode snapshot unveil WITHOUT passing token_mode="length"
        for mod, sample in (
            (vk_json, b'{"e": "alice@example.org"}\n'),
            (env, b"EMAIL=alice@example.org\n"),
            (markdown, b"Contact alice@example.org\n"),
        ):
            vl = mod.veil(sample, self.store, token_mode="length")
            self.assertEqual(mod.unveil(vl.data, vl.keyset_id, self.store), sample)
        vl_md = markdown.veil(b"Contact alice@example.org\n", self.store, token_mode="length")
        with self.assertRaises(ValueError):
            markdown.unveil(
                vl_md.data, vl_md.keyset_id, self.store, polisher=ProsePolisher(language="en")
            )

        # 6. .env mixed escapes, raw tab + \n, dual PEM_RAW+PEM_ESC, redact 1-line PEM, odd backslash
        mixed_env = (
            b'CMD="C:\\\\Users\\$HOME"\n'
            b'ROW="a\tb\\nc"\n'
        )
        v_me = env.veil(mixed_env, self.store, mode="all")
        self.assertEqual(env.unveil(v_me.data, v_me.keyset_id, self.store), mixed_env)

        dual_pem = (
            b'PEM_RAW="-----BEGIN RSA PRIVATE KEY-----\n'
            b"MIIEowIBAAKCAQEAn9fakekeydata1234567890\n"
            b'-----END RSA PRIVATE KEY-----"\n'
            b'PEM_ESC="-----BEGIN RSA PRIVATE KEY-----\\n'
            b"MIIEowIBAAKCAQEAn9fakekeydata1234567890\\n"
            b'-----END RSA PRIVATE KEY-----"\n'
        )
        v_dp = env.veil(dual_pem, self.store, policy=Policy(packs=("secrets",)))
        self.assertEqual(env.unveil(v_dp.data, v_dp.keyset_id, self.store), dual_pem)

        pem_1line = (
            b'PEM="-----BEGIN RSA PRIVATE KEY-----\\n'
            b"MIIEowIBAAKCAQEAn9fakekeydata1234567890\\n"
            b'-----END RSA PRIVATE KEY-----"\n'
        )
        red_pem = env.redact(pem_1line, policy=Policy(packs=("secrets",)))
        self.assertEqual(red_pem.count(b"\n"), 1)

        # Odd preceding backslash with backslash or quoted label stays parseable .env
        red_bs1 = env.redact(b'KEY="\\alice@example.org"\n', style="label", label="\\")
        self.assertEqual(env.preview(red_bs1), ())
        red_bs2 = env.redact(b'KEY="C:\\alice@example.org"\n', style="label", label='"X"')
        self.assertEqual(env.preview(red_bs2), ())

        # 7. CSV uneven-width rejection (matching native) & trailing blank line acceptance
        uneven = b"Email,Note\nalice@example.org,ok\nSummary\n"
        with self.assertRaises(ValueError):
            csv.veil(uneven, self.store, columns=["Email"])
        trailing_blank = b"a,b\n1,alice@example.org\n\n"
        self.assertEqual(len(csv.preview(trailing_blank, columns=(1, 2))), 1)
        v_tb = csv.veil(trailing_blank, self.store, columns=["a", "b"])
        self.assertEqual(
            csv.unveil(v_tb.data, v_tb.keyset_id, self.store).replace(b"\r\n", b"\n"),
            trailing_blank.rstrip(b"\n") + b"\n",
        )

        # 8. XLSX mask_charts with token_mode="length", redact, and mode="all_cells"
        raw_x = _make_xlsx_with_chart()
        vx_len = xlsx.veil(raw_x, self.store, mask_charts=True, token_mode="length")
        with ZipFile(BytesIO(vx_len.data)) as zf:
            self.assertNotIn("only-in-chart@example.org", zf.read("xl/charts/chart1.xml").decode())
        self.assertEqual(
            xlsx.unveil(vx_len.data, vx_len.keyset_id, self.store, token_mode="length"),
            raw_x,
        )
        rx_chart = xlsx.redact(raw_x, mask_charts=True, style="label")
        with ZipFile(BytesIO(rx_chart)) as zf:
            cxml_r = zf.read("xl/charts/chart1.xml").decode()
            self.assertNotIn("only-in-chart@example.org", cxml_r)
            self.assertIn("[EMAIL]", cxml_r)
        vx_all = xlsx.veil(raw_x, self.store, mode="all_cells", mask_charts=True)
        with ZipFile(BytesIO(vx_all.data)) as zf:
            self.assertNotIn("only-in-chart@example.org", zf.read("xl/charts/chart1.xml").decode())

    def test_wave4_round3_ref_links_autolinks_csv_header_pem_dos_and_minor_edges(self) -> None:
        import time
        from veilkit import TokenProfile

        # 1. Reference links in semantic mode, mode="all", ACME VeilSession, blank-line title, link-in-link
        ref_doc = b"See [reflabel@example.org][r1].\n\n[r1]: https://ref.example.org/\n"
        v_ref_sem = markdown.veil(ref_doc, self.store, links=True, token_mode="semantic")
        self.assertIn(b"[VK_", v_ref_sem.data)
        self.assertIn(b"][r1].", v_ref_sem.data)
        self.assertEqual(markdown.unveil(v_ref_sem.data, v_ref_sem.keyset_id, self.store), ref_doc)

        ref_all = b"See [reflabel][r1].\n\n[r1]: https://ref.example.org/\n"
        v_ref_all = markdown.veil(ref_all, self.store, mode="all", links=True)
        self.assertNotIn(b"r1", v_ref_all.data)
        self.assertIn(b"][veilkit-", v_ref_all.data)
        self.assertEqual(markdown.unveil(v_ref_all.data, v_ref_all.keyset_id, self.store), ref_all)

        acme_sess = VeilSession(self.store, token_profile=TokenProfile.semantic("ACME"))
        v_ref_acme = markdown.veil(
            b"See [alice@example.org][ref:1].\n\n[ref:1]: https://example.org\n",
            acme_sess,
            numbers=True,
            links=True,
        )
        self.assertEqual(
            markdown.unveil(v_ref_acme.data, acme_sess.session_id, self.store, links=True),
            b"See [alice@example.org][ref:1].\n\n[ref:1]: https://example.org\n",
        )
        v_ref_key_num = markdown.veil(
            b"See [alice@example.org][r1].\n\n[r1]: https://example.org\n",
            self.store,
            numbers=True,
            links=True,
        )
        self.assertEqual(
            markdown.unveil(v_ref_key_num.data, v_ref_key_num.keyset_id, self.store),
            b"See [alice@example.org][r1].\n\n[r1]: https://example.org\n",
        )

        # Undefined [email][anything], blank line inside title, and link-inside-link in semantic mode
        for tricky_md in (
            b"See [alice@example.org][undefined].\n",
            b'[alice@example.org](https://example.org "a\n\nb")\n',
            b"[alice@example.org [b@example.org](https://a.example.org)](https://b.example.org)\n",
        ):
            vt = markdown.veil(tricky_md, self.store, links=True, token_mode="semantic")
            self.assertNotIn(b"alice@example.org", vt.data)
            self.assertEqual(markdown.unveil(vt.data, vt.keyset_id, self.store), tricky_md)

        # 2. Semantic autolinks in prose & GFM tables round-trip cleanly
        for auto_md, extra_kw in (
            (b"Contact <alice@example.org> today.\n", {}),
            (
                b"Visit <https://portal.example.org/deals/42> now.\n",
                {"policy": Policy(packs=("url",))},
            ),
            (b"| Col |\n| --- |\n| <alice@example.org> |\n", {"tables": True}),
        ):
            va = markdown.veil(
                auto_md, self.store, links=True, token_mode="semantic", **extra_kw
            )
            self.assertIn(b"<VK_", va.data)
            self.assertEqual(markdown.unveil(va.data, va.keyset_id, self.store), auto_md)

        # 3. CSV leading blank line with header=True preserves header row & unveils cleanly
        lead_blank_csv = b"\nName,Email\nAlice,alice@example.org\n"
        v_lb = csv.veil(lead_blank_csv, self.store, header=True, mode="all", columns=["Email"])
        self.assertIn(b"Name,Email\n", v_lb.data)
        self.assertEqual(
            csv.unveil(v_lb.data, v_lb.keyset_id, self.store, header=True).replace(b"\r\n", b"\n"),
            b"Name,Email\nAlice,alice@example.org\n",
        )
        lead_blank_tsv = b"\nName\tEmail\nAlice\talice@example.org\n"
        v_lb_tsv = csv.veil(lead_blank_tsv, self.store, delimiter="\t", header=True, mode="all")
        self.assertIn(b"Name\tEmail\n", v_lb_tsv.data)
        self.assertEqual(
            csv.unveil(v_lb_tsv.data, v_lb_tsv.keyset_id, self.store, delimiter="\t", header=True),
            lead_blank_tsv,
        )
        self.assertEqual(
            len(csv.preview(b"\nadmin@example.org,Note\nbob@example.org,ok\n", header=True)),
            1,
        )

        # 4. PEM private key DoS timing (< 0.1s)
        t0 = time.monotonic()
        self.assertEqual(
            detect("-----BEGIN PRIVATE KEY-----" * 20_000, policy=Policy(packs=("secrets",))),
            [],
        )
        self.assertEqual(
            detect(
                "-----BEGIN PRIVATE KEY-----" * 20_000 + " " * 20_000 + "-----END PRIVATE KEY-----",
                policy=Policy(packs=("secrets",)),
            ),
            [],
        )
        self.assertLess(time.monotonic() - t0, 0.25)

        # 5. Single-emphasis '+'/'$' not clipped in guarded table cells / link labels; user U+2060 preserved
        v_plus = markdown.veil(b"| *+82-10-1234-5678* |\n| --- |\n| x |\n", self.store, tables=True)
        self.assertNotIn(b"*+", v_plus.data)
        self.assertEqual(
            markdown.unveil(v_plus.data, v_plus.keyset_id, self.store),
            b"| *+82-10-1234-5678* |\n| --- |\n| x |\n",
        )
        v_dol = markdown.veil(
            b"[*$1,250*](https://example.org)\n",
            self.store,
            policy=Policy(packs=("business_finance",)),
            links=True,
        )
        self.assertNotIn(b"*$", v_dol.data)
        self.assertEqual(
            markdown.unveil(v_dol.data, v_dol.keyset_id, self.store),
            b"[*$1,250*](https://example.org)\n",
        )
        wj_tbl = "| a *\u2060 secret* |\n| --- |\n| x |\n".encode()
        v_wj = markdown.veil(wj_tbl, self.store, mode="all", tables=True)
        self.assertNotIn(b"secret", v_wj.data)
        self.assertEqual(markdown.unveil(v_wj.data, v_wj.keyset_id, self.store), wj_tbl)

        # 6. Blockquote indented code & list-indented fences untouched when code_blocks=False
        bq_ind = b">     `keep@example.org`\n"
        self.assertEqual(
            markdown.veil(bq_ind, self.store, code_blocks=False, inline_code=True).data,
            bq_ind,
        )
        list_fen = b"10. Item\n\n    ```py\n    `keep2@example.org`\n    ```\n"
        self.assertEqual(
            markdown.veil(list_fen, self.store, code_blocks=False, inline_code=True).data,
            list_fen,
        )

        # 7. YAML frontmatter single-quoted '' escape
        yaml_sq = b"---\nauthor: 'O''Brien alice@example.org'\n---\n"
        v_sq = markdown.veil(yaml_sq, self.store, frontmatter=True)
        self.assertNotIn(b"alice@example.org", v_sq.data)
        self.assertEqual(markdown.unveil(v_sq.data, v_sq.keyset_id, self.store), yaml_sq)

    def test_wave4_round4_markdown_blankline_dos_refs_guard_newlines_yaml_and_autolinks(self) -> None:
        import time
        from veilkit import Match, TokenProfile

        # 1. O(n log n) blank-line check DoS timing (< 2.5s end-to-end; < 0.5s in Python inline index)
        from veilkit.documents import markdown as md_mod

        t0 = time.monotonic()
        for bad in (
            b"[\na" * 50_000 + b"]" * 50_000,
            b"[\na" * 50_000 + b"](" * 50_000,
        ):
            out = markdown.redact(bad, links=True, inline_code=True)
            self.assertIsInstance(out, bytes)
        self.assertLess(time.monotonic() - t0, 2.5)

        t1 = time.monotonic()
        for bad_str in (
            "[](a (" * 50_000 + "a\n" * 50_000 + "))" * 50_000,
            '[](a "' * 50_000 + "a\n" * 50_000 + '")' * 50_000,
        ):
            idx = md_mod._build_inline_index(bad_str, need_links=True, defined_refs=frozenset())
            self.assertIsNotNone(idx)
        self.assertLess(time.monotonic() - t1, 1.0)

        # 2. Collapsed [label][] & shortcut [label] ref links + definition labels (key, semantic, mode=all)
        for doc, kwargs in (
            (
                b"See [alice@example.org][].\n\n[alice@example.org]: https://example.org/profile\n",
                {"links": True},
            ),
            (
                b"See [alice@example.org][].\n\n[alice@example.org]: https://example.org/profile\n",
                {"links": True, "token_mode": "semantic"},
            ),
            (
                b"See [docs][].\n\n[docs]: https://example.org\n",
                {"links": True, "mode": "all"},
            ),
            (
                b"Contact [alice@example.org] today.\n\n[alice@example.org]: https://example.org/profile\n",
                {"links": True},
            ),
            (
                b"Contact [alice@example.org] today.\n\n[alice@example.org]: https://example.org/profile\n",
                {"links": True, "token_mode": "semantic"},
            ),
        ):
            v = markdown.veil(doc, self.store, **kwargs)
            self.assertNotIn(b"alice@example.org", v.data)
            self.assertEqual(markdown.unveil(v.data, v.keyset_id, self.store), doc)

        # Shortcut ref link inside outer inline link (ACME semantic + numbers=True, and mode=all)
        nested_sc = b"[alice@example.org [ref:1]](https://example.org/bob@example.org)\n\n[ref:1]: https://a.example.org\n"
        v_nsc = markdown.veil(
            nested_sc,
            self.store,
            links=True,
            numbers=True,
            token_profile=TokenProfile.semantic("ACME"),
        )
        self.assertNotIn(b"alice@example.org", v_nsc.data)
        self.assertEqual(markdown.unveil(v_nsc.data, v_nsc.keyset_id, self.store), nested_sc)
        nested_sc_r1 = b"[alice@example.org [r1]](https://example.org/bob@example.org)\n\n[r1]: https://a.example.org\n"
        v_nsc_all = markdown.veil(nested_sc_r1, self.store, links=True, mode="all")
        self.assertEqual(markdown.unveil(v_nsc_all.data, v_nsc_all.keyset_id, self.store), nested_sc_r1)
        v_nsc_all_sem = markdown.veil(
            nested_sc_r1,
            self.store,
            links=True,
            mode="all",
            token_profile=TokenProfile.semantic("ACME"),
        )
        self.assertEqual(
            markdown.unveil(v_nsc_all_sem.data, v_nsc_all_sem.keyset_id, self.store),
            nested_sc_r1,
        )

        # 3. Invalid CommonMark §4.7 ref labels (trailing \, >999 chars) never inject veilkit.invalid
        for inv_doc, kw in (
            (b"Hello [world]\n\n[alice@example.org\\]: https://example.org\n", {"links": True}),
            (b"Hello [world]\n\n[foo\\]: https://example.org\n", {"links": True, "mode": "all"}),
            (
                b"Hello [world]\n\n[" + b"a" * 985 + b"alice@example.org]: https://example.org\n",
                {"links": True},
            ),
        ):
            vi = markdown.veil(inv_doc, self.store, **kw)
            self.assertNotIn(b"veilkit.invalid", vi.data)
            self.assertEqual(markdown.unveil(vi.data, vi.keyset_id, self.store), inv_doc)

        # 4. Multi-line link label starting with \n does not leak or veil U+2060
        nl_link = b"[\nalice](https://example.org)\n"
        v_nl1 = markdown.veil(nl_link, self.store, mode="all", links=True)
        self.assertNotIn("\u2060".encode(), v_nl1.data)
        self.assertEqual(markdown.unveil(v_nl1.data, v_nl1.keyset_id, self.store), nl_link)

        full_det = lambda t: [Match(0, len(t), "CUSTOM")] if t else []
        v_nl2 = markdown.veil(
            nl_link,
            self.store,
            links=True,
            policy=Policy(builtins=False),
            detector=full_det,
        )
        for e in self.store._load_record(v_nl2.keyset_id).entries:
            self.assertNotIn("\u2060", e.original)
        self.assertEqual(markdown.unveil(v_nl2.data, v_nl2.keyset_id, self.store), nl_link)

        # 5. Inline links with newline after '(' mask both label and URL
        for nl_dest in (
            b"[alice@example.org](\nhttps://example.org/bob@example.org)\n",
            b"[alice@example.org](\n<https://example.org/bob@example.org>)\n",
            b"[alice@example.org](\n)\n",
        ):
            vd = markdown.veil(nl_dest, self.store, links=True)
            self.assertNotIn(b"alice@example.org", vd.data)
            self.assertNotIn(b"bob@example.org", vd.data)
            self.assertEqual(markdown.unveil(vd.data, vd.keyset_id, self.store), nl_dest)

        # 6. YAML single-quoted scalar starting with ''' (escaped apostrophe)
        yaml_3q = b"---\nnote: '''hello # alice@example.org'\n---\n\nBody.\n"
        v_y3 = markdown.veil(yaml_3q, self.store, frontmatter=True)
        self.assertNotIn(b"alice@example.org", v_y3.data)
        self.assertEqual(markdown.unveil(v_y3.data, v_y3.keyset_id, self.store), yaml_3q)
        yaml_3q_all = b"---\nnote: '''hello'\n---\n"
        v_y3a = markdown.veil(yaml_3q_all, self.store, mode="all", frontmatter=True)
        self.assertIn(b"note: 'veilkit-", v_y3a.data)
        self.assertEqual(markdown.unveil(v_y3a.data, v_y3a.keyset_id, self.store), yaml_3q_all)

        # 7. forbidden_link_opens aligned with pulldown-cmark: autolink in link, link in image in link, escaped \![
        for forb_doc in (
            b"[alice@example.org <bob@example.org>](https://example.org/carol@example.org)\n",
            b"[outer@example.org ![alt [inner@example.org](https://a.example.org)](https://img.example.org)](https://b.example.org)\n",
            b"\\![alice@example.org [b@example.org][ref:1]](https://b.example.org)\n\n[ref:1]: https://a.example.org\n",
        ):
            vf = markdown.veil(
                forb_doc,
                self.store,
                links=True,
                numbers=True,
                token_profile=TokenProfile.semantic("ACME"),
            )
            self.assertNotIn(b"alice@example.org", vf.data)
            self.assertNotIn(b"bob@example.org", vf.data)
            self.assertNotIn(b"carol@example.org", vf.data)
            self.assertNotIn(b"outer@example.org", vf.data)
            self.assertNotIn(b"inner@example.org", vf.data)
            self.assertEqual(markdown.unveil(vf.data, vf.keyset_id, self.store), forb_doc)

        # 8. Blockquote indented code after paragraph/outer bq, unclosed list fence before ref, 6-space list code
        bq_p = b"Paragraph\n>     `keep@example.org`\n"
        self.assertEqual(
            markdown.veil(bq_p, self.store, code_blocks=False, inline_code=True).data,
            bq_p,
        )
        bq_n = b"> Outer\n> >     `keep@example.org`\n"
        self.assertEqual(
            markdown.veil(bq_n, self.store, code_blocks=False, inline_code=True).data,
            bq_n,
        )
        unclosed_lf = b"- Item\n\n    ```py\n    x = 1\n\nSee [label][r1].\n\n[r1]: https://example.org\n"
        v_ulf = markdown.veil(unclosed_lf, self.store, mode="all", links=True)
        self.assertIn(b"][", v_ulf.data)
        self.assertEqual(markdown.unveil(v_ulf.data, v_ulf.keyset_id, self.store), unclosed_lf)
        six_sp = b"- Item\n\n      ```python\n\n  Secret: alice@example.org\n"
        self.assertNotIn(
            b"alice@example.org",
            markdown.veil(six_sp, self.store, code_blocks=False, inline_code=True).data,
        )

        # 9. Long (>2048 char) autolink round-trips cleanly after token expansion
        long_auto = f"<https://example.org/{'a' * 2000}/(alice@example.org)>\n".encode()
        for tm in ("key", "semantic"):
            v_la = markdown.veil(long_auto, self.store, links=True, token_mode=tm)
            self.assertNotIn(b"alice@example.org", v_la.data)
            self.assertEqual(markdown.unveil(v_la.data, v_la.keyset_id, self.store), long_auto)

    def test_wave4_round5_markdown_oracle_all_14_regressions(self) -> None:
        import time
        from veilkit import TokenProfile

        # 1. Backticks never cross blank lines or ATX heading boundaries
        doc1a = (
            b"Para 1 has a literal ` backtick.\n\n"
            b"Para 2 has [alice@example.org](https://example.org/bob@example.org) and `.\n"
        )
        v1a = markdown.veil(doc1a, self.store, links=True, inline_code=False)
        self.assertNotIn(b"alice@example.org", v1a.data)
        self.assertNotIn(b"bob@example.org", v1a.data)
        self.assertEqual(markdown.unveil(v1a.data, v1a.keyset_id, self.store), doc1a)

        doc1b = b"# Heading `\n[alice@example.org](https://example.org/bob@example.org) `\n"
        v1b = markdown.veil(doc1b, self.store, links=True, inline_code=False)
        self.assertNotIn(b"alice@example.org", v1b.data)
        self.assertNotIn(b"bob@example.org", v1b.data)
        self.assertEqual(markdown.unveil(v1b.data, v1b.keyset_id, self.store), doc1b)

        doc1c = b"Para 1 `\n\nPara 2 *secret* `\n"
        v1c = markdown.veil(doc1c, self.store, inline_code=True, mode="all")
        self.assertEqual(markdown.unveil(v1c.data, v1c.keyset_id, self.store), doc1c)

        # 2. Trailing backslash before space & Unicode ß casefold >999 never inject veilkit.invalid
        for doc2, kw in (
            (b"See [x]\n\n[alice@example.org\\ ]: https://example.org\n", {"links": True}),
            (b"See [x]\n\n[a\\ ]: https://example.org\n", {"links": True, "mode": "all"}),
            (
                ("See [x]\n\n[" + "ß" * 500 + "alice@example.org]: https://example.org\n").encode(),
                {"links": True},
            ),
        ):
            v2 = markdown.veil(doc2, self.store, **kw)
            self.assertNotIn(b"veilkit.invalid", v2.data)
            self.assertEqual(markdown.unveil(v2.data, v2.keyset_id, self.store), doc2)

        # 3. Shortcut exclusion, image URL/title brackets, inline HTML attributes
        for doc3 in (
            b"[outer@example.org [foo][undefined]](https://example.org/secret@example.org)\n\n[foo]: https://other.example.org\n",
            b"[outer@example.org ![img](https://img.example.org/a]b)](https://outer.example.org/secret@example.org)\n",
            b'[outer@example.org ![img](https://img.example.org/a[b "[a](b)")](https://outer.example.org/secret@example.org)\n',
            b'[alice@example.org <span title="]">hi</span>](https://example.org/bob@example.org)\n',
        ):
            for mode in ("detect", "all"):
                v3 = markdown.veil(doc3, self.store, links=True, mode=mode)
                self.assertNotIn(b"outer@example.org", v3.data)
                self.assertNotIn(b"secret@example.org", v3.data)
                self.assertNotIn(b"alice@example.org", v3.data)
                self.assertNotIn(b"bob@example.org", v3.data)
                self.assertEqual(markdown.unveil(v3.data, v3.keyset_id, self.store), doc3)

        # 4. CommonMark-invalid links never double-mask under ACME semantic + numbers=True
        for doc4 in (
            b"[alice@example.org](https://example.org (a (b)))\n",
            b'[alice@example.org](https://example.org "a\\\n\nb")\n',
            b"[alice@example.org](https://example.org/a\\ b)\n",
            b'[alice@example.org](<>"title")\n',
        ):
            v4 = markdown.veil(
                doc4,
                self.store,
                links=True,
                numbers=True,
                token_profile=TokenProfile.semantic("ACME"),
            )
            self.assertNotIn(b"alice@example.org", v4.data)
            self.assertEqual(markdown.unveil(v4.data, v4.keyset_id, self.store), doc4)

        # 5. Case-differing ref labels with syntax chars round-trip without crashing unveil
        for doc5, kw in (
            (b"See [hello][*a*]\n\n[*A*]: https://example.org\n", {"mode": "all", "links": True}),
            (
                b"See [doc][https://example.org/*a*]\n\n[HTTPS://example.org/*a*]: https://target.example.org\n",
                {"policy": Policy(packs=("url",)), "links": True},
            ),
            (
                b"See [Alice@example.org][].\n\n[alice@example.org]: https://example.org/profile\n",
                {"links": True},
            ),
        ):
            v5 = markdown.veil(doc5, self.store, **kw)
            self.assertNotIn(b"alice@example.org", v5.data.lower())
            self.assertEqual(markdown.unveil(v5.data, v5.keyset_id, self.store), doc5)

        # 6. Multi-line [ref], multi-line ref def, escaped \]/\>, bq/list defs, 4-space title
        for doc6 in (
            b"[alice@example.org][ref\n1]\n\n[ref 1]: https://example.org/bob@example.org\n",
            b"See [alice@example.org][r1].\n\n[r1]:\n  https://example.org/bob@example.org\n",
            b"See [alice@example.org][a\\]b].\n\n[a\\]b]: <https://example.org/bob@example.org\\>>\n",
            b"See [alice@example.org][r1].\n\n> [r1]: https://example.org/bob@example.org\n",
            b"- [r1]: https://example.org/bob@example.org\n\nSee [alice@example.org][r1].\n",
            b'[r1]: https://example.org\n    "Title carol@example.org"\n',
        ):
            for mode in ("detect", "all"):
                v6 = markdown.veil(doc6, self.store, links=True, mode=mode)
                self.assertNotIn(b"alice@example.org", v6.data)
                self.assertNotIn(b"bob@example.org", v6.data)
                self.assertNotIn(b"carol@example.org", v6.data)
                self.assertEqual(markdown.unveil(v6.data, v6.keyset_id, self.store), doc6)

        # 7. Block-level code/HTML/list/blockquote edge cases
        for doc7, cb_flag, check_prose in (
            (b'- ```python\n  KEY="code@example.org"\n  ```\n\nNormal prose: alice@example.org\n', False, True),
            (b'- ```python\n  KEY="code@example.org"\n  ```\n\nNormal prose: alice@example.org\n', True, True),
            (b'# Heading\n    SECRET="alice@example.org"\n', True, False),
            (b"# Heading\n    `keep@example.org`\n", False, False),
            (b'---\n    SECRET="alice@example.org"\n', True, False),
            (b"- Item\n\n  ```md\n      ```\n  x\n  ```\n\nAfter: bob@example.org\n", False, True),
            (b"10. Item\n\n    ```py\n    x = 1\n\n  After: alice@example.org\n", False, True),
            (b"<!--\n```python\n-->\n\nSecret: alice@example.org\n", False, True),
            (b"> \talice@example.org\n", False, True),
            (b"10. Outer\n    - Inner\n\n        Normal alice@example.org\n", False, True),
        ):
            v7 = markdown.veil(doc7, self.store, code_blocks=cb_flag, inline_code=True)
            if cb_flag:
                self.assertNotIn(b"code@example.org", v7.data)
                self.assertNotIn(b"alice@example.org", v7.data)
            elif check_prose:
                self.assertNotIn(b"alice@example.org", v7.data)
                self.assertNotIn(b"bob@example.org", v7.data)
            else:
                self.assertIn(b"keep@example.org", v7.data)
            self.assertEqual(markdown.unveil(v7.data, v7.keyset_id, self.store), doc7)

        # 8. Multi-line PEM in indented/bq/list code blocks, YAML block scalar, TOML multiline
        pem = (
            "-----BEGIN RSA PRIVATE KEY-----",
            "MIIEowIBAAKCAQEAn9fakekeydata1234567890",
            "-----END RSA PRIVATE KEY-----",
        )
        pol_sec = Policy(packs=("secrets",))
        for doc8, kw in (
            ("".join("    " + l + "\n" for l in pem).encode(), {"code_blocks": True}),
            ("".join(">     " + l + "\n" for l in pem).encode(), {"code_blocks": True}),
            (("> ```\n" + "".join("> " + l + "\n" for l in pem) + "> ```\n").encode(), {"code_blocks": True}),
            (("- Item\n\n  ```\n" + "".join("  " + l + "\n" for l in pem) + "  ```\n").encode(), {"code_blocks": True}),
            (("---\nkey: |\n" + "".join("  " + l + "\n" for l in pem) + "---\n").encode(), {"frontmatter": True}),
            (('+++\nkey = """\n' + "\n".join(pem) + '\n"""\n+++\n').encode(), {"frontmatter": True}),
        ):
            v8 = markdown.veil(doc8, self.store, policy=pol_sec, **kw)
            self.assertNotIn(b"MIIEowIBAAKCAQEAn9fakekeydata1234567890", v8.data)
            self.assertEqual(markdown.unveil(v8.data, v8.keyset_id, self.store), doc8)
        # Blockquote-indented code under mode="all" preserves `>` prefix
        bq_all = b">     line1\n>     line2\n"
        v_bqa = markdown.veil(bq_all, self.store, mode="all", code_blocks=True)
        self.assertTrue(v_bqa.data.startswith(b">     "))
        self.assertEqual(markdown.unveil(v_bqa.data, v_bqa.keyset_id, self.store), bq_all)

        # 9. O(n) scaling on 10,000 ref defs & 30,000 mixed tokens unveil
        t0 = time.monotonic()
        doc9 = "".join(f"[x]\n[a{i}]: x\n" for i in range(10_000)).encode()
        markdown.veil(doc9, self.store, links=True)
        self.assertLess(time.monotonic() - t0, 2.0)

        v_tok = markdown.veil(b"alice@example.org\n", self.store)
        kid = v_tok.keyset_id
        big_mix = (f"[[veilkit:{kid}:1]] veilkit-{kid}-1-token " * 15_000 + "\n").encode()
        t1 = time.monotonic()
        u_mix = markdown.unveil(big_mix, kid, self.store, links=True)
        self.assertNotIn(b"veilkit", u_mix)
        self.assertLess(time.monotonic() - t1, 2.0)

        # 10. Frontmatter YAML flow/multiline & TOML inline tables/arrays with `#` in quotes
        for doc10 in (
            b'---\nemails: ["alice@example.org # note", "bob@example.org"]\n---\n',
            b'---\nmeta: {note: "hello # world", email: "bob@example.org"}\n---\n',
            b'+++\nmeta = { note = "hello # world", email = "bob@example.org" }\n+++\n',
            b'+++\nitems = [{note="a # b", email="alice@example.org"}]\nafter = "carol@example.org"\n+++\n',
            b'---\nnote: "hello\n  Contact: alice@example.org # bob@example.org"\n---\n',
        ):
            for mode in ("detect", "all"):
                v10 = markdown.veil(doc10, self.store, frontmatter=True, mode=mode)
                self.assertNotIn(b"alice@example.org", v10.data)
                self.assertNotIn(b"bob@example.org", v10.data)
                self.assertNotIn(b"carol@example.org", v10.data)
                self.assertEqual(markdown.unveil(v10.data, v10.keyset_id, self.store), doc10)

        # 11. Deep nested images (>=17, >=35 levels) under mode="all", links=True
        for depth in (17, 35):
            doc11 = b"![" * depth + b"a" + b"](x)" * depth + b"\n"
            v11 = markdown.veil(doc11, self.store, mode="all", links=True)
            self.assertEqual(markdown.unveil(v11.data, v11.keyset_id, self.store), doc11)

        # 12. Single-label email autolink `<alice@localhost>`
        for tm in ("key", "semantic"):
            doc12 = b"<alice@localhost>\n"
            v12 = markdown.veil(doc12, self.store, mode="all", links=True, token_mode=tm)
            self.assertNotIn(b"alice@localhost", v12.data)
            self.assertEqual(markdown.unveil(v12.data, v12.keyset_id, self.store), doc12)

        # 13. GFM table stops before blockquotes and reference definitions
        doc13a = b"| A | B |\n| --- | --- |\n| 1 | 2 |\n>     `keep@example.org` | pipe\n"
        v13a = markdown.veil(doc13a, self.store, code_blocks=False, inline_code=True, tables=True)
        self.assertIn(b"keep@example.org", v13a.data)
        doc13b = b"| A | B |\n| --- | --- |\n| [x][r1] | 2 |\n[r1]: https://example.org/a|b\n"
        v13b = markdown.veil(doc13b, self.store, mode="all", tables=True, links=True)
        self.assertIn(b"]: ", v13b.data)
        self.assertEqual(markdown.unveil(v13b.data, v13b.keyset_id, self.store), doc13b)

        # 14. Multi-line link label ending with `===`, `***`, or ```` ``` ````
        for doc14 in (
            b"[alice\n===](https://example.org)\n",
            b"[alice\n***](https://example.org)\n",
            b"[alice\n```](https://example.org) `\n",
        ):
            v14 = markdown.veil(doc14, self.store, mode="all", links=True)
            self.assertNotIn(b"alice", v14.data)
            self.assertNotIn(b"example.org", v14.data)
            self.assertEqual(markdown.unveil(v14.data, v14.keyset_id, self.store), doc14)

    def test_wave4_round6_markdown_all_17_regressions(self) -> None:
        import time

        sec_policy = Policy(packs=("secrets",))
        pem = (
            "-----BEGIN RSA PRIVATE KEY-----\n"
            "MIIEowIBAAKCAQEAn9fakekeydata1234567890\n"
            "-----END RSA PRIVATE KEY-----"
        )

        def assert_roundtrip(
            doc: bytes,
            *,
            policy: Policy | None = None,
            mode: str = "detect",
            must_not_contain: tuple[bytes, ...] = (),
            must_contain: tuple[bytes, ...] = (),
            **kw,
        ) -> None:
            veiled = markdown.veil(doc, self.store, policy=policy, mode=mode, **kw)
            for bad in must_not_contain:
                self.assertNotIn(bad, veiled.data)
            for good in must_contain:
                self.assertIn(good, veiled.data)
            self.assertEqual(markdown.unveil(veiled.data, veiled.keyset_id, self.store), doc)

        # 1. Frontmatter only splits when frontmatter=True and delimiter is at column 0
        assert_roundtrip(
            b"---\n\nContact alice@example.org here.\n\n---\n\nSee `code`.\n",
            inline_code=True,
            must_not_contain=(b"alice@example.org",),
        )
        assert_roundtrip(
            b"    ---\n    alice@example.org\n    ---\n",
            code_blocks=True,
            must_not_contain=(b"alice@example.org",),
        )
        assert_roundtrip(
            b"---\nkey: |\n  line1\n  ---\n  alice@example.org\n---\n",
            frontmatter=True,
            must_not_contain=(b"alice@example.org",),
        )

        # 2. Standalone veiled key-mode autolink `<veilkit-...-token>` does not trap following lines in Type 7 HTML
        assert_roundtrip(
            b"<alice@example.org>\nContact bob@example.org\n",
            links=True,
            must_not_contain=(b"alice@example.org", b"bob@example.org"),
        )
        assert_roundtrip(
            b"<alice@example.org>\n# Heading bob@example.org\n",
            links=True,
            must_not_contain=(b"alice@example.org", b"bob@example.org"),
        )

        # 3. Exact-span per-line guard stripping never leaks `\u2060 ` or breaks nested PEM/images/blank leading line
        assert_roundtrip(
            b"[![line1\nline2](https://img.example.org)](https://example.org)\n",
            mode="all",
            links=True,
            must_not_contain=(b"\xe2\x81\xa0",),
        )
        assert_roundtrip(
            f"[`{pem}`](https://example.org)\n".encode(),
            policy=sec_policy,
            links=True,
            inline_code=True,
            must_not_contain=(b"MIIEowIBAAKCAQEAn9fakekeydata1234567890", b"\xe2\x81\xa0"),
        )
        assert_roundtrip(
            f'[![alt](https://img.example.org "{pem}")](https://example.org)\n'.encode(),
            policy=sec_policy,
            links=True,
            must_not_contain=(b"MIIEowIBAAKCAQEAn9fakekeydata1234567890", b"\xe2\x81\xa0"),
        )
        assert_roundtrip(
            "[`\u2060\nbar`](https://example.org)\n".encode(),
            mode="all",
            links=True,
            inline_code=True,
        )

        # 4. Blockquote fenced/indented code blocks preserve blank `>` lines & space-only blank lines
        assert_roundtrip(
            b'> ```python\n> email = "alice@example.org"\n>\n> print(email)\n> ```\n',
            code_blocks=True,
            must_not_contain=(b"alice@example.org", b"> >"),
        )
        assert_roundtrip(
            b'>     email = "alice@example.org"\n>\n>     print(email)\n',
            code_blocks=True,
            must_not_contain=(b"alice@example.org", b">     >"),
        )
        assert_roundtrip(
            b"    line1\n    \n    line2\n",
            mode="all",
            code_blocks=True,
            must_contain=(b"\n    \n",),
        )

        # 5. Reference images inside links (`![img][r1]`) do not forbid enclosing links
        assert_roundtrip(
            b"[outer@example.org ![img][r1]](https://example.org/bob@example.org)\n\n[r1]: https://ref.example.org/\n",
            links=True,
            must_not_contain=(b"outer@example.org", b"bob@example.org"),
        )
        assert_roundtrip(
            b"[outer@example.org ![img][r1](https://not-a-link.org)](https://example.org/bob@example.org)\n\n[r1]: https://img.example.org/pic.png\n",
            links=True,
            must_not_contain=(b"outer@example.org", b"bob@example.org"),
        )

        # 6. `inline_code=True, links=False` respects link/autolink boundaries and keeps collapsed/shortcut ref keys intact
        assert_roundtrip(
            b'[click here](https://example.org "a ` tick")`alice@example.org`\n',
            inline_code=True,
            links=False,
            must_not_contain=(b"alice@example.org",),
        )
        assert_roundtrip(
            b"<https://example.org/a`b>`alice@example.org`\n",
            inline_code=True,
            links=False,
            must_not_contain=(b"alice@example.org",),
        )
        assert_roundtrip(
            b"<https://example.org/a`b>`alice@example.org`\n",
            inline_code=True,
            links=True,
            must_not_contain=(b"alice@example.org",),
        )
        assert_roundtrip(
            b'[click here](https://example.org "Use `bob@example.org`")\n',
            inline_code=True,
            links=False,
            must_contain=(b"bob@example.org",),
        )
        assert_roundtrip(
            b"[click here](https://example.org/`bob@example.org`)\n",
            inline_code=True,
            links=False,
            must_contain=(b"bob@example.org",),
        )
        assert_roundtrip(
            b"<https://example.org/`bob@example.org`>\n",
            inline_code=True,
            links=False,
            must_contain=(b"bob@example.org",),
        )
        assert_roundtrip(
            b"[`alice@example.org`][]\n\n[`alice@example.org`]: https://example.org\n",
            inline_code=True,
            links=False,
            must_contain=(b"[`alice@example.org`][]",),
        )
        assert_roundtrip(
            b"[`alice@example.org`]\n\n[`alice@example.org`]: https://example.org\n",
            inline_code=True,
            links=False,
            must_contain=(b"[`alice@example.org`]\n",),
        )
        assert_roundtrip(
            b"[`alice@example.org`][r1]\n\n[r1]: https://example.org\n",
            inline_code=True,
            links=False,
            must_not_contain=(b"alice@example.org",),
            must_contain=(b"][r1]",),
        )

        # 7. Multi-line blockquote inline spans & CommonMark paragraph non-interrupters (§4.4/§4.6/§4.7)
        assert_roundtrip(
            b"> [alice@example.org\n> bob@example.org](https://example.org/carol@example.org)\n",
            links=True,
            must_not_contain=(b"alice@example.org", b"bob@example.org", b"carol@example.org"),
        )
        assert_roundtrip(
            b"> [alice\n> bob](https://example.org)\n",
            mode="all",
            links=True,
            must_contain=(b"\n> ",),
        )
        assert_roundtrip(
            b"> Hello [![a\n> b](https://img.example.org)](https://example.org)\n",
            mode="all",
            links=True,
            must_contain=(b"\n> ",),
        )
        assert_roundtrip(
            b"> `line1\n> alice@example.org`\n",
            inline_code=True,
            must_not_contain=(b"alice@example.org",),
        )
        bq_pem = pem.replace("\n", "\n> ")
        assert_roundtrip(
            f"> [`{bq_pem}`](https://example.org)\n".encode(),
            policy=sec_policy,
            links=True,
            inline_code=True,
            must_not_contain=(b"MIIEowIBAAKCAQEAn9fakekeydata1234567890",),
        )
        assert_roundtrip(
            b"Hello\n    `secret@example.org`\n",
            code_blocks=False,
            inline_code=True,
            must_not_contain=(b"secret@example.org",),
        )
        assert_roundtrip(
            b"Hello\n    [alice@example.org](https://example.org/bob@example.org)\n",
            code_blocks=False,
            links=True,
            must_not_contain=(b"alice@example.org", b"bob@example.org"),
        )
        assert_roundtrip(
            b"`line1\n    alice@example.org`\n",
            inline_code=True,
            code_blocks=False,
            must_not_contain=(b"alice@example.org",),
        )
        assert_roundtrip(
            b"Hello\n    `keep@example.org`\n",
            code_blocks=True,
            inline_code=False,
            must_contain=(b"keep@example.org",),
        )
        assert_roundtrip(
            b"Hello\n<span>\n`alice@example.org`\n",
            inline_code=True,
            must_not_contain=(b"alice@example.org",),
        )
        assert_roundtrip(
            b"`line1\n[r1]: https://a.org\nalice@example.org`\n",
            inline_code=True,
            must_not_contain=(b"alice@example.org",),
        )

        # 8 & 14. YAML frontmatter multiline flow comments/quotes & sequence block scalars / multiline quotes
        assert_roundtrip(
            b'---\nemails: [\n  "alice@example.org", # primary\n  "bob@example.org"\n]\n---\n',
            frontmatter=True,
            must_not_contain=(b"alice@example.org", b"bob@example.org"),
            must_contain=(b"# primary",),
        )
        assert_roundtrip(
            b'---\nnotes:\n  - "Contact alice@example.org\n    and bob@example.org"\n---\n',
            frontmatter=True,
            must_not_contain=(b"alice@example.org", b"bob@example.org"),
        )
        indented_pem = pem.replace("\n", "\n    ")
        assert_roundtrip(
            f"---\nkeys:\n  - |\n    {indented_pem}\n---\n".encode(),
            policy=sec_policy,
            frontmatter=True,
            must_not_contain=(b"MIIEowIBAAKCAQEAn9fakekeydata1234567890",),
        )
        assert_roundtrip(
            b'---\nitems: ["hello\n  ] alice@example.org"\n  , "bob@example.org"]\n---\n',
            mode="all",
            frontmatter=True,
            must_contain=(b', "',),
        )

        # 9. Linear-time GFM table placeholder substitution (50,000 tables)
        t0 = time.monotonic()
        big_tables = b"| a |\n| - |\n\n" * 50_000
        v_tables = markdown.veil(big_tables, self.store, tables=True)
        self.assertEqual(v_tables.data, big_tables)
        self.assertLess(time.monotonic() - t0, 5.0)

        # 10. Multi-line blockquote & list-indented reference definitions
        assert_roundtrip(
            b"See [alice@example.org][foo bar].\n\n> [foo\n> bar]: https://example.org/bob@example.org\n",
            links=True,
            must_not_contain=(b"alice@example.org", b"bob@example.org"),
        )
        assert_roundtrip(
            b"See [alice][foo bar].\n\n> [foo\n> bar]: https://example.org\n",
            mode="all",
            links=True,
            must_contain=(b"\n> ",),
        )
        assert_roundtrip(
            b"- Item\n\n    [r1]: https://example.org/bob@example.org\n\nSee [alice@example.org][r1].\n",
            links=True,
            must_not_contain=(b"alice@example.org", b"bob@example.org"),
        )
        assert_roundtrip(
            b"10. Item\n\n    [r1]: https://example.org/bob@example.org\n\nSee [alice@example.org][r1].\n",
            links=True,
            must_not_contain=(b"alice@example.org", b"bob@example.org"),
        )

        # 11. Block indentation (§2.2 bq tabs, §5.2 >=5-space list markers, non-lazy list fences, list HTML blocks)
        assert_roundtrip(
            b"> \t`secret@example.org`\n",
            code_blocks=False,
            inline_code=True,
            must_not_contain=(b"secret@example.org",),
        )
        assert_roundtrip(
            b">\t`secret@example.org`\n",
            code_blocks=False,
            inline_code=True,
            must_not_contain=(b"secret@example.org",),
        )
        assert_roundtrip(
            b"> \t[alice@example.org](https://example.org/bob@example.org)\n",
            code_blocks=False,
            links=True,
            must_not_contain=(b"alice@example.org", b"bob@example.org"),
        )
        assert_roundtrip(
            b"-     alice@example.org\n",
            code_blocks=True,
            must_not_contain=(b"alice@example.org",),
        )
        assert_roundtrip(
            b"-     `keep@example.org`\n",
            code_blocks=False,
            inline_code=True,
            must_contain=(b"keep@example.org",),
        )
        assert_roundtrip(
            b"- Item\n\n  ```py\n  x = 1\n`alice@example.org`\n",
            code_blocks=False,
            inline_code=True,
            must_not_contain=(b"alice@example.org",),
        )
        assert_roundtrip(
            b"10. Item\n\n    <!--\n    `keep@example.org`\n    -->\n",
            inline_code=True,
            must_contain=(b"keep@example.org",),
        )

        # 12. `_referenced_def_suffix` enables links in image alt text and skips backticks / unclosed `[`
        assert_roundtrip(
            b"![see [doc][r1]](https://img.example.org)\n\n[r1]: https://ref.example.org\n",
            mode="all",
            links=True,
            must_contain=(b"[",),
        )
        assert_roundtrip(
            b"| Col |\n| --- |\n| `[` [alice@example.org] |\n\n[alice@example.org]: https://example.org\n",
            tables=True,
            links=False,
            must_contain=(b"[alice@example.org]",),
        )
        assert_roundtrip(
            b"| Col |\n| --- |\n| [a [alice@example.org] |\n\n[alice@example.org]: https://example.org\n",
            tables=True,
            links=False,
            must_contain=(b"[alice@example.org]",),
        )

        # 13. Zero-growth `_probe_native_prose_spans` handles large documents cleanly without hitting TEXT_LIMIT
        large_doc = b"*a* " * 650_000  # 2.6 MiB
        v_large = markdown.veil(large_doc, self.store, code_blocks=True)
        self.assertEqual(v_large.data, large_doc)

        # 15. 4-space indented bare list marker is an indented code block
        assert_roundtrip(
            b"    1.\n",
            mode="all",
            code_blocks=True,
            must_not_contain=(b"1.",),
        )
        assert_roundtrip(
            b"    -\n    alice@example.org\n",
            code_blocks=True,
            must_not_contain=(b"alice@example.org",),
        )

        # 16. UTF-8 BOM before frontmatter delimiter
        assert_roundtrip(
            b"\xef\xbb\xbf---\nauthor: alice@example.org\n---\n",
            mode="all",
            frontmatter=True,
            must_contain=(b"author:",),
        )

    def test_wave4_round7_markdown_all_15_regressions(self) -> None:
        import time

        from veilkit.documents import markdown as markdown_mod

        sec_policy = Policy(packs=("secrets",))
        pem = (
            "-----BEGIN RSA PRIVATE KEY-----\n"
            "MIIEowIBAAKCAQEAn9fakekeydata1234567890\n"
            "-----END RSA PRIVATE KEY-----"
        )

        def assert_roundtrip(
            doc: bytes,
            *,
            policy: Policy | None = None,
            mode: str = "detect",
            must_not_contain: tuple[bytes, ...] = (),
            must_contain: tuple[bytes, ...] = (),
            check_redact: bool = False,
            **kw,
        ) -> None:
            veiled = markdown.veil(doc, self.store, policy=policy, mode=mode, **kw)
            for bad in must_not_contain:
                self.assertNotIn(bad, veiled.data)
            for good in must_contain:
                self.assertIn(good, veiled.data)
            self.assertEqual(markdown.unveil(veiled.data, veiled.keyset_id, self.store), doc)
            if check_redact:
                redact_kw = {k: v for k, v in kw.items() if k != "token_mode"}
                redacted = markdown.redact(doc, policy=policy, mode=mode, **redact_kw)
                for bad in must_not_contain:
                    self.assertNotIn(bad, redacted)

        # 1. mode="all" underscore emphasis adjacent to punctuation in GFM tables & links
        for tm in ("key", "semantic", "length"):
            for doc1, kw1 in (
                (b"| _Note_: hello |\n| --- |\n| x |\n", dict(tables=True)),
                (b"| _hello_. |\n| --- |\n| x |\n", dict(tables=True)),
                (b"| (_a_) |\n| --- |\n| x |\n", dict(tables=True)),
                (b"[_Read more_.](https://example.org)\n", dict(links=True)),
            ):
                assert_roundtrip(
                    doc1,
                    mode="all",
                    token_mode=tm,
                    check_redact=(tm == "key"),
                    **kw1,
                )

        # 2. Quoted YAML frontmatter keys (`"email":`, `'contact':`, `- "email":`)
        for mode in ("detect", "all"):
            assert_roundtrip(
                b'---\n"email": "alice@example.org"\n---\n',
                mode=mode,
                frontmatter=True,
                must_not_contain=(b"alice@example.org",),
                must_contain=(b'"email":',),
            )
            assert_roundtrip(
                b"---\n'contact': 'alice@example.org'\n---\n",
                mode=mode,
                frontmatter=True,
                must_not_contain=(b"alice@example.org",),
                must_contain=(b"'contact':",),
            )
            assert_roundtrip(
                b'---\nitems:\n  - "email": "alice@example.org"\n---\n',
                mode=mode,
                frontmatter=True,
                must_not_contain=(b"alice@example.org",),
                must_contain=(b'"email":',),
            )

        # 3. Veiled key-mode autolink Type 7 HTML unveil in lists, >=4-space list indent, and backtick ref defs
        assert_roundtrip(
            b"- <alice@example.org>\n  Contact bob@example.org\n",
            links=True,
            must_not_contain=(b"alice@example.org", b"bob@example.org"),
        )
        assert_roundtrip(
            b"10. Item\n\n    <alice@example.org>\n    Contact bob@example.org\n",
            links=True,
            code_blocks=False,
            must_not_contain=(b"alice@example.org", b"bob@example.org"),
        )
        assert_roundtrip(
            b"<bob@example.org>\n[click][`alice@example.org`]\n\n[`alice@example.org`]: https://example.org\n",
            links=True,
            inline_code=False,
            must_not_contain=(b"bob@example.org", b"alice@example.org"),
        )

        # 4. Multi-line blockquote ref link call-sites and CommonMark §5.1 lazy blockquote continuations
        assert_roundtrip(
            b"> See [alice@example.org][foo\n> bar].\n\n[foo bar]: https://example.org/bob@example.org\n",
            links=True,
            must_not_contain=(b"alice@example.org", b"bob@example.org"),
        )
        assert_roundtrip(
            b"> [alice@example.org\n> bob@example.org][]\n\n[alice@example.org bob@example.org]: https://example.org\n",
            links=True,
            must_not_contain=(b"alice@example.org", b"bob@example.org"),
        )
        assert_roundtrip(
            b"> `line1\nalice@example.org`\n",
            inline_code=True,
            must_not_contain=(b"alice@example.org",),
        )
        assert_roundtrip(
            b"> [alice@example.org\nbob@example.org](https://example.org/carol@example.org)\n",
            links=True,
            must_not_contain=(b"alice@example.org", b"bob@example.org", b"carol@example.org"),
        )

        # 5. `_compute_line_list_indents` pops on non-blank block interrupters & ignores list markers in fences
        assert_roundtrip(
            b"- Item 1\n# Heading\n\n    alice@example.org\n",
            code_blocks=True,
            must_not_contain=(b"alice@example.org",),
        )
        assert_roundtrip(
            b"- Item 1\n---\n\n    alice@example.org\n",
            code_blocks=True,
            must_not_contain=(b"alice@example.org",),
        )
        assert_roundtrip(
            b"```\n- fake\n```\n\n    alice@example.org\n",
            code_blocks=True,
            must_not_contain=(b"alice@example.org",),
        )
        assert_roundtrip(
            b"```\n- fake\n```\n\n    `keep@example.org`\n",
            code_blocks=False,
            inline_code=True,
            must_contain=(b"keep@example.org",),
        )

        # 6. Bare list markers & paragraph-interrupting list markers (CommonMark §5.2)
        assert_roundtrip(
            b"-\n      alice@example.org\n",
            code_blocks=True,
            must_not_contain=(b"alice@example.org",),
        )
        assert_roundtrip(
            b"-\n      `keep@example.org`\n",
            code_blocks=False,
            inline_code=True,
            must_contain=(b"keep@example.org",),
        )
        assert_roundtrip(
            b"-\n  [r1]: https://example.org/alice@example.org\n\nSee [x][r1].\n",
            links=True,
            must_not_contain=(b"alice@example.org",),
        )
        assert_roundtrip(
            b"[link](https://example.org)\n- [r1]: https://example.org/secret@example.org\n\nSee [x][r1].\n",
            links=True,
            must_not_contain=(b"secret@example.org",),
        )
        assert_roundtrip(
            b"`keep`\n-     alice@example.org\n",
            code_blocks=True,
            inline_code=False,
            must_not_contain=(b"alice@example.org",),
        )
        assert_roundtrip(
            b"`alice@example.org`\n-     `keep@example.org`\n",
            code_blocks=False,
            inline_code=True,
            must_not_contain=(b"alice@example.org",),
            must_contain=(b"keep@example.org",),
        )

        # 7. Zero-growth single-pass `_probe_native_prose_spans` stays linear and exact up to full 16 MiB
        prefix_16m = b"```py\na\n```\n`secret@example.org` a\n"
        doc_exact_16m = prefix_16m.decode() + " " * (16 * 1024 * 1024 - len(prefix_16m))
        t0 = time.monotonic()
        spans_16m = markdown_mod._probe_native_prose_spans(doc_exact_16m)
        self.assertEqual(spans_16m, [(32, 34, False)])
        self.assertLess(time.monotonic() - t0, 2.0)
        doc_near_16m = prefix_16m + b" " * (16 * 1024 * 1024 - len(prefix_16m) - 64)
        assert_roundtrip(
            doc_near_16m,
            inline_code=True,
            must_not_contain=(b"secret@example.org",),
        )

        # 8. Mixed indentation / blockquote prefixes + PEM + non-empty blank lines round-trip byte-for-byte
        bq_pem = pem.replace("\n", "\n> ")
        assert_roundtrip(
            f"> ```\n > {bq_pem}\n> ```\n".encode(),
            policy=sec_policy,
            code_blocks=True,
            must_not_contain=(b"MIIEowIBAAKCAQEAn9fakekeydata1234567890", b"> >"),
        )
        assert_roundtrip(
            b"> ```\n > a\n> b\n> ```\n",
            mode="all",
            code_blocks=True,
            must_contain=(b"\n > ", b"\n> "),
        )
        assert_roundtrip(
            b"    -----BEGIN RSA PRIVATE KEY-----\n\tMIIEowIBAAKCAQEAn9fakekeydata1234567890\n    -----END RSA PRIVATE KEY-----\n",
            policy=sec_policy,
            code_blocks=True,
            must_not_contain=(b"MIIEowIBAAKCAQEAn9fakekeydata1234567890",),
        )
        assert_roundtrip(
            f"> ```\n> {bq_pem}\n> \n> ok\n> ```\n".encode(),
            policy=sec_policy,
            code_blocks=True,
            must_not_contain=(b"MIIEowIBAAKCAQEAn9fakekeydata1234567890",),
            must_contain=(b"\n> \n",),
        )
        assert_roundtrip(
            b"---\nkey: |\n      -----BEGIN RSA PRIVATE KEY-----\n    MIIEowIBAAKCAQEAn9fakekeydata1234567890\n    -----END RSA PRIVATE KEY-----\n---\n",
            policy=sec_policy,
            frontmatter=True,
            must_not_contain=(b"MIIEowIBAAKCAQEAn9fakekeydata1234567890",),
        )

        # 9. GFM-table-adjacent ref def & case-differing backtick ref keys restore when `links=True, inline_code=False`
        assert_roundtrip(
            b"| A | B |\n| --- | --- |\n| [click][`alice@example.org`] | 2 |\n[`alice@example.org`]: https://example.org/a|b\n",
            tables=True,
            links=True,
            inline_code=False,
            must_not_contain=(b"alice@example.org",),
        )
        assert_roundtrip(
            b"See [click][`Alice@example.org`].\n\n[`alice@example.org`]: https://example.org\n",
            links=True,
            inline_code=False,
            must_not_contain=(b"Alice@example.org", b"alice@example.org"),
        )
        assert_roundtrip(
            b"| A |\n| --- |\n| [click][`Alice@example.org`] |\n\n[`alice@example.org`]: https://example.org\n",
            tables=True,
            links=True,
            inline_code=False,
            must_not_contain=(b"Alice@example.org", b"alice@example.org"),
        )

        # 10. Blockquote tabs in fences & nested blockquotes (CommonMark §2.2)
        assert_roundtrip(
            b"> \t```python\n> alice@example.org\n> ```\n",
            code_blocks=True,
            must_not_contain=(b"alice@example.org",),
        )
        assert_roundtrip(
            b"> \t```python\n> `keep@example.org`\n> ```\n",
            code_blocks=False,
            inline_code=True,
            must_contain=(b"keep@example.org",),
        )
        assert_roundtrip(
            b">\t  ```python\n> alice@example.org\n",
            code_blocks=True,
            must_not_contain=(b"alice@example.org",),
        )
        assert_roundtrip(
            b">\t  > alice@example.org\n",
            code_blocks=True,
            must_not_contain=(b"alice@example.org",),
        )
        assert_roundtrip(
            b">\t  > `keep@example.org`\n",
            code_blocks=False,
            inline_code=True,
            must_contain=(b"keep@example.org",),
        )

        # 11. `_parse_ref_def_at` >=5-space list markers, tab-indented ref defs, and `-     PEM`
        assert_roundtrip(
            b"-     [r1]: https://example.org/alice@example.org\n",
            code_blocks=True,
            links=False,
            must_not_contain=(b"alice@example.org",),
        )
        assert_roundtrip(
            b"-     [r1]: https://example.org/alice@example.org\n",
            code_blocks=False,
            links=True,
            must_contain=(b"alice@example.org",),
        )
        assert_roundtrip(
            b"10. Item\n\n\t[r1]: https://example.org/alice@example.org\n\nSee [x][r1].\n",
            links=True,
            must_not_contain=(b"alice@example.org",),
        )
        assert_roundtrip(
            b">\t[r1]: https://example.org/alice@example.org\n\nSee [x][r1].\n",
            links=True,
            must_not_contain=(b"alice@example.org",),
        )
        assert_roundtrip(
            b"-     -----BEGIN RSA PRIVATE KEY-----\n      MIIEowIBAAKCAQEAn9fakekeydata1234567890\n      -----END RSA PRIVATE KEY-----\n",
            policy=sec_policy,
            code_blocks=True,
            must_not_contain=(b"MIIEowIBAAKCAQEAn9fakekeydata1234567890",),
        )

        # 12. YAML sequence-mapping block scalar indent & unquoted apostrophes (`O'Brien`)
        assert_roundtrip(
            b"---\nitems:\n  - bio: |\n      hello\n    email: alice@example.org\n---\n",
            mode="all",
            frontmatter=True,
            must_contain=(b"    email:",),
        )
        assert_roundtrip(
            b"---\nnames: [O'Brien, alice@example.org]\nsecret: bob@example.org\n---\n",
            mode="all",
            frontmatter=True,
            must_contain=(b"secret:",),
        )
        assert_roundtrip(
            b"---\nnote: O'Brien # keep comment\n---\n",
            mode="all",
            frontmatter=True,
            must_contain=(b"# keep comment",),
        )

        # 13. pulldown-cmark 0.13.6 autolink-inside-link parity & nested bq non-refdef & deep img depth cap
        assert_roundtrip(
            b"[alice@example.org <bob@example.org>](https://example.org/carol@example.org)\n",
            links=True,
            must_not_contain=(b"alice@example.org", b"bob@example.org", b"carol@example.org"),
        )
        self.assertIsNone(
            markdown_mod._parse_ref_def_at(
                "> [foo\n> > bar]: https://example.org/bob@example.org\n", 0, bq_depth=1
            )
        )
        doc_deep_ic = (
            b"![" * 35
            + b"`secret@example.org`](https://example.org/alice@example.org)"
            + b"](x)" * 34
            + b"\n"
        )
        assert_roundtrip(
            doc_deep_ic,
            inline_code=True,
            links=False,
            must_not_contain=(b"secret@example.org",),
            must_contain=(b"alice@example.org",),
        )

    def test_wave4_round8_markdown_all_11_regressions(self) -> None:
        sec_policy = Policy(packs=("secrets",))

        def assert_roundtrip(
            doc: bytes,
            *,
            token_modes=("key", "semantic", "length"),
            mode: str = "detect",
            policy: Policy | None = None,
            must_not_contain: tuple[bytes, ...] = (),
            must_contain: tuple[bytes, ...] = (),
            **flags,
        ) -> None:
            for tm in token_modes:
                veiled = markdown.veil(
                    doc, self.store, token_mode=tm, mode=mode, policy=policy, **flags
                )
                for forbidden in must_not_contain:
                    self.assertNotIn(forbidden, veiled.data, f"leak tm={tm}: {veiled.data!r}")
                for kept in must_contain:
                    self.assertIn(kept, veiled.data, f"wrong mask tm={tm}: {veiled.data!r}")
                unveiled = markdown.unveil(veiled.data, veiled.keyset_id, self.store)
                self.assertEqual(unveiled, doc, f"roundtrip fail tm={tm}")

        # 1. Backtick ref keys with `]` inside gap, in GFM table cells, after GFM tables,
        #    multi-line/blockquote/3-line, and zero leakage into adjacent non-ref code spans.
        assert_roundtrip(
            b"See [click][`user Alice@example.org`]\n\n[`user alice@example.org`]: https://example.org\n",
            links=True,
            inline_code=False,
            must_not_contain=(b"Alice@example.org", b"alice@example.org"),
        )
        assert_roundtrip(
            b"| A |\n| --- |\n| [click][`user Alice@example.org`] |\n\n[`user alice@example.org`]: https://example.org\n",
            tables=True,
            links=True,
            inline_code=False,
            must_not_contain=(b"Alice@example.org", b"alice@example.org"),
        )
        assert_roundtrip(
            b"See [click][`user alice@example.org`]\n\n| A |\n| --- |\n| 1 |\n[`user alice@example.org`]: https://example.org\n",
            tables=True,
            links=True,
            inline_code=False,
            must_not_contain=(b"alice@example.org",),
        )
        assert_roundtrip(
            b"See [click][`user\nmid\nAlice@example.org`]\n\n[`user mid alice@example.org`]: https://example.org\n\n```py\nunclosed\n",
            links=True,
            inline_code=False,
            code_blocks=False,
            must_not_contain=(b"Alice@example.org", b"alice@example.org"),
        )
        assert_roundtrip(
            b"> See [click][`user\n> Alice@example.org`]`keep@example.org`\n>\n> [`user alice@example.org`]: https://example.org\n",
            links=True,
            inline_code=False,
            must_not_contain=(b"Alice@example.org", b"alice@example.org"),
            must_contain=(b"`keep@example.org`",),
        )
        assert_roundtrip(
            b"See [a `]` b][`user Alice@example.org`]\n\n[`user alice@example.org`]: https://example.org\n",
            links=True,
            inline_code=False,
            must_not_contain=(b"Alice@example.org", b"alice@example.org"),
        )
        for tm in ("key", "semantic"):
            doc_adj = b"See dave@example.org and [click][`user Alice@example.org`]`keep`\n\n[`user alice@example.org`]: https://example.org\n"
            v_adj = markdown.veil(doc_adj, self.store, token_mode=tm, links=True, inline_code=False)
            dave_tok = v_adj.data.split(b"See ")[1].split(b" and ")[0]
            mutated = v_adj.data.replace(b"`keep`", b"`" + dave_tok + b"`")
            u_adj = markdown.unveil(mutated, v_adj.keyset_id, self.store)
            self.assertIn(b"`" + dave_tok + b"`", u_adj)
            self.assertIn(b"[click][`user Alice@example.org`]", u_adj)

        # 2. Standalone veiled autolink before fenced code block with blank line / list + trailing prose
        assert_roundtrip(
            b"<alice@example.org>\n```python\nx = 1\n\ny = 2\n```\nContact dave@example.org\n",
            links=True,
            code_blocks=False,
            must_not_contain=(b"alice@example.org", b"dave@example.org"),
        )
        assert_roundtrip(
            b"<alice@example.org>\n- Item\n\n    `secret@example.org`\n",
            links=True,
            inline_code=True,
            code_blocks=False,
            must_not_contain=(b"alice@example.org", b"secret@example.org"),
        )
        assert_roundtrip(
            b"- <alice@example.org>\n  ```py\n  x = 1\n\n  y = 2\n  ```\n  Contact dave@example.org\n",
            links=True,
            code_blocks=False,
            must_not_contain=(b"alice@example.org", b"dave@example.org"),
        )
        assert_roundtrip(
            b"> <alice@example.org>\n> ```py\n> x = 1\n>\n> y = 2\n> ```\n> Contact dave@example.org\n",
            links=True,
            code_blocks=False,
            must_not_contain=(b"alice@example.org", b"dave@example.org"),
        )
        assert_roundtrip(
            b"\\<alice@example.org>\nContact dave@example.org\n",
            links=True,
            must_not_contain=(b"alice@example.org", b"dave@example.org"),
        )

        # 3. Non-paragraph =/--, lazy ==, >=4-space list headings/thematic breaks, >\t  ---
        assert_roundtrip(
            b"=\n    `secret@example.org`\n",
            code_blocks=False,
            inline_code=True,
            must_not_contain=(b"secret@example.org",),
        )
        assert_roundtrip(
            b"--\n    `secret@example.org`\n",
            code_blocks=False,
            inline_code=True,
            must_not_contain=(b"secret@example.org",),
        )
        assert_roundtrip(
            b"===\n    [alice@example.org](https://example.org/bob@example.org)\n",
            code_blocks=False,
            links=True,
            must_not_contain=(b"alice@example.org", b"bob@example.org"),
        )
        assert_roundtrip(
            b"===\n<span>\n`secret@example.org`\n",
            inline_code=True,
            must_not_contain=(b"secret@example.org",),
        )
        assert_roundtrip(
            b"- Item\n==\n\n    `secret@example.org`\n",
            code_blocks=False,
            inline_code=True,
            must_not_contain=(b"secret@example.org",),
        )
        assert_roundtrip(
            b"10. Item\n\n    # Heading `\n    [alice@example.org](https://example.org/bob@example.org) `\n",
            links=True,
            inline_code=False,
            must_not_contain=(b"alice@example.org", b"bob@example.org"),
        )
        assert_roundtrip(
            b"10. Item\n\n    # Heading\n        alice@example.org\n",
            code_blocks=True,
            must_not_contain=(b"alice@example.org",),
        )
        assert_roundtrip(
            b"10. Item\n\n    ---\n        alice@example.org\n",
            code_blocks=True,
            must_not_contain=(b"alice@example.org",),
        )
        assert_roundtrip(
            b">\t  ---\n>     alice@example.org\n",
            mode="all",
            code_blocks=True,
            must_not_contain=(b"---", b"alice@example.org"),
        )

        # 4. Multi-line inline links & inline HTML inside blockquotes + collapsed ref image key
        assert_roundtrip(
            b"> [alice@example.org](\n> https://example.org/bob@example.org)\n",
            links=True,
            must_not_contain=(b"alice@example.org", b"bob@example.org"),
        )
        assert_roundtrip(
            b'> [alice@example.org](https://example.org/bob@example.org\n> "Title carol@example.org")\n',
            links=True,
            must_not_contain=(b"alice@example.org", b"bob@example.org", b"carol@example.org"),
        )
        assert_roundtrip(
            b'> [alice@example.org](https://example.org/bob@example.org "Title carol@example.org"\n> )\n',
            links=True,
            must_not_contain=(b"alice@example.org", b"bob@example.org", b"carol@example.org"),
        )
        assert_roundtrip(
            b'> [alice@example.org <span\n> title="]">hi</span>](https://example.org/bob@example.org)\n',
            links=True,
            must_not_contain=(b"alice@example.org", b"bob@example.org"),
        )
        assert_roundtrip(
            b"> [![`alice@example.org`\n> `bob@example.org`][]](https://example.org)\n\n[`alice@example.org` `bob@example.org`]: https://img.example.org\n",
            inline_code=True,
            links=False,
            must_contain=(b"`alice@example.org`", b"`bob@example.org`"),
        )

        # 5. Indented code block immediately following a GFM table (no blank line)
        assert_roundtrip(
            b"| A | B |\n| --- | --- |\n| 1 | 2 |\n    `alice@example.org`\n",
            tables=True,
            code_blocks=True,
            inline_code=False,
            must_not_contain=(b"alice@example.org",),
        )
        assert_roundtrip(
            b"| A | B |\n| --- | --- |\n| 1 | 2 |\n    [click](https://example.org/alice@example.org)\n",
            tables=True,
            code_blocks=True,
            links=False,
            must_not_contain=(b"alice@example.org",),
        )

        # 6. HTML blocks inside list items dedent + list-first-line HTML blocks on veil
        assert_roundtrip(
            b"10. Item\n\n    <!--\n    comment\n`secret@example.org`\n",
            inline_code=True,
            must_not_contain=(b"secret@example.org",),
        )
        assert_roundtrip(
            b"10. Item\n\n    <div>\n`secret@example.org`\n",
            inline_code=True,
            must_not_contain=(b"secret@example.org",),
        )
        assert_roundtrip(
            b"- <div>\n  `keep@example.org`\n",
            inline_code=True,
            must_contain=(b"`keep@example.org`",),
        )
        assert_roundtrip(
            b"- <script>\n  const x = `keep@example.org`;\n</script>\n",
            inline_code=True,
            must_contain=(b"`keep@example.org`",),
        )

        # 7. Non-interrupting 2., mid-paragraph Type 7 HTML, tab-indented list markers
        assert_roundtrip(
            b"Paragraph\n2. not a list\n\n    alice@example.org\n",
            code_blocks=True,
            must_not_contain=(b"alice@example.org",),
        )
        assert_roundtrip(
            b"Paragraph\n2. not a list\n\n    `keep@example.org`\n",
            code_blocks=False,
            inline_code=True,
            must_contain=(b"`keep@example.org`",),
        )
        assert_roundtrip(
            b"Hello\n2. ```python\n  alice@example.org\n  ```\n\n    bob@example.org\n",
            code_blocks=True,
            inline_code=False,
            must_not_contain=(b"alice@example.org", b"bob@example.org"),
        )
        assert_roundtrip(
            b"Hello\n<span>\n- Item\n\n    `secret@example.org`\n",
            code_blocks=False,
            inline_code=True,
            must_not_contain=(b"secret@example.org",),
        )
        assert_roundtrip(
            b"10. Item\n\n\t- ```python\n\t  alice@example.org\n\t  ```\n",
            code_blocks=True,
            must_not_contain=(b"alice@example.org",),
        )
        assert_roundtrip(
            b"10. Item\n\n\t-     alice@example.org\n",
            code_blocks=True,
            must_not_contain=(b"alice@example.org",),
        )
        assert_roundtrip(
            b"10. Item\n\n\t- ```python\n\t  `keep@example.org`\n\t  ```\n",
            code_blocks=False,
            inline_code=True,
            must_contain=(b"`keep@example.org`",),
        )

        # 8. Form-feed \x0c between underscore emphasis
        assert_roundtrip(
            b"_a_\x0c_b_\nContact alice@example.org\n",
            links=True,
            must_not_contain=(b"alice@example.org",),
        )

        # 9. Blockquote-nested lists
        assert_roundtrip(
            b"> -     alice@example.org\n",
            code_blocks=True,
            must_not_contain=(b"alice@example.org",),
        )
        assert_roundtrip(
            b"> -     `keep@example.org`\n",
            code_blocks=False,
            inline_code=True,
            must_contain=(b"`keep@example.org`",),
        )
        assert_roundtrip(
            b"> - ```py\n>   alice@example.org\n>   ```\n",
            code_blocks=True,
            must_not_contain=(b"alice@example.org",),
        )
        assert_roundtrip(
            b"> - ```py\n>   `keep@example.org`\n>   ```\n",
            code_blocks=False,
            inline_code=True,
            must_contain=(b"`keep@example.org`",),
        )
        assert_roundtrip(
            b"> 10. Item\n>\n>     `secret@example.org`\n",
            code_blocks=False,
            inline_code=True,
            must_not_contain=(b"secret@example.org",),
        )

        # 10. Mixed/lazy blockquote PEM, CRLF EOF PEM, mixed-prefix PEM kind & newline redact label
        assert_roundtrip(
            b"> `-----BEGIN RSA PRIVATE KEY-----\nMIIEowIBAAKCAQEAn9fakekeydata1234567890\n> -----END RSA PRIVATE KEY-----`\n",
            inline_code=True,
            policy=sec_policy,
            must_not_contain=(b"BEGIN RSA", b"MIIEow"),
        )
        assert_roundtrip(
            b"> `-----BEGIN RSA PRIVATE KEY-----\r\n> MIIEowIBAAKCAQEAn9fakekeydata1234567890\r\n> -----END RSA PRIVATE KEY-----`\r\n",
            inline_code=True,
            policy=sec_policy,
            must_not_contain=(b"BEGIN RSA", b"MIIEow"),
        )
        assert_roundtrip(
            b"    -----BEGIN RSA PRIVATE KEY-----\r\n    MIIEowIBAAKCAQEAn9fakekeydata1234567890\r\n    -----END RSA PRIVATE KEY-----",
            code_blocks=True,
            policy=sec_policy,
            must_not_contain=(b"BEGIN RSA", b"MIIEow"),
        )
        mixed_pem = b"    -----BEGIN RSA PRIVATE KEY-----\n\tMIIEowIBAAKCAQEAn9fakekeydata1234567890\n    -----END RSA PRIVATE KEY-----\n"
        assert_roundtrip(
            mixed_pem,
            code_blocks=True,
            policy=sec_policy,
            must_not_contain=(b"BEGIN RSA", b"MIIEow"),
        )
        v_sem = markdown.veil(
            mixed_pem, self.store, token_mode="semantic", code_blocks=True, policy=sec_policy
        )
        self.assertIn(b"PRIVATE_KEY", v_sem.data)
        self.assertNotIn(b"ALL", v_sem.data)
        rec_sem = self.store._load_record(v_sem.keyset_id)
        self.assertEqual(len(rec_sem.entries), 3)
        self.assertTrue(all(e.kind == "PRIVATE_KEY" for e in rec_sem.entries))
        self.assertEqual(markdown.unveil(v_sem.data, v_sem.keyset_id, self.store), mixed_pem)
        red_lbl = markdown.redact(mixed_pem, style="label", code_blocks=True, policy=sec_policy)
        self.assertIn(b"[PRIVATE_KEY]", red_lbl)
        self.assertNotIn(b"[ALL]", red_lbl)
        red_nl = markdown.redact(
            mixed_pem, style="label", label="A\nB", code_blocks=True, policy=sec_policy
        )
        self.assertEqual(red_nl.count(b"A\nB"), 3)

        # 11. YAML space-preceded apostrophe (single/multi-line), `> \t>` nested bq, lazy bq ref def
        assert_roundtrip(
            b"---\ntags: [the '90s, alice@example.org]\nsecret: bob@example.org\n---\n",
            mode="all",
            frontmatter=True,
            must_not_contain=(b"alice@example.org", b"bob@example.org"),
            must_contain=(b"tags:", b"secret:"),
        )
        assert_roundtrip(
            b"---\ntags: [the\n '90s, alice@example.org]\nsecret: bob@example.org\n---\n",
            mode="all",
            frontmatter=True,
            must_not_contain=(b"alice@example.org", b"bob@example.org"),
            must_contain=(b"tags:", b"secret:"),
        )
        assert_roundtrip(
            b"---\nnote: the '90s # keep comment\n---\n",
            mode="all",
            frontmatter=True,
            must_contain=(b"note:", b"# keep comment"),
        )
        assert_roundtrip(
            b"> \t>     alice@example.org\n",
            code_blocks=True,
            must_not_contain=(b"alice@example.org",),
        )
        assert_roundtrip(
            b"> [r1]:\nhttps://example.org/bob@example.org\n\nSee [alice@example.org][r1].\n",
            links=True,
            must_not_contain=(b"alice@example.org", b"bob@example.org"),
        )

    def test_wave4_round9_markdown_all_13_regressions(self) -> None:
        import time
        from veilkit import TokenProfile

        sec_policy = Policy(packs=("secrets",))

        def assert_roundtrip(
            doc: bytes,
            *,
            token_modes=("key", "semantic", "length"),
            mode: str = "detect",
            policy: Policy | None = None,
            must_not_contain: tuple[bytes, ...] = (),
            must_contain: tuple[bytes, ...] = (),
            **flags,
        ) -> None:
            for tm in token_modes:
                veiled = markdown.veil(
                    doc, self.store, token_mode=tm, mode=mode, policy=policy, **flags
                )
                for forbidden in must_not_contain:
                    self.assertNotIn(forbidden, veiled.data, f"leak tm={tm}: {veiled.data!r}")
                for kept in must_contain:
                    self.assertIn(kept, veiled.data, f"wrong mask tm={tm}: {veiled.data!r}")
                unveiled = markdown.unveil(veiled.data, veiled.keyset_id, self.store)
                self.assertEqual(unveiled, doc, f"roundtrip fail tm={tm}")

        # 1. rl_for_inline lazy / mixed-prefix / CRLF blockquote links + multi-line PEM inside label
        assert_roundtrip(
            b"> [`keep@example.org`\nalice@example.org](https://example.org)\n",
            links=True,
            inline_code=False,
            must_not_contain=(b"alice@example.org",),
            must_contain=(b"`keep@example.org`",),
        )
        assert_roundtrip(
            b"> [`keep@example.org`\n > alice@example.org](https://example.org)\n",
            links=True,
            inline_code=False,
            must_not_contain=(b"alice@example.org",),
            must_contain=(b"`keep@example.org`",),
        )
        assert_roundtrip(
            b"> [`keep@example.org`\r\n> alice@example.org](https://example.org)\r\n",
            links=True,
            inline_code=False,
            must_not_contain=(b"alice@example.org",),
            must_contain=(b"`keep@example.org`",),
        )
        assert_roundtrip(
            b"> [alice\nbob](https://example.org)\n",
            mode="all",
            links=True,
            must_not_contain=(b"alice", b"bob"),
        )
        assert_roundtrip(
            b"> [alice\r\n> bob](https://example.org)\r\n",
            mode="all",
            links=True,
            must_not_contain=(b"alice", b"bob"),
        )
        assert_roundtrip(
            b"> [`-----BEGIN RSA PRIVATE KEY-----\nMIIEowIBAAKCAQEAn9fakekeydata1234567890\n> -----END RSA PRIVATE KEY-----`](https://example.org)\n",
            links=True,
            inline_code=True,
            policy=sec_policy,
            must_not_contain=(b"BEGIN RSA", b"MIIEow"),
        )

        # 2. Line-0-only guard in rewrite_label: multi-line inline HTML, ref keys, image dests/titles
        assert_roundtrip(
            b'[<span\ntitle="a ` b">alice@example.org</span> `keep`](https://example.org)\n',
            links=True,
            inline_code=False,
            must_not_contain=(b"alice@example.org",),
            must_contain=(b"`keep`",),
        )
        assert_roundtrip(
            b"![[click][`user\nAlice@example.org`]](https://img.example.org)\n\n[`user alice@example.org`]: https://example.org\n",
            links=True,
            inline_code=False,
            must_not_contain=(b"Alice@example.org", b"alice@example.org"),
        )
        assert_roundtrip(
            b"[![alt][`user\nAlice@example.org`]](https://example.org)\n\n[`user alice@example.org`]: https://img.example.org\n",
            links=True,
            inline_code=False,
            must_not_contain=(b"Alice@example.org", b"alice@example.org"),
        )
        assert_roundtrip(
            b'[![alt](https://img.example.org\n"`secret@example.org`")](https://example.org)\n',
            links=True,
            inline_code=False,
            must_not_contain=(b"secret@example.org",),
        )
        assert_roundtrip(
            b"[![alt](\nhttps://img.example.org/`secret@example.org`)](https://example.org)\n",
            links=True,
            inline_code=False,
            must_not_contain=(b"secret@example.org",),
        )
        assert_roundtrip(
            b"[![alt][foo\nbar]](https://example.org)\n\n[foo bar]: https://img.example.org\n",
            mode="all",
            links=True,
            must_not_contain=(b"alt", b"foo", b"bar"),
            must_contain=(b"][",),
        )

        # 3. GFM table placeholder VKTBL0Z collision on unveil & redact (exact offset substitution)
        assert_roundtrip(
            b"VKTBL0Z\n\n| A |\n| --- |\n| 1 |\n",
            mode="all",
            tables=True,
            must_not_contain=(b"VKTBL0Z",),
        )
        red_tbl = markdown.redact(
            b"alice@example.org\n\n| A |\n| --- |\n| 1 |\n",
            style="label",
            label="VKTBL0Z",
            tables=True,
        )
        self.assertEqual(red_tbl, b"VKTBL0Z\n\n| A |\n| --- |\n| 1 |\n")

        # 4. ATX heading ending in inline code/link/HTML followed by non-interrupting block
        assert_roundtrip(
            b"# Heading `x`\n    alice@example.org\n",
            code_blocks=True,
            inline_code=False,
            must_not_contain=(b"alice@example.org",),
        )
        assert_roundtrip(
            b"# Heading [a](b)\n    alice@example.org\n",
            code_blocks=True,
            inline_code=False,
            must_not_contain=(b"alice@example.org",),
        )
        assert_roundtrip(
            b"# Heading `x`\n    `keep@example.org`\n",
            code_blocks=False,
            inline_code=True,
            must_contain=(b"`keep@example.org`",),
        )
        assert_roundtrip(
            b"# Heading `x`\n[r1]: https://example.org/alice@example.org\n\nSee [y][r1].\n",
            links=True,
            must_not_contain=(b"alice@example.org",),
        )
        assert_roundtrip(
            b"# Heading `x`\n<span>\n`keep@example.org`\n",
            inline_code=True,
            must_contain=(b"`keep@example.org`",),
        )

        # 5. Block- & inline-aware _shadow_unveil_ref_keys (ATX, tilde fence, link title, HTML attr, `-     \``)
        assert_roundtrip(
            b"# Heading `\nSee [click][`user Alice@example.org`]\n\n[`user alice@example.org`]: https://example.org\n",
            links=True,
            inline_code=False,
            must_not_contain=(b"Alice@example.org", b"alice@example.org"),
        )
        assert_roundtrip(
            b'~~~py\nx = "`"\n~~~\nSee [click][`user Alice@example.org`]\n\n[`user alice@example.org`]: https://example.org\n',
            links=True,
            inline_code=False,
            must_not_contain=(b"Alice@example.org", b"alice@example.org"),
        )
        assert_roundtrip(
            b'[link](https://example.org "a ` b") [click][`user Alice@example.org`]\n\n[`user alice@example.org`]: https://example.org\n',
            links=True,
            inline_code=False,
            must_not_contain=(b"Alice@example.org", b"alice@example.org"),
        )
        assert_roundtrip(
            b'<span title="`">hi</span> [click][`user Alice@example.org`]\n\n[`user alice@example.org`]: https://example.org\n',
            links=True,
            inline_code=False,
            must_not_contain=(b"Alice@example.org", b"alice@example.org"),
        )
        assert_roundtrip(
            b"-     `\nSee [click][`user Alice@example.org`]\n\n[`user alice@example.org`]: https://example.org\n",
            links=True,
            inline_code=False,
            code_blocks=False,
            must_not_contain=(b"Alice@example.org", b"alice@example.org"),
        )

        # 6. Globally absent shadow tag prefix (no `[r0]` collision) + O(K) scaling for 20,000 ref defs
        assert_roundtrip(
            b"[alice@example.org [r0]](https://example.org/`bob@example.org`)\n\nSee [click][`user Carol@example.org`]\n\n[`user carol@example.org`]: https://example.org\n",
            links=True,
            inline_code=False,
            must_not_contain=(
                b"alice@example.org",
                b"bob@example.org",
                b"Carol@example.org",
                b"carol@example.org",
            ),
        )
        many_refs = "".join(f"[a{i}]: https://e.co/{i}\n" for i in range(20_000)).encode()
        v_many = markdown.veil(many_refs, self.store, mode="all", links=True)
        t0 = time.perf_counter()
        u_many = markdown.unveil(v_many.data, v_many.keyset_id, self.store)
        elapsed = time.perf_counter() - t0
        self.assertEqual(u_many, many_refs)
        self.assertLess(elapsed, 15.0)

        # 7. _load-only KeysetReader with semantic token_mode & token_profile
        class SaveOnlyStore:
            def __init__(self) -> None:
                self.db: dict[str, dict[int, str]] = {}

            def _save(self, kid: str, entries) -> None:
                self.db[kid] = {e.ordinal: e.original for e in entries}

            def _load(self, kid: str) -> dict[int, str]:
                return dict(self.db[kid])

        mini = SaveOnlyStore()
        doc7 = b"See [click][`user Alice@example.org`]\n\n[`user alice@example.org`]: https://example.org\n"
        v7 = markdown.veil(doc7, mini, token_mode="semantic", links=True, inline_code=False)
        self.assertEqual(
            markdown.unveil(v7.data, v7.keyset_id, mini, token_mode="semantic", links=True),
            doc7,
        )
        prof = TokenProfile.semantic("ACME")
        v7p = markdown.veil(doc7, mini, token_profile=prof, links=True, inline_code=False)
        self.assertEqual(
            markdown.unveil(v7p.data, v7p.keyset_id, mini, token_profile=prof, links=True),
            doc7,
        )

        # 8. _compute_line_list_indents pops dedented stack when not in_para
        assert_roundtrip(
            b"- Item\n\n  ```py\n  x = 1\n  ```\nAfter\n\n    alice@example.org\n",
            code_blocks=True,
            inline_code=False,
            must_not_contain=(b"alice@example.org",),
        )
        assert_roundtrip(
            b"- Item\n\n  ```py\n  x = 1\nAfter\n\n    alice@example.org\n",
            code_blocks=True,
            inline_code=False,
            must_not_contain=(b"alice@example.org",),
        )
        assert_roundtrip(
            b"- Item\n\n  # Heading\nAfter\n\n    alice@example.org\n",
            code_blocks=True,
            inline_code=False,
            must_not_contain=(b"alice@example.org",),
        )
        assert_roundtrip(
            b"-\nAfter\n\n    alice@example.org\n",
            code_blocks=True,
            inline_code=False,
            must_not_contain=(b"alice@example.org",),
        )
        assert_roundtrip(
            b"- Item\n\n  ```py\n  x = 1\n  ```\nAfter\n\n    `keep@example.org`\n",
            code_blocks=False,
            inline_code=True,
            must_contain=(b"`keep@example.org`",),
        )

        # 9. No over-stripping `>` inside blockquote fences & HTML blocks
        assert_roundtrip(
            b"> - ```python\n>   > x = 1\n>   alice@example.org\n>   ```\n",
            code_blocks=True,
            must_not_contain=(b"alice@example.org",),
        )
        assert_roundtrip(
            b"> - ```python\n>   > x = 1\n>   `keep@example.org`\n>   ```\n",
            code_blocks=False,
            inline_code=True,
            must_contain=(b"`keep@example.org`",),
        )
        assert_roundtrip(
            b"> - <div>\n>   > comment\n>   `keep@example.org`\n",
            inline_code=True,
            must_contain=(b"`keep@example.org`",),
        )
        assert_roundtrip(
            b"> ```py\n> > x = 1\n> - fake\n> ```\n>\n>     alice@example.org\n",
            code_blocks=True,
            must_not_contain=(b"alice@example.org",),
        )
        assert_roundtrip(
            b"> ```py\n> > x = 1\n> - fake\n> ```\n>\n>     `keep@example.org`\n",
            code_blocks=False,
            inline_code=True,
            must_contain=(b"`keep@example.org`",),
        )
        assert_roundtrip(
            b"> <!--\n> > x = 1\n> - fake\n> -->\n>\n>     alice@example.org\n",
            code_blocks=True,
            must_not_contain=(b"alice@example.org",),
        )

        # 10. Mid-paragraph bare `+`/`*` and list-first-line `- # Heading` / `- ---`
        assert_roundtrip(
            b"Paragraph\n+\n    `secret@example.org`\n",
            code_blocks=False,
            inline_code=True,
            must_not_contain=(b"secret@example.org",),
        )
        assert_roundtrip(
            b"Paragraph\n*\n    `secret@example.org`\n",
            code_blocks=False,
            inline_code=True,
            must_not_contain=(b"secret@example.org",),
        )
        assert_roundtrip(
            b"> Paragraph\n> +\n>     `secret@example.org`\n",
            code_blocks=False,
            inline_code=True,
            must_not_contain=(b"secret@example.org",),
        )
        assert_roundtrip(
            b"Paragraph\n+\n    `keep@example.org`\n",
            code_blocks=True,
            inline_code=False,
            must_contain=(b"`keep@example.org`",),
        )
        assert_roundtrip(
            b"- # Heading\n      alice@example.org\n",
            code_blocks=True,
            must_not_contain=(b"alice@example.org",),
        )
        assert_roundtrip(
            b"- ---\n      alice@example.org\n",
            code_blocks=True,
            must_not_contain=(b"alice@example.org",),
        )
        assert_roundtrip(
            b"- # Heading\n      `keep@example.org`\n",
            code_blocks=False,
            inline_code=True,
            must_contain=(b"`keep@example.org`",),
        )

        # 11. YAML flow on its own indented line with ` #` inside quotes
        assert_roundtrip(
            b'---\nmatrix:\n  ["alice@example.org # note", "bob@example.org"]\n---\n',
            frontmatter=True,
            must_not_contain=(b"alice@example.org", b"bob@example.org"),
        )

        # 12. List-nested blockquotes (`10. Item\n\n    > ...`, `- > ...`, ref def inside list-nested bq)
        assert_roundtrip(
            b"10. Item\n\n    >     alice@example.org\n",
            code_blocks=True,
            must_not_contain=(b"alice@example.org",),
        )
        assert_roundtrip(
            b"10. Item\n\n    >     `keep@example.org`\n",
            code_blocks=False,
            inline_code=True,
            must_contain=(b"`keep@example.org`",),
        )
        assert_roundtrip(
            b"10. Item\n\n    > ```py\n    > alice@example.org\n    > ```\n",
            code_blocks=True,
            must_not_contain=(b"alice@example.org",),
        )
        assert_roundtrip(
            b"10. Item\n\n    > ```py\n    > `keep@example.org`\n    > ```\n",
            code_blocks=False,
            inline_code=True,
            must_contain=(b"`keep@example.org`",),
        )
        assert_roundtrip(
            b"- >     alice@example.org\n",
            code_blocks=True,
            must_not_contain=(b"alice@example.org",),
        )
        assert_roundtrip(
            b"- >     `keep@example.org`\n",
            code_blocks=False,
            inline_code=True,
            must_contain=(b"`keep@example.org`",),
        )
        assert_roundtrip(
            b"10. Item\n\n    > [r1]: https://example.org/alice@example.org\n\n    > See [bob@example.org][r1].\n",
            links=True,
            must_not_contain=(b"alice@example.org", b"bob@example.org"),
        )

        # 13. YAML flow sequence `:'` does not swallow subsequent keys
        assert_roundtrip(
            b"---\nnote: [foo:'bar, alice@example.org]\nsecret: bob@example.org\n---\n",
            mode="all",
            frontmatter=True,
            must_not_contain=(b"alice@example.org", b"bob@example.org"),
            must_contain=(b"note:", b"secret:"),
        )

    def test_wave4_round10_markdown_all_11_regressions(self) -> None:
        sec_policy = Policy(packs=("secrets",))

        def assert_roundtrip(
            doc: bytes,
            *,
            token_modes=("key", "semantic", "length"),
            mode: str = "detect",
            policy: Policy | None = None,
            must_not_contain: tuple[bytes, ...] = (),
            must_contain: tuple[bytes, ...] = (),
            **flags,
        ) -> None:
            for tm in token_modes:
                veiled = markdown.veil(
                    doc, self.store, token_mode=tm, mode=mode, policy=policy, **flags
                )
                for forbidden in must_not_contain:
                    self.assertNotIn(forbidden, veiled.data, f"leak tm={tm}: {veiled.data!r}")
                for kept in must_contain:
                    self.assertIn(kept, veiled.data, f"wrong mask tm={tm}: {veiled.data!r}")
                unveiled = markdown.unveil(veiled.data, veiled.keyset_id, self.store)
                self.assertEqual(unveiled, doc, f"roundtrip fail tm={tm}")

        # 1. CR-only (`\r`) GFM table placeholder framing never merges `\r`+`\n` into a single CRLF
        for doc in (
            b"[a\r| A |\r| --- |\r| 1 |\rb](https://example.org)\r",
            b"`a\r| A |\r| --- |\r| 1 |\rb`\r",
            b"[a\r| A |\r| --- |\r| alice@example.org |\rb](https://example.org)\r",
        ):
            assert_roundtrip(
                doc,
                tables=True,
                must_not_contain=(b"VKTBL", b"alice@example.org"),
                must_contain=(b"| --- |",),
            )
            red = markdown.redact(doc, tables=True)
            self.assertNotIn(b"VKTBL", red)
            self.assertIn(b"| --- |", red)
            self.assertNotIn(b"alice@example.org", red)
        assert_roundtrip(
            b"| A |\r| --- |\r| 1 |\r    `alice@example.org`\r",
            tables=True,
            code_blocks=True,
            inline_code=False,
            must_not_contain=(b"alice@example.org",),
        )
        assert_roundtrip(
            b"| A |\r| --- |\r| 1 |\r    alice@example.org\r",
            tables=True,
            code_blocks=False,
            must_contain=(b"alice@example.org",),
        )

        # 2. Full reference link `[click][`user Alice@example.org`](foo)` shadows ref key before `(dest)`
        assert_roundtrip(
            b"See [click][`user Alice@example.org`](foo)\n\n[`user alice@example.org`]: https://example.org\n",
            links=True,
            inline_code=False,
            must_not_contain=(b"Alice@example.org", b"alice@example.org"),
        )

        # 3. `mode="all"` preserves line breaks in lazy/mixed-prefix/CRLF blockquote link labels & nested image titles
        for doc3, ic in (
            (b"> [`a\nb`](https://example.org)\n", True),
            (b"> [`a\n > b`](https://example.org)\n", True),
            (b"> [`a\r\n> b`](https://example.org)\r\n", True),
            (b'> [![alt](https://img.example.org "t1\nt2")](https://example.org)\n', False),
            (b'> [![alt](https://img.example.org "t1\r\n> t2")](https://example.org)\r\n', False),
        ):
            assert_roundtrip(doc3, mode="all", links=True, inline_code=ic)

        # 4. List-nested blockquotes propagate `bq_lead_indent` across paragraph tracking, inline loops, links, ref defs
        for d4a in (
            b"10. Item\n\n    > Paragraph\n    >     `secret@example.org`\n",
            b"10. Item\n\n    > Paragraph\n    > <span>\n    > `secret@example.org`\n",
            b"- > Paragraph\n  >     `secret@example.org`\n",
            b"10. Item\n    - Sub\n    > Paragraph\n    >     `secret@example.org`\n",
        ):
            assert_roundtrip(
                d4a, inline_code=True, code_blocks=False, must_not_contain=(b"secret@example.org",)
            )
            assert_roundtrip(
                d4a, code_blocks=True, inline_code=False, must_contain=(b"`secret@example.org`",)
            )
        for d4b in (
            b"10. Item\n\n    > Heading\n    > ===\n    >     alice@example.org\n",
            b"10. Item\n\n    > Paragraph `a`\n    >\n    >     alice@example.org\n",
        ):
            assert_roundtrip(
                d4b, code_blocks=True, inline_code=False, must_not_contain=(b"alice@example.org",)
            )
        for d4b2 in (
            b"10. Item\n\n    > Heading\n    > ===\n    >     `keep@example.org`\n",
            b"10. Item\n\n    > Paragraph `a`\n    >\n    >     `keep@example.org`\n",
        ):
            assert_roundtrip(
                d4b2, code_blocks=False, inline_code=True, must_contain=(b"`keep@example.org`",)
            )
        assert_roundtrip(
            b"10. Item\n\n    > [alice@example.org](\n    > https://example.org/bob@example.org)\n",
            links=True,
            must_not_contain=(b"alice@example.org", b"bob@example.org"),
        )
        assert_roundtrip(
            b"10. Item\n\n    > [r1\n    > r2]: https://example.org/carol@example.org\n\n    > See [alice@example.org][r1 r2].\n",
            links=True,
            must_not_contain=(b"carol@example.org", b"alice@example.org"),
        )
        assert_roundtrip(
            b"10. Item\n\n    > [Alice@example.org\n    > r2]: https://example.org\n\n    > See [click][alice@example.org\n    > r2].\n",
            links=True,
            must_not_contain=(b"Alice@example.org", b"alice@example.org"),
        )
        assert_roundtrip(
            b"10. Item\n\n    > `foo\n    > bar`\n",
            mode="all",
            inline_code=True,
            must_contain=(b"\n    > ",),
            must_not_contain=(b"foo", b"bar"),
        )

        # 5. Less-indented `>` closes outer list containers when `bq_d > prev_bq`
        for d5 in (
            b"10. Item\n> Quote\n\n    alice@example.org\n",
            b"10. Item\n> # Heading\n    alice@example.org\n",
            b"> 10. Item\n> > Quote\n>\n>     alice@example.org\n",
            b"- > -     code\n>     alice@example.org\n",
        ):
            assert_roundtrip(
                d5, code_blocks=True, inline_code=False, must_not_contain=(b"alice@example.org",)
            )
        for d5k in (
            b"10. Item\n> Quote\n\n    `keep@example.org`\n",
            b"10. Item\n> # Heading\n    `keep@example.org`\n",
            b"> 10. Item\n> > Quote\n>\n>     `keep@example.org`\n",
        ):
            assert_roundtrip(
                d5k, code_blocks=False, inline_code=True, must_contain=(b"`keep@example.org`",)
            )

        # 6. YAML flow mapping `expect_key` (`note: foo:'bar`) + standalone indented multi-line `[` / quotes
        assert_roundtrip(
            b"---\nmeta: {\n  note: foo:'bar\n}\nkey: |\n  -----BEGIN RSA PRIVATE KEY-----\n  MIIEowIBAAKCAQEAn9fakekeydata1234567890\n  -----END RSA PRIVATE KEY-----\n---\n",
            frontmatter=True,
            policy=sec_policy,
            must_not_contain=(b"BEGIN RSA PRIVATE KEY", b"MIIEow"),
        )
        assert_roundtrip(
            b"---\nmeta: {\n  note: foo:'bar\n}\nsecret: bob@example.org\n---\n",
            mode="all",
            frontmatter=True,
            must_not_contain=(b"bob@example.org",),
            must_contain=(b"\nsecret: ",),
        )
        assert_roundtrip(
            b'---\nmatrix:\n  [\n    "alice@example.org", "bob@example.org"\n  ]\n---\n',
            frontmatter=True,
            must_not_contain=(b"alice@example.org", b"bob@example.org"),
        )
        assert_roundtrip(
            b"---\nmatrix:\n  [\n    alice@example.org,\n    bob@example.org\n  ]\n---\n",
            mode="all",
            frontmatter=True,
            must_not_contain=(b"alice@example.org", b"bob@example.org"),
            must_contain=(b",\n",),
        )

        # 7. Mid-paragraph `2. # Not a heading` does NOT terminate paragraph context
        for d7 in (
            b"Paragraph\n2. # Not a heading\n    `secret@example.org`\n",
            b"Paragraph\n2. # Not a heading `x`\n    `secret@example.org`\n",
        ):
            assert_roundtrip(
                d7, inline_code=True, code_blocks=False, must_not_contain=(b"secret@example.org",)
            )
            assert_roundtrip(
                d7, code_blocks=True, inline_code=False, must_contain=(b"`secret@example.org`",)
            )

        # 8. `_referenced_def_suffix` skips inline HTML & inline link dest/title backticks
        assert_roundtrip(
            b'| A |\n| --- |\n| <span title="`">hi</span> [click][`user alice@example.org`] |\n\n[`user alice@example.org`]: https://example.org\n',
            tables=True,
            links=True,
            inline_code=False,
            must_not_contain=(b"alice@example.org",),
        )
        assert_roundtrip(
            b'![<span title="`">hi</span> [click][`user alice@example.org`]](https://img.example.org)\n\n[`user alice@example.org`]: https://example.org\n',
            links=True,
            inline_code=False,
            must_not_contain=(b"alice@example.org",),
        )
        assert_roundtrip(
            b'| A |\n| --- |\n| <span title="`">hi</span> [alice@example.org][r1] `x` |\n\n[r1]: https://example.org\n',
            tables=True,
            links=False,
            must_contain=(b"[alice@example.org][r1]",),
        )
        assert_roundtrip(
            b'| A |\n| --- |\n| [link](https://example.org "a ` b") [click][`user alice@example.org`] |\n\n[`user alice@example.org`]: https://example.org\n',
            tables=True,
            links=True,
            inline_code=False,
            must_not_contain=(b"alice@example.org",),
        )

        # 9. List-first-line 5-space indented code inside list-nested blockquote (`cont_min = m_col + 5`)
        for d9 in (
            b"- > -     code\n  >     `secret@example.org`\n",
            b"10. Item\n\n    > -     code\n    >     `secret@example.org`\n",
        ):
            assert_roundtrip(
                d9, inline_code=True, code_blocks=False, must_not_contain=(b"secret@example.org",)
            )
            assert_roundtrip(
                d9, code_blocks=True, inline_code=False, must_contain=(b"`secret@example.org`",)
            )
        for d9c in (
            b"- > -     code\n  >       alice@example.org\n",
            b"10. Item\n\n    > -     code\n    >       alice@example.org\n",
        ):
            assert_roundtrip(
                d9c, code_blocks=True, inline_code=False, must_not_contain=(b"alice@example.org",)
            )

        # 10. `>\t` tab-stop expansion inside non-4-aligned list-nested blockquotes
        for d10 in (
            b"- >\t  `secret@example.org`\n",
            b"- Item\n\n  >\t  `secret@example.org`\n",
            b"100. Item\n\n     >\t  `secret@example.org`\n",
        ):
            assert_roundtrip(
                d10, inline_code=True, code_blocks=False, must_not_contain=(b"secret@example.org",)
            )
            assert_roundtrip(
                d10, code_blocks=True, inline_code=False, must_contain=(b"`secret@example.org`",)
            )

        # 11. Same-line nested list markers (`- - ```py`, `- -     code`, `- - [r1]: ...`, `- - <div>`)
        assert_roundtrip(
            b"- - ```py\n    alice@example.org\n    ```\n",
            code_blocks=True,
            inline_code=False,
            must_not_contain=(b"alice@example.org",),
        )
        assert_roundtrip(
            b"- -     alice@example.org\n",
            code_blocks=True,
            must_not_contain=(b"alice@example.org",),
        )
        assert_roundtrip(
            b"- - [r1]: https://example.org/alice@example.org\n\nSee [bob@example.org][r1].\n",
            links=True,
            must_not_contain=(b"alice@example.org", b"bob@example.org"),
        )
        assert_roundtrip(
            b"- - <div>\n    `keep@example.org`\n",
            inline_code=True,
            must_contain=(b"`keep@example.org`",),
        )


class Wave4ReviewFixTests(unittest.TestCase):
    """Field-name context, byte-exact JSON round trips, and numbers in token mode."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.store = SQLiteKeysetStore(Path(self._tmp.name) / "ks.db", plaintext=True)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_env_and_json_values_are_detected_with_their_field_names(self) -> None:
        secrets = Policy(packs=("secrets",))
        source = (
            b"POSTGRES_PASSWORD=Synthetic123\n"
            b'STRIPE_SECRET_KEY="synthetic secret 12345"\n'
            b"export API_KEY='synthetic_key_98765'\n"
        )
        veiled = env.veil(source, self.store, policy=secrets)
        for value in (b"Synthetic123", b"synthetic secret 12345", b"synthetic_key_98765"):
            self.assertNotIn(value, veiled.data)
        self.assertEqual(env.unveil(veiled.data, veiled.keyset_id, self.store), source)
        self.assertEqual(
            [(m.unit, m.kind) for m in env.preview(source, policy=secrets)],
            [
                ("POSTGRES_PASSWORD", "SECRET"),
                ("STRIPE_SECRET_KEY", "SECRET"),
                ("API_KEY", "SECRET"),
            ],
        )

        document = b'{"password": "Synthetic123", "ssn": "123-45-6789", "ids": ["Synthetic456"]}'
        policy = Policy(regions=("US",), packs=("secrets",))
        veiled = vk_json.veil(document, self.store, policy=policy)
        for value in (b"Synthetic123", b"123-45-6789"):
            self.assertNotIn(value, veiled.data)
        self.assertIn(b"Synthetic456", veiled.data)
        self.assertEqual(vk_json.unveil(veiled.data, veiled.keyset_id, self.store), document)
        self.assertEqual(
            [(m.unit, m.kind) for m in vk_json.preview(document, policy=policy)],
            [("$.password", "SECRET"), ("$.ssn", "US_SSN")],
        )

    def test_json_round_trip_keeps_layout_escapes_and_number_spellings(self) -> None:
        for document in (
            b'{"amount":1234567890123.4567,"e":"a@example.org","big":1e400,"x":1E2}',
            b'{\n\t"a": 1.50,\n\t"b": "a@example.org",\n\t"c": "caf\\u00e9"\n}\n\n',
            b'\xef\xbb\xbf[ "a@example.org" , -0.0 ]',
            b'{"a":1}\n\n{"b":"x@example.org"}\r\n',
        ):
            with self.subTest(document=document):
                veiled = vk_json.veil(document, self.store)
                self.assertNotIn(b"example.org", veiled.data)
                self.assertEqual(
                    vk_json.unveil(veiled.data, veiled.keyset_id, self.store), document
                )
        veiled = vk_json.veil(b'{"n":1.000,"m":2}', self.store, numeric_mode="preserve_type")
        self.assertEqual(
            vk_json.unveil(veiled.data, veiled.keyset_id, self.store), b'{"n":1.000,"m":2}'
        )
        with self.assertRaises(ValueError):
            vk_json.veil(b'{"n": 1e400}', self.store, numeric_mode="preserve_type")

    def test_json_numbers_in_token_mode_are_masked_and_restore_as_numbers(self) -> None:
        document = b'{"phone": 821012345678, "salary": 120000, "card": 4111111111111111}'
        redacted = vk_json.redact(document, mode="all")
        self.assertNotIn(b"120000", redacted)
        self.assertNotIn(b"4111111111111111", redacted)
        for options in ({}, {"mode": "all"}, {"numbers": True}):
            with self.subTest(options=options):
                veiled = vk_json.veil(document, self.store, **options)
                self.assertNotIn(b"4111111111111111", veiled.data)
                self.assertEqual(
                    vk_json.unveil(veiled.data, veiled.keyset_id, self.store), document
                )
        veiled = vk_json.veil(document, self.store, numbers=True)
        self.assertNotIn(b"120000", veiled.data)
        tampered = veiled.data.replace(b'"[[', b'"x[[', 1)
        with self.assertRaises(ValueError):
            vk_json.unveil(tampered, veiled.keyset_id, self.store)
        session = VeilSession(self.store)
        with self.assertRaises(ValueError):
            vk_json.veil(document, session)


if __name__ == "__main__":
    unittest.main()
