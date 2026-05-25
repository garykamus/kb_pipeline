"""Tests for Stage 1 — the crawler."""
from __future__ import annotations

from pathlib import Path

from pipeline.transform.crawler import (
    crawl, derive_doc_id, parse_folder_hints,
    read_manifest, write_manifest,
)


def test_derive_doc_id_is_stable(tmp_path):
    path = tmp_path / "HK" / "Specs" / "FundSwitch_v1.2.docx"
    a = derive_doc_id(path, root=tmp_path)
    b = derive_doc_id(path, root=tmp_path)
    assert a == b
    # Slugified
    assert " " not in a


def test_derive_doc_id_handles_special_chars(tmp_path):
    path = tmp_path / "HK & SG" / "spec (v1.2).docx"
    doc_id = derive_doc_id(path, root=tmp_path)
    assert "&" not in doc_id
    assert "(" not in doc_id


def test_parse_folder_hints():
    path = Path("/mnt/lan/Specs/HK/2023/file.docx")
    hints = parse_folder_hints(path)
    # Path.parts on Linux includes the leading '/' as a separate part:
    # ('/', 'mnt', 'lan', 'Specs', 'HK', '2023', 'file.docx')
    # parts[:-1] drops the filename, leaving 6 segments
    assert hints["depth"] == 6
    assert "HK" in hints["folder_path"]
    assert "file.docx" not in hints["folder_path"]


def test_crawl_deduplicates_by_content_hash(tmp_path):
    # Create two identical files in different folders
    (tmp_path / "folder_a").mkdir()
    (tmp_path / "folder_b").mkdir()
    content = b"PK\x03\x04" + b"x" * 1000                       # fake docx-ish bytes
    (tmp_path / "folder_a" / "doc.docx").write_bytes(content)
    (tmp_path / "folder_b" / "doc.docx").write_bytes(content)
    (tmp_path / "folder_a" / "different.docx").write_bytes(content + b"different")

    entries = crawl([tmp_path])
    # 3 files on disk, but 2 unique hashes
    assert len(entries) == 2


def test_crawl_skips_temp_files(tmp_path):
    (tmp_path / "real.docx").write_bytes(b"PK\x03\x04real")
    (tmp_path / "~$real.docx").write_bytes(b"PK\x03\x04lock")    # Word lock file
    (tmp_path / "backup.bak").write_bytes(b"backup")

    entries = crawl([tmp_path])
    filenames = [e.filename for e in entries]
    assert "real.docx" in filenames
    assert "~$real.docx" not in filenames


def test_crawl_filters_by_extension(tmp_path):
    (tmp_path / "doc.docx").write_bytes(b"docx")
    (tmp_path / "image.png").write_bytes(b"png")
    (tmp_path / "data.xlsx").write_bytes(b"xlsx")
    (tmp_path / "readme.txt").write_bytes(b"txt")

    entries = crawl([tmp_path])
    exts = {e.ext for e in entries}
    assert exts == {".docx", ".xlsx"}


def test_manifest_round_trip(tmp_path):
    (tmp_path / "doc.docx").write_bytes(b"PK\x03\x04hello")
    entries = crawl([tmp_path])
    manifest_path = tmp_path / "manifest.jsonl"
    write_manifest(entries, manifest_path)
    loaded = read_manifest(manifest_path)
    assert len(loaded) == len(entries)
    assert loaded[0].doc_id == entries[0].doc_id
    assert loaded[0].content_hash == entries[0].content_hash
