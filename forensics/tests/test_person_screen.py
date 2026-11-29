"""Synthetic unit tests for the deterministic per-person authority screen (`forensics/person_screen.py`).

Overview:
    Exercises all six person-screen measures, tolerant header/file discovery, graceful skips
    when record files are absent, ``as_leads()`` scanner-shape output, ``reopen_candidates()``
    audit of cleared leads, JSON persistence, and parameterized ClickHouse store helpers using
    compact synthetic datasets (zero external APIs, zero model calls).
"""

from __future__ import annotations

import csv
import json
from pathlib import Path
from typing import Any

import pytest

from forensics.person_screen import (
    PERSON_SCREEN_COLUMNS,
    PERSON_SCREEN_TABLE,
    as_leads,
    build_person_screen_ch_rows,
    load_person_screen_to_clickhouse,
    query_person_screen,
    reopen_candidates,
    run_person_screen,
)


def _write_csv(path: Path, headers: list[str], rows: list[list[Any]], *, preamble: bool = True) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        if preamble:
            w.writerow(["Record", path.stem])
            w.writerow(["Source", "Synthetic Test Co"])
            w.writerow([])
        w.writerow(headers)
        for r in rows:
            w.writerow(r)


def _make_base_dataset(tmp_path: Path, *, name: str = "synth") -> Path:
    ds = tmp_path / name
    (ds / "records").mkdir(parents=True, exist_ok=True)
    return ds


def _write_index(ds: Path, entries: list[tuple[str, str, str]]) -> None:
    _write_csv(
        ds / "records/index.csv",
        ["path", "kind", "subject ids", "title"],
        [[p, k, "all", t] for p, k, t in entries],
        preamble=False,
    )


def _ledger_headers() -> list[str]:
    return [
        "Entry number",
        "Line",
        "Posting date",
        "Source",
        "Document number",
        "Memo",
        "Account",
        "Debit",
        "Credit",
        "Preparer",
        "Approver",
        "Status",
        "Company",
        "Preparer ID",
        "Approver ID",
    ]


def _tx_pair(
    en: str,
    date_str: str,
    source: str,
    doc_no: str,
    memo: str,
    amount: float,
    prep: tuple[str, str],
    appr: tuple[str, str],
    dr_acct: str = "EXP 001 Operating expense",
    cr_acct: str = "CASH 001 Operating bank",
) -> list[list[Any]]:
    return [
        [en, 1, date_str, source, doc_no, memo, dr_acct, f"{amount:.2f}", "", prep[1], appr[1], "posted", "Synthetic Test Co", prep[0], appr[0]],
        [en, 2, date_str, source, doc_no, memo, cr_acct, "", f"{amount:.2f}", prep[1], appr[1], "posted", "Synthetic Test Co", prep[0], appr[0]],
    ]


