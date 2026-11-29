"""Synthetic unit tests for `pbc_ai.docparse` parsers, facts, signals, and entry ranking.

Overview:
    Verifies every document parser, provenance fact extractor, forensic role &
    pattern analyzer, and entry-value ranker using small synthetic documents
    written in the exact Cortea CSV, HTML, and PDF layouts (zero real practice
    names, entry numbers, or account numbers).

Use Cases:
    - Ensuring deterministic parser accuracy, field-order tolerance, missing-
      optional-field tolerance, and honest `unparsed_fragments` reporting.
    - Regression-testing decisive fraud patterns and exculpatory clearing rules.
"""

from __future__ import annotations

import json
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

from pbc_ai.docparse import (
    PersonRef,
    analyze_bundle,
    extract_facts,
    infer_doc_type,
    learn_entry_value_model,
    parse_document,
    rank_entries,
)
from pbc_ai.docparse.parsers_html_ops import parse_contract_file_pdf, parse_registry_extract_pdf
from pbc_ai.docparse.parsers_html_trans import (
    parse_customer_invoice_pdf,
    parse_payment_confirmation_pdf,
    parse_purchase_order_pdf,
    parse_supplier_invoice_pdf,
    parse_wire_instruction_pdf,
)
from pbc_ai.docparse.types import (
    parse_account,
    parse_date,
    parse_decimal,
    parse_entity_with_id,
    parse_person,
)


def _doc(filename: str, content: str, *, mime_type: str, doc_id: str = "doc-test-01", tx_id: str = "GJ-2024-0000100") -> dict:
    return {
        "document_id": doc_id,
        "filename": filename,
        "mime_type": mime_type,
        "transaction_id": tx_id,
        "raw_bytes": content.encode("utf-8"),
    }


def test_normalizers() -> None:
    p = parse_person("Alice B. Carter (p-00901)", employee_id="500123")
    assert p == PersonRef(name="Alice B. Carter", person_id="p-00901", employee_id="500123", raw="Alice B. Carter (p-00901)")
    assert parse_person("None recorded") is None
    assert parse_person("-") is None

    assert parse_decimal("USD 12,345.67") == Decimal("12345.67")
    assert parse_decimal("-") is None
    assert parse_decimal("not-a-number") is None

    assert parse_date("2024-05-14") == date(2024, 5, 14)
    assert parse_date("06 Sep 2015") == date(2015, 9, 6)
    assert parse_date("March 2, 2024") == date(2024, 3, 2)
    assert parse_date("08/19/2024") == date(2024, 8, 19)
    assert parse_date("None recorded") is None

    assert parse_account("acct-111122223333") == "ACCT-111122223333"
    assert parse_entity_with_id("Northstar Parts LLC (supplier-00999)") == ("Northstar Parts LLC", "supplier-00999")
    assert infer_doc_type("entry_change_history-999.csv") == "entry_change_history"


