"""Opt-in Stage A (ClickHouse scheme miner) leads for the Final `scan` stage.

Overview:
    `final_run.run_scan_stage` builds leads from the DuckDB detectors and the
    corporate-records reconcilers. This module adds the ClickHouse Stage A
    miner (`evals.scheme_miner.mine_schemes_clickhouse`) as a second lead
    source, behind an opt-in flag (`scan --stage-a` or `AUDIT_CLUE_STAGE_A=1`).

    Steps:
      1. Check that ClickHouse holds the dataset and that its row count matches
         the local ledger the scan just read (a stale ingest names different
         Entry numbers).
      2. Run the miner with a wall-clock timeout, then convert its portfolio with
         `convert_candidates_to_scan_bundle`.
      3. Map each Stage A lead to the lead dict that `plan` / `investigate` read
         (`diagnostic_transaction_ids`, `all_transaction_ids`, `recommended_pbc`,
         actor fields, ranking fields).
      4. Dedupe by Entry number: when an existing detector/reconciler lead
         already names every diagnostic entry of a Stage A lead, promote that
         existing lead into the Stage A slot instead of adding a duplicate.
      5. Interleave 1:1 by rank (Stage A #1, existing #1, Stage A #2, ...), so
         Stage A's top leads take early planned entries. Ranks are rewritten.

    Any failure (no credentials, network error, dataset not ingested, row-count
    mismatch, timeout, miner exception) prints one `[STAGE-A]` line and returns
    the existing leads unchanged. Stage A never stops the Final scan.

Use Cases:
    - Final day: `python -m pbc_ai.final_run scan --dataset final --stage-a`
      after `evals/clickhouse_ingest.py --dataset final` has loaded the ledger.
    - Zero-unit rehearsals: compare `plan.json` entry order with and without
      Stage A against `audit_clue.truth` for Practice or tuning Gym datasets.
"""

from __future__ import annotations

import logging
import math
import os
import threading
import time
from pathlib import Path
from typing import Any, Callable, Sequence

logger = logging.getLogger(__name__)

# Configuration for this module (env-overridable; kept here to avoid touching shared config).
STAGE_A_ENV = "AUDIT_CLUE_STAGE_A"
STAGE_A_TIMEOUT_ENV = "AUDIT_CLUE_STAGE_A_TIMEOUT_SECONDS"
DEFAULT_STAGE_A_TIMEOUT_SECONDS = 300.0
MIN_STAGE_A_TIMEOUT_SECONDS = 5.0
MAX_STAGE_A_TIMEOUT_SECONDS = 1800.0
STAGE_A_SOURCE = "stage_a_clickhouse"
_TRUTHY = {"1", "true", "yes", "on"}

# Miner families whose evidence on its own is approving or overriding a control. They map to the
# canonical typologies in `pbc_ai.config.FINAL_APPROVAL_ONLY_TYPOLOGIES` so the shortlist's
# bystander warning (`final_run._approval_only_warning`) still fires for Stage A candidates.
# Every other family keeps its miner code as its typology.
STAGE_A_TYPOLOGY_MAP: dict[str, str] = {
    "F11_undelegated_sod": "sod_self_approval",
    "F19_capex_approval_exception": "authority_limit_breach",
    "F16_goods_nonpo_rush_override": "authority_bypass",
}

# Shown to the model and the reviewer on every Stage A lead. It names no person on purpose:
# `accusation_gate._is_routine_clerk` treats a candidate named in this field as a routine clerk,
# and `gemini_verifier` reads a capitalised "Preparer <Name>" from it.
STAGE_A_LEDGER_NAMES_CAUTION = (
    "Stage A lead from ledger statistics only. Any person named in its title, entity or rationale "
    "comes from ledger preparer/approver fields, which show who keyed or approved an entry, not who "
    "committed fraud. Name an actor only from held documents."
)

MinerFn = Callable[[str, str | None], dict[str, Any]]
ClientFactory = Callable[[], Any]
KnownEntriesFn = Callable[[Sequence[str]], set[str]]


def stage_a_enabled(flag: bool = False) -> bool:
    """Return True when the CLI flag is set or `AUDIT_CLUE_STAGE_A` is truthy."""
    if flag:
        return True
    return os.environ.get(STAGE_A_ENV, "").strip().lower() in _TRUTHY


def resolve_stage_a_dataset(cfg: Any) -> str:
    """Return the ClickHouse `dataset` partition for this run: the local case folder name, else cfg.dataset.

    There is deliberately no env override: a value left in `.env` could point the Final scan at
    another ingested dataset."""
    local_case = getattr(cfg, "local_case_dir", None)
    if local_case is not None:
        return Path(local_case).name
    return str(getattr(cfg, "dataset", "") or "")