def test_self_approval_three_day_vs_full_year_delegation_and_reopen(tmp_path: Path) -> None:
    """Three-day delegation with 70 self-approvals is flagged; full-year delegation is covered."""
    ds = _make_base_dataset(tmp_path, name="deleg_case")
    _write_csv(
        ds / "records/company/staff-directory.csv",
        ["Person ID", "Employee no", "Name", "Title", "Department", "Site", "Manager"],
        [
            ["p-001", "1001", "Alice Controller", "Financial controller", "Finance", "HQ", ""],
            ["p-002", "1002", "Bob ShortWindow", "General ledger accountant", "Finance", "HQ", "p-001"],
            ["p-003", "1003", "Carol FullYear", "Finance manager", "Finance", "HQ", "p-001"],
            ["p-004", "1004", "Dan Clean", "Production technician", "Ops", "HQ", "p-001"],
        ],
    )
    _write_csv(
        ds / "records/authority_matrix/all.csv",
        ["Role", "Title", "Approval limit", "Scope"],
        [
            ["controller", "Financial controller", "Unlimited", "all"],
            ["fin_mgr", "Finance manager", "50000.00", "own function"],
            ["gl", "General ledger accountant", "0.00", "own function"],
            ["staff", "Production technician", "0.00", "none"],
        ],
    )
    _write_csv(
        ds / "records/delegations/all.csv",
        ["From", "To", "Valid from", "Valid to", "Scope"],
        [
            # Bob only has a single 3-day window!
            ["Alice Controller (p-001)", "Bob ShortWindow (p-002)", "2025-01-29", "2025-01-31", "period-end close"],
            # Carol has a full-year standing delegation (plain-name format too!)
            ["Alice Controller", "Carol FullYear", "2025-01-01", "2025-12-31", "standing journal approval"],
        ],
    )
    _write_index(
        ds,
        [
            ("company/staff-directory.csv", "company", "Staff directory"),
            ("authority_matrix/all.csv", "authority_matrix", "Authority matrix"),
            ("delegations/all.csv", "delegations", "Delegations register"),
        ],
    )

    rows: list[list[Any]] = []
    # Bob: 3 close accruals inside his 3-day window + 67 wires across the rest of the year outside window
    for i in range(3):
        rows.extend(
            _tx_pair(
                f"GJ-2025-{100+i:05d}",
                f"2025-01-{29+i:02d}",
                "General",
                f"ACC-{i}",
                "Accrual - utilities 2025-01",
                1200.0,
                ("p-002", "Bob ShortWindow"),
                ("p-002", "Bob ShortWindow"),
            )
        )
    for i in range(67):
        month = (i % 11) + 2
        day = (i % 20) + 1
        rows.extend(
            _tx_pair(
                f"GJ-2025-{200+i:05d}",
                f"2025-{month:02d}-{day:02d}",
                "General",
                f"WIRE-{i}",
                f"Wire payment - Shell Co {i % 3} settlement of account",
                4500.0 + i,
                ("p-002", "Bob ShortWindow"),
                ("p-002", "Bob ShortWindow"),
            )
        )
    # Carol: 40 self-approvals across the entire year — ALL covered by her full-year standing delegation
    for i in range(40):
        month = (i % 12) + 1
        day = (i % 25) + 1
        rows.extend(
            _tx_pair(
                f"GJ-2025-{500+i:05d}",
                f"2025-{month:02d}-{day:02d}",
                "General",
                f"WIR-C-{i}",
                "Wire payment - Legit Vendor Inc settlement of account",
                8000.0,
                ("p-003", "Carol FullYear"),
                ("p-003", "Carol FullYear"),
            )
        )
    _write_csv(ds / "ledger.csv", _ledger_headers(), rows, preamble=False)

    out_file = tmp_path / "out" / "person_screen.json"
    res = run_person_screen(ds, output_path=out_file, write_json=True)
    assert out_file.is_file()
    saved = json.loads(out_file.read_text(encoding="utf-8"))
    assert saved["total_people"] == 4

    by_id = {p["person_id"]: p for p in res["people"]}
    bob = by_id["p-002"]
    carol = by_id["p-003"]
    dan = by_id["p-004"]

    assert bob["rank"] == 1
    assert bob["flagged"] is True
    assert bob["measures"]["self_approvals"]["total_count"] == 70
    assert bob["measures"]["self_approvals"]["outside_date_window_count"] == 67
    assert bob["measures"]["self_approvals"]["covered_count"] == 3
    assert bob["measures"]["self_approvals"]["distinct_payee_count"] == 3
    assert bob["decisive_recommendation"]["entry_number"] != ""

    # Carol is covered by her full-year delegation and MUST NOT be flagged for uncovered self-approvals
    assert carol["measures"]["self_approvals"]["total_count"] == 40
    assert carol["measures"]["self_approvals"]["covered_count"] == 40
    assert carol["measures"]["self_approvals"]["uncovered_count"] == 0
    assert carol["flagged"] is False

    assert dan["flagged"] is False
    assert dan["total_score"] == 0.0

    # Check as_leads() scanner dict shape
    leads = as_leads(res, top_n=10)
    assert len(leads) == 1
    lead = leads[0]
    assert lead["primary_person"]["person_id"] == "p-002"
    assert "uncovered_authority" in lead["typologies"]
    assert "uncovered_self_approval" in lead["typologies"]
    assert lead["diagnostic_transaction_ids"]
    assert lead["recommended_pbc"]["entry_number"]

    # Check reopen_candidates(): Bob cleared "by delegation" MUST reopen; Carol MUST NOT reopen
    cleared = [
        {
            "lead_id": "lead-002",
            "title": "Self-approval Bob ShortWindow",
            "primary_person": {"person_id": "p-002", "employee_id": "1002", "name": "Bob ShortWindow"},
            "cleared_reason": "Cleared by delegations/all.csv standing period-end delegation.",
        },
        {
            "lead_id": "lead-003",
            "title": "Self-approval Carol FullYear",
            "primary_person": {"person_id": "p-003", "employee_id": "1003", "name": "Carol FullYear"},
            "cleared_reason": "Cleared by delegations/all.csv full-year standing delegation.",
        },
    ]
    reopened = reopen_candidates(cleared, res)
    assert len(reopened) == 1
    assert reopened[0]["original_lead_id"] == "lead-002"
    assert "self_approvals" in reopened[0]["unaddressed_measures"]
    assert "outside" in reopened[0]["reopen_reason"].lower()


