"""Named, parameterized analytical queries over the ClickHouse pipeline store.

Overview:
    Provides six named read-only analytical queries (`hillclimb`, `by_family`, `fooled_by`,
    `units_per_conviction`, `gate_blocks`, `compare`) with strict ClickHouse parameter
    binding, fixed identifier allowlists, per-query wall-clock timing, and a hold-out truth
    guard that excludes `role='holdout'` cases unless `final_check=True`.

Use Cases:
    - Tracking hill-climb progress across labels (`python -m forensics.store.queries hillclimb`).
    - Identifying missed fraud families, look-alike traps, unit efficiency, and gate accuracy.
    - Comparing two experiment labels side by side (`queries compare --a A --b B`).
"""

from __future__ import annotations

import argparse
import json
import time
from typing import Any

from forensics.store.config import (
    ALLOWED_CASE_ROLES,
    DEFAULT_DATABASE,
    NAMED_QUERIES,
    validate_database_name,
)
from forensics.store.ingest_case import HoldoutTruthAccessError
from forensics.store.schema import get_store_client


def _validate_role_filter(role: str | None, *, final_check: bool) -> str | None:
    """Validate optional role filter and block explicit `holdout` unless `final_check=True`."""
    if role is None:
        return None
    cleaned = str(role).strip().lower()
    if cleaned not in ALLOWED_CASE_ROLES:
        raise ValueError(f"Invalid role filter {role!r}; expected one of {sorted(ALLOWED_CASE_ROLES)}")
    if cleaned == "holdout" and not final_check:
        raise HoldoutTruthAccessError(
            "Refusing to query hold-out cases/truth unless final_check=True."
        )
    return cleaned


