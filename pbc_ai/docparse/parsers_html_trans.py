"""Exact deterministic parsers for transactional AP/AR, wire, payment, and inventory PBC documents.

Overview:
    Parses `wire_instruction` (HTML & PDF), `ap_voucher`, `goods_receipt`,
    `payment_confirmation` (HTML & PDF), `payment_instruction`,
    `purchase_order` (HTML & PDF), `supplier_invoice` (HTML & PDF),
    `customer_invoice` (HTML & PDF), `sales_order`, plus singletons
    `asset_record`, `credit_note`, and `stock_count_sheet`.

Use Cases:
    - Extracting exact requester, approver, goods acceptor, manual bank-entry
      actor, duplicate-check override actor, and payment beneficiary accounts
      across all AP, wire, and revenue cycles.
    - Handling all HTML visual themes and text-layer PDF mirrors consistently
      while reporting any unrecognized text in `unparsed_fragments`.
"""

from __future__ import annotations

import re

from .html_utils import (
    HtmlNode,
    collect_unparsed_fragments,
    extract_kv_pairs,
    extract_parties,
    extract_tables,
    parse_html_tree,
)
from .types import (
    ApVoucher,
    AssetItemRow,
    AssetRecord,
    CreditNote,
    CustomerInvoice,
    GoodsItemLine,
    GoodsReceipt,
    LaterAdjustment,
    OrderLineItem,
    PaymentConfirmation,
    PaymentInstruction,
    PurchaseOrder,
    ReceiptLine,
    SalesOrder,
    StockCountLine,
    StockCountSheet,
    StoresLogEntry,
    SupplierInvoice,
    WireInstruction,
    clean_text,
    is_empty_marker,
    optional_str,
    parse_account,
    parse_currency_and_decimal,
    parse_date,
    parse_decimal,
    parse_entity_with_id,
    parse_int,
    parse_person,
)

_REG_NO_RE = re.compile(r"\b(REG-[A-Za-z0-9\-]+)\b", re.IGNORECASE)
_PDF_FOOTER_RE = re.compile(r"^Synthetic challenge record(?:\s+Page\s+\d+\s+of\s+\d+)?$", re.IGNORECASE)
_LINE_ITEM_PDF_RE = re.compile(
    r"^([A-Z0-9][A-Z0-9\-]*)\s+(.+?)\s+(\d+(?:\.\d+)?\s+\S+)\s+([0-9][0-9,]*\.\d{2})\s+([0-9][0-9,]*\.\d{2})$"
)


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


def _mark_common_letterhead(root: HtmlNode) -> None:
    """Mark standard letterhead tags (`h1`, `.hd`, `.legal`, `.co`, `.run`) consumed."""
    for n in root.find_all(tag="h1"):
        n.mark_consumed()
    for cls in ("hd", "legal", "co", "run", "from"):
        for n in root.find_all(cls=cls):
            if not n.find_all(cls="ref") and not n.find_all(cls="num"):
                n.mark_consumed()


def _check_extra_kv(kv: dict[str, list[str]], known: set[str], unparsed: list[str]) -> None:
    """Record unexpected key-value fields in `unparsed`."""
    for k, vals in kv.items():
        if k not in known:
            unparsed.append(f"Unknown field '{k}': {', '.join(vals)}")


def _extract_order_lines(tables: list, unparsed: list[str], doc_label: str) -> list[OrderLineItem]:
    """Parse standard `(Item, Description, Quantity, Unit price, Amount)` HTML tables."""
    items: list[OrderLineItem] = []
    for tbl in tables:
        hdrs = set(tbl.headers)
        if {"item", "description", "amount"}.issubset(hdrs):
            for row in tbl.rows:
                if all(is_empty_marker(v) for v in row.values()):
                    continue
                items.append(
                    OrderLineItem(
                        item=optional_str(row.get("item")),
                        description=optional_str(row.get("description")),
                        quantity=optional_str(row.get("quantity")),
                        unit_price=parse_decimal(row.get("unit price")),
                        amount=parse_decimal(row.get("amount")),
                    )
                )
        else:
            unparsed.append(f"Unexpected {doc_label} table: {tbl.headers}")
    return items


# ---------------------------------------------------------------------------
# 1. wire_instruction (HTML & PDF)
# ---------------------------------------------------------------------------


def parse_wire_instruction_html(html_text: str) -> tuple[WireInstruction, list[str]]:
    """Parse a `wire_instruction` HTML document."""
    root = parse_html_tree(html_text)
    unparsed: list[str] = []

    wire_ref: str | None = None
    value_date = None
    for under in root.find_all(cls="under"):
        txt = under.text()
        m_ref = re.search(r"Wire\s+reference\s+(\S+)", txt, re.IGNORECASE)
        m_dt = re.search(r"Value\s+date\s+(\S+)", txt, re.IGNORECASE)
        if m_ref:
            wire_ref = optional_str(m_ref.group(1))
        if m_dt:
            value_date = parse_date(m_dt.group(1))
        under.mark_consumed()

    for hdr in root.find_all(tag="header"):
        hdr.mark_consumed()

    parties = extract_parties(root)
    bank_to = "; ".join(parties["to"]) if "to" in parties else None

    kv = extract_kv_pairs(root)
    _mark_common_letterhead(root)
    _check_extra_kv(
        kv,
        {
            "amount",
            "journal entry",
            "voucher",
            "debit account",
            "beneficiary name",
            "beneficiary account",
            "beneficiary bank",
            "purpose",
            "prepared by",
            "approved by",
        },
        unparsed,
    )
    currency, amount = parse_currency_and_decimal(_kv_first(kv, "amount"))
    unparsed.extend(collect_unparsed_fragments(root))

    rec = WireInstruction(
        wire_reference=wire_ref,
        value_date=value_date,
        amount=amount,
        currency=currency,
        bank_to=bank_to,
        journal_entry=_kv_first(kv, "journal entry"),
        voucher=_kv_first(kv, "voucher"),
        debit_account=parse_account(_kv_first(kv, "debit account")),
        beneficiary_name=_kv_first(kv, "beneficiary name"),
        beneficiary_account=parse_account(_kv_first(kv, "beneficiary account")),
        beneficiary_bank=_kv_first(kv, "beneficiary bank"),
        purpose=_kv_first(kv, "purpose"),
        prepared_by=parse_person(_kv_first(kv, "prepared by")),
        approved_by=parse_person(_kv_first(kv, "approved by")),
    )
    return rec, unparsed


