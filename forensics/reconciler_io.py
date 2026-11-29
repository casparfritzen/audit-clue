"""Dataset loader, record parsers, and lead-shape helpers for zero-PBC records reconcilers.

Overview:
    Provides dataset-agnostic loading of any Cortea audit dataset directory (general ledger
    CSV/CSV.GZ plus ``records/`` index, CSV tables, HTML, and PDF corporate records) without
    mutating ``records_parser.py`` or ``sql_engine.py``. Never hardcodes Practice file names,
    company names, or fiscal years.

Use cases:
    - Building a cached read-only DuckDB connection and parsed records bundle for any dataset
      directory (Practice, Final, 10x synthetic scale replica, or unit-test fixture).
    - Normalizing dates, monetary amounts, person references, and entity names across records.
    - Constructing suspect lead and auto-clear dicts matching ``forensics/detectors.py``.
"""

from __future__ import annotations

import datetime as dt
import math
import re
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import duckdb

from forensics.config import (
    DEFAULT_RAW_DATA_DIR,
    RECONCILER_MAX_DIAGNOSTIC_ENTRIES,
    WORKTREE_PRACTICE_FALLBACK_DIR,
)
from forensics.case_ids import learn_identifier_pattern, split_person_reference
from forensics.ledger_roles import resolve_ledger_roles
from forensics.records_parser import observed_site_ids, read_case_records

_CONTEXT_CACHE: dict[tuple[str, float], "ReconcilerContext"] = {}
_CACHE_LOCK = threading.RLock()

_PARTY_ID_SUFFIX_RE = re.compile(r"\s*\([A-Za-z0-9_-]+-[A-Za-z0-9_-]+\)\s*$", re.I)
_YYYY_MM_RE = re.compile(r"\b(20\d{2}-(?:0[1-9]|1[0-2]))\b")
_WIRE_PAYEE_RE = re.compile(
    r"^Wire payment\s*-\s*(.+?)(?:\s+(?:settlement of account|settlement instalment|per agreement|"
    r"monthly retainer|membership dues|service fee|relocation allowance|payroll withholdings|"
    r"sales tax|property tax|rent|premium|settlement|retainer|instalment|deposit|advance|refund|"
    r"reimbursement|distribution|dividend|purchase of)\b|$)",
    flags=re.IGNORECASE,
)


def resolve_dataset_dir(dataset_dir: str | Path) -> Path:
    """Resolve a dataset directory from an explicit path or a name under ``raw_data/``."""
    raw = Path(dataset_dir)
    if raw.exists() and raw.is_dir():
        return raw.resolve()
    candidate = DEFAULT_RAW_DATA_DIR / str(dataset_dir)
    if candidate.exists() and candidate.is_dir():
        return candidate.resolve()
    if str(dataset_dir) == "practice" and WORKTREE_PRACTICE_FALLBACK_DIR.is_dir():
        return WORKTREE_PRACTICE_FALLBACK_DIR.resolve()
    raise FileNotFoundError(f"Dataset directory not found: {dataset_dir}")


def find_ledger_file(dataset_path: Path) -> Path:
    """Locate ``ledger.csv.gz`` or ``ledger.csv`` inside a dataset directory."""
    for name in ("ledger.csv.gz", "ledger.csv"):
        cand = dataset_path / name
        if cand.exists():
            return cand
    raise FileNotFoundError(f"No ledger.csv.gz or ledger.csv found in {dataset_path}")


def norm_text(value: str | None) -> str:
    """Normalize text to lowercase single-spaced form for deterministic comparisons."""
    if not value:
        return ""
    return " ".join(str(value).strip().lower().split())


def strip_party_id(raw: str | None) -> str:
    """Remove trailing ``(customer-...)`` / ``(supplier-...)`` suffixes from a party string."""
    if not raw:
        return ""
    return _PARTY_ID_SUFFIX_RE.sub("", raw).strip()


def parse_person_ref(raw: str | None) -> tuple[str, str | None]:
    """Parse a person field with an optional parenthesized reference."""
    return split_person_reference(raw)