def build_query_spec(
    name: str,
    *,
    database: str = DEFAULT_DATABASE,
    label: str | None = None,
    label_a: str | None = None,
    label_b: str | None = None,
    role: str | None = None,
    final_check: bool = False,
) -> tuple[str, dict[str, Any]]:
    """Build `(sql, parameters)` for one named query using only allowlisted identifiers.

    All user-supplied values are bound via ClickHouse `{name:Type}` query parameters.
    Hold-out cases are excluded unless `final_check=True`.
    """
    if name not in NAMED_QUERIES:
        raise ValueError(f"Unknown named query {name!r}; expected one of {NAMED_QUERIES}")

    db = validate_database_name(database)
    role_filter = _validate_role_filter(role, final_check=final_check)
    params: dict[str, Any] = {}

    if role_filter is not None:
        role_clause = "coalesce(nullIf(c.role, ''), 'tuning') = {role_filter:String}"
        params["role_filter"] = role_filter
    elif final_check:
        role_clause = "1 = 1"
    else:
        role_clause = "coalesce(nullIf(c.role, ''), 'tuning') != {blocked_role:String}"
        params["blocked_role"] = "holdout"

    if name == "hillclimb":
        sql = f"""
        WITH latest_cases AS (
            SELECT dataset_id, argMax(role, created_at) AS role
            FROM {db}.cases
            GROUP BY dataset_id
        )
        SELECT
            r.label AS label,
            min(r.started_at) AS first_started_at,
            count() AS runs,
            sum(r.culprits_found) AS total_found,
            sum(r.planted) AS total_planted,
            sum(r.wrong_accusations) AS total_wrong,
            sum(r.document_units) AS total_units,
            round(
                if(
                    sum(r.culprits_found) + sum(r.wrong_accusations) > 0,
                    sum(r.culprits_found) / (sum(r.culprits_found) + sum(r.wrong_accusations)),
                    0.0
                ),
                4
            ) AS precision,
            round(
                if(sum(r.planted) > 0, sum(r.culprits_found) / sum(r.planted), 0.0),
                4
            ) AS recall,
            if(
                sum(r.culprits_found) > 0,
                round(sum(r.document_units) / sum(r.culprits_found), 2),
                NULL
            ) AS units_per_culprit
        FROM {db}.pipeline_runs AS r
        LEFT JOIN latest_cases AS c ON r.dataset_id = c.dataset_id
        WHERE {role_clause}
        GROUP BY r.label
        ORDER BY first_started_at ASC, r.label ASC
        """
        return sql.strip(), params

    if name == "by_family":
        label_cond = ""
        if label:
            label_cond = "AND r.label = {label:String}"
            params["label"] = str(label)
        params["truth_kind"] = "culprit"
        params["accuse_verdict"] = "accuse"
        sql = f"""
        WITH latest_cases AS (
            SELECT dataset_id, argMax(role, created_at) AS role
            FROM {db}.cases
            GROUP BY dataset_id
        ),
        allowed_truth AS (
            SELECT
                t.dataset_id AS dataset_id,
                t.person AS person,
                t.employee_id AS employee_id,
                t.family AS family
            FROM {db}.truth AS t
            INNER JOIN latest_cases AS c ON t.dataset_id = c.dataset_id
            WHERE t.kind = {{truth_kind:String}} AND {role_clause}
        ),
        accused AS (
            SELECT DISTINCT
                ld.dataset_id AS dataset_id,
                ld.accused_employee_id AS accused_employee_id,
                lowerUTF8(ld.accused_person) AS accused_person_low
            FROM {db}.lead_decisions AS ld
            INNER JOIN {db}.pipeline_runs AS r ON ld.run_id = r.run_id
            WHERE ld.verdict = {{accuse_verdict:String}} {label_cond}
        )
        SELECT
            t.family AS family,
            count() AS planted,
            countIf(
                (t.employee_id != '' AND a_id.accused_employee_id != '')
                OR (t.person != '' AND a_nm.accused_person_low != '')
            ) AS found,
            count() - countIf(
                (t.employee_id != '' AND a_id.accused_employee_id != '')
                OR (t.person != '' AND a_nm.accused_person_low != '')
            ) AS missed,
            round(
                if(
                    count() > 0,
                    countIf(
                        (t.employee_id != '' AND a_id.accused_employee_id != '')
                        OR (t.person != '' AND a_nm.accused_person_low != '')
                    ) / count(),
                    0.0
                ),
                4
            ) AS recall
        FROM allowed_truth AS t
        LEFT JOIN (
            SELECT DISTINCT dataset_id, accused_employee_id
            FROM accused
            WHERE accused_employee_id != ''
        ) AS a_id
            ON t.dataset_id = a_id.dataset_id AND t.employee_id = a_id.accused_employee_id
        LEFT JOIN (
            SELECT DISTINCT dataset_id, accused_person_low
            FROM accused
            WHERE accused_person_low != ''
        ) AS a_nm
            ON t.dataset_id = a_nm.dataset_id AND lowerUTF8(t.person) = a_nm.accused_person_low
        GROUP BY t.family
        ORDER BY missed DESC, planted DESC, t.family ASC
        """
        return sql.strip(), params

    if name == "fooled_by":
        label_cond = ""
        if label:
            label_cond = "AND r.label = {label:String}"
            params["label"] = str(label)
        params["truth_kind"] = "lookalike"
        params["accuse_verdict"] = "accuse"
        sql = f"""
        WITH latest_cases AS (
            SELECT dataset_id, argMax(role, created_at) AS role
            FROM {db}.cases
            GROUP BY dataset_id
        ),
        allowed_lookalikes AS (
            SELECT t.dataset_id, t.person, t.employee_id, t.family
            FROM {db}.truth AS t
            INNER JOIN latest_cases AS c ON t.dataset_id = c.dataset_id
            WHERE t.kind = {{truth_kind:String}} AND {role_clause}
        )
        SELECT
            t.family AS lookalike_family,
            count() AS times_accused,
            uniqExact(ld.accused_person) AS distinct_people,
            uniqExact(ld.dataset_id) AS datasets
        FROM {db}.lead_decisions AS ld
        INNER JOIN {db}.pipeline_runs AS r ON ld.run_id = r.run_id
        INNER JOIN allowed_lookalikes AS t
            ON ld.dataset_id = t.dataset_id
            AND (
                (ld.accused_employee_id != '' AND ld.accused_employee_id = t.employee_id)
                OR (ld.accused_person != '' AND lowerUTF8(ld.accused_person) = lowerUTF8(t.person))
            )
        WHERE ld.verdict = {{accuse_verdict:String}} {label_cond}
        GROUP BY t.family
        ORDER BY times_accused DESC, t.family ASC
        """
        return sql.strip(), params

    if name == "units_per_conviction":
        sql = f"""
        WITH latest_cases AS (
            SELECT dataset_id, argMax(role, created_at) AS role
            FROM {db}.cases
            GROUP BY dataset_id
        )
        SELECT
            r.label AS label,
            count() AS runs,
            sum(r.document_units) AS total_units,
            sum(r.culprits_found) AS total_found,
            if(
                sum(r.culprits_found) > 0,
                round(sum(r.document_units) / sum(r.culprits_found), 2),
                NULL
            ) AS units_per_conviction,
            round(avg(r.document_units), 2) AS avg_units_per_run
        FROM {db}.pipeline_runs AS r
        LEFT JOIN latest_cases AS c ON r.dataset_id = c.dataset_id
        WHERE {role_clause}
        GROUP BY r.label
        ORDER BY min(r.started_at) ASC, r.label ASC
        """
        return sql.strip(), params

    if name == "gate_blocks":
        label_cond = ""
        if label:
            label_cond = "AND r.label = {label:String}"
            params["label"] = str(label)
        params["blocked_verdict"] = "blocked"
        params["culprit_kind"] = "culprit"
        params["lookalike_kind"] = "lookalike"
        sql = f"""
        WITH latest_cases AS (
            SELECT dataset_id, argMax(role, created_at) AS role
            FROM {db}.cases
            GROUP BY dataset_id
        ),
        allowed_truth AS (
            SELECT
                t.dataset_id AS dataset_id,
                t.person AS person,
                t.employee_id AS employee_id,
                t.kind AS kind,
                t.entry_numbers AS entry_numbers
            FROM {db}.truth AS t
            INNER JOIN latest_cases AS c ON t.dataset_id = c.dataset_id
            WHERE {role_clause}
        ),
        blocked_leads AS (
            SELECT
                ld.run_id AS run_id,
                ld.dataset_id AS dataset_id,
                ld.lead_id AS lead_id,
                if(ld.gate_rule != '', ld.gate_rule, 'unspecified') AS gate_rule,
                ld.accused_person AS accused_person,
                ld.accused_employee_id AS accused_employee_id,
                ld.entries_requested AS entries_requested,
                ld.outcome AS outcome
            FROM {db}.lead_decisions AS ld
            INNER JOIN {db}.pipeline_runs AS r ON ld.run_id = r.run_id
            LEFT JOIN latest_cases AS c ON ld.dataset_id = c.dataset_id
            WHERE (ld.verdict = {{blocked_verdict:String}} OR ld.gate_rule != '')
              AND {role_clause} {label_cond}
        ),
        scored AS (
            SELECT
                b.run_id,
                b.dataset_id,
                b.lead_id,
                b.gate_rule,
                b.outcome,
                countIf(
                    t.kind = {{culprit_kind:String}}
                    AND (
                        (b.accused_employee_id != '' AND b.accused_employee_id = t.employee_id)
                        OR (b.accused_person != '' AND lowerUTF8(b.accused_person) = lowerUTF8(t.person))
                        OR hasAny(b.entries_requested, t.entry_numbers)
                    )
                ) AS matched_culprit,
                countIf(
                    t.kind = {{lookalike_kind:String}}
                    AND (
                        (b.accused_employee_id != '' AND b.accused_employee_id = t.employee_id)
                        OR (b.accused_person != '' AND lowerUTF8(b.accused_person) = lowerUTF8(t.person))
                        OR hasAny(b.entries_requested, t.entry_numbers)
                    )
                ) AS matched_lookalike
            FROM blocked_leads AS b
            LEFT JOIN allowed_truth AS t ON b.dataset_id = t.dataset_id
            GROUP BY b.run_id, b.dataset_id, b.lead_id, b.gate_rule, b.outcome
        )
        SELECT
            gate_rule,
            count() AS total_blocks,
            countIf(matched_culprit = 0 AND (matched_lookalike > 0 OR outcome = 'correct')) AS right_blocks,
            countIf(matched_culprit > 0 OR outcome = 'wrong') AS wrong_blocks,
            countIf(matched_culprit = 0 AND matched_lookalike = 0 AND outcome = 'unknown') AS unknown_blocks,
            round(
                if(
                    count() > 0,
                    countIf(matched_culprit = 0 AND (matched_lookalike > 0 OR outcome = 'correct')) / count(),
                    0.0
                ),
                4
            ) AS right_block_rate
        FROM scored
        GROUP BY gate_rule
        ORDER BY total_blocks DESC, gate_rule ASC
        """
        return sql.strip(), params

    if name == "compare":
        if not label_a or not label_b:
            raise ValueError("compare query requires both --a LABEL_A and --b LABEL_B.")
        params["label_a"] = str(label_a)
        params["label_b"] = str(label_b)
        sql = f"""
        WITH latest_cases AS (
            SELECT dataset_id, argMax(role, created_at) AS role
            FROM {db}.cases
            GROUP BY dataset_id
        )
        SELECT
            r.label AS label,
            count() AS runs,
            sum(r.culprits_found) AS total_found,
            sum(r.planted) AS total_planted,
            sum(r.wrong_accusations) AS total_wrong,
            sum(r.document_units) AS total_units,
            round(
                if(
                    sum(r.culprits_found) + sum(r.wrong_accusations) > 0,
                    sum(r.culprits_found) / (sum(r.culprits_found) + sum(r.wrong_accusations)),
                    0.0
                ),
                4
            ) AS precision,
            round(
                if(sum(r.planted) > 0, sum(r.culprits_found) / sum(r.planted), 0.0),
                4
            ) AS recall,
            if(
                sum(r.culprits_found) > 0,
                round(sum(r.document_units) / sum(r.culprits_found), 2),
                NULL
            ) AS units_per_culprit,
            round(avg(r.runtime_seconds), 2) AS avg_runtime_seconds
        FROM {db}.pipeline_runs AS r
        LEFT JOIN latest_cases AS c ON r.dataset_id = c.dataset_id
        WHERE r.label IN ({{label_a:String}}, {{label_b:String}})
          AND {role_clause}
        GROUP BY r.label
        ORDER BY if(r.label = {{label_a:String}}, 0, 1) ASC
        """
        return sql.strip(), params

    raise ValueError(f"Unhandled query name: {name!r}")