def test_over_limit_out_of_scope_and_access_rights_mismatch(tmp_path: Path) -> None:
    """Tests over-limit approval, out-of-scope expense approval, and missing access right."""
    ds = _make_base_dataset(tmp_path, name="auth_access_case")
    _write_csv(
        ds / "records/company/staff-directory.csv",
        ["Person ID", "Employee no", "Name", "Title", "Department", "Site", "Manager"],
        [
            ["p-010", "2010", "Elena Buyer", "Buyer", "Procurement", "HQ", ""],
            ["p-011", "2011", "Frank SalesMgr", "Sales manager", "Sales", "HQ", ""],
            ["p-012", "2012", "Grace OpsTech", "Ops technician", "Operations", "HQ", ""],
            ["p-013", "2013", "Henry Clerk", "General ledger accountant", "Finance", "HQ", ""],
        ],
    )
    _write_csv(
        ds / "records/authority_matrix/all.csv",
        ["Role", "Title", "Approval limit", "Scope"],
        [
            ["buyer", "Buyer", "5000.00", "own function"],
            ["sales_mgr", "Sales manager", "25000.00", "own function"],
            ["ops", "Ops technician", "0.00", "none"],
            ["gl", "General ledger accountant", "0.00", "own function"],
        ],
    )
    _write_csv(
        ds / "records/access_rights/all.csv",
        ["Role", "Title", "Right"],
        [
            ["gl", "General ledger accountant", "post manual journals"],
            ["buyer", "Buyer", "enter supplier invoices"],
            ["sales_mgr", "Sales manager", "submit expense claims"],
            ["ops", "Ops technician", "submit expense claims"],
        ],
    )
    _write_index(
        ds,
        [
            ("company/staff-directory.csv", "company", "Staff directory"),
            ("authority_matrix/all.csv", "authority_matrix", "Authority matrix"),
            ("access_rights/all.csv", "access_rights", "Access rights"),
        ],
    )

    rows: list[list[Any]] = []
    # Elena (Buyer, limit 5k) approves a 40k AP invoice with no delegation
    rows.extend(
        _tx_pair(
            "GJ-2025-00001",
            "2025-03-10",
            "Accounts Payable",
            "INV-900",
            "Mega Vendor LLC inv INV-900",
            40000.0,
            ("p-013", "Henry Clerk"),
            ("p-010", "Elena Buyer"),
        )
    )
    # Frank (Sales manager, own function) approves Grace's (Operations) expense claim outside his dept/chain
    rows.extend(
        _tx_pair(
            "GJ-2025-00002",
            "2025-03-12",
            "Expense Claims",
            "EC-101",
            "Expense claim EC-101 employee 2012",
            850.0,
            ("p-012", "Grace OpsTech"),
            ("p-011", "Frank SalesMgr"),
        )
    )
    # Grace (Ops technician, no 'post manual journals' right) prepares a manual General journal
    rows.extend(
        _tx_pair(
            "GJ-2025-00003",
            "2025-03-15",
            "General",
            "MAN-77",
            "Manual write-off adjustment",
            15000.0,
            ("p-012", "Grace OpsTech"),
            ("p-011", "Frank SalesMgr"),
        )
    )
    _write_csv(ds / "ledger.csv", _ledger_headers(), rows, preamble=False)

    res = run_person_screen(ds, write_json=False)
    by_id = {p["person_id"]: p for p in res["people"]}

    assert by_id["p-010"]["measures"]["over_limit_and_out_of_scope"]["above_limit_count"] == 1
    assert by_id["p-010"]["flagged"] is True

    assert by_id["p-011"]["measures"]["over_limit_and_out_of_scope"]["out_of_scope_count"] == 1
    assert by_id["p-011"]["flagged"] is True

    assert by_id["p-012"]["measures"]["access_rights_mismatch"]["count"] == 1
    assert "post_manual_journal" in by_id["p-012"]["measures"]["access_rights_mismatch"]["action_types"]
    assert res["measure_status"]["access_rights_mismatch"]["uncertainty"]


