"""Unit tests for `pbc_ai.appeal` (Prosecutor & Defence Appeal Court) using synthetic fixtures.

Overview:
    Validates every deterministic Prosecutor check (delegation date/scope/amount,
    approval-override impersonation, payee vs staff former accounts & home address,
    disclosure timing & role, policy allowance contradictions, clerk instruction
    chain, contract clause dates/terms, missing decisive documents, and verified
    free-text model claims) and every Defence check (prior disclosure, valid
    delegation, policy allowance, reversal/void, instructed clerk, historical
    onboarding only, and routine correspondence with on-time shipping / $0 bonus).
"""

from __future__ import annotations

from datetime import date
from typing import Any

from pbc_ai.accusation_gate import evaluate_accusation_gate
from pbc_ai.appeal import (
    apply_appeal_court,
    run_defence_appeal,
    run_prosecutor_appeal,
)
from pbc_ai.practice_loop import StaffAndPolicyIndex


def _make_staff_index(
    *,
    delegations: list[dict[str, Any]] | None = None,
    disclosures: list[dict[str, Any]] | None = None,
    policies: dict[str, Any] | None = None,
) -> StaffAndPolicyIndex:
    """Build a purely synthetic StaffAndPolicyIndex for isolated appeal tests."""
    records = {
        "company_name": "Northstar Widgets Ltd",
        "staff": [
            {
                "Name": "Avery M. Vance",
                "Employee no": "100101",
                "Person ID": "p-101",
                "Title": "General ledger accountant",
                "Department": "Finance",
            },
            {
                "Name": "Blake R. Holloway",
                "Employee no": "100102",
                "Person ID": "p-102",
                "Title": "Finance manager",
                "Department": "Finance",
            },
            {
                "Name": "Casey L. Mercer",
                "Employee no": "100103",
                "Person ID": "p-103",
                "Title": "Financial controller",
                "Department": "Finance",
            },
            {
                "Name": "Dana K. Thorne",
                "Employee no": "100104",
                "Person ID": "p-104",
                "Title": "Accounts payable specialist",
                "Department": "Finance",
            },
            {
                "Name": "Evan J. Sterling",
                "Employee no": "100105",
                "Person ID": "p-105",
                "Title": "Production department manager",
                "Department": "Operations",
            },
            {
                "Name": "Finley T. Brooks",
                "Employee no": "100106",
                "Person ID": "p-106",
                "Title": "Account executive",
                "Department": "Sales",
            },
        ],
        "authority_matrix": [
            {"Title": "Financial controller", "Approval limit": "250000.00", "limit_amount": 250000.0, "is_unlimited": False, "Scope": "own function"},
            {"Title": "Finance manager", "Approval limit": "50000.00", "limit_amount": 50000.0, "is_unlimited": False, "Scope": "own function"},
            {"Title": "General ledger accountant", "Approval limit": "0.00", "limit_amount": 0.0, "is_unlimited": False, "Scope": "own function"},
            {"Title": "Accounts payable specialist", "Approval limit": "0.00", "limit_amount": 0.0, "is_unlimited": False, "Scope": "own function"},
            {"Title": "Production department manager", "Approval limit": "10000.00", "limit_amount": 10000.0, "is_unlimited": False, "Scope": "own function"},
            {"Title": "Account executive", "Approval limit": "0.00", "limit_amount": 0.0, "is_unlimited": False, "Scope": "own function"},
        ],
        "delegations": delegations or [],
        "disclosures": disclosures or [],
        "access_rights": [],
        "policies": policies or {"expense_daily_allowance_no_receipt": True, "sources": {"expense_daily_allowance_no_receipt": "policies/exp.html"}},
    }
    return StaffAndPolicyIndex(records)


def _jv_doc(
    *,
    doc_id: str,
    entry: str,
    dt_str: str,
    jtype: str,
    prep: str,
    appr: str,
    route: str = "override",
    recorded_by: str | None = None,
    amount: str = "2400.00",
) -> dict[str, Any]:
    rec_by = recorded_by or appr
    csv_txt = (
        f"Record,Journal voucher\nSource,Northstar Widgets Ltd\nVoucher,JV-001\n"
        f"Posting date,{dt_str}\nJournal entry,{entry}\nJournal type,{jtype}\n"
        f"Purpose,Wire payment - Summit Advisory\nReason,retainer\n"
        f"Prepared by,{prep}\nApproved by,{appr}\nApproval route,{route}\n"
        f"Approval recorded by,{rec_by}\nReverses entry,None recorded\n\n"
        f"Account,Debit,Credit\nPROF FEES 001,{amount},\nCASH 001,,{amount}\nTotal,{amount},{amount}\n"
    )
    return {"document_id": doc_id, "filename": f"journal_voucher-{entry}.csv", "mime_type": "text/csv", "extracted_text": csv_txt}


def _kv_html(title: str, rows: list[tuple[str, str]], extra_html: str = "") -> str:
    """Render minimal valid Cortea-style HTML with `<table class='kv'>` for docparse."""
    tr_html = "".join(f"<tr><th>{k}</th><td>{v}</td></tr>" for k, v in rows)
    return f"<!doctype html><html><head><title>{title}</title></head><body><h1>{title}</h1><table class='kv'>{tr_html}</table>{extra_html}</body></html>"


def _lines_table(heading: str, headers: list[str], rows: list[list[str]]) -> str:
    """Render minimal valid Cortea-style `<section class='sec'>` + `<table class='lines'>`."""
    th = "".join(f"<th>{h}</th>" for h in headers)
    tb = "".join("<tr>" + "".join(f"<td>{c}</td>" for c in r) + "</tr>" for r in rows)
    return f"<section class='sec'><h3>{heading}</h3><table class='lines'><thead><tr>{th}</tr></thead><tbody>{tb}</tbody></table></section>"


