"""
Stage 1 — the crawler.

Walks LAN folders, produces a manifest of files to process. Deduplicates
by content hash (legacy LANs have many copies of the same file in
different folders).

Maps to:
  - Previous design doc Part IV.1 — "Crawling — discovery and intake"
  - HTML doc Part IV Stage 1
"""
from __future__ import annotations

import hashlib
import logging
import os
import re
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Iterator

log = logging.getLogger(__name__)


DEFAULT_EXTENSIONS = {".docx", ".doc", ".xlsx", ".xls"}
HASH_PREFIX_BYTES = 1_048_576       # 1 MB

# Patterns that match temp / lock / backup files
_TEMP_PATTERNS = [
    re.compile(r"^~\$"),           # Word/Excel lock files: ~$file.docx
    re.compile(r"\.tmp$", re.IGNORECASE),
    re.compile(r"\.bak$", re.IGNORECASE),
    re.compile(r"\.swp$"),
    re.compile(r"\.~lock\."),      # LibreOffice lock files
]


@dataclass
class ManifestEntry:
    doc_id: str
    source_path: str
    filename: str
    ext: str
    size_bytes: int
    mtime: str                                            # ISO format
    content_hash: str
    folder_hints: dict = field(default_factory=dict)


def crawl(
    roots: list[Path],
    extensions: set[str] = DEFAULT_EXTENSIONS,
    skip_paths: list[re.Pattern[str]] | None = None,
) -> list[ManifestEntry]:
    """
    Walk all roots, return a deduplicated manifest. Hash-based dedup
    catches files copied across folders.
    """
    entries: list[ManifestEntry] = []
    seen_hashes: dict[str, str] = {}        # hash → first path seen
    duplicates: int = 0
    skipped_temp: int = 0
    skipped_other: int = 0

    for root in roots:
        if not root.exists():
            log.warning("crawl root does not exist: %s", root)
            continue
        for path in _walk(root):
            if not _has_valid_ext(path, extensions):
                continue
            if _is_temp_file(path):
                skipped_temp += 1
                continue
            if skip_paths and any(p.search(str(path)) for p in skip_paths):
                skipped_other += 1
                continue
            try:
                content_hash = _hash_first_bytes(path)
            except OSError as e:
                log.warning("could not read %s: %s", path, e)
                continue
            if content_hash in seen_hashes:
                duplicates += 1
                log.debug("dedup: %s == %s", path, seen_hashes[content_hash])
                continue
            seen_hashes[content_hash] = str(path)
            entries.append(_make_entry(path, content_hash))

    log.info("crawl finished: kept=%d, deduped=%d, skipped_temp=%d, skipped_other=%d",
             len(entries), duplicates, skipped_temp, skipped_other)
    return entries


# ----------------------------------------------------------------
# Walking
# ----------------------------------------------------------------

def _walk(root: Path) -> Iterator[Path]:
    """Walk a single root tree, yielding all files (not directories)."""
    for dirpath, dirnames, filenames in os.walk(root):
        # Skip hidden directories
        dirnames[:] = [d for d in dirnames if not d.startswith(".")]
        for name in filenames:
            if name.startswith("."):
                continue
            yield Path(dirpath) / name


def _has_valid_ext(path: Path, extensions: set[str]) -> bool:
    return path.suffix.lower() in extensions


def _is_temp_file(path: Path) -> bool:
    name = path.name
    return any(p.search(name) for p in _TEMP_PATTERNS)


# ----------------------------------------------------------------
# Hashing
# ----------------------------------------------------------------

def _hash_first_bytes(path: Path, n_bytes: int = HASH_PREFIX_BYTES) -> str:
    """SHA-256 of the first n_bytes. Cheap dedup signal."""
    h = hashlib.sha256()
    with path.open("rb") as f:
        h.update(f.read(n_bytes))
    return "sha256:" + h.hexdigest()


# ----------------------------------------------------------------
# Doc ID derivation — stable, deterministic, path-derived
# ----------------------------------------------------------------

def derive_doc_id(path: Path, root: Path | None = None) -> str:
    """
    Make a slugified, deterministic ID from the path. Same path → same ID,
    every run. Used as primary key in SQLite and folder name for images.
    """
    if root is not None:
        try:
            rel = path.relative_to(root)
        except ValueError:
            rel = path
    else:
        rel = path

    parts: list[str] = []
    for segment in rel.parts:
        slug = _slugify(segment)
        if slug:
            parts.append(slug)
    return "/".join(parts).removesuffix(_slugify(path.suffix))


def _slugify(segment: str) -> str:
    """Lower-case, alphanumerics + hyphens only, runs of separators collapsed."""
    segment = segment.lower()
    segment = re.sub(r"[^\w\-.]+", "_", segment)
    segment = re.sub(r"_+", "_", segment).strip("_")
    return segment


# ----------------------------------------------------------------
# Folder hints — cheap metadata at crawl time
# ----------------------------------------------------------------

def parse_folder_hints(path: Path) -> dict:
    """
    Extract whatever metadata we can from the folder structure without
    introducing rules yet — just the raw segments. The triangulator (Part
    III) consumes these and applies rules.
    """
    parts = list(path.parts[:-1])         # exclude the filename itself
    return {
        "folder_path": parts,
        "depth": len(parts),
    }


def _make_entry(path: Path, content_hash: str) -> ManifestEntry:
    stat = path.stat()
    return ManifestEntry(
        doc_id=derive_doc_id(path),
        source_path=str(path),
        filename=path.name,
        ext=path.suffix.lower(),
        size_bytes=stat.st_size,
        mtime=datetime.utcfromtimestamp(stat.st_mtime).isoformat() + "Z",
        content_hash=content_hash,
        folder_hints=parse_folder_hints(path),
    )


# ----------------------------------------------------------------
# Manifest serialization
# ----------------------------------------------------------------

def write_manifest(entries: list[ManifestEntry], out_path: Path) -> None:
    """Write the manifest as JSONL — one entry per line."""
    import json
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with out_path.open("w", encoding="utf-8") as f:
        for entry in entries:
            f.write(json.dumps(asdict(entry)) + "\n")


def read_manifest(path: Path) -> list[ManifestEntry]:
    """Read a manifest JSONL produced by write_manifest."""
    import json
    entries: list[ManifestEntry] = []
    with path.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            data = json.loads(line)
            entries.append(ManifestEntry(**data))
    return entries
