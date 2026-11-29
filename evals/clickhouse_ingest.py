#!/usr/bin/env python3
"""ClickHouse Cloud / local Docker ingestion for Cortea Audit Clue datasets.

Overview:
    Ingests a Cortea dataset (`practice` or `final`) from `raw_data/{dataset}/`
    into typed, partitioned `MergeTree` tables in ClickHouse (`audit_clue.*`).
    Designed to be 100% ClickHouse Cloud compatible (standard MergeTree, no
    local filesystem SQL functions) and idempotent via `PARTITION BY dataset`
    (`ALTER TABLE ... DROP PARTITION` before inserting).

Use Cases:
    - Populating ClickHouse Cloud with the Practice training dataset (`107,929`
      ledger lines + 13 corporate records tables) so both teammates and evals
      query ClickHouse Cloud as the single analytical source of truth.
    - Populating Sunday's ~1M-row Final dataset (`--dataset final`) using fast
      batched inserts (`50,000` rows/batch) and running verification queries.
    - Running a built-in Control-Breach Matrix & single-entry drill-down
      verification check (`--verify`) to measure ClickHouse Cloud latency.
"""

from __future__ import annotations

import argparse
import csv
import gzip
import os
import sys
import time
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

import clickhouse_connect

APP_ROOT = Path(__file__).resolve().parent.parent
if str(APP_ROOT) not in sys.path:
    sys.path.insert(0, str(APP_ROOT))

from forensics.case_schema import LEDGER_FIELDS, resolve_headers  # noqa: E402

# ---------------------------------------------------------------------------
# Centralized ClickHouse Configuration
# ---------------------------------------------------------------------------
import json
import re

DEFAULT_DATABASE = "audit_clue"
LEDGER_BATCH_SIZE = 25_000
DATASET_ID_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_-]{1,63}$")
_DATE_FMTS = ("%Y-%m-%d", "%m/%d/%Y", "%d.%m.%Y", "%Y/%m/%d", "%d/%m/%Y", "%d %b %Y", "%B %d, %Y")
_PERSON_ID_PAREN_RE = re.compile(r"\(([A-Za-z][A-Za-z0-9._-]{0,12}\d+)\)")


def load_env_files() -> None:
    """Load gitignored `.env` files walking upward (handles clones and git worktrees)."""
    candidates: list[Path] = []
    cur = APP_ROOT
    for _ in range(6):
        candidates.append(cur / ".env")
        if cur.parent == cur:
            break
        cur = cur.parent
    for env_path in candidates:
        if not env_path.is_file():
            continue
        for raw_line in env_path.read_text(encoding="utf-8", errors="replace").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, val = line.split("=", 1)
            key = key.strip()
            val = val.strip().strip('"').strip("'")
            if key and key not in os.environ:
                os.environ[key] = val


def get_clickhouse_client(
    *,
    database: str | None = None,
    connect_timeout: int = 15,
    send_receive_timeout: int = 120,
) -> clickhouse_connect.driver.Client:
    """Create a ClickHouse client from env vars (works for both Cloud :8443 and local Docker :8123).

    Interactive callers (the API's entry drill-down) pass short timeouts; batch ingest keeps the defaults."""
    load_env_files()
    host = os.environ.get("CLICKHOUSE_HOST", "").strip()
    if not host:
        url = os.environ.get("CLICKHOUSE_URL", "").strip()
        if url:
            clean = url.replace("https://", "").replace("http://", "").rstrip("/")
            host = clean.split(":")[0]
    if not host:
        raise RuntimeError("CLICKHOUSE_HOST (or CLICKHOUSE_URL) is not set in environment or .env")

    port = int(os.environ.get("CLICKHOUSE_PORT", "8443").strip() or "8443")
    user = os.environ.get("CLICKHOUSE_USER", "default").strip() or "default"
    password = os.environ.get("CLICKHOUSE_PASSWORD", "")
    secure_env = os.environ.get("CLICKHOUSE_SECURE", "").strip().lower()
    secure = (port == 8443) if not secure_env else (secure_env in {"1", "true", "yes"})

    kwargs: dict[str, Any] = {
        "host": host,
        "port": port,
        "username": user,
        "password": password,
        "secure": secure,
        "connect_timeout": connect_timeout,
        "send_receive_timeout": send_receive_timeout,
    }
    if database:
        kwargs["database"] = database
    return clickhouse_connect.get_client(**kwargs)