def _wire_doc(doc_id: str, entry: str, dt_str: str, prep: str, appr: str, acct: str, payee: str = "Summit Advisory", amount: str = "2400.00") -> dict[str, Any]:
    html = _kv_html(
        f"Wire transfer instruction WIRE-900",
        [
            ("Wire reference", "WIRE-900"),
            ("Value date", dt_str),
            ("Amount", f"USD {amount}"),
            ("Journal entry", entry),
            ("Beneficiary name", payee),
            ("Beneficiary account", acct),
            ("Prepared by", prep),
            ("Approved by", appr),
        ],
    )
    return {"document_id": doc_id, "filename": f"wire_instruction-{entry}.html", "mime_type": "text/html", "raw_text": html}


# ---------------------------------------------------------------------------
# 1. Prosecutor: Delegation Dates, Scope, Multi-Entry, and Override Impersonation
# ---------------------------------------------------------------------------


def test_prosecutor_overturns_delegation_outside_date_window():
    """Self-approved wire outside close dates fails delegation check and overturns clearance."""
    staff = _make_staff_index(
        delegations=[
            {
                "From": "Casey L. Mercer (p-103)",
                "To": "Avery M. Vance (p-101)",
                "from_name": "Casey L. Mercer",
                "from_id": "p-103",
                "to_name": "Avery M. Vance",
                "to_id": "p-101",
                "Valid from": "2025-03-27",
                "Valid to": "2025-03-31",
                "valid_from": "2025-03-27",
                "valid_to": "2025-03-31",
                "Scope": "period-end close",
                "scope": "period-end close",
            }
        ]
    )
    docs = [
        _jv_doc(doc_id="d-jv", entry="JE-100", dt_str="2025-04-02", jtype="payment", prep="Avery M. Vance (p-101)", appr="Avery M. Vance (p-101)"),
        _wire_doc("d-wire", "JE-100", "2025-04-02", "Avery M. Vance (p-101)", "Avery M. Vance (p-101)", "ACCT-999000111"),
    ]
    ledger = [{"Entry number": "JE-100", "Posting date": date(2025, 4, 2), "Source": "General", "Memo": "Wire payment - Summit Advisory", "Debit": 2400.0, "Credit": 0.0, "Preparer": "Avery M. Vance", "Approver": "Avery M. Vance", "Preparer ID": "p-101", "Approver ID": "p-101"}]
    res = run_prosecutor_appeal(
        lead={"lead_id": "L1", "typologies": ["sod_self_approval"], "primary_person": {"name": "Avery M. Vance", "person_id": "p-101", "employee_id": "100101"}},
        original_decision="clear",
        clearing_summary="Cleared as delegated routine wire.",
        entries_pulled=["JE-100"],
        documents=docs,
        ledger_rows=ledger,
        staff_index=staff,
    )
    assert res.outcome == "overturned"
    assert res.candidate_name == "Avery M. Vance"
    assert any(c.check_name == "delegation_coverage" and c.status == "failed" for c in res.checks)


def test_prosecutor_overturns_period_end_scope_on_wire_payment():
    """Wire payment inside period-end calendar dates still fails because scope is 'period-end close'."""
    staff = _make_staff_index(
        delegations=[
            {
                "From": "Casey L. Mercer (p-103)",
                "To": "Avery M. Vance (p-101)",
                "from_id": "p-103",
                "to_id": "p-101",
                "valid_from": "2025-12-29",
                "valid_to": "2025-12-31",
                "scope": "period-end close",
            }
        ]
    )
    docs = [
        _jv_doc(doc_id="d-jv2", entry="JE-101", dt_str="2025-12-30", jtype="payment", prep="Avery M. Vance (p-101)", appr="Avery M. Vance (p-101)"),
        _wire_doc("d-wire2", "JE-101", "2025-12-30", "Avery M. Vance (p-101)", "Avery M. Vance (p-101)", "ACCT-999000112"),
    ]
    ledger = [{"Entry number": "JE-101", "Posting date": date(2025, 12, 30), "Source": "General", "Memo": "Wire payment - Summit Advisory", "Debit": 4500.0, "Credit": 0.0, "Preparer": "Avery M. Vance", "Approver": "Avery M. Vance", "Preparer ID": "p-101", "Approver ID": "p-101"}]
    res = run_prosecutor_appeal(
        lead={"lead_id": "L2", "typologies": ["sod_self_approval"], "primary_person": {"name": "Avery M. Vance", "person_id": "p-101"}},
        original_decision="clear",
        clearing_summary="Covered by period-end close delegation.",
        entries_pulled=["JE-101"],
        documents=docs,
        ledger_rows=ledger,
        staff_index=staff,
    )
    assert res.outcome == "overturned"
    assert res.candidate_name == "Avery M. Vance"
    assert "period-end close" in (res.contradicting_fact or "").lower()


