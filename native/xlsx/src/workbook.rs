//! Read sparse worksheet values and write a new XLSX package in memory.

use std::io::Cursor;

use calamine::{DataRef, Reader, SheetType, SheetVisible, Xlsx};
use rust_xlsxwriter::Workbook;

use crate::{MAX_CELL_TEXT, TEXT_TOO_LONG, utf16_len};

const ROW_LIMIT: u32 = 1_048_576;
const COLUMN_LIMIT: u32 = 16_384;
const CELL_LIMIT: usize = 1_000_000;
const ROW_SPAN_LIMIT: u32 = 4 * ROW_LIMIT;
pub(crate) const TEXT_BYTE_LIMIT: usize = 64 * 1024 * 1024;
const EXACT_INTEGER_LIMIT: u64 = 1 << 53;
const READ_ERROR: &str = "Invalid or unsupported XLSX workbook";
const WRITE_ERROR: &str = "Could not write the XLSX values workbook";

pub(crate) struct Sheet {
    pub(crate) name: String,
    pub(crate) cells: Vec<Cell>,
    visible: SheetVisible,
}

pub(crate) struct Cell {
    pub(crate) row: u32,
    pub(crate) column: u16,
    pub(crate) value: CellValue,
}

pub(crate) enum CellValue {
    Text(String),
    Number(f64),
    Boolean(bool),
}

fn count_text(text: &str, text_bytes: &mut usize) -> Result<(), &'static str> {
    if utf16_len(text) > MAX_CELL_TEXT {
        return Err(TEXT_TOO_LONG);
    }
    *text_bytes = text_bytes
        .checked_add(text.len())
        .filter(|bytes| *bytes <= TEXT_BYTE_LIMIT)
        .ok_or("XLSX exceeds the bulk text byte limit")?;
    Ok(())
}

fn cell_value(
    source: DataRef<'_>,
    text_bytes: &mut usize,
) -> Result<Option<CellValue>, &'static str> {
    let value = match source {
        DataRef::Empty => return Ok(None),
        DataRef::String(ref text) if text.is_empty() => return Ok(None),
        DataRef::SharedString("") => return Ok(None),
        DataRef::String(text) => {
            count_text(&text, text_bytes)?;
            CellValue::Text(text)
        }
        DataRef::SharedString(text) => {
            count_text(text, text_bytes)?;
            CellValue::Text(text.to_owned())
        }
        DataRef::Float(value) if value.is_finite() => CellValue::Number(value),
        DataRef::Int(value) if value.unsigned_abs() <= EXACT_INTEGER_LIMIT => {
            CellValue::Number(value as f64)
        }
        DataRef::Float(_) | DataRef::Int(_) => return Err("Unsupported XLSX numeric value"),
        DataRef::Bool(value) => CellValue::Boolean(value),
        DataRef::DateTime(_) | DataRef::DateTimeIso(_) | DataRef::DurationIso(_) => {
            return Err("XLSX bulk export requires values without dates or durations");
        }
        DataRef::Error(_) => return Err("XLSX bulk export requires values without error cells"),
    };
    Ok(Some(value))
}

pub(crate) fn read(data: &[u8]) -> Result<Vec<Sheet>, &'static str> {
    let mut workbook = Xlsx::new(Cursor::new(data)).map_err(|_| READ_ERROR)?;
    let metadata = workbook.sheets_metadata().to_vec();
    if !metadata
        .iter()
        .any(|sheet| sheet.visible == SheetVisible::Visible)
    {
        return Err("XLSX bulk export requires at least one visible worksheet");
    }

    let mut sheets = Vec::with_capacity(metadata.len());
    let mut count = 0;
    let mut text_bytes = 0;
    for source in metadata {
        if source.typ != SheetType::WorkSheet {
            return Err("XLSX bulk export requires worksheet tabs only");
        }

        let mut reader = workbook
            .worksheet_cells_reader(&source.name)
            .map_err(|_| READ_ERROR)?;
        let mut cells = Vec::new();
        let mut previous = None;
        while let Some(record) = reader
            .next_cell_with_formula_metadata()
            .map_err(|_| READ_ERROR)?
        {
            if record.formula.is_some() {
                return Err("XLSX bulk export requires values without formulas");
            }
            count += 1;
            if count > CELL_LIMIT {
                return Err("XLSX exceeds the bulk cell limit");
            }
            let (row, column) = record.pos;
            if row >= ROW_LIMIT || column >= COLUMN_LIMIT {
                return Err("XLSX cell coordinate is outside the worksheet grid");
            }
            if previous.is_some_and(|position| position >= record.pos) {
                return Err("XLSX bulk export requires unique cells in row and column order");
            }
            previous = Some(record.pos);
            if let Some(value) = cell_value(record.value, &mut text_bytes)? {
                cells.push(Cell {
                    row,
                    column: column as u16,
                    value,
                });
            }
        }
        sheets.push(Sheet {
            name: source.name,
            cells,
            visible: source.visible,
        });
    }
    Ok(sheets)
}

