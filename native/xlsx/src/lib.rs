//! Reversible XLSX projection over Rust's workbook reader and writer.

#[cfg(any(test, feature = "python"))]
use std::collections::HashMap;

#[cfg(feature = "python")]
use pyo3::{exceptions::PyValueError, prelude::*, types::PyBytes};

#[cfg(any(test, feature = "python"))]
mod workbook;

#[cfg(feature = "python")]
mod umya;

#[cfg(feature = "python")]
use workbook::{CellValue, Sheet, TEXT_BYTE_LIMIT};

#[cfg(feature = "python")]
const MAX_ROWS: u32 = 1_048_576;
#[cfg(feature = "python")]
const MAX_COLUMNS: u16 = 16_384;
#[cfg(feature = "python")]
const MAX_PACKAGE_BYTES: usize = 16 * 1024 * 1024;
#[cfg(feature = "python")]
const EDIT_BATCH_SIZE: usize = 512;

#[cfg(any(test, feature = "python"))]
const MAX_CELL_TEXT: usize = 32_767;
#[cfg(any(test, feature = "python"))]
const TEXT_TOO_LONG: &str = "Rewritten XLSX cell exceeds the text limit";

#[cfg(any(test, feature = "python"))]
const PREFIX_COLLISION: &str = "An input text cell contains the newly generated token prefix";

#[cfg(any(test, feature = "python"))]
fn token_prefix(keyset_id: &str) -> Result<String, &'static str> {
    if keyset_id.len() != 32
        || !keyset_id
            .bytes()
            .all(|byte| matches!(byte, b'0'..=b'9' | b'a'..=b'f'))
    {
        return Err("keyset_id must be a 32-character lowercase hexadecimal string");
    }
    Ok(format!("[[veilkit:{keyset_id}:"))
}

#[cfg(feature = "python")]
#[derive(Clone, Copy)]
struct Selection<'a> {
    sheet: Option<&'a str>,
    rows: (u32, u32),
    columns: (u16, u16),
    header_rows: u32,
}

#[cfg(feature = "python")]
impl Selection<'_> {
    fn validate(self) -> Result<(), &'static str> {
        let (first_row, last_row) = self.rows;
        let (first_column, last_column) = self.columns;
        if first_row == 0 || first_row > last_row || last_row > MAX_ROWS {
            return Err("rows must be an inclusive pair within the XLSX grid");
        }
        if first_column == 0 || first_column > last_column || last_column > MAX_COLUMNS {
            return Err("columns must be an inclusive pair within the XLSX grid");
        }
        if self.header_rows > MAX_ROWS {
            return Err("header_rows must be a nonnegative integer within the XLSX grid");
        }
        Ok(())
    }
}

#[cfg(feature = "python")]
fn selected_texts<'a>(
    sheets: &'a mut [Sheet],
    selection: Selection<'a>,
) -> Result<impl Iterator<Item = &'a mut String>, &'static str> {
    if let Some(name) = selection.sheet
        && !sheets.iter().any(|sheet| sheet.name == name)
    {
        return Err("The requested worksheet does not exist");
    }
    let first_row = (selection.rows.0 - 1).max(selection.header_rows);
    let first_column = selection.columns.0 - 1;
    Ok(sheets
        .iter_mut()
        .filter(move |sheet| selection.sheet.is_none_or(|name| name == sheet.name))
        .flat_map(|sheet| &mut sheet.cells)
        .filter_map(move |cell| match &mut cell.value {
            CellValue::Text(text)
                if !text.is_empty()
                    && (first_row..selection.rows.1).contains(&cell.row)
                    && (first_column..selection.columns.1).contains(&cell.column) =>
            {
                Some(text)
            }
            _ => None,
        }))
}

#[cfg(any(test, feature = "python"))]
fn mask_all<'a>(
    texts: impl Iterator<Item = &'a mut String>,
    prefix: &str,
) -> Result<Vec<String>, &'static str> {
    let mut ordinals = HashMap::<String, usize>::new();
    for text in texts {
        if text.contains(prefix) {
            return Err(PREFIX_COLLISION);
        }
        let ordinal = match ordinals.get(text.as_str()) {
            Some(&ordinal) => ordinal,
            None => {
                let ordinal = ordinals.len() + 1;
                ordinals.insert(std::mem::take(text), ordinal);
                ordinal
            }
        };
        *text = format!("{prefix}{ordinal}]]");
    }

    let mut originals = vec![String::new(); ordinals.len()];
    for (original, ordinal) in ordinals {
        originals[ordinal - 1] = original;
    }
    Ok(originals)
}