def parse_money(raw: Any) -> float | None:
    """Parse a currency/numeric string into float, returning None if empty or non-numeric."""
    if raw is None:
        return None
    if isinstance(raw, (int, float)):
        return float(raw)
    cleaned = str(raw).replace(",", "").replace("$", "").replace("USD", "").replace("EUR", "").strip()
    if not cleaned or cleaned.lower() in ("unlimited", "-", "none", "n/a", "null"):
        return None
    try:
        return float(cleaned)
    except ValueError:
        return None


def parse_date(raw: Any) -> dt.date | None:
    """Parse common ISO, US, and prose date formats into ``datetime.date``."""
    if raw is None:
        return None
    if isinstance(raw, dt.datetime):
        return raw.date()
    if isinstance(raw, dt.date):
        return raw
    text = str(raw).strip()
    if not text or text in ("-", "None", "none", "N/A", "None recorded"):
        return None
    # Strip trailing time/zone if ISO
    iso_head = text[:10]
    for fmt in ("%Y-%m-%d", "%m/%d/%Y", "%d/%m/%Y"):
        try:
            return dt.datetime.strptime(iso_head, fmt).date()
        except ValueError:
            pass
    for fmt in ("%B %d, %Y", "%b %d, %Y", "%d %B %Y", "%d %b %Y"):
        try:
            return dt.datetime.strptime(text, fmt).date()
        except ValueError:
            pass
    # Fallback regex inside longer string
    m_iso = re.search(r"\b(\d{4}-\d{2}-\d{2})\b", text)
    if m_iso:
        try:
            return dt.date.fromisoformat(m_iso.group(1))
        except ValueError:
            pass
    return None


def extract_wire_payee(memo: str | None) -> str:
    """Extract the counterparty name from a ``'Wire payment - <Payee> ...'`` ledger memo."""
    if not memo:
        return ""
    m = _WIRE_PAYEE_RE.match(memo.strip())
    if m:
        return m.group(1).strip(" -,:;")
    return ""


def extract_site_id(text: str | None, site_pattern: re.Pattern[str] | None) -> str | None:
    """Extract a site reference matching the format observed in the case's records."""
    match = site_pattern.search(text) if text and site_pattern else None
    return match[0].upper() if match else None


def extract_period_ym(text: str | None) -> str | None:
    """Extract a ``YYYY-MM`` period token from text."""
    if not text:
        return None
    m = _YYYY_MM_RE.search(text)
    return m.group(1) if m else None


def first_nonempty(row: dict[str, str], keys: tuple[str, ...]) -> str:
    """Return the first non-empty value in ``row`` matching any key (case-insensitive)."""
    for key in keys:
        if key in row and str(row[key]).strip():
            return str(row[key]).strip()
    lower_map = {k.lower().strip(): v for k, v in row.items()}
    for key in keys:
        val = lower_map.get(key.lower())
        if val is not None and str(val).strip():
            return str(val).strip()
    return ""


def parse_org_manual_text(text: str, site_pattern: re.Pattern[str] | None = None) -> dict[str, Any]:
    """Extract company name, snapshot date, total headcount, department counts, and site counts."""
    info: dict[str, Any] = {
        "company_name": "",
        "as_of_date": None,
        "total_headcount": None,
        "departments": {},
        "sites": {},
    }
    if not text:
        return info

    m_legal = re.search(r"Legal name\s*\|?\s*([^\n]+)", text, re.I)
    if m_legal:
        info["company_name"] = m_legal.group(1).strip(" |")

    m_asof = re.search(r"As at\s+([^\n]+)", text, re.I)
    if m_asof:
        info["as_of_date"] = parse_date(m_asof.group(1).strip())

    m_total = re.search(r"^\s*Headcount\s+(\d+)\s*$", text, re.I | re.M)
    if m_total:
        info["total_headcount"] = int(m_total.group(1))

    # Parse DEPARTMENTS section
    dept_match = re.search(r"\bDEPARTMENTS\b([\s\S]*?)(?:\bSITES\b|$)", text, re.I)
    if dept_match:
        block = dept_match.group(1)
        for line in block.splitlines():
            clean = line.strip()
            if not clean or clean.upper().startswith("DEPARTMENT"):
                continue
            if "Synthetic challenge record" in clean or "Organisation manual" in clean:
                continue
            # Formats: "Production 149 Callum E. Northwood, Department manager"
            # or pipe-delimited HTML: "| Production | 149 | Callum..."
            clean_nopipe = re.sub(r"\s*\|\s*", " ", clean).strip()
            m_row = re.match(r"^([A-Za-z][A-Za-z0-9 &/\-]{1,50}?)\s+(\d{1,6})(?:\s+(.+))?$", clean_nopipe)
            if m_row:
                dept_name = m_row.group(1).strip()
                if dept_name.lower() not in ("page", "level", "headcount"):
                    info["departments"][dept_name] = int(m_row.group(2))

    # Parse SITES section
    sites_match = re.search(r"\bSITES\b([\s\S]*)$", text, re.I)
    if sites_match and site_pattern:
        sblock = sites_match.group(1)
        site_matches = list(site_pattern.finditer(sblock))
        for idx, site in enumerate(site_matches):
            sid = site[0].upper()
            next_start = site_matches[idx + 1].start() if idx + 1 < len(site_matches) else len(sblock)
            tail = sblock[site.end():min(site.end() + 180, next_start)]
            m_hc = re.search(r"(?:^|\n|\|\s*)(\d{1,6})(?:\s+(?:[A-Z]|-)|\s*\||\s*$)", tail)
            if m_hc:
                info["sites"][sid] = int(m_hc.group(1))

    return info


