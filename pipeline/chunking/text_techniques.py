"""
Part II — Sections 2: Techniques 1, 4, 7 — pure transformations on chunk text.

These three techniques rewrite the chunk's text or metadata WITHOUT changing
the number of chunks. They are cheap and run as a post-processing pass after
the base chunker.

Maps to:
  - Technique 01 — Contextual prefix injection
  - Technique 04 — Cross-reference resolution
  - Technique 07 — Glossary expansion
"""
from __future__ import annotations

import re
from dataclasses import replace

from pipeline.models import Chunk, DocMetadata


# ============================================================
# Technique 01 — Contextual prefix injection
# ============================================================

CONTEXTUAL_PREFIX_MAX_TOKENS = 30


def add_contextual_prefix(
    chunk: Chunk, doc_meta: DocMetadata, confidence_threshold: float = 0.6
) -> Chunk:
    """
    Prepend a uniform one-line context header to a chunk:

        [doc: {title} | market: {market} | section: {heading_path}]

    Skips fields where confidence is below threshold — including a low-
    confidence field poisons retrieval.

    Returns a new chunk (chunks are dataclasses; we treat them as immutable).
    """
    fields = []
    title = doc_meta.title or "Untitled"
    fields.append(f"doc: {title}")
    if doc_meta.market and doc_meta.confidence.get("market", 1.0) >= confidence_threshold:
        fields.append(f"market: {doc_meta.market}")
    if doc_meta.doc_type and doc_meta.confidence.get("doc_type", 1.0) >= confidence_threshold:
        fields.append(f"type: {doc_meta.doc_type}")
    if doc_meta.year and doc_meta.confidence.get("year", 1.0) >= confidence_threshold:
        fields.append(f"year: {doc_meta.year}")
    # Section path: take the most specific (last) heading
    if chunk.heading_path:
        section = chunk.heading_path[-1]
        if section and section != title:
            fields.append(f"section: {section}")

    prefix = f"[{' | '.join(fields)}]"
    # Cap prefix length
    if len(prefix) // 4 > CONTEXTUAL_PREFIX_MAX_TOKENS:
        prefix = prefix[: CONTEXTUAL_PREFIX_MAX_TOKENS * 4 - 3] + "...]"

    new_text = f"{prefix}\n\n{chunk.text}"
    return replace(
        chunk,
        text=new_text,
        token_count=chunk.token_count + (len(prefix) // 4) + 1,
    )


def add_contextual_prefix_batch(
    chunks: list[Chunk], doc_meta: DocMetadata, confidence_threshold: float = 0.6
) -> list[Chunk]:
    return [add_contextual_prefix(c, doc_meta, confidence_threshold) for c in chunks]


# ============================================================
# Technique 04 — Cross-reference resolution
# Done at the markdown stage already (see markdown_cleanup.resolve_cross_references)
# but we also surface the resolved refs as chunk metadata here.
# ============================================================

_XREF_FIND = re.compile(
    r"\b(?:[Ss]ection|[Aa]ppendix|[Ff]igure|[Tt]able)\s+(\d+(?:\.\d+)*|[A-Z])\b"
)


def extract_resolved_refs(chunk: Chunk) -> Chunk:
    """
    Find resolved cross-references in chunk text and record them on the
    chunk's metadata. A "resolved" ref looks like:
        "Section 4.2 (Active Account Determination)"
    We pick up the bare ref id; the resolution itself is in the text.
    """
    refs = _XREF_FIND.findall(chunk.text)
    refs = list({r.lower() for r in refs})       # dedupe, case-insensitive
    if not refs:
        return chunk
    return replace(chunk, resolved_refs=sorted(refs))


# ============================================================
# Technique 07 — Glossary expansion
# ============================================================

class Glossary:
    """
    A glossary maps acronyms to expansions, with optional ambiguity flagging.

    Expected YAML format:
        terms:
          AML:
            expansion: "Anti-Money Laundering"
          KYC:
            expansion: "Know Your Customer"
          FX:
            expansion: "Foreign Exchange"
            ambiguous: true        # do not auto-expand
    """

    def __init__(self, terms: dict[str, dict]):
        self.expansions: dict[str, str] = {}
        for term, info in terms.items():
            if info.get("ambiguous"):
                continue
            self.expansions[term] = info["expansion"]
        # Pre-compile word-boundary regexes
        self._patterns = {
            term: re.compile(rf"\b{re.escape(term)}\b")
            for term in self.expansions
        }
        # Pattern to detect a user already wrote "AML (Anti-Money Laundering)"
        self._already_expanded = {
            term: re.compile(
                rf"\b{re.escape(term)}\b\s*\(\s*{re.escape(exp)}\s*\)", re.IGNORECASE
            )
            for term, exp in self.expansions.items()
        }


def expand_glossary(chunk: Chunk, glossary: Glossary) -> Chunk:
    """
    For the first occurrence of each acronym in the chunk, append its
    expansion in parentheses. Skip if already expanded by the author.
    """
    text = chunk.text
    new_text = text
    for term, expansion in glossary.expansions.items():
        # Skip if author already paired this acronym with its expansion in the chunk
        if glossary._already_expanded[term].search(text):
            continue
        pattern = glossary._patterns[term]
        match = pattern.search(new_text)
        if match is None:
            continue
        # Replace ONLY the first occurrence with "AML (Anti-Money Laundering)"
        start, end = match.span()
        new_text = new_text[:start] + f"{term} ({expansion})" + new_text[end:]

    if new_text == text:
        return chunk
    return replace(
        chunk,
        text=new_text,
        token_count=max(1, len(new_text) // 4),
    )


def expand_glossary_batch(chunks: list[Chunk], glossary: Glossary) -> list[Chunk]:
    return [expand_glossary(c, glossary) for c in chunks]
