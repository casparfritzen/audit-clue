"""Exact deterministic parsers for governance, HR, identity, and contract PBC documents.

Overview:
    Parses `entry_correspondence`, `payee_setup`, `account_holder`,
    `registry_extract` (HTML & PDF), `approval_record`, `claim_form`,
    `personnel_file`, `expense_receipt` (HTML & PDF), `contract_file`
    (HTML & PDF), and `supplier_contract_file` (HTML & PDF).

Use Cases:
    - Extracting exact message sender/recipient/body spans from email archives.
    - Distinguishing passive corporate ownership (`registry_extract`) from
      active transaction participation.
    - Reading employee leave dates, approval limits, payroll/reimbursement
      accounts, and household contacts from `personnel_file`.
    - Checking contract billing/delivery clauses and signatories.
"""

from __future__ import annotations

import re
from decimal import Decimal
from typing import Any, Literal

from .html_utils import (
    HtmlNode,
    collect_unparsed_fragments,
    extract_kv_pairs,
    extract_tables,
    parse_html_tree,
)
from .types import (
    AccountHolder,
    ApprovalRecord,
    ClaimForm,
    ClaimLine,
    ContractClauseBlock,
    ContractFile,
    ContractSummary,
    CorrespondenceMessage,
    EntryCorrespondence,
    ExpenseReceipt,
    HouseholdContact,
    HrAction,
    PayeeSetup,
    PersonRef,
    PersonnelFile,
    ReceiptLine,
    RegistryExtract,
    RegistryOfficer,
    RegistryOwner,
    clean_text,
    is_empty_marker,
    optional_str,
    parse_account,
    parse_bool_yes_no,
    parse_currency_and_decimal,
    parse_date,
    parse_datetime,
    parse_decimal,
    parse_int,
    parse_person,
)

_PERCENT_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(?:percent|%)", re.IGNORECASE)
_REG_NO_RE = re.compile(r"\b(REG-[A-Za-z0-9\-]+)\b", re.IGNORECASE)
_PARTY_ID_RE = re.compile(r"Party\s+ID\s+([A-Za-z0-9_\-]+)", re.IGNORECASE)
_EMP_NO_RE = re.compile(r"Employee\s+number\s+(\S+)", re.IGNORECASE)
_PDF_FOOTER_RE = re.compile(r"^Synthetic challenge record(?:\s+Page\s+\d+\s+of\s+\d+)?$", re.IGNORECASE)


def _kv_first(kv: dict[str, list[str]], *keys: str) -> str | None:
    """Return the first non-placeholder value for any matching lowercase key."""
    for key in keys:
        vals = kv.get(key.lower())
        if vals:
            for v in vals:
                s = optional_str(v)
                if s is not None:
                    return s
    return None


def _kv_raw_first(kv: dict[str, list[str]], *keys: str) -> str | None:
    """Return the first raw value (even if placeholder) for a matching key."""
    for key in keys:
        vals = kv.get(key.lower())
        if vals:
            return vals[0]
    return None


def _mark_common_letterhead(root: HtmlNode) -> None:
    """Mark standard letterhead elements (`header`, `.hd`, `.legal`, `h1`) consumed."""
    for tag in ("h1",):
        for n in root.find_all(tag=tag):
            n.mark_consumed()
    for cls in ("hd", "legal", "co", "run"):
        for n in root.find_all(cls=cls):
            if not n.find_all(cls="ref") and not n.find_all(cls="num"):
                n.mark_consumed()


def _check_extra_kv(kv: dict[str, list[str]], known: set[str], unparsed: list[str]) -> None:
    """Record any unexpected key-value labels into `unparsed`."""
    for k, vals in kv.items():
        if k not in known:
            unparsed.append(f"Unknown field '{k}': {', '.join(vals)}")


def _parse_percent(raw: str | None) -> Decimal | None:
    """Extract numeric holding percentage from strings like '50 percent' or '100%'."""
    if not raw:
        return None
    m = _PERCENT_RE.search(raw)
    if m:
        return parse_decimal(m.group(1))
    return parse_decimal(raw)


# ---------------------------------------------------------------------------
# 1. entry_correspondence (HTML)
# ---------------------------------------------------------------------------