def test_related_party_late_disclosure_share_register_payroll_and_concentration(tmp_path: Path) -> None:
    """Tests direct payee match, late disclosure, share register, payroll oddities, and peer concentration."""
    ds = _make_base_dataset(tmp_path, name="all_measures_case")
    _write_csv(
        ds / "records/company/staff-directory.csv",
        ["Person ID", "Employee no", "Name", "Title", "Department", "Site", "Manager"],
        [
            ["p-101", "3101", "Irene LateDisc", "Engineer", "Eng", "HQ", ""],
            ["p-102", "3102", "Jack ShareOwner", "Manager", "Ops", "HQ", ""],
            ["p-103", "3103", "Kira GhostPay", "Technician", "Ops", "HQ", ""],
            ["p-104", "3104", "Liam GapPay", "Technician", "Ops", "HQ", ""],
            ["p-105", "3105", "Mona ClerkA", "AP Clerk", "Finance", "HQ", ""],
            ["p-106", "3106", "Noah ClerkB", "AP Clerk", "Finance", "HQ", ""],
            ["p-107", "3107", "Owen Steady", "Technician", "Ops", "HQ", ""],
        ],
    )
    _write_csv(
        ds / "records/disclosures/all.csv",
        ["Filed on", "Employee", "Supplier", "Supplier ID", "Nature"],
        [
            ["2025-06-01", "Irene LateDisc (p-101)", "Shadow Parts LLC", "sup-1", "Spouse owns supplier"],
        ],
    )
    _write_csv(
        ds / "records/share_register/all.csv",
        ["Holder", "Class", "Shares", "Par value", "Paid in", "Acquired on"],
        [
            ["Jack ShareOwner", "common", "5000", "10.00", "50000.00", "2023-01-01"],
        ],
    )
    _write_index(
        ds,
        [
            ("company/staff-directory.csv", "company", "Staff directory"),
            ("disclosures/all.csv", "disclosures", "Disclosures register"),
            ("share_register/all.csv", "share_register", "Share register"),
        ],
    )

    rows: list[list[Any]] = []
    # Direct non-payroll wire to Irene + pre-disclosure supplier invoice to Shadow Parts LLC
    rows.extend(
        _tx_pair(
            "GJ-2025-01001",
            "2025-02-10",
            "General",
            "W-1",
            "Wire payment - Irene LateDisc settlement of account",
            9500.0,
            ("p-105", "Mona ClerkA"),
            ("p-102", "Jack ShareOwner"),
        )
    )
    rows.extend(
        _tx_pair(
            "GJ-2025-01002",
            "2025-03-01",
            "Accounts Payable",
            "INV-SP-1",
            "Shadow Parts LLC inv INV-SP-1",
            12000.0,
            ("p-105", "Mona ClerkA"),
            ("p-101", "Irene LateDisc"),
        )
    )
    # Payroll: Owen paid 6 straight months (sets monthly baseline); Kira has final pay in March then paid in April & May; Liam skips March-April then resumes May
    for m in range(1, 7):
        rows.extend(
            _tx_pair(
                f"GJ-2025-020{m:02d}",
                f"2025-{m:02d}-25",
                "Payroll",
                f"PAYSLIP-2025-{m:02d}-3107",
                f"Payroll 2025-{m:02d} employee 3107",
                4000.0,
                ("p-105", "Mona ClerkA"),
                ("p-102", "Jack ShareOwner"),
            )
        )
    for m, memo in [
        (1, "Payroll 2025-01 employee 3103"),
        (2, "Payroll 2025-02 employee 3103"),
        (3, "Payroll 2025-03 employee 3103 final pay"),
        (4, "Payroll 2025-04 employee 3103"),
        (5, "Payroll 2025-05 employee 3103"),
    ]:
        rows.extend(
            _tx_pair(
                f"GJ-2025-021{m:02d}",
                f"2025-{m:02d}-25",
                "Payroll",
                f"PAYSLIP-2025-{m:02d}-3103",
                memo,
                4200.0,
                ("p-105", "Mona ClerkA"),
                ("p-102", "Jack ShareOwner"),
            )
        )
    for m in (1, 2, 5, 6):
        rows.extend(
            _tx_pair(
                f"GJ-2025-022{m:02d}",
                f"2025-{m:02d}-25",
                "Payroll",
                f"PAYSLIP-2025-{m:02d}-3104",
                f"Payroll 2025-{m:02d} employee 3104",
                3900.0,
                ("p-105", "Mona ClerkA"),
                ("p-102", "Jack ShareOwner"),
            )
        )

    # Counterparty concentration: Mona and Noah are both AP Clerks with equal overall volume (~12 each),
    # but Mona handles 6/6 (100%) of "Exclusive Vendor Co" while Noah handles general vendors!
    for i in range(6):
        rows.extend(
            _tx_pair(
                f"GJ-2025-030{i:02d}",
                f"2025-0{(i%6)+1}-10",
                "Accounts Payable",
                f"INV-EX-{i}",
                f"Exclusive Vendor Co inv INV-EX-{i}",
                3000.0,
                ("p-105", "Mona ClerkA"),
                ("p-102", "Jack ShareOwner"),
            )
        )
        rows.extend(
            _tx_pair(
                f"GJ-2025-031{i:02d}",
                f"2025-0{(i%6)+1}-11",
                "Accounts Payable",
                f"INV-G1-{i}",
                f"General Vendor {i} Inc inv INV-G1-{i}",
                2000.0,
                ("p-105", "Mona ClerkA"),
                ("p-102", "Jack ShareOwner"),
            )
        )
    for i in range(12):
        rows.extend(
            _tx_pair(
                f"GJ-2025-032{i:02d}",
                f"2025-0{(i%6)+1}-12",
                "Accounts Payable",
                f"INV-G2-{i}",
                f"General Vendor {i} Inc inv INV-G2-{i}",
                2000.0,
                ("p-106", "Noah ClerkB"),
                ("p-102", "Jack ShareOwner"),
            )
        )
    _write_csv(ds / "ledger.csv", _ledger_headers(), rows, preamble=False)

    res = run_person_screen(ds, write_json=False)
    by_id = {p["person_id"]: p for p in res["people"]}

    # Irene: direct payee match + active related-party approval + late disclosure
    irene_rp = by_id["p-101"]["measures"]["self_or_related_party_payments"]
    assert irene_rp["payee_match_count"] == 1
    assert irene_rp["active_related_party_count"] == 1
    assert irene_rp["late_disclosure_count"] == 1
    assert by_id["p-101"]["flagged"] is True

    # Reopen test for disclosure clearing
    reopened_disc = reopen_candidates(
        [
            {
                "lead_id": "cleared-disc-1",
                "primary_person": {"person_id": "p-101", "name": "Irene LateDisc"},
                "cleared_reason": "Disclosed outside interest in disclosures/all.csv.",
            }
        ],
        res,
    )
    assert len(reopened_disc) == 1
    assert "self_or_related_party_payments" in reopened_disc[0]["unaddressed_measures"]

    # Jack: share register match
    assert by_id["p-102"]["measures"]["self_or_related_party_payments"]["share_register_match"] is True

    # Kira: 2 payslips after final pay; Liam: 1 multi-month gap resumption; Owen: clean
    assert by_id["p-103"]["measures"]["payroll_oddities"]["post_exit_count"] == 2
    assert by_id["p-104"]["measures"]["payroll_oddities"]["gap_count"] == 1
    assert by_id["p-107"]["measures"]["payroll_oddities"]["entry_count"] == 0
    assert by_id["p-107"]["flagged"] is False

    # Mona: concentrated on Exclusive Vendor Co vs peer Noah
    mona_cc = by_id["p-105"]["measures"]["counterparty_concentration"]
    assert mona_cc["flagged_counterparty_count"] >= 1
    assert mona_cc["counterparties"][0]["counterparty"] == "Exclusive Vendor Co"
    assert mona_cc["counterparties"][0]["concentration_ratio"] >= 1.75