def parse_wire_instruction_pdf(pdf_text: str) -> tuple[WireInstruction, list[str]]:
    """Parse a text-layer `wire_instruction` PDF extracted via `pypdf`."""
    lines = [clean_text(ln) for ln in pdf_text.splitlines() if clean_text(ln)]
    consumed: set[int] = set()
    unparsed: list[str] = []

    wire_ref: str | None = None
    value_date = None
    amount = None
    currency: str | None = None
    bank_to: str | None = None
    fields: dict[str, str] = {}

    kv_prefixes = (
        ("journal_entry", "Journal entry "),
        ("voucher", "Voucher "),
        ("debit_account", "Debit account "),
        ("beneficiary_name", "Beneficiary name "),
        ("beneficiary_account", "Beneficiary account "),
        ("beneficiary_bank", "Beneficiary bank "),
        ("purpose", "Purpose "),
        ("prepared_by", "Prepared by "),
        ("approved_by", "Approved by "),
    )

    # Consume letterhead lines before "Wire transfer instruction"
    for idx, line in enumerate(lines):
        if line.lower() == "wire transfer instruction":
            for h in range(0, idx + 1):
                consumed.add(h)
            break

    idx = 0
    while idx < len(lines):
        line = lines[idx]
        if idx in consumed:
            idx += 1
            continue
        if _PDF_FOOTER_RE.match(line):
            consumed.add(idx)
            idx += 1
            continue
        if line.lower().startswith("wire reference"):
            m_ref = re.search(r"Wire\s+reference\s+(\S+)", line, re.IGNORECASE)
            m_dt = re.search(r"Value\s+date\s+(\S+)", line, re.IGNORECASE)
            if m_ref:
                wire_ref = optional_str(m_ref.group(1))
            if m_dt:
                value_date = parse_date(m_dt.group(1))
            consumed.add(idx)
            idx += 1
            continue
        if line.upper() == "AMOUNT" and idx + 1 < len(lines):
            currency, amount = parse_currency_and_decimal(lines[idx + 1])
            consumed.update({idx, idx + 1})
            idx += 2
            continue
        if line.upper() == "TO" and idx + 1 < len(lines):
            bank_to = optional_str(lines[idx + 1])
            consumed.update({idx, idx + 1})
            idx += 2
            continue
        matched = False
        for fname, pref in kv_prefixes:
            if line.lower().startswith(pref.lower()):
                val = line[len(pref) :].strip()
                consumed.add(idx)
                # Handle wrapped person ID "(p-00197)" on next line
                if idx + 1 < len(lines) and re.fullmatch(r"\(p-\d{4,6}\)", lines[idx + 1], re.IGNORECASE):
                    val = f"{val} {lines[idx + 1]}"
                    consumed.add(idx + 1)
                fields[fname] = val
                matched = True
                break
        if matched:
            idx += 1
            continue
        idx += 1

    for i, line in enumerate(lines):
        if i not in consumed:
            unparsed.append(line)

    rec = WireInstruction(
        wire_reference=wire_ref,
        value_date=value_date,
        amount=amount,
        currency=currency,
        bank_to=bank_to,
        journal_entry=optional_str(fields.get("journal_entry")),
        voucher=optional_str(fields.get("voucher")),
        debit_account=parse_account(fields.get("debit_account")),
        beneficiary_name=optional_str(fields.get("beneficiary_name")),
        beneficiary_account=parse_account(fields.get("beneficiary_account")),
        beneficiary_bank=optional_str(fields.get("beneficiary_bank")),
        purpose=optional_str(fields.get("purpose")),
        prepared_by=parse_person(fields.get("prepared_by")),
        approved_by=parse_person(fields.get("approved_by")),
    )
    return rec, unparsed


# ---------------------------------------------------------------------------
# 2. ap_voucher (HTML)
# ---------------------------------------------------------------------------


def parse_ap_voucher_html(html_text: str) -> tuple[ApVoucher, list[str]]:
    """Parse an `ap_voucher` HTML document."""
    root = parse_html_tree(html_text)
    kv = extract_kv_pairs(root)
    tables = extract_tables(root)
    _mark_common_letterhead(root)
    unparsed: list[str] = []
    _check_extra_kv(
        kv,
        {
            "journal entry",
            "invoice date",
            "supplier",
            "supplier invoice",
            "purchase order",
            "invoice amount",
            "duplicate check result",
            "duplicate check overridden by",
        },
        unparsed,
    )

    adjustments: list[LaterAdjustment] = []
    for tbl in tables:
        if "later adjustment" in set(tbl.headers):
            for row in tbl.rows:
                if all(is_empty_marker(v) for v in row.values()):
                    continue
                adjustments.append(
                    LaterAdjustment(
                        description=optional_str(row.get("later adjustment")),
                        journal_entry=optional_str(row.get("journal entry")),
                        posted_on=parse_date(row.get("posted on")),
                        amount=parse_decimal(row.get("amount")),
                    )
                )
        else:
            unparsed.append(f"Unexpected ap_voucher table: {tbl.headers}")

    supplier_name, supplier_id = parse_entity_with_id(_kv_first(kv, "supplier"))
    unparsed.extend(collect_unparsed_fragments(root))
    rec = ApVoucher(
        journal_entry=_kv_first(kv, "journal entry"),
        invoice_date=parse_date(_kv_first(kv, "invoice date")),
        supplier_name=supplier_name,
        supplier_id=supplier_id,
        supplier_invoice=_kv_first(kv, "supplier invoice"),
        purchase_order=_kv_first(kv, "purchase order"),
        invoice_amount=parse_decimal(_kv_first(kv, "invoice amount")),
        duplicate_check_result=_kv_first(kv, "duplicate check result"),
        duplicate_check_overridden_by=parse_person(_kv_first(kv, "duplicate check overridden by")),
        later_adjustments=tuple(adjustments),
    )
    return rec, unparsed


