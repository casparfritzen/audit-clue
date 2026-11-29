"""Realistic PBC document renderer modeled on cached Cortea Practice documents.

Overview:
    Renders HTML and metadata-prefixed CSV documents matching the exact field layouts,
    filenames, CSS boilerplate, and MIME types observed in real Cortea PBC responses
    (`entry_change_history`, `entry_correspondence`, `account_holder`, `payee_setup`,
    `vendor_master`, `registry_extract`, `purchase_order`, `supplier_invoice`,
    `ap_voucher`, `goods_receipt`, `payment_instruction`, `payment_confirmation`,
    `supplier_contract_file`, `bank_statement`, `approval_record`, `wire_instruction`,
    `journal_voucher`, `claim_form`, `expense_claims_list`, `expense_receipt`,
    `personnel_file`, `sales_order`, `customer_invoice`, `dispatch_record`,
    `contract_file`, `bonus_plan_statement`, `customer_master`).

Use Cases:
    - Serving consistent, truth-aligned PBC document bundles from `local_api.py` for
      both planted culprit entries, innocent look-alikes, and routine background entries.
    - Optionally enriching correspondence prose with SHA-256 cached Gemini variations
      (with exponential backoff on 429/503) without ever committing secrets or altering facts.
"""

from __future__ import annotations

import csv
import hashlib
import html
import io
import json
import os
import time
from pathlib import Path
from typing import Any

from forensics.gym.config import (
    DEFAULT_TEXT_CACHE_DIR,
    GEMINI_TEXT_BACKOFF_BASE_SECONDS,
    GEMINI_TEXT_FALLBACK_MODEL,
    GEMINI_TEXT_MAX_RETRIES,
    GEMINI_TEXT_PRIMARY_MODEL,
)

# Realistic ~1.3 KB CSS boilerplate matching real Cortea HTML PBC documents
_HTML_STYLE = """<style>
:root { --ink: #1a202c; --muted: #4a5568; --line: #cbd5e0; --bg: #ffffff; --tint: #f7fafc; }
* { box-sizing: border-box; }
body { font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; color: var(--ink); background: var(--bg); margin: 0; padding: 24px; line-height: 1.45; }
.doc-shell { max-width: 820px; margin: 0 auto; border: 1px solid var(--line); padding: 24px 28px; }
.banner { font-size: 11px; color: var(--muted); border-bottom: 1px solid var(--line); padding-bottom: 8px; margin-bottom: 16px; display: flex; justify-content: space-between; }
.company-head h1 { font-size: 18px; margin: 0 0 4px 0; }
.company-head .meta { font-size: 12px; color: var(--muted); }
h2 { font-size: 15px; margin: 18px 0 10px 0; border-bottom: 1px solid var(--line); padding-bottom: 4px; }
table { width: 100%; border-collapse: collapse; margin: 10px 0 16px 0; font-size: 13px; }
th, td { border: 1px solid var(--line); padding: 6px 8px; text-align: left; vertical-align: top; }
th { background: var(--tint); font-weight: 600; width: 32%; }
.mail-msg { border: 1px solid var(--line); background: var(--tint); padding: 12px 14px; margin: 10px 0; }
.mail-hdr { font-size: 12px; color: var(--muted); margin-bottom: 6px; }
.mail-subj { font-weight: 600; margin-bottom: 6px; }
</style>"""


def _esc(val: Any) -> str:
    return html.escape(str(val if val is not None else ""))


def _html_page(company: dict[str, Any], title: str, body_html: str) -> bytes:
    """Wrap document HTML body in the standard Cortea-style document shell."""
    doc = (
        f"<!doctype html><html lang='en'><head><meta charset='utf-8'>"
        f"<title>{_esc(title)}</title>{_HTML_STYLE}</head><body><div class='doc-shell'>"
        f"<div class='banner'><span>Synthetic challenge record</span>"
        f"<span>{_esc(company['company_name'])} · {_esc(company['company_reg_no'])}</span></div>"
        f"<div class='company-head'><h1>{_esc(company['company_name'])}</h1>"
        f"<div class='meta'>{_esc(company['company_address'])} · {_esc(company['company_city'])} · "
        f"{_esc(company['company_reg_no'])}</div></div>"
        f"{body_html}</div></body></html>"
    )
    return doc.encode("utf-8")


def _csv_with_meta(meta_rows: list[tuple[str, str]], headers: list[str], data_rows: list[list[Any]]) -> bytes:
    """Serialize a metadata-prefixed Cortea CSV (meta rows, blank line, header + rows)."""
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\r\n")
    for k, v in meta_rows:
        writer.writerow([k, v])
    writer.writerow([])
    writer.writerow(headers)
    for row in data_rows:
        writer.writerow(["" if x is None else str(x) for x in row])
    return buf.getvalue().encode("utf-8")


