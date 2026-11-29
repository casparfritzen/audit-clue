"""Cortea-format PBC document bundle renderers (HTML, CSV, PDF) for injected cases.

Produces supporting documents matching the exact file names, MIME types, CRLF CSV
metadata headers, HTML `<style>` blocks, SVG marks, semantic containers, field
labels, date formats, and empty-row placeholders observed in the Practice PBC
cache (`raw_data/pbc_cache/practice/documents/`), with optional SHA-256 cached
Gemini wording variation and resilient fallback.
"""

from __future__ import annotations

import csv
import datetime as dt
import hashlib
import html
import io
import json
import os
import time
from dataclasses import dataclass
from typing import Any

from forensics.gym.generators.inject.config import (
    GEMINI_BASE_BACKOFF_SECONDS,
    GEMINI_CACHE_DIR,
    GEMINI_FALLBACK_MODEL,
    GEMINI_MAX_RETRIES,
    GEMINI_PRIMARY_MODEL,
)
from forensics.gym.generators.inject.html_styles import css_for_family
from forensics.gym.generators.inject.pdf_writer import write_text_pdf

# Standard generic SVG geometric marks matching Cortea visual families
_HEX_SVG_36 = (
    '<svg class="mark" width="36.0" height="36.0" viewBox="0 0 40 40">'
    '<polygon points="20.00,0.00 37.32,10.00 37.32,30.00 20.00,40.00 2.68,30.00 2.68,10.00" fill="#a8431f"/>'
    '<polygon points="20.00,9.00 29.53,25.50 10.47,25.50" fill="#ffffff"/></svg>'
)
_HEX_SVG_34 = _HEX_SVG_36.replace("36.0", "34.0")
_HEX_SVG_28 = _HEX_SVG_36.replace("36.0", "28.0")
_ARCS_SVG_44 = (
    '<svg class="mark" width="44.0" height="44.0" viewBox="0 0 40 40">'
    '<path d="M 2.5 30 A 17.5 17.5 0 0 1 37.5 30" fill="none" stroke="#7a1f2b" stroke-width="4.2"/>'
    '<path d="M 9 30 A 11 11 0 0 1 31 30" fill="none" stroke="#7a1f2b" stroke-width="4.2"/>'
    '<path d="M 15.5 30 A 4.5 4.5 0 0 1 24.5 30" fill="none" stroke="#b08d57" stroke-width="4.2"/>'
    '<rect x="1" y="34" width="38" height="3.2" fill="#7a1f2b"/></svg>'
)
_RECEIPT_SVG = (
    '<svg class="mark" width="22.0" height="22.0" viewBox="0 0 40 40">'
    '<polygon points="20,2 38,36 2,36" fill="#1d1d1f"/>'
    '<polygon points="20,17 29.5,36 10.5,36" fill="#ffffff"/></svg>'
)
_GUIL_SVG = (
    '<svg class="guil" width="170" height="30" viewBox="0 0 170 30">'
    '<path d="M-34.0 15 q 8.5 26 17 0 t 17 0 t 17 0 t 17 0 t 17 0 t 17 0 t 17 0 t 17 0 t 17 0 t 17 0 t 17 0 t 17 0 t 17 0 " fill="none" stroke="#1f3a5f" stroke-width=".3"/>'
    '<path d="M-30.6 15 q 8.5 -26 17 0 t 17 0 t 17 0 t 17 0 t 17 0 t 17 0 t 17 0 t 17 0 t 17 0 t 17 0 t 17 0 t 17 0 t 17 0 " fill="none" stroke="#1f3a5f" stroke-width=".3"/>'
    '<path d="M-27.2 15 q 8.5 26 17 0 t 17 0 t 17 0 t 17 0 t 17 0 t 17 0 t 17 0 t 17 0 t 17 0 t 17 0 t 17 0 t 17 0 t 17 0 " fill="none" stroke="#1f3a5f" stroke-width=".3"/>'
    '<path d="M-23.8 15 q 8.5 -26 17 0 t 17 0 t 17 0 t 17 0 t 17 0 t 17 0 t 17 0 t 17 0 t 17 0 t 17 0 t 17 0 t 17 0 t 17 0 " fill="none" stroke="#1f3a5f" stroke-width=".3"/>'
    '<path d="M-20.4 15 q 8.5 26 17 0 t 17 0 t 17 0 t 17 0 t 17 0 t 17 0 t 17 0 t 17 0 t 17 0 t 17 0 t 17 0 t 17 0 t 17 0 " fill="none" stroke="#1f3a5f" stroke-width=".3"/>'
    "</svg>"
)


def _seal_svg(size: float = 54.0) -> str:
    """Build a crisp official registry seal SVG matching Practice certificate layout."""
    import math

    rays = []
    for k in range(30):
        ang = 2 * math.pi * k / 30.0
        x1, y1 = 20.0 + 16.2 * math.sin(ang), 20.0 - 16.2 * math.cos(ang)
        x2, y2 = 20.0 + 18.6 * math.sin(ang), 20.0 - 18.6 * math.cos(ang)
        rays.append(
            f'<line x1="{x1:.2f}" y1="{y1:.2f}" x2="{x2:.2f}" y2="{y2:.2f}" stroke="#1f3a5f" stroke-width="0.9"/>'
        )
    return (
        f'<svg class="mark" width="{size:.1f}" height="{size:.1f}" viewBox="0 0 40 40">'
        '<circle cx="20" cy="20" r="19.3" fill="none" stroke="#1f3a5f" stroke-width="1.1"/>'
        '<circle cx="20" cy="20" r="15.2" fill="none" stroke="#1f3a5f" stroke-width="0.7"/>'
        + "".join(rays)
        + '<polygon points="20,8.5 30,14 10,14" fill="#1f3a5f"/>'
        '<rect x="12.2" y="15.5" width="2.2" height="9" fill="#1f3a5f"/>'
        '<rect x="16.8" y="15.5" width="2.2" height="9" fill="#1f3a5f"/>'
        '<rect x="21.4" y="15.5" width="2.2" height="9" fill="#1f3a5f"/>'
        '<rect x="26.0" y="15.5" width="2.2" height="9" fill="#1f3a5f"/>'
        '<rect x="10.5" y="25.5" width="19" height="2.2" fill="#1f3a5f"/></svg>'
    )


def _bank_circle_svg(bank_name: str) -> str:
    initials = "".join(w[0].upper() for w in bank_name.split()[:2]) or "BK"
    return (
        '<svg class="mark" width="28.0" height="28.0" viewBox="0 0 40 40">'
        '<circle cx="20" cy="20" r="20" fill="#1f3a5f"/>'
        f'<text x="20" y="26.1" text-anchor="middle" font-family="Roboto Condensed","Arial Narrow","Helvetica Neue",Arial,sans-serif font-weight="700" font-size="17" fill="#ffffff">{html.escape(initials)}</text></svg>'
    )


def _fmt_long_date(raw: str) -> str:
    """Convert YYYY-MM-DD into 'Month D, YYYY' (e.g. 'January 27, 2024')."""
    try:
        d = dt.datetime.strptime(raw.strip()[:10], "%Y-%m-%d").date()
        return f"{d.strftime('%B')} {d.day}, {d.year}"
    except ValueError:
        return raw


def _fmt_receipt_date(raw: str) -> str:
    """Convert YYYY-MM-DD into 'DD Mon YYYY' (e.g. '31 Aug 2024')."""
    try:
        d = dt.datetime.strptime(raw.strip()[:10], "%Y-%m-%d").date()
        return d.strftime("%d %b %Y")
    except ValueError:
        return raw


def _fmt_us_date(raw: str) -> str:
    """Convert YYYY-MM-DD into 'MM/DD/YYYY', leaving MM/DD/YYYY intact."""
    s = raw.strip()
    if "/" in s:
        return s
    try:
        d = dt.datetime.strptime(s[:10], "%Y-%m-%d").date()
        return d.strftime("%m/%d/%Y")
    except ValueError:
        return s


def _split_addr(address: str) -> list[str]:
    parts = [p.strip() for p in address.replace(",", ";").split(";") if p.strip()]
    return parts or [address]


@dataclass
class CompanyHeader:
    """Company header metadata stamped on generated PBC documents."""

    name: str
    street: str
    city: str
    reg_no: str
    primary_bank: str
    company_account: str


def maybe_rephrase_with_gemini(
    text: str,
    context_hint: str,
    use_gemini: bool = False,
) -> str:
    """Optionally vary short correspondence wording using Gemini with SHA-256 disk cache."""
    if not use_gemini:
        return text
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not api_key:
        return text

    prompt = (
        f"Rewrite this short internal business email body ({context_hint}) in natural, "
        f"concise corporate English while preserving EVERY exact name, ID, date, amount, "
        f"and factual claim verbatim. Output only the rewritten email body, 1-3 sentences.\n\n"
        f"{text}"
    )
    digest = hashlib.sha256(f"{GEMINI_PRIMARY_MODEL}:{prompt}".encode("utf-8")).hexdigest()
    GEMINI_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    cache_file = GEMINI_CACHE_DIR / f"{digest}.json"
    if cache_file.exists():
        try:
            cached = json.loads(cache_file.read_text(encoding="utf-8"))
            if isinstance(cached.get("text"), str) and cached["text"].strip():
                return cached["text"].strip()
        except Exception:
            pass

    try:
        from google import genai
    except ImportError:
        return text

    client = genai.Client(api_key=api_key)
    models = [GEMINI_PRIMARY_MODEL, GEMINI_FALLBACK_MODEL]
    for attempt in range(GEMINI_MAX_RETRIES):
        model_name = models[min(attempt, len(models) - 1)]
        try:
            resp = client.models.generate_content(model=model_name, contents=prompt)
            out = (getattr(resp, "text", None) or "").strip()
            if out:
                cache_file.write_text(
                    json.dumps({"model": model_name, "text": out}, indent=2),
                    encoding="utf-8",
                )
                return out
        except Exception:
            time.sleep(GEMINI_BASE_BACKOFF_SECONDS * (2 ** attempt))
    return text