def parse_kv_doc_fields(text: str) -> dict[str, str]:
    """Extract label/value pairs from Cortea HTML/PDF documents (supports pipe tables & plain lines)."""
    fields: dict[str, str] = {}
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    idx = 0
    while idx < len(lines):
        ln = lines[idx]
        # Pattern 1: "| Key |" followed by value on next line
        m_pipe_only = re.match(r"^\|\s*([^|]+?)\s*\|$", ln)
        if m_pipe_only and idx + 1 < len(lines):
            key = m_pipe_only.group(1).strip()
            val = lines[idx + 1].strip(" |")
            if key and val and not val.startswith("|"):
                fields.setdefault(key.lower(), val)
                idx += 2
                continue
        # Pattern 2: "| Key | Value |" on one line
        if "|" in ln:
            parts = [p.strip() for p in ln.split("|") if p.strip()]
            if len(parts) == 2:
                fields.setdefault(parts[0].lower(), parts[1])
                idx += 1
                continue
        # Pattern 3: Plain PDF line "Key Value" for known multi-word labels
        for label in (
            "Signed on",
            "Term starts",
            "Term ends",
            "Monthly rent",
            "Premises",
            "Note",
            "Cover starts",
            "Cover ends",
            "Annual premium",
            "Insured site",
            "Facility type",
            "Facility limit",
            "Interest rate",
            "Maturity",
            "Registered owner",
            "Acquired on",
            "Land cost",
            "Building cost",
            "Status",
            "Of which land",
            "Of which building",
            "Closing costs",
            "Settlement journal",
            "Settlement date",
            "Price",
            "Seller",
            "Grantor",
            "Grantee",
            "Parcel",
            "Property",
            "Declared by journal",
            "Paid by journal",
            "Board resolution",
            "Amount",
        ):
            if ln.lower().startswith(label.lower() + " "):
                val = ln[len(label) :].strip(" :|")
                if val:
                    fields.setdefault(label.lower(), val)
                break
        idx += 1
    return fields


def parse_insurance_instalments(text: str) -> list[dict[str, Any]]:
    """Parse ``Period | Amount | Journal entry`` instalment rows from an insurance policy text."""
    rows: list[dict[str, Any]] = []
    for ln in text.splitlines():
        clean = re.sub(r"\s*\|\s*", " ", ln).strip()
        m = re.match(r"^(20\d{2}-\d{2})\s+([0-9][0-9,]*(?:\.[0-9]+)?)\s+([A-Z]{2,4}-\d{4}-\d+)\b", clean)
        if m:
            amt = parse_money(m.group(2))
            if amt is not None:
                rows.append(
                    {
                        "period": m.group(1),
                        "amount": amt,
                        "journal_entry": m.group(3),
                    }
                )
    return rows


