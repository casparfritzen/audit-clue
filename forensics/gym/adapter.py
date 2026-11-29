"""Non-invasive adapter wiring the production pipeline to LocalCorteaAPI and gym cases.

Overview:
    Executes the real zero-PBC scanner (`forensics.run_scan.run_zero_pbc_scan`) and
    investigation loop (`pbc_ai.practice_loop.run_practice_loop`) against a generated
    Gym case via a local HTTP transport. Mounts only `ledger.csv.gz` and `records/`
    into the pipeline's temporary dataset view. The local API handles grading.

Use Cases:
    - Running the real `practice_loop` end-to-end against `LocalCorteaAPI` at zero
      live Cortea API cost.
    - Running scan-only comparisons on arbitrary dataset folders (including real Practice).

"""

from __future__ import annotations

import contextlib
import inspect
import os
import shutil
import sys
import tempfile
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from unittest.mock import patch

import httpx

import forensics.detectors as detectors
import forensics.records_parser as records_parser
import forensics.run_scan as run_scan
import forensics.sql_engine as sql_engine
import pbc_ai.practice_loop as practice_loop
from forensics.gym.config import (
    LOCAL_API_BASE_URL,
    PROJECT_ROOT,
    REAL_ENV_FALLBACK_PATH,
)
from forensics.gym.local_api import LocalCorteaAPI
from forensics.gym.metrics import decisive_coverage, detector_metrics, dispositions, observe_detectors, planned_entries, supported_actor
from pbc_ai.config import PracticeLoopConfig, load_practice_config
from pbc_ai.cortea_client import CorteaAPIError, CorteaClient

INTEGRATION_ONE_LINE_CHANGE = (
    "The Gym supplies a local Cortea client using the Practice client_factory seam."
)


def _ensure_gemini_api_key_loaded() -> None:
    """Load GEMINI_API_KEY from project or fallback .env without logging or overwriting."""
    if os.environ.get("GEMINI_API_KEY", "").strip():
        return
    try:
        from dotenv import load_dotenv
    except ImportError:
        return
    for candidate in (PROJECT_ROOT / ".env", REAL_ENV_FALLBACK_PATH):
        if candidate.is_file():
            load_dotenv(candidate, override=False)
            if os.environ.get("GEMINI_API_KEY", "").strip():
                return


@contextlib.contextmanager
def mounted_dataset_view(source_case_dir: Path, dataset_name: str = "practice") -> Iterator[Path]:
    """Mount ONLY `ledger.csv.gz` and `records/` into a temporary RAW_DATA_DIR.

    Ensures `truth.json` and `pbc_manifest.json.gz` are physically absent from the
    directory tree visible to `records_parser`, `sql_engine`, `detectors`, and `practice_loop`.
    """
    src = Path(source_case_dir).resolve()
    ledger_src = src / "ledger.csv.gz"
    records_src = src / "records"
    if not ledger_src.is_file() or not records_src.is_dir():
        raise FileNotFoundError(f"Dataset dir must contain ledger.csv.gz and records/: {src}")

    tmp_root = Path(tempfile.mkdtemp(prefix="audit_clue_gym_ws_"))
    ds_dir = tmp_root / dataset_name
    ds_dir.mkdir(parents=True, exist_ok=True)
    os.symlink(ledger_src, ds_dir / "ledger.csv.gz")
    os.symlink(records_src, ds_dir / "records")

    orig_rp_raw = records_parser.RAW_DATA_DIR
    orig_sql_raw = sql_engine.RAW_DATA_DIR
    orig_scan_raw = run_scan.RAW_DATA_DIR
    orig_records_cache = dict(records_parser._RECORDS_CACHE)
    orig_connection_cache = dict(sql_engine._CONNECTION_CACHE)

    try:
        records_parser.RAW_DATA_DIR = tmp_root
        sql_engine.RAW_DATA_DIR = tmp_root
        run_scan.RAW_DATA_DIR = tmp_root
        records_parser._RECORDS_CACHE.pop(dataset_name, None)
        sql_engine._CONNECTION_CACHE.pop(dataset_name, None)
        yield tmp_root
    finally:
        # Close the temporary ClickHouse session and restore all globals
        tmp_con = sql_engine._CONNECTION_CACHE.pop(dataset_name, None)
        if tmp_con is not None:
            try:
                tmp_con.close()
            except Exception:
                pass
        records_parser.RAW_DATA_DIR = orig_rp_raw
        sql_engine.RAW_DATA_DIR = orig_sql_raw
        run_scan.RAW_DATA_DIR = orig_scan_raw
        records_parser._RECORDS_CACHE.clear()
        records_parser._RECORDS_CACHE.update(orig_records_cache)
        sql_engine._CONNECTION_CACHE.clear()
        sql_engine._CONNECTION_CACHE.update(orig_connection_cache)
        shutil.rmtree(tmp_root, ignore_errors=True)


def run_scan_only_on_dir(source_case_dir: str | Path) -> dict[str, Any]:
    """Run the production zero-PBC scanner (`run_zero_pbc_scan`) on any dataset directory."""
    with mounted_dataset_view(Path(source_case_dir), dataset_name="practice"):
        return run_scan.run_zero_pbc_scan("practice")


