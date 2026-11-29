"""Build a private portability fixture from an existing Practice ledger and records export."""

from __future__ import annotations

import argparse
import csv
import gzip
import json
import re
from collections import Counter, defaultdict
from decimal import Decimal
from pathlib import Path

from forensics.case_schema import LEDGER_FIELDS, RECORD_ALIASES
from forensics.records_parser import load_records, read_case_records

JOURNALS = {
    "Accounts Payable": "Input stream 82",
    "Bank": "Bank feed",
    "Cash Disbursements": "Output stream 83",
    "Cash Receipts": "Customer receipts",
    "Expense Claims": "Employee reimbursements",
    "General": "Manual journals",
    "Inventory": "Stock movements",
    "Payroll": "Salary journals",
    "Property": "Asset register",
    "Sales": "Input stream 48",
    "Treasury": "Financing journals",
}
SCALE = Decimal("1.5")
YEAR_SHIFT = 28  # Same month/day calendar and weekdays for the fixture's date range.
PREFIXES = {
    "GJ": "BATCH", "JEL": "POSTLINE", "p": "STAFF", "PAYSLIP": "PAYROLLREF",
    "ACCT": "BANKREF", "REG": "CORPREF", "PO": "ORDERREF", "INV": "BILLREF",
    "POL": "CONTROL", "WIRE": "TRANSFER", "SITE": "FACILITY",
}
PREFIX_PATTERN = re.compile(r"(?<!\w)(" + "|".join(PREFIXES) + r")-(?=[\w]+)")
US_DATE = re.compile(r"(?<![\w/])(\d{1,2})/(\d{1,2})/(\d{4})(?!\d)")
REF_DATE = re.compile(r"(?<![\d/])(\d{4})(?=-[0-9Q])")


def _decimal(value: str) -> Decimal:
    """Read a decimal posting or authority limit."""
    return Decimal(value.replace(",", "").strip() or "0")


def _scale_amount(value: str) -> str:
    """Scale an amount without changing whether it was in whole currency units."""
    amount = _decimal(value)
    scaled = amount * SCALE
    if amount == amount.to_integral_value():
        scaled = scaled.quantize(Decimal("1"))
    elif scaled == scaled.to_integral_value():
        scaled += Decimal("0.01")
    return f"{scaled:.2f}"


def _rename_header(header: str, aliases: dict[str, tuple[str, ...]]) -> str:
    """Select an alternate schema label or change the delimiter and casing."""
    return aliases.get(header, (header,))[0].upper().replace(" ", ".")