pub(crate) fn write(sheets: Vec<Sheet>) -> Result<Vec<u8>, &'static str> {
    // The writer scans gaps between each sheet's first and last populated row.
    let mut row_span = 0;
    for sheet in &sheets {
        if let (Some(first), Some(last)) = (sheet.cells.first(), sheet.cells.last()) {
            row_span += last.row - first.row + 1;
            if row_span > ROW_SPAN_LIMIT {
                return Err("XLSX exceeds the bulk worksheet row span limit");
            }
        }
    }

    let mut workbook = Workbook::new();
    let mut active_sheet = false;
    let mut text_bytes = 0;
    for sheet in sheets {
        let target = workbook.add_worksheet();
        target.set_name(sheet.name).map_err(|_| WRITE_ERROR)?;
        match sheet.visible {
            SheetVisible::Visible => {
                if !active_sheet {
                    // The writer defaults to the first tab even if it is hidden.
                    target.set_active(true);
                    active_sheet = true;
                }
            }
            SheetVisible::Hidden => {
                target.set_hidden(true);
            }
            SheetVisible::VeryHidden => {
                target.set_very_hidden(true);
            }
        }

        for cell in sheet.cells {
            match cell.value {
                CellValue::Text(text) => {
                    count_text(&text, &mut text_bytes)?;
                    target.write_string(cell.row, cell.column, text)
                }
                CellValue::Number(value) => target.write_number(cell.row, cell.column, value),
                CellValue::Boolean(value) => target.write_boolean(cell.row, cell.column, value),
            }
            .map_err(|_| WRITE_ERROR)?;
        }
    }
    workbook.save_to_buffer().map_err(|_| WRITE_ERROR)
}

#[cfg(test)]
mod tests {
    use super::*;
    use rust_xlsxwriter::Formula;

    #[test]
    fn round_trip_keeps_sparse_coordinates_types_and_visibility() {
        let mut workbook = Workbook::new();
        let hidden = workbook.add_worksheet();
        hidden.set_name("Hidden").unwrap().set_hidden(true);
        let sheet = workbook.add_worksheet();
        sheet.set_name("Values").unwrap().set_active(true);
        sheet.write_string(0, 0, "=literal").unwrap();
        sheet.write_boolean(0, 2, true).unwrap();
        sheet
            .write_number(ROW_LIMIT - 1, (COLUMN_LIMIT - 1) as u16, 7.5)
            .unwrap();

        let source = read(&workbook.save_to_buffer().unwrap()).unwrap();
        let restored = read(&write(source).unwrap()).unwrap();

        assert_eq!(restored[0].name, "Hidden");
        assert_eq!(restored[0].visible, SheetVisible::Hidden);
        assert!(restored[0].cells.is_empty());
        let cells = &restored[1].cells;
        assert_eq!(cells.len(), 3);
        assert!(matches!(&cells[0].value, CellValue::Text(value) if value == "=literal"));
        assert!(matches!(&cells[1].value, CellValue::Boolean(true)));
        assert!(matches!(&cells[2].value, CellValue::Number(value) if *value == 7.5));
        assert_eq!(cells[2].row, ROW_LIMIT - 1);
        assert_eq!(u32::from(cells[2].column), COLUMN_LIMIT - 1);
    }

    #[test]
    fn refuses_formula_without_a_cached_value() {
        let mut workbook = Workbook::new();
        workbook
            .add_worksheet()
            .write_formula(0, 0, Formula::new("=1+1").set_result(""))
            .unwrap();
        assert!(matches!(
            read(&workbook.save_to_buffer().unwrap()),
            Err("XLSX bulk export requires values without formulas")
        ));
    }

    #[test]
    fn bounds_the_writer_scan_across_many_sparse_sheets() {
        let sheets = (0..5)
            .map(|index| Sheet {
                name: format!("Sheet {index}"),
                cells: [0, ROW_LIMIT - 1]
                    .into_iter()
                    .map(|row| Cell {
                        row,
                        column: 0,
                        value: CellValue::Boolean(true),
                    })
                    .collect(),
                visible: SheetVisible::Visible,
            })
            .collect();
        assert_eq!(
            write(sheets),
            Err("XLSX exceeds the bulk worksheet row span limit")
        );
    }
}
