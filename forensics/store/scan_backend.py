"""ClickHouse-backed analytical backend for the scanner's three heaviest aggregations.

Overview:
    Runs Audit Clue's heaviest forensic aggregations as single SQL statements over the shared
    ClickHouse store tables (`audit_clue.ledger`, partitioned by dataset) at both Practice
    (108k rows) and Final (1M+ rows) scale, next to the scanner's own detectors, which run on
    the per-case ClickHouse database (`forensics.sql_engine.get_ledger_connection`).
    `use_store=True|False` selects the path for three core aggregations:
    1. `duplicate_vendor_payments`: payments per vendor with duplicate amount, reversal
       exclusion, and invoice-stem similarity matching (`editDistance <= 2` / affix stripping).
    2. `payroll_after_final_pay`: regular payroll lines posted after a 'final pay' /
       'severance' / 'termination pay' memo per employee.
    3. `approver_over_authority_limit`: entries whose amount exceeds the approver's
       effective authority limit joined to `staff`, `authority_matrix`, and `delegations`.

Use Cases:
    - Comparing the store SQL aggregation outputs against the case-database scanner on
      Practice and reporting exact matches and any differences honestly.
    - Timing all three aggregations on Practice (108k rows) and `scale10` (~1.08M rows).
"""

from __future__ import annotations

import argparse
import json
import time
from collections import defaultdict
from pathlib import Path
from typing import Any

from forensics import detectors, records_parser, sql_engine
from forensics.store.config import (
    AUTHORITY_LIMIT_TOLERANCE,
    DEFAULT_DATABASE,
    DUP_INVOICE_MAX_GAP_DAYS,
    DUP_INVOICE_MIN_EXPOSURE,
    validate_database_name,
    validate_partition_key,
)
from forensics.store.schema import get_store_client

# ---------------------------------------------------------------------------
# Parameterized ClickHouse SQL Builders (Fixed Allowlisted Identifiers Only)
# ---------------------------------------------------------------------------


