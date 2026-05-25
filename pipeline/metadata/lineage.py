"""
Part III — Section 5: Lineage and quality metadata.

  - supersedes / superseded_by   (version-chain inference)
  - references_docs              (hyperlinks + filename mentions)
  - referenced_by_docs           (inverse — computed corpus-wide)
  - effective_date               (composite from 3 sources with confidence)
  - review_status                (content scan)
  - extraction_warnings          (collected through pipeline)

Maps to:
  - HTML doc Part III.5
"""
from __future__ import annotations

import re
from collections import defaultdict
from datetime import datetime
from typing import Iterable, Optional

from pipeline.models import DocMetadata


# ============================================================
# Effective date — three-source composite
# ============================================================

CONTENT_DATE_CONF = 0.9
SOURCE_MTIME_CONF = 0.5
VERSION_INFERRED_CONF = 0.4

DISAGREEMENT_PENALTY_DAYS = 90
DISAGREEMENT_PENALTY_FACTOR = 0.7


def compute_effective_date(
    content_date: Optional[datetime] = None,
    source_mtime: Optional[datetime] = None,
    version_inferred_date: Optional[datetime] = None,
) -> tuple[Optional[datetime], float]:
    """
    Combine three date candidates into one effective_date with confidence.
    Highest-confidence available source wins; confidence drops if sources
    disagree by more than 90 days.
    """
    candidates: list[tuple[datetime, float]] = []
    if content_date is not None:
        candidates.append((content_date, CONTENT_DATE_CONF))
    if source_mtime is not None:
        candidates.append((source_mtime, SOURCE_MTIME_CONF))
    if version_inferred_date is not None:
        candidates.append((version_inferred_date, VERSION_INFERRED_CONF))

    if not candidates:
        return None, 0.0

    candidates.sort(key=lambda x: -x[1])
    best_date, best_conf = candidates[0]
    if len(candidates) >= 2:
        runner_up_date = candidates[1][0]
        if abs((best_date - runner_up_date).days) > DISAGREEMENT_PENALTY_DAYS:
            best_conf *= DISAGREEMENT_PENALTY_FACTOR

    return best_date, round(best_conf, 3)


def parse_content_date(md_text: str) -> Optional[datetime]:
    """
    Look in the first 2 KB of markdown for a date in common formats.
    The content-scan extractor (triangulator.scan_content_header) returns
    the raw string; this parses it into a datetime.
    """
    head = md_text[:2048]
    patterns = [
        # 2023-06-14
        (re.compile(r"\b(20\d{2})-(\d{1,2})-(\d{1,2})\b"), "%Y-%m-%d"),
        # 14/06/2023 or 14-06-2023
        (re.compile(r"\b(\d{1,2})[/-](\d{1,2})[/-](20\d{2})\b"), "%d/%m/%Y"),
        # 14 June 2023
        (re.compile(r"\b(\d{1,2})\s+(January|February|March|April|May|June|July|August|September|October|November|December)\s+(20\d{2})\b", re.IGNORECASE), "%d %B %Y"),
    ]
    for regex, fmt in patterns:
        m = regex.search(head)
        if not m:
            continue
        if fmt == "%Y-%m-%d":
            try:
                return datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)))
            except ValueError:
                continue
        elif fmt == "%d/%m/%Y":
            try:
                return datetime(int(m.group(3)), int(m.group(2)), int(m.group(1)))
            except ValueError:
                continue
        else:
            try:
                return datetime.strptime(f"{m.group(1)} {m.group(2).title()} {m.group(3)}", "%d %B %Y")
            except ValueError:
                continue
    return None


def infer_date_from_version(version: str, version_history: dict[str, datetime] | None) -> Optional[datetime]:
    """Look up version in a maintained version-history map; return its date."""
    if not version or not version_history:
        return None
    return version_history.get(version)


# ============================================================
# Version chain — supersedes / superseded_by
# ============================================================

# Patterns capturing a base name + version number from filenames:
#   "FundSwitch_v1.2.docx"   → ("FundSwitch", "1.2")
#   "Fund Switch v2.docx"    → ("Fund Switch", "2")
#   "FundSwitch_Final.docx"  → ("FundSwitch", "Final")
_VERSION_IN_FILENAME = re.compile(
    r"^(?P<base>.+?)[_\s-]+(?:v|V|version|ver)[_\s.-]*(?P<ver>[\d.]+|Final|Draft|FINAL|DRAFT)",
    re.IGNORECASE,
)


def parse_base_and_version(filename: str) -> tuple[str, str] | None:
    """Split a filename like 'FundSwitch_v1.2.docx' into ('FundSwitch', '1.2')."""
    stem = re.sub(r"\.(docx?|xlsx?|pdf)$", "", filename, flags=re.IGNORECASE)
    m = _VERSION_IN_FILENAME.match(stem)
    if not m:
        return None
    base = m.group("base").strip().lower().replace(" ", "_")
    return base, m.group("ver")