# ---------------------------------------------------------------------------
# 3. goods_receipt (HTML)
# ---------------------------------------------------------------------------


def parse_goods_receipt_html(html_text: str) -> tuple[GoodsReceipt, list[str]]:
    """Parse a `goods_receipt` HTML document."""
    root = parse_html_tree(html_text)
    # Mark company address div directly before h1 as consumed
    for idx, child in enumerate(root.children):
        if isinstance(child, HtmlNode) and child.tag == "h1":
            for prev in root.children[:idx]:
                if isinstance(prev, HtmlNode):
                    prev.mark_consumed()
            break

    kv = extract_kv_pairs(root)
    tables = extract_tables(root)
    _mark_common_letterhead(root)
    unparsed: list[str] = []
    _check_extra_kv(kv, {"purchase order", "accepted on", "supplier", "category", "accepted by"}, unparsed)

    stores_logs: list[StoresLogEntry] = []
    items_logged: list[GoodsItemLine] = []
    for tbl in tables:
        hdrs = set(tbl.headers)
        if "stores log entry" in hdrs:
            for row in tbl.rows:
                if all(is_empty_marker(v) for v in row.values()):
                    continue
                stores_logs.append(
                    StoresLogEntry(
                        entry_id=optional_str(row.get("stores log entry")),
                        logged_by=parse_person(row.get("logged by")),
                        bay=optional_str(row.get("bay")),
                        carrier=optional_str(row.get("carrier")),
                        site=optional_str(row.get("site")),
                    )
                )
        elif {"item", "description", "quantity"}.issubset(hdrs):
            for row in tbl.rows:
                if all(is_empty_marker(v) for v in row.values()):
                    continue
                items_logged.append(
                    GoodsItemLine(
                        item=optional_str(row.get("item")),
                        description=optional_str(row.get("description")),
                        quantity=optional_str(row.get("quantity")),
                    )
                )
        else:
            unparsed.append(f"Unexpected goods_receipt table: {tbl.headers}")

    unparsed.extend(collect_unparsed_fragments(root))
    rec = GoodsReceipt(
        purchase_order=_kv_first(kv, "purchase order"),
        accepted_on=parse_date(_kv_first(kv, "accepted on")),
        supplier_name=_kv_first(kv, "supplier"),
        category=_kv_first(kv, "category"),
        accepted_by=parse_person(_kv_first(kv, "accepted by")),
        stores_logs=tuple(stores_logs),
        items_logged=tuple(items_logged),
    )
    return rec, unparsed


# ---------------------------------------------------------------------------
# 4. payment_confirmation (HTML & PDF)
# ---------------------------------------------------------------------------


def parse_payment_confirmation_html(html_text: str) -> tuple[PaymentConfirmation, list[str]]:
    """Parse a `payment_confirmation` HTML document."""
    root = parse_html_tree(html_text)
    unparsed: list[str] = []

    bank_name: str | None = None
    for lk in root.find_all(cls="lk-name"):
        bank_name = optional_str(lk.text())
        lk.mark_consumed()
    for lku in root.find_all(cls="lockup"):
        lku.mark_consumed()

    amount_debited = None
    currency: str | None = None
    for big in root.find_all(cls="big"):
        currency, amount_debited = parse_currency_and_decimal(big.text())
        big.mark_consumed()
    for biglb in root.find_all(cls="biglb"):
        biglb.mark_consumed()

    kv = extract_kv_pairs(root)
    _mark_common_letterhead(root)
    _check_extra_kv(
        kv,
        {
            "reference",
            "value date",
            "account holder",
            "debited account",
            "beneficiary name",
            "beneficiary account",
            "beneficiary bank",
        },
        unparsed,
    )
    unparsed.extend(collect_unparsed_fragments(root))

    rec = PaymentConfirmation(
        bank_name=bank_name,
        amount_debited=amount_debited,
        currency=currency,
        reference=_kv_first(kv, "reference"),
        value_date=parse_date(_kv_first(kv, "value date")),
        account_holder=_kv_first(kv, "account holder"),
        debited_account=parse_account(_kv_first(kv, "debited account")),
        beneficiary_name=_kv_first(kv, "beneficiary name"),
        beneficiary_account=parse_account(_kv_first(kv, "beneficiary account")),
        beneficiary_bank=_kv_first(kv, "beneficiary bank"),
    )
    return rec, unparsed


