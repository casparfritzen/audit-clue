"""Deterministic entity, ID, and fiscal-year renamer for Practice background data.

Consistently maps the Practice company, parent company, company code, addresses,
cities, banks, registration numbers, all staff names and employee numbers, all
suppliers, all customers, and all unlisted wire payees to fresh fictional
identities per seed, and shifts all dates and year-stamped identifiers to a new
fiscal year across both the ledger and every CSV/HTML/PDF file in records/.
"""

from __future__ import annotations

import calendar
import csv
import datetime as dt
import gzip
import random
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pypdf

from forensics.gym.generators.inject.config import (
    CANDIDATE_FISCAL_YEARS,
    PRACTICE_CITY,
    PRACTICE_COMPANY,
    PRACTICE_COMPANY_CODE,
    PRACTICE_COMPANY_TOKEN,
    PRACTICE_FISCAL_YEAR,
    PRACTICE_PARENT_COMPANY,
    PRACTICE_REG_NO,
    PRACTICE_STREET,
)
from forensics.gym.generators.inject.pdf_writer import write_text_pdf

# Fresh fictional name pools disjoint from Practice names and syllables
_COMPANY_ROOTS = (
    "Calder", "Kestrel", "Meridian", "Solis", "Barrow", "Norden",
    "Halcyon", "Rowan", "Vanguard", "Keystone", "Cobalt", "Summit",
    "Redwood", "Strata", "Beacon", "Pinnacle", "Granite", "Helios",
)
_COMPANY_INDUSTRIES = (
    "Precision Systems, Inc.",
    "Aerospace Components, Inc.",
    "Orbital Dynamics, Inc.",
    "Industrial Photonics, Inc.",
    "Cryogenic Engineering, Inc.",
    "Propulsion Works, Inc.",
    "Avionics Fabrication, Inc.",
    "Turbine Manufacturing, Inc.",
)

_FIRST_NAMES = (
    "Arthur", "Beatrice", "Caleb", "Daphne", "Elias", "Fiona", "Gideon", "Hannah",
    "Isaac", "Josephine", "Kenneth", "Lydia", "Malcolm", "Nadia", "Oliver", "Phoebe",
    "Quentin", "Rosalind", "Samuel", "Tessa", "Ulysses", "Valerie", "Walter", "Xenia",
    "Yosef", "Zara", "Adrian", "Bianca", "Cedric", "Delia", "Edmund", "Freya",
    "Graham", "Helena", "Irving", "Juliet", "Kieran", "Linnea", "Marcus", "Naomi",
    "Oscar", "Paloma", "Ronan", "Sylvia", "Tobias", "Una", "Victor", "Wanda",
    "Xavier", "Yvonne", "Alistair", "Bridget", "Colin", "Diana", "Evelyn", "Felix",
    "Gemma", "Hector", "Ingrid", "Jasper", "Katrina", "Leon", "Miriam", "Nathan",
    "Ophelia", "Patrick", "Rachel", "Simon", "Tabitha", "Vincent", "Wendy", "Zoe",
    "Bernard", "Clara-May", "Desmond", "Estelle", "Francis", "Gloria", "Harold", "Irene",
)
_MIDDLE_INITIALS = tuple("ABCDEFGHJKLMNPRSTUVWYZ")
_LAST_NAMES = (
    "Abbott", "Balfour", "Carlisle", "Davenport", "Ellington", "Fairfax", "Gallagher",
    "Harrington", "Ingram", "Jarvis", "Kensington", "Lancaster", "MacAllister", "Needham",
    "Osborne", "Pendleton", "Quigley", "Radcliffe", "Sinclair", "Templeton", "Underwood",
    "Vance", "Whitaker", "Yardley", "Zimmerman", "Albright", "Bramwell", "Chambers",
    "Delaney", "Emerson", "Fletcher", "Garrison", "Hendricks", "Iversen", "Jennings",
    "Keller", "Lombard", "Manning", "Norris", "Oakhurst", "Pritchard", "Ramsey",
    "Shepherd", "Thornton", "Upton", "Vernon", "Wallace", "Younger", "Ashford",
    "Beckett", "Calhoun", "Drummond", "Everett", "Farrell", "Goodwin", "Holloway",
    "Irwin", "Kaufman", "Langley", "Mercer", "Nolan", "Olsen", "Prescott",
    "Reeves", "Sutton", "Tanner", "Vaughan", "Waverly", "Benson", "Conrad",
    "Dalton", "Ellis", "Foster", "Grant", "Hayden", "Keating", "Lawson",
    "Maddox", "Nash", "Owen", "Parker", "Quinn", "Reed", "Sawyer",
    "Turner", "Walsh", "Barker", "Cowan", "Dixon", "Finch", "Greer",
    "Hollis", "Kerr", "Lloyd", "Mason", "Neal", "Patton", "Rossi",
    "Sloane", "Travis", "Webb", "Boyd", "Cross", "Doyle", "Flynn",
    "Hale", "Kent", "Lowell", "Myers", "Page", "Rowe", "Steele",
)

