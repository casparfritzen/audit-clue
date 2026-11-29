"""Configuration for the offline ledger, evidence, and artifact validator."""

import os
from pathlib import Path

GENERATOR = "adversary"
BASE_ENTRIES = 60_000
SCALES = (1, 10)
PRACTICE_ENV = "AUDIT_CLUE_PRACTICE"
PRACTICE_PATHS = (
    Path("raw_data/practice"),
    Path.home() / "_mycode/hackathon/app/audit-clue/raw_data/practice",
)
ENTRY_BINS = 10
ARTIFACT_MAX_ACCURACY = 0.65
ARTIFACT_FOLDS = 5
ARTIFACT_CONTROLS = 3
YEAR_START = 2027
YEAR_SPAN = 22
EXPENSE_CAP = 500
RECEIPT_CAP = 60

LEDGER_COLUMNS = (
    "Entry number", "Line", "Line ID", "Parent line ID", "Posting date", "Source",
    "Document number", "Memo", "Account", "Debit", "Credit", "Preparer", "Approver",
    "Status", "Company", "Company code", "Preparer ID", "Approver ID",
)


def practice_path() -> Path:
    """Locate the read-only Practice reference used for column and filename checks."""
    override = os.environ.get(PRACTICE_ENV)
    paths = (Path(override),) if override else PRACTICE_PATHS
    for path in paths:
        if (path / "ledger.csv.gz").is_file() and (path / "records/index.csv").is_file():
            return path.resolve()
    raise FileNotFoundError(f"Set {PRACTICE_ENV} to the Practice dataset directory.")

CITIES = ("Mariston", "Valewater", "Greyharbor", "Ternhaven")
GIVEN_NAMES = (
    "Ada", "Adrian", "Amira", "Anika", "Anton", "Ben", "Celia", "Dario",
    "Elena", "Emil", "Esme", "Farah", "Felix", "Frida", "Hana", "Inez", "Ivo",
    "Jana", "Jonas", "Kamil", "Kira", "Lara", "Leah", "Leonie", "Luka", "Mara",
    "Marta", "Milan", "Nadia", "Nils", "Nora", "Omar", "Pavel", "Ravi", "Rosa",
    "Samir", "Sara", "Sofia", "Tariq", "Vera", "Yara", "Zora",
)
NAME_PREFIXES = (
    "Aver", "Bell", "Cinder", "Dale", "Elster", "Falk", "Glen", "Hollis", "Iver",
    "Kestrel", "Lark", "Merral", "Norden", "Orlin", "Perrin", "Quill", "Rellan",
    "Sorel", "Tern", "Umber", "Varden", "Weller", "Yarrow", "Zeller",
)
NAME_SUFFIXES = ("brook", "croft", "feld", "ridge", "stone", "vik", "mere", "wash", "ford")
LEGAL_SUFFIXES = ("LLC", "Inc.", "Ltd.", "Co.")
COMPANY_KINDS = ("Pumps", "Ceramics", "Controls", "Valves", "Hydraulics", "Instruments")
SUPPLIER_KINDS = ("Plant Services", "Industrial Supply", "Service Group", "Mechanical Works")
CUSTOMER_KINDS = ("Utilities", "Waterworks", "Process Systems", "Engineering")
ACCOUNTS = {
    "cash": ("CASH 001", "Cash"),
    "ap": ("AP 001", "Accounts payable"),
    "ar": ("AR 001", "Accounts receivable"),
    "stock": ("INVENTORY 001", "Inventory"),
    "cogs": ("COGS 001", "Cost of goods sold"),
    "sales": ("SERVICE REVENUE 001", "Service revenue"),
    "travel": ("TRAVEL 001", "Travel and lodging"),
    "repair": ("REPAIRS 001", "Repairs and maintenance"),
    "machine": ("PPE 210", "Plant and machinery"),
    "parts": ("SUPPLIES 001", "Consumable supplies"),
    "freight": ("FREIGHT 001", "Freight and delivery"),
    "wages": ("WAGES 001", "Wages and salaries"),
    "equity": ("SHARE CAPITAL 001", "Share capital"),
}
EVIDENCE_TITLES = {
    "account_holder": "Bank details on file",
    "approval_record": "Approval record",
    "ap_voucher": "Accounts payable voucher",
    "claim_form": "Expense claim form",
    "contract_file": "Customer contract",
    "customer_invoice": "Customer invoice",
    "dispatch_record": "Warehouse dispatch log extract",
    "entry_change_history": "Change history about a ledger entry",
    "entry_correspondence": "Correspondence about a ledger entry",
    "goods_receipt": "Goods receipt",
    "payment_confirmation": "Bank payment confirmation",
    "personnel_file": "Personnel file",
    "purchase_order": "Purchase order",
    "registry_extract": "Corporate registry extract",
    "supplier_invoice": "Supplier invoice",
    "vendor_change_history": "Supplier bank detail change notices",
    "vendor_master": "Supplier master record",
}
PDF_TYPES = {"contract_file", "customer_invoice"}
CSV_TYPES = {"entry_change_history", "dispatch_record", "vendor_change_history", "vendor_master"}

DOC_SEQUENCE_MODULUS = 899_981
DOC_SEQUENCE_STEP = 104_729
BACKGROUND_DUPLICATE_COHORTS = 16
DOCUMENTED_CONTROL_COHORTS = 8
OPENING_CAPITAL_CENTS_PER_ENTRY = 250_000
