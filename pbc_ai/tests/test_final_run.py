"""Unit tests for `pbc_ai.final_run` safety rails, budget caps, deduplication, and resumption.

Overview:
    Exercises all Final-day safety invariants using an in-memory `FakeCorteaClient` and
    synthetic `GYM_CONTRACT.md` fixtures without making any network or `/api/final/` calls.
"""

from __future__ import annotations

import csv
import gzip
import hashlib
import json
import os
import zipfile
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from pbc_ai.config import load_final_config
from pbc_ai.cortea_client import _atomic_write_bytes, _atomic_write_json
from pbc_ai.final_run import (
    EXPECTED_LEDGER_COLUMNS,
    FinalSafetyError,
    LocalGymCaseClient,
    _relevant_delegations,
    main,
    run_download_stage,
    run_investigate_stage,
    run_plan_stage,
    run_scan_stage,
    run_shortlist_stage,
    run_status_stage,
    run_submit_stage,
    run_withdraw_stage,
)
from pbc_ai.practice_loop import StaffAndPolicyIndex
from forensics.records_parser import load_records


def test_delegations_filter_date_scope_and_entry_participant_before_cap(tmp_path: Path) -> None:
    """Late matching register rows survive unrelated, expired, and out-of-scope rows."""
    register = tmp_path / "records" / "delegations" / "all.csv"
    register.parent.mkdir(parents=True)
    with register.open("w", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerows([["Record", "Delegation register"], [], ["From", "To", "Valid from", "Valid to", "Scope"]])
        for i in range(1, 301):
            if i == 23:
                recipient, start, end, scope = "Alice Example (p-00001)", "2025-01-29", "2025-01-31", "period-end close"
            elif i == 254:
                recipient, start, end, scope = "Bob Example (p-00002)", "2025-11-25", "2025-11-28", "period-end close"
            elif i % 3 == 0:
                recipient, start, end, scope = "Alice Example (p-00001)", "2024-01-01", "2024-12-31", "period-end close"
            elif i % 3 == 1:
                recipient, start, end, scope = "Bob Example (p-00002)", "2025-01-01", "2025-12-31", "payroll approval"
            else:
                recipient, start, end, scope = f"Other Delegate (p-{i+300:05d})", "2025-01-01", "2025-12-31", "period-end close"
            writer.writerow(["Common Grantor (p-00003)", recipient, start, end, scope])

    staff_index = StaffAndPolicyIndex(load_records(str(tmp_path)))
    assert len(staff_index.delegations) == 300
    common = {"Preparer ID": "p-00003", "Source": "General", "Memo": "Close accrual"}
    rows = [
        {**common, "Entry number": "GJ-2095-1", "Posting date": "01/29/2025", "Approver ID": "p-00001"},
        {**common, "Entry number": "GJ-2095-2", "Posting date": "2025-11-28", "Approver ID": "p-00002"},
        {**common, "Entry number": "GJ-2095-3", "Posting date": "2025-11-28", "Approver ID": "p-00002",
         "Source": "Cash Disbursements", "Memo": "Wire payment to supplier"},
    ]
    matches = _relevant_delegations(staff_index, rows, [])
    assert [(row["To"], row["matching_entry_numbers"]) for row in matches] == [
        ("Alice Example (p-00001)", ["GJ-2095-1"]),
        ("Bob Example (p-00002)", ["GJ-2095-2"]),
    ]


@pytest.fixture(autouse=True)
def _enable_accusation_gate_for_test_writes(monkeypatch: pytest.MonkeyPatch) -> None:
    """Opt in explicitly for tests exercising mock accusation writes."""
    monkeypatch.setenv("ALLOW_SUBMIT_ACCUSATION", "true")


class FakeCorteaClient:
    """Deterministic fake Cortea client recording all PBC, accusation, and withdrawal calls."""

    def __init__(
        self,
        cache_dir: Path,
        bundles: dict[str, list[tuple[str, str, str]]],
        *,
        on_after_pbc: Any = None,
    ) -> None:
        self.cache_dir = cache_dir
        self.entries_dir = cache_dir / "entries"
        self.documents_dir = cache_dir / "documents"
        self.entries_dir.mkdir(parents=True, exist_ok=True)
        self.documents_dir.mkdir(parents=True, exist_ok=True)
        self._bundles = bundles
        self._on_after_pbc = on_after_pbc

        self.pbc_calls: list[list[str]] = []
        self.accuse_calls: list[dict[str, Any]] = []
        self.withdraw_calls: list[str] = []
        self.units_charged = 0
        self._standing: list[dict[str, Any]] = []

    def close(self) -> None:
        pass

    def get_usage(self) -> dict[str, Any]:
        return {
            "requests": len(self.pbc_calls),
            "unique_transaction_ids": len({t for batch in self.pbc_calls for t in batch}),
            "source_requests": 0,
            "bytes_downloaded": 1024,
            "transaction_units": self.units_charged,
            "question_documents": 0,
            "metered_units": self.units_charged,
        }

    def get_cached_entry(self, transaction_id: str) -> dict[str, Any] | None:
        p = self.entries_dir / f"{transaction_id}.json"
        if not p.is_file():
            return None
        return json.loads(p.read_text(encoding="utf-8"))

    def get_document(self, document_id: str, *, force_refresh: bool = False) -> dict[str, Any]:
        del force_refresh
        meta = json.loads((self.documents_dir / f"{document_id}.meta.json").read_text(encoding="utf-8"))
        return {**meta, "local_path": str(self.documents_dir / f"{document_id}.bin"), "from_cache": True}

    def request_pbc(
        self,
        transaction_ids: list[str],
        confirm_live: bool = False,
        *,
        chunk_size: int | None = None,
        download_documents: bool = False,
    ) -> dict[str, Any]:
        del confirm_live, chunk_size, download_documents
        ids = [str(t) for t in transaction_ids]
        self.pbc_calls.append(ids)

        collected_docs: list[dict[str, Any]] = []
        spent = 0
        for tx_id in ids:
            files = self._bundles.get(tx_id, [])
            entry_docs: list[dict[str, Any]] = []
            for idx, (fname, mime, text) in enumerate(files, start=1):
                raw = text.encode("utf-8")
                sha = hashlib.sha256(raw).hexdigest()
                did = f"doc-{tx_id}-{idx}"
                bin_p = self.documents_dir / f"{did}.bin"
                _atomic_write_bytes(bin_p, raw)
                meta = {
                    "document_id": did,
                    "transaction_id": tx_id,
                    "transaction_ids": [tx_id],
                    "filename": fname,
                    "mime_type": mime,
                    "content_type": mime,
                    "bytes": len(raw),
                    "sha256": sha,
                    "local_path": str(bin_p),
                    "extracted_text": text,
                }
                _atomic_write_json(self.documents_dir / f"{did}.meta.json", meta)
                entry_docs.append(meta)
                collected_docs.append(meta)

            _atomic_write_json(
                self.entries_dir / f"{tx_id}.json",
                {
                    "dataset": "final",
                    "transaction_id": tx_id,
                    "status": "ready" if entry_docs else "no_evidence",
                    "documents": entry_docs,
                    "unavailable": [],
                },
            )
            if entry_docs:
                spent += 1
                self.units_charged += 1

        if self._on_after_pbc is not None:
            self._on_after_pbc(self)

        return {
            "documents": collected_docs,
            "unavailable": [],
            "usage": self.get_usage(),
            "metered_units_spent": spent,
            "from_cache": False,
        }

    def list_accusations(self) -> list[dict[str, Any]]:
        return [a for a in self._standing if not a.get("withdrawn")]

    def submit_accusation(self, payload: dict[str, Any], confirm_submit: bool = False) -> dict[str, Any]:
        assert confirm_submit is True
        self.accuse_calls.append(payload)
        acc_id = f"acc-{len(self.accuse_calls):03d}"
        rec = {
            "accusation_id": acc_id,
            "name": payload["name"],
            "employee_id": payload.get("employee_id"),
            "transaction_ids": payload["transaction_ids"],
            "correct": None,
            "withdrawn": False,
        }
        self._standing.append(rec)
        return {
            "recorded": True,
            "correct": None,
            "remaining": 200 - len(self.list_accusations()),
            "accusation_id": acc_id,
            "message": "Recorded.",
        }

    def withdraw_accusation(self, accusation_id: str) -> dict[str, Any]:
        self.withdraw_calls.append(accusation_id)
        for item in self._standing:
            if item["accusation_id"] == accusation_id:
                item["withdrawn"] = True
                return {"withdrawn": True}
        raise KeyError(accusation_id)


def _write_cortea_csv(path: Path, headers: list[str], rows: list[list[str]]) -> None:
    """Write a Cortea-style metadata-prefixed CSV file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = ["Company,Synthetic Robotics Corp", "Fiscal year,2026", ""]
    buf: list[str] = []
    for r in [headers, *rows]:
        buf.append(",".join(f'"{c}"' if "," in c else c for c in r))
    path.write_text("\n".join(lines + buf) + "\n", encoding="utf-8")


def _build_fixture_dataset(
    root_raw_dir: Path,
    dataset_name: str = "final",
    *,
    as_local_case: bool = False,
) -> tuple[Path, dict[str, list[tuple[str, str, str]]]]:
    """Create a synthetic dataset directory with 4 entries, corporate records, and proving PBC bundles."""
    ds_dir = (root_raw_dir / "local_case_fixture") if as_local_case else (root_raw_dir / dataset_name)
    rec_dir = ds_dir / "records"
    rec_dir.mkdir(parents=True, exist_ok=True)

    _write_cortea_csv(
        rec_dir / "index.csv",
        ["path", "kind", "subject ids", "title"],
        [
            ["company/staff-directory.csv", "staff", "", "Staff directory"],
            ["company/supplier-list.csv", "suppliers", "", "Suppliers"],
            ["disclosures/all.csv", "disclosures", "", "Disclosures"],
            ["delegations/all.csv", "delegations", "", "Delegations"],
        ],
    )
    _write_cortea_csv(
        rec_dir / "company" / "staff-directory.csv",
        ["Person ID", "Employee no", "Name", "Title", "Department", "Site", "Manager"],
        [
            ["p-00010", "500010", "Elena R. Vance", "Procurement Manager", "Operations", "SITE-01", "p-00001"],
            ["p-00020", "500020", "Marcus T. Bell", "Accounts Payable Clerk", "Finance", "SITE-01", "p-00001"],
            ["p-00030", "500030", "Nadia K. Solis", "Logistics Director", "Logistics", "SITE-01", "p-00001"],
            ["p-00040", "500040", "Passive P. Holder", "Machine Operator", "Production", "SITE-01", "p-00010"],
        ],
    )
    _write_cortea_csv(
        rec_dir / "company" / "supplier-list.csv",
        ["Supplier ID", "Name", "Category", "City"],
        [["sup-01", "Northstar Parts LLC", "Components", "Berlin"]],
    )
    _write_cortea_csv(rec_dir / "company" / "customer-list.csv", ["Customer ID", "Name", "City"], [])
    _write_cortea_csv(
        rec_dir / "company" / "authority-matrix.csv",
        ["Role", "Title", "Approval limit", "Scope"],
        [["mgr", "Procurement Manager", "25000", "Procurement"]],
    )
    _write_cortea_csv(
        rec_dir / "company" / "access-rights.csv",
        ["Role", "Title", "Right"],
        [["mgr", "Procurement Manager", "file supplier bank notice"]],
    )
    _write_cortea_csv(
        rec_dir / "disclosures" / "all.csv",
        ["Filed on", "Employee", "Supplier", "Supplier ID", "Nature"],
        [],
    )
    _write_cortea_csv(
        rec_dir / "delegations" / "all.csv",
        ["From", "To", "Valid from", "Valid to", "Scope"],
        [],
    )

    entries = [
        ("GJ-2096-0000001", "03/10/2026", "Accounts Payable", "INV-1001", "Northstar Parts LLC inv INV-1001", "AP 001", 12500.0),
        ("GJ-2096-0000002", "03/14/2026", "Accounts Payable", "R-INV-1001", "Northstar Parts LLC inv R-INV-1001", "AP 001", 12500.0),
        ("GJ-2096-0000003", "04/02/2026", "General", "WIRE-901", "Wire payment - ShellCo Ventures consulting", "CASH 001", 65000.0),
        ("GJ-2096-0000004", "04/09/2026", "General", "WIRE-902", "Wire payment - ShellCo Ventures consulting", "CASH 001", 65000.0),
    ]

    ledger_path = ds_dir / "ledger.csv.gz"
    with gzip.open(ledger_path, "wt", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(EXPECTED_LEDGER_COLUMNS), lineterminator="\n")
        writer.writeheader()
        jel = 1
        for en, pdate, src, doc_no, memo, acct, amt in entries:
            writer.writerow(
                {
                    "Entry number": en,
                    "Line": "1",
                    "Line ID": f"JEL-{jel:08d}",
                    "Parent line ID": f"JEL-{jel:08d}",
                    "Posting date": pdate,
                    "Source": src,
                    "Document number": doc_no,
                    "Memo": memo,
                    "Account": "OPERATING EXPENSE",
                    "Debit": f"{amt:.2f}",
                    "Credit": "0.00",
                    "Preparer": "Marcus T. Bell",
                    "Approver": "Elena R. Vance",
                    "Status": "Posted",
                    "Company": "Synthetic Robotics Corp",
                    "Company code": "SRC",
                    "Preparer ID": "p-00020",
                    "Approver ID": "p-00010",
                }
            )
            jel += 1
            writer.writerow(
                {
                    "Entry number": en,
                    "Line": "2",
                    "Line ID": f"JEL-{jel:08d}",
                    "Parent line ID": f"JEL-{jel:08d}",
                    "Posting date": pdate,
                    "Source": src,
                    "Document number": doc_no,
                    "Memo": memo,
                    "Account": acct,
                    "Debit": "0.00",
                    "Credit": f"{amt:.2f}",
                    "Preparer": "Marcus T. Bell",
                    "Approver": "Elena R. Vance",
                    "Status": "Posted",
                    "Company": "Synthetic Robotics Corp",
                    "Company code": "SRC",
                    "Preparer ID": "p-00020",
                    "Approver ID": "p-00010",
                }
            )
            jel += 1

    ch_csv = (
        "Entity,Northstar Parts LLC\n\n"
        "Changed at,Changed by,Record,Field,Old value,New value\n"
        "2026-03-12 09:15,Elena R. Vance (p-00010),bank_notice,Remittance account,ACCT-11111111,ACCT-99999999\n"
    )
    ah_html = (
        "<html><body><p>Account: ACCT-99999999</p>"
        "<p>Account holder: Elena R. Vance (p-00010)</p></body></html>"
    )
    wire_html = (
        "<html><body><p>Payment instruction</p>"
        "<p>Requested by: Nadia K. Solis (p-00030)</p>"
        "<p>Approved by: Nadia K. Solis (p-00030)</p>"
        "<p>Beneficiary account keyed manually by: Nadia K. Solis (p-00030)</p>"
        "<p>Remittance account: ACCT-22222222</p>"
        "<p>Account: ACCT-88888888</p></body></html>"
    )

    bundles: dict[str, list[tuple[str, str, str]]] = {
        "GJ-2096-0000001": [
            ("entry_change_history-1.csv", "text/csv", ch_csv),
            ("account_holder-ACCT-99999999.html", "text/html", ah_html),
        ],
        "GJ-2096-0000002": [
            ("entry_change_history-2.csv", "text/csv", ch_csv),
            ("account_holder-ACCT-99999999.html", "text/html", ah_html),
        ],
        "GJ-2096-0000003": [("payment_instruction-3.html", "text/html", wire_html)],
        "GJ-2096-0000004": [("payment_instruction-4.html", "text/html", wire_html)],
    }

    if as_local_case:
        docs_root = ds_dir / "documents"
        manifest: dict[str, list[dict[str, str]]] = {}
        for en, items in bundles.items():
            edir = docs_root / en
            edir.mkdir(parents=True, exist_ok=True)
            manifest[en] = []
            for fname, mime, txt in items:
                (edir / fname).write_text(txt, encoding="utf-8")
                manifest[en].append({"filename": fname, "mime_type": mime, "document_type": "evidence"})
        (docs_root / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
        (ds_dir / "case.json").write_text(
            json.dumps({"generator": "test", "seed": 1, "company": "Synthetic Robotics Corp", "fiscal_year": 2026}),
            encoding="utf-8",
        )
        truth_p = ds_dir / "truth.json"
        truth_p.write_text(json.dumps({"secret": "MUST_NEVER_BE_READ"}), encoding="utf-8")

    return ds_dir, bundles


def _seed_scan_and_plan(state_dir: Path, entries: list[str]) -> None:
    """Write deterministic scan and plan state files for controlled safety-rail tests."""
    leads = [
        {
            "rank": idx,
            "lead_id": f"lead-{idx:03d}",
            "title": f"Test Lead {idx}",
            "typologies": ["duplicate_double_paid_invoice"],
            "entity_name": "Northstar Parts LLC",
            "evoi_score": 90.0 - idx,
            "risk_score": 88.0,
            "exposure_amount": 12500.0,
            "distinct_entry_count": 1,
            "diagnostic_transaction_ids": [en],
            "all_transaction_ids": [en],
            "signals": [{"code": "DUP", "summary": "Duplicate invoice"}],
        }
        for idx, en in enumerate(entries, start=1)
    ]
    _atomic_write_json(state_dir / "scan_leads.json", {"stage": "scan", "dataset": "final", "leads": leads, "cleared": []})
    plan_items = [
        {
            "rank": idx,
            "lead_id": f"lead-{idx:03d}",
            "title": f"Test Lead {idx}",
            "typologies": ["duplicate_double_paid_invoice"],
            "entity_name": "Northstar Parts LLC",
            "first_entry": en,
            "backup_entries": [],
            "lead_unit_budget": 1,
            "already_cached": False,
            "estimated_first_pull_units": 1,
        }
        for idx, en in enumerate(entries, start=1)
    ]
    _atomic_write_json(state_dir / "plan.json", {"stage": "plan", "dataset": "final", "items": plan_items})


def test_refuses_final_without_flags_or_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify live Final `investigate`, `submit`, and `withdraw` require BOTH flag and env var."""
    raw_dir = tmp_path / "raw_data"
    _, bundles = _build_fixture_dataset(raw_dir, "final")
    cfg = load_final_config(dataset="final", raw_data_dir=raw_dir)
    _seed_scan_and_plan(cfg.state_dir, ["GJ-2096-0000001"])
    fake = FakeCorteaClient(raw_dir / "pbc_cache" / "final", bundles)

    approve_path = cfg.state_dir / "approvals.json"
    _atomic_write_json(
        approve_path,
        {
            "candidates": [
                {
                    "approved": True,
                    "name": "Elena R. Vance",
                    "employee_id": "500010",
                    "transaction_ids": ["GJ-2096-0000001"],
                    "document_ids": ["doc-GJ-2096-0000001-1"],
                    "gate_allowed": True,
                    "gate_rules": ["passed_all_rules"],
                    "reasoning": "Verified active bank notice diversion on GJ-2096-0000001 to personal account.",
                }
            ]
        },
    )

    # 1. Missing --i-am-sure-final even when ALLOW_MAIN_CASE_PBC=true
    monkeypatch.setenv("ALLOW_MAIN_CASE_PBC", "true")
    with pytest.raises(FinalSafetyError, match="i-am-sure-final"):
        run_investigate_stage(cfg, budget=2, top_k=1, i_am_sure_final=False, injected_client=fake, verbose=False)
    with pytest.raises(FinalSafetyError, match="i-am-sure-final"):
        run_submit_stage(cfg, approve_file=approve_path, i_am_sure_final=False, injected_client=fake, verbose=False)
    with pytest.raises(FinalSafetyError, match="i-am-sure-final"):
        run_withdraw_stage(cfg, accusation_id="acc-001", i_am_sure_final=False, injected_client=fake, verbose=False)

    # 2. Missing ALLOW_MAIN_CASE_PBC=true even when --i-am-sure-final is passed
    monkeypatch.setenv("ALLOW_MAIN_CASE_PBC", "false")
    with pytest.raises(FinalSafetyError, match="ALLOW_MAIN_CASE_PBC=true"):
        run_investigate_stage(cfg, budget=2, top_k=1, i_am_sure_final=True, injected_client=fake, verbose=False)
    with pytest.raises(FinalSafetyError, match="ALLOW_MAIN_CASE_PBC=true"):
        run_submit_stage(cfg, approve_file=approve_path, i_am_sure_final=True, injected_client=fake, verbose=False)
    with pytest.raises(FinalSafetyError, match="ALLOW_MAIN_CASE_PBC=true"):
        run_withdraw_stage(cfg, accusation_id="acc-001", i_am_sure_final=True, injected_client=fake, verbose=False)

    monkeypatch.setenv("ALLOW_MAIN_CASE_PBC", "true")
    monkeypatch.setenv("ALLOW_SUBMIT_ACCUSATION", "false")
    with pytest.raises(FinalSafetyError, match="ALLOW_SUBMIT_ACCUSATION=true"):
        run_submit_stage(cfg, approve_file=approve_path, i_am_sure_final=True, injected_client=fake, verbose=False)
    with pytest.raises(FinalSafetyError, match="ALLOW_SUBMIT_ACCUSATION=true"):
        run_withdraw_stage(cfg, accusation_id="acc-001", i_am_sure_final=True, injected_client=fake, verbose=False)
    monkeypatch.setenv("ALLOW_MAIN_CASE_PBC", "false")

    assert fake.pbc_calls == []
    assert fake.accuse_calls == []
    assert fake.withdraw_calls == []

    # 3. CLI exit code is 2 on safety block, and --dry-run succeeds without env/flags
    rc = main(["investigate", "--dataset", "final", "--raw-data-dir", str(raw_dir), "--budget", "1", "--top", "1"])
    assert rc == 2
    dry_res = run_investigate_stage(cfg, budget=2, top_k=1, dry_run=True, injected_client=fake, verbose=False)
    assert dry_res["dry_run"] is True
    assert fake.pbc_calls == []


def test_never_exceeds_unit_ceiling(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify the global unit ceiling blocks over-budget runs unless `--allow-above-ceiling` is passed."""
    monkeypatch.setenv("ALLOW_MAIN_CASE_PBC", "true")
    raw_dir = tmp_path / "raw_data"
    _, bundles = _build_fixture_dataset(raw_dir, "final")

    # Default ceiling is 60: requesting budget=61 without second flag is refused immediately
    cfg_default = load_final_config(dataset="final", raw_data_dir=raw_dir)
    _seed_scan_and_plan(
        cfg_default.state_dir,
        ["GJ-2096-0000001", "GJ-2096-0000002", "GJ-2096-0000003", "GJ-2096-0000004"],
    )
    fake = FakeCorteaClient(raw_dir / "pbc_cache" / "final", bundles)

    with pytest.raises(FinalSafetyError, match="ceiling"):
        run_investigate_stage(
            cfg_default,
            budget=61,
            top_k=4,
            i_am_sure_final=True,
            allow_above_ceiling=False,
            deterministic_only=True,
            injected_client=fake,
            verbose=False,
        )
    assert fake.pbc_calls == []

    # Configurable ceiling=2: budget=3 without second flag is refused; budget=2 stops strictly at 2 units
    cfg_low = load_final_config(dataset="final", raw_data_dir=raw_dir, unit_ceiling=2)
    with pytest.raises(FinalSafetyError, match="ceiling"):
        run_investigate_stage(
            cfg_low,
            budget=3,
            top_k=4,
            i_am_sure_final=True,
            allow_above_ceiling=False,
            deterministic_only=True,
            injected_client=fake,
            verbose=False,
        )

    state = run_investigate_stage(
        cfg_low,
        budget=2,
        top_k=4,
        i_am_sure_final=True,
        allow_above_ceiling=False,
        deterministic_only=True,
        injected_client=fake,
        verbose=False,
    )
    assert state["units_spent_total"] == 2
    assert fake.units_charged == 2
    assert len(fake.pbc_calls) == 2

    # Second flag `--allow-above-ceiling` explicitly unlocks spending up to budget=3
    state_unlocked = run_investigate_stage(
        cfg_low,
        budget=3,
        top_k=4,
        i_am_sure_final=True,
        allow_above_ceiling=True,
        deterministic_only=True,
        injected_client=fake,
        verbose=False,
    )
    assert state_unlocked["units_spent_total"] == 3
    assert fake.units_charged == 3


def test_never_requests_same_entry_twice(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify duplicate Entry numbers across leads or repeated runs are never requested twice."""
    monkeypatch.setenv("ALLOW_MAIN_CASE_PBC", "true")
    raw_dir = tmp_path / "raw_data"
    _, bundles = _build_fixture_dataset(raw_dir, "final")
    cfg = load_final_config(dataset="final", raw_data_dir=raw_dir)

    # Three leads all pointing to the same Entry number GJ-2096-0000001
    _seed_scan_and_plan(
        cfg.state_dir,
        ["GJ-2096-0000001", "GJ-2096-0000001", "GJ-2096-0000001"],
    )
    fake = FakeCorteaClient(raw_dir / "pbc_cache" / "final", bundles)

    state = run_investigate_stage(
        cfg,
        budget=5,
        top_k=3,
        i_am_sure_final=True,
        deterministic_only=True,
        injected_client=fake,
        verbose=False,
    )
    assert fake.pbc_calls == [["GJ-2096-0000001"]]
    assert fake.units_charged == 1
    assert state["units_spent_total"] == 1
    assert len(state["outcomes_by_lead"]) == 3

    # Re-running with force_reevaluate=True still serves from cache and makes zero new PBC requests
    run_investigate_stage(
        cfg,
        budget=5,
        top_k=3,
        i_am_sure_final=True,
        deterministic_only=True,
        force_reevaluate=True,
        injected_client=fake,
        verbose=False,
    )
    assert fake.pbc_calls == [["GJ-2096-0000001"]]
    assert fake.units_charged == 1


def _outcome(
    lead_id: str,
    verdict: str,
    name: str,
    emp: str,
    entries: list[str],
    *,
    typologies: list[str] | None = None,
    roles: list[str] | None = None,
    gate_rules: list[str] | None = None,
) -> dict[str, Any]:
    """Build one synthetic `investigate` outcome record as written to investigation_state.json."""
    allowed = verdict == "accuse_candidate"
    docs = [
        {"document_id": f"doc-{e}-1", "filename": f"entry_change_history-{e[-4:]}.csv", "mime_type": "text/csv", "sha256": "x"}
        for e in entries
    ]
    return {
        "lead_id": lead_id,
        "verdict": verdict,
        "candidate_name": name,
        "candidate_employee_id": emp,
        "typologies": typologies or ["duplicate_double_paid_invoice"],
        "prosecutor_confidence": 0.95 if allowed else 0.9,
        "defense_benign_score": 0.05,
        "entries_pulled": entries,
        "cited_document_ids": [d["document_id"] for d in docs],
        "documents": docs,
        "actor_proof": [
            {"document_id": doc["document_id"], "transaction_id": entry}
            for doc, entry in zip(docs, entries)
        ],
        "exact_quotes": [],
        "actor_roles": roles or ["change_history_actor", "correspondence_author"],
        "gate_allowed": allowed,
        "gate_rules": gate_rules or (["passed_all_rules"] if allowed else ["no_active_actor"]),
        "gate_reason": "Passed all rules." if allowed else "Passive shareholder only.",
        "evidence_reasoning": f"Synthetic reasoning for {name} on {', '.join(entries)} with held change history documents.",
    }


def _seed_investigation_state(state_dir: Path, outcomes: list[dict[str, Any]]) -> None:
    """Write a synthetic investigation_state.json the way `investigate` records it."""
    _atomic_write_json(
        state_dir / "investigation_state.json",
        {"stage": "investigate", "dataset": "final", "outcomes_by_lead": {o["lead_id"]: o for o in outcomes}},
    )


def _submit_fixture(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Any, FakeCorteaClient, Path]:
    """Seed one allowed culprit and one gate-blocked passive holder, then shortlist them."""
    monkeypatch.setenv("ALLOW_MAIN_CASE_PBC", "true")
    raw_dir = tmp_path / "raw_data"
    _, bundles = _build_fixture_dataset(raw_dir, "final")
    cfg = load_final_config(dataset="final", raw_data_dir=raw_dir)
    cfg.state_dir.mkdir(parents=True, exist_ok=True)
    _seed_investigation_state(
        cfg.state_dir,
        [
            _outcome("lead-001", "accuse_candidate", "Elena R. Vance", "500010", ["GJ-2096-0000001"]),
            _outcome("lead-002", "gate_blocked", "Passive P. Holder", "500040", ["GJ-2096-0000002"]),
        ],
    )
    run_shortlist_stage(cfg, verbose=False)
    fake = FakeCorteaClient(raw_dir / "pbc_cache" / "final", bundles)
    return cfg, fake, cfg.state_dir / "approvals.json"


def _approvals_with(path: Path, edit: Any) -> None:
    """Load approvals.json, apply `edit(candidates)` in place, and write it back."""
    data = json.loads(path.read_text(encoding="utf-8"))
    edit(data["candidates"])
    _atomic_write_json(path, data)


@pytest.fixture
def operator_claims_fixture(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Make two staff claims with one held fake PBC document and no investigator verdicts."""
    monkeypatch.setenv("ALLOW_MAIN_CASE_PBC", "true")
    raw = tmp_path / "raw_data"
    _build_fixture_dataset(raw)
    cfg = load_final_config(dataset="final", raw_data_dir=raw)
    fake = FakeCorteaClient(raw / "pbc_cache" / "final", {})
    entry = "GJ-2096-0000001"
    doc = "held-fixture"
    (fake.documents_dir / f"{doc}.bin").write_bytes(b"Operator-reviewed fixture.")
    _atomic_write_json(fake.documents_dir / f"{doc}.meta.json", {"document_id": doc})
    claim = {
        "name": "Elena R. Vance",
        "employee_id": "500010",
        "transaction_ids": [entry],
        "document_ids": [doc],
        "reasoning": "The held change log links this employee to an unauthorized change on the cited journal entry.",
    }
    other = {**claim, "name": "Nadia K. Solis", "employee_id": "500030"}
    args = {
        "claims_file": tmp_path / "claims.jsonl",
        "drop_list": tmp_path / "drop-list.txt",
        "i_am_sure_final": True,
        "injected_client": fake,
        "verbose": False,
    }
    args["drop_list"].write_text("Passive P. Holder\n")
    return cfg, fake, claim, other, args


def _write_claim_lines(path: Path, *claims: dict[str, Any]) -> None:
    """Write fixtures in the operator's JSON Lines format."""
    path.write_text("".join(json.dumps(claim) + "\n" for claim in claims), encoding="utf-8")


def test_operator_claims_dry_run_uses_only_local_inputs(operator_claims_fixture, monkeypatch) -> None:
    """The preview works without write permissions, requests, or confirmation."""
    cfg, fake, first, second, args = operator_claims_fixture
    _write_claim_lines(args["claims_file"], first, second)
    monkeypatch.delenv("ALLOW_SUBMIT_ACCUSATION")
    with patch.object(fake, "list_accusations") as status, patch("builtins.input") as prompt:
        result = run_submit_stage(cfg, **{**args, "i_am_sure_final": False}, dry_run=True)
        assert result["claims"] == [first, second]
        status.assert_not_called()
        prompt.assert_not_called()
    assert not fake.accuse_calls
    assert not (cfg.state_dir / "submissions.json").exists()
    assert main([
        "--dataset", "final", "--raw-data-dir", str(cfg.raw_data_dir), "submit",
        "--claims-file", str(args["claims_file"]), "--drop-list", str(args["drop_list"]), "--dry-run",
    ]) == 0


def test_operator_claims_confirmation_is_per_claim_and_retries_dedupe(operator_claims_fixture) -> None:
    """One accepted prompt cannot authorize a second claim, and a retry skips the receipt."""
    cfg, fake, first, second, args = operator_claims_fixture
    _write_claim_lines(args["claims_file"], first, second)
    with patch("sys.stdin.isatty", return_value=True):
        with patch("builtins.input", side_effect=["SUBMIT 500010", "SUBMIT 500010"]) as prompt:
            with pytest.raises(FinalSafetyError, match="not confirmed"):
                run_submit_stage(cfg, **args)
            assert prompt.call_count == 2
        assert fake.accuse_calls == [first]
        with patch("builtins.input", return_value="SUBMIT 500030") as prompt:
            assert run_submit_stage(cfg, **args)["submitted_this_run"] == 1
            prompt.assert_called_once()
    assert fake.accuse_calls == [first, second]


def test_operator_claims_skip_existing_service_claim(operator_claims_fixture) -> None:
    """A standing claim from a different submit surface is never resubmitted."""
    cfg, fake, first, second, args = operator_claims_fixture
    fake._standing = [{**first, "accusation_id": "standing-1"}]
    _write_claim_lines(args["claims_file"], first, second)
    with patch("sys.stdin.isatty", return_value=True), patch("builtins.input", return_value="SUBMIT 500030") as ask:
        assert run_submit_stage(cfg, **args)["submitted_this_run"] == 1
        ask.assert_called_once()
    assert fake.accuse_calls == [second]


@pytest.mark.parametrize(("override", "error"), [
    ({"name": "elena R. Vance"}, "match one staff-directory"),
    ({"employee_id": "500010"}, "match one staff-directory"),
    ({"name": "Passive P. Holder", "employee_id": "500040"}, "drop list"),
    ({"reasoning": "Check this against the cited evidence before submission. [CONFIRM: source]"}, "contains"),
    ({"reasoning": "Check this against the cited evidence before submission. Todo"}, "contains"),
    ({"reasoning": "short"}, "reasoning"),
    ({"reasoning": "X" * 3801}, "50–3800"),
    ({"transaction_ids": ["OTHER-123"]}, "GJ- Entry numbers"),
    ({"transaction_ids": ["GJ-2096-9999999"]}, "missing from the downloaded ledger"),
    ({"document_ids": ["not-held"]}, "not held"),
])
def test_operator_claims_validate_entire_file_before_submit(operator_claims_fixture, override, error) -> None:
    """A bad claim anywhere in the file prevents every service call and prompt."""
    cfg, fake, first, second, args = operator_claims_fixture
    _write_claim_lines(args["claims_file"], first, {**second, **override})
    with patch.object(fake, "list_accusations") as status, patch("builtins.input") as prompt:
        with pytest.raises(FinalSafetyError, match=error):
            run_submit_stage(cfg, **args)
        status.assert_not_called()
        prompt.assert_not_called()
    assert not fake.accuse_calls


def test_operator_claims_require_drop_list_live_gates_and_terminal(operator_claims_fixture, monkeypatch) -> None:
    """Missing file, live consent, and a real terminal all fail closed."""
    cfg, fake, first, _, args = operator_claims_fixture
    _write_claim_lines(args["claims_file"], first)
    with pytest.raises(FinalSafetyError, match="with --drop-list"):
        run_submit_stage(cfg, **{**args, "drop_list": None})
    with pytest.raises(FinalSafetyError, match="--i-am-sure-final"):
        run_submit_stage(cfg, **{**args, "i_am_sure_final": False})
    with patch("sys.stdin.isatty", return_value=False), pytest.raises(FinalSafetyError, match="interactive terminal"):
        run_submit_stage(cfg, **args)
    monkeypatch.setenv("ALLOW_SUBMIT_ACCUSATION", "false")
    with pytest.raises(FinalSafetyError, match="ALLOW_SUBMIT_ACCUSATION=true"):
        run_submit_stage(cfg, **args)
    assert not fake.accuse_calls


def test_operator_claims_dedupe_with_concurrent_service_update(operator_claims_fixture) -> None:
    """A claim submitted elsewhere while confirmation is open must never be posted twice."""
    cfg, fake, first, _, args = operator_claims_fixture
    _write_claim_lines(args["claims_file"], first)

    def other_writer(_prompt: str) -> str:
        fake._standing.append({**first, "accusation_id": "parallel-1"})
        return "SUBMIT 500010"

    with patch("sys.stdin.isatty", return_value=True), patch("builtins.input", side_effect=other_writer):
        with pytest.raises(FinalSafetyError, match="Standing claims changed"):
            run_submit_stage(cfg, **args)
    assert not fake.accuse_calls


def _by_id(cands: list[dict[str, Any]], cid: str) -> dict[str, Any]:
    return next(c for c in cands if c["candidate_id"] == cid)


def test_submit_refuses_gate_blocked_and_unapproved_candidates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify `submit` refuses unapproved files, refuses gate-blocked items, and records approved IDs."""
    cfg, fake, approve_file = _submit_fixture(tmp_path, monkeypatch)

    # 1. Nothing approved -> refused
    with pytest.raises(FinalSafetyError, match="zero candidates marked"):
        run_submit_stage(cfg, approve_file=approve_file, i_am_sure_final=True, injected_client=fake, verbose=False)

    # 2. A gate-blocked row marked approved -> refused before any API call
    _approvals_with(approve_file, lambda cs: [c.update(approved=True) for c in cs])
    with pytest.raises(FinalSafetyError, match="gate-blocked"):
        run_submit_stage(cfg, approve_file=approve_file, i_am_sure_final=True, injected_client=fake, verbose=False)
    assert fake.accuse_calls == []

    # 3. Only the allowed candidate approved -> submits exactly that one, with recorded fields
    _approvals_with(approve_file, lambda cs: [c.update(approved=c["candidate_id"] == "cand-500010") for c in cs])
    sub_res = run_submit_stage(cfg, approve_file=approve_file, i_am_sure_final=True, injected_client=fake, verbose=False)
    assert sub_res["submitted_this_run"] == 1
    assert fake.accuse_calls[0]["name"] == "Elena R. Vance"
    assert fake.accuse_calls[0]["transaction_ids"] == ["GJ-2096-0000001"]
    acc_id = sub_res["receipts"][0]["accusation_id"]
    assert acc_id == "acc-001"

    st = run_status_stage(cfg, injected_client=fake, verbose=False)
    assert st["standing_accusations_count"] == 1
    assert st["remaining_accusation_allowance"] == 199
    wd = run_withdraw_stage(cfg, accusation_id=acc_id, i_am_sure_final=True, injected_client=fake, verbose=False)
    assert wd["withdrawn"] is True
    st_after = run_status_stage(cfg, injected_client=fake, verbose=False)
    assert st_after["standing_accusations_count"] == 0


def test_submit_ignores_hand_edited_gate_allowed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A hand-edited `gate_allowed: true` on a gate-blocked candidate is refused: the gate is re-derived from disk."""
    cfg, fake, approve_file = _submit_fixture(tmp_path, monkeypatch)

    def forge(cs: list[dict[str, Any]]) -> None:
        blocked = _by_id(cs, "blocked-lead-002")
        blocked.update(approved=True, gate_allowed=True, gate_rules=["passed_all_rules"], gate_reason="ok")
        # Also try relabelling it as if shortlist had made it an eligible candidate
        cs.append({**blocked, "candidate_id": "cand-500040"})

    _approvals_with(approve_file, forge)
    with pytest.raises(FinalSafetyError, match="gate-blocked or unknown candidate"):
        run_submit_stage(cfg, approve_file=approve_file, i_am_sure_final=True, injected_client=fake, verbose=False)
    assert fake.accuse_calls == []


def test_submit_refuses_candidate_absent_from_investigation_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A candidate written into approvals.json but never recorded by `investigate` is refused."""
    cfg, fake, approve_file = _submit_fixture(tmp_path, monkeypatch)
    _approvals_with(
        approve_file,
        lambda cs: cs.append(
            {
                "candidate_id": "cand-500099",
                "approved": True,
                "name": "Nobody N. Investigated",
                "employee_id": "500099",
                "transaction_ids": ["GJ-2096-0000003"],
                "document_ids": ["doc-GJ-2096-0000003-1"],
                "gate_allowed": True,
                "gate_rules": ["passed_all_rules"],
                "reasoning": "Hand-written candidate that investigate never produced.",
            }
        ),
    )
    with pytest.raises(FinalSafetyError, match="gate-blocked or unknown candidate"):
        run_submit_stage(cfg, approve_file=approve_file, i_am_sure_final=True, injected_client=fake, verbose=False)

    # Missing investigation state entirely -> refused
    _approvals_with(approve_file, lambda cs: [c.update(approved=c["candidate_id"] == "cand-500010") for c in cs])
    (cfg.state_dir / "investigation_state.json").unlink()
    with pytest.raises(FinalSafetyError, match="investigation state not found"):
        run_submit_stage(cfg, approve_file=approve_file, i_am_sure_final=True, injected_client=fake, verbose=False)
    assert fake.accuse_calls == []


@pytest.mark.parametrize(
    "field,value",
    [
        ("transaction_ids", ["GJ-2096-0000001", "GJ-2096-0000004"]),
        ("transaction_ids", ["GJ-2096-0000004"]),
        ("document_ids", ["doc-GJ-2096-0000001-1", "doc-GJ-2096-0000004-1"]),
        ("employee_id", "500011"),
        ("name", "Elena R. Vane"),
    ],
)
def test_submit_refuses_changed_ids(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, field: str, value: Any
) -> None:
    """Changing person, employee id, entry numbers or document ids away from the recorded verdict is refused."""
    cfg, fake, approve_file = _submit_fixture(tmp_path, monkeypatch)

    def edit(cs: list[dict[str, Any]]) -> None:
        cand = _by_id(cs, "cand-500010")
        cand["approved"] = True
        cand[field] = value

    _approvals_with(approve_file, edit)
    with pytest.raises(FinalSafetyError, match="does not match the recorded verdict"):
        run_submit_stage(cfg, approve_file=approve_file, i_am_sure_final=True, injected_client=fake, verbose=False)
    assert fake.accuse_calls == []


def test_submit_refuses_person_blocked_on_another_lead(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """If the gate blocked the same person on any lead, submit refuses them."""
    monkeypatch.setenv("ALLOW_MAIN_CASE_PBC", "true")
    raw_dir = tmp_path / "raw_data"
    _, bundles = _build_fixture_dataset(raw_dir, "final")
    cfg = load_final_config(dataset="final", raw_data_dir=raw_dir)
    cfg.state_dir.mkdir(parents=True, exist_ok=True)
    _seed_investigation_state(
        cfg.state_dir,
        [
            _outcome("lead-001", "accuse_candidate", "Elena R. Vance", "500010", ["GJ-2096-0000001"]),
            _outcome("lead-003", "gate_blocked", "Elena R. Vance", "500010", ["GJ-2096-0000003"], gate_rules=["prior_disclosure"]),
        ],
    )
    run_shortlist_stage(cfg, verbose=False)
    approve_file = cfg.state_dir / "approvals.json"
    assert "BLOCKED this person on another lead" in (cfg.state_dir / "SHORTLIST.md").read_text(encoding="utf-8")
    _approvals_with(approve_file, lambda cs: _by_id(cs, "cand-500010").update(approved=True))
    fake = FakeCorteaClient(raw_dir / "pbc_cache" / "final", bundles)
    with pytest.raises(FinalSafetyError, match="blocked on another lead"):
        run_submit_stage(cfg, approve_file=approve_file, i_am_sure_final=True, injected_client=fake, verbose=False)
    assert fake.accuse_calls == []


def test_shortlist_warns_and_demotes_approval_only_bystander(tmp_path: Path) -> None:
    """A candidate whose only action is approving above a limit is flagged and ranked below a diversion culprit."""
    raw_dir = tmp_path / "raw_data"
    cfg = load_final_config(dataset="final", raw_data_dir=raw_dir)
    cfg.state_dir.mkdir(parents=True, exist_ok=True)
    bystander = _outcome(
        "lead-001",
        "accuse_candidate",
        "Bystander B. Approver",
        "500020",
        ["GJ-2096-0000001"],
        typologies=["authority_limit_no_delegation"],
        roles=["requester", "approver", "supplier_onboarder"],
    )
    bystander["prosecutor_confidence"] = 0.99  # stronger raw score than the real culprit
    culprit = _outcome(
        "lead-002",
        "accuse_candidate",
        "Diverter D. Manager",
        "500030",
        ["GJ-2096-0000002"],
        typologies=["authority_limit_no_delegation"],
        roles=["approver", "correspondence_author", "change_history_actor"],
    )
    culprit["prosecutor_confidence"] = 0.85
    _seed_investigation_state(cfg.state_dir, [bystander, culprit])

    res = run_shortlist_stage(cfg, verbose=False)
    ranked = [c for c in res["candidates"] if c["candidate_id"].startswith("cand-")]
    assert [c["name"] for c in ranked] == ["Diverter D. Manager", "Bystander B. Approver"]
    assert ranked[0]["approval_only_warning"] is None
    assert "approval limit" in ranked[1]["approval_only_warning"]
    md = (cfg.state_dir / "SHORTLIST.md").read_text(encoding="utf-8")
    assert "WARNING — approval-limit bystander pattern" in md


def test_existing_kill_switch_blocks_before_any_services(tmp_path, monkeypatch):
    """A paused runner refuses live writes before starting Gemini or Cortea."""
    monkeypatch.setenv("ALLOW_MAIN_CASE_PBC", "true")
    cfg = load_final_config(dataset="final", raw_data_dir=tmp_path)
    cfg.state_dir.mkdir(parents=True)
    cfg.kill_switch_path.touch()
    with (
        patch("pbc_ai.final_run.FinalLeadInvestigator", side_effect=AssertionError("unexpected model")),
        patch("pbc_ai.final_run._build_client", side_effect=AssertionError("unexpected client")),
    ):
        with pytest.raises(FinalSafetyError, match="Kill switch active"):
            run_investigate_stage(cfg, budget=1, top_k=1, i_am_sure_final=True)
        with pytest.raises(FinalSafetyError, match="Kill switch active"):
            run_submit_stage(cfg, approve_file=cfg.state_dir / "approvals.json", i_am_sure_final=True)
        with pytest.raises(FinalSafetyError, match="Kill switch active"):
            run_withdraw_stage(cfg, accusation_id="acc-001", i_am_sure_final=True)


def test_resume_after_kill_switch_interruption(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify kill-switch stops between requests and resuming picks up cleanly without re-charging."""
    monkeypatch.setenv("ALLOW_MAIN_CASE_PBC", "true")
    raw_dir = tmp_path / "raw_data"
    _, bundles = _build_fixture_dataset(raw_dir, "final")
    cfg = load_final_config(dataset="final", raw_data_dir=raw_dir)
    _seed_scan_and_plan(
        cfg.state_dir,
        ["GJ-2096-0000001", "GJ-2096-0000002", "GJ-2096-0000003", "GJ-2096-0000004"],
    )

    def _plant_kill_switch_after_two(fc: FakeCorteaClient) -> None:
        if len(fc.pbc_calls) == 2:
            cfg.kill_switch_path.parent.mkdir(parents=True, exist_ok=True)
            cfg.kill_switch_path.write_text("STOP\n", encoding="utf-8")

    fake = FakeCorteaClient(
        raw_dir / "pbc_cache" / "final",
        bundles,
        on_after_pbc=_plant_kill_switch_after_two,
    )

    # First run is interrupted after 2 leads by KILL_SWITCH
    part1 = run_investigate_stage(
        cfg,
        budget=4,
        top_k=4,
        i_am_sure_final=True,
        deterministic_only=True,
        injected_client=fake,
        verbose=False,
    )
    assert "kill_switch" in str(part1["stop_reason"])
    assert part1["units_spent_total"] == 2
    assert len(part1["outcomes_by_lead"]) == 2
    assert fake.pbc_calls == [["GJ-2096-0000001"], ["GJ-2096-0000002"]]

    # Clear kill switch and run the exact same command: resumes at lead 3, spends 2 more (total 4)
    cfg.kill_switch_path.unlink()
    fake._on_after_pbc = None
    part2 = run_investigate_stage(
        cfg,
        budget=4,
        top_k=4,
        i_am_sure_final=True,
        deterministic_only=True,
        injected_client=fake,
        verbose=False,
    )
    assert part2["stop_reason"] is None
    assert part2["units_spent_total"] == 4
    assert len(part2["outcomes_by_lead"]) == 4
    assert fake.pbc_calls == [
        ["GJ-2096-0000001"],
        ["GJ-2096-0000002"],
        ["GJ-2096-0000003"],
        ["GJ-2096-0000004"],
    ]


def test_local_case_end_to_end_never_reads_truth_json(tmp_path: Path) -> None:
    """Verify `--local-case` runs all stages from `manifest.json` while `truth.json` is unreadable."""
    raw_dir = tmp_path / "raw_data"
    case_dir, _ = _build_fixture_dataset(raw_dir, as_local_case=True)
    truth_path = case_dir / "truth.json"
    os.chmod(truth_path, 0o000)
    try:
        with pytest.raises(FinalSafetyError, match="truth.json"):
            LocalGymCaseClient._guard_not_truth(truth_path)

        cfg = load_final_config(local_case_dir=case_dir, raw_data_dir=raw_dir)
        dl = run_download_stage(cfg, verbose=False)
        assert dl["ledger_rows"] == 8
        assert dl["unique_entries"] == 4

        sc = run_scan_stage(cfg, verbose=False)
        assert sc["suspects_count"] >= 1

        pl = run_plan_stage(cfg, verbose=False)
        assert pl["total_leads_planned"] >= 1

        inv = run_investigate_stage(cfg, budget=4, top_k=4, deterministic_only=True, verbose=False)
        assert inv["units_spent_total"] >= 1

        sh = run_shortlist_stage(cfg, verbose=False)
        assert sh["candidates_count"] >= 1
        assert (cfg.state_dir / "SHORTLIST.md").is_file()

        # Approve first candidate and test local submit
        approvals_path = cfg.state_dir / "approvals.json"
        app_data = json.loads(approvals_path.read_text(encoding="utf-8"))
        app_data["candidates"][0]["approved"] = True
        _atomic_write_json(approvals_path, app_data)

        sub = run_submit_stage(cfg, approve_file=approvals_path, verbose=False)
        assert sub["submitted_this_run"] == 1
    finally:
        os.chmod(truth_path, 0o600)


def test_download_offline_extracts_local_records_and_blocks_network(tmp_path):
    """Verify a staged archive locally and refuse an incomplete offline dataset."""
    raw = tmp_path / "raw_data"
    dataset, _ = _build_fixture_dataset(raw, "final")
    staff = dataset / "records" / "company" / "staff-directory.csv"
    archive_path = dataset / "records.zip"
    with zipfile.ZipFile(archive_path, "w") as archive:
        archive.write(staff, staff.relative_to(dataset / "records"))
    staff.unlink()
    cfg = load_final_config(dataset="final", raw_data_dir=raw)
    with patch("pbc_ai.final_run._build_client", side_effect=AssertionError("unexpected client")):
        result = run_download_stage(cfg, offline=True, verbose=False)
        assert staff.is_file() and result["staff_rows"] > 0
        assert result["downloaded_from_network"] is False
        staff.unlink()
        archive_path.unlink()
        with pytest.raises(FinalSafetyError, match="--offline"):
            run_download_stage(cfg, offline=True, verbose=False)


def test_download_verification_resolves_renamed_required_headers(tmp_path: Path) -> None:
    """Count a generalized export during Final preparation with no supplementary records."""
    from pbc_ai.final_run import _verify_dataset_files

    (tmp_path / "ledger.csv").write_text(
        "Report,Ledger export\n\nBooking date,Debit amount,Transaction-ID,Credit amount,Account code\n"
        "2031-01-12,47,TX-23,0,100\n",
        encoding="utf-8",
    )
    result = _verify_dataset_files(tmp_path, is_local_case=False)
    assert result["unique_entries"] == result["ledger_rows"] == 1
    assert result["records_files"] == 0
    assert result["resolved_columns"]["Entry number"] == "Transaction-ID"


def test_explicit_deterministic_investigator_ignores_unavailable_key_file(tmp_path: Path, monkeypatch) -> None:
    """An explicitly local run does not depend on Gemini credentials."""
    from pbc_ai.final_run import FinalLeadInvestigator

    monkeypatch.setenv("GEMINI_API_KEY_FILE", str(tmp_path / "missing-key"))
    investigator = FinalLeadInvestigator(
        load_final_config(state_dir=tmp_path / "state"),
        company_name="Synthetic Case",
        deterministic_only=True,
    )
    investigator.preflight()


@pytest.mark.parametrize("mode", ["empty", "unknown", "unrelated", "wrong_entry", "valid", "defense"])
def test_final_accusation_requires_linked_cited_actor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    """Run investigate, shortlist and submit on a held packet with explicit model citations."""
    from pbc_ai import final_run

    monkeypatch.setenv("ALLOW_MAIN_CASE_PBC", "true")
    raw_dir = tmp_path / "raw_data"
    dataset, bundles = _build_fixture_dataset(raw_dir, "final")
    entry = "GJ-2096-0000001"
    actor = bundles[entry][0]
    bundles[entry] = [("receipt.csv", "text/csv", "Supplier,Description\nOther Supplier LLC,Routine receipt")] * 6 + [actor]
    if mode == "defense":
        _write_cortea_csv(
            dataset / "records/disclosures/all.csv",
            ["Filed on", "Employee", "Supplier", "Supplier ID", "Nature"],
            [["2026-01-01", "Elena R. Vance (p-00010)", "", "-", "Other Supplier LLC"]],
        )
    cfg = load_final_config(dataset="final", raw_data_dir=raw_dir)
    _seed_scan_and_plan(cfg.state_dir, [entry])
    proof_id = f"doc-{entry}-7"
    citations = {
        "empty": [],
        "unknown": ["unknown-id"],
        "unrelated": [f"doc-{entry}-1"],
    }.get(mode, [proof_id])
    original = final_run.FinalLeadInvestigator.evaluate

    def evaluate(self, **kwargs):
        """Set the fixture's chosen citations independently of the held packet."""
        decision, docs, model, cached = original(self, **kwargs)
        assert decision.decision == "accuse"
        if mode == "wrong_entry":
            docs[-1]["transaction_ids"] = ["GJ-2096-0000099"]
        return decision.model_copy(update={"proving_or_clearing_document_ids": citations}), docs, model, cached

    monkeypatch.setattr(final_run.FinalLeadInvestigator, "evaluate", evaluate)
    fake = FakeCorteaClient(raw_dir / "fake-cache", bundles)
    run_investigate_stage(cfg, budget=1, top_k=1, i_am_sure_final=True, deterministic_only=True,
                          injected_client=fake, verbose=False)
    result = run_shortlist_stage(cfg, verbose=False)
    approvals = cfg.state_dir / "approvals.json"
    _approvals_with(approvals, lambda rows: [r.update(approved=True) for r in rows])
    if mode == "valid":
        run_submit_stage(cfg, approve_file=approvals, i_am_sure_final=True, injected_client=fake, verbose=False)
        assert fake.accuse_calls[0]["document_ids"] == [proof_id]
        assert fake.accuse_calls[0]["transaction_ids"] == [entry]
    else:
        row = result["candidates"][0]
        assert not row["gate_allowed"]
        assert ("prior_disclosure" in row["gate_rules"] if mode == "defense"
                else "Needs review" in row["gate_reason"])
        with pytest.raises(FinalSafetyError, match="gate-blocked"):
            run_submit_stage(cfg, approve_file=approvals, i_am_sure_final=True, injected_client=fake, verbose=False)
        assert not fake.accuse_calls


@pytest.mark.parametrize("limit", ["documents", "entries", "neither"])
def test_final_merge_rechecks_proof_after_payload_limits(tmp_path: Path, monkeypatch, limit: str) -> None:
    """Every merged lead must retain its actor document and linked entry after truncation."""
    cfg, fake, approvals = _submit_fixture(tmp_path, monkeypatch)
    entries = [f"GJ-2096-{i:07d}" for i in range(1, (100 if limit == "entries" else 20) + 1)]
    first = _outcome("first", "accuse_candidate", "Elena R. Vance", "500010", entries)
    if limit != "documents":
        first["cited_document_ids"] = first["cited_document_ids"][:1]
        first["actor_proof"] = first["actor_proof"][:1]
    if limit != "entries":
        first["entries_pulled"] = first["entries_pulled"][:1]
    entry = "GJ-2096-0000101"
    second = _outcome("second", "accuse_candidate", "Elena R. Vance", "500010", [entry])
    _seed_investigation_state(cfg.state_dir, [first, second])
    result = run_shortlist_stage(cfg, verbose=False)
    _approvals_with(approvals, lambda rows: [r.update(approved=True) for r in rows])
    if limit == "neither":
        run_submit_stage(cfg, approve_file=approvals, i_am_sure_final=True, injected_client=fake, verbose=False)
        assert entry in fake.accuse_calls[0]["transaction_ids"]
        assert f"doc-{entry}-1" in fake.accuse_calls[0]["document_ids"]
    else:
        assert "Needs review" in result["candidates"][0]["gate_reason"]
        with pytest.raises(FinalSafetyError, match="gate-blocked"):
            run_submit_stage(cfg, approve_file=approvals, i_am_sure_final=True, injected_client=fake, verbose=False)
        assert not fake.accuse_calls


@pytest.mark.parametrize("has_related_entry", [True, False])
def test_final_partial_packet_keeps_evidence_gaps(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, has_related_entry: bool
) -> None:
    """A partial packet triggers the existing backup path or leaves the lead unresolved."""
    monkeypatch.setenv("ALLOW_MAIN_CASE_PBC", "true")
    raw_dir = tmp_path / "raw_data"
    _, bundles = _build_fixture_dataset(raw_dir, "final")
    first, related = "GJ-2096-0000001", "GJ-2096-0000002"
    bundles[first] = [("receipt.csv", "text/csv", "Description,Amount\nRoutine receipt,100")]
    notices = [
        {"reference": "bank notice", "status": "partial", "reason": "Signature page missing"},
        {"reference": "wire confirmation", "status": "unavailable", "reason": "Record missing"},
        {"reference": "approval", "status": "poor_quality", "reason": "Scan unreadable"},
    ]
    cfg = load_final_config(dataset="final", raw_data_dir=raw_dir)
    _seed_scan_and_plan(cfg.state_dir, [first])
    plan_path = cfg.state_dir / "plan.json"
    plan = json.loads(plan_path.read_text())
    budget = 2 if has_related_entry else 1
    plan["items"][0].update(
        backup_entries=[related] if has_related_entry else [], lead_unit_budget=budget
    )
    _atomic_write_json(plan_path, plan)
    fake = FakeCorteaClient(raw_dir / "fake-cache", bundles)
    request = fake.request_pbc

    def request_with_notices(entries, **kwargs):
        """Return organizer notices alongside the first entry's partial packet."""
        response = request(entries, **kwargs)
        if entries == [first]:
            response["unavailable"] = notices
        return response

    monkeypatch.setattr(fake, "request_pbc", request_with_notices)
    result = run_investigate_stage(
        cfg, budget=budget, top_k=1, i_am_sure_final=True, deterministic_only=True,
        injected_client=fake, verbose=False,
    )
    outcome = result["outcomes_by_lead"]["lead-001"]
    assert outcome["evidence_gaps"] == [{"requested_entry": first, "notice": n} for n in notices]
    assert result["units_spent_total"] == fake.units_charged == budget
    if has_related_entry:
        assert fake.pbc_calls == [[first], [related]]
        assert outcome["verdict"] == "accuse_candidate"
        assert {proof["transaction_id"] for proof in outcome["actor_proof"]} == {related}
    else:
        assert fake.pbc_calls == [[first]]
        assert outcome["verdict"] == "need_more"
        assert "Unresolved" in outcome["proving_or_clearing_summary"]
        assert run_shortlist_stage(cfg, verbose=False)["candidates"] == []
    assert not fake.accuse_calls


def test_team_usage_required_and_missing_cache_is_chargeable(tmp_path, monkeypatch):
    """Neither an unavailable baseline nor a stale request ledger permits a paid pull."""
    monkeypatch.setenv("ALLOW_MAIN_CASE_PBC", "true")
    raw = tmp_path / "raw"
    _, bundles = _build_fixture_dataset(raw, "final")
    cfg = load_final_config(dataset="final", raw_data_dir=raw)
    entry = next(iter(bundles))
    _seed_scan_and_plan(cfg.state_dir, [entry])
    fake = FakeCorteaClient(raw / "cache", bundles)
    kwargs = dict(budget=1, top_k=1, injected_client=fake, deterministic_only=True, i_am_sure_final=True)
    with patch.object(fake, "get_usage", return_value={}):
        with pytest.raises(ValueError, match="metered_units"):
            run_investigate_stage(cfg, **kwargs)
    fake.units_charged = 1
    _atomic_write_json(cfg.state_dir / "investigation_state.json", {"requested_entries": [entry]})
    assert run_investigate_stage(cfg, **kwargs)["units_spent_total"] == 1
    assert not fake.pbc_calls


def test_backup_429_resumes_without_repull(tmp_path, monkeypatch):
    """An empty cached first entry cannot turn a throttled backup into a terminal verdict."""
    from pbc_ai.cortea_client import CorteaAPIError
    monkeypatch.setenv("ALLOW_MAIN_CASE_PBC", "true")
    raw = tmp_path / "raw"
    _, bundles = _build_fixture_dataset(raw, "final")
    cfg = load_final_config(dataset="final", raw_data_dir=raw)
    first, backup = list(bundles)[:2]
    bundles[first] = []
    _seed_scan_and_plan(cfg.state_dir, [first])
    plan = cfg.state_dir / "plan.json"
    data = json.loads(plan.read_text())
    data["items"][0]["backup_entries"] = [backup]
    _atomic_write_json(plan, data)
    fake = FakeCorteaClient(raw / "cache", bundles)
    kwargs = dict(budget=1, top_k=1, injected_client=fake, deterministic_only=True, i_am_sure_final=True)
    request = fake.request_pbc
    def interrupt(ids, **opts):
        if ids == [backup]:
            raise CorteaAPIError(429, "limit")
        return request(ids, **opts)
    with patch.object(fake, "request_pbc", side_effect=interrupt):
        state = run_investigate_stage(cfg, **kwargs)
    assert state["outcomes_by_lead"]["lead-001"]["verdict"] == "interrupted"
    assert run_investigate_stage(cfg, **kwargs)["units_spent_total"] == 1
    assert fake.pbc_calls == [[first], [backup]]


def test_lost_submit_and_withdraw_reconcile_exact_ids(tmp_path, monkeypatch):
    """Lost replies after acceptance recover through standing IDs without repeating either write."""
    cfg, fake, approvals = _submit_fixture(tmp_path, monkeypatch)
    _approvals_with(approvals, lambda cs: cs[0].update(approved=True))
    opts = dict(i_am_sure_final=True, injected_client=fake, verbose=False)
    def lose_after(fn):
        def lost(*args, **kwargs):
            fn(*args, **kwargs)
            raise TimeoutError
        return lost
    with patch.object(fake, "submit_accusation", side_effect=lose_after(fake.submit_accusation)):
        with pytest.raises(TimeoutError):
            run_submit_stage(cfg, approve_file=approvals, **opts)
    run_submit_stage(cfg, approve_file=approvals, **opts)
    assert [r["accusation_id"] for r in fake.list_accusations()] == ["acc-001"]
    with patch.object(fake, "withdraw_accusation", side_effect=lose_after(fake.withdraw_accusation)):
        with pytest.raises(TimeoutError):
            run_withdraw_stage(cfg, accusation_id="acc-001", **opts)
    run_withdraw_stage(cfg, accusation_id="acc-001", **opts)
    run_submit_stage(cfg, approve_file=approvals, **opts)
    assert fake.list_accusations() == []
    assert len(fake.accuse_calls) == len(fake.withdraw_calls) == 1


def test_later_stronger_proof_survives_approval_and_restart(tmp_path, monkeypatch):
    """The highest-ranked lead owns the reasoning, quote, entry and citation before trimming."""
    cfg, fake, approvals = _submit_fixture(tmp_path, monkeypatch)
    entries = [f"GJ-2096-{i:07d}" for i in range(1, 21)]
    weak = _outcome("first", "accuse_candidate", "Elena R. Vance", "500010", entries)
    strong = _outcome("second", "accuse_candidate", "Elena R. Vance", "500010", ["GJ-2096-0000021"])
    did = strong["cited_document_ids"][0]
    strong["exact_quotes"] = [dict(document_id=did, filename="history", quote="approved by Elena")]
    _seed_investigation_state(cfg.state_dir, [weak, strong])
    row = run_shortlist_stage(cfg, verbose=False)["candidates"][0]
    assert row["exact_quotes"] == strong["exact_quotes"]
    assert row["reasoning"].startswith(strong["evidence_reasoning"])
    _approvals_with(approvals, lambda cs: cs[0].update(approved=True))
    for _ in range(2):
        run_submit_stage(cfg, approve_file=approvals, injected_client=fake, i_am_sure_final=True)
    assert len(fake.list_accusations()) == len(fake.accuse_calls) == 1
    assert fake.accuse_calls[0]["document_ids"][0] == did
    assert fake.accuse_calls[0]["transaction_ids"][0] == strong["entries_pulled"][0]


def test_nearby_disposition_is_cited_and_changed_approval_refused(tmp_path, monkeypatch):
    """Reviewed text contains the nearby person's documented role or an explicit unresolved finding."""
    from pbc_ai.final_run import _nearby_dispositions
    from unittest.mock import Mock
    cfg, fake, approvals = _submit_fixture(tmp_path, monkeypatch)
    state_file = cfg.state_dir / "investigation_state.json"
    state = json.loads(state_file.read_text())
    out = state["outcomes_by_lead"]["lead-001"]
    did = out["cited_document_ids"][0]
    staff = Mock()
    staff.find_mentioned_staff.return_value = [
        dict(name=n, person_id=None, employee_id=n) for n in ("Jane Doe", "Alex Smith")]
    out["nearby_dispositions"] = _nearby_dispositions({}, staff, [
        dict(document_id=did, text="Posted by: Jane Doe")], [did], "500010")
    _atomic_write_json(state_file, state)
    run_shortlist_stage(cfg, verbose=False)
    _approvals_with(approvals, lambda cs: cs[0].update(approved=True))
    opts = dict(i_am_sure_final=True, injected_client=fake, approve_file=approvals)
    run_submit_stage(cfg, **opts)
    text = fake.accuse_calls[0]["reasoning"]
    assert f'[{did}] "Posted by: Jane Doe"' in text and "processing the entry" in text
    assert "Alex Smith: unresolved" in text
    out["evidence_reasoning"] += " Revised after sign-off."
    _atomic_write_json(state_file, state)
    with pytest.raises(FinalSafetyError, match="reasoning"):
        run_submit_stage(cfg, **opts)
    out.update(verdict="cleared", model_decision="accuse", prosecutor_confidence=0.1)
    _atomic_write_json(state_file, state)
    result = run_shortlist_stage(cfg)
    assert not result["cleared_count"]
    assert "below_threshold" in result["candidates"][0]["gate_rules"]


def test_competing_writer_stops_before_usage(tmp_path, monkeypatch):
    """A second thread opening the same host lock cannot begin an investigation."""
    from concurrent.futures import ThreadPoolExecutor
    from pbc_ai.final_writer import final_writer
    cfg = load_final_config(dataset="final", raw_data_dir=tmp_path)
    with final_writer(), ThreadPoolExecutor(max_workers=1) as pool:
        competing = pool.submit(run_investigate_stage, cfg=cfg, budget=1, top_k=1)
        with pytest.raises(RuntimeError, match="writer"):
            competing.result()


def test_lost_submit_revised_approval_keeps_original_receipt(tmp_path, monkeypatch):
    """Re-approving revised evidence after a lost response cannot post a second claim."""
    cfg, fake, approvals = _submit_fixture(tmp_path, monkeypatch)
    opts = dict(approve_file=approvals, i_am_sure_final=True, injected_client=fake)
    _approvals_with(approvals, lambda cs: cs[0].update(approved=True))
    sender = fake.submit_accusation
    def post_then_timeout(*args, **kwargs):
        sender(*args, **kwargs)
        raise TimeoutError
    with patch.object(fake, "submit_accusation", side_effect=post_then_timeout):
        with pytest.raises(TimeoutError):
            run_submit_stage(cfg, **opts)
    path = cfg.state_dir / "investigation_state.json"
    state = json.loads(path.read_text())
    state["outcomes_by_lead"]["lead-001"]["evidence_reasoning"] += " Revised text."
    _atomic_write_json(path, state)
    run_shortlist_stage(cfg)
    _approvals_with(approvals, lambda cs: cs[0].update(approved=True))
    run_submit_stage(cfg, **opts)
    receipt = json.loads((cfg.state_dir / "submissions.json").read_text())["submitted"][0]
    assert receipt["reasoning"] == fake.accuse_calls[0]["reasoning"]
    assert len(fake.accuse_calls) == len(fake.list_accusations()) == 1


def test_charged_pull_then_lost_download_reconciles_before_restart(tmp_path, monkeypatch):
    """An ambiguous singleton request checkpoints actual usage and resumes at cap from cache."""
    monkeypatch.setenv("ALLOW_MAIN_CASE_PBC", "true")
    raw = tmp_path / "raw"
    _, bundles = _build_fixture_dataset(raw, "final")
    cfg = load_final_config(dataset="final", raw_data_dir=raw)
    _seed_scan_and_plan(cfg.state_dir, list(bundles)[:2])
    fake = FakeCorteaClient(raw / "cache", bundles)
    kwargs = dict(budget=1, top_k=2, injected_client=fake, deterministic_only=True, i_am_sure_final=True)
    send = fake.request_pbc
    def lose_download(*args, **opts):
        send(*args, **opts)
        raise TimeoutError("document download interrupted")
    with patch.object(fake, "request_pbc", side_effect=lose_download):
        with pytest.raises(TimeoutError):
            run_investigate_stage(cfg, **kwargs)
    state = json.loads((cfg.state_dir / "investigation_state.json").read_text())
    assert state["units_spent_total"] == 1 and not state["outcomes_by_lead"]
    assert run_investigate_stage(cfg, **kwargs)["units_spent_total"] == 1
    assert len(fake.pbc_calls) == 1


def test_entries_file_order_logging_and_entries_only(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """`--entries-file` preserves file order, logs pulls with notes, and `--entries-only` blocks planner leads."""
    monkeypatch.setenv("ALLOW_MAIN_CASE_PBC", "true")
    raw_dir = tmp_path / "raw_data"
    _, bundles = _build_fixture_dataset(raw_dir, "final")
    cfg = load_final_config(dataset="final", raw_data_dir=raw_dir)
    entries_path = tmp_path / "wave1.txt"
    entries_path.write_text(
        "# Wave 1 explicit list\n"
        "\n"
        "GJ-2096-0000003  # third entry first\n"
        "GJ-2096-0000001  # first entry second\n"
        "GJ-2096-0000003  # duplicate in file should be deduped\n",
        encoding="utf-8",
    )

    # 1. Works with `--entries-only` even before scan/plan exist, and pulls only file entries in exact order
    fake = FakeCorteaClient(raw_dir / "pbc_cache" / "final", bundles)
    state = run_investigate_stage(
        cfg,
        budget=10,
        entries_file=entries_path,
        entries_only=True,
        i_am_sure_final=True,
        deterministic_only=True,
        injected_client=fake,
        verbose=False,
    )
    assert fake.pbc_calls == [["GJ-2096-0000003"], ["GJ-2096-0000001"]]
    assert fake.units_charged == 2
    assert state["units_spent_total"] == 2
    assert state["entries_only"] is True
    assert set(state["outcomes_by_lead"]) == {"entry-GJ-2096-0000003", "entry-GJ-2096-0000001"}

    pull_lines = [
        json.loads(line)
        for line in (cfg.state_dir / "pull_log.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert [row["entry_number"] for row in pull_lines] == ["GJ-2096-0000003", "GJ-2096-0000001"]
    assert [row["note"] for row in pull_lines] == ["third entry first", "first entry second"]
    assert [row["status"] for row in pull_lines] == ["paid", "paid"]

    # 2. Even when plan.json exists with extra leads, `--entries-only` refuses to add planner picks
    _seed_scan_and_plan(
        cfg.state_dir,
        ["GJ-2096-0000001", "GJ-2096-0000002", "GJ-2096-0000003", "GJ-2096-0000004"],
    )
    run_investigate_stage(
        cfg,
        budget=10,
        entries_file=entries_path,
        entries_only=True,
        i_am_sure_final=True,
        deterministic_only=True,
        injected_client=fake,
        verbose=False,
    )
    assert fake.pbc_calls == [["GJ-2096-0000003"], ["GJ-2096-0000001"]]
    assert fake.units_charged == 2

    # 3. Without `--entries-only`, planner leads are appended after explicit entries without re-pulling paid ones
    state_plus = run_investigate_stage(
        cfg,
        budget=10,
        top_k=4,
        entries_file=entries_path,
        entries_only=False,
        i_am_sure_final=True,
        deterministic_only=True,
        injected_client=fake,
        verbose=False,
    )
    assert fake.pbc_calls == [
        ["GJ-2096-0000003"],
        ["GJ-2096-0000001"],
        ["GJ-2096-0000002"],
        ["GJ-2096-0000004"],
    ]
    assert state_plus["units_spent_total"] == 4


@pytest.mark.parametrize("mode,rejected_charge", [("plan", 0), ("entries_file", 0), ("entries_only", 1)])
def test_investigate_skips_too_broad_and_keeps_pulling(tmp_path, monkeypatch, mode, rejected_charge):
    """The runner logs a singleton rejection and uses the team total for any charge."""
    monkeypatch.setenv("ALLOW_MAIN_CASE_PBC", "true")
    raw_dir = tmp_path / "raw_data"
    _, bundles = _build_fixture_dataset(raw_dir, "final")
    cfg = load_final_config(dataset="final", raw_data_dir=raw_dir)
    rejected, next_entry = "GJ-2096-0000001", "GJ-2096-0000003"
    notice = {"reference": rejected, "status": "unavailable", "reason": "too_broad"}

    class RejectingClient(FakeCorteaClient):
        def request_pbc(self, transaction_ids, confirm_live=False, *, chunk_size=None, download_documents=False):
            """Return a scope rejection for the first entry and real fixture evidence for the next."""
            assert chunk_size == len(transaction_ids) == 1
            if transaction_ids == [rejected]:
                self.pbc_calls.append(transaction_ids)
                self.units_charged += rejected_charge
                return {"documents": [], "unavailable": [notice], "metered_units_spent": 0}
            return super().request_pbc(
                transaction_ids, confirm_live, chunk_size=chunk_size, download_documents=download_documents
            )

    fake = RejectingClient(raw_dir / "pbc_cache" / "final", bundles)
    if mode == "plan":
        _seed_scan_and_plan(cfg.state_dir, [rejected, next_entry])
        plan_path = cfg.state_dir / "plan.json"
        plan = json.loads(plan_path.read_text())
        plan["items"][0]["backup_entries"] = [next_entry]
        _atomic_write_json(plan_path, plan)
    elif mode == "entries_file":
        _seed_scan_and_plan(cfg.state_dir, [next_entry])
    entries_path = None
    if mode != "plan":
        entries_path = tmp_path / "entries.txt"
        entries_path.write_text(f"{rejected}\n" + (f"{next_entry}\n" if mode == "entries_only" else ""))

    state = run_investigate_stage(
        cfg,
        budget=3,
        top_k=1 if mode != "entries_only" else None,
        entries_file=entries_path,
        entries_only=mode == "entries_only",
        i_am_sure_final=True,
        deterministic_only=True,
        injected_client=fake,
        verbose=False,
    )
    assert fake.pbc_calls == [[rejected], [next_entry]]
    assert state["stop_reason"] is None
    assert state["requested_entries"] == [next_entry]
    assert state["units_spent_total"] == rejected_charge + 1
    first, second = state["pull_log"]
    assert (first["entry_number"], first["status"], first["step_units"]) == (
        rejected, "skipped_too_broad", rejected_charge,
    )
    assert (second["entry_number"], second["status"], second["step_units"]) == (next_entry, "paid", 1)
    affected = state["outcomes_by_lead"]["lead-001" if mode == "plan" else f"entry-{rejected}"]
    assert affected["evidence_gaps"] == [{"requested_entry": rejected, "notice": notice}]
    if mode != "plan":
        assert affected["verdict"] == "pbc_too_broad"


def test_entries_file_dedupes_already_paid_pulls_in_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Entries already paid in investigation_state.json (evaluated or requested_entries) are never re-pulled."""
    monkeypatch.setenv("ALLOW_MAIN_CASE_PBC", "true")
    raw_dir = tmp_path / "raw_data"
    _, bundles = _build_fixture_dataset(raw_dir, "final")
    cfg = load_final_config(dataset="final", raw_data_dir=raw_dir)
    cfg.state_dir.mkdir(parents=True, exist_ok=True)

    # Seed state with:
    # - GJ-2096-0000001 already evaluated under a prior planner lead
    # - GJ-2096-0000002 recorded in requested_entries (even without cache file on disk)
    _atomic_write_json(
        cfg.state_dir / "investigation_state.json",
        {
            "stage": "investigate",
            "dataset": "final",
            "units_spent_total": 2,
            "requested_entries": ["GJ-2096-0000001", "GJ-2096-0000002"],
            "outcomes_by_lead": {
                "lead-001": _outcome(
                    "lead-001", "accuse_candidate", "Elena R. Vance", "500010", ["GJ-2096-0000001"]
                )
            },
        },
    )
    entries_path = tmp_path / "wave_dedupe.txt"
    entries_path.write_text(
        "GJ-2096-0000001 # already evaluated\n"
        "GJ-2096-0000002 # already in requested_entries\n"
        "GJ-2096-0000004 # genuinely new\n",
        encoding="utf-8",
    )

    fake = FakeCorteaClient(raw_dir / "pbc_cache" / "final", bundles)
    fake.units_charged = 2

    state = run_investigate_stage(
        cfg,
        budget=5,
        entries_file=entries_path,
        entries_only=True,
        i_am_sure_final=True,
        deterministic_only=True,
        injected_client=fake,
        verbose=False,
    )
    assert fake.pbc_calls == [["GJ-2096-0000004"]]
    assert fake.units_charged == 3
    assert state["units_spent_total"] == 3
    assert [e["status"] for e in state["pull_log"]] == [
        "skipped_already_paid",
        "skipped_already_paid",
        "paid",
    ]


def test_entries_file_respects_unit_ceiling_and_cli_dry_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`--entries-file` enforces unit ceiling before spending and stops in file order at the cap."""
    monkeypatch.setenv("ALLOW_MAIN_CASE_PBC", "true")
    raw_dir = tmp_path / "raw_data"
    _, bundles = _build_fixture_dataset(raw_dir, "final")
    entries_path = tmp_path / "wave_cap.txt"
    entries_path.write_text(
        "GJ-2096-0000004 # first\n"
        "GJ-2096-0000002 # second\n"
        "GJ-2096-0000001 # third (over ceiling)\n"
        "GJ-2096-0000003 # fourth (over ceiling)\n",
        encoding="utf-8",
    )

    cfg = load_final_config(dataset="final", raw_data_dir=raw_dir, unit_ceiling=2)
    fake = FakeCorteaClient(raw_dir / "pbc_cache" / "final", bundles)

    # Budget above ceiling is refused before spending any unit
    with pytest.raises(FinalSafetyError, match="ceiling"):
        run_investigate_stage(
            cfg,
            budget=3,
            entries_file=entries_path,
            entries_only=True,
            i_am_sure_final=True,
            deterministic_only=True,
            injected_client=fake,
            verbose=False,
        )
    assert fake.pbc_calls == []

    # Omitting budget with --entries-only defaults to unit_ceiling (2) and stops cleanly at 2 pulls in order
    state = run_investigate_stage(
        cfg,
        entries_file=entries_path,
        entries_only=True,
        i_am_sure_final=True,
        deterministic_only=True,
        injected_client=fake,
        verbose=False,
    )
    assert fake.pbc_calls == [["GJ-2096-0000004"], ["GJ-2096-0000002"]]
    assert fake.units_charged == 2
    assert state["units_spent_total"] == 2
    assert state["stop_reason"] in {"budget_reached", "unit_ceiling_reached"}

    # CLI dry-run works cleanly with --entries-file --entries-only without requiring --top or --budget
    rc = main(
        [
            "investigate",
            "--dataset",
            "final",
            "--raw-data-dir",
            str(raw_dir),
            "--entries-file",
            str(entries_path),
            "--entries-only",
            "--unit-ceiling",
            "2",
            "--dry-run",
        ]
    )
    assert rc == 0


def test_entries_file_refuses_unknown_entry_before_spending(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Any Entry number absent from the downloaded ledger aborts before spending a single unit."""
    monkeypatch.setenv("ALLOW_MAIN_CASE_PBC", "true")
    raw_dir = tmp_path / "raw_data"
    _, bundles = _build_fixture_dataset(raw_dir, "final")
    cfg = load_final_config(dataset="final", raw_data_dir=raw_dir)
    entries_path = tmp_path / "wave_bad.txt"
    entries_path.write_text(
        "GJ-2096-0000001 # valid entry\n"
        "GJ-2096-9999999 # typo not in ledger\n",
        encoding="utf-8",
    )
    fake = FakeCorteaClient(raw_dir / "pbc_cache" / "final", bundles)

    with pytest.raises(FinalSafetyError, match="GJ-2096-9999999"):
        run_investigate_stage(
            cfg,
            budget=5,
            entries_file=entries_path,
            entries_only=True,
            i_am_sure_final=True,
            deterministic_only=True,
            injected_client=fake,
            verbose=False,
        )
    assert fake.pbc_calls == []
    assert fake.units_charged == 0

    # CLI exits with safety-block code 2 even in --dry-run
    rc = main(
        [
            "investigate",
            "--dataset",
            "final",
            "--raw-data-dir",
            str(raw_dir),
            "--entries-file",
            str(entries_path),
            "--entries-only",
            "--budget",
            "5",
            "--dry-run",
        ]
    )
    assert rc == 2


def test_entries_file_resume_after_crash_does_not_repay(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A crash after a paid pull and before evaluation persists resumes from cache without repaying."""
    from pbc_ai import final_run

    monkeypatch.setenv("ALLOW_MAIN_CASE_PBC", "true")
    raw_dir = tmp_path / "raw_data"
    _, bundles = _build_fixture_dataset(raw_dir, "final")
    cfg = load_final_config(dataset="final", raw_data_dir=raw_dir)
    entries_path = tmp_path / "wave_crash.txt"
    entries_path.write_text(
        "GJ-2096-0000003 # first\n"
        "GJ-2096-0000001 # crashes during evaluation after paid pull\n"
        "GJ-2096-0000004 # third\n",
        encoding="utf-8",
    )
    fake = FakeCorteaClient(raw_dir / "pbc_cache" / "final", bundles)

    original_eval = final_run.FinalLeadInvestigator.evaluate
    crashed = {"done": False}

    def crash_on_second_entry(self, **kwargs):
        if kwargs.get("entries_pulled") == ["GJ-2096-0000001"] and not crashed["done"]:
            crashed["done"] = True
            raise RuntimeError("Simulated crash after paid pull before evaluation finished")
        return original_eval(self, **kwargs)

    monkeypatch.setattr(final_run.FinalLeadInvestigator, "evaluate", crash_on_second_entry)
    with pytest.raises(RuntimeError, match="Simulated crash"):
        run_investigate_stage(
            cfg,
            budget=5,
            entries_file=entries_path,
            entries_only=True,
            i_am_sure_final=True,
            deterministic_only=True,
            injected_client=fake,
            verbose=False,
        )

    # Entries #1 and #2 were paid and checkpointed before the crash
    saved = json.loads((cfg.state_dir / "investigation_state.json").read_text(encoding="utf-8"))
    assert set(saved["requested_entries"]) == {"GJ-2096-0000003", "GJ-2096-0000001"}
    assert saved["units_spent_total"] == 2
    assert "entry-GJ-2096-0000003" in saved["outcomes_by_lead"]
    assert "entry-GJ-2096-0000001" not in saved["outcomes_by_lead"]
    assert fake.pbc_calls == [["GJ-2096-0000003"], ["GJ-2096-0000001"]]

    # Re-run exact same command after recovery: #1 skipped, #2 evaluated from cache (0 units), #3 pulled
    monkeypatch.setattr(final_run.FinalLeadInvestigator, "evaluate", original_eval)
    resumed = run_investigate_stage(
        cfg,
        budget=5,
        entries_file=entries_path,
        entries_only=True,
        i_am_sure_final=True,
        deterministic_only=True,
        injected_client=fake,
        verbose=False,
    )
    assert fake.pbc_calls == [["GJ-2096-0000003"], ["GJ-2096-0000001"], ["GJ-2096-0000004"]]
    assert fake.units_charged == 3
    assert resumed["units_spent_total"] == 3
    assert set(resumed["outcomes_by_lead"]) == {
        "entry-GJ-2096-0000003",
        "entry-GJ-2096-0000001",
        "entry-GJ-2096-0000004",
    }