def test_csv_parsers_column_order_and_unparsed_fragments() -> None:
    # Columns intentionally reordered vs standard layout
    csv_change = (
        "Record,Change history about a ledger entry\n"
        'Source,"Acme Corp"\n'
        "Journal entry,GJ-2024-0000100\n"
        'Records,"GJ-2024-0000100, supplier-00901"\n'
        "Further changes,no\n"
        "Supplier onboarded on,2022-01-10\n"
        "Supplier onboarded by,Nadia Q. Vance (p-00801)\n"
        "Unexpected meta,extra-val\n"
        "\n"
        "New value,Old value,Field,Record type,Record,Changed by,Changed at\n"
        "ACCT-999000111222,-,bank_notice,vendors,supplier-00901,Victor M. Hale (p-00802),2024-03-01 09:15\n"
        "\n"
        "HR actions on the employee record\n"
        "HR action,Effective on,Amount,Approved by,Reference\n"
        "None recorded,-,-,-,-\n"
    )
    res = parse_document(_doc("entry_change_history-100.csv", csv_change, mime_type="text/csv"))
    assert res.parse_status == "partial"
    assert any("unexpected meta" in frag.lower() for frag in res.unparsed_fragments)
    rec = res.record
    assert rec.journal_entry == "GJ-2024-0000100"
    assert rec.supplier_onboarded_by.person_id == "p-00801"
    assert len(rec.changes) == 1
    assert rec.changes[0].changed_at == datetime(2024, 3, 1, 9, 15)
    assert rec.changes[0].changed_by.name == "Victor M. Hale"
    assert rec.changes[0].new_value == "ACCT-999000111222"

    # Journal voucher, bank statement, vendor master, vendor change history, customer master, dispatch, bonus, incentive
    jv_csv = (
        "Record,Journal voucher\nSource,Acme Corp\nVoucher,JV-0001\nPosting date,2024-04-02\n"
        "Journal entry,GJ-2024-0000100\nJournal type,payment\nPurpose,Consulting\nReason,Agreement\n"
        "Prepared by,Pat K. Reed (p-00803)\nApproved by,Pat K. Reed (p-00803)\nApproval route,override\n"
        "Approval recorded by,Pat K. Reed (p-00803)\nReverses entry,None recorded\n\n"
        "Account,Debit,Credit\nPROF FEES 001,1500.00,\nCASH 001,,1500.00\nTotal,1500.00,1500.00\n"
    )
    jv = parse_document(_doc("journal_voucher-100.csv", jv_csv, mime_type="text/csv"))
    assert jv.parse_status == "full"
    assert jv.record.total_debit == Decimal("1500.00")
    assert jv.record.prepared_by.matches(jv.record.approved_by)

    vm_csv = (
        "Record,Supplier master data\nSource,Acme Corp\nNumber,supplier-00901\n\n"
        "Supplier ID,Name,Remittance account,Category,Registry no,Registered address,Invoicing address,Onboarded on,Terms (days),Delivery terms\n"
        "supplier-00901,Northstar Parts LLC,ACCT-111000222333,services,REG-99001122,10 Oak Rd,-,2022-01-10,30,-\n"
    )
    vm = parse_document(_doc("vendor_master-supplier-00901.csv", vm_csv, mime_type="text/csv"))
    assert vm.parse_status == "full"
    assert vm.record.remittance_account == "ACCT-111000222333"
    assert vm.record.terms_days == 30

    inc_csv = (
        "Record,Incentive statement with credited invoices\nSource,Acme Corp\nEmployee number,700100\n"
        "Employee,Sam T. Vale\nPerson ID,p-00810\nTitle,Account executive\nDepartment,Sales\n\n"
        "Period,Prior year booked,Target,Booked,Payout,Paid in,Credited after the period,Clawback due,Clawback period\n"
        "2024-Q4,100000.00,120000.00,130000.00,5000.00,2025-01,2500.00,0.00,None recorded\n\n"
        "Invoices credited after the period\nPeriod,Invoice,Net amount,Credit note journal,Credited on\n"
        "2024-Q4,INV-9001,2500.00,GJ-2095-0000200,2025-01-11\n"
    )
    inc = parse_document(_doc("incentive_statement-p-00810.csv", inc_csv, mime_type="text/csv"))
    assert inc.parse_status == "full"
    assert inc.record.employee.employee_id == "700100"
    assert len(inc.record.credited_invoices) == 1
    assert inc.record.credited_invoices[0].net_amount == Decimal("2500.00")


