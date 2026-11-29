"""Synthesize free records using only Practice filenames, headers, and index kinds."""

from __future__ import annotations

import csv
from pathlib import Path

from . import config as cfg
from .documents import write_csv, write_html, write_pdf
from .ledger import Case, money


def csv_table(path: Path) -> tuple[tuple[str, ...], list[dict[str, str]]]:
    """Read a metadata-prefixed Practice-style CSV, including its exact header."""
    with path.open(encoding="utf-8-sig", newline="") as handle:
        lines = handle.readlines()
    separator = next((i for i, line in enumerate(lines) if not line.strip()), -1)
    reader = csv.DictReader(lines[separator + 1:])
    return tuple(reader.fieldnames or ()), list(reader)


def case_record_path(path: str, year: int) -> str:
    """Translate the reference's fiscal-year filenames to the generated fiscal year."""
    return path.replace("2026", str(year + 1)).replace("2025", str(year))


def record_schema(practice: Path, year: int) -> dict[str, tuple[tuple[str, ...], str]]:
    """Map free-record paths to their original CSV headers and index categories."""
    root = practice / "records"
    _, index = csv_table(root / "index.csv")
    kinds = {row["path"]: row["kind"] for row in index}
    result = {}
    for path in sorted(root.rglob("*")):
        if not path.is_file() or path.suffix not in {".csv", ".html", ".pdf"}:
            continue
        relative = path.relative_to(root).as_posix()
        columns = csv_table(path)[0] if path.suffix == ".csv" else ()
        result[case_record_path(relative, year)] = (columns, kinds.get(relative, relative.split("/")[0]))
    return result


def trial_balances(case: Case, monthly: dict) -> dict[str, list[tuple[str, ...]]]:
    """Reconcile each monthly and annual trial balance to ledger postings."""
    by_code = [code for code, _ in cfg.ACCOUNTS.values()]
    closing = dict.fromkeys(by_code, 0)
    annual = {code: [0, 0] for code in by_code}
    result = {}
    periods = [f"{case.year}-{month:02d}" for month in range(1, 13)] + [f"{case.year + 1}-01"]
    for period in periods:
        rows = []
        for code in by_code:
            debit, credit = monthly.get(period, {}).get(code, (0, 0))
            opened = closing[code]
            closing[code] = opened + debit - credit
            if period.startswith(str(case.year)):
                annual[code][0] += debit
                annual[code][1] += credit
            rows.append((code, money(opened), money(debit), money(credit), money(closing[code])))
        result[f"trial_balance/{period}.csv"] = rows
    result[f"trial_balance/{case.year}.csv"] = [
        (code, "0.00", money(debit), money(credit), money(debit - credit)) for code, (debit, credit) in annual.items()
    ]
    return result


def company_tables(case: Case) -> dict:
    """Create the directory and control tables used by the scanner."""
    titles = dict.fromkeys(person.title for person in case.staff)
    limits = {"Finance Director": "Unlimited", "Treasury Analyst": "5000", "Operations Manager": "25000"}
    authority = [(title, title, limits.get(title, "0"), "Role authority and recorded delegations") for title in titles]
    rights = [(title, title, "Post AP journals" if title.startswith("Accounts Payable") else "Read ledger")
              for title in titles]
    contributed = len(case.entries) * cfg.OPENING_CAPITAL_CENTS_PER_ENTRY
    return {
        "company/staff-directory.csv": [
            (person.pid, person.employee_id, person.name, person.title, person.department, "SITE-02", person.manager)
            for person in case.staff
        ],
        "company/supplier-list.csv": [
            (party.key, party.name, "maintenance", party.city) for i, party in enumerate(case.suppliers)
            if i not in {22, 23}
        ],
        "company/customer-list.csv": [(party.key, party.name, party.city) for party in case.customers],
        "authority_matrix/all.csv": authority,
        "company/authority-matrix.csv": authority,
        "access_rights/all.csv": rights,
        "company/access-rights.csv": rights,
        "chart_of_accounts/all.csv": list(cfg.ACCOUNTS.values()),
        "disclosures/all.csv": case.disclosures,
        "delegations/all.csv": case.delegations,
        "item_master/list.csv": [
            ("SP-381", "Pump coupling", "each", "41.22", "SITE-02", "20"),
            ("SP-392", "Seal cartridge", "each", "67.94", "SITE-02", "15"),
        ],
        "share_register/all.csv": [(case.staff[0].name, "Ordinary", str(contributed // 100), "1.00", money(contributed), f"{case.year}-01-01")],
    }


def record_labels(case: Case, relative: str) -> tuple:
    """Supply fictional policy text and contextual records for the issued record slots."""
    path = Path(relative)
    policy = path.stem.upper().replace("POLICY-", "POL-")
    texts = {
        "POL-EXP": (("Second approval from", f"USD {cfg.EXPENSE_CAP}"),
                    ("Receipt required from", f"USD {cfg.RECEIPT_CAP}"),
                    ("Daily travel allowance", "No receipt required for eligible travel completed on approved company business.")),
        "POL-DOA": (("Approval authority", "Apply the authority matrix and recorded, date-bounded delegations."),),
        "POL-PAY": (("Payment runs", "Tuesday and Thursday"), ("Bank changes", "Confirm through the supplier directory number.")),
        "POL-PROC": (("Control", "Match invoice to an approved order and a separate receiving record."),
                     ("Conflicts", "File an interest before purchase and recuse from selection and acceptance.")),
        "POL-REV": (("Revenue trigger", "Recognize when control transfers under the contract."),
                    ("Year-end", f"Close on 31 December {case.year}.")),
    }
    meta = (("Source", case.company), ("Record reference", path.stem))
    if policy in texts:
        return meta + texts[policy]
    if path.stem == "organisation-manual":
        return meta + (("Site", "SITE-02"), ("Site operations", "Central warehouse and production."),)
    if path.parent.name == "property_title":
        return meta + (("Site", path.stem), ("Recorded proprietor", case.company))
    if path.parent.name == "meeting_minutes":
        return meta + (("Period", str(case.year)), ("Minutes", "Routine operations and control review."),)
    return meta + (("Fiscal year", str(case.year)), ("Schedule activity", "No postings in this case period."))


def write_records(out: Path, case: Case, monthly: dict, schema: dict) -> None:
    """Write every required free record and build an index of the generated files."""
    index = []
    tables = company_tables(case) | trial_balances(case, monthly)
    for relative, (columns, kind) in schema.items():
        if relative == "index.csv":
            continue
        path = out / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        title = path.stem if path.parent.name == "policy" else kind.replace("_", " ").capitalize()
        index.append((relative, kind, path.stem, title))
        if path.suffix == ".csv":
            write_csv(path, (("Record", title), ("Source", case.company)), columns, tables.get(relative, []))
        elif path.suffix == ".html":
            write_html(path, title, record_labels(case, relative))
        else:
            write_pdf(path, title, record_labels(case, relative))
    write_csv(out / "index.csv", (("Record", "General records index"), ("Source", case.company)), schema["index.csv"][0], index)