def test_prosecutor_upholds_valid_standing_delegation():
    """Standing journal approval covering full year & delegator limit upholds clearance."""
    staff = _make_staff_index(
        delegations=[
            {
                "From": "Casey L. Mercer (p-103)",
                "To": "Blake R. Holloway (p-102)",
                "from_id": "p-103",
                "to_id": "p-102",
                "valid_from": "2025-01-15",
                "valid_to": "2025-12-24",
                "scope": "standing journal approval",
            }
        ]
    )
    docs = [
        _jv_doc(doc_id="d-jv3", entry="JE-102", dt_str="2025-06-10", jtype="payment", prep="Blake R. Holloway (p-102)", appr="Blake R. Holloway (p-102)", amount="85000.00"),
        _wire_doc("d-wire3", "JE-102", "2025-06-10", "Blake R. Holloway (p-102)", "Blake R. Holloway (p-102)", "ACCT-999000113", amount="85000.00"),
        {"document_id": "d-hist3", "filename": "entry_change_history-JE-102.csv", "mime_type": "text/csv", "extracted_text": "Record,Change history about a ledger entry\nJournal entry,JE-102\n\nChanged at,Changed by,Record,Record type,Field,Old value,New value\n2025-06-10 10:00,Blake R. Holloway (p-102),JE-102,manual_journals,approval,pending,approved as p-102\n"},
    ]
    ledger = [{"Entry number": "JE-102", "Posting date": date(2025, 6, 10), "Source": "General", "Memo": "Wire payment - Legit Agency per agreement", "Debit": 85000.0, "Credit": 0.0, "Preparer": "Blake R. Holloway", "Approver": "Blake R. Holloway", "Preparer ID": "p-102", "Approver ID": "p-102"}]
    res = run_prosecutor_appeal(
        lead={"lead_id": "L3", "typologies": ["sod_self_approval"], "primary_person": {"name": "Blake R. Holloway", "person_id": "p-102"}},
        original_decision="clear",
        clearing_summary="Standing journal approval delegation from controller covers the full year.",
        entries_pulled=["JE-102"],
        documents=docs,
        ledger_rows=ledger,
        staff_index=staff,
    )
    assert res.outcome == "upheld"
    assert any(c.check_name == "delegation_coverage" and c.status == "passed" for c in res.checks)


def test_prosecutor_requests_one_more_doc_when_other_lead_entry_uncovered():
    """If examined entry is covered but another entry of the SAME lead falls outside delegation, request it."""
    staff = _make_staff_index(
        delegations=[
            {
                "From": "Casey L. Mercer (p-103)",
                "To": "Blake R. Holloway (p-102)",
                "from_id": "p-103",
                "to_id": "p-102",
                "valid_from": "2025-01-15",
                "valid_to": "2025-06-30",
                "scope": "standing journal approval",
            }
        ]
    )
    docs = [
        _jv_doc(doc_id="d-jv4", entry="JE-103", dt_str="2025-05-10", jtype="payment", prep="Blake R. Holloway (p-102)", appr="Blake R. Holloway (p-102)"),
    ]
    all_rows = [
        {"Entry number": "JE-103", "Posting date": date(2025, 5, 10), "Source": "General", "Memo": "Wire payment - Vendor A", "Debit": 5000.0, "Credit": 0.0, "Preparer": "Blake R. Holloway", "Approver": "Blake R. Holloway", "Preparer ID": "p-102", "Approver ID": "p-102"},
        {"Entry number": "JE-104", "Posting date": date(2025, 9, 15), "Source": "General", "Memo": "Wire payment - Vendor B", "Debit": 75000.0, "Credit": 0.0, "Preparer": "Blake R. Holloway", "Approver": "Blake R. Holloway", "Preparer ID": "p-102", "Approver ID": "p-102"},
    ]
    res = run_prosecutor_appeal(
        lead={"lead_id": "L4", "typologies": ["sod_self_approval"], "all_transaction_ids": ["JE-103", "JE-104"], "primary_person": {"name": "Blake R. Holloway", "person_id": "p-102"}},
        original_decision="clear",
        clearing_summary="Delegation covers JE-103.",
        entries_pulled=["JE-103"],
        documents=docs,
        ledger_rows=[all_rows[0]],
        all_lead_ledger_rows=all_rows,
        staff_index=staff,
        can_pull_more=True,
    )
    assert res.outcome == "needs_one_more_document"
    assert res.requested_entry_number == "JE-104"


def test_prosecutor_overturns_approval_override_impersonation():
    """An approval recorded via override in ANOTHER employee's name overturns 'approved by X'."""
    staff = _make_staff_index()
    docs = [
        {
            "document_id": "d-imp",
            "filename": "entry_change_history-JE-105.csv",
            "mime_type": "text/csv",
            "extracted_text": (
                "Record,Change history about a ledger entry\nJournal entry,JE-105\n\n"
                "Changed at,Changed by,Record,Record type,Field,Old value,New value\n"
                "2025-05-12 09:05,Avery M. Vance (p-101),JE-105,manual_journals,approval,pending,approved as p-102\n"
            ),
        },
        _wire_doc("d-wimp", "JE-105", "2025-05-12", "Avery M. Vance (p-101)", "Blake R. Holloway (p-102)", "ACCT-888111"),
    ]
    res = run_prosecutor_appeal(
        lead={"lead_id": "L5", "typologies": ["unlisted_wire_payee"], "primary_person": {"name": "Avery M. Vance", "person_id": "p-101"}},
        original_decision="clear",
        clearing_summary="Approved by Blake R. Holloway under standing delegation.",
        entries_pulled=["JE-105"],
        documents=docs,
        ledger_rows=[{"Entry number": "JE-105", "Posting date": date(2025, 5, 12), "Source": "General", "Memo": "Wire payment - Crest Studio", "Debit": 12000.0, "Credit": 0.0, "Preparer": "Avery M. Vance", "Approver": "Blake R. Holloway"}],
        staff_index=staff,
    )
    assert res.outcome == "overturned"
    assert res.candidate_name == "Avery M. Vance"
    assert any(c.check_name == "approval_override_impersonation" and c.status == "failed" for c in res.checks)


# ---------------------------------------------------------------------------
# 2. Prosecutor: Payee Account / Address Cross-Check vs Staff Records
# ---------------------------------------------------------------------------


