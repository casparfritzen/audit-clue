"""Regression coverage for actor truncation, off-journal wires and case-based evidence selection."""

import datetime as dt
from types import SimpleNamespace

from forensics.case_policy import parse_case_policies
from forensics.detectors import _detect_inventory_shrinkage, _detect_wires_delegations_and_sod
from forensics.pull_evidence import evidence_target
from forensics.records_parser import _extract_non_supplier_payees
from forensics.tests.ch_ledger import install_macro, ledger_session, load_ledger, requires_clickhouse

# Columns of the hand-built ledgers below, in insert order.
CLAIM_COLUMNS = {
    "Entry number": "String", "Posting date": "Date", "Document number": "String", "Memo": "String",
    "Source": "String", "Preparer": "String", "Preparer ID": "String", "Approver": "String",
    "Approver ID": "String", "Account": "String", "Debit": "Int64", "Credit": "Int64",
}


def test_inventory_transaction_and_site_order():
    """Direct actors survive a crowded stores roster, followed by local staff."""
    staff = [{"Person ID": str(i), "Department": "Plant stores", "Site": "Depot" if i == 28 else "HQ"}
             for i in range(30)]
    ctx = SimpleNamespace(records={"site_ids": {"LOC-1"}, "staff": staff, "documents": {
        "manual": {"kind": "organisation_manual", "text": "LOC-1 Depot warehouse 99 Elm St."}}},
        site_headcounts={}, person_dict=lambda pid: {"person_id": pid}, is_routine_clerk=lambda pid: False)
    cursor = SimpleNamespace(execute=lambda sql: SimpleNamespace(fetchall=lambda: [
        ("tx", None, "count", "LOC-1", "LOC-1", 12000, "prep", "29", "approve", "27")]))
    lead, = _detect_inventory_shrinkage(ctx, cursor)
    for people in (lead.related_people, lead.candidate_actors):
        assert [person["person_id"] for person in people[:3]] == ["27", "29", "28"]


@requires_clickhouse
def test_off_journal_wires_and_tax_recipient():
    """A nonstandard journal's outgoing wire survives while supported transfers stay out."""
    authorities = _extract_non_supplier_payees({}, [{"Tax authority": "City Receiver"}], "")
    assert authorities == ["City Receiver"]
    ctx = SimpleNamespace(records={"documents": {}}, documented_entries={"supported"},
        roles={"account": {"payroll_expense": [], "tax": [], "withholding": []}},
        known_non_supplier_norm={authorities[0].lower()}, suppliers_by_name={"listed": {}},
        match_disclosure=lambda _: None, effective_approval_limit_for=lambda *_: (False, 0),
        has_delegation=lambda *_: False, person_dict=lambda _: None)
    columns = {
        "Entry number": "String", "Posting date": "Date", "Document number": "String", "Memo": "String",
        "Debit": "Int64", "Credit": "Int64", "Account": "String", "Preparer": "String",
        "Preparer ID": "String", "Approver": "String", "Approver ID": "String", "Source": "String",
    }
    rows = [
        (entry, dt.date.today(), "wire-" + entry, "Wire payment - " + party, debit, credit, account,
         "A", "a", "A", "a", "Custom")
        for entry, party in (("unknown", "Vendor X"), ("supported", "Vendor Y"), ("tax", "City Receiver"))
        for debit, credit, account in ((10, 0, "expense"), (0, 10, "cash"))
    ]
    with ledger_session(columns, rows) as con:
        install_macro(con, "journal_is", "(s, r) -> lower(s) = r")
        install_macro(con, "account_is", "(a, r) -> lower(a) = r")
        suspects, _ = _detect_wires_delegations_and_sod(ctx, con)
    assert [s.all_transaction_ids for s in suspects] == [["unknown"]]


def test_written_rules_drive_evidence_target():
    """Read tolerance from this case and cite only written requirements."""
    policies = parse_case_policies({"controls/new.html": {"kind": "policy", "text":
        "Capital request required before posting. Asset register: every addition has an asset number. "
        "Tolerance within 4.5% of book quantity. Recount required above tolerance. "
        "Amendments only with reason on file."}})
    target = evidence_target(["inventory_large_adjustment"], policies)
    assert target["policy"] == "controls/new.html"
    assert "4.5%" in target["reason"] and "amended tally" in target["reason"]
    target = evidence_target(["improper_capitalization"], policies)
    assert "asset number" in target["reason"] and "capital request" in target["reason"]
    assert "policy" not in evidence_target(["inventory_shrinkage_anomaly"], {})


