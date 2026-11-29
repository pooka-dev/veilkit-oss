use std::ops::Range;

use pulldown_cmark::{Event, Parser, Tag, TagEnd};
use pyo3::{exceptions::PyValueError, prelude::*};

use crate::TEXT_LIMIT;

#[pyfunction(signature = (source, editor, *, classify_prose = false))]
pub(crate) fn rewrite_markdown(
    source: &str,
    editor: &Bound<'_, PyAny>,
    classify_prose: bool,
) -> PyResult<String> {
    rewrite_markdown_spans(source, editor, classify_prose, false)
}

#[pyfunction]
pub(crate) fn rewrite_markdown_groups(source: &str, editor: &Bound<'_, PyAny>) -> PyResult<String> {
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