def _csv_bytes(
    meta_rows: list[tuple[str, str]],
    headers: list[str],
    data_rows: list[list[Any]],
    extra_sections: list[tuple[str, list[str], list[list[Any]]]] | None = None,
) -> bytes:
    """Serialize a Cortea metadata-prefixed CSV table with exact CRLF line endings."""
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\r\n")
    for k, v in meta_rows:
        writer.writerow([k, v])
    writer.writerow([])
    writer.writerow(headers)
    for row in data_rows:
        writer.writerow(["" if x is None else str(x) for x in row])
    for sec_title, sec_headers, sec_rows in extra_sections or []:
        writer.writerow([])
        writer.writerow([sec_title])
        writer.writerow(sec_headers)
        for row in sec_rows:
            writer.writerow(["" if x is None else str(x) for x in row])
    return buf.getvalue().encode("utf-8")


def _html_doc(title: str, family: str, body_class: str, body_inner: str) -> bytes:
    """Wrap body HTML in exact Cortea document shell with matching family stylesheet."""
    e = html.escape
    css = css_for_family(family)
    doc = (
        "<!doctype html>\n"
        '<html lang="en">\n'
        "<head>\n"
        '<meta charset="utf-8">\n'
        f"<title>{e(title)}</title>\n"
        f"<style>{css}</style>\n"
        "</head>\n"
        f'<body class="{e(body_class)}">\n'
        '<div class="pfoot"><table class="pfrow"><tr><td class="pf">Synthetic challenge record</td><td class="pn"></td></tr></table></div>\n'
        f"{body_inner}\n"
        "</body>\n"
        "</html>\n"
    )
    return doc.encode("utf-8")


def _erp_form_doc(
    co: CompanyHeader,
    title: str,
    heading: str,
    ref_label: str,
    ref_value: str,
    cells: list[tuple[str, str] | tuple[str, str, str]],
    middle_html: str = "",
    footer_html: str = "",
) -> bytes:
    """Render a `g-erp v-form t-system_export k-company b0` HTML export."""
    e = html.escape
    cell_parts = []
    for item in cells:
        if len(item) == 3:
            k, v, cls = item
            cell_parts.append(f'<div class="cell {cls}"><div class="lb">{e(k)}</div><div class="vl">{e(v)}</div></div>')
        else:
            k, v = item
            cell_parts.append(f'<div class="cell"><div class="lb">{e(k)}</div><div class="vl">{e(v)}</div></div>')
    body = (
        f'<div class="rh">{e(co.name)} - {e(title)}</div>\n'
        f'<div class="hd"><span class="co">{e(co.name)}</span><span class="run"></span></div>\n'
        f'<div class="legal">{e(co.street)} \u00b7 {e(co.city)} \u00b7 {e(co.reg_no)}\n</div>'
        f'<div class="tb"><h1>{e(heading)}</h1><div class="ref"><div class="lb">{e(ref_label)}</div><div class="vl">{e(ref_value)}</div></div></div>\n'
        f'<div class="fx">{"".join(cell_parts)}</div>\n'
        '<div class="body"></div>\n'
        f"{middle_html}\n\n"
        '<div class="body"></div>\n'
        f"{footer_html}\n"
    )
    return _html_doc(title, "erp_form", "g-erp v-form t-system_export k-company b0", body)


def _kv_table(rows: list[tuple[str, str, bool]], cls: str = "kv ") -> str:
    """Render a Cortea `<table class="kv">` with `<td><div>...</div></td>` cells."""
    e = html.escape
    parts = []
    for k, v, nw in rows:
        td_cls = ' class="nw"' if nw else ""
        parts.append(f"<tr><th>{e(k)}</th><td{td_cls}><div>{e(v)}</div></td></tr>")
    return f'<table class="{cls}">{"".join(parts)}</table>'


def _lines_table(
    headers: list[tuple[str, str]],
    rows: list[list[str]],
    cls: str = "lines tbl-grid ",
) -> str:
    """Render a Cortea `<table class="lines ...">` with exact cell alignment classes."""
    e = html.escape
    ths = "".join(f'<th class="{hcls}">{e(h)}</th>' for h, hcls in headers)
    trs = []
    for row in rows:
        tds = "".join(
            f'<td class="{headers[i][1]}">{e(str(c))}</td>'
            for i, c in enumerate(row)
        )
        trs.append(f"<tr>{tds}</tr>")
    return f'<table class="{cls}">\n<thead><tr>{ths}</tr></thead>\n<tbody>\n' + "\n".join(trs) + "\n</tbody>\n</table>"


def _company_lockup(co: CompanyHeader, svg: str = _HEX_SVG_36) -> str:
    e = html.escape
    return (
        '<div class="lockup n-m lk-hex">\n'
        f'<div class="lk-row"><div class="lk-mark">{svg}</div>\n'
        f'<div class="lk-text"><div class="lk-name">{e(co.name)}</div></div></div>\n'
        "</div>"
    )


def _addr_block(lines: list[str], name: str = "", cls: str = "addr ") -> str:
    e = html.escape
    parts = []
    if name:
        parts.append(f'<div class="a-name">{e(name)}</div>')
    parts.extend(f"<div>{e(ln)}</div>" for ln in lines if ln)
    return f'<div class="{cls}">\n{"".join(parts)}</div>'


def render_entry_change_history(
    co: CompanyHeader,
    entry_number: str,
    related_records: str,
    onboarded_on: str,
    onboarded_by: str,
    changes: list[tuple[str, str, str, str, str, str, str]],
    include_hr_section: bool = False,
) -> tuple[str, str, str, bytes]:
    """Render `entry_change_history-<n>.csv` with exact Practice CRLF & conditional sections."""
    seq = int(entry_number.split("-")[-1])
    meta: list[tuple[str, str]] = [
        ("Record", "Change history about a ledger entry"),
        ("Source", co.name),
        ("Journal entry", entry_number),
        ("Records", related_records),
        ("Further changes", "no"),
    ]
    if onboarded_on and onboarded_on != "-":
        meta.append(("Supplier onboarded on", onboarded_on))
        meta.append(("Supplier onboarded by", onboarded_by or "-"))
    rows = [list(c) for c in changes] if changes else [["None recorded", "-", "-", "-", "-", "-", "-"]]
    extra = None
    if include_hr_section or (", p-" in related_records and not onboarded_on):
        extra = [(
            "HR actions on the employee record",
            ["HR action", "Effective on", "Amount", "Approved by", "Reference"],
            [["None recorded", "-", "-", "-", "-"]],
        )]
    data = _csv_bytes(
        meta,
        ["Changed at", "Changed by", "Record", "Record type", "Field", "Old value", "New value"],
        rows,
        extra_sections=extra,
    )
    return f"entry_change_history-{seq}.csv", "text/csv", "entry_change_history", data


def render_entry_correspondence(
    co: CompanyHeader,
    entry_number: str,
    search_terms: str,
    messages: list[dict[str, str]],
) -> tuple[str, str, str, bytes]:
    """Render `entry_correspondence-<n>.html` matching Practice `g-mail` layout."""
    e = html.escape
    seq = int(entry_number.split("-")[-1])
    msg_count_val = str(len(messages)) if messages else "None recorded"
    kv = _kv_table(
        [
            ("Mail archive search", search_terms, False),
            ("Messages found", msg_count_val, True),
            ("Further messages", "no", True),
        ],
        cls="kv ",
    )
    blocks = []
    for msg in messages:
        blocks.append(
            '<div class="msg">\n'
            f'<div class="mh"><span class="f">{e(msg["from"])}</span><span class="d">{e(msg["date"])}</span></div>\n'
            f'<div class="to">To: {e(msg["to"])}</div>\n'
            f'<div class="subj">{e(msg["subject"])}</div><div class="b"><p class="">{e(msg["body"])}</p></div>\n'
            "</div>"
        )
    body = (
        f'<div class="bar"><b>{e(co.name)}</b><span>{e(entry_number)}</span></div>\n'
        f'<div class="thread" style="border:0;padding:4pt 0 0">{e(co.street)} \u00b7 {e(co.city)} \u00b7 {e(co.reg_no)}\n</div>'
        "<h1>Correspondence about a ledger entry</h1>\n"
        f"{kv}\n"
        + ("\n".join(blocks) + "\n" if blocks else "")
        + '<div style="margin-top:12pt"></div>'
    )
    data = _html_doc(
        f"Correspondence about a ledger entry {entry_number}",
        "mail",
        "g-mail v-web t-email_thread k-company b0",
        body,
    )
    return f"entry_correspondence-{seq}.html", "text/html", "entry_correspondence", data


