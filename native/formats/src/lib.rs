//! Python bindings for the native CSV, Markdown, and PNG engines.

mod csv;
mod markdown;
mod png;

use pyo3::prelude::*;

use self::{
    csv::rewrite_csv,
    markdown::{rewrite_markdown, rewrite_markdown_groups},
    png::mask_png,
};

const TEXT_LIMIT: usize = 16 * 1024 * 1024;

#[pymodule]
fn veilkit_native_formats(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add_function(wrap_pyfunction!(rewrite_csv, module)?)?;
    module.add_function(wrap_pyfunction!(rewrite_markdown, module)?)?;
    module.add_function(wrap_pyfunction!(rewrite_markdown_groups, module)?)?;
    module.add_function(wrap_pyfunction!(mask_png, module)?)
}
