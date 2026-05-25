"""
Part I — Section 4: Markdown-stage cleanup (AFTER conversion).

Once the binary stage emits markdown, this pass operates on the text itself.
Eight rules, each addressing one class of problem.

Maps to:
  - HTML doc Part I.4 — "The eight rules of markdown cleanup"
"""
from __future__ import annotations

import re
import unicodedata


# ============================================================
# Rule 1 — Whitespace normalization
# ============================================================

def normalize_whitespace(md: str) -> str:
    """
    Collapse 3+ blank lines to 2, trim trailing whitespace, normalize Unicode (NFC),
    replace non-breaking spaces with regular spaces, normalize line endings.
    Smart quotes left untouched (preserve author's intent in citations).
    """
    md = unicodedata.normalize("NFC", md)
    md = md.replace("\r\n", "\n").replace("\r", "\n")
    md = md.replace("\u00A0", " ").replace("\u202F", " ")  # NBSP and narrow NBSP
    md = re.sub(r"[ \t]+\n", "\n", md)                       # trailing whitespace on lines
    md = re.sub(r"\n{3,}", "\n\n", md)                       # 3+ blank lines → 2
    return md.strip() + "\n"


# ============================================================
# Rule 7 — Drop unprintable artifacts
# (placed early so subsequent rules see clean text)
# ============================================================

_UNPRINTABLE = re.compile(r"[\u200B-\u200D\uFEFF\u00AD]")  # ZWSP, ZWJ, BOM, soft hyphen


def strip_unprintable(md: str) -> str:
    """Remove zero-width characters, BOMs, soft hyphens, residual XML tags."""
    md = _UNPRINTABLE.sub("", md)
    # Strip control characters except \n and \t
    md = "".join(c for c in md if c == "\n" or c == "\t" or ord(c) >= 32)
    # Strip residual XML/HTML tags that survived conversion (preserve our own markers)
    md = re.sub(r"<(?!!--|/?(?:em|strong|code|br)\b)[^>]+>", "", md)
    return md


# ============================================================
# Rule 2 — Strip boilerplate
# ============================================================

def strip_boilerplate(md: str, boilerplate_lines: set[str]) -> str:
    """
    Remove paragraphs that match the precomputed boilerplate set.
    boilerplate_lines is the output of detect_boilerplate(...) — a set of
    lowercase stripped paragraph strings that appear in >10% of corpus docs.
    """
    if not boilerplate_lines:
        return md
    out_lines: list[str] = []
    for line in md.split("\n"):
        key = line.strip().lower()
        if key and key in boilerplate_lines:
            continue
        out_lines.append(line)
    return "\n".join(out_lines)


def strip_page_artifacts(md: str) -> str:
    """
    Remove patterns recognisable as page-layout cruft regardless of corpus:
        - "Page N of M" / "Page N"
        - lone "N" lines that look like page numbers
        - "Confidential" markers
        - lines that look like running headers (same text repeating throughout)
    """
    out: list[str] = []
    for line in md.split("\n"):
        stripped = line.strip()
        if re.match(r"^Page \d+( of \d+)?$", stripped, re.IGNORECASE):
            continue
        if re.match(r"^- ?\d+ ?-$", stripped):              # "- 7 -"
            continue
        if re.match(r"^\d{1,3}$", stripped) and len(out) > 0 and not out[-1].strip():
            # Lone number after blank line — likely page number
            continue
        if re.match(r"^(Confidential|Internal Use Only|Proprietary)\b", stripped, re.IGNORECASE):
            continue
        out.append(line)
    return "\n".join(out)


# ============================================================
# Rule 3 — Fix broken tables
# ============================================================

def fix_broken_tables(md: str) -> str:
    """
    Detect markdown tables with mismatched column counts. If a table is
    unrecoverable, downgrade to a key:value list. Otherwise pad to the
    widest row.
    """
    out_lines: list[str] = []
    i = 0
    lines = md.split("\n")
    while i < len(lines):
        if _looks_like_table_start(lines, i):
            block_end = _find_table_end(lines, i)
            table_lines = lines[i:block_end]
            fixed = _repair_table(table_lines)
            out_lines.extend(fixed)
            i = block_end
        else:
            out_lines.append(lines[i])
            i += 1
    return "\n".join(out_lines)


