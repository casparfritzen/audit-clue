"""Run the auditor's free-phase ledger and records checks entirely in ClickHouse."""

from __future__ import annotations

import argparse
import json
import logging
from datetime import date, datetime, timezone
from time import perf_counter
from typing import Any
from uuid import uuid4

from forensics.store.config import DEFAULT_DATABASE, validate_database_name, validate_partition_key
from forensics.store.record_run import build_pipeline_run_row
from forensics.store.scan_backend import _run_ch_query, build_duplicate_vendor_payments_sql
from forensics.store.schema import STORE_TABLE_COLUMNS, get_store_client

CHECKS = ("post-exit-payroll", "duplicate-supplier-pairs", "delegation-coverage", "self-approval-outside-delegation")
logger = logging.getLogger(__name__)


def _post_exit_payroll_sql(db: str) -> str:
    """Join all payslips after the first explicit final pay date to the staff directory."""
    return f"""
    WITH payslips AS (
        SELECT
            entry_number,
            posting_date,
            extract(document_number, '^PAYSLIP-[0-9]{{4}}-[0-9]{{2}}-([0-9]+)$') AS employee_no,
            multiIf(
                countIf(positionCaseInsensitive(memo, 'severance') > 0) > 0, 'severance',
                countIf(positionCaseInsensitive(memo, 'final pay') > 0) > 0, 'final_pay',
                countIf(positionCaseInsensitive(memo, 'termination pay') > 0) > 0, 'termination_pay',
                'regular'
            ) AS payment_kind,
            sum(debit) AS total_debit
        FROM {db}.ledger
        WHERE dataset = {{ds:String}} AND source = 'Payroll' AND status = 'posted'
        GROUP BY entry_number, posting_date, document_number
        HAVING employee_no != '' AND total_debit > 0
    ), first_final_pay AS (
        SELECT employee_no, min(posting_date) AS final_pay_date,
               argMin(entry_number, tuple(posting_date, entry_number)) AS final_pay_entry
        FROM payslips
        WHERE payment_kind = 'final_pay'
        GROUP BY employee_no
    )
    SELECT s.person_id, p.employee_no AS employee_no, s.name AS employee_name, f.final_pay_date, f.final_pay_entry,
           p.entry_number, p.posting_date, p.payment_kind, p.total_debit
    FROM payslips AS p
    INNER JOIN first_final_pay AS f ON p.employee_no = f.employee_no
    INNER JOIN (
        SELECT person_id, employee_no, name FROM {db}.staff WHERE dataset = {{ds:String}}
    ) AS s ON p.employee_no = s.employee_no
    WHERE p.posting_date > f.final_pay_date
    ORDER BY s.person_id, p.posting_date, p.entry_number
    """


def _delegation_coverage_sql(db: str) -> str:
    """Find recorded grants to an approver on a date, including both validity endpoints."""
    return f"""
    SELECT to_id AS approver_id, from_id AS delegator_id, valid_from, valid_to, scope
    FROM {db}.delegations
    WHERE dataset = {{ds:String}} AND to_id = {{approver:String}}
      AND {{posting_date:Date}} BETWEEN valid_from AND valid_to
    ORDER BY valid_from, valid_to, delegator_id, scope
    """


def _self_approval_sql(db: str) -> str:
    """Return each posted self-approved entry outside every grant to its approver."""
    return f"""
    WITH grants AS (
        SELECT to_id, groupArray(tuple(assumeNotNull(valid_from), assumeNotNull(valid_to))) AS windows
        FROM {db}.delegations
        WHERE dataset = {{ds:String}} AND to_id != ''
          AND valid_from IS NOT NULL AND valid_to IS NOT NULL
        GROUP BY to_id
    ), self_approvals AS (
        SELECT DISTINCT entry_number, posting_date, source, approver_id
        FROM {db}.ledger
        WHERE dataset = {{ds:String}} AND status = 'posted'
          AND approver_id != '' AND approver_id = preparer_id
          AND ({{approver:String}} = '' OR approver_id = {{approver:String}})
    )
    SELECT l.entry_number, l.posting_date, l.source, l.approver_id
    FROM self_approvals AS l
    LEFT JOIN grants AS g ON l.approver_id = g.to_id
    WHERE NOT arrayExists(w -> l.posting_date BETWEEN w.1 AND w.2, g.windows)
    ORDER BY l.approver_id, l.posting_date, l.entry_number
    """