def test_prosecutor_overturns_wire_to_former_payroll_account():
    """Wire destination matching employee's former payroll account in bank_change_history overturns clearance."""
    staff = _make_staff_index()
    docs = [
        _wire_doc("d-wprev", "JE-200", "2025-05-05", "Avery M. Vance (p-101)", "Blake R. Holloway (p-102)", "ACCT-555000111", payee="Harbor Counsel"),
        {
            "document_id": "d-bch",
            "filename": "bank_change_history-p-101.csv",
            "mime_type": "text/csv",
            "extracted_text": (
                "Record,Payroll bank detail change history\nEmployee number,100101\nName,Avery M. Vance\nPerson ID,p-101\n\n"
                "Changed on,Old account,New account,Request\n"
                "2025-01-14,ACCT-555000111,ACCT-777000222,BCR-901\n"
            ),
        },
    ]
    res = run_prosecutor_appeal(
        lead={"lead_id": "L6", "typologies": ["unlisted_wire_payee"]},
        original_decision="clear",
        clearing_summary="Paid to external third-party firm Harbor Counsel.",
        entries_pulled=["JE-200"],
        documents=docs,
        ledger_rows=[{"Entry number": "JE-200", "Posting date": date(2025, 5, 5), "Source": "General", "Memo": "Wire payment - Harbor Counsel", "Debit": 900.0, "Credit": 0.0}],
        staff_index=staff,
    )
    assert res.outcome == "overturned"
    assert res.candidate_name == "Avery M. Vance"
    assert any(c.check_name == "payee_matches_staff_account" and c.status == "failed" for c in res.checks)


def test_prosecutor_overturns_payee_address_matching_staff_home_address():
    """Payee setup address matching active employee's personnel_file home address overturns clearance."""
    staff = _make_staff_index()
    docs = [
        _wire_doc("d-waddr", "JE-201", "2025-06-15", "Avery M. Vance (p-101)", "Blake R. Holloway (p-102)", "ACCT-555000999", payee="Pine Architects"),
        {
            "document_id": "d-ps",
            "filename": "payee_setup-ACCT-555000999.html",
            "mime_type": "text/html",
            "raw_text": _kv_html(
                "Payee setup record",
                [
                    ("Account", "ACCT-555000999"),
                    ("Payee name as keyed", "Pine Architects"),
                    ("Address as keyed", "412 Elm Terrace; Riverdale"),
                    ("Set up from", "payee setup form"),
                    ("First paid on", "2025-02-01"),
                    ("Account entered on that payment by", "Avery M. Vance (p-101)"),
                ],
            ),
        },
        {
            "document_id": "d-pf",
            "filename": "personnel_file-p-101.html",
            "mime_type": "text/html",
            "raw_text": _kv_html(
                "Personnel file",
                [
                    ("Employee", "Avery M. Vance (p-101)"),
                    ("Title", "General ledger accountant"),
                    ("Home address", "412 Elm Terrace, Riverdale"),
                    ("Payroll account", "ACCT-111222333"),
                ],
            ),
        },
    ]
    res = run_prosecutor_appeal(
        lead={"lead_id": "L7", "typologies": ["unlisted_wire_payee"]},
        original_decision="clear",
        clearing_summary="Paid to external firm Pine Architects.",
        entries_pulled=["JE-201"],
        documents=docs,
        ledger_rows=[{"Entry number": "JE-201", "Posting date": date(2025, 6, 15), "Source": "General", "Memo": "Wire payment - Pine Architects", "Debit": 14000.0, "Credit": 0.0}],
        staff_index=staff,
    )
    assert res.outcome == "overturned"
    assert res.candidate_name == "Avery M. Vance"
    assert any(c.check_name == "payee_matches_staff_address" and c.status == "failed" for c in res.checks)


# ---------------------------------------------------------------------------
# 3. Prosecutor: Disclosure, Policy Allowance, Clerk Instruction, Contract, Missing Docs, Free-Text
# ---------------------------------------------------------------------------


def test_prosecutor_overturns_late_disclosure_with_active_role():
    """Disclosure filed AFTER first posting with active PO requester role fails disclosure check."""
    staff = _make_staff_index(
        disclosures=[
            {
                "Filed on": "2025-11-20",
                "Employee": "Evan J. Sterling (p-105)",
                "employee_name": "Evan J. Sterling",
                "person_id": "p-105",
                "Supplier": "Sterling Advisory LLC",
                "Supplier ID": "sup-50",
                "Nature": "100% owner",
            }
        ]
    )
    docs = [
        {
            "document_id": "d-reg",
            "filename": "registry_extract-REG-50.html",
            "mime_type": "text/html",
            "raw_text": _kv_html(
                "Company registry extract",
                [
                    ("Registration number", "REG-50"),
                    ("Entity", "Sterling Advisory LLC"),
                    ("Status", "active"),
                ],
                extra_html=_lines_table(
                    "Shareholders",
                    ["Name", "Holding", "Since"],
                    [["Evan J. Sterling", "100 percent", "2024-01-01"]],
                ),
            ),
        },
        {
            "document_id": "d-po",
            "filename": "purchase_order-PO-50.html",
            "mime_type": "text/html",
            "raw_text": _kv_html(
                "Purchase order",
                [
                    ("Purchase order", "PO-50"),
                    ("Supplier", "Sterling Advisory LLC"),
                    ("Requested by", "Evan J. Sterling (p-105)"),
                    ("Order total", "USD 15,000.00"),
                ],
            ),
        },
    ]
    res = run_prosecutor_appeal(
        lead={"lead_id": "L8", "entity_id": "sup-50", "entity_name": "Sterling Advisory LLC", "typologies": ["fast_pay_terms_violation"]},
        original_decision="clear",
        clearing_summary="Cleared because disclosure is on file in disclosures/all.csv.",
        is_disclosed_interest=True,
        entries_pulled=["JE-300"],
        documents=docs,
        ledger_rows=[{"Entry number": "JE-300", "Posting date": date(2025, 3, 15), "Source": "Accounts Payable", "Debit": 15000.0, "Credit": 0.0}],
        staff_index=staff,
    )
    assert res.outcome == "overturned"
    assert res.candidate_name == "Evan J. Sterling"
    assert any(c.check_name == "disclosure_timing_and_role" and c.status == "failed" for c in res.checks)