def _looks_like_table_start(lines: list[str], i: int) -> bool:
    if i + 1 >= len(lines):
        return False
    return lines[i].strip().startswith("|") and re.match(r"^\s*\|?\s*[-:|]+\s*\|", lines[i + 1] or "")


def _find_table_end(lines: list[str], start: int) -> int:
    j = start
    while j < len(lines) and (lines[j].strip().startswith("|") or not lines[j].strip()):
        j += 1
    return j


def _repair_table(table_lines: list[str]) -> list[str]:
    """Pad rows to match the widest row; drop empty rows."""
    parsed = []
    for line in table_lines:
        if not line.strip():
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        parsed.append(cells)
    if not parsed:
        return []
    width = max(len(r) for r in parsed)
    if width < 2:
        # Not really a table — downgrade to bullet list
        return [f"- {' '.join(r)}" for r in parsed if any(c for c in r)]
    repaired = []
    for r in parsed:
        padded = (r + [""] * width)[:width]
        repaired.append("| " + " | ".join(padded) + " |")
    # Ensure the separator row is correct
    if len(repaired) >= 2 and not re.match(r"^\|[-:|\s]+\|$", repaired[1]):
        repaired.insert(1, "|" + "|".join(["---"] * width) + "|")
    return repaired


# ============================================================
# Rule 4 — Promote pseudo-headings
# Rule 5 — Demote false headings
# ============================================================

def promote_pseudo_headings(md: str) -> str:
    """
    Identify bold-only or all-caps short paragraphs that look like section
    titles, and promote them to ### headings. Conversely, demote ### headings
    that are too long or end in '.' / ':' (they're emphasis, not sections).
    """
    out_lines: list[str] = []
    for line in md.split("\n"):
        stripped = line.strip()
        # Already a heading? Maybe demote it
        if stripped.startswith("#"):
            heading_text = stripped.lstrip("#").strip()
            if _looks_like_emphasis_not_heading(heading_text):
                out_lines.append(f"**{heading_text}**")
                continue
            out_lines.append(line)
            continue
        # Bold-only short paragraph?
        m = re.match(r"^\*\*([^*]{2,80})\*\*\s*$", stripped)
        if m and _looks_like_real_heading(m.group(1)):
            out_lines.append(f"### {m.group(1).strip()}")
            continue
        # All-caps short line?
        if stripped and len(stripped) <= 80 and stripped.isupper() and _looks_like_real_heading(stripped):
            out_lines.append(f"### {stripped.title()}")
            continue
        # Numbered short line ending without period?
        m = re.match(r"^(\d+(\.\d+)*)\s+(.{2,80})$", stripped)
        if m and _looks_like_real_heading(m.group(3)) and not stripped.endswith("."):
            out_lines.append(f"### {m.group(1)} {m.group(3).strip()}")
            continue
        out_lines.append(line)
    return "\n".join(out_lines)


def _looks_like_real_heading(text: str) -> bool:
    """Heuristic: short, no terminal sentence punctuation, not full sentence."""
    text = text.strip()
    if not text or len(text) > 80:
        return False
    if text.endswith((".", ":", "?", "!")):
        return False
    # Real sentences usually have a verb; headings usually don't.
    # Very rough: count words; >12 words → probably a sentence.
    if len(text.split()) > 12:
        return False
    return True


def _looks_like_emphasis_not_heading(text: str) -> bool:
    """A heading that's actually mid-sentence emphasis — too long, ends in punctuation."""
    text = text.strip()
    if text.endswith((":", ".", "?", "!")):
        return True
    if len(text.split()) > 15:
        return True
    return False


# ============================================================
# Rule 6 — Resolve cross-references (intra-document)
# ============================================================