def run_practice_loop_on_gym_case(
    *,
    case_dir: str | Path,
    eval_work_dir: str | Path,
    max_leads: int | None = None,
    max_pbc_requests: int = 120,
    max_gemini_calls: int = 200,
    max_wrong_accusations: int = 3,
    use_gemini_text: bool = False,
    reuse_verdicts_cache: bool = False,
    verbose: bool = True,
    mode: str = "full",
    document_cap: int | None = None,
    track_metrics: bool = True,
    api: LocalCorteaAPI | None = None,
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    """Run the full production `practice_loop` pipeline end-to-end against `LocalCorteaAPI`.

    Args:
        case_dir: Path to generated gym case containing `ledger.csv.gz`, `records/`,
            `truth.json`, and `pbc_manifest.json.gz`.
        eval_work_dir: Isolated output directory for this eval run's PBC cache,
            verdict cache, leads JSON, and loop state.
        max_leads: Optional cap on leads processed per case.
        max_pbc_requests: PBC request cap passed into `PracticeLoopConfig`.
        max_gemini_calls: Gemini call cap passed into `PracticeLoopConfig`.
        max_wrong_accusations: Stop threshold (3 in Practice, 0 for an unrestricted evaluation).
        use_gemini_text: Whether `LocalCorteaAPI` paraphrases correspondence via Gemini.
        reuse_verdicts_cache: Keep existing verdict cache under `eval_work_dir` if True.
        verbose: Print pipeline progress.
        mode: Use the full investigator or the deterministic document reader.
        api: Optional compatible API for an external grader.

    Returns:
        `(case_score, scan_bundle, loop_state)` tuple.
    """
    if mode == "full":
        _ensure_gemini_api_key_loaded()

    case_path = Path(case_dir).resolve()
    work_path = Path(eval_work_dir).resolve()
    if not reuse_verdicts_cache and work_path.exists():
        shutil.rmtree(work_path, ignore_errors=True)
    work_path.mkdir(parents=True, exist_ok=True)

    pbc_cache_root = work_path / "pbc_cache"
    pbc_cache_dir = pbc_cache_root / "practice"
    # Always start fresh on PBC entry cache and loop state so metering & accusations are exact!
    for sub in ("entries", "documents"):
        sub_p = pbc_cache_dir / sub
        if sub_p.exists():
            shutil.rmtree(sub_p, ignore_errors=True)
    loop_state_path = pbc_cache_dir / "practice_loop_state.json"
    if loop_state_path.exists():
        loop_state_path.unlink()

    local_api = api or LocalCorteaAPI(
        case_path,
        dataset="practice",
        base_url=LOCAL_API_BASE_URL,
        use_gemini_text=use_gemini_text,
    )
    # Read only public metadata for the live loop's stopping target.
    public = case_path / "case.json"
    if public.is_file():
        from forensics.gym.case_loader import read_json
        case_metadata = read_json(public)
        planted_count = case_metadata.get("planted_culprits", case_metadata.get("num_culprits", 0))
    else:
        planted_count = 0
    has_factory = "client_factory" in inspect.signature(practice_loop.run_practice_loop).parameters
    gate_attempts: dict[str, dict[str, Any]] = {}
    original_gate = practice_loop.evaluate_accusation_gate

    def observe_gate(**kwargs):
        """Record the actual proposed actor for blocked-attempt scoring."""
        result = original_gate(**kwargs)
        if not result.allowed:
            gate_attempts[kwargs["lead"]["lead_id"]] = {
                "name": kwargs["candidate_name"],
                "employee_id": kwargs["candidate_employee_id"],
                "person_id": kwargs["candidate_person_id"],
            }
        return result

    t0 = time.perf_counter()
    with mounted_dataset_view(case_path, dataset_name="practice") as tmp_root:
        with observe_detectors(detectors) if document_cap is not None else contextlib.nullcontext({}) as observed:
            scan_bundle = run_scan.run_zero_pbc_scan("practice")
        leads_path = work_path / "practice_leads.json"
        shutil.copy2(tmp_root / "practice_leads.json", leads_path)

        defaults = load_practice_config()
        cfg = PracticeLoopConfig(
            dataset="practice",
            base_url=LOCAL_API_BASE_URL,
            culprit_count=planted_count or sys.maxsize,
            max_pbc_requests=max_pbc_requests,
            max_gemini_calls=max_gemini_calls,
            max_wrong_accusations=max_wrong_accusations or (0 if has_factory else sys.maxsize),
            gemini_primary_model=defaults.gemini_primary_model,
            gemini_fallback_model=defaults.gemini_fallback_model,
            leads_path=leads_path,
            pbc_cache_dir=pbc_cache_dir,
            verdicts_cache_dir=pbc_cache_dir / "verdicts",
            loop_state_path=loop_state_path,
            gemini_counter_path=pbc_cache_dir / "gemini_practice_counter.json",
            genai_log_path=pbc_cache_dir / "genai_audit.jsonl",
            scorecard_path=work_path / "scorecard.json",
        )

        planned = planned_entries(scan_bundle["leads"], practice_loop._pick_initial_entries, cfg.max_batch_size)
        examined_entries: set[str] = set()
        def remaining():
            """Read exact paid units from the local service."""
            return document_cap - int(local_api.get_usage()["metered_units"])
        actual_post = local_api.post_pbc

        def metered_post(body, **kwargs):
            """Enforce the transport-level unit cap and retain granted entry provenance."""
            entries = body.get("transaction_ids") or []
            if len(entries) > remaining():
                return 409, {"code": "DOCUMENT_UNIT_CAP", "message": "Operational limit reached: document-unit cap.", "retryable": False}
            status, response = actual_post(body, **kwargs)
            if status == 200:
                examined_entries.update(entries)
            return status, response

        def budgeted_picker(picker):
            """Trim a planned batch to the remaining paid slots before the client calls it."""
            def pick(*args, **kwargs):
                """Leave a full-cap request to the transport so it stops the Practice loop."""
                entries = picker(*args, **kwargs)
                return entries[:max(1, remaining())]
            return pick

        # Injection seam: bind practice_loop.CorteaClient to LocalCorteaAPI's MockTransport
        orig_cortea_cls = practice_loop.CorteaClient

        def _local_cortea_factory(*args: Any, **kwargs: Any) -> CorteaClient:
            """Route the production HTTP client to the local API."""
            kwargs["base_url"] = LOCAL_API_BASE_URL
            kwargs["token"] = "gym-local-token"
            kwargs["load_env"] = False
            kwargs["max_requests_per_minute"] = 10_000
            kwargs["client"] = httpx.Client(
                transport=local_api.as_httpx_transport(),
                base_url=LOCAL_API_BASE_URL,
            )
            client = orig_cortea_cls(*args, **kwargs)
            if document_cap is not None:
                request = client.request_pbc

                def capped_request(*args, **kwargs):
                    """Stop at the cap before attempting a new PBC request."""
                    if remaining() == 0:
                        raise CorteaAPIError(status_code=409, code="DOCUMENT_UNIT_CAP",
                                             message="Operational limit reached: document-unit cap.")
                    return request(*args, **kwargs)

                client.request_pbc = capped_request
            return client

        with contextlib.ExitStack() as stack:
            options = {"client_factory": _local_cortea_factory} if has_factory else {}
            if not has_factory:
                stack.enter_context(patch.object(practice_loop, "CorteaClient", _local_cortea_factory))
            stack.enter_context(patch.object(practice_loop, "evaluate_accusation_gate", observe_gate))
            if document_cap is not None:
                stack.enter_context(patch.object(local_api, "post_pbc", metered_post))
                for name in ("_pick_initial_entries", "_pick_followup_entries"):
                    stack.enter_context(patch.object(practice_loop, name, budgeted_picker(getattr(practice_loop, name))))
            if mode == "fast":
                from forensics.gym.fast import FastInvestigator
                stack.enter_context(patch.object(practice_loop, "PracticeGeminiInvestigator", FastInvestigator))
            else:
                from forensics.gym.throttle import throttled_gemini
                stack.enter_context(throttled_gemini())
            loop_state = practice_loop.run_practice_loop(
                config=cfg, max_leads=max_leads, dry_run=False, verbose=verbose, **options,
            )

    elapsed = time.perf_counter() - t0
    score = local_api.build_case_score(runtime_seconds=elapsed)
    score["gate_blocks"] = local_api.score_gate_blocks(gate_attempts, loop_state)
    if document_cap is not None and track_metrics and "planted_culprits" in score:
        culprits = local_api.truth["culprits"]
        proof = 0
        for accusation in score["accusations"]:
            supported = supported_actor(accusation, local_api._granted_docs)
            accusation["actor_proof_supported"] = supported
            proof += supported
        total = len(score["accusations"])
        counts = dispositions(culprits, examined_entries, loop_state["outcomes_by_lead"],
                              score["accusations"], remaining() == 0)
        score.update(
            recall_at_cap=score["recall"], document_cap=document_cap,
            **counts, wrongly_cleared_rate=counts["wrongly_cleared"] / counts["examined"] if counts["examined"] else None,
            decisive_covered=decisive_coverage(culprits, planned, local_api._get_entry_docs),
            detectors=detector_metrics(scan_bundle, observed), proof_supported=proof, proof_claims=total,
            proof_unsupported=total-proof, proof_quality=proof/total if total else "no claims",
        )
        score["decisive_entry_coverage"] = score["decisive_covered"] / len(culprits) if culprits else None
    score["scan_leads_count"] = len(scan_bundle.get("leads") or [])
    score["scan_cleared_count"] = len(scan_bundle.get("cleared") or [])
    score["scan_runtime_seconds"] = scan_bundle.get("runtime_seconds")
    score["blocked_reason"] = loop_state.get("blocked_reason")
    score["gemini_calls_used"] = loop_state.get("gemini_calls_used", 0)
    return score, scan_bundle, loop_state