def _parse_date(raw: str | None, *, preferred_fmt: str | None = None) -> date | None:
    val = str(raw or "").strip()
    if not val or val in {"-", "N/A", "none", "null"}:
        return None
    fmts = (preferred_fmt, *_DATE_FMTS) if preferred_fmt else _DATE_FMTS
    for fmt in fmts:
        if not fmt:
            continue
        try:
            return datetime.strptime(val, fmt).date()
        except ValueError:
            continue
    return None


def detect_ledger_date_format(ledger_path: Path, case_dir: Path | None = None) -> str | None:
    """Detect unambiguous ledger date format from `case.json` or the first 3,000 ledger rows."""
    if case_dir is not None:
        case_meta_path = case_dir / "case.json"
        if case_meta_path.is_file():
            try:
                meta = json.loads(case_meta_path.read_text(encoding="utf-8"))
                fmt = str(meta.get("ledger_date_format") or "").strip()
                if fmt:
                    return fmt
            except (OSError, json.JSONDecodeError):
                pass

    samples: list[str] = []
    with gzip.open(ledger_path, "rt", encoding="utf-8", errors="replace", newline="") as fh:
        reader = csv.DictReader(fh)
        col_map = resolve_headers(list(reader.fieldnames or ()), LEDGER_FIELDS)
        c_date = col_map.get("Posting date", "Posting date")
        for idx, row in enumerate(reader):
            val = _safe_str(row.get(c_date))
            if val:
                samples.append(val)
            if idx >= 3000:
                break

    if not samples:
        return None
    if any("." in s and len(s.split(".")) == 3 for s in samples):
        return "%d.%m.%Y"
    if any("-" in s and len(s.split("-")[0]) == 4 for s in samples):
        return "%Y-%m-%d"
    slash_samples = [s.split("/") for s in samples if s.count("/") == 2]
    if slash_samples:
        if any(len(p[0]) == 4 for p in slash_samples):
            return "%Y/%m/%d"
        first_gt12 = any(p[0].isdigit() and int(p[0]) > 12 for p in slash_samples)
        second_gt12 = any(p[1].isdigit() and int(p[1]) > 12 for p in slash_samples)
        if first_gt12 and not second_gt12:
            return "%d/%m/%Y"
        if second_gt12 and not first_gt12:
            return "%m/%d/%Y"
    return None


def _parse_decimal(raw: str | None) -> Decimal:
    val = str(raw or "").strip().replace(",", "")
    if not val:
        return Decimal("0.00")
    try:
        return Decimal(val)
    except InvalidOperation:
        return Decimal("0.00")


def _safe_str(val: Any) -> str:
    return "" if val is None else str(val).strip()


