"""Deterministic fictional company synthesizer for Audit Clue gym cases.

Overview:
    Creates a complete, internally consistent fictional company per random seed:
    distinct legal name, company code, headquarters address, bank, fiscal year,
    staff directory with reporting hierarchy, authority matrix, system access rights,
    suppliers, customers, item catalog, operating sites, and baseline policies.

Use Cases:
    - Ensuring every gym seed uses a brand-new fictional company with zero overlap in
      company names, employee names, employee numbers, vendors, or customers compared
      to the real Practice company (`Anron Manufacturing, Inc.`).
    - Producing company records matching the exact metadata-prefixed CSV and HTML
      schemas expected by `forensics.records_parser` and `forensics.detectors`.
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field
from typing import Any

from forensics.gym.config import CHART_OF_ACCOUNTS, SCALE_PRESETS

_FIRST_NAMES: tuple[str, ...] = (
    "Amina", "Arthur", "Beatrix", "Caleb", "Camila", "Cedric", "Daria", "Declan",
    "Elena", "Elias", "Farah", "Felix", "Freya", "Gideon", "Hannah", "Henrik",
    "Idris", "Ines", "Isaac", "Jana", "Jonas", "Klara", "Laila", "Leon",
    "Lukas", "Maren", "Matteo", "Mina", "Nadia", "Nikolai", "Nora", "Oskar",
    "Petra", "Rami", "Rohan", "Sabine", "Samir", "Selma", "Soren", "Talia",
    "Tarek", "Tessa", "Tobias", "Vera", "Viktor", "Willem", "Yara", "Zain",
    "Linnea", "Bram", "Mila", "Orla", "Dante", "Hana", "Kieran", "Sasha",
)

_MIDDLE_INITIALS: tuple[str, ...] = tuple("ABCDEFGHJKLMNPRSTVW")

_LAST_PREFIXES: tuple[str, ...] = (
    "Ald", "Ash", "Bram", "Cald", "Cor", "Cran", "Darn", "Dun", "Elm", "Fal",
    "Fen", "Garr", "Glen", "Hald", "Har", "Holm", "Keld", "Kest", "Lark", "Lind",
    "Mal", "Mar", "Mer", "Mor", "Nor", "Oak", "Orl", "Pel", "Pen", "Quin",
    "Rad", "Rav", "Ren", "Rosh", "Solv", "Stav", "Stel", "Tarn", "Thorn", "Tor",
    "Val", "Vex", "Ward", "Wex", "Whit", "Wren",
)

_LAST_SUFFIXES: tuple[str, ...] = (
    "berg", "brook", "burn", "cliff", "croft", "dale", "field", "ford", "gate",
    "ham", "haven", "hill", "holm", "hurst", "land", "ley", "man", "mere",
    "mont", "more", "port", "ridge", "shaw", "shire", "stead", "stone", "ton",
    "vale", "view", "way", "well", "wick", "wood", "worth",
)

_COMPANY_PREFIXES: tuple[str, ...] = (
    "Veldt", "Kestrel", "Nordvik", "Solstice", "Bramwell", "Alderbrook",
    "Cinder", "Helios", "Marstone", "Vanguard", "Oakhaven", "Tarnfield",
    "Sable", "Crestline", "Ironwood", "Veridian", "Halcyon", "Kestrel",
    "Cobalt", "Redspire", "Lindholm", "Westmark",
)

_COMPANY_SECTORS: tuple[tuple[str, str], ...] = (
    ("Precision Robotics", "Inc."),
    ("Marine Systems", "Corp."),
    ("Thermal Engineering", "Inc."),
    ("Industrial Optics", "Ltd."),
    ("Turbine Dynamics", "Inc."),
    ("Medical Instruments", "Corp."),
    ("Grid Automation", "Inc."),
    ("Photonics Works", "Ltd."),
)

_CITIES: tuple[str, ...] = (
    "Ashby Cross", "Brightwater", "Dunmore", "Eastmere", "Harlow Bay",
    "Kettering Falls", "Marlow Heights", "Northbridge", "Port Sorrel",
    "Redwick", "Staverton", "Tolland", "Westvale", "Brampton Quay",
)

_STREETS: tuple[str, ...] = (
    "Alder Lane", "Birch Road", "Canal Street", "Foundry Avenue", "Granary Road",
    "Harbor Way", "Linden Street", "Mill Road", "Quarry Lane", "Station Terrace",
    "Timber Drive", "Wharf Road",
)

_BANKS: tuple[str, ...] = (
    "Meridian Commercial Bank",
    "Northgate Trust & Credit",
    "Harborline Mercantile Bank",
    "Clearwater Clearing Bank",
    "Alderney Corporate Bank",
    "Cromwell Regional Bank",
)

_SUPPLIER_WORDS_GOODS: tuple[str, ...] = (
    "Alloys", "Bearings", "Castings", "Composites", "Fasteners", "Gaskets",
    "Hydraulics", "Optics", "Polymers", "Seals", "Sensors", "Valves",
)
_SUPPLIER_WORDS_SERVICES: tuple[str, ...] = (
    "Advisory", "Cleaning", "Consulting", "Counsel", "Facilities", "Freight",
    "Inspection", "Logistics", "Maintenance", "Security", "Staffing", "Surveyors",
)
_SUPPLIER_WORDS_EQUIP: tuple[str, ...] = (
    "Automation", "Calibrators", "Machine Tools", "Presses", "Robotics",
    "Test Rigs", "Thermal Chambers", "Turbines",
)
_CUSTOMER_WORDS: tuple[str, ...] = (
    "Energy Systems", "Shipyards", "Logistics Group", "Grid Partners",
    "Industrial Works", "Freight Lines", "Mining Ventures", "Rail Corp",
    "Utilities Co", "Manufacturing Group", "Aerospace Systems", "Metals Ltd",
)
_LEGAL_FORMS: tuple[str, ...] = ("Inc", "LLC", "Ltd", "Corp", "Co")

# Standard corporate role table compatible with Practice authority-matrix.csv & access-rights.csv
AUTHORITY_MATRIX_ROWS: tuple[dict[str, str], ...] = (
    {"Role": "ceo", "Title": "Chief executive officer", "Approval limit": "Unlimited", "Scope": "all"},
    {"Role": "cfo", "Title": "Chief financial officer", "Approval limit": "Unlimited", "Scope": "all"},
    {"Role": "coo", "Title": "Operations director", "Approval limit": "250000.00", "Scope": "own function"},
    {"Role": "controller", "Title": "Financial controller", "Approval limit": "250000.00", "Scope": "own function"},
    {"Role": "fin_mgr", "Title": "Finance manager", "Approval limit": "50000.00", "Scope": "own function"},
    {"Role": "gl", "Title": "General ledger accountant", "Approval limit": "0.00", "Scope": "own function"},
    {"Role": "ap_sup", "Title": "Accounts payable supervisor", "Approval limit": "10000.00", "Scope": "own function"},
    {"Role": "ap", "Title": "Accounts payable specialist", "Approval limit": "0.00", "Scope": "own function"},
    {"Role": "ar", "Title": "Accounts receivable specialist", "Approval limit": "0.00", "Scope": "own function"},
    {"Role": "payroll", "Title": "Payroll administrator", "Approval limit": "0.00", "Scope": "own function"},
    {"Role": "proc_dir", "Title": "Procurement director", "Approval limit": "100000.00", "Scope": "own function"},
    {"Role": "proc_mgr", "Title": "Procurement manager", "Approval limit": "25000.00", "Scope": "own function"},
    {"Role": "sales_dir", "Title": "Sales director", "Approval limit": "50000.00", "Scope": "own function"},
    {"Role": "sales_mgr", "Title": "Sales manager", "Approval limit": "15000.00", "Scope": "own function"},
    {"Role": "dept_mgr", "Title": "Department manager", "Approval limit": "25000.00", "Scope": "own function"},
    {"Role": "wh_mgr", "Title": "Warehouse manager", "Approval limit": "10000.00", "Scope": "own function"},
    {"Role": "maint_mgr", "Title": "Maintenance manager", "Approval limit": "20000.00", "Scope": "own function"},
    {"Role": "eng_mgr", "Title": "Engineering manager", "Approval limit": "25000.00", "Scope": "own function"},
    {"Role": "sales_rep", "Title": "Account executive", "Approval limit": "0.00", "Scope": "own function"},
    {"Role": "field_eng", "Title": "Field service engineer", "Approval limit": "0.00", "Scope": "own function"},
    {"Role": "staff", "Title": "Production technician", "Approval limit": "0.00", "Scope": "own function"},
    {"Role": "operator", "Title": "Machine operator", "Approval limit": "0.00", "Scope": "own function"},
)

ACCESS_RIGHTS_ROWS: tuple[dict[str, str], ...] = (
    {"Role": "ap", "Title": "Accounts payable specialist", "Right": "edit payment bank details"},
    {"Role": "ap", "Title": "Accounts payable specialist", "Right": "enter supplier invoices"},
    {"Role": "ap", "Title": "Accounts payable specialist", "Right": "override duplicate check"},
    {"Role": "ap", "Title": "Accounts payable specialist", "Right": "register own expense account"},
    {"Role": "ap", "Title": "Accounts payable specialist", "Right": "release payment runs"},
    {"Role": "ap", "Title": "Accounts payable specialist", "Right": "submit expense claims"},
    {"Role": "ap_sup", "Title": "Accounts payable supervisor", "Right": "enter supplier invoices"},
    {"Role": "ap_sup", "Title": "Accounts payable supervisor", "Right": "approve supplier invoices"},
    {"Role": "ap_sup", "Title": "Accounts payable supervisor", "Right": "override duplicate check"},
    {"Role": "ap_sup", "Title": "Accounts payable supervisor", "Right": "release payment runs"},
    {"Role": "gl", "Title": "General ledger accountant", "Right": "post manual journals"},
    {"Role": "gl", "Title": "General ledger accountant", "Right": "initiate manual wires"},
    {"Role": "gl", "Title": "General ledger accountant", "Right": "submit expense claims"},
    {"Role": "fin_mgr", "Title": "Finance manager", "Right": "post manual journals"},
    {"Role": "fin_mgr", "Title": "Finance manager", "Right": "approve manual journals"},
    {"Role": "fin_mgr", "Title": "Finance manager", "Right": "initiate manual wires"},
    {"Role": "fin_mgr", "Title": "Finance manager", "Right": "approve manual wires"},
    {"Role": "controller", "Title": "Financial controller", "Right": "approve manual journals"},
    {"Role": "controller", "Title": "Financial controller", "Right": "approve manual wires"},
    {"Role": "controller", "Title": "Financial controller", "Right": "delegate approval authority"},
    {"Role": "ar", "Title": "Accounts receivable specialist", "Right": "issue customer credit notes"},
    {"Role": "ar", "Title": "Accounts receivable specialist", "Right": "release billing holds"},
    {"Role": "ar", "Title": "Accounts receivable specialist", "Right": "post cash receipts"},
    {"Role": "payroll", "Title": "Payroll administrator", "Right": "maintain payroll master"},
    {"Role": "payroll", "Title": "Payroll administrator", "Right": "edit payroll bank details"},
    {"Role": "proc_mgr", "Title": "Procurement manager", "Right": "create purchase orders"},
    {"Role": "proc_mgr", "Title": "Procurement manager", "Right": "onboard new suppliers"},
    {"Role": "dept_mgr", "Title": "Department manager", "Right": "create purchase orders"},
    {"Role": "dept_mgr", "Title": "Department manager", "Right": "approve expense claims"},
    {"Role": "dept_mgr", "Title": "Department manager", "Right": "confirm goods receipt"},
    {"Role": "wh_mgr", "Title": "Warehouse manager", "Right": "confirm goods receipt"},
    {"Role": "wh_mgr", "Title": "Warehouse manager", "Right": "submit stock count"},
    {"Role": "sales_mgr", "Title": "Sales manager", "Right": "release billing holds"},
    {"Role": "sales_mgr", "Title": "Sales manager", "Right": "approve expense claims"},
)


@dataclass
class StaffMember:
    """One canonical employee row in `company/staff-directory.csv`."""

    person_id: str
    employee_no: str
    name: str
    title: str
    role: str
    department: str
    site: str
    manager_id: str
    bank_account: str
    address: str
    hire_date: str
    monthly_salary: float
    terminated_on: str | None = None

    def as_csv_row(self) -> dict[str, str]:
        return {
            "Person ID": self.person_id,
            "Employee no": self.employee_no,
            "Name": self.name,
            "Title": self.title,
            "Department": self.department,
            "Site": self.site,
            "Manager": self.manager_id,
        }


@dataclass
class Supplier:
    """One vendor in `company/supplier-list.csv` plus hidden master-file fields."""

    supplier_id: str
    name: str
    category: str
    city: str
    remittance_account: str
    registry_no: str
    address: str
    onboarded_on: str
    onboarded_by_pid: str
    terms_days: int
    incorporated_on: str
    owner_name: str
    owner_holding_pct: int = 100
    status: str = "active"
    is_fictitious: bool = False

    def as_csv_row(self) -> dict[str, str]:
        return {
            "Supplier ID": self.supplier_id,
            "Name": self.name,
            "Category": self.category,
            "City": self.city,
        }


@dataclass
class Customer:
    """One customer in `company/customer-list.csv` plus master-file fields."""

    customer_id: str
    name: str
    city: str
    bank_account: str
    registry_no: str
    address: str
    terms_days: int
    account_rep_pid: str
    has_advance_billing: bool = False
    contract_ref: str | None = None

    def as_csv_row(self) -> dict[str, str]:
        return {
            "Customer ID": self.customer_id,
            "Name": self.name,
            "City": self.city,
        }


@dataclass
class CompanyWorld:
    """Full synthesized fictional company world for one gym seed."""

    seed: int
    scale: int
    fiscal_year: int
    company_name: str
    company_code: str
    company_reg_no: str
    company_address: str
    company_city: str
    bank_name: str
    main_bank_account: str
    payroll_bank_account: str
    sites: list[dict[str, Any]]
    staff: list[StaffMember]
    suppliers: list[Supplier]
    customers: list[Customer]
    items: list[dict[str, Any]]
    disclosures: list[dict[str, str]] = field(default_factory=list)
    delegations: list[dict[str, str]] = field(default_factory=list)
    staff_by_pid: dict[str, StaffMember] = field(default_factory=dict)
    staff_by_role: dict[str, list[StaffMember]] = field(default_factory=dict)
    supplier_by_id: dict[str, Supplier] = field(default_factory=dict)
    customer_by_id: dict[str, Customer] = field(default_factory=dict)

    def account_label(self, code: str) -> str:
        """Return full ledger Account string matching Practice's `Source account <CODE> <Name>` format."""
        for c, name in CHART_OF_ACCOUNTS:
            if c == code:
                return f"Source account {c} {name}"
        raise KeyError(f"Unknown chart-of-accounts code: {code}")