def _timeout_seconds() -> float:
    """Read the miner wall-clock timeout from env, clamped to [5, 1800] s; bad or non-finite input uses 300 s."""
    raw = os.environ.get(STAGE_A_TIMEOUT_ENV, "").strip()
    try:
        value = float(raw) if raw else DEFAULT_STAGE_A_TIMEOUT_SECONDS
    except ValueError:
        value = DEFAULT_STAGE_A_TIMEOUT_SECONDS
    if not math.isfinite(value) or value <= 0:
        value = DEFAULT_STAGE_A_TIMEOUT_SECONDS
    return min(max(value, MIN_STAGE_A_TIMEOUT_SECONDS), MAX_STAGE_A_TIMEOUT_SECONDS)


def _default_client_factory() -> Any:
    """Create the shared ClickHouse client lazily so a missing driver cannot break `final_run` import."""
    from evals.clickhouse_ingest import get_clickhouse_client

    return get_clickhouse_client()


def _default_miner(dataset: str, db: str | None) -> dict[str, Any]:
    """Run the ClickHouse Stage A miner (imported lazily)."""
    from evals.scheme_miner import mine_schemes_clickhouse

    return mine_schemes_clickhouse(dataset, db=db)


def _database_name() -> str:
    """Return the validated ClickHouse database name from env or the ingest default."""
    from evals.clickhouse_ingest import DEFAULT_DATABASE, validate_sql_identifier

    return validate_sql_identifier(
        (os.environ.get("CLICKHOUSE_DATABASE") or DEFAULT_DATABASE).strip(), "database"
    )


def local_entry_numbers(dataset_key: str, entry_numbers: Sequence[str]) -> set[str]:
    """Return which of `entry_numbers` exist in the local DuckDB ledger the detectors just scanned."""
    from forensics.sql_engine import get_duckdb_connection

    wanted = [str(e) for e in entry_numbers if str(e).strip()]
    if not wanted:
        return set()
    cur = get_duckdb_connection(dataset_key).cursor()
    try:
        cur.execute(
            'SELECT DISTINCT "Entry number" FROM ledger WHERE "Entry number" IN (SELECT unnest(?::VARCHAR[]))',
            [wanted],
        )
        return {str(row[0]) for row in cur.fetchall()}
    finally:
        cur.close()


def _clickhouse_row_count(client: Any, database: str, dataset: str) -> int:
    """Count ledger rows for `dataset` with one parameterized read-only query."""
    rows = client.query(
        f"SELECT count() FROM {database}.ledger WHERE dataset = {{ds:String}}",
        parameters={"ds": dataset},
    ).result_rows
    return int(rows[0][0]) if rows and rows[0] else 0


def _run_with_timeout(fn: Callable[[], dict[str, Any]], timeout_s: float) -> dict[str, Any]:
    """Run `fn` on a daemon thread; raise TimeoutError if it does not finish in `timeout_s`."""
    box: dict[str, Any] = {}

    def _target() -> None:
        try:
            box["result"] = fn()
        except BaseException as exc:  # noqa: BLE001 - surfaced on the caller thread as an ordinary error
            box["error"] = exc

    worker = threading.Thread(target=_target, name="stage-a-miner", daemon=True)
    worker.start()
    worker.join(timeout_s)
    if worker.is_alive():
        raise TimeoutError(f"Stage A miner exceeded {timeout_s:.0f}s")
    if "error" in box:
        err = box["error"]
        if isinstance(err, Exception):
            raise err
        # SystemExit / KeyboardInterrupt from the miner must not stop the Final scan.
        raise RuntimeError(f"Stage A miner raised {type(err).__name__}") from err
    return box["result"]