def parse_entry_correspondence_html(html_text: str) -> tuple[EntryCorrespondence, list[str]]:
    """Parse an `entry_correspondence` HTML mail archive extract."""
    root = parse_html_tree(html_text)
    journal_entry: str | None = None

    for bar in root.find_all(cls="bar"):
        spans = bar.find_all(tag="span")
        if spans:
            journal_entry = optional_str(spans[0].text())
        bar.mark_consumed()
    for th in root.find_all(cls="thread"):
        th.mark_consumed()
    _mark_common_letterhead(root)

    kv = extract_kv_pairs(root)
    unparsed: list[str] = []
    _check_extra_kv(kv, {"mail archive search", "messages found", "further messages"}, unparsed)

    search_raw = _kv_first(kv, "mail archive search")
    search_terms = tuple(s.strip() for s in search_raw.split(",") if s.strip()) if search_raw else ()

    msgs_found_raw = _kv_raw_first(kv, "messages found")
    messages_found = 0 if is_empty_marker(msgs_found_raw) else parse_int(msgs_found_raw)

    messages: list[CorrespondenceMessage] = []
    for msg_node in root.find_all(cls="msg"):
        f_nodes = msg_node.find_all(cls="f")
        d_nodes = msg_node.find_all(cls="d")
        to_nodes = msg_node.find_all(cls="to")
        subj_nodes = msg_node.find_all(cls="subj")
        body_nodes = msg_node.find_all(cls="b")

        sender = parse_person(f_nodes[0].text()) if f_nodes else None
        sent_raw = d_nodes[0].text() if d_nodes else ""
        sent_at = parse_datetime(sent_raw)

        recipients: list[PersonRef] = []
        if to_nodes:
            to_text = re.sub(r"^To\s*:\s*", "", to_nodes[0].text(), flags=re.IGNORECASE).strip()
            for part in re.split(r"\s*[;,]\s*", to_text):
                p = parse_person(part)
                if p:
                    recipients.append(p)

        subject = subj_nodes[0].text() if subj_nodes else ""
        body = "\n".join(body_nodes[0].lines()) if body_nodes else ""
        messages.append(
            CorrespondenceMessage(
                sender=sender,
                sent_at=sent_at,
                sent_at_raw=sent_raw,
                recipients=tuple(recipients),
                subject=subject,
                body=body,
            )
        )
        msg_node.mark_consumed()

    unparsed.extend(collect_unparsed_fragments(root))
    rec = EntryCorrespondence(
        journal_entry=journal_entry,
        mail_archive_search=search_terms,
        messages_found=messages_found if messages_found is not None else len(messages),
        further_messages=parse_bool_yes_no(_kv_first(kv, "further messages")),
        messages=tuple(messages),
    )
    return rec, unparsed


# ---------------------------------------------------------------------------
# 2. payee_setup (HTML)
# ---------------------------------------------------------------------------


def parse_payee_setup_html(html_text: str) -> tuple[PayeeSetup, list[str]]:
    """Parse a `payee_setup` HTML document."""
    root = parse_html_tree(html_text)
    kv = extract_kv_pairs(root)
    _mark_common_letterhead(root)
    unparsed: list[str] = []
    _check_extra_kv(
        kv,
        {
            "account",
            "payee name as keyed",
            "address as keyed",
            "set up from",
            "first paid on",
            "first payment",
            "account entered on that payment by",
        },
        unparsed,
    )
    unparsed.extend(collect_unparsed_fragments(root))

    rec = PayeeSetup(
        account=parse_account(_kv_first(kv, "account")),
        payee_name=_kv_first(kv, "payee name as keyed"),
        address=_kv_first(kv, "address as keyed"),
        set_up_from=_kv_first(kv, "set up from"),
        first_paid_on=parse_date(_kv_first(kv, "first paid on")),
        first_payment=_kv_first(kv, "first payment"),
        entered_by=parse_person(_kv_first(kv, "account entered on that payment by")),
    )
    return rec, unparsed


# ---------------------------------------------------------------------------
# 3. account_holder (HTML)
# ---------------------------------------------------------------------------


def parse_account_holder_html(html_text: str) -> tuple[AccountHolder, list[str]]:
    """Parse an `account_holder` ('Bank details on file') HTML document."""
    root = parse_html_tree(html_text)
    kv = extract_kv_pairs(root)
    _mark_common_letterhead(root)
    unparsed: list[str] = []
    _check_extra_kv(kv, {"account", "account holder", "holder address", "bank"}, unparsed)
    unparsed.extend(collect_unparsed_fragments(root))

    holder_name = _kv_first(kv, "account holder")
    # Distinguish individual names vs corporate entities conservatively (no guessing)
    corp_suffixes = ("llc", "inc", "corp", "co", "ltd", "llp", "lp", "plc", "gmbh", "bank", "trust", "counsel", "studio", "agency", "planning", "surveyors", "leasing", "translations")
    holder_person = None
    if holder_name:
        tokens = [t.strip(".,").lower() for t in holder_name.split()]
        if len(tokens) >= 2 and not any(tok in corp_suffixes for tok in tokens):
            holder_person = parse_person(holder_name)

    rec = AccountHolder(
        account=parse_account(_kv_first(kv, "account")),
        holder_name=holder_name,
        holder_person=holder_person,
        holder_address=_kv_first(kv, "holder address"),
        bank=_kv_first(kv, "bank"),
    )
    return rec, unparsed