# ---------------------------------------------------------------------------
# Typed MergeTree DDL (100% ClickHouse Cloud Compatible)
# ---------------------------------------------------------------------------
TABLE_DDLS: dict[str, str] = {
    "ledger": """
        CREATE TABLE IF NOT EXISTS {db}.ledger (
            dataset LowCardinality(String),
            entry_number String,
            line UInt32,
            line_id String,
            parent_line_id String,
            posting_date Date,
            posting_date_raw String,
            source LowCardinality(String),
            document_number String,
            memo String,
            account LowCardinality(String),
            debit Decimal(18, 2),
            credit Decimal(18, 2),
            preparer String,
            approver String,
            status LowCardinality(String),
            company LowCardinality(String),
            company_code LowCardinality(String),
            preparer_id String,
            approver_id String
        )
        ENGINE = MergeTree()
        PARTITION BY dataset
        ORDER BY (dataset, source, posting_date, entry_number, line)
    """,
    "staff": """
        CREATE TABLE IF NOT EXISTS {db}.staff (
            dataset LowCardinality(String),
            person_id String,
            employee_no String,
            name String,
            title String,
            department LowCardinality(String),
            site LowCardinality(String),
            manager String
        )
        ENGINE = MergeTree()
        PARTITION BY dataset
        ORDER BY (dataset, employee_no, person_id)
    """,
    "suppliers": """
        CREATE TABLE IF NOT EXISTS {db}.suppliers (
            dataset LowCardinality(String),
            supplier_id String,
            name String,
            category LowCardinality(String),
            city String
        )
        ENGINE = MergeTree()
        PARTITION BY dataset
        ORDER BY (dataset, supplier_id)
    """,
    "customers": """
        CREATE TABLE IF NOT EXISTS {db}.customers (
            dataset LowCardinality(String),
            customer_id String,
            name String,
            city String
        )
        ENGINE = MergeTree()
        PARTITION BY dataset
        ORDER BY (dataset, customer_id)
    """,
    "disclosures": """
        CREATE TABLE IF NOT EXISTS {db}.disclosures (
            dataset LowCardinality(String),
            filed_on Nullable(Date),
            filed_on_raw String,
            employee String,
            supplier String,
            supplier_id String,
            nature String,
            employee_name String,
            person_id String
        )
        ENGINE = MergeTree()
        PARTITION BY dataset
        ORDER BY (dataset, person_id, supplier_id, filed_on_raw)
    """,
    "delegations": """
        CREATE TABLE IF NOT EXISTS {db}.delegations (
            dataset LowCardinality(String),
            from_raw String,
            to_raw String,
            valid_from Nullable(Date),
            valid_to Nullable(Date),
            valid_from_raw String,
            valid_to_raw String,
            scope String,
            from_name String,
            from_id String,
            to_name String,
            to_id String
        )
        ENGINE = MergeTree()
        PARTITION BY dataset
        ORDER BY (dataset, to_id, valid_from_raw)
    """,
    "authority_matrix": """
        CREATE TABLE IF NOT EXISTS {db}.authority_matrix (
            dataset LowCardinality(String),
            role String,
            title String,
            approval_limit String,
            scope String
        )
        ENGINE = MergeTree()
        PARTITION BY dataset
        ORDER BY (dataset, role, title)
    """,
    "access_rights": """
        CREATE TABLE IF NOT EXISTS {db}.access_rights (
            dataset LowCardinality(String),
            role String,
            title String,
            right_name String
        )
        ENGINE = MergeTree()
        PARTITION BY dataset
        ORDER BY (dataset, role, title, right_name)
    """,
    "item_master": """
        CREATE TABLE IF NOT EXISTS {db}.item_master (
            dataset LowCardinality(String),
            item String,
            description String,
            unit String,
            standard_cost String,
            stocked_at String,
            reorder_quantity String
        )
        ENGINE = MergeTree()
        PARTITION BY dataset
        ORDER BY (dataset, item)
    """,
    "opening_items": """
        CREATE TABLE IF NOT EXISTS {db}.opening_items (
            dataset LowCardinality(String),
            item_type String,
            party String,
            document String,
            document_date String,
            amount String,
            settled_by String
        )
        ENGINE = MergeTree()
        PARTITION BY dataset
        ORDER BY (dataset, item_type, document)
    """,
    "trial_balance": """
        CREATE TABLE IF NOT EXISTS {db}.trial_balance (
            dataset LowCardinality(String),
            period String,
            account String,
            opening_balance String,
            debits String,
            credits String,
            closing_balance String
        )
        ENGINE = MergeTree()
        PARTITION BY dataset
        ORDER BY (dataset, period, account)
    """,
}


_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")


def validate_sql_identifier(value: str, label: str = "identifier") -> str:
    """Validate a ClickHouse database or table identifier against a strict allowlist."""
    cleaned = value.strip()
    if not _IDENT_RE.match(cleaned):
        raise ValueError(f"Unsafe ClickHouse {label}: {value!r}")
    return cleaned


def ensure_schema(client: clickhouse_connect.driver.Client, db: str) -> None:
    """Create database and all typed MergeTree tables if they do not exist."""
    safe_db = validate_sql_identifier(db, "database")
    client.command(f"CREATE DATABASE IF NOT EXISTS {safe_db}")
    for ddl in TABLE_DDLS.values():
        client.command(ddl.format(db=safe_db))


