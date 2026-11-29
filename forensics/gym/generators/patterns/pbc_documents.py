"""Reusable PBC document builders and journal-consistent packet assemblers.

Overview:
    Constructs individual PBC supporting documents and full per-journal document
    packets so ordinary background entries, innocent look-alikes, and planted
    culprit entries within the same journal (``Source``) always emit comparable
    document types, incidental records (including ``payee_setup``), and detail.

Use Cases:
    - Called by ``schemes.py`` when materializing PBC bundles on disk.
    - Called by ``routine_renderer.py`` when serving routine bundles on demand
      for any ``Entry number`` in a generated case.
"""

from __future__ import annotations

import datetime as dt
import random
import re
from typing import Any, Callable

from forensics.gym.generators.patterns.company import (
    CompanyWorld,
    Customer,
    Employee,
    Site,
    Supplier,
)
from forensics.gym.generators.patterns.pdf_writer import (
    render_html_doc,
    render_metadata_csv,
    render_pdf_bytes,
)

DocAdder = Callable[[str, str, str, str | bytes], None]


def entry_num_suffix(entry_no: str) -> str:
    """Extract numeric suffix without leading zeros (e.g. ``'GJ-2023-0033450' -> '33450'``)."""
    tail = re.split(r"[-_./]", entry_no)[-1]
    stripped = tail.lstrip("0")
    return stripped or "0"


def long_date_str(d: dt.date) -> str:
    """Format a date as ``'Month D, YYYY'`` (e.g. ``'March 4, 2025'``)."""
    return f"{d.strftime('%B')} {d.day}, {d.year}"


def short_uk_date_str(d: dt.date) -> str:
    """Format a date as ``'DD Mon YYYY'`` (e.g. ``'31 Aug 2025'``)."""
    return d.strftime("%d %b %Y")


def audit_window_str(fy: int) -> tuple[str, str, str]:
    """Return ``(period_range, period_from, period_to)`` strings for fiscal year ``fy``."""
    p_from = f"{fy}-01-01"
    p_to = f"{fy + 1}-01-31"
    return f"{p_from}..{p_to}", p_from, p_to


# --- Individual PBC Document Builders ---


def make_payee_setup_html(
    world: CompanyWorld,
    acct_no: str,
    payee_name: str,
    payee_address: str,
    setup_from: str,
    first_paid_on: str,
    first_payment_eno: str,
    entered_by: str = "None recorded",
) -> str:
    """Render ``payee_setup-<acct>.html`` matching Cortea ERP export fields."""
    return render_html_doc(
        title=f"Payee setup record {acct_no}",
        company_name=world.company_name,
        legal_line=world.legal_line,
        heading="Payee setup record",
        doc_family="erp_form",
        ref_pair=("Account", acct_no),
        kv_rows=[
            ("Payee name as keyed", payee_name),
            ("Address as keyed", payee_address),
            ("Set up from", setup_from),
            ("First paid on", first_paid_on),
            ("First payment", first_payment_eno),
            ("Account entered on that payment by", entered_by),
        ],
    )


def make_account_holder_html(
    world: CompanyWorld,
    acct_no: str,
    holder_name: str,
    holder_address: str,
    bank_name: str,
) -> str:
    """Render ``account_holder-<acct>.html`` matching Cortea ERP bank details export."""
    return render_html_doc(
        title=f"Bank details on file {acct_no}",
        company_name=world.company_name,
        legal_line=world.legal_line,
        heading="Bank details on file",
        doc_family="erp_form",
        ref_pair=("Account", acct_no),
        kv_rows=[
            ("Account holder", holder_name),
            ("Holder address", holder_address),
            ("Bank", bank_name),
        ],
    )


def make_ap_voucher_html(
    world: CompanyWorld,
    entry_no: str,
    inv_date: str,
    sup: Supplier,
    inv_no: str,
    po_no: str,
    amount: float,
    dup_result: str = "clear",
    dup_overridden_by: str = "None recorded",
    later_adj_rows: list[list[str]] | None = None,
) -> str:
    """Render ``ap_voucher-<sfx>.html`` with duplicate check and adjustment table."""
    adj = later_adj_rows or [["None recorded", "-", "-", "-"]]
    return render_html_doc(
        title=f"Accounts payable voucher {entry_no}",
        company_name=world.company_name,
        legal_line=world.legal_line,
        heading="Accounts payable voucher",
        doc_family="erp_form",
        ref_pair=("Journal entry", entry_no),
        kv_rows=[
            ("Invoice date", inv_date),
            ("Supplier", f"{sup.name} ({sup.supplier_id})"),
            ("Supplier invoice", inv_no),
            ("Purchase order", po_no),
            ("Invoice amount", f"{amount:.2f}"),
            ("Duplicate check result", dup_result),
            ("Duplicate check overridden by", dup_overridden_by),
        ],
        table_headers=["Later adjustment", "Journal entry", "Posted on", "Amount"],
        table_rows=adj,
    )


def make_payment_instruction_html(
    world: CompanyWorld,
    payref: str,
    pay_date: str,
    cd_entry_no: str,
    run_no: int,
    sup: Supplier,
    inv_no: str,
    po_no: str,
    benef_acct: str,
    amount: float,
    keyed_manually_by: str = "None recorded",
) -> str:
    """Render ``payment_instruction-<pay_sfx>.html`` for a scheduled AP payment run."""
    return render_html_doc(
        title=f"Payment run instruction {payref}",
        company_name=world.company_name,
        legal_line=world.legal_line,
        heading="Payment run instruction",
        doc_family="erp_form",
        ref_pair=("Payment reference", payref),
        kv_rows=[
            ("Payment date", pay_date),
            ("Journal entry", cd_entry_no),
            ("Payment run", str(run_no)),
            ("Supplier", f"{sup.name} ({sup.supplier_id})"),
            ("Supplier invoice", inv_no),
            ("Purchase order", po_no),
            ("Beneficiary account", benef_acct),
            ("Beneficiary account keyed manually by", keyed_manually_by),
            ("Amount", f"{amount:.2f}"),
        ],
    )


def make_payment_confirmation_doc(
    world: CompanyWorld,
    payref: str,
    val_date: dt.date,
    benef_name: str,
    benef_acct: str,
    benef_bank: str,
    amount: float,
    as_pdf: bool = False,
) -> str | bytes:
    """Render ``payment_confirmation-<pay_sfx>.html`` or ``.pdf``."""
    vdate_str = long_date_str(val_date)
    if as_pdf:
        monogram = "".join(w[0].upper() for w in world.operating_bank.split()[:2])
        lines = [
            world.operating_bank,
            "BANK PAYMENT CONFIRMATION",
            f"{world.chart.currency_code} {amount:,.2f}Amount debited",
            f"Reference {payref}",
            f"Value date {vdate_str}",
            f"Account holder {world.company_name}",
            world.hq_address,
            world.hq_city,
            f"Debited account {world.operating_account}",
            f"Beneficiary name {benef_name}",
            f"Beneficiary account {benef_acct}",
            f"Beneficiary bank {benef_bank}",
            monogram,
        ]
        return render_pdf_bytes("", lines, pad_target_bytes=16700)
    return render_html_doc(
        title=f"Bank payment confirmation {payref}",
        company_name=world.operating_bank,
        legal_line="",
        heading="Bank payment confirmation",
        doc_family="payment_slip",
        hero_amount=("Amount debited", f"{world.chart.currency_code} {amount:,.2f}"),
        kv_rows=[
            ("Reference", payref),
            ("Value date", vdate_str),
            ("Account holder", f"{world.company_name}\n{world.hq_address}\n{world.hq_city}"),
            ("Debited account", world.operating_account),
            ("Beneficiary name", benef_name),
            ("Beneficiary account", benef_acct),
            ("Beneficiary bank", benef_bank),
        ],
    )


def make_vendor_master_csv(world: CompanyWorld, sup: Supplier) -> str:
    """Render ``vendor_master-<supplier_id>.csv``."""
    deliv = "CPT buyer site" if sup.category == "goods" else "at buyer premises"
    return render_metadata_csv(
        [("Record", "Supplier master data"), ("Source", world.company_name), ("Number", sup.supplier_id)],
        [
            "Supplier ID",
            "Name",
            "Remittance account",
            "Category",
            "Registry no",
            "Registered address",
            "Invoicing address",
            "Onboarded on",
            "Terms (days)",
            "Delivery terms",
        ],
        [
            [
                sup.supplier_id,
                sup.name,
                sup.remittance_account,
                sup.category,
                sup.reg_no,
                sup.address,
                "-",
                sup.onboarded_on,
                str(sup.terms_days),
                deliv,
            ]
        ],
        crlf=True,
    )


def make_vendor_change_history_csv(
    world: CompanyWorld,
    sup: Supplier,
    notices: list[list[str]] | None = None,
) -> str:
    """Render ``vendor_change_history-<supplier_id>.csv``."""
    rows = notices if notices else [["None recorded", "-", "-"]]
    return render_metadata_csv(
        [
            ("Record", "Supplier bank detail change notices"),
            ("Source", world.company_name),
            ("Supplier ID", sup.supplier_id),
            ("Supplier", sup.name),
            ("Onboarded on", sup.onboarded_on),
        ],
        ["Effective on", "New remittance account", "Reason given"],
        rows,
        crlf=True,
    )