def build_duplicate_vendor_payments_sql(
    *,
    database: str = DEFAULT_DATABASE,
    dataset: str,
    max_gap_days: int = DUP_INVOICE_MAX_GAP_DAYS,
    min_exposure: float = DUP_INVOICE_MIN_EXPOSURE,
    pair_details: bool = False,
) -> tuple[str, dict[str, Any]]:
    """Build a vendor rollup or detailed pairs for unreversed double-paid invoices."""
    db = validate_database_name(database)
    ds = validate_partition_key(dataset, field_name="dataset")
    sql = f"""
    WITH (lhs, rhs) -> (
        lhs.1 != '' AND rhs.1 != '' AND (
            lhs.1 = rhs.1
            OR (length(lhs.2) >= 4 AND lhs.2 = rhs.2)
            OR (
                length(lhs.3) >= 5 AND length(rhs.3) >= 5 AND (
                    editDistance(lhs.3, rhs.3) <= 2
                    OR (
                        length(lhs.3) = length(rhs.3)
                        AND arraySort(extractAll(lhs.3, '.')) = arraySort(extractAll(rhs.3, '.'))
                        AND arrayCount(
                            ch -> ch.1 != ch.2,
                            arrayZipUnaligned(extractAll(lhs.3, '.'), extractAll(rhs.3, '.'))
                        ) <= 3
                    )
                )
            )
        )
    ) AS similar_invoice_refs,
    ap_entries AS (
        SELECT
            entry_number,
            posting_date,
            document_number,
            min(memo) AS entry_memo,
            trimBoth(extract(entry_memo, '^(.+?)\\\\s+(?:inv|credit note|cn|reversal)\\\\s+')) AS vendor,
            lowerUTF8(replaceRegexpAll(vendor, '\\\\s+', ' ')) AS vnorm,
            upperUTF8(trimBoth(document_number)) AS doc_upper,
            replaceRegexpOne(
                replaceRegexpOne(doc_upper, '^(?:A|R|CR|DUP|REV|COPY)-', ''),
                '(?:-[A0-9]|/[0-9]+|R)$',
                ''
            ) AS inv_stem,
            replaceRegexpOne(inv_stem, '^(?:20\\\\d{{2}}|19\\\\d{{2}})[-/]', '') AS inv_core,
            sumIf(credit - debit, position(account, 'AP 001') > 0) AS net_ap
        FROM {db}.ledger
        WHERE dataset = {{ds:String}} AND source = 'Accounts Payable'
        GROUP BY entry_number, posting_date, document_number
        HAVING vnorm != ''
    ),
    cd_paid AS (
        SELECT
            min(memo) AS entry_memo,
            lowerUTF8(replaceRegexpAll(trimBoth(extract(entry_memo, '^AP pymt - (.+?)\\\\s+inv\\\\s+')), '\\\\s+', ' ')) AS vnorm,
            upperUTF8(trimBoth(extract(entry_memo, '^AP pymt - .+?\\\\s+inv\\\\s+(.+)$'))) AS inv_upper,
            sumIf(debit - credit, position(account, 'AP 001') > 0) AS net_paid
        FROM {db}.ledger
        WHERE dataset = {{ds:String}} AND source = 'Cash Disbursements'
        GROUP BY entry_number, posting_date, document_number
        HAVING net_paid > 0 AND vnorm != '' AND inv_upper != ''
    ),
    cd_paid_keys AS (
        SELECT DISTINCT vnorm, inv_upper FROM cd_paid
    ),
    reversals AS (
        SELECT
            vnorm,
            -net_ap AS amt,
            groupArray(posting_date) AS rev_dates
        FROM ap_entries
        WHERE net_ap < 0
        GROUP BY vnorm, amt
    ),
    pos_ap AS (
        SELECT
            entry_number,
            posting_date,
            document_number,
            vendor,
            vnorm,
            tuple(doc_upper, inv_stem, inv_core) AS invoice_ref,
            net_ap AS amt,
            toYYYYMM(posting_date) AS ym
        FROM ap_entries
        WHERE net_ap > 0
    ),
    recurring_candidates AS (
        SELECT
            vnorm,
            amt,
            groupArray(invoice_ref) AS refs,
            count() AS cnt,
            uniqExact(ym) AS distinct_months
        FROM pos_ap
        GROUP BY vnorm, amt
        HAVING cnt >= 4 AND distinct_months >= 3
    ),
    recurring AS (
        SELECT c.vnorm AS vnorm, c.amt AS amt, 1 AS is_recurring
        FROM recurring_candidates AS c
        LEFT JOIN reversals AS rv ON c.vnorm = rv.vnorm AND c.amt = rv.amt
        WHERE empty(rv.rev_dates)
          AND NOT arrayExists(
              i -> arrayExists(ref -> similar_invoice_refs(c.refs[i], ref), arraySlice(c.refs, i + 1)),
              arrayEnumerate(c.refs)
          )
    ),
    paid_pos_ap AS (
        SELECT
            p.entry_number AS entry_number,
            p.posting_date AS posting_date,
            p.document_number AS document_number,
            p.vendor AS vendor,
            p.vnorm AS vnorm,
            p.invoice_ref AS invoice_ref,
            p.amt AS amt
        FROM pos_ap AS p
        INNER JOIN cd_paid_keys AS c ON p.vnorm = c.vnorm AND p.invoice_ref.1 = c.inv_upper
        LEFT JOIN recurring AS r ON p.vnorm = r.vnorm AND p.amt = r.amt
        WHERE r.is_recurring = 0
    ),
    raw_pairs AS (
        SELECT
            a.vnorm AS vnorm,
            a.vendor AS vendor,
            a.amt AS amt,
            a.entry_number AS entry_a,
            b.entry_number AS entry_b,
            a.invoice_ref.1 AS doc_a,
            b.invoice_ref.1 AS doc_b,
            dateDiff('day', a.posting_date, b.posting_date) AS gap_days,
            similar_invoice_refs(a.invoice_ref, b.invoice_ref) AS similar_ref,
            arrayExists(
                rd -> abs(dateDiff('day', a.posting_date, rd)) <= {{max_gap_days:Int32}},
                rv.rev_dates
            ) AS has_reversal
        FROM paid_pos_ap AS a
        INNER JOIN paid_pos_ap AS b
            ON a.vnorm = b.vnorm AND a.amt = b.amt
        LEFT JOIN reversals AS rv
            ON a.vnorm = rv.vnorm AND a.amt = rv.amt
        WHERE (a.posting_date < b.posting_date OR (a.posting_date = b.posting_date AND a.entry_number < b.entry_number))
          AND dateDiff('day', a.posting_date, b.posting_date) <= {{max_gap_days:Int32}}
    ),
    valid_pairs AS (
        SELECT * FROM raw_pairs WHERE NOT has_reversal
    ),
    dedup_b_entries AS (
        SELECT
            vnorm,
            entry_b,
            max(amt) AS entry_amt
        FROM valid_pairs
        GROUP BY vnorm, entry_b
    ),
    vendor_exposure AS (
        SELECT
            vnorm,
            sum(entry_amt) AS total_dup_exposure,
            groupArray(entry_b) AS dup_entries
        FROM dedup_b_entries
        GROUP BY vnorm
    )
    """
    if pair_details:
        sql += f"""
        SELECT
            vp.vendor AS supplier,
            s.supplier_id AS supplier_id,
            vp.entry_a AS entry_a,
            vp.entry_b AS entry_b,
            vp.doc_a AS invoice_a,
            vp.doc_b AS invoice_b,
            vp.amt AS amount,
            vp.gap_days AS gap_days
        FROM valid_pairs AS vp
        INNER JOIN vendor_exposure AS ve ON vp.vnorm = ve.vnorm
        LEFT JOIN (
            SELECT
                lowerUTF8(replaceRegexpAll(trimBoth(name), '\\\\s+', ' ')) AS vnorm,
                if(uniqExact(supplier_id) = 1, min(supplier_id), '') AS supplier_id
            FROM {db}.suppliers
            WHERE dataset = {{ds:String}}
            GROUP BY vnorm
        ) AS s ON vp.vnorm = s.vnorm
        WHERE toFloat64(ve.total_dup_exposure) >= {{min_exposure:Float64}}
        ORDER BY vp.vnorm, vp.entry_a, vp.entry_b
        """
    else:
        sql += """
    SELECT
        vp.vnorm AS vnorm,
        min(vp.vendor) AS vendor,
        count() AS pair_count,
        countIf(vp.similar_ref) AS similar_stem_pairs,
        length(ve.dup_entries) AS dup_entry_count,
        toFloat64(ve.total_dup_exposure) AS total_dup_exposure,
        arraySort(ve.dup_entries) AS dup_entries
    FROM valid_pairs AS vp
    INNER JOIN vendor_exposure AS ve ON vp.vnorm = ve.vnorm
    GROUP BY vp.vnorm, ve.total_dup_exposure, ve.dup_entries
    HAVING toFloat64(ve.total_dup_exposure) >= {min_exposure:Float64}
    ORDER BY similar_stem_pairs DESC, ve.total_dup_exposure DESC, vp.vnorm ASC
    """
    return sql.strip(), {
        "ds": ds,
        "max_gap_days": int(max_gap_days),
        "min_exposure": float(min_exposure),
    }


