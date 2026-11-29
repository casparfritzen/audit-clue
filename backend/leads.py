"""Scheme leads for CONTRACT.md sections 4.3 and 4.4, built from the zero-PBC scanner.

Overview:
    `forensics.run_scan.run_zero_pbc_scan` writes `raw_data/{ds}_leads.json`. This module
    loads that file (or runs the scan once on demand when it is missing, unreadable or older
    than the ledger), then maps each scanner cluster onto the contract shape:
    - stable `lead_id = "L-" + sha1(f"{ds}|{merge_key}")[:8]` (scanner rank IDs are dropped);
    - `ledger_actors` from ledger Preparer/Approver metadata only, joined to the staff directory;
    - `state`, `held_entry_count`, `named_actor` from the PBC disk cache, the stored reading and
      live Cortea claims. `named_actor` stays `null` until a held-document reading resolves one
      staff-directory row in an active role.
    Scores (`risk_score`, `evoi_score`) and detector guesses (`primary_person`) never leave here.

Use cases:
    - `GET /leads` on a clean clone: the first call scans Practice (~1-2 s) and caches the file.
    - `GET /leads/{lead_id}` and `POST /pbc/request` return the full `LeadDetail` bundle.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from backend import config, cortea, held, ledger, reading_store
from backend.security import ApiError

logger = logging.getLogger(__name__)

_RECORD_PATH_RE = re.compile(
    r"\b(?:records/)?((?:company|disclosures|delegations|policy|item_master|trial_balance|opening_items|"
    r"tax_filings|share_register|meeting_minutes|covenant_certificate|loan_agreement|lease_agreement|"
    r"property_title)/[A-Za-z0-9_.-]+\.(?:csv|html|pdf))"
)
MAX_ACTORS_PER_ROLE = 3


@dataclass
class LeadRecord:
    """One scanner cluster reduced to contract-relevant facts."""

    lead_id: str
    bucket: str  # "lead" | "lookalike"
    title: str
    typologies: list[str]
    entity: dict[str, Any]
    exposure_amount: float
    cleared_reason: str | None
    entries: list[str]
    diagnostic: list[str]
    signals: list[dict[str, Any]]


@dataclass
class DatasetBundle:
    """Loaded leads plus ledger facts for one dataset."""

    dataset: str
    ledger_rows: int
    unique_entries: int
    scan_seconds: float | None
    source_mtime: float
    leads: list[LeadRecord] = field(default_factory=list)
    lookalikes: list[LeadRecord] = field(default_factory=list)
    by_id: dict[str, LeadRecord] = field(default_factory=dict)
    entry_rows: dict[str, dict[str, Any]] = field(default_factory=dict)
    staff_by_pid: dict[str, dict[str, str]] = field(default_factory=dict)


_BUNDLES: dict[str, DatasetBundle] = {}
_LOCK = threading.Lock()


def reset() -> None:
    """Drop in-memory bundles (used by tests)."""
    with _LOCK:
        _BUNDLES.clear()


def forget(dataset: str) -> None:
    """Drop one dataset's in-memory bundle (uploaded cases call this after new files arrive)."""
    with _LOCK:
        _BUNDLES.pop(dataset, None)


def leads_file(dataset: str) -> Path:
    """Scanner output file written by `run_zero_pbc_scan`."""
    return config.RAW_DATA_DIR / f"{dataset}_leads.json"


def run_scan(dataset: str) -> dict[str, Any]:
    """Run the zero-PBC scanner (writes `raw_data/{ds}_leads.json`) and return its bundle."""
    from forensics.run_scan import run_zero_pbc_scan

    logger.info("Running zero-PBC scan for %s (leads file missing or stale)", dataset)
    return run_zero_pbc_scan(dataset)


def stable_lead_id(dataset: str, merge_key: str) -> str:
    """`"L-" + sha1(f"{dataset}|{merge_key}")[:8]` (CONTRACT.md section 1)."""
    return "L-" + hashlib.sha1(f"{dataset}|{merge_key}".encode("utf-8")).hexdigest()[:8]


