"""Deterministic per-person authority and uncovered-action screen (zero model calls, zero PBC).

Overview:
    Builds one row per person appearing in the staff directory or as preparer/approver in the
    general ledger, computed purely from the ledger and free records in ``records/``. For each
    person it asks: "which of this person's own actions does their authority NOT cover?" across
    six measures:
      1. Self-approvals outside every valid delegation window or delegation scope.
      2. Approvals above the person's role limit (with no covering delegation) or outside scope.
      3. Ledger actions not granted by the person's listed access rights (with stated mapping
         and explicit uncertainty).
      4. Payments to the person or a disclosed related party, late conflict disclosures filed
         after the first related posting, and share-register ownership links.
      5. Payroll oddities for the person as employee (pay after exit/severance memo, or gaps
         then resumed regular pay).
      6. Counterparty handling concentration relative to peers in the same role.

    Uses dataset-agnostic file discovery via ``records/index.csv`` and case-/punctuation-
    insensitive column resolution; skips any measure whose inputs are missing with a recorded
    reason instead of crashing.

Use cases:
    - ``run_person_screen(dataset_dir)`` -> full JSON-serializable report + ranked people rows.
    - ``as_leads(screen_result)`` -> top flagged people as leads in ``detectors.py`` dict shape.
    - ``reopen_candidates(cleared_leads, screen_result)`` -> previously cleared leads whose
      person has uncovered actions the clearing reason did not address.
    - ``load_person_screen_to_clickhouse(...)`` / CLI -> idempotent load into
      ``audit_clue.person_screen`` partitioned by ``dataset_id`` (parameterized SQL only).
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import math
import os
import re
import statistics
import tempfile
import time
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from forensics.config import (
    PAYROLL_EXIT_MEMO_KEYWORDS,
    PAYROLL_MIN_GAP_MONTHS,
    PERSON_SCREEN_AMOUNT_LOG_CAP,
    PERSON_SCREEN_AMOUNT_LOG_WEIGHT,
    PERSON_SCREEN_CONCENTRATION_MAX_PAYEES,
    PERSON_SCREEN_CONCENTRATION_MIN_AMOUNT,
    PERSON_SCREEN_CONCENTRATION_MIN_ENTRIES,
    PERSON_SCREEN_CONCENTRATION_MIN_PEERS,
    PERSON_SCREEN_CONCENTRATION_MIN_RATIO,
    PERSON_SCREEN_CONCENTRATION_MIN_SHARE,
    PERSON_SCREEN_COUNT_LOG_SCALE,
    PERSON_SCREEN_DEFAULT_TOP_LEADS,
    PERSON_SCREEN_FLAG_THRESHOLD,
    PERSON_SCREEN_MAX_ENTRIES_PER_MEASURE,
    PERSON_SCREEN_MEASURE_WEIGHTS,
    PERSON_SCREEN_OPPORTUNITY_BASE,
    PERSON_SCREEN_OPPORTUNITY_MAX,
    PERSON_SCREEN_OPPORTUNITY_WEIGHTS,
    PERSON_SCREEN_PAYROLL_MIN_MEDIAN_MONTHS,
    RECONCILER_AUTHORITY_LIMIT_TOLERANCE,
)
from forensics.reconciler_io import (
    ReconcilerContext,
    extract_period_ym,
    extract_wire_payee,
    find_ledger_file,
    load_reconciler_context,
    norm_text,
    parse_date,
    parse_money,
    resolve_dataset_dir,
)
from forensics.records_parser import extract_document_text, parse_metadata_csv

# ---------------------------------------------------------------------------
# Constants & Compiled Regexes (Zero Company/Person Names)
# ---------------------------------------------------------------------------

PERSON_SCREEN_TABLE: str = "person_screen"

PERSON_SCREEN_DDL: str = """
    CREATE TABLE IF NOT EXISTS {db}.person_screen (
        dataset_id LowCardinality(String),
        rank UInt32,
        person_id String,
        employee_id String,
        name String,
        title String,
        department String,
        flagged UInt8,
        total_score Float64,
        opportunity_score Float64,
        uncovered_action_score Float64,
        uncovered_self_approvals UInt32,
        covered_self_approvals UInt32,
        uncovered_self_amount Float64,
        above_limit_count UInt32,
        out_of_scope_count UInt32,
        access_mismatch_count UInt32,
        related_party_count UInt32,
        late_disclosure_count UInt32,
        share_register_match UInt8,
        payroll_oddity_count UInt32,
        concentration_count UInt32,
        strongest_measure LowCardinality(String),
        decisive_entry String,
        decisive_document_type LowCardinality(String),
        decisive_reason String,
        evidence_entries Array(String),
        measures_json String,
        created_at DateTime64(3, 'UTC')
    )
    ENGINE = MergeTree()
    PARTITION BY dataset_id
    ORDER BY (dataset_id, rank, person_id)
"""

PERSON_SCREEN_COLUMNS: tuple[str, ...] = (
    "dataset_id",
    "rank",
    "person_id",
    "employee_id",
    "name",
    "title",
    "department",
    "flagged",
    "total_score",
    "opportunity_score",
    "uncovered_action_score",
    "uncovered_self_approvals",
    "covered_self_approvals",
    "uncovered_self_amount",
    "above_limit_count",
    "out_of_scope_count",
    "access_mismatch_count",
    "related_party_count",
    "late_disclosure_count",
    "share_register_match",
    "payroll_oddity_count",
    "concentration_count",
    "strongest_measure",
    "decisive_entry",
    "decisive_document_type",
    "decisive_reason",
    "evidence_entries",
    "measures_json",
    "created_at",
)

_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")
_PERSON_PAREN_ID_RE = re.compile(r"^(.*?)\s*\(([^()]+)\)\s*$")
_EMP_NO_RE = re.compile(r"\bemployee\s*(?:no\.?|id|#)?\s*[:#-]?\s*([A-Za-z0-9_-]{3,})\b", re.I)
_PAYSLIP_EMP_RE = re.compile(r"PAYSLIP-\d{4}-\d{2}-([A-Za-z0-9_-]+)\b", re.I)
_AP_PYMT_RE = re.compile(r"^AP\s+pymt\s*-\s*(.+?)\s+inv\s+(\S+)", re.I)
_INV_MEMO_RE = re.compile(r"^(.+?)\s+inv\s+(\S+)", re.I)
_DEPOSIT_RE = re.compile(r"^Deposit\s*-\s*(.+)$", re.I)
_OWNS_ENTITY_RE = re.compile(
    r"(?:owns|employed at|partner at|director of|manages|controls)\s+([A-Z][A-Za-z0-9&'.\-\s]{2,60}?)(?:,|\.|;|$)"
)
_ENTITY_SUFFIX_RE = re.compile(
    r"\b([A-Z][A-Za-z0-9&'.-]*(?:\s+[A-Z][A-Za-z0-9&'.-]*){0,5}\s+"
    r"(?:Inc|LLC|Ltd|Corp|LLP|Co|Agency|Planning|Holdings|Capital|Estates|Properties|"
    r"Bank|Insurance|Group|Supply|Trading|Partners|Services|Consulting|Logistics|Marine))\b"
)
_SYSTEM_NAMES = frozenset({"system", "auto", "automated", "batch", "erp", "bot", "scheduler", "none", "-"})

# Sensitive right tokens (generic across ERP vocabularies)
_SENSITIVE_RIGHT_TOKENS: tuple[str, ...] = (
    "outside workflow",
    "override duplicate",
    "edit payment bank",
    "bank details",
    "bank notice",
    "supplier master",
    "payroll status",
    "payroll bank",
    "leave date",
    "release billing hold",
    "approve journal",
    "release payment",
    "post manual journal",
)

# Payroll / reimbursement memo keywords used to avoid confusing paychecks with supplier payments
_PAYROLL_OR_EXPENSE_MEMO_TOKENS: tuple[str, ...] = (
    "payroll",
    "payslip",
    "salary",
    "wages",
    "overtime",
    "expense",
    "reimbursement",
    "travel allowance",
    "per diem",
    "stipend",
    "subsistence",
    "severance",
    "final pay",
    "termination pay",
    "bonus",
)

_SUPPLEMENTAL_PAYROLL_TOKENS: tuple[str, ...] = (
    "overtime",
    "bonus",
    "commission",
    "allowance",
    "reimbursement",
    "adjustment",
    "retro",
)

_EXIT_MEMO_TOKENS: tuple[str, ...] = tuple(
    dict.fromkeys((*PAYROLL_EXIT_MEMO_KEYWORDS, "final settlement", "redundancy", "exit pay"))
)

_EXTERNAL_DISBURSEMENT_MEMO_TOKENS: tuple[str, ...] = (
    "wire payment",
    "ap pymt",
    "payment run",
    "bank transfer",
    "electronic transfer",
    "manual payment",
)

_LEDGER_COL_ALIASES: dict[str, tuple[str, ...]] = {
    "entry_number": ("entrynumber", "entryno", "entryid", "journalentry", "journalid", "txid", "transactionid"),
    "posting_date": ("postingdate", "postdate", "entrydate", "date", "transactiondate", "txdate"),
    "source": ("source", "journal", "journalsource", "module", "ledger", "entrytype"),
    "document_number": ("documentnumber", "documentno", "docno", "docnumber", "reference", "ref", "voucher"),
    "memo": ("memo", "description", "narration", "narrative", "details", "text", "lineitem"),
    "account": ("account", "accountname", "glaccount", "accountcode"),
    "debit": ("debit", "dr", "debitamount"),
    "credit": ("credit", "cr", "creditamount"),
    "preparer": ("preparer", "preparedby", "createdby", "enteredby", "poster", "user"),
    "approver": ("approver", "approvedby", "authorizer", "authoriser", "reviewer"),
    "preparer_id": ("preparerid", "preparedbyid", "createdbyid", "posterid", "userid"),
    "approver_id": ("approverid", "approvedbyid", "authorizerid", "authoriserid"),
    "status": ("status", "postingstatus", "state"),
    "company": ("company", "entity", "legalentity", "companyname"),
}

_SENSITIVE_ACCESS_ACTION_RULES: tuple[dict[str, Any], ...] = (
    {
        "action": "post_manual_journal",
        "actor_role": "preparer",
        "sources": ("general",),
        "right_tokens": ("post manual journal", "post journal", "post approved journal", "manual journal"),
        "description": "Preparing manual General journal entries",
    },
    {
        "action": "self_approve_outside_workflow",
        "actor_role": "self_approver",
        "sources": ("general", "property", "treasury", "inventory", "accounts payable", "cash disbursements"),
        "right_tokens": ("outside workflow", "self approv", "self-approv", "approve journal"),
        "description": "Self-approving non-expense journal entries outside normal workflow",
    },
    {
        "action": "enter_supplier_invoice",
        "actor_role": "preparer",
        "sources": ("accounts payable", "ap", "payables", "purchases"),
        "right_tokens": ("enter supplier invoice", "supplier invoice", "accounts payable", "post approved journal", "post journal"),
        "description": "Entering Accounts Payable / supplier invoice entries",
    },
    {
        "action": "release_payment_run",
        "actor_role": "preparer",
        "sources": ("cash disbursements", "disbursements", "payments"),
        "right_tokens": ("release payment", "payment run", "disbursement", "post approved journal", "post journal"),
        "description": "Releasing or preparing Cash Disbursements entries",
    },
    {
        "action": "run_payroll",
        "actor_role": "preparer",
        "sources": ("payroll",),
        "right_tokens": ("run payroll", "payroll", "post approved journal", "post journal"),
        "description": "Preparing Payroll journal entries",
    },
    {
        "action": "approve_journal",
        "actor_role": "approver",
        "sources": (),  # any source
        "right_tokens": ("approve journal", "approve all"),
        "exclude_tokens": ("outside workflow",),
        "description": "Approving posted journal entries (enforced only when access_rights tracks journal approval)",
    },
)


# ---------------------------------------------------------------------------
# Header & File Resolution Helpers (Case- & Punctuation-Insensitive)
# ---------------------------------------------------------------------------


def _norm_key(name: str | None) -> str:
    """Normalize a column header or identifier by lowercasing and removing punctuation/spaces."""
    if not name:
        return ""
    return _NON_ALNUM_RE.sub("", str(name).strip().lower())


def _get_field(row: dict[str, Any], aliases: tuple[str, ...]) -> str:
    """Return the first non-empty string field in ``row`` matching any alias case/punctuation-insensitively."""
    if not row:
        return ""
    # Fast exact check first
    for alias in aliases:
        if alias in row and str(row[alias]).strip():
            return str(row[alias]).strip()
    norm_aliases = {_norm_key(a) for a in aliases}
    for k, v in row.items():
        if _norm_key(k) in norm_aliases and v is not None and str(v).strip():
            return str(v).strip()
    return ""


def _quote_ident(col: str) -> str:
    """Safely quote a ClickHouse column identifier discovered from ``DESCRIBE ledger``."""
    return '"' + str(col).replace('"', '""') + '"'


def _resolve_ledger_columns(con: Any) -> dict[str, str | None]:
    """Map canonical ledger field names to actual ClickHouse column names case-/punctuation-insensitively."""
    actual_cols = [str(r[0]) for r in con.execute("DESCRIBE ledger").fetchall()]
    by_norm: dict[str, str] = {}
    for col in actual_cols:
        nk = _norm_key(col)
        if nk and nk not in by_norm:
            by_norm[nk] = col

    resolved: dict[str, str | None] = {}
    for canonical, aliases in _LEDGER_COL_ALIASES.items():
        found = None
        for alias in aliases:
            if alias in by_norm:
                found = by_norm[alias]
                break
        resolved[canonical] = found
    # The ClickHouse case table always carries every canonical column; drop the ones the source file lacked.
    missing = set((getattr(con, "ledger_profile", None) or {}).get("missing_columns", []))
    return {k: (None if v in missing else v) for k, v in resolved.items()}


# person_screen ledger key -> canonical ClickHouse ledger column (forensics.case_schema.LEDGER_FIELDS).
_CANONICAL_LEDGER_COLUMNS: dict[str, str] = {
    "entry_number": "Entry number",
    "posting_date": "Posting date",
    "source": "Source",
    "document_number": "Document number",
    "memo": "Memo",
    "account": "Account",
    "debit": "Debit",
    "credit": "Credit",
    "preparer": "Preparer",
    "approver": "Approver",
    "preparer_id": "Preparer ID",
    "approver_id": "Approver ID",
    "status": "Status",
    "company": "Company",
}
_FALLBACK_HEADER_SCAN_LINES = 32


def _open_tolerant_ledger(ledger_path: Path) -> tuple[Any, dict[str, str | None]]:
    """Load a ledger whose headers only person_screen's alias map resolves into a ClickHouse case table.

    The file is rewritten once with canonical header names (unresolved columns dropped, absent
    required columns left empty) so ``ch_engine`` applies its usual date, amount and NULL rules.
    """
    import csv
    import gzip

    from forensics.case_schema import REQUIRED_LEDGER_FIELDS
    from forensics.ch_engine import open_ledger_connection

    opener = gzip.open if ledger_path.suffix == ".gz" else open
    with opener(ledger_path, "rt", encoding="utf-8-sig", newline="") as fh:
        rows = list(csv.reader(fh))

    header_idx, positions = 0, {}
    for i, row in enumerate(rows[:_FALLBACK_HEADER_SCAN_LINES]):
        by_norm: dict[str, int] = {}
        for pos, col in enumerate(row):
            nk = _norm_key(col)
            if nk and nk not in by_norm:
                by_norm[nk] = pos
        found = {
            key: next(by_norm[a] for a in aliases if a in by_norm)
            for key, aliases in _LEDGER_COL_ALIASES.items()
            if any(a in by_norm for a in aliases)
        }
        if "entry_number" in found:
            header_idx, positions = i, found
            break

    out_cols = [_CANONICAL_LEDGER_COLUMNS[k] for k in positions]
    out_cols += sorted(REQUIRED_LEDGER_FIELDS - set(out_cols))
    src_pos = list(positions.values())
    with tempfile.TemporaryDirectory(prefix="ps_ledger_") as tmp:
        canon_path = Path(tmp) / "ledger.csv"
        with canon_path.open("w", encoding="utf-8", newline="") as out:
            writer = csv.writer(out)
            writer.writerow(out_cols)
            pad = [""] * (len(out_cols) - len(src_pos))
            for row in rows[header_idx + 1:]:
                if row:
                    writer.writerow([row[p] if p < len(row) else "" for p in src_pos] + pad)
        con = open_ledger_connection(canon_path)
    col_map = {k: (_CANONICAL_LEDGER_COLUMNS[k] if k in positions else None) for k in _LEDGER_COL_ALIASES}
    return con, col_map


def _load_tolerant_context(dataset_dir: str | Path) -> tuple[ReconcilerContext, dict[str, str | None]]:
    """Load dataset reusing ``load_reconciler_context`` with fallback for non-standard ledger headers."""
    try:
        ctx = load_reconciler_context(dataset_dir)
        col_map = _resolve_ledger_columns(ctx.con)
        if col_map.get("entry_number"):
            return ctx, col_map
    except Exception:
        pass

    # Fallback tolerant loader when ledger headers differ from Practice defaults
    resolved = resolve_dataset_dir(dataset_dir)
    ledger_path = find_ledger_file(resolved)
    con, col_map = _open_tolerant_ledger(ledger_path)

    records_dir = resolved / "records"
    csv_tables: dict[str, list[dict[str, str]]] = {}
    csv_metadata: dict[str, dict[str, str]] = {}
    documents: dict[str, dict[str, Any]] = {}
    index_rows: list[dict[str, str]] = []
    if records_dir.exists() and records_dir.is_dir():
        for path in sorted(records_dir.rglob("*")):
            if not path.is_file():
                continue
            rel = path.relative_to(records_dir).as_posix()
            suf = path.suffix.lower()
            if suf == ".csv":
                meta, rows = parse_metadata_csv(path)
                csv_metadata[rel] = meta
                csv_tables[rel] = rows
            elif suf in (".html", ".htm", ".pdf", ".txt"):
                txt = extract_document_text(path)
                documents[rel] = {"path": rel, "kind": rel.split("/", 1)[0], "ext": suf.lstrip("."), "text": txt}
        # Find index CSV tolerantly
        for rel, rows in csv_tables.items():
            if _norm_key(Path(rel).name) == "indexcsv":
                index_rows = rows
                break

    q_en = _quote_ident(col_map["entry_number"]) if col_map.get("entry_number") else "NULL"
    q_pd = _quote_ident(col_map["posting_date"]) if col_map.get("posting_date") else "NULL"
    q_co = _quote_ident(col_map["company"]) if col_map.get("company") else "NULL"
    stats = con.execute(
        f"SELECT COUNT(*), COUNT(DISTINCT {q_en}), MIN({q_pd}), MAX({q_pd}), MIN({q_co}) FROM ledger"
    ).fetchone()

    ctx = ReconcilerContext(
        dataset_dir=resolved,
        ledger_path=ledger_path,
        records_dir=records_dir if records_dir.exists() else None,
        con=con,
        company_name=str(stats[4] or "").strip(),
        min_date=parse_date(stats[2]),
        max_date=parse_date(stats[3]),
        ledger_rows=int(stats[0] or 0),
        unique_entries=int(stats[1] or 0),
        entry_amounts={},
        index_rows=index_rows,
        csv_tables=csv_tables,
        csv_metadata=csv_metadata,
        documents=documents,
    )
    return ctx, col_map


def _discover_csv_tables(
    ctx: ReconcilerContext,
    *,
    kind_tokens: tuple[str, ...],
    path_tokens: tuple[str, ...],
) -> list[tuple[str, list[dict[str, str]]]]:
    """Discover CSV tables via ``records/index.csv`` first, then fallback path scan, deduplicating rows."""
    matched: list[str] = []
    seen_paths: set[str] = set()
    norm_kind_tokens = {_norm_key(t) for t in kind_tokens}
    norm_path_tokens = [_norm_key(t) for t in path_tokens]

    # 1. Discover through records/index.csv (case- & punctuation-insensitive header & value matching)
    for idx_row in ctx.index_rows:
        rel_path = _get_field(idx_row, ("path", "file", "filepath", "relpath"))
        kind_val = _norm_key(_get_field(idx_row, ("kind", "type", "category", "recordtype")))
        title_val = _norm_key(_get_field(idx_row, ("title", "name", "description")))
        if not rel_path or rel_path in seen_paths or rel_path not in ctx.csv_tables:
            continue
        rel_norm = _norm_key(rel_path)
        kind_match = bool(kind_val and any(tok in kind_val for tok in norm_kind_tokens))
        title_or_path_match = any(tok in title_val or tok in rel_norm for tok in norm_path_tokens)
        if kind_match or title_or_path_match:
            matched.append(rel_path)
            seen_paths.add(rel_path)

    # 2. Fallback scan of loaded CSVs if index.csv is missing or incomplete
    for rel_path in sorted(ctx.csv_tables.keys()):
        if rel_path in seen_paths or _norm_key(Path(rel_path).name) == "indexcsv":
            continue
        rel_norm = _norm_key(rel_path)
        if any(tok in rel_norm for tok in norm_path_tokens):
            matched.append(rel_path)
            seen_paths.add(rel_path)

    # Deduplicate identical CSV copies (e.g. authority_matrix/all.csv vs company/authority-matrix.csv)
    out: list[tuple[str, list[dict[str, str]]]] = []
    seen_fingerprints: set[tuple[int, tuple[tuple[str, str], ...]]] = set()
    for rel_path in matched:
        rows = ctx.csv_tables.get(rel_path) or []
        if not rows:
            continue
        sample_fp = tuple(
            sorted((_norm_key(k), norm_text(str(v))) for k, v in rows[0].items())
        )
        fp = (len(rows), sample_fp)
        if fp in seen_fingerprints:
            continue
        seen_fingerprints.add(fp)
        out.append((rel_path, rows))
    return out


# ---------------------------------------------------------------------------
# Person Registry & Identity Resolution
# ---------------------------------------------------------------------------


@dataclass
class PersonRecord:
    """Canonical profile for one employee or ledger actor."""

    key: str
    person_id: str
    employee_id: str
    name: str
    title: str
    department: str
    site: str
    manager_id: str
    in_staff_directory: bool = False
    appeared_in_ledger: bool = False


class PersonRegistry:
    """Resolves person IDs, employee numbers, 'Name (ID)' refs, and plain names to canonical keys."""

    def __init__(self) -> None:
        self.people: dict[str, PersonRecord] = {}
        self.by_pid: dict[str, str] = {}
        self.by_empno: dict[str, str] = {}
        self.by_name: dict[str, list[str]] = defaultdict(list)

    def add_staff_row(self, row: dict[str, str]) -> PersonRecord | None:
        """Register one row from a staff directory CSV."""
        pid = _get_field(row, ("Person ID", "person_id", "ID", "User ID"))
        empno = _get_field(row, ("Employee no", "Employee ID", "employee_no", "Emp No", "Staff ID"))
        name = _get_field(row, ("Name", "Full name", "Employee name", "Staff name"))
        title = _get_field(row, ("Title", "Role", "Job title", "Position"))
        dept = _get_field(row, ("Department", "Dept", "Division", "Function"))
        site = _get_field(row, ("Site", "Location", "Office", "Branch"))
        manager = _get_field(row, ("Manager", "Manager ID", "Reports to", "Supervisor"))
        if manager:
            _, mgr_paren = self._split_ref(manager)
            if mgr_paren:
                manager = mgr_paren

        key = pid or (f"emp::{empno}" if empno else (f"name::{norm_text(name)}" if name else ""))
        if not key:
            return None

        rec = self.people.get(key)
        if rec is None:
            rec = PersonRecord(
                key=key,
                person_id=pid or key,
                employee_id=empno,
                name=name or pid or empno,
                title=title,
                department=dept,
                site=site,
                manager_id=manager,
                in_staff_directory=True,
            )
            self.people[key] = rec
        else:
            rec.in_staff_directory = True
            rec.employee_id = rec.employee_id or empno
            rec.name = rec.name or name
            rec.title = rec.title or title
            rec.department = rec.department or dept
            rec.site = rec.site or site
            rec.manager_id = rec.manager_id or manager

        if pid:
            self.by_pid[pid.lower()] = key
        if empno:
            self.by_empno[empno.lower()] = key
        if name:
            nn = norm_text(name)
            if key not in self.by_name[nn]:
                self.by_name[nn].append(key)
        return rec

    @staticmethod
    def _split_ref(raw: str | None) -> tuple[str, str | None]:
        """Parse ``'Jane Doe (p-00123)'`` into ``('Jane Doe', 'p-00123')``."""
        text = str(raw or "").strip()
        m = _PERSON_PAREN_ID_RE.match(text)
        if m:
            return m.group(1).strip(), m.group(2).strip()
        return text, None

    def resolve(self, raw_id_or_ref: str | None = None, raw_name: str | None = None) -> str | None:
        """Resolve any combination of person ID, employee number, 'Name (ID)', or plain name."""
        for candidate in (raw_id_or_ref, raw_name):
            if not candidate:
                continue
            text = str(candidate).strip()
            if not text or text.lower() in _SYSTEM_NAMES:
                continue
            name_part, paren_id = self._split_ref(text)
            if paren_id:
                pl = paren_id.lower()
                if pl in self.by_pid:
                    return self.by_pid[pl]
                if pl in self.by_empno:
                    return self.by_empno[pl]
            tl = text.lower()
            if tl in self.by_pid:
                return self.by_pid[tl]
            if tl in self.by_empno:
                return self.by_empno[tl]
            nn = norm_text(name_part)
            if nn in self.by_name and len(self.by_name[nn]) == 1:
                return self.by_name[nn][0]
            if nn in self.by_name and self.by_name[nn]:
                return self.by_name[nn][0]
        return None

    def ensure_ledger_person(self, raw_id: str | None, raw_name: str | None) -> str | None:
        """Resolve an actor from the ledger, adding a ledger-only person row if not in staff directory."""
        rid = str(raw_id or "").strip()
        rname = str(raw_name or "").strip()
        if (not rid or rid.lower() in _SYSTEM_NAMES) and (not rname or rname.lower() in _SYSTEM_NAMES):
            return None
        existing = self.resolve(rid, rname)
        if existing:
            self.people[existing].appeared_in_ledger = True
            return existing
        key = rid if (rid and rid.lower() not in _SYSTEM_NAMES) else f"name::{norm_text(rname)}"
        rec = PersonRecord(
            key=key,
            person_id=rid or key,
            employee_id="",
            name=rname or rid,
            title="Unknown",
            department="Unknown",
            site="",
            manager_id="",
            in_staff_directory=False,
            appeared_in_ledger=True,
        )
        self.people[key] = rec
        if rid and rid.lower() not in _SYSTEM_NAMES:
            self.by_pid[rid.lower()] = key
        if rname and rname.lower() not in _SYSTEM_NAMES:
            nn = norm_text(rname)
            if key not in self.by_name[nn]:
                self.by_name[nn].append(key)
        return key

    def is_manager_in_chain(self, subordinate_key: str, manager_key: str, max_hops: int = 8) -> bool:
        """Return True if ``manager_key`` lies in ``subordinate_key``'s upward management chain."""
        curr = subordinate_key
        visited: set[str] = set()
        for _ in range(max_hops):
            if not curr or curr in visited:
                return False
            visited.add(curr)
            rec = self.people.get(curr)
            if not rec or not rec.manager_id:
                return False
            mgr_resolved = self.resolve(rec.manager_id)
            if not mgr_resolved:
                return False
            if mgr_resolved == manager_key:
                return True
            curr = mgr_resolved
        return False

    def to_person_dict(self, key: str) -> dict[str, str]:
        """Build the standard scanner ``primary_person`` dict shape."""
        rec = self.people[key]
        return {
            "person_id": rec.person_id,
            "employee_id": rec.employee_id,
            "name": rec.name,
            "title": rec.title,
            "department": rec.department,
        }


