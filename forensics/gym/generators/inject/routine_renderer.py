"""On-demand routine PBC document bundle renderer for any ledger entry.

Produces journal-matched Cortea-format supporting document bundles for ordinary
entries (and companion routine documents for planted entries) consistently from
the generated case's ledger rows and records/ directory. Document type mixes
per journal mirror the organizer's real Practice PBC packets (e.g., 15-doc AP
packets including payee_setup, payment_instruction, supplier_contract_file,
vendor_change_history, registry_extract; 8-10 doc Expense Claims packets;
7-8 doc General wire packets; 5-doc Inventory stock count packets; 8-10 doc
Sales packets), filled cleanly with nothing decisive.

Entry point for local API / callers:
    render_routine_bundle(entry_number, case_dir)
    RoutineBundleRenderer(case_dir).render_routine_bundle(entry_number)
"""

from __future__ import annotations

import csv
import datetime as dt
import gzip
import hashlib
import json
import random
import re
from functools import lru_cache
from pathlib import Path
from typing import Any

from forensics.gym.generators.inject import doc_templates as dtpl

_AP_MEMO_RE = re.compile(r"^(.+?)\s+(?:inv|credit note|cn)\s+(\S+)", re.IGNORECASE)
_CD_MEMO_RE = re.compile(r"^AP pymt - (.+?)\s+inv\s+(\S+)", re.IGNORECASE)
_CR_MEMO_RE = re.compile(r"^Deposit - (.+)$")
_EMP_MEMO_RE = re.compile(r"employee\s+(\d{6})\b")
_SALES_SR_RE = re.compile(r"^(.+?)\s+inv\s+(\S+)\s+SR\s+(\d{6})$")
_SALES_CN_RE = re.compile(r"^(.+?)\s+credit note\s+(\S+)")
_WIRE_MEMO_RE = re.compile(r"^Wire payment - (.+?)(?:\s+(?:settlement of account|per agreement|rent|tax|deposit)\b|$)")
_DN_INV_RE = re.compile(r"for\s+(INV-\d+)")

_BANKS = (
    "Riverton Commercial Bank",
    "Crestview Trust Bank",
    "Westbrook Mercantile Bank",
    "Oakridge Corporate Bank",
    "Harborview Savings Bank",
    "Clearview Trust Corp",
)
_STREETS = (
    "4120 Maple Avenue",
    "1845 Cedar Drive",
    "6290 Walnut Street",
    "3115 Chestnut Road",
    "7408 Spruce Lane",
    "5582 Poplar Way",
    "2294 Willow Court",
    "8810 Laurel Place",
)
_FIRST_NAMES = (
    "Nora", "Martin", "Claire", "David", "Sonia", "Philip", "Elena", "Grant",
    "Maren", "Paul", "Tessa", "Owen", "Hanna", "Lucas", "Ingrid", "Simon",
)
_MID_INITS = ("A.", "B.", "C.", "D.", "E.", "G.", "H.", "L.", "M.", "R.")
_LAST_NAMES = (
    "Wynn", "Hartley", "Voss", "Kramer", "Solberg", "Lowe", "Bauer", "Niemann",
    "Kovacs", "Lind", "Keller", "Mercer", "Sutton", "Tanner", "Walsh", "Boyd",
)
_SITES = {
    "SITE-01": ("Head office", "4120 Maple Avenue"),
    "SITE-02": ("Assembly plant", "1845 Cedar Drive"),
    "SITE-03": ("Propulsion bay", "6290 Walnut Street"),
    "SITE-04": ("Vacuum test facility", "3115 Chestnut Road"),
    "SITE-05": ("Spares depot", "7408 Spruce Lane"),
    "SITE-06": ("Launch-site integration bay", "5582 Poplar Way"),
    "SITE-07": ("Expansion warehouse", "2294 Willow Court"),
}


def _stable_rng(seed: int, key: str) -> random.Random:
    """Return a deterministic RNG seeded strictly from (case seed, key)."""
    digest = hashlib.sha256(f"{seed}:{key}".encode("utf-8")).digest()
    return random.Random(int.from_bytes(digest[:8], "big"))


def _read_meta_csv(path: Path) -> list[dict[str, str]]:
    """Read a Cortea metadata-prefixed CSV file into dict rows."""
    if not path.exists():
        return []
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    blank = next((i for i, l in enumerate(lines) if l.strip() == ""), None)
    data = [l for l in (lines[blank + 1 :] if blank is not None else lines) if l.strip()]
    return list(csv.DictReader(data)) if data else []


def _parse_mdy(raw: str) -> dt.date:
    return dt.datetime.strptime(raw.strip(), "%m/%d/%Y").date()


def _fmt_ymd(d: dt.date) -> str:
    return d.strftime("%Y-%m-%d")


def _shift_biz(d: dt.date, delta_days: int) -> dt.date:
    out = d + dt.timedelta(days=delta_days)
    while out.weekday() >= 5:
        out += dt.timedelta(days=1 if delta_days >= 0 else -1)
    return out


def _person_label(row: dict[str, str] | None, fallback_name: str = "", fallback_pid: str = "") -> str:
    if row:
        return f"{row['Name']} ({row['Person ID']})"
    if fallback_name and fallback_pid:
        return f"{fallback_name} ({fallback_pid})"
    return fallback_name or "None recorded"