def build_payroll_after_final_pay_sql(
    *,
    database: str = DEFAULT_DATABASE,
    dataset: str,
) -> tuple[str, dict[str, Any]]:
    """Build parameterized ClickHouse SQL for payroll postings occurring after an exit memo."""
    db = validate_database_name(database)
    ds = validate_partition_key(dataset, field_name="dataset")
    sql = f"""
    WITH pay_lines AS (
        SELECT
            entry_number,
            posting_date,
            memo,
            extract(memo, 'employee\\\\s+([0-9]+)') AS emp_no,
            round(toFloat64(debit), 2) AS gross,
            (
                positionCaseInsensitive(memo, 'final pay') > 0
                OR positionCaseInsensitive(memo, 'severance') > 0
                OR positionCaseInsensitive(memo, 'termination pay') > 0
            ) AS is_exit
        FROM {db}.ledger
        WHERE dataset = {{ds:String}}
          AND source = 'Payroll'
          AND position(account, 'WAGES 001') > 0
    ),
    exits AS (
        SELECT
            emp_no,
            minIf(posting_date, is_exit) AS first_exit_date,
            argMinIf(entry_number, tuple(posting_date, entry_number), is_exit) AS first_exit_entry,
            argMinIf(memo, tuple(posting_date, entry_number), is_exit) AS first_exit_memo
        FROM pay_lines
        WHERE emp_no != ''
        GROUP BY emp_no
        HAVING countIf(is_exit) > 0
    ),
    staff_lookup AS (
        SELECT employee_no, any(name) AS employee_name
        FROM {db}.staff
        WHERE dataset = {{ds:String}} AND employee_no != ''
        GROUP BY employee_no
    )
    SELECT
        p.emp_no AS emp_no,
        s.employee_name AS employee_name,
        e.first_exit_date AS first_exit_date,
        e.first_exit_entry AS first_exit_entry,
        count() AS post_term_count,
        round(sum(p.gross), 2) AS post_term_total,
        max(p.posting_date) AS last_post_term_date,
        arraySort(groupUniqArray(p.entry_number)) AS post_term_entries
    FROM pay_lines AS p
    INNER JOIN exits AS e ON p.emp_no = e.emp_no
    INNER JOIN staff_lookup AS s ON p.emp_no = s.employee_no
    WHERE p.posting_date > e.first_exit_date AND NOT p.is_exit
    GROUP BY p.emp_no, s.employee_name, e.first_exit_date, e.first_exit_entry
    ORDER BY post_term_total DESC, p.emp_no ASC
    """
    return sql.strip(), {"ds": ds}


