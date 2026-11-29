"""Bottom-up fictional corporate world builder varied deterministically per seed.

Overview:
    Constructs a self-consistent mid-market enterprise from first principles:
    industry, fiscal year, control strength, physical sites (owned and leased),
    management hierarchy, staff directory, authority matrix, access rights,
    standing delegations, outside-interest disclosures, suppliers, customers,
    stocked item master, credit facilities, insurance policies, and share register.

Use Cases:
    - Instantiated once per seed in ``generate.py`` to drive all normal business
      processes, planted fraud schemes, look-alikes, and ``records/`` files.
"""

from __future__ import annotations

import datetime as dt
import random
from dataclasses import dataclass, field
from typing import Any

from forensics.gym.generators.patterns.chart_conventions import (
    ChartProfile,
    build_chart_profile,
)
from forensics.gym.generators.patterns.config import (
    ACCESS_RIGHTS_BY_ROLE,
    BANK_NAMES,
    CITIES,
    ENTITY_PREFIXES,
    FIRST_NAMES,
    FISCAL_YEARS_POOL,
    INDUSTRY_PROFILES,
    LAST_NAMES,
    MIDDLE_INITIALS,
    ROLE_DEFINITIONS,
    STATES,
    STREETS,
    SUPPLIER_SERVICE_TYPES,
)


@dataclass
class Site:
    """Physical company site (owned facility or leased premises)."""

    site_id: str
    label: str
    address: str
    city: str
    owned: bool
    parcel_id: str = ""
    acquired_on: str = ""
    land_cost: float = 0.0
    building_cost: float = 0.0
    lease_id: str = ""
    lessor_name: str = ""
    lessor_address: str = ""
    lessor_city: str = ""
    lessor_reg: str = ""
    monthly_rent: float = 0.0
    lease_start: str = ""
    lease_end: str = ""
    headcount: int = 0


@dataclass
class Employee:
    """Employee record in HR and system directory."""

    person_id: str
    employee_no: str
    name: str
    role: str
    title: str
    department: str
    site_id: str
    site_label: str
    manager_pid: str
    hire_date: dt.date
    leave_date: dt.date | None
    monthly_gross: float
    approval_limit: float | None
    home_address: str
    payroll_account: str
    bank_name: str


@dataclass
class Supplier:
    """Approved vendor in the supplier master."""

    supplier_id: str
    name: str
    category: str  # 'goods' or 'services'
    city: str
    address: str
    reg_no: str
    incorporated_on: str
    remittance_account: str
    bank_name: str
    onboarded_on: str
    onboarded_by_pid: str
    terms_days: int
    default_account_code: str
    shareholders: list[tuple[str, str, str]] = field(default_factory=list)
    contract_ref: str = ""
    contract_type: str = ""
    contract_value: float = 0.0
    contract_signed: str = ""


@dataclass
class Customer:
    """B2B customer in the customer master."""

    customer_id: str
    name: str
    city: str
    address: str
    reg_no: str
    bank_account: str
    bank_name: str
    terms_days: int
    rep_pid: str
    rep_emp_no: str
    advance_billing_contract: str = ""
    contract_signed: str = ""
    contract_value: float = 0.0


@dataclass
class StockItem:
    """Stocked inventory item in the item master."""

    item_code: str
    description: str
    unit: str
    standard_cost: float
    unit_price: float
    stocked_at: str
    reorder_qty: int


@dataclass
class Delegation:
    """Written delegation of approval authority."""

    from_pid: str
    from_name: str
    to_pid: str
    to_name: str
    valid_from: dt.date
    valid_to: dt.date
    scope: str
    effective_limit: float | None


@dataclass
class Disclosure:
    """Declared outside interest on file in ``disclosures/all.csv``."""

    filed_on: str
    employee_pid: str
    employee_name: str
    supplier_name: str
    supplier_id: str
    nature: str