def render_account_holder(
    co: CompanyHeader,
    account_no: str,
    holder_name: str,
    holder_address: str,
    bank_name: str,
    holder_type: str = "individual",
) -> tuple[str, str, str, bytes]:
    """Render `account_holder-<ACCT>.html` matching Practice 3-cell ERP form."""
    _ = holder_type  # Practice's real account_holder form carries 3 fields only
    data = _erp_form_doc(
        co,
        f"Bank details on file {account_no}",
        "Bank details on file",
        "Account",
        account_no,
        [
            ("Account holder", holder_name),
            ("Holder address", holder_address),
            ("Bank", bank_name),
        ],
    )
    return f"account_holder-{account_no}.html", "text/html", "account_holder", data


def render_payee_setup(
    co: CompanyHeader,
    account_no: str,
    payee_name: str,
    address: str,
    setup_source: str,
    first_paid_on: str,
    first_payment_entry: str,
    entered_by: str = "None recorded",
) -> tuple[str, str, str, bytes]:
    """Render `payee_setup-<ACCT>.html` matching Practice 6-cell ERP form."""
    data = _erp_form_doc(
        co,
        f"Payee setup record {account_no}",
        "Payee setup record",
        "Account",
        account_no,
        [
            ("Payee name as keyed", payee_name),
            ("Address as keyed", address),
            ("Set up from", setup_source),
            ("First paid on", first_paid_on),
            ("First payment", first_payment_entry),
            ("Account entered on that payment by", entered_by),
        ],
    )
    return f"payee_setup-{account_no}.html", "text/html", "payee_setup", data


def render_vendor_master(
    co: CompanyHeader,
    supplier_id: str,
    supplier_name: str,
    remittance_account: str,
    category: str,
    reg_no: str,
    address: str,
    onboarded_on: str,
    terms_days: int,
) -> tuple[str, str, str, bytes]:
    """Render `vendor_master-<supplier_id>.csv` with CRLF."""
    deliv = "CPT buyer site" if category == "goods" else "-"
    data = _csv_bytes(
        [
            ("Record", "Supplier master data"),
            ("Source", co.name),
            ("Number", supplier_id),
        ],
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
        [[
            supplier_id,
            supplier_name,
            remittance_account,
            category,
            reg_no,
            address,
            "-",
            onboarded_on,
            str(terms_days),
            deliv,
        ]],
    )
    return f"vendor_master-{supplier_id}.csv", "text/csv", "vendor_master", data


def render_vendor_change_history(
    co: CompanyHeader,
    supplier_id: str,
    supplier_name: str,
    onboarded_on: str,
    notices: list[tuple[str, str, str]],
) -> tuple[str, str, str, bytes]:
    """Render `vendor_change_history-<supplier_id>.csv` with CRLF."""
    rows = [list(n) for n in notices] if notices else [["None recorded", "-", "-"]]
    data = _csv_bytes(
        [
            ("Record", "Supplier bank detail change notices"),
            ("Source", co.name),
            ("Supplier ID", supplier_id),
            ("Supplier", supplier_name),
            ("Onboarded on", onboarded_on),
        ],
        ["Effective on", "New remittance account", "Reason given"],
        rows,
    )
    return f"vendor_change_history-{supplier_id}.csv", "text/csv", "vendor_change_history", data


def render_registry_extract(
    co: CompanyHeader,
    reg_no: str,
    entity_name: str,
    incorporated_on: str,
    status: str,
    address: str,
    shareholders: list[tuple[str, str, str]],
    directors: list[str],
    as_pdf: bool = False,
) -> tuple[str, str, str, bytes]:
    """Render `registry_extract-<REG>.html` (or `.pdf`) matching Practice certificate layout."""
    e = html.escape
    inc_us = _fmt_us_date(incorporated_on)
    state_name = "State of Westmere"
    reg_title = f"Registrar of Companies, {state_name}"
    norm_sh = [(n, h.replace("%", " percent"), _fmt_us_date(s)) for n, h, s in shareholders]
    norm_dirs = [(d, "manager", inc_us) for d in directors]
    if as_pdf:
        lines = [
            reg_title,
            "Company registry extract",
            f"Registration number {reg_no}",
            f"Entity: {entity_name}",
            "Legal form: Limited liability company",
            f"Jurisdiction: {state_name}",
            f"Incorporated on: {inc_us}",
            f"Status: {status.lower()}",
            f"Registered address: {address}",
            "",
            "Members:",
        ]
        for n, h, s in norm_sh:
            lines.append(f"  {n} | {h} | {s}")
        lines.append("")
        lines.append("Managers and officers:")
        for n, role, ap in norm_dirs:
            lines.append(f"  {n} | {role} | {ap}")
        return (
            f"registry_extract-{reg_no}.pdf",
            "application/pdf",
            "registry_extract",
            write_text_pdf("\n".join(lines), title=f"Company registry extract {reg_no}"),
        )

    kv = _kv_table(
        [
            ("Entity", entity_name, True),
            ("Legal form", "Limited liability company", False),
            ("Jurisdiction", state_name, True),
            ("Incorporated on", inc_us, True),
            ("Status", status.lower(), True),
            ("Registered address", address, False),
        ],
        cls="kv ",
    )
    t_members = _lines_table(
        [("Name", "l nw main"), ("Holding", "l nw"), ("Since", "l nw")],
        [[n, h, s] for n, h, s in norm_sh],
        cls="lines tbl-ruled ",
    )
    t_officers = _lines_table(
        [("Name", "l nw main"), ("Role", "l nw"), ("Appointed on", "l nw")],
        [[n, role, ap] for n, role, ap in norm_dirs],
        cls="lines tbl-ruled ",
    )
    micro = f"{e(reg_title)} \u00b7 " * 4
    body = (
        '<div class="frame"></div>\n'
        '<header class="head">\n'
        f"  {_seal_svg(54.0)}\n"
        f'  <div class="rname">{e(reg_title)}</div>\n'
        f'<h1>Company registry extract</h1>  <div class="ref">Registration number <b>{e(reg_no)}</b></div>\n'
        '  <div class="orn"></div>\n'
        "</header>\n\n\n"
        f"{kv}\n\n\n"
        '<div style="margin-top:12pt"></div>\n'
        f'<section class="sec">\n<h3>Members</h3>\n{t_members}\n</section>\n'
        f'<section class="sec">\n<h3>Managers and officers</h3>\n{t_officers}\n</section>\n'
        '<div class="cert">\n'
        f'  <div class="micro">{micro}</div>\n'
        '  <div class="cert-row">\n'
        f"    {_seal_svg(40.0)}\n"
        '    <div class="cert-text">\n'
        f'      <div class="cert-name">{e(reg_title)}</div>\n'
        f"      <div>Registration number {e(reg_no)}</div>\n"
        "    </div>\n"
        f"    {_GUIL_SVG}\n"
        "  </div>\n"
        f'  <div class="micro">{micro}</div>\n'
        "</div>"
    )
    data = _html_doc(
        f"Company registry extract {reg_no}",
        "registry",
        "g-registry v-certificate t-registry_extract k-registry serif b0",
        body,
    )
    return f"registry_extract-{reg_no}.html", "text/html", "registry_extract", data


def render_purchase_order(
    co: CompanyHeader,
    entry_number: str,
    po_no: str,
    order_date: str,
    supplier_name: str,
    supplier_reg: str,
    supplier_addr: str,
    requester: str,
    approver: str,
    line_items: list[tuple[str, str, int, float]],
    notes: str = "",
    supplier_id: str = "",
    category: str = "goods",
    terms_days: int = 30,
) -> tuple[str, str, str, bytes]:
    """Render `purchase_order-<n>.html` matching Practice `g-commercial v-classic`."""
    _ = (approver, notes)
    seq = int(entry_number.split("-")[-1])
    total = sum(qty * price for _, _, qty, price in line_items)
    rows = [
        [code, desc, f"{qty} each", f"{price:,.2f}", f"{qty * price:,.2f}"]
        for code, desc, qty, price in line_items
    ]
    ttl_kv = _kv_table([("No.", po_no, True), ("Order date", order_date, True)], cls="kv ")
    pf_kv = _kv_table(
        [
            ("Supplier ID", supplier_id or "-", True),
            ("Category", category, True),
            ("Requested by", requester, False),
            ("Payment terms", f"{terms_days} days", True),
            ("Delivery terms", "CPT buyer site" if category == "goods" else "-", True),
        ],
        cls="kv ",
    )
    tbl = _lines_table(
        [
            ("Item", "l nw"),
            ("Description", "l wrap main"),
            ("Quantity", "l nw"),
            ("Unit price", "r nw"),
            ("Amount", "r nw"),
        ],
        rows,
        cls="lines tbl-filled ",
    )
    body = (
        '<header class="top">\n'
        f'  <div class="from">{_company_lockup(co, _HEX_SVG_36)}\n'
        f'{_addr_block([co.street, co.city, co.reg_no], cls="addr small")}\n</div>\n'
        f'  <div class="ttl"><h1>Purchase order</h1>{ttl_kv}</div>\n'
        "</header>\n"
        '<div class="parties">\n'
        f'<div><div class="party "><div class="lb">Supplier</div>{_addr_block(_split_addr(supplier_addr) + [supplier_reg], name=supplier_name)}</div></div>'
        f'<div><div class="party "><div class="lb">Ship to</div>{_addr_block([co.street, co.city], name="Spares depot")}</div></div>'
        f'<div class="pf-fields">{pf_kv}</div></div>\n'
        '<div class="intro-wrap"></div>\n'
        f"{tbl}\n\n"
        f'<table class="totals "><tr class="grand"><th>Order total</th><td>USD {total:,.2f}</td></tr></table>\n'
        '<div style="margin-top:16pt"></div>'
    )
    data = _html_doc(
        f"Purchase order {po_no}",
        "commercial_classic",
        "g-commercial v-classic t-purchase_order k-company b0",
        body,
    )
    return f"purchase_order-{seq}.html", "text/html", "purchase_order", data