def merge_key_of(raw: dict[str, Any], bucket: str) -> str:
    """Scanner `merge_key` when exported; otherwise entity + lead typology + first Entry number."""
    if isinstance(raw.get("merge_key"), str) and raw["merge_key"]:
        return f"{bucket}|{raw['merge_key']}"
    entity = raw.get("entity_id") or raw.get("entity_name") or "-"
    typologies = raw.get("typologies") or ["-"]
    entries = sorted(str(e) for e in raw.get("all_transaction_ids") or [])
    return f"{bucket}|{entity}|{typologies[0]}|{entries[0] if entries else '-'}"


def entity_of(raw: dict[str, Any]) -> dict[str, Any]:
    """Contract entity block; `kind` follows the scanner's entity ID prefix."""
    eid = raw.get("entity_id")
    name = raw.get("entity_name")
    low = str(eid or "").lower()
    if low.startswith("supplier") or low.startswith("sup-"):
        kind = "supplier"
    elif low.startswith("customer") or low.startswith("cust"):
        kind = "customer"
    elif low.startswith("p-") or low.startswith("emp"):
        kind = "employee"
    else:
        kind = "none"
    return {"id": str(eid) if eid else None, "name": str(name) if name else None, "kind": kind}


def _signals_of(raw: dict[str, Any]) -> list[dict[str, Any]]:
    """Signals with `record_paths` cited in their summary text (scores and severities dropped)."""
    out: list[dict[str, Any]] = []
    for sig in raw.get("signals") or []:
        if not isinstance(sig, dict):
            continue
        summary = str(sig.get("summary") or "")
        paths = list(dict.fromkeys(f"records/{m}" for m in _RECORD_PATH_RE.findall(summary)))
        out.append({"code": str(sig.get("code") or "SIGNAL"), "summary": summary, "record_paths": paths})
    return out


def _load_scan_payload(dataset: str, ledger_file: Path) -> tuple[dict[str, Any], float]:
    """Read the cached scan file when fresh and valid; otherwise rescan. Returns (payload, mtime)."""
    path = leads_file(dataset)
    if path.is_file() and path.stat().st_mtime >= ledger_file.stat().st_mtime:
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(payload, dict) and isinstance(payload.get("leads"), list):
                return payload, path.stat().st_mtime
        except (OSError, ValueError):
            logger.warning("Unreadable leads file for %s; rescanning", dataset)
    payload = run_scan(dataset)
    mtime = path.stat().st_mtime if path.is_file() else 0.0
    return payload, mtime


def _build_bundle(dataset: str, payload: dict[str, Any], mtime: float) -> DatasetBundle:
    """Map scanner output onto `LeadRecord`s and pre-load ledger rows for every lead entry."""
    from forensics.records_parser import load_records

    rows = int(payload.get("ledger_rows") or 0)
    uniq = int(payload.get("unique_entries") or 0)
    if not rows or not uniq:
        rows, uniq = ledger.ledger_counts(dataset)
    runtime = payload.get("runtime_seconds")
    bundle = DatasetBundle(
        dataset=dataset,
        ledger_rows=rows,
        unique_entries=uniq,
        scan_seconds=float(runtime) if isinstance(runtime, (int, float)) else None,
        source_mtime=mtime,
    )
    for bucket, items in (("lead", payload.get("leads") or []), ("lookalike", payload.get("cleared") or [])):
        for raw in items:
            if not isinstance(raw, dict) or not raw.get("all_transaction_ids"):
                continue
            lead_id = stable_lead_id(dataset, merge_key_of(raw, bucket))
            if lead_id in bundle.by_id:
                logger.warning("Lead ID collision for %s in %s; keeping the first cluster", lead_id, dataset)
                continue
            entries = list(dict.fromkeys(str(e) for e in raw.get("all_transaction_ids") or []))
            record = LeadRecord(
                lead_id=lead_id,
                bucket=bucket,
                title=str(raw.get("title") or "Untitled scheme"),
                typologies=[str(t) for t in raw.get("typologies") or []],
                entity=entity_of(raw),
                exposure_amount=round(float(raw.get("exposure_amount") or 0.0), 2),
                cleared_reason=(str(raw["cleared_reason"]) if raw.get("cleared_reason") else None),
                entries=entries,
                diagnostic=[str(e) for e in raw.get("diagnostic_transaction_ids") or []],
                signals=_signals_of(raw),
            )
            bundle.by_id[lead_id] = record
            (bundle.leads if bucket == "lead" else bundle.lookalikes).append(record)

    all_entries = [e for rec in bundle.by_id.values() for e in rec.entries]
    bundle.entry_rows = ledger.entry_summaries(dataset, all_entries)
    staff_rows = load_records(dataset).get("staff") or []
    bundle.staff_by_pid = {
        str(r.get("Person ID") or "").strip(): r for r in staff_rows if str(r.get("Person ID") or "").strip()
    }
    return bundle