def _drop_dataset_partition(client: clickhouse_connect.driver.Client, db: str, table: str, dataset: str) -> None:
    """Idempotently replace one dataset partition without affecting other datasets."""
    safe_db = validate_sql_identifier(db, "database")
    safe_table = validate_sql_identifier(table, "table")
    if not DATASET_ID_RE.match(dataset):
        raise ValueError(f"Unsafe dataset identifier: {dataset!r}")
    client.command(f"ALTER TABLE {safe_db}.{safe_table} DROP PARTITION '{dataset}'")


def ingest_ledger(
    client: clickhouse_connect.driver.Client,
    db: str,
    dataset: str,
    *,
    case_dir: Path | None = None,
) -> tuple[int, float]:
    """Stream `{case_dir or raw_data/dataset}/ledger.csv.gz` into `{db}.ledger` in batches."""
    if case_dir is not None:
        ledger_path = case_dir / "ledger.csv.gz"
    else:
        from forensics.records_parser import RAW_DATA_DIR

        ledger_path = RAW_DATA_DIR / dataset / "ledger.csv.gz"
    if not ledger_path.is_file():
        raise FileNotFoundError(f"Ledger not found: {ledger_path}")

    _drop_dataset_partition(client, db, "ledger", dataset)

    cols = [
        "dataset",
        "entry_number",
        "line",
        "line_id",
        "parent_line_id",
        "posting_date",
        "posting_date_raw",
        "source",
        "document_number",
        "memo",
        "account",
        "debit",
        "credit",
        "preparer",
        "approver",
        "status",
        "company",
        "company_code",
        "preparer_id",
        "approver_id",
    ]
    t0 = time.perf_counter()
    batch: list[list[Any]] = []
    total_rows = 0

    date_fmt = detect_ledger_date_format(ledger_path, case_dir=case_dir)
    with gzip.open(ledger_path, "rt", encoding="utf-8", errors="replace", newline="") as fh:
        reader = csv.DictReader(fh)
        col_map = resolve_headers(list(reader.fieldnames or ()), LEDGER_FIELDS)
        c_eno = col_map.get("Entry number", "Entry number")
        c_line = col_map.get("Line", "Line")
        c_lid = col_map.get("Line ID", "Line ID")
        c_plid = col_map.get("Parent line ID", "Parent line ID")
        c_pdate = col_map.get("Posting date", "Posting date")
        c_src = col_map.get("Source", "Source")
        c_doc = col_map.get("Document number", "Document number")
        c_memo = col_map.get("Memo", "Memo")
        c_acct = col_map.get("Account", "Account")
        c_dr = col_map.get("Debit", "Debit")
        c_cr = col_map.get("Credit", "Credit")
        c_prep = col_map.get("Preparer", "Preparer")
        c_app = col_map.get("Approver", "Approver")
        c_stat = col_map.get("Status", "Status")
        c_co = col_map.get("Company", "Company")
        c_coc = col_map.get("Company code", "Company code")
        c_pid = col_map.get("Preparer ID", "Preparer ID")
        c_aid = col_map.get("Approver ID", "Approver ID")
        for row in reader:
            raw_date = _safe_str(row.get(c_pdate))
            parsed_date = _parse_date(raw_date, preferred_fmt=date_fmt) or date(1970, 1, 1)
            line_str = _safe_str(row.get(c_line))
            line_num = int(line_str) if line_str.isdigit() else 0
            batch.append(
                [
                    dataset,
                    _safe_str(row.get(c_eno)),
                    line_num,
                    _safe_str(row.get(c_lid)),
                    _safe_str(row.get(c_plid)),
                    parsed_date,
                    raw_date,
                    _safe_str(row.get(c_src)),
                    _safe_str(row.get(c_doc)),
                    _safe_str(row.get(c_memo)),
                    _safe_str(row.get(c_acct)),
                    _parse_decimal(row.get(c_dr)),
                    _parse_decimal(row.get(c_cr)),
                    _safe_str(row.get(c_prep)),
                    _safe_str(row.get(c_app)),
                    _safe_str(row.get(c_stat)),
                    _safe_str(row.get(c_co)),
                    _safe_str(row.get(c_coc)),
                    _safe_str(row.get(c_pid)),
                    _safe_str(row.get(c_aid)),
                ]
            )
            if len(batch) >= LEDGER_BATCH_SIZE:
                client.insert(f"{db}.ledger", batch, column_names=cols)
                total_rows += len(batch)
                batch.clear()

    if batch:
        client.insert(f"{db}.ledger", batch, column_names=cols)
        total_rows += len(batch)

    return total_rows, round(time.perf_counter() - t0, 2)


