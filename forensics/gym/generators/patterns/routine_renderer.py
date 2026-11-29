"""On-demand routine PBC bundle renderer for any ledger entry in a generated case.

Overview:
    Provides ``RoutineBundleRenderer`` and ``render_routine_bundle(entry_number)``
    so the gym's local API (or any test/evaluator) can serve a complete,
    journal-consistent PBC document packet for ANY ``Entry number`` in
    ``ledger.csv.gz``, even when that routine entry was not materialized on disk
    under ``documents/``.

Use Cases:
    - Bound to a case directory via ``bind_routine_case(case_dir)`` or
      ``AUDIT_CLUE_CASE_DIR`` and called as ``render_routine_bundle(entry_number)``.
    - Instantiated directly as ``RoutineBundleRenderer(case_dir)``.
"""

from __future__ import annotations

import csv
import datetime as dt
import gzip
import hashlib
import json
import os
import random
import re
import uuid
from collections import defaultdict
from pathlib import Path
from typing import Any

from forensics.case_schema import LEDGER_FIELDS, resolve_headers
from forensics.gym.generators.patterns.company import (
    CompanyWorld,
    Customer,
    Employee,
    Supplier,
    build_company_world,
)
from forensics.gym.generators.patterns.pbc_documents import (
    emit_ap_packet,
    emit_expense_packet,
    emit_general_wire_packet,
    emit_inventory_count_packet,
    emit_payroll_packet,
    emit_sales_cn_packet,
    emit_sales_invoice_packet,
    entry_num_suffix,
    make_approval_record_html,
    make_bank_statement_csv,
    make_change_history_csv,
    make_correspondence_html,
    make_dispatch_record_csv,
    make_journal_voucher_csv,
    make_stock_movements_csv,
)

_INV_REF_RE = re.compile(r"\binv\s+([A-Za-z0-9._-]+)\b")
_EMP_NO_RE = re.compile(r"\bemployee\s+([A-Za-z0-9_-]+)\b")
_BOUND_CASE_DIR: Path | None = None
_RENDERER_CACHE: dict[str, "RoutineBundleRenderer"] = {}


def bind_routine_case(case_dir: str | Path) -> "RoutineBundleRenderer":
    """Bind a default ``case_dir`` for 1-argument ``render_routine_bundle(entry_number)`` calls."""
    global _BOUND_CASE_DIR
    resolved = Path(case_dir).resolve()
    _BOUND_CASE_DIR = resolved
    key = str(resolved)
    if key not in _RENDERER_CACHE:
        _RENDERER_CACHE[key] = RoutineBundleRenderer(resolved)
    return _RENDERER_CACHE[key]


