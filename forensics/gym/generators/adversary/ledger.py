"""Fictional master data, balanced ledger entries, and deterministic CSV serialization."""

from __future__ import annotations

import csv
from dataclasses import dataclass, field
from datetime import date, timedelta
import gzip
import io
import json
from pathlib import Path
import random
from typing import Any

from . import config as cfg


@dataclass(frozen=True)
class Person:
    """Staff directory identity with an account used for approved expenses."""

    name: str
    pid: str
    employee_id: str
    title: str
    department: str
    manager: str

    @property
    def ref(self) -> str:
        """Return the format used by Practice records for staff references."""
        return f"{self.name} ({self.pid})"

    @property
    def account(self) -> str:
        """Return the employee's synthetic reimbursement account."""
        return f"ACCT-{int(self.employee_id):012d}"


@dataclass(frozen=True)
class Party:
    """Supplier or customer directory entry."""

    name: str
    key: str
    city: str

    @property
    def account(self) -> str:
        """Return a distinct synthetic supplier bank account."""
        return f"ACCT-1{int(self.key.split('-')[-1]):011d}"


@dataclass
class Entry:
    """Balanced journal entry with its common reference and two account lines."""

    date: date
    source: str
    doc: str
    memo: str
    cents: int
    debit: str
    credit: str
    preparer: Person | None
    approver: Person | None = None
    number: str = ""

    @property
    def amount(self) -> str:
        """Format cents like a Practice debit or credit."""
        return money(self.cents)

    @property
    def serial(self) -> str:
        """Extract the numeric entry identifier used in document filenames."""
        return str(int(self.number.rsplit("-", 1)[1]))


@dataclass
class Case:
    """Per-seed state shared by the background and planted posting templates."""

    seed: int
    year: int = field(init=False)
    rng: random.Random = field(init=False)
    company: str = field(init=False)
    code: str = field(init=False)
    staff: list[Person] = field(default_factory=list)
    suppliers: list[Party] = field(default_factory=list)
    customers: list[Party] = field(default_factory=list)
    entries: list[Entry] = field(default_factory=list)
    delegations: list[tuple[str, ...]] = field(default_factory=list)
    disclosures: list[tuple[str, ...]] = field(default_factory=list)
    reference: int = 0

    def __post_init__(self) -> None:
        """Generate a new company and unique people and counterparties."""
        self.rng = random.Random(self.seed)
        self.year = cfg.YEAR_START + self.seed % cfg.YEAR_SPAN
        self.code = f"MC{self.seed % 100:02d}"
        words = [left + right for left in cfg.NAME_PREFIXES for right in cfg.NAME_SUFFIXES]
        namespace = self.seed % cfg.YEAR_SPAN
        company_names = [f"{word} {kind} Inc." for word in words for kind in cfg.COMPANY_KINDS]
        self.company = self.rng.choice(company_names[namespace::cfg.YEAR_SPAN])
        names = [f"{given} {word}" for given in cfg.GIVEN_NAMES for word in words][namespace::cfg.YEAR_SPAN]
        self.rng.shuffle(names)
        self.staff = []
        roles = (
            (4, "Finance Director", "Finance"),
            (16, "Accounts Payable Specialist", "Finance"),
            (8, "Treasury Analyst", "Finance"),
            (8, "Billing Specialist", "Finance"),
            (22, "Operations Manager", "Operations"),
            (30, "Field Technician", "Field service"),
        )
        emp_base = 100_000 + (self.seed % 1100) * 803
        for count, title, department in roles:
            for _ in range(count):
                index = len(self.staff)
                manager = "-" if index < 4 else self.staff[index % 4].ref
                self.staff.append(Person(
                    names[index], f"p-{index + 1:05d}", str(emp_base + index), title, department, manager,
                ))
        for group, kinds, kind, count in (
            (self.suppliers, cfg.SUPPLIER_KINDS, "supplier", 96),
            (self.customers, cfg.CUSTOMER_KINDS, "customer", 48),
        ):
            options = [f"{word} {purpose} {suffix}" for word in words for purpose in kinds
                       for suffix in cfg.LEGAL_SUFFIXES][namespace::cfg.YEAR_SPAN]
            for index, name in enumerate(self.rng.sample(options, count), 1):
                group.append(Party(name, f"{kind}-{index:05d}", self.rng.choice(cfg.CITIES)))
        self.reference = self.rng.randrange(cfg.DOC_SEQUENCE_MODULUS)

    def ref(self, prefix: str) -> str:
        """Issue a unique document number from a shared sequence."""
        self.reference = (self.reference + cfg.DOC_SEQUENCE_STEP) % cfg.DOC_SEQUENCE_MODULUS
        return f"{prefix}-{100_000 + self.reference}"

    def day(self, margin: int = 35) -> date:
        """Select a posting date allowing later settlements in the same year."""
        return date(self.year, 1, 1) + timedelta(days=self.rng.randrange(365 - margin))

    def staff_in(self, title: str) -> list[Person]:
        """Return persons assigned this title in the staff directory."""
        return [person for person in self.staff if person.title == title]


def money(cents: int) -> str:
    """Format signed integral cents without floating-point rounding."""
    sign = "-" if cents < 0 else ""
    absolute = abs(cents)
    return f"{sign}{absolute // 100}.{absolute % 100:02d}"


def write_json(path: Path, obj: Any) -> None:
    """Write deterministic UTF-8 JSON."""
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def write_ledger(path: Path, case: Case) -> dict[str, dict[str, list[int]]]:
    """Assign chronological entry and line IDs and return monthly account movements."""
    case.rng.shuffle(case.entries)
    case.entries.sort(key=lambda entry: entry.date)
    monthly: dict[str, dict[str, list[int]]] = {}
    line_id = 320
    with path.open("wb") as raw, gzip.GzipFile(fileobj=raw, mode="wb", mtime=0) as zipped:
        with io.TextIOWrapper(zipped, encoding="utf-8", newline="") as enc:
            writer = csv.writer(enc)
            writer.writerow(cfg.LEDGER_COLUMNS)
            for idx, entry in enumerate(case.entries, 1):
                entry.number = f"GJ-{entry.date.year}-{idx:07d}"
                parent = f"JEL-{line_id + 1:08d}"
                period = entry.date.strftime("%Y-%m")
                movements = monthly.setdefault(period, {})
                for line, key in enumerate((entry.debit, entry.credit), 1):
                    line_id += 1
                    code, name = cfg.ACCOUNTS[key]
                    amounts = movements.setdefault(code, [0, 0])
                    amounts[line - 1] += entry.cents
                    writer.writerow((
                        entry.number, line, f"JEL-{line_id:08d}", parent, entry.date.strftime("%m/%d/%Y"),
                        entry.source, entry.doc, entry.memo, f"Source account {code} {name}",
                        entry.amount if line == 1 else "", entry.amount if line == 2 else "",
                        entry.preparer.name if entry.preparer else "SYSTEM",
                        entry.approver.name if entry.approver else "", "posted", case.company, case.code,
                        entry.preparer.pid if entry.preparer else "", entry.approver.pid if entry.approver else "",
                    ))
    return monthly