def test_tolerant_alternate_headers_and_missing_records_never_crash(tmp_path: Path) -> None:
    """Alternate punctuation/case headers and missing record files skip gracefully without crashing."""
    ds = _make_base_dataset(tmp_path, name="alt_headers")
    # Deliberately omit authority_matrix, delegations, access_rights, disclosures, share_register
    _write_csv(
        ds / "ledger.csv",
        ["entry_no", "post-date", "journal_source", "doc_ref", "narration", "gl_account", "dr", "cr", "prepared_by", "approved_by"],
        [
            ["TX-2024-01", "2024-05-01", "General", "D1", "Wire payment - Odd Vendor Co", "EXP", "5000.00", "", "Zoe Solo", "Zoe Solo"],
            ["TX-2024-01", "2024-05-01", "General", "D1", "Wire payment - Odd Vendor Co", "CASH", "", "5000.00", "Zoe Solo", "Zoe Solo"],
        ],
        preamble=False,
    )

    res = run_person_screen(ds, write_json=False)
    assert res["total_people"] == 1
    zoe = res["people"][0]
    assert zoe["name"] == "Zoe Solo"
    assert zoe["measures"]["self_approvals"]["uncovered_count"] == 1
    assert res["measure_status"]["over_limit_and_out_of_scope"]["status"] == "skipped"
    assert res["measure_status"]["access_rights_mismatch"]["status"] == "skipped"
    assert res["measure_status"]["counterparty_concentration"]["status"] == "skipped"
    assert res["measure_status"]["self_approvals"]["status"] == "partial"