def parse_property_transfers(text: str) -> list[dict[str, str]]:
    """Parse ``Recorded on | Deed | From | To`` rows from a property title document."""
    transfers: list[dict[str, str]] = []
    in_section = False
    for ln in text.splitlines():
        if "transfers recorded in the period" in ln.lower():
            in_section = True
            continue
        if not in_section:
            continue
        if "county land registry" in ln.lower() or "synthetic challenge record" in ln.lower():
            break
        parts = [p.strip() for p in ln.split("|") if p.strip()]
        if len(parts) >= 4:
            if parts[0].lower() in ("recorded on", "none recorded", "-"):
                continue
            transfers.append(
                {
                    "recorded_on": parts[0],
                    "deed": parts[1],
                    "from": parts[2],
                    "to": parts[3],
                }
            )
        else:
            m = re.match(
                r"^([A-Za-z0-9,\-\s]+?)\s+(DEED-[A-Za-z0-9-]+)\s+(.+?)\s{2,}(.+)$",
                ln.strip(),
            )
            if m:
                transfers.append(
                    {
                        "recorded_on": m.group(1).strip(),
                        "deed": m.group(2).strip(),
                        "from": m.group(3).strip(),
                        "to": m.group(4).strip(),
                    }
                )
    return transfers


@dataclass
class ReconcilerContext:
    """Loaded ledger connection and parsed corporate records for a single dataset directory."""

    dataset_dir: Path
    ledger_path: Path
    records_dir: Path | None
    con: duckdb.DuckDBPyConnection
    company_name: str
    min_date: dt.date | None
    max_date: dt.date | None
    ledger_rows: int
    unique_entries: int
    entry_amounts: dict[str, float]
    index_rows: list[dict[str, str]]
    csv_tables: dict[str, list[dict[str, str]]]
    csv_metadata: dict[str, dict[str, str]]
    documents: dict[str, dict[str, Any]]
    staff: list[dict[str, str]] = field(default_factory=list)
    staff_by_pid: dict[str, dict[str, str]] = field(default_factory=dict)
    staff_by_empno: dict[str, dict[str, str]] = field(default_factory=dict)
    staff_by_name: dict[str, dict[str, str]] = field(default_factory=dict)
    record_kinds: dict[str, str] = field(default_factory=dict)
    site_pattern: re.Pattern[str] | None = None
    roles: dict[str, dict[str, list[str]]] = field(default_factory=dict)
    suppliers_norm: set[str] = field(default_factory=set)
    customers_norm: set[str] = field(default_factory=set)
    ap_clerk_pids: set[str] = field(default_factory=set)

    def csv_by_kind_or_prefix(self, kind: str, prefixes: tuple[str, ...]) -> list[tuple[str, dict[str, str], list[dict[str, str]]]]:
        """Return ``(rel_path, metadata, rows)`` matching an ``index.csv`` kind or path prefix."""
        matched_paths: list[str] = []
        seen: set[str] = set()
        for row in self.index_rows:
            p = row.get("path", "").strip()
            k = row.get("kind", "").strip().lower()
            if p and k == kind.lower() and p in self.csv_tables and p not in seen:
                matched_paths.append(p)
                seen.add(p)
        for p in sorted(self.csv_tables.keys()):
            if p in seen:
                continue
            if self.record_kinds.get(p) == kind or any(p.startswith(pref) or p == pref for pref in prefixes):
                matched_paths.append(p)
                seen.add(p)
        return [(p, self.csv_metadata.get(p, {}), self.csv_tables[p]) for p in matched_paths]

    def docs_by_kind_or_prefix(self, kind: str, prefixes: tuple[str, ...]) -> list[tuple[str, dict[str, Any]]]:
        """Return ``(rel_path, doc_dict)`` matching an ``index.csv`` kind or path prefix."""
        matched_paths: list[str] = []
        seen: set[str] = set()
        for row in self.index_rows:
            p = row.get("path", "").strip()
            k = row.get("kind", "").strip().lower()
            if p and k == kind.lower() and p in self.documents and p not in seen:
                matched_paths.append(p)
                seen.add(p)
        for p in sorted(self.documents.keys()):
            if p in seen:
                continue
            if self.record_kinds.get(p) == kind or any(p.startswith(pref) or p == pref or pref in p.lower() for pref in prefixes):
                matched_paths.append(p)
                seen.add(p)
        return [(p, self.documents[p]) for p in matched_paths]

    def person_dict(self, pid_or_empno: str | None, fallback_name: str | None = None, role: str | None = None) -> dict[str, Any] | None:
        """Build a person dict matching ``detectors.py``'s ``primary_person`` / ``related_people`` shape."""
        row = None
        if pid_or_empno:
            row = self.staff_by_pid.get(pid_or_empno) or self.staff_by_empno.get(pid_or_empno)
        if row is None and fallback_name:
            row = self.staff_by_name.get(norm_text(fallback_name))
        if row is None:
            if not pid_or_empno and not fallback_name:
                return None
            out: dict[str, Any] = {
                "person_id": pid_or_empno or "unknown",
                "employee_id": pid_or_empno or "",
                "name": fallback_name or str(pid_or_empno),
                "title": "Unknown",
                "department": "Unknown",
            }
        else:
            out = {
                "person_id": row.get("Person ID", ""),
                "employee_id": row.get("Employee no", ""),
                "name": row.get("Name", ""),
                "title": row.get("Title", ""),
                "department": row.get("Department", ""),
            }
        if role:
            out["role"] = role
        return out

    def is_manager_in_chain(self, subordinate_pid: str, approver_pid: str, max_hops: int = 8) -> bool:
        """Return True if ``approver_pid`` is in ``subordinate_pid``'s upward management chain."""
        curr = subordinate_pid
        visited: set[str] = set()
        for _ in range(max_hops):
            if not curr or curr in visited:
                return False
            visited.add(curr)
            st = self.staff_by_pid.get(curr)
            if not st:
                return False
            mgr = st.get("Manager", "").strip()
            if not mgr:
                return False
            if mgr == approver_pid:
                return True
            curr = mgr
        return False