_ENTITY_PREFIXES = (
    "Aspen", "Barrow", "Beacon", "Beryl", "Bracken", "Bramble", "Bridge", "Canyon",
    "Capstone", "Cedar", "Chestnut", "Cinder", "Clear", "Cobalt", "Copper", "Crest",
    "Cypress", "Flint", "Foothill", "Glen", "Granite", "Halcyon", "Harbor", "Hawthorn",
    "Helios", "Highland", "Hollis", "Iron", "Juniper", "Kestrel", "Keystone", "Kova",
    "Lark", "Laurel", "Linden", "Lowland", "Maple", "Meadow", "Meridian", "Mesa",
    "Midland", "Norden", "Ochre", "Opal", "Pinnacle", "Poplar", "Prairie", "Quartz",
    "Redwood", "River", "Rowan", "Sable", "Saffron", "Sequoia", "Silver", "Slate",
    "Solis", "Spruce", "Strata", "Summit", "Sycamore", "Teak", "Tide", "Timber",
    "Trellis", "Upland", "Valence", "Vance", "Vanguard", "Walnut", "Willow", "Yarrow",
)
_ENTITY_SUFFIX_PARTS = (
    "crest", "vale", "ridge", "brook", "field", "haven", "stone", "point",
    "ford", "view", "gate", "side", "wood", "mont", "ton", "spire",
    "bank", "moor", "dale", "croft", "line", "reach", "wick", "glen",
)
_CITIES = (
    "Riverton", "Silvercrest", "Oakridge", "Pinehurst", "Clearview",
    "Glenwood", "Fairhaven", "Westbrook", "Crestview", "Stonebridge",
)
_STREETS = (
    "4120 Maple Avenue", "1845 Cedar Drive", "6290 Walnut Street",
    "3115 Chestnut Road", "7408 Spruce Lane", "5582 Poplar Way",
    "2294 Willow Court", "8810 Laurel Place",
)
_BANKS = (
    "Riverton Commercial Bank",
    "Crestview Trust Bank",
    "Westbrook Mercantile Bank",
    "Oakridge Corporate Bank",
)

_DATE_MDY_RE = re.compile(r"\b(\d{2})/(\d{2})/(20\d{2})\b")
_DATE_YMD_RE = re.compile(r"\b(20\d{2})-(\d{2})-(\d{2})\b")
_COMBINED_DATE_YEAR_RE = re.compile(
    r"\b(?P<mdy>\d{2}/\d{2}/20\d{2})\b"
    r"|\b(?P<ymd>20\d{2}-\d{2}-\d{2})\b"
    r"|(?<!\d)(?P<yr>201\d|202\d)(?!\d)"
)
_YM_RE = re.compile(r"\b(20\d{2})-(0[1-9]|1[0-2])\b")
_YQ_RE = re.compile(r"\b(20\d{2})-(Q[1-4])\b")
_YEAR_ID_RE = re.compile(r"\b(GJ|BR|BM|MM|CE|SC|PAYSLIP)-(20\d{2})-")
_BARE_YEAR_RE = re.compile(r"\b(201\d|202\d)\b")
_REG_RE = re.compile(r"\bREG-\d+\b")
_ACCT_RE = re.compile(r"\bACCT-\d+\b")
_WIRE_MEMO_PAYEE_RE = re.compile(
    r"^Wire payment - ([A-Z][A-Za-z0-9&'.-]*(?:\s+[A-Z][A-Za-z0-9&'.-]*){0,5})"
)
_LEGAL_ENTITY_RE = re.compile(
    r"\b([A-Z][A-Za-z0-9&'.-]*(?:\s+[A-Z][A-Za-z0-9&'.-]*){0,4}\s+"
    r"(?:Inc\.?|LLC|Ltd|Corp|LLP|Co|Bank|Properties|Agency|Planning|Realty|Leasing|Insurance|Holdings|Group))\b"
)
_ADDRESS_RE = re.compile(
    r"\b\d{3,5}\s+[A-Z][a-z]+\s+(?:Road|Street|Lane|Avenue|Way|Drive|Court|Place)\b"
)
_AP_MEMO_RE = re.compile(r"^(.+?)(\s+(?:inv|credit note|cn|reversal)\s+.*)$", re.IGNORECASE)
_CD_MEMO_RE = re.compile(r"^(AP pymt - )(.+?)(\s+inv\s+.*)$", re.IGNORECASE)
_CR_MEMO_RE = re.compile(r"^(Deposit - )(.+)$")
_EMP_NUM_MEMO_RE = re.compile(r"^(Expense claim EC-\d+ employee |Payroll \d{4}-\d{2} employee )(\d{6})$")
_SALES_SR_RE = re.compile(r"^(.+?)(\s+inv\s+INV-\d+\s+SR\s+)(\d{6})$")