def _compare_versions(a: str, b: str) -> int:
    """Return -1/0/1 like cmp. 'Final' beats numeric; 'Draft' loses to numeric."""
    if a == b:
        return 0
    if a.lower() == "final":
        return 1
    if b.lower() == "final":
        return -1
    if a.lower() == "draft":
        return -1
    if b.lower() == "draft":
        return 1
    # Numeric comparison
    try:
        a_parts = [int(x) for x in a.split(".") if x]
        b_parts = [int(x) for x in b.split(".") if x]
        if a_parts > b_parts:
            return 1
        if a_parts < b_parts:
            return -1
        return 0
    except ValueError:
        return 0


def build_version_chains(docs: Iterable[DocMetadata]) -> dict[str, dict]:
    """
    Group documents by their inferred "base name" and rank them by version.
    Mutates supersedes / superseded_by on each DocMetadata in place.

    Returns: {base_name: {ordered: [doc_id_oldest_to_newest], dates: {...}}}
    """
    groups: dict[str, list[tuple[str, str, DocMetadata]]] = defaultdict(list)
    for doc in docs:
        # Use filename from source_path
        filename = doc.source_path.split("/")[-1] if doc.source_path else doc.title
        parsed = parse_base_and_version(filename)
        if not parsed:
            continue
        base, version = parsed
        groups[base].append((version, doc.doc_id, doc))

    chains: dict[str, dict] = {}
    for base, members in groups.items():
        if len(members) < 2:
            continue
        # Sort by version
        members_sorted = sorted(members, key=_version_sort_key)
        ordered_ids = [d.doc_id for _, _, d in members_sorted]
        chains[base] = {"ordered": ordered_ids}

        # Update each doc's supersedes / superseded_by
        for idx, (_, _, doc) in enumerate(members_sorted):
            if idx > 0:
                doc.supersedes = [m[2].doc_id for m in members_sorted[:idx]]
            if idx < len(members_sorted) - 1:
                doc.superseded_by = members_sorted[idx + 1][2].doc_id
    return chains


def _version_sort_key(member: tuple[str, str, DocMetadata]) -> tuple:
    """Sort key for version ordering."""
    version = member[0]
    if version.lower() == "draft":
        return (0, [])
    if version.lower() == "final":
        return (2, [])
    try:
        return (1, [int(x) for x in version.split(".") if x])
    except ValueError:
        return (1, [0])


# ============================================================
# Cross-document references → references_docs / referenced_by_docs
# ============================================================

# Filename mentions: "see FundSwitch_v1.2.docx", "per HK-Spec-007"
_DOC_MENTION = re.compile(
    r"\b([A-Za-z][\w-]{3,}_v[\d.]+\.docx)\b|\b([A-Z]{2,}-\w+-\d{3,})\b"
)


def extract_doc_references(text: str, known_doc_ids: dict[str, str]) -> list[str]:
    """
    Find mentions of other docs in the text.

    `known_doc_ids` maps filenames or doc codes → canonical doc_id, so we
    can resolve "FundSwitch_v1.2.docx" → its actual doc_id in the corpus.
    Unresolvable mentions are dropped (no orphan references).
    """
    found: set[str] = set()
    for m in _DOC_MENTION.finditer(text):
        mention = m.group(1) or m.group(2)
        if not mention:
            continue
        canonical = known_doc_ids.get(mention.lower())
        if canonical:
            found.add(canonical)
    return sorted(found)


def compute_referenced_by(docs: Iterable[DocMetadata]) -> None:
    """
    Compute the inverse of references_docs. Mutates each DocMetadata to
    populate referenced_by_docs (not in the dataclass yet, store in a
    side-map and use it during loading).

    Returns nothing; users should attach result to the docs externally.
    """
    inverse: dict[str, set[str]] = defaultdict(set)
    for doc in docs:
        for target in doc.references_docs:
            inverse[target].add(doc.doc_id)
    # The DocMetadata dataclass doesn't currently have referenced_by_docs;
    # store on extraction_warnings or extend the dataclass. For the reference
    # implementation we leave it as a callable that returns the inverse.
    return inverse


# ============================================================
# Review status from content
# ============================================================

REVIEW_STATUS_PATTERNS = [
    (re.compile(r"\b(DRAFT|WORKING DRAFT|IN PROGRESS)\b"), "draft"),
    (re.compile(r"\b(APPROVED|FINAL|SIGNED OFF)\b"), "approved"),
    (re.compile(r"\b(ARCHIVED|SUPERSEDED|OBSOLETE|DEPRECATED)\b"), "archived"),
]


def detect_review_status(md_text: str) -> Optional[str]:
    """
    Inspect the head of the doc for status markers. Watermarks like "DRAFT"
    in headers/footers often survive as paragraphs and surface here.
    """
    head = md_text[:2048].upper()
    for pattern, status in REVIEW_STATUS_PATTERNS:
        if pattern.search(head):
            return status
    return None