def make_supplier_contract_file_doc(
    world: CompanyWorld,
    sup: Supplier,
    contract_rows: list[list[str]] | None = None,
    clauses: list[str] | None = None,
    as_pdf: bool = False,
) -> str | bytes:
    """Render ``supplier_contract_file-<supplier_id>.html`` or ``.pdf``."""
    if contract_rows is None:
        if sup.contract_ref:
            contract_rows = [
                [
                    sup.contract_ref,
                    sup.contract_type or "supply_schedule",
                    sup.contract_signed or sup.onboarded_on,
                    f"{world.fiscal_year}-01-01",
                    f"{world.fiscal_year}-12-31",
                    f"{sup.contract_value:,.2f}" if sup.contract_value else "95,000.00",
                ]
            ]
        else:
            contract_rows = [["None recorded", "-", "-", "-", "-", "-"]]
    if as_pdf:
        lines = [
            f"{world.company_name} Party ID {sup.supplier_id}",
            "Supplier contract file",
            world.company_name,
            world.hq_address,
            world.hq_city,
            world.reg_no,
            sup.name,
            "REFERENCE CONTRACT TYPE SIGNED ON TERM START TERM END CONTRACT VALUE",
        ]
        for r in contract_rows:
            lines.append(" ".join(r))
        if clauses:
            lines.extend(clauses)
        return render_pdf_bytes("", lines, pad_target_bytes=14500)
    return render_html_doc(
        title=f"Supplier contract file {sup.supplier_id}",
        company_name=world.company_name,
        legal_line=world.legal_line,
        heading="Supplier contract file",
        doc_family="contract",
        ref_pair=("Party ID", sup.supplier_id),
        parties=[
            ("", [world.company_name, world.hq_address, world.hq_city, world.reg_no]),
            ("", [sup.name]),
        ],
        table_headers=["Reference", "Contract type", "Signed on", "Term start", "Term end", "Contract value"],
        table_rows=contract_rows,
        paragraphs=clauses or (),
    )


def make_po_doc(
    world: CompanyWorld,
    po_no: str,
    order_date: str,
    sup: Supplier,
    requester: Employee,
    site: Site,
    line_rows: list[list[str]],
    total_amt: float,
    terms_override: int | None = None,
    as_pdf: bool = False,
) -> str | bytes:
    """Render ``purchase_order-<sfx>.html`` or ``.pdf``."""
    t_days = terms_override if terms_override is not None else sup.terms_days
    deliv = "CPT buyer site" if sup.category == "goods" else "at buyer premises"
    sup_parts = [p.strip() for p in sup.address.split(";")]
    if as_pdf:
        lines = [
            world.company_name,
            world.hq_address,
            world.hq_city,
            world.reg_no,
            "Purchase order",
            f"No. {po_no}",
            f"Order date {order_date}",
            "SUPPLIER",
            sup.name,
            *sup_parts,
            sup.reg_no,
            "SHIP TO",
            site.label,
            site.address,
            site.city,
            f"Supplier ID {sup.supplier_id}",
            f"Category {sup.category}",
            f"Requested by {requester.name} ({requester.person_id})",
            f"Payment terms {t_days} days",
            f"Delivery terms {deliv}",
            "ITEM DESCRIPTION QUANTITY UNIT PRICE AMOUNT",
        ]
        for r in line_rows:
            lines.append(" ".join(r))
        lines.append(f"Order total {world.chart.currency_code} {total_amt:,.2f}")
        return render_pdf_bytes("", lines, pad_target_bytes=19200)
    return render_html_doc(
        title=f"Purchase order {po_no}",
        company_name=world.company_name,
        legal_line=world.legal_line,
        heading="Purchase order",
        doc_family="commercial_classic_po",
        header_kv=[("No.", po_no), ("Order date", order_date)],
        parties=[
            ("Supplier", [sup.name, *sup_parts, sup.reg_no]),
            ("Ship to", [site.label, site.address, site.city]),
        ],
        kv_rows=[
            ("Supplier ID", sup.supplier_id),
            ("Category", sup.category),
            ("Requested by", f"{requester.name} ({requester.person_id})"),
            ("Payment terms", f"{t_days} days"),
            ("Delivery terms", deliv),
        ],
        table_headers=["Item", "Description", "Quantity", "Unit price", "Amount"],
        table_rows=line_rows,
        totals_rows=[("Order total", f"{world.chart.currency_code} {total_amt:,.2f}", True)],
    )


def make_supplier_invoice_doc(
    world: CompanyWorld,
    inv_no: str,
    inv_date: dt.date,
    sup: Supplier,
    po_no: str,
    line_rows: list[list[str]],
    total_amt: float,
    terms_override: int | None = None,
    as_pdf: bool = False,
) -> str | bytes:
    """Render ``supplier_invoice-<sfx>.html`` or ``.pdf``."""
    t_days = terms_override if terms_override is not None else sup.terms_days
    sup_parts = [p.strip() for p in sup.address.split(";")]
    date_long = long_date_str(inv_date)
    if as_pdf:
        lines = [
            sup.name,
            *sup_parts,
            sup.reg_no,
            "Invoice",
            f"No. {inv_no}",
            f"Date {date_long}",
            f"Purchase order {po_no}",
            f"Payment terms {t_days} days",
            "BILL TO",
            world.company_name,
            world.hq_address,
            world.hq_city,
            world.reg_no,
            "ITEM DESCRIPTION QUANTITY UNIT PRICE AMOUNT",
        ]
        for r in line_rows:
            lines.append(" ".join(r))
        lines.append(f"Total due {world.chart.currency_code} {total_amt:,.2f}")
        return render_pdf_bytes("", lines, pad_target_bytes=22500)
    return render_html_doc(
        title=f"Invoice {inv_no}",
        company_name=sup.name,
        legal_line="\n".join([*sup_parts, sup.reg_no]),
        heading="Invoice",
        doc_family="commercial_sidebar_inv",
        header_kv=[("No.", inv_no), ("Date", date_long)],
        parties=[
            ("Bill to", [world.company_name, world.hq_address, world.hq_city, world.reg_no]),
        ],
        kv_rows=[
            ("Purchase order", po_no),
            ("Payment terms", f"{t_days} days"),
        ],
        table_headers=["Item", "Description", "Quantity", "Unit price", "Amount"],
        table_rows=line_rows,
        totals_rows=[("Total due", f"{world.chart.currency_code} {total_amt:,.2f}", True)],
    )


def make_goods_receipt_html(
    world: CompanyWorld,
    po_no: str,
    accepted_date: str,
    sup: Supplier,
    accepted_by: Employee,
    stores_logged_by: Employee | None,
    site_label: str,
    items_logged: list[list[str]],
    bay: str = "BAY-04",
    carrier: str = "Road",
) -> str:
    """Render ``goods_receipt-<sfx>.html`` in Cortea mono acceptance format."""
    if stores_logged_by is None:
        stores_rows = [["None recorded", "-", "-", "-", "-"]]
        item_rows = [["None recorded", "-", "-"]]
    else:
        stores_rows = [
            [
                accepted_date,
                f"{stores_logged_by.name} ({stores_logged_by.person_id})",
                bay,
                carrier,
                site_label,
            ]
        ]
        item_rows = items_logged
    return render_html_doc(
        title=f"Goods receipt and stores log extract {po_no}",
        company_name=world.company_name,
        legal_line=world.legal_line,
        heading=f"Goods receipt and stores log extract {po_no}",
        doc_family="erp_mono",
        kv_rows=[
            ("Purchase order", po_no),
            ("Accepted on", accepted_date),
            ("Supplier", sup.name),
            ("Category", sup.category),
            ("Accepted by", f"{accepted_by.name} ({accepted_by.person_id})"),
        ],
        table_headers=["Stores log entry", "Logged by", "Bay", "Carrier", "Site"],
        table_rows=stores_rows,
        extra_sections=[("Items logged by stores", ["Item", "Description", "Quantity"], item_rows)],
    )


def make_asset_record_html(
    world: CompanyWorld,
    po_no: str,
    inv_no: str,
    asset_id: str,
    serial_no: str,
    in_service: str,
    cost: float,
    life_months: int = 120,
) -> str:
    """Render ``asset_record-<sfx>.html`` for fixed-asset additions."""
    return render_html_doc(
        title=f"Fixed asset register entry {po_no}",
        company_name=world.company_name,
        legal_line=world.legal_line,
        heading="Fixed asset register entry",
        doc_family="erp_form",
        ref_pair=("Purchase order", po_no),
        kv_rows=[("Supplier invoice", inv_no)],
        table_headers=["Asset", "Serial", "In service", "Cost", "Life (months)"],
        table_rows=[[asset_id, serial_no, in_service, f"{cost:,.2f}", str(life_months)]],
    )


def make_approval_record_html(
    world: CompanyWorld,
    entry_no: str,
    decided_on: str,
    shown_items: list[str],
    approved_by_str: str,
) -> str:
    """Render ``approval_record-<sfx>.html`` matching Cortea workflow export."""
    rows = [[str(idx), txt] for idx, txt in enumerate(shown_items, start=1)]
    return render_html_doc(
        title=f"Approval record {entry_no}",
        company_name=world.company_name,
        legal_line=world.legal_line,
        heading="Approval record",
        doc_family="erp_form",
        ref_pair=("Journal entry", entry_no),
        kv_rows=[("Decided on", decided_on)],
        table_headers=["Item", "Shown to the approver"],
        table_rows=rows,
        approver_box=("Approved by", approved_by_str),
    )


def _format_registry_date(raw_dt: str, use_us_slash: bool) -> str:
    """Normalize registrar dates to non-ISO ``MM/DD/YYYY`` or ``DD Mon YYYY``."""
    s = raw_dt.strip()
    if not s or s in ("-", "None recorded"):
        return s
    parsed: dt.date | None = None
    for fmt in ("%Y-%m-%d", "%d %b %Y", "%m/%d/%Y"):
        try:
            parsed = dt.datetime.strptime(s, fmt).date()
            break
        except ValueError:
            continue
    if parsed is None:
        return s
    return parsed.strftime("%m/%d/%Y") if use_us_slash else parsed.strftime("%d %b %Y")