def _maybe_paraphrase_with_gemini(
    text: str,
    *,
    use_gemini: bool,
    cache_dir: Path = DEFAULT_TEXT_CACHE_DIR,
) -> str:
    """Optionally vary correspondence prose via Gemini with SHA-256 disk caching and backoff."""
    if not use_gemini or not text.strip():
        return text
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        return text

    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()[:24]
    cache_dir.mkdir(parents=True, exist_ok=True)
    cache_file = cache_dir / f"prose_{digest}.json"
    if cache_file.is_file():
        try:
            cached = json.loads(cache_file.read_text(encoding="utf-8"))
            if isinstance(cached.get("text"), str) and cached["text"].strip():
                return cached["text"]
        except (OSError, json.JSONDecodeError):
            pass

    try:
        from google import genai
        from google.genai import types
    except ImportError:
        return text

    client = genai.Client(api_key=api_key, http_options=types.HttpOptions(timeout=20_000))
    prompt = (
        "Rewrite the following short internal corporate email in natural business English. "
        "Preserve ALL exact numbers, account IDs, PO numbers, invoice numbers, dates, and factual claims verbatim. "
        "Keep it 1-3 concise sentences. Return ONLY the rewritten email text.\n\n"
        f"{text}"
    )
    for model_name in (GEMINI_TEXT_PRIMARY_MODEL, GEMINI_TEXT_FALLBACK_MODEL):
        for attempt in range(GEMINI_TEXT_MAX_RETRIES + 1):
            try:
                resp = client.models.generate_content(model=model_name, contents=prompt)
                rewritten = (getattr(resp, "text", None) or "").strip()
                if rewritten and len(rewritten) >= 20:
                    cache_file.write_text(
                        json.dumps({"original_sha": digest, "model": model_name, "text": rewritten}, indent=2),
                        encoding="utf-8",
                    )
                    return rewritten
                break
            except Exception as exc:
                err_s = str(exc).upper()
                if any(tok in err_s for tok in ("429", "503", "UNAVAILABLE", "RESOURCE_EXHAUSTED")):
                    if attempt < GEMINI_TEXT_MAX_RETRIES:
                        time.sleep(GEMINI_TEXT_BACKOFF_BASE_SECONDS * (2**attempt))
                        continue
                break
    return text


def _doc_record(dataset: str, entry_number: str, filename: str, content_type: str, raw: bytes) -> dict[str, Any]:
    """Package rendered bytes into a deterministic Cortea Document record."""
    digest = hashlib.sha256(raw).hexdigest()
    id_seed = hashlib.sha256(f"{dataset}|{entry_number}|{filename}|{digest[:16]}".encode("utf-8")).hexdigest()[:20]
    doc_id = f"doc-{id_seed}"
    return {
        "document_id": doc_id,
        "document_type": Path(filename).stem.split("-", 1)[0],
        "entry_number": entry_number,
        "filename": filename,
        "content_type": content_type,
        "bytes": len(raw),
        "sha256": digest,
        "download_path": f"/api/{dataset}/documents/{doc_id}",
        "content": raw,
    }


def _entry_num_tail(entry_number: str) -> str:
    """Extract numeric suffix from `GJ-2025-0033450` -> `33450`."""
    tail = entry_number.rsplit("-", 1)[-1]
    return str(int(tail)) if tail.isdigit() else tail