def _compute_week_shift_days(fiscal_year: int) -> int:
    """Return the nearest whole-week offset (multiple of 7 days) from Practice FY to fiscal_year."""
    raw_days = (dt.date(fiscal_year, 7, 1) - dt.date(PRACTICE_FISCAL_YEAR, 7, 1)).days
    return round(raw_days / 7) * 7


def _nearest_weekday_in_bounds(d: dt.date, lo: dt.date, hi: dt.date) -> dt.date:
    """Clamp date `d` into [lo, hi] and snap to Mon-Fri inside [lo, hi]."""
    if d < lo:
        d = lo
    elif d > hi:
        d = hi
    while d.weekday() >= 5:
        if d + dt.timedelta(days=1) <= hi:
            d += dt.timedelta(days=1)
        else:
            d -= dt.timedelta(days=1)
    return d


def _shift_ymd(year: int, month: int, day: int, delta: int) -> tuple[int, int, int]:
    """Shift a calendar date by delta years, clamping Feb 29 on non-leap years."""
    ny = year + delta
    if month == 2 and day == 29 and not calendar.isleap(ny):
        day = 28
    return ny, month, day


def shift_calendar_date(d: dt.date, fiscal_year: int, year_delta: int, week_shift_days: int) -> dt.date:
    """Map a Practice date onto the target fiscal year's business calendar.

    For dates inside the Practice ledger window (2025-01-01..2026-01-31), applies
    a whole-week shift (`week_shift_days`) so Mon-Fri weekdays, Tuesday payment
    runs, posting gaps, and chronological invoice-before-payment order are preserved
    with zero weekend postings across leap and non-leap years. Boundary days that
    cross Dec 31 / Jan 1 are clamped to the nearest weekday inside the target period.
    Historical dates outside the ledger window shift cleanly by `year_delta` years.
    """
    if year_delta == 0:
        return d
    p_start = dt.date(PRACTICE_FISCAL_YEAR, 1, 1)
    p_fy_end = dt.date(PRACTICE_FISCAL_YEAR, 12, 31)
    p_end = dt.date(PRACTICE_FISCAL_YEAR + 1, 1, 31)
    if p_start <= d <= p_end:
        shifted = d + dt.timedelta(days=week_shift_days)
        if d <= p_fy_end:
            return _nearest_weekday_in_bounds(shifted, dt.date(fiscal_year, 1, 1), dt.date(fiscal_year, 12, 31))
        return _nearest_weekday_in_bounds(shifted, dt.date(fiscal_year + 1, 1, 1), dt.date(fiscal_year + 1, 1, 31))
    ny, nm, nd = _shift_ymd(d.year, d.month, d.day, year_delta)
    return dt.date(ny, nm, nd)


def shift_date_str_mdy(raw: str, year_delta: int, fiscal_year: int | None = None, week_shift_days: int | None = None) -> str:
    """Shift an MM/DD/YYYY string using the shared business calendar."""
    m = _DATE_MDY_RE.fullmatch(raw.strip())
    if not m:
        return raw
    mm, dd, yy = int(m.group(1)), int(m.group(2)), int(m.group(3))
    try:
        src = dt.date(yy, mm, dd)
    except ValueError:
        ny, nm, nd = _shift_ymd(yy, mm, dd, year_delta)
        return f"{nm:02d}/{nd:02d}/{ny:04d}"
    fy = fiscal_year if fiscal_year is not None else PRACTICE_FISCAL_YEAR + year_delta
    wsd = week_shift_days if week_shift_days is not None else _compute_week_shift_days(fy)
    dst = shift_calendar_date(src, fy, year_delta, wsd)
    return f"{dst.month:02d}/{dst.day:02d}/{dst.year:04d}"


