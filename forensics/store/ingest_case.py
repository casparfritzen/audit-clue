"""Idempotent case ingestion and hold-out-guarded truth reader for ClickHouse.

Overview:
    Loads any gym case directory conforming to `docs/GYM_CONTRACT.md` (or synthetic/real
    dataset directory) into ClickHouse `audit_clue`:
    - Reuses `evals.clickhouse_ingest.ingest_ledger` and `ingest_records` via a temporary
      symlink directory without modifying Jon's file.
    - Inserts case metadata into `audit_clue.cases` (partitioned by `dataset_id`).
    - Inserts ground truth into `audit_clue.truth` (partitioned by `dataset_id`) while
      enforcing that every reader refuses hold-out truth unless `final_check=True`.

Use Cases:
    - Loading generated tuning and hold-out gym cases (`gym-inject-101`, `gym-adversary-101`).
    - Registering the real Practice or Final case in `audit_clue.cases`.
    - Loading the 10x synthetic scale dataset (`scale10`) for ClickHouse scan benchmarking.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import tempfile
from collections.abc import Iterator
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import evals.clickhouse_ingest as ch_ingest
import forensics.records_parser as records_parser
from forensics.store.config import (
    ALLOWED_CASE_ROLES,
    DEFAULT_DATABASE,
    PRACTICE_CASE_METADATA,
    validate_database_name,
    validate_partition_key,
)
from forensics.store.schema import (
    STORE_TABLE_COLUMNS,
    drop_partition,
    ensure_store_schema,
    get_store_client,
)


class HoldoutTruthAccessError(PermissionError):
    """Raised when a caller attempts to read hold-out truth without `final_check=True`."""


def default_gym_dataset_id(generator: str, seed: int) -> str:
    """Return the canonical gym dataset id `gym-<generator>-<seed>`."""
    raw = f"gym-{str(generator).strip()}-{int(seed)}"
    return validate_partition_key(raw, field_name="dataset_id")


def load_case_metadata(
    case_dir: Path,
    *,
    role: str,
    dataset_id: str | None = None,
    fallback_generator: str = "custom",
    fallback_seed: int = 0,
    fallback_company: str = "",
    fallback_fiscal_year: int = 0,
) -> dict[str, Any]:
    """Load `case.json` from `case_dir` (or build fallback metadata) and validate role/dataset_id."""
    if role not in ALLOWED_CASE_ROLES:
        raise ValueError(f"Invalid role {role!r}; expected one of {sorted(ALLOWED_CASE_ROLES)}")

    case_json_path = case_dir / "case.json"
    if case_json_path.is_file():
        raw = json.loads(case_json_path.read_text(encoding="utf-8"))
        generator = str(raw.get("generator") or fallback_generator).strip()
        seed = int(raw.get("seed") if raw.get("seed") is not None else fallback_seed)
        company = str(raw.get("company") or fallback_company).strip()
        fiscal_year = int(raw.get("fiscal_year") or fallback_fiscal_year)
        ledger_lines = int(raw.get("ledger_lines") or 0)
        planted_culprits = int(raw.get("planted_culprits") or 0)
        planted_lookalikes = int(raw.get("planted_lookalikes") or 0)
        resolved_ds = (
            validate_partition_key(dataset_id, field_name="dataset_id")
            if dataset_id
            else default_gym_dataset_id(generator, seed)
        )
    else:
        if not dataset_id:
            raise FileNotFoundError(
                f"case.json not found in {case_dir} and no explicit --dataset-id was provided."
            )
        resolved_ds = validate_partition_key(dataset_id, field_name="dataset_id")
        generator = str(fallback_generator).strip()
        seed = int(fallback_seed)
        company = str(fallback_company).strip()
        fiscal_year = int(fallback_fiscal_year)
        ledger_lines = 0
        planted_culprits = 0
        planted_lookalikes = 0

    return {
        "dataset_id": resolved_ds,
        "generator": generator,
        "seed": seed,
        "role": role,
        "company": company,
        "fiscal_year": fiscal_year,
        "ledger_lines": ledger_lines,
        "planted_culprits": planted_culprits,
        "planted_lookalikes": planted_lookalikes,
    }


def parse_truth_rows(case_dir: Path, dataset_id: str) -> list[list[Any]]:
    """Parse `truth.json` (if present) into rows for `audit_clue.truth`."""
    ds = validate_partition_key(dataset_id, field_name="dataset_id")
    truth_path = case_dir / "truth.json"
    if not truth_path.is_file():
        return []

    payload = json.loads(truth_path.read_text(encoding="utf-8"))
    rows: list[list[Any]] = []

    for item in payload.get("culprits") or []:
        rows.append(
            [
                ds,
                str(item.get("person") or "").strip(),
                str(item.get("employee_id") or "").strip(),
                "culprit",
                str(item.get("scheme_family") or item.get("family") or "").strip(),
                [str(e).strip() for e in (item.get("entry_numbers") or []) if str(e).strip()],
            ]
        )

    for item in payload.get("lookalikes") or []:
        rows.append(
            [
                ds,
                str(item.get("person") or "").strip(),
                str(item.get("employee_id") or "").strip(),
                "lookalike",
                str(item.get("lookalike_family") or item.get("family") or "").strip(),
                [str(e).strip() for e in (item.get("entry_numbers") or []) if str(e).strip()],
            ]
        )

    return rows


@contextlib.contextmanager
def _bind_ingest_source(case_dir: Path, dataset_id: str) -> Iterator[Path]:
    """Temporarily point `evals.clickhouse_ingest` at `case_dir` via a temp symlink directory.

    Reuses Jon's `ingest_ledger` and `ingest_records` functions verbatim without editing
    `evals/clickhouse_ingest.py`, restoring all module globals on exit.
    """
    ds = validate_partition_key(dataset_id, field_name="dataset_id")
    resolved_dir = case_dir.resolve()
    orig_ch_raw = ch_ingest.RAW_DATA_DIR
    orig_rp_raw = records_parser.RAW_DATA_DIR
    orig_allowed = ch_ingest.ALLOWED_DATASETS

    with tempfile.TemporaryDirectory(prefix="audit_clue_ch_ingest_") as tmp_root:
        tmp_path = Path(tmp_root)
        link_path = tmp_path / ds
        link_path.symlink_to(resolved_dir, target_is_directory=True)
        try:
            ch_ingest.RAW_DATA_DIR = tmp_path
            records_parser.RAW_DATA_DIR = tmp_path
            ch_ingest.ALLOWED_DATASETS = orig_allowed | {ds}
            records_parser._RECORDS_CACHE.pop(ds, None)
            yield tmp_path
        finally:
            records_parser._RECORDS_CACHE.pop(ds, None)
            ch_ingest.RAW_DATA_DIR = orig_ch_raw
            records_parser.RAW_DATA_DIR = orig_rp_raw
            ch_ingest.ALLOWED_DATASETS = orig_allowed


def upsert_case_row(
    client: Any,
    case_meta: dict[str, Any],
    *,
    database: str = DEFAULT_DATABASE,
    created_at: datetime | None = None,
) -> dict[str, Any]:
    """Idempotently replace one dataset's row in `{database}.cases`."""
    db = validate_database_name(database)
    ds = validate_partition_key(str(case_meta["dataset_id"]), field_name="dataset_id")
    role = str(case_meta["role"])
    if role not in ALLOWED_CASE_ROLES:
        raise ValueError(f"Invalid role {role!r}; expected one of {sorted(ALLOWED_CASE_ROLES)}")

    ts = created_at or datetime.now(timezone.utc)
    drop_partition(client, db, "cases", ds)
    row = [
        ds,
        str(case_meta.get("generator") or ""),
        int(case_meta.get("seed") or 0),
        role,
        str(case_meta.get("company") or ""),
        int(case_meta.get("fiscal_year") or 0),
        int(case_meta.get("ledger_lines") or 0),
        int(case_meta.get("planted_culprits") or 0),
        int(case_meta.get("planted_lookalikes") or 0),
        ts,
    ]
    client.insert(f"{db}.cases", [row], column_names=list(STORE_TABLE_COLUMNS["cases"]))
    return {**case_meta, "dataset_id": ds, "created_at": ts.isoformat()}


