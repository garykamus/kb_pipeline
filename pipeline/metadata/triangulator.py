"""
Part III — Section 1: The multi-source metadata triangulator.

Four signal sources, each contributing field proposals with confidence:
  ① Folder path patterns (config/path_rules.yaml)
  ② Filename patterns
  ③ Content scan (first 1 KB)
  ④ LLM enrichment — invoked only when confidence < 0.6

The triangulator takes weighted votes across sources and produces a typed
metadata record with per-field confidence.

Maps to:
  - HTML doc Part III.1 ("The base schema is the floor, not the ceiling")
    and previous doc Part IV.3 ("Metadata — multi-source extraction").
"""
from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Optional


# ----------------------------------------------------------------
# Rule and proposal types
# ----------------------------------------------------------------

@dataclass
class Rule:
    """A single extraction rule. Compiled once, applied many times."""
    pattern: re.Pattern[str]
    field: str
    value_template: str            # e.g. "HK", "$1" (groups expanded)
    confidence: float
    source: str                    # "folder" | "filename" | "content"


@dataclass
class Proposal:
    field: str
    value: Any
    confidence: float
    source: str
    matched_text: str = ""


# ----------------------------------------------------------------
# Rule compilation (read from YAML config in real use)
# ----------------------------------------------------------------

def compile_rules(rules_config: list[dict], source: str) -> list[Rule]:
    """Convert a list of YAML-style rule dicts into Rule objects."""
    compiled: list[Rule] = []
    for entry in rules_config:
        pat = entry["pattern"]
        extracts = entry.get("extracts", {})
        # Common case: one field per rule, but support multiple
        for field_name, info in extracts.items():
            if field_name == "confidence":
                continue
            value = info if not isinstance(info, dict) else info.get("value", info)
            confidence = info.get("confidence", 0.5) if isinstance(info, dict) else entry.get("confidence", 0.5)
            # The shorthand format: {market: HK, confidence: 0.95} — handle it
            if isinstance(info, str) or isinstance(info, (int, float)):
                value = info
                confidence = entry["extracts"].get("confidence", 0.5)
            compiled.append(Rule(
                pattern=re.compile(pat),
                field=field_name,
                value_template=str(value),
                confidence=float(confidence),
                source=source,
            ))
    return compiled


def apply_rules(rules: list[Rule], target: str) -> list[Proposal]:
    """Run every rule against `target` (path / filename / first KB of content)."""
    out: list[Proposal] = []
    for rule in rules:
        m = rule.pattern.search(target)
        if not m:
            continue
        value = _expand_template(rule.value_template, m)
        out.append(Proposal(
            field=rule.field,
            value=value,
            confidence=rule.confidence,
            source=rule.source,
            matched_text=m.group(0),
        ))
    return out


def _expand_template(template: str, m: re.Match) -> str:
    """Replace $1, $2, ... with captured groups from the match."""
    def repl(g: re.Match) -> str:
        idx = int(g.group(1))
        try:
            return m.group(idx) or ""
        except IndexError:
            return ""
    return re.sub(r"\$(\d+)", repl, template)


# ----------------------------------------------------------------
# Content-scan extractor (source ③)
# ----------------------------------------------------------------

CONTENT_SCAN_BYTES = 1024


def scan_content_header(md_text: str) -> dict[str, str]:
    """
    Scan the top of the markdown for a label block:
        Document: ...
        Version: 1.2
        Market: HK
        Date: 2023-06-14
        Status: Approved
    Also recognise YAML front-matter (--- block at the top).
    """
    head = md_text[:CONTENT_SCAN_BYTES]
    found: dict[str, str] = {}

    # YAML front-matter
    if head.startswith("---"):
        end = head.find("---", 3)
        if end > 0:
            for line in head[3:end].split("\n"):
                m = re.match(r"^\s*([\w-]+)\s*:\s*(.+?)\s*$", line)
                if m:
                    found[m.group(1).strip().lower()] = m.group(2).strip()
            return found

    # Key:value pairs at the top
    for line in head.split("\n")[:25]:
        m = re.match(r"^\s*(Document|Title|Version|Market|Date|Status|Author|Owner)\s*[:\-]\s*(.+?)\s*$", line, re.IGNORECASE)
        if m:
            found[m.group(1).lower()] = m.group(2).strip()
    return found


def content_proposals(md_text: str, source: str = "content") -> list[Proposal]:
    """Turn header scan into typed proposals."""
    found = scan_content_header(md_text)
    out: list[Proposal] = []
    for key, value in found.items():
        field = _key_to_field(key)
        if not field:
            continue
        if field == "year":
            yr = _parse_year(value)
            if yr is not None:
                out.append(Proposal(field=field, value=yr, confidence=0.85, source=source, matched_text=f"{key}: {value}"))
            continue
        if field == "status":
            out.append(Proposal(field=field, value=value.lower(), confidence=0.85, source=source, matched_text=f"{key}: {value}"))
            continue
        out.append(Proposal(field=field, value=value, confidence=0.85, source=source, matched_text=f"{key}: {value}"))
    return out


def _key_to_field(key: str) -> str | None:
    """Map content-scan keys to metadata field names."""
    return {
        "document": "title",
        "title": "title",
        "version": "version",
        "market": "market",
        "date": "year",
        "status": "status",
        "author": "author",
        "owner": "owner",
    }.get(key.lower())


def _parse_year(value: str) -> int | None:
    m = re.search(r"\b(20\d{2})\b", value)
    return int(m.group(1)) if m else None


# ----------------------------------------------------------------
# Triangulator
# ----------------------------------------------------------------