def build_approver_over_authority_limit_sql(
    *,
    database: str = DEFAULT_DATABASE,
    dataset: str,
    wires_only: bool = False,
    tolerance: float = AUTHORITY_LIMIT_TOLERANCE,
) -> tuple[str, dict[str, Any]]:
    """Build parameterized ClickHouse SQL for entries approved above effective authority + delegations."""
    db = validate_database_name(database)
    ds = validate_partition_key(dataset, field_name="dataset")
    wire_filter = (
        "AND source = 'General' AND (startsWith(document_number, 'WIRE-') OR startsWith(memo, 'Wire payment'))"
        if wires_only
        else ""
    )
    sql = f"""
    WITH auth_limits AS (
        SELECT
            lowerUTF8(trimBoth(title)) AS title_key,
            max(lowerUTF8(trimBoth(approval_limit)) = 'unlimited') AS is_unlimited,
            max(
                if(
                    lowerUTF8(trimBoth(approval_limit)) = 'unlimited',
                    0.0,
                    toFloat64OrZero(replaceRegexpAll(approval_limit, '[^0-9.]', ''))
                )
            ) AS limit_amt
        FROM {db}.authority_matrix
        WHERE dataset = {{ds:String}} AND title != ''
        GROUP BY title_key
    ),
    staff_limits AS (
        SELECT
            s.person_id AS person_id,
            any(s.name) AS name,
            any(s.title) AS title,
            max(coalesce(a.is_unlimited, 0)) AS is_unlimited,
            max(coalesce(a.limit_amt, 0.0)) AS own_limit
        FROM {db}.staff AS s
        LEFT JOIN auth_limits AS a ON lowerUTF8(trimBoth(s.title)) = a.title_key
        WHERE s.dataset = {{ds:String}} AND s.person_id != ''
        GROUP BY s.person_id
    ),
    active_delegations AS (
        SELECT
            d.to_id AS to_id,
            d.valid_from AS valid_from,
            d.valid_to AS valid_to,
            coalesce(sl.is_unlimited, 0) AS from_unlimited,
            coalesce(sl.own_limit, 0.0) AS from_limit
        FROM {db}.delegations AS d
        LEFT JOIN staff_limits AS sl ON d.from_id = sl.person_id
        WHERE d.dataset = {{ds:String}}
          AND d.to_id != ''
          AND d.valid_from IS NOT NULL
          AND d.valid_to IS NOT NULL
    ),
    entries AS (
        SELECT
            entry_number,
            min(posting_date) AS entry_date,
            min(source) AS entry_source,
            min(document_number) AS entry_doc_no,
            min(memo) AS entry_memo,
            max(approver_id) AS entry_approver_id,
            round(sum(toFloat64(debit)), 2) AS entry_amount
        FROM {db}.ledger
        WHERE dataset = {{ds:String}}
          AND approver_id != ''
          {wire_filter}
        GROUP BY entry_number
        HAVING NOT startsWith(lowerUTF8(entry_memo), 'opening balance')
    ),
    evaluated AS (
        SELECT
            e.entry_number AS entry_number,
            e.entry_date AS posting_date,
            e.entry_source AS source,
            e.entry_approver_id AS approver_id,
            sl.name AS approver_name,
            sl.title AS approver_title,
            sl.own_limit AS own_limit,
            e.entry_amount AS entry_amount,
            greatest(
                sl.is_unlimited,
                maxIf(
                    ad.from_unlimited,
                    ad.valid_from IS NOT NULL
                    AND e.entry_date >= ad.valid_from
                    AND e.entry_date <= ad.valid_to
                )
            ) AS effective_unlimited,
            greatest(
                sl.own_limit,
                maxIf(
                    ad.from_limit,
                    ad.valid_from IS NOT NULL
                    AND e.entry_date >= ad.valid_from
                    AND e.entry_date <= ad.valid_to
                )
            ) AS effective_limit
        FROM entries AS e
        INNER JOIN staff_limits AS sl ON e.entry_approver_id = sl.person_id
        LEFT JOIN active_delegations AS ad ON e.entry_approver_id = ad.to_id
        GROUP BY
            e.entry_number,
            e.entry_date,
            e.entry_source,
            e.entry_approver_id,
            sl.name,
            sl.title,
            sl.is_unlimited,
            sl.own_limit,
            e.entry_amount
        HAVING effective_unlimited = 0 AND e.entry_amount > effective_limit + {{tol:Float64}}
    )
    SELECT
        approver_id,
        approver_name,
        approver_title,
        own_limit,
        count() AS over_limit_entries,
        round(max(entry_amount), 2) AS max_entry_amount,
        round(sum(entry_amount), 2) AS total_over_limit_amount,
        arraySlice(arraySort(groupArray(entry_number)), 1, 5) AS sample_entries
    FROM evaluated
    GROUP BY approver_id, approver_name, approver_title, own_limit
    ORDER BY total_over_limit_amount DESC, approver_id ASC
    """
    return sql.strip(), {"ds": ds, "tol": float(tolerance)}