def make_registry_doc(
    world: CompanyWorld,
    reg_no: str,
    entity_name: str,
    inc_date: str,
    status: str,
    addr: str,
    members: list[tuple[str, str, str]],
    officers: list[tuple[str, str, str]] | None = None,
    as_pdf: bool = False,
) -> str | bytes:
    """Render ``registry_extract-<reg_no>.html`` or ``.pdf``."""
    reg_office = f"Registrar of Companies, {world.jurisdiction}"
    legal_form = "Limited liability company" if "LLC" in entity_name else ("Limited partnership" if "LLP" in entity_name else "Corporation")
    # HTML certificate extracts use MM/DD/YYYY (~60%) or DD Mon YYYY (~40%), never ISO YYYY-MM-DD; PDFs use DD Mon YYYY.
    use_us = (not as_pdf) and (sum(ord(c) for c in reg_no) % 5 < 3)
    norm_inc = _format_registry_date(inc_date, use_us)
    norm_members = [(m[0], m[1], _format_registry_date(m[2], use_us)) for m in members]
    if officers is None:
        if norm_members and norm_members[0][0] != "None recorded":
            role_lbl = "manager" if "LLC" in entity_name else "director"
            first_m = norm_members[0][0]
            # If the sole shareholder is a holding company, record an individual officer with middle initial
            if any(tok in first_m for tok in ("Corp", "Holdings", "Inc", "LLC", "Group")):
                h = sum(ord(c) for c in entity_name)
                fn = ("Claire", "Marcus", "Evelyn", "Julian", "Hannah", "Victor")[h % 6]
                mi = ("M.", "R.", "D.", "S.", "L.", "K.")[(h // 3) % 6]
                ln = ("Vance", "hale", "Mercer", "Keating", "Thorne", "Caldwell")[(h // 7) % 6].title()
                officers = [(f"{fn} {mi} {ln}", role_lbl, norm_inc)]
            else:
                officers = [(first_m, role_lbl, norm_members[0][2])]
        else:
            officers = [("None recorded", "-", "-")]
    else:
        officers = [(o[0], o[1], _format_registry_date(o[2], use_us)) for o in officers]
    if as_pdf:
        micro = f"{reg_office.upper()} · " * 4
        lines = [
            reg_office,
            f"Company registry extract Registration number {reg_no}",
            f"Entity {entity_name}",
            f"Legal form {legal_form}",
            f"Jurisdiction {world.jurisdiction}",
            f"Incorporated on {norm_inc}",
            f"Status {status}",
            f"Registered address {addr}",
            "Members",
            "NAME HOLDING SINCE",
            *[f"{m[0]} {m[1]} {m[2]}" for m in norm_members],
            "Managers and officers",
            "NAME ROLE APPOINTED ON",
            *[f"{o[0]} {o[1]} {o[2]}" for o in officers],
            reg_office.upper(),
            f"Registration number {reg_no}",
            micro,
            micro,
        ]
        return render_pdf_bytes("", lines, pad_target_bytes=25800)
    return render_html_doc(
        title=f"Company registry extract {reg_no}",
        company_name=reg_office,
        legal_line=reg_no,
        heading="Company registry extract",
        doc_family="registry_cert",
        kv_rows=[
            ("Entity", entity_name),
            ("Legal form", legal_form),
            ("Jurisdiction", world.jurisdiction),
            ("Incorporated on", norm_inc),
            ("Status", status),
            ("Registered address", addr),
        ],
        extra_sections=[
            ("Members", ["Name", "Holding", "Since"], [[m[0], m[1], m[2]] for m in norm_members]),
            ("Managers and officers", ["Name", "Role", "Appointed on"], [[o[0], o[1], o[2]] for o in officers]),
        ],
    )


def make_bank_statement_csv(
    world: CompanyWorld,
    bank_name: str,
    acct_no: str,
    sfx: str,
    rows: list[list[str]],
) -> tuple[str, str]:
    """Return ``(filename, csv_text)`` for ``bank_statement-<period>_entry_<sfx>.csv``."""
    p_range, p_from, p_to = audit_window_str(world.fiscal_year)
    fn = f"bank_statement-{p_range}_entry_{sfx}.csv"
    items_shown = f"all {len(rows)}" if rows else "0"
    data = rows if rows else [["None recorded", "-", "-", "-", "-", "-", "-", "-"]]
    content = render_metadata_csv(
        [
            ("Record", "Account statement extract"),
            ("Source", bank_name),
            ("Period", p_range),
            ("Account", acct_no),
            ("Period from", p_from),
            ("Period to", p_to),
            ("Filter", f"entry={sfx}"),
            ("Items shown", items_shown),
            ("Opening balance", "-"),
        ],
        ["Date", "Journal entry", "Description", "Paid out", "Paid in", "Balance", "Counterparty", "Account"],
        data,
        crlf=True,
    )
    return fn, content


def make_correspondence_html(
    world: CompanyWorld,
    entry_no: str,
    search_terms: str,
    messages: list[dict[str, str]],
) -> str:
    """Render ``entry_correspondence-<sfx>.html``."""
    return render_html_doc(
        title=f"Correspondence about a ledger entry {entry_no}",
        company_name=world.company_name,
        legal_line=world.legal_line,
        heading="Correspondence about a ledger entry",
        doc_family="mail_thread",
        ref_pair=("Entry", entry_no),
        kv_rows=[
            ("Mail archive search", search_terms),
            ("Messages found", str(len(messages)) if messages else "None recorded"),
            ("Further messages", "no"),
        ],
        messages=messages,
    )


def make_change_history_csv(
    world: CompanyWorld,
    entry_no: str,
    records_str: str,
    rows: list[list[str]],
    extra_meta: list[tuple[str, str]] | None = None,
) -> str:
    """Render ``entry_change_history-<sfx>.csv`` with CRLF line endings."""
    meta = [
        ("Record", "Change history about a ledger entry"),
        ("Source", world.company_name),
        ("Journal entry", entry_no),
        ("Records", records_str),
        ("Further changes", "no"),
    ]
    if extra_meta:
        meta.extend(extra_meta)
    return render_metadata_csv(
        meta,
        ["Changed at", "Changed by", "Record", "Record type", "Field", "Old value", "New value"],
        rows if rows else [["None recorded", "-", "-", "-", "-", "-", "-"]],
        crlf=True,
    )


def make_claim_form_html(
    world: CompanyWorld,
    ec_no: str,
    submitted_on: str,
    claimant: Employee,
    approver: Employee,
    reimbursed_on: str,
    reimb_acct: str,
    line_rows: list[list[str]],
    total_amt: float,
    later_adj: str = "None recorded",
) -> str:
    """Render ``claim_form-<sfx>.html``."""
    return render_html_doc(
        title=f"Expense claim form {ec_no}",
        company_name=world.company_name,
        legal_line=world.legal_line,
        heading="Expense claim form",
        doc_family="commercial_classic_generic",
        header_kv=[("Claim", ec_no), ("Submitted on", submitted_on)],
        kv_rows=[
            ("Claimant", claimant.name),
            ("Employee number", claimant.employee_no),
            ("Person ID", claimant.person_id),
            ("Department", claimant.department),
            ("Approved by", f"{approver.name} ({approver.person_id})"),
            ("Reimbursed on", reimbursed_on),
            ("Reimbursed to account", reimb_acct),
            ("Later adjustments", later_adj),
        ],
        table_headers=["Line", "Category", "Merchant", "Expense date", "Claimed", "Note"],
        table_rows=line_rows,
        totals_rows=[("Total claimed", f"{world.chart.currency_code} {total_amt:,.2f}", True)],
    )


def make_expense_receipt_doc(
    merchant_name: str,
    merchant_street: str,
    merchant_city: str,
    rcpt_no: str,
    exp_date: dt.date,
    category_label: str,
    net_amt: float,
    tax_amt: float,
    total_amt: float,
    as_pdf: bool = False,
    currency_code: str = "USD",
) -> str | bytes:
    """Render ``expense_receipt-<sfx>.<idx>.html`` or ``.pdf``."""
    d_str = short_uk_date_str(exp_date)
    if as_pdf:
        lines = [
            merchant_name,
            merchant_street,
            merchant_city,
            "Receipt",
            f"Receipt No. {rcpt_no}",
            f"Date {d_str}",
            "Paid by personal card",
            f"{category_label} {net_amt:.2f}",
            f"Tax {tax_amt:.2f}",
            f"Total {currency_code} {total_amt:.2f}",
        ]
        return render_pdf_bytes("", lines, pad_target_bytes=26800)
    return render_html_doc(
        title=f"Receipt {rcpt_no}",
        company_name=merchant_name,
        legal_line=f"{merchant_street}\n{merchant_city}",
        heading="Receipt",
        doc_family="receipt_slip",
        kv_rows=[
            ("Receipt No.", rcpt_no),
            ("Date", d_str),
            ("Paid by", "personal card"),
        ],
        table_rows=[[category_label, f"{net_amt:.2f}"]],
        totals_rows=[("Tax", f"{tax_amt:.2f}", False), ("Total", f"{currency_code} {total_amt:.2f}", True)],
    )


def make_personnel_html(
    world: CompanyWorld,
    emp: Employee,
    exp_acct: str | None = None,
    emergency_contact: tuple[str, str, str] | None = None,
    hr_actions: list[list[str]] | None = None,
) -> str:
    """Render ``personnel_file-<pid>.html`` with emergency contacts and HR actions."""
    mgr = world.emp_by_pid.get(emp.manager_pid)
    mgr_str = f"{mgr.name} ({mgr.person_id})" if mgr else "None recorded"
    lim_str = "Unlimited" if emp.approval_limit is None else f"{emp.approval_limit:.2f}"
    reimb = exp_acct if exp_acct is not None else emp.payroll_account
    if emergency_contact is None:
        # Deterministic household contact at employee's home address
        surname = emp.name.split()[-1]
        ec_rows = [[f"Jordan M. {surname}", "spouse", emp.home_address]]
    else:
        ec_rows = [[emergency_contact[0], emergency_contact[1], emergency_contact[2]]]
    act_rows = hr_actions if hr_actions else [["None recorded", "-", "-", "-"]]
    return render_html_doc(
        title=f"Personnel file {emp.employee_no}",
        company_name=world.company_name,
        legal_line=world.legal_line,
        heading="Personnel file",
        doc_family="hr_form",
        ref_pair=("Employee number", emp.employee_no),
        kv_rows=[
            ("Employee", emp.name),
            ("Person ID", emp.person_id),
            ("Title", emp.title),
            ("Department", emp.department),
            ("Role", emp.role),
            ("Site", emp.site_label),
            ("Manager", mgr_str),
            ("Hire date", emp.hire_date.isoformat()),
            ("Leave date", emp.leave_date.isoformat() if emp.leave_date else "None recorded"),
            ("Approval limit", lim_str),
            ("Home address", emp.home_address),
            ("Payroll account", emp.payroll_account),
            ("Expense reimbursement account", reimb),
            ("Monthly gross pay", f"{emp.monthly_gross:,.2f}"),
        ],
        extra_sections=[
            ("Emergency contacts and household", ["Contact", "Relationship", "Address"], ec_rows),
            ("HR actions", ["HR action", "Effective on", "Amount", "Reference"], act_rows),
        ],
    )


def make_expense_claims_list_csv(
    world: CompanyWorld,
    emp: Employee,
    claim_rows: list[list[str]],
) -> str:
    """Render ``expense_claims_list-<pid>.csv`` containing all claims by ``emp``."""
    return render_metadata_csv(
        [
            ("Record", "Expense claims by employee"),
            ("Source", world.company_name),
            ("Employee number", emp.employee_no),
            ("Name", emp.name),
            ("Person ID", emp.person_id),
            ("Page", "1"),
            ("Further pages", "no"),
        ],
        ["Claim", "Submitted on", "Amount", "Approved by", "Reimbursed on", "Journal entry"],
        claim_rows if claim_rows else [["None recorded", "-", "-", "-", "-", "-"]],
        crlf=True,
    )


def make_journal_voucher_csv(
    world: CompanyWorld,
    jv_no: str,
    post_date: str,
    entry_no: str,
    jv_type: str,
    purpose: str,
    reason: str,
    prep_str: str,
    app_str: str,
    lines: list[tuple[str, float, float]],
    route: str = "workflow",
    recorded_by: str = "None recorded",
    reverses: str = "None recorded",
) -> str:
    """Render ``journal_voucher-<sfx>.csv`` with exact metadata and Total row."""
    tot_dr = round(sum(dr for _, dr, _ in lines), 2)
    tot_cr = round(sum(cr for _, _, cr in lines), 2)
    data_rows: list[list[str]] = []
    for code, dr, cr in lines:
        full_acct = world.chart.tb_account(code)
        data_rows.append([full_acct, f"{dr:.2f}" if dr > 0 else "", f"{cr:.2f}" if cr > 0 else ""])
    data_rows.append(["Total", f"{tot_dr:.2f}", f"{tot_cr:.2f}"])
    return render_metadata_csv(
        [
            ("Record", "Journal voucher"),
            ("Source", world.company_name),
            ("Voucher", jv_no),
            ("Posting date", post_date),
            ("Journal entry", entry_no),
            ("Journal type", jv_type),
            ("Purpose", purpose),
            ("Reason", reason),
            ("Prepared by", prep_str),
            ("Approved by", app_str),
            ("Approval route", route),
            ("Approval recorded by", recorded_by),
            ("Reverses entry", reverses),
        ],
        ["Account", "Debit", "Credit"],
        data_rows,
        crlf=True,
    )


def make_wire_doc(
    world: CompanyWorld,
    wire_no: str,
    val_date: str,
    entry_no: str,
    jv_no: str,
    amount: float,
    benef_name: str,
    benef_acct: str,
    benef_bank: str,
    purpose: str,
    prep_str: str,
    app_str: str,
    as_pdf: bool = False,
) -> str | bytes:
    """Render ``wire_instruction-<sfx>.html`` or ``.pdf``."""
    if as_pdf:
        lines = [
            world.company_name,
            world.hq_address,
            world.hq_city,
            world.reg_no,
            "Wire transfer instruction",
            f"Wire reference {wire_no}  -  Value date {val_date}",
            "AMOUNT",
            f"{world.chart.currency_code} {amount:,.2f}",
            "TO",
            world.operating_bank,
            f"Journal entry {entry_no}",
            f"Voucher {jv_no}",
            f"Debit account {world.operating_account}",
            f"Beneficiary name {benef_name}",
            f"Beneficiary account {benef_acct}",
            f"Beneficiary bank {benef_bank}",
            f"Purpose {purpose}",
            f"Prepared by {prep_str}",
            f"Approved by {app_str}",
        ]
        return render_pdf_bytes("", lines, pad_target_bytes=16250)
    return render_html_doc(
        title=f"Wire transfer instruction {wire_no}",
        company_name=world.company_name,
        legal_line=f"{world.hq_address}\n{world.hq_city}\n{world.reg_no}",
        heading="Wire transfer instruction",
        doc_family="payment_advice",
        header_kv=[("Wire reference", wire_no), ("Value date", val_date)],
        hero_amount=("Amount", f"{world.chart.currency_code} {amount:,.2f}"),
        parties=[("To", [world.operating_bank])],
        kv_rows=[
            ("Journal entry", entry_no),
            ("Voucher", jv_no),
            ("Debit account", world.operating_account),
            ("Beneficiary name", benef_name),
            ("Beneficiary account", benef_acct),
            ("Beneficiary bank", benef_bank),
            ("Purpose", purpose),
            ("Prepared by", prep_str),
            ("Approved by", app_str),
        ],
    )


def make_sales_order_html(
    world: CompanyWorld,
    so_no: str,
    cust: Customer,
    cpo_no: str,
    order_type: str,
    rep: Employee,
    override_by_str: str,
    line_rows: list[list[str]],
    net_amt: float,
) -> str:
    """Render ``sales_order-<sfx>.html``."""
    return render_html_doc(
        title=f"Sales order release record {so_no}",
        company_name=world.company_name,
        legal_line=world.legal_line,
        heading="Sales order release record",
        doc_family="erp_form",
        ref_pair=("Sales order", so_no),
        kv_rows=[
            ("Customer", f"{cust.name} ({cust.customer_id})"),
            ("Customer order reference", cpo_no),
            ("Order type", order_type),
            ("Sales representative", f"{rep.name} ({rep.person_id})"),
            ("Billing release overridden by", override_by_str),
        ],
        table_headers=["Item", "Description", "Quantity", "Unit price", "Amount"],
        table_rows=line_rows,
        totals_rows=[("Net order value", f"{world.chart.currency_code} {net_amt:,.2f}", True)],
    )


def make_customer_invoice_doc(
    world: CompanyWorld,
    inv_no: str,
    inv_date: str,
    cust: Customer,
    so_no: str,
    cpo_no: str,
    line_rows: list[list[str]],
    net_amt: float,
    tax_amt: float,
    gross_amt: float,
    as_pdf: bool = False,
) -> str | bytes:
    """Render ``customer_invoice-<sfx>.html`` or ``.pdf``."""
    cust_parts = [p.strip() for p in cust.address.split(";")]
    if as_pdf:
        lines = [
            world.company_name,
            world.hq_address,
            world.hq_city,
            world.reg_no,
            "Invoice",
            f"No. {inv_no}",
            f"Date {inv_date}",
            "BILL TO",
            cust.name,
            *cust_parts,
            f"Customer ID {cust.customer_id}",
            f"Sales order {so_no}",
            f"Customer order reference {cpo_no}",
            f"Payment terms {cust.terms_days} days",
            "Delivery terms DDP buyer site",
            "ITEM DESCRIPTION QUANTITY UNIT PRICE AMOUNT",
        ]
        for r in line_rows:
            lines.append(" ".join(r))
        lines.extend(
            [
                f"Net {net_amt:,.2f}",
                f"Sales tax {tax_amt:,.2f}",
                f"Total {world.chart.currency_code} {gross_amt:,.2f}",
            ]
        )
        return render_pdf_bytes("", lines, pad_target_bytes=18300)
    return render_html_doc(
        title=f"Invoice {inv_no}",
        company_name=world.company_name,
        legal_line=world.legal_line,
        heading="Invoice",
        doc_family="commercial_classic_inv",
        header_kv=[("No.", inv_no), ("Date", inv_date)],
        parties=[("Bill to", [cust.name, *cust_parts])],
        kv_rows=[
            ("Customer ID", cust.customer_id),
            ("Sales order", so_no),
            ("Customer order reference", cpo_no),
            ("Payment terms", f"{cust.terms_days} days"),
            ("Delivery terms", "DDP buyer site"),
        ],
        table_headers=["Item", "Description", "Quantity", "Unit price", "Amount"],
        table_rows=line_rows,
        totals_rows=[
            ("Net", f"{net_amt:,.2f}", False),
            ("Sales tax", f"{tax_amt:,.2f}", False),
            ("Total", f"{world.chart.currency_code} {gross_amt:,.2f}", True),
        ],
    )


def make_credit_note_html(
    world: CompanyWorld,
    cn_no: str,
    cn_date: str,
    cust: Customer,
    orig_inv_no: str,
    reason: str,
    gross_amt: float,
) -> str:
    """Render ``credit_note-<sfx>.html``."""
    cust_parts = [p.strip() for p in cust.address.split(";")]
    return render_html_doc(
        title=f"Credit note {cn_no}",
        company_name=world.company_name,
        legal_line=world.legal_line,
        heading="Credit note",
        doc_family="commercial_classic_inv",
        header_kv=[("No.", cn_no), ("Date", cn_date)],
        parties=[("Bill to", [cust.name, *cust_parts])],
        kv_rows=[
            ("Customer ID", cust.customer_id),
            ("Customer invoice", orig_inv_no),
            ("Reason", reason),
        ],
        table_headers=["Description", "Amount"],
        table_rows=[[f"Credit against invoice {orig_inv_no}", f"{gross_amt:,.2f}"]],
        totals_rows=[("Amount credited", f"{world.chart.currency_code} {gross_amt:,.2f}", True)],
    )


def make_dispatch_record_csv(
    world: CompanyWorld,
    so_no: str,
    inv_no: str,
    order_type: str,
    rows: list[list[str]],
) -> str:
    """Render ``dispatch_record-<sfx>.csv``."""
    return render_metadata_csv(
        [
            ("Record", "Warehouse dispatch log extract"),
            ("Source", world.company_name),
            ("Sales order", so_no),
            ("Customer invoice", inv_no),
            ("Order type", order_type),
        ],
        ["Delivery note", "Shipped on", "Carrier", "Site", "Journal entry"],
        rows if rows else [["None recorded", "-", "-", "-", "-"]],
        crlf=True,
    )


def make_customer_master_csv(world: CompanyWorld, cust: Customer, rep: Employee) -> str:
    """Render ``customer_master-<cid>.csv``."""
    return render_metadata_csv(
        [("Record", "Customer master data"), ("Source", world.company_name), ("Number", cust.customer_id)],
        [
            "Customer ID",
            "Name",
            "Bank account",
            "Terms (days)",
            "Registry no",
            "Registered address",
            "Billing address",
            "Delivery terms",
            "Account rep",
        ],
        [
            [
                cust.customer_id,
                cust.name,
                cust.bank_account,
                str(cust.terms_days),
                cust.reg_no,
                cust.address,
                cust.address,
                "DDP buyer site",
                f"{rep.name} ({rep.person_id})",
            ]
        ],
        crlf=True,
    )


def make_contract_file_doc(
    world: CompanyWorld,
    cust: Customer,
    contract_rows: list[list[str]] | None = None,
    clauses: list[str] | None = None,
    as_pdf: bool = False,
) -> str | bytes:
    """Render ``contract_file-<cid>.html`` or ``.pdf``."""
    if contract_rows is None:
        if cust.advance_billing_contract:
            c_signed = cust.contract_signed or f"{world.fiscal_year}-09-15"
            c_val = f"{cust.contract_value:,.2f}" if cust.contract_value else "185,000.00"
            contract_rows = [
                [
                    cust.advance_billing_contract,
                    "advance_billing",
                    c_signed,
                    c_signed,
                    f"{world.fiscal_year + 1}-09-15",
                    c_val,
                ]
            ]
        else:
            contract_rows = [["None recorded", "-", "-", "-", "-", "-"]]
    if as_pdf:
        lines = [
            f"{world.company_name} Party ID {cust.customer_id}",
            "Customer contract file",
            world.company_name,
            world.hq_address,
            world.hq_city,
            world.reg_no,
            cust.name,
            "REFERENCE CONTRACT TYPE SIGNED ON TERM START TERM END CONTRACT VALUE",
        ]
        for r in contract_rows:
            lines.append(" ".join(r))
        if clauses:
            lines.extend(clauses)
        return render_pdf_bytes("", lines, pad_target_bytes=16100)
    return render_html_doc(
        title=f"Customer contract file {cust.customer_id}",
        company_name=world.company_name,
        legal_line=world.legal_line,
        heading="Customer contract file",
        doc_family="contract",
        ref_pair=("Party ID", cust.customer_id),
        parties=[
            ("", [world.company_name, world.hq_address, world.hq_city, world.reg_no]),
            ("", [cust.name]),
        ],
        table_headers=["Reference", "Contract type", "Signed on", "Term start", "Term end", "Contract value"],
        table_rows=contract_rows,
        paragraphs=clauses or (),
    )


def make_bonus_plan_csv(
    world: CompanyWorld,
    rep: Employee,
    target: float,
    booked: float,
    payout: float,
) -> str:
    """Render ``bonus_plan_statement-<pid>.csv``."""
    fy = world.fiscal_year
    return render_metadata_csv(
        [
            ("Record", "Incentive plan statement"),
            ("Source", world.company_name),
            ("Employee number", rep.employee_no),
            ("Employee", rep.name),
            ("Person ID", rep.person_id),
            ("Title", rep.title),
            ("Department", rep.department),
        ],
        ["Plan", "Period", "Target", "Booked", "Payout", "Paid in"],
        [["Q4 sales plan", f"{fy}-Q4", f"{target:.2f}", f"{booked:.2f}", f"{payout:.2f}", f"{fy + 1}-01"]],
        crlf=True,
    )


def make_incentive_statement_csv(
    world: CompanyWorld,
    rep: Employee,
    prior_booked: float,
    target: float,
    booked: float,
    payout: float,
    cn_rows: list[list[str]],
    clawback_due: float = 0.0,
) -> str:
    """Render ``incentive_statement-<pid>.csv``."""
    fy = world.fiscal_year
    cred_sum = sum(float(r[2]) for r in cn_rows if r[2] != "-") if cn_rows else 0.0
    trailing = (
        [("Invoices credited after the period", ["Period", "Invoice", "Net amount", "Credit note journal", "Credited on"], cn_rows)]
        if cn_rows
        else ()
    )
    return render_metadata_csv(
        [
            ("Record", "Incentive statement with credited invoices"),
            ("Source", world.company_name),
            ("Employee number", rep.employee_no),
            ("Employee", rep.name),
            ("Person ID", rep.person_id),
            ("Title", rep.title),
            ("Department", rep.department),
        ],
        ["Period", "Prior year booked", "Target", "Booked", "Payout", "Paid in", "Credited after the period", "Clawback due", "Clawback period"],
        [
            [
                f"{fy}-Q4",
                f"{prior_booked:.2f}",
                f"{target:.2f}",
                f"{booked:.2f}",
                f"{payout:.2f}",
                f"{fy + 1}-01",
                f"{cred_sum:.2f}",
                f"{clawback_due:.2f}",
                "None recorded",
            ]
        ],
        trailing_sections=trailing,
        crlf=True,
    )


def make_stock_count_sheet_html(
    world: CompanyWorld,
    sc_doc: str,
    count_date: str,
    site: Site,
    counted_by_str: str,
    entry_no: str,
    count_rows: list[list[str]],
    net_variance: float,
) -> str:
    """Render ``stock_count_sheet-<sc_doc>.html``."""
    return render_html_doc(
        title=f"Stock count sheet {sc_doc}",
        company_name=world.company_name,
        legal_line=world.legal_line,
        heading="Stock count sheet",
        doc_family="erp_form",
        ref_pair=("Count", sc_doc),
        kv_rows=[
            ("Counted on", count_date),
            ("Site", f"{site.label} ({site.site_id}), {site.address}, {site.city}"),
            ("Counted by", counted_by_str),
            ("Adjustment journal", entry_no),
        ],
        table_headers=["Item", "Description", "Book quantity", "Counted quantity", "Unit cost", "Variance"],
        table_rows=count_rows,
        totals_rows=[("Net variance", f"{world.chart.currency_code} {net_variance:,.2f}", True)],
    )


def make_stock_movements_csv(
    world: CompanyWorld,
    item_codes: list[str],
    movement_rows: list[list[str]],
    further_pages: str = "yes - ask for page 2",
) -> tuple[str, str]:
    """Return ``(filename, csv_text)`` for ``stock_movements-<period>_item_<codes>.csv``."""
    p_range, p_from, p_to = audit_window_str(world.fiscal_year)
    joined = "_".join(item_codes)
    if len(joined) > 68:
        joined = joined[:68]
    fn = f"stock_movements-{p_range}_item_{joined}.csv"
    content = render_metadata_csv(
        [
            ("Record", "Stock movement listing"),
            ("Source", world.company_name),
            ("Period", p_range),
            ("Period from", p_from),
            ("Period to", p_to),
            ("Filter", f"item={','.join(item_codes)}"),
            ("Page", "1"),
            ("Further pages", further_pages),
        ],
        ["Date", "Movement", "Site", "Item", "Quantity", "Document", "Journal entry"],
        movement_rows,
        crlf=True,
    )
    return fn, content


# --- Standard Per-Journal Packet Assemblers ---


def emit_ap_packet(
    add_doc: DocAdder,
    world: CompanyWorld,
    rng: random.Random,
    *,
    requested_entry_no: str,
    ap_entry_no: str,
    cd_entry_no: str | None,
    sup: Supplier,
    inv_no: str,
    inv_date: dt.date,
    po_no: str,
    order_date: str,
    requester: Employee,
    ship_site: Site,
    po_lines: list[list[str]],
    amount: float,
    accepted_by: Employee,
    stores_logged_by: Employee | None,
    gr_items: list[list[str]],
    payref: str,
    pay_date: dt.date,
    run_no: int,
    pay_acct: str,
    holder_name: str,
    holder_address: str,
    holder_bank: str,
    payee_name_keyed: str | None = None,
    payee_addr_keyed: str | None = None,
    payee_setup_from: str = "supplier onboarding",
    payee_first_paid_on: str | None = None,
    payee_first_payment_eno: str | None = None,
    payee_entered_by: str = "None recorded",
    keyed_manually_by: str = "None recorded",
    dup_result: str = "clear",
    dup_overridden_by: str = "None recorded",
    later_adj_rows: list[list[str]] | None = None,
    vendor_notices: list[list[str]] | None = None,
    contract_rows: list[list[str]] | None = None,
    contract_clauses: list[str] | None = None,
    reg_inc_date: str | None = None,
    reg_status: str = "active",
    reg_members: list[tuple[str, str, str]] | None = None,
    reg_officers: list[tuple[str, str, str]] | None = None,
    asset_info: tuple[str, str, str, int] | None = None,
    approval_info: tuple[str, list[str], str] | None = None,
    correspondence_messages: list[dict[str, str]] | None = None,
    change_rows: list[list[str]] | None = None,
    onboarded_by_str: str | None = None,
    bank_paid_settled: bool = True,
    terms_override: int | None = None,
) -> None:
    """Emit the complete 15-16 document Cortea AP/CD packet."""
    req_sfx = entry_num_suffix(requested_entry_no)
    inv_sfx = entry_num_suffix(ap_entry_no)
    pay_eno = cd_entry_no or ap_entry_no
    pay_sfx = entry_num_suffix(pay_eno)

    po_pdf = asset_info is not None and rng.random() < 0.65
    inv_pdf = rng.random() < 0.55
    pay_conf_pdf = rng.random() < 0.22
    reg_pdf = rng.random() < 0.25
    cnt_pdf = rng.random() < 0.12

    po_ext = "pdf" if po_pdf else "html"
    po_mime = "application/pdf" if po_pdf else "text/html"
    add_doc(
        f"purchase_order-{inv_sfx}.{po_ext}",
        po_mime,
        "purchase_order",
        make_po_doc(world, po_no, order_date, sup, requester, ship_site, po_lines, amount, terms_override, as_pdf=po_pdf),
    )

    inv_ext = "pdf" if inv_pdf else "html"
    inv_mime = "application/pdf" if inv_pdf else "text/html"
    add_doc(
        f"supplier_invoice-{inv_sfx}.{inv_ext}",
        inv_mime,
        "supplier_invoice",
        make_supplier_invoice_doc(world, inv_no, inv_date, sup, po_no, po_lines, amount, terms_override, as_pdf=inv_pdf),
    )

    add_doc(
        f"ap_voucher-{inv_sfx}.html",
        "text/html",
        "ap_voucher",
        make_ap_voucher_html(world, ap_entry_no, inv_date.isoformat(), sup, inv_no, po_no, amount, dup_result, dup_overridden_by, later_adj_rows),
    )
    add_doc(
        f"goods_receipt-{inv_sfx}.html",
        "text/html",
        "goods_receipt",
        make_goods_receipt_html(world, po_no, inv_date.isoformat(), sup, accepted_by, stores_logged_by, ship_site.label, gr_items),
    )

    if asset_info is not None:
        asset_id, serial_no, in_srv, life_m = asset_info
        add_doc(
            f"asset_record-{inv_sfx}.html",
            "text/html",
            "asset_record",
            make_asset_record_html(world, po_no, inv_no, asset_id, serial_no, in_srv, amount, life_m),
        )

    add_doc(
        f"payment_instruction-{pay_sfx}.html",
        "text/html",
        "payment_instruction",
        make_payment_instruction_html(world, payref, pay_date.isoformat(), pay_eno, run_no, sup, inv_no, po_no, pay_acct, amount, keyed_manually_by),
    )

    pc_ext = "pdf" if pay_conf_pdf else "html"
    pc_mime = "application/pdf" if pay_conf_pdf else "text/html"
    add_doc(
        f"payment_confirmation-{pay_sfx}.{pc_ext}",
        pc_mime,
        "payment_confirmation",
        make_payment_confirmation_doc(world, payref, pay_date, holder_name, pay_acct, holder_bank, amount, as_pdf=pay_conf_pdf),
    )

    add_doc(
        f"payee_setup-{pay_acct}.html",
        "text/html",
        "payee_setup",
        make_payee_setup_html(
            world,
            pay_acct,
            payee_name_keyed or sup.name,
            payee_addr_keyed or sup.address,
            payee_setup_from,
            payee_first_paid_on or pay_date.isoformat(),
            payee_first_payment_eno or pay_eno,
            payee_entered_by,
        ),
    )
    add_doc(
        f"account_holder-{pay_acct}.html",
        "text/html",
        "account_holder",
        make_account_holder_html(world, pay_acct, holder_name, holder_address, holder_bank),
    )
    add_doc(f"vendor_master-{sup.supplier_id}.csv", "text/csv", "vendor_master", make_vendor_master_csv(world, sup))

    r_ext = "pdf" if reg_pdf else "html"
    r_mime = "application/pdf" if reg_pdf else "text/html"
    add_doc(
        f"registry_extract-{sup.reg_no}.{r_ext}",
        r_mime,
        "registry_extract",
        make_registry_doc(
            world,
            sup.reg_no,
            sup.name,
            reg_inc_date if reg_inc_date is not None else sup.incorporated_on,
            reg_status,
            sup.address,
            reg_members if reg_members is not None else sup.shareholders,
            reg_officers,
            as_pdf=reg_pdf,
        ),
    )

    c_ext = "pdf" if cnt_pdf else "html"
    c_mime = "application/pdf" if cnt_pdf else "text/html"
    add_doc(
        f"supplier_contract_file-{sup.supplier_id}.{c_ext}",
        c_mime,
        "supplier_contract_file",
        make_supplier_contract_file_doc(world, sup, contract_rows, contract_clauses, as_pdf=cnt_pdf),
    )
    add_doc(
        f"vendor_change_history-{sup.supplier_id}.csv",
        "text/csv",
        "vendor_change_history",
        make_vendor_change_history_csv(world, sup, vendor_notices),
    )

    bs_rows = (
        [[pay_date.isoformat(), pay_eno, f"AP pymt - {sup.name} inv {inv_no}", f"{amount:.2f}", "-", "-", holder_name, pay_acct]]
        if bank_paid_settled
        else []
    )
    bs_fn, bs_csv = make_bank_statement_csv(world, world.operating_bank, world.operating_account, pay_sfx, bs_rows)
    add_doc(bs_fn, "text/csv", "bank_statement", bs_csv)

    if approval_info is not None:
        dec_on, shown, app_by_str = approval_info
        add_doc(
            f"approval_record-{inv_sfx}.html",
            "text/html",
            "approval_record",
            make_approval_record_html(world, ap_entry_no, dec_on, shown, app_by_str),
        )

    search_str = f"{ap_entry_no}, {pay_eno}, {inv_no}, {po_no}, {sup.supplier_id}" if cd_entry_no else f"{ap_entry_no}, {inv_no}, {po_no}, {sup.supplier_id}"
    add_doc(
        f"entry_correspondence-{req_sfx}.html",
        "text/html",
        "entry_correspondence",
        make_correspondence_html(world, requested_entry_no, search_str, correspondence_messages or []),
    )

    onb_emp = world.emp_by_pid.get(sup.onboarded_by_pid)
    onb_str = onboarded_by_str or (f"{onb_emp.name} ({onb_emp.person_id})" if onb_emp else sup.onboarded_by_pid)
    rec_str = f"{ap_entry_no}, {pay_eno}, {sup.supplier_id}" if cd_entry_no else f"{ap_entry_no}, {sup.supplier_id}"
    add_doc(
        f"entry_change_history-{req_sfx}.csv",
        "text/csv",
        "entry_change_history",
        make_change_history_csv(
            world,
            requested_entry_no,
            rec_str,
            change_rows or [],
            extra_meta=[("Supplier onboarded on", sup.onboarded_on), ("Supplier onboarded by", onb_str)],
        ),
    )


def emit_expense_packet(
    add_doc: DocAdder,
    world: CompanyWorld,
    rng: random.Random,
    *,
    entry_no: str,
    ec_no: str,
    submitted_on: dt.date,
    reimbursed_on: dt.date,
    claimant: Employee,
    approver: Employee,
    reimb_acct: str,
    holder_name: str,
    holder_address: str,
    holder_bank: str,
    line_rows: list[list[str]],
    total_amt: float,
    all_emp_claims_rows: list[list[str]],
    receipts: list[dict[str, Any]] | None = None,
    correspondence_messages: list[dict[str, str]] | None = None,
    change_rows: list[list[str]] | None = None,
    setup_from: str = "employee onboarding",
    entered_by: str = "None recorded",
) -> None:
    """Emit the complete 8-10 document Cortea Expense Claims packet."""
    sfx = entry_num_suffix(entry_no)
    add_doc(
        f"claim_form-{sfx}.html",
        "text/html",
        "claim_form",
        make_claim_form_html(
            world,
            ec_no,
            submitted_on.isoformat(),
            claimant,
            approver,
            reimbursed_on.isoformat(),
            reimb_acct,
            line_rows,
            total_amt,
        ),
    )
    if receipts:
        for r_idx, r_spec in enumerate(receipts, start=1):
            as_pdf = bool(r_spec.get("as_pdf", False))
            ext = "pdf" if as_pdf else "html"
            mime = "application/pdf" if as_pdf else "text/html"
            add_doc(
                f"expense_receipt-{sfx}.{r_idx}.{ext}",
                mime,
                "expense_receipt",
                make_expense_receipt_doc(
                    r_spec["merchant"],
                    r_spec["street"],
                    r_spec["city"],
                    r_spec["rcpt_no"],
                    r_spec["exp_date"],
                    r_spec["category"],
                    r_spec["net"],
                    r_spec["tax"],
                    r_spec["total"],
                    as_pdf=as_pdf,
                    currency_code=world.chart.currency_code,
                ),
            )
    add_doc(
        f"payee_setup-{reimb_acct}.html",
        "text/html",
        "payee_setup",
        make_payee_setup_html(
            world,
            reimb_acct,
            holder_name,
            holder_address,
            setup_from,
            reimbursed_on.isoformat(),
            entry_no,
            entered_by,
        ),
    )
    add_doc(
        f"account_holder-{reimb_acct}.html",
        "text/html",
        "account_holder",
        make_account_holder_html(world, reimb_acct, holder_name, holder_address, holder_bank),
    )
    add_doc(
        f"personnel_file-{claimant.person_id}.html",
        "text/html",
        "personnel_file",
        make_personnel_html(world, claimant, exp_acct=reimb_acct),
    )
    add_doc(
        f"expense_claims_list-{claimant.person_id}.csv",
        "text/csv",
        "expense_claims_list",
        make_expense_claims_list_csv(world, claimant, all_emp_claims_rows),
    )
    bs_fn, bs_csv = make_bank_statement_csv(
        world,
        world.operating_bank,
        world.operating_account,
        sfx,
        [[reimbursed_on.isoformat(), entry_no, f"Expense claim {ec_no} employee {claimant.employee_no}", f"{total_amt:.2f}", "-", "-", holder_name, reimb_acct]],
    )
    add_doc(bs_fn, "text/csv", "bank_statement", bs_csv)
    add_doc(
        f"entry_correspondence-{sfx}.html",
        "text/html",
        "entry_correspondence",
        make_correspondence_html(world, entry_no, f"{entry_no}, {ec_no}, {claimant.person_id}", correspondence_messages or []),
    )
    add_doc(
        f"entry_change_history-{sfx}.csv",
        "text/csv",
        "entry_change_history",
        make_change_history_csv(world, entry_no, f"{entry_no}, {ec_no}, {claimant.person_id}", change_rows or []),
    )


def emit_general_wire_packet(
    add_doc: DocAdder,
    world: CompanyWorld,
    rng: random.Random,
    *,
    entry_no: str,
    wire_no: str,
    jv_no: str,
    post_date: dt.date,
    amount: float,
    acct_lines: list[tuple[str, float, float]],
    purpose: str,
    reason: str,
    prep_str: str,
    app_str: str,
    benef_name: str,
    benef_acct: str,
    benef_bank: str,
    benef_addr: str,
    payee_entered_by: str,
    payee_setup_from: str = "payee setup form",
    approval_route: str = "workflow",
    reg_info: tuple[str, str, str, list[tuple[str, str, str]]] | None = None,
    include_account_holder: bool = False,
    actual_holder_name: str | None = None,
    actual_holder_addr: str | None = None,
    approval_items: list[str] | None = None,
    bank_rows_override: list[list[str]] | None = None,
    correspondence_messages: list[dict[str, str]] | None = None,
    change_rows: list[list[str]] | None = None,
    records_str: str | None = None,
    force_wire_pdf: bool | None = None,
) -> None:
    """Emit the complete 7-8 document Cortea General wire packet."""
    sfx = entry_num_suffix(entry_no)
    add_doc(
        f"journal_voucher-{sfx}.csv",
        "text/csv",
        "journal_voucher",
        make_journal_voucher_csv(
            world,
            jv_no,
            post_date.isoformat(),
            entry_no,
            "payment",
            purpose,
            reason,
            prep_str,
            app_str,
            acct_lines,
            route=approval_route,
        ),
    )
    w_pdf = force_wire_pdf if force_wire_pdf is not None else (rng.random() < 0.20)
    w_ext = "pdf" if w_pdf else "html"
    w_mime = "application/pdf" if w_pdf else "text/html"
    add_doc(
        f"wire_instruction-{sfx}.{w_ext}",
        w_mime,
        "wire_instruction",
        make_wire_doc(
            world,
            wire_no,
            post_date.isoformat(),
            entry_no,
            jv_no,
            amount,
            benef_name,
            benef_acct,
            benef_bank,
            reason,
            prep_str,
            app_str,
            as_pdf=w_pdf,
        ),
    )
    add_doc(
        f"payee_setup-{benef_acct}.html",
        "text/html",
        "payee_setup",
        make_payee_setup_html(
            world,
            benef_acct,
            benef_name,
            benef_addr,
            payee_setup_from,
            post_date.isoformat(),
            entry_no,
            payee_entered_by,
        ),
    )
    if reg_info is not None:
        reg_no, inc_dt, status, members = reg_info
        r_pdf = rng.random() < 0.25
        r_ext = "pdf" if r_pdf else "html"
        r_mime = "application/pdf" if r_pdf else "text/html"
        add_doc(
            f"registry_extract-{reg_no}.{r_ext}",
            r_mime,
            "registry_extract",
            make_registry_doc(world, reg_no, benef_name, inc_dt, status, benef_addr, members, as_pdf=r_pdf),
        )
    if include_account_holder or reg_info is None:
        add_doc(
            f"account_holder-{benef_acct}.html",
            "text/html",
            "account_holder",
            make_account_holder_html(
                world,
                benef_acct,
                actual_holder_name or benef_name,
                actual_holder_addr or benef_addr,
                benef_bank,
            ),
        )

    bs_rows = bank_rows_override or [
        [post_date.isoformat(), entry_no, purpose, f"{amount:.2f}", "-", "-", benef_name, benef_acct]
    ]
    bs_fn, bs_csv = make_bank_statement_csv(world, world.operating_bank, world.operating_account, sfx, bs_rows)
    add_doc(bs_fn, "text/csv", "bank_statement", bs_csv)

    if approval_items is not None:
        add_doc(
            f"approval_record-{sfx}.html",
            "text/html",
            "approval_record",
            make_approval_record_html(world, entry_no, post_date.isoformat(), approval_items, app_str),
        )

    add_doc(
        f"entry_correspondence-{sfx}.html",
        "text/html",
        "entry_correspondence",
        make_correspondence_html(world, entry_no, f"{entry_no}, {jv_no}, {wire_no}", correspondence_messages or []),
    )
    add_doc(
        f"entry_change_history-{sfx}.csv",
        "text/csv",
        "entry_change_history",
        make_change_history_csv(world, entry_no, records_str or entry_no, change_rows or []),
    )


def emit_inventory_count_packet(
    add_doc: DocAdder,
    world: CompanyWorld,
    *,
    entry_no: str,
    sc_doc: str,
    jv_no: str,
    count_date: dt.date,
    site: Site,
    counted_by_str: str,
    prep_str: str,
    app_str: str,
    acct_lines: list[tuple[str, float, float]],
    count_rows: list[list[str]],
    net_variance: float,
    item_codes: list[str],
    movement_rows: list[list[str]],
    correspondence_messages: list[dict[str, str]] | None = None,
    change_rows: list[list[str]] | None = None,
) -> None:
    """Emit the complete 5-document Cortea Inventory stock-count packet."""
    sfx = entry_num_suffix(entry_no)
    add_doc(
        f"journal_voucher-{sfx}.csv",
        "text/csv",
        "journal_voucher",
        make_journal_voucher_csv(
            world,
            jv_no,
            count_date.isoformat(),
            entry_no,
            "inventory_adjustment",
            f"Stock count adjustment {sc_doc}",
            f"quarterly physical count {sc_doc}",
            prep_str,
            app_str,
            acct_lines,
        ),
    )
    add_doc(
        f"stock_count_sheet-{sc_doc}.html",
        "text/html",
        "stock_count_sheet",
        make_stock_count_sheet_html(world, sc_doc, count_date.isoformat(), site, counted_by_str, entry_no, count_rows, net_variance),
    )
    mv_fn, mv_csv = make_stock_movements_csv(world, item_codes, movement_rows)
    add_doc(mv_fn, "text/csv", "stock_movements", mv_csv)
    add_doc(
        f"entry_correspondence-{sfx}.html",
        "text/html",
        "entry_correspondence",
        make_correspondence_html(world, entry_no, f"{entry_no}, {sc_doc}, {jv_no}", correspondence_messages or []),
    )
    add_doc(
        f"entry_change_history-{sfx}.csv",
        "text/csv",
        "entry_change_history",
        make_change_history_csv(world, entry_no, f"{entry_no}, {sc_doc}", change_rows or []),
    )


def emit_sales_invoice_packet(
    add_doc: DocAdder,
    world: CompanyWorld,
    rng: random.Random,
    *,
    entry_no: str,
    inv_no: str,
    inv_date: dt.date,
    so_no: str,
    cpo_no: str,
    cust: Customer,
    rep: Employee,
    order_type: str,
    override_by_str: str,
    line_rows: list[list[str]],
    net_amt: float,
    tax_amt: float,
    gross_amt: float,
    dispatch_rows: list[list[str]],
    contract_rows: list[list[str]] | None = None,
    contract_clauses: list[str] | None = None,
    prior_booked: float = 1280000.0,
    target_q4: float = 1350000.0,
    booked_q4: float = 1495000.0,
    payout_q4: float = 42500.0,
    cn_rows: list[list[str]] | None = None,
    correspondence_messages: list[dict[str, str]] | None = None,
    change_rows: list[list[str]] | None = None,
) -> None:
    """Emit the complete 10-document Cortea Sales invoice packet."""
    sfx = entry_num_suffix(entry_no)
    inv_pdf = rng.random() < 0.50
    reg_pdf = rng.random() < 0.30
    cnt_pdf = rng.random() < 0.30

    add_doc(
        f"sales_order-{sfx}.html",
        "text/html",
        "sales_order",
        make_sales_order_html(world, so_no, cust, cpo_no, order_type, rep, override_by_str, line_rows, net_amt),
    )
    ci_ext = "pdf" if inv_pdf else "html"
    ci_mime = "application/pdf" if inv_pdf else "text/html"
    add_doc(
        f"customer_invoice-{sfx}.{ci_ext}",
        ci_mime,
        "customer_invoice",
        make_customer_invoice_doc(world, inv_no, inv_date.isoformat(), cust, so_no, cpo_no, line_rows, net_amt, tax_amt, gross_amt, as_pdf=inv_pdf),
    )
    add_doc(
        f"dispatch_record-{sfx}.csv",
        "text/csv",
        "dispatch_record",
        make_dispatch_record_csv(world, so_no, inv_no, order_type, dispatch_rows),
    )
    add_doc(
        f"customer_master-{cust.customer_id}.csv",
        "text/csv",
        "customer_master",
        make_customer_master_csv(world, cust, rep),
    )
    r_ext = "pdf" if reg_pdf else "html"
    r_mime = "application/pdf" if reg_pdf else "text/html"
    inc_str = f"14 Mar {world.fiscal_year - 7}"
    add_doc(
        f"registry_extract-{cust.reg_no}.{r_ext}",
        r_mime,
        "registry_extract",
        make_registry_doc(
            world,
            cust.reg_no,
            cust.name,
            inc_str,
            "active",
            cust.address,
            [(f"{cust.name.split()[0]} Holdings Corp", "100 percent", inc_str)],
            as_pdf=reg_pdf,
        ),
    )
    c_ext = "pdf" if cnt_pdf else "html"
    c_mime = "application/pdf" if cnt_pdf else "text/html"
    add_doc(
        f"contract_file-{cust.customer_id}.{c_ext}",
        c_mime,
        "contract_file",
        make_contract_file_doc(world, cust, contract_rows, contract_clauses, as_pdf=cnt_pdf),
    )
    add_doc(
        f"bonus_plan_statement-{rep.person_id}.csv",
        "text/csv",
        "bonus_plan_statement",
        make_bonus_plan_csv(world, rep, target_q4, booked_q4, payout_q4),
    )
    add_doc(
        f"incentive_statement-{rep.person_id}.csv",
        "text/csv",
        "incentive_statement",
        make_incentive_statement_csv(world, rep, prior_booked, target_q4, booked_q4, payout_q4, cn_rows or []),
    )
    add_doc(
        f"entry_correspondence-{sfx}.html",
        "text/html",
        "entry_correspondence",
        make_correspondence_html(world, entry_no, f"{entry_no}, {so_no}, {inv_no}, {cust.customer_id}", correspondence_messages or []),
    )
    add_doc(
        f"entry_change_history-{sfx}.csv",
        "text/csv",
        "entry_change_history",
        make_change_history_csv(world, entry_no, f"{entry_no}, {so_no}, {cust.customer_id}", change_rows or []),
    )


def emit_sales_cn_packet(
    add_doc: DocAdder,
    world: CompanyWorld,
    rng: random.Random,
    *,
    entry_no: str,
    cn_no: str,
    cn_date: dt.date,
    orig_inv_no: str,
    reason: str,
    cust: Customer,
    rep: Employee,
    gross_amt: float,
    contract_rows: list[list[str]] | None = None,
    prior_booked: float = 1280000.0,
    target_q4: float = 1350000.0,
    booked_q4: float = 1495000.0,
    payout_q4: float = 42500.0,
    cn_rows: list[list[str]] | None = None,
    correspondence_messages: list[dict[str, str]] | None = None,
    change_rows: list[list[str]] | None = None,
) -> None:
    """Emit the complete 8-document Cortea Sales credit-note packet."""
    sfx = entry_num_suffix(entry_no)
    reg_pdf = rng.random() < 0.25
    cnt_pdf = rng.random() < 0.25

    add_doc(
        f"credit_note-{sfx}.html",
        "text/html",
        "credit_note",
        make_credit_note_html(world, cn_no, cn_date.isoformat(), cust, orig_inv_no, reason, gross_amt),
    )
    add_doc(
        f"customer_master-{cust.customer_id}.csv",
        "text/csv",
        "customer_master",
        make_customer_master_csv(world, cust, rep),
    )
    r_ext = "pdf" if reg_pdf else "html"
    r_mime = "application/pdf" if reg_pdf else "text/html"
    inc_str = f"14 Mar {world.fiscal_year - 7}"
    add_doc(
        f"registry_extract-{cust.reg_no}.{r_ext}",
        r_mime,
        "registry_extract",
        make_registry_doc(
            world,
            cust.reg_no,
            cust.name,
            inc_str,
            "active",
            cust.address,
            [(f"{cust.name.split()[0]} Holdings Corp", "100 percent", inc_str)],
            as_pdf=reg_pdf,
        ),
    )
    c_ext = "pdf" if cnt_pdf else "html"
    c_mime = "application/pdf" if cnt_pdf else "text/html"
    add_doc(
        f"contract_file-{cust.customer_id}.{c_ext}",
        c_mime,
        "contract_file",
        make_contract_file_doc(world, cust, contract_rows, as_pdf=cnt_pdf),
    )
    add_doc(
        f"bonus_plan_statement-{rep.person_id}.csv",
        "text/csv",
        "bonus_plan_statement",
        make_bonus_plan_csv(world, rep, target_q4, booked_q4, payout_q4),
    )
    add_doc(
        f"incentive_statement-{rep.person_id}.csv",
        "text/csv",
        "incentive_statement",
        make_incentive_statement_csv(world, rep, prior_booked, target_q4, booked_q4, payout_q4, cn_rows or []),
    )
    add_doc(
        f"entry_correspondence-{sfx}.html",
        "text/html",
        "entry_correspondence",
        make_correspondence_html(world, entry_no, f"{entry_no}, {cn_no}, {cust.customer_id}", correspondence_messages or []),
    )
    add_doc(
        f"entry_change_history-{sfx}.csv",
        "text/csv",
        "entry_change_history",
        make_change_history_csv(world, entry_no, f"{entry_no}, {cn_no}, {cust.customer_id}", change_rows or []),
    )


def emit_payroll_packet(
    add_doc: DocAdder,
    world: CompanyWorld,
    *,
    entry_no: str,
    jv_no: str,
    ym: str,
    pay_date: dt.date,
    acct_lines: list[tuple[str, float, float]],
    net_pay: float,
    emp_for_file: Employee,
    emp_no_in_memo: str,
    pay_acct: str,
    holder_name: str,
    holder_address: str,
    holder_bank: str,
    setup_from: str = "employee onboarding",
    entered_by: str = "None recorded",
    hr_actions: list[list[str]] | None = None,
    correspondence_messages: list[dict[str, str]] | None = None,
    change_rows: list[list[str]] | None = None,
) -> None:
    """Emit the complete 7-document Cortea Payroll packet."""
    sfx = entry_num_suffix(entry_no)
    add_doc(
        f"journal_voucher-{sfx}.csv",
        "text/csv",
        "journal_voucher",
        make_journal_voucher_csv(
            world,
            jv_no,
            pay_date.isoformat(),
            entry_no,
            "payroll",
            f"Payroll {ym} employee {emp_no_in_memo}",
            f"monthly payroll run {ym}",
            "SYSTEM",
            "None recorded",
            acct_lines,
        ),
    )
    add_doc(
        f"payee_setup-{pay_acct}.html",
        "text/html",
        "payee_setup",
        make_payee_setup_html(world, pay_acct, holder_name, holder_address, setup_from, pay_date.isoformat(), entry_no, entered_by),
    )
    add_doc(
        f"account_holder-{pay_acct}.html",
        "text/html",
        "account_holder",
        make_account_holder_html(world, pay_acct, holder_name, holder_address, holder_bank),
    )
    add_doc(
        f"personnel_file-{emp_for_file.person_id}.html",
        "text/html",
        "personnel_file",
        make_personnel_html(world, emp_for_file, hr_actions=hr_actions),
    )
    bs_fn, bs_csv = make_bank_statement_csv(
        world,
        world.operating_bank,
        world.payroll_account,
        sfx,
        [[pay_date.isoformat(), entry_no, f"Payroll {ym} employee {emp_no_in_memo}", f"{net_pay:.2f}", "-", "-", holder_name, pay_acct]],
    )
    add_doc(bs_fn, "text/csv", "bank_statement", bs_csv)
    add_doc(
        f"entry_correspondence-{sfx}.html",
        "text/html",
        "entry_correspondence",
        make_correspondence_html(world, entry_no, f"{entry_no}, {world.chart.ids.payslip_no(ym, emp_no_in_memo)}", correspondence_messages or []),
    )
    add_doc(
        f"entry_change_history-{sfx}.csv",
        "text/csv",
        "entry_change_history",
        make_change_history_csv(world, entry_no, f"{entry_no}, employee-{emp_no_in_memo}", change_rows or []),
    )