#[cfg(any(test, feature = "python"))]
fn utf16_len(text: &str) -> usize {
    if text.is_ascii() {
        text.len()
    } else {
        text.encode_utf16().count()
    }
}

#[cfg(any(test, feature = "python"))]
fn append_restored(output: &mut String, units: &mut usize, part: &str) -> Result<(), &'static str> {
    *units += utf16_len(part);
    if *units > MAX_CELL_TEXT {
        return Err(TEXT_TOO_LONG);
    }
    output.push_str(part);
    Ok(())
}

#[cfg(any(test, feature = "python"))]
fn restore_text(
    text: &str,
    prefix: &str,
    originals: &HashMap<String, String>,
) -> Result<Option<String>, &'static str> {
    let mut output = String::new();
    let mut units = 0;
    let mut search_from = 0;
    let mut emitted = 0;
    while let Some(relative) = text[search_from..].find(prefix) {
        let start = search_from + relative;
        let ordinal_start = start + prefix.len();
        search_from = ordinal_start;
        let suffix = &text[ordinal_start..];
        if !matches!(suffix.as_bytes().first(), Some(b'1'..=b'9')) {
            continue;
        }
        let digits = suffix.bytes().take_while(u8::is_ascii_digit).count();
        if !suffix[digits..].starts_with("]]") {
            continue;
        }
        search_from += digits + 2;
        if let Some(original) = originals.get(&suffix[..digits]) {
            append_restored(&mut output, &mut units, &text[emitted..start])?;
            append_restored(&mut output, &mut units, original)?;
            emitted = search_from;
        }
    }

    if emitted == 0 {
        return Ok(None);
    }
    append_restored(&mut output, &mut units, &text[emitted..])?;
    Ok(Some(output))
}

#[cfg(feature = "python")]
fn package_size(data: &[u8]) -> Result<(), &'static str> {
    if data.len() > MAX_PACKAGE_BYTES {
        return Err("Office package exceeds the 16 MiB input limit");
    }
    Ok(())
}

#[cfg(feature = "python")]
fn mask_pii<'a>(
    texts: impl Iterator<Item = &'a mut String>,
    prefix: &str,
    edit_batch: &Bound<'_, PyAny>,
) -> PyResult<()> {
    let mut texts = texts;
    loop {
        let batch: Vec<_> = texts.by_ref().take(EDIT_BATCH_SIZE).collect();
        if batch.is_empty() {
            return Ok(());
        }
        let values: Vec<_> = batch.iter().map(|text| text.as_str()).collect();
        if values.iter().any(|value| value.contains(prefix)) {
            return Err(PyValueError::new_err(PREFIX_COLLISION));
        }
        let replacements: Vec<String> = edit_batch
            .call1((values,))
            .and_then(|result| result.extract())
            .map_err(|_| PyValueError::new_err("The XLSX text edit callback failed"))?;
        if replacements.len() != batch.len() {
            return Err(PyValueError::new_err(
                "The XLSX text edit callback must return one string for each input string",
            ));
        }
        for (text, replacement) in batch.into_iter().zip(replacements) {
            if utf16_len(&replacement) > MAX_CELL_TEXT {
                return Err(PyValueError::new_err(TEXT_TOO_LONG));
            }
            *text = replacement;
        }
    }
}

#[cfg(feature = "python")]
#[pyfunction]
#[pyo3(signature = (data, keyset_id, sheet, rows, columns, header_rows, edit_batch=None))]
#[allow(clippy::too_many_arguments)]
fn mask<'py>(
    py: Python<'py>,
    data: &Bound<'py, PyBytes>,
    keyset_id: &str,
    sheet: Option<&str>,
    rows: (u32, u32),
    columns: (u16, u16),
    header_rows: u32,
    edit_batch: Option<&Bound<'py, PyAny>>,
) -> PyResult<(Bound<'py, PyBytes>, Vec<String>)> {
    let prefix = token_prefix(keyset_id).map_err(PyValueError::new_err)?;
    let selection = Selection {
        sheet,
        rows,
        columns,
        header_rows,
    };
    selection.validate().map_err(PyValueError::new_err)?;

    let input = data.as_bytes();
    package_size(input).map_err(PyValueError::new_err)?;
    let (output, originals) = if let Some(edit_batch) = edit_batch {
        let mut sheets = py
            .detach(|| workbook::read(input))
            .map_err(PyValueError::new_err)?;
        let texts = selected_texts(&mut sheets, selection).map_err(PyValueError::new_err)?;
        mask_pii(texts, &prefix, edit_batch)?;
        let output = py
            .detach(|| workbook::write(sheets))
            .map_err(PyValueError::new_err)?;
        (output, Vec::new())
    } else {
        py.detach(|| {
            let mut sheets = workbook::read(input)?;
            let originals = mask_all(selected_texts(&mut sheets, selection)?, &prefix)?;
            Ok::<_, &'static str>((workbook::write(sheets)?, originals))
        })
        .map_err(PyValueError::new_err)?
    };
    package_size(&output).map_err(PyValueError::new_err)?;
    Ok((PyBytes::new(py, &output), originals))
}