# ---------------------------------------------------------------------------
# 4. registry_extract (HTML & PDF)
# ---------------------------------------------------------------------------


def parse_registry_extract_html(html_text: str) -> tuple[RegistryExtract, list[str]]:
    """Parse a `registry_extract` HTML document across all layout themes."""
    root = parse_html_tree(html_text)
    registrar: str | None = None
    reg_no: str | None = None

    for rn in root.find_all(cls="rname"):
        registrar = optional_str(rn.text())
        rn.mark_consumed()

    # Certificate seal block at the bottom repeats registrar name, reg number, and microtext watermark.
    for cert in root.find_all(cls="cert"):
        if not registrar:
            cnames = cert.find_all(cls="cert-name")
            if cnames:
                registrar = optional_str(cnames[0].text())
        if not reg_no:
            m = _REG_NO_RE.search(cert.text())
            if m:
                reg_no = m.group(1).upper()
        cert.mark_consumed()

    # Registration number can appear in `.code`, `.ref`, or `.refbox` (`table.kv`)
    for cls in ("code", "ref"):
        for node in root.find_all(cls=cls):
            if node.consumed:
                continue
            m = _REG_NO_RE.search(node.text())
            if m:
                reg_no = m.group(1).upper()
                node.mark_consumed()

    # Strip numeric cell index spans (`<span class="n">01</span>`) inside `.boxgrid .cell`
    for n_span in root.find_all(tag="span", cls="n"):
        n_span.mark_consumed()

    kv = extract_kv_pairs(root)
    tables = extract_tables(root)
    _mark_common_letterhead(root)
    for hdr in root.find_all(tag="header"):
        if not any(not c.consumed for c in hdr.iter_elements() if isinstance(c, HtmlNode) and c.text()):
            hdr.mark_consumed()

    unparsed: list[str] = []
    _check_extra_kv(
        kv,
        {
            "registration number",
            "entity",
            "legal form",
            "jurisdiction",
            "incorporated on",
            "status",
            "registered address",
        },
        unparsed,
    )
    if not reg_no:
        reg_no = _kv_first(kv, "registration number")

    owners: list[RegistryOwner] = []
    officers: list[RegistryOfficer] = []
    for tbl in tables:
        hdrs = set(tbl.headers)
        if {"name", "holding"}.issubset(hdrs):
            for row in tbl.rows:
                person = parse_person(row.get("name"))
                if not person:
                    continue
                holding = optional_str(row.get("holding"))
                owners.append(
                    RegistryOwner(
                        name=person,
                        holding=holding,
                        holding_percent=_parse_percent(holding),
                        since=parse_date(row.get("since")),
                    )
                )
        elif {"name", "role"}.issubset(hdrs):
            for row in tbl.rows:
                person = parse_person(row.get("name"))
                if not person:
                    continue
                officers.append(
                    RegistryOfficer(
                        name=person,
                        role=optional_str(row.get("role")),
                        appointed_on=parse_date(row.get("appointed on")),
                    )
                )
        else:
            unparsed.append(f"Unexpected registry_extract table '{tbl.heading}': {tbl.headers}")

    unparsed.extend(collect_unparsed_fragments(root))
    rec = RegistryExtract(
        registrar=registrar,
        registration_number=reg_no,
        entity=_kv_first(kv, "entity"),
        legal_form=_kv_first(kv, "legal form"),
        jurisdiction=_kv_first(kv, "jurisdiction"),
        incorporated_on=parse_date(_kv_first(kv, "incorporated on")),
        status=_kv_first(kv, "status"),
        registered_address=_kv_first(kv, "registered address"),
        owners=tuple(owners),
        officers=tuple(officers),
    )
    return rec, unparsed


