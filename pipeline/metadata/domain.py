"""
Part III — Section 4: Domain-specific metadata for finance.

Extract fields that distinguish a well-tuned KB from a generic one:
  - feature_codes      (regex + glossary)
  - system_components  (NER against maintained dictionary)
  - regulations        (regex + regulation dictionary)
  - product_types      (controlled vocabulary)
  - change_id          (regex on filename + first-page scan)
  - impacted_markets   (scan content for market codes)
  - actor_roles        (mention scan)
  - data_entities      (dictionary lookup)

All extractors share the same shape: take text + config dict, return a list
of strings. They're commutative — order of application doesn't matter.

Maps to:
  - HTML doc Part III.4
"""
from __future__ import annotations

import re
from typing import Iterable


# ============================================================
# Feature codes — pattern-based
# ============================================================

# Codes like FUND-SW-001, VAL-RULE-014, AML-CHK-007
_FEATURE_CODE_PATTERN = re.compile(
    r"\b[A-Z]{2,5}-[A-Z]{2,5}-\d{2,4}\b"
)


def extract_feature_codes(text: str, glossary: dict[str, str] | None = None) -> list[str]:
    """
    Find feature codes by pattern. Optionally cross-check against a glossary
    of known codes for normalization (e.g. "FUNDSW001" → "FUND-SW-001").
    """
    found = set(_FEATURE_CODE_PATTERN.findall(text))
    if glossary:
        # Look up known un-hyphenated forms
        for raw, canonical in glossary.items():
            if re.search(rf"\b{re.escape(raw)}\b", text):
                found.add(canonical)
    return sorted(found)


# ============================================================
# Change IDs
# ============================================================

# CR-2023-HK-447, CHG-2024-001, Change-2023-HK-447
# Use (?:^|[^A-Za-z0-9]) as start-boundary so underscores don't block matches
# in filenames like "HK_CR-2023-HK-447_FundSwitch.docx".
_CHANGE_ID_PATTERNS = [
    re.compile(r"(?:^|[^A-Za-z0-9])(CR-\d{4}-[A-Z]{2}-\d{3,5})(?:[^A-Za-z0-9]|$)"),
    re.compile(r"(?:^|[^A-Za-z0-9])(CHG-\d{4}-\d{3,5})(?:[^A-Za-z0-9]|$)"),
    re.compile(r"(?:^|[^A-Za-z0-9])(Change-\d{4}-[A-Z]{2}-\d{3,5})(?:[^A-Za-z0-9]|$)", re.IGNORECASE),
]


def extract_change_id(text: str, filename: str = "") -> str | None:
    """Find the document's change identifier; filename first, then content."""
    for source in (filename, text):
        for p in _CHANGE_ID_PATTERNS:
            m = p.search(source)
            if m:
                return m.group(1).upper()
    return None


# ============================================================
# System components — dictionary-based
# ============================================================

def extract_system_components(text: str, dictionary: Iterable[str]) -> list[str]:
    """
    Scan for mentions of known system components. Matches whole word(s)
    only — case-insensitive on the haystack but components are returned
    in their canonical form from the dictionary.

    The dictionary is the source of truth — never invent component names.
    """
    found: set[str] = set()
    for component in dictionary:
        pattern = re.compile(rf"\b{re.escape(component)}\b", re.IGNORECASE)
        if pattern.search(text):
            found.add(component)
    return sorted(found)


# ============================================================
# Regulations
# ============================================================

# SFC-2023-12, MAS-Notice-626, Reg-2024-005
_REGULATION_PATTERNS = [
    re.compile(r"\b(SFC[- ]\d{4}[- ]\d{1,3})\b"),
    re.compile(r"\b(MAS[- ]Notice[- ]?\d{3,4})\b"),
    re.compile(r"\b(HKMA[- ]\d{4}[- ]\d{1,3})\b"),
    re.compile(r"\b(SEC[- ]Rule[- ]\d{3,4})\b"),
]