#[cfg(feature = "python")]
#[pyfunction]
fn restore<'py>(
    py: Python<'py>,
    data: &Bound<'py, PyBytes>,
    keyset_id: &str,
    originals: HashMap<String, String>,
) -> PyResult<Bound<'py, PyBytes>> {
    let prefix = token_prefix(keyset_id).map_err(PyValueError::new_err)?;
    let input = data.as_bytes();
    package_size(input).map_err(PyValueError::new_err)?;
    let output = py
        .detach(|| {
            let mut sheets = workbook::read(input)?;
            let mut text_bytes = 0;
            for cell in sheets.iter_mut().flat_map(|sheet| &mut sheet.cells) {
                if let CellValue::Text(text) = &mut cell.value {
                    if let Some(restored) = restore_text(text, &prefix, &originals)? {
                        *text = restored;
                    }
                    text_bytes += text.len();
                    if text_bytes > TEXT_BYTE_LIMIT {
                        return Err("XLSX exceeds the bulk text byte limit");
                    }
                }
            }
            workbook::write(sheets)
        })
        .map_err(PyValueError::new_err)?;
    package_size(&output).map_err(PyValueError::new_err)?;
    Ok(PyBytes::new(py, &output))
}

#[cfg(feature = "python")]
#[pymodule]
fn veilkit_native_xlsx(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add_function(wrap_pyfunction!(mask, module)?)?;
    module.add_function(wrap_pyfunction!(restore, module)?)?;
    module.add_function(wrap_pyfunction!(umya::rewrite_workbook, module)?)
}

#[cfg(test)]
mod tests {
    use super::*;

    const KEYSET_ID: &str = "0123456789abcdef0123456789abcdef";

    #[test]
    fn masks_unique_values_in_first_appearance_order() {
        let prefix = token_prefix(KEYSET_ID).unwrap();
        let mut input = ["한글", "name", "한글"].map(str::to_owned);
        assert_eq!(
            mask_all(input.iter_mut(), &prefix).unwrap(),
            ["한글", "name"]
        );
        assert_eq!(input, [1, 2, 1].map(|n| format!("{prefix}{n}]]")));
    }

    #[test]
    fn rejects_an_existing_token_prefix_and_an_invalid_key_id() {
        let prefix = token_prefix(KEYSET_ID).unwrap();
        let mut input = [format!("before {prefix}1]]")];
        assert_eq!(mask_all(input.iter_mut(), &prefix), Err(PREFIX_COLLISION));
        assert!(token_prefix(&KEYSET_ID.to_uppercase()).is_err());
    }

    #[test]
    fn restores_only_known_canonical_ordinals_in_one_pass() {
        let prefix = token_prefix(KEYSET_ID).unwrap();
        let other = "[[veilkit:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa:1]]";
        let unknown = format!("{prefix}3]]");
        let leading_zero = format!("{prefix}01]]");
        let nested = format!("{prefix}2]]");
        let originals = HashMap::from([
            ("1".to_owned(), nested.clone()),
            ("2".to_owned(), "한글".to_owned()),
        ]);
        let input = format!("🙂{other} {unknown} {leading_zero} {prefix}1]] {nested}");
        let expected = format!("🙂{other} {unknown} {leading_zero} {nested} 한글");
        assert_eq!(
            restore_text(&input, &prefix, &originals),
            Ok(Some(expected))
        );
        assert_eq!(restore_text(&unknown, &prefix, &originals), Ok(None));
        assert_eq!(
            restore_text(&format!("{prefix}{nested}"), &prefix, &originals),
            Ok(Some(format!("{prefix}한글")))
        );
    }

    #[test]
    fn rejects_token_repetition_that_exceeds_the_excel_text_limit() {
        let prefix = token_prefix(KEYSET_ID).unwrap();
        let token = format!("{prefix}1]]");
        let original = "🙂".repeat(10_000);
        let originals = HashMap::from([("1".to_owned(), original.clone())]);
        assert_eq!(
            restore_text(&token, &prefix, &originals),
            Ok(Some(original))
        );
        assert_eq!(
            restore_text(&token.repeat(2), &prefix, &originals),
            Err(TEXT_TOO_LONG)
        );
    }
}