def parse_registry_extract_pdf(pdf_text: str) -> tuple[RegistryExtract, list[str]]:
    """Parse a text-layer `registry_extract` PDF extracted via `pypdf`."""
    lines = [clean_text(ln) for ln in pdf_text.splitlines() if clean_text(ln)]
    consumed: set[int] = set()
    unparsed: list[str] = []

    registrar: str | None = None
    reg_no: str | None = None
    fields: dict[str, str] = {}
    owners: list[RegistryOwner] = []
    officers: list[RegistryOfficer] = []

    key_patterns: list[tuple[str, re.Pattern[str]]] = [
        ("entity", re.compile(r"^ENTITY\s+(.+)$", re.IGNORECASE)),
        ("legal_form", re.compile(r"^LEGAL\s+FORM\s+(.+)$", re.IGNORECASE)),
        ("jurisdiction", re.compile(r"^JURISDICTION\s+(.+)$", re.IGNORECASE)),
        ("incorporated_on", re.compile(r"^INCORPORATED\s+ON\s+(.+)$", re.IGNORECASE)),
        ("status", re.compile(r"^STATUS\s+(.+)$", re.IGNORECASE)),
        ("registered_address", re.compile(r"^REGISTERED\s+ADDRESS\s+(.+)$", re.IGNORECASE)),
    ]
    owner_row_re = re.compile(r"^(.+?)\s+(\d+(?:\.\d+)?\s*(?:percent|%))\s+(.+)$", re.IGNORECASE)
    officer_row_re = re.compile(
        r"^(.+?)\s+(director|manager|officer|president|secretary|treasurer|partner|member|ceo|cfo)\s+(.+)$",
        re.IGNORECASE,
    )

    section: str | None = None
    for idx, line in enumerate(lines):
        low = line.lower()
        if _PDF_FOOTER_RE.match(line):
            consumed.add(idx)
            continue
        # Watermark repeat lines like "REGISTRAR OF COMPANIES, STATE OF MERROW · REGISTRAR..."
        if "registrar of companies" in low:
            if registrar is None and "·" not in line:
                registrar = line
            consumed.add(idx)
            continue
        if low.startswith("company registry extract"):
            m_reg = _REG_NO_RE.search(line)
            if m_reg and not reg_no:
                reg_no = m_reg.group(1).upper()
            consumed.add(idx)
            continue
        if low.startswith("registration number"):
            m_reg = _REG_NO_RE.search(line)
            if m_reg and not reg_no:
                reg_no = m_reg.group(1).upper()
            consumed.add(idx)
            continue

        matched_kv = False
        for fname, pat in key_patterns:
            m = pat.match(line)
            if m:
                fields[fname] = m.group(1).strip()
                consumed.add(idx)
                matched_kv = True
                break
        if matched_kv:
            continue

        if low in {"shareholders", "members", "partners"}:
            section = "owners"
            consumed.add(idx)
            continue
        if low in {"directors and officers", "managers and officers", "officers"}:
            section = "officers"
            consumed.add(idx)
            continue
        if low in {"name holding since", "name role appointed on"}:
            consumed.add(idx)
            continue

        if section == "owners":
            if low.startswith("none recorded"):
                consumed.add(idx)
                continue
            m_own = owner_row_re.match(line)
            if m_own:
                person = parse_person(m_own.group(1))
                if person:
                    holding = m_own.group(2).strip()
                    owners.append(
                        RegistryOwner(
                            name=person,
                            holding=holding,
                            holding_percent=_parse_percent(holding),
                            since=parse_date(m_own.group(3)),
                        )
                    )
                    consumed.add(idx)
                    continue
        elif section == "officers":
            if low.startswith("none recorded"):
                consumed.add(idx)
                continue
            m_off = officer_row_re.match(line)
            if m_off:
                person = parse_person(m_off.group(1))
                if person:
                    officers.append(
                        RegistryOfficer(
                            name=person,
                            role=m_off.group(2).strip().lower(),
                            appointed_on=parse_date(m_off.group(3)),
                        )
                    )
                    consumed.add(idx)
                    continue

    for idx, line in enumerate(lines):
        if idx not in consumed:
            unparsed.append(line)

    rec = RegistryExtract(
        registrar=registrar,
        registration_number=reg_no,
        entity=optional_str(fields.get("entity")),
        legal_form=optional_str(fields.get("legal_form")),
        jurisdiction=optional_str(fields.get("jurisdiction")),
        incorporated_on=parse_date(fields.get("incorporated_on")),
        status=optional_str(fields.get("status")),
        registered_address=optional_str(fields.get("registered_address")),
        owners=tuple(owners),
        officers=tuple(officers),
    )
    return rec, unparsed


# ---------------------------------------------------------------------------
# 5. approval_record (HTML)
# ---------------------------------------------------------------------------


def parse_approval_record_html(html_text: str) -> tuple[ApprovalRecord, list[str]]:
    """Parse an `approval_record` HTML document."""
    root = parse_html_tree(html_text)
    kv = extract_kv_pairs(root)
    tables = extract_tables(root)
    _mark_common_letterhead(root)
    unparsed: list[str] = []
    _check_extra_kv(kv, {"journal entry", "decided on", "approved by"}, unparsed)

    items_shown: list[str] = []
    for tbl in tables:
        if "shown to the approver" in set(tbl.headers):
            for row in tbl.rows:
                val = optional_str(row.get("shown to the approver"))
                if val:
                    items_shown.append(val)
        else:
            unparsed.append(f"Unexpected approval_record table: {tbl.headers}")

    unparsed.extend(collect_unparsed_fragments(root))
    rec = ApprovalRecord(
        journal_entry=_kv_first(kv, "journal entry"),
        decided_on=parse_date(_kv_first(kv, "decided on")),
        approved_by=parse_person(_kv_first(kv, "approved by")),
        items_shown=tuple(items_shown),
    )
    return rec, unparsed


