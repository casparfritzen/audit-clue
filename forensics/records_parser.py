"""Parser for Cortea metadata-prefixed CSVs and HTML/PDF corporate records."""

from __future__ import annotations

import csv
import io
import re
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

import pypdf

from forensics.case_ids import find_references, learn_identifier_pattern, split_person_reference
from forensics.case_policy import parse_case_policies, parse_supplier_payment_terms
from forensics.case_schema import DOCUMENT_KINDS, RECORD_ALIASES, RECORD_FIELDS, resolve_headers, resolve_record_kind
from forensics.config import WORKTREE_PRACTICE_FALLBACK_DIR

RAW_DATA_DIR = Path(__file__).resolve().parent.parent / "raw_data"

_RECORDS_CACHE: dict[str, dict[str, Any]] = {}
_ENTITY_SUFFIX_RE = re.compile(
    r"\b([A-Z][A-Za-z0-9&'.-]*(?:\s+[A-Z][A-Za-z0-9&'.-]*){0,5}\s+"
    r"(?:Inc|LLC|Ltd|Corp|LLP|Co|Agency|Planning|Holdings|Capital|Estates|Properties|Bank|Insurance|Group))\b"
)
_OWNS_ENTITY_RE = re.compile(
    r"(?:owns|employed at|partner at|director of|manages)\s+([A-Z][A-Za-z0-9&'.\-\s]{2,60}?)(?:,|\.|;|$)"
)


class _HTMLTextExtractor(HTMLParser):
    """Minimal stdlib HTML-to-text extractor that ignores styles and scripts."""

    def __init__(self) -> None:
        super().__init__()
        self._parts: list[str] = []
        self._skip = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in ("style", "script"):
            self._skip = True
        elif tag in ("p", "div", "tr", "li", "h1", "h2", "h3", "h4", "h5", "br", "section"):
            self._parts.append("\n")
        elif tag in ("td", "th"):
            self._parts.append(" | ")

    def handle_endtag(self, tag: str) -> None:
        if tag in ("style", "script"):
            self._skip = False

    def handle_data(self, data: str) -> None:
        if not self._skip:
            text = data.strip()
            if text:
                self._parts.append(text + " ")

    def get_text(self) -> str:
        raw = "".join(self._parts)
        lines = [re.sub(r"\s+", " ", line).strip() for line in raw.splitlines()]
        return "\n".join(line for line in lines if line and line != "|")


def parse_metadata_csv(
    path: Path, fields: tuple[str, ...] = (),
) -> tuple[dict[str, str], list[dict[str, str]]]:
    """Read plain or metadata-prefixed CSV and canonicalize recognized headers."""
    text = path.read_text(encoding="utf-8-sig", errors="replace")
    rows = list(csv.reader(io.StringIO(text)))
    first = next((i for i, row in enumerate(rows) if any(cell.strip() for cell in row)), len(rows))
    aliases = {field: RECORD_ALIASES.get(field, ()) for field in fields}
    header = next((
        i for i in range(first, min(len(rows), first + 32))
        if fields and len(resolve_headers(rows[i], aliases)) >= min(2, len(fields))
    ), first)
    if header == first and rows[first:first + 1] and rows[first][0].strip().casefold() == "record":
        header = next((i + 1 for i in range(first, len(rows)) if not any(rows[i])), first)
    metadata = {row[0].strip(): row[1].strip() for row in rows[:header] if len(row) >= 2 and row[0].strip()}
    while header < len(rows) and not any(rows[header]):
        header += 1
    if header == len(rows):
        return metadata, []
    headers = [field.strip() for field in rows[header]]
    canonical = {raw: field for field, raw in resolve_headers(headers, aliases).items()}
    names = [canonical.get(raw, raw) for raw in headers]
    return metadata, [
        {name: value.strip() for name, value in zip(names, row) if name}
        for row in rows[header + 1:] if any(cell.strip() for cell in row)
    ]