@dataclass
class CompanyWorld:
    """Complete generated corporate environment for a single seed."""

    seed: int
    scale: int
    fiscal_year: int
    industry: dict[str, Any]
    control: dict[str, Any]
    company_name: str
    company_code: str
    parent_company: str
    reg_no: str
    jurisdiction: str
    hq_address: str
    hq_city: str
    operating_bank: str
    operating_account: str
    payroll_account: str
    lender_name: str
    lender_address: str
    lender_city: str
    lender_reg: str
    insurer_name: str
    insurer_address: str
    insurer_city: str
    insurer_reg: str
    sites: list[Site]
    employees: list[Employee]
    emp_by_pid: dict[str, Employee]
    role_limits: dict[str, float | None]
    title_limits: dict[str, float | None]
    suppliers: list[Supplier]
    customers: list[Customer]
    items: list[StockItem]
    delegations: list[Delegation]
    disclosures: list[Disclosure]
    non_ap_counterparties: list[dict[str, str]]
    insurance_policies: list[dict[str, Any]]
    term_loan_opening: float
    term_loan_rate: float
    rcf_limit: float
    rcf_rate: float
    chart: ChartProfile

    @property
    def legal_line(self) -> str:
        """Standard legal header string used across HTML/PDF records."""
        return f"{self.hq_address} · {self.hq_city} · {self.reg_no}"


def _title_case_token(s: str) -> str:
    return s[0].upper() + s[1:] if s else s


def _make_unique_person_names(rng: random.Random, count: int) -> list[str]:
    """Generate ``count`` unique ``First M. Last`` names disjoint from Practice."""
    names: list[str] = []
    seen: set[str] = set()
    firsts = [_title_case_token(x) for x in FIRST_NAMES]
    lasts = [_title_case_token(x) for x in LAST_NAMES]
    while len(names) < count:
        fn = rng.choice(firsts)
        mi = rng.choice(MIDDLE_INITIALS)
        ln = rng.choice(lasts)
        # Ensure unique full name and spread surnames broadly
        cand = f"{fn} {mi} {ln}"
        if cand not in seen:
            seen.add(cand)
            names.append(cand)
    return names


def _acct_no(rng: random.Random) -> str:
    return f"ACCT-{rng.randint(100000000000, 999999999999)}"


def _reg_no(rng: random.Random, prefix: str = "REG") -> str:
    return f"{prefix}-{rng.randint(10000000, 99999999)}"


def _address(rng: random.Random, city: str | None = None) -> tuple[str, str]:
    chosen_city = _title_case_token(city or rng.choice(CITIES))
    street = f"{rng.randint(110, 9890)} {rng.choice(STREETS)}"
    return street, chosen_city