# ---------------------------------------------------------------------------
# 6. claim_form (HTML)
# ---------------------------------------------------------------------------


def parse_claim_form_html(html_text: str) -> tuple[ClaimForm, list[str]]:
    """Parse an expense `claim_form` HTML document."""
    root = parse_html_tree(html_text)
    for from_div in root.find_all(cls="from"):
        from_div.mark_consumed()
    kv = extract_kv_pairs(root, include_totals=True)
    tables = extract_tables(root)
    _mark_common_letterhead(root)
    unparsed: list[str] = []
    _check_extra_kv(
        kv,
        {
            "claim",
            "submitted on",
            "claimant",
            "employee number",
            "person id",
            "department",
            "approved by",
            "reimbursed on",
            "reimbursed to account",
            "later adjustments",
            "total claimed",
        },
        unparsed,
    )

    lines: list[ClaimLine] = []
    total_claimed_val: str | None = _kv_first(kv, "total claimed")
    for tbl in tables:
        if {"category", "merchant", "claimed"}.issubset(set(tbl.headers)):
            for row in tbl.rows:
                first_col = clean_text(row.get("line") or "").lower()
                if first_col.startswith("total"):
                    if not total_claimed_val:
                        total_claimed_val = optional_str(row.get("claimed"))
                    continue
                if all(is_empty_marker(v) for v in row.values()):
                    continue
                lines.append(
                    ClaimLine(
                        line_no=parse_int(row.get("line")),
                        category=optional_str(row.get("category")),
                        merchant=optional_str(row.get("merchant")),
                        expense_date=parse_date(row.get("expense date")),
                        claimed=parse_decimal(row.get("claimed")),
                        note=optional_str(row.get("note")),
                    )
                )
        else:
            unparsed.append(f"Unexpected claim_form table: {tbl.headers}")

    currency, total_claimed = parse_currency_and_decimal(total_claimed_val)
    claimant = parse_person(
        _kv_first(kv, "claimant"),
        person_id=_kv_first(kv, "person id"),
        employee_id=_kv_first(kv, "employee number"),
    )
    unparsed.extend(collect_unparsed_fragments(root))

    rec = ClaimForm(
        claim_id=_kv_first(kv, "claim"),
        submitted_on=parse_date(_kv_first(kv, "submitted on")),
        claimant=claimant,
        department=_kv_first(kv, "department"),
        approved_by=parse_person(_kv_first(kv, "approved by")),
        reimbursed_on=parse_date(_kv_first(kv, "reimbursed on")),
        reimbursed_to_account=parse_account(_kv_first(kv, "reimbursed to account")),
        later_adjustments=_kv_first(kv, "later adjustments"),
        lines=tuple(lines),
        total_claimed=total_claimed,
        currency=currency,
    )
    return rec, unparsed


# ---------------------------------------------------------------------------
# 7. personnel_file (HTML)
# ---------------------------------------------------------------------------


def parse_personnel_file_html(html_text: str) -> tuple[PersonnelFile, list[str]]:
    """Parse a `personnel_file` HTML document including household contacts and HR actions."""
    root = parse_html_tree(html_text)
    emp_no: str | None = None
    for ref_div in root.find_all(cls="ref"):
        m = _EMP_NO_RE.search(ref_div.text())
        if m:
            emp_no = m.group(1).strip()
            ref_div.mark_consumed()
    for hdr in root.find_all(tag="header"):
        hdr.mark_consumed()

    kv = extract_kv_pairs(root)
    tables = extract_tables(root)
    _mark_common_letterhead(root)
    unparsed: list[str] = []
    _check_extra_kv(
        kv,
        {
            "employee",
            "person id",
            "title",
            "department",
            "role",
            "site",
            "manager",
            "hire date",
            "leave date",
            "approval limit",
            "home address",
            "payroll account",
            "expense reimbursement account",
            "monthly gross pay",
        },
        unparsed,
    )

    contacts: list[HouseholdContact] = []
    hr_actions: list[HrAction] = []
    for tbl in tables:
        hdrs = set(tbl.headers)
        if {"contact", "relationship"}.issubset(hdrs):
            for row in tbl.rows:
                person = parse_person(row.get("contact"))
                if not person:
                    continue
                contacts.append(
                    HouseholdContact(
                        contact=person,
                        relationship=optional_str(row.get("relationship")),
                        address=optional_str(row.get("address")),
                    )
                )
        elif "hr action" in hdrs:
            for row in tbl.rows:
                act = optional_str(row.get("hr action"))
                if not act:
                    continue
                hr_actions.append(
                    HrAction(
                        action=act,
                        effective_on=parse_date(row.get("effective on")),
                        amount=parse_decimal(row.get("amount")),
                        approved_by=parse_person(row.get("approved by")),
                        reference=optional_str(row.get("reference")),
                    )
                )
        else:
            unparsed.append(f"Unexpected personnel_file table '{tbl.heading}': {tbl.headers}")

    employee = parse_person(
        _kv_first(kv, "employee"),
        person_id=_kv_first(kv, "person id"),
        employee_id=emp_no,
    )
    unparsed.extend(collect_unparsed_fragments(root))
    rec = PersonnelFile(
        employee=employee,
        title=_kv_first(kv, "title"),
        department=_kv_first(kv, "department"),
        role=_kv_first(kv, "role"),
        site=_kv_first(kv, "site"),
        manager=parse_person(_kv_first(kv, "manager")),
        hire_date=parse_date(_kv_first(kv, "hire date")),
        leave_date=parse_date(_kv_first(kv, "leave date")),
        approval_limit=parse_decimal(_kv_first(kv, "approval limit")),
        home_address=_kv_first(kv, "home address"),
        payroll_account=parse_account(_kv_first(kv, "payroll account")),
        expense_reimbursement_account=parse_account(_kv_first(kv, "expense reimbursement account")),
        monthly_gross_pay=parse_decimal(_kv_first(kv, "monthly gross pay")),
        contacts=tuple(contacts),
        hr_actions=tuple(hr_actions),
    )
    return rec, unparsed