def test_prosecutor_overturns_policy_allowance_contradicted_by_cancelled_trip():
    """Policy allowance clearance fails when correspondence proves the trip was cancelled."""
    staff = _make_staff_index()
    docs = [
        {
            "document_id": "d-cf",
            "filename": "claim_form-JE-400.html",
            "mime_type": "text/html",
            "raw_text": _kv_html(
                "Expense claim form",
                [
                    ("Claim ID", "EC-400"),
                    ("Claimant", "Finley T. Brooks (p-106)"),
                    ("Approved by", "Evan J. Sterling (p-105)"),
                    ("Total claimed", "USD 490.00"),
                    ("Reimbursed to account", "ACCT-106"),
                ],
                extra_html=_lines_table(
                    "Claim lines",
                    ["Line", "Category", "Merchant", "Claimed", "Note"],
                    [["1", "Travel", "Daily travel allowance", "USD 490.00", "allowance per travel policy; no receipt required"]],
                ),
            ),
        },
        {
            "document_id": "d-corr",
            "filename": "entry_correspondence-JE-400.html",
            "mime_type": "text/html",
            "extracted_text": (
                "Correspondence about a ledger entry\n"
                "Finley T. Brooks (p-106) 2025-05-10 09:00\nSubject: Re: Expo\n"
                "The conference trip was cancelled last week so I did not travel.\n"
            ),
        },
    ]
    res = run_prosecutor_appeal(
        lead={"lead_id": "L9", "typologies": ["expense_threshold_structuring"]},
        original_decision="clear",
        clearing_summary="Standard daily travel allowance under travel policy; no receipt required.",
        entries_pulled=["JE-400"],
        documents=docs,
        ledger_rows=[{"Entry number": "JE-400", "Posting date": date(2025, 5, 11), "Source": "Expense Claims", "Debit": 490.0, "Credit": 0.0}],
        staff_index=staff,
    )
    assert res.outcome == "overturned"
    assert res.candidate_name == "Finley T. Brooks"
    assert any(c.check_name == "policy_allowance_conditions" and c.status == "failed" for c in res.checks)


def test_prosecutor_overturns_clerk_clearance_and_names_instructing_manager():
    """When routine AP clerk was cleared, Prosecutor finds instructing manager behind bank diversion."""
    staff = _make_staff_index()
    docs = [
        {
            "document_id": "d-ch",
            "filename": "entry_change_history-JE-500.csv",
            "mime_type": "text/csv",
            "extracted_text": (
                "Record,Change history about a ledger entry\nJournal entry,JE-500\nSupplier onboarded by,Blake R. Holloway (p-102)\n\n"
                "Changed at,Changed by,Record,Record type,Field,Old value,New value\n"
                "2025-07-01 10:00,Evan J. Sterling (p-105),sup-99,suppliers,bank_account,ACCT-OLD,ACCT-DIVERT\n"
            ),
        },
        {
            "document_id": "d-em",
            "filename": "entry_correspondence-JE-500.html",
            "mime_type": "text/html",
            "extracted_text": (
                "Correspondence about a ledger entry\n"
                "Evan J. Sterling (p-105) 2025-07-02 11:00\nTo: Dana K. Thorne (p-104)\n"
                "Subject: Reissued invoice\n"
                "Please process the reissued invoice under the new number against the same PO and override duplicate check using the new bank account.\n"
            ),
        },
    ]
    disp = apply_appeal_court(
        lead={"lead_id": "L10", "typologies": ["duplicate_double_paid_invoice"], "primary_person": {"name": "Dana K. Thorne", "person_id": "p-104", "title": "Accounts payable specialist"}},
        original_decision="clear",
        clearing_summary="Dana K. Thorne is a routine AP clerk following instructions.",
        is_only_routine_clerk=True,
        gate_result=None,
        candidate_row=None,
        cited_document_ids=["d-ch"],
        entries_pulled=["JE-500"],
        documents=docs,
        ledger_rows=[{"Entry number": "JE-500", "Posting date": date(2025, 7, 3), "Source": "Accounts Payable", "Debit": 25000.0, "Credit": 0.0}],
        staff_index=staff,
        enabled=True,
    )
    assert disp.final_decision == "accuse"
    assert disp.appeal_outcome == "overturned"
    assert disp.candidate_name == "Evan J. Sterling"
    assert disp.gate_result is not None and disp.gate_result.allowed