def register_practice_case(
    client: Any,
    *,
    database: str = DEFAULT_DATABASE,
) -> dict[str, Any]:
    """Ensure the real Practice case is registered in `{database}.cases` without touching ledger rows."""
    db = validate_database_name(database)
    ensure_store_schema(client, db, include_ingest_tables=False)
    row = client.query(
        f"SELECT count() FROM {db}.ledger WHERE dataset = {{ds:String}}",
        parameters={"ds": "practice"},
    ).first_row
    ledger_lines = int(row[0]) if row and int(row[0]) > 0 else int(PRACTICE_CASE_METADATA["ledger_lines"])
    meta = dict(PRACTICE_CASE_METADATA)
    meta["ledger_lines"] = ledger_lines
    return upsert_case_row(client, meta, database=db)


def ingest_case(
    case_dir: Path,
    *,
    role: str,
    dataset_id: str | None = None,
    database: str = DEFAULT_DATABASE,
    client: Any | None = None,
    fallback_generator: str = "custom",
    fallback_seed: int = 0,
    fallback_company: str = "",
    fallback_fiscal_year: int = 0,
) -> dict[str, Any]:
    """Ingest a gym/synthetic/real case directory into ClickHouse ledger, records, cases, and truth."""
    db = validate_database_name(database)
    case_path = Path(case_dir).expanduser().resolve()
    if not (case_path / "ledger.csv.gz").is_file():
        raise FileNotFoundError(f"Case ledger.csv.gz not found under {case_path}")
    if not (case_path / "records").is_dir():
        raise FileNotFoundError(f"Case records/ directory not found under {case_path}")

    meta = load_case_metadata(
        case_path,
        role=role,
        dataset_id=dataset_id,
        fallback_generator=fallback_generator,
        fallback_seed=fallback_seed,
        fallback_company=fallback_company,
        fallback_fiscal_year=fallback_fiscal_year,
    )
    ds = meta["dataset_id"]

    ch = client or get_store_client()
    ensure_store_schema(ch, db, include_ingest_tables=True)

    # Reuse Jon's ledger and records ingestion functions verbatim via temp symlink.
    with _bind_ingest_source(case_path, ds):
        ledger_rows, ledger_seconds = ch_ingest.ingest_ledger(ch, db, ds)
        record_counts = ch_ingest.ingest_records(ch, db, ds)

    meta["ledger_lines"] = ledger_rows
    truth_rows = parse_truth_rows(case_path, ds)
    if truth_rows and meta["planted_culprits"] == 0 and meta["planted_lookalikes"] == 0:
        meta["planted_culprits"] = sum(1 for r in truth_rows if r[3] == "culprit")
        meta["planted_lookalikes"] = sum(1 for r in truth_rows if r[3] == "lookalike")

    upsert_case_row(ch, meta, database=db)

    drop_partition(ch, db, "truth", ds)
    if truth_rows:
        ch.insert(f"{db}.truth", truth_rows, column_names=list(STORE_TABLE_COLUMNS["truth"]))

    return {
        "dataset_id": ds,
        "role": role,
        "generator": meta["generator"],
        "seed": meta["seed"],
        "ledger_rows": ledger_rows,
        "ledger_seconds": ledger_seconds,
        "record_counts": record_counts,
        "truth_rows": len(truth_rows),
        "cases_rows": 1,
    }