# ---------------------------------------------------------------------------
# Execution & Parity Runners: store tables (`use_store=True`) vs case-database scanner
# ---------------------------------------------------------------------------


def _run_ch_query(client: Any, sql: str, params: dict[str, Any]) -> tuple[list[dict[str, Any]], float]:
    """Execute a parameterized ClickHouse query and return `(rows, elapsed_ms)`."""
    t0 = time.perf_counter()
    res = client.query(sql, parameters=params)
    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    cols = list(res.column_names)
    rows = [
        {col: (val.isoformat() if hasattr(val, "isoformat") else val) for col, val in zip(cols, r)}
        for r in res.result_rows
    ]
    return rows, elapsed_ms


def run_clickhouse_aggregations(
    dataset: str,
    *,
    client: Any | None = None,
    database: str = DEFAULT_DATABASE,
) -> dict[str, Any]:
    """Run all three heavy scanner aggregations in ClickHouse and return rows + timings."""
    ch = client or get_store_client()
    db = validate_database_name(database)

    dup_sql, dup_params = build_duplicate_vendor_payments_sql(database=db, dataset=dataset)
    dup_rows, dup_ms = _run_ch_query(ch, dup_sql, dup_params)

    pay_sql, pay_params = build_payroll_after_final_pay_sql(database=db, dataset=dataset)
    pay_rows, pay_ms = _run_ch_query(ch, pay_sql, pay_params)

    auth_all_sql, auth_all_params = build_approver_over_authority_limit_sql(
        database=db, dataset=dataset, wires_only=False
    )
    auth_all_rows, auth_all_ms = _run_ch_query(ch, auth_all_sql, auth_all_params)

    auth_wire_sql, auth_wire_params = build_approver_over_authority_limit_sql(
        database=db, dataset=dataset, wires_only=True
    )
    auth_wire_rows, auth_wire_ms = _run_ch_query(ch, auth_wire_sql, auth_wire_params)

    total_ms = round(dup_ms + pay_ms + auth_all_ms, 2)
    return {
        "engine": "clickhouse-store",
        "dataset": dataset,
        "total_ms": total_ms,
        "aggregations": {
            "duplicate_vendor_payments": {"elapsed_ms": dup_ms, "row_count": len(dup_rows), "rows": dup_rows},
            "payroll_after_final_pay": {"elapsed_ms": pay_ms, "row_count": len(pay_rows), "rows": pay_rows},
            "approver_over_authority_limit": {
                "elapsed_ms": auth_all_ms,
                "row_count": len(auth_all_rows),
                "rows": auth_all_rows,
            },
            "approver_over_authority_limit_wires": {
                "elapsed_ms": auth_wire_ms,
                "row_count": len(auth_wire_rows),
                "rows": auth_wire_rows,
            },
        },
    }