def _rand_acct(rng: random.Random) -> str:
    return f"ACCT-{rng.randint(100000000000, 999999999999)}"


def _rand_reg(rng: random.Random) -> str:
    return f"REG-{rng.randint(10000000, 99999999)}"


def _rand_address(rng: random.Random, city: str) -> str:
    return f"{rng.randint(100, 9899)} {rng.choice(_STREETS)}; {city}"


def _make_unique_name(rng: random.Random, used: set[str]) -> str:
    for _ in range(500):
        first = rng.choice(_FIRST_NAMES)
        mid = rng.choice(_MIDDLE_INITIALS)
        last = rng.choice(_LAST_PREFIXES) + rng.choice(_LAST_SUFFIXES)
        full = f"{first} {mid}. {last}"
        if full not in used:
            used.add(full)
            return full
    raise RuntimeError("Exhausted unique person name space.")


def _make_unique_org(
    rng: random.Random,
    used: set[str],
    word_pool: tuple[str, ...],
) -> str:
    for _ in range(500):
        stem = rng.choice(_LAST_PREFIXES) + rng.choice(_LAST_SUFFIXES)
        word = rng.choice(word_pool)
        legal = rng.choice(_LEGAL_FORMS)
        name = f"{stem} {word} {legal}"
        if name not in used:
            used.add(name)
            return name
    raise RuntimeError("Exhausted unique organization name space.")


