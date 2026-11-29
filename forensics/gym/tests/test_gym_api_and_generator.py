"""Tests for synthetic case generation, LocalCorteaAPI OpenAPI compliance, and hold-out guards.

Overview:
    Verifies that generated cases follow the exact Practice ledger and records schema,
    produce distinct fictional companies per seed across all 12 scheme families, enforce
    OpenAPI v0.1.0 metering/idempotency/accusation semantics in `LocalCorteaAPI`,
    keep `truth.json` isolated from the mounted pipeline view, and enforce the hold-out
    seed guard in `run_eval`.

Use Cases:
    - Running `pytest forensics/gym/tests -q` before every commit.
"""

from __future__ import annotations

import csv
import gzip
import json
from pathlib import Path

import httpx
import pytest

from forensics.gym.adapter import mounted_dataset_view, run_scan_only_on_dir
from forensics.gym.config import HOLDOUT_SEEDS, LEDGER_COLUMNS, SCHEME_FAMILIES, TUNING_SEEDS
from forensics.gym.generate_case import generate_case
from forensics.gym.local_api import LocalCorteaAPI
from forensics.gym.run_eval import evaluate_seeds
from forensics.gym.schemes import select_scheme_families
from pbc_ai.cortea_client import CorteaAPIError, CorteaClient


def test_scheme_family_coverage_across_tuning_and_holdout() -> None:
    """Tuning seeds (101-105) and hold-out seeds (901-905) each cover all 12 scheme families."""
    tuning_covered = {fam for s in TUNING_SEEDS for fam in select_scheme_families(s, 8)}
    holdout_covered = {fam for s in HOLDOUT_SEEDS for fam in select_scheme_families(s, 8)}
    assert tuning_covered == set(SCHEME_FAMILIES)
    assert holdout_covered == set(SCHEME_FAMILIES)
    assert len(SCHEME_FAMILIES) >= 10


def test_different_companies_across_seeds(tmp_path: Path) -> None:
    """Different seeds generate distinct fictional companies, staff, vendors, and fiscal years."""
    t1 = generate_case(seed=101, out_dir=tmp_path / "c101", scale=1)
    t2 = generate_case(seed=102, out_dir=tmp_path / "c102", scale=1)

    assert t1["company_name"] != t2["company_name"]
    assert t1["company_code"] != t2["company_code"]
    assert t1["fiscal_year"] != t2["fiscal_year"]
    assert len(t1["culprits"]) == 8
    assert len(t1["lookalikes"]) >= 8

    # Exact 18 columns in ledger.csv.gz
    with gzip.open(tmp_path / "c101" / "ledger.csv.gz", "rt", encoding="utf-8") as gz:
        reader = csv.reader(gz)
        header = next(reader)
        assert tuple(header) == LEDGER_COLUMNS


def test_mounted_view_hides_truth_and_scans_cleanly(tmp_path: Path) -> None:
    """Mounted dataset view exposes ONLY ledger + records (no truth.json) and scans cleanly."""
    case_dir = tmp_path / "c101"
    generate_case(seed=101, out_dir=case_dir, scale=1)

    with mounted_dataset_view(case_dir, dataset_name="practice") as ws:
        assert (ws / "practice" / "ledger.csv.gz").is_file()
        assert (ws / "practice" / "records" / "company" / "staff-directory.csv").is_file()
        assert not (ws / "practice" / "truth.json").exists()
        assert not (ws / "practice" / "pbc_manifest.json.gz").exists()

    bundle = run_scan_only_on_dir(case_dir)
    assert bundle["ledger_rows"] > 10_000
    assert len(bundle["leads"]) >= 8
    assert len(bundle["cleared"]) >= 1


