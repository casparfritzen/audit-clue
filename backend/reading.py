"""Decoupled multimodal reading + nine deterministic checks (CONTRACT.md section 4.8).

Overview:
    The reading costs 0 PBC units and reads only held, cached documents. It reuses the
    S3 reading pipeline in `evals/reading_eval.py` (full-text `<style>`-stripped HTML/CSV,
    raw PDF/JPEG bytes, Gemini structured output with SHA-256 disk cache, backoff and stable
    fallback) and its `evaluate_nine_checks`, then assembles the contract `Reading`.
    Order of sources:
      1. stored reading for the same document SHA set (`cached: true`) unless `force`;
      2. Gemini response already in the SHA-256 model cache;
      3. live Gemini, only when a key is configured and `READING_LIVE_GEMINI` is not false.
    Otherwise it answers `503 reading_unavailable`. It never substitutes a heuristic verdict.

Use cases:
    - The UI auto-calls it after `/pbc/request`; a Gemini `503` retry never re-calls Cortea.
    - `GET /leads/{id}` shows the stored reading and the strict lead-level `named_actor`.
"""

from __future__ import annotations

import hashlib
import json
import logging
from typing import Any

from backend import config, cortea, held, leads, ledger, reading_store
from backend.security import ApiError, safe_resolve

logger = logging.getLogger(__name__)


def _reading_module() -> Any:
    """Lazy import of the shared S3 reading pipeline."""
    from evals import reading_eval

    return reading_eval


def _disclosures_digest(dataset: str) -> str:
    """SHA-256 of `records/disclosures/all.csv` (a reading cache-key input)."""
    path = safe_resolve(config.RAW_DATA_DIR, dataset, "records", "disclosures", "all.csv")
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else ""


def _model_cache_hit(rx: Any, model: str, lead_ctx: dict[str, Any], docs: list[dict[str, Any]]) -> bool:
    """True when `run_gemini_reading` would answer from its SHA-256 disk cache (no API call)."""
    key_src = json.dumps(
        {
            "doc_hashes": sorted(str(d.get("sha256") or "") for d in docs),
            "typologies": sorted(lead_ctx.get("typologies") or []),
            "prompt_version": rx.PROMPT_VERSION,
            "model": model,
        },
        sort_keys=True,
    )
    digest = hashlib.sha256(key_src.encode("utf-8")).hexdigest()[:24]
    return (rx.EVAL_CACHE_DIR / f"{model.replace('/', '_')}_{digest}.json").is_file()


def _draft_reasoning(
    named: dict[str, Any] | None,
    entries: list[str],
    quotes: list[dict[str, Any]],
    checks: list[dict[str, Any]],
    docs: list[dict[str, Any]],
) -> str:
    """Factual template from verified quotes, Entry numbers, document IDs and records paths."""
    doc_ids = [str(d["document_id"]) for d in docs]
    verified = [q for q in quotes if q["verified"] != "not_found" and q["supports"] in {"actor", "scheme"}]
    sources = sorted({str(c["source"]) for c in checks if c.get("source") and str(c["source"]).startswith("records/")})
    lines: list[str] = []
    if named:
        who = f"{named['name']} (employee {named['employee_id']}"
        who += f", {named['title']})" if named.get("title") else ")"
        lines.append(f"{who} is tied to Entry number(s) {', '.join(entries)} by held document(s) {', '.join(doc_ids)}.")
    else:
        lines.append(f"No staff-directory person is resolved from held document(s) {', '.join(doc_ids)} for Entry number(s) {', '.join(entries)}.")
    for quote in verified[:6]:
        lines.append(f'Document {quote["document_id"]}: "{quote["text"]}"')
    if sources:
        lines.append(f"Records checked: {', '.join(sources)}.")
    return "\n".join(lines)[:4000]