def test_prosecutor_overturns_expired_contract_on_billing_override():
    """Billing hold overridden before shipment under an EXPIRED contract fails contract check."""
    staff = _make_staff_index()
    docs = [
        {
            "document_id": "d-so",
            "filename": "sales_order-JE-600.html",
            "mime_type": "text/html",
            "raw_text": _kv_html(
                "Sales order",
                [
                    ("Sales order", "SO-600"),
                    ("Customer", "Acme Corp"),
                    ("Billing release overridden by", "Finley T. Brooks (p-106)"),
                    ("Net order value", "USD 40,000.00"),
                ],
            ),
        },
        {
            "document_id": "d-disp",
            "filename": "dispatch_record-JE-600.csv",
            "mime_type": "text/csv",
            "raw_text": (
                "Record,Dispatch record\nSource,Northstar Widgets Ltd\n"
                "Sales order,SO-600\nCustomer invoice,INV-600\n\n"
                "Delivery note,Shipped on,Site,Carrier,Tracking\n"
                "DN-600,2026-01-12,Main,FastShip,TRK-600\n"
            ),
        },
        {
            "document_id": "d-con",
            "filename": "contract_file-JE-600.html",
            "mime_type": "text/html",
            "raw_text": _kv_html(
                "Customer contract file",
                [("Customer", "Acme Corp")],
                extra_html=_lines_table(
                    "Contracts",
                    ["Reference", "Type", "Term start", "Term end", "Signed on", "Contract value"],
                    [["C-600", "advance_billing", "2024-01-01", "2024-12-31", "2024-01-01", "USD 50,000.00"]],
                ),
            ),
        },
    ]
    res = run_prosecutor_appeal(
        lead={"lead_id": "L11", "typologies": ["revenue_cutoff_manipulation"]},
        original_decision="clear",
        clearing_summary="Advance billing permitted by contract clause C-600.",
        entries_pulled=["JE-600"],
        documents=docs,
        ledger_rows=[{"Entry number": "JE-600", "Posting date": date(2025, 12, 30), "Source": "Sales", "Debit": 40000.0, "Credit": 0.0}],
        staff_index=staff,
    )
    assert res.outcome == "overturned"
    assert res.candidate_name == "Finley T. Brooks"
    assert any(c.check_name == "contract_clause_coverage" and c.status == "failed" for c in res.checks)


def test_prosecutor_requests_linked_entry_when_core_docs_missing():
    """When 'no evidence found' clearance lacks entry_change_history & correspondence, request 1 linked entry."""
    staff = _make_staff_index()
    docs = [
        {
            "document_id": "d-bs",
            "filename": "bank_statement-JE-700.csv",
            "mime_type": "text/csv",
            "extracted_text": "Record,Account statement extract\nDate,Journal entry,Description,Paid out,Paid in,Balance,Counterparty,Account\n2025-05-01,JE-700,AP pymt,1000.00,-,-,Vendor X,ACCT-1\n",
        }
    ]
    all_rows = [
        {"Entry number": "JE-700", "Posting date": date(2025, 5, 1), "Source": "Cash Disbursements", "Debit": 1000.0, "Credit": 0.0},
        {"Entry number": "JE-701", "Posting date": date(2025, 4, 28), "Source": "Accounts Payable", "Debit": 1000.0, "Credit": 0.0},
    ]
    res = run_prosecutor_appeal(
        lead={"lead_id": "L12", "typologies": ["fast_pay_terms_violation"], "all_transaction_ids": ["JE-700", "JE-701"]},
        original_decision="clear",
        clearing_summary="No evidence of misconduct found.",
        entries_pulled=["JE-700"],
        documents=docs,
        ledger_rows=[all_rows[0]],
        all_lead_ledger_rows=all_rows,
        staff_index=staff,
        can_pull_more=True,
    )
    assert res.outcome == "needs_one_more_document"
    assert res.requested_entry_number == "JE-701"


def test_prosecutor_free_text_claim_verified_and_hallucination_rejected():
    """Model free-text claims succeed only when quote is verbatim in held doc and actor is active."""
    staff = _make_staff_index()
    docs = [
        {
            "document_id": "d-txt",
            "filename": "entry_correspondence-JE-800.html",
            "mime_type": "text/html",
            "extracted_text": (
                "Correspondence about a ledger entry\n"
                "Evan J. Sterling (p-105) 2025-08-01 12:00\nSubject: Side deal\n"
                "Please split the quote into two invoices so it stays below my approval limit.\n"
            ),
        },
        {
            "document_id": "d-hist",
            "filename": "entry_change_history-JE-800.csv",
            "mime_type": "text/csv",
            "extracted_text": "Record,Change history about a ledger entry\nJournal entry,JE-800\n\nChanged at,Changed by,Record,Record type,Field,Old value,New value\nNone recorded,-,-,-,-,-,-\n",
        },
    ]
    # 1. Hallucinated quote is rejected -> upheld
    bad_res = run_prosecutor_appeal(
        lead={"lead_id": "L13", "typologies": ["split_threshold_14d"]},
        original_decision="clear",
        clearing_summary="No misconduct found.",
        entries_pulled=["JE-800"],
        documents=docs,
        ledger_rows=[{"Entry number": "JE-800", "Posting date": date(2025, 8, 2), "Source": "Accounts Payable", "Debit": 9000.0, "Credit": 0.0}],
        staff_index=staff,
        model_caller=lambda **_: {
            "contradiction_found": True,
            "candidate_name": "Evan J. Sterling",
            "cited_document_id": "d-txt",
            "exact_verbatim_quote": "This invented quote is not in the email at all",
            "explanation": "Hallucinated.",
            "model_used": "gemini-4-neon",
        },
    )
    assert bad_res.outcome == "upheld"

    # 2. Verbatim quote + active sender -> overturned
    good_res = run_prosecutor_appeal(
        lead={"lead_id": "L13", "typologies": ["split_threshold_14d"]},
        original_decision="clear",
        clearing_summary="No misconduct found.",
        entries_pulled=["JE-800"],
        documents=docs,
        ledger_rows=[{"Entry number": "JE-800", "Posting date": date(2025, 8, 2), "Source": "Accounts Payable", "Debit": 9000.0, "Credit": 0.0}],
        staff_index=staff,
        model_caller=lambda **_: {
            "contradiction_found": True,
            "candidate_name": "Evan J. Sterling",
            "cited_document_id": "d-txt",
            "exact_verbatim_quote": "Please split the quote into two invoices so it stays below my approval limit.",
            "explanation": "Explicit instruction to evade approval threshold.",
            "model_used": "gemini-4-neon",
        },
    )
    assert good_res.outcome == "overturned"
    assert good_res.candidate_name == "Evan J. Sterling"


# ---------------------------------------------------------------------------
# 4. Defence Pass: Stops False Accusations, Never Creates New Accusations
# ---------------------------------------------------------------------------