def test_plan_keeps_evidence_with_selected_entry(tmp_path):
    """A cached entry belonging to a different merged signal gets its own evidence target."""
    import json
    from pbc_ai.config import load_final_config
    from pbc_ai.final_run import run_plan_stage

    cfg = load_final_config(raw_data_dir=tmp_path, state_dir=tmp_path)
    cache = cfg.raw_data_dir / "pbc_cache" / cfg.dataset / "entries"
    cache.mkdir(parents=True)
    (cache / "held.json").write_text('{"transaction_id":"held"}')
    cap = {"document_type": "asset_record", "policy": "capital.html"}
    other = {"document_type": "supplier_invoice"}
    lead = {"lead_id": "one", "typologies": ["improper_capitalization", "duplicate_double_paid_invoice"],
            "diagnostic_transaction_ids": ["held", "asset"], "evidence_by_entry": {"asset": cap, "held": other}}
    (tmp_path / "scan_leads.json").write_text(json.dumps({"leads": [lead]}))
    item, = run_plan_stage(cfg, verbose=False)["items"]
    assert item["first_pull_evidence"] == {**other, "entry_number": "held"}
    (cache / "held.json").unlink()
    item, = run_plan_stage(cfg, verbose=False)["items"]
    assert item["first_pull_evidence"] == {**cap, "entry_number": "asset"}


def _claim_rows(memo, source, preparer, preparer_id, approver, approver_id, entry, doc, lines):
    """One entry's lines in `CLAIM_COLUMNS` order, dated today."""
    return [(entry, dt.date.today(), doc, memo, source, preparer, preparer_id, approver, approver_id, *line)
            for line in lines]


@requires_clickhouse
def test_balanced_inventory_gain_does_not_become_shrinkage():
    """Count the variance side once, with opposite sign for stock gains and losses."""
    ctx = SimpleNamespace(records={"site_ids": {"LOC-1"}, "staff": [], "documents": {}},
                          site_headcounts={}, person_dict=lambda _: None)
    lines = [("inventory", 10000, 0), ("inventory_adjustment", 0, 10000)]

    def rows(lines):
        return _claim_rows("LOC-1", "inventory", "person", None, "", None, "entry-x", "count", lines)

    with ledger_session(CLAIM_COLUMNS, rows(lines)) as con:
        install_macro(con, "journal_is", "(s, r) -> s = r")
        install_macro(con, "account_is", "(a, r) -> a = r")
        assert not _detect_inventory_shrinkage(ctx, con)
        # Swap debit and credit sides (a stock loss instead of a gain).
        load_ledger(con, CLAIM_COLUMNS, rows([(account, credit, debit) for account, debit, credit in lines]))
        lead, = _detect_inventory_shrinkage(ctx, con)
        assert lead.all_transaction_ids == ["entry-x"]
        assert "$10,000.00 net stock shrinkage" in lead.signals[0]["summary"]


@requires_clickhouse
def test_cash_return_is_not_a_new_expense_claim():
    """A reimbursement returned to company cash is outside the claim-approval test."""
    from forensics.detectors import _detect_expense_claim_anomalies
    from forensics.scan_metrics import DetectorRows

    ctx = SimpleNamespace(policies={"expense_second_approval_limit": 10})
    rows = _claim_rows("refund employee 90", "expense_claims", "a", "a", "a", "a", "tx", "doc",
                       [("cash", 100, 0), ("expense", 0, 100)])
    with ledger_session(CLAIM_COLUMNS, rows) as con:
        install_macro(con, "journal_is", "(s, r) -> s = r")
        install_macro(con, "account_is", "(a, r) -> a = r")
        measured = DetectorRows(con)
        assert _detect_expense_claim_anomalies(ctx, measured) == ([], [])
        assert measured.matched == 0