def render_supplier_invoice(
    co: CompanyHeader,
    entry_number: str,
    invoice_no: str,
    invoice_date: str,
    po_no: str,
    supplier_name: str,
    supplier_reg: str,
    supplier_addr: str,
    terms_days: int,
    line_items: list[tuple[str, str, int, float]],
    remittance_account: str,
) -> tuple[str, str, str, bytes]:
    """Render `supplier_invoice-<n>.html` matching Practice `g-commercial v-sidebar`."""
    _ = remittance_account
    e = html.escape
    seq = int(entry_number.split("-")[-1])
    total = sum(qty * price for _, _, qty, price in line_items)
    rows = [
        [code, desc, f"{qty} each", f"{price:,.2f}", f"{qty * price:,.2f}"]
        for code, desc, qty, price in line_items
    ]
    tbl = _lines_table(
        [
            ("Item", "l nw"),
            ("Description", "l wrap main"),
            ("Quantity", "l nw"),
            ("Unit price", "r nw"),
            ("Amount", "r nw"),
        ],
        rows,
        cls="lines tbl-filled ",
    )
    body = (
        '<div class="sb-bg"></div>\n'
        '<aside class="sb">\n'
        '  <div class="lockup n-m lk-arcs">\n'
        f'<div class="lk-row"><div class="lk-mark">{_ARCS_SVG_44}</div>\n'
        f'<div class="lk-text"><div class="lk-name">{e(supplier_name)}</div></div></div>\n'
        "</div>\n\n"
        f'  {_addr_block(_split_addr(supplier_addr) + [supplier_reg])}\n\n'
        f'<div class="blk"><div class="cell"><div class="lb">Purchase order</div><div class="vl">{e(po_no)}</div></div>'
        f'<div class="cell"><div class="lb">Payment terms</div><div class="vl">{terms_days} days</div></div></div></aside>\n'
        f'<h1>Invoice</h1><div class="under">No. <b>{e(invoice_no)}</b> &nbsp;\u00b7&nbsp; Date <b>{e(_fmt_long_date(invoice_date))}</b></div>\n'
        f'<div class="parties"><div><div class="party "><div class="lb">Bill to</div>{_addr_block([co.street, co.city, co.reg_no], name=co.name)}</div></div></div>'
        '<div class="intro-wrap"></div>\n'
        f"{tbl}\n\n"
        f'<table class="totals "><tr class="grand"><th>Total due</th><td>USD {total:,.2f}</td></tr></table>\n'
        '<div style="margin-top:16pt"></div>'
    )
    data = _html_doc(
        f"Invoice {invoice_no}",
        "commercial_sidebar",
        "g-commercial v-sidebar t-invoice k-company b2",
        body,
    )
    return f"supplier_invoice-{seq}.html", "text/html", "supplier_invoice", data


def render_goods_receipt(
    co: CompanyHeader,
    entry_number: str,
    po_no: str,
    accepted_on: str,
    supplier_name: str,
    category: str,
    accepted_by: str,
    stores_log_entries: list[tuple[str, str, str, str]],
    logged_items: list[tuple[str, str, str]] | None = None,
) -> tuple[str, str, str, bytes]:
    """Render `goods_receipt-<n>.html` matching Practice `g-erp v-mono` layout."""
    e = html.escape
    seq = int(entry_number.split("-")[-1])
    kvm_fields = [
        ("Purchase order", "....", po_no),
        ("Accepted on", ".......", accepted_on),
        ("Supplier", "..........", supplier_name),
        ("Category", "..........", category),
        ("Accepted by", ".......", accepted_by),
    ]
    kvm_html = '<div class="kvm">' + "".join(
        f'<div><span class="k">{e(k)} <span class="dots">{dots}</span>:</span><b><div>{e(v)}</div></b></div>'
        for k, dots, v in kvm_fields
    ) + "</div>"
    log_rows = (
        [[a, b, c, d, "Spares depot"] for a, b, c, d in stores_log_entries]
        if stores_log_entries
        else [["None recorded", "-", "-", "-", "-"]]
    )
    t1 = _lines_table(
        [
            ("Stores log entry", "l nw"),
            ("Logged by", "l nw main"),
            ("Bay", "r nw"),
            ("Carrier", "l nw"),
            ("Site", "l nw"),
        ],
        log_rows,
        cls="lines tbl-none ",
    )
    item_rows = (
        [list(r) for r in logged_items]
        if logged_items
        else ([["ITEM-01", "Standard order lot", "1 lot"]] if stores_log_entries else [["None recorded", "-", "-"]])
    )
    t2 = _lines_table(
        [("Item", "l nw"), ("Description", "l wrap main"), ("Quantity", "l nw")],
        item_rows,
        cls="lines tbl-none ",
    )
    title = f"Goods receipt and stores log extract {po_no}"
    body = (
        f'<div class="rh">{e(co.name)} - {e(title)}</div>\n'
        f'<div class="rn"></div><div class="hd"><span class="co">{e(co.name)}</span><span></span></div>\n'
        f'<div>{e(co.street)} \u00b7 {e(co.city)} \u00b7 {e(co.reg_no)}\n</div>'
        f"<h1>{e(title)}</h1>\n"
        '<div class="eq"></div>\n\n'
        f"{kvm_html}{t1}\n\n"
        f'<section class="sec">\n<h3>Items logged by stores</h3>\n{t2}\n</section>'
    )
    data = _html_doc(title, "erp_mono", "g-erp v-mono t-acceptance_record k-company b0", body)
    return f"goods_receipt-{seq}.html", "text/html", "goods_receipt", data


def render_ap_voucher(
    co: CompanyHeader,
    entry_number: str,
    invoice_date: str,
    supplier_name: str,
    invoice_no: str,
    po_no: str,
    amount: float,
    entered_by: str,
    dup_check_result: str,
    dup_overridden_by: str = "None recorded",
    notes: str = "",
    later_adjustments: list[tuple[str, str, str, str]] | None = None,
) -> tuple[str, str, str, bytes]:
    """Render `ap_voucher-<n>.html` matching Practice `g-erp v-form` layout."""
    _ = (entered_by, notes)
    seq = int(entry_number.split("-")[-1])
    adj_rows = (
        [list(r) for r in later_adjustments]
        if later_adjustments
        else [["None recorded", "-", "-", "-"]]
    )
    tbl = _lines_table(
        [
            ("Later adjustment", "l nw main"),
            ("Journal entry", "l nw"),
            ("Posted on", "l nw"),
            ("Amount", "l nw"),
        ],
        adj_rows,
        cls="lines tbl-grid ",
    )
    data = _erp_form_doc(
        co,
        f"Accounts payable voucher {entry_number}",
        "Accounts payable voucher",
        "Journal entry",
        entry_number,
        [
            ("Invoice date", invoice_date),
            ("Supplier", supplier_name, "widec"),
            ("Supplier invoice", invoice_no),
            ("Purchase order", po_no),
            ("Invoice amount", f"{amount:,.2f}"),
            ("Duplicate check result", dup_check_result),
            ("Duplicate check overridden by", dup_overridden_by),
        ],
        middle_html=tbl,
    )
    return f"ap_voucher-{seq}.html", "text/html", "ap_voucher", data


def render_approval_record(
    co: CompanyHeader,
    entry_number: str,
    decided_on: str,
    approved_by: str,
    shown_items: list[str],
    route: str = "standard workflow",
) -> tuple[str, str, str, bytes]:
    """Render `approval_record-<n>.html` matching Practice `g-erp v-form` + `.appr` footer."""
    _ = route
    e = html.escape
    seq = int(entry_number.split("-")[-1])
    tbl = _lines_table(
        [("Item", "r nw"), ("Shown to the approver", "l nw main")],
        [[str(i + 1), item] for i, item in enumerate(shown_items)],
        cls="lines tbl-grid ",
    )
    footer = f'<div class="appr"><div><div class="lb">Approved by</div><div class="vl">{e(approved_by)}</div></div></div>'
    data = _erp_form_doc(
        co,
        f"Approval record {entry_number}",
        "Approval record",
        "Journal entry",
        entry_number,
        [("Decided on", decided_on)],
        middle_html=tbl,
        footer_html=footer,
    )
    return f"approval_record-{seq}.html", "text/html", "approval_record", data