def test_html_themes_and_pdf_parsers() -> None:
    # Registry extract HTML (boxgrid layout + cert watermark)
    reg_html = """<html><head><style>body{color:black}</style></head><body>
    <div class="pfoot">Synthetic challenge record</div>
    <header class="head"><div class="who"><div class="rname">Registrar of Companies, State of Alpha</div></div>
    <div class="code"><div><span class="lb">Registration number</span> REG-88001122</div></div></header>
    <h1>Company registry extract</h1>
    <div class="boxgrid">
      <div class="cell"><span class="n">01</span><div class="lb">Entity</div><div class="vl">Northstar Parts LLC</div></div>
      <div class="cell"><span class="n">02</span><div class="lb">Legal form</div><div class="vl">Limited liability company</div></div>
      <div class="cell"><span class="n">03</span><div class="lb">Jurisdiction</div><div class="vl">State of Alpha</div></div>
      <div class="cell"><span class="n">04</span><div class="lb">Incorporated on</div><div class="vl">14 Feb 2018</div></div>
      <div class="cell"><span class="n">05</span><div class="lb">Status</div><div class="vl">active</div></div>
      <div class="cell"><span class="n">06</span><div class="lb">Registered address</div><div class="vl">10 Oak Rd; Riverton</div></div>
    </div>
    <section class="sec"><h3>Members</h3><table class="lines"><thead><tr><th>Name</th><th>Holding</th><th>Since</th></tr></thead>
    <tbody><tr><td>Owen R. Brooks</td><td>50 percent</td><td>14 Feb 2018</td></tr></tbody></table></section>
    <section class="sec"><h3>Managers and officers</h3><table class="lines"><thead><tr><th>Name</th><th>Role</th><th>Appointed on</th></tr></thead>
    <tbody><tr><td>Owen R. Brooks</td><td>manager</td><td>14 Feb 2018</td></tr></tbody></table></section>
    <div class="cert"><div class="micro">Registrar of Companies, State of Alpha ·</div></div>
    </body></html>"""
    reg = parse_document(_doc("registry_extract-REG-88001122.html", reg_html, mime_type="text/html"))
    assert reg.parse_status == "full"
    assert reg.record.registration_number == "REG-88001122"
    assert reg.record.incorporated_on == date(2018, 2, 14)
    assert reg.record.owners[0].holding_percent == Decimal("50")

    # Supplier invoice sidebar layout
    inv_html = """<html><body>
    <aside class="sb"><div class="lockup"><div class="lk-name">Northstar Parts LLC</div></div>
    <div class="addr"><div>10 Oak Rd</div><div>REG-88001122</div></div>
    <div class="blk"><div class="cell"><div class="lb">Purchase order</div><div class="vl">PO-90100</div></div>
    <div class="cell"><div class="lb">Payment terms</div><div class="vl">15 days</div></div></div></aside>
    <h1>Invoice</h1><div class="under">No. <b>INV-7711</b> · Date <b>April 3, 2024</b></div>
    <div class="party"><div class="lb">Bill to</div><div class="addr"><div class="a-name">Acme Corp</div></div></div>
    <table class="lines"><thead><tr><th>Item</th><th>Description</th><th>Quantity</th><th>Unit price</th><th>Amount</th></tr></thead>
    <tbody><tr><td>S1-01</td><td>Valve kit</td><td>2 each</td><td>500.00</td><td>1,000.00</td></tr></tbody></table>
    <table class="totals"><tr><th>Total due</th><td>USD 1,000.00</td></tr></table>
    </body></html>"""
    inv = parse_document(_doc("supplier_invoice-100.html", inv_html, mime_type="text/html"))
    assert inv.parse_status == "full"
    assert inv.record.invoice_no == "INV-7711"
    assert inv.record.invoice_date == date(2024, 4, 3)
    assert inv.record.total_due == Decimal("1000.00")

    # Text-layer PDF parsers
    reg_pdf_rec, reg_pdf_unp = parse_registry_extract_pdf(
        "REGISTRAR OF COMPANIES, STATE OF BETA\nCompany registry extract\nRegistration number REG-55004433\n"
        "ENTITY Beacon Consulting Inc\nLEGAL FORM Corporation\nJURISDICTION State of Beta\n"
        "INCORPORATED ON 01 May 2019\nSTATUS active\nREGISTERED ADDRESS 5 Elm St\n"
        "SHAREHOLDERS\nNAME HOLDING SINCE\nClara J. Pike 100 percent 01 May 2019\n"
        "DIRECTORS AND OFFICERS\nNAME ROLE APPOINTED ON\nClara J. Pike director 01 May 2019\n"
        "Synthetic challenge record Page 1 of 1"
    )
    assert not reg_pdf_unp
    assert reg_pdf_rec.owners[0].name.name == "Clara J. Pike"

    wire_rec, wire_unp = parse_wire_instruction_pdf(
        "Acme Corp\nWire transfer instruction\nWire reference WIRE-500 · Value date 2024-06-01\n"
        "AMOUNT\nUSD 9,200.50\nTO\nRiver Bank\nJournal entry GJ-2024-0000500\nVoucher JV-0050\n"
        "Debit account ACCT-100000000001\nBeneficiary name Beacon Consulting Inc\n"
        "Beneficiary account ACCT-200000000002\nBeneficiary bank Harbor Bank\n"
        "Purpose retainer\nPrepared by Dana P. Cole (p-00820)\nApproved by Eli F. Shaw\n(p-00821)\n"
        "Synthetic challenge record Page 1 of 1"
    )
    assert not wire_unp
    assert wire_rec.amount == Decimal("9200.50")
    assert wire_rec.approved_by.person_id == "p-00821"

    pc_rec, pc_unp = parse_payment_confirmation_pdf(
        "River Bank\nBANK PAYMENT CONFIRMATION\nUSD 9,200.50Amount debited\n"
        "Reference PAYREF-100\nValue date June 1, 2024\nAccount holder Acme Corp\n10 Main St\n"
        "Debited account ACCT-100000000001\nBeneficiary name Beacon Consulting Inc\n"
        "Beneficiary account ACCT-200000000002\nBeneficiary bank Harbor Bank\nRB\n"
        "Synthetic challenge record Page 1 of 1"
    )
    assert not pc_unp
    assert pc_rec.amount_debited == Decimal("9200.50")

    po_rec, po_unp = parse_purchase_order_pdf(
        "Acme Corp\nPurchase order\nNo. PO-90100\nOrder date 2024-04-01\nSUPPLIER\nNorthstar Parts LLC\n10 Oak Rd\nREG-88001122\n"
        "SHIP TO\nMain Plant\nSupplier ID supplier-00901\nCategory goods\nRequested by Victor M. Hale\n(p-00802)\n"
        "Payment terms 15 days\nDelivery terms CPT\nITEM DESCRIPTION QUANTITY UNIT PRICE AMOUNT\n"
        "S1-01 Valve kit 2 each 500.00 1,000.00\nOrder total USD 1,000.00\nSynthetic challenge record Page 1 of 1"
    )
    assert not po_unp
    assert po_rec.requested_by.person_id == "p-00802"

    si_rec, si_unp = parse_supplier_invoice_pdf(
        "Northstar Parts LLC INVOICE\nR-INV-555\nFROM\n10 Oak Rd\nREG-88001122\nBILL TO\nAcme Corp\n"
        "Date 2024-04-03\nPurchase order PO-90100\nPayment terms 15 days\n"
        "ITEM DESCRIPTION QUANTITY UNIT PRICE AMOUNT\nS1-01 Valve kit 2 each 500.00 1,000.00\n"
        "TOTAL DUE USD 1,000.00\nSynthetic challenge record"
    )
    assert not si_unp
    assert si_rec.invoice_no == "R-INV-555"

    ci_rec, ci_unp = parse_customer_invoice_pdf(
        "Acme Corp\nInvoice\nNo. INV-300\nDate 2024-12-29\nBILL TO\nOrbit Mining LLC\n"
        "Customer ID customer-00700\nSales order SO-900\nCustomer order reference CPO-11\n"
        "Payment terms 45 days\nDelivery terms DDP\nITEM DESCRIPTION QUANTITY UNIT PRICE AMOUNT\n"
        "P-01 Sensor 10 each 100.00 1,000.00\nNet 1,000.00\nSales tax 50.00\nTotal USD 1,050.00\n"
        "Synthetic challenge record Page 1 of 1"
    )
    assert not ci_unp
    assert ci_rec.total_amount == Decimal("1050.00")

    ct_rec, ct_unp = parse_contract_file_pdf(
        "Acme Corp Party ID customer-00700\nCustomer contract file\nAcme Corp\nOrbit Mining LLC\n"
        "REFERENCE CONTRACT TYPE SIGNED ON TERM START TERM END CONTRACT VALUE\n"
        "CT-101 advance_billing 2024-01-01 2024-01-01 2025-01-01 50,000.00\n"
        "CT-101 - advance billing\nBilling in advance of delivery\nDelivery within 30 days of invoice\n"
        "Signed for Acme Corp Maya L. Frost\nSigned for Orbit Mining LLC Leo K. Grant\n"
        "Synthetic challenge record Page 1 of 1",
        party_kind="customer",
    )
    assert not ct_unp
    assert ct_rec.contracts[0].contract_type == "advance_billing"
    assert ct_rec.clause_blocks[0].clauses["billing"] == "in advance of delivery"