def load_reconciler_context(dataset_dir: str | Path, force_reload: bool = False) -> ReconcilerContext:
    """Load and cache ledger + corporate records for a dataset directory."""
    resolved = resolve_dataset_dir(dataset_dir)
    ledger_path = find_ledger_file(resolved)
    cache_key = (str(resolved), ledger_path.stat().st_mtime)

    with _CACHE_LOCK:
        if not force_reload and cache_key in _CONTEXT_CACHE:
            return _CONTEXT_CACHE[cache_key]

        con = duckdb.connect(database=":memory:")
        from forensics.sql_engine import load_ledger_table

        load_ledger_table(con, ledger_path)

        # Single fast aggregate pass for metadata and per-entry dollar amount
        stats = con.execute(
            """
            SELECT COUNT(*),
                   COUNT(DISTINCT "Entry number"),
                   MIN("Posting date"),
                   MAX("Posting date"),
                   MIN("Company")
            FROM ledger
            """
        ).fetchone()
        ledger_rows = int(stats[0] or 0)
        unique_entries = int(stats[1] or 0)
        min_date = parse_date(stats[2])
        max_date = parse_date(stats[3])
        company_name = str(stats[4] or "").strip()

        records_dir = resolved / "records"
        discovered = read_case_records(records_dir)
        csv_tables = discovered["tables"]
        csv_metadata = discovered["metadata"]
        documents = discovered["documents"]
        index_rows = discovered["index"]
        kinds = discovered["kinds"]
        chart = next((rows for path, rows in csv_tables.items() if kinds[path] == "chart_of_accounts"), [])
        roles = resolve_ledger_roles(con, chart)

        # Economic amount per entry (for Sales entries with COGS+AR, prefer AR/revenue leg rather than double-counting)
        entry_amounts: dict[str, float] = {}
        for en, amt in con.execute(
            """
            SELECT "Entry number",
                   CASE
                     WHEN MAX(CASE WHEN account_is("Account", 'receivables') THEN 1 ELSE 0 END) = 1
                          AND journal_is(MIN("Source"), 'sales')
                     THEN MAX(CASE WHEN account_is("Account", 'receivables')
                                   THEN COALESCE("Debit", 0.0) + COALESCE("Credit", 0.0) ELSE 0.0 END)
                     ELSE GREATEST(SUM(COALESCE("Debit", 0.0)), SUM(COALESCE("Credit", 0.0)))
                   END AS amt
            FROM ledger
            GROUP BY "Entry number"
            """
        ).fetchall():
            if en is not None:
                entry_amounts[str(en)] = round(float(amt or 0.0), 2)

        def rows_for(kind: str) -> list[dict[str, str]]:
            """Find the first populated table for the discovered record kind."""
            return next((csv_tables[p] for p in discovered["by_kind"].get(kind, ()) if csv_tables.get(p)), [])

        staff = rows_for("staff_directory")
        suppliers = rows_for("supplier_list")
        customers = rows_for("customer_list")
        staff_by_pid: dict[str, dict[str, str]] = {}
        staff_by_empno: dict[str, dict[str, str]] = {}
        staff_by_name: dict[str, dict[str, str]] = {}
        ap_clerk_pids: set[str] = set()
        for row in staff:
            pid = first_nonempty(row, ("Person ID", "person_id"))
            empno = first_nonempty(row, ("Employee no", "Employee ID", "employee_no"))
            name = first_nonempty(row, ("Name", "Full name"))
            title = first_nonempty(row, ("Title", "Role")).lower()
            if pid:
                staff_by_pid[pid] = row
            if empno:
                staff_by_empno[empno] = row
            if name:
                staff_by_name[norm_text(name)] = row
            if pid and any(tok in title for tok in ("accounts payable specialist", "accounts receivable specialist", "general ledger accountant", "payroll administrator")):
                ap_clerk_pids.add(pid)

        suppliers_norm = {
            norm_text(first_nonempty(r, ("Name", "Supplier", "Supplier name")))
            for r in suppliers
            if first_nonempty(r, ("Name", "Supplier", "Supplier name"))
        }
        customers_norm = {
            norm_text(first_nonempty(r, ("Name", "Customer", "Customer name")))
            for r in customers
            if first_nonempty(r, ("Name", "Customer", "Customer name"))
        }

        if not company_name:
            for meta in csv_metadata.values():
                if meta.get("Source"):
                    company_name = meta["Source"]
                    break

        ctx = ReconcilerContext(
            dataset_dir=resolved,
            ledger_path=ledger_path,
            records_dir=records_dir if records_dir.exists() else None,
            con=con,
            company_name=company_name,
            min_date=min_date,
            max_date=max_date,
            ledger_rows=ledger_rows,
            unique_entries=unique_entries,
            entry_amounts=entry_amounts,
            index_rows=index_rows,
            csv_tables=csv_tables,
            csv_metadata=csv_metadata,
            documents=documents,
            staff=staff,
            staff_by_pid=staff_by_pid,
            staff_by_empno=staff_by_empno,
            staff_by_name=staff_by_name,
            roles=roles,
            record_kinds=kinds,
            site_pattern=learn_identifier_pattern(observed_site_ids(documents, rows_for("item_master"))),
            suppliers_norm=suppliers_norm,
            customers_norm=customers_norm,
            ap_clerk_pids=ap_clerk_pids,
        )
        _CONTEXT_CACHE[cache_key] = ctx
        return ctx


