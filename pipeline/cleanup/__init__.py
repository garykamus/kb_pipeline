"""Pipeline cleanup — Part I."""
from pipeline.cleanup.binary_docx import extract_docx
from pipeline.cleanup.binary_xlsx import extract_xlsx
from pipeline.cleanup.complex_elements import (
    extract_table_with_merges,
    extract_image_anchor,
    extract_equation,
    extract_footnotes,
    render_image_chunk_text,
)
from pipeline.cleanup.markdown_cleanup import cleanup_markdown
from pipeline.cleanup.boilerplate import detect_boilerplate, load_boilerplate, save_boilerplate
from pipeline.cleanup.render_markdown import render_to_markdown

__all__ = [
    "extract_docx", "extract_xlsx",
    "extract_table_with_merges", "extract_image_anchor", "extract_equation",
    "extract_footnotes", "render_image_chunk_text",
    "cleanup_markdown",
    "detect_boilerplate", "load_boilerplate", "save_boilerplate",
    "render_to_markdown",
]