def test_diversion_signals_and_clerk_distinction() -> None:
    """Synthetic bank-diversion bundle proves manager culpability and flags clerk as instructed."""
    bundle = [
        _doc(
            "vendor_master-supplier-00901.csv",
            "Record,Supplier master data\nSource,Acme Corp\nNumber,supplier-00901\n\n"
            "Supplier ID,Name,Remittance account,Category,Registry no,Registered address,Invoicing address,Onboarded on,Terms (days),Delivery terms\n"
            "supplier-00901,Northstar Parts LLC,ACCT-111000222333,services,REG-88001122,10 Oak Rd,-,2022-01-10,15,-\n",
            mime_type="text/csv",
            doc_id="doc-vm",
        ),
        _doc(
            "entry_change_history-100.csv",
            "Record,Change history about a ledger entry\nSource,Acme Corp\nJournal entry,GJ-2024-0000100\n"
            'Records,"GJ-2024-0000100, supplier-00901"\nFurther changes,no\n'
            "Supplier onboarded on,2022-01-10\nSupplier onboarded by,Nadia Q. Vance (p-00801)\n\n"
            "Changed at,Changed by,Record,Record type,Field,Old value,New value\n"
            "2024-03-01 09:15,Victor M. Hale (p-00802),supplier-00901,vendors,bank_notice,-,ACCT-999000111222\n",
            mime_type="text/csv",
            doc_id="doc-ch",
        ),
        _doc(
            "entry_correspondence-100.html",
            """<html><body><div class="bar"><b>Acme Corp</b><span>GJ-2024-0000100</span></div>
            <h1>Correspondence about a ledger entry</h1>
            <table class="kv"><tr><th>Mail archive search</th><td>GJ-2024-0000100</td></tr>
            <tr><th>Messages found</th><td>1</td></tr><tr><th>Further messages</th><td>no</td></tr></table>
            <div class="msg"><div class="mh"><span class="f">Victor M. Hale (p-00802)</span><span class="d">2024-03-02 10:00</span></div>
            <div class="to">To: Tessa R. Lin (p-00805)</div>
            <div class="subj">Bank details Northstar Parts LLC</div>
            <div class="b"><p>The supplier has changed bank. Please use the new bank notice and process the reissued invoice against the same order.</p></div></div>
            </body></html>""",
            mime_type="text/html",
            doc_id="doc-corr",
        ),
        _doc(
            "ap_voucher-100.html",
            """<html><body><div class="tb"><h1>Accounts payable voucher</h1><div class="ref"><div class="lb">Journal entry</div><div class="vl">GJ-2024-0000100</div></div></div>
            <div class="fx">
              <div class="cell"><div class="lb">Invoice date</div><div class="vl">2024-03-03</div></div>
              <div class="cell"><div class="lb">Supplier</div><div class="vl">Northstar Parts LLC (supplier-00901)</div></div>
              <div class="cell"><div class="lb">Supplier invoice</div><div class="vl">INV-900-B</div></div>
              <div class="cell"><div class="lb">Purchase order</div><div class="vl">PO-90100</div></div>
              <div class="cell"><div class="lb">Invoice amount</div><div class="vl">14,500.00</div></div>
              <div class="cell"><div class="lb">Duplicate check result</div><div class="vl">overridden</div></div>
              <div class="cell"><div class="lb">Duplicate check overridden by</div><div class="vl">Tessa R. Lin (p-00805)</div></div>
            </div></body></html>""",
            mime_type="text/html",
            doc_id="doc-apv",
        ),
        _doc(
            "payment_instruction-100.html",
            """<html><body><div class="tb"><h1>Payment run instruction</h1><div class="ref"><div class="lb">Payment reference</div><div class="vl">PAYREF-01</div></div></div>
            <div class="fx">
              <div class="cell"><div class="lb">Payment date</div><div class="vl">2024-03-05</div></div>
              <div class="cell"><div class="lb">Journal entry</div><div class="vl">GJ-2024-0000100</div></div>
              <div class="cell"><div class="lb">Supplier</div><div class="vl">Northstar Parts LLC (supplier-00901)</div></div>
              <div class="cell"><div class="lb">Beneficiary account</div><div class="vl">ACCT-999000111222</div></div>
              <div class="cell"><div class="lb">Beneficiary account keyed manually by</div><div class="vl">None recorded</div></div>
              <div class="cell"><div class="lb">Amount</div><div class="vl">14,500.00</div></div>
            </div></body></html>""",
            mime_type="text/html",
            doc_id="doc-pi",
        ),
        _doc(
            "account_holder-ACCT-999000111222.html",
            """<html><body><div class="tb"><h1>Bank details on file</h1><div class="ref"><div class="lb">Account</div><div class="vl">ACCT-999000111222</div></div></div>
            <div class="fx">
              <div class="cell"><div class="lb">Account holder</div><div class="vl">Elena S. Ward</div></div>
              <div class="cell"><div class="lb">Holder address</div><div class="vl">99 River Ln</div></div>
              <div class="cell"><div class="lb">Bank</div><div class="vl">River Bank</div></div>
            </div></body></html>""",
            mime_type="text/html",
            doc_id="doc-ah",
        ),
    ]

    analysis = analyze_bundle(bundle)
    assert all(f.document_id and f.filename and f.source_span for f in analysis.facts)

    victor = analysis.person_profile(person_id="p-00802")
    assert victor is not None
    assert "changer" in victor.actor_roles
    assert "instructor" in victor.actor_roles

    clerk = analysis.person_profile(person_id="p-00805")
    assert clerk is not None
    assert "posting_clerk_following_instruction" in clerk.passive_roles

    inc_patterns = {s.pattern for s in analysis.incriminating_signals()}
    assert "payment_diverted_from_supplier_master" in inc_patterns
    assert "unauthorized_bank_detail_change" in inc_patterns
    assert "instruction_to_override_or_divert" in inc_patterns