# ---------------------------------------------------------------------------
# Authority, Delegation, Scope & Payee Helpers
# ---------------------------------------------------------------------------


def _is_external_disbursement_memo(memo: str, source: str) -> bool:
    """Return True if an entry represents an external payment/wire disbursement rather than a close journal."""
    ml = norm_text(memo)
    sl = norm_text(source)
    if sl in ("cash disbursements", "disbursements", "payroll", "expense claims"):
        return True
    return any(tok in ml for tok in _EXTERNAL_DISBURSEMENT_MEMO_TOKENS)


def _delegation_scope_covers(scope: str, source: str, memo: str) -> bool:
    """Return True if a delegation's stated scope covers the entry's journal source and memo."""
    s = norm_text(scope)
    src = norm_text(source)
    if not s or any(
        tok in s for tok in ("all", "any", "full", "general", "standing", "controller cover", "unrestricted")
    ):
        return True
    if any(tok in s for tok in ("period-end", "period end", "month-end", "month end", "close")):
        # Close delegations cover accruals, reclasses, and internal close journals, not external wire disbursements
        if src not in ("general", "inventory", ""):
            return False
        return not _is_external_disbursement_memo(memo, source)
    if "expense" in s:
        return "expense" in src or "expense" in norm_text(memo)
    if "sales" in s or "credit note" in s or "revenue" in s:
        return "sales" in src or "revenue" in src
    if any(tok in s for tok in ("payable", "procurement", "purchase", "vendor", "supplier")):
        return any(tok in src for tok in ("payable", "disbursement", "purchase", "property", "inventory"))
    if "payroll" in s:
        return "payroll" in src
    if any(tok in s for tok in ("treasury", "cash", "bank")):
        return any(tok in src for tok in ("treasury", "bank", "cash"))
    return True


def _role_scope_excludes_entry(
    stated_scope: str,
    source: str,
    memo: str,
) -> tuple[bool, str]:
    """Return ``(excluded, reason)`` if a role's stated authority scope explicitly excludes this source."""
    s = norm_text(stated_scope)
    src = norm_text(source)
    if not s or s in ("all", "any", "full", "unrestricted", "own function"):
        return False, ""
    if s == "none":
        return True, "role authority scope is 'none'"
    if "purchase" in s or "procurement" in s:
        if src in ("payroll", "sales", "revenue"):
            return True, f"role scope '{stated_scope}' does not cover '{source}'"
        return False, ""
    if "expense" in s and "expense" not in src:
        return True, f"role scope '{stated_scope}' only covers expense claims, not '{source}'"
    if "payroll" in s and "payroll" not in src:
        return True, f"role scope '{stated_scope}' only covers payroll, not '{source}'"
    if "sales" in s and "sales" not in src and "receivable" not in src:
        return True, f"role scope '{stated_scope}' only covers sales, not '{source}'"
    return False, ""


def _extract_payee_from_memo(memo: str, source: str) -> str:
    """Extract a counterparty/payee display name from common ERP memo templates."""
    text = str(memo or "").strip()
    if not text:
        return ""
    wp = extract_wire_payee(text)
    if wp:
        return wp
    m_ap = _AP_PYMT_RE.match(text)
    if m_ap:
        return m_ap.group(1).strip(" -,:;")
    m_dep = _DEPOSIT_RE.match(text)
    if m_dep:
        return m_dep.group(1).strip(" -,:;")
    m_inv = _INV_MEMO_RE.match(text)
    if m_inv:
        return m_inv.group(1).strip(" -,:;")
    # Delimited memos (e.g. "Settlement Vendor / Service / WO-123" or "Service | Vendor | WO-123")
    cleaned = re.sub(r"^(?:Settlement|Guarantee advance)\s+", "", text, flags=re.I).strip()
    if "|" in cleaned:
        parts = [p.strip() for p in cleaned.split("|") if p.strip() and not re.match(r"^WO-\d+", p.strip(), re.I)]
        if len(parts) >= 2:
            return parts[1]
    if " / " in cleaned:
        parts = [p.strip() for p in cleaned.split(" / ") if p.strip() and not re.match(r"^WO-\d+", p.strip(), re.I)]
        if parts:
            return parts[0]
    m_dash = re.search(r"\bWO-\d+\b[^-]*-\s*(.+)$", cleaned, re.I)
    if m_dash:
        return m_dash.group(1).strip(" -,:;")
    m_paren = re.search(r"\(WO-\d+\)\s*(.+)$", cleaned, re.I)
    if m_paren:
        return m_paren.group(1).strip(" -,:;")
    return ""


def _extract_disclosure_entities(row: dict[str, str]) -> list[str]:
    """Extract related entity names from structured supplier/entity columns and free-text nature."""
    entities: list[str] = []
    for raw in (
        _get_field(row, ("Supplier", "Entity", "Vendor", "Counterparty", "Company", "Related party")),
    ):
        if raw and raw not in ("-", "none", "N/A"):
            entities.append(raw)
    nature = _get_field(row, ("Nature", "Description", "Relationship", "Details"))
    if nature:
        for m in _OWNS_ENTITY_RE.finditer(nature):
            cand = m.group(1).strip(" .,:;")
            if cand and cand.lower() not in ("a customer", "a supplier", "the company", "an employee"):
                entities.append(cand)
        for m in _ENTITY_SUFFIX_RE.finditer(nature):
            cand = m.group(1).strip(" .,:;")
            if cand:
                entities.append(cand)
    out: list[str] = []
    seen: set[str] = set()
    for ent in entities:
        ek = norm_text(ent)
        if ek and ek not in seen:
            seen.add(ek)
            out.append(ent)
    return out


def _cap_entries(entries: list[str], limit: int = PERSON_SCREEN_MAX_ENTRIES_PER_MEASURE) -> list[str]:
    """Deduplicate and cap an entry-number list while preserving priority order."""
    return list(dict.fromkeys(str(e) for e in entries if e))[:limit]


# ---------------------------------------------------------------------------
# Main Materialization & 6-Measure Computation
# ---------------------------------------------------------------------------