def test_defence_downgrades_historical_onboarding_only():
    """Accusation resting solely on pre-period supplier onboarding (years earlier) is downgraded."""
    staff = _make_staff_index()
    evan = staff.resolve_person(name="Evan J. Sterling")
    assert evan is not None
    docs = [
        {
            "document_id": "d-onb",
            "filename": "entry_change_history-JE-900.csv",
            "mime_type": "text/csv",
            "extracted_text": (
                "Record,Change history about a ledger entry\nJournal entry,JE-900\n"
                "Supplier onboarded by,Evan J. Sterling (p-105)\nSupplier onboarded on,2023-04-12\n\n"
                "Changed at,Changed by,Record,Record type,Field,Old value,New value\n"
                "None recorded,-,-,-,-,-,-\n"
            ),
        },
    ]
    res = run_defence_appeal(
        lead={"lead_id": "D1", "typologies": ["fast_pay_terms_violation"]},
        candidate_row=evan,
        entries_pulled=["JE-900"],
        documents=docs,
        ledger_rows=[{"Entry number": "JE-900", "Posting date": date(2025, 8, 15), "Source": "Accounts Payable", "Debit": 5000.0, "Credit": 0.0}],
        staff_index=staff,
    )
    assert res.outcome == "downgraded"
    assert any(c.check_name == "defence_historical_onboarding_only" and c.status == "failed" for c in res.checks)


def test_defence_downgrades_routine_correspondence_with_ontime_shipment_and_zero_bonus():
    """Accusation resting solely on routine correspondence when goods shipped same day & $0 bonus is downgraded."""
    staff = _make_staff_index()
    finley = staff.resolve_person(name="Finley T. Brooks")
    assert finley is not None
    docs = [
        {
            "document_id": "d-em901",
            "filename": "entry_correspondence-JE-901.html",
            "mime_type": "text/html",
            "extracted_text": (
                "Correspondence about a ledger entry\n"
                "Finley T. Brooks (p-106) 2025-12-29 10:00\nTo: Dana K. Thorne (p-104)\n"
                "Subject: December invoicing\nPlease make sure this shipment is dated this month.\n"
            ),
        },
        {
            "document_id": "d-disp901",
            "filename": "dispatch_record-JE-901.html",
            "mime_type": "text/html",
            "extracted_text": "Dispatch record\nSales order | SO-901\nCustomer invoice | INV-901\nDelivery note | Shipped on | Site\nDN-901 | 2025-12-29 | Main\n",
        },
        {
            "document_id": "d-inc901",
            "filename": "incentive_statement-p-106.csv",
            "mime_type": "text/csv",
            "extracted_text": (
                "Record,Incentive statement with credited invoices\nEmployee,Finley T. Brooks\nPerson ID,p-106\n\n"
                "Period,Prior year booked,Target,Booked,Payout,Paid in,Credited after the period,Clawback due,Clawback period\n"
                "2025-Q4,1000000.00,1200000.00,980000.00,0.00,None recorded,0.00,0.00,None recorded\n"
            ),
        },
    ]
    res = run_defence_appeal(
        lead={"lead_id": "D2", "typologies": ["revenue_cutoff_reversal"]},
        candidate_row=finley,
        entries_pulled=["JE-901"],
        documents=docs,
        ledger_rows=[{"Entry number": "JE-901", "Posting date": date(2025, 12, 29), "Source": "Sales", "Debit": 18000.0, "Credit": 0.0}],
        staff_index=staff,
    )
    assert res.outcome == "downgraded"
    assert any(c.check_name == "defence_routine_correspondence_and_motive" and c.status == "failed" for c in res.checks)


def test_defence_downgrades_prior_disclosure_and_stores_receipt():
    """Accusation covered by timely prior disclosure in free records is downgraded."""
    staff = _make_staff_index(
        disclosures=[
            {
                "Filed on": "2025-01-15",
                "Employee": "Evan J. Sterling (p-105)",
                "employee_name": "Evan J. Sterling",
                "person_id": "p-105",
                "Supplier": "Optics Co",
                "Supplier ID": "sup-77",
                "Nature": "household account shared",
            }
        ]
    )
    evan = staff.resolve_person(name="Evan J. Sterling")
    assert evan is not None
    docs = [
        {
            "document_id": "d-gr77",
            "filename": "goods_receipt-JE-902.html",
            "mime_type": "text/html",
            "extracted_text": "Goods receipt\nPurchase order | PO-77\nSupplier | Optics Co\nAccepted by | Blake R. Holloway (p-102)\nStores log entry | Logged by\nSL-77 | Blake R. Holloway (p-102)\n",
        }
    ]
    res = run_defence_appeal(
        lead={"lead_id": "D3", "entity_id": "sup-77", "entity_name": "Optics Co", "typologies": ["fast_pay_terms_violation"]},
        candidate_row=evan,
        entries_pulled=["JE-902"],
        documents=docs,
        ledger_rows=[{"Entry number": "JE-902", "Posting date": date(2025, 4, 10), "Source": "Accounts Payable", "Debit": 12000.0, "Credit": 0.0}],
        staff_index=staff,
    )
    assert res.outcome == "downgraded"
    assert any(c.check_name == "defence_prior_disclosure" and c.status == "failed" for c in res.checks)


