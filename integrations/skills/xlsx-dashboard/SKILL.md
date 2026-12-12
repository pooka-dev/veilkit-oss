---
name: xlsx-dashboard
description: Build an internal dashboard from an Excel (.xlsx) sheet without showing the agent the real data. VeilKit replaces every value below the header (text → consistent tokens, numbers → synthetic values of the same shape, dates → one secret shift, times of day → hidden), the agent builds the dashboard against that data, and the real data is swapped in locally. Use when the user asks for a dashboard, report page or chart from a spreadsheet that holds company or personal data.
---

# XLSX dashboard with masked data

You build the dashboard only from masked data. The real workbook never enters your context.

## Rules

- **Never open, read, print, grep or summarize the source workbook, the `--out` directory, or the state directory (`~/.veilkit/dashboards/`).** Only the script touches them. Never run `reveal`; it prints real values and is for the user.
- Use only `data/schema.json` and `data/data.js` in the project directory. The source workbook must live outside the project; the script refuses a workbook inside it.
- **Never hard-code data values or tokens in the dashboard.** Read everything from `window.DASHBOARD_DATA` at runtime: filter options, category lists, totals, rankings and any label that names a customer or person. Column names (the header) are real and may be used. `swap` refuses to run while a token appears anywhere outside `data/`.
- Tokens such as `[[veilkit:…:3]]` are labels for text values. Equal tokens mean equal text, so grouping and counting work. Token numbers are assigned in random order and carry no meaning. Do not try to decode them, and show them as-is in the masked preview.
- Numbers are synthetic with the same digit count and decimals. Dates are shifted by an unknown number of days. Date-times are shifted by one unknown offset that also changes the time of day, so intervals between them stay real. A column that holds any time of day is written with times in every row, including midnight. Time-only cells are random. Types, shapes and row counts are real; amounts, trends and calendar positions are not. Do not draw conclusions from the masked figures.

## Workflow

1. **Ask for the inputs.** The workbook path, the sheet name (default: the first sheet), the number of header rows (default 1; only the last header row becomes column names), and a project directory for the dashboard.
2. **Mask.** Run:
   ```sh
   python3 <skill-dir>/scripts/veil_dashboard.py mask "<workbook.xlsx>" --project "<project>" [--sheet NAME] [--header-rows N]
   ```
   It prints a JSON summary (row and column counts, paths) without cell values. Stop and report if it fails.
3. **Design from the schema.** Read `data/schema.json` (column names, types `text`·`number`·`date`·`datetime`·`time`·`boolean`·`mixed`·`empty`, non-empty and distinct counts). Propose KPIs and charts to the user before building.
4. **Build.** Create `index.html` (plus optional `app.js`, `style.css`) in the project directory. Load the data with `<script src="data/data.js"></script>`, which defines `window.DASHBOARD_DATA = {columns, rows}`. Rows are arrays in column order. Dates are ISO strings (`YYYY-MM-DD`, or `YYYY-MM-DDTHH:MM:SS` when a time is present), times are `HH:MM:SS`, durations are seconds, empty cells are `null`, and Excel error cells such as `#N/A` stay as strings. The page must work when opened as a local file, so do not `fetch` the data. Prefer self-contained code or pinned CDN scripts the user approves. Insert values into the page as text (`textContent`), not as HTML.
5. **Swap in the real data.** Tell the user to run this, or run it yourself without reading the result:
   ```sh
   python3 <skill-dir>/scripts/veil_dashboard.py swap "<workbook.xlsx>" --project "<project>" --out "<new directory>"
   ```
   It refuses an `--out` that already exists unless an earlier `swap` created it, and a project that contains symbolic links. `.git` and `node_modules` are not copied. It copies the project, writes the real `data/data.js`, and reports only counts. If it reports hard-coded tokens, change those files to read from the data and run it again. The user opens `<out>/index.html`.
6. **Next period.** For a newer workbook with the same sheet name and header, run `swap` again with the new file and the same `--out`. The dashboard code does not change. If the header changed, run `mask` again (tokens and synthetic values change) and update the dashboard.

## Requirements

Python 3.11+ with VeilKit and its `xlsx` and `encryption` extras:

```sh
python3 -m pip install "veilkit[xlsx,encryption] @ https://github.com/pooka-dev/veilkit-oss/archive/refs/heads/develop.zip#subdirectory=packages/veilkit"
```

The keyset is encrypted in the state directory, which defaults to `~/.veilkit/dashboards/<hash of the project path>`. Set `VEILKIT_DASHBOARD_KEY` (32 random bytes, base64) to supply the key yourself; otherwise `mask` creates a key file readable only by the current user next to the keyset. veilkit 0.4 cannot open a keyset that veilkit 0.3 or earlier created there. Restore any dashboard values with the earlier version first, then let the user remove the old state directory and mask again.

## What stays visible

- The header names (and nothing from upper header rows), the sheet's row count, which cells are empty, each column's type and how many distinct values it holds.
- Booleans and Excel error values.
- Only the selected sheet is read. Other sheets, comments, data validation, defined names, charts, pivot tables, images and document properties are never written to the project.
- Formula cells use the value Excel last saved. A workbook created by a script without being opened in Excel may have no saved values, and those cells appear empty.