def _materialize_entries_table(con: Any, col_map: dict[str, str | None]) -> None:
    """Create a fast per-entry ClickHouse temporary table ``_ps_entries`` in a single pass."""
    q_en = _quote_ident(col_map["entry_number"])
    q_pd = _quote_ident(col_map["posting_date"]) if col_map.get("posting_date") else "NULL"
    q_src = _quote_ident(col_map["source"]) if col_map.get("source") else "''"
    q_doc = _quote_ident(col_map["document_number"]) if col_map.get("document_number") else "''"
    q_memo = _quote_ident(col_map["memo"]) if col_map.get("memo") else "''"
    q_acct = _quote_ident(col_map["account"]) if col_map.get("account") else "''"
    q_dr = _quote_ident(col_map["debit"]) if col_map.get("debit") else "0.0"
    q_cr = _quote_ident(col_map["credit"]) if col_map.get("credit") else "0.0"
    q_prep = _quote_ident(col_map["preparer"]) if col_map.get("preparer") else "''"
    q_appr = _quote_ident(col_map["approver"]) if col_map.get("approver") else "''"
    q_pid = _quote_ident(col_map["preparer_id"]) if col_map.get("preparer_id") else "''"
    q_aid = _quote_ident(col_map["approver_id"]) if col_map.get("approver_id") else "''"

    con.execute("DROP TEMPORARY TABLE IF EXISTS _ps_entries")
    con.execute(
        f"""
        CREATE TEMPORARY TABLE _ps_entries ENGINE = Memory AS
        SELECT
            CAST({q_en} AS VARCHAR) AS entry_number,
            MIN({q_pd}) AS posting_date,
            COALESCE(MIN(CAST({q_src} AS VARCHAR)), '') AS source,
            COALESCE(MIN(CAST({q_doc} AS VARCHAR)), '') AS document_number,
            COALESCE(MIN(CAST({q_memo} AS VARCHAR)), '') AS memo,
            COALESCE(MAX(NULLIF(TRIM(CAST({q_pid} AS VARCHAR)), '')), '') AS preparer_id,
            COALESCE(MAX(NULLIF(TRIM(CAST({q_prep} AS VARCHAR)), '')), '') AS preparer_name,
            COALESCE(MAX(NULLIF(TRIM(CAST({q_aid} AS VARCHAR)), '')), '') AS approver_id,
            COALESCE(MAX(NULLIF(TRIM(CAST({q_appr} AS VARCHAR)), '')), '') AS approver_name,
            CASE
                WHEN MAX(CASE WHEN CAST({q_acct} AS VARCHAR) ILIKE '%AR %'
                                OR CAST({q_acct} AS VARCHAR) ILIKE '%Accounts receivable%' THEN 1 ELSE 0 END) = 1
                     AND lowerUTF8(COALESCE(MIN(CAST({q_src} AS VARCHAR)), '')) = 'sales'
                THEN MAX(CASE WHEN CAST({q_acct} AS VARCHAR) ILIKE '%AR %'
                                OR CAST({q_acct} AS VARCHAR) ILIKE '%Accounts receivable%'
                              THEN COALESCE(accurateCastOrNull({q_dr}, 'Float64'), 0.0) + COALESCE(accurateCastOrNull({q_cr}, 'Float64'), 0.0)
                              ELSE 0.0 END)
                ELSE GREATEST(
                    SUM(COALESCE(accurateCastOrNull({q_dr}, 'Float64'), 0.0)),
                    SUM(COALESCE(accurateCastOrNull({q_cr}, 'Float64'), 0.0))
                )
            END AS amount,
            CASE
                WHEN lowerUTF8(COALESCE(MIN(CAST({q_memo} AS VARCHAR)), '')) LIKE '%opening balance%'
                 AND lowerUTF8(COALESCE(MIN(CAST({q_memo} AS VARCHAR)), '')) LIKE '%carried forward%'
                THEN TRUE ELSE FALSE
            END AS is_opening
        FROM ledger
        WHERE {q_en} IS NOT NULL AND TRIM(CAST({q_en} AS VARCHAR)) <> ''
        GROUP BY CAST({q_en} AS VARCHAR)
        """
    )


def _extract_board_and_capital_entries(ctx: ReconcilerContext) -> set[str]:
    """Collect Entry numbers explicitly authorized in board resolutions, capital events, or property files."""
    entries: set[str] = set()
    entry_re = re.compile(r"\b[A-Z]{2,4}-\d{4}-\d+\b")
    for rel, doc in ctx.documents.items():
        rk = _norm_key(doc.get("kind", "") + " " + rel)
        if any(tok in rk for tok in ("boardresolution", "capitalevent", "propertypurchase")):
            entries.update(entry_re.findall(str(doc.get("text") or "")))
    return entries


def _build_decisive_recommendation(
    person_row: dict[str, Any],
    measures: dict[str, Any],
    strongest_measure: str,
) -> dict[str, str]:
    """Select the single entry whose document bundle would most likely decide the person's strongest uncovered action."""
    if not strongest_measure:
        return {"entry_number": "", "document_type": "", "reason": ""}

    if strongest_measure == "self_approvals":
        sa = measures["self_approvals"]
        en = sa.get("decisive_entry") or (sa["entry_numbers"][0] if sa["entry_numbers"] else "")
        out_dt = sa["outside_date_window_count"]
        out_sc = sa["outside_scope_count"]
        if out_dt > 0:
            why = (
                f"Self-approved outside every valid delegation date window ({out_dt} outside dates, "
                f"{out_sc} outside scope); entry_change_history and payment_instruction show workflow override and beneficiary."
            )
        else:
            why = (
                f"Self-approved external disbursement outside delegation scope ({out_sc} entries); "
                "entry_change_history and payment_instruction show who controlled the wire and beneficiary account."
            )
        return {"entry_number": en, "document_type": "entry_change_history", "reason": why}

    if strongest_measure == "over_limit_and_out_of_scope":
        ol = measures["over_limit_and_out_of_scope"]
        en = ol.get("decisive_entry") or (ol["entry_numbers"][0] if ol["entry_numbers"] else "")
        why = (
            f"Approved above role limit ({ol['above_limit_count']} entries) or outside scope "
            f"({ol['out_of_scope_count']} entries) without covering delegation; entry_change_history "
            "and entry_correspondence verify whether approval was authorized or bypassed."
        )
        return {"entry_number": en, "document_type": "entry_change_history", "reason": why}

    if strongest_measure == "access_rights_mismatch":
        ar = measures["access_rights_mismatch"]
        en = ar.get("decisive_entry") or (ar["entry_numbers"][0] if ar["entry_numbers"] else "")
        why = (
            f"Performed {ar['count']} ledger action(s) not granted by listed access rights "
            f"({', '.join(ar.get('action_types', []))}); entry_change_history shows how the posting bypassed controls."
        )
        return {"entry_number": en, "document_type": "entry_change_history", "reason": why}

    if strongest_measure == "self_or_related_party_payments":
        rp = measures["self_or_related_party_payments"]
        en = rp.get("decisive_entry") or (rp["entry_numbers"][0] if rp["entry_numbers"] else "")
        if rp["payee_match_count"] > 0:
            return {
                "entry_number": en,
                "document_type": "payee_setup",
                "reason": "Non-payroll payment payee matches employee name; payee_setup and payment_instruction verify beneficiary.",
            }
        if rp["active_related_party_count"] > 0 or rp["late_disclosure_count"] > 0:
            return {
                "entry_number": en,
                "document_type": "vendor_master",
                "reason": (
                    "Related-party postings precede disclosure or involve the employee directly; "
                    "vendor_master and purchase_order confirm whether the employee onboarded or directed spend."
                ),
            }
        return {
            "entry_number": en,
            "document_type": "registry_extract",
            "reason": "Employee matches share-register holder; verify beneficial ownership and active transactional role.",
        }

    if strongest_measure == "payroll_oddities":
        po = measures["payroll_oddities"]
        en = po.get("decisive_entry") or (po["entry_numbers"][0] if po["entry_numbers"] else "")
        why = (
            "Payroll continued after an exit/severance memo or resumed after a multi-month gap; "
            "personnel_file verifies leave date, status changes, and payroll bank account."
        )
        return {"entry_number": en, "document_type": "personnel_file", "reason": why}

    if strongest_measure == "counterparty_concentration":
        cc = measures["counterparty_concentration"]
        en = cc.get("decisive_entry") or (cc["entry_numbers"][0] if cc["entry_numbers"] else "")
        top_cp = cc["counterparties"][0]["counterparty"] if cc.get("counterparties") else "counterparty"
        why = (
            f"Handled an anomalous share of {top_cp} compared with same-role peers; "
            "vendor_master and entry_correspondence test whether the employee controlled onboarding or invoicing."
        )
        return {"entry_number": en, "document_type": "vendor_master", "reason": why}

    return {"entry_number": "", "document_type": "", "reason": ""}


def _score_person(
    *,
    rec: PersonRecord,
    measures: dict[str, Any],
    rights: set[str],
    base_limit: float | None,
    has_delegation: bool,
    sources_touched: int,
    total_entries_touched: int,
    has_disclosure_or_share: bool,
) -> tuple[float, list[str], float, dict[str, float], float, str]:
    """Compute transparent ``opportunity * uncovered_action`` score and per-measure breakdown."""
    ow = PERSON_SCREEN_OPPORTUNITY_WEIGHTS
    mw = PERSON_SCREEN_MEASURE_WEIGHTS

    # 1. Opportunity score (1.0 .. 2.5)
    opp = PERSON_SCREEN_OPPORTUNITY_BASE
    opp_factors: list[str] = []

    sens_rights = sorted(r for r in rights if any(tok in r for tok in _SENSITIVE_RIGHT_TOKENS))
    if sens_rights:
        add = min(ow["sensitive_right_cap"], len(sens_rights) * ow["sensitive_right_per_item"])
        opp += add
        opp_factors.append(f"+{add:.2f} sensitive access rights ({len(sens_rights)})")

    if base_limit is None and rec.in_staff_directory:
        opp += ow["approval_authority_unlimited"]
        opp_factors.append(f"+{ow['approval_authority_unlimited']:.2f} unlimited approval limit")
    elif base_limit is not None and base_limit > 0:
        opp += ow["approval_authority_finite"]
        opp_factors.append(f"+{ow['approval_authority_finite']:.2f} approval authority (${base_limit:,.0f})")

    if has_delegation:
        opp += ow["active_delegation_held"]
        opp_factors.append(f"+{ow['active_delegation_held']:.2f} written delegation held")

    if sources_touched >= 2:
        opp += ow["multi_source_posting"]
        opp_factors.append(f"+{ow['multi_source_posting']:.2f} multi-journal activity ({sources_touched} sources)")

    if total_entries_touched >= 50:
        opp += ow["high_volume_posting"]
        opp_factors.append(f"+{ow['high_volume_posting']:.2f} ledger volume ({total_entries_touched} entries)")

    if has_disclosure_or_share:
        opp += ow["disclosed_or_share_link"]
        opp_factors.append(f"+{ow['disclosed_or_share_link']:.2f} outside interest / share-register link")

    opportunity_score = round(min(PERSON_SCREEN_OPPORTUNITY_MAX, opp), 3)

    # 2. Uncovered action score (0.0 if zero uncovered actions)
    def _scaled(base_w: float, count: int, amount: float) -> float:
        if count <= 0:
            return 0.0
        cnt_part = base_w * (1.0 + PERSON_SCREEN_COUNT_LOG_SCALE * math.log1p(count))
        amt_part = min(
            PERSON_SCREEN_AMOUNT_LOG_CAP,
            PERSON_SCREEN_AMOUNT_LOG_WEIGHT * math.log1p(max(amount, 0.0) / 1000.0),
        )
        return cnt_part + amt_part

    components: dict[str, float] = {}

    # Measure 1: self_approvals
    sa = measures["self_approvals"]
    sa_score = 0.0
    if sa["outside_date_window_count"] > 0:
        sa_score += _scaled(
            mw["self_approval_outside_date"],
            sa["outside_date_window_count"],
            sa["outside_date_window_amount"],
        )
    if sa["outside_scope_count"] > 0:
        sa_score += _scaled(
            mw["self_approval_outside_scope"],
            sa["outside_scope_count"],
            sa["outside_scope_amount"],
        )
    components["self_approvals"] = round(sa_score, 3)

    # Measure 2: over_limit_and_out_of_scope (avoid full double-count of self-approval entries)
    ol = measures["over_limit_and_out_of_scope"]
    ol_score = 0.0
    non_self_al = ol["non_self_above_limit_count"]
    overlap_al = ol["above_limit_count"] - non_self_al
    if non_self_al > 0:
        ol_score += _scaled(mw["above_limit_no_delegation"], non_self_al, ol["non_self_above_limit_amount"])
    elif overlap_al > 0:
        ol_score += mw["above_limit_overlap_bonus"] * math.log1p(overlap_al)

    non_self_oos = ol["non_self_out_of_scope_count"]
    overlap_oos = ol["out_of_scope_count"] - non_self_oos
    if non_self_oos > 0:
        ol_score += _scaled(mw["out_of_scope_approval"], non_self_oos, ol["non_self_out_of_scope_amount"])
    elif overlap_oos > 0:
        ol_score += mw["out_of_scope_overlap_bonus"] * math.log1p(overlap_oos)
    components["over_limit_and_out_of_scope"] = round(ol_score, 3)

    # Measure 3: access_rights_mismatch
    ar = measures["access_rights_mismatch"]
    components["access_rights_mismatch"] = round(
        _scaled(mw["access_rights_mismatch"], ar["count"], ar["amount"]),
        3,
    )

    # Measure 4: self_or_related_party_payments
    rp = measures["self_or_related_party_payments"]
    rp_score = 0.0
    if rp["payee_match_count"] > 0:
        rp_score += _scaled(mw["payee_matches_person"], rp["payee_match_count"], rp["payee_match_amount"])
    if rp["active_related_party_count"] > 0:
        rp_score += _scaled(
            mw["related_party_active_role"],
            rp["active_related_party_count"],
            rp["active_related_party_amount"],
        )
    if rp["late_disclosure_count"] > 0:
        # Passive late disclosure (person never acted on the ledger entries) carries a moderate weight
        base_late = mw["late_conflict_disclosure"] * (1.0 if rp["active_related_party_count"] > 0 else 0.7)
        rp_score += _scaled(base_late, rp["late_disclosure_count"], rp["late_disclosure_amount"])
    if rp["share_register_match"]:
        rp_score += mw["share_register_staff_match"]
    components["self_or_related_party_payments"] = round(rp_score, 3)

    # Measure 5: payroll_oddities
    po = measures["payroll_oddities"]
    po_score = 0.0
    if po["post_exit_count"] > 0:
        po_score += _scaled(mw["payroll_after_exit"], po["post_exit_count"], po["post_exit_amount"])
    if po["gap_count"] > 0:
        po_score += _scaled(mw["payroll_gap_resumed"], po["gap_count"], po["gap_resumed_amount"])
    components["payroll_oddities"] = round(po_score, 3)

    # Measure 6: counterparty_concentration
    cc = measures["counterparty_concentration"]
    cc_score = 0.0
    if cc["flagged_counterparty_count"] > 0:
        ratio_boost = math.log1p(max(cc["max_concentration_ratio"] - 1.0, 0.0))
        cc_score = mw["counterparty_concentration"] * (1.0 + ratio_boost) * math.log1p(cc["total_entries"])
        cc_score = min(cc_score, 18.0)
    components["counterparty_concentration"] = round(cc_score, 3)

    uncovered_score = round(sum(components.values()), 3)
    total_score = round(opportunity_score * uncovered_score, 3)

    strongest = ""
    if uncovered_score > 0:
        strongest = max(components.items(), key=lambda kv: (kv[1], kv[0]))[0]

    return opportunity_score, opp_factors, uncovered_score, components, total_score, strongest