def _load_records_from_dir(case_dir: Path) -> dict[str, Any]:
    """Parse Cortea-format records/ CSVs from an arbitrary case directory."""
    import forensics.records_parser as rp

    records_dir = case_dir / "records"
    if not records_dir.is_dir():
        raise FileNotFoundError(f"records/ directory not found under {case_dir}")

    def _csv_rows(rel_candidates: tuple[str, ...]) -> list[dict[str, Any]]:
        for rel in rel_candidates:
            p = records_dir / rel
            if p.is_file():
                raw_lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
                start = 0
                for i, ln in enumerate(raw_lines):
                    if not ln.strip():
                        start = i + 1
                        break
                if start >= len(raw_lines):
                    start = 0
                reader = csv.DictReader(raw_lines[start:])
                return [{(k or "").strip(): (v or "").strip() for k, v in r.items()} for r in reader if r]
        return []

    def _parse_person(raw: str) -> tuple[str, str]:
        m = _PERSON_ID_PAREN_RE.search(raw or "")
        pid = m.group(1) if m else ""
        name = _PERSON_ID_PAREN_RE.sub("", raw or "").strip()
        return name, pid

    disclosures = _csv_rows(("disclosures/all.csv",))
    for d in disclosures:
        en, ep = _parse_person(d.get("Employee", ""))
        d.setdefault("employee_name", en)
        d.setdefault("person_id", ep)

    delegations = _csv_rows(("delegations/all.csv",))
    for d in delegations:
        fn, fp = _parse_person(d.get("From", ""))
        tn, tp = _parse_person(d.get("To", ""))
        d.setdefault("from_name", fn)
        d.setdefault("from_id", fp)
        d.setdefault("to_name", tn)
        d.setdefault("to_id", tp)

    tb_map: dict[str, list[dict[str, Any]]] = {}
    tb_dir = records_dir / "trial_balance"
    if tb_dir.is_dir():
        for p in sorted(tb_dir.glob("*.csv")):
            tb_map[p.stem] = _csv_rows((f"trial_balance/{p.name}",))

    return {
        "staff": _csv_rows(("company/staff-directory.csv",)),
        "suppliers": _csv_rows(("company/supplier-list.csv",)),
        "customers": _csv_rows(("company/customer-list.csv",)),
        "disclosures": disclosures,
        "delegations": delegations,
        "authority_matrix": _csv_rows(("company/authority-matrix.csv", "authority_matrix/all.csv")),
        "access_rights": _csv_rows(("company/access-rights.csv", "access_rights/all.csv")),
        "item_master": _csv_rows(("item_master/list.csv",)),
        "opening_items": _csv_rows(("opening_items/all.csv",)),
        "trial_balances": tb_map,
    }