def parse_payment_confirmation_pdf(pdf_text: str) -> tuple[PaymentConfirmation, list[str]]:
    """Parse a text-layer `payment_confirmation` PDF extracted via `pypdf`."""
    lines = [clean_text(ln) for ln in pdf_text.splitlines() if clean_text(ln)]
    consumed: set[int] = set()
    unparsed: list[str] = []

    bank_name: str | None = None
    amount_debited = None
    currency: str | None = None
    fields: dict[str, str] = {}

    if lines and "bank payment confirmation" not in lines[0].lower():
        bank_name = lines[0]
        consumed.add(0)

    kv_prefixes = (
        ("reference", "Reference "),
        ("value_date", "Value date "),
        ("account_holder", "Account holder "),
        ("debited_account", "Debited account "),
        ("beneficiary_name", "Beneficiary name "),
        ("beneficiary_account", "Beneficiary account "),
        ("beneficiary_bank", "Beneficiary bank "),
    )

    idx = 0
    while idx < len(lines):
        line = lines[idx]
        if idx in consumed:
            idx += 1
            continue
        low = line.lower()
        if _PDF_FOOTER_RE.match(line) or low == "bank payment confirmation":
            consumed.add(idx)
            idx += 1
            continue
        # Monogram initials line like "DC"
        if re.fullmatch(r"[A-Z]{2,3}", line):
            consumed.add(idx)
            idx += 1
            continue
        # "USD 12,426.79Amount debited" or "USD 12,426.79 Amount debited"
        m_amt = re.match(r"^((?:USD|EUR|GBP|\$)\s*[0-9,]+\.\d{2})\s*Amount\s+debited$", line, re.IGNORECASE)
        if m_amt:
            currency, amount_debited = parse_currency_and_decimal(m_amt.group(1))
            consumed.add(idx)
            idx += 1
            continue
        matched = False
        for fname, pref in kv_prefixes:
            if low.startswith(pref.lower()):
                val = line[len(pref) :].strip()
                consumed.add(idx)
                if fname == "account_holder":
                    # Consume subsequent address lines up to "Debited account"
                    addr_parts = [val]
                    j = idx + 1
                    while j < len(lines) and not lines[j].lower().startswith("debited account"):
                        addr_parts.append(lines[j])
                        consumed.add(j)
                        j += 1
                    val = "; ".join(addr_parts)
                fields[fname] = val
                matched = True
                break
        if matched:
            idx += 1
            continue
        idx += 1

    for i, line in enumerate(lines):
        if i not in consumed:
            unparsed.append(line)

    rec = PaymentConfirmation(
        bank_name=bank_name,
        amount_debited=amount_debited,
        currency=currency,
        reference=optional_str(fields.get("reference")),
        value_date=parse_date(fields.get("value_date")),
        account_holder=optional_str(fields.get("account_holder")),
        debited_account=parse_account(fields.get("debited_account")),
        beneficiary_name=optional_str(fields.get("beneficiary_name")),
        beneficiary_account=parse_account(fields.get("beneficiary_account")),
        beneficiary_bank=optional_str(fields.get("beneficiary_bank")),
    )
    return rec, unparsed


# ---------------------------------------------------------------------------
# 5. payment_instruction (HTML)
# ---------------------------------------------------------------------------


def parse_payment_instruction_html(html_text: str) -> tuple[PaymentInstruction, list[str]]:
    """Parse a `payment_instruction` ('Payment run instruction') HTML document."""
    root = parse_html_tree(html_text)
    kv = extract_kv_pairs(root)
    _mark_common_letterhead(root)
    unparsed: list[str] = []
    _check_extra_kv(
        kv,
        {
            "payment reference",
            "payment date",
            "journal entry",
            "payment run",
            "supplier",
            "supplier invoice",
            "purchase order",
            "beneficiary account",
            "beneficiary account keyed manually by",
            "amount",
        },
        unparsed,
    )
    supplier_name, supplier_id = parse_entity_with_id(_kv_first(kv, "supplier"))
    unparsed.extend(collect_unparsed_fragments(root))

    rec = PaymentInstruction(
        payment_reference=_kv_first(kv, "payment reference"),
        payment_date=parse_date(_kv_first(kv, "payment date")),
        journal_entry=_kv_first(kv, "journal entry"),
        payment_run=_kv_first(kv, "payment run"),
        supplier_name=supplier_name,
        supplier_id=supplier_id,
        supplier_invoice=_kv_first(kv, "supplier invoice"),
        purchase_order=_kv_first(kv, "purchase order"),
        beneficiary_account=parse_account(_kv_first(kv, "beneficiary account")),
        account_keyed_manually_by=parse_person(_kv_first(kv, "beneficiary account keyed manually by")),
        amount=parse_decimal(_kv_first(kv, "amount")),
    )
    return rec, unparsed


# ---------------------------------------------------------------------------
# 6. purchase_order (HTML & PDF)
# ---------------------------------------------------------------------------


def parse_purchase_order_html(html_text: str) -> tuple[PurchaseOrder, list[str]]:
    """Parse a `purchase_order` HTML document."""
    root = parse_html_tree(html_text)
    for f in root.find_all(cls="from"):
        f.mark_consumed()

    parties = extract_parties(root)
    sup_lines = parties.get("supplier", [])
    supplier_name = sup_lines[0] if sup_lines else None
    sup_reg = None
    for ln in sup_lines:
        m = _REG_NO_RE.search(ln)
        if m:
            sup_reg = m.group(1).upper()
            break
    ship_to = "; ".join(parties["ship to"]) if "ship to" in parties else None

    kv = extract_kv_pairs(root, include_totals=True)
    tables = extract_tables(root)
    _mark_common_letterhead(root)
    unparsed: list[str] = []
    _check_extra_kv(
        kv,
        {
            "no",
            "order date",
            "supplier id",
            "category",
            "requested by",
            "payment terms",
            "delivery terms",
            "order total",
        },
        unparsed,
    )
    items = _extract_order_lines(tables, unparsed, "purchase_order")
    currency, order_total = parse_currency_and_decimal(_kv_first(kv, "order total"))
    unparsed.extend(collect_unparsed_fragments(root))

    rec = PurchaseOrder(
        po_number=_kv_first(kv, "no"),
        order_date=parse_date(_kv_first(kv, "order date")),
        supplier_name=optional_str(supplier_name),
        supplier_id=_kv_first(kv, "supplier id"),
        supplier_registry_no=sup_reg,
        ship_to=optional_str(ship_to),
        category=_kv_first(kv, "category"),
        requested_by=parse_person(_kv_first(kv, "requested by")),
        payment_terms=_kv_first(kv, "payment terms"),
        delivery_terms=_kv_first(kv, "delivery terms"),
        lines=tuple(items),
        order_total=order_total,
        currency=currency,
    )
    return rec, unparsed


