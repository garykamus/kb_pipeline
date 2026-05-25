"""
Part II — Techniques 5, 6: post-processing passes (Phase 4).

  - Technique 05 — Parent-child chunks (small-to-big retrieval)
  - Technique 06 — Near-duplicate deduplication

These are deferred until Phase 4 (when vectors are available) but the
deduplication uses MinHash here so it works even without embeddings —
embeddings make it better, not necessary.
"""
from __future__ import annotations

import hashlib
import re
from collections import defaultdict
from dataclasses import replace

from pipeline.chunking.base_chunker import estimate_tokens
from pipeline.models import Chunk, ChunkType


# ============================================================
# Technique 05 — Parent-child chunks
# ============================================================

CHILD_TARGET_TOKENS = 250          # smaller index unit
CHILD_OVERLAP_TOKENS = 40
PARENT_MIN_TOKENS = 600            # below this, no point creating parent/child


def make_parent_child(chunks: list[Chunk]) -> list[Chunk]:
    """
    For every chunk above PARENT_MIN_TOKENS, generate child chunks (small
    overlapping units) that point back to the parent. Both are kept;
    the retrieval layer indexes children, returns parents.
    """
    out: list[Chunk] = []
    next_position = max((c.position for c in chunks), default=-1) + 1
    for chunk in chunks:
        if chunk.token_count < PARENT_MIN_TOKENS:
            out.append(chunk)
            continue
        # Mark the original as a PARENT
        parent = replace(chunk, chunk_type=ChunkType.PARENT)
        out.append(parent)
        # Generate children
        children = _split_into_children(parent, next_position)
        out.extend(children)
        next_position += len(children)
    return out


def _split_into_children(parent: Chunk, base_position: int) -> list[Chunk]:
    """Split parent text into overlapping child windows."""
    text = parent.text
    # Sentence-aware split
    sentences = re.split(r"(?<=[.!?])\s+(?=[A-Z])", text)
    children: list[Chunk] = []
    current: list[str] = []
    current_tokens = 0
    idx = 0

    def _flush():
        nonlocal idx, current, current_tokens
        if not current:
            return
        c_text = " ".join(current)
        children.append(Chunk(
            chunk_id=f"{parent.doc_id}:chunk:{base_position + idx:04d}",
            doc_id=parent.doc_id,
            position=base_position + idx,
            chunk_type=ChunkType.CHILD,
            heading_path=parent.heading_path,
            heading_path_text=parent.heading_path_text,
            text=c_text,
            token_count=estimate_tokens(c_text),
            parent_chunk_id=parent.chunk_id,
            created_from="technique_5_parent_child",
        ))
        idx += 1

    for sent in sentences:
        sent_tokens = estimate_tokens(sent)
        if current and current_tokens + sent_tokens > CHILD_TARGET_TOKENS:
            _flush()
            # Keep tail for overlap
            tail: list[str] = []
            tail_tokens = 0
            for s in reversed(current):
                tail.insert(0, s)
                tail_tokens += estimate_tokens(s)
                if tail_tokens >= CHILD_OVERLAP_TOKENS:
                    break
            current = tail
            current_tokens = tail_tokens
        current.append(sent)
        current_tokens += sent_tokens
    _flush()
    return children


# ============================================================
# Technique 06 — Near-duplicate deduplication via MinHash
# ============================================================

# Parameters chosen so that two texts with Jaccard similarity ~0.85 hash
# to the same signature with very high probability.
SHINGLE_SIZE = 5         # 5-word shingles
NUM_HASHES = 128
SIMILARITY_THRESHOLD = 0.85


def _shingles(text: str, k: int = SHINGLE_SIZE) -> set[str]:
    """Produce k-word shingles. Lowercase, alphanumeric-only tokens."""
    words = re.findall(r"\w+", text.lower())
    if len(words) < k:
        return {" ".join(words)} if words else set()
    return {" ".join(words[i:i + k]) for i in range(len(words) - k + 1)}