def ingest_records(
    client: clickhouse_connect.driver.Client,
    db: str,
    dataset: str,
    *,
    case_dir: Path | None = None,
) -> dict[str, int]:
    """Ingest corporate records tables from `{case_dir or raw_data/dataset}/records/` into ClickHouse."""
    if case_dir is not None:
        records = _load_records_from_dir(case_dir)
    else:
        from forensics.records_parser import load_records

        records = load_records(dataset)
    counts: dict[str, int] = {}

    def _load_table(table: str, cols: list[str], rows: list[list[Any]]) -> None:
        _drop_dataset_partition(client, db, table, dataset)
        if rows:
            client.insert(f"{db}.{table}", rows, column_names=cols)
        counts[table] = len(rows)

    _load_table(
        "staff",
        ["dataset", "person_id", "employee_no", "name", "title", "department", "site", "manager"],
        [
            [
                dataset,
                _safe_str(r.get("Person ID")),
                _safe_str(r.get("Employee no")),
                _safe_str(r.get("Name")),
                _safe_str(r.get("Title")),
                _safe_str(r.get("Department")),
                _safe_str(r.get("Site")),
                _safe_str(r.get("Manager")),
            ]
            for r in records["staff"]
        ],
    )
    _load_table(
        "suppliers",
        ["dataset", "supplier_id", "name", "category", "city"],
        [
            [dataset, _safe_str(r.get("Supplier ID")), _safe_str(r.get("Name")), _safe_str(r.get("Category")), _safe_str(r.get("City"))]
            for r in records["suppliers"]
        ],
    )
    _load_table(
        "customers",
        ["dataset", "customer_id", "name", "city"],
        [
            [dataset, _safe_str(r.get("Customer ID")), _safe_str(r.get("Name")), _safe_str(r.get("City"))]
            for r in records["customers"]
        ],
    )
    _load_table(
        "disclosures",
        ["dataset", "filed_on", "filed_on_raw", "employee", "supplier", "supplier_id", "nature", "employee_name", "person_id"],
        [
            [
                dataset,
                _parse_date(r.get("Filed on")),
                _safe_str(r.get("Filed on")),
                _safe_str(r.get("Employee")),
                _safe_str(r.get("Supplier")),
                _safe_str(r.get("Supplier ID")),
                _safe_str(r.get("Nature")),
                _safe_str(r.get("employee_name")),
                _safe_str(r.get("person_id")),
            ]
            for r in records["disclosures"]
        ],
    )
    _load_table(
        "delegations",
        ["dataset", "from_raw", "to_raw", "valid_from", "valid_to", "valid_from_raw", "valid_to_raw", "scope", "from_name", "from_id", "to_name", "to_id"],
        [
            [
                dataset,
                _safe_str(r.get("From")),
                _safe_str(r.get("To")),
                _parse_date(r.get("Valid from")),
                _parse_date(r.get("Valid to")),
                _safe_str(r.get("Valid from")),
                _safe_str(r.get("Valid to")),
                _safe_str(r.get("Scope")),
                _safe_str(r.get("from_name")),
                _safe_str(r.get("from_id")),
                _safe_str(r.get("to_name")),
                _safe_str(r.get("to_id")),
            ]
            for r in records["delegations"]
        ],
    )
    _load_table(
        "authority_matrix",
        ["dataset", "role", "title", "approval_limit", "scope"],
        [
            [dataset, _safe_str(r.get("Role")), _safe_str(r.get("Title")), _safe_str(r.get("Approval limit")), _safe_str(r.get("Scope"))]
            for r in records["authority_matrix"]
        ],
    )
    _load_table(
        "access_rights",
        ["dataset", "role", "title", "right_name"],
        [
            [dataset, _safe_str(r.get("Role")), _safe_str(r.get("Title")), _safe_str(r.get("Right"))]
            for r in records["access_rights"]
        ],
    )
    _load_table(
        "item_master",
        ["dataset", "item", "description", "unit", "standard_cost", "stocked_at", "reorder_quantity"],
        [
            [
                dataset,
                _safe_str(r.get("Item")),
                _safe_str(r.get("Description")),
                _safe_str(r.get("Unit")),
                _safe_str(r.get("Standard cost")),
                _safe_str(r.get("Stocked at")),
                _safe_str(r.get("Reorder quantity")),
            ]
            for r in records["item_master"]
        ],
    )
    _load_table(
        "opening_items",
        ["dataset", "item_type", "party", "document", "document_date", "amount", "settled_by"],
        [
            [
                dataset,
                _safe_str(r.get("Type")),
                _safe_str(r.get("Party")),
                _safe_str(r.get("Document")),
                _safe_str(r.get("Document date")),
                _safe_str(r.get("Amount")),
                _safe_str(r.get("Settled by")),
            ]
            for r in records["opening_items"]
        ],
    )
    tb_rows: list[list[Any]] = []
    for period, period_rows in sorted(records["trial_balances"].items()):
        for r in period_rows:
            tb_rows.append(
                [
                    dataset,
                    str(period),
                    _safe_str(r.get("Account")),
                    _safe_str(r.get("Opening balance")),
                    _safe_str(r.get("Debits")),
                    _safe_str(r.get("Credits")),
                    _safe_str(r.get("Closing balance")),
                ]
            )
    _load_table(
        "trial_balance",
        ["dataset", "period", "account", "opening_balance", "debits", "credits", "closing_balance"],
        tb_rows,
    )
    return counts