def render_payment_confirmation(
    co: CompanyHeader,
    entry_number: str,
    reference: str,
    value_date: str,
    amount: float,
    beneficiary_name: str,
    beneficiary_account: str,
    beneficiary_bank: str,
) -> tuple[str, str, str, bytes]:
    """Render `payment_confirmation-<n>.html` matching Practice `g-payment v-slip`."""
    e = html.escape
    seq = int(entry_number.split("-")[-1])
    acct_holder_td = f"<td><div>{e(co.name)}</div><div>{e(co.street)}</div><div>{e(co.city)}</div></td>"
    kv = (
        '<table class="kv ">'
        f'<tr><th>Reference</th><td class="nw"><div>{e(reference)}</div></td></tr>'
        f'<tr><th>Value date</th><td class="nw"><div>{e(_fmt_long_date(value_date))}</div></td></tr>'
        f"<tr><th>Account holder</th>{acct_holder_td}</tr>"
        f'<tr><th>Debited account</th><td class="nw"><div>{e(co.company_account)}</div></td></tr>'
        f'<tr><th>Beneficiary name</th><td><div>{e(beneficiary_name)}</div></td></tr>'
        f'<tr><th>Beneficiary account</th><td class="nw"><div>{e(beneficiary_account)}</div></td></tr>'
        f'<tr><th>Beneficiary bank</th><td><div>{e(beneficiary_bank)}</div></td></tr>'
        "</table>"
    )
    body = (
        '<div class="frame">\n'
        '<div class="lockup n-m lk-monogram_circle">\n'
        f'<div class="lk-row"><div class="lk-mark">{_bank_circle_svg(co.primary_bank)}</div>\n'
        f'<div class="lk-text"><div class="lk-name">{e(co.primary_bank)}</div></div></div>\n'
        "</div>\n\n"
        f'<h1>Bank payment confirmation</h1><div class="big">USD {amount:,.2f}</div>'
        '<div class="biglb">Amount debited</div><div class="cut"></div>\n'
        f"{kv}\n\n"
        '<div class="bankaddr"><div class="addr small">\n</div>\n</div>\n</div>'
    )
    data = _html_doc(
        f"Bank payment confirmation {reference}",
        "payment_slip",
        "g-payment v-slip t-payment_confirmation k-bank b0",
        body,
    )
    return f"payment_confirmation-{seq}.html", "text/html", "payment_confirmation", data


def render_wire_instruction(
    co: CompanyHeader,
    entry_number: str,
    wire_ref: str,
    value_date: str,
    amount: float,
    beneficiary_name: str,
    beneficiary_account: str,
    beneficiary_bank: str,
    prepared_by: str,
    approved_by: str,
    purpose: str,
    delegation_note: str = "",
) -> tuple[str, str, str, bytes]:
    """Render `wire_instruction-<n>.html` matching Practice `g-payment v-advice`."""
    _ = delegation_note
    e = html.escape
    seq = int(entry_number.split("-")[-1])
    kv = _kv_table(
        [
            ("Journal entry", entry_number, True),
            ("Voucher", f"JV-{seq:06d}", True),
            ("Debit account", co.company_account, True),
            ("Beneficiary name", beneficiary_name, True),
            ("Beneficiary account", beneficiary_account, True),
            ("Beneficiary bank", beneficiary_bank, True),
            ("Purpose", purpose, False),
            ("Prepared by", prepared_by, False),
            ("Approved by", approved_by, False),
        ],
        cls="kv wide ruled",
    )
    body = (
        f'<header class="top">{_company_lockup(co, _HEX_SVG_34)}\n'
        f'{_addr_block([co.street, co.city, co.reg_no], cls="addr small")}\n</header>\n'
        f'<h1>Wire transfer instruction</h1><div class="under">Wire reference <b>{e(wire_ref)}</b> &nbsp;\u00b7&nbsp; Value date <b>{e(value_date)}</b></div>\n'
        '<div class="hero">\n'
        f'  <div><div class="lb">Amount</div><div class="big">USD {amount:,.2f}</div></div>\n'
        "</div>\n"
        '<div class="grid2">\n'
        f'<div><div class="party "><div class="lb">To</div>{_addr_block([], name=co.primary_bank)}</div></div>'
        f'  <div style="flex:1.6">{kv}</div>\n'
        "</div>\n\n"
        '<div style="margin-top:18pt"></div>'
    )
    data = _html_doc(
        f"Wire transfer instruction {wire_ref}",
        "payment_advice",
        "g-payment v-advice t-payment_confirmation k-company b0",
        body,
    )
    return f"wire_instruction-{seq}.html", "text/html", "wire_instruction", data


def render_bank_statement(
    co: CompanyHeader,
    fiscal_year: int,
    entry_number: str,
    tx_date: str,
    description: str,
    paid_out: str,
    paid_in: str,
    counterparty: str,
    counterparty_account: str,
    account_no: str | None = None,
) -> tuple[str, str, str, bytes]:
    """Render `bank_statement-<fy>-01-01..<fy+1>-01-31_entry_<n>.csv` with CRLF."""
    seq = int(entry_number.split("-")[-1])
    period = f"{fiscal_year}-01-01..{fiscal_year + 1}-01-31"
    data = _csv_bytes(
        [
            ("Record", "Account statement extract"),
            ("Source", co.primary_bank),
            ("Period", period),
            ("Account", account_no or co.company_account),
            ("Period from", f"{fiscal_year}-01-01"),
            ("Period to", f"{fiscal_year + 1}-01-31"),
            ("Filter", f"entry={seq}"),
            ("Items shown", "all 1"),
            ("Opening balance", "-"),
        ],
        ["Date", "Journal entry", "Description", "Paid out", "Paid in", "Balance", "Counterparty", "Account"],
        [[tx_date, entry_number, description, paid_out, paid_in, "-", counterparty, counterparty_account]],
    )
    return f"bank_statement-{period}_entry_{seq}.csv", "text/csv", "bank_statement", data


def render_journal_voucher(
    co: CompanyHeader,
    entry_number: str,
    posting_date: str,
    journal_type: str,
    purpose: str,
    reason: str,
    prepared_by: str,
    approved_by: str,
    approval_route: str,
    lines: list[tuple[str, str, str]],
    reverses_entry: str = "None recorded",
) -> tuple[str, str, str, bytes]:
    """Render `journal_voucher-<n>.csv` with CRLF."""
    seq = int(entry_number.split("-")[-1])
    total = sum(float(d) for _, d, _ in lines if d)
    rows = [list(l) for l in lines] + [["Total", f"{total:.2f}", f"{total:.2f}"]]
    data = _csv_bytes(
        [
            ("Record", "Journal voucher"),
            ("Source", co.name),
            ("Voucher", f"JV-{seq:06d}"),
            ("Posting date", posting_date),
            ("Journal entry", entry_number),
            ("Journal type", journal_type),
            ("Purpose", purpose),
            ("Reason", reason),
            ("Prepared by", prepared_by),
            ("Approved by", approved_by),
            ("Approval route", approval_route),
            ("Approval recorded by", "None recorded"),
            ("Reverses entry", reverses_entry),
        ],
        ["Account", "Debit", "Credit"],
        rows,
    )
    return f"journal_voucher-{seq}.csv", "text/csv", "journal_voucher", data


def render_claim_form(
    co: CompanyHeader,
    entry_number: str,
    claim_no: str,
    submitted_on: str,
    claimant_name: str,
    emp_no: str,
    person_id: str,
    department: str,
    approved_by: str,
    reimbursed_on: str,
    reimbursed_account: str,
    items: list[tuple[str, str, str, float, str]],
) -> tuple[str, str, str, bytes]:
    """Render `claim_form-<n>.html` matching Practice `g-commercial v-classic`."""
    seq = int(entry_number.split("-")[-1])
    total = sum(amt for _, _, _, amt, _ in items)
    ttl_kv = _kv_table([("Claim", claim_no, True), ("Submitted on", submitted_on, True)], cls="kv ")
    pf_kv = _kv_table(
        [
            ("Claimant", claimant_name, True),
            ("Employee number", emp_no, True),
            ("Person ID", person_id, True),
            ("Department", department, True),
            ("Approved by", approved_by, False),
            ("Reimbursed on", reimbursed_on, True),
            ("Reimbursed to account", reimbursed_account, True),
            ("Later adjustments", "None recorded", True),
        ],
        cls="kv wide ruled",
    )
    rows = [
        [str(i), cat, merch, d, f"{amt:,.2f}", note]
        for i, (d, cat, merch, amt, note) in enumerate(items, start=1)
    ]
    tbl = _lines_table(
        [
            ("Line", "r nw"),
            ("Category", "l nw"),
            ("Merchant", "l nw"),
            ("Expense date", "l nw"),
            ("Claimed", "r nw"),
            ("Note", "l wrap main"),
        ],
        rows,
        cls="lines tbl-filled ",
    )
    body = (
        '<header class="top">\n'
        f'  <div class="from">{_company_lockup(co, _HEX_SVG_36)}\n'
        f'{_addr_block([co.street, co.city, co.reg_no], cls="addr small")}\n</div>\n'
        f'  <div class="ttl"><h1>Expense claim form</h1>{ttl_kv}</div>\n'
        "</header>\n"
        f'<div class="parties">\n<div class="pf-fields">{pf_kv}</div></div>\n'
        '<div class="intro-wrap"></div>\n'
        f"{tbl}\n\n"
        f'<table class="totals "><tr class="grand"><th>Total claimed</th><td>USD {total:,.2f}</td></tr></table>\n'
        '<div style="margin-top:16pt"></div>'
    )
    data = _html_doc(
        f"Expense claim form {claim_no}",
        "commercial_classic",
        "g-commercial v-classic t-generic k-company b0",
        body,
    )
    return f"claim_form-{seq}.html", "text/html", "claim_form", data