def _minhash_signature(shingle_set: set[str], num_hashes: int = NUM_HASHES) -> tuple[int, ...]:
    """Compute MinHash signature using num_hashes independent hash functions."""
    if not shingle_set:
        return tuple([0] * num_hashes)
    signatures: list[int] = []
    for i in range(num_hashes):
        salt = f"|salt-{i}".encode()
        min_h = min(int(hashlib.blake2b(s.encode() + salt, digest_size=8).hexdigest(), 16) for s in shingle_set)
        signatures.append(min_h)
    return tuple(signatures)


def _estimate_jaccard(sig_a: tuple[int, ...], sig_b: tuple[int, ...]) -> float:
    """Estimated Jaccard similarity = fraction of matching hash positions."""
    if not sig_a or not sig_b:
        return 0.0
    matches = sum(1 for a, b in zip(sig_a, sig_b) if a == b)
    return matches / len(sig_a)


def deduplicate_chunks(
    chunks: list[Chunk], threshold: float = SIMILARITY_THRESHOLD
) -> list[Chunk]:
    """
    Detect near-duplicate chunks. The DOMINANT (canonical) chunk is the one
    with longest text in each cluster. Variants are KEPT but marked with
    variant_of so retrieval can prefer the canonical.

    Uses LSH-style banding for efficiency: group signatures by hash-band
    buckets, then compare only within buckets.
    """
    if len(chunks) < 2:
        return chunks

    # Step 1 — compute signatures
    sigs: dict[str, tuple[int, ...]] = {}
    for c in chunks:
        sigs[c.chunk_id] = _minhash_signature(_shingles(c.text))

    # Step 2 — band-based LSH bucket
    NUM_BANDS = 16
    BAND_SIZE = NUM_HASHES // NUM_BANDS
    bucket_to_chunks: dict[tuple[int, tuple[int, ...]], list[str]] = defaultdict(list)
    for chunk_id, sig in sigs.items():
        for b in range(NUM_BANDS):
            band = sig[b * BAND_SIZE:(b + 1) * BAND_SIZE]
            bucket_to_chunks[(b, band)].append(chunk_id)

    # Step 3 — within each bucket, find pairs above threshold (union-find)
    parent: dict[str, str] = {c.chunk_id: c.chunk_id for c in chunks}

    def _find(x: str) -> str:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def _union(a: str, b: str) -> None:
        ra, rb = _find(a), _find(b)
        if ra != rb:
            parent[rb] = ra

    for chunk_ids in bucket_to_chunks.values():
        if len(chunk_ids) < 2:
            continue
        # Pairwise within bucket — buckets are small, so this is fine
        for i in range(len(chunk_ids)):
            for j in range(i + 1, len(chunk_ids)):
                a, b = chunk_ids[i], chunk_ids[j]
                if _find(a) == _find(b):
                    continue
                if _estimate_jaccard(sigs[a], sigs[b]) >= threshold:
                    _union(a, b)

    # Step 4 — within each cluster, pick canonical (longest text) and mark variants
    chunks_by_id = {c.chunk_id: c for c in chunks}
    clusters: dict[str, list[str]] = defaultdict(list)
    for c in chunks:
        clusters[_find(c.chunk_id)].append(c.chunk_id)

    out: list[Chunk] = []
    for cluster_chunks in clusters.values():
        if len(cluster_chunks) == 1:
            out.append(chunks_by_id[cluster_chunks[0]])
            continue
        # Canonical = longest text
        canonical_id = max(cluster_chunks, key=lambda cid: len(chunks_by_id[cid].text))
        for cid in cluster_chunks:
            c = chunks_by_id[cid]
            if cid == canonical_id:
                out.append(c)
            else:
                out.append(replace(c, variant_of=canonical_id))

    # Preserve original ordering
    out.sort(key=lambda c: (c.doc_id, c.position))
    return out