def run_case_scanner_aggregations(
    dataset: str,
    *,
    raw_data_dir: Path | None = None,
) -> dict[str, Any]:
    """Run the matching three aggregations through the scanner's detectors on the ClickHouse case database."""
    orig_rp = records_parser.RAW_DATA_DIR
    orig_sq = sql_engine.RAW_DATA_DIR
    try:
        if raw_data_dir is not None:
            records_parser.RAW_DATA_DIR = raw_data_dir
            sql_engine.RAW_DATA_DIR = raw_data_dir
            records_parser._RECORDS_CACHE.pop(dataset, None)
            old_con = sql_engine._CONNECTION_CACHE.pop(dataset, None)
            if old_con is not None:
                try:
                    old_con.close()
                except Exception:
                    pass

        ctx, cur = detectors._build_context(dataset)
        try:
            # 1. Duplicate vendor payments via the scanner detector
            t0 = time.perf_counter()
            ap_list, cd_list = detectors._fetch_ap_cd_rows(cur)
            dup_suspects, _ = detectors._detect_duplicate_invoices(ctx, ap_list, cd_list)
            dup_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            dup_rows = [
                {
                    "vnorm": detectors._norm_name(lead.entity_name),
                    "vendor": lead.entity_name,
                    "dup_entry_count": len(lead.all_transaction_ids),
                    "total_dup_exposure": round(
                        sum(ctx.entry_amounts.get(e, 0.0) for e in lead.all_transaction_ids), 2
                    ),
                    "dup_entries": sorted(lead.all_transaction_ids),
                }
                for lead in dup_suspects
            ]

            # 2. Payroll after final pay via the scanner detector
            t1 = time.perf_counter()
            pay_suspects, _ = detectors._detect_payroll_anomalies(ctx, cur)
            pay_ms = round((time.perf_counter() - t1) * 1000.0, 2)
            pay_rows = [
                {
                    "emp_no": str(lead.entity_id or "").replace("emp-", ""),
                    "entity_name": lead.entity_name,
                    "post_term_total": round(float(lead.exposure_override or 0.0), 2),
                    "all_entries": sorted(lead.all_transaction_ids),
                }
                for lead in pay_suspects
                if "payroll_after_termination" in lead.typologies
            ]

            # 3. Approver over authority limit (all sources + wires) via the scanner context
            t2 = time.perf_counter()
            raw_entries = cur.execute(
                """
                SELECT
                    "Entry number",
                    MIN("Posting date"),
                    MIN(Source),
                    MIN("Document number"),
                    MIN(Memo),
                    MAX("Approver ID"),
                    ROUND(SUM(COALESCE(Debit, 0)), 2)
                FROM ledger
                WHERE "Approver ID" IS NOT NULL AND "Approver ID" != ''
                GROUP BY "Entry number"
                """
            ).fetchall()
            over_all: dict[str, list[tuple[str, float]]] = defaultdict(list)
            over_wires: dict[str, list[tuple[str, float]]] = defaultdict(list)
            for eno, dt_val, src, doc_no, memo, appr_id, amt in raw_entries:
                memo_s = str(memo or "")
                if memo_s.lower().startswith("opening balance"):
                    continue
                appr = str(appr_id or "").strip()
                if appr not in ctx.staff_by_pid:
                    continue
                post_dt = detectors._to_date(dt_val)
                eff_unlim, eff_lim = ctx.effective_approval_limit_for(appr, post_dt)
                amt_f = float(amt or 0.0)
                if (not eff_unlim) and amt_f > eff_lim + AUTHORITY_LIMIT_TOLERANCE:
                    over_all[appr].append((str(eno), amt_f))
                    doc_s = str(doc_no or "")
                    if str(src or "") == "General" and (
                        doc_s.startswith("WIRE-") or memo_s.startswith("Wire payment")
                    ):
                        over_wires[appr].append((str(eno), amt_f))
            auth_ms = round((time.perf_counter() - t2) * 1000.0, 2)

            def _summarize_over(bucket: dict[str, list[tuple[str, float]]]) -> list[dict[str, Any]]:
                out: list[dict[str, Any]] = []
                for appr, items in bucket.items():
                    st = ctx.staff_by_pid[appr]
                    _, own_lim = ctx.approval_limit_for(appr)
                    entries_sorted = sorted(e for e, _ in items)
                    out.append(
                        {
                            "approver_id": appr,
                            "approver_name": st.get("Name", ""),
                            "approver_title": st.get("Title", ""),
                            "own_limit": own_lim,
                            "over_limit_entries": len(items),
                            "max_entry_amount": round(max(a for _, a in items), 2),
                            "total_over_limit_amount": round(sum(a for _, a in items), 2),
                            "sample_entries": entries_sorted[:5],
                        }
                    )
                out.sort(key=lambda r: (-r["total_over_limit_amount"], r["approver_id"]))
                return out

            auth_all_rows = _summarize_over(over_all)
            auth_wire_rows = _summarize_over(over_wires)
        finally:
            cur.close()
    finally:
        if raw_data_dir is not None:
            records_parser.RAW_DATA_DIR = orig_rp
            sql_engine.RAW_DATA_DIR = orig_sq

    return {
        "engine": "clickhouse-case",
        "dataset": dataset,
        "total_ms": round(dup_ms + pay_ms + auth_ms, 2),
        "aggregations": {
            "duplicate_vendor_payments": {"elapsed_ms": dup_ms, "row_count": len(dup_rows), "rows": dup_rows},
            "payroll_after_final_pay": {"elapsed_ms": pay_ms, "row_count": len(pay_rows), "rows": pay_rows},
            "approver_over_authority_limit": {
                "elapsed_ms": auth_ms,
                "row_count": len(auth_all_rows),
                "rows": auth_all_rows,
            },
            "approver_over_authority_limit_wires": {
                "elapsed_ms": auth_ms,
                "row_count": len(auth_wire_rows),
                "rows": auth_wire_rows,
            },
        },
    }