def test_pol_exp_allowance_and_passive_owner_and_leave_and_receipt_mismatch() -> None:
    # 1. Compliant POL-EXP daily travel allowance -> exculpatory, zero incriminating signals
    exp_bundle = [
        _doc(
            "claim_form-200.html",
            """<html><body><h1>Expense claim form</h1>
            <table class="kv"><tr><th>Claim</th><td>EC-100</td></tr><tr><th>Submitted on</th><td>2024-05-05</td></tr></table>
            <table class="kv"><tr><th>Claimant</th><td>Robin K. Park</td></tr><tr><th>Employee number</th><td>400111</td></tr>
            <tr><th>Person ID</th><td>p-00830</td></tr><tr><th>Department</th><td>Sales</td></tr>
            <tr><th>Approved by</th><td>Morgan V. Bell (p-00831)</td></tr><tr><th>Reimbursed on</th><td>2024-05-08</td></tr>
            <tr><th>Reimbursed to account</th><td>ACCT-444555666777</td></tr><tr><th>Later adjustments</th><td>None recorded</td></tr></table>
            <table class="lines"><thead><tr><th>Line</th><th>Category</th><th>Merchant</th><th>Expense date</th><th>Claimed</th><th>Note</th></tr></thead>
            <tbody><tr><td>1</td><td>Travel</td><td>Daily travel allowance</td><td>2024-05-05</td><td>490.00</td><td>allowance per travel policy; no receipt required</td></tr></tbody></table>
            <table class="totals"><tr><th>Total claimed</th><td>USD 490.00</td></tr></table></body></html>""",
            mime_type="text/html",
            doc_id="doc-cf",
        ),
        _doc(
            "personnel_file-p-00830.html",
            """<html><body><header><div class="ref">Employee number 400111</div></header><h1>Personnel file</h1>
            <table class="kv"><tr><th>Employee</th><td>Robin K. Park</td></tr><tr><th>Person ID</th><td>p-00830</td></tr>
            <tr><th>Title</th><td>Rep</td></tr><tr><th>Department</th><td>Sales</td></tr><tr><th>Manager</th><td>Morgan V. Bell (p-00831)</td></tr>
            <tr><th>Hire date</th><td>2020-01-01</td></tr><tr><th>Leave date</th><td>None recorded</td></tr>
            <tr><th>Approval limit</th><td>0.00</td></tr><tr><th>Payroll account</th><td>ACCT-444555666777</td></tr>
            <tr><th>Expense reimbursement account</th><td>None recorded</td></tr></table></body></html>""",
            mime_type="text/html",
            doc_id="doc-pf",
        ),
        _doc(
            "account_holder-ACCT-444555666777.html",
            """<html><body><div class="ref"><div class="lb">Account</div><div class="vl">ACCT-444555666777</div></div>
            <div class="fx"><div class="cell"><div class="lb">Account holder</div><div class="vl">Robin K. Park</div></div></div></body></html>""",
            mime_type="text/html",
            doc_id="doc-ah2",
        ),
    ]
    exp_an = analyze_bundle(exp_bundle)
    assert not exp_an.incriminating_signals()
    assert any(s.pattern == "pol_exp_travel_allowance_compliant" for s in exp_an.exculpatory_signals())

    # 2. Receipt amount/date mismatch + payment after leave date
    bad_exp = [
        _doc(
            "claim_form-201.html",
            """<html><body><h1>Expense claim form</h1>
            <table class="kv"><tr><th>Claim</th><td>EC-101</td></tr><tr><th>Submitted on</th><td>2024-09-15</td></tr></table>
            <table class="kv"><tr><th>Claimant</th><td>Jules M. Ray</td></tr><tr><th>Person ID</th><td>p-00840</td></tr>
            <tr><th>Approved by</th><td>Jules M. Ray (p-00840)</td></tr><tr><th>Reimbursed on</th><td>2024-09-20</td></tr>
            <tr><th>Reimbursed to account</th><td>ACCT-777888999000</td></tr></table>
            <table class="lines"><thead><tr><th>Line</th><th>Category</th><th>Merchant</th><th>Expense date</th><th>Claimed</th><th>Note</th></tr></thead>
            <tbody><tr><td>1</td><td>Supplies</td><td>Corner Mart</td><td>2024-09-14</td><td>450.00</td><td>supplies</td></tr></tbody></table>
            <table class="totals"><tr><th>Total claimed</th><td>USD 450.00</td></tr></table></body></html>""",
            mime_type="text/html",
            doc_id="doc-cf2",
        ),
        _doc(
            "expense_receipt-201.html",
            """<html><body><div class="c"><div class="name">Corner Mart</div></div>
            <table><tr><td>Receipt No.</td><td>R-99</td></tr><tr><td>Date</td><td>10 Sep 2024</td></tr><tr><td>Paid by</td><td>card</td></tr></table>
            <table><tr><td>Supplies</td><td>120.00</td></tr></table>
            <table><tr class="tot grand"><td>Total</td><td>USD 120.00</td></tr></table></body></html>""",
            mime_type="text/html",
            doc_id="doc-rcpt",
        ),
        _doc(
            "personnel_file-p-00840.html",
            """<html><body><h1>Personnel file</h1><table class="kv">
            <tr><th>Employee</th><td>Jules M. Ray</td></tr><tr><th>Person ID</th><td>p-00840</td></tr>
            <tr><th>Hire date</th><td>2020-01-01</td></tr><tr><th>Leave date</th><td>2024-08-31</td></tr>
            <tr><th>Approval limit</th><td>100.00</td></tr><tr><th>Payroll account</th><td>ACCT-777888999000</td></tr>
            </table></body></html>""",
            mime_type="text/html",
            doc_id="doc-pf2",
        ),
    ]
    bad_an = analyze_bundle(bad_exp)
    bad_patterns = {s.pattern for s in bad_an.signals}
    assert "pay_after_leave_date" in bad_patterns
    assert "receipt_claim_mismatch" in bad_patterns
    assert "approval_outside_limit_or_delegation" in bad_patterns

    # 3. Passive shareholder only
    passive_bundle = [
        _doc(
            "registry_extract-REG-77001122.html",
            """<html><body><div class="code"><span class="lb">Registration number</span> REG-77001122</div>
            <table class="kv"><tr><th>Entity</th><td>Delta Advisors</td></tr><tr><th>Status</th><td>active</td></tr></table>
            <section class="sec"><h3>Shareholders</h3><table class="lines"><thead><tr><th>Name</th><th>Holding</th><th>Since</th></tr></thead>
            <tbody><tr><td>Owen R. Brooks</td><td>50 percent</td><td>2017-01-01</td></tr></tbody></table></section></body></html>""",
            mime_type="text/html",
            doc_id="doc-reg",
        )
    ]
    pas_an = analyze_bundle(passive_bundle)
    owen = pas_an.person_profile(name="Owen R. Brooks")
    assert owen is not None and not owen.has_active_role and owen.is_passive_only
    assert any(s.pattern == "passive_ownership_only" for s in pas_an.exculpatory_signals())