def build_lead_dict(
    ctx: ReconcilerContext,
    *,
    reconciler: str,
    title: str,
    typologies: list[str],
    all_transaction_ids: list[str],
    signals: list[dict[str, str]],
    recommended_pbc: dict[str, str],
    base_risk: float = 75.0,
    evoi_bonus: float = 6.0,
    primary_person: dict[str, Any] | None = None,
    related_people: list[dict[str, Any]] | None = None,
    entity_name: str | None = None,
    entity_id: str | None = None,
    diagnostic_transaction_ids: list[str] | None = None,
    ap_clerk_trap_warning: str | None = None,
    exposure_override: float | None = None,
) -> dict[str, Any]:
    """Build a suspect lead dict matching ``forensics/detectors.py`` plus ``recommended_pbc``."""
    unique_entries = list(dict.fromkeys(e for e in all_transaction_ids if e))
    if diagnostic_transaction_ids:
        diag = list(dict.fromkeys(e for e in diagnostic_transaction_ids if e))[:RECONCILER_MAX_DIAGNOSTIC_ENTRIES]
    else:
        diag = sorted(unique_entries, key=lambda e: ctx.entry_amounts.get(e, 0.0), reverse=True)[
            :RECONCILER_MAX_DIAGNOSTIC_ENTRIES
        ]

    if exposure_override is not None:
        exposure = round(float(exposure_override), 2)
    else:
        exposure = round(sum(ctx.entry_amounts.get(e, 0.0) for e in unique_entries), 2)

    multi_typo_boost = max(0, len(set(typologies)) - 1) * 3.0
    exposure_boost = min(6.0, math.log1p(max(exposure, 0.0) / 10000.0) * 1.4)
    risk_score = round(min(99.5, base_risk + multi_typo_boost + exposure_boost * 0.5), 1)
    diag_efficiency = 4.0 if len(unique_entries) >= 2 else 1.5
    evoi_score = round(min(99.5, risk_score * 0.85 + evoi_bonus + diag_efficiency), 1)

    dedup_related: list[dict[str, Any]] = []
    by_pid: dict[str, dict[str, Any]] = {}
    for person in related_people or []:
        if not person:
            continue
        pid = str(person.get("person_id", "") or person.get("name", ""))
        if pid in by_pid:
            existing_role = str(by_pid[pid].get("role", ""))
            new_role = str(person.get("role", ""))
            if new_role and new_role not in existing_role.split(", "):
                by_pid[pid]["role"] = f"{existing_role}, {new_role}".strip(", ")
        else:
            copied = dict(person)
            by_pid[pid] = copied
            dedup_related.append(copied)

    # Append a concise PBC hint signal so downstream consumers reading only detectors.py fields see it
    full_signals = list(signals)
    if recommended_pbc and recommended_pbc.get("document_type"):
        full_signals.append(
            {
                "code": "RECOMMENDED_PBC",
                "severity": "info",
                "summary": (
                    f"Cheapest decisive document: request {recommended_pbc['document_type']} "
                    f"for {recommended_pbc.get('entry_number') or (diag[0] if diag else 'N/A')} "
                    f"({recommended_pbc.get('reason', 'verify mismatch')})."
                ),
            }
        )

    return {
        "lead_id": "",
        "status": "suspect",
        "title": title,
        "primary_person": primary_person,
        "related_people": dedup_related,
        "entity_name": entity_name,
        "entity_id": entity_id,
        "typologies": list(dict.fromkeys(typologies)),
        "risk_score": risk_score,
        "evoi_score": evoi_score,
        "exposure_amount": exposure,
        "distinct_entry_count": len(unique_entries),
        "diagnostic_transaction_ids": diag,
        "all_transaction_ids": unique_entries,
        "signals": full_signals,
        "ap_clerk_trap_warning": ap_clerk_trap_warning,
        "cleared_reason": None,
        "documents": [],
        "verdict": None,
        "reconciler": reconciler,
        "recommended_pbc": {
            "entry_number": recommended_pbc.get("entry_number") or (diag[0] if diag else ""),
            "document_type": recommended_pbc.get("document_type", ""),
            "reason": recommended_pbc.get("reason", ""),
        },
    }