def shift_date_str_ymd(raw: str, year_delta: int, fiscal_year: int | None = None, week_shift_days: int | None = None) -> str:
    """Shift a YYYY-MM-DD string using the shared business calendar."""
    m = _DATE_YMD_RE.fullmatch(raw.strip())
    if not m:
        return raw
    yy, mm, dd = int(m.group(1)), int(m.group(2)), int(m.group(3))
    try:
        src = dt.date(yy, mm, dd)
    except ValueError:
        ny, nm, nd = _shift_ymd(yy, mm, dd, year_delta)
        return f"{ny:04d}-{nm:02d}-{nd:02d}"
    fy = fiscal_year if fiscal_year is not None else PRACTICE_FISCAL_YEAR + year_delta
    wsd = week_shift_days if week_shift_days is not None else _compute_week_shift_days(fy)
    dst = shift_calendar_date(src, fy, year_delta, wsd)
    return f"{dst.year:04d}-{dst.month:02d}-{dst.day:02d}"


@dataclass
class RenamePlan:
    """Complete deterministic mapping from Practice identities to fresh seed identities."""

    seed: int
    fiscal_year: int
    year_delta: int
    week_shift_days: int
    company_name: str
    parent_company: str
    company_code: str
    company_street: str
    company_city: str
    company_reg_no: str
    primary_bank: str
    secondary_bank: str
    company_bank_account: str
    payroll_bank_account: str
    person_map: dict[str, str] = field(default_factory=dict)
    empno_map: dict[str, str] = field(default_factory=dict)
    entity_map: dict[str, str] = field(default_factory=dict)
    city_map: dict[str, str] = field(default_factory=dict)
    address_map: dict[str, str] = field(default_factory=dict)
    reg_map: dict[str, str] = field(default_factory=dict)
    acct_map: dict[str, str] = field(default_factory=dict)
    # Practice original names for zero-leakage validation
    practice_names: set[str] = field(default_factory=set)
    # Compiled single-pass replacer for records & fallback memos
    _full_map: dict[str, str] = field(default_factory=dict, repr=False)
    _full_re: re.Pattern[str] | None = field(default=None, repr=False)

    def compile(self) -> None:
        """Build a longest-match-first regex over all renamed strings."""
        merged: dict[str, str] = {}
        merged[PRACTICE_COMPANY] = self.company_name
        merged[PRACTICE_PARENT_COMPANY] = self.parent_company
        merged[PRACTICE_COMPANY_CODE] = self.company_code
        merged[PRACTICE_STREET] = self.company_street
        merged[PRACTICE_REG_NO] = self.company_reg_no
        merged["Dunmore Credit Bank"] = self.primary_bank
        merged["Fenford Bank Corp"] = self.secondary_bank
        merged["Vexington Bank"] = self.secondary_bank
        for d in (
            self.person_map,
            self.entity_map,
            self.address_map,
            self.city_map,
            self.reg_map,
            self.acct_map,
        ):
            for k, v in d.items():
                if k and k != v:
                    merged[k] = v
        # Ensure standalone 'Anron' token is also replaced if left over
        merged[PRACTICE_COMPANY_TOKEN] = self.company_name.split()[0]
        self._full_map = merged
        keys = sorted(merged.keys(), key=len, reverse=True)
        self._full_re = re.compile("|".join(re.escape(k) for k in keys)) if keys else None

    def replace_names(self, text: str) -> str:
        """Replace all Practice proper nouns, addresses, cities, and IDs in text."""
        if not text or self._full_re is None:
            return text
        out = self._full_re.sub(lambda m: self._full_map[m.group(0)], text)
        return out

    def replace_empnos(self, text: str) -> str:
        """Replace mapped 6-digit employee numbers appearing as standalone tokens."""
        if not text or not self.empno_map:
            return text
        return re.sub(r"\b(\d{6})\b", lambda m: self.empno_map.get(m.group(1), m.group(1)), text)

    def shift_date(self, d: dt.date) -> dt.date:
        """Map a Practice date onto this seed's shared business calendar."""
        return shift_calendar_date(d, self.fiscal_year, self.year_delta, self.week_shift_days)

    def shift_years_in_text(self, text: str) -> str:
        """Shift all dates (via shared business calendar) and year tokens in one pass."""
        if not text or self.year_delta == 0:
            return text
        d = self.year_delta
        fy = self.fiscal_year
        wsd = self.week_shift_days

        def _repl(m: re.Match[str]) -> str:
            if m.group("mdy") is not None:
                return shift_date_str_mdy(m.group("mdy"), d, fiscal_year=fy, week_shift_days=wsd)
            if m.group("ymd") is not None:
                return shift_date_str_ymd(m.group("ymd"), d, fiscal_year=fy, week_shift_days=wsd)
            yr = int(m.group("yr"))
            return f"{yr + d:04d}" if 2010 <= yr <= 2027 else m.group("yr")

        return _COMBINED_DATE_YEAR_RE.sub(_repl, text)

    def transform_text(self, text: str, replace_empno: bool = True) -> str:
        """Apply full name, employee-number, and fiscal-year renaming to free text."""
        out = self.replace_names(text)
        if replace_empno:
            out = self.replace_empnos(out)
        out = self.shift_years_in_text(out)
        return out

    def transform_filename(self, rel_path: str) -> str:
        """Shift fiscal-year tokens inside relative record filenames."""
        if self.year_delta == 0:
            return rel_path
        fy_old = str(PRACTICE_FISCAL_YEAR)
        fy_next_old = str(PRACTICE_FISCAL_YEAR + 1)
        fy_new = str(self.fiscal_year)
        fy_next_new = str(self.fiscal_year + 1)
        # Replace next year first only if distinct from fy_new to avoid double-replacement
        sentinel_next = "__NEXT_FY__"
        out = rel_path.replace(fy_next_old, sentinel_next)
        out = out.replace(fy_old, fy_new)
        out = out.replace(sentinel_next, fy_next_new)
        return out

    def rename_ledger_row(self, row: dict[str, str]) -> dict[str, str]:
        """Fast structured rename for one Practice ledger CSV row."""
        out = dict(row)
        # Entry number & posting date
        en = out["Entry number"]
        out["Entry number"] = _YEAR_ID_RE.sub(
            lambda m: f"{m.group(1)}-{int(m.group(2)) + self.year_delta:04d}-", en
        )
        out["Posting date"] = shift_date_str_mdy(
            out["Posting date"],
            self.year_delta,
            fiscal_year=self.fiscal_year,
            week_shift_days=self.week_shift_days,
        )
        out["Company"] = self.company_name
        out["Company code"] = self.company_code

        # Preparer & Approver
        prep = out["Preparer"]
        if prep and prep != "SYSTEM":
            out["Preparer"] = self.person_map.get(prep, self.replace_names(prep))
        appr = out["Approver"]
        if appr:
            out["Approver"] = self.person_map.get(appr, self.replace_names(appr))

        # Document number (shift PAYSLIP / SC / BR / year-prefixed doc numbers & empnos)
        dn = out["Document number"]
        if dn.startswith("PAYSLIP-"):
            parts = dn.split("-")
            if len(parts) == 4:
                ny = int(parts[1]) + self.year_delta
                nemp = self.empno_map.get(parts[3], parts[3])
                dn = f"PAYSLIP-{ny:04d}-{parts[2]}-{nemp}"
        elif dn.startswith(("SC-", "BR-", "TL-", "RCF-")) or dn[:4].isdigit():
            dn = self.shift_years_in_text(dn)
        out["Document number"] = dn

        # Fast-path memo renaming by Source pattern
        memo = out["Memo"]
        src = out["Source"]
        if src == "Sales":
            m_sr = _SALES_SR_RE.match(memo)
            if m_sr:
                cust = self.entity_map.get(m_sr.group(1), self.replace_names(m_sr.group(1)))
                emp = self.empno_map.get(m_sr.group(3), m_sr.group(3))
                out["Memo"] = f"{cust}{m_sr.group(2)}{emp}"
                return out
            m_ap = _AP_MEMO_RE.match(memo)
            if m_ap:
                cust = self.entity_map.get(m_ap.group(1), self.replace_names(m_ap.group(1)))
                out["Memo"] = f"{cust}{m_ap.group(2)}"
                return out
        elif src == "Accounts Payable":
            m_ap = _AP_MEMO_RE.match(memo)
            if m_ap:
                sup = self.entity_map.get(m_ap.group(1), self.replace_names(m_ap.group(1)))
                rest = self.shift_years_in_text(m_ap.group(2)) if "202" in m_ap.group(2) else m_ap.group(2)
                out["Memo"] = f"{sup}{rest}"
                return out
        elif src == "Cash Disbursements":
            m_cd = _CD_MEMO_RE.match(memo)
            if m_cd:
                sup = self.entity_map.get(m_cd.group(2), self.replace_names(m_cd.group(2)))
                rest = self.shift_years_in_text(m_cd.group(3)) if "202" in m_cd.group(3) else m_cd.group(3)
                out["Memo"] = f"{m_cd.group(1)}{sup}{rest}"
                return out
        elif src == "Cash Receipts":
            m_cr = _CR_MEMO_RE.match(memo)
            if m_cr:
                cust = self.entity_map.get(m_cr.group(2), self.replace_names(m_cr.group(2)))
                out["Memo"] = f"{m_cr.group(1)}{cust}"
                return out
        elif src in ("Expense Claims", "Payroll"):
            m_emp = _EMP_NUM_MEMO_RE.match(memo)
            if m_emp:
                prefix = self.shift_years_in_text(m_emp.group(1))
                emp = self.empno_map.get(m_emp.group(2), m_emp.group(2))
                out["Memo"] = f"{prefix}{emp}"
                return out
        elif src == "Inventory":
            if memo.startswith("Cost of goods sold relief"):
                return out
            out["Memo"] = self.shift_years_in_text(memo)
            return out
        elif src == "Bank":
            if "Anron" not in memo and "202" not in memo:
                return out

        # Fallback full replacement (General, Property, Treasury, rare memos)
        out["Memo"] = self.transform_text(memo, replace_empno=True)
        return out