def render_expense_receipt(
    co: CompanyHeader,
    entry_number: str,
    idx: int,
    receipt_no: str,
    receipt_date: str,
    merchant: str,
    merchant_addr: str,
    paid_by: str,
    amount: float,
    description: str,
) -> tuple[str, str, str, bytes]:
    """Render `expense_receipt-<n>.<idx>.html` matching Practice `g-receipt v-slip`."""
    _ = co
    e = html.escape
    seq = int(entry_number.split("-")[-1])
    sub = round(amount / 1.06, 2)
    tax = round(amount - sub, 2)
    addr_divs = "".join(f"<div>{e(p)}</div>" for p in _split_addr(merchant_addr))
    body = (
        '<div class="c">\n'
        f'{_RECEIPT_SVG}<div class="name">{e(merchant)}</div>\n'
        f"{addr_divs}</div>\n"
        '<div class="dash"></div>\n'
        '<div class="c ttl">Receipt</div><table>\n'
        f'<tr><td>Receipt No.</td><td class="a">{e(receipt_no)}</td></tr>'
        f'<tr><td>Date</td><td class="a">{e(_fmt_receipt_date(receipt_date))}</td></tr>'
        f'<tr><td>Paid by</td><td class="a">{e(paid_by)}</td></tr></table>\n'
        '<div class="dash"></div>\n'
        f'<table>\n<tr><td>{e(description)}</td><td class="a">{sub:,.2f}</td></tr>\n</table>\n'
        '<div class="dash"></div>\n'
        f'<table><tr class="tot"><td>Tax</td><td class="a">{tax:,.2f}</td></tr>'
        f'<tr class="tot grand"><td>Total</td><td class="a">USD {amount:,.2f}</td></tr></table>\n\n\n'
        '<div class="foot">Synthetic challenge record</div>'
    )
    data = _html_doc(
        f"Receipt {receipt_no}",
        "receipt",
        "g-receipt v-slip t-expense_receipt k-company b1",
        body,
    )
    return f"expense_receipt-{seq}.{idx}.html", "text/html", "expense_receipt", data


def render_expense_claims_list(
    co: CompanyHeader,
    person_id: str,
    emp_name: str,
    emp_no: str,
    claims: list[tuple[str, str, str, float, str, str]],
) -> tuple[str, str, str, bytes]:
    """Render `expense_claims_list-<pid>.csv` matching Practice exact 6 columns & CRLF."""
    data = _csv_bytes(
        [
            ("Record", "Expense claims by employee"),
            ("Source", co.name),
            ("Employee number", emp_no),
            ("Name", emp_name),
            ("Person ID", person_id),
            ("Page", "1"),
            ("Further pages", "no"),
        ],
        ["Claim", "Submitted on", "Amount", "Approved by", "Reimbursed on", "Journal entry"],
        [[c, sub_d, f"{amt:.2f}", appr, reimb_d, je] for c, sub_d, je, amt, appr, reimb_d in claims],
    )
    return f"expense_claims_list-{person_id}.csv", "text/csv", "expense_claims_list", data


def render_personnel_file(
    co: CompanyHeader,
    person_id: str,
    emp_name: str,
    emp_no: str,
    title: str,
    department: str,
    site: str,
    manager: str,
    hire_date: str,
    leave_date: str,
    salary_account: str,
    notes: str = "",
    expense_account: str | None = None,
    home_address: str = "",
    monthly_pay: float = 5240.00,
) -> tuple[str, str, str, bytes]:
    """Render `personnel_file-<pid>.html` matching Practice `g-hr v-form` layout."""
    _ = notes
    e = html.escape
    role_val = "field" if "field" in department.lower() or "field" in title.lower() else "staff"
    addr_val = home_address or f"3515 Granary Road; {co.city}"
    kv = _kv_table(
        [
            ("Employee", emp_name, True),
            ("Person ID", person_id, True),
            ("Title", title, False),
            ("Department", department, True),
            ("Role", role_val, True),
            ("Site", site, True),
            ("Manager", manager or "None recorded", False),
            ("Hire date", hire_date, True),
            ("Leave date", leave_date if leave_date and leave_date != "Active" else "None recorded", True),
            ("Approval limit", "0.00", True),
            ("Home address", addr_val, False),
            ("Payroll account", salary_account, True),
            ("Expense reimbursement account", expense_account or salary_account, True),
            ("Monthly gross pay", f"{monthly_pay:,.2f}", True),
        ],
        cls="kv ",
    )
    t_contacts = _lines_table(
        [("Contact", "l nw"), ("Relationship", "l nw"), ("Address", "l nw main")],
        [["None recorded", "-", "-"]],
        cls="lines tbl-grid ",
    )
    t_actions = _lines_table(
        [("HR action", "l nw main"), ("Effective on", "l nw"), ("Amount", "l nw"), ("Reference", "l nw")],
        [["None recorded", "-", "-", "-"]],
        cls="lines tbl-grid ",
    )
    body = (
        f'<div class="rh">{e(co.name)} \u00b7 Personnel file \u00b7 {e(emp_no)}</div>\n'
        f'<header class="hd"><div><div class="co">{e(co.name)}</div>'
        f'<div class="addr small">{e(co.street)} \u00b7 {e(co.city)} \u00b7 {e(co.reg_no)}\n</div></div>'
        f'<div class="ref"><div>Employee number {e(emp_no)}</div></div></header>\n'
        "<h1>Personnel file</h1>\n\n"
        f"{kv}\n\n\n"
        '<div style="margin-top:14pt">\n\n'
        f'<section class="sec">\n<h3>Emergency contacts and household</h3>\n{t_contacts}\n</section>\n'
        f'<section class="sec">\n<h3>HR actions</h3>\n{t_actions}\n</section>\n'
        "</div>"
    )
    data = _html_doc(
        f"Personnel file {emp_no}",
        "hr",
        "g-hr v-form t-personnel_file k-company b0",
        body,
    )
    return f"personnel_file-{person_id}.html", "text/html", "personnel_file", data


def render_sales_order(
    co: CompanyHeader,
    entry_number: str,
    so_no: str,
    customer_name: str,
    customer_id: str,
    cpo_ref: str,
    sales_rep: str,
    billing_override_by: str,
    items: list[tuple[str, str, int, float]],
) -> tuple[str, str, str, bytes]:
    """Render `sales_order-<n>.html` matching Practice `g-erp v-form` layout."""
    seq = int(entry_number.split("-")[-1])
    total = sum(q * p for _, _, q, p in items)
    rows = [[c, d, f"{q} each", f"{p:,.2f}", f"{q * p:,.2f}"] for c, d, q, p in items]
    tbl = _lines_table(
        [
            ("Item", "l nw"),
            ("Description", "l nw main"),
            ("Quantity", "l nw"),
            ("Unit price", "r nw"),
            ("Amount", "r nw"),
        ],
        rows,
        cls="lines tbl-grid ",
    )
    middle = f'{tbl}\n\n<table class="totals "><tr class="grand"><th>Net order value</th><td>USD {total:,.2f}</td></tr></table>'
    data = _erp_form_doc(
        co,
        f"Sales order release record {so_no}",
        "Sales order release record",
        "Sales order",
        so_no,
        [
            ("Customer", f"{customer_name} ({customer_id})", "widec"),
            ("Customer order reference", cpo_ref),
            ("Order type", "goods"),
            ("Sales representative", sales_rep),
            ("Billing release overridden by", billing_override_by),
        ],
        middle_html=middle,
    )
    return f"sales_order-{seq}.html", "text/html", "sales_order", data


def render_dispatch_record(
    co: CompanyHeader,
    entry_number: str,
    so_no: str,
    invoice_no: str,
    dn_no: str,
    shipped_on: str,
    site: str,
    dn_entry_number: str,
) -> tuple[str, str, str, bytes]:
    """Render `dispatch_record-<n>.csv` with CRLF."""
    seq = int(entry_number.split("-")[-1])
    data = _csv_bytes(
        [
            ("Record", "Warehouse dispatch log extract"),
            ("Source", co.name),
            ("Sales order", so_no),
            ("Customer invoice", invoice_no),
            ("Order type", "goods"),
        ],
        ["Delivery note", "Shipped on", "Carrier", "Site", "Journal entry"],
        [[dn_no, shipped_on, "Collect", site, dn_entry_number]],
    )
    return f"dispatch_record-{seq}.csv", "text/csv", "dispatch_record", data