def extract_regulations(text: str, custom_dictionary: list[str] | None = None) -> list[str]:
    """Pattern-match common regulation IDs + check custom dictionary."""
    found: set[str] = set()
    for p in _REGULATION_PATTERNS:
        for m in p.findall(text):
            # Normalize whitespace/separators to canonical hyphenated form
            found.add(re.sub(r"[\s_]+", "-", m).upper())
    if custom_dictionary:
        for reg in custom_dictionary:
            if re.search(rf"\b{re.escape(reg)}\b", text, re.IGNORECASE):
                found.add(reg)
    return sorted(found)


# ============================================================
# Product types — controlled vocabulary
# ============================================================

PRODUCT_VOCABULARY = {
    "unit_trust": ["unit trust", "mutual fund", "managed fund"],
    "etf": ["etf", "exchange-traded fund", "exchange traded fund"],
    "structured_note": ["structured note", "structured product"],
    "bond": ["bond", "fixed income"],
    "equity": ["equity", "shares", "stock"],
    "fx": ["fx", "foreign exchange", "currency"],
    "derivative": ["derivative", "option", "swap", "future"],
}


def extract_product_types(text: str, vocabulary: dict[str, list[str]] | None = None) -> list[str]:
    """
    Map mentions of product synonyms to canonical product types.
    `vocabulary` overrides the default — pass in domain-specific terminology.
    """
    vocab = vocabulary or PRODUCT_VOCABULARY
    text_lower = text.lower()
    found: set[str] = set()
    for canonical, aliases in vocab.items():
        for alias in aliases:
            if re.search(rf"\b{re.escape(alias.lower())}\b", text_lower):
                found.add(canonical)
                break
    return sorted(found)


# ============================================================
# Impacted markets
# ============================================================

DEFAULT_MARKET_CODES = {
    "HK": ["HK", "Hong Kong", "HKG"],
    "SG": ["SG", "Singapore", "SGP"],
    "MY": ["MY", "Malaysia", "MYS"],
    "JP": ["JP", "Japan", "JPN"],
    "TH": ["TH", "Thailand", "THA"],
    "ID": ["ID", "Indonesia", "IDN"],
    "PH": ["PH", "Philippines", "PHL"],
    "VN": ["VN", "Vietnam", "VNM"],
    "KR": ["KR", "Korea", "South Korea", "KOR"],
    "TW": ["TW", "Taiwan", "TWN"],
}


def extract_impacted_markets(
    text: str, market_codes: dict[str, list[str]] | None = None
) -> list[str]:
    """
    Find every market mentioned in the text.

    For 2-letter codes (HK, SG, ID, ...) we require the code be flanked by
    a non-word character that is NOT a noun-like context. This avoids false
    positives like "Rule ID" being read as Indonesia.

    For full names ("Hong Kong", "Singapore") whole-word case-insensitive
    matching is sufficient.
    """
    codes = market_codes or DEFAULT_MARKET_CODES
    found: set[str] = set()
    for canonical, aliases in codes.items():
        for alias in aliases:
            if len(alias) == 2 and alias.isupper():
                # 2-letter code: require comma, slash, parenthesis, market-y context,
                # or sentence boundary AROUND the code. Reject if preceded by a
                # common context word like "rule", "customer", "order", etc.
                pattern = re.compile(
                    rf"(?<![A-Za-z])(?:{alias})(?![A-Za-z])"
                )
                # Walk matches; require they aren't preceded by a context word
                # that suggests a different meaning.
                for m in pattern.finditer(text):
                    if _is_market_context(text, m.start(), m.end()):
                        found.add(canonical)
                        break
            else:
                if re.search(rf"\b{re.escape(alias)}\b", text, re.IGNORECASE):
                    found.add(canonical)
                    break
    return sorted(found)