def parse_purchase_order_pdf(pdf_text: str) -> tuple[PurchaseOrder, list[str]]:
    """Parse a text-layer `purchase_order` PDF extracted via `pypdf`."""
    lines = [clean_text(ln) for ln in pdf_text.splitlines() if clean_text(ln)]
    consumed: set[int] = set()
    unparsed: list[str] = []

    po_number: str | None = None
    order_date = None
    supplier_lines: list[str] = []
    ship_lines: list[str] = []
    fields: dict[str, str] = {}
    items: list[OrderLineItem] = []
    order_total = None
    currency: str | None = None

    for idx, line in enumerate(lines):
        if line.lower() == "purchase order":
            for h in range(0, idx + 1):
                consumed.add(h)
            break

    section: str | None = None
    kv_prefixes = (
        ("supplier_id", "Supplier ID "),
        ("category", "Category "),
        ("requested_by", "Requested by "),
        ("payment_terms", "Payment terms "),
        ("delivery_terms", "Delivery terms "),
    )

    idx = 0
    while idx < len(lines):
        line = lines[idx]
        if idx in consumed:
            idx += 1
            continue
        low = line.lower()
        if _PDF_FOOTER_RE.match(line):
            consumed.add(idx)
            idx += 1
            continue
        if low.startswith("no. "):
            po_number = optional_str(line[4:])
            consumed.add(idx)
            idx += 1
            continue
        if low.startswith("order date "):
            order_date = parse_date(line[len("order date ") :])
            consumed.add(idx)
            idx += 1
            continue
        if line.upper() == "SUPPLIER":
            section = "supplier"
            consumed.add(idx)
            idx += 1
            continue
        if line.upper() == "SHIP TO":
            section = "ship_to"
            consumed.add(idx)
            idx += 1
            continue
        if low.startswith("item description quantity"):
            section = "items"
            consumed.add(idx)
            idx += 1
            continue
        if low.startswith("order total "):
            currency, order_total = parse_currency_and_decimal(line[len("order total ") :])
            consumed.add(idx)
            section = None
            idx += 1
            continue

        matched_kv = False
        for fname, pref in kv_prefixes:
            if low.startswith(pref.lower()):
                section = None
                val = line[len(pref) :].strip()
                consumed.add(idx)
                if idx + 1 < len(lines) and re.fullmatch(r"\(p-\d{4,6}\)", lines[idx + 1], re.IGNORECASE):
                    val = f"{val} {lines[idx + 1]}"
                    consumed.add(idx + 1)
                fields[fname] = val
                matched_kv = True
                break
        if matched_kv:
            idx += 1
            continue

        if section == "supplier":
            supplier_lines.append(line)
            consumed.add(idx)
        elif section == "ship_to":
            ship_lines.append(line)
            consumed.add(idx)
        elif section == "items":
            m_it = _LINE_ITEM_PDF_RE.match(line)
            if m_it:
                items.append(
                    OrderLineItem(
                        item=m_it.group(1),
                        description=m_it.group(2),
                        quantity=m_it.group(3),
                        unit_price=parse_decimal(m_it.group(4)),
                        amount=parse_decimal(m_it.group(5)),
                    )
                )
                consumed.add(idx)
        idx += 1

    # Reconstruct supplier name (first 1-2 lines before street address number) and REG number
    sup_reg = None
    sup_name_parts: list[str] = []
    for ln in supplier_lines:
        m_r = _REG_NO_RE.search(ln)
        if m_r:
            sup_reg = m_r.group(1).upper()
        if not sup_name_parts or (not re.match(r"^\d+\s", ln) and not m_r and len(sup_name_parts) < 2 and not any(ch.isdigit() for ch in ln)):
            if not re.match(r"^\d+\s", ln) and not m_r:
                # Only treat first line or wrapped company line (before street address) as name
                if len(sup_name_parts) == 0 or (len(supplier_lines) > 3 and len(sup_name_parts) == 1):
                    sup_name_parts.append(ln)

    for i, line in enumerate(lines):
        if i not in consumed:
            unparsed.append(line)

    rec = PurchaseOrder(
        po_number=po_number,
        order_date=order_date,
        supplier_name=" ".join(sup_name_parts) if sup_name_parts else None,
        supplier_id=optional_str(fields.get("supplier_id")),
        supplier_registry_no=sup_reg,
        ship_to="; ".join(ship_lines) if ship_lines else None,
        category=optional_str(fields.get("category")),
        requested_by=parse_person(fields.get("requested_by")),
        payment_terms=optional_str(fields.get("payment_terms")),
        delivery_terms=optional_str(fields.get("delivery_terms")),
        lines=tuple(items),
        order_total=order_total,
        currency=currency,
    )
    return rec, unparsed


# ---------------------------------------------------------------------------
# 7. supplier_invoice (HTML & PDF)
# ---------------------------------------------------------------------------


def parse_supplier_invoice_html(html_text: str) -> tuple[SupplierInvoice, list[str]]:
    """Parse a `supplier_invoice` HTML document across both `.band` and `.sb` sidebar themes."""
    root = parse_html_tree(html_text)
    unparsed: list[str] = []

    supplier_name: str | None = None
    supplier_reg: str | None = None
    invoice_no: str | None = None
    invoice_date = None

    # Supplier name from `.lk-name` inside header or aside
    for lk in root.find_all(cls="lk-name"):
        supplier_name = optional_str(lk.text())
        lk.mark_consumed()
        break
    for lku in root.find_all(cls="lockup"):
        lku.mark_consumed()

    # Invoice number & date from `.under` (sidebar layout) or `.num` + `.sub` (band layout)
    for under in root.find_all(cls="under"):
        txt = under.text()
        m_no = re.search(r"No\.\s*([^\s·]+)", txt, re.IGNORECASE)
        m_dt = re.search(r"Date\s+(.+)$", txt, re.IGNORECASE)
        if m_no:
            invoice_no = optional_str(m_no.group(1))
        if m_dt:
            invoice_date = parse_date(m_dt.group(1))
        under.mark_consumed()

    for num in root.find_all(cls="num"):
        if not num.consumed:
            m_no = re.search(r"No\.\s*(.+)$", num.text(), re.IGNORECASE)
            if m_no and not invoice_no:
                invoice_no = optional_str(m_no.group(1))
            num.mark_consumed()

    # `.sub` in band layout contains supplier address + Date block
    for sub in root.find_all(cls="sub"):
        for addr in sub.find_all(cls="addr"):
            m_r = _REG_NO_RE.search(addr.text())
            if m_r:
                supplier_reg = m_r.group(1).upper()
            addr.mark_consumed()
        # Sibling div with .lb == "Date"
        for div in sub.children:
            if isinstance(div, HtmlNode) and not div.consumed:
                lbs = div.find_all(cls="lb")
                if lbs and lbs[0].text().lower() == "date":
                    lbs[0].mark_consumed()
                    rest = [c.text() for c in div.children if isinstance(c, HtmlNode) and not c.consumed]
                    if rest:
                        invoice_date = parse_date(rest[0])
                    div.mark_consumed()

    # Sidebar `.sb` holds supplier address + `.blk` cells
    for sb in root.find_all(cls="sb"):
        for addr in sb.find_all(cls="addr"):
            m_r = _REG_NO_RE.search(addr.text())
            if m_r and not supplier_reg:
                supplier_reg = m_r.group(1).upper()
            addr.mark_consumed()

    parties = extract_parties(root)
    bill_to = "; ".join(parties["bill to"]) if "bill to" in parties else None

    kv = extract_kv_pairs(root, include_totals=True)
    tables = extract_tables(root)
    _mark_common_letterhead(root)
    _check_extra_kv(kv, {"purchase order", "payment terms", "total due", "net", "sales tax", "total"}, unparsed)

    items = _extract_order_lines(tables, unparsed, "supplier_invoice")
    currency, total_due = parse_currency_and_decimal(_kv_first(kv, "total due", "total"))
    unparsed.extend(collect_unparsed_fragments(root))

    rec = SupplierInvoice(
        supplier_name=supplier_name,
        supplier_registry_no=supplier_reg,
        invoice_no=invoice_no,
        invoice_date=invoice_date,
        bill_to=optional_str(bill_to),
        purchase_order=_kv_first(kv, "purchase order"),
        payment_terms=_kv_first(kv, "payment terms"),
        lines=tuple(items),
        total_due=total_due,
        currency=currency,
    )
    return rec, unparsed