def run_person_screen(
    dataset_dir: str | Path,
    *,
    output_path: str | Path | None = None,
    write_json: bool = False,
) -> dict[str, Any]:
    """Run the deterministic 6-measure per-person authority screen on ``dataset_dir``."""
    t0 = time.perf_counter()
    ctx, col_map = _load_tolerant_context(dataset_dir)
    con = ctx.con
    tol = RECONCILER_AUTHORITY_LIMIT_TOLERANCE

    measure_status: dict[str, dict[str, Any]] = {}

    if not col_map.get("entry_number"):
        raise ValueError(f"Could not resolve an entry-number column in ledger at {ctx.ledger_path}")

    _materialize_entries_table(con, col_map)

    # 1. Discover free record tables via records/index.csv (with fallback)
    staff_tables = _discover_csv_tables(ctx, kind_tokens=("staff", "employee"), path_tokens=("staff", "employee"))
    auth_tables = _discover_csv_tables(ctx, kind_tokens=("authoritymatrix",), path_tokens=("authoritymatrix", "approvallimit"))
    deleg_tables = _discover_csv_tables(ctx, kind_tokens=("delegation",), path_tokens=("delegation",))
    access_tables = _discover_csv_tables(ctx, kind_tokens=("accessright", "access"), path_tokens=("accessright", "access"))
    disc_tables = _discover_csv_tables(ctx, kind_tokens=("disclosure", "conflict", "interest"), path_tokens=("disclosure", "conflict"))
    share_tables = _discover_csv_tables(ctx, kind_tokens=("shareregister", "shareholder"), path_tokens=("shareregister", "shareholder"))
    oi_tables = _discover_csv_tables(ctx, kind_tokens=("openingitem",), path_tokens=("openingitem",))
    sup_tables = _discover_csv_tables(ctx, kind_tokens=("supplier", "vendor"), path_tokens=("supplier", "vendor"))
    cust_tables = _discover_csv_tables(ctx, kind_tokens=("customer", "client"), path_tokens=("customer", "client"))

    # 2. Build PersonRegistry from staff directory + all ledger preparers/approvers
    registry = PersonRegistry()
    for _path, rows in staff_tables:
        for r in rows:
            registry.add_staff_row(r)

    # Scan distinct preparers/approvers and per-person volume/source counts in one SQL query
    actor_stats = con.execute(
        """
        WITH actor_rows AS (
            SELECT preparer_id AS raw_id, preparer_name AS raw_name, source, COUNT(*) AS cnt
            FROM _ps_entries
            WHERE preparer_id <> '' OR preparer_name <> ''
            GROUP BY 1, 2, 3
            UNION ALL
            SELECT approver_id AS raw_id, approver_name AS raw_name, source, COUNT(*) AS cnt
            FROM _ps_entries
            WHERE approver_id <> '' OR approver_name <> ''
            GROUP BY 1, 2, 3
        )
        SELECT raw_id, raw_name, source, SUM(cnt) AS total_cnt
        FROM actor_rows
        GROUP BY 1, 2, 3
        """
    ).fetchall()

    person_sources: dict[str, set[str]] = defaultdict(set)
    person_volume: dict[str, int] = defaultdict(int)
    for raw_id, raw_name, src, cnt in actor_stats:
        pk = registry.ensure_ledger_person(raw_id, raw_name)
        if pk:
            if src:
                person_sources[pk].add(norm_text(src))
            person_volume[pk] += int(cnt or 0)

    # 3. Parse Authority Matrix, Delegations, Access Rights, Disclosures, Share Register
    limit_by_title: dict[str, float | None] = {}
    scope_by_title: dict[str, str] = {}
    role_code_by_title: dict[str, str] = {}
    for _path, rows in auth_tables:
        for r in rows:
            title_n = norm_text(_get_field(r, ("Title", "Job title", "Position", "Role name")))
            role_n = norm_text(_get_field(r, ("Role", "Role code")))
            if not title_n and not role_n:
                continue
            lim_raw = _get_field(r, ("Approval limit", "Limit", "Max amount", "Threshold"))
            is_unlim = norm_text(lim_raw) in ("unlimited", "unrestricted", "no limit", "inf")
            lim_val = None if is_unlim else (parse_money(lim_raw) or 0.0)
            sc_val = _get_field(r, ("Scope", "Approval scope", "Coverage"))
            if title_n:
                limit_by_title[title_n] = lim_val
                scope_by_title[title_n] = sc_val
                if role_n:
                    role_code_by_title[title_n] = role_n
            if role_n and role_n not in limit_by_title:
                limit_by_title[role_n] = lim_val
                scope_by_title[role_n] = sc_val

    deleg_by_person: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for _path, rows in deleg_tables:
        for r in rows:
            from_raw = _get_field(r, ("From", "Delegator", "Granted by", "Grantor"))
            to_raw = _get_field(r, ("To", "Delegate", "Delegatee", "Granted to", "Grantee", "Employee"))
            to_key = registry.resolve(to_raw)
            if not to_key:
                continue
            from_key = registry.resolve(from_raw)
            vf = parse_date(_get_field(r, ("Valid from", "Start date", "From date", "Effective from", "Begin date")))
            vt = parse_date(_get_field(r, ("Valid to", "End date", "To date", "Effective to", "Expires", "Until")))
            sc = _get_field(r, ("Scope", "Coverage", "Purpose", "Authority scope"))
            # Determine delegator's approval limit if known
            from_limit: float | None = None
            if from_key and from_key in registry.people:
                ft = norm_text(registry.people[from_key].title)
                if ft in limit_by_title:
                    from_limit = limit_by_title[ft]
            deleg_by_person[to_key].append(
                {
                    "from_key": from_key,
                    "from_limit": from_limit,
                    "valid_from": vf,
                    "valid_to": vt,
                    "scope": sc,
                }
            )

    rights_by_title: dict[str, set[str]] = defaultdict(set)
    rights_by_role: dict[str, set[str]] = defaultdict(set)
    all_company_rights: set[str] = set()
    for _path, rows in access_tables:
        for r in rows:
            title_n = norm_text(_get_field(r, ("Title", "Job title", "Position")))
            role_n = norm_text(_get_field(r, ("Role", "Role code")))
            right_n = norm_text(_get_field(r, ("Right", "Permission", "Privilege", "Access right", "Action")))
            if not right_n:
                continue
            all_company_rights.add(right_n)
            if title_n:
                rights_by_title[title_n].add(right_n)
            if role_n:
                rights_by_role[role_n].add(right_n)

    def _person_rights(rec: PersonRecord) -> tuple[set[str], bool]:
        """Return ``(rights_set, title_was_matched)`` for ``rec``."""
        tn = norm_text(rec.title)
        if tn and tn in rights_by_title:
            return rights_by_title[tn], True
        rc = role_code_by_title.get(tn, "")
        if rc and rc in rights_by_role:
            return rights_by_role[rc], True
        if tn and tn in rights_by_role:
            return rights_by_role[tn], True
        # Fallback for generic staff bucket when company groups technical staff under "staff"
        if rec.in_staff_directory and "staff" in rights_by_role:
            return rights_by_role["staff"], False
        return set(), False

    def _person_limit_and_scope(rec: PersonRecord) -> tuple[float | None, str, bool]:
        """Return ``(limit_or_None_for_unlimited, scope, matched_in_matrix)``."""
        tn = norm_text(rec.title)
        if tn in limit_by_title:
            return limit_by_title[tn], scope_by_title.get(tn, ""), True
        if rec.in_staff_directory and "staff" in limit_by_title:
            return limit_by_title["staff"], scope_by_title.get("staff", "none"), True
        return 0.0, "", False

    board_entries = _extract_board_and_capital_entries(ctx)
    opening_settled_entries: set[str] = set()
    for _path, rows in oi_tables:
        for r in rows:
            sb = _get_field(r, ("Settled by", "Settlement entry", "Entry number"))
            if sb and sb != "-":
                opening_settled_entries.add(sb)

    known_parties: dict[str, str] = {}
    for _path, rows in sup_tables + cust_tables:
        for r in rows:
            nm = _get_field(r, ("Name", "Supplier", "Supplier name", "Vendor", "Customer", "Customer name"))
            if nm:
                known_parties[norm_text(nm)] = nm

    # Per-person measure accumulators
    self_appr_data: dict[str, dict[str, Any]] = {}
    limit_scope_data: dict[str, dict[str, Any]] = {}
    access_data: dict[str, dict[str, Any]] = {}
    rel_party_data: dict[str, dict[str, Any]] = {}
    payroll_data: dict[str, dict[str, Any]] = {}
    conc_data: dict[str, dict[str, Any]] = {}

    for pk in registry.people:
        self_appr_data[pk] = {
            "total_count": 0,
            "uncovered_count": 0,
            "outside_date_window_count": 0,
            "outside_date_window_amount": 0.0,
            "outside_scope_count": 0,
            "outside_scope_amount": 0.0,
            "covered_count": 0,
            "uncovered_amount": 0.0,
            "covered_amount": 0.0,
            "first_uncovered_date": None,
            "last_uncovered_date": None,
            "distinct_payees": set(),
            "uncovered_entries": [],  # list[(priority, amt, en)]
            "uncovered_entry_set": set(),
        }
        limit_scope_data[pk] = {
            "above_limit_count": 0,
            "above_limit_amount": 0.0,
            "non_self_above_limit_count": 0,
            "non_self_above_limit_amount": 0.0,
            "out_of_scope_count": 0,
            "out_of_scope_amount": 0.0,
            "non_self_out_of_scope_count": 0,
            "non_self_out_of_scope_amount": 0.0,
            "entries": [],  # list[(priority, amt, en, detail)]
        }
        access_data[pk] = {
            "count": 0,
            "amount": 0.0,
            "action_types": set(),
            "entries": [],  # list[(amt, en, action)]
        }
        rel_party_data[pk] = {
            "payee_match_count": 0,
            "payee_match_amount": 0.0,
            "disclosed_entities": set(),
            "related_party_total_count": 0,
            "related_party_total_amount": 0.0,
            "active_related_party_count": 0,
            "active_related_party_amount": 0.0,
            "late_disclosure_count": 0,
            "late_disclosure_amount": 0.0,
            "late_disclosures": [],
            "share_register_match": False,
            "share_register_details": [],
            "entries": [],  # list[(priority, amt, en)]
        }
        payroll_data[pk] = {
            "post_exit_count": 0,
            "post_exit_amount": 0.0,
            "exit_date": None,
            "exit_entry": None,
            "gap_count": 0,
            "gap_resumed_amount": 0.0,
            "gaps": [],
            "entries": [],  # list[(priority, amt, en)]
        }
        conc_data[pk] = {
            "flagged_counterparty_count": 0,
            "max_concentration_ratio": 0.0,
            "total_entries": 0,
            "counterparties": [],
            "entries": [],  # list[(amt, en)]
        }

    # -----------------------------------------------------------------------
    # MEASURE 1: Self-Approvals (Outside vs Inside Delegation Windows & Scope)
    # -----------------------------------------------------------------------
    if not col_map.get("preparer_id") and not col_map.get("preparer"):
        measure_status["self_approvals"] = {
            "status": "skipped",
            "sources_used": [],
            "reason": "Ledger has neither Preparer ID nor Preparer column.",
        }
    elif not col_map.get("approver_id") and not col_map.get("approver"):
        measure_status["self_approvals"] = {
            "status": "skipped",
            "sources_used": [],
            "reason": "Ledger has neither Approver ID nor Approver column.",
        }
    else:
        deleg_paths = [p for p, _ in deleg_tables]
        measure_status["self_approvals"] = {
            "status": "ok" if deleg_paths else "partial",
            "sources_used": deleg_paths,
            "reason": "" if deleg_paths else "Delegations register missing; all self-approvals treated as uncovered.",
        }
        self_rows = con.execute(
            """
            SELECT entry_number, posting_date, source, document_number, memo,
                   preparer_id, preparer_name, approver_id, approver_name, amount
            FROM _ps_entries
            WHERE NOT is_opening
              AND (
                  (preparer_id <> '' AND preparer_id = approver_id)
                  OR (preparer_id = '' AND preparer_name <> '' AND lowerUTF8(preparer_name) = lowerUTF8(approver_name))
              )
            ORDER BY posting_date ASC, entry_number ASC
            """
        ).fetchall()

        for en, pd_raw, src, _doc, memo, pid, pname, aid, aname, amt_raw in self_rows:
            en_s = str(en)
            if en_s in board_entries:
                continue
            pk = registry.resolve(pid, pname) or registry.resolve(aid, aname)
            if not pk:
                continue
            rec = registry.people[pk]
            post_dt = parse_date(pd_raw)
            amt = float(amt_raw or 0.0)
            own_limit, _own_scope, has_matrix = _person_limit_and_scope(rec)
            own_covers_amt = has_matrix and (
                own_limit is None or (own_limit > 0.0 and amt <= own_limit + tol)
            )

            bucket = self_appr_data[pk]
            bucket["total_count"] += 1

            # Check active delegations on posting_date
            in_date = False
            covered = False
            for d in deleg_by_person.get(pk, []):
                vf, vt = d["valid_from"], d["valid_to"]
                date_ok = bool(
                    post_dt is not None
                    and (vf is None or vf <= post_dt)
                    and (vt is None or post_dt <= vt)
                    and (vf is not None or vt is not None)
                )
                if not date_ok:
                    continue
                flim = d["from_limit"]
                if flim is not None and amt > flim + tol:
                    continue
                in_date = True
                if _delegation_scope_covers(d["scope"], str(src or ""), str(memo or "")) or own_covers_amt:
                    covered = True
                    break

            if covered:
                bucket["covered_count"] += 1
                bucket["covered_amount"] += amt
            else:
                bucket["uncovered_count"] += 1
                bucket["uncovered_amount"] += amt
                bucket["uncovered_entry_set"].add(en_s)
                if not in_date:
                    bucket["outside_date_window_count"] += 1
                    bucket["outside_date_window_amount"] += amt
                    priority = 2  # Strongest: outside all delegation dates
                else:
                    bucket["outside_scope_count"] += 1
                    bucket["outside_scope_amount"] += amt
                    priority = 1  # Inside date window, outside scope & exceeds own limit
                if post_dt:
                    if bucket["first_uncovered_date"] is None or post_dt < bucket["first_uncovered_date"]:
                        bucket["first_uncovered_date"] = post_dt
                    if bucket["last_uncovered_date"] is None or post_dt > bucket["last_uncovered_date"]:
                        bucket["last_uncovered_date"] = post_dt
                payee = _extract_payee_from_memo(str(memo or ""), str(src or ""))
                if payee:
                    bucket["distinct_payees"].add(payee)
                bucket["uncovered_entries"].append((priority, amt, en_s))

    # -----------------------------------------------------------------------
    # MEASURE 2: Approvals Above Limit & Outside Stated Scope
    # -----------------------------------------------------------------------
    if not auth_tables:
        measure_status["over_limit_and_out_of_scope"] = {
            "status": "skipped",
            "sources_used": [],
            "reason": "Authority matrix CSV not found in records/.",
        }
    elif not col_map.get("approver_id") and not col_map.get("approver"):
        measure_status["over_limit_and_out_of_scope"] = {
            "status": "skipped",
            "sources_used": [p for p, _ in auth_tables],
            "reason": "Ledger has neither Approver ID nor Approver column.",
        }
    else:
        measure_status["over_limit_and_out_of_scope"] = {
            "status": "ok",
            "sources_used": list(dict.fromkeys([p for p, _ in auth_tables] + [p for p, _ in deleg_tables])),
            "reason": "",
        }
        # Pre-filter in ClickHouse: build temp table of approver rules so Unlimited + 'all' approvers
        # are skipped in SQL without scanning 500k clean entries in Python.
        rule_rows: list[tuple[str, str, float, int, str]] = []
        for pk, rec in registry.people.items():
            lim, sc, matched = _person_limit_and_scope(rec)
            if not matched:
                continue
            is_unlim = 1 if lim is None else 0
            lim_num = -1.0 if lim is None else float(lim)
            sc_norm = norm_text(sc) or "own function"
            rule_rows.append((rec.person_id, norm_text(rec.name), lim_num, is_unlim, sc_norm))

        con.execute("DROP TEMPORARY TABLE IF EXISTS _ps_appr_rules")
        con.execute(
            """
            CREATE TEMPORARY TABLE _ps_appr_rules (
                person_id VARCHAR,
                name_norm VARCHAR,
                base_limit DOUBLE,
                is_unlimited INTEGER,
                scope_norm VARCHAR
            ) ENGINE = Memory
            """
        )
        if rule_rows:
            con.executemany("INSERT INTO _ps_appr_rules VALUES (?, ?, ?, ?, ?)", rule_rows)

        # Map AP document -> AP approver for pre-approved payment-run exclusion
        ap_approver_by_doc: dict[str, str] = {}
        for doc_no, aid, aname in con.execute(
            """
            SELECT document_number, approver_id, approver_name
            FROM _ps_entries
            WHERE lowerUTF8(source) IN ('accounts payable', 'ap', 'payables')
              AND document_number <> ''
              AND (approver_id <> '' OR approver_name <> '')
            """
        ).fetchall():
            ak = registry.resolve(aid, aname)
            if ak:
                ap_approver_by_doc[str(doc_no).strip().upper()] = ak

        # Fetch only candidate entries that could breach limit or scope
        cand_rows = con.execute(
            f"""
            SELECT e.entry_number, e.posting_date, e.source, e.document_number, e.memo,
                   e.preparer_id, e.preparer_name, e.approver_id, e.approver_name, e.amount
            FROM _ps_entries e
            JOIN _ps_appr_rules r
              ON (e.approver_id <> '' AND e.approver_id = r.person_id)
              OR (e.approver_id = '' AND lowerUTF8(TRIM(e.approver_name)) = r.name_norm)
            WHERE NOT e.is_opening
              AND (
                  (r.is_unlimited = 0 AND e.amount > r.base_limit + {tol})
                  OR r.scope_norm = 'none'
                  OR (r.scope_norm = 'own function' AND lowerUTF8(e.source) LIKE '%expense%')
                  OR (r.scope_norm NOT IN ('all', 'any', 'full', 'unrestricted', 'own function', 'none'))
              )
            """
        ).fetchall()

        for en, pd_raw, src, _doc, memo, pid, pname, aid, aname, amt_raw in cand_rows:
            en_s = str(en)
            if en_s in board_entries:
                continue
            appr_key = registry.resolve(aid, aname)
            if not appr_key:
                continue
            rec = registry.people[appr_key]
            lim, stated_scope, _matched = _person_limit_and_scope(rec)
            post_dt = parse_date(pd_raw)
            src_s = str(src or "")
            memo_s = str(memo or "")
            amt = float(amt_raw or 0.0)
            is_self = en_s in self_appr_data[appr_key]["uncovered_entry_set"]
            bucket = limit_scope_data[appr_key]

            # Check active covering delegation on posting_date
            has_window_deleg = False
            has_full_deleg = False
            for d in deleg_by_person.get(appr_key, []):
                vf, vt = d["valid_from"], d["valid_to"]
                if post_dt and (vf is None or vf <= post_dt) and (vt is None or post_dt <= vt) and (vf or vt):
                    flim = d["from_limit"]
                    if flim is None or amt <= flim + tol:
                        has_window_deleg = True
                        if _delegation_scope_covers(d["scope"], src_s, memo_s):
                            has_full_deleg = True
                            break

            # 2A. Role scope == 'none' or explicit source mismatch without covering delegation
            excl, excl_reason = _role_scope_excludes_entry(stated_scope, src_s, memo_s)
            if excl and not has_full_deleg:
                bucket["out_of_scope_count"] += 1
                bucket["out_of_scope_amount"] += amt
                if not is_self:
                    bucket["non_self_out_of_scope_count"] += 1
                    bucket["non_self_out_of_scope_amount"] += amt
                bucket["entries"].append((2 if not is_self else 1, amt, en_s, excl_reason))
                continue

            # 2B. Approval above role limit
            if lim is not None and amt > lim + tol:
                # Skip routine payment-run execution of an already-approved AP invoice or opening item
                if "disbursement" in norm_text(src_s) and any(
                    tok in norm_text(rec.title) for tok in ("treasury", "cash", "payment")
                ):
                    if en_s in opening_settled_entries:
                        continue
                    m_ap = _AP_PYMT_RE.match(memo_s)
                    if m_ap:
                        inv_appr = ap_approver_by_doc.get(m_ap.group(2).strip().upper())
                        if inv_appr and inv_appr in registry.people:
                            inv_lim, _, _ = _person_limit_and_scope(registry.people[inv_appr])
                            if inv_lim is None or inv_lim >= amt - tol:
                                continue

                if has_full_deleg:
                    continue
                if has_window_deleg and not has_full_deleg:
                    bucket["out_of_scope_count"] += 1
                    bucket["out_of_scope_amount"] += amt
                    if not is_self:
                        bucket["non_self_out_of_scope_count"] += 1
                        bucket["non_self_out_of_scope_amount"] += amt
                    bucket["entries"].append((2 if not is_self else 1, amt, en_s, "delegation scope mismatch"))
                else:
                    bucket["above_limit_count"] += 1
                    bucket["above_limit_amount"] += amt
                    if not is_self:
                        bucket["non_self_above_limit_count"] += 1
                        bucket["non_self_above_limit_amount"] += amt
                    bucket["entries"].append((2 if not is_self else 1, amt, en_s, "above approval limit"))
                continue

            # 2C. 'own function' cross-department Expense Claim approval outside management chain
            if norm_text(stated_scope) == "own function" and "expense" in norm_text(src_s) and not has_full_deleg:
                m_emp = _EMP_NO_RE.search(memo_s)
                if m_emp:
                    claimant_key = registry.resolve(m_emp.group(1))
                    if claimant_key and claimant_key in registry.people:
                        cl_rec = registry.people[claimant_key]
                        if (
                            cl_rec.department
                            and rec.department
                            and norm_text(cl_rec.department) != norm_text(rec.department)
                            and not registry.is_manager_in_chain(claimant_key, appr_key)
                        ):
                            bucket["out_of_scope_count"] += 1
                            bucket["out_of_scope_amount"] += amt
                            if not is_self:
                                bucket["non_self_out_of_scope_count"] += 1
                                bucket["non_self_out_of_scope_amount"] += amt
                            bucket["entries"].append(
                                (2, amt, en_s, f"cross-department expense approval ({cl_rec.department} vs {rec.department})")
                            )

    # -----------------------------------------------------------------------
    # MEASURE 3: Actions Not Granted by Access Rights
    # -----------------------------------------------------------------------
    active_access_mapping: dict[str, dict[str, Any]] = {}
    if not access_tables:
        measure_status["access_rights_mismatch"] = {
            "status": "skipped",
            "sources_used": [],
            "reason": "Access rights CSV not found in records/.",
            "action_right_mapping": {},
            "uncertainty": "Skipped because access_rights table is absent.",
        }
    else:
        # Dynamically bind only rules whose corresponding right tokens exist in THIS company's access_rights
        for rule in _SENSITIVE_ACCESS_ACTION_RULES:
            excl_tokens = rule.get("exclude_tokens", ())
            matched_rights = sorted(
                r
                for r in all_company_rights
                if any(tok in r for tok in rule["right_tokens"])
                and not any(etok in r for etok in excl_tokens)
            )
            if not matched_rights:
                continue
            active_access_mapping[rule["action"]] = {
                "actor_role": rule["actor_role"],
                "sources": list(rule["sources"]),
                "matched_company_rights": matched_rights,
                "description": rule["description"],
            }

        measure_status["access_rights_mismatch"] = {
            "status": "ok" if active_access_mapping else "partial",
            "sources_used": [p for p, _ in access_tables],
            "reason": "" if active_access_mapping else "No ledger-observable action rights matched the access_rights vocabulary.",
            "action_right_mapping": active_access_mapping,
            "uncertainty": (
                "Derived from ledger Source and Preparer/Approver columns matched against company access_rights. "
                "Off-ledger ERP actions (editing bank details, supplier master changes, billing-hold releases, "
                "payroll bank edits) are not directly recorded in general-ledger columns and require entry_change_history PBC."
            ),
        }

        if active_access_mapping:
            # Aggregate by (actor, source, is_self) in SQL first — only inspect violating actor/source combos!
            agg_actions = con.execute(
                """
                SELECT 'preparer' AS role, preparer_id, preparer_name, lowerUTF8(source) AS src, COUNT(*) AS cnt, SUM(amount) AS amt
                FROM _ps_entries
                WHERE NOT is_opening AND (preparer_id <> '' OR preparer_name <> '')
                GROUP BY 2, 3, 4
                UNION ALL
                SELECT 'approver' AS role, approver_id, approver_name, lowerUTF8(source) AS src, COUNT(*) AS cnt, SUM(amount) AS amt
                FROM _ps_entries
                WHERE NOT is_opening AND (approver_id <> '' OR approver_name <> '')
                GROUP BY 2, 3, 4
                UNION ALL
                SELECT 'self_approver' AS role, preparer_id, preparer_name, lowerUTF8(source) AS src, COUNT(*) AS cnt, SUM(amount) AS amt
                FROM _ps_entries
                WHERE NOT is_opening
                  AND (
                      (preparer_id <> '' AND preparer_id = approver_id)
                      OR (preparer_id = '' AND preparer_name <> '' AND lowerUTF8(preparer_name) = lowerUTF8(approver_name))
                  )
                GROUP BY 2, 3, 4
                """
            ).fetchall()

            violating_combos: list[tuple[str, str, str, str, str, str]] = []
            # Each tuple: (person_key, action_name, actor_role, raw_id, raw_name, src)
            for actor_role, rid, rname, src_l, _cnt, _amt in agg_actions:
                pk = registry.resolve(rid, rname)
                if not pk:
                    continue
                rec = registry.people[pk]
                if not rec.in_staff_directory:
                    continue
                p_rights, title_matched = _person_rights(rec)
                # If title wasn't matched and company has no fallback rights, don't false-positive unknown titles
                if not title_matched and not p_rights:
                    continue

                for action_name, mapping in active_access_mapping.items():
                    if mapping["actor_role"] != actor_role:
                        continue
                    if mapping["sources"] and src_l not in mapping["sources"]:
                        continue
                    req_rights = set(mapping["matched_company_rights"])
                    if p_rights & req_rights:
                        continue
                    # Also check if delegator holds the required right (checked per-entry below)
                    violating_combos.append((pk, action_name, actor_role, str(rid or ""), str(rname or ""), src_l))

            # Fetch specific entries only for violating combos (typically 0 to a few dozen rows!)
            for pk, action_name, actor_role, rid, rname, src_l in violating_combos:
                req_rights = set(active_access_mapping[action_name]["matched_company_rights"])
                if actor_role == "preparer":
                    id_clause = "preparer_id = ?" if rid else "preparer_id = '' AND lowerUTF8(preparer_name) = lowerUTF8(?)"
                elif actor_role == "approver":
                    id_clause = "approver_id = ?" if rid else "approver_id = '' AND lowerUTF8(approver_name) = lowerUTF8(?)"
                else:
                    id_clause = (
                        "preparer_id = ? AND approver_id = preparer_id"
                        if rid
                        else "preparer_id = '' AND lowerUTF8(preparer_name) = lowerUTF8(?) AND lowerUTF8(approver_name) = lowerUTF8(preparer_name)"
                    )
                param_val = rid if rid else rname
                e_rows = con.execute(
                    f"""
                    SELECT entry_number, posting_date, source, memo, amount
                    FROM _ps_entries
                    WHERE NOT is_opening AND lowerUTF8(source) = ? AND {id_clause}
                    ORDER BY amount DESC, entry_number ASC
                    """,
                    [src_l, param_val],
                ).fetchall()

                bucket = access_data[pk]
                for en, pd_raw, src_v, memo_v, amt_v in e_rows:
                    en_s = str(en)
                    if en_s in board_entries:
                        continue
                    post_dt = parse_date(pd_raw)
                    # Check if covered by an active delegation from someone who holds the required right
                    deleg_granted = False
                    for d in deleg_by_person.get(pk, []):
                        vf, vt = d["valid_from"], d["valid_to"]
                        if post_dt and (vf is None or vf <= post_dt) and (vt is None or post_dt <= vt) and (vf or vt):
                            if _delegation_scope_covers(d["scope"], str(src_v or ""), str(memo_v or "")):
                                fk = d["from_key"]
                                if fk and fk in registry.people:
                                    f_rights, _ = _person_rights(registry.people[fk])
                                    if (f_rights & req_rights) or actor_role in ("approver", "self_approver"):
                                        deleg_granted = True
                                        break
                    if deleg_granted:
                        continue
                    amt = float(amt_v or 0.0)
                    bucket["count"] += 1
                    bucket["amount"] += amt
                    bucket["action_types"].add(action_name)
                    bucket["entries"].append((amt, en_s, action_name))

    # -----------------------------------------------------------------------
    # MEASURE 4: Payee Matches Person / Disclosed Related Parties / Late Disclosures / Share Register
    # -----------------------------------------------------------------------
    m4_sources = [p for p, _ in disc_tables] + [p for p, _ in share_tables]
    measure_status["self_or_related_party_payments"] = {
        "status": "ok" if (disc_tables or share_tables or staff_tables) else "skipped",
        "sources_used": m4_sources,
        "reason": "" if (disc_tables or share_tables) else "Disclosures and share register absent; checked direct staff-name payee matches only.",
    }

    # 4A. Direct payment payee matching an employee's full name (excluding payroll & expense reimbursements)
    staff_name_lookup: dict[str, str] = {}
    for pk, rec in registry.people.items():
        nn = norm_text(rec.name)
        if len(nn) >= 6 and " " in nn and nn not in staff_name_lookup:
            staff_name_lookup[nn] = pk

    if staff_name_lookup:
        # Pull only non-payroll, non-expense payment/AP/General memos that might name an employee
        pay_rows = con.execute(
            """
            SELECT entry_number, source, memo, amount
            FROM _ps_entries
            WHERE NOT is_opening
              AND lowerUTF8(source) NOT IN ('payroll', 'expense claims', 'sales', 'cash receipts', 'inventory', 'bank')
              AND memo <> ''
            """
        ).fetchall()
        for en, src_v, memo_v, amt_v in pay_rows:
            memo_s = str(memo_v or "")
            ml = norm_text(memo_s)
            if any(tok in ml for tok in _PAYROLL_OR_EXPENSE_MEMO_TOKENS):
                continue
            payee = _extract_payee_from_memo(memo_s, str(src_v or ""))
            pn = norm_text(payee)
            if pn and pn in staff_name_lookup:
                pk = staff_name_lookup[pn]
                amt = float(amt_v or 0.0)
                b = rel_party_data[pk]
                b["payee_match_count"] += 1
                b["payee_match_amount"] += amt
                b["entries"].append((3, amt, str(en)))

    # 4B. Disclosures: related-party postings, active role on related party, and late disclosures
    for _path, rows in disc_tables:
        for r in rows:
            emp_raw = _get_field(r, ("Employee", "Person", "Staff", "Name", "Individual"))
            pk = registry.resolve(emp_raw)
            if not pk:
                continue
            filed_on = parse_date(_get_field(r, ("Filed on", "Date", "Disclosed on", "Filing date")))
            nature = _get_field(r, ("Nature", "Description", "Relationship"))
            entities = _extract_disclosure_entities(r)
            if not entities:
                continue

            b = rel_party_data[pk]
            for ent in entities:
                b["disclosed_entities"].add(ent)
                tx_rows = con.execute(
                    """
                    SELECT entry_number, posting_date, preparer_id, preparer_name,
                           approver_id, approver_name, amount
                    FROM _ps_entries
                    WHERE NOT is_opening AND memo ILIKE ?
                    ORDER BY posting_date ASC, entry_number ASC
                    """,
                    [f"%{ent}%"],
                ).fetchall()
                if not tx_rows:
                    continue

                pre_entries: list[tuple[dt.date, float, str]] = []
                for en, pd_raw, pid, pname, aid, aname, amt_v in tx_rows:
                    en_s = str(en)
                    pd = parse_date(pd_raw)
                    amt = float(amt_v or 0.0)
                    b["related_party_total_count"] += 1
                    b["related_party_total_amount"] += amt

                    # Did this person actively prepare or approve a posting to their disclosed related party?
                    p_key = registry.resolve(pid, pname)
                    a_key = registry.resolve(aid, aname)
                    if p_key == pk or a_key == pk:
                        b["active_related_party_count"] += 1
                        b["active_related_party_amount"] += amt
                        b["entries"].append((3, amt, en_s))

                    if filed_on and pd and pd < filed_on:
                        pre_entries.append((pd, amt, en_s))
                        b["entries"].append((2, amt, en_s))

                if pre_entries and filed_on:
                    first_dt = pre_entries[0][0]
                    days_late = (filed_on - first_dt).days
                    pre_amt = sum(x[1] for x in pre_entries)
                    b["late_disclosure_count"] += len(pre_entries)
                    b["late_disclosure_amount"] += pre_amt
                    b["late_disclosures"].append(
                        {
                            "entity": ent,
                            "filed_on": filed_on.isoformat(),
                            "first_posting_date": first_dt.isoformat(),
                            "days_late": days_late,
                            "pre_disclosure_count": len(pre_entries),
                            "pre_disclosure_amount": round(pre_amt, 2),
                            "nature": nature,
                        }
                    )

    # 4C. Share register staff ownership links
    for rel_path, rows in share_tables:
        for r in rows:
            holder = _get_field(r, ("Holder", "Shareholder", "Owner", "Name", "Beneficial owner"))
            if not holder:
                continue
            pk = registry.resolve(holder)
            if not pk:
                continue
            b = rel_party_data[pk]
            b["share_register_match"] = True
            b["share_register_details"].append(
                {
                    "holder": holder,
                    "class": _get_field(r, ("Class", "Share class")),
                    "shares": parse_money(_get_field(r, ("Shares", "Quantity", "Units"))) or 0.0,
                    "paid_in": parse_money(_get_field(r, ("Paid in", "Amount", "Value"))) or 0.0,
                    "acquired_on": _get_field(r, ("Acquired on", "Date")),
                    "source_file": rel_path,
                }
            )
            # Attach any equity/dividend or holder-matching entries as evidence
            eq_rows = con.execute(
                """
                SELECT entry_number, amount
                FROM _ps_entries
                WHERE NOT is_opening AND (memo ILIKE ? OR memo ILIKE '%dividend%')
                ORDER BY amount DESC, entry_number ASC
                LIMIT 10
                """,
                [f"%{holder}%"],
            ).fetchall()
            for en, amt_v in eq_rows:
                b["entries"].append((1, float(amt_v or 0.0), str(en)))

    # -----------------------------------------------------------------------
    # MEASURE 5: Payroll Oddities (Post-Exit Pay & Gap-Then-Resumed Pay)
    # -----------------------------------------------------------------------
    pay_ledger_rows = con.execute(
        """
        SELECT entry_number, posting_date, document_number, memo, amount
        FROM _ps_entries
        WHERE NOT is_opening
          AND (
              lowerUTF8(source) LIKE '%payroll%'
              OR lowerUTF8(document_number) LIKE 'payslip%'
          )
        ORDER BY posting_date ASC, entry_number ASC
        """
    ).fetchall()

    if not pay_ledger_rows:
        measure_status["payroll_oddities"] = {
            "status": "skipped",
            "sources_used": [],
            "reason": "No Payroll / Payslip entries found in ledger.",
        }
    else:
        measure_status["payroll_oddities"] = {
            "status": "ok",
            "sources_used": [ctx.ledger_path.name] + [p for p, _ in staff_tables],
            "reason": "",
        }
        # Resolve employee on each payroll entry
        # Build regex-free fast name finder for memos without employee numbers
        emp_regular_months: dict[str, dict[str, list[tuple[dt.date | None, float, str]]]] = defaultdict(
            lambda: defaultdict(list)
        )
        emp_all_pay: dict[str, list[tuple[dt.date | None, str, float, str, str]]] = defaultdict(list)

        for en, pd_raw, doc_no, memo_v, amt_v in pay_ledger_rows:
            en_s = str(en)
            doc_s = str(doc_no or "")
            memo_s = str(memo_v or "")
            post_dt = parse_date(pd_raw)
            amt = float(amt_v or 0.0)

            pk = None
            m_ps = _PAYSLIP_EMP_RE.search(doc_s)
            if m_ps:
                pk = registry.resolve(m_ps.group(1))
            if not pk:
                m_em = _EMP_NO_RE.search(memo_s)
                if m_em:
                    pk = registry.resolve(m_em.group(1))
            if not pk:
                # Try extracting name from delimited payroll memos (e.g. "Monthly payroll | Jane Doe | WO-...")
                cand_name = _extract_payee_from_memo(memo_s, "Payroll")
                if cand_name:
                    pk = registry.resolve(cand_name)
            if not pk:
                continue

            ym = extract_period_ym(doc_s) or extract_period_ym(memo_s) or (post_dt.strftime("%Y-%m") if post_dt else "")
            ml = norm_text(memo_s)
            emp_all_pay[pk].append((post_dt, ym, amt, en_s, ml))

            is_supp = any(tok in ml for tok in _SUPPLEMENTAL_PAYROLL_TOKENS)
            is_exit = any(tok in ml for tok in _EXIT_MEMO_TOKENS)
            if ym and not is_supp and not is_exit and amt > 0:
                emp_regular_months[pk][ym].append((post_dt, amt, en_s))

        # Determine whether this dataset has regular monthly payroll cadence before flagging gaps
        month_counts = [len(ms) for ms in emp_regular_months.values() if ms]
        median_months = statistics.median(month_counts) if month_counts else 0.0
        check_gaps = median_months >= PERSON_SCREEN_PAYROLL_MIN_MEDIAN_MONTHS

        for pk, entries_list in emp_all_pay.items():
            b = payroll_data[pk]
            # 5A. Pay after final-pay / severance / termination memo
            exit_items = [x for x in entries_list if any(tok in x[4] for tok in _EXIT_MEMO_TOKENS)]
            if exit_items:
                # Earliest exit memo date / period
                exit_items.sort(key=lambda x: (x[0] or dt.date.max, x[1], x[3]))
                exit_dt, exit_ym, _eamt, exit_en, _ememo = exit_items[0]
                b["exit_date"] = exit_dt.isoformat() if exit_dt else exit_ym
                b["exit_entry"] = exit_en
                for pd, ym, amt, en_s, ml in entries_list:
                    if en_s == exit_en or any(tok in ml for tok in _EXIT_MEMO_TOKENS):
                        continue
                    is_after = False
                    if exit_dt and pd and pd > exit_dt:
                        is_after = True
                    elif exit_ym and ym and ym > exit_ym:
                        is_after = True
                    if is_after and amt > 0:
                        b["post_exit_count"] += 1
                        b["post_exit_amount"] += amt
                        b["entries"].append((3, amt, en_s))

            # 5B. Multi-month gap then resumed regular payroll
            if check_gaps and pk in emp_regular_months:
                months_sorted = sorted(emp_regular_months[pk].keys())
                for i in range(len(months_sorted) - 1):
                    m1, m2 = months_sorted[i], months_sorted[i + 1]
                    try:
                        idx1 = int(m1[:4]) * 12 + int(m1[5:7])
                        idx2 = int(m2[:4]) * 12 + int(m2[5:7])
                    except ValueError:
                        continue
                    if idx2 - idx1 >= PAYROLL_MIN_GAP_MONTHS:
                        skipped = idx2 - idx1 - 1
                        resumed_list = emp_regular_months[pk][m2]
                        resumed_amt = sum(x[1] for x in resumed_list)
                        b["gap_count"] += 1
                        b["gap_resumed_amount"] += resumed_amt
                        b["gaps"].append(
                            {
                                "before_month": m1,
                                "after_month": m2,
                                "skipped_months": skipped,
                                "resumed_entries": [x[2] for x in resumed_list[:3]],
                            }
                        )
                        for _pd, amt, en_s in resumed_list:
                            b["entries"].append((2, amt, en_s))

    # -----------------------------------------------------------------------
    # MEASURE 6: Counterparty Concentration vs Peers in Same Role
    # -----------------------------------------------------------------------
    if not staff_tables:
        measure_status["counterparty_concentration"] = {
            "status": "skipped",
            "sources_used": [],
            "reason": "Staff directory missing; cannot group actors by role for peer comparison.",
        }
    else:
        measure_status["counterparty_concentration"] = {
            "status": "ok",
            "sources_used": [ctx.ledger_path.name] + [p for p, _ in staff_tables],
            "reason": "",
        }
        # Fast SQL counterparty extraction across external vendor/payee entries (single pass even on 1M lines)
        # Uses generic regexes covering Wire payment, AP pymt, "<Party> inv", and WO-delimited memos.
        con.execute("DROP TEMPORARY TABLE IF EXISTS _ps_cp_raw")
        con.execute(
            r"""
            CREATE TEMPORARY TABLE _ps_cp_raw ENGINE = Memory AS
            WITH extracted AS (
                SELECT
                    entry_number,
                    source,
                    amount,
                    preparer_id,
                    preparer_name,
                    approver_id,
                    approver_name,
                    TRIM(
                        CASE
                            WHEN memo ILIKE 'Wire payment%' THEN
                                regexp_extract(
                                    memo,
                                    '(?i)^Wire payment\s*-\s*(.+?)(?:\s+(?:settlement of account|settlement instalment|per agreement|monthly retainer|membership dues|service fee|relocation allowance|payroll withholdings|sales tax|property tax|rent|premium|settlement|retainer|instalment|deposit|advance|refund|reimbursement|distribution|dividend|purchase of)\b|$)',
                                    1
                                )
                            WHEN memo ILIKE 'AP pymt%' THEN
                                regexp_extract(memo, '(?i)^AP\s+pymt\s*-\s*(.+?)\s+inv\b', 1)
                            WHEN memo ILIKE '% inv %' AND lowerUTF8(source) IN ('accounts payable', 'ap', 'payables') THEN
                                regexp_extract(memo, '(?i)^(.+?)\s+inv\s+\S+', 1)
                            WHEN memo LIKE '% | %' THEN
                                regexp_extract(memo, '(?i)^(?:Settlement\s+|Guarantee advance\s+)?[^|]+\|\s*([^|]+?)\s*\|', 1)
                            WHEN memo LIKE '% / %' THEN
                                regexp_extract(memo, '(?i)^(?:Settlement\s+|Guarantee advance\s+)?([^/]+?)\s*/', 1)
                            WHEN match(memo, '^(?:WO-[0-9]+.*-\s+)$') THEN
                                regexp_extract(memo, '(?i)WO-[0-9]+[^-]*-\s*(.+)$', 1)
                            WHEN match(memo, '^(?:\(WO-[0-9]+\)\s+)$') THEN
                                regexp_extract(memo, '(?i)\(WO-[0-9]+\)\s*(.+)$', 1)
                            ELSE ''
                        END
                    ) AS cp_raw
                FROM _ps_entries
                WHERE NOT is_opening
                  AND lowerUTF8(source) NOT IN ('payroll', 'expense claims', 'bank', 'inventory', 'sales', 'cash receipts')
                  AND lowerUTF8(memo) NOT LIKE '%monthly payroll%'
                  AND lowerUTF8(memo) NOT LIKE '%tug overtime%'
                  AND lowerUTF8(memo) NOT LIKE '%overtime%'
                  AND lowerUTF8(memo) NOT LIKE 'accrual -%'
                  AND lowerUTF8(memo) NOT LIKE 'reclass %'
                  AND lowerUTF8(memo) NOT LIKE 'reversal of %'
            )
            SELECT
                entry_number,
                amount,
                preparer_id,
                preparer_name,
                approver_id,
                approver_name,
                cp_raw,
                lowerUTF8(TRIM(regexp_replace(cp_raw, '\s+', ' '))) AS cp_norm
            FROM extracted
            WHERE cp_raw IS NOT NULL AND lengthUTF8(TRIM(cp_raw)) >= 3
            """
        )

        # Aggregate (actor_role, raw_id, raw_name, cp_norm) in SQL — drastically reduces row count!
        cp_agg_rows = con.execute(
            """
            SELECT 'preparer' AS act_role, preparer_id, preparer_name, cp_norm, MIN(cp_raw) AS cp_disp,
                   COUNT(*) AS cnt, SUM(amount) AS amt
            FROM _ps_cp_raw
            WHERE preparer_id <> '' OR preparer_name <> ''
            GROUP BY 2, 3, 4
            UNION ALL
            SELECT 'approver' AS act_role, approver_id, approver_name, cp_norm, MIN(cp_raw) AS cp_disp,
                   COUNT(*) AS cnt, SUM(amount) AS amt
            FROM _ps_cp_raw
            WHERE approver_id <> '' OR approver_name <> ''
            GROUP BY 2, 3, 4
            """
        ).fetchall()

        # Group by (act_role, person_title_norm)
        # role_person_totals[(act_role, title_n)][pk] = total entries
        # role_cp_person[(act_role, title_n)][cp_norm][pk] = (cnt, amt, disp)
        role_person_totals: dict[tuple[str, str], dict[str, int]] = defaultdict(lambda: defaultdict(int))
        role_cp_person: dict[tuple[str, str], dict[str, dict[str, list[Any]]]] = defaultdict(
            lambda: defaultdict(dict)
        )

        for act_role, rid, rname, cp_norm, cp_disp, cnt, amt in cp_agg_rows:
            pk = registry.resolve(rid, rname)
            if not pk:
                continue
            rec = registry.people[pk]
            title_n = norm_text(rec.title)
            if not title_n or title_n == "unknown":
                continue
            # Skip if cp_norm is actually an employee name (payroll settlement)
            if cp_norm in staff_name_lookup:
                continue
            grp = (act_role, title_n)
            cnt_i = int(cnt or 0)
            amt_f = float(amt or 0.0)
            role_person_totals[grp][pk] += cnt_i
            prev = role_cp_person[grp][cp_norm].get(pk)
            if prev is None:
                role_cp_person[grp][cp_norm][pk] = [cnt_i, amt_f, str(cp_disp or cp_norm)]
            else:
                prev[0] += cnt_i
                prev[1] += amt_f

        # Identify anomalous concentrations vs same-role peers
        conc_hits_to_fetch: list[tuple[str, str, str, dict[str, Any]]] = []
        for grp, cp_map in role_cp_person.items():
            act_role, _title_n = grp
            peers = role_person_totals[grp]
            if len(peers) < PERSON_SCREEN_CONCENTRATION_MIN_PEERS:
                continue
            grp_total_entries = sum(peers.values())
            if grp_total_entries <= 0:
                continue

            for cp_norm, p_map in cp_map.items():
                cp_total = sum(v[0] for v in p_map.values())
                if cp_total < PERSON_SCREEN_CONCENTRATION_MIN_ENTRIES:
                    continue
                for pk, (p_cnt, p_amt, cp_disp) in p_map.items():
                    if p_cnt < PERSON_SCREEN_CONCENTRATION_MIN_ENTRIES or p_amt < PERSON_SCREEN_CONCENTRATION_MIN_AMOUNT:
                        continue
                    person_share = p_cnt / cp_total
                    expected_share = peers[pk] / grp_total_entries
                    ratio = person_share / max(expected_share, 0.05)
                    if (
                        person_share >= PERSON_SCREEN_CONCENTRATION_MIN_SHARE
                        and ratio >= PERSON_SCREEN_CONCENTRATION_MIN_RATIO
                    ):
                        hit_info = {
                            "counterparty": known_parties.get(cp_norm, cp_disp),
                            "actor_role": act_role,
                            "person_count": p_cnt,
                            "role_total_count": cp_total,
                            "peer_count": len(peers),
                            "person_share": round(person_share, 4),
                            "expected_peer_share": round(expected_share, 4),
                            "concentration_ratio": round(ratio, 2),
                            "amount": round(p_amt, 2),
                            "entry_numbers": [],
                        }
                        conc_hits_to_fetch.append((pk, act_role, cp_norm, hit_info))

        # Fetch capped sample entry numbers only for flagged concentrations
        if conc_hits_to_fetch:
            # Sort per person by ratio * log1p(amount) and keep top N counterparties
            by_pk: dict[str, list[tuple[str, str, dict[str, Any]]]] = defaultdict(list)
            for pk, act_role, cp_norm, hit_info in conc_hits_to_fetch:
                by_pk[pk].append((act_role, cp_norm, hit_info))

            for pk, items in by_pk.items():
                rec = registry.people[pk]
                items.sort(
                    key=lambda x: (
                        -x[2]["concentration_ratio"],
                        -x[2]["amount"],
                        x[2]["counterparty"],
                    )
                )
                b = conc_data[pk]
                b["flagged_counterparty_count"] = len(items)
                b["max_concentration_ratio"] = max(x[2]["concentration_ratio"] for x in items)
                b["total_entries"] = sum(x[2]["person_count"] for x in items)

                for act_role, cp_norm, hit_info in items[:PERSON_SCREEN_CONCENTRATION_MAX_PAYEES]:
                    id_col = "preparer_id" if act_role == "preparer" else "approver_id"
                    nm_col = "preparer_name" if act_role == "preparer" else "approver_name"
                    e_rows = con.execute(
                        f"""
                        SELECT entry_number, amount
                        FROM _ps_cp_raw
                        WHERE cp_norm = ?
                          AND ({id_col} = ? OR ({id_col} = '' AND lowerUTF8({nm_col}) = lowerUTF8(?)))
                        ORDER BY amount DESC, entry_number ASC
                        LIMIT ?
                        """,
                        [cp_norm, rec.person_id, rec.name, PERSON_SCREEN_MAX_ENTRIES_PER_MEASURE],
                    ).fetchall()
                    hit_info["entry_numbers"] = [str(r[0]) for r in e_rows]
                    b["counterparties"].append(hit_info)
                    for en_s, amt_v in e_rows[:5]:
                        b["entries"].append((float(amt_v or 0.0), str(en_s)))

    # -----------------------------------------------------------------------
    # Assemble Per-Person Rows, Score, Rank & Recommend Decisive Bundle
    # -----------------------------------------------------------------------
    people_rows: list[dict[str, Any]] = []
    for pk, rec in registry.people.items():
        p_rights, _ = _person_rights(rec)
        base_limit, stated_scope, _ = _person_limit_and_scope(rec)

        sa_raw = self_appr_data[pk]
        sa_raw["uncovered_entries"].sort(key=lambda x: (-x[0], -x[1], x[2]))
        sa_entries = _cap_entries([x[2] for x in sa_raw["uncovered_entries"]])
        sa_out = {
            "total_count": sa_raw["total_count"],
            "uncovered_count": sa_raw["uncovered_count"],
            "outside_date_window_count": sa_raw["outside_date_window_count"],
            "outside_date_window_amount": round(sa_raw["outside_date_window_amount"], 2),
            "outside_scope_count": sa_raw["outside_scope_count"],
            "outside_scope_amount": round(sa_raw["outside_scope_amount"], 2),
            "covered_count": sa_raw["covered_count"],
            "uncovered_amount": round(sa_raw["uncovered_amount"], 2),
            "covered_amount": round(sa_raw["covered_amount"], 2),
            "first_uncovered_date": (
                sa_raw["first_uncovered_date"].isoformat() if sa_raw["first_uncovered_date"] else None
            ),
            "last_uncovered_date": (
                sa_raw["last_uncovered_date"].isoformat() if sa_raw["last_uncovered_date"] else None
            ),
            "distinct_payee_count": len(sa_raw["distinct_payees"]),
            "distinct_payees": sorted(sa_raw["distinct_payees"])[:PERSON_SCREEN_MAX_ENTRIES_PER_MEASURE],
            "entry_count": sa_raw["uncovered_count"],
            "entry_numbers": sa_entries,
            "decisive_entry": sa_entries[0] if sa_entries else "",
        }

        ol_raw = limit_scope_data[pk]
        ol_raw["entries"].sort(key=lambda x: (-x[0], -x[1], x[2]))
        ol_entries = _cap_entries([x[2] for x in ol_raw["entries"]])
        ol_out = {
            "role_approval_limit": base_limit,
            "role_scope": stated_scope or "unknown",
            "above_limit_count": ol_raw["above_limit_count"],
            "above_limit_amount": round(ol_raw["above_limit_amount"], 2),
            "non_self_above_limit_count": ol_raw["non_self_above_limit_count"],
            "non_self_above_limit_amount": round(ol_raw["non_self_above_limit_amount"], 2),
            "out_of_scope_count": ol_raw["out_of_scope_count"],
            "out_of_scope_amount": round(ol_raw["out_of_scope_amount"], 2),
            "non_self_out_of_scope_count": ol_raw["non_self_out_of_scope_count"],
            "non_self_out_of_scope_amount": round(ol_raw["non_self_out_of_scope_amount"], 2),
            "entry_count": ol_raw["above_limit_count"] + ol_raw["out_of_scope_count"],
            "entry_numbers": ol_entries,
            "decisive_entry": ol_entries[0] if ol_entries else "",
        }

        ar_raw = access_data[pk]
        ar_raw["entries"].sort(key=lambda x: (-x[0], x[1]))
        ar_entries = _cap_entries([x[1] for x in ar_raw["entries"]])
        ar_out = {
            "count": ar_raw["count"],
            "amount": round(ar_raw["amount"], 2),
            "action_types": sorted(ar_raw["action_types"]),
            "entry_count": ar_raw["count"],
            "entry_numbers": ar_entries,
            "decisive_entry": ar_entries[0] if ar_entries else "",
        }

        rp_raw = rel_party_data[pk]
        rp_raw["entries"].sort(key=lambda x: (-x[0], -x[1], x[2]))
        rp_entries = _cap_entries([x[2] for x in rp_raw["entries"]])
        rp_out = {
            "payee_match_count": rp_raw["payee_match_count"],
            "payee_match_amount": round(rp_raw["payee_match_amount"], 2),
            "disclosed_entities": sorted(rp_raw["disclosed_entities"]),
            "related_party_total_count": rp_raw["related_party_total_count"],
            "related_party_total_amount": round(rp_raw["related_party_total_amount"], 2),
            "active_related_party_count": rp_raw["active_related_party_count"],
            "active_related_party_amount": round(rp_raw["active_related_party_amount"], 2),
            "late_disclosure_count": rp_raw["late_disclosure_count"],
            "late_disclosure_amount": round(rp_raw["late_disclosure_amount"], 2),
            "late_disclosures": rp_raw["late_disclosures"],
            "share_register_match": rp_raw["share_register_match"],
            "share_register_details": rp_raw["share_register_details"],
            "entry_count": (
                rp_raw["payee_match_count"]
                + rp_raw["active_related_party_count"]
                + rp_raw["late_disclosure_count"]
            ),
            "entry_numbers": rp_entries,
            "decisive_entry": rp_entries[0] if rp_entries else "",
        }

        po_raw = payroll_data[pk]
        po_raw["entries"].sort(key=lambda x: (-x[0], -x[1], x[2]))
        po_entries = _cap_entries([x[2] for x in po_raw["entries"]])
        po_out = {
            "post_exit_count": po_raw["post_exit_count"],
            "post_exit_amount": round(po_raw["post_exit_amount"], 2),
            "exit_date": po_raw["exit_date"],
            "exit_entry": po_raw["exit_entry"],
            "gap_count": po_raw["gap_count"],
            "gap_resumed_amount": round(po_raw["gap_resumed_amount"], 2),
            "gaps": po_raw["gaps"],
            "entry_count": po_raw["post_exit_count"] + po_raw["gap_count"],
            "entry_numbers": po_entries,
            "decisive_entry": po_entries[0] if po_entries else "",
        }

        cc_raw = conc_data[pk]
        cc_raw["entries"].sort(key=lambda x: (-x[0], x[1]))
        cc_entries = _cap_entries([x[1] for x in cc_raw["entries"]])
        cc_out = {
            "flagged_counterparty_count": cc_raw["flagged_counterparty_count"],
            "max_concentration_ratio": round(cc_raw["max_concentration_ratio"], 2),
            "total_entries": cc_raw["total_entries"],
            "counterparties": cc_raw["counterparties"],
            "entry_count": cc_raw["total_entries"],
            "entry_numbers": cc_entries,
            "decisive_entry": cc_entries[0] if cc_entries else "",
        }

        measures = {
            "self_approvals": sa_out,
            "over_limit_and_out_of_scope": ol_out,
            "access_rights_mismatch": ar_out,
            "self_or_related_party_payments": rp_out,
            "payroll_oddities": po_out,
            "counterparty_concentration": cc_out,
        }

        opp_score, opp_factors, uncov_score, score_components, total_score, strongest = _score_person(
            rec=rec,
            measures=measures,
            rights=p_rights,
            base_limit=base_limit,
            has_delegation=bool(deleg_by_person.get(pk)),
            sources_touched=len(person_sources.get(pk, set())),
            total_entries_touched=person_volume.get(pk, 0),
            has_disclosure_or_share=bool(rp_out["disclosed_entities"] or rp_out["share_register_match"]),
        )

        # Combine evidence entries prioritizing strongest measure first
        ordered_measures = [strongest] + [m for m in measures if m != strongest] if strongest else list(measures)
        combined_entries: list[str] = []
        for mname in ordered_measures:
            if mname and mname in measures:
                combined_entries.extend(measures[mname].get("entry_numbers") or [])
        evidence_entries = _cap_entries(combined_entries, limit=PERSON_SCREEN_MAX_ENTRIES_PER_MEASURE)

        uncovered_exposure = round(
            sa_out["uncovered_amount"]
            + ol_out["non_self_above_limit_amount"]
            + ol_out["non_self_out_of_scope_amount"]
            + ar_out["amount"]
            + rp_out["payee_match_amount"]
            + rp_out["active_related_party_amount"]
            + rp_out["late_disclosure_amount"]
            + po_out["post_exit_amount"]
            + po_out["gap_resumed_amount"],
            2,
        )

        person_row: dict[str, Any] = {
            "rank": 0,
            "person_id": rec.person_id,
            "employee_id": rec.employee_id,
            "name": rec.name,
            "title": rec.title,
            "department": rec.department,
            "site": rec.site,
            "in_staff_directory": rec.in_staff_directory,
            "appeared_in_ledger": rec.appeared_in_ledger,
            "flagged": bool(total_score >= PERSON_SCREEN_FLAG_THRESHOLD),
            "total_score": total_score,
            "opportunity_score": opp_score,
            "opportunity_factors": opp_factors,
            "uncovered_action_score": uncov_score,
            "score_components": score_components,
            "uncovered_exposure_amount": uncovered_exposure,
            "strongest_measure": strongest,
            "decisive_recommendation": {},
            "evidence_entries": evidence_entries,
            "measures": measures,
        }
        person_row["decisive_recommendation"] = _build_decisive_recommendation(
            person_row, measures, strongest
        )
        people_rows.append(person_row)

    # Deterministic ranking
    people_rows.sort(
        key=lambda r: (
            -r["total_score"],
            -r["uncovered_action_score"],
            -r["uncovered_exposure_amount"],
            r["person_id"],
            r["name"],
        )
    )
    for idx, row in enumerate(people_rows, start=1):
        row["rank"] = idx

    elapsed_s = round(time.perf_counter() - t0, 3)
    flagged_count = sum(1 for r in people_rows if r["flagged"])

    result: dict[str, Any] = {
        "schema_version": "person_screen_v1",
        "dataset_dir": str(ctx.dataset_dir),
        "company_name": ctx.company_name,
        "ledger_rows": ctx.ledger_rows,
        "unique_entries": ctx.unique_entries,
        "total_people": len(people_rows),
        "flagged_count": flagged_count,
        "flag_threshold": PERSON_SCREEN_FLAG_THRESHOLD,
        "runtime_seconds": elapsed_s,
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "resolved_ledger_columns": col_map,
        "measure_status": measure_status,
        "people": people_rows,
    }

    if write_json or output_path is not None:
        dest = resolve_output_path(ctx.dataset_dir, output_path)
        write_person_screen_json(result, dest)
        result["output_path"] = str(dest)

    return result