# Words that suggest a 2-letter token is NOT a market code
_NON_MARKET_CONTEXT_WORDS = {
    "rule", "rules", "customer", "customers", "order", "orders",
    "account", "accounts", "transaction", "transactions", "user", "users",
    "doc", "document", "documents", "session", "row", "column",
    "id", "ids",  # "ID" might be its own column header
}


def _is_market_context(text: str, start: int, end: int) -> bool:
    """
    Return True if the 2-letter code at [start, end) is likely a market reference.

    Reject if the immediately preceding word is a non-market context word
    (e.g. "Rule ID" → "ID" is column-header noise, not Indonesia).
    """
    # Take the 30 chars before the match
    before = text[max(0, start - 30):start]
    # Last word in `before`
    prev_word_match = re.search(r"(\w+)\W*$", before)
    if prev_word_match:
        prev_word = prev_word_match.group(1).lower()
        if prev_word in _NON_MARKET_CONTEXT_WORDS:
            return False
    return True


# ============================================================
# Actor roles
# ============================================================

DEFAULT_ACTOR_ROLES = [
    "BA", "Business Analyst",
    "Developer", "Dev", "Programmer", "Engineer",
    "QA", "Tester",
    "Approver", "Reviewer",
    "PO", "Product Owner",
    "PM", "Project Manager",
    "Operations", "Ops",
    "Compliance Officer", "Compliance",
    "End User", "User",
]


def extract_actor_roles(text: str, roles: list[str] | None = None) -> list[str]:
    """Find mentions of actor roles, normalized to canonical forms."""
    role_list = roles or DEFAULT_ACTOR_ROLES
    # Map alias → canonical
    alias_to_canonical = {
        "Dev": "Developer", "Programmer": "Developer", "Engineer": "Developer",
        "Tester": "QA",
        "PO": "Product Owner",
        "PM": "Project Manager",
        "Ops": "Operations",
        "Compliance Officer": "Compliance",
        "End User": "User",
        "Business Analyst": "BA",
    }
    found: set[str] = set()
    for role in role_list:
        # Case-sensitive for short codes; loose for words
        if len(role) <= 3 and role.isupper():
            if re.search(rf"\b{role}\b", text):
                found.add(alias_to_canonical.get(role, role))
        else:
            if re.search(rf"\b{re.escape(role)}\b", text, re.IGNORECASE):
                found.add(alias_to_canonical.get(role, role))
    return sorted(found)


# ============================================================
# Data entities (Customer, Account, Transaction, Position, ...)
# ============================================================

def extract_data_entities(text: str, entity_dictionary: Iterable[str]) -> list[str]:
    """Maintained dictionary lookup — same shape as system_components."""
    found: set[str] = set()
    for entity in entity_dictionary:
        # Match singular and plural forms
        pattern = re.compile(rf"\b{re.escape(entity)}s?\b", re.IGNORECASE)
        if pattern.search(text):
            found.add(entity)
    return sorted(found)


# ============================================================
# Orchestrator — run all domain extractors
# ============================================================

def extract_all_domain_fields(
    text: str,
    filename: str = "",
    *,
    system_components_dict: Iterable[str] = (),
    regulations_dict: list[str] | None = None,
    product_vocabulary: dict[str, list[str]] | None = None,
    market_codes: dict[str, list[str]] | None = None,
    actor_roles: list[str] | None = None,
    data_entities_dict: Iterable[str] = (),
    feature_glossary: dict[str, str] | None = None,
) -> dict:
    """
    One-shot extraction of every domain field. Returns a dict ready to be
    merged into DocMetadata.
    """
    return {
        "feature_codes": extract_feature_codes(text, feature_glossary),
        "system_components": extract_system_components(text, system_components_dict),
        "regulations": extract_regulations(text, regulations_dict),
        "product_types": extract_product_types(text, product_vocabulary),
        "impacted_markets": extract_impacted_markets(text, market_codes),
        "actor_roles": extract_actor_roles(text, actor_roles),
        "data_entities": extract_data_entities(text, data_entities_dict),
        "change_id": extract_change_id(text, filename),
    }
