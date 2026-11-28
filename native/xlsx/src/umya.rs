use std::io::Cursor;

use pyo3::{exceptions::PyValueError, prelude::*, types::PyBytes};
use umya_spreadsheet::{CellRawValue, reader, writer};

#[pyfunction]
pub fn rewrite_workbook<'py>(
    py: Python<'py>,
    data: &[u8],
    sheet: Option<&str>,
    rows: (u32, u32),
    columns: (u32, u32),
    text_editor: &Bound<'py, PyAny>,
    rich_editor: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyBytes>> {
    let mut workbook = reader::xlsx::read_reader(Cursor::new(data), true)
        .map_err(|_| PyValueError::new_err("Could not read XLSX with umya"))?;
    if let Some(name) = sheet {
        workbook
            .sheet_by_name(name)
            .map_err(|_| PyValueError::new_err("The requested worksheet does not exist"))?;
    }
    for worksheet in workbook.sheet_collection_mut() {
        if sheet.is_some_and(|name| name != worksheet.name()) {
            continue;
        }
        let mut cells = worksheet.cells_mut();
        cells.retain(|cell| {
            let coordinate = cell.coordinate();
            (rows.0..=rows.1).contains(&coordinate.row_num())
                && (columns.0..=columns.1).contains(&coordinate.col_num())
                && cell.formula_obj().is_none()
        });
        cells.sort_unstable_by_key(|cell| {
            (cell.coordinate().row_num(), cell.coordinate().col_num())
        });
        for cell in cells {
            match cell.raw_value() {
                CellRawValue::String(text) => {
                    if let Some(changed) = text_editor
                        .call1((text.as_ref(),))?
                        .extract::<Option<String>>()?
                    {
                        cell.set_value_string(changed);
                    }
                }
                CellRawValue::RichText(text) => {
                    let parts: Vec<&str> = text
                        .rich_text_elements()
                        .iter()
                        .map(|part| part.text())
                        .collect();
                    let changed = rich_editor
                        .call1((parts,))?
                        .extract::<Option<Vec<String>>>()?;
                    if let Some(parts) = changed {
                        let mut rich = text.clone();
                        if parts.len() != rich.rich_text_elements().len() {
                            return Err(PyValueError::new_err("Invalid rich-text replacement"));
                        }
                        for (run, value) in rich.rich_text_elements_mut().iter_mut().zip(parts) {
                            run.set_text(value);
                        }
                        rich.rich_text_elements_mut()
                            .retain(|run| !run.text().is_empty());
                        cell.set_rich_text(rich);
                    }
                }
                _ => {}
            }
        }
    }

    let mut data = Vec::new();
    writer::xlsx::write_writer(&workbook, &mut data)
        .map_err(|_| PyValueError::new_err("Could not write XLSX with umya"))?;
    Ok(PyBytes::new(py, &data))
}