def run_scan_aggregations(
    dataset: str,
    *,
    use_store: bool = False,
    client: Any | None = None,
    database: str = DEFAULT_DATABASE,
    raw_data_dir: Path | None = None,
) -> dict[str, Any]:
    """Run the three heavy aggregations through the case-database scanner (default) or as
    single SQL statements over the shared store tables (`use_store=True`)."""
    if use_store:
        return run_clickhouse_aggregations(dataset, client=client, database=database)
    return run_case_scanner_aggregations(dataset, raw_data_dir=raw_data_dir)


def compare_store_vs_case_scanner(
    dataset: str = "practice",
    *,
    client: Any | None = None,
    database: str = DEFAULT_DATABASE,
    raw_data_dir: Path | None = None,
) -> dict[str, Any]:
    """Run all three aggregations on the store tables and the case-database scanner and report exact parity diffs."""
    store_res = run_scan_aggregations(dataset, use_store=True, client=client, database=database)
    case_res = run_scan_aggregations(dataset, use_store=False, raw_data_dir=raw_data_dir)

    store_agg = store_res["aggregations"]
    case_agg = case_res["aggregations"]

    # 1. Duplicate vendor payments comparison
    store_dup = {r["vnorm"]: r for r in store_agg["duplicate_vendor_payments"]["rows"]}
    case_dup = {r["vnorm"]: r for r in case_agg["duplicate_vendor_payments"]["rows"]}
    dup_common = sorted(set(store_dup) & set(case_dup))
    dup_only_store = sorted(set(store_dup) - set(case_dup))
    dup_only_case = sorted(set(case_dup) - set(store_dup))
    dup_entry_diffs = [
        {
            "vnorm": v,
            "store_entries": store_dup[v]["dup_entries"],
            "case_entries": case_dup[v]["dup_entries"],
            "store_exposure": store_dup[v]["total_dup_exposure"],
            "case_exposure": case_dup[v]["total_dup_exposure"],
        }
        for v in dup_common
        if store_dup[v]["dup_entries"] != case_dup[v]["dup_entries"]
    ]

    # 2. Payroll after final pay comparison
    store_pay = {r["emp_no"]: r for r in store_agg["payroll_after_final_pay"]["rows"]}
    case_pay = {r["emp_no"]: r for r in case_agg["payroll_after_final_pay"]["rows"]}
    pay_common = sorted(set(store_pay) & set(case_pay))
    pay_only_store = sorted(set(store_pay) - set(case_pay))
    pay_only_case = sorted(set(case_pay) - set(store_pay))
    pay_total_diffs = [
        {
            "emp_no": emp,
            "store_total": store_pay[emp]["post_term_total"],
            "case_total": case_pay[emp]["post_term_total"],
        }
        for emp in pay_common
        if abs(float(store_pay[emp]["post_term_total"]) - float(case_pay[emp]["post_term_total"])) > 0.01
    ]

    # 3. Approver over authority limit comparison (all sources + wires)
    def _diff_approvers(store_list: list[dict[str, Any]], case_list: list[dict[str, Any]]) -> dict[str, Any]:
        store_m = {r["approver_id"]: r for r in store_list}
        case_m = {r["approver_id"]: r for r in case_list}
        common = sorted(set(store_m) & set(case_m))
        count_diffs = [
            {
                "approver_id": aid,
                "store_entries": store_m[aid]["over_limit_entries"],
                "case_entries": case_m[aid]["over_limit_entries"],
                "store_total": store_m[aid]["total_over_limit_amount"],
                "case_total": case_m[aid]["total_over_limit_amount"],
            }
            for aid in common
            if (
                int(store_m[aid]["over_limit_entries"]) != int(case_m[aid]["over_limit_entries"])
                or abs(float(store_m[aid]["total_over_limit_amount"]) - float(case_m[aid]["total_over_limit_amount"])) > 0.05
            )
        ]
        return {
            "store_approvers": len(store_m),
            "case_approvers": len(case_m),
            "matched_approvers": len(common),
            "only_in_store": sorted(set(store_m) - set(case_m)),
            "only_in_case_scanner": sorted(set(case_m) - set(store_m)),
            "count_or_total_diffs": count_diffs,
            "exact_match": (
                set(store_m) == set(case_m) and len(count_diffs) == 0
            ),
        }

    return {
        "dataset": dataset,
        "store_ms": {k: v["elapsed_ms"] for k, v in store_agg.items()},
        "case_scanner_ms": {k: v["elapsed_ms"] for k, v in case_agg.items()},
        "duplicate_vendor_payments": {
            "store_vendors": len(store_dup),
            "case_vendors": len(case_dup),
            "matched_vendors": len(dup_common),
            "only_in_store": dup_only_store,
            "only_in_case_scanner": dup_only_case,
            "entry_diffs": dup_entry_diffs,
            "exact_match": set(store_dup) == set(case_dup) and len(dup_entry_diffs) == 0,
        },
        "payroll_after_final_pay": {
            "store_employees": len(store_pay),
            "case_employees": len(case_pay),
            "matched_employees": len(pay_common),
            "only_in_store": pay_only_store,
            "only_in_case_scanner": pay_only_case,
            "total_diffs": pay_total_diffs,
            "exact_match": set(store_pay) == set(case_pay) and len(pay_total_diffs) == 0,
        },
        "approver_over_authority_limit": _diff_approvers(
            store_agg["approver_over_authority_limit"]["rows"],
            case_agg["approver_over_authority_limit"]["rows"],
        ),
        "approver_over_authority_limit_wires": _diff_approvers(
            store_agg["approver_over_authority_limit_wires"]["rows"],
            case_agg["approver_over_authority_limit_wires"]["rows"],
        ),
    }