def parse_supplier_invoice_pdf(pdf_text: str) -> tuple[SupplierInvoice, list[str]]:
    """Parse a text-layer `supplier_invoice` PDF extracted via `pypdf`."""
    lines = [clean_text(ln) for ln in pdf_text.splitlines() if clean_text(ln)]
    consumed: set[int] = set()
    unparsed: list[str] = []

    supplier_name: str | None = None
    supplier_reg: str | None = None
    invoice_no: str | None = None
    invoice_date = None
    bill_to_lines: list[str] = []
    purchase_order: str | None = None
    payment_terms: str | None = None
    items: list[OrderLineItem] = []
    total_due = None
    currency: str | None = None

    if lines:
        first = re.sub(r"\s+INVOICE$", "", lines[0], flags=re.IGNORECASE).strip()
        if first:
            supplier_name = first
            consumed.add(0)

    section: str | None = "supplier_addr"
    idx = 1
    while idx < len(lines):
        line = lines[idx]
        low = line.lower()
        if _PDF_FOOTER_RE.match(line):
            consumed.add(idx)
            idx += 1
            continue
        if low == "invoice":
            consumed.add(idx)
            idx += 1
            continue
        if line.upper() == "FROM":
            section = "supplier_addr"
            consumed.add(idx)
            idx += 1
            continue
        if invoice_no is None and idx + 1 < len(lines) and lines[idx + 1].upper() == "FROM":
            invoice_no = optional_str(line)
            consumed.add(idx)
            idx += 1
            continue
        if idx == 1 and supplier_name and line in {"LLC", "Inc", "Inc.", "Co", "Co.", "Corp", "Corp.", "Ltd", "Ltd."}:
            supplier_name = f"{supplier_name} {line}"
            consumed.add(idx)
            idx += 1
            continue
        if low.startswith("no. "):
            invoice_no = optional_str(line[4:])
            consumed.add(idx)
            idx += 1
            continue
        if line.upper() == "DATE" and idx + 1 < len(lines):
            invoice_date = parse_date(lines[idx + 1])
            consumed.update({idx, idx + 1})
            section = None
            idx += 2
            continue
        if low.startswith("date "):
            invoice_date = parse_date(line[5:])
            consumed.add(idx)
            idx += 1
            continue
        if line.upper() == "BILL TO":
            section = "bill_to"
            consumed.add(idx)
            idx += 1
            continue
        if low.startswith("purchase order "):
            purchase_order = optional_str(line[len("purchase order ") :])
            consumed.add(idx)
            section = None
            idx += 1
            continue
        if low.startswith("payment terms "):
            payment_terms = optional_str(line[len("payment terms ") :])
            consumed.add(idx)
            section = None
            idx += 1
            continue
        if low.startswith("item description quantity"):
            section = "items"
            consumed.add(idx)
            idx += 1
            continue
        if low.startswith("total due ") or low.startswith("total "):
            val = line[len("total due ") :] if low.startswith("total due ") else line[len("total ") :]
            currency, total_due = parse_currency_and_decimal(val)
            consumed.add(idx)
            section = None
            idx += 1
            continue

        if section == "supplier_addr":
            m_r = _REG_NO_RE.search(line)
            if m_r:
                supplier_reg = m_r.group(1).upper()
            consumed.add(idx)
        elif section == "bill_to":
            bill_to_lines.append(line)
            consumed.add(idx)
        elif section == "items":
            m_it = _LINE_ITEM_PDF_RE.match(line)
            if m_it:
                items.append(
                    OrderLineItem(
                        item=m_it.group(1),
                        description=m_it.group(2),
                        quantity=m_it.group(3),
                        unit_price=parse_decimal(m_it.group(4)),
                        amount=parse_decimal(m_it.group(5)),
                    )
                )
                consumed.add(idx)
        idx += 1

    for i, line in enumerate(lines):
        if i not in consumed:
            unparsed.append(line)

    rec = SupplierInvoice(
        supplier_name=supplier_name,
        supplier_registry_no=supplier_reg,
        invoice_no=invoice_no,
        invoice_date=invoice_date,
        bill_to="; ".join(bill_to_lines) if bill_to_lines else None,
        purchase_order=purchase_order,
        payment_terms=payment_terms,
        lines=tuple(items),
        total_due=total_due,
        currency=currency,
    )
    return rec, unparsed