def _fiscal_year_for_seed(seed: int) -> int:
    """Assign varied fiscal years across seeds so pipelines cannot hardcode 2025."""
    # Seed 101 uses 2025 (directly comparable to Practice); other seeds vary 2023-2026.
    cycle = (2025, 2024, 2026, 2023, 2025)
    if seed in (101, 102, 103, 104, 105):
        return cycle[seed - 101]
    if seed in (901, 902, 903, 904, 905):
        return cycle[seed - 901]
    return cycle[seed % len(cycle)]


def synthesize_company(seed: int, scale: int = 1) -> CompanyWorld:
    """Synthesize a complete fictional company world deterministically for `seed`."""
    if scale not in SCALE_PRESETS:
        raise ValueError(f"Unsupported scale {scale}; expected one of {sorted(SCALE_PRESETS)}.")

    rng = random.Random(seed * 1009 + 17)
    preset = SCALE_PRESETS[scale]
    fy = _fiscal_year_for_seed(seed)

    prefix = _COMPANY_PREFIXES[seed % len(_COMPANY_PREFIXES)]
    sector, suffix = _COMPANY_SECTORS[(seed * 3 + 1) % len(_COMPANY_SECTORS)]
    company_name = f"{prefix} {sector}, {suffix}"
    company_code = f"{prefix[:2].upper()}{10 + (seed % 85)}"
    company_city = rng.choice(_CITIES)
    company_address = f"{rng.randint(1000, 9500)} {rng.choice(_STREETS)}"
    company_reg_no = _rand_reg(rng)
    bank_name = rng.choice(_BANKS)
    main_bank_account = _rand_acct(rng)
    payroll_bank_account = _rand_acct(rng)

    sites = [
        {"site_id": "SITE-01", "name": "Head office", "city": company_city, "headcount": 0},
        {"site_id": "SITE-02", "name": "Assembly plant", "city": rng.choice(_CITIES), "headcount": 0},
        {"site_id": "SITE-03", "name": "Component fabrication", "city": rng.choice(_CITIES), "headcount": 0},
        {"site_id": "SITE-04", "name": "Testing facility", "city": rng.choice(_CITIES), "headcount": 0},
        {"site_id": "SITE-06", "name": "Spares depot", "city": rng.choice(_CITIES), "headcount": 0},
        {"site_id": "SITE-07", "name": "Central warehouse", "city": rng.choice(_CITIES), "headcount": 0},
    ]

    used_names: set[str] = set()
    used_emp_nos: set[str] = set()

    def next_emp_no() -> str:
        while True:
            val = str(rng.randint(100100, 989999))
            if val not in used_emp_nos:
                used_emp_nos.add(val)
                return val

    # Role allocation plan (matches Practice corporate org chart)
    role_specs: list[tuple[str, str, str, str, int, tuple[float, float]]] = [
        ("ceo", "Chief executive officer", "Executive", "Head office", 1, (19000.0, 24000.0)),
        ("cfo", "Chief financial officer", "Finance", "Head office", 1, (15000.0, 19000.0)),
        ("coo", "Operations director", "Operations", "Head office", 1, (14000.0, 17500.0)),
        ("controller", "Financial controller", "Finance", "Head office", 1, (11500.0, 13800.0)),
        ("fin_mgr", "Finance manager", "Finance", "Head office", 2, (8200.0, 10200.0)),
        ("gl", "General ledger accountant", "Finance", "Head office", 3, (5400.0, 6800.0)),
        ("ap_sup", "Accounts payable supervisor", "Finance", "Head office", 2, (6200.0, 7400.0)),
        ("ap", "Accounts payable specialist", "Finance", "Head office", 4, (4300.0, 5200.0)),
        ("ar", "Accounts receivable specialist", "Finance", "Head office", 3, (4400.0, 5300.0)),
        ("payroll", "Payroll administrator", "Human resources", "Head office", 2, (4800.0, 5900.0)),
        ("proc_dir", "Procurement director", "Procurement", "Head office", 1, (11000.0, 13000.0)),
        ("proc_mgr", "Procurement manager", "Procurement", "Head office", 3, (7400.0, 8900.0)),
        ("sales_dir", "Sales director", "Sales", "Head office", 1, (11500.0, 13500.0)),
        ("sales_mgr", "Sales manager", "Sales", "Head office", 3, (7800.0, 9500.0)),
        ("dept_mgr", "Department manager", "Production", "Assembly plant", 6, (7600.0, 9400.0)),
        ("wh_mgr", "Warehouse manager", "Logistics", "Central warehouse", 3, (6400.0, 7900.0)),
        ("maint_mgr", "Maintenance manager", "Maintenance", "Assembly plant", 3, (7000.0, 8400.0)),
        ("eng_mgr", "Engineering manager", "Engineering", "Testing facility", 3, (8200.0, 9800.0)),
        ("sales_rep", "Account executive", "Sales", "Head office", 16, (5200.0, 7200.0)),
        ("field_eng", "Field service engineer", "Field service", "Spares depot", 14, (5000.0, 6600.0)),
    ]

    staff: list[StaffMember] = []
    staff_by_role: dict[str, list[StaffMember]] = {}
    pid_counter = 1

    def add_staff(role: str, title: str, dept: str, site_name: str, sal_range: tuple[float, float]) -> StaffMember:
        nonlocal pid_counter
        pid = f"p-{pid_counter:05d}"
        pid_counter += 1
        city = rng.choice(_CITIES)
        hire_year = rng.randint(fy - 9, fy - 1)
        hire_month = rng.randint(1, 12)
        hire_day = rng.randint(1, 28)
        member = StaffMember(
            person_id=pid,
            employee_no=next_emp_no(),
            name=_make_unique_name(rng, used_names),
            title=title,
            role=role,
            department=dept,
            site=site_name,
            manager_id="",
            bank_account=_rand_acct(rng),
            address=_rand_address(rng, city),
            hire_date=f"{hire_year:04d}-{hire_month:02d}-{hire_day:02d}",
            monthly_salary=round(rng.uniform(sal_range[0], sal_range[1]), 2),
        )
        staff.append(member)
        staff_by_role.setdefault(role, []).append(member)
        return member

    for role, title, dept, site_name, count, sal_range in role_specs:
        for _ in range(count):
            add_staff(role, title, dept, site_name, sal_range)

    # Fill remaining headcount with production technicians and machine operators
    remaining = max(20, preset["staff_count"] - len(staff))
    ops_sites = ["Assembly plant", "Component fabrication", "Testing facility", "Spares depot", "Central warehouse"]
    for idx in range(remaining):
        if idx % 2 == 0:
            add_staff("operator", "Machine operator", "Production", rng.choice(ops_sites), (3400.0, 4600.0))
        else:
            add_staff("staff", "Production technician", "Production", rng.choice(ops_sites), (3800.0, 5100.0))

    # Wire reporting hierarchy
    ceo = staff_by_role["ceo"][0]
    cfo = staff_by_role["cfo"][0]
    coo = staff_by_role["coo"][0]
    controller = staff_by_role["controller"][0]
    proc_dir = staff_by_role["proc_dir"][0]
    sales_dir = staff_by_role["sales_dir"][0]

    for m in staff:
        if m.role == "ceo":
            m.manager_id = ""
        elif m.role in ("cfo", "coo", "sales_dir"):
            m.manager_id = ceo.person_id
        elif m.role in ("controller", "payroll"):
            m.manager_id = cfo.person_id
        elif m.role in ("fin_mgr", "gl", "ap_sup", "ar"):
            m.manager_id = controller.person_id
        elif m.role == "ap":
            m.manager_id = rng.choice(staff_by_role["ap_sup"]).person_id
        elif m.role == "proc_dir":
            m.manager_id = coo.person_id
        elif m.role == "proc_mgr":
            m.manager_id = proc_dir.person_id
        elif m.role in ("dept_mgr", "wh_mgr", "maint_mgr", "eng_mgr"):
            m.manager_id = coo.person_id
        elif m.role == "sales_mgr":
            m.manager_id = sales_dir.person_id
        elif m.role == "sales_rep":
            m.manager_id = rng.choice(staff_by_role["sales_mgr"]).person_id
        elif m.role == "field_eng":
            m.manager_id = rng.choice(staff_by_role["maint_mgr"]).person_id
        else:
            m.manager_id = rng.choice(staff_by_role["dept_mgr"]).person_id

    # Update site headcounts
    site_counts: dict[str, int] = {}
    for m in staff:
        site_counts[m.site] = site_counts.get(m.site, 0) + 1
    for s in sites:
        s["headcount"] = site_counts.get(s["name"], 0)

    # Synthesize suppliers
    used_orgs: set[str] = {company_name}
    suppliers: list[Supplier] = []
    onboarders = staff_by_role["proc_mgr"] + staff_by_role["proc_dir"] + staff_by_role["maint_mgr"]
    for idx in range(1, preset["supplier_count"] + 1):
        roll = rng.random()
        if roll < 0.55:
            cat, pool = "goods", _SUPPLIER_WORDS_GOODS
        elif roll < 0.88:
            cat, pool = "services", _SUPPLIER_WORDS_SERVICES
        else:
            cat, pool = "equipment", _SUPPLIER_WORDS_EQUIP
        city = rng.choice(_CITIES)
        inc_year = rng.randint(1998, fy - 2)
        onb_year = rng.randint(max(inc_year, fy - 6), fy - 1)
        terms = rng.choice([15, 30, 30, 30, 45])
        sup = Supplier(
            supplier_id=f"supplier-{idx:05d}",
            name=_make_unique_org(rng, used_orgs, pool),
            category=cat,
            city=city,
            remittance_account=_rand_acct(rng),
            registry_no=_rand_reg(rng),
            address=_rand_address(rng, city),
            onboarded_on=f"{onb_year:04d}-{rng.randint(1,12):02d}-{rng.randint(1,28):02d}",
            onboarded_by_pid=rng.choice(onboarders).person_id,
            terms_days=terms,
            incorporated_on=f"{inc_year:04d}-{rng.randint(1,12):02d}-{rng.randint(1,28):02d}",
            owner_name=_make_unique_name(rng, used_names),
        )
        suppliers.append(sup)

    # Synthesize customers
    customers: list[Customer] = []
    sales_reps = staff_by_role["sales_rep"]
    for idx in range(1, preset["customer_count"] + 1):
        city = rng.choice(_CITIES)
        cust = Customer(
            customer_id=f"customer-{idx:06d}",
            name=_make_unique_org(rng, used_orgs, _CUSTOMER_WORDS),
            city=city,
            bank_account=_rand_acct(rng),
            registry_no=_rand_reg(rng),
            address=_rand_address(rng, city),
            terms_days=rng.choice([30, 30, 45, 60]),
            account_rep_pid=rng.choice(sales_reps).person_id,
        )
        customers.append(cust)

    # Synthesize item master
    item_nouns = (
        "Actuator assembly", "Bearing cartridge", "Control module", "Drive shaft",
        "Filter manifold", "Hydraulic pump", "Optical housing", "Pressure sensor",
        "Relay board", "Seal kit", "Thermal baffle", "Valve block",
    )
    items: list[dict[str, Any]] = []
    wh_sites = ["SITE-02", "SITE-03", "SITE-06", "SITE-07"]
    for idx in range(1, preset["item_count"] + 1):
        items.append(
            {
                "Item": f"P-{idx:02d}",
                "Description": f"{rng.choice(item_nouns)} Mk {rng.choice(['I', 'II', 'III', 'IV'])}",
                "Unit": "each",
                "Standard cost": f"{rng.uniform(28.0, 420.0):.2f}",
                "Stocked at": rng.choice(wh_sites),
                "Reorder quantity": str(rng.randint(25, 350)),
            }
        )

    # Baseline legitimate standing delegations (period-end close for GL/finance team)
    delegations: list[dict[str, str]] = []
    for m in staff_by_role["gl"] + staff_by_role["fin_mgr"]:
        for month in (1, 3, 6, 9, 12):
            end_day = 31 if month in (1, 3, 12) else 30
            delegations.append(
                {
                    "From": f"{controller.name} ({controller.person_id})",
                    "To": f"{m.name} ({m.person_id})",
                    "Valid from": f"{fy:04d}-{month:02d}-{end_day - 2:02d}",
                    "Valid to": f"{fy:04d}-{month:02d}-{end_day:02d}",
                    "Scope": "period-end close",
                }
            )

    # Baseline routine innocent disclosures (3 unrelated employees with minor disclosures)
    disclosures: list[dict[str, str]] = []
    non_finance = [m for m in staff if m.role in ("operator", "staff")][:4]
    for m in non_finance[:2]:
        disclosures.append(
            {
                "Filed on": f"{fy - 2:04d}-{rng.randint(1,12):02d}-{rng.randint(1,28):02d}",
                "Employee": f"{m.name} ({m.person_id})",
                "Supplier": "-",
                "Supplier ID": "-",
                "Nature": rng.choice(["relative employed at a customer", "outside directorship"]),
            }
        )

    return CompanyWorld(
        seed=seed,
        scale=scale,
        fiscal_year=fy,
        company_name=company_name,
        company_code=company_code,
        company_reg_no=company_reg_no,
        company_address=company_address,
        company_city=company_city,
        bank_name=bank_name,
        main_bank_account=main_bank_account,
        payroll_bank_account=payroll_bank_account,
        sites=sites,
        staff=staff,
        suppliers=suppliers,
        customers=customers,
        items=items,
        disclosures=disclosures,
        delegations=delegations,
        staff_by_pid={m.person_id: m for m in staff},
        staff_by_role=staff_by_role,
        supplier_by_id={s.supplier_id: s for s in suppliers},
        customer_by_id={c.customer_id: c for c in customers},
    )