def test_local_api_openapi_metering_idempotency_and_grading(tmp_path: Path) -> None:
    """LocalCorteaAPI matches OpenAPI metering, idempotency replay, document downloads, and grading."""
    case_dir = tmp_path / "c101"
    truth = generate_case(seed=101, out_dir=case_dir, scale=1)
    api = LocalCorteaAPI(case_dir, dataset="practice")

    culprit0 = truth["culprits"][0]
    culprit_tx = culprit0["entry_numbers"][0]
    lookalike0 = truth["lookalikes"][0]
    la_tx = lookalike0["entry_numbers"][0]

    # 1. Unknown transaction returns 422 at 0 units
    status, err = api.post_pbc({"transaction_ids": ["GJ-9999-9999999"]})
    assert status == 422
    assert err["code"] == "UNKNOWN_TRANSACTION"
    assert api.get_usage()["metered_units"] == 0

    # 2. Valid PBC request via real CorteaClient over MockTransport
    with CorteaClient(
        dataset="practice",
        base_url=api.base_url,
        token="test-token",
        cache_root=tmp_path / "pbc_cache",
        client=httpx.Client(transport=api.as_httpx_transport(), base_url=api.base_url),
        load_env=False,
    ) as client:
        res = client.request_pbc([culprit_tx], confirm_live=True, download_documents=True)
        assert res["metered_units_spent"] == 1
        assert len(res["documents"]) >= 2
        doc_ids = [d["document_id"] for d in res["documents"]]
        assert api.get_usage()["metered_units"] == 1
        assert api.get_usage()["bytes_downloaded"] > 0

        # Idempotency replay directly against API charges 0 extra units
        idem_key = CorteaClient.make_idempotency_key("practice", [culprit_tx])
        st_replay, payload_replay = api.post_pbc({"transaction_ids": [culprit_tx]}, idempotency_key=idem_key)
        assert st_replay == 200
        assert payload_replay["usage"]["metered_units"] == 1

        # Re-requesting without same idempotency key charges +1 unit (per OpenAPI)
        st_again, _ = api.post_pbc({"transaction_ids": [culprit_tx]})
        assert st_again == 200
        assert api.get_usage()["metered_units"] == 2

        # Unheld document rejected with 422 DOCUMENTS_NOT_HELD
        with pytest.raises(CorteaAPIError) as exc_info:
            client.submit_accusation(
                {
                    "name": culprit0["person"],
                    "employee_id": culprit0["employee_id"],
                    "transaction_ids": [culprit_tx],
                    "document_ids": ["doc-not-held-00000000"],
                    "reasoning": "X" * 80,
                },
                confirm_submit=True,
            )
        assert exc_info.value.status_code == 422
        assert exc_info.value.code == "DOCUMENTS_NOT_HELD"

        # Correct accusation scores found=1, wrong=0
        acc_ok = client.submit_accusation(
            {
                "name": culprit0["person"],
                "employee_id": culprit0["employee_id"],
                "transaction_ids": [culprit_tx],
                "document_ids": doc_ids[:2],
                "reasoning": f"Documents {doc_ids[0]} prove {culprit0['person']} executed {culprit0['scheme_family']} on {culprit_tx}.",
            },
            confirm_submit=True,
        )
        assert acc_ok["correct"] is True
        assert acc_ok["found"] == 1
        assert acc_ok["wrong"] == 0
        assert acc_ok["entries_matched"] == 1

        # Accusing an innocent look-alike scores correct=False and records fooled_lookalikes
        client.request_pbc([la_tx], confirm_live=True, download_documents=False)
        acc_bad = client.submit_accusation(
            {
                "name": lookalike0["person"],
                "employee_id": lookalike0["employee_id"],
                "transaction_ids": [la_tx],
                "document_ids": doc_ids[:1],
                "reasoning": f"Testing false accusation against innocent lookalike {lookalike0['person']} on entry {la_tx}.",
            },
            confirm_submit=True,
        )
        assert acc_bad["correct"] is False
        assert acc_bad["wrong"] == 1

    score = api.build_case_score(runtime_seconds=1.2)
    assert score["found_culprits"] == 1
    assert score["wrong_accusations"] == 1
    assert score["precision"] == 0.5
    assert len(score["fooled_lookalikes"]) == 1
    assert score["fooled_lookalikes"][0]["family"] == lookalike0["family"]


def test_holdout_guard_refuses_without_final_check(tmp_path: Path) -> None:
    """run_eval refuses to print per-case detail on HOLD-OUT seeds unless --final-check is set."""
    with pytest.raises(PermissionError, match="HOLD-OUT"):
        evaluate_seeds(
            seeds=[901],
            final_check=False,
            gym_root=tmp_path / "gym",
            eval_runs_dir=tmp_path / "runs",
        )