# ---------------------------------------------------------------------------
# 8. customer_invoice (HTML & PDF)
# ---------------------------------------------------------------------------


def parse_customer_invoice_html(html_text: str) -> tuple[CustomerInvoice, list[str]]:
    """Parse a `customer_invoice` HTML document."""
    root = parse_html_tree(html_text)
    for f in root.find_all(cls="from"):
        f.mark_consumed()
    parties = extract_parties(root)
    bill_to = "; ".join(parties["bill to"]) if "bill to" in parties else None

    kv = extract_kv_pairs(root, include_totals=True)
    tables = extract_tables(root)
    _mark_common_letterhead(root)
    unparsed: list[str] = []
    _check_extra_kv(
        kv,
        {
            "no",
            "date",
            "customer id",
            "sales order",
            "customer order reference",
            "payment terms",
            "delivery terms",
            "net",
            "sales tax",
            "total",
        },
        unparsed,
    )
    items = _extract_order_lines(tables, unparsed, "customer_invoice")
    currency, total_amount = parse_currency_and_decimal(_kv_first(kv, "total"))
    unparsed.extend(collect_unparsed_fragments(root))

    rec = CustomerInvoice(
        invoice_no=_kv_first(kv, "no"),
        invoice_date=parse_date(_kv_first(kv, "date")),
        bill_to=optional_str(bill_to),
        customer_id=_kv_first(kv, "customer id"),
        sales_order=_kv_first(kv, "sales order"),
        customer_order_ref=_kv_first(kv, "customer order reference"),
        payment_terms=_kv_first(kv, "payment terms"),
        delivery_terms=_kv_first(kv, "delivery terms"),
        lines=tuple(items),
        net_amount=parse_decimal(_kv_first(kv, "net")),
        sales_tax=parse_decimal(_kv_first(kv, "sales tax")),
        total_amount=total_amount,
        currency=currency,
    )
    return rec, unparsed


def parse_customer_invoice_pdf(pdf_text: str) -> tuple[CustomerInvoice, list[str]]:
    """Parse a text-layer `customer_invoice` PDF extracted via `pypdf`."""
    lines = [clean_text(ln) for ln in pdf_text.splitlines() if clean_text(ln)]
    consumed: set[int] = set()
    unparsed: list[str] = []

    invoice_no: str | None = None
    invoice_date = None
    bill_to_lines: list[str] = []
    fields: dict[str, str] = {}
    items: list[OrderLineItem] = []
    net_amount = None
    sales_tax = None
    total_amount = None
    currency: str | None = None

    for idx, line in enumerate(lines):
        if line.lower() == "invoice":
            for h in range(0, idx + 1):
                consumed.add(h)
            break

    section: str | None = None
    kv_prefixes = (
        ("customer_id", "Customer ID "),
        ("sales_order", "Sales order "),
        ("customer_order_ref", "Customer order reference "),
        ("payment_terms", "Payment terms "),
        ("delivery_terms", "Delivery terms "),
    )

    for idx, line in enumerate(lines):
        if idx in consumed:
            continue
        low = line.lower()
        if _PDF_FOOTER_RE.match(line):
            consumed.add(idx)
            continue
        if low.startswith("no. "):
            invoice_no = optional_str(line[4:])
            consumed.add(idx)
            continue
        if low.startswith("date "):
            invoice_date = parse_date(line[5:])
            consumed.add(idx)
            continue
        if line.upper() == "BILL TO":
            section = "bill_to"
            consumed.add(idx)
            continue
        if low.startswith("item description quantity"):
            section = "items"
            consumed.add(idx)
            continue
        if low.startswith("net "):
            net_amount = parse_decimal(line[4:])
            consumed.add(idx)
            section = None
            continue
        if low.startswith("sales tax "):
            sales_tax = parse_decimal(line[len("sales tax ") :])
            consumed.add(idx)
            section = None
            continue
        if low.startswith("total "):
            currency, total_amount = parse_currency_and_decimal(line[6:])
            consumed.add(idx)
            section = None
            continue

        matched_kv = False
        for fname, pref in kv_prefixes:
            if low.startswith(pref.lower()):
                section = None
                fields[fname] = line[len(pref) :].strip()
                consumed.add(idx)
                matched_kv = True
                break
        if matched_kv:
            continue

        if section == "bill_to":
            bill_to_lines.append(line)
            consumed.add(idx)
        elif section == "items":
            m_it = _LINE_ITEM_PDF_RE.match(line)
            if m_it:
                items.append(
                    OrderLineItem(
                        item=m_it.group(1),
                        description=m_it.group(2),
                        quantity=m_it.group(3),
                        unit_price=parse_decimal(m_it.group(4)),
                        amount=parse_decimal(m_it.group(5)),
                    )
                )
                consumed.add(idx)

    for i, line in enumerate(lines):
        if i not in consumed:
            unparsed.append(line)

    rec = CustomerInvoice(
        invoice_no=invoice_no,
        invoice_date=invoice_date,
        bill_to="; ".join(bill_to_lines) if bill_to_lines else None,
        customer_id=optional_str(fields.get("customer_id")),
        sales_order=optional_str(fields.get("sales_order")),
        customer_order_ref=optional_str(fields.get("customer_order_ref")),
        payment_terms=optional_str(fields.get("payment_terms")),
        delivery_terms=optional_str(fields.get("delivery_terms")),
        lines=tuple(items),
        net_amount=net_amount,
        sales_tax=sales_tax,
        total_amount=total_amount,
        currency=currency,
    )
    return rec, unparsed


# ---------------------------------------------------------------------------
# 9. sales_order (HTML)
# ---------------------------------------------------------------------------


