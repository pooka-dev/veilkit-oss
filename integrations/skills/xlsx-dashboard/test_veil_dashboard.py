"""Tests for the masked XLSX dashboard workflow.

Run from this directory:  python3 -m unittest -v test_veil_dashboard
"""

from __future__ import annotations

import base64
import datetime as dt
import io
import json
import os
import secrets
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

import openpyxl
from openpyxl.comments import Comment
from openpyxl.worksheet.datavalidation import DataValidation

sys.path.insert(0, str(Path(__file__).parent / "scripts"))
import veil_dashboard as vd

HEADER = ["거래처", "담당자", "매출", "비율", "주문일", "메모", "시각"]
ROWS = [
    ["가온상사", "김하늘", 1250000, 0.25, dt.date(2026, 11, 3), 'O"Brien </script>', dt.time(13, 37, 11)],
    ["나래유통", "박구름", 830000.5, 0.5, dt.date(2026, 11, 4), None, dt.time(9, 0, 0)],
    ["가온상사", "김하늘", 2200000, 0.75, dt.date(2026, 11, 5), "=텍스트", dt.time(18, 5, 0)],
]
SECRETS = ["가온상사", "김하늘", "나래유통", "박구름", "Brien", "=텍스트", "1250000", "830000.5", "2026-11-03",
           "13:37:11", "SECRETOTHER", "SECRETNOTE", "SECRETDV", "555444"]


def workbook(rows=ROWS, header=HEADER, *, extras=False) -> bytes:
    book = openpyxl.Workbook()
    sheet = book.active
    sheet.title = "Main"
    sheet.append(header)
    for row in rows:
        sheet.append(row)
    for line in sheet.iter_rows(min_row=2):
        for cell in line:
            if isinstance(cell.value, str) and cell.value.startswith("="):
                cell.data_type = "s"  # text that Excel stored as text, not a formula
    if extras:
        sheet["A2"].comment = Comment("SECRETNOTE", "SECRETAUTHOR")
        validation = DataValidation(type="list", formula1='"SECRETDV1,SECRETDV2"')
        sheet.add_data_validation(validation)
        validation.add("F2")
        book.properties.creator = "SECRETCREATOR"
        other = book.create_sheet("Other")
        other.append(["x", "y"])
        other.append(["SECRETOTHER", 555444])
        book.active = 1  # a later tab is active; the first sheet must still be used
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


def load_data_js(path: Path) -> dict:
    text = path.read_text(encoding="utf-8")
    return json.loads(text.removeprefix("window.DASHBOARD_DATA = ").rstrip().rstrip(";"))


class WorkflowTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.source = self.tmp / "inbox" / "sales.xlsx"
        self.source.parent.mkdir()
        self.source.write_bytes(workbook(extras=True))
        self.project = self.tmp / "dash"
        self.state = self.tmp / "state"
        os.environ["VEILKIT_DASHBOARD_KEY"] = base64.b64encode(secrets.token_bytes(32)).decode()

    def tearDown(self):
        os.environ.pop("VEILKIT_DASHBOARD_KEY", None)

    def mask(self):
        return vd.mask(self.source, self.project, self.state, 1, None)

    def project_bytes(self) -> bytes:
        return b"".join(path.read_bytes() for path in sorted(self.project.rglob("*")) if path.is_file())

    def test_project_holds_only_masked_data_from_the_first_sheet(self):
        summary = self.mask()
        self.assertEqual((summary["rows"], summary["columns"]), (3, 7))
        self.assertEqual(sorted(p.name for p in (self.project / "data").iterdir()), ["data.js", "schema.json"])
        blob = self.project_bytes().decode("utf-8")
        for secret in SECRETS:
            self.assertNotIn(secret, blob)
        data = load_data_js(self.project / "data" / "data.js")
        self.assertEqual(data["columns"], HEADER)
        first, second, third = data["rows"]
        self.assertEqual(first[:2], third[:2])  # same text -> same token
        self.assertNotEqual(first[0], second[0])
        self.assertTrue(vd.TOKEN_TEXT.fullmatch(third[5]))  # "=..." text stays text
        self.assertEqual(len(str(first[2])), 7)
        self.assertIsInstance(second[2], float)
        self.assertTrue(0 <= first[3] < 1)
        shifts = {(dt.date.fromisoformat(row[4]) - original[4]).days for row, original in zip(data["rows"], ROWS)}
        self.assertEqual(len(shifts), 1)
        self.assertGreaterEqual(abs(shifts.pop()), 30)
        self.assertIsNone(second[5])
        schema = json.loads((self.project / "data" / "schema.json").read_text(encoding="utf-8"))
        types = {column["name"]: column["type"] for column in schema["columns"]}
        self.assertEqual(types, {"거래처": "text", "담당자": "text", "매출": "number", "비율": "number",
                                 "주문일": "date", "메모": "text", "시각": "time"})

    def test_error_cells_and_formula_results(self):
        book = openpyxl.load_workbook(io.BytesIO(workbook()))
        book.active["C5"] = "#N/A"
        book.active["C5"].data_type = "e"
        out = io.BytesIO()
        book.save(out)
        self.source.write_bytes(out.getvalue())
        self.mask()
        rows = load_data_js(self.project / "data" / "data.js")["rows"]
        self.assertEqual(rows[-1][2], "#N/A")

    def test_swap_writes_real_data_safely(self):
        self.mask()
        (self.project / "index.html").write_text("<script src='data/data.js'></script>", encoding="utf-8")
        out = self.tmp / "dash-real"
        summary = vd.swap(self.source, self.project, out, self.state)
        self.assertEqual(summary["rows"], 3)
        text = (out / "data" / "data.js").read_text(encoding="utf-8")
        self.assertNotIn("</script>", text)
        real = load_data_js(out / "data" / "data.js")
        self.assertEqual(real["rows"][0][:3], ["가온상사", "김하늘", 1250000])
        self.assertEqual(real["rows"][0][5], 'O"Brien </script>')
        self.assertEqual(real["rows"][0][6], "13:37:11")
        self.assertFalse((out / "data" / "schema.json").exists())
        self.assertEqual(vd._scan(out), [])
        self.assertTrue(vd._scan(self.project))  # the agent's copy stays masked
        # A second swap may replace its own output.
        vd.swap(self.source, self.project, out, self.state)

    def test_hardcoded_tokens_block_swap_without_output(self):
        self.mask()
        token = load_data_js(self.project / "data" / "data.js")["rows"][0][0]
        (self.project / "app.js").write_text(f"const pinned = '{token}';\n", encoding="utf-8")
        (self.project / "Comp.vue").write_text(f"<b>{token}</b>", encoding="utf-8")
        out = self.tmp / "dash-real"
        with self.assertRaisesRegex(vd.DashboardError, "Comp.vue .1., app.js .1."):
            vd.swap(self.source, self.project, out, self.state)
        self.assertFalse(out.exists())
        self.assertEqual([p for p in self.tmp.iterdir() if p.name.startswith(".veil-dashboard-")], [])

    def test_swap_never_deletes_foreign_directories(self):
        self.mask()
        for out in (self.source.parent, self.state, self.tmp / "unrelated"):
            out.mkdir(exist_ok=True)
            (out / "keep.txt").write_text("x")
            with self.assertRaises(vd.DashboardError):
                vd.swap(self.source, self.project, out, self.state)
            self.assertTrue((out / "keep.txt").exists())
        self.assertTrue(self.source.exists())
        self.assertTrue((self.state / "manifest.json").exists())

    def test_new_period_and_header_change(self):
        self.mask()
        newer = self.tmp / "inbox" / "sales-december.xlsx"
        newer.write_bytes(workbook(ROWS + [["다온", "최바다", 10, 0.1, dt.date(2026, 12, 1), "신규", None]]))
        self.assertEqual(vd.swap(newer, self.project, self.tmp / "out", self.state)["rows"], 4)
        changed = self.tmp / "inbox" / "changed.xlsx"
        changed.write_bytes(workbook(header=HEADER[:-1] + ["비고"]))
        with self.assertRaises(vd.DashboardError):
            vd.swap(changed, self.project, self.tmp / "out2", self.state)

    def test_state_must_stay_outside_project(self):
        with self.assertRaises(vd.DashboardError):
            vd.mask(self.source, self.project, self.project / "state", 1, None)

    def test_swap_without_key_does_not_create_one(self):
        self.mask()
        os.environ.pop("VEILKIT_DASHBOARD_KEY")
        with self.assertRaises(vd.DashboardError):
            vd.reveal(self.project / "data" / "data.js", self.state)
        self.assertFalse((self.state / "key").exists())

    def test_reveal_restores_tokens_for_the_user(self):
        self.mask()
        token = load_data_js(self.project / "data" / "data.js")["rows"][0][0]
        note = self.tmp / "note.txt"
        note.write_text(f"1위: {token}", encoding="utf-8")
        self.assertEqual(vd.reveal(note, self.state), "1위: 가온상사")

    def test_cli_prints_no_cell_values(self):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = vd.main(["mask", str(self.source), "--project", str(self.project), "--state", str(self.state)])
            vd.main(["check", str(self.project)])
        self.assertEqual(code, 0)
        for secret in SECRETS:
            self.assertNotIn(secret, out.getvalue() + err.getvalue())

    def test_large_sheet_is_linear(self):
        rows = [[f"거래처{i % 500}", f"담당{i}", i * 10, 0.5, dt.date(2026, 1, 1), None, None] for i in range(20000)]
        self.source.write_bytes(workbook(rows))
        started = time.perf_counter()
        self.mask()
        self.assertLess(time.perf_counter() - started, 20)

    def test_token_numbers_do_not_follow_sort_order(self):
        values = [f"항목{i:03d}" for i in range(60)]
        self.source.write_bytes(workbook([[v, None, None, None, None, None, None] for v in values]))
        self.mask()
        rows = load_data_js(self.project / "data" / "data.js")["rows"]
        numbers = [int(row[0].rsplit(":", 1)[1].rstrip("]")) for row in rows]
        self.assertNotEqual(numbers, sorted(numbers))

    def test_time_of_day_inside_datetimes_is_hidden(self):
        moments = [dt.datetime(2026, 3, 4, 13, 37, 11), dt.datetime(2026, 3, 4, 15, 37, 11)]
        self.source.write_bytes(workbook([["a", None, None, None, m, None, None] for m in moments]))
        self.mask()
        rows = load_data_js(self.project / "data" / "data.js")["rows"]
        first, second = (dt.datetime.fromisoformat(row[4]) for row in rows)
        self.assertEqual(second - first, dt.timedelta(hours=2))  # intervals survive
        self.assertNotIn("37:11", rows[0][4] + rows[1][4])

    def test_midnight_datetimes_keep_intervals_and_format(self):
        moments = [dt.datetime(2026, 3, 4, 1), dt.datetime(2026, 3, 4, 0), dt.datetime(2026, 3, 4, 2)]
        self.source.write_bytes(workbook([["a", None, None, None, m, None, None] for m in moments]))
        self.mask()
        rows = load_data_js(self.project / "data" / "data.js")["rows"]
        masked = [dt.datetime.fromisoformat(row[4]) for row in rows]
        self.assertTrue(all("T" in row[4] for row in rows))
        self.assertEqual([m - masked[0] for m in masked], [m - moments[0] for m in moments])
        real = load_data_js(Path(vd.swap(self.source, self.project, self.tmp / "out", self.state)["out"])
                            / "data" / "data.js")["rows"]
        self.assertEqual([row[4] for row in real], [m.isoformat() for m in moments])

    def test_symlinked_data_directory_is_refused(self):
        elsewhere = self.tmp / "elsewhere"
        elsewhere.mkdir()
        self.project.mkdir()
        (self.project / "data").symlink_to(elsewhere)
        with self.assertRaises(vd.DashboardError):
            self.mask()
        self.assertEqual(list(elsewhere.iterdir()), [])

    def test_source_inside_project_is_refused(self):
        inside = self.project / "sales.xlsx"
        inside.parent.mkdir(parents=True)
        inside.write_bytes(workbook())
        with self.assertRaises(vd.DashboardError):
            vd.mask(inside, self.project, self.state, 1, None)
        self.mask()
        with self.assertRaises(vd.DashboardError):
            vd.swap(inside, self.project, self.tmp / "out", self.state)

    def test_symlinks_and_git_files(self):
        self.mask()
        token = load_data_js(self.project / "data" / "data.js")["rows"][0][0]
        git = self.project / ".git"
        git.mkdir()
        (git / "COMMIT_EDITMSG").write_text(token, encoding="utf-8")  # never copied, so it does not block
        out = self.tmp / "out"
        vd.swap(self.source, self.project, out, self.state)
        self.assertFalse((out / ".git").exists())
        (self.project / "peek").symlink_to(self.state)
        with self.assertRaisesRegex(vd.DashboardError, "symbolic links"):
            vd.swap(self.source, self.project, out, self.state)

    def test_wrong_sheet_dimension_still_reads_all_rows(self):
        import zipfile

        buffer = io.BytesIO()
        with zipfile.ZipFile(io.BytesIO(workbook())) as old, zipfile.ZipFile(buffer, "w") as new:
            for item in old.infolist():
                data = old.read(item)
                if item.filename == "xl/worksheets/sheet1.xml":
                    data = data.replace(b'<dimension ref="A1:G4"/>', b'<dimension ref="A1"/>')
                new.writestr(item, data)
        self.source.write_bytes(buffer.getvalue())
        self.assertEqual(self.mask()["rows"], 3)


if __name__ == "__main__":
    unittest.main()