def build_clear_dict(
    ctx: ReconcilerContext,
    *,
    reconciler: str,
    title: str,
    cleared_reason: str,
    all_transaction_ids: list[str],
    typologies: list[str],
    entity_name: str | None = None,
    entity_id: str | None = None,
    primary_person: dict[str, Any] | None = None,
    signals: list[dict[str, str]] | None = None,
) -> dict[str, Any]:
    """Build an auto-clear dict matching ``forensics/detectors.py``'s ``cleared`` item shape."""
    unique_entries = list(dict.fromkeys(e for e in all_transaction_ids if e))
    exposure = round(sum(ctx.entry_amounts.get(e, 0.0) for e in unique_entries), 2)
    return {
        "lead_id": "",
        "status": "cleared",
        "title": title,
        "primary_person": primary_person,
        "related_people": [],
        "entity_name": entity_name,
        "entity_id": entity_id,
        "typologies": list(dict.fromkeys(typologies)),
        "risk_score": 5.0,
        "evoi_score": 0.0,
        "exposure_amount": exposure,
        "distinct_entry_count": len(unique_entries),
        "diagnostic_transaction_ids": unique_entries[:2],
        "all_transaction_ids": unique_entries,
        "signals": signals or [],
        "ap_clerk_trap_warning": None,
        "cleared_reason": cleared_reason,
        "documents": [],
        "verdict": None,
        "reconciler": reconciler,
    }