def test_defence_downgrades_valid_delegation_and_reversal_and_instructed_clerk():
    """Defence catches valid standing delegation, voided duplicate reversal, and instructed clerk."""
    staff = _make_staff_index(
        delegations=[
            {
                "From": "Casey L. Mercer (p-103)",
                "To": "Blake R. Holloway (p-102)",
                "from_id": "p-103",
                "to_id": "p-102",
                "valid_from": "2025-01-01",
                "valid_to": "2025-12-31",
                "scope": "standing journal approval",
            }
        ]
    )
    blake = staff.resolve_person(name="Blake R. Holloway")
    dana = staff.resolve_person(name="Dana K. Thorne")
    assert blake is not None and dana is not None

    # 1. Valid delegation
    res_del = run_defence_appeal(
        lead={"lead_id": "D4", "typologies": ["sod_self_approval"]},
        candidate_row=blake,
        entries_pulled=["JE-903"],
        documents=[_jv_doc(doc_id="d-jv903", entry="JE-903", dt_str="2025-05-05", jtype="payment", prep="Blake R. Holloway (p-102)", appr="Blake R. Holloway (p-102)")],
        ledger_rows=[{"Entry number": "JE-903", "Posting date": date(2025, 5, 5), "Source": "General", "Memo": "Wire payment - Legit Co", "Debit": 2400.0, "Credit": 0.0}],
        staff_index=staff,
    )
    assert res_del.outcome == "downgraded"
    assert any(c.check_name == "defence_valid_delegation" and c.status == "failed" for c in res_del.checks)

    # 2. Bona fide voided duplicate reversal
    res_rev = run_defence_appeal(
        lead={"lead_id": "D5", "typologies": ["duplicate_double_paid_invoice"]},
        candidate_row=dana,
        entries_pulled=["JE-904"],
        documents=[{"document_id": "d-rev", "filename": "entry_correspondence-JE-904.html", "mime_type": "text/html", "extracted_text": "Caught duplicate keying of INV-904; posted void reversal before payment run."}],
        ledger_rows=[{"Entry number": "JE-904", "Posting date": date(2025, 5, 6), "Source": "Accounts Payable", "Debit": 3000.0, "Credit": 0.0}],
        staff_index=staff,
    )
    assert res_rev.outcome == "downgraded"
    assert any(c.check_name == "defence_reversal_or_void" and c.status == "failed" for c in res_rev.checks)

    # 3. Routine clerk following written instruction
    docs_clk = [
        {
            "document_id": "d-em905",
            "filename": "entry_correspondence-JE-905.html",
            "mime_type": "text/html",
            "raw_text": (
                "<!doctype html><html><body><h1>Correspondence about a ledger entry</h1>"
                "<div class='msg'><div class='f'>Evan J. Sterling (p-105)</div>"
                "<div class='d'>2025-05-07 10:00</div>"
                "<div class='to'>Dana K. Thorne (p-104)</div>"
                "<div class='subj'>Reissue</div>"
                "<div class='b'>Please override duplicate check and process the reissued invoice against the same PO.</div></div>"
                "</body></html>"
            ),
        },
        {
            "document_id": "d-ap905",
            "filename": "ap_voucher-JE-905.html",
            "mime_type": "text/html",
            "raw_text": _kv_html(
                "AP voucher",
                [
                    ("Journal entry", "JE-905"),
                    ("Duplicate check result", "Duplicate"),
                    ("Duplicate check overridden by", "Dana K. Thorne (p-104)"),
                ],
            ),
        },
    ]
    res_clk = run_defence_appeal(
        lead={"lead_id": "D6", "typologies": ["duplicate_double_paid_invoice"]},
        candidate_row=dana,
        entries_pulled=["JE-905"],
        documents=docs_clk,
        ledger_rows=[{"Entry number": "JE-905", "Posting date": date(2025, 5, 7), "Source": "Accounts Payable", "Debit": 9000.0, "Credit": 0.0}],
        staff_index=staff,
    )
    assert res_clk.outcome == "downgraded"
    assert any(c.check_name == "defence_instructed_clerk" and c.status == "failed" for c in res_clk.checks)


def test_appeal_court_respects_disabled_flag():
    """Setting enabled=False makes apply_appeal_court a strict no-op."""
    staff = _make_staff_index()
    disp = apply_appeal_court(
        lead={"lead_id": "L-OFF", "typologies": ["sod_self_approval"]},
        original_decision="clear",
        clearing_summary="Original clearance.",
        gate_result=None,
        candidate_row=None,
        cited_document_ids=[],
        entries_pulled=["JE-1"],
        documents=[],
        ledger_rows=[],
        staff_index=staff,
        enabled=False,
    )
    assert disp.final_decision == "clear"
    assert disp.appeal_outcome == "skipped"
    assert disp.units_spent == 0


def test_rejected_appeal_pull_keeps_entry_out_of_evidence(monkeypatch):
    """Keep a rejected appeal unresolved and count its reported units."""
    from pbc_ai import appeal

    prosecutor_calls = []
    pull_calls = []

    def request_more(**kwargs):
        """Request one specific new Entry number."""
        prosecutor_calls.append(kwargs["can_pull_more"])
        return appeal.AppealResult(
            side="prosecutor",
            original_decision="clear",
            clearing_reason_kind="missing_evidence",
            outcome="needs_one_more_document",
            requested_entry_number="JE-2",
        )

    def reject(entry):
        """Simulate a scope rejection with an explicitly reported charge."""
        pull_calls.append(entry)
        return None, 1

    monkeypatch.setattr(appeal, "run_prosecutor_appeal", request_more)
    result = apply_appeal_court(
        lead={"lead_id": "L-REJECTED"},
        original_decision="clear",
        clearing_summary="Original clearance.",
        gate_result=None,
        candidate_row=None,
        cited_document_ids=[],
        entries_pulled=["JE-1"],
        documents=[],
        ledger_rows=[],
        staff_index=_make_staff_index(),
        pull_one_entry_fn=reject,
        can_pull_more=True,
    )
    assert pull_calls == ["JE-2"]
    assert prosecutor_calls == [True]
    assert result.entries_pulled == ("JE-1",)
    assert result.final_decision == "need_more"
    assert result.units_spent == 1