def build_query(
    check: str,
    *,
    dataset: str,
    database: str = DEFAULT_DATABASE,
    approver: str | None = None,
    posting_date: date | None = None,
) -> tuple[str, dict[str, Any]]:
    """Validate identifiers, bind user inputs and dispatch one of the named checks."""
    db = validate_database_name(database)
    ds = validate_partition_key(dataset, field_name="dataset")
    if check == "post-exit-payroll":
        return _post_exit_payroll_sql(db).strip(), {"ds": ds}
    if check == "duplicate-supplier-pairs":
        return build_duplicate_vendor_payments_sql(database=db, dataset=ds, pair_details=True)
    if check == "delegation-coverage":
        if not approver or posting_date is None:
            raise ValueError("delegation-coverage requires --approver and --date")
        return _delegation_coverage_sql(db).strip(), {
            "ds": ds, "approver": approver, "posting_date": posting_date,
        }
    if check == "self-approval-outside-delegation":
        return _self_approval_sql(db).strip(), {"ds": ds, "approver": approver or ""}
    raise ValueError(f"Unknown check: {check!r}")


def run_check(
    check: str,
    *,
    dataset: str,
    database: str = DEFAULT_DATABASE,
    approver: str | None = None,
    posting_date: date | None = None,
    client: Any | None = None,
) -> dict[str, Any]:
    """Execute a check and append its query time to the existing pipeline runs table."""
    db = validate_database_name(database)
    sql, params = build_query(
        check, dataset=dataset, database=db, approver=approver, posting_date=posting_date,
    )
    ch = client if client is not None else get_store_client()
    started = datetime.now(timezone.utc)
    timer = perf_counter()
    run_id = f"sql-check-{uuid4().hex}"
    elapsed_ms = None
    try:
        rows, elapsed_ms = _run_ch_query(ch, sql, params)
    finally:
        failed = elapsed_ms is None
        if failed:
            elapsed_ms = round((perf_counter() - timer) * 1000, 2)
        label = f"sql-check-failed/{check}" if failed else f"sql-check/{check}"
        row, _ = build_pipeline_run_row(
            {"runtime_seconds": elapsed_ms / 1000},
            label=label, dataset_id=params["ds"], kept="baseline",
            run_id=run_id, generator="clickhouse", started_at=started,
        )
        try:
            ch.insert(f"{db}.pipeline_runs", [row], column_names=list(STORE_TABLE_COLUMNS["pipeline_runs"]))
        except Exception as exc:
            if not failed:
                raise
            logger.warning("Could not log failed check %s (%s): %s", check, run_id, type(exc).__name__)
    return {
        "check": check, "dataset": params["ds"], "run_id": run_id,
        "elapsed_ms": elapsed_ms, "row_count": len(rows), "rows": rows,
    }


def main() -> int:
    """Print one named read-only check's evidence rows and timing as JSON."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", required=True, choices=CHECKS)
    parser.add_argument("--dataset", required=True)
    parser.add_argument("--database", default=DEFAULT_DATABASE)
    parser.add_argument("--approver", help="Ledger person ID for delegation coverage or a scoped self-approval scan")
    parser.add_argument("--date", type=date.fromisoformat, help="Posting date in YYYY-MM-DD form for delegation coverage")
    args = parser.parse_args()
    if args.check == "delegation-coverage" and (not args.approver or args.date is None):
        parser.error("delegation-coverage requires --approver and --date")
    payload = run_check(
        args.check, dataset=args.dataset, database=args.database,
        approver=args.approver, posting_date=args.date,
    )
    print(json.dumps(payload, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
