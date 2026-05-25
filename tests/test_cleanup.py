"""Tests for Part I — markdown cleanup and boilerplate detection."""
from __future__ import annotations

from pipeline.cleanup.boilerplate import detect_boilerplate, diff_boilerplate
from pipeline.cleanup.markdown_cleanup import (
    build_heading_map, cleanup_markdown, fix_broken_tables,
    normalize_lists, normalize_whitespace, promote_pseudo_headings,
    resolve_cross_references, strip_boilerplate, strip_page_artifacts,
    strip_unprintable,
)


# ============================================================
# Rule 1 — Whitespace normalization
# ============================================================

def test_collapse_blank_lines():
    text = "para1\n\n\n\n\npara2"
    out = normalize_whitespace(text)
    assert "\n\n\n" not in out
    assert "para1" in out and "para2" in out


def test_remove_nbsp():
    text = "word1\u00A0word2"
    assert "\u00A0" not in normalize_whitespace(text)


# ============================================================
# Rule 7 — Unprintable
# ============================================================

def test_strip_zero_width():
    text = "hello\u200Bworld\uFEFF"
    out = strip_unprintable(text)
    assert out == "helloworld"


# ============================================================
# Rule 2 — Boilerplate detection + stripping
# ============================================================

def test_boilerplate_detection():
    boilerplate_text = "Confidential — internal use only"
    docs = [
        ("doc1", [boilerplate_text, "Unique content 1"]),
        ("doc2", [boilerplate_text, "Unique content 2"]),
        ("doc3", [boilerplate_text, "Unique content 3"]),
        ("doc4", [boilerplate_text, "Unique content 4"]),
        ("doc5", [boilerplate_text, "Unique content 5"]),
        ("doc6", ["No boilerplate here"]),
        ("doc7", ["Different content"]),
        ("doc8", ["More content"]),
        ("doc9", ["Yet more"]),
        ("doc10", ["Final doc"]),
    ]
    # 5/10 docs = 50% → above 10% threshold
    boilerplate = detect_boilerplate(docs, threshold_pct=0.10)
    assert boilerplate_text.lower() in boilerplate
    assert "unique content 1" not in boilerplate                # specific to one doc


def test_boilerplate_stripping():
    md = "Header line\n\nReal content here.\n\nHeader line\n\nMore real content."
    boilerplate = {"header line"}
    out = strip_boilerplate(md, boilerplate)
    assert "Header line" not in out
    assert "Real content here." in out


# ============================================================
# Page artifacts
# ============================================================

def test_strip_page_numbers_and_layout():
    md = "Page 3 of 27\n\nReal text.\n\n- 17 -\n\nMore text.\n\nConfidential\n\nFinal."
    out = strip_page_artifacts(md)
    assert "Page 3 of 27" not in out
    assert "- 17 -" not in out
    assert "Confidential" not in out
    assert "Real text." in out


# ============================================================
# Rule 3 — Broken table repair
# ============================================================

def test_fix_table_with_mismatched_columns():
    md = """| A | B | C |
|---|---|---|
| 1 | 2 |
| 1 | 2 | 3 | 4 |"""
    fixed = fix_broken_tables(md)
    # Repair pads every row to match the WIDEST row (4 cells here).
    # Every data/separator row should now have the same pipe count.
    data_rows = [line for line in fixed.split("\n") if line.startswith("|") and "---" not in line]
    pipe_counts = {row.count("|") for row in data_rows}
    assert len(pipe_counts) == 1                                # all rows same width
    # 4 cells means 5 pipes
    assert pipe_counts == {5}


# ============================================================
# Rules 4-5 — Heading promotion / demotion
# ============================================================

def test_bold_only_promoted_to_heading():
    md = "Some intro.\n\n**Background**\n\nBody text follows."
    out = promote_pseudo_headings(md)
    assert "### Background" in out


def test_long_bold_not_promoted():
    long_emphasis = "**This is actually mid-sentence emphasis, much too long and conversational to be a heading title.**"
    md = f"Para before.\n\n{long_emphasis}\n\nPara after."
    out = promote_pseudo_headings(md)
    assert "### This is actually" not in out                    # not promoted


def test_numbered_short_line_promoted():
    md = "Intro.\n\n3.2 Cross-fund Validation\n\nBody."
    out = promote_pseudo_headings(md)
    assert "### 3.2 Cross-fund Validation" in out


def test_all_caps_short_promoted():
    md = "Intro.\n\nFUND SWITCHING\n\nBody text."
    out = promote_pseudo_headings(md)
    assert "### Fund Switching" in out                          # title-cased


def test_heading_with_trailing_colon_demoted():
    md = "## Note: this only applies in HK:"
    out = promote_pseudo_headings(md)
    assert "## Note:" not in out
    assert "**Note: this only applies in HK:**" in out


# ============================================================
# Rule 6 — Cross-reference resolution
# ============================================================

def test_section_xref_resolved():
    md = """# Doc

## 4.2 Active Account Determination

Body.

## 5 Other

See Section 4.2 for details."""
    heading_map = build_heading_map(md)
    assert heading_map.get("4.2") == "Active Account Determination"

    resolved_md, refs = resolve_cross_references(md, heading_map)
    assert "Section 4.2 (Active Account Determination)" in resolved_md
    assert "4.2" in refs


def test_appendix_xref_resolved():
    md = """# Doc

## Appendix B — Glossary

Stuff.

## Body

Refer to Appendix B for terms."""
    heading_map = build_heading_map(md)
    resolved_md, refs = resolve_cross_references(md, heading_map)
    assert "Appendix B (Glossary)" in resolved_md


def test_unresolvable_xref_left_alone():
    md = "## 1 Intro\n\nSee Section 99.99 for details."
    heading_map = build_heading_map(md)
    resolved_md, refs = resolve_cross_references(md, heading_map)
    # Reference not in heading map → unchanged
    assert resolved_md.strip().endswith("See Section 99.99 for details.")
    assert "99.99" not in refs


# ============================================================
# Rule 8 — List normalization
# ============================================================

def test_normalize_bullet_styles():
    md = "• item1\n* item2\n→ item3\n- item4"
    out = normalize_lists(md)
    lines = out.strip().split("\n")
    for line in lines:
        assert line.startswith("- ")


# ============================================================
# Full pipeline
# ============================================================

def test_cleanup_orchestrator_smoke():
    md = """Page 1 of 5

# Real Title

\u200BSome intro with zero-width junk.



**Background**

This is the background.   

See Section 4.2 for rules.

## 4.2 Validation Rules

Body of section 4.2."""
    result = cleanup_markdown(md, boilerplate=set())
    cleaned = result["markdown"]
    assert "Page 1 of 5" not in cleaned
    assert "\u200B" not in cleaned
    assert "### Background" in cleaned
    assert "Section 4.2 (Validation Rules)" in cleaned
    assert "4.2" in result["resolved_refs"]


# ============================================================
# Boilerplate diff
# ============================================================

def test_diff_boilerplate():
    old = {"confidential", "internal use only"}
    new = {"confidential", "draft version 2024"}
    diff = diff_boilerplate(old, new)
    assert diff["added"] == ["draft version 2024"]
    assert diff["removed"] == ["internal use only"]