def _parse_csv_rows(path: Path) -> list[dict[str, str]]:
    """Parse a Cortea metadata-prefixed CSV file into dict rows."""
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    blank = next((i for i, l in enumerate(lines) if l.strip() == ""), None)
    data = [l for l in (lines[blank + 1 :] if blank is not None else lines) if l.strip()]
    return list(csv.DictReader(data)) if data else []


def _extract_legal_suffix(name: str) -> tuple[str, str]:
    """Split an entity name into (stem, descriptor+legal_suffix) so industry stays realistic."""
    tokens = name.split()
    if len(tokens) <= 1:
        return name, ""
    # Usually token 0 is the fictional proper word (e.g. 'Vexford Security LLC' -> 'Vexford', 'Security LLC')
    return tokens[0], " ".join(tokens[1:])


def build_rename_plan(practice_dir: Path, seed: int) -> RenamePlan:
    """Inspect the Practice dataset and deterministically construct a full RenamePlan.

    Args:
        practice_dir: Path to read-only raw_data/practice/.
        seed: Integer RNG seed governing company, people, entity, and fiscal year choices.

    Returns:
        Compiled RenamePlan ready to rename ledger rows and all records files.
    """
    rng = random.Random(seed * 7919 + 17)

    fiscal_year = CANDIDATE_FISCAL_YEARS[seed % len(CANDIDATE_FISCAL_YEARS)]
    year_delta = fiscal_year - PRACTICE_FISCAL_YEAR

    co_root = rng.choice(_COMPANY_ROOTS)
    co_ind = rng.choice(_COMPANY_INDUSTRIES)
    company_name = f"{co_root} {co_ind}"
    parent_company = f"{co_root} Group Holdings Inc"
    company_code = f"{co_root[:2].upper()}{20 + (seed % 70)}"
    company_street = rng.choice(_STREETS)
    cities_shuffled = list(_CITIES)
    rng.shuffle(cities_shuffled)
    company_city = cities_shuffled[0]
    company_reg_no = f"REG-{rng.randint(20000000, 89999999)}"
    banks_shuffled = list(_BANKS)
    rng.shuffle(banks_shuffled)
    primary_bank = banks_shuffled[0]
    secondary_bank = banks_shuffled[1]
    company_bank_account = f"ACCT-{rng.randint(110000000000, 899999999999)}"
    payroll_bank_account = f"ACCT-{rng.randint(110000000000, 899999999999)}"

    rec_dir = practice_dir / "records"
    staff_rows = _parse_csv_rows(rec_dir / "company/staff-directory.csv")
    supplier_rows = _parse_csv_rows(rec_dir / "company/supplier-list.csv")
    customer_rows = _parse_csv_rows(rec_dir / "company/customer-list.csv")

    # Collect every original Practice person name, empno, supplier, customer, city, wire payee
    orig_people: list[str] = []
    orig_empnos: list[str] = []
    for r in staff_rows:
        if r.get("Name"):
            orig_people.append(r["Name"].strip())
        if r.get("Employee no"):
            orig_empnos.append(r["Employee no"].strip())

    orig_entities: set[str] = set()
    orig_cities: set[str] = {PRACTICE_CITY}
    for r in supplier_rows:
        if r.get("Name"):
            orig_entities.add(r["Name"].strip())
        if r.get("City"):
            orig_cities.add(r["City"].strip())
    for r in customer_rows:
        if r.get("Name"):
            orig_entities.add(r["Name"].strip())
        if r.get("City"):
            orig_cities.add(r["City"].strip())

    # Scan records HTML/PDF/CSV for any extra entities, addresses, REG-, ACCT-
    orig_addrs: set[str] = {PRACTICE_STREET}
    orig_regs: set[str] = {PRACTICE_REG_NO}
    orig_accts: set[str] = set()
    for p in sorted(rec_dir.rglob("*")):
        if not p.is_file():
            continue
        if p.suffix == ".pdf":
            reader = pypdf.PdfReader(str(p))
            txt = "\n".join(pg.extract_text() or "" for pg in reader.pages)
        else:
            txt = p.read_text(encoding="utf-8", errors="replace")
        orig_regs.update(_REG_RE.findall(txt))
        orig_accts.update(_ACCT_RE.findall(txt))
        orig_addrs.update(_ADDRESS_RE.findall(txt))
        for m in _LEGAL_ENTITY_RE.finditer(txt):
            cand = m.group(1).strip()
            if cand not in (PRACTICE_COMPANY, PRACTICE_PARENT_COMPANY) and "Tax" not in cand:
                orig_entities.add(cand)

    # Scan ledger for unlisted wire payees (and any extra person names on wires)
    with gzip.open(practice_dir / "ledger.csv.gz", "rt", encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            memo = row.get("Memo", "")
            if memo.startswith("Wire payment - "):
                m = _WIRE_MEMO_PAYEE_RE.match(memo)
                if m:
                    cand = m.group(1).strip()
                    if cand in ("Federal Tax Deposit Service", "State Department", "County Treasurer", PRACTICE_PARENT_COMPANY):
                        continue
                    if re.match(r"^[A-Z][a-z]+ [A-Z]\. [A-Z][a-z]+$", cand):
                        if cand not in orig_people:
                            orig_people.append(cand)
                    else:
                        orig_entities.add(cand)

    # Filter out government/generic phrases and Practice company itself
    orig_entities.discard(PRACTICE_COMPANY)
    orig_entities.discard(PRACTICE_PARENT_COMPANY)
    orig_entities.discard("Dunmore Credit Bank")
    orig_entities.discard("Fenford Bank Corp")
    orig_entities.discard("Vexington Bank")
    orig_entities = {
        e for e in orig_entities
        if not e.startswith(("Federal ", "State ", "County ", "Synthetic ", "Anron "))
    }

    # Build person name bijection
    orig_people_set = set(orig_people)
    used_new_people: set[str] = set()
    person_map: dict[str, str] = {}
    for orig_p in sorted(orig_people_set):
        while True:
            cand = f"{rng.choice(_FIRST_NAMES)} {rng.choice(_MIDDLE_INITIALS)}. {rng.choice(_LAST_NAMES)}"
            if cand not in used_new_people and cand not in orig_people_set:
                used_new_people.add(cand)
                person_map[orig_p] = cand
                break

    # Build order-preserving 6-digit employee number bijection (keeps PAYSLIP runs sorted by empno)
    orig_empno_sorted = sorted(set(orig_empnos), key=int)
    orig_empno_set = set(orig_empno_sorted)
    used_new_empnos: set[str] = set()
    while len(used_new_empnos) < len(orig_empno_sorted):
        cand = f"{rng.randint(100000, 999999)}"
        if cand not in orig_empno_set:
            used_new_empnos.add(cand)
    new_empno_sorted = sorted(used_new_empnos, key=int)
    empno_map: dict[str, str] = dict(zip(orig_empno_sorted, new_empno_sorted))

    # Build entity name bijection preserving realistic industry descriptor + legal suffix
    used_new_entities: set[str] = {company_name, parent_company}
    entity_map: dict[str, str] = {}
    for orig_ent in sorted(orig_entities):
        _, desc = _extract_legal_suffix(orig_ent)
        while True:
            brand = rng.choice(_ENTITY_PREFIXES) + rng.choice(_ENTITY_SUFFIX_PARTS)
            cand = f"{brand} {desc}".strip() if desc else f"{brand} Group"
            if cand not in used_new_entities and cand not in orig_entities:
                used_new_entities.add(cand)
                entity_map[orig_ent] = cand
                break

    # Build city, address, REG-, ACCT- bijections
    city_map: dict[str, str] = {PRACTICE_CITY: company_city}
    rem_cities = [c for c in sorted(orig_cities) if c != PRACTICE_CITY]
    for idx, oc in enumerate(rem_cities):
        city_map[oc] = cities_shuffled[(idx + 1) % len(cities_shuffled)]

    address_map: dict[str, str] = {PRACTICE_STREET: company_street}
    rem_addrs = [a for a in sorted(orig_addrs) if a != PRACTICE_STREET]
    street_nouns = ("Oak", "Pine", "Cedar", "Maple", "Walnut", "Spruce", "Willow", "Laurel", "Aspen", "Cypress")
    street_types = ("Road", "Street", "Lane", "Avenue", "Drive", "Way")
    for oa in rem_addrs:
        address_map[oa] = f"{rng.randint(1100, 9600)} {rng.choice(street_nouns)} {rng.choice(street_types)}"

    reg_map: dict[str, str] = {PRACTICE_REG_NO: company_reg_no}
    for oreg in sorted(orig_regs):
        if oreg not in reg_map:
            reg_map[oreg] = f"REG-{rng.randint(20000000, 89999999)}"

    acct_map: dict[str, str] = {}
    for oacct in sorted(orig_accts):
        acct_map[oacct] = f"ACCT-{rng.randint(110000000000, 899999999999)}"

    practice_names: set[str] = {
        PRACTICE_COMPANY,
        PRACTICE_PARENT_COMPANY,
        PRACTICE_COMPANY_TOKEN,
        PRACTICE_STREET,
        PRACTICE_REG_NO,
        "Dunmore Credit Bank",
        "Fenford Bank Corp",
    }
    practice_names.update(orig_people_set)
    practice_names.update(orig_entities)
    practice_names.update(orig_cities)

    plan = RenamePlan(
        seed=seed,
        fiscal_year=fiscal_year,
        year_delta=year_delta,
        week_shift_days=_compute_week_shift_days(fiscal_year),
        company_name=company_name,
        parent_company=parent_company,
        company_code=company_code,
        company_street=company_street,
        company_city=company_city,
        company_reg_no=company_reg_no,
        primary_bank=primary_bank,
        secondary_bank=secondary_bank,
        company_bank_account=company_bank_account,
        payroll_bank_account=payroll_bank_account,
        person_map=person_map,
        empno_map=empno_map,
        entity_map=entity_map,
        city_map=city_map,
        address_map=address_map,
        reg_map=reg_map,
        acct_map=acct_map,
        practice_names=practice_names,
    )
    plan.compile()
    return plan


def rename_records_directory(
    practice_records_dir: Path,
    out_records_dir: Path,
    plan: RenamePlan,
    entry_remap: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Copy and consistently rename every CSV, HTML, and PDF file in records/.

    Args:
        practice_records_dir: Read-only raw_data/practice/records directory.
        out_records_dir: Target case records/ directory.
        plan: Compiled RenamePlan for this seed.
        entry_remap: Optional mapping from shifted GJ-... entry numbers to final
            renumbered GJ-... entry numbers after scheme injection.

    Returns:
        Summary dictionary of copied/renamed record counts.
    """
    out_records_dir.mkdir(parents=True, exist_ok=True)
    gj_re = re.compile(r"\bGJ-\d{4}-\d+\b")

    def _remap_gj(text: str) -> str:
        if not entry_remap:
            return text
        return gj_re.sub(lambda m: entry_remap.get(m.group(0), m.group(0)), text)

    counts = {"csv": 0, "html": 0, "pdf": 0}
    for src_path in sorted(practice_records_dir.rglob("*")):
        if not src_path.is_file():
            continue
        rel = src_path.relative_to(practice_records_dir).as_posix()
        new_rel = plan.transform_filename(rel)
        dst_path = out_records_dir / new_rel
        dst_path.parent.mkdir(parents=True, exist_ok=True)
        suffix = src_path.suffix.lower()

        if suffix == ".pdf":
            reader = pypdf.PdfReader(str(src_path))
            raw_text = "\n\n".join(pg.extract_text() or "" for pg in reader.pages)
            new_text = _remap_gj(plan.transform_text(raw_text, replace_empno=True))
            pdf_bytes = write_text_pdf(new_text, title=f"{plan.company_name} - {dst_path.stem}")
            dst_path.write_bytes(pdf_bytes)
            counts["pdf"] += 1
        elif suffix == ".csv":
            raw_text = src_path.read_text(encoding="utf-8", errors="replace")
            if rel == "index.csv":
                # Single-pass rename of file paths and titles (avoid double-shifting years)
                new_text = plan.transform_text(raw_text, replace_empno=False)
            else:
                new_text = _remap_gj(plan.transform_text(raw_text, replace_empno=True))
            dst_path.write_text(new_text, encoding="utf-8")
            counts["csv"] += 1
        else:
            raw_text = src_path.read_text(encoding="utf-8", errors="replace")
            new_text = _remap_gj(plan.transform_text(raw_text, replace_empno=True))
            dst_path.write_text(new_text, encoding="utf-8")
            counts["html"] += 1

    return counts
