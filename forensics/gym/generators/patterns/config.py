"""Centralized configuration, vocabularies, and constants for the patterns generator.

Overview:
    Defines all configurable parameters, chart-of-accounts mappings, role
    authority limits, access rights, non-Practice name/entity pools, industry
    profiles, fraud/look-alike family registries, and Gemini API retry/cap rules
    in a single module per project conventions.

Use Cases:
    - Imported by ``company.py``, ``processes.py``, ``schemes.py``, ``generate.py``,
      ``validate.py``, and ``realism.py`` to avoid scattered magic numbers.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

GENERATOR_NAME: str = "patterns"

# Default planted counts per case (must satisfy lookalikes >= culprits).
DEFAULT_CULPRITS: int = 10
DEFAULT_LOOKALIKES: int = 12

# Practice reference paths (read-only format & statistical comparison reference).
# Override with AUDIT_CLUE_PRACTICE_DIR / AUDIT_CLUE_ENV_PATH (e.g. from a git worktree without raw_data/).
APP_ROOT: Path = Path(__file__).resolve().parents[4]
DEFAULT_PRACTICE_DIR: Path = Path(
    os.environ.get("AUDIT_CLUE_PRACTICE_DIR", "").strip() or APP_ROOT / "raw_data" / "practice"
)
DEFAULT_ENV_PATH: Path = Path(os.environ.get("AUDIT_CLUE_ENV_PATH", "").strip() or APP_ROOT / ".env")

# Gemini optional phrasing configuration (strictly capped, cached by SHA-256).
GEMINI_MODEL: str = "gemini-2.5-flash"
GEMINI_FALLBACK_MODEL: str = "gemini-2.5-pro"
MAX_GEMINI_CALLS: int = 20
GEMINI_MAX_RETRIES: int = 4
GEMINI_BACKOFF_BASE_SECONDS: float = 1.5

# Artifact classifier acceptance threshold (balanced accuracy near 0.50 is ideal).
ARTIFACT_ACCURACY_MAX: float = 0.62
ARTIFACT_CV_FOLDS: int = 5

# Exact 18-column Practice ledger header.
LEDGER_COLUMNS: tuple[str, ...] = (
    "Entry number",
    "Line",
    "Line ID",
    "Parent line ID",
    "Posting date",
    "Source",
    "Document number",
    "Memo",
    "Account",
    "Debit",
    "Credit",
    "Preparer",
    "Approver",
    "Status",
    "Company",
    "Company code",
    "Preparer ID",
    "Approver ID",
)

# Fiscal years pool (excludes Practice year 2025 so every case tests cross-year portability).
FISCAL_YEARS_POOL: tuple[int, ...] = (2021, 2022, 2023, 2024, 2018, 2019, 2020, 2026)

# Exact 40-account Chart of Accounts matching Practice.
CHART_OF_ACCOUNTS: tuple[tuple[str, str], ...] = (
    ("ACCRUED 001", "Accrued expenses"),
    ("ACCRUED INTEREST 001", "Accrued interest payable"),
    ("ACCUM DEPR 001", "Accumulated depreciation"),
    ("AP 001", "Accounts payable"),
    ("AR 001", "Accounts receivable"),
    ("BANK FEES 001", "Bank charges"),
    ("BUILDINGS 001", "Buildings"),
    ("CAPITAL 001", "Retained earnings"),
    ("CASH 001", "Cash"),
    ("CASH 002", "Payroll bank account"),
    ("COGS 001", "Cost of goods sold"),
    ("DEPR EXPENSE 001", "Depreciation expense"),
    ("DIVIDENDS PAYABLE 001", "Dividends payable"),
    ("FIXED ASSET 001", "Property and equipment"),
    ("FREIGHT 001", "Freight and logistics"),
    ("INSURANCE 001", "Insurance"),
    ("INTEREST 001", "Interest income"),
    ("INTEREST EXPENSE 001", "Interest expense"),
    ("INVENTORY 001", "Inventory"),
    ("INVENTORY ADJ 001", "Stock count variance"),
    ("LAND 001", "Land"),
    ("LOAN 001", "Term loan payable"),
    ("LOAN 002", "Revolving credit facility"),
    ("MARKETING 001", "Marketing"),
    ("MEALS 001", "Meals and entertainment"),
    ("OFFICE 001", "Office and supplies"),
    ("PAYROLL TAX 001", "Employer payroll taxes"),
    ("PROF FEES 001", "Professional fees"),
    ("PROPERTY TAX 001", "Property tax"),
    ("RENT 001", "Rent and occupancy"),
    ("REPAIRS 001", "Repairs and maintenance"),
    ("SALES TAX 001", "Sales tax payable"),
    ("SERVICE REVENUE 001", "Product sales"),
    ("SERVICE REVENUE 002", "Installation and service revenue"),
    ("SHARE CAPITAL 001", "Share capital"),
    ("SHARE PREMIUM 001", "Additional paid-in capital"),
    ("TRAVEL 001", "Travel"),
    ("UTILITIES 001", "Utilities"),
    ("WAGES 001", "Wages and salaries"),
    ("WH PAYABLE 001", "Payroll withholdings payable"),
)

COA_DICT: dict[str, str] = dict(CHART_OF_ACCOUNTS)


def ledger_acct(code: str) -> str:
    """Format an account code into the full ledger ``Account`` string."""
    return f"Source account {code} {COA_DICT[code]}"


def tb_acct(code: str) -> str:
    """Format an account code into the ``trial_balance/*.csv`` ``Account`` string."""
    return f"{code} {COA_DICT[code]}"


# Role definitions: (role_code, title, base_approval_limit_or_None_for_unlimited, scope, department)
ROLE_DEFINITIONS: tuple[tuple[str, str, float | None, str, str], ...] = (
    ("ceo", "Chief executive officer", None, "all", "Management"),
    ("cfo", "Chief financial officer", None, "all", "Finance"),
    ("coo", "Operations director", 250000.0, "own function", "Operations"),
    ("controller", "Financial controller", 250000.0, "own function", "Finance"),
    ("fin_mgr", "Finance manager", 50000.0, "own function", "Finance"),
    ("gl", "General ledger accountant", 0.0, "own function", "Finance"),
    ("ap_sup", "Accounts payable supervisor", 10000.0, "own function", "Finance"),
    ("ap", "Accounts payable specialist", 0.0, "own function", "Finance"),
    ("ar", "Accounts receivable specialist", 0.0, "own function", "Finance"),
    ("treasury", "Treasury manager", 250000.0, "own function", "Finance"),
    ("pay_mgr", "Payroll manager", 50000.0, "own function", "Human Resources"),
    ("pay", "Payroll administrator", 0.0, "own function", "Human Resources"),
    ("hr", "HR business partner", 0.0, "own function", "Human Resources"),
    ("proc_dir", "Procurement director", 250000.0, "own function", "Procurement"),
    ("buyer", "Buyer", 5000.0, "own function", "Procurement"),
    ("wh_sup", "Stores supervisor", 5000.0, "own function", "Logistics"),
    ("wh", "Stores operative", 0.0, "own function", "Logistics"),
    ("sales_dir", "Sales director", 250000.0, "own function", "Sales"),
    ("sales_mgr", "Regional sales manager", 25000.0, "own function", "Sales"),
    ("rep", "Account executive", 0.0, "own function", "Sales"),
    ("dept_mgr", "Department manager", 10000.0, "own function", "Production"),
    ("staff", "Production and technical staff", 0.0, "none", "Production"),
    ("field", "Field service technician", 0.0, "none", "Field service"),
)

# Access rights by role matching Practice corporate governance design.
ACCESS_RIGHTS_BY_ROLE: dict[str, tuple[str, ...]] = {
    "ap": (
        "edit payment bank details",
        "enter supplier invoices",
        "override duplicate check",
        "register own expense account",
        "release payment runs",
        "submit expense claims",
    ),
    "ap_sup": (
        "enter supplier invoices",
        "file supplier bank notice",
        "maintain supplier master",
        "override duplicate check",
        "register own expense account",
        "submit expense claims",
    ),
    "ar": (
        "issue customer credit notes",
        "register own expense account",
        "release billing hold",
        "submit expense claims",
    ),
    "buyer": (
        "accept goods and services",
        "file supplier bank notice",
        "register own expense account",
        "request supplier onboarding",
        "submit expense claims",
    ),
    "ceo": ("register own expense account", "submit expense claims"),
    "cfo": ("post manual journals", "register own expense account", "submit expense claims"),
    "controller": (
        "post manual journals",
        "register own expense account",
        "set journal approval outside workflow",
        "submit expense claims",
    ),
    "coo": ("accept goods and services", "register own expense account", "submit expense claims"),
    "dept_mgr": (
        "accept goods and services",
        "file supplier bank notice",
        "register own expense account",
        "request supplier onboarding",
        "set journal approval outside workflow",
        "submit expense claims",
    ),
    "field": ("register own expense account", "submit expense claims"),
    "fin_mgr": (
        "post manual journals",
        "register own expense account",
        "set journal approval outside workflow",
        "submit expense claims",
    ),
    "gl": (
        "post manual journals",
        "register own expense account",
        "set journal approval outside workflow",
        "submit expense claims",
    ),
    "hr": ("maintain personnel files", "register own expense account", "set leave date", "submit expense claims"),
    "pay": ("maintain payroll bank accounts", "register own expense account", "run payroll", "submit expense claims"),
    "pay_mgr": ("approve off-cycle payroll", "register own expense account", "set leave date", "submit expense claims"),
    "proc_dir": (
        "accept goods and services",
        "maintain supplier master",
        "register own expense account",
        "submit expense claims",
    ),
    "rep": ("register own expense account", "request billing hold release", "submit expense claims"),
    "sales_dir": ("approve customer credit notes", "register own expense account", "submit expense claims"),
    "sales_mgr": (
        "approve customer credit notes",
        "register own expense account",
        "release billing hold",
        "submit expense claims",
    ),
    "staff": ("register own expense account", "submit expense claims"),
    "treasury": (
        "initiate wire transfers",
        "post manual journals",
        "register own expense account",
        "release payment runs",
        "set journal approval outside workflow",
        "submit expense claims",
    ),
    "wh": ("log warehouse receipts", "register own expense account", "submit expense claims"),
    "wh_sup": (
        "accept goods and services",
        "log warehouse receipts",
        "post stock count adjustments",
        "register own expense account",
        "submit expense claims",
    ),
}

# Control strength presets varied per seed.
CONTROL_PROFILES: tuple[dict[str, Any], ...] = (
    {
        "name": "strict",
        "limit_mult": 0.8,
        "expense_second_approval": 400.0,
        "expense_receipt_from": 50.0,
        "payment_run_days": ("Tuesday", "Thursday"),
        "payment_weekdays": (1, 3),
        "standing_delegations": 5,
    },
    {
        "name": "moderate",
        "limit_mult": 1.0,
        "expense_second_approval": 500.0,
        "expense_receipt_from": 60.0,
        "payment_run_days": ("Tuesday", "Thursday"),
        "payment_weekdays": (1, 3),
        "standing_delegations": 9,
    },
    {
        "name": "lax",
        "limit_mult": 1.5,
        "expense_second_approval": 750.0,
        "expense_receipt_from": 75.0,
        "payment_run_days": ("Monday", "Wednesday", "Friday"),
        "payment_weekdays": (0, 2, 4),
        "standing_delegations": 14,
    },
)

# Six distinct B2B mid-size industries varied per seed.
INDUSTRY_PROFILES: tuple[dict[str, Any], ...] = (
    {
        "key": "medtech",
        "company_roots": ("Vanguard Surgical", "solstice MedTech", "Caelum Diagnostics", "Veridian Implants"),
        "suffixes": ("Inc.", "Corp."),
        "products": (
            ("Endoscopic Titanium Cannula", 142.50),
            ("Sterile Polymer Catheter Kit", 68.40),
            ("Ultrasonic Scalpel Handpiece", 315.80),
            ("Biocompatible Bone Plate", 224.10),
            ("Optical Trocar Assembly", 118.75),
            ("Micro-Suture Cartridge Pack", 54.60),
            ("Cleanroom Filter Cassette", 89.30),
            ("Surgical Irrigation Manifold", 96.20),
        ),
        "site_labels": (
            "Head office",
            "Cleanroom molding plant",
            "Sterilization center",
            "Precision machining hall",
            "Cold distribution depot",
            "Calibration laboratory",
            "Packaging facility",
        ),
        "supplier_goods": ("Polymers", "Titanium", "Optics", "Packaging", "Sensors", "Ceramics"),
        "customer_sectors": ("Health System", "Medical Center", "Surgical Group", "Hospital Supply", "Clinic Network"),
        "cogs_ratio": 0.46,
        "sales_tax_rate": 0.065,
    },
    {
        "key": "robotics",
        "company_roots": ("Kestrel Robotics", "Helios Automation", "Tecton Mechatronics", "Aether Kinematics"),
        "suffixes": ("Inc.", "Ltd."),
        "products": (
            ("Brushless Servo Actuator", 265.40),
            ("Harmonic Reduction Gearbox", 384.20),
            ("Solid-State Lidar Scanner", 492.00),
            ("Six-Axis Force Torque Sensor", 318.60),
            ("Safety PLC Controller Module", 214.90),
            ("Pneumatic End-Effector Gripper", 156.30),
            ("Vision Ring Illuminator", 94.80),
            ("EtherCAT Servo Drive Bay", 279.50),
        ),
        "site_labels": (
            "Head office",
            "Servo winding plant",
            "Final integration bay",
            "Environmental test lab",
            "Regional spares hub",
            "PCB surface-mount line",
            "Calibration annex",
        ),
        "supplier_goods": ("Magnetics", "Semiconductors", "Castings", "Harnesses", "Bearings", "Enclosures"),
        "customer_sectors": ("Fulfillment", "Automotive", "Assembly", "Logistics", "Packaging Corp"),
        "cogs_ratio": 0.51,
        "sales_tax_rate": 0.065,
    },
    {
        "key": "gridpower",
        "company_roots": ("Voltaic Grid", "Meridian Power", "Solenoid Energy", "Cascadia Storage"),
        "suffixes": ("Systems, Inc.", "Technologies Corp."),
        "products": (
            ("Bi-Directional Inverter Brick", 412.00),
            ("LFP Rack Battery Module", 538.50),
            ("DC Contactor Switchgear", 178.25),
            ("Liquid Cooling Coldplate", 134.90),
            ("BMS Telemetry Gateway", 162.40),
            ("Harmonic Filter Reactor", 246.70),
            ("Busbar Copper Interconnect", 73.15),
            ("Arc-Flash Relay Unit", 198.60),
        ),
        "site_labels": (
            "Head office",
            "Cell module assembly",
            "High-voltage test chamber",
            "Sheet-metal enclosure shop",
            "Western logistics depot",
            "Thermal cycling bay",
            "Service parts warehouse",
        ),
        "supplier_goods": ("Copper", "Cells", "Inverters", "Coolants", "Switchgear", "Insulation"),
        "customer_sectors": ("Electric Cooperative", "Microgrid", "Solar Partners", "Utility", "Transit Authority"),
        "cogs_ratio": 0.54,
        "sales_tax_rate": 0.0625,
    },
    {
        "key": "coldchain",
        "company_roots": ("Boreal Thermal", "CryoSpan Containers", "Nordic ColdChain", "Glacier Packaging"),
        "suffixes": ("Inc.", "LLC"),
        "products": (
            ("VIP Vacuum Insulated Shipper", 188.40),
            ("Phase-Change Gel Cassette", 44.90),
            ("Cellular Temp Data Logger", 112.60),
            ("Cryogenic Dry-Vapor Dewar", 445.00),
            ("Pallet Thermal Blanket", 82.30),
            ("Shock-Mount Vial Rack", 63.75),
            ("RFID Cold Seal Tag Roll", 51.20),
            ("Active Air-Cargo Liner", 236.80),
        ),
        "site_labels": (
            "Head office",
            "Foam panel lamination plant",
            "Conditioning freezer hub",
            "Logger assembly cleanroom",
            "Airport cross-dock",
            "Refurbishment center",
        ),
        "supplier_goods": ("Resins", "PhaseGel", "Telematics", "Foils", "Fiberglass", "Adhesives"),
        "customer_sectors": ("Biologics", "Vaccine", "Specialty Pharma", "Clinical Trials", "Blood Services"),
        "cogs_ratio": 0.48,
        "sales_tax_rate": 0.065,
    },
    {
        "key": "subsea",
        "company_roots": ("Pelagic Subsea", "Abyssal Controls", "Thalassa Marine", "Nautilus Flow"),
        "suffixes": ("Engineering, Inc.", "Industries Ltd."),
        "products": (
            ("Duplex Subsea Check Valve", 362.50),
            ("Acoustic Release Transponder", 478.90),
            ("Wet-Mate Fiber Connector", 289.30),
            ("ROV Hydraulic Manifold", 341.00),
            ("Cathodic Anode Collar", 97.45),
            ("Hyperbaric Pressure Transducer", 219.80),
            ("Umbilical Termination Clamp", 148.60),
            ("Subsea Choke Actuator", 418.20),
        ),
        "site_labels": (
            "Head office",
            "Quayside forging shop",
            "Hyperbaric test tank",
            "Sonar potting facility",
            "Offshore staging yard",
            "Valve machining plant",
        ),
        "supplier_goods": ("Forgings", "Elastomers", "Piezoceramics", "Hydraulics", "Cables", "Coatings"),
        "customer_sectors": ("Offshore Wind", "Oceanographic", "Marine Survey", "Subsea Telecom", "Port Services"),
        "cogs_ratio": 0.49,
        "sales_tax_rate": 0.06,
    },
    {
        "key": "agribio",
        "company_roots": ("Verdant Biosystems", "Sylvan Agritech", "Ceres Precision", "Heartland SeedTech"),
        "suffixes": ("Inc.", "Corp."),
        "products": (
            ("Hyperspectral Grain Sorter", 396.00),
            ("Microbial Inoculant Drum", 128.40),
            ("Soil Nitrate Ion Probe", 149.75),
            ("Variable-Rate Nozzle Bank", 212.30),
            ("Seed Coating Polymer Keg", 93.60),
            ("Greenhouse Climate Controller", 274.80),
            ("Automated Germination Tray", 58.20),
            ("Moisture Capacitance Sensor", 116.50),
        ),
        "site_labels": (
            "Head office",
            "Fermentation & blending plant",
            "Optical assembly hall",
            "Research greenhouse complex",
            "Midwest distribution silo",
            "Sensor calibration depot",
        ),
        "supplier_goods": ("Enzymes", "Optoelectronics", "Stainless", "Nozzles", "Substrates", "Drives"),
        "customer_sectors": ("Grain Co-op", "Agri-Inputs", "Orchard Group", "Seed Growers", "Greenhouse Farms"),
        "cogs_ratio": 0.47,
        "sales_tax_rate": 0.065,
    },
)

# Completely fresh name, city, street, bank, and entity pools (zero overlap with Practice).
FIRST_NAMES: tuple[str, ...] = (
    "Adrian", "Amara", "Beatrice", "Caleb", "Camila", "Damon", "Daphne", "Elias",
    "Elena", "Felix", "Freya", "Gideon", "Hannah", "Henrik", "Ingrid", "Isaac",
    "Jasper", "Juliet", "Kieran", "Leila", "Liam", "Lucia", "Malcolm", "Maren",
    "marta", "miles", "Nadia", "Nathan", "Noelle", "Oliver", "Paloma", "Quentin",
    "Rachel", "Roman", "Sabine", "Samuel", "Selena", "Simon", "Soren", "Sylvia",
    "Talia", "Theo", "Tobias", "Valerie", "Victor", "Vivian", "Wesley", "Zoe",
)

MIDDLE_INITIALS: tuple[str, ...] = (
    "A.", "B.", "C.", "D.", "E.", "F.", "G.", "H.", "J.", "K.", "L.", "M.", "N.", "P.", "R.", "S.", "T.", "V.", "W.",
)

# Non-compound / distinct surnames (none ending in Practice's Ald/Ash/Bex/Black/Mer/Win/Thorn stems).
LAST_NAMES: tuple[str, ...] = (
    "Alvarez", "Bennett", "Castellano", "Delgado", "Eriksson", "Faulkner", "Gallagher", "Hendricks",
    "Iversen", "Jankowski", "Kavanagh", "Lindqvist", "Montoya", "Nakamura", "Okafor", "Pellegrini",
    "Quintero", "Rousseau", "Sorensen", "Takahashi", "Ulrich", "Vance", "Watanabe", "Yilmaz",
    "Zimmerman", "Bauer", "Chambers", "Donovan", "Espinoza", "Fleming", "Grimaldi", "Holmberg",
    "Kowalski", "Lambert", "Mercer", "Novak", "Olsen", "Patel", "Ramirez", "Sinclair",
    "Thornton", "Vasquez", "Walsh", "Ziegler", "Bergman", "Callahan", "Dumont", "Ferreira",
    "Garrison", "Hartman", "Jensen", "Keller", "Lozano", "Maddox", "Nieminen", "Ortega",
    "Prescott", "Reinhardt", "Sterling", "Trevino", "Vogel", "Whitaker", "corbin", "Solis",
)

CITIES: tuple[str, ...] = (
    "Clearwater", "havenport", "Ironbridge", "Kingsford", "Larkspur", "Millbrook",
    "Newbury", "Oakmont", "Pinehurst", "Redfield", "Silverton", "Westhaven",
)

STATES: tuple[str, ...] = (
    "State of Caledonia", "State of Cortland", "State of Halcyon",
    "State of Lorimer", "State of Montrose", "State of Waverly",
)

STREETS: tuple[str, ...] = (
    "Commerce Boulevard", "Foundry Way", "Harbor Parkway", "Industrial Drive",
    "Keystone Avenue", "Maple Terrace", "Orchard Street", "Parkside Road",
    "Quarry Terrace", "Ridgeview Lane", "Station Concourse", "Sycamore Avenue",
)

BANK_NAMES: tuple[str, ...] = (
    "Caledonia Commercial Bank", "First Ironbridge Bancorp", "Havenport Fiduciary Bank",
    "Keystone Mercantile Bank", "Montrose National Bank", "Silverton Trust Co",
)

ENTITY_PREFIXES: tuple[str, ...] = (
    "Alba", "Apex", "Beacon", "Boreal", "Cobalt", "Crestline", "Cypress", "Delta",
    "Evergreen", "Falcon", "Granite", "Harbor", "Horizon", "Ironclad", "Keystone", "Lattice",
    "Lumen", "Monarch", "Nexus", "Northstar", "Onyx", "Pacific", "Pinnacle", "Polaris",
    "Prism", "Quartz", "Redwood", "Ridgeline", "Sapphire", "Sentinel", "Sierra", "Solstice",
    "Summit", "Synergy", "Timberline", "Titan", "Trident", "Vanguard", "Vector", "Vertex",
    "Vista", "Westwind", "Zenith", "Zephyr",
)

SUPPLIER_SERVICE_TYPES: tuple[tuple[str, str], ...] = (
    ("Legal Counsel LLP", "PROF FEES 001"),
    ("Advisory Partners LLC", "PROF FEES 001"),
    ("Audit & Tax Co", "PROF FEES 001"),
    ("Facility Maintenance Ltd", "REPAIRS 001"),
    ("Industrial HVAC Co", "REPAIRS 001"),
    ("Freight & Carriers Inc", "FREIGHT 001"),
    ("Global Logistics LLC", "FREIGHT 001"),
    ("Office Outfitters Inc", "OFFICE 001"),
    ("Cloud Workplace LLC", "OFFICE 001"),
    ("Power & Gas Utility Corp", "UTILITIES 001"),
    ("Municipal Water Co", "UTILITIES 001"),
    ("Brand Media Agency LLC", "MARKETING 001"),
    ("Trade Show Services Inc", "MARKETING 001"),
    ("Underwriters Group Inc", "INSURANCE 001"),
)

# 15 Fraud scheme families (>= 12 required; covers /docs + novel Final-grade families).
SCHEME_FAMILIES: tuple[str, ...] = (
    "undisclosed_vendor_ownership",
    "bank_detail_diversion_double_pay",
    "ghost_supplier_shell_billing",
    "expense_receipt_inflation_and_duplication",
    "ghost_payroll_kept_leaver",
    "split_purchase_threshold_evasion",
    "kickback_supplier_price_drift",
    "premature_revenue_cutoff_stuffing",
    "inventory_shrinkage_theft_writeoff",
    "improper_opex_capitalization",
    "round_trip_covenant_manipulation",
    "collusive_dual_control_wire",
    "ghost_customer_credit_note_diversion",
    "related_party_asset_undersale",
    "unauthorized_authority_override",
)

# 13 Innocent look-alike families (>= 10 required; mirrors each scheme's ledger footprint).
LOOKALIKE_FAMILIES: tuple[str, ...] = (
    "disclosed_supplier_interest",
    "passive_undeclared_shareholder",
    "voided_duplicate_invoice",
    "policy_per_diem_travel_allowance",
    "delegated_close_self_approval",
    "contractual_fast_pay_supplier",
    "contractual_advance_billing",
    "emergency_multi_site_repairs",
    "commodity_surcharge_amendment",
    "documented_storm_spoilage_writeoff",
    "legitimate_major_overhaul_capex",
    "legitimate_warranty_return_credit_note",
    "retroactive_hiring_backpay",
)