def map_stage_a_lead(scan_lead: dict[str, Any], candidate: dict[str, Any] | None) -> dict[str, Any]:
    """Map one `convert_candidates_to_scan_bundle` lead to the dict shape `plan` / `investigate` read."""
    cand = candidate or {}
    diag = [str(x).strip() for x in (scan_lead.get("diagnostic_transaction_ids") or []) if str(x).strip()]
    all_tx = [str(x).strip() for x in (scan_lead.get("transaction_ids") or []) if str(x).strip()]
    all_tx = list(dict.fromkeys([*diag, *all_tx]))
    signal = float(cand.get("signal_strength") or 0.0)
    family = str((scan_lead.get("typologies") or ["unknown"])[0])
    typology = STAGE_A_TYPOLOGY_MAP.get(family, family)
    expected_docs = list(scan_lead.get("expected_proving_docs") or [])
    recommended = None
    if diag:
        recommended = {
            "entry_number": diag[0],
            "document": expected_docs[0] if expected_docs else "",
            "reason": str(cand.get("rationale") or scan_lead.get("title") or ""),
            "expected_documents": expected_docs,
        }
    return {
        "lead_id": str(scan_lead.get("lead_id") or ""),
        "source": STAGE_A_SOURCE,
        "stage_a_rank": int(scan_lead.get("rank") or 0),
        "title": str(scan_lead.get("title") or ""),
        "typologies": [typology],
        "stage_a_family": family,
        "entity_name": str(scan_lead.get("entity_name") or ""),
        "entity_id": None,
        # CONTRACT §1: no actor fields before PBC documents are read. Titles may still carry
        # ledger names, so every Stage A lead carries the no-name caution below.
        "ap_clerk_trap_warning": STAGE_A_LEDGER_NAMES_CAUTION,
        "primary_person": None,
        "related_people": [],
        "candidate_actors": [],
        "exposure_amount": float(scan_lead.get("exposure_amount") or 0.0),
        "distinct_entry_count": int(scan_lead.get("distinct_entry_count") or len(all_tx)),
        "diagnostic_transaction_ids": diag,
        "all_transaction_ids": all_tx,
        "recommended_pbc": recommended,
        "evidence_by_entry": {},
        "signals": list(scan_lead.get("signals") or []),
        "evoi_score": round(signal, 1),
        "risk_score": round(signal, 1),
        "status": "suspect",
    }


def build_stage_a_leads(mined: dict[str, Any]) -> list[dict[str, Any]]:
    """Convert miner output to mapped leads in miner portfolio order (drops leads with no entries)."""
    from evals.scheme_miner import convert_candidates_to_scan_bundle

    bundle = convert_candidates_to_scan_bundle(mined)
    by_id = {str(c.get("lead_id")): c for c in (mined.get("portfolio") or [])}
    leads = [map_stage_a_lead(lead, by_id.get(str(lead.get("lead_id")))) for lead in bundle.get("leads") or []]
    return [lead for lead in leads if lead["diagnostic_transaction_ids"] or lead["all_transaction_ids"]]


