use std::io::{self, Write};

use ::csv::{Error as CsvError, ErrorKind, ReaderBuilder, StringRecord, Terminator, WriterBuilder};
use pyo3::{exceptions::PyValueError, prelude::*, types::PyBytes};

use crate::TEXT_LIMIT;

const UTF8_BOM: &[u8] = b"\xef\xbb\xbf";

struct CsvOutput {
    bytes: Option<Vec<u8>>,
    remaining: usize,
    first_write: bool,
}

impl Write for CsvOutput {
    fn write(&mut self, data: &[u8]) -> io::Result<usize> {
        let quote_bom = self.first_write && data.starts_with(UTF8_BOM);
        let length = data.len() + if quote_bom { 2 } else { 0 };
        self.remaining = self
            .remaining
            .checked_sub(length)
            .ok_or_else(|| io::Error::other("CSV exceeds the 16 MiB output limit"))?;
        self.first_write = false;
        if let Some(bytes) = &mut self.bytes {
            bytes.extend_from_slice(data);
        }
        Ok(data.len())
    }

    fn flush(&mut self) -> io::Result<()> {
        Ok(())
    }
}

fn validate_csv_quotes(data: &[u8]) -> PyResult<()> {
    enum Field {
        Start,
        Bare,
        Quoted,
        Closed,
    }
    let mut state = Field::Start;
    for byte in data {
        state = match (&state, byte) {
            (Field::Start | Field::Closed, b'"') => Field::Quoted,
            (Field::Quoted, b'"') => Field::Closed,
            (Field::Quoted, _) => Field::Quoted,
            (Field::Start | Field::Bare | Field::Closed, b',' | b'\r' | b'\n') => Field::Start,
            (Field::Bare, b'"') | (Field::Closed, _) => {
                return Err(PyValueError::new_err("Invalid CSV quoting"));
            }
            (Field::Start | Field::Bare, _) => Field::Bare,
        };
    }
    if matches!(state, Field::Quoted) {
        return Err(PyValueError::new_err("Unclosed CSV field"));
    }
    Ok(())
}

/// Returns the first record terminator outside quotes and whether the input ends with one.
fn line_ending(data: &[u8]) -> (&'static [u8], bool) {
    let mut quoted = false;
    let mut ending: &'static [u8] = b"\r\n";
    for (index, byte) in data.iter().enumerate() {
        match byte {
            b'"' => quoted = !quoted,
            b'\r' if !quoted => {
                if data.get(index + 1) != Some(&b'\n') {
                    ending = b"\r";
                }
                break;
            }
            b'\n' if !quoted => {
                ending = b"\n";
                break;
            }
            _ => {}
        }
    }
    // Quotes are validated first, so a final line break is a record terminator.
    (ending, matches!(data.last(), Some(b'\r' | b'\n')))
}

#[pyfunction]
pub(crate) fn rewrite_csv<'py>(
    py: Python<'py>,
    data: &[u8],
    header: bool,
    columns: Option<(usize, usize)>,
    editor: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyBytes>> {
    let has_bom = data.starts_with(UTF8_BOM);
    let body = data.strip_prefix(UTF8_BOM).unwrap_or(data);
    validate_csv_quotes(body)?;
    let (ending, trailing) = line_ending(body);
    let terminator = match ending {
        b"\r\n" => Terminator::CRLF,
        _ => Terminator::Any(ending[0]),
    };
    // The writer always ends the last record; reserve room for the ending removed below.
    let stripped = if trailing { 0 } else { ending.len() };
    let invalid = |error: CsvError| match error.kind() {
        ErrorKind::Io(_) => PyValueError::new_err("CSV exceeds the 16 MiB output limit"),
        _ => PyValueError::new_err("Invalid or inconsistent UTF-8 CSV"),
    };
    let mut reader = ReaderBuilder::new().has_headers(false).from_reader(data);
    let make_writer = |bytes| {
        WriterBuilder::new()
            .terminator(terminator)
            .from_writer(CsvOutput {
                bytes,
                remaining: TEXT_LIMIT - if has_bom { UTF8_BOM.len() } else { 0 } + stripped,
                first_write: true,
            })
    };
    let mut writer = make_writer(Some(Vec::new()));
    let mut original = make_writer(None);
    let mut record = StringRecord::new();
    let mut first = true;
    while reader.read_record(&mut record).map_err(invalid)? {
        original.write_record(&record).map_err(invalid)?;
        if first && columns.is_some_and(|(_, end)| end > record.len()) {
            return Err(PyValueError::new_err(
                "CSV column scope exceeds the record width",
            ));
        }
        if first && header {
            writer.write_record(&record).map_err(invalid)?;
        } else {
            for (index, value) in record.iter().enumerate() {
                let selected =
                    columns.is_none_or(|(start, end)| (start..=end).contains(&(index + 1)));
                let replacement = if selected && !value.is_empty() {
                    editor.call1((value,))?.extract::<Option<String>>()?
                } else {
                    None
                };
                writer
                    .write_field(replacement.as_deref().unwrap_or(value))
                    .map_err(invalid)?;
            }
            writer
                .write_record(std::iter::empty::<&str>())
                .map_err(invalid)?;
        }
        first = false;
    }
    original
        .flush()
        .map_err(|_| PyValueError::new_err("Canonical CSV exceeds the 16 MiB output limit"))?;
    writer
        .flush()
        .map_err(|_| PyValueError::new_err("CSV exceeds the 16 MiB output limit"))?;
    let mut output = writer
        .into_inner()
        .map_err(|_| PyValueError::new_err("Could not serialize CSV"))?
        .bytes
        .expect("the output writer collects bytes");
    if !trailing && output.ends_with(ending) {
        output.truncate(output.len() - ending.len());
    }
    if output.starts_with(UTF8_BOM) {
        // Quote a literal leading U+FEFF so a later read preserves the field.
        let end = output
            .iter()
            .position(|byte| matches!(byte, b',' | b'\r' | b'\n'))
            .unwrap_or(output.len());
        output.insert(end, b'"');
        output.insert(0, b'"');
    }
    Ok(PyBytes::new(py, &output))
}
