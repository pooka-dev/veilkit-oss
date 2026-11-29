use std::{
    io::{self, Cursor, Write},
    ops::Range,
};

use csv::{ReaderBuilder, StringRecord, Terminator, WriterBuilder};
use image::{
    DynamicImage, ExtendedColorType, ImageDecoder, ImageEncoder, ImageFormat, ImageReader, Limits,
    Rgb, RgbImage,
    codecs::png::{CompressionType, FilterType, PngEncoder},
};
use pulldown_cmark::{Event, Parser, Tag, TagEnd};
use pyo3::{exceptions::PyValueError, prelude::*, types::PyBytes};

const UTF8_BOM: &[u8] = b"\xef\xbb\xbf";
const TEXT_LIMIT: usize = 16 * 1024 * 1024;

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

#[pyfunction]
fn rewrite_csv<'py>(
    py: Python<'py>,
    data: &[u8],
    header: bool,
    columns: Option<(usize, usize)>,
    editor: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyBytes>> {
    let has_bom = data.starts_with(UTF8_BOM);
    validate_csv_quotes(data.strip_prefix(UTF8_BOM).unwrap_or(data))?;
    let invalid = |error: csv::Error| match error.kind() {
        csv::ErrorKind::Io(_) => PyValueError::new_err("CSV exceeds the 16 MiB output limit"),
        _ => PyValueError::new_err("Invalid or inconsistent UTF-8 CSV"),
    };
    let mut reader = ReaderBuilder::new().has_headers(false).from_reader(data);
    let make_writer = |bytes| {
        WriterBuilder::new()
            .terminator(Terminator::CRLF)
            .from_writer(CsvOutput {
                bytes,
                remaining: TEXT_LIMIT - if has_bom { UTF8_BOM.len() } else { 0 },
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

#[pyfunction(signature = (source, editor, *, classify_prose = false))]
fn rewrite_markdown(
    source: &str,
    editor: &Bound<'_, PyAny>,
    classify_prose: bool,
) -> PyResult<String> {
    rewrite_markdown_spans(source, editor, classify_prose, false)
}

#[pyfunction]
fn rewrite_markdown_groups(source: &str, editor: &Bound<'_, PyAny>) -> PyResult<String> {
    rewrite_markdown_spans(source, editor, false, true)
}

fn rewrite_markdown_spans(
    source: &str,
    editor: &Bound<'_, PyAny>,
    classify_prose: bool,
    group_inline: bool,
) -> PyResult<String> {
    let mut spans: Vec<(Range<usize>, bool)> = Vec::new();
    let mut prose = false;
    let mut paragraph = false;
    let mut excluded = 0usize;
    let mut items = 0usize;
    let mut quotes = 0usize;
    for (event, range) in Parser::new(source).into_offset_iter() {
        match event {
            Event::Start(Tag::Paragraph) => {
                prose = true;
                paragraph = true;
            }
            Event::End(TagEnd::Paragraph) => {
                prose = false;
                paragraph = false;
            }
            Event::Start(Tag::Heading { .. }) => prose = true,
            Event::End(TagEnd::Heading(_)) => prose = false,
            Event::Start(Tag::Item) => items += 1,
            Event::End(TagEnd::Item) => items -= 1,
            Event::Start(Tag::BlockQuote(_)) => quotes += 1,
            Event::End(TagEnd::BlockQuote(_)) => quotes -= 1,
            Event::Start(
                Tag::Link { .. } | Tag::Image { .. } | Tag::CodeBlock(_) | Tag::HtmlBlock,
            ) => excluded += 1,
            Event::End(TagEnd::Link | TagEnd::Image | TagEnd::CodeBlock | TagEnd::HtmlBlock) => {
                excluded -= 1
            }
            Event::Text(text)
                if (prose || items != 0) && excluded == 0 && source[range.clone()] == *text =>
            {
                let eligible = paragraph && items == 0 && quotes == 0;
                if let Some((previous, previous_eligible)) = spans
                    .last_mut()
                    .filter(|(previous, _)| previous.end == range.start)
                {
                    previous.end = range.end;
                    *previous_eligible &= eligible;
                } else {
                    spans.push((range, eligible));
                }
            }
            _ => {}
        }
    }
    let mut output = String::with_capacity(source.len());
    let mut cursor = 0;
    let mut append = |span: &Range<usize>, replacement: &str| -> PyResult<()> {
        if output.len() + span.start - cursor + replacement.len() > TEXT_LIMIT {
            return Err(PyValueError::new_err(
                "Markdown exceeds the 16 MiB output limit",
            ));
        }
        output.push_str(&source[cursor..span.start]);
        output.push_str(replacement);
        cursor = span.end;
        Ok(())
    };
    for group in spans.chunk_by(|(previous, _), (next, _)| {
        group_inline
            && source[previous.end..next.start]
                .bytes()
                .all(|byte| matches!(byte, b'*' | b'_'))
    }) {
        if group_inline {
            let parts: Vec<_> = group
                .iter()
                .map(|(span, _)| &source[span.clone()])
                .collect();
            if let Some(replacements) = editor.call1((parts,))?.extract::<Option<Vec<String>>>()? {
                if replacements.len() != group.len() {
                    return Err(PyValueError::new_err(
                        "The Markdown group editor must return one string per span",
                    ));
                }
                for ((span, _), replacement) in group.iter().zip(&replacements) {
                    append(span, replacement)?;
                }
            }
            continue;
        }

        let (span, eligible) = &group[0];
        let text = &source[span.clone()];
        let edited = if classify_prose {
            let line_alone = *eligible
                && !text.contains(['\r', '\n'])
                && (span.start == 0 || matches!(source.as_bytes()[span.start - 1], b'\r' | b'\n'))
                && (span.end == source.len() || source[span.end..].starts_with(['\r', '\n']));
            editor.call1((text, line_alone))?
        } else {
            editor.call1((text,))?
        };
        if let Some(replacement) = edited.extract::<Option<String>>()? {
            append(span, &replacement)?;
        }
    }
    if output.len() + source.len() - cursor > TEXT_LIMIT {
        return Err(PyValueError::new_err(
            "Markdown exceeds the 16 MiB output limit",
        ));
    }
    output.push_str(&source[cursor..]);
    let structure = |event: &Event<'_>| !matches!(event, Event::Text(_));
    if !Parser::new(source)
        .filter(structure)
        .eq(Parser::new(&output).filter(structure))
    {
        return Err(PyValueError::new_err(
            "The edit changes CommonMark structure",
        ));
    }
    Ok(output)
}

fn png_preflight(data: &[u8]) -> PyResult<Option<&[u8]>> {
    const SIGNATURE: &[u8] = b"\x89PNG\r\n\x1a\n";
    let invalid = || PyValueError::new_err("Invalid or unsupported single-frame PNG");
    if data.len() < 33 || !data.starts_with(SIGNATURE) || &data[12..16] != b"IHDR" {
        return Err(invalid());
    }
    let width = u32::from_be_bytes(data[16..20].try_into().unwrap());
    let height = u32::from_be_bytes(data[20..24].try_into().unwrap());
    if width == 0 || height == 0 || u64::from(width) * u64::from(height) > 20_000_000 {
        return Err(PyValueError::new_err(
            "Image exceeds the 20 megapixel limit",
        ));
    }
    if data[24] != 8 || !matches!(data[25], 2 | 6) {
        return Err(PyValueError::new_err(
            "Rust PNG accepts only 8-bit RGB or RGBA",
        ));
    }
    let mut chunks = &data[8..];
    let mut exif = None;
    let mut seen_data = false;
    while chunks.len() >= 12 {
        let length = u32::from_be_bytes(chunks[..4].try_into().unwrap()) as usize;
        let kind = &chunks[4..8];
        if length > chunks.len() - 12 || kind == b"acTL" {
            return Err(invalid());
        }
        match kind {
            b"IEND" => return Ok(exif),
            b"IDAT" => seen_data = true,
            b"eXIf" => {
                if seen_data || exif.is_some() || length > 65_535 {
                    return Err(PyValueError::new_err(
                        "Unsupported PNG orientation metadata",
                    ));
                }
                exif = Some(&chunks[8..8 + length]);
            }
            b"iTXt" | b"tEXt" | b"zTXt" => {
                let keyword = chunks[8..8 + length].split(|byte| *byte == 0).next();
                if matches!(
                    keyword,
                    Some(b"XML:com.adobe.xmp" | b"Raw profile type exif" | b"exif" | b"xmp")
                ) {
                    return Err(PyValueError::new_err(
                        "Unsupported PNG orientation metadata",
                    ));
                }
            }
            _ => {}
        }
        chunks = &chunks[length + 12..];
    }
    Err(invalid())
}

#[pyfunction]
fn mask_png<'py>(
    py: Python<'py>,
    data: &[u8],
    boxes: Vec<(u32, u32, u32, u32)>,
    padding: u32,
    reference_orientation: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyBytes>> {
    let exif = png_preflight(data)?;
    let invalid = |_| PyValueError::new_err("Invalid or unsupported single-frame PNG");
    let mut reader = ImageReader::with_format(Cursor::new(data), ImageFormat::Png);
    let mut limits = Limits::default();
    limits.max_alloc = Some(160 * 1024 * 1024);
    reader.limits(limits);
    let mut decoder = reader.into_decoder().map_err(invalid)?;
    let orientation = decoder.orientation().map_err(invalid)?;
    if let Some(exif) = exif {
        let expected = reference_orientation
            .call1((PyBytes::new(py, exif),))?
            .extract::<u8>()?;
        if orientation.to_exif() != expected {
            return Err(PyValueError::new_err(
                "Unsupported PNG orientation metadata",
            ));
        }
    }
    let mut decoded = DynamicImage::from_decoder(decoder).map_err(invalid)?;
    decoded.apply_orientation(orientation);
    let mut pixels = match decoded {
        DynamicImage::ImageRgb8(rgb) => rgb,
        value => {
            let rgba = value.into_rgba8();
            RgbImage::from_fn(rgba.width(), rgba.height(), |x, y| {
                let [r, g, b, a] = rgba.get_pixel(x, y).0;
                let alpha = u16::from(a);
                Rgb([r, g, b]
                    .map(|c| ((u16::from(c) * alpha + 255 * (255 - alpha) + 127) / 255) as u8))
            })
        }
    };
    for (left, top, right, bottom) in boxes {
        if left >= right || right > pixels.width() || top >= bottom || bottom > pixels.height() {
            return Err(PyValueError::new_err(
                "Region extends outside the orientation-corrected image",
            ));
        }
        for y in top.saturating_sub(padding)..bottom.saturating_add(padding).min(pixels.height()) {
            for x in left.saturating_sub(padding)..right.saturating_add(padding).min(pixels.width())
            {
                pixels.put_pixel(x, y, Rgb([0, 0, 0]));
            }
        }
    }
    let mut output = Vec::new();
    PngEncoder::new_with_quality(&mut output, CompressionType::Default, FilterType::Adaptive)
        .write_image(
            pixels.as_raw(),
            pixels.width(),
            pixels.height(),
            ExtendedColorType::Rgb8,
        )
        .map_err(invalid)?;
    Ok(PyBytes::new(py, &output))
}

#[pymodule]
fn veilkit_native_formats(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add_function(wrap_pyfunction!(rewrite_csv, module)?)?;
    module.add_function(wrap_pyfunction!(rewrite_markdown, module)?)?;
    module.add_function(wrap_pyfunction!(rewrite_markdown_groups, module)?)?;
    module.add_function(wrap_pyfunction!(mask_png, module)?)
}
