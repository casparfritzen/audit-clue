"""Deterministic Cortea PBC document parsers, fact extraction, signals, and entry ranking.

Overview:
    Provides exact, zero-LLM parsers for all Cortea PBC document types (CSV,
    HTML, and text-layer PDF via `pypdf`), provenance-carrying fact extraction
    (`extract_facts`), per-person role & decisive fraud-pattern analysis
    (`analyze_entry_signals` / `analyze_bundle`), and empirical entry-value
    ranking (`rank_entries`) for single-request evidence pulls.

Use Cases:
    - Drop-in replacement for regex/LLM document scraping in
      `accusation_gate.py` and `gemini_verifier.py` via `analyze_bundle(docs)`.
    - Selecting the single highest-value ledger entry to request in
      `practice_loop.py` via `rank_entries(candidate_entries)`.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any

from .entry_value import (
    CORE_FOUR_DECISIVE,
    DECISIVE_DOC_WEIGHTS,
    BucketStats,
    EntryValueModel,
    RankedEntry,
    default_practice_entry_value_model,
    learn_entry_value_model,
    rank_entries,
)
from .facts import Fact, extract_facts
from .registry import SUPPORTED_DOC_TYPES, infer_doc_type, load_cached_document, parse_bundle, parse_document
from .signals import (
    ACTIVE_ACTOR_ROLES,
    DECISIVE_ACTOR_ROLES,
    PASSIVE_ROLES,
    BundleAnalysis,
    DecisiveSignal,
    PersonRoleProfile,
    analyze_entry_signals,
)
from .types import ParsedDocument, PersonRef


def analyze_bundle(
    documents: Sequence[ParsedDocument | dict[str, Any] | Path],
    *,
    delegations: Sequence[dict[str, Any]] = (),
    known_employees: Sequence[PersonRef] = (),
) -> BundleAnalysis:
    """Parse a document bundle, extract provenance-backed facts, and compute roles & decisive signals.

    Single entry point designed for direct adoption by `accusation_gate.py`,
    `gemini_verifier.py`, and `practice_loop.py`.
    """
    parsed = parse_bundle(documents)
    facts = extract_facts(parsed)
    return analyze_entry_signals(facts, delegations=delegations, known_employees=known_employees)


__all__ = [
    "ACTIVE_ACTOR_ROLES",
    "BucketStats",
    "BundleAnalysis",
    "CORE_FOUR_DECISIVE",
    "DECISIVE_ACTOR_ROLES",
    "DECISIVE_DOC_WEIGHTS",
    "DecisiveSignal",
    "EntryValueModel",
    "Fact",
    "PASSIVE_ROLES",
    "ParsedDocument",
    "PersonRef",
    "PersonRoleProfile",
    "RankedEntry",
    "SUPPORTED_DOC_TYPES",
    "analyze_bundle",
    "analyze_entry_signals",
    "default_practice_entry_value_model",
    "extract_facts",
    "infer_doc_type",
    "learn_entry_value_model",
    "load_cached_document",
    "parse_bundle",
    "parse_document",
    "rank_entries",
]