# ---------------------------------------------------------------------------
# 8. expense_receipt (HTML & PDF)
# ---------------------------------------------------------------------------


def parse_expense_receipt_html(html_text: str) -> tuple[ExpenseReceipt, list[str]]:
    """Parse an `expense_receipt` HTML slip."""
    root = parse_html_tree(html_text)
    unparsed: list[str] = []

    merchant_name: str | None = None
    merchant_addr_parts: list[str] = []
    for c_div in root.find_all(cls="c"):
        if c_div.has_class("ttl"):
            c_div.mark_consumed()
            continue
        name_nodes = c_div.find_all(cls="name")
        if name_nodes:
            merchant_name = optional_str(name_nodes[0].text())
            name_nodes[0].mark_consumed()
            for child in c_div.children:
                if isinstance(child, HtmlNode) and not child.consumed:
                    t = optional_str(child.text())
                    if t:
                        merchant_addr_parts.append(t)
                    child.mark_consumed()
            c_div.mark_consumed()

    receipt_no: str | None = None
    receipt_date = None
    paid_by: str | None = None
    lines: list[ReceiptLine] = []
    tax = None
    total = None
    currency: str | None = None

    for tbl in root.find_all(tag="table"):
        if tbl.consumed:
            continue
        for tr in tbl.find_all(tag="tr"):
            tds = [c for c in tr.children if isinstance(c, HtmlNode) and c.tag == "td"]
            if len(tds) != 2:
                continue
            left = clean_text(tds[0].text())
            right = clean_text(tds[1].text())
            low = left.lower().rstrip(".")
            if low in {"receipt no", "receipt number"}:
                receipt_no = optional_str(right)
            elif low == "date":
                receipt_date = parse_date(right)
            elif low in {"paid by", "payment method"}:
                paid_by = optional_str(right)
            elif tr.has_class("grand") or low == "total":
                currency, total = parse_currency_and_decimal(right)
            elif tr.has_class("tot") and low == "tax":
                _, tax = parse_currency_and_decimal(right)
            else:
                _, amt = parse_currency_and_decimal(right)
                lines.append(ReceiptLine(description=left, amount=amt))
            tr.mark_consumed()
        tbl.mark_consumed()

    unparsed.extend(collect_unparsed_fragments(root))
    rec = ExpenseReceipt(
        merchant_name=merchant_name,
        merchant_address="; ".join(merchant_addr_parts) if merchant_addr_parts else None,
        receipt_no=receipt_no,
        receipt_date=receipt_date,
        paid_by=paid_by,
        lines=tuple(lines),
        tax=tax,
        total=total,
        currency=currency,
    )
    return rec, unparsed