def render_entry_documents(
    *,
    dataset: str,
    entry_number: str,
    entry_meta: dict[str, Any],
    company: dict[str, Any],
    staff_by_pid: dict[str, dict[str, Any]],
    suppliers_by_id: dict[str, dict[str, Any]],
    customers_by_id: dict[str, dict[str, Any]],
    use_gemini_text: bool = False,
) -> list[dict[str, Any]]:
    """Render the full realistic Cortea PBC document bundle for one ledger Entry number."""
    tail = _entry_num_tail(entry_number)
    btype = str(entry_meta.get("doc_bundle_type") or "general_journal")
    facts: dict[str, Any] = dict(entry_meta.get("doc_facts") or {})
    fy = int(company["fiscal_year"])
    docs: list[dict[str, Any]] = []

    def add_html(fn: str, title: str, body: str) -> None:
        docs.append(_doc_record(dataset, entry_number, fn, "text/html", _html_page(company, title, body)))

    def add_csv(fn: str, meta: list[tuple[str, str]], headers: list[str], rows: list[list[Any]]) -> None:
        docs.append(_doc_record(dataset, entry_number, fn, "text/csv", _csv_with_meta(meta, headers, rows)))

    def staff_label(pid: str | None) -> str:
        if not pid:
            return "None recorded"
        s = staff_by_pid.get(pid)
        return f"{s['Name']} ({pid})" if s else str(pid)

    def render_common_change_and_mail(
        search_terms: list[str],
        onboarded_on: str | None = None,
        onboarded_by: str | None = None,
    ) -> None:
        # 1. entry_change_history-*.csv
        ch_meta: list[tuple[str, str]] = [
            ("Record", "Change history about a ledger entry"),
            ("Source", company["company_name"]),
            ("Journal entry", entry_number),
            ("Records", ", ".join(search_terms)),
            ("Further changes", "no"),
        ]
        if onboarded_on:
            ch_meta.append(("Supplier onboarded on", onboarded_on))
        if onboarded_by:
            ch_meta.append(("Supplier onboarded by", onboarded_by))

        ch_rows = [
            [
                c.get("changed_at", ""),
                c.get("changed_by", ""),
                c.get("record", ""),
                c.get("record_type", ""),
                c.get("field", ""),
                c.get("old_value", "-"),
                c.get("new_value", "-"),
            ]
            for c in (facts.get("change_history") or [])
        ]
        if not ch_rows:
            ch_rows = [["None recorded", "-", "-", "-", "-", "-", "-"]]
        add_csv(
            f"entry_change_history-{tail}.csv",
            ch_meta,
            ["Changed at", "Changed by", "Record", "Record type", "Field", "Old value", "New value"],
            ch_rows,
        )

        # 2. entry_correspondence-*.html
        emails = facts.get("emails") or []
        msg_blocks: list[str] = []
        for em in emails:
            body_text = _maybe_paraphrase_with_gemini(str(em.get("body") or ""), use_gemini=use_gemini_text)
            msg_blocks.append(
                f"<div class='mail-msg'>"
                f"<div class='mail-hdr'><b>{_esc(em.get('sender'))}</b> · {_esc(em.get('timestamp'))}<br>"
                f"To: {_esc(em.get('recipient'))}</div>"
                f"<div class='mail-subj'>{_esc(em.get('subject'))}</div>"
                f"<div>{_esc(body_text)}</div></div>"
            )
        if not msg_blocks:
            msg_blocks.append("<p>No correspondence found in archive for these references.</p>")
        corr_html = (
            f"<h2>Correspondence about a ledger entry</h2>"
            f"<table><tr><th>Mail archive search</th><td>{_esc(', '.join(search_terms))}</td></tr>"
            f"<tr><th>Messages found</th><td>{len(emails)}</td></tr>"
            f"<tr><th>Further messages</th><td>no</td></tr></table>"
            + "".join(msg_blocks)
        )
        add_html(f"entry_correspondence-{tail}.html", f"Correspondence about a ledger entry {entry_number}", corr_html)

    if btype == "ap_cycle":
        sup_id = str(facts.get("supplier_id") or "")
        sup = suppliers_by_id.get(sup_id) or {}
        sup_name = sup.get("name", "Unknown Supplier")
        po_no = str(facts.get("po_no") or f"PO-{tail}")
        inv_no = str(facts.get("invoice_no") or entry_meta.get("document_number") or "")
        amt = float(facts.get("amount") or 0.0)
        benef_acct = str(facts.get("beneficiary_account") or sup.get("remittance_account") or "")
        benef_holder = str(facts.get("beneficiary_holder") or sup_name)
        payref = str(facts.get("payref") or f"PAYREF-{tail}")
        pay_date = str(facts.get("pay_date") or entry_meta.get("posting_date") or "")

        # purchase_order
        qty = int(facts.get("quantity") or 1)
        unit_p = float(facts.get("unit_price") or amt)
        item_desc = str(facts.get("item_description") or f"{sup.get('category', 'services').title()} supply per order")
        add_html(
            f"purchase_order-{tail}.html",
            f"Purchase order {po_no}",
            f"<h2>Purchase order { _esc(po_no) }</h2>"
            f"<table>"
            f"<tr><th>Order date</th><td>{_esc(entry_meta.get('posting_date'))}</td></tr>"
            f"<tr><th>Supplier</th><td>{_esc(sup_name)} ({_esc(sup_id)}) · {_esc(sup.get('registry_no'))}</td></tr>"
            f"<tr><th>Requested by</th><td>{_esc(staff_label(facts.get('requester_pid')))}</td></tr>"
            f"<tr><th>Approved by</th><td>{_esc(staff_label(facts.get('approver_pid')))}</td></tr>"
            f"<tr><th>Payment terms</th><td>{_esc(sup.get('terms_days', 30))} days</td></tr>"
            f"</table>"
            f"<table><tr><th>Item</th><th>Description</th><th>Quantity</th><th>Unit price</th><th>Total</th></tr>"
            f"<tr><td>1</td><td>{_esc(item_desc)}</td><td>{qty}</td><td>{unit_p:,.2f}</td><td>{amt:,.2f}</td></tr></table>",
        )

        # supplier_invoice
        add_html(
            f"supplier_invoice-{tail}.html",
            f"Invoice {inv_no}",
            f"<h2>Supplier Invoice {_esc(inv_no)}</h2>"
            f"<table>"
            f"<tr><th>Supplier</th><td>{_esc(sup_name)} · {_esc(sup.get('address'))}</td></tr>"
            f"<tr><th>Invoice date</th><td>{_esc(entry_meta.get('posting_date'))}</td></tr>"
            f"<tr><th>Purchase order</th><td>{_esc(po_no)}</td></tr>"
            f"<tr><th>Payment terms</th><td>{_esc(sup.get('terms_days', 30))} days</td></tr>"
            f"<tr><th>Description</th><td>{_esc(item_desc)}</td></tr>"
            f"<tr><th>Total</th><td>USD {amt:,.2f}</td></tr>"
            f"</table>",
        )

        # ap_voucher
        add_html(
            f"ap_voucher-{tail}.html",
            f"Accounts payable voucher {entry_number}",
            f"<h2>Accounts payable voucher</h2>"
            f"<table>"
            f"<tr><th>Journal entry</th><td>{_esc(entry_number)}</td></tr>"
            f"<tr><th>Supplier</th><td>{_esc(sup_name)} ({_esc(sup_id)})</td></tr>"
            f"<tr><th>Invoice number</th><td>{_esc(inv_no)}</td></tr>"
            f"<tr><th>Account coded</th><td>{_esc(facts.get('expense_account'))}</td></tr>"
            f"<tr><th>Entered by</th><td>{_esc(staff_label(facts.get('ap_clerk_pid')))}</td></tr>"
            f"<tr><th>Approved by</th><td>{_esc(staff_label(facts.get('approver_pid')))}</td></tr>"
            f"<tr><th>Duplicate override</th><td>{'Yes' if facts.get('duplicate_override') else 'No'}</td></tr>"
            f"<tr><th>Amount</th><td>USD {amt:,.2f}</td></tr>"
            f"</table>",
        )

        # goods_receipt
        stores_logged = bool(facts.get("stores_logged", True))
        stores_row = (
            f"<tr><td>GRN-{tail}</td><td>Warehouse receiving clerk</td><td>Bay 2</td><td>Freight Carrier</td><td>Central warehouse</td></tr>"
            if stores_logged
            else "<tr><td>None recorded</td><td>-</td><td>-</td><td>-</td><td>-</td></tr>"
        )
        add_html(
            f"goods_receipt-{tail}.html",
            f"Goods receipt and stores log extract {po_no}",
            f"<h2>Goods receipt and stores log extract {_esc(po_no)}</h2>"
            f"<table>"
            f"<tr><th>Purchase order</th><td>{_esc(po_no)}</td></tr>"
            f"<tr><th>Supplier</th><td>{_esc(sup_name)}</td></tr>"
            f"<tr><th>Category</th><td>{_esc(sup.get('category', 'services'))}</td></tr>"
            f"<tr><th>Accepted by</th><td>{_esc(staff_label(facts.get('acceptor_pid')))}</td></tr>"
            f"</table>"
            f"<table><tr><th>Stores log entry</th><th>Logged by</th><th>Bay</th><th>Carrier</th><th>Site</th></tr>"
            f"{stores_row}</table>",
        )

        # payment_instruction & account_holder & vendor_master & registry_extract & contract & bank_statement
        add_html(
            f"payment_instruction-{tail}.html",
            f"Payment run instruction {payref}",
            f"<h2>Payment run instruction</h2>"
            f"<table>"
            f"<tr><th>Payment reference</th><td>{_esc(payref)}</td></tr>"
            f"<tr><th>Payment date</th><td>{_esc(pay_date)}</td></tr>"
            f"<tr><th>Journal entry</th><td>{_esc(entry_number)}</td></tr>"
            f"<tr><th>Supplier</th><td>{_esc(sup_name)} ({_esc(sup_id)})</td></tr>"
            f"<tr><th>Beneficiary account</th><td>{_esc(benef_acct)}</td></tr>"
            f"<tr><th>Amount</th><td>USD {amt:,.2f}</td></tr>"
            f"</table>",
        )
        add_html(
            f"account_holder-{benef_acct}.html",
            f"Bank details on file {benef_acct}",
            f"<h2>Bank details on file</h2>"
            f"<table>"
            f"<tr><th>Account</th><td>{_esc(benef_acct)}</td></tr>"
            f"<tr><th>Account holder</th><td>{_esc(benef_holder)}</td></tr>"
            f"<tr><th>Holder type</th><td>{'Individual' if facts.get('beneficiary_is_personal') else 'Corporate'}</td></tr>"
            f"<tr><th>Bank</th><td>{_esc(company['bank_name'])}</td></tr>"
            f"</table>",
        )
        add_csv(
            f"vendor_master-{sup_id}.csv",
            [
                ("Record", "Supplier master data"),
                ("Source", company["company_name"]),
                ("Number", sup_id),
            ],
            [
                "Supplier ID", "Name", "Remittance account", "Category", "Registry no",
                "Registered address", "Onboarded on", "Terms (days)",
            ],
            [[
                sup_id, sup_name, sup.get("remittance_account", ""), sup.get("category", ""),
                sup.get("registry_no", ""), sup.get("address", ""), sup.get("onboarded_on", ""),
                sup.get("terms_days", 30),
            ]],
        )
        reg_no = str(sup.get("registry_no") or f"REG-{tail}")
        add_html(
            f"registry_extract-{reg_no}.html",
            f"Company registry extract {reg_no}",
            f"<h2>Company registry extract</h2>"
            f"<table>"
            f"<tr><th>Registration number</th><td>{_esc(reg_no)}</td></tr>"
            f"<tr><th>Entity</th><td>{_esc(sup_name)}</td></tr>"
            f"<tr><th>Incorporated on</th><td>{_esc(sup.get('incorporated_on', ''))}</td></tr>"
            f"<tr><th>Status</th><td>{_esc(sup.get('status', 'active'))}</td></tr>"
            f"<tr><th>Registered address</th><td>{_esc(sup.get('address', ''))}</td></tr>"
            f"</table>"
            f"<h2>Shareholders</h2>"
            f"<table><tr><th>Name</th><th>Holding</th><th>Since</th></tr>"
            f"<tr><td>{_esc(sup.get('owner_name', 'Independent Investors'))}</td>"
            f"<td>{_esc(sup.get('owner_holding_pct', 100))}%</td>"
            f"<td>{_esc(sup.get('incorporated_on', ''))}</td></tr></table>",
        )
        contract_note = str(facts.get("contract_terms_note") or "None recorded")
        add_html(
            f"supplier_contract_file-{sup_id}.html",
            f"Supplier contract file {sup_id}",
            f"<h2>Supplier contract file</h2>"
            f"<table><tr><th>Supplier</th><td>{_esc(sup_name)} ({_esc(sup_id)})</td></tr>"
            f"<tr><th>Contract terms</th><td>{_esc(contract_note)}</td></tr></table>",
        )
        add_csv(
            f"bank_statement-{fy}-01-01..{fy+1}-01-31_entry_{tail}.csv",
            [
                ("Record", "Account statement extract"),
                ("Source", company["bank_name"]),
                ("Account", company["main_bank_account"]),
                ("Filter", f"entry={tail}"),
            ],
            ["Date", "Journal entry", "Description", "Paid out", "Paid in", "Counterparty", "Account"],
            [[pay_date, entry_number, f"AP pymt {sup_name} {inv_no}", f"{amt:.2f}", "", benef_holder, benef_acct]],
        )
        render_common_change_and_mail(
            [entry_number, inv_no, po_no, sup_id],
            onboarded_on=sup.get("onboarded_on"),
            onboarded_by=staff_label(sup.get("onboarded_by_pid")),
        )

    elif btype == "manual_wire":
        payee_name = str(facts.get("payee_name") or "Counterparty")
        payee_acct = str(facts.get("payee_account") or "")
        payee_holder = str(facts.get("payee_holder") or payee_name)
        payee_reg = str(facts.get("payee_reg") or f"REG-{tail}")
        wire_ref = str(facts.get("wire_ref") or entry_meta.get("document_number") or "")
        jv_no = str(facts.get("jv_no") or f"JV-{tail}")
        amt = float(facts.get("amount") or 0.0)
        pay_date = str(facts.get("pay_date") or entry_meta.get("posting_date") or "")

        add_html(
            f"wire_instruction-{tail}.html",
            f"Wire transfer instruction {wire_ref}",
            f"<h2>Wire transfer instruction</h2>"
            f"<table>"
            f"<tr><th>Wire reference</th><td>{_esc(wire_ref)}</td></tr>"
            f"<tr><th>Value date</th><td>{_esc(pay_date)}</td></tr>"
            f"<tr><th>Journal entry</th><td>{_esc(entry_number)}</td></tr>"
            f"<tr><th>Voucher</th><td>{_esc(jv_no)}</td></tr>"
            f"<tr><th>Amount</th><td>USD {amt:,.2f}</td></tr>"
            f"<tr><th>Beneficiary name</th><td>{_esc(payee_name)}</td></tr>"
            f"<tr><th>Beneficiary account</th><td>{_esc(payee_acct)}</td></tr>"
            f"<tr><th>Initiated by</th><td>{_esc(staff_label(facts.get('preparer_pid')))}</td></tr>"
            f"<tr><th>Approved by</th><td>{_esc(staff_label(facts.get('approver_pid')))}</td></tr>"
            f"<tr><th>Delegation status</th><td>{'Covered by written delegation ' + str(facts.get('delegation_window', '')) if facts.get('within_delegation') else 'No active written delegation on file'}</td></tr>"
            f"</table>",
        )
        add_csv(
            f"journal_voucher-{tail}.csv",
            [
                ("Record", "Journal voucher"),
                ("Source", company["company_name"]),
                ("Voucher", jv_no),
                ("Posting date", pay_date),
                ("Journal entry", entry_number),
                ("Journal type", "payment"),
                ("Prepared by", staff_label(facts.get("preparer_pid"))),
                ("Approved by", staff_label(facts.get("approver_pid"))),
                ("Approval route", str(facts.get("approval_route") or "standard_workflow")),
            ],
            ["Account", "Debit", "Credit"],
            [
                [str(facts.get("expense_account") or "PROF FEES 001"), f"{amt:.2f}", ""],
                ["CASH 001 Cash", "", f"{amt:.2f}"],
            ],
        )
        add_html(
            f"account_holder-{payee_acct}.html",
            f"Bank details on file {payee_acct}",
            f"<h2>Bank details on file</h2>"
            f"<table><tr><th>Account</th><td>{_esc(payee_acct)}</td></tr>"
            f"<tr><th>Account holder</th><td>{_esc(payee_holder)}</td></tr>"
            f"<tr><th>Bank</th><td>{_esc(company['bank_name'])}</td></tr></table>",
        )
        add_html(
            f"registry_extract-{payee_reg}.html",
            f"Company registry extract {payee_reg}",
            f"<h2>Company registry extract</h2>"
            f"<table><tr><th>Registration number</th><td>{_esc(payee_reg)}</td></tr>"
            f"<tr><th>Entity</th><td>{_esc(payee_name)}</td></tr>"
            f"<tr><th>Incorporated on</th><td>{_esc(facts.get('payee_incorporated', ''))}</td></tr>"
            f"<tr><th>Status</th><td>active</td></tr></table>"
            f"<h2>Shareholders</h2>"
            f"<table><tr><th>Name</th><th>Holding</th><th>Since</th></tr>"
            f"<tr><td>{_esc(facts.get('payee_owner', 'Independent Partners'))}</td><td>100%</td>"
            f"<td>{_esc(facts.get('payee_incorporated', ''))}</td></tr></table>",
        )
        add_csv(
            f"bank_statement-{fy}-01-01..{fy+1}-01-31_entry_{tail}.csv",
            [
                ("Record", "Account statement extract"),
                ("Source", company["bank_name"]),
                ("Account", company["main_bank_account"]),
                ("Filter", f"entry={tail}"),
            ],
            ["Date", "Journal entry", "Description", "Paid out", "Paid in", "Counterparty", "Account"],
            [[pay_date, entry_number, f"Wire payment - {payee_name}", f"{amt:.2f}", "", payee_holder, payee_acct]],
        )
        render_common_change_and_mail([entry_number, wire_ref, jv_no, payee_name])

    elif btype == "expense_claim":
        pid = str(facts.get("claimant_pid") or "")
        emp = staff_by_pid.get(pid) or {}
        cl_no = str(facts.get("claim_no") or entry_meta.get("document_number") or "")
        amt = float(facts.get("claimed_amount") or 0.0)
        is_exempt = bool(facts.get("policy_exempt_allowance"))
        note_text = (
            "allowance per travel policy; no receipt required"
            if is_exempt
            else f"business expense ({facts.get('category', 'General')}); receipt attached"
        )
        add_html(
            f"claim_form-{tail}.html",
            f"Expense claim form {cl_no}",
            f"<h2>Expense claim form</h2>"
            f"<table>"
            f"<tr><th>Claim</th><td>{_esc(cl_no)}</td></tr>"
            f"<tr><th>Submitted on</th><td>{_esc(facts.get('claim_date'))}</td></tr>"
            f"<tr><th>Claimant</th><td>{_esc(emp.get('Name'))} ({_esc(pid)}) · Employee {_esc(emp.get('Employee no'))}</td></tr>"
            f"<tr><th>Department</th><td>{_esc(emp.get('Department'))}</td></tr>"
            f"<tr><th>Category</th><td>{_esc(facts.get('category'))}</td></tr>"
            f"<tr><th>Approved by</th><td>{_esc(staff_label(facts.get('approver_pid')))}</td></tr>"
            f"<tr><th>Claimed total</th><td>USD {amt:,.2f}</td></tr>"
            f"<tr><th>Policy note</th><td>{_esc(note_text)}</td></tr>"
            f"</table>",
        )
        if not is_exempt and facts.get("receipt_no"):
            rec_amt = float(facts.get("receipt_amount") or amt)
            add_html(
                f"expense_receipt-{tail}.html",
                f"Receipt {facts.get('receipt_no')}",
                f"<h2>Merchant Receipt</h2>"
                f"<table>"
                f"<tr><th>Merchant</th><td>{_esc(facts.get('merchant'))}</td></tr>"
                f"<tr><th>Receipt No.</th><td>{_esc(facts.get('receipt_no'))}</td></tr>"
                f"<tr><th>Date</th><td>{_esc(facts.get('claim_date'))}</td></tr>"
                f"<tr><th>Receipt total</th><td>USD {rec_amt:,.2f}</td></tr>"
                f"</table>",
            )
        add_html(
            f"personnel_file-{pid}.html",
            f"Personnel file {emp.get('Employee no', '')}",
            f"<h2>Personnel file</h2>"
            f"<table><tr><th>Employee</th><td>{_esc(emp.get('Name'))} ({_esc(pid)})</td></tr>"
            f"<tr><th>Employee number</th><td>{_esc(emp.get('Employee no'))}</td></tr>"
            f"<tr><th>Title</th><td>{_esc(emp.get('Title'))}</td></tr>"
            f"<tr><th>Status</th><td>active</td></tr>"
            f"<tr><th>Reimbursement account</th><td>{_esc(emp.get('bank_account', ''))}</td></tr></table>",
        )
        cl_rows = [
            [r["claim"], r["submitted_on"], r["amount"], r["approved_by"], r["reimbursed_on"]]
            for r in (facts.get("claims_list") or [])[:25]
        ] or [[cl_no, str(facts.get("claim_date") or ""), f"{amt:.2f}", staff_label(facts.get("approver_pid")), str(facts.get("claim_date") or "")]]
        add_csv(
            f"expense_claims_list-{pid}.csv",
            [
                ("Record", "Expense claims by employee"),
                ("Source", company["company_name"]),
                ("Employee number", str(emp.get("Employee no") or "")),
                ("Name", str(emp.get("Name") or "")),
                ("Person ID", pid),
            ],
            ["Claim", "Submitted on", "Amount", "Approved by", "Reimbursed on"],
            cl_rows,
        )
        render_common_change_and_mail([entry_number, cl_no, pid])

    elif btype == "sales_cycle":
        cust_id = str(facts.get("customer_id") or "")
        cust = customers_by_id.get(cust_id) or {}
        so_no = str(facts.get("so_no") or f"SO-{tail}")
        inv_no = str(facts.get("invoice_no") or entry_meta.get("document_number") or "")
        dn_no = str(facts.get("dn_no") or f"DN-{tail}")
        rep_pid = str(facts.get("sales_rep_pid") or "")
        rep = staff_by_pid.get(rep_pid) or {}
        has_adv = bool(facts.get("has_advance_billing"))

        add_html(
            f"sales_order-{tail}.html",
            f"Sales order release record {so_no}",
            f"<h2>Sales order release record</h2>"
            f"<table><tr><th>Sales order</th><td>{_esc(so_no)}</td></tr>"
            f"<tr><th>Customer</th><td>{_esc(cust.get('name'))} ({_esc(cust_id)})</td></tr>"
            f"<tr><th>Account rep</th><td>{_esc(staff_label(rep_pid))}</td></tr>"
            f"<tr><th>Invoice date</th><td>{_esc(facts.get('inv_date'))}</td></tr>"
            f"<tr><th>Order amount</th><td>USD {float(facts.get('gross') or 0.0):,.2f}</td></tr></table>",
        )
        add_csv(
            f"dispatch_record-{tail}.csv",
            [
                ("Record", "Warehouse dispatch log extract"),
                ("Source", company["company_name"]),
                ("Sales order", so_no),
                ("Customer invoice", inv_no),
                ("Order type", "goods"),
            ],
            ["Delivery note", "Shipped on", "Carrier", "Site"],
            [[dn_no, str(facts.get("ship_date") or ""), "Freight", "Central warehouse"]],
        )
        clause = (
            f"{facts.get('contract_ref', 'CT-1001')} advance_billing: Billing in advance of shipment authorized per signed agreement."
            if has_adv
            else "Standard delivery-basis terms (FOB destination). No bill-and-hold or advance_billing clause exists."
        )
        add_html(
            f"contract_file-{cust_id}.html",
            f"Customer contract file {cust_id}",
            f"<h2>Customer contract file</h2>"
            f"<table><tr><th>Customer</th><td>{_esc(cust.get('name'))} ({_esc(cust_id)})</td></tr>"
            f"<tr><th>Billing terms</th><td>{_esc(clause)}</td></tr></table>",
        )
        add_csv(
            f"customer_master-{cust_id}.csv",
            [("Record", "Customer master data"), ("Source", company["company_name"]), ("Number", cust_id)],
            ["Customer ID", "Name", "Bank account", "Terms (days)", "Account rep"],
            [[cust_id, cust.get("name", ""), cust.get("bank_account", ""), cust.get("terms_days", 30), staff_label(rep_pid)]],
        )
        if facts.get("bonus_payout"):
            add_csv(
                f"bonus_plan_statement-{rep_pid}.csv",
                [
                    ("Record", "Incentive plan statement"),
                    ("Source", company["company_name"]),
                    ("Employee number", str(rep.get("Employee no") or "")),
                    ("Employee", str(rep.get("Name") or "")),
                    ("Person ID", rep_pid),
                ],
                ["Plan", "Period", "Target", "Booked", "Payout"],
                [[f"Q4 sales plan", f"{fy}-Q4", f"{facts.get('target_amount'):.2f}", f"{facts.get('booked_amount'):.2f}", f"{facts.get('bonus_payout'):.2f}"]],
            )
        render_common_change_and_mail([entry_number, inv_no, so_no, cust_id])

    elif btype == "payroll_offcycle":
        emp_pid = str(facts.get("employee_pid") or "")
        emp = staff_by_pid.get(emp_pid) or {}
        acct = str(facts.get("reimbursement_account") or "")
        holder = str(facts.get("account_holder_name") or "")
        amt = float(facts.get("amount") or 0.0)
        jv_no = str(facts.get("jv_no") or f"JV-{tail}")
        add_html(
            f"personnel_file-{emp_pid}.html",
            f"Personnel file {emp.get('Employee no', '')}",
            f"<h2>Personnel file</h2>"
            f"<table><tr><th>Employee</th><td>{_esc(emp.get('Name'))} ({_esc(emp_pid)})</td></tr>"
            f"<tr><th>Employee number</th><td>{_esc(emp.get('Employee no'))}</td></tr>"
            f"<tr><th>Title</th><td>{_esc(emp.get('Title'))}</td></tr>"
            f"<tr><th>Employment status</th><td>terminated</td></tr>"
            f"<tr><th>Terminated on</th><td>{_esc(facts.get('terminated_on'))}</td></tr>"
            f"<tr><th>Time records after termination</th><td>None recorded</td></tr></table>",
        )
        add_html(
            f"account_holder-{acct}.html",
            f"Bank details on file {acct}",
            f"<h2>Bank details on file</h2>"
            f"<table><tr><th>Account</th><td>{_esc(acct)}</td></tr>"
            f"<tr><th>Account holder</th><td>{_esc(holder)}</td></tr>"
            f"<tr><th>Bank</th><td>{_esc(company['bank_name'])}</td></tr></table>",
        )
        add_csv(
            f"journal_voucher-{tail}.csv",
            [
                ("Record", "Journal voucher"),
                ("Source", company["company_name"]),
                ("Voucher", jv_no),
                ("Posting date", str(facts.get("pay_date") or "")),
                ("Journal entry", entry_number),
                ("Prepared by", staff_label(facts.get("culprit_pid"))),
            ],
            ["Account", "Debit", "Credit"],
            [["WAGES 001 Wages and salaries", f"{amt:.2f}", ""], ["CASH 002 Payroll bank account", "", f"{amt:.2f}"]],
        )
        render_common_change_and_mail([entry_number, emp_pid, jv_no])

    elif btype == "inventory_adj":
        sc_doc = str(facts.get("sc_doc") or entry_meta.get("document_number") or "")
        jv_no = str(facts.get("jv_no") or f"JV-{tail}")
        amt = float(facts.get("amount") or 0.0)
        is_fraud = bool(facts.get("is_fraud"))
        add_csv(
            f"journal_voucher-{tail}.csv",
            [
                ("Record", "Journal voucher"),
                ("Source", company["company_name"]),
                ("Voucher", jv_no),
                ("Posting date", str(facts.get("adj_date") or "")),
                ("Journal entry", entry_number),
                ("Prepared by", staff_label(facts.get("gl_clerk_pid"))),
                ("Approved by", staff_label(facts.get("approver_pid"))),
                ("Submitted by site manager", staff_label(facts.get("culprit_pid")) if is_fraud else "Standard cycle count team"),
                ("Supporting scrap/movement log", "None recorded (missing movement paperwork)" if is_fraud else "Verified cycle count sheet attached"),
            ],
            ["Account", "Debit", "Credit"],
            [["INVENTORY ADJ 001 Stock count variance", f"{amt:.2f}", ""], ["INVENTORY 001 Inventory", "", f"{amt:.2f}"]],
        )
        render_common_change_and_mail([entry_number, sc_doc, jv_no, str(facts.get("site_id") or "")])

    elif btype == "receivables_lapping":
        acct = str(facts.get("diverted_account") or "")
        holder = str(facts.get("account_holder_name") or "")
        amt = float(facts.get("amount") or 0.0)
        jv_no = str(facts.get("jv_no") or f"JV-{tail}")
        add_csv(
            f"journal_voucher-{tail}.csv",
            [
                ("Record", "Journal voucher"),
                ("Source", company["company_name"]),
                ("Voucher", jv_no),
                ("Posting date", str(facts.get("pay_date") or "")),
                ("Journal entry", entry_number),
                ("Prepared by", staff_label(facts.get("culprit_pid"))),
                ("Approved by", staff_label(facts.get("culprit_pid"))),
                ("Approval route", "override"),
            ],
            ["Account", "Debit", "Credit"],
            [["AR 001 Accounts receivable", f"{amt:.2f}", ""], ["CASH 001 Cash", "", f"{amt:.2f}"]],
        )
        add_html(
            f"account_holder-{acct}.html",
            f"Bank details on file {acct}",
            f"<h2>Bank details on file</h2>"
            f"<table><tr><th>Account</th><td>{_esc(acct)}</td></tr>"
            f"<tr><th>Account holder</th><td>{_esc(holder)}</td></tr>"
            f"<tr><th>Holder type</th><td>Individual</td></tr></table>",
        )
        add_csv(
            f"bank_statement-{fy}-01-01..{fy+1}-01-31_entry_{tail}.csv",
            [
                ("Record", "Account statement extract"),
                ("Source", company["bank_name"]),
                ("Account", company["main_bank_account"]),
                ("Filter", f"entry={tail}"),
            ],
            ["Date", "Journal entry", "Description", "Paid out", "Paid in", "Counterparty", "Account"],
            [[str(facts.get("pay_date") or ""), entry_number, f"AR adjustment {facts.get('customer_name')}", f"{amt:.2f}", "", holder, acct]],
        )
        render_common_change_and_mail([entry_number, jv_no, str(facts.get("customer_id") or "")])

    else:
        # payroll_regular / general_journal
        jv_no = str(facts.get("jv_no") or f"JV-{tail}")
        add_csv(
            f"journal_voucher-{tail}.csv",
            [
                ("Record", "Journal voucher"),
                ("Source", company["company_name"]),
                ("Voucher", jv_no),
                ("Posting date", str(entry_meta.get("posting_date") or "")),
                ("Journal entry", entry_number),
                ("Purpose", str(facts.get("purpose") or entry_meta.get("memo") or "")),
            ],
            ["Account", "Debit", "Credit"],
            facts.get("ledger_lines") or [[entry_meta.get("memo", ""), "", ""]],
        )
        render_common_change_and_mail([entry_number, jv_no])

    return docs