def run_named_query(
    name: str,
    *,
    client: Any | None = None,
    database: str = DEFAULT_DATABASE,
    label: str | None = None,
    label_a: str | None = None,
    label_b: str | None = None,
    role: str | None = None,
    final_check: bool = False,
) -> dict[str, Any]:
    """Execute one named parameterized query and return columns, rows, and elapsed_ms."""
    sql, params = build_query_spec(
        name,
        database=database,
        label=label,
        label_a=label_a,
        label_b=label_b,
        role=role,
        final_check=final_check,
    )
    ch = client or get_store_client()
    t0 = time.perf_counter()
    result = ch.query(sql, parameters=params)
    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)

    columns = list(result.column_names)
    rows = [
        {col: (val.isoformat() if hasattr(val, "isoformat") else val) for col, val in zip(columns, row)}
        for row in result.result_rows
    ]

    if name == "compare" and len(rows) == 2:
        row_a, row_b = rows[0], rows[1]
        upc_a = row_a.get("units_per_culprit")
        upc_b = row_b.get("units_per_culprit")
        rows.append(
            {
                "label": f"delta ({label_b} - {label_a})",
                "runs": int(row_b["runs"]) - int(row_a["runs"]),
                "total_found": int(row_b["total_found"]) - int(row_a["total_found"]),
                "total_planted": int(row_b["total_planted"]) - int(row_a["total_planted"]),
                "total_wrong": int(row_b["total_wrong"]) - int(row_a["total_wrong"]),
                "total_units": int(row_b["total_units"]) - int(row_a["total_units"]),
                "precision": round(float(row_b["precision"]) - float(row_a["precision"]), 4),
                "recall": round(float(row_b["recall"]) - float(row_a["recall"]), 4),
                "units_per_culprit": (
                    round(float(upc_b) - float(upc_a), 2)
                    if upc_a is not None and upc_b is not None
                    else None
                ),
                "avg_runtime_seconds": round(
                    float(row_b["avg_runtime_seconds"]) - float(row_a["avg_runtime_seconds"]),
                    2,
                ),
            }
        )

    return {
        "query": name,
        "elapsed_ms": elapsed_ms,
        "columns": columns,
        "rows": rows,
        "row_count": len(rows),
    }


