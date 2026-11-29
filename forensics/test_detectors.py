"""Unit tests for Audit Clue zero-PBC forensic lead generation.

Overview:
    Verifies the core lead-generation guarantees on isolated synthetic ledgers:
    - Entity- and rep-based grouping (AP duplicates, wires, capex grouped by vendor/payee;
      sales cut-off and credit notes grouped by sales rep, not routine posting clerks).
    - Routine clerks never named as `primary_person`; unknown suspects populate `candidate_actors`.
    - Post-termination payroll continuation and month-gap resumed payroll detection without
      false-flagging normal final-pay + severance leavers.
    - Expense claim policy daily-allowance exemption, same-title peer comparison, and >=$500
      missing second-approval detection.
    - Dynamic fiscal year derivation (no hardcoded 2025/2026/GJ-2095-0000001 literals).
    - Removal of hard [:3]/[:4]/[:5] caps and deterministic byte-identical output across runs.

Use Cases:
    - Running `pytest forensics/test_detectors.py -q` after modifying detectors or ranking weights.
"""

from __future__ import annotations

import csv
import gzip
import json
from pathlib import Path
from typing import Any

import pytest

from forensics import detectors, records_parser, sql_engine
from forensics.tests.ch_ledger import requires_clickhouse

# Each synthetic case loads into its own content-addressed ClickHouse case database.
pytestmark = requires_clickhouse

LEDGER_COLUMNS = [
    "Entry number",
    "Line",
    "Line ID",
    "Parent line ID",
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
    "Company code",
    "Preparer ID",
    "Approver ID",
]