def resolve_output_path(dataset_dir: Path, output_path: str | Path | None = None) -> Path:
    """Resolve destination path for ``person_screen.json`` next to the scan output."""
    if output_path is not None:
        p = Path(output_path)
        if p.exists() and p.is_dir():
            return p / "person_screen.json"
        if str(output_path).endswith(("/", os.sep)):
            return p / "person_screen.json"
        return p
    # Default: next to {dataset}_leads.json in dataset_dir's parent (e.g. raw_data/person_screen.json)
    return dataset_dir.parent / "person_screen.json"


def write_person_screen_json(result: dict[str, Any], out_path: str | Path) -> Path:
    """Atomically write ``person_screen.json`` to ``out_path``."""
    dest = Path(out_path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".person_screen_", suffix=".tmp", dir=str(dest.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(result, fh, indent=2)
        os.replace(tmp_name, dest)
    finally:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
    return dest


# ---------------------------------------------------------------------------
# Output Adapter: as_leads() in Scanner Dict Shape
# ---------------------------------------------------------------------------


def _typologies_for_person(row: dict[str, Any]) -> list[str]:
    """Derive forensic typology codes from a person's active uncovered measures."""
    m = row["measures"]
    typos: list[str] = ["uncovered_authority"]
    if m["self_approvals"]["uncovered_count"] > 0:
        typos.append("uncovered_self_approval")
    if m["over_limit_and_out_of_scope"]["above_limit_count"] > 0:
        typos.append("authority_limit_no_delegation")
    if m["over_limit_and_out_of_scope"]["out_of_scope_count"] > 0:
        typos.append("authority_scope_breach")
    if m["access_rights_mismatch"]["count"] > 0:
        typos.append("access_rights_violation")
    if m["self_or_related_party_payments"]["payee_match_count"] > 0:
        typos.append("related_party_payment")
    if m["self_or_related_party_payments"]["active_related_party_count"] > 0:
        typos.append("related_party_self_dealing")
    if m["self_or_related_party_payments"]["late_disclosure_count"] > 0:
        typos.append("late_conflict_disclosure")
    if m["self_or_related_party_payments"]["share_register_match"]:
        typos.append("undisclosed_staff_owner_director")
    if m["payroll_oddities"]["post_exit_count"] > 0:
        typos.append("payroll_after_termination")
    if m["payroll_oddities"]["gap_count"] > 0:
        typos.append("payroll_gap_resumed")
    if m["counterparty_concentration"]["flagged_counterparty_count"] > 0:
        typos.append("counterparty_concentration")
    return list(dict.fromkeys(typos))


def _signals_for_person(row: dict[str, Any]) -> list[dict[str, str]]:
    """Build concise, auditable signal dicts matching ``detectors.py``."""
    m = row["measures"]
    signals: list[dict[str, str]] = []

    sa = m["self_approvals"]
    if sa["uncovered_count"] > 0:
        signals.append(
            {
                "code": "UNCOVERED_SELF_APPROVAL",
                "severity": "critical" if sa["outside_date_window_count"] > 0 else "high",
                "summary": (
                    f"{row['name']} self-approved {sa['uncovered_count']} uncovered entry(ies) "
                    f"({sa['outside_date_window_count']} outside all delegation dates, "
                    f"{sa['outside_scope_count']} outside delegation scope; {sa['covered_count']} covered), "
                    f"total ${sa['uncovered_amount']:,.2f} across {sa['distinct_payee_count']} payee(s) "
                    f"({sa['first_uncovered_date']} to {sa['last_uncovered_date']})."
                ),
            }
        )

    ol = m["over_limit_and_out_of_scope"]
    if ol["above_limit_count"] > 0 or ol["out_of_scope_count"] > 0:
        signals.append(
            {
                "code": "UNCOVERED_APPROVAL_AUTHORITY",
                "severity": "high",
                "summary": (
                    f"{row['name']} ({row['title']}, limit={ol['role_approval_limit']}, scope='{ol['role_scope']}') "
                    f"had {ol['above_limit_count']} approval(s) above limit (${ol['above_limit_amount']:,.2f}) "
                    f"and {ol['out_of_scope_count']} out-of-scope approval(s) (${ol['out_of_scope_amount']:,.2f}) "
                    "without a covering delegation."
                ),
            }
        )

    ar = m["access_rights_mismatch"]
    if ar["count"] > 0:
        signals.append(
            {
                "code": "ACCESS_RIGHTS_MISMATCH",
                "severity": "high",
                "summary": (
                    f"{row['name']} performed {ar['count']} ledger action(s) (${ar['amount']:,.2f}) "
                    f"not granted by listed access rights: {', '.join(ar['action_types'])}."
                ),
            }
        )

    rp = m["self_or_related_party_payments"]
    if rp["payee_match_count"] > 0:
        signals.append(
            {
                "code": "PAYEE_MATCHES_EMPLOYEE",
                "severity": "critical",
                "summary": (
                    f"{rp['payee_match_count']} non-payroll payment(s) totaling ${rp['payee_match_amount']:,.2f} "
                    f"list {row['name']} as payee."
                ),
            }
        )
    if rp["active_related_party_count"] > 0:
        signals.append(
            {
                "code": "ACTIVE_RELATED_PARTY_POSTING",
                "severity": "critical",
                "summary": (
                    f"{row['name']} prepared or approved {rp['active_related_party_count']} entry(ies) "
                    f"(${rp['active_related_party_amount']:,.2f}) involving disclosed related party "
                    f"({', '.join(rp['disclosed_entities'])})."
                ),
            }
        )
    if rp["late_disclosure_count"] > 0:
        first_ld = rp["late_disclosures"][0]
        signals.append(
            {
                "code": "LATE_CONFLICT_DISCLOSURE",
                "severity": "high",
                "summary": (
                    f"Disclosed interest in {first_ld['entity']} on {first_ld['filed_on']}, "
                    f"{first_ld['days_late']} day(s) after first posting on {first_ld['first_posting_date']} "
                    f"({rp['late_disclosure_count']} pre-disclosure entries, ${rp['late_disclosure_amount']:,.2f})."
                ),
            }
        )
    if rp["share_register_match"]:
        signals.append(
            {
                "code": "SHARE_REGISTER_STAFF_MATCH",
                "severity": "high",
                "summary": f"{row['name']} matches a holder in the company share register.",
            }
        )

    po = m["payroll_oddities"]
    if po["post_exit_count"] > 0 or po["gap_count"] > 0:
        signals.append(
            {
                "code": "PAYROLL_ODDITY",
                "severity": "critical" if po["post_exit_count"] > 0 else "high",
                "summary": (
                    f"Employee payroll oddity: {po['post_exit_count']} post-exit pay entry(ies) "
                    f"(exit {po['exit_date']}), {po['gap_count']} multi-month gap resumption(s)."
                ),
            }
        )

    cc = m["counterparty_concentration"]
    if cc["flagged_counterparty_count"] > 0:
        top = cc["counterparties"][0]
        signals.append(
            {
                "code": "COUNTERPARTY_CONCENTRATION",
                "severity": "medium",
                "summary": (
                    f"Handled {top['person_count']}/{top['role_total_count']} ({top['person_share']*100:.0f}%) of "
                    f"{top['counterparty']} entries vs {top['expected_peer_share']*100:.0f}% peer baseline "
                    f"({top['concentration_ratio']:.1f}x across {top['peer_count']} peers)."
                ),
            }
        )

    dec = row.get("decisive_recommendation") or {}
    if dec.get("entry_number"):
        signals.append(
            {
                "code": "RECOMMENDED_PBC",
                "severity": "info",
                "summary": (
                    f"Decisive bundle: request {dec.get('document_type', 'entry_change_history')} "
                    f"for {dec['entry_number']} ({dec.get('reason', '')})."
                ),
            }
        )
    return signals


def as_leads(
    screen_result: dict[str, Any],
    *,
    top_n: int = PERSON_SCREEN_DEFAULT_TOP_LEADS,
    min_score: float | None = None,
) -> list[dict[str, Any]]:
    """Convert top flagged people from ``run_person_screen`` into scanner-shaped suspect leads."""
    threshold = PERSON_SCREEN_FLAG_THRESHOLD if min_score is None else float(min_score)
    people = screen_result.get("people") or []
    selected = [p for p in people if float(p.get("total_score", 0.0)) >= threshold and p.get("evidence_entries")]
    selected = selected[: max(0, int(top_n))]

    leads: list[dict[str, Any]] = []
    for idx, row in enumerate(selected, start=1):
        typos = _typologies_for_person(row)
        signals = _signals_for_person(row)
        dec = row.get("decisive_recommendation") or {}
        all_entries = list(row.get("evidence_entries") or [])
        diag: list[str] = []
        if dec.get("entry_number"):
            diag.append(str(dec["entry_number"]))
        for en in all_entries:
            if en not in diag:
                diag.append(en)
            if len(diag) >= 3:
                break

        # Map transparent person score into standard 0-99.5 risk/evoi range while preserving exact rank order
        total_score = float(row["total_score"])
        risk_score = round(min(99.5, 58.0 + 11.5 * math.log1p(total_score)), 1)
        evoi_score = round(min(99.5, 60.0 + 11.8 * math.log1p(total_score)), 1)

        strongest_label = row.get("strongest_measure", "uncovered_authority").replace("_", " ")
        lead = {
            "lead_id": f"ps-{idx:03d}",
            "status": "suspect",
            "title": f"Uncovered Authority Screen: {row['name']} ({strongest_label}, score {total_score:.1f})",
            "primary_person": {
                "person_id": row["person_id"],
                "employee_id": row["employee_id"],
                "name": row["name"],
                "title": row["title"],
                "department": row["department"],
            },
            "related_people": [],
            "entity_name": row["name"],
            "entity_id": row["person_id"],
            "typologies": typos,
            "risk_score": risk_score,
            "evoi_score": evoi_score,
            "exposure_amount": float(row.get("uncovered_exposure_amount", 0.0)),
            "distinct_entry_count": len(all_entries),
            "diagnostic_transaction_ids": diag,
            "all_transaction_ids": all_entries,
            "signals": signals,
            "ap_clerk_trap_warning": None,
            "cleared_reason": None,
            "documents": [],
            "verdict": None,
            "source": "person_screen",
            "person_screen_rank": row["rank"],
            "person_screen_score": total_score,
            "recommended_pbc": {
                "entry_number": dec.get("entry_number", ""),
                "document_type": dec.get("document_type", ""),
                "reason": dec.get("reason", ""),
            },
        }
        leads.append(lead)
    return leads


# ---------------------------------------------------------------------------
# Reopen Candidates: Audit Cleared Leads Against Uncovered Actions
# ---------------------------------------------------------------------------


def _extract_cleared_lead_people(lead: dict[str, Any]) -> list[tuple[str, str, str]]:
    """Extract ``(person_id, employee_id, name)`` candidates from any scanner/loop cleared-lead dict."""
    found: list[tuple[str, str, str]] = []
    pp = lead.get("primary_person")
    if isinstance(pp, dict):
        found.append(
            (
                str(pp.get("person_id") or "").strip(),
                str(pp.get("employee_id") or "").strip(),
                str(pp.get("name") or "").strip(),
            )
        )
    elif isinstance(pp, str) and pp.strip():
        found.append(
            (
                str(lead.get("primary_person_id") or "").strip(),
                str(lead.get("primary_employee_id") or "").strip(),
                pp.strip(),
            )
        )

    acc_name = str(lead.get("accused_person") or "").strip()
    acc_emp = str(lead.get("accused_employee_id") or "").strip()
    if acc_name or acc_emp:
        found.append(("", acc_emp, acc_name))

    if not found and lead.get("entity_name"):
        found.append((str(lead.get("entity_id") or "").strip(), "", str(lead.get("entity_name") or "").strip()))

    return [x for x in found if any(x)]


def _extract_clearing_reason(lead: dict[str, Any]) -> str:
    """Extract the human/model clearing reason across scanner, practice_loop, and final_run shapes."""
    parts: list[str] = []
    for key in (
        "cleared_reason",
        "document_evidence_summary",
        "gate_reason",
        "reason",
        "verdict_reason",
        "summary",
    ):
        val = lead.get(key)
        if isinstance(val, str) and val.strip():
            parts.append(val.strip())
    return " | ".join(dict.fromkeys(parts))


def reopen_candidates(
    cleared_leads: list[dict[str, Any]],
    screen_result: dict[str, Any] | None = None,
    *,
    dataset_dir: str | Path | None = None,
    min_score: float | None = None,
) -> list[dict[str, Any]]:
    """Return cleared leads whose person has uncovered actions not addressed by the clearing reason.

    Examples caught:
      - Lead cleared by pointing at a delegation while the person has self-approvals outside
        every delegation's valid dates or scope.
      - Lead cleared by a disclosure while postings preceded the filing date or the employee
        actively prepared/approved related-party entries.
      - Lead cleared as a routine clerk / third-party wire / benign expense while the person has
        uncovered authority or payroll anomalies the clearing note never addressed.
    """
    if screen_result is None:
        if dataset_dir is None:
            raise ValueError("Provide either screen_result or dataset_dir to reopen_candidates().")
        screen_result = run_person_screen(dataset_dir, write_json=False)

    threshold = PERSON_SCREEN_FLAG_THRESHOLD if min_score is None else float(min_score)
    by_pid: dict[str, dict[str, Any]] = {}
    by_emp: dict[str, dict[str, Any]] = {}
    by_name: dict[str, dict[str, Any]] = {}
    for row in screen_result.get("people") or []:
        if row.get("person_id"):
            by_pid[str(row["person_id"]).lower()] = row
        if row.get("employee_id"):
            by_emp[str(row["employee_id"]).lower()] = row
        if row.get("name"):
            by_name[norm_text(row["name"])] = row

    reopened: list[dict[str, Any]] = []
    seen_pairs: set[tuple[str, str]] = set()

    for lead in cleared_leads:
        if not isinstance(lead, dict):
            continue
        lead_id = str(lead.get("lead_id") or "")
        reason_text = _extract_clearing_reason(lead)
        reason_l = norm_text(reason_text)
        candidates = _extract_cleared_lead_people(lead)

        for pid, emp, name in candidates:
            prow = (
                (by_pid.get(pid.lower()) if pid else None)
                or (by_emp.get(emp.lower()) if emp else None)
                or (by_name.get(norm_text(name)) if name else None)
            )
            if prow is None:
                continue
            if float(prow.get("total_score", 0.0)) < threshold:
                continue
            pair_key = (lead_id, prow["person_id"])
            if pair_key in seen_pairs:
                continue

            m = prow["measures"]
            unaddressed: list[str] = []
            reasons: list[str] = []

            mentions_deleg = any(tok in reason_l for tok in ("delegat", "standing", "period-end", "period end", "authority"))
            mentions_discl = any(tok in reason_l for tok in ("disclos", "outside interest", "conflict"))
            mentions_clerk = any(tok in reason_l for tok in ("clerk", "routine", "passive", "third-party", "third party", "unrelated"))

            # Check each uncovered measure against what the clearing reason actually addressed
            sa = m["self_approvals"]
            if sa["uncovered_count"] > 0:
                # Did the clearing reason explicitly address outside-date / outside-scope self-approvals?
                explicitly_checked = (
                    ("outside" in reason_l and "date" in reason_l and "verified" in reason_l)
                    and any(en.lower() in reason_l for en in sa["entry_numbers"][:5])
                )
                if not explicitly_checked:
                    unaddressed.append("self_approvals")
                    if mentions_deleg:
                        reasons.append(
                            f"Cleared by delegation, but {sa['uncovered_count']} self-approval(s) fall outside "
                            f"valid delegation dates ({sa['outside_date_window_count']}) or scope "
                            f"({sa['outside_scope_count']}); e.g. {sa['decisive_entry']}."
                        )
                    else:
                        reasons.append(
                            f"Clearing reason did not address {sa['uncovered_count']} uncovered self-approval(s) "
                            f"totaling ${sa['uncovered_amount']:,.2f} (e.g. {sa['decisive_entry']})."
                        )

            ol = m["over_limit_and_out_of_scope"]
            if ol["non_self_above_limit_count"] > 0 or ol["non_self_out_of_scope_count"] > 0:
                unaddressed.append("over_limit_and_out_of_scope")
                reasons.append(
                    f"Uncovered approvals above limit ({ol['non_self_above_limit_count']}) or outside scope "
                    f"({ol['non_self_out_of_scope_count']}) with no active delegation (e.g. {ol['decisive_entry']})."
                )

            ar = m["access_rights_mismatch"]
            if ar["count"] > 0:
                unaddressed.append("access_rights_mismatch")
                reasons.append(
                    f"Performed {ar['count']} ledger action(s) outside listed access rights "
                    f"({', '.join(ar['action_types'])}); not addressed by clearing reason."
                )

            rp = m["self_or_related_party_payments"]
            if rp["payee_match_count"] > 0:
                unaddressed.append("self_or_related_party_payments")
                reasons.append(
                    f"{rp['payee_match_count']} non-payroll payment(s) directly to {prow['name']} not addressed."
                )
            elif rp["active_related_party_count"] > 0 or rp["late_disclosure_count"] > 0:
                unaddressed.append("self_or_related_party_payments")
                if mentions_discl:
                    reasons.append(
                        f"Cleared by disclosure, but {rp['late_disclosure_count']} posting(s) preceded the filing date "
                        f"and person actively acted on {rp['active_related_party_count']} related-party entry(ies)."
                    )
                else:
                    reasons.append(
                        f"Late disclosure ({rp['late_disclosure_count']} pre-filing entries) or active role "
                        f"({rp['active_related_party_count']} entries) on related party not addressed."
                    )

            po = m["payroll_oddities"]
            if po["post_exit_count"] > 0 or po["gap_count"] > 0:
                unaddressed.append("payroll_oddities")
                reasons.append(
                    f"Payroll oddities ({po['post_exit_count']} post-exit, {po['gap_count']} gap-resumed) not addressed."
                )

            # Note if only counterparty concentration fired and clearing explicitly proved third-party benignity
            cc = m["counterparty_concentration"]
            if not unaddressed and cc["flagged_counterparty_count"] > 0 and not mentions_clerk:
                unaddressed.append("counterparty_concentration")
                reasons.append(
                    f"Anomalous counterparty handling concentration ({cc['max_concentration_ratio']:.1f}x peers) not addressed."
                )

            if not unaddressed:
                continue

            seen_pairs.add(pair_key)
            lead_shape = as_leads({"people": [prow]}, top_n=1, min_score=0.0)
            reopened.append(
                {
                    "original_lead_id": lead_id,
                    "original_title": str(lead.get("title") or ""),
                    "original_cleared_reason": reason_text,
                    "person": {
                        "person_id": prow["person_id"],
                        "employee_id": prow["employee_id"],
                        "name": prow["name"],
                        "title": prow["title"],
                        "department": prow["department"],
                    },
                    "person_rank": prow["rank"],
                    "person_score": prow["total_score"],
                    "unaddressed_measures": list(dict.fromkeys(unaddressed)),
                    "reopen_reason": " ".join(reasons),
                    "uncovered_entry_numbers": prow["evidence_entries"],
                    "recommended_pbc": prow["decisive_recommendation"],
                    "reopened_lead": lead_shape[0] if lead_shape else None,
                }
            )

    reopened.sort(key=lambda x: (-x["person_score"], x["person_rank"], x["original_lead_id"]))
    return reopened


# ---------------------------------------------------------------------------
# ClickHouse Store Integration (Parameterized SQL & Validated Identifiers Only)
# ---------------------------------------------------------------------------


def ensure_person_screen_table(client: Any, database: str | None = None) -> str:
    """Idempotently create ``{database}.person_screen`` partitioned by ``dataset_id``."""
    from forensics.store.config import DEFAULT_DATABASE, validate_database_name

    db = validate_database_name(database or DEFAULT_DATABASE)
    client.command(f"CREATE DATABASE IF NOT EXISTS {db}")
    client.command(PERSON_SCREEN_DDL.format(db=db))
    return f"{db}.{PERSON_SCREEN_TABLE}"


def build_person_screen_ch_rows(
    screen_result: dict[str, Any],
    dataset_id: str,
    *,
    created_at: datetime | None = None,
) -> list[list[Any]]:
    """Map ``run_person_screen`` output into typed rows for ``audit_clue.person_screen``."""
    from forensics.store.config import validate_partition_key

    ds = validate_partition_key(dataset_id, field_name="dataset_id")
    ts = created_at or datetime.now(timezone.utc)
    rows: list[list[Any]] = []
    for p in screen_result.get("people") or []:
        m = p["measures"]
        sa = m["self_approvals"]
        ol = m["over_limit_and_out_of_scope"]
        ar = m["access_rights_mismatch"]
        rp = m["self_or_related_party_payments"]
        po = m["payroll_oddities"]
        cc = m["counterparty_concentration"]
        dec = p.get("decisive_recommendation") or {}
        rows.append(
            [
                ds,
                int(p["rank"]),
                str(p["person_id"]),
                str(p["employee_id"]),
                str(p["name"]),
                str(p["title"]),
                str(p["department"]),
                1 if p["flagged"] else 0,
                float(p["total_score"]),
                float(p["opportunity_score"]),
                float(p["uncovered_action_score"]),
                int(sa["uncovered_count"]),
                int(sa["covered_count"]),
                float(sa["uncovered_amount"]),
                int(ol["above_limit_count"]),
                int(ol["out_of_scope_count"]),
                int(ar["count"]),
                int(rp["payee_match_count"] + rp["active_related_party_count"]),
                int(rp["late_disclosure_count"]),
                1 if rp["share_register_match"] else 0,
                int(po["post_exit_count"] + po["gap_count"]),
                int(cc["flagged_counterparty_count"]),
                str(p.get("strongest_measure") or ""),
                str(dec.get("entry_number") or ""),
                str(dec.get("document_type") or ""),
                str(dec.get("reason") or ""),
                [str(e) for e in (p.get("evidence_entries") or [])],
                json.dumps(m, separators=(",", ":")),
                ts,
            ]
        )
    return rows


def load_person_screen_to_clickhouse(
    screen_result: dict[str, Any],
    dataset_id: str,
    *,
    database: str | None = None,
    client: Any | None = None,
) -> dict[str, Any]:
    """Idempotently replace one ``dataset_id`` partition in ``audit_clue.person_screen``."""
    from forensics.store.config import DEFAULT_DATABASE, validate_database_name, validate_partition_key
    from forensics.store.schema import get_store_client

    db = validate_database_name(database or DEFAULT_DATABASE)
    ds = validate_partition_key(dataset_id, field_name="dataset_id")
    if client is None:
        env_path = os.environ.get("AUDIT_CLUE_ENV_PATH", "").strip()
        if env_path and Path(env_path).is_file():
            try:
                from dotenv import load_dotenv

                load_dotenv(env_path, override=False)
            except ImportError:
                pass
    ch = client or get_store_client()

    full_table = ensure_person_screen_table(ch, db)
    # Partition key is strictly validated against SAFE_PARTITION_KEY_RE ([A-Za-z0-9._-]+).
    ch.command(f"ALTER TABLE {db}.{PERSON_SCREEN_TABLE} DROP PARTITION '{ds}'")

    ch_rows = build_person_screen_ch_rows(screen_result, ds)
    if ch_rows:
        ch.insert(full_table, ch_rows, column_names=list(PERSON_SCREEN_COLUMNS))

    return {
        "table": full_table,
        "dataset_id": ds,
        "rows_inserted": len(ch_rows),
        "flagged_rows": sum(1 for r in ch_rows if r[7] == 1),
    }


def query_person_screen(
    client: Any,
    dataset_id: str,
    *,
    limit: int = 30,
    flagged_only: bool = False,
    database: str | None = None,
) -> list[dict[str, Any]]:
    """Read ranked person-screen rows from ClickHouse using strictly parameterized SQL."""
    from forensics.store.config import DEFAULT_DATABASE, validate_database_name, validate_partition_key

    db = validate_database_name(database or DEFAULT_DATABASE)
    ds = validate_partition_key(dataset_id, field_name="dataset_id")
    lim = max(1, min(int(limit), 5000))
    flag_min = 1 if flagged_only else 0

    sql = (
        f"SELECT rank, person_id, employee_id, name, title, department, flagged, "
        f"total_score, opportunity_score, uncovered_action_score, "
        f"uncovered_self_approvals, covered_self_approvals, above_limit_count, out_of_scope_count, "
        f"access_mismatch_count, related_party_count, late_disclosure_count, share_register_match, "
        f"payroll_oddity_count, concentration_count, strongest_measure, decisive_entry, "
        f"decisive_document_type, decisive_reason "
        f"FROM {db}.{PERSON_SCREEN_TABLE} "
        f"WHERE dataset_id = {{ds:String}} AND flagged >= {{flag_min:UInt8}} "
        f"ORDER BY rank ASC LIMIT {{lim:UInt32}}"
    )
    res = client.query(sql, parameters={"ds": ds, "flag_min": flag_min, "lim": lim})
    cols = list(res.column_names)
    return [dict(zip(cols, r)) for r in res.result_rows]


# ---------------------------------------------------------------------------
# CLI Entrypoint
# ---------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    """Run the per-person authority screen, write ``person_screen.json``, and optionally load ClickHouse."""
    parser = argparse.ArgumentParser(
        description="Deterministic per-person authority & uncovered-action screen (zero model calls)."
    )
    parser.add_argument("--dataset", required=True, help="Path to dataset directory (or name under raw_data/).")
    parser.add_argument("--out", default=None, help="Output path for person_screen.json (default: next to scan output).")
    parser.add_argument("--no-write", action="store_true", help="Do not write person_screen.json to disk.")
    parser.add_argument("--top", type=int, default=15, help="Number of top ranked people to print (default: 15).")
    parser.add_argument("--load-clickhouse", action="store_true", help="Load rows into ClickHouse audit_clue.person_screen.")
    parser.add_argument("--dataset-id", default=None, help="ClickHouse partition dataset_id (defaults to dataset folder name).")
    parser.add_argument("--database", default=None, help="ClickHouse database name (default: audit_clue).")
    args = parser.parse_args(argv)

    result = run_person_screen(args.dataset, output_path=args.out, write_json=not args.no_write)
    print(
        f"Person screen: {result['company_name'] or Path(result['dataset_dir']).name} | "
        f"ledger={result['ledger_rows']:,} lines ({result['unique_entries']:,} entries) | "
        f"people={result['total_people']} | flagged={result['flagged_count']} | "
        f"runtime={result['runtime_seconds']:.3f}s"
    )
    if result.get("output_path"):
        print(f"Wrote: {result['output_path']}")

    print("\nMeasure resolution:")
    for mname, st in result["measure_status"].items():
        note = f" ({st['reason']})" if st.get("reason") else ""
        print(f"  - {mname}: {st['status']}{note}")

    print(f"\nTop {min(args.top, len(result['people']))} ranked people:")
    for row in result["people"][: args.top]:
        sa = row["measures"]["self_approvals"]
        ol = row["measures"]["over_limit_and_out_of_scope"]
        dec = row["decisive_recommendation"]
        flag_tag = "FLAG" if row["flagged"] else "----"
        print(
            f"  #{row['rank']:>3d} [{flag_tag}] {row['name']} ({row['person_id']}, {row['title']}) "
            f"score={row['total_score']:.2f} (opp={row['opportunity_score']:.2f} x uncov={row['uncovered_action_score']:.2f}) | "
            f"self_uncov={sa['uncovered_count']}/{sa['total_count']} (out_dt={sa['outside_date_window_count']}, out_sc={sa['outside_scope_count']}) "
            f"lim={ol['above_limit_count']} scope={ol['out_of_scope_count']} | "
            f"strongest={row['strongest_measure'] or '-'} decisive={dec.get('entry_number') or '-'}"
        )

    if args.load_clickhouse:
        ds_id = args.dataset_id or Path(result["dataset_dir"]).name
        ch_summary = load_person_screen_to_clickhouse(result, ds_id, database=args.database)
        print(
            f"\nClickHouse loaded: {ch_summary['table']} partition={ch_summary['dataset_id']} "
            f"rows={ch_summary['rows_inserted']} (flagged={ch_summary['flagged_rows']})"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