def merge_stage_a_leads(
    existing: Sequence[dict[str, Any]],
    stage_a: Sequence[dict[str, Any]],
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """Dedupe Stage A leads against existing leads by Entry number, interleave 1:1, and re-rank.

    A Stage A lead whose diagnostic entries all sit in one existing lead's diagnostic
    entries is not added; that existing lead is promoted to the Stage A slot (it keeps
    its earlier position if it already ranks higher). Returns (leads, counts).
    """
    base = [dict(item) for item in existing]
    entry_owner: dict[str, int] = {}
    for idx, lead in enumerate(base):
        for tx in lead.get("diagnostic_transaction_ids") or []:
            entry_owner.setdefault(str(tx).strip(), idx)

    seen_ids = {str(lead.get("lead_id") or "") for lead in base}
    stage_queue: list[tuple[str, Any]] = []
    promoted: set[int] = set()
    added = corroborated = skipped = 0
    for sa in stage_a:
        diag = [str(tx).strip() for tx in (sa.get("diagnostic_transaction_ids") or []) if str(tx).strip()]
        owners = {entry_owner[tx] for tx in diag if tx in entry_owner}
        # Corroborate only when ONE existing lead holds every diagnostic entry; a Stage A lead that
        # spans several existing leads links them and is added as its own lead.
        fully_covered = bool(diag) and all(tx in entry_owner for tx in diag) and len(owners) == 1
        if fully_covered:
            owner_idx = min(owners)
            if owner_idx not in promoted:
                promoted.add(owner_idx)
                base[owner_idx]["stage_a_corroborated_by"] = sa.get("lead_id")
                stage_queue.append(("existing", owner_idx))
                corroborated += 1
            else:
                skipped += 1
            continue
        lead = dict(sa)
        lead_id = str(lead.get("lead_id") or "")
        if lead_id in seen_ids:
            base_id, n = f"{lead_id}-sa", 1
            lead_id = base_id
            while lead_id in seen_ids:
                n += 1
                lead_id = f"{base_id}{n}"
            lead["lead_id"] = lead_id
        seen_ids.add(lead_id)
        stage_queue.append(("stage_a", lead))
        added += 1

    existing_queue: list[tuple[str, Any]] = [("existing", idx) for idx in range(len(base))]
    out: list[dict[str, Any]] = []
    emitted: set[int] = set()

    def _emit(item: tuple[str, Any]) -> None:
        kind, value = item
        if kind == "existing":
            if value in emitted:
                return
            emitted.add(value)
            out.append(base[value])
        else:
            out.append(value)

    for pos in range(max(len(stage_queue), len(existing_queue))):
        if pos < len(stage_queue):
            _emit(stage_queue[pos])
        if pos < len(existing_queue):
            _emit(existing_queue[pos])

    for rank, lead in enumerate(out, start=1):
        lead["rank"] = rank
        if not lead.get("lead_id"):
            lead["lead_id"] = f"lead-{rank:03d}"
    counts = {
        "stage_a_leads": len(stage_a),
        "added": added,
        "corroborated_existing": corroborated,
        "skipped_duplicate": skipped,
    }
    return out, counts


def apply_stage_a_leads(
    cfg: Any,
    existing: Sequence[dict[str, Any]],
    *,
    ledger_rows: int = 0,
    verbose: bool = True,
    miner: MinerFn | None = None,
    client_factory: ClientFactory | None = None,
    timeout_s: float | None = None,
    known_entries: KnownEntriesFn | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Add Stage A leads to `existing`; on any failure print one warning and return `existing` unchanged.

    `ledger_rows` is the local ledger row count from the detector scan; a value that differs
    from ClickHouse's count (or is unknown, 0) disables Stage A for this run. `known_entries`
    returns which Entry numbers exist in the local ledger; Stage A leads whose diagnostic entries
    are not all local are dropped, so a stale or foreign ClickHouse partition cannot name them.
    Client set-up, the row-count check and the miner all run inside one wall-clock timeout.
    """
    t0 = time.perf_counter()
    dataset = resolve_stage_a_dataset(cfg)
    info: dict[str, Any] = {"enabled": True, "dataset": dataset, "status": "fallback"}
    logger.info("apply_stage_a_leads dataset=%s ledger_rows=%s existing=%d", dataset, ledger_rows, len(existing))

    def _mine() -> dict[str, Any]:
        """Connect, verify the ClickHouse partition matches the local ledger, then run the miner."""
        database = _database_name()
        client = (client_factory or _default_client_factory)()
        try:
            ch_rows = _clickhouse_row_count(client, database, dataset)
        finally:
            close = getattr(client, "close", None)
            if callable(close):
                close()
        info["clickhouse_rows"] = ch_rows
        if ch_rows <= 0:
            raise LookupError(f"dataset '{dataset}' is not ingested in ClickHouse ({database}.ledger)")
        if ch_rows != int(ledger_rows or 0):
            raise LookupError(
                f"ClickHouse has {ch_rows:,} rows for '{dataset}' but the local ledger has {int(ledger_rows or 0):,}; "
                "re-run evals/clickhouse_ingest.py"
            )
        return (miner or _default_miner)(dataset, database)

    try:
        if not dataset:
            raise ValueError("no ClickHouse dataset id resolved")
        mined = _run_with_timeout(_mine, timeout_s or _timeout_seconds())
        stage_a = build_stage_a_leads(mined)
        dropped = 0
        if known_entries is not None:
            wanted = sorted({tx for lead in stage_a for tx in lead["diagnostic_transaction_ids"]})
            local = known_entries(wanted) if wanted else set()
            kept = [lead for lead in stage_a if set(lead["diagnostic_transaction_ids"]) <= local]
            dropped = len(stage_a) - len(kept)
            if stage_a and not kept:
                raise LookupError(f"none of {len(stage_a)} Stage A leads cite Entry numbers in the local ledger")
            stage_a = kept
        merged, counts = merge_stage_a_leads(existing, stage_a)
        counts["dropped_unknown_entries"] = dropped
    except Exception as exc:  # noqa: BLE001 - Stage A must never stop the Final scan
        info["reason"] = f"{type(exc).__name__}: {exc}"
        info["seconds"] = round(time.perf_counter() - t0, 3)
        logger.warning("Stage A fallback: %s", info["reason"])
        print(f"[STAGE-A] WARNING: fallback to detector-only leads; Stage A requested but NOT applied ({info['reason']})")
        return [dict(item) for item in existing], info

    info.update(counts)
    info["status"] = "ok"
    info["seconds"] = round(time.perf_counter() - t0, 3)
    if verbose:
        print(
            f"[STAGE-A] dataset={dataset} stage_a_leads={counts['stage_a_leads']} added={counts['added']} "
            f"corroborated={counts['corroborated_existing']} total={len(merged)} in {info['seconds']:.3f}s"
        )
    return merged, info
