use std::io::Cursor;

use image::{
    DynamicImage, ExtendedColorType, ImageDecoder, ImageEncoder, ImageFormat, ImageReader, Limits,
    Rgb, RgbImage,
    codecs::png::{CompressionType, FilterType, PngEncoder},
};
use pyo3::{exceptions::PyValueError, prelude::*, types::PyBytes};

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
pub(crate) fn mask_png<'py>(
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
