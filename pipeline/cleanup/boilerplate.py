"""
Part I — Section 4: Boilerplate detection algorithm.

Boilerplate is text that repeats across many docs without conveying
doc-specific meaning ("Confidential — Internal Use Only", standard
template paragraphs, compliance footers, etc.).

It cannot be hand-curated. It is detected by frequency analysis across
the entire corpus: any short paragraph appearing in >10% of distinct
documents is treated as boilerplate.

Run this ONCE during Phase 0 discovery; save output to
config/boilerplate.txt; re-run quarterly.

Maps to:
  - HTML doc Part I.4 — "Boilerplate detection — the practical algorithm"
"""
from __future__ import annotations

from collections import Counter
from pathlib import Path
from typing import Iterable


# Default thresholds — tuned for ~2K docs. For smaller corpora, raise the
# threshold (a paragraph appearing in only 5 of 100 docs is more likely
# coincidence than boilerplate).
MAX_BOILERPLATE_LEN = 200       # characters
DEFAULT_THRESHOLD_PCT = 0.10    # appears in >10% of docs


def detect_boilerplate(
    docs: Iterable[tuple[str, list[str]]],
    threshold_pct: float = DEFAULT_THRESHOLD_PCT,
    max_para_len: int = MAX_BOILERPLATE_LEN,
) -> set[str]:
    """
    Detect boilerplate paragraphs.

    Args:
        docs: iterable of (doc_id, list_of_paragraphs).
        threshold_pct: paragraph must appear in this fraction of docs.
        max_para_len: only paragraphs shorter than this can be boilerplate
                      (long unique content is unlikely to repeat).

    Returns:
        set of lowercase stripped paragraph strings considered boilerplate.
    """
    doc_count = 0
    para_doc_count: Counter[str] = Counter()

    for doc_id, paragraphs in docs:
        doc_count += 1
        # Dedupe within a doc — a header on every page would otherwise dominate
        seen_in_this_doc: set[str] = set()
        for p in paragraphs:
            key = _normalize_for_match(p)
            if not key or len(key) > max_para_len:
                continue
            if key in seen_in_this_doc:
                continue
            seen_in_this_doc.add(key)
            para_doc_count[key] += 1

    if doc_count == 0:
        return set()

    threshold_count = max(2, int(doc_count * threshold_pct))
    return {p for p, n in para_doc_count.items() if n >= threshold_count}


def _normalize_for_match(p: str) -> str:
    """Lowercase, collapse whitespace, strip. The matching key used in detection."""
    return " ".join(p.lower().split()).strip()


def save_boilerplate(boilerplate: set[str], path: Path) -> None:
    """Save the detected boilerplate set to a text file, one entry per line."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as f:
        for line in sorted(boilerplate):
            f.write(line + "\n")


def load_boilerplate(path: Path) -> set[str]:
    """Load the saved boilerplate file. Empty set if file missing."""
    if not path.exists():
        return set()
    with path.open("r", encoding="utf-8") as f:
        return {line.strip() for line in f if line.strip()}


# ----------------------------------------------------------------
# Diff helper for quarterly review (Part I.4 "Re-run periodically")
# ----------------------------------------------------------------

def diff_boilerplate(old: set[str], new: set[str]) -> dict[str, list[str]]:
    """
    Compare old and new boilerplate sets so a human can review what changed.
    Returns dict with 'added' and 'removed' lists, sorted.
    """
    return {
        "added": sorted(new - old),
        "removed": sorted(old - new),
    }
