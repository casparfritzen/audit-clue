"""Synthetic fixture tests for all six zero-PBC corporate records reconcilers.

Overview:
    Validates every reconciler in ``forensics/reconcilers.py`` against small, self-contained
    synthetic datasets using non-Practice company names, file names, and fiscal years (2028)
    to ensure zero Practice hardcoding, exact lead-dict compatibility with ``detectors.py``,
    accurate auto-clearing, and graceful skipping when record types are absent.
"""

from __future__ import annotations

import csv
import gzip
from pathlib import Path
from typing import Any

import pytest

from forensics.reconcilers import run_auto_clears, run_reconcilers, run_reconcilers_with_clears

LEDGER_HEADER = [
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

REQUIRED_DETECTOR_LEAD_KEYS = {
    "lead_id",
    "status",
    "title",
    "primary_person",
    "related_people",
    "entity_name",
    "entity_id",
    "typologies",
    "risk_score",
    "evoi_score",
    "exposure_amount",
    "distinct_entry_count",
    "diagnostic_transaction_ids",
    "all_transaction_ids",
    "signals",
    "ap_clerk_trap_warning",
    "cleared_reason",
    "documents",
    "verdict",
}


def _write_ledger(dataset_dir: Path, rows: list[dict[str, Any]], gzipped: bool = True) -> None:
    """Write a synthetic general ledger CSV or CSV.GZ inside ``dataset_dir``."""
    dataset_dir.mkdir(parents=True, exist_ok=True)
    if gzipped:
        path = dataset_dir / "ledger.csv.gz"
        with gzip.open(path, "wt", encoding="utf-8", newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=LEDGER_HEADER)
            w.writeheader()
            for r in rows:
                w.writerow({k: r.get(k, "") for k in LEDGER_HEADER})
    else:
        path = dataset_dir / "ledger.csv"
        with path.open("w", encoding="utf-8", newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=LEDGER_HEADER)
            w.writeheader()
            for r in rows:
                w.writerow({k: r.get(k, "") for k in LEDGER_HEADER})


def _make_pair(
    entry: str,
    date: str,
    source: str,
    doc: str,
    memo: str,
    dr_acct: str,
    cr_acct: str,
    amount: float,
    prep_id: str = "p-00001",
    appr_id: str = "p-00002",
    company: str = "Helios Robotics Ltd",
) -> list[dict[str, Any]]:
    """Build a balanced 2-line journal entry."""
    return [
        {
            "Entry number": entry,
            "Line": 1,
            "Line ID": f"JEL-{entry}-1",
            "Parent line ID": "",
            "Posting date": date,
            "Source": source,
            "Document number": doc,
            "Memo": memo,
            "Account": f"Source account {dr_acct}",
            "Debit": f"{amount:.2f}",
            "Credit": "",
            "Preparer": prep_id,
            "Approver": appr_id,
            "Status": "Posted",
            "Company": company,
            "Company code": "HR01",
            "Preparer ID": prep_id,
            "Approver ID": appr_id,
        },
        {
            "Entry number": entry,
            "Line": 2,
            "Line ID": f"JEL-{entry}-2",
            "Parent line ID": "",
            "Posting date": date,
            "Source": source,
            "Document number": doc,
            "Memo": memo,
            "Account": f"Source account {cr_acct}",
            "Debit": "",
            "Credit": f"{amount:.2f}",
            "Preparer": prep_id,
            "Approver": appr_id,
            "Status": "Posted",
            "Company": company,
            "Company code": "HR01",
            "Preparer ID": prep_id,
            "Approver ID": appr_id,
        },
    ]


def _write_meta_csv(path: Path, meta: list[tuple[str, str]], header: list[str], rows: list[list[str]]) -> None:
    """Write a Cortea metadata-prefixed CSV file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        for k, v in meta:
            w.writerow([k, v])
        if meta:
            w.writerow([])
        w.writerow(header)
        w.writerows(rows)


def _write_basic_company(rdir: Path) -> None:
    """Create minimal staff, supplier, customer CSVs for synthetic fixtures."""
    _write_meta_csv(
        rdir / "company/staff-directory.csv",
        [("Record", "Staff directory"), ("Source", "Helios Robotics Ltd")],
        ["Person ID", "Employee no", "Name", "Title", "Department", "Site", "Manager"],
        [
            ["p-00001", "1001", "Ada M. Vance", "General ledger accountant", "Finance", "HQ", "p-00002"],
            ["p-00002", "1002", "Bram K. Solis", "Finance manager", "Finance", "HQ", "p-00003"],
            ["p-00003", "1003", "Cleo R. Hale", "Chief financial officer", "Finance", "HQ", ""],
            ["p-00004", "1004", "Dante P. Cruz", "Machine operator", "Production", "Plant A", "p-00005"],
            ["p-00005", "1005", "Elena S. Novak", "Department manager", "Production", "Plant A", "p-00003"],
        ],
    )
    _write_meta_csv(
        rdir / "company/supplier-list.csv",
        [("Record", "Supplier list"), ("Source", "Helios Robotics Ltd")],
        ["Supplier ID", "Name", "Category", "City"],
        [
            ["sup-1", "Alpha Components LLC", "goods", "Berlin"],
            ["sup-2", "Beta Logistics Inc", "services", "Munich"],
        ],
    )
    _write_meta_csv(
        rdir / "company/customer-list.csv",
        [("Record", "Customer list"), ("Source", "Helios Robotics Ltd")],
        ["Customer ID", "Name", "City"],
        [
            ["cust-1", "Orbital Systems Co", "Hamburg"],
            ["cust-2", "Nova Mining Corp", "Bremen"],
        ],
    )


def _assert_valid_lead_shape(lead: dict[str, Any]) -> None:
    """Assert that a reconciler lead matches ``detectors.py``'s schema plus ``recommended_pbc``."""
    assert REQUIRED_DETECTOR_LEAD_KEYS.issubset(lead.keys())
    assert lead["status"] == "suspect"
    assert lead["distinct_entry_count"] == len(lead["all_transaction_ids"])
    assert lead["distinct_entry_count"] >= 1
    assert "reconciler" in lead and lead["reconciler"]
    pbc = lead.get("recommended_pbc")
    assert isinstance(pbc, dict)
    assert pbc.get("entry_number")
    assert pbc.get("document_type")


def test_graceful_skip_when_records_absent(tmp_path: Path) -> None:
    """Reconcilers return empty lists without error when ``records/`` does not exist."""
    rows = _make_pair("GJ-2028-0001", "2028-01-10", "General", "DOC-1", "Misc entry", "OFFICE 001", "CASH 001", 100.0)
    _write_ledger(tmp_path, rows)
    leads, clears = run_reconcilers_with_clears(tmp_path)
    assert leads == []
    assert clears == []


def test_reconciler_1_schedules(tmp_path: Path) -> None:
    """Schedule reconciler auto-clears exact matches and flags overpaid/expired/unlisted/tax/insurance mismatches."""
    rdir = tmp_path / "records"
    _write_basic_company(rdir)

    # Rent schedule + lease agreement (expires 2028-03-31)
    _write_meta_csv(
        rdir / "rent_schedule/LEASE-A.csv",
        [
            ("Record", "Rent payment schedule"),
            ("Source", "Helios Robotics Ltd"),
            ("Lease", "LEASE-A"),
            ("Lessor", "Nordic Estates LLC"),
            ("Term starts", "2027-01-01"),
            ("Term ends", "2028-03-31"),
            ("Monthly rent", "10000.00"),
        ],
        ["Period", "Paid on", "Amount", "Journal entry"],
        [
            ["2028-01", "2028-01-02", "10000.00", "GJ-2028-0001"],
            ["2028-02", "2028-02-02", "10000.00", "GJ-2028-0002"],
        ],
    )
    # Loan statement
    _write_meta_csv(
        rdir / "loan_statement/FAC-99.csv",
        [
            ("Record", "Loan account statement"),
            ("Facility", "FAC-99"),
            ("Lender", "Baltic Bank Corp"),
            ("Maturity", "2030-12-31"),
        ],
        ["Date", "Journal entry", "Type", "Period", "Due on", "Amount", "Principal balance"],
        [
            ["2028-01-31", "GJ-2028-0010", "interest payment", "2028-01", "2028-01-31", "5000.00", "500000.00"],
        ],
    )
    # Tax filings using REAL header "Tax authority"
    _write_meta_csv(
        rdir / "tax_filings/all.csv",
        [("Record", "Tax filings register"), ("Source", "Helios Robotics Ltd")],
        ["Filed on", "Tax", "Period", "Tax authority", "Amount", "Journal entry"],
        [
            ["2028-01-15", "sales tax", "2027-12", "National Revenue Service", "25000.00", "GJ-2028-0020"],
            ["2028-02-15", "sales tax", "2028-01", "National Revenue Service", "22000.00", "GJ-2028-0021"],
        ],
    )
    # Insurance policy HTML (covers 2028-01-01..2028-02-28)
    ins_dir = rdir / "insurance_policy"
    ins_dir.mkdir(parents=True, exist_ok=True)
    (ins_dir / "POL-900.html").write_text(
        """<html><body>
        <p>Apex Insurance Corp</p>
        <table>
          <tr><td>Cover starts</td><td>January 1, 2028</td></tr>
          <tr><td>Cover ends</td><td>February 28, 2028</td></tr>
          <tr><td>Annual premium</td><td>24,000.00</td></tr>
        </table>
        <table>
          <tr><th>Period</th><th>Amount</th><th>Journal entry</th></tr>
          <tr><td>2028-01</td><td>2,000.00</td><td>GJ-2028-0030</td></tr>
        </table></body></html>""",
        encoding="utf-8",
    )

    rows: list[dict[str, Any]] = []
    # Exact rent match (auto-clear)
    rows += _make_pair("GJ-2028-0001", "2028-01-02", "Property", "W-1", "Wire payment - Nordic Estates LLC rent HQ 2028-01", "RENT 001", "CASH 001", 10000.0)
    # Overpaid rent (lead)
    rows += _make_pair("GJ-2028-0002", "2028-02-02", "Property", "W-2", "Wire payment - Nordic Estates LLC rent HQ 2028-02", "RENT 001", "CASH 001", 14500.0)
    # Post-expiry rent (lead)
    rows += _make_pair("GJ-2028-0003", "2028-04-02", "Property", "W-3", "Wire payment - Nordic Estates LLC rent HQ 2028-04", "RENT 001", "CASH 001", 10000.0)
    # Unlisted counterparty on RENT (lead)
    rows += _make_pair("GJ-2028-0004", "2028-02-10", "General", "W-4", "Wire payment - Shadow Realty LLC per agreement", "RENT 001", "CASH 001", 8000.0)
    # Exact loan match (auto-clear)
    rows += _make_pair("GJ-2028-0010", "2028-01-31", "Treasury", "W-10", "Interest FAC-99 2028-01 Baltic Bank Corp", "ACCRUED INTEREST 001", "CASH 001", 5000.0)
    # Unscheduled treasury payment (lead)
    rows += _make_pair("GJ-2028-0011", "2028-02-15", "Treasury", "W-11", "Wire payment - Unknown FinCo fee", "INTEREST EXPENSE 001", "CASH 001", 9500.0)
    # Exact tax match (auto-clear, checks "Tax authority" header!)
    rows += _make_pair("GJ-2028-0020", "2028-01-15", "General", "W-20", "Wire payment - National Revenue Service sales tax", "SALES TAX 001", "CASH 001", 25000.0)
    # Tax diverted to wrong authority (lead)
    rows += _make_pair("GJ-2028-0021", "2028-02-15", "General", "W-21", "Wire payment - Bogus Collector LLC sales tax", "SALES TAX 001", "CASH 001", 22000.0)
    # Exact insurance match (auto-clear)
    rows += _make_pair("GJ-2028-0030", "2028-01-03", "General", "W-30", "Wire payment - Apex Insurance Corp premium POL-900 2028-01", "INSURANCE 001", "CASH 001", 2000.0)
    # Post-expiry insurance wire for POL-900 (lead)
    rows += _make_pair("GJ-2028-0031", "2028-03-03", "General", "W-31", "Wire payment - Apex Insurance Corp premium POL-900 2028-03", "INSURANCE 001", "CASH 001", 2000.0)

    _write_ledger(tmp_path, rows)
    leads, clears = run_reconcilers_with_clears(tmp_path)

    cleared_ids = {e for c in clears if c["reconciler"] == "schedule_reconciliation" for e in c["all_transaction_ids"]}
    assert {"GJ-2028-0001", "GJ-2028-0010", "GJ-2028-0020", "GJ-2028-0030"}.issubset(cleared_ids)

    sched_leads = [l for l in leads if l["reconciler"] == "schedule_reconciliation"]
    flagged_ids = {e for l in sched_leads for e in l["all_transaction_ids"]}
    assert {"GJ-2028-0002", "GJ-2028-0003", "GJ-2028-0004", "GJ-2028-0011", "GJ-2028-0021", "GJ-2028-0031"}.issubset(flagged_ids)
    for l in sched_leads:
        _assert_valid_lead_shape(l)


def test_reconciler_2_opening_items(tmp_path: Path) -> None:
    """Opening items reconciler catches lapping, party mismatch, amount mismatch, and double settlement."""
    rdir = tmp_path / "records"
    _write_basic_company(rdir)
    _write_meta_csv(
        rdir / "opening_items/all.csv",
        [("Record", "Opening receivables and payables"), ("Source", "Helios Robotics Ltd")],
        ["Type", "Party", "Document", "Document date", "Amount", "Settled by"],
        [
            ["receivable", "Orbital Systems Co (cust-1)", "INV-90001", "2027-12-01", "5000.00", "GJ-2028-0100"],
            ["receivable", "Orbital Systems Co (cust-1)", "INV-90002", "2027-12-05", "7000.00", "GJ-2028-0101"],
            ["payable", "Alpha Components LLC (sup-1)", "INV-90003", "2027-12-10", "3000.00", "GJ-2028-0102"],
            ["payable", "Beta Logistics Inc (sup-2)", "INV-90004", "2027-12-12", "4500.00", "GJ-2028-0103"],
        ],
    )

    rows: list[dict[str, Any]] = []
    # Clean receivable (auto-clear)
    rows += _make_pair("GJ-2028-0100", "2028-01-10", "Cash Receipts", "RCPT-1", "Deposit - Orbital Systems Co", "CASH 001", "AR 001", 5000.0)
    # Receivables lapping: Nova Mining Corp deposit applied to Orbital Systems Co open receivable!
    rows += _make_pair("GJ-2028-0101", "2028-01-12", "Cash Receipts", "RCPT-2", "Deposit - Nova Mining Corp", "CASH 001", "AR 001", 7000.0)
    # Amount mismatch on opening payable ($3,800 paid vs $3,000 open)
    rows += _make_pair("GJ-2028-0102", "2028-01-14", "Cash Disbursements", "PAY-1", "AP pymt - Alpha Components LLC inv INV-90003", "AP 001", "CASH 001", 3800.0)
    # Double settlement: INV-90004 paid by GJ-2028-0103 AND GJ-2028-0104
    rows += _make_pair("GJ-2028-0103", "2028-01-15", "Cash Disbursements", "PAY-2", "AP pymt - Beta Logistics Inc inv INV-90004", "AP 001", "CASH 001", 4500.0)
    rows += _make_pair("GJ-2028-0104", "2028-01-22", "Cash Disbursements", "PAY-3", "AP pymt - Beta Logistics Inc inv INV-90004", "AP 001", "CASH 001", 4500.0)

    _write_ledger(tmp_path, rows)
    leads, clears = run_reconcilers_with_clears(tmp_path)

    cleared_ids = {e for c in clears if c["reconciler"] == "opening_items" for e in c["all_transaction_ids"]}
    assert "GJ-2028-0100" in cleared_ids
    assert "GJ-2028-0103" not in cleared_ids  # double-settled item must NOT be auto-cleared

    oi_leads = [l for l in leads if l["reconciler"] == "opening_items"]
    typos = {t for l in oi_leads for t in l["typologies"]}
    assert "receivables_lapping" in typos
    assert "opening_item_amount_mismatch" in typos
    assert "opening_item_double_settlement" in typos
    for l in oi_leads:
        _assert_valid_lead_shape(l)


def test_reconciler_3_headcount_payroll(tmp_path: Path) -> None:
    """Headcount reconciler flags ghost employee missing from directory and department excess over org manual."""
    rdir = tmp_path / "records"
    _write_basic_company(rdir)
    # Write an HTML organisation manual (non-PDF works too!)
    (rdir / "company/organisation-manual.html").write_text(
        """<html><body>
        <p>ORGANISATION MANUAL</p>
        <p>As at 2028-02-28</p>
        <p>Headcount 4</p>
        <p>Legal name Helios Robotics Ltd</p>
        <p>DEPARTMENTS</p>
        <p>Finance 3 Cleo R. Hale, Chief financial officer</p>
        <p>Production 1 Elena S. Novak, Department manager</p>
        <p>SITES</p>
        <p>SITE-01 HQ office 4 Cleo R. Hale</p>
        </body></html>""",
        encoding="utf-8",
    )

    rows: list[dict[str, Any]] = []
    # Month 2028-02: Finance has 3 (matches manual), Production pays 2 (1004 & 1005 -> exceeds manual 1!), plus ghost emp 999999
    for idx, empno in enumerate(["1001", "1002", "1003", "1004", "1005", "999999"], start=1):
        rows += _make_pair(
            f"GJ-2028-020{idx}",
            "2028-02-27",
            "Payroll",
            f"PAYSLIP-2028-02-{empno}",
            f"Payroll 2028-02 employee {empno}",
            "WAGES 001",
            "CASH 002",
            4000.0,
            prep_id="",
            appr_id="",
        )
    # Month 2028-03: exact match (Finance 3 + Production 1 = 4, auto-cleared)
    for idx, empno in enumerate(["1001", "1002", "1003", "1005"], start=1):
        rows += _make_pair(
            f"GJ-2028-030{idx}",
            "2028-03-27",
            "Payroll",
            f"PAYSLIP-2028-03-{empno}",
            f"Payroll 2028-03 employee {empno}",
            "WAGES 001",
            "CASH 002",
            4000.0,
            prep_id="",
            appr_id="",
        )

    _write_ledger(tmp_path, rows)
    leads, clears = run_reconcilers_with_clears(tmp_path)

    pay_leads = [l for l in leads if l["reconciler"] == "headcount_payroll"]
    typos = {t for l in pay_leads for t in l["typologies"]}
    assert "ghost_employee_unlisted" in typos
    assert "payroll_headcount_excess" in typos
    ghost_lead = next(l for l in pay_leads if "ghost_employee_unlisted" in l["typologies"])
    assert "GJ-2028-0206" in ghost_lead["all_transaction_ids"]

    cleared_ids = {e for c in clears if c["reconciler"] == "headcount_payroll" for e in c["all_transaction_ids"]}
    assert {"GJ-2028-0301", "GJ-2028-0302", "GJ-2028-0303", "GJ-2028-0304"} == cleared_ids
    for l in pay_leads:
        _assert_valid_lead_shape(l)


def test_reconciler_4_item_master(tmp_path: Path) -> None:
    """Item master reconciler catches count gains (phantom stock), unstocked site, and oversized adjustments."""
    rdir = tmp_path / "records"
    _write_basic_company(rdir)
    _write_meta_csv(
        rdir / "item_master/list.csv",
        [("Record", "Item master data"), ("Source", "Helios Robotics Ltd")],
        ["Item", "Description", "Unit", "Standard cost", "Stocked at", "Reorder quantity"],
        [
            ["SKU-01", "Sensor array", "each", "100.00", "SITE-02", "50"],  # typical = $5,000
            ["SKU-02", "Valve unit", "each", "80.00", "SITE-02", "50"],     # typical = $4,000
        ],
    )

    rows: list[dict[str, Any]] = []
    # Routine small negative stock count variance at SITE-02 (auto-clear)
    rows += _make_pair("GJ-2028-0401", "2028-03-31", "Inventory", "SC-2028-Q1-SITE-02", "Stock count adjustment SC-2028-Q1-SITE-02", "INVENTORY ADJ 001", "INVENTORY 001", 400.0)
    # Count GAIN (phantom stock: DR INVENTORY 001 / CR INVENTORY ADJ 001)
    rows += _make_pair("GJ-2028-0402", "2028-06-30", "Inventory", "SC-2028-Q2-SITE-02", "Stock count adjustment SC-2028-Q2-SITE-02", "INVENTORY 001", "INVENTORY ADJ 001", 2500.0)
    # Movement at unstocked site SITE-09
    rows += _make_pair("GJ-2028-0403", "2028-06-30", "Inventory", "SC-2028-Q2-SITE-09", "Stock count adjustment SKU-01 at SITE-09", "INVENTORY ADJ 001", "INVENTORY 001", 1200.0)
    # Oversized loss relative to Standard cost * Reorder qty ($15,000 vs $4,500 median)
    rows += _make_pair("GJ-2028-0404", "2028-09-30", "Inventory", "SC-2028-Q3-SITE-02", "Stock count adjustment SC-2028-Q3-SITE-02", "INVENTORY ADJ 001", "INVENTORY 001", 15000.0)

    _write_ledger(tmp_path, rows)
    leads, clears = run_reconcilers_with_clears(tmp_path)

    cleared_ids = {e for c in clears if c["reconciler"] == "item_master" for e in c["all_transaction_ids"]}
    assert "GJ-2028-0401" in cleared_ids

    im_leads = [l for l in leads if l["reconciler"] == "item_master"]
    typos = {t for l in im_leads for t in l["typologies"]}
    assert "inventory_phantom_stock_gain" in typos
    assert "inventory_unstocked_site" in typos
    assert "inventory_large_adjustment" in typos
    for l in im_leads:
        _assert_valid_lead_shape(l)


def test_reconciler_5_authority_disclosures(tmp_path: Path) -> None:
    """Authority reconciler validates limits, delegations, scope, and late disclosures."""
    rdir = tmp_path / "records"
    _write_basic_company(rdir)
    _write_meta_csv(
        rdir / "company/authority-matrix.csv",
        [("Record", "Authority matrix"), ("Source", "Helios Robotics Ltd")],
        ["Role", "Title", "Approval limit", "Scope"],
        [
            ["cfo", "Chief financial officer", "Unlimited", "all"],
            ["fin_mgr", "Finance manager", "25000.00", "own function"],
            ["gl", "General ledger accountant", "0.00", "own function"],
            ["staff", "Machine operator", "0.00", "none"],
        ],
    )
    _write_meta_csv(
        rdir / "delegations/all.csv",
        [("Record", "Delegations register"), ("Source", "Helios Robotics Ltd")],
        ["From", "To", "Valid from", "Valid to", "Scope"],
        [
            ["Cleo R. Hale (p-00003)", "Ada M. Vance (p-00001)", "2028-01-29", "2028-01-31", "period-end close"],
        ],
    )
    _write_meta_csv(
        rdir / "disclosures/all.csv",
        [("Record", "Disclosures register"), ("Source", "Helios Robotics Ltd")],
        ["Filed on", "Employee", "Supplier", "Supplier ID", "Nature"],
        [
            ["2028-06-01", "Elena S. Novak (p-00005)", "Alpha Components LLC", "sup-1", "family ownership"],
        ],
    )

    rows: list[dict[str, Any]] = []
    # Valid period-end close accrual approved by Ada during delegation window -> auto-clear
    rows += _make_pair("GJ-2028-0501", "2028-01-30", "General", "INT-1", "Accrual - utilities 2028-01", "UTILITIES 001", "ACCRUED 001", 12000.0, prep_id="p-00001", appr_id="p-00001")
    # Over-limit approval by Ada OUTSIDE delegation window -> lead
    rows += _make_pair("GJ-2028-0502", "2028-02-10", "General", "W-502", "Wire payment - Consulting LLC retainer", "PROF FEES 001", "CASH 001", 8000.0, prep_id="p-00001", appr_id="p-00001")
    # Approval by Scope=none employee (p-00004) -> scope breach lead
    rows += _make_pair("GJ-2028-0503", "2028-02-12", "Accounts Payable", "INV-503", "Beta Logistics Inc inv INV-503", "FREIGHT 001", "AP 001", 500.0, prep_id="p-00001", appr_id="p-00004")
    # Pre-disclosure supplier posting (before 2028-06-01) -> late disclosure lead
    rows += _make_pair("GJ-2028-0504", "2028-02-15", "Accounts Payable", "INV-504", "Alpha Components LLC inv INV-504", "INVENTORY 001", "AP 001", 6000.0, prep_id="p-00001", appr_id="p-00002")
    # Post-disclosure supplier posting (after 2028-06-01) -> auto-clear
    rows += _make_pair("GJ-2028-0505", "2028-07-01", "Accounts Payable", "INV-505", "Alpha Components LLC inv INV-505", "INVENTORY 001", "AP 001", 6000.0, prep_id="p-00001", appr_id="p-00002")

    _write_ledger(tmp_path, rows)
    leads, clears = run_reconcilers_with_clears(tmp_path)

    cleared_ids = {e for c in clears if c["reconciler"] == "authority_disclosures" for e in c["all_transaction_ids"]}
    assert {"GJ-2028-0501", "GJ-2028-0505"}.issubset(cleared_ids)

    auth_leads = [l for l in leads if l["reconciler"] == "authority_disclosures"]
    typos = {t for l in auth_leads for t in l["typologies"]}
    assert "authority_limit_no_delegation" in typos
    assert "authority_scope_breach" in typos
    assert "late_conflict_disclosure" in typos
    for l in auth_leads:
        _assert_valid_lead_shape(l)


def test_reconciler_6_share_register_property(tmp_path: Path) -> None:
    """Share register & property title reconciler detects staff owners and unbacked Land/Buildings postings."""
    rdir = tmp_path / "records"
    _write_basic_company(rdir)
    _write_meta_csv(
        rdir / "share_register/all.csv",
        [("Record", "Share register"), ("Source", "Helios Robotics Ltd")],
        ["Holder", "Class", "Shares", "Par value", "Paid in", "Acquired on"],
        [
            ["Helios Parent AG", "common", "1000", "100.00", "500000.00", "2020-01-01"],
        ],
    )
    # Registry extract showing staff member Elena S. Novak is director of Beta Logistics Inc
    reg_dir = rdir / "registry_extract"
    reg_dir.mkdir(parents=True, exist_ok=True)
    (reg_dir / "REG-BETA.html").write_text(
        """<html><body>
        <p>Beta Logistics Inc</p>
        <p>Director: Elena S. Novak</p>
        </body></html>""",
        encoding="utf-8",
    )
    # Property title for SITE-01 ($100k land, $200k building, acquired 2028-02-01)
    pt_dir = rdir / "property_title"
    pt_dir.mkdir(parents=True, exist_ok=True)
    (pt_dir / "SITE-01.html").write_text(
        """<html><body>
        <p>Property title record PARCEL-101</p>
        <table>
          <tr><td>Property</td><td>Main Depot (SITE-01)</td></tr>
          <tr><td>Registered owner</td><td>Helios Robotics Ltd</td></tr>
          <tr><td>Acquired on</td><td>February 1, 2028</td></tr>
          <tr><td>Land cost</td><td>100,000.00</td></tr>
          <tr><td>Building cost</td><td>200,000.00</td></tr>
          <tr><td>Status</td><td>owned</td></tr>
        </table></body></html>""",
        encoding="utf-8",
    )

    rows: list[dict[str, Any]] = []
    # Posting to Beta Logistics Inc (owned/directed by staff member Elena S. Novak)
    rows += _make_pair("GJ-2028-0601", "2028-02-05", "Accounts Payable", "INV-601", "Beta Logistics Inc inv INV-601", "FREIGHT 001", "AP 001", 9000.0)
    # Matching property acquisition (auto-clear)
    rows += [
        {**r} for r in _make_pair("GJ-2028-0602", "2028-02-01", "Property", "W-602", "Purchase Main Depot SITE-01", "LAND 001", "CASH 001", 100000.0)
    ]
    rows += [
        {**r, "Line": 3 if r["Line"] == 1 else 4, "Line ID": f"JEL-602-{r['Line']+2}"}
        for r in _make_pair("GJ-2028-0602", "2028-02-01", "Property", "W-602", "Purchase Main Depot SITE-01", "BUILDINGS 001", "CASH 001", 200000.0)
    ]
    # Unbacked Land posting with no property title record (lead)
    rows += _make_pair("GJ-2028-0603", "2028-05-10", "Property", "W-603", "Wire payment - Mystery Land LLC plot acquisition", "LAND 001", "CASH 001", 250000.0)

    _write_ledger(tmp_path, rows, gzipped=False)
    leads = run_reconcilers(tmp_path)
    clears = run_auto_clears(tmp_path)

    cleared_ids = {e for c in clears if c["reconciler"] == "share_register_property" for e in c["all_transaction_ids"]}
    assert "GJ-2028-0602" in cleared_ids

    sr_leads = [l for l in leads if l["reconciler"] == "share_register_property"]
    typos = {t for l in sr_leads for t in l["typologies"]}
    assert "undisclosed_staff_owner_director" in typos
    assert "property_title_mismatch" in typos
    for l in sr_leads:
        _assert_valid_lead_shape(l)