def render_customer_invoice(
    co: CompanyHeader,
    entry_number: str,
    invoice_no: str,
    invoice_date: str,
    customer_name: str,
    so_no: str,
    amount: float,
    terms_note: str,
    customer_id: str = "",
    customer_addr: str = "",
    cpo_ref: str = "",
    terms_days: int = 45,
    delivery_terms: str = "DDP buyer site",
    line_items: list[tuple[str, str, int, float]] | None = None,
    as_pdf: bool = False,
) -> tuple[str, str, str, bytes]:
    """Render `customer_invoice-<n>.html` (or `.pdf`) matching Practice `g-commercial v-classic`."""
    seq = int(entry_number.split("-")[-1])
    if as_pdf:
        lines = [
            f"{co.name} - Customer Invoice {invoice_no}",
            f"Address: {co.street}, {co.city} ({co.reg_no})",
            f"Invoice No.: {invoice_no}",
            f"Invoice Date: {invoice_date}",
            f"Sales Order: {so_no}",
            f"Bill To: {customer_name}",
            f"Total Amount: USD {amount:,.2f}",
            f"Payment Terms: {terms_note}",
        ]
        return (
            f"customer_invoice-{seq}.pdf",
            "application/pdf",
            "customer_invoice",
            write_text_pdf("\n".join(lines), title=f"Invoice {invoice_no}"),
        )
    net = round(amount / 1.065, 2)
    tax = round(amount - net, 2)
    items = line_items or [("P-01", "Precision assembly unit", 1, net)]
    ttl_kv = _kv_table([("No.", invoice_no, True), ("Date", invoice_date, True)], cls="kv ")
    pf_kv = _kv_table(
        [
            ("Customer ID", customer_id or "-", True),
            ("Sales order", so_no, True),
            ("Customer order reference", cpo_ref or "-", True),
            ("Payment terms", f"{terms_days} days", True),
            ("Delivery terms", delivery_terms, True),
        ],
        cls="kv ",
    )
    rows = [[code, desc, f"{qty} each", f"{price:,.2f}", f"{qty * price:,.2f}"] for code, desc, qty, price in items]
    tbl = _lines_table(
        [
            ("Item", "l nw"),
            ("Description", "l nw main"),
            ("Quantity", "l nw"),
            ("Unit price", "r nw"),
            ("Amount", "r nw"),
        ],
        rows,
        cls="lines tbl-filled ",
    )
    body = (
        '<header class="top">\n'
        f'  <div class="from">{_company_lockup(co, _HEX_SVG_36)}\n'
        f'{_addr_block([co.street, co.city, co.reg_no], cls="addr small")}\n</div>\n'
        f'  <div class="ttl"><h1>Invoice</h1>{ttl_kv}</div>\n'
        "</header>\n"
        '<div class="parties">\n'
        f'<div><div class="party "><div class="lb">Bill to</div>{_addr_block(_split_addr(customer_addr) if customer_addr else [], name=customer_name)}</div></div>'
        f'<div class="pf-fields">{pf_kv}</div></div>\n'
        '<div class="intro-wrap"></div>\n'
        f"{tbl}\n\n"
        f'<table class="totals "><tr class=""><th>Net</th><td>{net:,.2f}</td></tr>'
        f'<tr class=""><th>Sales tax</th><td>{tax:,.2f}</td></tr>'
        f'<tr class="grand"><th>Total</th><td>USD {amount:,.2f}</td></tr></table>\n'
        '<div style="margin-top:16pt"></div>'
    )
    data = _html_doc(
        f"Invoice {invoice_no}",
        "commercial_classic",
        "g-commercial v-classic t-invoice k-company b0",
        body,
    )
    return f"customer_invoice-{seq}.html", "text/html", "customer_invoice", data


def render_credit_note(
    co: CompanyHeader,
    entry_number: str,
    cn_no: str,
    cn_date: str,
    customer_id: str,
    customer_name: str,
    customer_addr: str,
    orig_invoice_no: str,
    amount: float,
    reason: str = "goods returned",
) -> tuple[str, str, str, bytes]:
    """Render `credit_note-<n>.html` matching Practice `g-commercial v-classic`."""
    seq = int(entry_number.split("-")[-1])
    ttl_kv = _kv_table([("No.", cn_no, True), ("Date", cn_date, True)], cls="kv ")
    pf_kv = _kv_table(
        [
            ("Customer ID", customer_id, True),
            ("Customer invoice", orig_invoice_no, True),
            ("Reason", reason, True),
        ],
        cls="kv ",
    )
    tbl = _lines_table(
        [("Description", "l wrap main"), ("Amount", "r nw")],
        [[f"Credit against invoice {orig_invoice_no}", f"{amount:,.2f}"]],
        cls="lines tbl-filled ",
    )
    body = (
        '<header class="top">\n'
        f'  <div class="from">{_company_lockup(co, _HEX_SVG_36)}\n'
        f'{_addr_block([co.street, co.city, co.reg_no], cls="addr small")}\n</div>\n'
        f'  <div class="ttl"><h1>Credit note</h1>{ttl_kv}</div>\n'
        "</header>\n"
        '<div class="parties">\n'
        f'<div><div class="party "><div class="lb">Bill to</div>{_addr_block(_split_addr(customer_addr), name=customer_name)}</div></div>'
        f'<div class="pf-fields">{pf_kv}</div></div>\n'
        '<div class="intro-wrap"></div>\n'
        f"{tbl}\n\n"
        f'<table class="totals "><tr class="grand"><th>Amount credited</th><td>USD {amount:,.2f}</td></tr></table>\n'
        '<div style="margin-top:16pt"></div>'
    )
    data = _html_doc(
        f"Credit note {cn_no}",
        "commercial_classic",
        "g-commercial v-classic t-invoice k-company b0",
        body,
    )
    return f"credit_note-{seq}.html", "text/html", "credit_note", data


def render_customer_master(
    co: CompanyHeader,
    customer_id: str,
    customer_name: str,
    bank_account: str,
    terms_days: int,
    reg_no: str,
    address: str,
    account_rep: str,
) -> tuple[str, str, str, bytes]:
    """Render `customer_master-<customer_id>.csv` with CRLF."""
    data = _csv_bytes(
        [
            ("Record", "Customer master data"),
            ("Source", co.name),
            ("Number", customer_id),
        ],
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
        [[customer_id, customer_name, bank_account, str(terms_days), reg_no, address, address, "DDP buyer site", account_rep]],
    )
    return f"customer_master-{customer_id}.csv", "text/csv", "customer_master", data


def render_contract_file(
    co: CompanyHeader,
    customer_id: str,
    customer_name: str,
    effective_date: str,
    billing_clause: str,
    contract_ref: str = "",
    contract_type: str = "",
    term_end: str = "",
    contract_value: float = 0.0,
    company_signer: str = "",
    customer_signer: str = "",
    as_pdf: bool = False,
) -> tuple[str, str, str, bytes]:
    """Render `contract_file-<customer_id>.html` (or `.pdf`) matching Practice `g-contract`."""
    e = html.escape
    if as_pdf:
        lines = [
            f"Customer contract file - {co.name} and {customer_name}",
            f"Party ID {customer_id}",
            f"Reference: {contract_ref or 'None recorded'}",
            f"Contract type: {contract_type or '-'}",
            f"Signed on: {effective_date}",
            f"Billing: {billing_clause or '-'}",
        ]
        return (
            f"contract_file-{customer_id}.pdf",
            "application/pdf",
            "contract_file",
            write_text_pdf("\n".join(lines), title=f"Customer contract file {customer_id}"),
        )
    if contract_ref:
        tbl = _lines_table(
            [
                ("Reference", "l nw"),
                ("Contract type", "l nw main"),
                ("Signed on", "l nw"),
                ("Term start", "l nw"),
                ("Term end", "l nw"),
                ("Contract value", "r nw"),
            ],
            [[contract_ref, contract_type or "supply", effective_date, effective_date, term_end or "-", f"{contract_value:,.2f}"]],
            cls="lines tbl-ruled ",
        )
        sec_kv = _kv_table(
            [
                ("Billing", billing_clause or "on dispatch", False),
                ("Delivery", "within 30 days of invoice", False),
                ("Title", "passes on delivery", True),
                ("Cancellation", "before dispatch with full credit", False),
                (f"Signed for {co.name}", company_signer or "-", True),
                (f"Signed for {customer_name}", customer_signer or "-", True),
            ],
            cls="kv ",
        )
        sec_html = f'<section class="sec">\n<h3>{e(contract_ref)} - {e((contract_type or "supply").replace("_", " "))}</h3>\n{sec_kv}\n</section>'
    else:
        tbl = _lines_table(
            [
                ("Reference", "l nw main"),
                ("Contract type", "l nw"),
                ("Signed on", "l nw"),
                ("Term start", "l nw"),
                ("Term end", "l nw"),
                ("Contract value", "l nw"),
            ],
            [["None recorded", "-", "-", "-", "-", "-"]],
            cls="lines tbl-ruled ",
        )
        sec_html = ""
    body = (
        f'<header class="hd">{_company_lockup(co, _HEX_SVG_28)}\n'
        f'<div class="num">Party ID {e(customer_id)}</div></header>\n'
        '<h1>Customer contract file</h1><div class="cols">\n'
        f'<div>{_addr_block([co.street, co.city, co.reg_no], name=co.name)}</div>'
        f'<div>{_addr_block([], name=customer_name)}</div></div>\n'
        f'<div class="body" style="margin-top:16pt">\n\n\n{tbl}\n\n\n{sec_html}\n</div>'
    )
    data = _html_doc(
        f"Customer contract file {customer_id}",
        "contract",
        "g-contract v-modern t-contract k-company b0",
        body,
    )
    return f"contract_file-{customer_id}.html", "text/html", "contract_file", data


def render_supplier_contract_file(
    co: CompanyHeader,
    supplier_id: str,
    supplier_name: str,
    effective_date: str,
    terms_days: int,
    clause_text: str,
    contract_ref: str = "",
    contract_type: str = "framework",
    term_end: str = "",
    contract_value: float = 0.0,
    company_signer: str = "",
    supplier_signer: str = "",
) -> tuple[str, str, str, bytes]:
    """Render `supplier_contract_file-<supplier_id>.html` matching Practice `g-contract`."""
    _ = terms_days
    e = html.escape
    if contract_ref:
        tbl = _lines_table(
            [
                ("Reference", "l nw"),
                ("Contract type", "l nw"),
                ("Signed on", "l nw main"),
                ("Term start", "l nw"),
                ("Term end", "l nw"),
                ("Contract value", "r nw"),
            ],
            [[contract_ref, contract_type, effective_date, effective_date, term_end or "-", f"{contract_value:,.2f}"]],
            cls="lines tbl-ruled ",
        )
        sec_kv = _kv_table(
            [
                ("Pricing", clause_text or "catalogue prices fixed for the term", False),
                ("Ordering", "purchase order per call-off", False),
                ("Payment", "per supplier terms", True),
                ("Termination", "90 days notice", True),
                (f"Signed for {co.name}", company_signer or "-", True),
                (f"Signed for {supplier_name}", supplier_signer or "-", True),
            ],
            cls="kv ",
        )
        sec_html = f'<section class="sec">\n<h3>{e(contract_ref)} - {e(contract_type.replace("_", " "))}</h3>\n{sec_kv}\n</section>'
    else:
        tbl = _lines_table(
            [
                ("Reference", "l nw main"),
                ("Contract type", "l nw"),
                ("Signed on", "l nw"),
                ("Term start", "l nw"),
                ("Term end", "l nw"),
                ("Contract value", "l nw"),
            ],
            [["None recorded", "-", "-", "-", "-", "-"]],
            cls="lines tbl-ruled ",
        )
        sec_html = ""
    body = (
        f'<header class="hd">{_company_lockup(co, _HEX_SVG_28)}\n'
        f'<div class="num">Party ID {e(supplier_id)}</div></header>\n'
        '<h1>Supplier contract file</h1><div class="cols">\n'
        f'<div>{_addr_block([co.street, co.city, co.reg_no], name=co.name)}</div>'
        f'<div>{_addr_block([], name=supplier_name)}</div></div>\n'
        f'<div class="body" style="margin-top:16pt">\n\n\n{tbl}\n\n\n{sec_html}\n</div>'
    )
    data = _html_doc(
        f"Supplier contract file {supplier_id}",
        "contract",
        "g-contract v-modern t-contract k-company b0",
        body,
    )
    return f"supplier_contract_file-{supplier_id}.html", "text/html", "supplier_contract_file", data


