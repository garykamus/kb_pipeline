"""
Core data models for the ingestion pipeline.

Every stage produces or consumes these. Keeping them in one file means the
contract between stages is explicit — if a stage needs more information from
the previous one, you add a field here and every stage sees it.

Used by Parts I, II, III, IV.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Any, Optional


# ---------- Element types produced by binary extraction (Part I) ----------

class ElementType(str, Enum):
    PARAGRAPH = "paragraph"
    HEADING = "heading"
    CAPTION = "caption"
    QUOTE = "quote"
    LIST_ITEM = "list_item"
    TABLE = "table"
    SUB_TABLE = "sub_table"
    IMAGE = "image"
    SMARTART = "smartart"
    OLE_OBJECT = "ole_object"
    EQUATION = "equation"
    FOOTNOTE = "footnote"
    TEXT_BOX = "text_box"
    HYPERLINK_BLOCK = "hyperlink_block"
    PSEUDO_HEADING = "pseudo_heading"   # detected later in markdown cleanup


@dataclass
class Element:
    """One ordered element in a document. Produced by Stage 2 (binary extraction)."""
    type: ElementType
    text: str = ""
    style: Optional[str] = None              # binary style name, e.g. "Heading 1", "Caption"
    heading_level: Optional[int] = None      # 1..6 for headings
    # Table-specific
    rows: Optional[list[list[str]]] = None   # for TABLE / SUB_TABLE
    headers: Optional[list[str]] = None      # flattened header row
    caption: Optional[str] = None            # for TABLE / IMAGE
    # Image / OLE / SmartArt specific
    image_path: Optional[str] = None         # disk path the binary extracted to
    image_alt: Optional[str] = None
    preceding_paragraph: Optional[str] = None
    following_paragraph: Optional[str] = None
    smartart_labels: Optional[list[str]] = None
    # Footnote / hyperlink
    footnote_ref: Optional[str] = None       # "1", "*"
    hyperlinks: list[dict[str, str]] = field(default_factory=list)  # [{text, url}]
    # Position context
    order: int = 0
    parent_section: Optional[str] = None


@dataclass
class AnnotatedDoc:
    """Output of Stage 2 — binary extraction with annotations. Pre-markdown."""
    doc_id: str
    elements: list[Element]
    properties: dict[str, Any] = field(default_factory=dict)   # author, created, modified, etc.
    comments: list[dict[str, Any]] = field(default_factory=list)
    revisions: list[dict[str, Any]] = field(default_factory=list)
    extraction_warnings: list[str] = field(default_factory=list)


# ---------- Chunks (Parts II + III) ----------

class ChunkType(str, Enum):
    SECTION = "section"            # Strategy 1: heading-based
    SECTION_PART = "section_part"  # Strategy 1 with sub-split
    INFERRED = "inferred"          # Strategy 2
    WINDOW = "window"              # Strategy 3
    WHOLE_DOC = "whole_doc"        # Strategy 4
    TABLE_ROW = "table_row"        # Technique 2
    IMAGE_CAPTION = "image_caption"  # Technique 3
    PARENT = "parent"              # Technique 5
    CHILD = "child"                # Technique 5


@dataclass
class Chunk:
    chunk_id: str
    doc_id: str
    position: int
    chunk_type: ChunkType
    heading_path: list[str]
    heading_path_text: str
    text: str
    token_count: int = 0
    section_summary: Optional[str] = None
    parent_chunk_id: Optional[str] = None
    variant_of: Optional[str] = None
    # Content-shape (Part III)
    has_table: bool = False
    has_image_ref: bool = False
    has_code: bool = False
    has_list: bool = False
    has_formula: bool = False
    density_score: float = 0.0
    contains_acronyms: list[str] = field(default_factory=list)
    contains_codes: list[str] = field(default_factory=list)
    # Lineage
    resolved_refs: list[str] = field(default_factory=list)
    # Provenance
    created_from: Optional[str] = None  # strategy / technique name


# ---------- Document-level metadata (Part III) ----------

@dataclass
class DocMetadata:
    doc_id: str
    title: str
    # Base schema
    market: Optional[str] = None
    doc_type: Optional[str] = None
    year: Optional[int] = None
    version: Optional[str] = None
    status: Optional[str] = None
    language: str = "en"
    source_path: str = ""
    source_mtime: Optional[datetime] = None
    content_hash: Optional[str] = None
    # Confidence per field — JSON-serialisable map
    confidence: dict[str, float] = field(default_factory=dict)
    # Lineage
    supersedes: list[str] = field(default_factory=list)
    superseded_by: Optional[str] = None
    references_docs: list[str] = field(default_factory=list)
    # Domain (Part III.4)
    feature_codes: list[str] = field(default_factory=list)
    system_components: list[str] = field(default_factory=list)
    regulations: list[str] = field(default_factory=list)
    product_types: list[str] = field(default_factory=list)
    change_id: Optional[str] = None
    impacted_markets: list[str] = field(default_factory=list)
    actor_roles: list[str] = field(default_factory=list)
    data_entities: list[str] = field(default_factory=list)
    # Quality (Part III.5)
    extraction_warnings: list[str] = field(default_factory=list)
    ocr_confidence: Optional[float] = None
    review_status: Optional[str] = None  # draft | approved | archived
    effective_date: Optional[datetime] = None
    effective_date_confidence: float = 0.0
    extracted_at: datetime = field(default_factory=datetime.utcnow)