def make_variant(source: Path, destination: Path) -> dict[str, int]:
    """Change export layout, company, fiscal year, identifiers and monetary controls."""
    source = source.resolve()
    if destination.resolve().is_relative_to(source):
        raise ValueError("Choose an output directory outside the original case.")
    destination.mkdir(parents=True, exist_ok=False)
    data = load_records(str(source))
    records = read_case_records(source / "records")
    ledger_file = source / "ledger.csv.gz"
    with gzip.open(ledger_file, "rt", newline="", encoding="utf-8") as stream:
        reader = csv.DictReader(stream)
        rows = list(reader)
        headers = list(reversed(reader.fieldnames or []))

    years = Counter(int(row["Posting date"][-4:]) for row in rows if row["Posting date"])
    fiscal_year = years.most_common(1)[0][0]
    company = next(row["Company"] for row in rows if row["Company"])
    company_code = next((row["Company code"] for row in rows if row["Company code"]), "")
    raw_accounts = sorted({row["Account"] for row in rows})
    chart = data["chart_of_accounts"]
    chart_codes = sorted({row["Account"] for row in chart})
    chart_map = {code: f"GLX.{(i + 1) * 37:05d}" for i, code in enumerate(chart_codes)}
    account_map = {}
    for idx, raw in enumerate(raw_accounts):
        label = raw.removeprefix("Source account ")
        code = next((code for code in chart_codes if label == code or label.startswith(code + " ")), None)
        account_map[raw] = chart_map[code] if code else f"GLX.M{idx + 1:03d}"

    def rewrite(value: str) -> str:
        """Rewrite case names, identifier prefixes and dates without changing other numbers."""
        value = value.replace(company, "Orchid Motion Works Ltd.")
        value = PREFIX_PATTERN.sub(lambda match: PREFIXES[match[1]] + "-", value)
        value = REF_DATE.sub(
            lambda match: str(int(match[1]) + YEAR_SHIFT)
            if fiscal_year - 4 <= int(match[1]) <= fiscal_year + 2 else match[1],
            value,
        )
        value = US_DATE.sub(lambda match: f"{int(match[3]) + YEAR_SHIFT:04d}-{int(match[1]):02d}-{int(match[2]):02d}", value)
        return value

    def rewrite_date(value: str) -> str:
        """Convert a ledger posting date to shifted ISO format."""
        if match := US_DATE.fullmatch(value):
            return f"{int(match[3]) + YEAR_SHIFT:04d}-{int(match[1]):02d}-{int(match[2]):02d}"
        return rewrite(value)

    # Learn which postings sit by a case approval boundary, then scale both sides of each entry.
    expense = Decimal(str(data["policies"]["expense_second_approval_limit"]))
    totals: dict[str, Decimal] = defaultdict(Decimal)
    first_by_entry: dict[str, dict[str, str]] = {}
    for row in rows:
        entry = row["Entry number"]
        first_by_entry.setdefault(entry, row)
        totals[entry] += _decimal(row["Debit"])
    adjusted_entries = set()
    ap_references = set()
    for entry, row in first_by_entry.items():
        amount = totals[entry]
        if row["Source"] == "Expense Claims" and expense * Decimal("0.75") <= amount <= expense * Decimal("1.25"):
            adjusted_entries.add(entry)
        if row["Source"] == "Accounts Payable":
            # Scale suppliers' histories uniformly so price trends and authority-bound amounts both survive.
            adjusted_entries.add(entry)
            ap_references.add(row["Memo"])
    for entry, row in first_by_entry.items():
        if row["Source"] == "Cash Disbursements" and row["Memo"].removeprefix("AP pymt - ") in ap_references:
            adjusted_entries.add(entry)

    amounts_by_row: dict[int, dict[str, str]] = {}
    rows_by_entry: dict[str, list[int]] = defaultdict(list)
    for index, row in enumerate(rows):
        if row["Entry number"] in adjusted_entries:
            rows_by_entry[row["Entry number"]].append(index)
    for indexes in rows_by_entry.values():
        for index in indexes:
            amounts_by_row[index] = {
                side: _scale_amount(rows[index][side])
                for side in ("Debit", "Credit") if rows[index][side]
            }
        target = sum(_decimal(rows[i]["Debit"]) - _decimal(rows[i]["Credit"]) for i in indexes) * SCALE
        updated = sum(
            _decimal(amounts_by_row[i].get("Debit", "")) - _decimal(amounts_by_row[i].get("Credit", ""))
            for i in indexes
        )
        difference = target.quantize(Decimal("0.01")) - updated
        if difference:
            side = "Debit" if difference > 0 else "Credit"
            index = max(indexes, key=lambda i: _decimal(amounts_by_row[i].get(side, "")))
            amount = _decimal(amounts_by_row[index].get(side, "")) + abs(difference)
            amounts_by_row[index][side] = f"{amount:.2f}"

    entries = {}
    ledger_out = destination / "ledger.csv.gz"
    ledger_headers = {header: _rename_header(header, LEDGER_FIELDS) for header in headers}
    with gzip.open(ledger_out, "wt", newline="", encoding="utf-8") as stream:
        writer = csv.writer(stream)
        writer.writerow(["Report", "Ledger postings export"])
        writer.writerow([])
        writer.writerow([ledger_headers[header] for header in headers])
        for index, row in enumerate(rows):
            old_entry = row["Entry number"]
            result = {key: rewrite(value) if key in {
                "Entry number", "Line ID", "Parent line ID", "Document number", "Memo", "Preparer ID", "Approver ID",
            } else value for key, value in row.items()}
            result["Account"] = account_map[row["Account"]]
            result["Source"] = JOURNALS.get(row["Source"], f"Book {row['Source']}")
            result["Company"] = rewrite(row["Company"])
            result["Posting date"] = rewrite_date(row["Posting date"])
            if company_code and row["Company code"] == company_code:
                result["Company code"] = "ORCH"
            result.update(amounts_by_row.get(index, {}))
            writer.writerow([result[key] for key in headers])
            entries[result["Entry number"]] = old_entry

    output_records = destination / "records"
    output_records.mkdir()
    index_rows = []
    index_by_path = {row["path"]: row for row in records["index"]}
    for idx, (rel, kind) in enumerate(records["kinds"].items(), start=1):
        if kind == "index":
            continue
        old = Path(rel)
        stem = rewrite(old.stem)
        suffix = ".csv" if rel in records["tables"] else ".txt"
        new_rel = f"exports/batch-{idx:03d}/{stem}{suffix}"
        new = output_records / new_rel
        new.parent.mkdir(parents=True, exist_ok=True)
        index = index_by_path.get(rel, {})
        index_rows.append((new_rel, kind, rewrite(index.get("subject ids", "")), rewrite(index.get("title", ""))))
        if rel in records["tables"]:
            table = records["tables"][rel]
            fields = list(reversed(list(table[0]))) if table else []
            with new.open("w", newline="", encoding="utf-8") as stream:
                writer = csv.writer(stream)
                if idx % 2:
                    writer.writerows((key, rewrite(value)) for key, value in records["metadata"][rel].items())
                writer.writerow([_rename_header(field, RECORD_ALIASES) for field in fields])
                for row in table:
                    values = {key: rewrite(value) for key, value in row.items()}
                    if "Account" in values:
                        values["Account"] = chart_map.get(row["Account"], account_map.get(row["Account"], values["Account"]))
                    if kind == "authority_matrix" and re.fullmatch(r"(?:(?:USD|EUR|GBP|[$€£])\s*)?[0-9,.]+", row.get("Approval limit", "")):
                        values["Approval limit"] = _scale_amount(re.sub(r"(?i)USD|EUR|GBP|[$€£]", "", row["Approval limit"]))
                    writer.writerow([values.get(field, "") for field in fields])
        else:
            text = rewrite(records["documents"][rel]["text"])
            if kind == "policy":
                def replace_limit(match: re.Match[str]) -> str:
                    """Scale numeric expense control fields in a policy export."""
                    return match[1] + _scale_amount(match[2])
                text = re.sub(
                    r"((?:Second approval from|Receipt required from)\s*(?:USD\s*)?)([0-9][0-9,]*(?:\.[0-9]+)?)",
                    replace_limit, text, flags=re.I,
                )
            new.write_text(text, encoding="utf-8")
    with (output_records / "index.csv").open("w", newline="", encoding="utf-8") as stream:
        writer = csv.writer(stream)
        writer.writerow(["File location", "Record type", "Subjects", "Record title"])
        writer.writerows(index_rows)

    summary = {
        "ledger_rows": len(rows), "accounts_renamed": len(account_map), "entry_ids_renamed": len(entries),
        "amount_adjusted_entries": len(adjusted_entries), "record_files_moved": len(index_rows),
        "fiscal_year": fiscal_year + YEAR_SHIFT,
    }
    (destination / "variant-map.json").write_text(json.dumps({
        "summary": summary, "entries": entries, "accounts": account_map, "journals": JOURNALS,
    }), encoding="utf-8")
    return summary


def main() -> None:
    """Create the hostile export outside version-controlled case inputs."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    print(json.dumps(make_variant(args.source, args.destination), indent=2))


if __name__ == "__main__":
    main()