class RoutineBundleRenderer:
    """Lazy, deterministic on-demand PBC bundle renderer for any ``patterns`` case directory."""

    def __init__(self, case_dir: str | Path) -> None:
        """Load case metadata, reconstruct ``CompanyWorld``, and index ``ledger.csv.gz``."""
        self.case_dir = Path(case_dir).resolve()
        case_json = json.loads((self.case_dir / "case.json").read_text(encoding="utf-8"))
        self.seed: int = int(case_json["seed"])
        total_lines: int = int(case_json["ledger_lines"])
        self.scale: int = 10 if total_lines >= 500_000 else 1
        chart_arg = str(case_json.get("chart_convention") or case_json.get("chart_mode") or "practice")
        columns_arg = str(case_json.get("columns_mode") or "contract")
        self.date_format: str = str(case_json.get("ledger_date_format") or "%m/%d/%Y")
        self.world: CompanyWorld = build_company_world(
            seed=self.seed,
            scale=self.scale,
            chart=chart_arg,
            columns=columns_arg,
        )
        self.chart = self.world.chart
        self.id_style = self.chart.ids

        manifest_path = self.case_dir / "documents" / "manifest.json"
        self._disk_manifest: dict[str, list[dict[str, str]]] = (
            json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.is_file() else {}
        )

        self._sup_by_name: dict[str, Supplier] = {s.name: s for s in self.world.suppliers}
        self._cust_by_name: dict[str, Customer] = {c.name: c for c in self.world.customers}
        self._emp_by_eno: dict[str, Employee] = {e.employee_no: e for e in self.world.employees}
        self._non_ap_by_name: dict[str, dict[str, str]] = {c["name"]: c for c in self.world.non_ap_counterparties}

        self._entries: dict[str, dict[str, Any]] = {}
        self._ap_by_inv_doc: dict[str, str] = {}
        self._cd_by_inv_doc: dict[str, str] = {}
        self._dn_by_inv_doc: dict[str, str] = {}
        self._sales_by_inv_doc: dict[str, str] = {}
        self._emp_claims: dict[str, list[list[str]]] = defaultdict(list)

        self._index_ledger()

    def _index_ledger(self) -> None:
        """Index ledger entries and cross-entry document links in a single streaming pass."""
        ledger_path = self.case_dir / "ledger.csv.gz"
        chart = self.chart
        id_style = self.id_style
        with gzip.open(ledger_path, "rt", encoding="utf-8", newline="") as fh:
            reader = csv.DictReader(fh)
            col_map = resolve_headers(list(reader.fieldnames or ()), LEDGER_FIELDS)
            c_eno = col_map.get("Entry number", "Entry number")
            c_dr = col_map.get("Debit", "Debit")
            c_cr = col_map.get("Credit", "Credit")
            c_acct = col_map.get("Account", "Account")
            c_dt = col_map.get("Posting date", "Posting date")
            c_src = col_map.get("Source", "Source")
            c_doc = col_map.get("Document number", "Document number")
            c_memo = col_map.get("Memo", "Memo")
            c_prep = col_map.get("Preparer", "Preparer")
            c_pid = col_map.get("Preparer ID", "Preparer ID")
            c_app = col_map.get("Approver", "Approver")
            c_aid = col_map.get("Approver ID", "Approver ID")
            for row in reader:
                eno = row[c_eno]
                dr = float(row[c_dr]) if row[c_dr] else 0.0
                cr = float(row[c_cr]) if row[c_cr] else 0.0
                acode = chart.parse_ledger_account(row[c_acct])
                rec = self._entries.get(eno)
                if rec is None:
                    pdt = dt.datetime.strptime(row[c_dt], self.date_format).date()
                    raw_src = row[c_src]
                    doc_val = row[c_doc]
                    memo_val = row[c_memo]
                    rec = {
                        "entry_no": eno,
                        "posting_date": pdt,
                        "source": raw_src,
                        "canonical_source": chart.reverse_journal(raw_src, doc_no=doc_val, memo=memo_val),
                        "doc_no": doc_val,
                        "memo": memo_val,
                        "preparer": row[c_prep],
                        "preparer_id": row[c_pid],
                        "approver": row[c_app],
                        "approver_id": row[c_aid],
                        "lines": [],
                        "debit_total": 0.0,
                    }
                    self._entries[eno] = rec
                rec["lines"].append((acode, dr, cr))
                rec["debit_total"] = round(rec["debit_total"] + dr, 2)

        sinv_for_re = re.compile(rf"\bfor\s+({re.escape(id_style.sales_inv_prefix)}\d+)\b")
        for eno, rec in self._entries.items():
            src = rec["canonical_source"]
            doc_no = rec["doc_no"]
            memo = rec["memo"]
            if src == "Accounts Payable" and not doc_no.startswith(id_style.rev_prefix):
                self._ap_by_inv_doc[doc_no] = eno
            elif src == "Cash Disbursements":
                m = _INV_REF_RE.search(memo)
                if m:
                    self._cd_by_inv_doc[m.group(1)] = eno
            elif src == "Sales" and doc_no.startswith(id_style.sales_inv_prefix):
                self._sales_by_inv_doc[doc_no] = eno
            elif src == "Inventory" and doc_no.startswith(id_style.delivery_note_prefix):
                m_for = sinv_for_re.search(memo)
                if m_for:
                    self._dn_by_inv_doc[m_for.group(1)] = eno
            elif src == "Expense Claims":
                m_emp = _EMP_NO_RE.search(memo)
                if m_emp:
                    emp = self._emp_by_eno.get(m_emp.group(1))
                    if emp:
                        app_s = f"{rec['approver']} ({rec['approver_id']})" if rec["approver_id"] else rec["approver"]
                        self._emp_claims[emp.person_id].append(
                            [
                                doc_no,
                                rec["posting_date"].isoformat(),
                                f"{rec['debit_total']:.2f}",
                                app_s,
                                rec["posting_date"].isoformat(),
                                eno,
                            ]
                        )

    def _pack_doc(self, entry_no: str, filename: str, mime_type: str, doc_type: str, content: str | bytes) -> dict[str, Any]:
        raw = content if isinstance(content, bytes) else content.encode("utf-8")
        doc_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"patterns:{self.seed}:{entry_no}:{filename}"))
        return {
            "document_id": doc_id,
            "filename": filename,
            "mime_type": mime_type,
            "content_type": mime_type,
            "document_type": doc_type,
            "content": raw,
            "bytes": len(raw),
            "sha256": hashlib.sha256(raw).hexdigest(),
            "download_path": f"/api/practice/documents/{doc_id}",
        }

    def render_routine_bundle(self, entry_number: str) -> list[dict[str, Any]]:
        """Render or load the full PBC supporting bundle for ``entry_number``."""
        if entry_number not in self._entries:
            raise KeyError(f"Unknown Entry number {entry_number!r} in {self.case_dir}")

        if entry_number in self._disk_manifest:
            out_disk: list[dict[str, Any]] = []
            edir = self.case_dir / "documents" / entry_number
            for item in self._disk_manifest[entry_number]:
                fn = item["filename"]
                raw = (edir / fn).read_bytes()
                out_disk.append(self._pack_doc(entry_number, fn, item["mime_type"], item["document_type"], raw))
            return out_disk

        rec = self._entries[entry_number]
        src = rec["canonical_source"]
        pdt: dt.date = rec["posting_date"]
        doc_no: str = rec["doc_no"]
        memo: str = rec["memo"]
        amt: float = rec["debit_total"]
        sfx = entry_num_suffix(entry_number)
        rng = random.Random(f"routine:{self.seed}:{entry_number}")
        chart = self.chart
        id_style = self.id_style

        docs: list[dict[str, Any]] = []

        def add_doc(filename: str, mime_type: str, document_type: str, content: str | bytes) -> None:
            docs.append(self._pack_doc(entry_number, filename, mime_type, document_type, content))

        world = self.world
        buyers = [e for e in world.employees if e.role == "buyer"]
        wh_ops = [e for e in world.employees if e.role in ("wh", "wh_sup")]

        if src in ("Accounts Payable", "Cash Disbursements"):
            if src == "Accounts Payable":
                inv_no = doc_no.replace(id_style.rev_prefix, "", 1) if doc_no.startswith(id_style.rev_prefix) else doc_no
                ap_eno = entry_number
                cd_eno = self._cd_by_inv_doc.get(inv_no)
                sup_name = memo.split(" inv ")[0].split(" reversal ")[0].strip()
            else:
                m_inv = _INV_REF_RE.search(memo)
                inv_no = m_inv.group(1) if m_inv else doc_no
                ap_eno = self._ap_by_inv_doc.get(inv_no, entry_number)
                cd_eno = entry_number
                sup_name = memo.replace("AP pymt - ", "").split(" inv ")[0].strip()

            sup = self._sup_by_name.get(sup_name) or rng.choice(world.suppliers)
            ap_rec = self._entries.get(ap_eno, rec)
            cd_rec = self._entries.get(cd_eno, rec) if cd_eno else None
            inv_dt = ap_rec["posting_date"]
            pay_dt = cd_rec["posting_date"] if cd_rec else (inv_dt + dt.timedelta(days=sup.terms_days))
            payref = (
                cd_rec["doc_no"]
                if cd_rec and id_style.is_payref(cd_rec["doc_no"])
                else id_style.payref_no(350, int(sfx) % 90000 + 1)
            )
            run_no = id_style.parse_payref_run(payref) or 350
            po_no = f"{id_style.po_prefix}{60100 + (int(sfx) % 8500)}"
            req_emp = rng.choice(buyers)
            rec_emp = rng.choice(wh_ops)
            ship_site = world.sites[1] if len(world.sites) > 1 else world.sites[0]

            if sup.category == "goods":
                it = rng.choice(world.items)
                qty = max(1, int(round(amt / max(1.0, it.standard_cost))))
                u_p = round(amt / qty, 2)
                line_amt = round(qty * u_p, 2)
                diff = round(amt - line_amt, 2)
                po_lines = [[it.item_code, it.description, f"{qty} each", f"{u_p:,.2f}", f"{line_amt:,.2f}"]]
                if abs(diff) >= 0.01:
                    po_lines.append(["FRT", "Freight and handling", "1 lot", f"{abs(diff):,.2f}", f"{abs(diff):,.2f}"])
                gr_items = [[it.item_code, it.description, f"{qty} each"]]
            else:
                po_lines = [["SVC-01", "Contracted operational services", "1 lot", f"{amt:,.2f}", f"{amt:,.2f}"]]
                gr_items = [["SVC-01", "Contracted operational services", "1 lot"]]

            is_capex = any(chart.is_canonical(c, "FIXED ASSET 001") for c, d, _ in ap_rec["lines"] if d > 0)
            asset_info = (
                (id_style.fa_no(sfx), id_style.sn_no(rng.randint(10000000, 99999999)), inv_dt.isoformat(), 120)
                if is_capex
                else None
            )

            emit_ap_packet(
                add_doc,
                world,
                rng,
                requested_entry_no=entry_number,
                ap_entry_no=ap_eno,
                cd_entry_no=cd_eno,
                sup=sup,
                inv_no=inv_no,
                inv_date=inv_dt,
                po_no=po_no,
                order_date=(inv_dt - dt.timedelta(days=5)).isoformat(),
                requester=req_emp,
                ship_site=ship_site,
                po_lines=po_lines,
                amount=amt,
                accepted_by=rec_emp,
                stores_logged_by=rec_emp,
                gr_items=gr_items,
                payref=payref,
                pay_date=pay_dt,
                run_no=run_no,
                pay_acct=sup.remittance_account,
                holder_name=sup.name,
                holder_address=sup.address,
                holder_bank=sup.bank_name,
                asset_info=asset_info,
                bank_paid_settled=cd_eno is not None,
            )
            return docs

        if src == "Expense Claims":
            m_emp = _EMP_NO_RE.search(memo)
            emp = (self._emp_by_eno.get(m_emp.group(1)) if m_emp else None) or world.emp_by_pid.get(rec["preparer_id"]) or world.employees[0]
            app = world.emp_by_pid.get(rec["approver_id"]) or world.employees[1]
            line_rows: list[list[str]] = []
            receipts: list[dict[str, Any]] = []
            l_idx = 0
            for acode, dr, _ in rec["lines"]:
                if dr <= 0:
                    continue
                l_idx += 1
                is_travel = chart.is_canonical(acode, "TRAVEL 001")
                is_meals = chart.is_canonical(acode, "MEALS 001") and not is_travel
                cat = "Travel" if is_travel else ("Meals and entertainment" if is_meals else "Office and supplies")
                if dr >= float(world.control["expense_receipt_from"]) and rng.random() < 0.35:
                    r_no = f"R{rng.randint(1000000, 9999999)}"
                    tax_v = round(dr * 0.06, 2)
                    net_v = round(dr - tax_v, 2)
                    line_rows.append([str(l_idx), cat, "Station Conference Center", pdt.isoformat(), f"{dr:.2f}", f"Receipt {r_no}"])
                    receipts.append(
                        {
                            "merchant": "Station Conference Center",
                            "street": "410 Harbor Parkway",
                            "city": world.hq_city,
                            "rcpt_no": r_no,
                            "exp_date": pdt - dt.timedelta(days=2),
                            "category": cat,
                            "net": net_v,
                            "tax": tax_v,
                            "total": dr,
                            "as_pdf": l_idx == 1 and rng.random() < 0.5,
                        }
                    )
                else:
                    note = "regional site visit" if is_travel else "standard field expense"
                    line_rows.append([str(l_idx), cat, "Field travel & supplies", pdt.isoformat(), f"{dr:.2f}", note])

            emit_expense_packet(
                add_doc,
                world,
                rng,
                entry_no=entry_number,
                ec_no=doc_no,
                submitted_on=pdt - dt.timedelta(days=2),
                reimbursed_on=pdt,
                claimant=emp,
                approver=app,
                reimb_acct=emp.payroll_account,
                holder_name=emp.name,
                holder_address=emp.home_address,
                holder_bank=emp.bank_name,
                line_rows=line_rows,
                total_amt=amt,
                all_emp_claims_rows=self._emp_claims.get(emp.person_id, []),
                receipts=receipts or None,
            )
            return docs

        if src == "Sales":
            if doc_no.startswith(id_style.credit_note_prefix):
                cname = memo.split(" credit note ")[0].strip()
                cust = self._cust_by_name.get(cname) or rng.choice(world.customers)
                rep = world.emp_by_pid.get(cust.rep_pid) or world.employees[0]
                tail_digits = re.sub(r"\D+", "", doc_no) or "34000"
                orig_inv = f"{id_style.sales_inv_prefix}{max(34000, int(tail_digits) - 120):05d}"
                emit_sales_cn_packet(
                    add_doc,
                    world,
                    rng,
                    entry_no=entry_number,
                    cn_no=doc_no,
                    cn_date=pdt,
                    orig_inv_no=orig_inv,
                    reason="goods returned",
                    cust=cust,
                    rep=rep,
                    gross_amt=amt,
                )
            else:
                cname = memo.split(" inv ")[0].strip()
                cust = self._cust_by_name.get(cname) or rng.choice(world.customers)
                rep = world.emp_by_pid.get(cust.rep_pid) or world.employees[0]
                so_no = f"{id_style.so_prefix}{610000 + (int(sfx) % 80000)}"
                cpo_no = id_style.cpo_no(410000 + (int(sfx) % 80000))
                net_amt = round(
                    sum(cr for ac, _, cr in rec["lines"] if chart.is_canonical(ac, "SERVICE REVENUE 001", "SERVICE REVENUE 002")),
                    2,
                )
                tax_amt = round(sum(cr for ac, _, cr in rec["lines"] if chart.is_canonical(ac, "SALES TAX 001")), 2)
                it = rng.choice(world.items)
                qty = max(1, int(round(net_amt / max(1.0, it.unit_price))))
                u_p = round(net_amt / qty, 2)
                l_amt = round(qty * u_p, 2)
                rem = round(net_amt - l_amt, 2)
                line_rows = [[it.item_code, it.description, f"{qty} each", f"{u_p:,.2f}", f"{l_amt:,.2f}"]]
                if abs(rem) >= 0.01:
                    line_rows.append(["FRT", "Freight and handling", "1 lot", f"{abs(rem):,.2f}", f"{abs(rem):,.2f}"])
                dn_eno = self._dn_by_inv_doc.get(doc_no)
                dn_rec = self._entries.get(dn_eno) if dn_eno else None
                disp_rows = (
                    [[dn_rec["doc_no"], pdt.isoformat(), "Road", world.sites[1].label, dn_eno]]
                    if dn_rec and dn_eno
                    else [["None recorded", "-", "-", "-", "-"]]
                )
                emit_sales_invoice_packet(
                    add_doc,
                    world,
                    rng,
                    entry_no=entry_number,
                    inv_no=doc_no,
                    inv_date=pdt,
                    so_no=so_no,
                    cpo_no=cpo_no,
                    cust=cust,
                    rep=rep,
                    order_type="goods" if dn_eno else "services",
                    override_by_str="None recorded",
                    line_rows=line_rows,
                    net_amt=net_amt,
                    tax_amt=tax_amt,
                    gross_amt=amt,
                    dispatch_rows=disp_rows,
                )
            return docs

        if src == "Inventory":
            jv_no = id_style.jv_no_from_sfx(sfx)
            if doc_no.startswith(id_style.sc_prefix):
                site = next((s for s in world.sites if s.site_id in doc_no), world.sites[-1])
                wh_sup = next((e for e in world.employees if e.role == "wh_sup"), world.employees[0])
                prep_s = f"{rec['preparer']} ({rec['preparer_id']})" if rec["preparer_id"] else rec["preparer"]
                app_s = f"{rec['approver']} ({rec['approver_id']})" if rec["approver_id"] else "None recorded"
                sample_items = rng.sample(world.items, k=6)
                is_shortage = any(chart.is_canonical(ac, "INVENTORY ADJ 001") and dr > 0 for ac, dr, _ in rec["lines"])
                signed_var = -amt if is_shortage else amt
                c_rows: list[list[str]] = []
                mv_rows: list[list[str]] = []
                for idx_i, it in enumerate(sample_items):
                    bk = rng.randint(400, 2200)
                    if idx_i == 0:
                        delta_q = max(1, int(round(abs(signed_var) / max(1.0, it.standard_cost))))
                        cnt_q = bk - delta_q if signed_var < 0 else bk + delta_q
                        var_v = signed_var
                    else:
                        cnt_q = bk
                        var_v = 0.0
                    c_rows.append([it.item_code, it.description, str(bk), str(cnt_q), f"{it.standard_cost:.2f}", f"{var_v:,.2f}"])
                    mv_rows.append([(pdt - dt.timedelta(days=idx_i + 2)).isoformat(), "shipment", site.site_id, it.item_code, str(-rng.randint(5, 40)), f"{id_style.delivery_note_prefix}{12000 + idx_i}", entry_number])
                emit_inventory_count_packet(
                    add_doc,
                    world,
                    entry_no=entry_number,
                    sc_doc=doc_no,
                    jv_no=jv_no,
                    count_date=pdt,
                    site=site,
                    counted_by_str=f"{wh_sup.name} ({wh_sup.person_id})",
                    prep_str=prep_s,
                    app_str=app_s,
                    acct_lines=rec["lines"],
                    count_rows=c_rows,
                    net_variance=signed_var,
                    item_codes=[it.item_code for it in sample_items],
                    movement_rows=mv_rows,
                )
            else:
                # Shipment COGS relief entry
                m_for = re.search(rf"\bfor\s+({re.escape(id_style.sales_inv_prefix)}\d+)\b", memo)
                inv_ref = m_for.group(1) if m_for else "None recorded"
                so_ref = f"{id_style.so_prefix}{610000 + (int(sfx) % 80000)}"
                it = rng.choice(world.items)
                add_doc(
                    f"journal_voucher-{sfx}.csv",
                    "text/csv",
                    "journal_voucher",
                    make_journal_voucher_csv(world, jv_no, pdt.isoformat(), entry_number, "cogs_relief", memo, f"shipment {doc_no}", "SYSTEM", "None recorded", rec["lines"]),
                )
                add_doc(
                    f"dispatch_record-{sfx}.csv",
                    "text/csv",
                    "dispatch_record",
                    make_dispatch_record_csv(world, so_ref, inv_ref, "goods", [[doc_no, pdt.isoformat(), "Road", world.sites[1].label, entry_number]]),
                )
                mv_fn, mv_csv = make_stock_movements_csv(
                    world,
                    [it.item_code],
                    [[pdt.isoformat(), "shipment", world.sites[1].site_id, it.item_code, "-12", doc_no, entry_number]],
                    further_pages="no",
                )
                add_doc(mv_fn, "text/csv", "stock_movements", mv_csv)
                add_doc(f"entry_correspondence-{sfx}.html", "text/html", "entry_correspondence", make_correspondence_html(world, entry_number, f"{entry_number}, {doc_no}, {inv_ref}", []))
                add_doc(f"entry_change_history-{sfx}.csv", "text/csv", "entry_change_history", make_change_history_csv(world, entry_number, f"{entry_number}, {doc_no}", []))
            return docs

        if src == "Payroll":
            m_emp = _EMP_NO_RE.search(memo)
            eno_str = m_emp.group(1) if m_emp else world.employees[0].employee_no
            emp = self._emp_by_eno.get(eno_str) or world.employees[0]
            ym = f"{pdt.year}-{pdt.month:02d}"
            net_pay = round(sum(cr for ac, _, cr in rec["lines"] if chart.is_canonical(ac, "CASH 002")), 2) or amt
            emit_payroll_packet(
                add_doc,
                world,
                entry_no=entry_number,
                jv_no=id_style.jv_no_from_sfx(sfx),
                ym=ym,
                pay_date=pdt,
                acct_lines=rec["lines"],
                net_pay=net_pay,
                emp_for_file=emp,
                emp_no_in_memo=eno_str,
                pay_acct=emp.payroll_account,
                holder_name=emp.name,
                holder_address=emp.home_address,
                holder_bank=emp.bank_name,
            )
            return docs

        # General, Property, Treasury, Bank, Cash Receipts
        jv_no = id_style.jv_no_from_sfx(sfx)
        prep_s = f"{rec['preparer']} ({rec['preparer_id']})" if rec["preparer_id"] else rec["preparer"]
        app_s = f"{rec['approver']} ({rec['approver_id']})" if rec["approver_id"] else "None recorded"
        if doc_no.startswith(id_style.wire_prefix):
            cp_match = next((cp for name, cp in self._non_ap_by_name.items() if name in memo), None)
            if cp_match:
                b_name = cp_match["name"]
                b_acct = cp_match["bank_account"]
                b_bank = cp_match["bank_name"]
                b_addr = cp_match["address"]
                b_reg = cp_match["reg_no"]
            else:
                b_name = memo.replace("Wire payment - ", "").split(" rent ")[0].split(" payroll ")[0].split(" sales ")[0].strip() or world.lender_name
                b_acct = id_style.deterministic_bank_acct(int(sfx) + self.seed)
                b_bank = world.lender_name
                b_addr = f"{world.lender_address}; {world.lender_city}"
                b_reg = world.lender_reg
            inc_str = f"09 May {world.fiscal_year - 6}"
            emit_general_wire_packet(
                add_doc,
                world,
                rng,
                entry_no=entry_number,
                wire_no=doc_no,
                jv_no=jv_no,
                post_date=pdt,
                amount=amt,
                acct_lines=rec["lines"],
                purpose=memo,
                reason=memo.replace("Wire payment - ", ""),
                prep_str=prep_s,
                app_str=app_s,
                benef_name=b_name,
                benef_acct=b_acct,
                benef_bank=b_bank,
                benef_addr=b_addr,
                payee_entered_by=prep_s,
                reg_info=(b_reg, inc_str, "active", [(f"{b_name.split()[0]} Partners Holding Corp", "100 percent", inc_str)]),
            )
            return docs

        # Internal General / Property / Bank / Cash Receipts / non-wire Treasury
        add_doc(
            f"journal_voucher-{sfx}.csv",
            "text/csv",
            "journal_voucher",
            make_journal_voucher_csv(world, jv_no, pdt.isoformat(), entry_number, src.lower().replace(" ", "_"), memo, memo, prep_s, app_s, rec["lines"]),
        )
        if any(chart.is_canonical(ac, "CASH 001", "CASH 002") for ac, _, _ in rec["lines"]):
            is_in = any(chart.is_canonical(ac, "CASH 001") and dr > 0 for ac, dr, _ in rec["lines"])
            bs_fn, bs_csv = make_bank_statement_csv(
                world,
                world.operating_bank,
                world.operating_account,
                sfx,
                [[pdt.isoformat(), entry_number, memo, "-" if is_in else f"{amt:.2f}", f"{amt:.2f}" if is_in else "-", "-", world.company_name, world.operating_account]],
            )
            add_doc(bs_fn, "text/csv", "bank_statement", bs_csv)
        add_doc(
            f"approval_record-{sfx}.html",
            "text/html",
            "approval_record",
            make_approval_record_html(world, entry_number, pdt.isoformat(), [f"journal voucher {jv_no}", f"reference {doc_no}"], app_s),
        )
        add_doc(f"entry_correspondence-{sfx}.html", "text/html", "entry_correspondence", make_correspondence_html(world, entry_number, f"{entry_number}, {jv_no}", []))
        add_doc(f"entry_change_history-{sfx}.csv", "text/csv", "entry_change_history", make_change_history_csv(world, entry_number, entry_number, []))
        return docs


def render_routine_bundle(entry_number: str, case_dir: str | Path | None = None) -> list[dict[str, Any]]:
    """Render a routine PBC bundle for ``entry_number`` on demand.

    Args:
        entry_number: Ledger ``Entry number`` (e.g. ``'GJ-2021-0000125'``).
        case_dir: Optional path to generated case directory. Falls back to the
            directory bound via ``bind_routine_case`` or ``AUDIT_CLUE_CASE_DIR``.

    Returns:
        List of PBC document metadata + content dicts for ``entry_number``.
    """
    target = Path(case_dir).resolve() if case_dir is not None else (
        _BOUND_CASE_DIR or (Path(os.environ["AUDIT_CLUE_CASE_DIR"]).resolve() if os.environ.get("AUDIT_CLUE_CASE_DIR") else None)
    )
    if target is None:
        raise ValueError("No case_dir provided or bound; pass case_dir=... or call bind_routine_case(case_dir) first.")
    key = str(target)
    if key not in _RENDERER_CACHE:
        _RENDERER_CACHE[key] = RoutineBundleRenderer(target)
    return _RENDERER_CACHE[key].render_routine_bundle(entry_number)