def format_query_table(payload: dict[str, Any]) -> str:
    """Format a query result dict as a compact ASCII table with timing footer."""
    cols = payload["columns"]
    rows = payload["rows"]
    if not rows:
        return f"[{payload['query']}] 0 rows ({payload['elapsed_ms']:.2f} ms)"

    widths = {col: max(len(col), *(len(str(r.get(col, ""))) for r in rows)) for col in cols}
    header = " | ".join(f"{col:<{widths[col]}}" for col in cols)
    sep = "-+-".join("-" * widths[col] for col in cols)
    body = [
        " | ".join(f"{str(r.get(col, '')):<{widths[col]}}" for col in cols)
        for r in rows
    ]
    return "\n".join(
        [
            header,
            sep,
            *body,
            f"[{payload['query']}] {len(rows)} row(s) in {payload['elapsed_ms']:.2f} ms",
        ]
    )


def main() -> int:
    """CLI entrypoint: `python -m forensics.store.queries <name> [options]`."""
    parser = argparse.ArgumentParser(description="Run named analytical queries on ClickHouse store.")
    parser.add_argument("name", choices=NAMED_QUERIES, help="Named query to run.")
    parser.add_argument("--a", dest="label_a", default=None, help="Baseline label for `compare`.")
    parser.add_argument("--b", dest="label_b", default=None, help="Candidate label for `compare`.")
    parser.add_argument("--label", default=None, help="Optional label filter for by_family/fooled_by/gate_blocks.")
    parser.add_argument("--role", choices=sorted(ALLOWED_CASE_ROLES), default=None, help="Optional case role filter.")
    parser.add_argument("--final-check", action="store_true", help="Allow reading hold-out cases/truth.")
    parser.add_argument("--database", default=DEFAULT_DATABASE, help="ClickHouse database name.")
    parser.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON output.")
    args = parser.parse_args()

    payload = run_named_query(
        args.name,
        database=args.database,
        label=args.label,
        label_a=args.label_a,
        label_b=args.label_b,
        role=args.role,
        final_check=args.final_check,
    )
    if args.as_json:
        print(json.dumps(payload, indent=2, default=str))
    else:
        print(format_query_table(payload))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