def test_entry_value_ranking_and_learning(tmp_path: Path) -> None:
    # Test default empirical model ranks Accounts Payable above General and Inventory
    ranked = rank_entries(
        [
            {"entry_number": "GJ-1", "source": "Inventory", "account_family": "INVENTORY", "amount": 5000},
            {"entry_number": "GJ-2", "source": "General", "account_family": "MARKETING", "amount": 20000},
            {"entry_number": "GJ-3", "source": "Accounts Payable", "account_family": "REPAIRS", "amount": 15000},
        ]
    )
    assert [r.entry_number for r in ranked] == ["GJ-3", "GJ-2", "GJ-1"]
    assert ranked[0].core_four_expected == 4.0
    assert "33" in ranked[0].evidence

    # Test learning from a tiny synthetic directory
    edir = tmp_path / "entries"
    edir.mkdir()
    (edir / "GJ-10.json").write_text(
        json.dumps(
            {
                "transaction_id": "GJ-10",
                "documents": [
                    {"filename": "entry_change_history-10.csv"},
                    {"filename": "entry_correspondence-10.html"},
                    {"filename": "account_holder-ACCT-1.html"},
                    {"filename": "registry_extract-REG-1.html"},
                ],
            }
        ),
        encoding="utf-8",
    )
    (edir / "GJ-11.json").write_text(
        json.dumps(
            {
                "transaction_id": "GJ-11",
                "documents": [
                    {"filename": "entry_change_history-11.csv"},
                    {"filename": "journal_voucher-11.csv"},
                ],
            }
        ),
        encoding="utf-8",
    )
    ledger = tmp_path / "ledger.csv"
    ledger.write_text(
        "Entry number,Source,Account\n"
        "GJ-10,Accounts Payable,Source account REPAIRS 001 Repairs\n"
        "GJ-11,General,Source account OFFICE 001 Office\n",
        encoding="utf-8",
    )
    model = learn_entry_value_model(edir, ledger)
    assert model.total_entries == 2
    assert "2 cached ledger entries" in model.sample_caveat
    ranked2 = rank_entries(
        [
            {"entry_number": "CAND-GEN", "source": "General", "account_family": "OFFICE"},
            {"entry_number": "CAND-AP", "source": "Accounts Payable", "account_family": "REPAIRS"},
        ],
        model=model,
    )
    assert ranked2[0].entry_number == "CAND-AP"