def read_case_records(records_dir: Path) -> dict[str, Any]:
    """Discover record exports and return canonical rows plus input provenance."""
    _, index = parse_metadata_csv(records_dir / "index.csv", RECORD_FIELDS["index"]) if (
        records_dir / "index.csv"
    ).is_file() else ({}, [])
    index_by_path = {row.get("path"): row for row in index}
    tables, metadata, documents, kinds = {}, {}, {}, {}
    by_kind: dict[str, list[str]] = {}
    for path in sorted(records_dir.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(records_dir).as_posix()
        entry = index_by_path.get(rel, {})
        kind = resolve_record_kind(rel, entry, {})
        suffix = path.suffix.lower()
        if suffix == ".csv":
            meta, rows = parse_metadata_csv(path, RECORD_FIELDS.get(kind, ()))
            if not kind:
                kind = resolve_record_kind(rel, entry, meta)
                if kind:
                    meta, rows = parse_metadata_csv(path, RECORD_FIELDS.get(kind, ()))
            metadata[rel], tables[rel] = meta, rows
        elif suffix in {".html", ".htm", ".pdf", ".txt"}:
            text = extract_document_text(path)
            # Company policy and manual PDFs can be identified by the indexed title.
            if not kind and ("policy" in path.stem.casefold() or "policy" in entry.get("title", "").casefold()):
                kind = "policy"
            documents[rel] = {"path": rel, "kind": kind, "ext": suffix[1:], "text": text, "char_count": len(text)}
        else:
            continue
        kinds[rel] = kind
        if kind:
            by_kind.setdefault(kind, []).append(rel)
    return {
        "index": index, "tables": tables, "metadata": metadata, "documents": documents,
        "kinds": kinds, "by_kind": by_kind,
        "missing": sorted((set(RECORD_FIELDS) | set(DOCUMENT_KINDS)) - set(by_kind)),
        "missing_indexed_files": sorted(str(path) for path in index_by_path if path and path not in kinds),
    }


def extract_document_text(path: Path) -> str:
    """Extract readable plain text from an HTML or PDF record document."""
    suffix = path.suffix.lower()
    if suffix in (".html", ".htm"):
        extractor = _HTMLTextExtractor()
        extractor.feed(path.read_text(encoding="utf-8", errors="replace"))
        return extractor.get_text()
    if suffix == ".pdf":
        try:
            reader = pypdf.PdfReader(str(path))
            pages = [page.extract_text() or "" for page in reader.pages]
            return "\n".join(line.strip() for page in pages for line in page.splitlines() if line.strip())
        except Exception:
            return ""
    return path.read_text(encoding="utf-8", errors="replace")


def _parse_money(raw: str) -> float | None:
    cleaned = re.sub(r"(?i)USD|EUR|GBP|CAD|AUD|[$€£,]", "", raw).strip()
    if not cleaned or cleaned.lower() in ("unlimited", "-", "none", "n/a"):
        return None
    try:
        return float(cleaned)
    except ValueError:
        return None


def _extract_entities_from_disclosure(row: dict[str, str]) -> list[str]:
    entities: list[str] = []
    sup = row.get("Supplier", "").strip()
    if sup and sup != "-":
        entities.append(sup)

    nature = row.get("Nature", "")
    for match in _OWNS_ENTITY_RE.finditer(nature):
        cand = match.group(1).strip(" .,:;")
        if cand and cand.lower() not in ("a customer", "a supplier", "the company"):
            entities.append(cand)
    for match in _ENTITY_SUFFIX_RE.finditer(nature):
        cand = match.group(1).strip(" .,:;")
        if cand and cand not in entities:
            entities.append(cand)

    deduped: list[str] = []
    seen: set[str] = set()
    for ent in entities:
        key = ent.lower()
        if key not in seen:
            seen.add(key)
            deduped.append(ent)
    return deduped


def observed_site_ids(documents: dict[str, dict[str, Any]], item_rows: list[dict[str, str]]) -> set[str]:
    """Collect site keys from property titles and explicit item stocking locations."""
    candidates = {
        part.strip().upper()
        for row in item_rows for part in re.split(r"[;,|]", row.get("Stocked at", ""))
        if part.strip()
    }
    candidates.update(Path(path).stem.upper() for path, doc in documents.items() if doc["kind"] == "property_title")
    return {value for value in candidates if re.fullmatch(r"[A-Z][\w.-]*[0-9][\w.-]*", value, re.I)}


def _parse_site_headcounts(
    documents: dict[str, dict[str, Any]], pattern: re.Pattern[str] | None,
) -> dict[str, int]:
    """Find mean headcount in organisation manual sections keyed by known site formats."""
    headcounts: dict[str, int] = {}
    if pattern is None:
        return headcounts
    for doc in documents.values():
        if doc["kind"] != "organisation_manual":
            continue
        text = doc["text"]
        for site in pattern.finditer(text):
            count = re.search(r"\n(\d+)\s+(?:[A-Z]|-)", text[site.end():site.end() + 160])
            if count:
                headcounts[site[0].upper()] = int(count[1])
    return headcounts


def _parse_covenants(documents: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    certs: list[dict[str, Any]] = []
    for rel_path, doc in sorted(documents.items()):
        if doc["kind"] != "covenant_certificate":
            continue
        text = doc["text"]
        fac = re.search(r"Facility\s*\|?\s*([A-Z0-9-]+)", text)
        qtr = re.search(r"Quarter\s*\|?\s*([0-9]{4}-Q[1-4])", text)
        lev = re.search(r"Leverage\s*\|?\s*at most\s*[0-9.]+\s*\|?\s*([0-9.]+)", text, re.IGNORECASE)
        ic = re.search(r"Interest cover\s*\|?\s*at least\s*[0-9.]+\s*\|?\s*([0-9.]+)", text, re.IGNORECASE)
        comp = re.search(r"Covenants complied with\s*\|?\s*(Yes|No)", text, re.IGNORECASE)
        certs.append(
            {
                "path": rel_path,
                "facility": fac.group(1) if fac else "",
                "quarter": qtr.group(1) if qtr else "",
                "leverage_reported": float(lev.group(1)) if lev else None,
                "interest_cover_reported": float(ic.group(1)) if ic else None,
                "complied": (comp.group(1).lower() == "yes") if comp else None,
            }
        )
    return certs


def _extract_non_supplier_payees(
    documents: dict[str, dict[str, Any]],
    tax_filings: list[dict[str, str]],
    company_name: str,
) -> list[str]:
    """Identify counterparties in independent records, excluding the audited company."""
    company = company_name.casefold().rstrip("., ")
    payees: set[str] = set()
    for row in tax_filings:
        for key in ("Tax authority", "Authority", "Payee", "Recipient", "Agency"):
            val = row.get(key, "").strip()
            if val:
                payees.add(val)

    for rel_path, doc in documents.items():
        prefix = doc["kind"]
        if prefix not in (
            "insurance_policy",
            "lease_agreement",
            "loan_agreement",
            "property_purchase_file",
        ):
            continue
        for line in doc["text"].splitlines():
            clean = line.strip(" |:")
            if not clean or (company and company in clean.casefold()) or "synthetic challenge" in clean.casefold():
                continue
            for m in _ENTITY_SUFFIX_RE.finditer(clean):
                cand = m.group(1).strip()
                if cand.casefold().rstrip("., ") != company:
                    payees.add(cand)
            if prefix in ("lease_agreement", "loan_agreement", "insurance_policy", "property_purchase_file"):
                if re.match(r"^[A-Z][A-Za-z0-9\s&'.-]+(?:LLC|Inc|Ltd|Corp|LLP|Co)$", clean):
                    if clean.casefold().rstrip("., ") != company:
                        payees.add(clean)
    return sorted(payees)


def extract_documented_entries(
    documents: dict[str, dict[str, Any]],
    loan_statements: dict[str, list[dict[str, str]]],
    rent_schedules: dict[str, list[dict[str, str]]],
    tax_filings: list[dict[str, str]],
    known_entries: dict[str, float],
) -> list[str]:
    """Extract references from corporate records using the case ledger entry keys."""
    entries: set[str] = set()
    for rel_path, doc in documents.items():
        prefix = doc["kind"]
        if prefix in ("capital_event", "property_purchase_file", "board_resolution", "loan_agreement", "lease_agreement"):
            entries.update(find_references(doc["text"], known_entries))
    for rows in loan_statements.values():
        for r in rows:
            entries.update(find_references(" ".join(r.values()), known_entries))
    for rows in rent_schedules.values():
        for r in rows:
            entries.update(find_references(" ".join(r.values()), known_entries))
    for r in tax_filings:
        entries.update(find_references(" ".join(r.values()), known_entries))
    return sorted(entries)


def load_records(dataset: str = "practice", force_reload: bool = False) -> dict[str, Any]:
    """Load and parse all CSV and HTML/PDF records under raw_data/{dataset}/records/."""
    if not force_reload and dataset in _RECORDS_CACHE:
        return _RECORDS_CACHE[dataset]

    records_dir = RAW_DATA_DIR / dataset / "records"
    if not records_dir.is_dir() and dataset == "practice":
        records_dir = WORKTREE_PRACTICE_FALLBACK_DIR / "records"
    discovered = read_case_records(records_dir)
    csv_tables = discovered["tables"]
    csv_metadata = discovered["metadata"]
    documents = discovered["documents"]
    index_rows = discovered["index"]

    def rows_for(kind: str) -> list[dict[str, str]]:
        """Select the preferred populated table for a single-table record kind."""
        paths = discovered["by_kind"].get(kind, ())
        return next((csv_tables[p] for p in sorted(paths, key=lambda p: (not p.startswith("company/"), p))
                     if csv_tables.get(p)), [])

    staff = rows_for("staff_directory")
    suppliers = rows_for("supplier_list")
    customers = rows_for("customer_list")
    raw_auth = rows_for("authority_matrix")
    authority_matrix: list[dict[str, Any]] = []
    for row in raw_auth:
        limit_str = row.get("Approval limit", "").strip()
        is_unlimited = limit_str.lower() == "unlimited"
        authority_matrix.append(
            {
                **row,
                "limit_amount": None if is_unlimited else (_parse_money(limit_str) or 0.0),
                "is_unlimited": is_unlimited,
            }
        )

    access_rights = rows_for("access_rights")

    disclosures: list[dict[str, Any]] = []
    for row in rows_for("disclosures"):
        emp_name, person_id = split_person_reference(row.get("Employee", ""))
        disclosures.append(
            {
                **row,
                "employee_name": emp_name,
                "person_id": person_id,
                "mentioned_entities": _extract_entities_from_disclosure(row),
            }
        )

    delegations: list[dict[str, Any]] = []
    for row in rows_for("delegations"):
        from_name, from_id = split_person_reference(row.get("From", ""))
        to_name, to_id = split_person_reference(row.get("To", ""))
        delegations.append(
            {
                **row,
                "from_name": from_name,
                "from_id": from_id,
                "to_name": to_name,
                "to_id": to_id,
                "valid_from": row.get("Valid from", "").strip(),
                "valid_to": row.get("Valid to", "").strip(),
                "scope": row.get("Scope", "").strip(),
            }
        )

    item_master = rows_for("item_master")
    opening_items = rows_for("opening_items")
    tax_filings = rows_for("tax_filings")
    share_register = rows_for("share_register")
    chart_of_accounts = rows_for("chart_of_accounts")

    trial_balances: dict[str, list[dict[str, str]]] = {}
    loan_statements: dict[str, list[dict[str, str]]] = {}
    rent_schedules: dict[str, list[dict[str, str]]] = {}
    for rel_path, rows in csv_tables.items():
        stem = Path(rel_path).stem
        if discovered["kinds"].get(rel_path) == "trial_balance":
            trial_balances[stem] = rows
        elif discovered["kinds"].get(rel_path) == "loan_statement":
            loan_statements[stem] = rows
        elif discovered["kinds"].get(rel_path) == "rent_schedule":
            rent_schedules[stem] = rows

    policies = parse_case_policies(documents)
    contract_rows = [
        row for path in discovered["by_kind"].get("supplier_contract", ())
        for row in csv_tables.get(path, ())
    ]
    supplier_terms, term_conflicts = parse_supplier_payment_terms(suppliers, contract_rows, documents)
    if supplier_terms or term_conflicts:
        policies["supplier_payment_terms_days"] = supplier_terms
        policies["supplier_payment_terms_conflicts"] = term_conflicts
    site_ids = observed_site_ids(documents, item_master)
    site_headcounts = _parse_site_headcounts(documents, learn_identifier_pattern(site_ids))
    covenants = _parse_covenants(documents)
    company_name = next((meta["Source"] for meta in csv_metadata.values() if meta.get("Source")), "")
    known_non_supplier_payees = _extract_non_supplier_payees(documents, tax_filings, company_name)

    bundle: dict[str, Any] = {
        "dataset": dataset,
        "records_dir": str(records_dir),
        "index": index_rows,
        "staff": staff,
        "suppliers": suppliers,
        "customers": customers,
        "authority_matrix": authority_matrix,
        "access_rights": access_rights,
        "disclosures": disclosures,
        "delegations": delegations,
        "item_master": item_master,
        "opening_items": opening_items,
        "tax_filings": tax_filings,
        "share_register": share_register,
        "chart_of_accounts": chart_of_accounts,
        "trial_balances": trial_balances,
        "loan_statements": loan_statements,
        "rent_schedules": rent_schedules,
        "documents": documents,
        "policies": policies,
        "site_headcounts": site_headcounts,
        "site_ids": sorted(site_ids),
        "covenants": covenants,
        "known_non_supplier_payees": known_non_supplier_payees,
        "company_name": company_name,
        "csv_metadata": csv_metadata,
        "record_profile": {
            "found": discovered["kinds"], "missing": discovered["missing"],
            "missing_indexed_files": discovered["missing_indexed_files"],
        },
        "summary": {
            "csv_files": len(csv_tables),
            "document_files": len(documents),
            "staff_count": len(staff),
            "suppliers_count": len(suppliers),
            "customers_count": len(customers),
            "disclosures_count": len(disclosures),
            "delegations_count": len(delegations),
            "item_master_count": len(item_master),
            "trial_balance_periods": sorted(trial_balances.keys()),
        },
    }
    _RECORDS_CACHE[dataset] = bundle
    return bundle