def verify_clickhouse(
    client: clickhouse_connect.driver.Client,
    db: str,
    dataset: str,
    *,
    case_dir: Path | None = None,
) -> dict[str, Any]:
    """Run parameterized analytical verification queries on ClickHouse Cloud."""
    db = validate_sql_identifier(db, "database")
    t0 = time.perf_counter()
    summary = client.query(
        f"SELECT count() AS rows, uniqExact(entry_number) AS unique_entries, uniqExact(source) AS sources, sum(debit) AS total_debit "
        f"FROM {db}.ledger WHERE dataset = {{ds:String}}",
        parameters={"ds": dataset},
    ).first_row
    summary_ms = round((time.perf_counter() - t0) * 1000.0, 2)

    t1 = time.perf_counter()
    breach_rows = client.query(
        f"""
        SELECT
            source,
            count() AS lines,
            uniqExact(entry_number) AS entries,
            countIf(preparer_id != '' AND preparer_id = approver_id) AS self_approved_lines,
            sum(debit) AS total_debit
        FROM {db}.ledger
        WHERE dataset = {{ds:String}}
        GROUP BY source
        ORDER BY entries DESC
        """,
        parameters={"ds": dataset},
    ).result_rows
    matrix_ms = round((time.perf_counter() - t1) * 1000.0, 2)

    t2 = time.perf_counter()
    from forensics.records_parser import RAW_DATA_DIR
    from forensics.store.warehouse_drill import verify_case_drill

    drill = verify_case_drill(client, db, dataset, case_dir or RAW_DATA_DIR / dataset)
    drill_ms = round((time.perf_counter() - t2) * 1000.0, 2)

    return {
        "rows": int(summary[0]),
        "unique_entries": int(summary[1]),
        "sources": int(summary[2]),
        "total_debit": str(summary[3]),
        "summary_ms": summary_ms,
        "matrix_ms": matrix_ms,
        "drill_ms": drill_ms,
        **drill,
        "by_source": [
            {"source": r[0], "lines": int(r[1]), "entries": int(r[2]), "self_approved_lines": int(r[3]), "total_debit": str(r[4])}
            for r in breach_rows
        ],
    }


def ingest_case_metadata_and_truth(
    client: clickhouse_connect.driver.Client,
    db: str,
    dataset: str,
    case_dir: Path,
    *,
    role: str = "tuning",
    ledger_rows: int = 0,
) -> tuple[int, int]:
    """Load `case.json` -> `{db}.cases` and `truth.json` -> `{db}.truth` (idempotent by dataset_id)."""
    import json as _json
    from datetime import timezone as _tz

    case_meta: dict[str, Any] = {}
    if (case_dir / "case.json").is_file():
        case_meta = _json.loads((case_dir / "case.json").read_text(encoding="utf-8"))

    truth_path = case_dir / "truth.json"
    truth_data: dict[str, Any] = {}
    if truth_path.is_file():
        truth_data = _json.loads(truth_path.read_text(encoding="utf-8"))

    culprits = list(truth_data.get("culprits") or [])
    lookalikes = list(truth_data.get("lookalikes") or [])

    safe_db = validate_sql_identifier(db, "database")
    _drop_dataset_partition(client, safe_db, "cases", dataset)
    client.insert(
        f"{safe_db}.cases",
        [
            [
                dataset,
                str(case_meta.get("generator") or truth_data.get("generator") or "gym"),
                int(case_meta.get("seed") or truth_data.get("seed") or 0),
                role,
                str(case_meta.get("company") or dataset),
                int(case_meta.get("fiscal_year") or 2024),
                int(ledger_rows or case_meta.get("ledger_lines") or 0),
                len(culprits),
                len(lookalikes),
                datetime.now(_tz.utc),
            ]
        ],
        column_names=[
            "dataset_id",
            "generator",
            "seed",
            "role",
            "company",
            "fiscal_year",
            "ledger_lines",
            "planted_culprits",
            "planted_lookalikes",
            "created_at",
        ],
    )

    _drop_dataset_partition(client, safe_db, "truth", dataset)
    truth_rows: list[list[Any]] = []
    for item in culprits:
        person = str(item.get("person") or item.get("name") or "")
        emp_id = str(item.get("employee_id") or "")
        fam = str(item.get("scheme_family") or item.get("family") or "unknown")
        ents = [str(e) for e in (item.get("entry_numbers") or item.get("transaction_ids") or []) if e]
        truth_rows.append([dataset, person, emp_id, "culprit", fam, ents])
    for item in lookalikes:
        person = str(item.get("person") or item.get("name") or "")
        emp_id = str(item.get("employee_id") or "")
        fam = str(item.get("lookalike_family") or item.get("family") or "unknown")
        ents = [str(e) for e in (item.get("entry_numbers") or item.get("transaction_ids") or []) if e]
        truth_rows.append([dataset, person, emp_id, "lookalike", fam, ents])

    if truth_rows:
        client.insert(
            f"{db}.truth",
            truth_rows,
            column_names=["dataset_id", "person", "employee_id", "kind", "family", "entry_numbers"],
        )
    return len(culprits), len(lookalikes)