def read_truth(
    client: Any,
    dataset_id: str | None = None,
    *,
    final_check: bool = False,
    database: str = DEFAULT_DATABASE,
) -> list[dict[str, Any]]:
    """Read ground-truth rows from `{database}.truth`, refusing hold-out truth unless `final_check=True`.

    Args:
        client: Active ClickHouse client.
        dataset_id: Optional single dataset id to read. If omitted, returns all non-holdout
            truth rows (or all truth rows when `final_check=True`).
        final_check: Must be explicitly True to read truth for any `holdout` dataset.
        database: ClickHouse database name.

    Raises:
        HoldoutTruthAccessError: If a specific `dataset_id` has role `holdout` (or is
            unregistered in `cases`) and `final_check` is False.
    """
    db = validate_database_name(database)

    if dataset_id is not None:
        ds = validate_partition_key(dataset_id, field_name="dataset_id")
        if not final_check:
            role_res = client.query(
                f"SELECT role FROM {db}.cases WHERE dataset_id = {{ds:String}} ORDER BY created_at DESC LIMIT 1",
                parameters={"ds": ds},
            ).first_row
            role_val = str(role_res[0]).strip().lower() if role_res else ""
            if role_val == "holdout":
                raise HoldoutTruthAccessError(
                    f"Refusing to return hold-out truth for dataset '{ds}' unless final_check=True."
                )
            if role_val not in {"tuning", "real"}:
                raise HoldoutTruthAccessError(
                    f"Refusing to return truth for dataset '{ds}' with unrecognized/missing role {role_val!r} "
                    "unless final_check=True."
                )
        result = client.query(
            f"""
            SELECT dataset_id, person, employee_id, kind, family, entry_numbers
            FROM {db}.truth
            WHERE dataset_id = {{ds:String}}
            ORDER BY kind, family, employee_id, person
            """,
            parameters={"ds": ds},
        )
    else:
        if final_check:
            result = client.query(
                f"""
                SELECT dataset_id, person, employee_id, kind, family, entry_numbers
                FROM {db}.truth
                ORDER BY dataset_id, kind, family, employee_id, person
                """
            )
        else:
            result = client.query(
                f"""
                SELECT t.dataset_id, t.person, t.employee_id, t.kind, t.family, t.entry_numbers
                FROM {db}.truth AS t
                INNER JOIN (
                    SELECT dataset_id, argMax(role, created_at) AS role
                    FROM {db}.cases
                    GROUP BY dataset_id
                ) AS c ON t.dataset_id = c.dataset_id
                WHERE c.role != {{blocked_role:String}}
                ORDER BY t.dataset_id, t.kind, t.family, t.employee_id, t.person
                """,
                parameters={"blocked_role": "holdout"},
            )

    cols = ("dataset_id", "person", "employee_id", "kind", "family", "entry_numbers")
    return [dict(zip(cols, row)) for row in result.result_rows]