def parse_expense_receipt_pdf(pdf_text: str) -> tuple[ExpenseReceipt, list[str]]:
    """Parse a text-layer `expense_receipt` PDF extracted via `pypdf`."""
    lines_raw = [clean_text(ln) for ln in pdf_text.splitlines() if clean_text(ln)]
    consumed: set[int] = set()
    unparsed: list[str] = []

    receipt_no: str | None = None
    receipt_date = None
    paid_by: str | None = None
    tax = None
    total = None
    currency: str | None = None
    item_lines: list[ReceiptLine] = []
    merchant_name = lines_raw[0] if lines_raw else None
    if lines_raw:
        consumed.add(0)

    for idx, line in enumerate(lines_raw):
        if idx in consumed:
            continue
        if _PDF_FOOTER_RE.match(line) or line.lower() == "receipt":
            consumed.add(idx)
            continue
        m_no = re.match(r"^Receipt\s+No\.?\s+(.+)$", line, re.IGNORECASE)
        if m_no:
            receipt_no = optional_str(m_no.group(1))
            consumed.add(idx)
            continue
        m_dt = re.match(r"^Date\s+(.+)$", line, re.IGNORECASE)
        if m_dt:
            receipt_date = parse_date(m_dt.group(1))
            consumed.add(idx)
            continue
        m_pb = re.match(r"^Paid\s+by\s+(.+)$", line, re.IGNORECASE)
        if m_pb:
            paid_by = optional_str(m_pb.group(1))
            consumed.add(idx)
            continue
        m_tax = re.match(r"^Tax\s+(.+)$", line, re.IGNORECASE)
        if m_tax:
            _, tax = parse_currency_and_decimal(m_tax.group(1))
            consumed.add(idx)
            continue
        m_tot = re.match(r"^Total\s+(.+)$", line, re.IGNORECASE)
        if m_tot:
            currency, total = parse_currency_and_decimal(m_tot.group(1))
            consumed.add(idx)
            continue
        m_item = re.match(r"^(.+?)\s+([0-9][0-9,]*(?:\.[0-9]{2}))$", line)
        if m_item:
            item_lines.append(ReceiptLine(description=m_item.group(1).strip(), amount=parse_decimal(m_item.group(2))))
            consumed.add(idx)
            continue

    for idx, line in enumerate(lines_raw):
        if idx not in consumed:
            unparsed.append(line)

    rec = ExpenseReceipt(
        merchant_name=merchant_name,
        merchant_address=None,
        receipt_no=receipt_no,
        receipt_date=receipt_date,
        paid_by=paid_by,
        lines=tuple(item_lines),
        tax=tax,
        total=total,
        currency=currency,
    )
    return rec, unparsed


# ---------------------------------------------------------------------------
# 9 & 10. contract_file & supplier_contract_file (HTML & PDF)
# ---------------------------------------------------------------------------


def parse_contract_file_html(
    html_text: str,
    *,
    party_kind: Literal["customer", "supplier"],
) -> tuple[ContractFile, list[str]]:
    """Parse a customer `contract_file` or `supplier_contract_file` HTML document."""
    root = parse_html_tree(html_text)
    unparsed: list[str] = []

    party_id: str | None = None
    for num in root.find_all(cls="num"):
        m = _PARTY_ID_RE.search(num.text())
        if m:
            party_id = m.group(1).strip().lower()
            num.mark_consumed()
    for hdr in root.find_all(tag="header"):
        hdr.mark_consumed()

    company_name: str | None = None
    counterparty_name: str | None = None
    for cols in root.find_all(cls="cols"):
        addrs = cols.find_all(cls="addr")
        names = [a.find_all(cls="a-name")[0].text() for a in addrs if a.find_all(cls="a-name")]
        if len(names) >= 1:
            company_name = optional_str(names[0])
        if len(names) >= 2:
            counterparty_name = optional_str(names[1])
        cols.mark_consumed()

    tables = extract_tables(root)
    contracts: list[ContractSummary] = []
    for tbl in tables:
        if "reference" in set(tbl.headers):
            for row in tbl.rows:
                ref = optional_str(row.get("reference"))
                if not ref:
                    continue
                contracts.append(
                    ContractSummary(
                        reference=ref,
                        contract_type=optional_str(row.get("contract type")),
                        signed_on=parse_date(row.get("signed on")),
                        term_start=parse_date(row.get("term start")),
                        term_end=parse_date(row.get("term end")),
                        contract_value=parse_decimal(row.get("contract value")),
                    )
                )
        else:
            unparsed.append(f"Unexpected contract_file table: {tbl.headers}")

    clause_blocks: list[ContractClauseBlock] = []
    for sec in root.find_all(tag="section"):
        h3s = sec.find_all(tag="h3")
        heading = h3s[0].text() if h3s else ""
        sec_kv = extract_kv_pairs(sec)
        clauses: dict[str, str] = {}
        signers: dict[str, PersonRef] = {}
        for k, vals in sec_kv.items():
            val = optional_str(vals[0]) if vals else None
            if not val:
                continue
            if k.startswith("signed for "):
                signer = parse_person(val)
                if signer:
                    signers[k[len("signed for ") :].strip()] = signer
            else:
                clauses[k] = val
        if heading or clauses or signers:
            clause_blocks.append(ContractClauseBlock(heading=heading, clauses=clauses, signers=signers))
        sec.mark_consumed()

    _mark_common_letterhead(root)
    unparsed.extend(collect_unparsed_fragments(root))
    rec = ContractFile(
        party_kind=party_kind,
        party_id=party_id,
        company_name=company_name,
        counterparty_name=counterparty_name,
        contracts=tuple(contracts),
        clause_blocks=tuple(clause_blocks),
    )
    return rec, unparsed