def get_bundle(dataset: str) -> DatasetBundle:
    """Loaded bundle for a dataset; scans on demand. 404 when the ledger is not on this machine."""
    ledger_file = ledger.ledger_path(dataset)
    if ledger_file is None:
        raise ApiError(404, "dataset_not_loaded", f"No ledger for dataset '{dataset}' on this server.")
    path = leads_file(dataset)
    with _LOCK:
        cached = _BUNDLES.get(dataset)
        current = path.stat().st_mtime if path.is_file() else None
        if cached is not None and current is not None and cached.source_mtime == current:
            return cached
        payload, mtime = _load_scan_payload(dataset, ledger_file)
        bundle = _build_bundle(dataset, payload, mtime)
        _BUNDLES[dataset] = bundle
        return bundle


def cached_bundle(dataset: str) -> DatasetBundle | None:
    """Bundle already in memory, without triggering a scan."""
    with _LOCK:
        return _BUNDLES.get(dataset)


def find_lead(dataset: str, lead_id: str) -> tuple[DatasetBundle, LeadRecord]:
    """Bundle and lead for an ID, or 404 `lead_not_found`."""
    bundle = get_bundle(dataset)
    record = bundle.by_id.get(lead_id)
    if record is None:
        raise ApiError(404, "lead_not_found", f"Lead '{lead_id}' not found in dataset '{dataset}'.")
    return bundle, record


def _person(bundle: DatasetBundle, name: str, person_id: str) -> dict[str, Any]:
    """Contract `Person` from a ledger name + ID, enriched from the staff directory when it matches."""
    staff = bundle.staff_by_pid.get(person_id.strip()) if person_id else None
    if staff is not None:
        return {
            "person_id": person_id.strip(),
            "employee_id": str(staff.get("Employee no") or ""),
            "name": str(staff.get("Name") or name),
            "title": str(staff.get("Title") or "") or None,
            "department": str(staff.get("Department") or "") or None,
        }
    return {"person_id": person_id.strip() or None, "employee_id": "", "name": name, "title": None, "department": None}


def ledger_actors(bundle: DatasetBundle, record: LeadRecord) -> list[dict[str, Any]]:
    """Most frequent ledger Preparers and Approvers across the lead's entries (metadata only)."""
    actors: list[dict[str, Any]] = []
    for role, name_key, id_key in (("preparer", "preparer", "preparer_id"), ("approver", "approver", "approver_id")):
        counts: dict[tuple[str, str], int] = {}
        for entry in record.entries:
            row = bundle.entry_rows.get(entry)
            if not row or not row[name_key]:
                continue
            key = (str(row[name_key]), str(row[id_key]))
            counts[key] = counts.get(key, 0) + 1
        ranked = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0][0]))[:MAX_ACTORS_PER_ROLE]
        for (name, pid), _count in ranked:
            actors.append({**_person(bundle, name, pid), "ledger_role": role})
    return actors


