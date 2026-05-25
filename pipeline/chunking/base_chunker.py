"""
Part II — Section 1: The four-strategy fallback chain.

This is the foundation that every advanced technique in Part II builds on.
Given cleaned markdown for a document, produce a list of Chunks.

The chain (most preferred first):
  Strategy 4 — whole doc (tiny docs, <400 tokens, one chunk)
  Strategy 1 — heading-based (≥3 proper headings)
  Strategy 2 — structural inference (pseudo-headings detected)
  Strategy 3 — sliding window (fallback for monolithic prose)

Maps to:
  - HTML doc Part II.1 — "Beyond the four strategies"
  - Previous design doc Part IV.2 — chunking fallback chain
"""
from __future__ import annotations

import re
from typing import Optional

from pipeline.models import Chunk, ChunkType, DocMetadata


# ============================================================
# Token estimation — cheap, no model dependency.
# Real production: swap in tiktoken or the embedding model's tokenizer.
# ============================================================

def estimate_tokens(text: str) -> int:
    """~1 token per 4 characters of English. Good enough for chunking thresholds."""
    return max(1, len(text) // 4)


# ============================================================
# Markdown parsing: split into heading-anchored sections
# ============================================================

_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*$", re.MULTILINE)


def parse_sections(md: str) -> list[dict]:
    """
    Walk markdown, return a list of sections. Each section is:
        {"heading_path": [...], "level": int, "body": str}
    Document prelude (text before first heading) becomes a section with
    heading_path = [].
    """
    headings: list[tuple[int, int, int, str]] = []
    # (start_offset, end_offset, level, text)
    for m in _HEADING_RE.finditer(md):
        headings.append((m.start(), m.end(), len(m.group(1)), m.group(2).strip()))

    sections: list[dict] = []
    path: list[tuple[int, str]] = []   # stack of (level, heading_text)

    # Prelude
    first_heading_start = headings[0][0] if headings else len(md)
    prelude = md[:first_heading_start].strip()
    if prelude:
        sections.append({"heading_path": [], "level": 0, "body": prelude})

    for i, (h_start, h_end, level, text) in enumerate(headings):
        # pop the stack to the right level
        while path and path[-1][0] >= level:
            path.pop()
        path.append((level, text))
        body_start = h_end
        body_end = headings[i + 1][0] if i + 1 < len(headings) else len(md)
        body = md[body_start:body_end].strip()
        sections.append({
            "heading_path": [h[1] for h in path],
            "level": level,
            "body": body,
        })
    return sections


def count_proper_headings(md: str) -> int:
    return len(_HEADING_RE.findall(md))


# ============================================================
# Strategy 4 — Whole-doc
# ============================================================

def _chunk_whole_doc(md: str, doc_meta: DocMetadata) -> list[Chunk]:
    return [Chunk(
        chunk_id=f"{doc_meta.doc_id}:chunk:0000",
        doc_id=doc_meta.doc_id,
        position=0,
        chunk_type=ChunkType.WHOLE_DOC,
        heading_path=[doc_meta.title],
        heading_path_text=doc_meta.title,
        text=md.strip(),
        token_count=estimate_tokens(md),
        created_from="strategy_4_whole_doc",
    )]


# ============================================================
# Strategy 1 — Heading-based
# ============================================================

MAX_SECTION_TOKENS = 1500
MIN_SECTION_TOKENS = 80
TARGET_SUBSPLIT_TOKENS = 800


def _chunk_by_headings(md: str, doc_meta: DocMetadata) -> list[Chunk]:
    sections = parse_sections(md)
    chunks: list[Chunk] = []
    position = 0
    for sec in sections:
        if not sec["body"]:
            continue
        token_count = estimate_tokens(sec["body"])
        if token_count > MAX_SECTION_TOKENS:
            # Sub-split at paragraph boundaries
            parts = _split_at_paragraphs(sec["body"], TARGET_SUBSPLIT_TOKENS)
            for i, part in enumerate(parts):
                chunks.append(_make_chunk(
                    doc_meta, position, ChunkType.SECTION_PART,
                    sec["heading_path"], part,
                    created_from="strategy_1_heading_subsplit",
                ))
                position += 1
        elif token_count < MIN_SECTION_TOKENS and chunks and chunks[-1].chunk_type in (ChunkType.SECTION, ChunkType.SECTION_PART):
            # Merge with previous chunk
            prev = chunks[-1]
            chunks[-1] = Chunk(
                **{**prev.__dict__,
                   "text": prev.text + "\n\n" + sec["body"],
                   "token_count": prev.token_count + token_count}
            )
        else:
            chunks.append(_make_chunk(
                doc_meta, position, ChunkType.SECTION,
                sec["heading_path"], sec["body"],
                created_from="strategy_1_heading_based",
            ))
            position += 1
    return chunks


def _split_at_paragraphs(text: str, target_tokens: int) -> list[str]:
    """Greedy paragraph-boundary split — never split mid-paragraph."""
    paragraphs = [p for p in text.split("\n\n") if p.strip()]
    out: list[str] = []
    current: list[str] = []
    current_tokens = 0
    for p in paragraphs:
        p_tokens = estimate_tokens(p)
        if current and current_tokens + p_tokens > target_tokens:
            out.append("\n\n".join(current))
            current = [p]
            current_tokens = p_tokens
        else:
            current.append(p)
            current_tokens += p_tokens
    if current:
        out.append("\n\n".join(current))
    return out


# ============================================================
# Strategy 2 — Structural inference
# ============================================================

def find_pseudo_headings(md: str) -> list[int]:
    """
    Return line numbers (0-indexed) that look like pseudo-headings even
    though they're not formal markdown headings. After this, the same
    parse_sections + chunk_by_headings logic applies.
    """
    pseudo: list[int] = []
    lines = md.split("\n")
    for i, line in enumerate(lines):
        s = line.strip()
        if not s:
            continue
        score = 0
        # Numbered with no terminal punctuation: "1.2.3  Validation Rules"
        if re.match(r"^\d+(\.\d+)*\s+\S", s) and not s.endswith("."):
            score += 2
        # All-caps short line
        if s.isupper() and 4 <= len(s) <= 80:
            score += 2
        # Bold-only short line — strong heading signal (authors rarely bold
        # whole paragraphs for emphasis; that's almost always a section marker)
        if re.match(r"^\*\*[^*]{2,80}\*\*\s*$", s):
            score += 2
        # Short line ending with colon
        if len(s.split()) < 10 and s.endswith(":"):
            score += 1
        if score >= 2:
            pseudo.append(i)
    return pseudo


def _chunk_by_inferred(md: str, doc_meta: DocMetadata) -> list[Chunk]:
    """Insert ### before pseudo-headings, then reuse strategy 1."""
    lines = md.split("\n")
    pseudo = set(find_pseudo_headings(md))
    promoted: list[str] = []
    for i, line in enumerate(lines):
        if i in pseudo and not line.strip().startswith("#"):
            promoted.append(f"### {line.strip()}")
        else:
            promoted.append(line)
    return _chunk_by_headings("\n".join(promoted), doc_meta)


# ============================================================
# Strategy 3 — Sliding window
# ============================================================

TARGET_WINDOW_TOKENS = 600
OVERLAP_TOKENS = 100


def _segment_sentences(text: str) -> list[str]:
    """
    Lightweight sentence segmentation. Production: use spaCy or nltk.
    This regex handles common patterns: '.', '!', '?' followed by whitespace
    and a capital letter, while preserving abbreviations like "Mr.", "v1.2",
    "U.S.A." with a small heuristic.
    """
    # Protect common abbreviations
    abbr = ["Mr.", "Mrs.", "Dr.", "Inc.", "Ltd.", "Co.", "Sr.", "Jr.", "e.g.", "i.e.", "vs.", "etc."]
    placeholder = {}
    for i, a in enumerate(abbr):
        token = f"<ABBR{i}>"
        placeholder[token] = a
        text = text.replace(a, token)
    # Decimal numbers like 1.2.3 v2.1
    text = re.sub(r"(\d)\.(\d)", r"\1<DOT>\2", text)
    sentences = re.split(r"(?<=[.!?])\s+(?=[A-Z])", text)
    # Restore protected tokens
    result = []
    for s in sentences:
        s = s.replace("<DOT>", ".")
        for token, a in placeholder.items():
            s = s.replace(token, a)
        if s.strip():
            result.append(s.strip())
    return result


def _chunk_by_window(md: str, doc_meta: DocMetadata) -> list[Chunk]:
    sentences = _segment_sentences(md)
    chunks: list[Chunk] = []
    position = 0
    current: list[str] = []
    current_tokens = 0
    for sent in sentences:
        s_tokens = estimate_tokens(sent)
        if current and current_tokens + s_tokens > TARGET_WINDOW_TOKENS:
            text = " ".join(current)
            chunks.append(_make_chunk(
                doc_meta, position, ChunkType.WINDOW,
                [doc_meta.title], text,
                created_from="strategy_3_window",
            ))
            position += 1
            # Keep tail for overlap
            current = _take_tail_by_tokens(current, OVERLAP_TOKENS)
            current_tokens = sum(estimate_tokens(s) for s in current)
        current.append(sent)
        current_tokens += s_tokens
    if current:
        chunks.append(_make_chunk(
            doc_meta, position, ChunkType.WINDOW,
            [doc_meta.title], " ".join(current),
            created_from="strategy_3_window",
        ))
    return chunks


def _take_tail_by_tokens(sentences: list[str], target_tokens: int) -> list[str]:
    """Return the trailing sentences that total ≈ target_tokens."""
    out: list[str] = []
    running = 0
    for s in reversed(sentences):
        out.insert(0, s)
        running += estimate_tokens(s)
        if running >= target_tokens:
            break
    return out


# ============================================================
# Chunk record builder
# ============================================================

def _make_chunk(
    doc_meta: DocMetadata, position: int, chunk_type: ChunkType,
    heading_path: list[str], text: str, created_from: str,
) -> Chunk:
    return Chunk(
        chunk_id=f"{doc_meta.doc_id}:chunk:{position:04d}",
        doc_id=doc_meta.doc_id,
        position=position,
        chunk_type=chunk_type,
        heading_path=heading_path,
        heading_path_text=" > ".join(heading_path),
        text=text.strip(),
        token_count=estimate_tokens(text),
        created_from=created_from,
    )


# ============================================================
# Dispatcher — the four-strategy fallback chain
# ============================================================

WHOLE_DOC_THRESHOLD = 400
MIN_HEADINGS_FOR_STRATEGY_1 = 3
MIN_PSEUDO_FOR_STRATEGY_2 = 3


def chunk_document(md: str, doc_meta: DocMetadata) -> list[Chunk]:
    """
    Apply the four-strategy fallback chain to a single document.

    Returns base chunks — advanced techniques (Part II) are applied AFTERWARD
    by chunking/advanced.py.
    """
    token_count = estimate_tokens(md)
    if token_count < WHOLE_DOC_THRESHOLD:
        return _chunk_whole_doc(md, doc_meta)

    if count_proper_headings(md) >= MIN_HEADINGS_FOR_STRATEGY_1:
        chunks = _chunk_by_headings(md, doc_meta)
        if _chunks_look_healthy(chunks):
            return chunks

    if len(find_pseudo_headings(md)) >= MIN_PSEUDO_FOR_STRATEGY_2:
        chunks = _chunk_by_inferred(md, doc_meta)
        if _chunks_look_healthy(chunks):
            return chunks

    return _chunk_by_window(md, doc_meta)


def _chunks_look_healthy(chunks: list[Chunk]) -> bool:
    """Sanity check — at least one chunk, none catastrophically large/small."""
    if not chunks:
        return False
    too_big = sum(1 for c in chunks if c.token_count > MAX_SECTION_TOKENS * 1.5)
    too_small = sum(1 for c in chunks if c.token_count < 20)
    if too_big / max(len(chunks), 1) > 0.3:
        return False
    if too_small / max(len(chunks), 1) > 0.5:
        return False
    return True