def parse_contract_file_pdf(
    pdf_text: str,
    *,
    party_kind: Literal["customer", "supplier"],
) -> tuple[ContractFile, list[str]]:
    """Parse a text-layer customer or supplier contract file PDF extracted via `pypdf`."""
    lines = [clean_text(ln) for ln in pdf_text.splitlines() if clean_text(ln)]
    consumed: set[int] = set()
    unparsed: list[str] = []

    party_id: str | None = None
    company_name: str | None = None
    counterparty_name: str | None = None
    contracts: list[ContractSummary] = []
    clause_blocks: list[ContractClauseBlock] = []

    row_re = re.compile(
        r"^([A-Z]{2}-\d+)\s+(\S+)\s+(\d{4}-\d{2}-\d{2})\s+(\d{4}-\d{2}-\d{2})\s+(\d{4}-\d{2}-\d{2})\s+([0-9,]+\.\d{2})$"
    )
    clause_heading_re = re.compile(r"^([A-Z]{2}-\d+)\s*-\s*(.+)$")
    signed_for_re = re.compile(r"^Signed\s+for\s+(.+?)\s+([A-Z][a-z]+(?:\s+[A-Z]\.?)?\s+[A-Z][a-zA-Z\-']+)$")

    cur_heading: str | None = None
    cur_clauses: dict[str, str] = {}
    cur_signers: dict[str, PersonRef] = {}

    def _flush_block() -> None:
        nonlocal cur_heading, cur_clauses, cur_signers
        if cur_heading or cur_clauses or cur_signers:
            clause_blocks.append(
                ContractClauseBlock(heading=cur_heading or "", clauses=dict(cur_clauses), signers=dict(cur_signers))
            )
        cur_heading = None
        cur_clauses = {}
        cur_signers = {}

    header_end_idx = 0
    for idx, line in enumerate(lines):
        low = line.lower()
        if _PDF_FOOTER_RE.match(line):
            consumed.add(idx)
            continue
        m_pid = _PARTY_ID_RE.search(line)
        if m_pid:
            party_id = m_pid.group(1).strip().lower()
            # First portion before "Party ID" is company name
            prefix = line[: m_pid.start()].strip()
            if prefix:
                company_name = prefix
            consumed.add(idx)
            continue
        if low in {"customer contract file", "supplier contract file"}:
            consumed.add(idx)
            header_end_idx = idx
            continue
        if low.startswith("reference contract type signed on"):
            # Lines between header_end_idx and idx hold company addr + counterparty name
            between = [i for i in range(header_end_idx + 1, idx) if i not in consumed]
            if between:
                counterparty_name = lines[between[-1]]
                for bi in between:
                    consumed.add(bi)
            consumed.add(idx)
            continue
        if low.startswith("none recorded"):
            consumed.add(idx)
            continue
        m_row = row_re.match(line)
        if m_row:
            contracts.append(
                ContractSummary(
                    reference=m_row.group(1),
                    contract_type=m_row.group(2),
                    signed_on=parse_date(m_row.group(3)),
                    term_start=parse_date(m_row.group(4)),
                    term_end=parse_date(m_row.group(5)),
                    contract_value=parse_decimal(m_row.group(6)),
                )
            )
            consumed.add(idx)
            continue
        m_ch = clause_heading_re.match(line)
        if m_ch:
            _flush_block()
            cur_heading = line
            consumed.add(idx)
            continue
        if low.startswith("signed for "):
            # Match known company/counterparty name prefix first so multi-word company names stay intact
            rest = line[len("Signed for ") :]
            matched_party = None
            for cand in (company_name, counterparty_name):
                if cand and rest.lower().startswith(cand.lower()):
                    signer_str = rest[len(cand) :].strip()
                    signer = parse_person(signer_str)
                    if signer:
                        cur_signers[cand.lower()] = signer
                        matched_party = cand
                        break
            if not matched_party:
                m_sf = signed_for_re.match(line)
                if m_sf:
                    signer = parse_person(m_sf.group(2))
                    if signer:
                        cur_signers[m_sf.group(1).strip().lower()] = signer
                        matched_party = m_sf.group(1)
            if matched_party:
                consumed.add(idx)
                continue
        if cur_heading is not None:
            for key in ("billing", "delivery", "title", "cancellation", "pricing", "ordering", "payment", "termination"):
                if low.startswith(key + " "):
                    cur_clauses[key] = line[len(key) :].strip()
                    consumed.add(idx)
                    break

    _flush_block()
    for idx, line in enumerate(lines):
        if idx not in consumed:
            unparsed.append(line)

    rec = ContractFile(
        party_kind=party_kind,
        party_id=party_id,
        company_name=company_name,
        counterparty_name=counterparty_name,
        contracts=tuple(contracts),
        clause_blocks=tuple(clause_blocks),
    )
    return rec, unparsed