def render_payment_instruction(
    co: CompanyHeader,
    entry_number: str,
    pay_ref: str,
    payment_date: str,
    payment_run: str,
    supplier_label: str,
    invoice_no: str,
    po_no: str,
    beneficiary_account: str,
    amount: float,
    keyed_manually_by: str = "None recorded",
) -> tuple[str, str, str, bytes]:
    """Render `payment_instruction-<n>.html` matching Practice `g-erp v-form`."""
    seq = int(entry_number.split("-")[-1])
    data = _erp_form_doc(
        co,
        f"Payment run instruction {pay_ref}",
        "Payment run instruction",
        "Payment reference",
        pay_ref,
        [
            ("Payment date", payment_date),
            ("Journal entry", entry_number),
            ("Payment run", payment_run),
            ("Supplier", supplier_label, "widec"),
            ("Supplier invoice", invoice_no),
            ("Purchase order", po_no),
            ("Beneficiary account", beneficiary_account),
            ("Beneficiary account keyed manually by", keyed_manually_by),
            ("Amount", f"{amount:,.2f}"),
        ],
    )
    return f"payment_instruction-{seq}.html", "text/html", "payment_instruction", data


def render_asset_record(
    co: CompanyHeader,
    entry_number: str,
    po_no: str,
    invoice_no: str,
    in_service_date: str,
    cost: float,
    life_months: int = 120,
    serial_no: str = "",
) -> tuple[str, str, str, bytes]:
    """Render `asset_record-<n>.html` matching Practice `g-erp v-form`."""
    seq = int(entry_number.split("-")[-1])
    asset_id = f"FA-{seq:07d}"
    serial = serial_no or f"SN-{seq + 4000000:08d}"
    tbl = _lines_table(
        [
            ("Asset", "l nw"),
            ("Serial", "l nw main"),
            ("In service", "l nw"),
            ("Cost", "r nw"),
            ("Life (months)", "r nw"),
        ],
        [[asset_id, serial, in_service_date, f"{cost:,.2f}", str(life_months)]],
        cls="lines tbl-grid ",
    )
    data = _erp_form_doc(
        co,
        f"Fixed asset register entry {po_no}",
        "Fixed asset register entry",
        "Purchase order",
        po_no,
        [("Supplier invoice", invoice_no)],
        middle_html=tbl,
    )
    return f"asset_record-{seq}.html", "text/html", "asset_record", data


def render_bonus_plan_statement(
    co: CompanyHeader,
    person_id: str,
    emp_name: str,
    emp_no: str,
    title: str,
    fiscal_year: int,
    target: float,
    booked: float,
    payout: float,
) -> tuple[str, str, str, bytes]:
    """Render `bonus_plan_statement-<pid>.csv` with CRLF."""
    data = _csv_bytes(
        [
            ("Record", "Incentive plan statement"),
            ("Source", co.name),
            ("Employee number", emp_no),
            ("Employee", emp_name),
            ("Person ID", person_id),
            ("Title", title),
            ("Department", "Sales"),
        ],
        ["Plan", "Period", "Target", "Booked", "Payout", "Paid in"],
        [[
            "Q4 sales plan",
            f"{fiscal_year}-Q4",
            f"{target:.2f}",
            f"{booked:.2f}",
            f"{payout:.2f}",
            f"{fiscal_year + 1}-01",
        ]],
    )
    return f"bonus_plan_statement-{person_id}.csv", "text/csv", "bonus_plan_statement", data


def render_stock_count_sheet(
    co: CompanyHeader,
    sc_doc: str,
    counted_on: str,
    site_label: str,
    counted_by: str,
    entry_number: str,
    items: list[tuple[str, str, int, int, float]],
) -> tuple[str, str, str, bytes]:
    """Render `stock_count_sheet-<sc_doc>.html` matching Practice `g-erp v-form`."""
    rows = []
    net_var = 0.0
    for code, desc, book_q, cnt_q, ucost in items:
        var_val = round((cnt_q - book_q) * ucost, 2)
        net_var = round(net_var + var_val, 2)
        rows.append([code, desc, str(book_q), str(cnt_q), f"{ucost:,.2f}", f"{var_val:,.2f}"])
    tbl = _lines_table(
        [
            ("Item", "l nw"),
            ("Description", "l wrap main"),
            ("Book quantity", "r nw"),
            ("Counted quantity", "r nw"),
            ("Unit cost", "r nw"),
            ("Variance", "r nw"),
        ],
        rows,
        cls="lines tbl-grid ",
    )
    middle = f'{tbl}\n\n<table class="totals "><tr class="grand"><th>Net variance</th><td>USD {net_var:,.2f}</td></tr></table>'
    data = _erp_form_doc(
        co,
        f"Stock count sheet {sc_doc}",
        "Stock count sheet",
        "Count",
        sc_doc,
        [
            ("Counted on", counted_on),
            ("Site", site_label, "widec"),
            ("Counted by", counted_by),
            ("Adjustment journal", entry_number),
        ],
        middle_html=middle,
    )
    return f"stock_count_sheet-{sc_doc}.html", "text/html", "stock_count_sheet", data


def render_stock_movements(
    co: CompanyHeader,
    fiscal_year: int,
    item_codes: list[str],
    movements: list[tuple[str, str, str, str, int, str, str]],
) -> tuple[str, str, str, bytes]:
    """Render `stock_movements-<period>_item_<codes>.csv` with CRLF."""
    period = f"{fiscal_year}-01-01..{fiscal_year + 1}-01-31"
    codes_str = ",".join(item_codes)
    slug = "_".join(item_codes[:8])[:60]
    rows = (
        [[d, mv, site, it, str(q), doc, je] for d, mv, site, it, q, doc, je in movements]
        if movements
        else [["None recorded", "-", "-", "-", "-", "-", "-"]]
    )
    data = _csv_bytes(
        [
            ("Record", "Stock movement listing"),
            ("Source", co.name),
            ("Period", period),
            ("Period from", f"{fiscal_year}-01-01"),
            ("Period to", f"{fiscal_year + 1}-01-31"),
            ("Filter", f"item={codes_str}"),
            ("Page", "1"),
            ("Further pages", "no"),
        ],
        ["Date", "Movement", "Site", "Item", "Quantity", "Document", "Journal entry"],
        rows,
    )
    return f"stock_movements-{period}_item_{slug}.csv", "text/csv", "stock_movements", data


def render_incentive_statement(
    co: CompanyHeader,
    person_id: str,
    emp_name: str,
    emp_no: str,
    title: str,
    fiscal_year: int,
    target: float,
    booked: float,
    payout: float,
    credited_invoice: str,
    credited_amount: float,
    credit_entry: str,
    credited_on: str,
) -> tuple[str, str, str, bytes]:
    """Render `incentive_statement-<pid>.csv` matching Practice exact 2-table CRLF layout."""
    prior_booked = round(target * 0.96, 2)
    cred_rows = (
        [[f"{fiscal_year}-Q4", credited_invoice, f"{credited_amount:.2f}", credit_entry, credited_on]]
        if credited_amount > 0 and credited_invoice != "None recorded"
        else [["None recorded", "-", "-", "-", "-"]]
    )
    data = _csv_bytes(
        [
            ("Record", "Incentive statement with credited invoices"),
            ("Source", co.name),
            ("Employee number", emp_no),
            ("Employee", emp_name),
            ("Person ID", person_id),
            ("Title", title),
            ("Department", "Sales"),
        ],
        [
            "Period",
            "Prior year booked",
            "Target",
            "Booked",
            "Payout",
            "Paid in",
            "Credited after the period",
            "Clawback due",
            "Clawback period",
        ],
        [[
            f"{fiscal_year}-Q4",
            f"{prior_booked:.2f}",
            f"{target:.2f}",
            f"{booked:.2f}",
            f"{payout:.2f}",
            f"{fiscal_year + 1}-01",
            f"{credited_amount:.2f}",
            "0.00",
            "None recorded",
        ]],
        extra_sections=[(
            "Invoices credited after the period",
            ["Period", "Invoice", "Net amount", "Credit note journal", "Credited on"],
            cred_rows,
        )],
    )
    return f"incentive_statement-{person_id}.csv", "text/csv", "incentive_statement", data