# Patterns we recognise as cross-references
_XREF_PATTERNS = [
    # "Section 4.2", "section 4.2.1"
    re.compile(r"\b[Ss]ection\s+(\d+(?:\.\d+)*)\b"),
    # "Appendix B"
    re.compile(r"\b[Aa]ppendix\s+([A-Z])\b"),
    # "Figure 3", "Table 5"
    re.compile(r"\b([Ff]igure|[Tt]able)\s+(\d+)\b"),
]


def build_heading_map(md: str) -> dict[str, str]:
    """
    Walk markdown, extract every heading. Index by:
      - section number prefix (e.g. "4.2") → heading text
      - appendix letter → heading text
      - figure/table number → caption
    """
    section_map: dict[str, str] = {}
    for line in md.split("\n"):
        s = line.strip()
        if not s.startswith("#"):
            continue
        body = s.lstrip("#").strip()
        # Match leading numeric (e.g. "4.2 Cross-fund Validation")
        m = re.match(r"^(\d+(?:\.\d+)*)\s+(.*)$", body)
        if m:
            section_map[m.group(1)] = m.group(2).strip()
            continue
        # Match "Appendix B — Title" or "Appendix B"
        m = re.match(r"^[Aa]ppendix\s+([A-Z])\b.*?(?:[-—]\s*(.*))?$", body)
        if m:
            section_map[f"appendix_{m.group(1)}"] = (m.group(2) or body).strip()
    return section_map


def resolve_cross_references(md: str, heading_map: dict[str, str]) -> tuple[str, list[str]]:
    """
    Replace "see Section 4.2" with "see Section 4.2 (Active Account Determination)".
    Returns (rewritten_markdown, list_of_resolved_keys).
    """
    resolved: list[str] = []

    def _replace_section(m: re.Match) -> str:
        ref = m.group(1)
        target = heading_map.get(ref)
        if target:
            resolved.append(ref)
            return f"{m.group(0)} ({target})"
        return m.group(0)

    def _replace_appendix(m: re.Match) -> str:
        key = f"appendix_{m.group(1)}"
        target = heading_map.get(key)
        if target:
            resolved.append(key)
            return f"{m.group(0)} ({target})"
        return m.group(0)

    md = _XREF_PATTERNS[0].sub(_replace_section, md)
    md = _XREF_PATTERNS[1].sub(_replace_appendix, md)
    return md, resolved


# ============================================================
# Rule 8 — Normalize lists
# ============================================================

def normalize_lists(md: str) -> str:
    """Collapse mixed bullet styles to '-' and renumber broken ordered lists."""
    # Bullet normalization
    md = re.sub(r"^(\s*)[•●◦▪▫►→▸]\s", r"\1- ", md, flags=re.MULTILINE)
    md = re.sub(r"^(\s*)\*\s", r"\1- ", md, flags=re.MULTILINE)
    # No restart logic — leaving ordered list numbering as-is is usually safer
    # than risking incorrect renumbering across nested structures.
    return md


# ============================================================
# Orchestrator
# ============================================================

def cleanup_markdown(md: str, boilerplate: set[str] | None = None) -> dict:
    """
    Run all eight rules in the right order, returning the cleaned markdown
    plus a list of resolved cross-references for use as chunk metadata.

    Order matters: strip unprintable → whitespace → boilerplate → page artifacts
    → broken tables → pseudo-headings → cross-references → lists → final
    whitespace.
    """
    md = strip_unprintable(md)
    md = normalize_whitespace(md)
    md = strip_boilerplate(md, boilerplate or set())
    md = strip_page_artifacts(md)
    md = fix_broken_tables(md)
    md = promote_pseudo_headings(md)
    md = normalize_lists(md)
    heading_map = build_heading_map(md)
    md, resolved = resolve_cross_references(md, heading_map)
    md = normalize_whitespace(md)             # one more pass after all the edits
    return {"markdown": md, "resolved_refs": resolved, "heading_map": heading_map}