def run_reading(dataset: str, lead_id: str, force: bool) -> dict[str, Any]:
    """Build (or replay) the contract `Reading` for one lead and store it."""
    lead_ctx = leads.lead_context(dataset, lead_id)
    index = held.held_index(dataset)
    held_docs = held.documents_for_entries(dataset, index, lead_ctx["entries"])
    if not held_docs:
        raise ApiError(409, "no_documents_held", "Pull at least one Entry with documents before reading.")
    doc_shas = sorted(d["sha256"] for d in held_docs)

    stored = reading_store.current_reading(dataset, lead_id, doc_shas)
    disclosures_sha = _disclosures_digest(dataset)
    if stored and not force and stored.get("disclosures_sha") == disclosures_sha:
        return {**stored["reading"], "cached": True}

    rx = _reading_module()
    model = config.READING_MODEL
    raw_docs = []
    for doc in held_docs:
        path = held.doc_bytes_path(dataset, doc["document_id"])
        if path is None:
            continue
        raw_docs.append(
            {"document_id": doc["document_id"], "filename": doc["filename"], "mime_type": doc["content_type"], "local_path": str(path)}
        )
    if not raw_docs:
        raise ApiError(409, "no_documents_held", "Held document bytes are missing from the cache.")
    docs = rx._prepare_documents(raw_docs)
    cited_entries = [e for e in lead_ctx["entries"] if e in index and index[e].pull == "held"]
    prompt_lead = {**lead_ctx, "ledger_rows": [r for r in lead_ctx["ledger_rows"] if r["entry_number"] in cited_entries]}

    cache_hit = not force and _model_cache_hit(rx, model, prompt_lead, docs)
    if not cache_hit and not config.reading_live_enabled():
        raise ApiError(
            503,
            "reading_unavailable",
            "No cached reading for these documents and live Gemini is not configured on this server.",
        )
    try:
        payload, used_model, _latency, from_cache = rx.run_gemini_reading(model=model, lead=prompt_lead, docs=docs, no_cache=force)
    except Exception as exc:  # noqa: BLE001 - any model failure is an honest 503
        logger.warning("Gemini reading failed for %s/%s: %s", dataset, lead_id, type(exc).__name__)
        raise ApiError(503, "gemini_unavailable", "Gemini did not return a reading. Retry later; no PBC unit is spent.") from exc

    docs_by_id = {d["document_id"]: d for d in docs}
    quotes = []
    for quote in payload.quotes:
        doc = docs_by_id.get(quote.document_id)
        quotes.append(
            {
                "document_id": quote.document_id,
                "text": quote.text,
                "supports": quote.supports,
                "verified": rx.verify_quote_against_doc(quote.text, doc) if doc else "not_found",
            }
        )

    records_dir = safe_resolve(config.RAW_DATA_DIR, dataset, "records")
    records = rx.RecordsIndex.load(records_dir, dataset=dataset, prefer_clickhouse=False)
    claims, _ = cortea.fetch_claims(dataset)
    reversals = ledger.reversal_entries(dataset, cited_entries)
    innocent = bool(payload.is_innocent_or_policy_permitted)
    named, checks = rx.evaluate_nine_checks(
        lead=prompt_lead,
        candidate_name=None if innocent else payload.named_actor_name,
        candidate_employee_id=None if innocent else payload.named_actor_employee_id,
        candidate_person_id=None if innocent else payload.named_actor_person_id,
        documents=docs,
        records=records,
        standing_claims=claims or (),
        reversed_in_ledger=bool(reversals),
    )
    for check in checks:
        if check["code"] == "ALREADY_CLAIMED":
            check["source"] = f"GET /api/{dataset}/accuse"
            if claims is None:
                check.update(status="unknown", detail="Standing claims unavailable (Cortea not reachable from this server).")
        elif check["code"] == "REVERSED_IN_LEDGER":
            check["detail"] = (
                f"Void/reversal entries share a Document number with the cited entries: {', '.join(reversals[:5])}."
                if reversals
                else f"No void/reversal entry shares a Document number with {len(cited_entries)} cited entr(y/ies)."
            )
        elif check["code"] == "DOCS_HELD":
            check["source"] = f"raw_data/pbc_cache/{dataset}/"

    passed = {c["code"] for c in checks if c["status"] == "pass"}
    lead_named = named if named and {"ACTOR_IN_DIRECTORY", "ACTOR_IN_DOCUMENTS"} <= passed else None
    reading = {
        "model": used_model,
        "prompt_version": rx.PROMPT_VERSION,
        "read_at": cortea.now_iso(),
        "cached": bool(from_cache),
        "named_actor": named,
        "quotes": quotes,
        "checks": [
            {"code": c["code"], "status": c["status"], "detail": str(c.get("detail") or ""), "source": c.get("source")}
            for c in checks
        ],
        "draft_reasoning": _draft_reasoning(named, cited_entries, quotes, checks, docs),
    }
    reading_store.save(
        dataset,
        lead_id,
        {"doc_shas": doc_shas, "disclosures_sha": disclosures_sha, "model": model, "reading": reading, "lead_named_actor": lead_named},
    )
    return reading