def parse_sales_order_html(html_text: str) -> tuple[SalesOrder, list[str]]:
    """Parse a `sales_order` ('Sales order release record') HTML document."""
    root = parse_html_tree(html_text)
    kv = extract_kv_pairs(root, include_totals=True)
    tables = extract_tables(root)
    _mark_common_letterhead(root)
    unparsed: list[str] = []
    _check_extra_kv(
        kv,
        {
            "sales order",
            "customer",
            "customer order reference",
            "order type",
            "sales representative",
            "billing release overridden by",
            "net order value",
        },
        unparsed,
    )
    items = _extract_order_lines(tables, unparsed, "sales_order")
    customer_name, customer_id = parse_entity_with_id(_kv_first(kv, "customer"))
    currency, net_val = parse_currency_and_decimal(_kv_first(kv, "net order value"))
    unparsed.extend(collect_unparsed_fragments(root))

    rec = SalesOrder(
        sales_order=_kv_first(kv, "sales order"),
        customer_name=customer_name,
        customer_id=customer_id,
        customer_order_ref=_kv_first(kv, "customer order reference"),
        order_type=_kv_first(kv, "order type"),
        sales_rep=parse_person(_kv_first(kv, "sales representative")),
        billing_release_overridden_by=parse_person(_kv_first(kv, "billing release overridden by")),
        lines=tuple(items),
        net_order_value=net_val,
        currency=currency,
    )
    return rec, unparsed


# ---------------------------------------------------------------------------
# Singletons: asset_record, credit_note, stock_count_sheet
# ---------------------------------------------------------------------------


def parse_asset_record_html(html_text: str) -> tuple[AssetRecord, list[str]]:
    """Parse an `asset_record` ('Fixed asset register entry') HTML document."""
    root = parse_html_tree(html_text)
    kv = extract_kv_pairs(root)
    tables = extract_tables(root)
    _mark_common_letterhead(root)
    unparsed: list[str] = []
    _check_extra_kv(kv, {"purchase order", "supplier invoice"}, unparsed)

    assets: list[AssetItemRow] = []
    for tbl in tables:
        if "asset" in set(tbl.headers):
            for row in tbl.rows:
                if all(is_empty_marker(v) for v in row.values()):
                    continue
                assets.append(
                    AssetItemRow(
                        asset=optional_str(row.get("asset")),
                        cost=parse_decimal(row.get("cost")),
                        in_service=parse_date(row.get("in service")),
                        life_months=parse_int(row.get("life (months)")),
                        serial=optional_str(row.get("serial")),
                    )
                )
        else:
            unparsed.append(f"Unexpected asset_record table: {tbl.headers}")

    unparsed.extend(collect_unparsed_fragments(root))
    rec = AssetRecord(
        purchase_order=_kv_first(kv, "purchase order"),
        supplier_invoice=_kv_first(kv, "supplier invoice"),
        assets=tuple(assets),
    )
    return rec, unparsed


def parse_credit_note_html(html_text: str) -> tuple[CreditNote, list[str]]:
    """Parse a `credit_note` HTML document."""
    root = parse_html_tree(html_text)
    for f in root.find_all(cls="from"):
        f.mark_consumed()
    parties = extract_parties(root)
    bill_to = "; ".join(parties["bill to"]) if "bill to" in parties else None

    kv = extract_kv_pairs(root, include_totals=True)
    tables = extract_tables(root)
    _mark_common_letterhead(root)
    unparsed: list[str] = []
    _check_extra_kv(
        kv,
        {"no", "date", "customer id", "customer invoice", "reason", "amount credited"},
        unparsed,
    )

    lines: list[ReceiptLine] = []
    for tbl in tables:
        if {"description", "amount"}.issubset(set(tbl.headers)):
            for row in tbl.rows:
                desc = optional_str(row.get("description"))
                if desc:
                    lines.append(ReceiptLine(description=desc, amount=parse_decimal(row.get("amount"))))
        else:
            unparsed.append(f"Unexpected credit_note table: {tbl.headers}")

    currency, amt_credited = parse_currency_and_decimal(_kv_first(kv, "amount credited"))
    unparsed.extend(collect_unparsed_fragments(root))
    rec = CreditNote(
        credit_note_no=_kv_first(kv, "no"),
        credit_date=parse_date(_kv_first(kv, "date")),
        bill_to=optional_str(bill_to),
        customer_id=_kv_first(kv, "customer id"),
        customer_invoice=_kv_first(kv, "customer invoice"),
        reason=_kv_first(kv, "reason"),
        lines=tuple(lines),
        amount_credited=amt_credited,
        currency=currency,
    )
    return rec, unparsed


def parse_stock_count_sheet_html(html_text: str) -> tuple[StockCountSheet, list[str]]:
    """Parse a `stock_count_sheet` HTML document."""
    root = parse_html_tree(html_text)
    kv = extract_kv_pairs(root, include_totals=True)
    tables = extract_tables(root)
    _mark_common_letterhead(root)
    unparsed: list[str] = []
    _check_extra_kv(
        kv,
        {"count", "counted on", "site", "counted by", "adjustment journal", "net variance"},
        unparsed,
    )

    lines: list[StockCountLine] = []
    for tbl in tables:
        if {"item", "book quantity", "counted quantity"}.issubset(set(tbl.headers)):
            for row in tbl.rows:
                if all(is_empty_marker(v) for v in row.values()):
                    continue
                lines.append(
                    StockCountLine(
                        item=optional_str(row.get("item")),
                        description=optional_str(row.get("description")),
                        book_quantity=parse_decimal(row.get("book quantity")),
                        counted_quantity=parse_decimal(row.get("counted quantity")),
                        unit_cost=parse_decimal(row.get("unit cost")),
                        variance=parse_decimal(row.get("variance")),
                    )
                )
        else:
            unparsed.append(f"Unexpected stock_count_sheet table: {tbl.headers}")

    currency, net_var = parse_currency_and_decimal(_kv_first(kv, "net variance"))
    unparsed.extend(collect_unparsed_fragments(root))
    rec = StockCountSheet(
        count_id=_kv_first(kv, "count"),
        counted_on=parse_date(_kv_first(kv, "counted on")),
        site=_kv_first(kv, "site"),
        counted_by=parse_person(_kv_first(kv, "counted by")),
        adjustment_journal=_kv_first(kv, "adjustment journal"),
        lines=tuple(lines),
        net_variance=net_var,
        currency=currency,
    )
    return rec, unparsed