def build_company_world(
    seed: int,
    scale: int = 1,
    *,
    chart: str = "foreign",
    columns: str = "contract",
) -> CompanyWorld:
    """Build a deterministic, internally consistent fictional company for ``seed``."""
    rng = random.Random(seed * 10007 + 4242)
    chart_profile = build_chart_profile(seed=seed, chart=chart, columns=columns)
    id_style = chart_profile.ids

    # Injective fiscal year across consecutive seeds, never Practice's 2025.
    fiscal_year = FISCAL_YEARS_POOL[(seed - 101) % len(FISCAL_YEARS_POOL)]
    industry = INDUSTRY_PROFILES[(seed * 3 + 1) % len(INDUSTRY_PROFILES)]
    control = chart_profile.control_profile

    root_idx = (seed // len(INDUSTRY_PROFILES)) % len(industry["company_roots"])
    comp_root = _title_case_token(industry["company_roots"][root_idx])
    comp_suffix = industry["suffixes"][seed % len(industry["suffixes"])]
    # Add seed-varied modifier if needed so every seed gets a distinct company name
    comp_mod = _title_case_token(ENTITY_PREFIXES[(seed * 7) % len(ENTITY_PREFIXES)])
    if comp_mod.lower() not in comp_root.lower():
        company_name = f"{comp_mod} {comp_root} {comp_suffix}"
    else:
        company_name = f"{comp_root} {comp_suffix}"

    letters = "".join(w[0].upper() for w in company_name.split()[:2])
    company_code = f"{letters}{(seed % 89) + 10}"
    parent_company = f"{comp_mod} Industrial Holdings Inc"
    reg_no = id_style.reg_no(rng, ext=False)
    jurisdiction = rng.choice(STATES)
    hq_address, hq_city = _address(rng)

    banks = list(BANK_NAMES)
    rng.shuffle(banks)
    operating_bank = banks[0]
    operating_account = id_style.bank_acct(rng)
    payroll_account = id_style.bank_acct(rng)

    lender_name = banks[1]
    lender_address, lender_city = _address(rng)
    lender_reg = id_style.reg_no(rng, ext=True)

    insurer_name = f"{_title_case_token(ENTITY_PREFIXES[(seed * 11) % len(ENTITY_PREFIXES)])} Assurance Corp"
    insurer_address, insurer_city = _address(rng)
    insurer_reg = id_style.reg_no(rng, ext=True)

    # Sites: 4 to 7 sites depending on seed
    max_sites = len(industry["site_labels"])
    num_sites = min(max_sites, 4 + (seed % 4))
    sites: list[Site] = []
    lease_seq = 1
    for s_idx in range(num_sites):
        site_id = id_style.site_id(s_idx + 1)
        label = industry["site_labels"][s_idx]
        s_addr, s_city = (hq_address, hq_city) if s_idx == 0 else _address(rng)
        # Make 2 sites owned (e.g. site 2 and site 3) and the rest leased
        owned = s_idx in (1, 2)
        if owned:
            acq_yr = fiscal_year - rng.randint(4, 14)
            land = float(rng.choice((650000, 750000, 900000, 1100000)))
            bldg = float(rng.choice((1450000, 1750000, 2200000, 2650000)))
            sites.append(
                Site(
                    site_id=site_id,
                    label=label,
                    address=s_addr,
                    city=s_city,
                    owned=True,
                    parcel_id=id_style.parcel_id(rng),
                    acquired_on=f"{acq_yr}-{rng.randint(1, 11):02d}-{rng.randint(5, 25):02d}",
                    land_cost=land,
                    building_cost=bldg,
                )
            )
        else:
            lid = id_style.lease_id(lease_seq)
            lease_seq += 1
            lessor_pref = _title_case_token(ENTITY_PREFIXES[(seed * 13 + s_idx * 5) % len(ENTITY_PREFIXES)])
            lessor_name = f"{lessor_pref} Estates LLC"
            l_addr, l_city = _address(rng)
            rent = float(rng.choice((14000, 17500, 20000, 24000, 28500)))
            sites.append(
                Site(
                    site_id=site_id,
                    label=label,
                    address=s_addr,
                    city=s_city,
                    owned=False,
                    lease_id=lid,
                    lessor_name=lessor_name,
                    lessor_address=l_addr,
                    lessor_city=l_city,
                    lessor_reg=id_style.reg_no(rng, ext=True),
                    monthly_rent=rent,
                    lease_start=f"{fiscal_year - 3}-06-01",
                    lease_end=f"{fiscal_year + 3}-05-31",
                )
            )

    # Role & Title approval limits scaled by control strength
    limit_mult = float(control["limit_mult"])
    role_limits: dict[str, float | None] = {}
    title_limits: dict[str, float | None] = {}
    for r_code, r_title, base_lim, _scope, _dept in ROLE_DEFINITIONS:
        if base_lim is None:
            role_limits[r_code] = None
            title_limits[r_title.lower()] = None
        else:
            scaled = round(base_lim * limit_mult, 2) if base_lim > 0 else 0.0
            role_limits[r_code] = scaled
            title_limits[r_title.lower()] = scaled

    # Build staff roster
    base_staff_target = rng.randint(290, 355) if scale == 1 else rng.randint(980, 1120)
    person_names = _make_unique_person_names(rng, base_staff_target + 20)
    used_emp_nos: set[str] = set()

    def next_emp_no() -> str:
        return id_style.emp_no(rng, used_emp_nos)

    # Role counts
    scale_mgr = 1 if scale == 1 else 2
    role_plan: list[tuple[str, str, str, int, tuple[float, float]]] = [
        ("ceo", "Chief executive officer", "Management", 1, (19000.0, 24000.0)),
        ("cfo", "Chief financial officer", "Finance", 1, (15500.0, 19500.0)),
        ("coo", "Operations director", "Operations", 1, (14500.0, 18500.0)),
        ("proc_dir", "Procurement director", "Procurement", 1, (12500.0, 15500.0)),
        ("sales_dir", "Sales director", "Sales", 1, (13000.0, 16500.0)),
        ("controller", "Financial controller", "Finance", 1, (11500.0, 14000.0)),
        ("treasury", "Treasury manager", "Finance", 1, (9800.0, 12200.0)),
        ("fin_mgr", "Finance manager", "Finance", 2 * scale_mgr, (8800.0, 11000.0)),
        ("ap_sup", "Accounts payable supervisor", "Finance", 1 * scale_mgr, (6400.0, 7800.0)),
        ("ap", "Accounts payable specialist", "Finance", 2 * scale_mgr, (4200.0, 5400.0)),
        ("ar", "Accounts receivable specialist", "Finance", 2 * scale_mgr, (4200.0, 5400.0)),
        ("gl", "General ledger accountant", "Finance", 3 * scale_mgr, (5200.0, 6800.0)),
        ("pay_mgr", "Payroll manager", "Human Resources", 1, (8200.0, 10200.0)),
        ("pay", "Payroll administrator", "Human Resources", 2, (4400.0, 5600.0)),
        ("hr", "HR business partner", "Human Resources", 2 * scale_mgr, (5800.0, 7400.0)),
        ("buyer", "Buyer", "Procurement", 4 * scale_mgr, (5000.0, 6600.0)),
        ("wh_sup", "Stores supervisor", "Logistics", max(2, num_sites - 1), (5200.0, 6700.0)),
        ("wh", "Stores operative", "Logistics", 12 * scale_mgr, (3400.0, 4400.0)),
        ("sales_mgr", "Regional sales manager", "Sales", 3 * scale_mgr, (8500.0, 11200.0)),
        ("rep", "Account executive", "Sales", 18 * scale_mgr, (5400.0, 7800.0)),
        ("dept_mgr", "Department manager", "Production", 6 * scale_mgr, (8200.0, 10600.0)),
        ("dept_mgr", "Department manager", "Engineering", 3 * scale_mgr, (8600.0, 11200.0)),
        ("dept_mgr", "Department manager", "Maintenance", 2 * scale_mgr, (7900.0, 9900.0)),
        ("field", "Field service technician", "Field service", 18 * scale_mgr, (4300.0, 5900.0)),
    ]
    planned_so_far = sum(item[3] for item in role_plan)
    remaining_staff = max(40, base_staff_target - planned_so_far)
    eng_count = remaining_staff // 4
    prod_count = remaining_staff - eng_count
    role_plan.append(("staff", "Production and technical staff", "Engineering", eng_count, (5600.0, 7900.0)))
    role_plan.append(("staff", "Production and technical staff", "Production", prod_count, (3600.0, 5200.0)))

    employees: list[Employee] = []
    name_cursor = 0
    pids_by_role_dept: dict[str, list[str]] = {}

    for role_code, title, dept, cnt, sal_range in role_plan:
        for _ in range(cnt):
            pid = id_style.person_id(len(employees) + 1)
            eno = next_emp_no()
            nm = person_names[name_cursor]
            name_cursor += 1
            if dept in ("Management", "Finance", "Human Resources", "Procurement", "Sales"):
                site = sites[0] if rng.random() < 0.8 else rng.choice(sites)
            else:
                site = rng.choice(sites[1:]) if len(sites) > 1 else sites[0]

            # Most hired prior to FY; ~8% hired during FY; ~4% leave during FY
            r_hire = rng.random()
            if r_hire < 0.08 and role_code in ("staff", "field", "rep", "wh"):
                hire_dt = dt.date(fiscal_year, rng.randint(2, 10), rng.randint(1, 25))
            else:
                hire_dt = dt.date(fiscal_year - rng.randint(1, 12), rng.randint(1, 12), rng.randint(1, 28))

            leave_dt: dt.date | None = None
            if rng.random() < 0.04 and role_code in ("staff", "field", "wh") and hire_dt.year < fiscal_year:
                leave_dt = dt.date(fiscal_year, rng.randint(3, 11), rng.randint(15, 28))

            h_addr, h_city = _address(rng, site.city)
            emp = Employee(
                person_id=pid,
                employee_no=eno,
                name=nm,
                role=role_code,
                title=title,
                department=dept,
                site_id=site.site_id,
                site_label=site.label,
                manager_pid="",
                hire_date=hire_dt,
                leave_date=leave_dt,
                monthly_gross=round(rng.uniform(sal_range[0], sal_range[1]), 2),
                approval_limit=role_limits[role_code],
                home_address=f"{h_addr}; {h_city}",
                payroll_account=id_style.bank_acct(rng),
                bank_name=rng.choice(banks),
            )
            employees.append(emp)
            pids_by_role_dept.setdefault(role_code, []).append(pid)
            pids_by_role_dept.setdefault(f"{role_code}:{dept}", []).append(pid)

    # Wire manager reporting lines cleanly
    ceo_pid = pids_by_role_dept["ceo"][0]
    cfo_pid = pids_by_role_dept["cfo"][0]
    coo_pid = pids_by_role_dept["coo"][0]
    proc_dir_pid = pids_by_role_dept["proc_dir"][0]
    sales_dir_pid = pids_by_role_dept["sales_dir"][0]
    controller_pid = pids_by_role_dept["controller"][0]
    pay_mgr_pid = pids_by_role_dept["pay_mgr"][0]
    ap_sup_pid = pids_by_role_dept["ap_sup"][0]

    for emp in employees:
        if emp.role == "ceo":
            emp.manager_pid = ""
        elif emp.role in ("cfo", "coo", "proc_dir", "sales_dir", "pay_mgr"):
            emp.manager_pid = ceo_pid
        elif emp.role in ("controller", "treasury"):
            emp.manager_pid = cfo_pid
        elif emp.role in ("fin_mgr", "ap_sup", "gl", "ar"):
            emp.manager_pid = controller_pid
        elif emp.role == "ap":
            emp.manager_pid = ap_sup_pid
        elif emp.role in ("pay", "hr"):
            emp.manager_pid = pay_mgr_pid
        elif emp.role == "buyer":
            emp.manager_pid = proc_dir_pid
        elif emp.role == "wh_sup":
            emp.manager_pid = coo_pid
        elif emp.role == "wh":
            emp.manager_pid = rng.choice(pids_by_role_dept["wh_sup"])
        elif emp.role == "sales_mgr":
            emp.manager_pid = sales_dir_pid
        elif emp.role == "rep":
            emp.manager_pid = rng.choice(pids_by_role_dept["sales_mgr"])
        elif emp.role == "dept_mgr":
            emp.manager_pid = coo_pid
        elif emp.role == "field":
            mgrs = pids_by_role_dept.get("dept_mgr:Maintenance") or pids_by_role_dept["dept_mgr"]
            emp.manager_pid = rng.choice(mgrs)
        else:
            mgrs = pids_by_role_dept.get(f"dept_mgr:{emp.department}") or pids_by_role_dept["dept_mgr"]
            emp.manager_pid = rng.choice(mgrs)

    emp_by_pid = {e.person_id: e for e in employees}
    for s in sites:
        s.headcount = sum(
            1 for e in employees if e.site_id == s.site_id and (e.leave_date is None or e.leave_date.year > fiscal_year)
        )

    # Standing delegations (e.g. Controller/CFO delegating period-end journal & wire approval to GL/Finance Mgr)
    delegations: list[Delegation] = []
    gl_pool = pids_by_role_dept["gl"] + pids_by_role_dept["fin_mgr"]
    grantors = [controller_pid, pids_by_role_dept["treasury"][0]]
    for d_idx in range(control["standing_delegations"]):
        g_pid = grantors[d_idx % len(grantors)]
        t_pid = gl_pool[d_idx % len(gl_pool)]
        vf = dt.date(fiscal_year, 1, rng.randint(2, 20))
        vt = dt.date(fiscal_year + 1, 1, 31)
        delegations.append(
            Delegation(
                from_pid=g_pid,
                from_name=emp_by_pid[g_pid].name,
                to_pid=t_pid,
                to_name=emp_by_pid[t_pid].name,
                valid_from=vf,
                valid_to=vt,
                scope="standing journal approval",
                effective_limit=emp_by_pid[g_pid].approval_limit,
            )
        )

    # Suppliers (220 at scale 1, 480 at scale 10)
    num_suppliers = 220 if scale == 1 else 480
    suppliers: list[Supplier] = []
    used_ent_names: set[str] = {company_name.lower(), parent_company.lower()}
    onboarder_pool = pids_by_role_dept["buyer"] + pids_by_role_dept["ap_sup"] + pids_by_role_dept["proc_dir"]
    ext_person_names = _make_unique_person_names(rng, num_suppliers * 2 + 100)
    ext_cursor = 0

    terms_pool = tuple(control.get("terms_pool", (5, 10, 15, 15, 30, 30, 30, 45)))
    for idx in range(1, num_suppliers + 1):
        sid = id_style.supplier_id(idx)
        is_equip = idx % 14 == 0
        is_goods = is_equip or (idx % 3 != 0)
        while True:
            p1 = _title_case_token(rng.choice(ENTITY_PREFIXES))
            if is_equip:
                g_noun = rng.choice(industry["supplier_goods"])
                leg = rng.choice(("LLC", "Inc", "Ltd", "Co"))
                sname = f"{p1} {g_noun} {leg}"
                acct_code = "FIXED ASSET 001"
                cat = "equipment"
            elif is_goods:
                g_noun = rng.choice(industry["supplier_goods"])
                leg = rng.choice(("LLC", "Inc", "Ltd", "Co"))
                sname = f"{p1} {g_noun} {leg}"
                acct_code = "INVENTORY 001"
                cat = "goods"
            else:
                svc_tail, acct_code = rng.choice(SUPPLIER_SERVICE_TYPES)
                sname = f"{p1} {svc_tail}"
                cat = "services"
            if sname.lower() not in used_ent_names:
                used_ent_names.add(sname.lower())
                break

        s_addr, s_city = _address(rng)
        inc_yr = fiscal_year - rng.randint(3, 22)
        inc_str = f"{rng.randint(1, 28):02d} {rng.choice(('Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov'))} {inc_yr}"
        onb_yr = max(inc_yr, fiscal_year - rng.randint(1, 6))
        onb_str = f"{onb_yr}-{rng.randint(1, 12):02d}-{rng.randint(1, 28):02d}"
        terms = rng.choice(terms_pool)
        sh1 = ext_person_names[ext_cursor % len(ext_person_names)]
        sh2 = ext_person_names[(ext_cursor + 1) % len(ext_person_names)]
        ext_cursor += 2
        suppliers.append(
            Supplier(
                supplier_id=sid,
                name=sname,
                category=cat,
                city=s_city,
                address=f"{s_addr}; {s_city}",
                reg_no=id_style.reg_no(rng, ext=False),
                incorporated_on=inc_str,
                remittance_account=id_style.bank_acct(rng),
                bank_name=rng.choice(banks),
                onboarded_on=onb_str,
                onboarded_by_pid=rng.choice(onboarder_pool),
                terms_days=terms,
                default_account_code=acct_code,
                shareholders=[(sh1, "60 percent", inc_str), (sh2, "40 percent", inc_str)],
            )
        )

    # Routine background outside-interest disclosures (12-16 clean entries)
    disclosures: list[Disclosure] = []
    disc_staff_pool = [e for e in employees if e.role in ("staff", "field", "rep", "gl")]
    rng.shuffle(disc_staff_pool)
    for d_i in range(14):
        d_emp = disc_staff_pool[d_i]
        filed_yr = fiscal_year - rng.randint(1, 3)
        if d_i % 2 == 0:
            sup = suppliers[d_i * 5 + 3]
            disclosures.append(
                Disclosure(
                    filed_on=f"{filed_yr}-{rng.randint(1, 11):02d}-{rng.randint(1, 28):02d}",
                    employee_pid=d_emp.person_id,
                    employee_name=d_emp.name,
                    supplier_name=sup.name,
                    supplier_id=sup.supplier_id,
                    nature="family or passive minority interest in supplier",
                )
            )
        else:
            disclosures.append(
                Disclosure(
                    filed_on=f"{filed_yr}-{rng.randint(1, 11):02d}-{rng.randint(1, 28):02d}",
                    employee_pid=d_emp.person_id,
                    employee_name=d_emp.name,
                    supplier_name="-",
                    supplier_id="-",
                    nature="relative employed at a customer",
                )
            )

    # Customers (550 at scale 1, 1200 at scale 10)
    num_customers = 550 if scale == 1 else 1200
    customers: list[Customer] = []
    reps = [e for e in employees if e.role == "rep"]
    single_word_cities = [_title_case_token(c) for c in CITIES if " " not in c]
    cust_terms_pool = (30, 30, 45, 60) if not chart_profile.is_foreign else tuple(sorted(set(terms_pool) | {30, 45}))
    for idx in range(1, num_customers + 1):
        cid = id_style.customer_id(idx)
        name_style = idx % 20
        while True:
            p1 = _title_case_token(rng.choice(ENTITY_PREFIXES))
            sec = rng.choice(industry["customer_sectors"])
            leg = rng.choice(("Inc", "Corp", "LLC", "Ltd"))
            sec_words = sec.split()
            if name_style < 10:
                # 3-word customer name (e.g. "Kestrel Robotics Inc")
                cname = f"{p1} {sec_words[-1].title()} {leg}"
            elif name_style < 16:
                # 4-word customer name
                if len(sec_words) >= 2:
                    cname = f"{p1} {' '.join(sec_words[:2])} {leg}"
                else:
                    p2_one = rng.choice(single_word_cities)
                    cname = f"{p1} {p2_one} {sec_words[0]} {leg}"
            else:
                # 5-word customer name
                p2_one = rng.choice(single_word_cities)
                if len(sec_words) >= 2:
                    cname = f"{p1} {p2_one} {' '.join(sec_words[:2])} {leg}"
                else:
                    cname = f"{p1} {p2_one} {sec_words[0]} Systems {leg}"
            if cname.lower() not in used_ent_names:
                used_ent_names.add(cname.lower())
                break
        c_addr, c_city = _address(rng)
        rep = rng.choice(reps)
        customers.append(
            Customer(
                customer_id=cid,
                name=cname,
                city=c_city,
                address=f"{c_addr}; {c_city}",
                reg_no=id_style.reg_no(rng, ext=False),
                bank_account=id_style.bank_acct(rng),
                bank_name=rng.choice(banks),
                terms_days=rng.choice(cust_terms_pool),
                rep_pid=rep.person_id,
                rep_emp_no=rep.employee_no,
            )
        )

    # Item master (~480 stocked SKUs built from industry base products + variants)
    items: list[StockItem] = []
    stock_sites = [s.site_id for s in sites[1:]] if len(sites) > 1 else [sites[0].site_id]
    base_prods = industry["products"]
    cogs_ratio = float(industry["cogs_ratio"])
    num_items = 480
    for idx in range(1, num_items + 1):
        base_desc, base_price = base_prods[(idx - 1) % len(base_prods)]
        mk = f"Rev {(idx - 1) // len(base_prods) + 1:02d}"
        mult = rng.uniform(0.72, 1.48)
        u_price = round(base_price * mult, 2)
        std_cost = round(u_price * cogs_ratio * rng.uniform(0.92, 1.08), 2)
        items.append(
            StockItem(
                item_code=id_style.item_code(idx),
                description=f"{base_desc} {mk}",
                unit="each",
                standard_cost=std_cost,
                unit_price=u_price,
                stocked_at=rng.choice(stock_sites),
                reorder_qty=rng.randint(80, 450),
            )
        )

    # Legitimate non-AP wire counterparties (counsel, retainers, industry associations)
    non_ap_counterparties: list[dict[str, str]] = []
    for w_idx in range(8):
        wp = _title_case_token(ENTITY_PREFIXES[(seed + w_idx * 9) % len(ENTITY_PREFIXES)])
        wtail, wacct = rng.choice(
            (
                ("External Counsel LLP", "PROF FEES 001"),
                ("Patent & IP Law Co", "PROF FEES 001"),
                ("Executive Search Group LLC", "PROF FEES 001"),
                ("Standards Association Inc", "OFFICE 001"),
            )
        )
        w_addr, w_city = _address(rng)
        non_ap_counterparties.append(
            {
                "name": f"{wp} {wtail}",
                "account_code": wacct,
                "bank_account": id_style.bank_acct(rng),
                "bank_name": rng.choice(banks),
                "address": f"{w_addr}; {w_city}",
                "reg_no": id_style.reg_no(rng, ext=False),
                "purpose": rng.choice(("monthly retainer", "per agreement", "settlement of account", "membership dues", "refund")),
            }
        )

    # Insurance policies (3 site/liability schedules)
    insurance_policies: list[dict[str, Any]] = []
    for p_i in range(3):
        pol_no = id_style.ins_policy_no(rng)
        ann_prem = float(rng.choice((36000, 48000, 60000)))
        ins_site = sites[min(p_i, len(sites) - 1)]
        insurance_policies.append(
            {
                "policy_no": pol_no,
                "insured_site": f"{ins_site.label} ({ins_site.site_id})",
                "annual_premium": ann_prem,
                "quarterly_instalment": round(ann_prem / 4.0, 2),
                "ext": "pdf" if p_i == 2 else "html",
                "journal_entries": [],
            }
        )

    term_loan_opening = float(rng.choice((3600000, 4000000, 4800000)))
    term_loan_rate = round(rng.choice((5.10, 5.40, 5.85)), 2)
    rcf_limit = float(rng.choice((2500000, 3000000, 3500000)))
    rcf_rate = round(rng.choice((6.40, 6.90, 7.20)), 2)

    return CompanyWorld(
        seed=seed,
        scale=scale,
        fiscal_year=fiscal_year,
        industry=industry,
        control=control,
        company_name=company_name,
        company_code=company_code,
        parent_company=parent_company,
        reg_no=reg_no,
        jurisdiction=jurisdiction,
        hq_address=hq_address,
        hq_city=hq_city,
        operating_bank=operating_bank,
        operating_account=operating_account,
        payroll_account=payroll_account,
        lender_name=lender_name,
        lender_address=lender_address,
        lender_city=lender_city,
        lender_reg=lender_reg,
        insurer_name=insurer_name,
        insurer_address=insurer_address,
        insurer_city=insurer_city,
        insurer_reg=insurer_reg,
        sites=sites,
        employees=employees,
        emp_by_pid=emp_by_pid,
        role_limits=role_limits,
        title_limits=title_limits,
        suppliers=suppliers,
        customers=customers,
        items=items,
        delegations=delegations,
        disclosures=disclosures,
        non_ap_counterparties=non_ap_counterparties,
        insurance_policies=insurance_policies,
        term_loan_opening=term_loan_opening,
        term_loan_rate=term_loan_rate,
        rcf_limit=rcf_limit,
        rcf_rate=rcf_rate,
        chart=chart_profile,
    )