def test_clickhouse_loader_and_parameterized_query_with_mock_client(tmp_path: Path) -> None:
    """Verifies idempotent ClickHouse DDL/partition drop/insert and parameterized query bindings."""
    ds = _make_base_dataset(tmp_path, name="ch_case")
    _write_csv(
        ds / "ledger.csv",
        _ledger_headers(),
        _tx_pair(
            "GJ-2025-99999",
            "2025-04-01",
            "General",
            "W-99",
            "Wire payment - Sample Co",
            10000.0,
            ("p-999", "Sam SelfAppr"),
            ("p-999", "Sam SelfAppr"),
        ),
        preamble=False,
    )
    res = run_person_screen(ds, write_json=False)

    class FakeQueryResult:
        def __init__(self, cols: list[str], rows: list[list[Any]]) -> None:
            self.column_names = cols
            self.result_rows = rows

    class FakeCHClient:
        def __init__(self) -> None:
            self.commands: list[str] = []
            self.inserts: list[tuple[str, list[list[Any]], list[str]]] = []
            self.queries: list[tuple[str, dict[str, Any]]] = []

        def command(self, sql: str) -> None:
            self.commands.append(sql)

        def insert(self, table: str, rows: list[list[Any]], column_names: list[str]) -> None:
            self.inserts.append((table, rows, column_names))

        def query(self, sql: str, parameters: dict[str, Any] | None = None) -> FakeQueryResult:
            self.queries.append((sql, dict(parameters or {})))
            return FakeQueryResult(["rank", "person_id", "name"], [[1, "p-999", "Sam SelfAppr"]])

    fake = FakeCHClient()
    summary = load_person_screen_to_clickhouse(res, "synth-test-01", database="audit_clue", client=fake)
    assert summary["table"] == f"audit_clue.{PERSON_SCREEN_TABLE}"
    assert summary["rows_inserted"] == 1
    assert any("CREATE TABLE IF NOT EXISTS audit_clue.person_screen" in c for c in fake.commands)
    assert any("DROP PARTITION 'synth-test-01'" in c for c in fake.commands)
    assert fake.inserts[0][2] == list(PERSON_SCREEN_COLUMNS)

    ch_rows = build_person_screen_ch_rows(res, "synth-test-01")
    assert len(ch_rows) == 1
    assert len(ch_rows[0]) == len(PERSON_SCREEN_COLUMNS)

    out = query_person_screen(fake, "synth-test-01", limit=10, flagged_only=True, database="audit_clue")
    assert out == [{"rank": 1, "person_id": "p-999", "name": "Sam SelfAppr"}]
    sql_sent, params_sent = fake.queries[0]
    assert "{ds:String}" in sql_sent
    assert params_sent == {"ds": "synth-test-01", "flag_min": 1, "lim": 10}

    with pytest.raises(ValueError):
        load_person_screen_to_clickhouse(res, "bad'; DROP TABLE x; --", client=fake)