class RoutineBundleRenderer:
    """Renders consistent, non-decisive Cortea PBC bundles for any ledger entry."""

    def __init__(
        self,
        case_dir: Path | None = None,
        *,
        seed: int | None = None,
        fiscal_year: int | None = None,
        company_header: dtpl.CompanyHeader | None = None,
        entries: dict[str, list[dict[str, str]]] | None = None,
        staff: list[dict[str, str]] | None = None,
        suppliers: list[dict[str, str]] | None = None,
        customers: list[dict[str, str]] | None = None,
        items: list[dict[str, str]] | None = None,
    ) -> None:
        self.case_dir = Path(case_dir) if case_dir is not None else None
        if self.case_dir is not None and entries is None:
            self._load_from_case_dir(self.case_dir)
        else:
            self.seed = int(seed or 101)
            self.fiscal_year = int(fiscal_year or 2024)
            if company_header is None or entries is None:
                raise ValueError("A company header and entries are required without a case directory.")
            self.co = company_header
            self.entries = entries
            self.staff = staff or []
            self.suppliers = suppliers or []
            self.customers = customers or []
            self.items = items or []
        self._build_indexes()

    def _load_from_case_dir(self, case_dir: Path) -> None:
        """Load case metadata, ledger entries, and corporate records from disk."""
        case_meta = json.loads((case_dir / "case.json").read_text(encoding="utf-8"))
        self.seed = int(case_meta["seed"])
        self.fiscal_year = int(case_meta["fiscal_year"])
        company_name = case_meta["company"]

        rec = case_dir / "records"
        self.staff = _read_meta_csv(rec / "company/staff-directory.csv")
        self.suppliers = _read_meta_csv(rec / "company/supplier-list.csv")
        self.customers = _read_meta_csv(rec / "company/customer-list.csv")
        self.items = _read_meta_csv(rec / "item_master/list.csv")

        # Derive deterministic company header matching case records
        rng = _stable_rng(self.seed, "company_header")
        street = rng.choice(_STREETS)
        city = self.suppliers[0]["City"] if self.suppliers else "Riverton"
        reg_no = f"REG-{rng.randint(20000000, 89999999)}"
        primary_bank = _BANKS[0]
        comp_acct = f"ACCT-{rng.randint(110000000000, 899999999999)}"
        # Prefer actual company street/reg/bank from records/company/profile.html if present
        profile_p = rec / "company/profile.html"
        if profile_p.exists():
            ptxt = profile_p.read_text(encoding="utf-8", errors="replace")
            m_reg = re.search(r"\bREG-\d{8}\b", ptxt)
            if m_reg:
                reg_no = m_reg.group(0)
            m_acct = re.search(r"\bACCT-\d{12}\b", ptxt)
            if m_acct:
                comp_acct = m_acct.group(0)
            m_addr = re.search(r"\b\d{3,5}\s+[A-Z][a-z]+\s+(?:Road|Street|Lane|Avenue|Way|Drive|Court|Place)\b", ptxt)
            if m_addr:
                street = m_addr.group(0)

        self.co = dtpl.CompanyHeader(
            name=company_name,
            street=street,
            city=city,
            reg_no=reg_no,
            primary_bank=primary_bank,
            company_account=comp_acct,
        )

        self.entries: dict[str, list[dict[str, str]]] = {}
        with gzip.open(case_dir / "ledger.csv.gz", "rt", encoding="utf-8") as fh:
            for row in csv.DictReader(fh):
                self.entries.setdefault(row["Entry number"], []).append(row)

    def _build_indexes(self) -> None:
        """Precompute fast lookup indexes across staff, suppliers, customers, and linked entries."""
        self.staff_by_pid = {r["Person ID"]: r for r in self.staff if r.get("Person ID")}
        self.staff_by_empno = {r["Employee no"]: r for r in self.staff if r.get("Employee no")}
        self.staff_by_name = {r["Name"]: r for r in self.staff if r.get("Name")}
        self.suppliers_by_name = {r["Name"]: r for r in self.suppliers if r.get("Name")}
        self.customers_by_name = {r["Name"]: r for r in self.customers if r.get("Name")}

        self.buyers = [s for s in self.staff if "buyer" in s.get("Title", "").lower() or "procurement" in s.get("Department", "").lower()] or self.staff[:3]
        self.stores = [s for s in self.staff if "stores" in s.get("Title", "").lower() or "stores" in s.get("Department", "").lower()] or self.staff[:3]
        self.sales_reps = [s for s in self.staff if "account executive" in s.get("Title", "").lower() or "sales" in s.get("Department", "").lower()] or self.staff[:3]
        self.executives = [s for s in self.staff if any(k in s.get("Title", "").lower() for k in ("chief", "director", "controller", "finance manager"))] or self.staff[:3]

        # Cross-reference maps between journals
        self.cd_by_sup_inv: dict[tuple[str, str], str] = {}
        self.ap_by_sup_inv: dict[tuple[str, str], str] = {}
        self.dn_by_sales_inv: dict[str, str] = {}
        self.claims_by_empno: dict[str, list[str]] = {}
        self.first_ap_by_sup: dict[str, tuple[str, str]] = {}  # sup_name -> (first_pay_date_ymd, first_pay_je)
        self.first_wire_by_payee: dict[str, tuple[str, str, str]] = {}  # payee -> (date_ymd, je, preparer_label)
        self.q4_sales_by_empno: dict[str, float] = {}
        self.shipments_by_site: dict[str, list[tuple[str, str, str, str, int, str, str]]] = {}

        for en, rows in self.entries.items():
            r0 = rows[0]
            src = r0["Source"]
            memo = r0["Memo"]
            dn = r0["Document number"]
            pdate = _parse_mdy(r0["Posting date"])
            amt = round(sum(float(r["Debit"]) for r in rows if r["Debit"]), 2)

            if src == "Accounts Payable":
                m = _AP_MEMO_RE.match(memo)
                if m:
                    self.ap_by_sup_inv[(m.group(1), m.group(2))] = en
            elif src == "Cash Disbursements":
                m = _CD_MEMO_RE.match(memo)
                if m:
                    sup_name, inv_no = m.group(1), m.group(2)
                    self.cd_by_sup_inv[(sup_name, inv_no)] = en
                    if sup_name not in self.first_ap_by_sup:
                        self.first_ap_by_sup[sup_name] = (_fmt_ymd(pdate), en)
            elif src == "Expense Claims":
                m = _EMP_MEMO_RE.search(memo)
                if m:
                    self.claims_by_empno.setdefault(m.group(1), []).append(en)
            elif src == "Inventory" and dn.startswith("DN-"):
                m = _DN_INV_RE.search(memo)
                if m:
                    self.dn_by_sales_inv[m.group(1)] = en
            elif src == "Sales":
                m = _SALES_SR_RE.match(memo)
                if m and pdate.year == self.fiscal_year and pdate.month >= 10:
                    empno = m.group(3)
                    net = round(amt / 1.065, 2)
                    self.q4_sales_by_empno[empno] = round(self.q4_sales_by_empno.get(empno, 0.0) + net, 2)
            elif src in ("General", "Property", "Treasury") and dn.startswith("WIRE-"):
                m = _WIRE_MEMO_RE.match(memo)
                if m:
                    payee = m.group(1).strip()
                    if payee not in self.first_wire_by_payee:
                        prep_lbl = _person_label(self.staff_by_pid.get(r0["Preparer ID"]), r0["Preparer"], r0["Preparer ID"])
                        self.first_wire_by_payee[payee] = (_fmt_ymd(pdate), en, prep_lbl)

    def _entity_profile(self, entity_key: str, city: str = "") -> dict[str, Any]:
        """Deterministic bank account, registry number, address, and onboarding profile."""
        rng = _stable_rng(self.seed, f"ent:{entity_key}")
        city_val = city or self.co.city
        street = f"{rng.randint(1100, 9600)} {rng.choice(('Foundry', 'Mill', 'Quarry', 'Commerce', 'Station', 'Orchard', 'Linden', 'Granary'))} {rng.choice(('Road', 'Street', 'Avenue', 'Lane'))}"
        onboard_year = self.fiscal_year - rng.randint(2, 6)
        onboard_date = f"{onboard_year}-{rng.randint(1, 12):02d}-{rng.randint(1, 28):02d}"
        inc_year = onboard_year - rng.randint(1, 7)
        inc_date = f"{rng.randint(1, 12):02d}/{rng.randint(1, 28):02d}/{inc_year}"
        owner_name = f"{rng.choice(_FIRST_NAMES)} {rng.choice(_MID_INITS)} {rng.choice(_LAST_NAMES)}"
        director_name = owner_name if rng.random() < 0.7 else f"{rng.choice(_FIRST_NAMES)} {rng.choice(_MID_INITS)} {rng.choice(_LAST_NAMES)}"
        onboarder = rng.choice(self.buyers)
        return {
            "account": f"ACCT-{rng.randint(110000000000, 989999999999)}",
            "reg_no": f"REG-{rng.randint(12000000, 89999999)}",
            "bank": rng.choice(_BANKS),
            "address": f"{street}; {city_val}",
            "street": street,
            "city": city_val,
            "onboarded_on": onboard_date,
            "onboarded_by": _person_label(onboarder),
            "inc_date": inc_date,
            "terms_days": rng.choice((15, 30, 45)),
            "owner": owner_name,
            "director": director_name,
        }

    def _employee_profile(self, emp_row: dict[str, str]) -> dict[str, Any]:
        """Deterministic bank accounts, home address, and hire date for an employee."""
        rng = _stable_rng(self.seed, f"emp:{emp_row['Person ID']}")
        street = f"{rng.randint(1100, 9600)} {rng.choice(('Granary', 'Birch', 'Orchard', 'Elmwood', 'Station', 'Cedar'))} {rng.choice(('Road', 'Lane', 'Drive', 'Street'))}"
        hire_year = self.fiscal_year - rng.randint(2, 9)
        hire_date = f"{hire_year}-{rng.randint(1, 12):02d}-{rng.randint(1, 28):02d}"
        contact_name = f"{rng.choice(_FIRST_NAMES)} {rng.choice(_MID_INITS)} {rng.choice(_LAST_NAMES)}"
        return {
            "payroll_account": f"ACCT-{rng.randint(110000000000, 989999999999)}",
            "expense_account": f"ACCT-{rng.randint(110000000000, 989999999999)}",
            "bank": rng.choice(_BANKS),
            "address": f"{street}; {self.co.city}",
            "hire_date": hire_date,
            "monthly_pay": round(rng.uniform(4100.0, 7400.0), 2),
            "emergency_contact": contact_name,
        }

    def _entry_amount(self, rows: list[dict[str, str]]) -> float:
        return round(sum(float(r["Debit"]) for r in rows if r["Debit"]), 2)

    def _make_line_items(self, rng: random.Random, total_amt: float, category: str) -> list[tuple[str, str, int, float]]:
        """Generate 1-3 realistic line items summing to total_amt."""
        if category == "goods" and self.items:
            it = rng.choice(self.items)
            ucost = max(5.0, float(it.get("Standard cost") or 50.0))
            qty = max(1, int(round(total_amt / ucost)))
            unit_p = round(total_amt / qty, 2)
            diff = round(total_amt - round(qty * unit_p, 2), 2)
            lines = [(it["Item"], it["Description"], qty, unit_p)]
            if abs(diff) >= 0.01:
                # Adjust cleanly via freight line or exact single-unit price
                if diff > 0:
                    lines.append(("FRT", "Freight and handling", 1, diff))
                else:
                    lines = [(it["Item"], it["Description"], 1, total_amt)]
            return lines
        svc_descs = (
            ("SRV-04", "Scheduled facility maintenance services"),
            ("SRV-09", "Technical consulting and compliance review"),
            ("SRV-12", "Industrial equipment calibration service"),
            ("SRV-17", "Site operations support retainer"),
        )
        code, desc = rng.choice(svc_descs)
        return [(code, desc, 1, total_amt)]

    def render_routine_bundle(self, entry_number: str) -> list[tuple[str, str, str, bytes]]:
        """Render a complete, journal-matched, non-decisive routine PBC bundle for `entry_number`.

        Args:
            entry_number: Ledger Entry number (e.g. `GJ-2024-0002906`).

        Returns:
            List of `(filename, mime_type, document_type, content_bytes)` tuples.
        """
        if entry_number not in self.entries:
            raise KeyError(f"Unknown ledger entry number: {entry_number}")

        rows = self.entries[entry_number]
        r0 = rows[0]
        src = r0["Source"]
        dn = r0["Document number"]
        memo = r0["Memo"]
        pdate = _parse_mdy(r0["Posting date"])
        amt = self._entry_amount(rows)
        rng = _stable_rng(self.seed, f"bundle:{entry_number}")
        seq = int(entry_number.split("-")[-1])

        prep_row = self.staff_by_pid.get(r0["Preparer ID"])
        appr_row = self.staff_by_pid.get(r0["Approver ID"])
        prep_lbl = _person_label(prep_row, r0["Preparer"], r0["Preparer ID"])
        appr_lbl = _person_label(appr_row, r0["Approver"], r0["Approver ID"])

        if src in ("Accounts Payable", "Cash Disbursements"):
            return self._render_ap_or_cd(entry_number, rows, src, dn, memo, pdate, amt, rng, prep_lbl, appr_lbl)
        if src == "Expense Claims":
            return self._render_expense_claim(entry_number, rows, dn, memo, pdate, amt, rng, prep_lbl, appr_lbl)
        if src == "General":
            return self._render_general(entry_number, rows, dn, memo, pdate, amt, rng, prep_lbl, appr_lbl)
        if src == "Inventory":
            return self._render_inventory(entry_number, rows, dn, memo, pdate, amt, rng, prep_lbl, appr_lbl)
        if src == "Sales":
            return self._render_sales(entry_number, rows, dn, memo, pdate, amt, rng, prep_lbl, appr_lbl)
        if src == "Cash Receipts":
            return self._render_cash_receipt(entry_number, rows, dn, memo, pdate, amt, rng, prep_lbl)
        if src == "Payroll":
            return self._render_payroll(entry_number, rows, dn, memo, pdate, amt, rng)
        # Bank / Property / Treasury
        return self._render_treasury_property_bank(entry_number, rows, src, dn, memo, pdate, amt, rng, prep_lbl, appr_lbl, seq)

    def _render_ap_or_cd(
        self,
        entry_number: str,
        rows: list[dict[str, str]],
        src: str,
        dn: str,
        memo: str,
        pdate: dt.date,
        amt: float,
        rng: random.Random,
        prep_lbl: str,
        appr_lbl: str,
    ) -> list[tuple[str, str, str, bytes]]:
        """Render the 15-16 doc Practice Accounts Payable / Cash Disbursements packet."""
        if src == "Accounts Payable":
            m = _AP_MEMO_RE.match(memo)
            sup_name = m.group(1) if m else memo.split(" inv ")[0]
            inv_no = m.group(2) if m else dn
            inv_je = entry_number
            inv_date = pdate
            pay_je = self.cd_by_sup_inv.get((sup_name, inv_no))
            if pay_je and pay_je in self.entries:
                pay_rows = self.entries[pay_je]
                pay_date = _parse_mdy(pay_rows[0]["Posting date"])
                pay_ref = pay_rows[0]["Document number"]
            else:
                pay_je = entry_number
                pay_date = _shift_biz(inv_date, 25)
                pay_ref = f"PAYREF-{rng.randint(320, 420):04d}-{rng.randint(1, 9999):05d}"
        else:
            m = _CD_MEMO_RE.match(memo)
            sup_name = m.group(1) if m else memo.replace("AP pymt - ", "").split(" inv ")[0]
            inv_no = m.group(2) if m else dn
            pay_je = entry_number
            pay_date = pdate
            pay_ref = dn
            inv_je = self.ap_by_sup_inv.get((sup_name, inv_no), entry_number)
            inv_date = _parse_mdy(self.entries[inv_je][0]["Posting date"]) if inv_je in self.entries else _shift_biz(pay_date, -20)

        sup_row = self.suppliers_by_name.get(sup_name)
        sup_id = sup_row["Supplier ID"] if sup_row else f"supplier-{rng.randint(500, 999):05d}"
        sup_cat = (sup_row.get("Category") or "services") if sup_row else "services"
        sup_city = sup_row.get("City", self.co.city) if sup_row else self.co.city
        prof = self._entity_profile(sup_id, sup_city)

        po_rng = _stable_rng(self.seed, f"po:{sup_id}:{inv_no}")
        po_no = f"PO-{po_rng.randint(60100, 69999)}"
        po_date = _shift_biz(inv_date, -po_rng.randint(6, 18))
        gr_date = _shift_biz(inv_date, -po_rng.randint(1, 3))
        requester = po_rng.choice(self.buyers)
        stores_op = po_rng.choice(self.stores)
        line_items = self._make_line_items(po_rng, amt, sup_cat)
        pay_run = pay_ref.split("-")[1].lstrip("0") if "-" in pay_ref and len(pay_ref.split("-")) >= 2 else "340"
        first_paid_on, first_pay_je = self.first_ap_by_sup.get(sup_name, (_fmt_ymd(pay_date), pay_je))

        rel_records = f"{inv_je}, {pay_je}, {sup_id}" if pay_je != inv_je else f"{inv_je}, {sup_id}"
        search_terms = f"{inv_je}, {pay_je}, {inv_no}, {po_no}, {sup_id}" if pay_je != inv_je else f"{inv_je}, {inv_no}, {po_no}, {sup_id}"
        has_contract = rng.random() < 0.35
        contract_ref = f"SC-{rng.randint(5000, 6999)}" if has_contract else ""
        exec_signer = rng.choice(self.executives)["Name"]

        docs: list[tuple[str, str, str, bytes]] = [
            dtpl.render_entry_change_history(
                self.co, entry_number, rel_records, prof["onboarded_on"], prof["onboarded_by"], []
            ),
            dtpl.render_entry_correspondence(self.co, entry_number, search_terms, []),
            dtpl.render_ap_voucher(
                self.co, inv_je, _fmt_ymd(inv_date), f"{sup_name} ({sup_id})", inv_no, po_no, amt, prep_lbl, "clear"
            ),
            dtpl.render_purchase_order(
                self.co, inv_je, po_no, _fmt_ymd(po_date), sup_name, prof["reg_no"], prof["address"],
                _person_label(requester), appr_lbl, line_items,
            ),
            dtpl.render_supplier_invoice(
                self.co, inv_je, inv_no, _fmt_ymd(inv_date), po_no, sup_name, prof["reg_no"], prof["address"],
                prof["terms_days"], line_items, prof["account"],
            ),
            dtpl.render_goods_receipt(
                self.co, inv_je, po_no, _fmt_ymd(gr_date), sup_name, sup_cat, _person_label(stores_op),
                [(_fmt_ymd(gr_date), _person_label(stores_op), f"BAY-{po_rng.randint(1, 24):02d}", "Road")],
            ),
            dtpl.render_payment_instruction(
                self.co, pay_je, pay_ref, _fmt_ymd(pay_date), pay_run, f"{sup_name} ({sup_id})",
                inv_no, po_no, prof["account"], amt,
            ),
            dtpl.render_payment_confirmation(
                self.co, pay_je, pay_ref, _fmt_ymd(pay_date), amt, sup_name, prof["account"], prof["bank"],
            ),
            dtpl.render_bank_statement(
                self.co, self.fiscal_year, pay_je, _fmt_ymd(pay_date),
                f"AP pymt - {sup_name} inv {inv_no}", f"{amt:.2f}", "-", sup_name, prof["account"],
            ),
            dtpl.render_account_holder(
                self.co, prof["account"], sup_name, prof["address"], prof["bank"], "company",
            ),
            dtpl.render_payee_setup(
                self.co, prof["account"], sup_name, prof["address"], "vendor master",
                first_paid_on, first_pay_je, "None recorded",
            ),
            dtpl.render_vendor_master(
                self.co, sup_id, sup_name, prof["account"], sup_cat, prof["reg_no"],
                prof["address"], prof["onboarded_on"], prof["terms_days"],
            ),
            dtpl.render_vendor_change_history(
                self.co, sup_id, sup_name, prof["onboarded_on"], [],
            ),
            dtpl.render_supplier_contract_file(
                self.co, sup_id, sup_name, prof["onboarded_on"], prof["terms_days"],
                "catalogue prices fixed for the term",
                contract_ref=contract_ref,
                term_end=f"{self.fiscal_year + 2}-12-31" if contract_ref else "",
                contract_value=round(amt * 12.0, 2) if contract_ref else 0.0,
                company_signer=exec_signer,
                supplier_signer=prof["director"],
            ),
            dtpl.render_registry_extract(
                self.co, prof["reg_no"], sup_name, prof["inc_date"], "active", prof["address"],
                [(prof["owner"], "100 percent", prof["inc_date"])], [prof["director"]],
            ),
        ]

        # Optional 16th doc matching Practice AP bundles (asset_record for capex, approval_record ~12%)
        has_capex = any("FIXED ASSET 001" in r["Account"] for r in rows)
        if has_capex:
            docs.append(dtpl.render_asset_record(self.co, inv_je, po_no, inv_no, _fmt_ymd(inv_date), amt))
        elif rows[0]["Approver ID"] and rng.random() < 0.15:
            docs.append(
                dtpl.render_approval_record(
                    self.co, inv_je, _fmt_ymd(inv_date), appr_lbl,
                    [f"supplier invoice {inv_no}", f"purchase order {po_no}", f"preparer {rows[0]['Preparer ID']}"],
                )
            )
        return docs

    def _render_expense_claim(
        self,
        entry_number: str,
        rows: list[dict[str, str]],
        dn: str,
        memo: str,
        pdate: dt.date,
        amt: float,
        rng: random.Random,
        prep_lbl: str,
        appr_lbl: str,
    ) -> list[tuple[str, str, str, bytes]]:
        """Render the 8-10 doc Practice Expense Claims packet."""
        m = _EMP_MEMO_RE.search(memo)
        emp_no = m.group(1) if m else ""
        emp_row = self.staff_by_empno.get(emp_no) or self.staff_by_pid.get(rows[0]["Preparer ID"]) or self.staff[0]
        prof = self._employee_profile(emp_row)
        sub_date = _shift_biz(pdate, -rng.randint(2, 4))
        mgr_row = self.staff_by_pid.get(emp_row.get("Manager", ""))
        mgr_lbl = _person_label(mgr_row) if mgr_row else appr_lbl

        # Build claim lines matching actual ledger expense lines
        debit_rows = [r for r in rows if r["Debit"]]
        claim_lines: list[tuple[str, str, str, float, str]] = []
        is_allowance = (amt.is_integer() and 450.0 <= amt <= 500.0 and any("TRAVEL" in r["Account"] for r in debit_rows))
        for idx, dr in enumerate(debit_rows):
            lamt = float(dr["Debit"])
            acct_name = dr["Account"]
            if "TRAVEL" in acct_name:
                cat = "Travel"
                merch = "Daily travel allowance" if is_allowance else "Regional Rail Transit"
                note = "allowance per travel policy; no receipt required" if is_allowance else "site visit transport"
            elif "MEALS" in acct_name:
                cat = "Meals"
                merch = "Station Bistro"
                note = "business meal"
            else:
                cat = "Office and supplies"
                merch = "Metro Supply Depot"
                note = "consumable supplies"
            claim_lines.append((_fmt_ymd(_shift_biz(sub_date, -idx - 1)), cat, merch, lamt, note))

        # Build employee's expense claims list from actual ledger entries
        emp_entries = self.claims_by_empno.get(emp_row["Employee no"], [entry_number])[:30]
        claims_summary = []
        for cen in emp_entries:
            crows = self.entries[cen]
            cpdate = _parse_mdy(crows[0]["Posting date"])
            camt = self._entry_amount(crows)
            cappr = _person_label(self.staff_by_pid.get(crows[0]["Approver ID"]), crows[0]["Approver"], crows[0]["Approver ID"])
            claims_summary.append((crows[0]["Document number"], _fmt_ymd(_shift_biz(cpdate, -3)), cen, camt, cappr, _fmt_ymd(cpdate)))

        first_claim_je = emp_entries[0]
        first_claim_dt = _fmt_ymd(_parse_mdy(self.entries[first_claim_je][0]["Posting date"]))

        docs: list[tuple[str, str, str, bytes]] = [
            dtpl.render_entry_change_history(
                self.co, entry_number, f"{entry_number}, {emp_row['Person ID']}", "", "", []
            ),
            dtpl.render_entry_correspondence(
                self.co, entry_number, f"{entry_number}, {dn}, {emp_row['Person ID']}", []
            ),
            dtpl.render_claim_form(
                self.co, entry_number, dn, _fmt_ymd(sub_date), emp_row["Name"], emp_row["Employee no"],
                emp_row["Person ID"], emp_row["Department"], appr_lbl, _fmt_ymd(pdate),
                prof["expense_account"], claim_lines,
            ),
            dtpl.render_expense_claims_list(
                self.co, emp_row["Person ID"], emp_row["Name"], emp_row["Employee no"], claims_summary,
            ),
            dtpl.render_personnel_file(
                self.co, emp_row["Person ID"], emp_row["Name"], emp_row["Employee no"],
                emp_row["Title"], emp_row["Department"], emp_row["Site"], mgr_lbl,
                prof["hire_date"], "None recorded", prof["payroll_account"],
            ),
            dtpl.render_account_holder(
                self.co, prof["expense_account"], emp_row["Name"], prof["address"], prof["bank"], "individual",
            ),
            dtpl.render_payee_setup(
                self.co, prof["expense_account"], emp_row["Name"], prof["address"], "employee record",
                first_claim_dt, first_claim_je, "None recorded",
            ),
            dtpl.render_bank_statement(
                self.co, self.fiscal_year, entry_number, _fmt_ymd(pdate),
                memo, f"{amt:.2f}", "-", emp_row["Name"], prof["expense_account"],
            ),
        ]

        # Practice attaches expense_receipts on ~17% of claims (non-allowance multi-line/supply claims)
        if not is_allowance and rng.random() < 0.2:
            for r_idx, (edate, cat, merch, lamt, _note) in enumerate(claim_lines[:2], start=1):
                rcpt_no = f"R{rng.randint(1000000, 9999999)}"
                docs.append(
                    dtpl.render_expense_receipt(
                        self.co, entry_number, r_idx, rcpt_no, edate, merch,
                        f"180 Mill Street, {self.co.city}", "personal card", lamt, cat,
                    )
                )
        return docs

    def _render_general(
        self,
        entry_number: str,
        rows: list[dict[str, str]],
        dn: str,
        memo: str,
        pdate: dt.date,
        amt: float,
        rng: random.Random,
        prep_lbl: str,
        appr_lbl: str,
    ) -> list[tuple[str, str, str, bytes]]:
        """Render the 7-8 doc Practice General wire packet (or 3-4 doc internal journal packet)."""
        jlines = [(r["Account"].replace("Source account ", ""), r["Debit"], r["Credit"]) for r in rows]
        if dn.startswith("WIRE-"):
            m = _WIRE_MEMO_RE.match(memo)
            payee = m.group(1).strip() if m else "External Counterparty LLC"
            prof = self._entity_profile(f"wire:{payee}")
            first_dt, first_je, first_prep = self.first_wire_by_payee.get(payee, (_fmt_ymd(pdate), entry_number, prep_lbl))
            reason = memo.replace("Wire payment - ", "")
            is_individual = bool(re.match(r"^[A-Z][a-z]+ [A-Z]\. [A-Z][a-z]+$", payee))
            seq = int(entry_number.split("-")[-1])
            jv_no = f"JV-{seq:06d}"

            docs: list[tuple[str, str, str, bytes]] = [
                dtpl.render_entry_change_history(self.co, entry_number, entry_number, "", "", []),
                dtpl.render_entry_correspondence(self.co, entry_number, f"{entry_number}, {jv_no}, {dn}", []),
                dtpl.render_journal_voucher(
                    self.co, entry_number, _fmt_ymd(pdate), "payment", memo, reason,
                    prep_lbl, appr_lbl, "workflow", jlines,
                ),
                dtpl.render_wire_instruction(
                    self.co, entry_number, dn, _fmt_ymd(pdate), amt, payee, prof["account"],
                    prof["bank"], prep_lbl, appr_lbl, reason,
                ),
                dtpl.render_payee_setup(
                    self.co, prof["account"], payee, prof["address"], "payee setup form",
                    first_dt, first_je, first_prep,
                ),
                dtpl.render_bank_statement(
                    self.co, self.fiscal_year, entry_number, _fmt_ymd(pdate),
                    memo, f"{amt:.2f}", "-", payee, prof["account"],
                ),
            ]
            if is_individual:
                docs.append(dtpl.render_account_holder(self.co, prof["account"], payee, prof["address"], prof["bank"], "individual"))
            else:
                docs.append(
                    dtpl.render_registry_extract(
                        self.co, prof["reg_no"], payee, prof["inc_date"], "active", prof["address"],
                        [(prof["owner"], "100 percent", prof["inc_date"])], [prof["director"]],
                    )
                )
            if rows[0]["Approver ID"] and rng.random() < 0.25:
                docs.append(
                    dtpl.render_approval_record(
                        self.co, entry_number, _fmt_ymd(pdate), appr_lbl,
                        [f"journal request {dn}", "supporting schedule", f"preparer {rows[0]['Preparer ID']}"],
                    )
                )
            return docs

        # Non-wire internal journal
        docs = [
            dtpl.render_entry_change_history(self.co, entry_number, entry_number, "", "", []),
            dtpl.render_entry_correspondence(self.co, entry_number, f"{entry_number}, {memo[:40]}", []),
            dtpl.render_journal_voucher(
                self.co, entry_number, _fmt_ymd(pdate), "adjustment", memo, memo,
                prep_lbl, appr_lbl, "workflow", jlines,
            ),
        ]
        if rows[0]["Approver ID"] and rng.random() < 0.25:
            docs.append(
                dtpl.render_approval_record(
                    self.co, entry_number, _fmt_ymd(pdate), appr_lbl,
                    [f"journal voucher {entry_number}", "supporting schedule", f"preparer {rows[0]['Preparer ID']}"],
                )
            )
        return docs

    def _render_inventory(
        self,
        entry_number: str,
        rows: list[dict[str, str]],
        dn: str,
        memo: str,
        pdate: dt.date,
        amt: float,
        rng: random.Random,
        prep_lbl: str,
        appr_lbl: str,
    ) -> list[tuple[str, str, str, bytes]]:
        """Render the 5-doc Practice Inventory stock count packet (or 4-doc shipment packet)."""
        jlines = [(r["Account"].replace("Source account ", ""), r["Debit"], r["Credit"]) for r in rows]
        if dn.startswith("SC-"):
            site_m = re.search(r"(SITE-\d+)", dn)
            site_code = site_m.group(1) if site_m else "SITE-07"
            site_name, site_street = _SITES.get(site_code, ("Expansion warehouse", "2294 Willow Court"))
            site_label = f"{site_name} ({site_code}), {site_street}, {self.co.city}"
            counter = rng.choice(self.stores)
            site_items = [it for it in self.items if it.get("Stocked at") == site_code][:10] or self.items[:8]
            sheet_items: list[tuple[str, str, int, int, float]] = []
            sign = -1 if "INVENTORY ADJ" in rows[0]["Account"] and rows[0]["Debit"] else 1
            for idx, it in enumerate(site_items):
                ucost = max(5.0, float(it.get("Standard cost") or 40.0))
                book_q = rng.randint(400, 3200)
                if idx == 0:
                    delta_q = max(1, int(round(amt / ucost))) * sign
                    sheet_items.append((it["Item"], it["Description"], book_q, max(0, book_q + delta_q), ucost))
                else:
                    sheet_items.append((it["Item"], it["Description"], book_q, book_q, ucost))
            item_codes = [x[0] for x in sheet_items]
            mv_rows = [
                (_fmt_ymd(_shift_biz(pdate, -rng.randint(5, 60))), "receipt" if i % 2 == 0 else "shipment", site_code, item_codes[i % len(item_codes)], rng.randint(10, 60) * (1 if i % 2 == 0 else -1), f"DN-{rng.randint(11000, 17500)}", entry_number)
                for i in range(6)
            ]
            return [
                dtpl.render_entry_change_history(self.co, entry_number, f"{entry_number}, {dn}", "", "", []),
                dtpl.render_entry_correspondence(self.co, entry_number, f"{entry_number}, {dn}", []),
                dtpl.render_journal_voucher(
                    self.co, entry_number, _fmt_ymd(pdate), "inventory_adjustment", memo, memo,
                    prep_lbl, appr_lbl, "workflow", jlines,
                ),
                dtpl.render_stock_count_sheet(
                    self.co, dn, _fmt_ymd(pdate), site_label, _person_label(counter), entry_number, sheet_items,
                ),
                dtpl.render_stock_movements(self.co, self.fiscal_year, item_codes, mv_rows),
            ]

        # Shipment DN-... COGS entry
        inv_m = _DN_INV_RE.search(memo)
        inv_no = inv_m.group(1) if inv_m else f"INV-{rng.randint(33800, 41500)}"
        so_no = f"SO-{rng.randint(601000, 659000)}"
        it = rng.choice(self.items) if self.items else {"Item": "P-01"}
        return [
            dtpl.render_entry_change_history(self.co, entry_number, f"{entry_number}, {dn}", "", "", []),
            dtpl.render_entry_correspondence(self.co, entry_number, f"{entry_number}, {dn}, {inv_no}", []),
            dtpl.render_dispatch_record(self.co, entry_number, so_no, inv_no, dn, _fmt_ymd(pdate), "Spares depot", entry_number),
            dtpl.render_stock_movements(
                self.co, self.fiscal_year, [it["Item"]],
                [(_fmt_ymd(pdate), "shipment", "SITE-05", it["Item"], -rng.randint(5, 40), dn, entry_number)],
            ),
        ]

    def _render_sales(
        self,
        entry_number: str,
        rows: list[dict[str, str]],
        dn: str,
        memo: str,
        pdate: dt.date,
        amt: float,
        rng: random.Random,
        prep_lbl: str,
        appr_lbl: str,
    ) -> list[tuple[str, str, str, bytes]]:
        """Render the 10-doc Practice Sales invoice packet (or 8-doc credit note packet)."""
        is_cn = dn.startswith("CN-")
        m_sr = _SALES_SR_RE.match(memo)
        m_cn = _SALES_CN_RE.match(memo)
        if m_sr:
            cust_name = m_sr.group(1)
            rep_row = self.staff_by_empno.get(m_sr.group(3)) or rng.choice(self.sales_reps)
        elif m_cn:
            cust_name = m_cn.group(1)
            rep_row = rng.choice(self.sales_reps)
        else:
            cust_name = memo.split(" inv ")[0]
            rep_row = rng.choice(self.sales_reps)

        cust_row = self.customers_by_name.get(cust_name)
        cust_id = cust_row["Customer ID"] if cust_row else f"customer-{rng.randint(700, 999):06d}"
        cust_city = cust_row.get("City", self.co.city) if cust_row else self.co.city
        prof = self._entity_profile(cust_id, cust_city)
        rep_lbl = _person_label(rep_row)

        so_no = f"SO-{rng.randint(601000, 659000)}"
        cpo_ref = f"CPO-{rng.randint(310000, 699999)}"
        net_amt = round(amt / 1.065, 2)
        booked = self.q4_sales_by_empno.get(rep_row["Employee no"], round(rng.uniform(950000, 1800000), 2))
        target = round(booked * rng.uniform(0.82, 0.96), 2)
        payout = round(booked * 0.04, 2)
        line_items = self._make_line_items(rng, net_amt, "goods")
        exec_signer = rng.choice(self.executives)["Name"]

        docs: list[tuple[str, str, str, bytes]] = [
            dtpl.render_entry_change_history(self.co, entry_number, f"{entry_number}, {cust_id}", "", "", []),
            dtpl.render_entry_correspondence(self.co, entry_number, f"{entry_number}, {dn}, {cust_id}", []),
            dtpl.render_customer_master(
                self.co, cust_id, cust_name, prof["account"], prof["terms_days"], prof["reg_no"], prof["address"], rep_lbl,
            ),
            dtpl.render_contract_file(
                self.co, cust_id, cust_name, prof["onboarded_on"], "",
                company_signer=exec_signer, customer_signer=prof["director"],
            ),
            dtpl.render_registry_extract(
                self.co, prof["reg_no"], cust_name, prof["inc_date"], "active", prof["address"],
                [(prof["owner"], "100 percent", prof["inc_date"])], [prof["director"]],
            ),
            dtpl.render_bonus_plan_statement(
                self.co, rep_row["Person ID"], rep_row["Name"], rep_row["Employee no"],
                rep_row["Title"], self.fiscal_year, target, booked, payout,
            ),
            dtpl.render_incentive_statement(
                self.co, rep_row["Person ID"], rep_row["Name"], rep_row["Employee no"],
                rep_row["Title"], self.fiscal_year, target, booked, payout,
                "None recorded", 0.0, "-", "-",
            ),
        ]

        if is_cn:
            orig_inv = f"INV-{rng.randint(33800, 41500)}"
            docs.append(
                dtpl.render_credit_note(
                    self.co, entry_number, dn, _fmt_ymd(pdate), cust_id, cust_name,
                    prof["address"], orig_inv, amt, "goods returned",
                )
            )
        else:
            dn_je = self.dn_by_sales_inv.get(dn)
            if dn_je and dn_je in self.entries:
                dn_no = self.entries[dn_je][0]["Document number"]
                ship_date = _parse_mdy(self.entries[dn_je][0]["Posting date"])
            else:
                dn_je = entry_number
                dn_no = f"DN-{rng.randint(11100, 17800)}"
                ship_date = pdate
            docs.extend([
                dtpl.render_customer_invoice(
                    self.co, entry_number, dn, _fmt_ymd(pdate), cust_name, so_no, amt,
                    f"Net {prof['terms_days']} days",
                    customer_id=cust_id, customer_addr=prof["address"], cpo_ref=cpo_ref,
                    terms_days=prof["terms_days"], line_items=line_items,
                ),
                dtpl.render_sales_order(
                    self.co, entry_number, so_no, cust_name, cust_id, cpo_ref, rep_lbl, "None recorded", line_items,
                ),
                dtpl.render_dispatch_record(
                    self.co, entry_number, so_no, dn, dn_no, _fmt_ymd(ship_date), "Spares depot", dn_je,
                ),
            ])
        return docs

    def _render_cash_receipt(
        self,
        entry_number: str,
        rows: list[dict[str, str]],
        dn: str,
        memo: str,
        pdate: dt.date,
        amt: float,
        rng: random.Random,
        prep_lbl: str,
    ) -> list[tuple[str, str, str, bytes]]:
        """Render routine Cash Receipts packet."""
        m = _CR_MEMO_RE.match(memo)
        cust_name = m.group(1) if m else memo
        cust_row = self.customers_by_name.get(cust_name)
        cust_id = cust_row["Customer ID"] if cust_row else f"customer-{rng.randint(700, 999):06d}"
        prof = self._entity_profile(cust_id, cust_row.get("City", self.co.city) if cust_row else self.co.city)
        rep = rng.choice(self.sales_reps)
        return [
            dtpl.render_entry_change_history(self.co, entry_number, f"{entry_number}, {cust_id}", "", "", []),
            dtpl.render_entry_correspondence(self.co, entry_number, f"{entry_number}, {dn}, {cust_id}", []),
            dtpl.render_bank_statement(
                self.co, self.fiscal_year, entry_number, _fmt_ymd(pdate), memo, "-", f"{amt:.2f}", cust_name, prof["account"],
            ),
            dtpl.render_customer_master(
                self.co, cust_id, cust_name, prof["account"], prof["terms_days"], prof["reg_no"], prof["address"], _person_label(rep),
            ),
        ]

    def _render_payroll(
        self,
        entry_number: str,
        rows: list[dict[str, str]],
        dn: str,
        memo: str,
        pdate: dt.date,
        amt: float,
        rng: random.Random,
    ) -> list[tuple[str, str, str, bytes]]:
        """Render routine Payroll packet."""
        emp_no = dn.split("-")[-1]
        emp_row = self.staff_by_empno.get(emp_no) or self.staff[0]
        prof = self._employee_profile(emp_row)
        mgr_row = self.staff_by_pid.get(emp_row.get("Manager", ""))
        net_cash = float(next((r["Credit"] for r in rows if "CASH 002" in r["Account"] and r["Credit"]), amt))
        return [
            dtpl.render_entry_change_history(self.co, entry_number, f"{entry_number}, {emp_row['Person ID']}", "", "", []),
            dtpl.render_entry_correspondence(self.co, entry_number, f"{entry_number}, {dn}, {emp_row['Person ID']}", []),
            dtpl.render_personnel_file(
                self.co, emp_row["Person ID"], emp_row["Name"], emp_row["Employee no"],
                emp_row["Title"], emp_row["Department"], emp_row["Site"], _person_label(mgr_row),
                prof["hire_date"], "None recorded", prof["payroll_account"],
            ),
            dtpl.render_account_holder(
                self.co, prof["payroll_account"], emp_row["Name"], prof["address"], prof["bank"], "individual",
            ),
            dtpl.render_payee_setup(
                self.co, prof["payroll_account"], emp_row["Name"], prof["address"], "employee record",
                prof["hire_date"], entry_number, "None recorded",
            ),
            dtpl.render_bank_statement(
                self.co, self.fiscal_year, entry_number, _fmt_ymd(pdate),
                memo, f"{net_cash:.2f}", "-", emp_row["Name"], prof["payroll_account"],
            ),
        ]

    def _render_treasury_property_bank(
        self,
        entry_number: str,
        rows: list[dict[str, str]],
        src: str,
        dn: str,
        memo: str,
        pdate: dt.date,
        amt: float,
        rng: random.Random,
        prep_lbl: str,
        appr_lbl: str,
        seq: int,
    ) -> list[tuple[str, str, str, bytes]]:
        """Render routine Bank / Property / Treasury packet."""
        if dn.startswith("WIRE-"):
            return self._render_general(entry_number, rows, dn, memo, pdate, amt, rng, prep_lbl, appr_lbl)
        jlines = [(r["Account"].replace("Source account ", ""), r["Debit"], r["Credit"]) for r in rows]
        return [
            dtpl.render_entry_change_history(self.co, entry_number, entry_number, "", "", []),
            dtpl.render_entry_correspondence(self.co, entry_number, f"{entry_number}, {dn}", []),
            dtpl.render_journal_voucher(
                self.co, entry_number, _fmt_ymd(pdate), src.lower(), memo, memo,
                prep_lbl, appr_lbl, "workflow", jlines,
            ),
            dtpl.render_bank_statement(
                self.co, self.fiscal_year, entry_number, _fmt_ymd(pdate),
                memo, f"{amt:.2f}", "-", self.co.primary_bank, self.co.company_account,
            ),
        ]


@lru_cache(maxsize=8)
def _cached_renderer(case_dir_str: str) -> RoutineBundleRenderer:
    return RoutineBundleRenderer(Path(case_dir_str))


def render_routine_bundle(
    entry_number: str,
    case_dir: str | Path,
) -> list[tuple[str, str, str, bytes]]:
    """Render a routine PBC document bundle on demand for any entry in `case_dir`.

    Public entry point referenced by `case.json["routine_renderer"]` so the gym's
    local API stand-in can serve consistent routine packets for any of the ~45,000
    ordinary ledger entries without pre-writing all of them to disk.

    Args:
        entry_number: Ledger `Entry number` (e.g. `GJ-2024-0002906`).
        case_dir: Path to the generated case directory.

    Returns:
        List of `(filename, mime_type, document_type, content_bytes)` tuples.
    """
    return _cached_renderer(str(Path(case_dir).resolve())).render_routine_bundle(entry_number)