def _write_meta_csv(path: Path, header: list[str], rows: list[list[str]]) -> None:
    """Write a Cortea-style metadata-prefixed CSV file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(["Company", "TestCorp Inc."])
        writer.writerow([])
        writer.writerow(header)
        writer.writerows(rows)


def _make_entry_rows(
    entry_no: str,
    post_date: str,
    source: str,
    doc_no: str,
    memo: str,
    debit_acct: str,
    credit_acct: str,
    amount: float,
    preparer: str = "SYSTEM",
    approver: str = "",
    prep_id: str = "",
    app_id: str = "",
) -> list[list[str]]:
    """Build a balanced 2-line ledger entry."""
    return [
        [
            entry_no, "1", f"JEL-{entry_no}-1", "", post_date, source, doc_no, memo,
            debit_acct, f"{amount:.2f}", "", preparer, approver, "Posted", "TestCorp", "TC01", prep_id, app_id,
        ],
        [
            entry_no, "2", f"JEL-{entry_no}-2", "", post_date, source, doc_no, memo,
            credit_acct, "", f"{amount:.2f}", preparer, approver, "Posted", "TestCorp", "TC01", prep_id, app_id,
        ],
    ]


def _build_synthetic_case(
    tmp_path: Path,
    *,
    dataset: str,
    ledger_rows: list[list[str]],
    staff_rows: list[list[str]],
    supplier_rows: list[list[str]],
    customer_rows: list[list[str]] | None = None,
    access_rights_rows: list[list[str]] | None = None,
    authority_rows: list[list[str]] | None = None,
    delegation_rows: list[list[str]] | None = None,
    pol_exp_html: str | None = None,
) -> Path:
    """Create a minimal raw_data/{dataset} directory and return the raw_data root."""
    ds_dir = tmp_path / dataset
    rec_dir = ds_dir / "records"
    rec_dir.mkdir(parents=True, exist_ok=True)

    _write_meta_csv(
        rec_dir / "company" / "staff-directory.csv",
        ["Person ID", "Employee no", "Name", "Title", "Department", "Site", "Manager"],
        staff_rows,
    )
    _write_meta_csv(
        rec_dir / "company" / "supplier-list.csv",
        ["Supplier ID", "Name", "Category", "City"],
        supplier_rows,
    )
    _write_meta_csv(
        rec_dir / "company" / "customer-list.csv",
        ["Customer ID", "Name", "City"],
        customer_rows or [["C-001", "Orbit Mining Corp", "Berlin"]],
    )
    _write_meta_csv(
        rec_dir / "company" / "access-rights.csv",
        ["Role", "Title", "Right"],
        access_rights_rows
        or [
            ["ap", "Accounts payable specialist", "override duplicate check"],
            ["ap", "Accounts payable specialist", "edit payment bank details"],
            ["dept_mgr", "Department manager", "file supplier bank notice"],
            ["hr", "HR business partner", "change payroll status"],
            ["hr", "HR business partner", "edit payroll bank details"],
            ["pay_mgr", "Payroll manager", "change payroll status"],
            ["pay_mgr", "Payroll manager", "edit payroll bank details"],
            ["ar", "Accounts receivable specialist", "release billing hold"],
        ],
    )
    _write_meta_csv(
        rec_dir / "company" / "authority-matrix.csv",
        ["Role", "Title", "Approval limit", "Scope"],
        authority_rows
        or [
            ["ap", "Accounts payable specialist", "0", "AP"],
            ["ap_sup", "Accounts payable supervisor", "10000", "AP"],
            ["fin_mgr", "Finance manager", "50000", "All"],
            ["controller", "Financial controller", "250000", "All"],
            ["ceo", "Chief executive officer", "Unlimited", "All"],
        ],
    )
    _write_meta_csv(
        rec_dir / "disclosures" / "all.csv",
        ["Filed on", "Employee", "Supplier", "Supplier ID", "Nature"],
        [],
    )
    _write_meta_csv(
        rec_dir / "delegations" / "all.csv",
        ["From", "To", "Valid from", "Valid to", "Scope"],
        delegation_rows or [],
    )
    if pol_exp_html is None:
        pol_exp_html = (
            "<html><body><p>Second approval from | USD 500.00</p>"
            "<p>Receipt required from | USD 60.00</p>"
            "<p>Daily allowance | per travel policy without receipt</p></body></html>"
        )
    pol_path = rec_dir / "policy" / "POL-EXP.html"
    pol_path.parent.mkdir(parents=True, exist_ok=True)
    pol_path.write_text(pol_exp_html, encoding="utf-8")

    with gzip.open(ds_dir / "ledger.csv.gz", "wt", encoding="utf-8", newline="") as gz:
        writer = csv.writer(gz)
        writer.writerow(LEDGER_COLUMNS)
        writer.writerows(ledger_rows)

    return tmp_path


def _close_connections() -> None:
    """Close and forget every cached ClickHouse case session."""
    for con in list(sql_engine._CONNECTION_CACHE.values()):
        try:
            con.close()
        except Exception:
            pass
    sql_engine._CONNECTION_CACHE.clear()


@pytest.fixture()
def isolated_raw_data(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """Point forensics modules at tmp_path and clear caches before and after each test."""
    monkeypatch.setattr(records_parser, "RAW_DATA_DIR", tmp_path)
    monkeypatch.setattr(sql_engine, "RAW_DATA_DIR", tmp_path)
    records_parser._RECORDS_CACHE.clear()
    _close_connections()
    yield tmp_path
    records_parser._RECORDS_CACHE.clear()
    _close_connections()


def test_payroll_post_termination_and_gap_detection(isolated_raw_data: Path) -> None:
    """Detect payslips after 'final pay'/'severance' and month gaps, while ignoring normal severance exits."""
    staff = [
        ["p-001", "1001", "Alice Former", "Production technician", "Ops", "Plant", "p-010"],
        ["p-002", "1002", "Bob Gapster", "Production technician", "Ops", "Plant", "p-010"],
        ["p-003", "1003", "Carol NormalExit", "Production technician", "Ops", "Plant", "p-010"],
        ["p-004", "1004", "Dan Clean", "Production technician", "Ops", "Plant", "p-010"],
        ["p-005", "2001", "Hannah HR", "HR business partner", "HR", "HQ", "p-010"],
        ["p-006", "2002", "Paul Payroll", "Payroll manager", "Finance", "HQ", "p-010"],
        ["p-010", "9001", "Ellen Exec", "Chief executive officer", "Exec", "HQ", "-"],
    ]
    rows: list[list[str]] = []
    # Alice: final pay in 2027-07, then continues receiving regular payroll Aug-Oct
    for idx, (dt_s, memo) in enumerate(
        [
            ("06/25/2027", "Payroll 2027-06 employee 1001"),
            ("07/25/2027", "Payroll 2027-07 employee 1001 final pay"),
            ("08/25/2027", "Payroll 2027-08 employee 1001"),
            ("09/25/2027", "Payroll 2027-09 employee 1001"),
        ],
        start=1,
    ):
        rows.extend(_make_entry_rows(f"GJ-2027-{idx:05d}", dt_s, "Payroll", f"PS-{idx}", memo, "WAGES 001", "CASH 002", 5000.0))

    # Bob: regular pay Jun & Jul, skipped Aug, resumed Sep & Oct (month gap without final-pay memo)
    for idx, (dt_s, memo) in enumerate(
        [
            ("06/25/2027", "Payroll 2027-06 employee 1002"),
            ("07/25/2027", "Payroll 2027-07 employee 1002"),
            ("09/25/2027", "Payroll 2027-09 employee 1002"),
            ("10/25/2027", "Payroll 2027-10 employee 1002"),
        ],
        start=10,
    ):
        rows.extend(_make_entry_rows(f"GJ-2027-{idx:05d}", dt_s, "Payroll", f"PS-{idx}", memo, "WAGES 001", "CASH 002", 4500.0))

    # Carol: normal exit (final pay in Jul, severance in Aug, then stops) -> must NOT be flagged
    for idx, (dt_s, memo) in enumerate(
        [
            ("06/25/2027", "Payroll 2027-06 employee 1003"),
            ("07/25/2027", "Payroll 2027-07 employee 1003 final pay"),
            ("08/25/2027", "Payroll 2027-08 employee 1003 severance"),
        ],
        start=20,
    ):
        rows.extend(_make_entry_rows(f"GJ-2027-{idx:05d}", dt_s, "Payroll", f"PS-{idx}", memo, "WAGES 001", "CASH 002", 4200.0))

    # Dan: steady monthly pay Jun-Sep -> must NOT be flagged
    for idx, dt_s in enumerate(["06/25/2027", "07/25/2027", "08/25/2027", "09/25/2027"], start=30):
        rows.extend(
            _make_entry_rows(f"GJ-2027-{idx:05d}", dt_s, "Payroll", f"PS-{idx}", f"Payroll employee 1004", "WAGES 001", "CASH 002", 4000.0)
        )

    _build_synthetic_case(isolated_raw_data, dataset="pay_case", ledger_rows=rows, staff_rows=staff, supplier_rows=[])
    bundle = detectors.run_all_detectors("pay_case")

    leads_by_entity = {l["entity_id"]: l for l in bundle["leads"]}
    assert "emp-1001" in leads_by_entity
    assert "emp-1002" in leads_by_entity
    assert "emp-1003" not in leads_by_entity
    assert "emp-1004" not in leads_by_entity

    alice_lead = leads_by_entity["emp-1001"]
    assert alice_lead["primary_person"] is None
    assert alice_lead["suspect_status"] == "unknown"
    assert "payroll_after_termination" in alice_lead["typologies"]
    cand_names = {c["name"] for c in alice_lead["candidate_actors"]}
    assert cand_names == {"Hannah HR", "Paul Payroll"}

    bob_lead = leads_by_entity["emp-1002"]
    assert bob_lead["primary_person"] is None
    assert bob_lead["suspect_status"] == "unknown"
    assert "payroll_gap_resumed" in bob_lead["typologies"]
    assert {c["name"] for c in bob_lead["candidate_actors"]} == {"Hannah HR", "Paul Payroll"}


def test_vendor_and_sales_rep_grouping_and_dynamic_fiscal_year(isolated_raw_data: Path) -> None:
    """Group AP duplicates & capex by vendor, sales cutoff/credit notes by sales rep, and derive fiscal year dynamically."""
    staff = [
        ["p-ap", "3001", "Patty APClerk", "Accounts payable specialist", "Finance", "HQ", "p-fm"],
        ["p-ar", "3002", "Arthur ARClerk", "Accounts receivable specialist", "Finance", "HQ", "p-fm"],
        ["p-fm", "3003", "Fiona FinMgr", "Finance manager", "Finance", "HQ", "p-ceo"],
        ["p-dm", "3004", "Derek DeptMgr", "Department manager", "Ops", "Plant", "p-ceo"],
        ["p-sr1", "4001", "Sam SalesRep", "Account executive", "Sales", "HQ", "p-ceo"],
        ["p-sr2", "4002", "Sonia SalesRep", "Account executive", "Sales", "HQ", "p-ceo"],
        ["p-ceo", "9001", "Ellen Exec", "Chief executive officer", "Exec", "HQ", "-"],
    ]
    suppliers = [
        ["S-001", "Alpha Security LLC", "services", "Berlin"],
        ["S-002", "Beta Castings Co", "materials", "Berlin"],
        ["S-003", "Gamma Tools Inc", "equipment", "Berlin"],
        ["S-004", "Delta Chambers Ltd", "equipment", "Berlin"],
    ]
    rows: list[list[str]] = []
    # Opening balance in 2028 (must be excluded dynamically without GJ-2095-0000001 literal)
    rows.extend(
        _make_entry_rows(
            "GJ-2028-0000001", "01/01/2028", "General", "Not applicable - internal journal",
            "Opening balances carried forward from prior-year close",
            "Source account FIXED ASSET 001 Property and equipment", "Source account EQUITY 001", 500000.0,
        )
    )
    # Two distinct vendors both posted by the SAME AP clerk Patty APClerk -> must produce TWO vendor leads, primary=None
    for idx, (vendor, inv1, inv2, amt) in enumerate(
        [
            ("Alpha Security LLC", "IN100001", "R-IN100001", 25000.0),
            ("Beta Castings Co", "IN200002", "IN200002-1", 18000.0),
        ],
        start=10,
    ):
        rows.extend(
            _make_entry_rows(
                f"GJ-2028-{idx:05d}", "05/01/2028", "Accounts Payable", inv1, f"{vendor} inv {inv1}",
                "EXP 001", "Source account AP 001 Accounts payable", amt, "Patty APClerk", "Fiona FinMgr", "p-ap", "p-fm",
            )
        )
        rows.extend(
            _make_entry_rows(
                f"GJ-2028-{idx+100:05d}", "05/08/2028", "Accounts Payable", inv2, f"{vendor} inv {inv2}",
                "EXP 001", "Source account AP 001 Accounts payable", amt, "Patty APClerk", "Fiona FinMgr", "p-ap", "p-fm",
            )
        )
        rows.extend(
            _make_entry_rows(
                f"GJ-2028-{idx+200:05d}", "05/12/2028", "Cash Disbursements", f"PAY-{idx}A", f"AP pymt - {vendor} inv {inv1}",
                "Source account AP 001 Accounts payable", "CASH 001", amt, "Patty APClerk", "Fiona FinMgr", "p-ap", "p-fm",
            )
        )
        rows.extend(
            _make_entry_rows(
                f"GJ-2028-{idx+300:05d}", "05/15/2028", "Cash Disbursements", f"PAY-{idx}B", f"AP pymt - {vendor} inv {inv2}",
                "Source account AP 001 Accounts payable", "CASH 001", amt, "Patty APClerk", "Fiona FinMgr", "p-ap", "p-fm",
            )
        )

    # Two unapproved capex vendors posted by Patty APClerk -> must produce TWO vendor leads, primary=None
    rows.extend(
        _make_entry_rows(
            "GJ-2028-00401", "06/01/2028", "Accounts Payable", "CAP-1", "Gamma Tools Inc inv CAP-1",
            "Source account FIXED ASSET 001 Property and equipment", "Source account AP 001 Accounts payable", 15000.0,
            "Patty APClerk", "", "p-ap", "",
        )
    )
    rows.extend(
        _make_entry_rows(
            "GJ-2028-00402", "06/02/2028", "Accounts Payable", "CAP-2", "Delta Chambers Ltd inv CAP-2",
            "Source account FIXED ASSET 001 Property and equipment", "Source account AP 001 Accounts payable", 16000.0,
            "Patty APClerk", "", "p-ap", "",
        )
    )

    # Dec 2028 -> Jan 2029 year-end cut-off & credit-note reversal for TWO sales reps posted by ONE AR clerk
    rows.extend(
        _make_entry_rows(
            "GJ-2028-00501", "12/28/2028", "Sales", "INV-9001", "Orbit Mining Corp inv INV-9001 SR 4001",
            "AR 001", "SERVICE REVENUE 001", 40000.0, "Arthur ARClerk", "", "p-ar", "",
        )
    )
    rows.extend(
        _make_entry_rows(
            "GJ-2029-00502", "01/05/2029", "Inventory", "DN-9001", "Shipment for INV-9001",
            "COGS 001", "INVENTORY 001", 20000.0, "SYSTEM", "", "", "",
        )
    )
    rows.extend(
        _make_entry_rows(
            "GJ-2028-00503", "12/29/2028", "Sales", "INV-9002", "Orbit Mining Corp inv INV-9002 SR 4002",
            "AR 001", "SERVICE REVENUE 001", 35000.0, "Arthur ARClerk", "", "p-ar", "",
        )
    )
    rows.extend(
        _make_entry_rows(
            "GJ-2029-00504", "01/08/2029", "Sales", "CN-9002", "Orbit Mining Corp credit note CN-9002",
            "SERVICE REVENUE 001", "AR 001", 35000.0, "Arthur ARClerk", "Fiona FinMgr", "p-ar", "p-fm",
        )
    )

    _build_synthetic_case(isolated_raw_data, dataset="grp_case", ledger_rows=rows, staff_rows=staff, supplier_rows=suppliers)
    b1 = detectors.run_all_detectors("grp_case")

    # Verify byte-identical determinism across a second fresh run
    records_parser._RECORDS_CACHE.clear()
    _close_connections()
    b2 = detectors.run_all_detectors("grp_case")
    assert json.dumps(b1, sort_keys=True) == json.dumps(b2, sort_keys=True)

    # Opening entry GJ-2028-0000001 must NOT appear in any lead
    for lead in b1["leads"]:
        assert "GJ-2028-0000001" not in lead["all_transaction_ids"]
        # Routine clerks must NEVER be named primary_person
        pp = lead.get("primary_person")
        if pp:
            assert pp["person_id"] not in ("p-ap", "p-ar")

    dup_leads = [l for l in b1["leads"] if "duplicate_double_paid_invoice" in l["typologies"]]
    assert {l["entity_name"] for l in dup_leads} == {"Alpha Security LLC", "Beta Castings Co"}
    assert all(l["primary_person"] is None and l["suspect_status"] == "unknown" for l in dup_leads)

    capex_leads = [l for l in b1["leads"] if "improper_capitalization" in l["typologies"]]
    assert {l["entity_name"] for l in capex_leads} == {"Gamma Tools Inc", "Delta Chambers Ltd"}
    assert all(l["primary_person"] is None for l in capex_leads)

    rev_leads = [l for l in b1["leads"] if "revenue_cutoff_manipulation" in l["typologies"] or "revenue_cutoff_reversal" in l["typologies"]]
    rev_primaries = {l["primary_person"]["name"] for l in rev_leads if l.get("primary_person")}
    assert rev_primaries == {"Sam SalesRep", "Sonia SalesRep"}
    # Dynamic year labels (2028/2029, never hardcoded 2025/2026)
    for l in rev_leads:
        assert "2025" not in l["title"] and "2026" not in l["title"]


def test_expense_daily_allowance_exemption_and_peer_and_second_approval(isolated_raw_data: Path) -> None:
    """Exempt under-$500 whole-dollar daily allowances, flag peer outliers and >=$500 missing 2nd approval."""
    staff = [
        ["p-1", "5001", "PerDiem Traveler", "Account executive", "Sales", "HQ", "p-mgr"],
        ["p-2", "5002", "Normal RepA", "Account executive", "Sales", "HQ", "p-mgr"],
        ["p-3", "5003", "Normal RepB", "Account executive", "Sales", "HQ", "p-mgr"],
        ["p-4", "5004", "Heavy Outlier", "Account executive", "Sales", "HQ", "p-mgr"],
        ["p-5", "5005", "NoSecond Approval", "Account executive", "Sales", "HQ", "p-mgr"],
        ["p-mgr", "6001", "Sales Manager", "Regional sales manager", "Sales", "HQ", "p-dir"],
        ["p-dir", "6002", "Sales Director", "Sales director", "Sales", "HQ", "p-ceo"],
        ["p-ceo", "9001", "Ellen Exec", "Chief executive officer", "Exec", "HQ", "-"],
    ]
    rows: list[list[str]] = []
    eid = 1
    # PerDiem Traveler: 40 whole-dollar $480 claims (legal daily allowances) + $2,000 regular receipts -> NOT flagged
    for i in range(40):
        rows.extend(
            _make_entry_rows(
                f"GJ-2027-{eid:05d}", f"03/{(i % 20) + 1:02d}/2027", "Expense Claims", f"EC-{eid}",
                "Expense claim employee 5001", "TRAVEL 001", "CASH 001", 480.00,
                "PerDiem Traveler", "Sales Manager", "p-1", "p-mgr",
            )
        )
        eid += 1
    rows.extend(
        _make_entry_rows(
            f"GJ-2027-{eid:05d}", "04/05/2027", "Expense Claims", f"EC-{eid}",
            "Expense claim employee 5001", "TRAVEL 001", "CASH 001", 2000.25,
            "PerDiem Traveler", "Sales Director", "p-1", "p-dir",
        )
    )
    eid += 1

    # Normal RepA & RepB: ~$4,000 each in non-allowance expenses
    for emp_no, pid, name in [("5002", "p-2", "Normal RepA"), ("5003", "p-3", "Normal RepB")]:
        for amt in (1500.50, 2500.25):
            rows.extend(
                _make_entry_rows(
                    f"GJ-2027-{eid:05d}", "04/10/2027", "Expense Claims", f"EC-{eid}",
                    f"Expense claim employee {emp_no}", "TRAVEL 001", "CASH 001", amt,
                    name, "Sales Director", pid, "p-dir",
                )
            )
            eid += 1

    # Heavy Outlier: $25,000 in non-allowance claims (>3x median & >$10k excess)
    for i in range(10):
        rows.extend(
            _make_entry_rows(
                f"GJ-2027-{eid:05d}", f"05/{i + 1:02d}/2027", "Expense Claims", f"EC-{eid}",
                "Expense claim employee 5004", "TRAVEL 001", "CASH 001", 2500.75,
                "Heavy Outlier", "Sales Director", "p-4", "p-dir",
            )
        )
        eid += 1

    # NoSecond Approval: $800 claim approved ONLY by immediate manager (lacks 2nd approval!)
    rows.extend(
        _make_entry_rows(
            f"GJ-2027-{eid:05d}", "05/15/2027", "Expense Claims", f"EC-{eid}",
            "Expense claim employee 5005", "TRAVEL 001", "CASH 001", 800.50,
            "NoSecond Approval", "Sales Manager", "p-5", "p-mgr",
        )
    )

    _build_synthetic_case(isolated_raw_data, dataset="exp_case", ledger_rows=rows, staff_rows=staff, supplier_rows=[])
    bundle = detectors.run_all_detectors("exp_case")
    exp_names = {l["primary_person"]["name"] for l in bundle["leads"] if l.get("primary_person")}
    assert "PerDiem Traveler" not in exp_names
    assert "Heavy Outlier" in exp_names
    assert "NoSecond Approval" in exp_names