def main() -> int:
    parser = argparse.ArgumentParser(description="Ingest Cortea Audit Clue or Gym dataset into ClickHouse Cloud")
    parser.add_argument("--dataset", default="practice", help="Dataset partition ID (e.g. practice, final, gym-patterns-101)")
    parser.add_argument("--case-dir", type=Path, default=None, help="Optional Gym case directory containing ledger.csv.gz and records/")
    parser.add_argument("--role", choices=["tuning", "holdout", "real"], default="tuning")
    parser.add_argument("--load-truth", action="store_true", help="Also load case.json and truth.json into audit_clue.cases/truth")
    parser.add_argument("--database", default=os.environ.get("CLICKHOUSE_DATABASE") or DEFAULT_DATABASE)
    parser.add_argument("--verify-only", action="store_true", help="Skip ingest and only run verification queries")
    args = parser.parse_args()
    if not DATASET_ID_RE.match(args.dataset):
        raise SystemExit(f"Invalid --dataset identifier: {args.dataset!r}")

    client = get_clickhouse_client()
    db = args.database.strip() or DEFAULT_DATABASE
    host_display = os.environ.get("CLICKHOUSE_HOST", "clickhouse")
    port_display = os.environ.get("CLICKHOUSE_PORT", "8443")
    print(f"Connected to ClickHouse ({host_display}:{port_display}, database={db})")

    if not args.verify_only:
        ensure_schema(client, db)
        ledger_rows, ledger_s = ingest_ledger(client, db, args.dataset, case_dir=args.case_dir)
        print(f"[INGEST] {db}.ledger ({args.dataset}): {ledger_rows:,} rows in {ledger_s:.2f}s")
        rec_counts = ingest_records(client, db, args.dataset, case_dir=args.case_dir)
        for tbl, cnt in rec_counts.items():
            print(f"[INGEST] {db}.{tbl} ({args.dataset}): {cnt:,} rows")
        if args.load_truth and args.case_dir is not None:
            c_cnt, l_cnt = ingest_case_metadata_and_truth(
                client, db, args.dataset, args.case_dir, role=args.role, ledger_rows=ledger_rows
            )
            print(f"[INGEST] {db}.cases & {db}.truth ({args.dataset}): {c_cnt} culprits, {l_cnt} lookalikes (role={args.role})")

    report = verify_clickhouse(client, db, args.dataset, case_dir=args.case_dir)
    print(
        f"\n[VERIFY] {db}.ledger ({args.dataset}): {report['rows']:,} rows, "
        f"{report['unique_entries']:,} unique entries, {report['sources']} sources "
        f"(summary={report['summary_ms']}ms, matrix={report['matrix_ms']}ms, entry-drill={report['drill_ms']}ms, {report['drill_entry']}={report['drill_lines']} lines)"
    )
    print("\nSource breakdown (including Bank, Property, Treasury):")
    for row in report["by_source"]:
        print(f"  - {row['source']:<20} entries={row['entries']:>6,}  lines={row['lines']:>7,}  self_approved={row['self_approved_lines']:>5,}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