@dataclass
class ResolvedField:
    value: Any
    confidence: float
    sources: list[str]
    proposals_seen: int


def triangulate(field: str, proposals: list[Proposal]) -> ResolvedField | None:
    """
    Combine all proposals for a single field. Returns the best value with
    a confidence score adjusted by:
      - sum of source confidences (more confident sources weigh more)
      - source diversity bonus (independent confirmation is stronger)
      - runner-up penalty (if a different value is close, confidence drops)
    """
    if not proposals:
        return None
    field_props = [p for p in proposals if p.field == field]
    if not field_props:
        return None

    by_value: dict[str, list[Proposal]] = defaultdict(list)
    for p in field_props:
        # Normalize the value for grouping
        key = str(p.value).strip().lower()
        by_value[key].append(p)

    scored: dict[str, tuple[float, Any, list[str]]] = {}
    for key, props in by_value.items():
        base = sum(p.confidence for p in props)
        sources = list({p.source for p in props})
        diversity_bonus = 1.0 + 0.2 * (len(sources) - 1)
        # Pick the original (un-normalized) value from the first proposal
        original_value = props[0].value
        scored[key] = (base * diversity_bonus, original_value, sources)

    # Best value = highest score
    best_key, (best_score, best_value, best_sources) = max(scored.items(), key=lambda kv: kv[1][0])
    runner_up_score = sorted([v[0] for v in scored.values()], reverse=True)[1] if len(scored) > 1 else 0.0
    confidence = max(0.0, min(1.0, best_score - 0.5 * runner_up_score))

    return ResolvedField(
        value=best_value,
        confidence=confidence,
        sources=best_sources,
        proposals_seen=len(field_props),
    )


# ----------------------------------------------------------------
# LLM enrichment trigger (source ④)
# ----------------------------------------------------------------

LLM_CONFIDENCE_THRESHOLD = 0.6
REQUIRED_FIELDS = ("market", "doc_type", "year")


def should_invoke_llm(resolved: dict[str, ResolvedField]) -> bool:
    """LLM is called only if any required field's confidence < threshold."""
    for f in REQUIRED_FIELDS:
        r = resolved.get(f)
        if r is None or r.confidence < LLM_CONFIDENCE_THRESHOLD:
            return True
    return False


def build_llm_prompt(
    title: str, snippet: str, partial: dict[str, ResolvedField],
    markets: list[str], doc_types: list[str],
) -> str:
    """Build the LLM enrichment prompt — minimal, structured, JSON output."""
    partial_str = "{" + ", ".join(
        f'"{f}": {r.value!r} (conf={r.confidence:.2f})'
        for f, r in partial.items() if r is not None
    ) + "}"
    return (
        f"Document title: {title}\n"
        f"First 500 tokens: {snippet[:2000]}\n"
        f"Existing metadata (low confidence): {partial_str}\n\n"
        f"Identify the following fields:\n"
        f"  - market (one of: {', '.join(markets)})\n"
        f"  - doc_type (one of: {', '.join(doc_types)})\n"
        f"  - year (4-digit)\n"
        f"  - version (string, optional)\n"
        f"Return JSON only. Use null for unknown fields."
    )


def llm_proposals_from_response(response_json: dict, confidence: float = 0.75) -> list[Proposal]:
    """Turn LLM JSON output into proposals."""
    out: list[Proposal] = []
    for field, value in response_json.items():
        if value is None or value == "" or value == "null":
            continue
        out.append(Proposal(
            field=field, value=value, confidence=confidence, source="llm",
            matched_text=str(value),
        ))
    return out


# ----------------------------------------------------------------
# Full extraction orchestrator
# ----------------------------------------------------------------

@dataclass
class ExtractionInputs:
    """Bundle of inputs the orchestrator needs to extract metadata."""
    source_path: str
    filename: str
    folder_path_segments: list[str]
    md_text: str                                    # cleaned markdown


def extract_metadata(
    inputs: ExtractionInputs,
    folder_rules: list[Rule],
    filename_rules: list[Rule],
    llm_call: Optional[Callable[[str], dict]] = None,
    markets_list: Optional[list[str]] = None,
    doc_types_list: Optional[list[str]] = None,
) -> dict[str, ResolvedField]:
    """
    Run sources ①②③ unconditionally, then ④ only if needed.
    Returns: {field_name: ResolvedField}
    """
    proposals: list[Proposal] = []

    # ① Folder
    proposals.extend(apply_rules(folder_rules, "/".join(inputs.folder_path_segments)))
    # ② Filename
    proposals.extend(apply_rules(filename_rules, inputs.filename))
    # ③ Content
    proposals.extend(content_proposals(inputs.md_text))

    # Triangulate per field
    all_fields = {p.field for p in proposals}
    resolved: dict[str, ResolvedField] = {}
    for field in all_fields:
        result = triangulate(field, proposals)
        if result is not None:
            resolved[field] = result

    # ④ LLM enrichment, only if needed
    if llm_call is not None and should_invoke_llm(resolved):
        prompt = build_llm_prompt(
            title=inputs.filename,
            snippet=inputs.md_text,
            partial=resolved,
            markets=markets_list or [],
            doc_types=doc_types_list or [],
        )
        try:
            response = llm_call(prompt)
            llm_props = llm_proposals_from_response(response)
            proposals.extend(llm_props)
            # Re-triangulate the fields the LLM proposed
            for p in llm_props:
                resolved[p.field] = triangulate(p.field, proposals)
        except Exception:
            # LLM is best-effort — don't fail the pipeline
            pass

    return resolved