def _lead_claims(record: LeadRecord, claims: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    """Standing claims citing at least one Entry number of this lead."""
    if not claims:
        return []
    entries = set(record.entries)
    return [c for c in claims if entries.intersection(c.get("transaction_ids") or [])]


def _state(record: LeadRecord, held_count: int, named: dict[str, Any] | None, claims: list[dict[str, Any]]) -> str:
    """Contract lead state, most advanced first."""
    if record.bucket == "lookalike":
        return "lookalike"
    if any(c.get("status") != "withdrawn" for c in claims):
        return "accused"
    if named is not None:
        return "actor_named"
    return "docs_held" if held_count > 0 else "no_docs"


def _summary(
    bundle: DatasetBundle,
    record: LeadRecord,
    index: dict[str, held.HeldEntry],
    claims: list[dict[str, Any]] | None,
) -> dict[str, Any]:
    """Contract `LeadSummary` for one lead."""
    held_count = sum(1 for e in record.entries if e in index and index[e].pull == "held")
    stored = reading_store.current_reading(bundle.dataset, record.lead_id, _held_doc_shas(bundle.dataset, record, index))
    named = stored.get("lead_named_actor") if stored else None
    lead_claims = _lead_claims(record, claims)
    return {
        "lead_id": record.lead_id,
        "title": record.title,
        "typologies": list(record.typologies),
        "entity": dict(record.entity),
        "ledger_actors": ledger_actors(bundle, record),
        "entry_count": len(record.entries),
        "exposure_amount": record.exposure_amount,
        "held_entry_count": held_count,
        "state": _state(record, held_count, named, lead_claims),
        "named_actor": named,
        "cleared_reason": record.cleared_reason,
    }


def _held_doc_shas(dataset: str, record: LeadRecord, index: dict[str, held.HeldEntry]) -> list[str]:
    """Sorted SHA-256s of the lead's held documents (the reading cache key input)."""
    docs = held.documents_for_entries(dataset, index, record.entries)
    return sorted(d["sha256"] for d in docs)


def list_leads(dataset: str) -> dict[str, Any]:
    """`GET /leads` payload, scanner order preserved."""
    bundle = get_bundle(dataset)
    index = held.held_index(dataset)
    claims, _ = cortea.fetch_claims(dataset)
    return {
        "leads": [_summary(bundle, r, index, claims) for r in bundle.leads],
        "lookalikes": [_summary(bundle, r, index, claims) for r in bundle.lookalikes],
    }


def lead_detail(dataset: str, lead_id: str) -> dict[str, Any]:
    """`GET /leads/{lead_id}` payload: summary + signals, entries, held documents, reading, claims."""
    bundle, record = find_lead(dataset, lead_id)
    index = held.held_index(dataset)
    claims, _ = cortea.fetch_claims(dataset)
    summary = _summary(bundle, record, index, claims)
    diagnostic = set(record.diagnostic)
    ordered = sorted(
        record.entries,
        key=lambda e: (e not in diagnostic, str(bundle.entry_rows.get(e, {}).get("posting_date") or ""), e),
    )
    entries: list[dict[str, Any]] = []
    for entry_number in ordered:
        row = bundle.entry_rows.get(entry_number, {})
        cached = index.get(entry_number)
        entries.append(
            {
                "entry_number": entry_number,
                "posting_date": str(row.get("posting_date") or ""),
                "source": str(row.get("source") or ""),
                "document_number": str(row.get("document_number") or ""),
                "memo": str(row.get("memo") or ""),
                "amount": float(row.get("amount") or 0.0),
                "preparer": str(row.get("preparer") or ""),
                "approver": str(row.get("approver") or ""),
                "diagnostic": entry_number in diagnostic,
                "pull": cached.pull if cached else "not_pulled",
                "document_ids": list(cached.document_ids) if cached else [],
            }
        )
    documents = held.documents_for_entries(dataset, index, record.entries)
    stored = reading_store.current_reading(dataset, record.lead_id, sorted(d["sha256"] for d in documents))
    return {
        **summary,
        "signals": [dict(s) for s in record.signals],
        "entries": entries,
        "documents": documents,
        "reading": stored["reading"] if stored else None,
        "claims": _lead_claims(record, claims),
    }


def lead_context(dataset: str, lead_id: str) -> dict[str, Any]:
    """Lead facts the reading prompt and checks need (typologies, entity, actors, ledger rows)."""
    bundle, record = find_lead(dataset, lead_id)
    rows = []
    for entry in record.entries:
        row = bundle.entry_rows.get(entry)
        if row:
            rows.append({"entry_number": entry, **row})
    return {
        "lead_id": record.lead_id,
        "typologies": list(record.typologies),
        "entity": dict(record.entity),
        "ledger_actors": ledger_actors(bundle, record),
        "ledger_rows": rows,
        "entries": list(record.entries),
    }