def main() -> int:
    """CLI entrypoint for ingesting a gym/synthetic/real case into ClickHouse."""
    parser = argparse.ArgumentParser(description="Ingest an Audit Clue gym/real case into ClickHouse.")
    parser.add_argument("--case", type=Path, required=True, help="Path to case directory.")
    parser.add_argument(
        "--role",
        choices=sorted(ALLOWED_CASE_ROLES),
        required=True,
        help="Case role: tuning, holdout, or real.",
    )
    parser.add_argument("--dataset-id", default=None, help="Optional override for dataset_id (default: gym-<gen>-<seed>).")
    parser.add_argument("--database", default=DEFAULT_DATABASE, help="ClickHouse database name.")
    parser.add_argument("--generator", default="custom", help="Fallback generator name if case.json is absent.")
    parser.add_argument("--seed", type=int, default=0, help="Fallback seed if case.json is absent.")
    parser.add_argument("--company", default="", help="Fallback company name if case.json is absent.")
    parser.add_argument("--fiscal-year", type=int, default=0, help="Fallback fiscal year if case.json is absent.")
    args = parser.parse_args()

    summary = ingest_case(
        args.case,
        role=args.role,
        dataset_id=args.dataset_id,
        database=args.database,
        fallback_generator=args.generator,
        fallback_seed=args.seed,
        fallback_company=args.company,
        fallback_fiscal_year=args.fiscal_year,
    )
    print(
        f"[INGEST CASE] dataset_id={summary['dataset_id']} role={summary['role']} "
        f"ledger={summary['ledger_rows']:,} rows ({summary['ledger_seconds']:.2f}s) "
        f"truth={summary['truth_rows']} rows"
    )
    for tbl, cnt in sorted(summary["record_counts"].items()):
        print(f"  - {tbl}: {cnt:,} rows")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