def main() -> int:
    """CLI entrypoint to run the scan aggregations on either path and compare the two."""
    parser = argparse.ArgumentParser(
        description="Run the three heavy scan aggregations on the shared ClickHouse store tables or "
        "through the scanner on the per-case ClickHouse database, and compare the two paths."
    )
    parser.add_argument("--dataset", default="practice", help="Dataset id to query (e.g. practice, scale10).")
    parser.add_argument(
        "--use-store", "--use-clickhouse", dest="use_store", action="store_true",
        help="Run single-statement SQL on the shared store tables (`<database>.ledger`) instead of "
        "the scanner on the case database. `--use-clickhouse` is the old name of this flag.",
    )
    parser.add_argument("--compare", action="store_true", help="Compare the store SQL against the case-database scanner.")
    parser.add_argument("--raw-data-dir", type=Path, default=None, help="Optional raw_data root for the case-database scanner.")
    parser.add_argument("--database", default=DEFAULT_DATABASE, help="ClickHouse database name.")
    parser.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON output.")
    args = parser.parse_args()

    if args.compare:
        payload = compare_store_vs_case_scanner(
            args.dataset, database=args.database, raw_data_dir=args.raw_data_dir
        )
    else:
        payload = run_scan_aggregations(
            args.dataset,
            use_store=args.use_store,
            database=args.database,
            raw_data_dir=args.raw_data_dir,
        )

    print(json.dumps(payload, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
