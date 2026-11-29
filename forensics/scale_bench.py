"""1M-line synthetic ledger generator and per-stage performance benchmark for Audit Clue.

Replicates the Practice ledger (~107.9k lines) ~10x into a temporary directory with
deterministic remapping of Entry numbers, Line IDs, Document numbers, dates, vendors,
customers, and employee IDs so replicated copies do not collapse into duplicates of each
other. Measures per-stage wall time and peak memory across the full zero-PBC scan pipeline
and verifies that Practice-ledger leads are unchanged.
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import gc
import gzip
import json
import os
import random
import re
import resource
import shutil
import sys
import tempfile
import time
import tracemalloc
from pathlib import Path
from typing import Any

# Ensure app/audit-clue is importable when run as a script
_APP_ROOT = Path(__file__).resolve().parent.parent
if str(_APP_ROOT) not in sys.path:
    sys.path.insert(0, str(_APP_ROOT))

from forensics import detectors, records_parser, sql_engine
from forensics.config import (
    DEFAULT_RAW_DATA_DIR,
    DEFAULT_SCALE_COPIES,
    DEFAULT_SCALE_SEED,
    SCALE_TARGET_MEMORY_GB,
    SCALE_TARGET_SECONDS,
    WORKTREE_PRACTICE_FALLBACK_DIR,
)

_ENTRY_RE = re.compile(r"\b(GJ-\d{4}-)(\d+)\b")
_LINE_ID_RE = re.compile(r"^(JEL-)(\d+)$")
_PID_RE = re.compile(r"^(p-)(\d+)$")
_PID_INLINE_RE = re.compile(r"\(p-(\d+)\)")
_EMP_MEMO_RE = re.compile(r"\b(employee\s+)(\d+)\b")
_SR_MEMO_RE = re.compile(r"\b(SR\s+)(\d+)\b")
_INV_FOR_RE = re.compile(r"\b(for\s+INV-)(\d+)\b")
_AP_INV_MEMO_RE = re.compile(r"^(.+?)(\s+(?:inv|credit note|cn|reversal)\s+)(.+)$")
_CD_MEMO_RE = re.compile(r"^(AP pymt - )(.+?)(\s+inv\s+)(.+)$")
_SALES_INV_MEMO_RE = re.compile(r"^(.+?)(\s+inv\s+)(INV-\d+)(\s+SR\s+\d+)?$")
_SALES_CN_MEMO_RE = re.compile(r"^(.+?)(\s+credit note\s+)(.+)$")
_WIRE_MEMO_RE = re.compile(
    r"^(Wire payment\s*-\s*)(.+?)(\s+(?:settlement of account|settlement instalment|per agreement|"
    r"monthly retainer|membership dues|service fee|relocation allowance|payroll withholdings|"
    r"sales tax|rent|premium|settlement|retainer|instalment|deposit|advance|refund|"
    r"reimbursement|distribution|dividend)\b.*|$)",
    flags=re.IGNORECASE,
)
_DEPOSIT_MEMO_RE = re.compile(r"^(Deposit\s*-\s*)(.+)$")
_DOC_NUM_PREFIX_RE = re.compile(r"^([A-Za-z-]+)(\d+)(.*)$")


def resolve_practice_dir(explicit_dir: str | None = None) -> Path:
    """Resolve the read-only Practice dataset directory without modifying external files."""
    if explicit_dir:
        p = Path(explicit_dir).expanduser().resolve()
        if not (p / "ledger.csv.gz").exists():
            raise FileNotFoundError(f"Practice ledger not found under: {p}")
        return p

    local_practice = DEFAULT_RAW_DATA_DIR / "practice"
    if (local_practice / "ledger.csv.gz").exists():
        return local_practice

    if (WORKTREE_PRACTICE_FALLBACK_DIR / "ledger.csv.gz").exists():
        return WORKTREE_PRACTICE_FALLBACK_DIR

    raise FileNotFoundError(
        "Practice dataset not found. Pass --practice-dir pointing to raw_data/practice."
    )


def _get_rss_mb() -> float:
    """Return current process peak RSS in megabytes (macOS returns bytes, Linux KB)."""
    usage = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    if sys.platform == "darwin":
        return usage / (1024.0 * 1024.0)
    return usage / 1024.0


def _remap_doc_number(doc_no: str, copy_idx: int) -> str:
    """Deterministically remap a document number for replica copy_idx >= 1."""
    if not doc_no or copy_idx == 0:
        return doc_no
    if doc_no.startswith("Not applicable"):
        return doc_no
    if doc_no.startswith("INV-"):
        return f"INV-{copy_idx}{doc_no[4:]}"
    if doc_no.startswith("DN-"):
        return f"DN-{copy_idx}{doc_no[3:]}"
    if doc_no.startswith("EC-"):
        return f"EC-{copy_idx}{doc_no[3:]}"
    if doc_no.startswith("WIRE-"):
        return f"WIRE-{copy_idx}{doc_no[5:]}"
    if doc_no.startswith("PAYREF-"):
        return f"PAYREF-{copy_idx}{doc_no[7:]}"
    if doc_no.startswith("PAYSLIP-"):
        parts = doc_no.rsplit("-", 1)
        if len(parts) == 2 and parts[1].isdigit():
            return f"{parts[0]}-{copy_idx}{parts[1]}"
        return f"{doc_no}-C{copy_idx}"
    if doc_no.isdigit():
        return f"{copy_idx}{doc_no}"
    return f"C{copy_idx}-{doc_no}"


def _remap_inv_ref(inv_ref: str, copy_idx: int) -> str:
    """Remap an invoice reference token inside AP/CD memos consistently with Document number."""
    if not inv_ref or copy_idx == 0:
        return inv_ref
    token = inv_ref.strip()
    if token.startswith("INV-"):
        return f"INV-{copy_idx}{token[4:]}"
    if token.isdigit():
        return f"{copy_idx}{token}"
    # Preserve affix-style altered invoice numbers like R-INV-747501 -> R-INV-1747501
    if "INV-" in token:
        return token.replace("INV-", f"INV-{copy_idx}", 1)
    return f"C{copy_idx}-{token}"


def _remap_date(date_str: str, delta_days: int) -> str:
    """Shift MM/DD/YYYY or YYYY-MM-DD date string by delta_days."""
    if not date_str or delta_days == 0:
        return date_str
    s = date_str.strip()
    if "/" in s:
        try:
            d = dt.datetime.strptime(s, "%m/%d/%Y").date()
            return (d + dt.timedelta(days=delta_days)).strftime("%m/%d/%Y")
        except ValueError:
            return date_str
    if "-" in s:
        try:
            d = dt.datetime.strptime(s[:10], "%Y-%m-%d").date()
            return (d + dt.timedelta(days=delta_days)).strftime("%Y-%m-%d")
        except ValueError:
            return date_str
    return date_str


def _remap_entity_name(name: str, copy_idx: int) -> str:
    """Prefix vendor/customer/payee names with a deterministic replica tag."""
    if not name or copy_idx == 0:
        return name
    return f"R{copy_idx:02d} {name}"


def _remap_person_name(name: str, copy_idx: int) -> str:
    """Tag person names for replica copies while preserving SYSTEM and empty values."""
    if not name or name == "SYSTEM" or copy_idx == 0:
        return name
    return f"{name} R{copy_idx:02d}"


def _remap_pid(pid: str, copy_idx: int) -> str:
    """Remap p-00169 -> p-0100169 for replica copy_idx >= 1."""
    if not pid or copy_idx == 0:
        return pid
    m = _PID_RE.match(pid.strip())
    if m:
        return f"{m.group(1)}{copy_idx:02d}{m.group(2)}"
    return f"{pid}-{copy_idx}"


def _remap_empno(empno: str, copy_idx: int) -> str:
    """Remap numeric employee ID 770089 -> 1770089 for replica copy_idx >= 1."""
    if not empno or copy_idx == 0:
        return empno
    return f"{copy_idx}{empno.strip()}"


def _remap_memo(memo: str, source: str, copy_idx: int) -> str:
    """Remap entity names, invoice refs, employee numbers, and GJ refs inside Memo."""
    if not memo or copy_idx == 0:
        return memo

    out = _ENTRY_RE.sub(lambda m: f"{m.group(1)}{copy_idx}{m.group(2)}", memo)
    out = _EMP_MEMO_RE.sub(lambda m: f"{m.group(1)}{copy_idx}{m.group(2)}", out)
    out = _SR_MEMO_RE.sub(lambda m: f"{m.group(1)}{copy_idx}{m.group(2)}", out)

    if source == "Accounts Payable":
        m = _AP_INV_MEMO_RE.match(out)
        if m:
            vendor, sep, ref = m.group(1), m.group(2), m.group(3)
            return f"{_remap_entity_name(vendor, copy_idx)}{sep}{_remap_inv_ref(ref, copy_idx)}"
    elif source == "Cash Disbursements":
        m = _CD_MEMO_RE.match(out)
        if m:
            prefix, vendor, sep, ref = m.group(1), m.group(2), m.group(3), m.group(4)
            return f"{prefix}{_remap_entity_name(vendor, copy_idx)}{sep}{_remap_inv_ref(ref, copy_idx)}"
    elif source == "Sales":
        m = _SALES_INV_MEMO_RE.match(out)
        if m:
            cust, sep, inv, sr = m.group(1), m.group(2), m.group(3), m.group(4) or ""
            return f"{_remap_entity_name(cust, copy_idx)}{sep}{_remap_inv_ref(inv, copy_idx)}{sr}"
        m_cn = _SALES_CN_MEMO_RE.match(out)
        if m_cn:
            cust, sep, rest = m_cn.group(1), m_cn.group(2), m_cn.group(3)
            return f"{_remap_entity_name(cust, copy_idx)}{sep}{_remap_inv_ref(rest, copy_idx)}"
    elif source == "Inventory":
        out = _INV_FOR_RE.sub(lambda m: f"{m.group(1)}{copy_idx}{m.group(2)}", out)
    elif source in ("General", "Property"):
        m = _WIRE_MEMO_RE.match(out)
        if m:
            prefix, payee, tail = m.group(1), m.group(2), m.group(3)
            return f"{prefix}{_remap_entity_name(payee, copy_idx)}{tail}"
    elif source == "Cash Receipts":
        m = _DEPOSIT_MEMO_RE.match(out)
        if m:
            return f"{m.group(1)}{_remap_entity_name(m.group(2), copy_idx)}"

    return out


def _replicate_metadata_csv(
    src_path: Path,
    dst_path: Path,
    copies: int,
    row_mapper: Any,
) -> None:
    """Copy a Cortea metadata-prefixed CSV and append remapped rows for copies 1..copies-1."""
    lines = src_path.read_text(encoding="utf-8", errors="replace").splitlines()
    blank_idx = next((idx for idx, line in enumerate(lines) if line.strip() == ""), None)

    if blank_idx is not None:
        meta_lines = lines[: blank_idx + 1]
        data_lines = [line for line in lines[blank_idx + 1 :] if line.strip()]
    else:
        meta_lines = []
        data_lines = [line for line in lines if line.strip()]

    if not data_lines:
        shutil.copy2(src_path, dst_path)
        return

    reader = csv.reader(data_lines)
    header = next(reader)
    base_rows = list(reader)

    dst_path.parent.mkdir(parents=True, exist_ok=True)
    with dst_path.open("w", encoding="utf-8", newline="") as out_f:
        for ml in meta_lines:
            out_f.write(ml + "\n")
        writer = csv.writer(out_f)
        writer.writerow(header)
        for row in base_rows:
            writer.writerow(row)
        for copy_idx in range(1, copies):
            for row in base_rows:
                writer.writerow(row_mapper(header, row, copy_idx))


def build_synthetic_dataset(
    practice_dir: Path,
    target_dir: Path,
    copies: int = DEFAULT_SCALE_COPIES,
    seed: int = DEFAULT_SCALE_SEED,
) -> dict[str, Any]:
    """Generate a ~1M-line synthetic dataset in target_dir by replicating practice_dir."""
    t0 = time.perf_counter()
    rng = random.Random(seed)
    target_dir.mkdir(parents=True, exist_ok=True)

    # Copy records directory first, then expand master CSVs so remapped IDs/vendors resolve cleanly
    src_records = practice_dir / "records"
    dst_records = target_dir / "records"
    if dst_records.exists():
        shutil.rmtree(dst_records)
    shutil.copytree(src_records, dst_records)

    # Deterministic week-multiple date shifts per copy (preserves Tue/Thu payment-run weekdays)
    week_choices = [-21, -14, -7, 7, 14, 21, 28]
    date_shifts = [0] + [rng.choice(week_choices) for _ in range(1, copies)]

    # Expand staff-directory.csv
    staff_csv = src_records / "company" / "staff-directory.csv"
    if staff_csv.exists():
        def _map_staff(header: list[str], row: list[str], k: int) -> list[str]:
            r = list(row)
            idx = {h.strip(): i for i, h in enumerate(header)}
            if "Person ID" in idx and r[idx["Person ID"]]:
                r[idx["Person ID"]] = _remap_pid(r[idx["Person ID"]], k)
            if "Employee no" in idx and r[idx["Employee no"]]:
                r[idx["Employee no"]] = _remap_empno(r[idx["Employee no"]], k)
            if "Name" in idx and r[idx["Name"]]:
                r[idx["Name"]] = _remap_person_name(r[idx["Name"]], k)
            if "Manager" in idx and r[idx["Manager"]] and r[idx["Manager"]] != "-":
                r[idx["Manager"]] = _remap_person_name(r[idx["Manager"]], k)
            return r

        _replicate_metadata_csv(staff_csv, dst_records / "company" / "staff-directory.csv", copies, _map_staff)

    # Expand supplier-list.csv
    sup_csv = src_records / "company" / "supplier-list.csv"
    if sup_csv.exists():
        def _map_sup(header: list[str], row: list[str], k: int) -> list[str]:
            r = list(row)
            idx = {h.strip(): i for i, h in enumerate(header)}
            if "Supplier ID" in idx and r[idx["Supplier ID"]]:
                r[idx["Supplier ID"]] = f"{r[idx['Supplier ID']]}-R{k:02d}"
            if "Name" in idx and r[idx["Name"]]:
                r[idx["Name"]] = _remap_entity_name(r[idx["Name"]], k)
            return r

        _replicate_metadata_csv(sup_csv, dst_records / "company" / "supplier-list.csv", copies, _map_sup)

    # Expand customer-list.csv
    cust_csv = src_records / "company" / "customer-list.csv"
    if cust_csv.exists():
        def _map_cust(header: list[str], row: list[str], k: int) -> list[str]:
            r = list(row)
            idx = {h.strip(): i for i, h in enumerate(header)}
            if "Customer ID" in idx and r[idx["Customer ID"]]:
                r[idx["Customer ID"]] = f"{r[idx['Customer ID']]}-R{k:02d}"
            if "Name" in idx and r[idx["Name"]]:
                r[idx["Name"]] = _remap_entity_name(r[idx["Name"]], k)
            return r

        _replicate_metadata_csv(cust_csv, dst_records / "company" / "customer-list.csv", copies, _map_cust)

    # Expand disclosures/all.csv
    disc_csv = src_records / "disclosures" / "all.csv"
    if disc_csv.exists():
        def _map_disc(header: list[str], row: list[str], k: int) -> list[str]:
            r = list(row)
            idx = {h.strip(): i for i, h in enumerate(header)}
            if "Employee" in idx and r[idx["Employee"]]:
                r[idx["Employee"]] = _PID_INLINE_RE.sub(
                    lambda m: f"(p-{k:02d}{m.group(1)})",
                    r[idx["Employee"]],
                )
            if "Supplier" in idx and r[idx["Supplier"]] and r[idx["Supplier"]] != "-":
                r[idx["Supplier"]] = _remap_entity_name(r[idx["Supplier"]], k)
            if "Supplier ID" in idx and r[idx["Supplier ID"]] and r[idx["Supplier ID"]] != "-":
                r[idx["Supplier ID"]] = f"{r[idx['Supplier ID']]}-R{k:02d}"
            return r

        _replicate_metadata_csv(disc_csv, dst_records / "disclosures" / "all.csv", copies, _map_disc)

    # Expand delegations/all.csv
    del_csv = src_records / "delegations" / "all.csv"
    if del_csv.exists():
        def _map_del(header: list[str], row: list[str], k: int) -> list[str]:
            r = list(row)
            idx = {h.strip(): i for i, h in enumerate(header)}
            shift = date_shifts[k]
            for col in ("From", "To"):
                if col in idx and r[idx[col]]:
                    r[idx[col]] = _PID_INLINE_RE.sub(lambda m: f"(p-{k:02d}{m.group(1)})", r[idx[col]])
            for col in ("Valid from", "Valid to"):
                if col in idx and r[idx[col]]:
                    r[idx[col]] = _remap_date(r[idx[col]], shift)
            return r

        _replicate_metadata_csv(del_csv, dst_records / "delegations" / "all.csv", copies, _map_del)

    # Read base ledger once into memory (107k rows is ~25 MB) and write gzipped 10x ledger
    src_ledger = practice_dir / "ledger.csv.gz"
    dst_ledger = target_dir / "ledger.csv.gz"

    with gzip.open(src_ledger, "rt", encoding="utf-8", newline="") as in_f:
        reader = csv.reader(in_f)
        header = next(reader)
        base_rows = list(reader)

    col_idx = {name: i for i, name in enumerate(header)}
    i_entry = col_idx["Entry number"]
    i_line_id = col_idx["Line ID"]
    i_parent_id = col_idx["Parent line ID"]
    i_date = col_idx["Posting date"]
    i_source = col_idx["Source"]
    i_doc = col_idx["Document number"]
    i_memo = col_idx["Memo"]
    i_prep = col_idx["Preparer"]
    i_app = col_idx["Approver"]
    i_prep_id = col_idx["Preparer ID"]
    i_app_id = col_idx["Approver ID"]

    total_written = 0
    # Use compresslevel=1 for fast synthetic dataset generation
    with gzip.open(dst_ledger, "wt", encoding="utf-8", newline="", compresslevel=1) as out_f:
        writer = csv.writer(out_f)
        writer.writerow(header)

        # Copy 0: unmodified Practice rows
        writer.writerows(base_rows)
        total_written += len(base_rows)

        # Copies 1..copies-1: remapped rows
        for k in range(1, copies):
            shift = date_shifts[k]
            date_cache: dict[str, str] = {}
            out_batch: list[list[str]] = []
            for row in base_rows:
                r = list(row)
                r[i_entry] = _ENTRY_RE.sub(lambda m: f"{m.group(1)}{k}{m.group(2)}", r[i_entry])
                r[i_line_id] = _LINE_ID_RE.sub(lambda m: f"{m.group(1)}{k}{m.group(2)}", r[i_line_id])
                r[i_parent_id] = _LINE_ID_RE.sub(lambda m: f"{m.group(1)}{k}{m.group(2)}", r[i_parent_id])

                raw_dt = r[i_date]
                mapped_dt = date_cache.get(raw_dt)
                if mapped_dt is None:
                    mapped_dt = _remap_date(raw_dt, shift)
                    date_cache[raw_dt] = mapped_dt
                r[i_date] = mapped_dt

                src = r[i_source]
                r[i_doc] = _remap_doc_number(r[i_doc], k)
                r[i_memo] = _remap_memo(r[i_memo], src, k)
                r[i_prep] = _remap_person_name(r[i_prep], k)
                r[i_app] = _remap_person_name(r[i_app], k)
                r[i_prep_id] = _remap_pid(r[i_prep_id], k)
                r[i_app_id] = _remap_pid(r[i_app_id], k)
                out_batch.append(r)

            writer.writerows(out_batch)
            total_written += len(out_batch)

    elapsed = round(time.perf_counter() - t0, 3)
    return {
        "rows_written": total_written,
        "copies": copies,
        "seed": seed,
        "generation_seconds": elapsed,
        "ledger_gz_mb": round(dst_ledger.stat().st_size / (1024.0 * 1024.0), 2),
    }


def _reset_caches(raw_data_dir: Path) -> None:
    """Point forensics modules at raw_data_dir and clear in-memory caches."""
    records_parser.RAW_DATA_DIR = raw_data_dir
    sql_engine.RAW_DATA_DIR = raw_data_dir
    records_parser._RECORDS_CACHE.clear()
    for con in sql_engine._CONNECTION_CACHE.values():
        try:
            con.close()
        except Exception:
            pass
    sql_engine._CONNECTION_CACHE.clear()
    gc.collect()


def profile_full_scan(raw_data_dir: Path, dataset: str) -> dict[str, Any]:
    """Run the full zero-PBC scan with per-stage timing and peak memory instrumentation."""
    _reset_caches(raw_data_dir)
    tracemalloc.start()
    stages: list[dict[str, Any]] = []
    t_total_start = time.perf_counter()

    def _run_stage(name: str, fn: Any, *args: Any, **kwargs: Any) -> Any:
        t0 = time.perf_counter()
        result = fn(*args, **kwargs)
        elapsed = time.perf_counter() - t0
        cur_mem, peak_mem = tracemalloc.get_traced_memory()
        stages.append(
            {
                "stage": name,
                "seconds": round(elapsed, 4),
                "py_current_mb": round(cur_mem / (1024.0 * 1024.0), 1),
                "py_peak_mb": round(peak_mem / (1024.0 * 1024.0), 1),
                "rss_peak_mb": round(_get_rss_mb(), 1),
            }
        )
        return result

    _run_stage("parse_records", records_parser.load_records, dataset, True)
    _run_stage("load_case_database", sql_engine.get_ledger_connection, dataset)
    ctx, cur = _run_stage("build_context", detectors._build_context, dataset)

    suspects: list[Any] = []
    cleared: list[Any] = []
    try:
        ap_list, cd_list = _run_stage("fetch_ap_cd", detectors._fetch_ap_cd_rows, cur, ctx)

        s_dup, c_dup = _run_stage("detect_duplicate_invoices", detectors._detect_duplicate_invoices, ctx, ap_list, cd_list)
        suspects.extend(s_dup)
        cleared.extend(c_dup)

        s_fp, c_fp = _run_stage("detect_fast_pay_disclosures", detectors._detect_fast_pay_and_disclosures, ctx, ap_list, cd_list)
        suspects.extend(s_fp)
        cleared.extend(c_fp)

        s_ghost, c_ghost = _run_stage("detect_ghost_suppliers", detectors._detect_ghost_and_suspicious_suppliers, ctx, ap_list, cd_list)
        suspects.extend(s_ghost)
        cleared.extend(c_ghost)

        s_wire, c_wire = _run_stage("detect_wires_sod", detectors._detect_wires_delegations_and_sod, ctx, cur)
        suspects.extend(s_wire)
        cleared.extend(c_wire)

        s_exp, c_exp = _run_stage("detect_expense_claims", detectors._detect_expense_claim_anomalies, ctx, cur)
        suspects.extend(s_exp)
        cleared.extend(c_exp)

        s_rev, c_rev = _run_stage("detect_revenue_cutoff", detectors._detect_revenue_cutoff_and_billing_holds, ctx, cur)
        suspects.extend(s_rev)
        cleared.extend(c_rev)

        s_pay, c_pay = _run_stage("detect_payroll", detectors._detect_payroll_anomalies, ctx, cur)
        suspects.extend(s_pay)
        cleared.extend(c_pay)

        suspects.extend(_run_stage("detect_split_purchases", detectors._detect_split_purchases_14d, ctx, ap_list, cur))
        suspects.extend(_run_stage("detect_price_drift", detectors._detect_supplier_price_drift, ctx, ap_list))
        suspects.extend(_run_stage("detect_inventory_shrinkage", detectors._detect_inventory_shrinkage, ctx, cur))
        suspects.extend(_run_stage("detect_improper_capex", detectors._detect_improper_capitalization, ctx, cur))
        suspects.extend(_run_stage("detect_round_trip_covenants", detectors._detect_round_tripping_and_covenants, ctx, cur))
    finally:
        cur.close()

    def _merge_both() -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        fl = detectors._merge_and_score_leads(ctx, suspects, is_cleared=False)
        fc = detectors._merge_and_score_leads(ctx, cleared, is_cleared=True)
        return fl, fc

    final_leads, final_cleared = _run_stage("merge_and_score", _merge_both)
    graph = _run_stage("build_graph", detectors._build_graph, final_leads, final_cleared)

    total_seconds = round(time.perf_counter() - t_total_start, 4)
    _, py_peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()

    all_suspect_entries: set[str] = set()
    for lead in final_leads:
        all_suspect_entries.update(lead["all_transaction_ids"])
    dedup_exposure = round(sum(ctx.entry_amounts.get(e, 0.0) for e in all_suspect_entries), 2)

    return {
        "dataset": dataset,
        "ledger_rows": ctx.ledger_rows,
        "unique_entries": ctx.unique_entries,
        "suspects_count": len(final_leads),
        "cleared_count": len(final_cleared),
        "graph_nodes": len(graph["nodes"]),
        "graph_edges": len(graph["edges"]),
        "total_exposure": dedup_exposure,
        "total_seconds": total_seconds,
        "py_peak_mb": round(py_peak / (1024.0 * 1024.0), 1),
        "rss_peak_mb": round(_get_rss_mb(), 1),
        "stages": stages,
        "leads": final_leads,
        "cleared": final_cleared,
    }


def _print_report(title: str, report: dict[str, Any]) -> None:
    """Print a compact per-stage timing and memory table."""
    print(f"\n=== {title} ===")
    print(
        f"Rows: {report['ledger_rows']:,} | Unique Entries: {report['unique_entries']:,} | "
        f"Suspects: {report['suspects_count']} | Cleared: {report['cleared_count']} | "
        f"Graph: {report['graph_nodes']}N/{report['graph_edges']}E"
    )
    print(f"{'Stage':<30} {'Time (s)':>10} {'Py Peak MB':>12} {'RSS Peak MB':>12}")
    print("-" * 68)
    for st in report["stages"]:
        print(
            f"{st['stage']:<30} {st['seconds']:>10.4f} {st['py_peak_mb']:>12.1f} {st['rss_peak_mb']:>12.1f}"
        )
    print("-" * 68)
    print(
        f"{'TOTAL':<30} {report['total_seconds']:>10.4f} "
        f"{report['py_peak_mb']:>12.1f} {report['rss_peak_mb']:>12.1f}"
    )


def _normalize_leads_for_diff(items: list[dict[str, Any]], *, is_cleared: bool = False) -> list[dict[str, Any]]:
    """Canonicalize lead dicts for deterministic equality checks across scanner thread schedules."""
    out: list[dict[str, Any]] = []
    for item in items:
        copy = dict(item)
        if "all_transaction_ids" in copy and isinstance(copy["all_transaction_ids"], list):
            copy["all_transaction_ids"] = sorted(copy["all_transaction_ids"])
        if "diagnostic_transaction_ids" in copy and isinstance(copy["diagnostic_transaction_ids"], list):
            if is_cleared:
                # For cleared items with equal-amount tie-breaks, assert length + membership
                all_set = set(copy.get("all_transaction_ids", []))
                if any(tx not in all_set for tx in copy["diagnostic_transaction_ids"]):
                    raise ValueError("Diagnostic transaction IDs must belong to the lead.")
                copy["diagnostic_transaction_ids"] = len(copy["diagnostic_transaction_ids"])
            else:
                copy["diagnostic_transaction_ids"] = sorted(copy["diagnostic_transaction_ids"])
        out.append(copy)
    return json.loads(json.dumps(out, sort_keys=True))


def main() -> None:
    """CLI entrypoint for running the 1M-line synthetic scale benchmark."""
    parser = argparse.ArgumentParser(description="Benchmark Audit Clue zero-PBC scanner at ~1M ledger lines.")
    parser.add_argument("--practice-dir", default=None, help="Path to read-only raw_data/practice directory.")
    parser.add_argument("--copies", type=int, default=DEFAULT_SCALE_COPIES, help="Replica count (default: 10).")
    parser.add_argument("--seed", type=int, default=DEFAULT_SCALE_SEED, help="Deterministic RNG seed (default: 2026).")
    parser.add_argument("--save-practice-baseline", default=None, help="Write Practice leads JSON to path.")
    parser.add_argument("--assert-practice-baseline", default=None, help="Assert Practice leads match JSON at path.")
    parser.add_argument("--json-out", default=None, help="Optional path to write full benchmark metrics JSON.")
    args = parser.parse_args()

    practice_dir = resolve_practice_dir(args.practice_dir)
    orig_raw_data_dir = records_parser.RAW_DATA_DIR

    try:
        # 1. Run real Practice ledger first (read-only)
        practice_report = profile_full_scan(practice_dir.parent, practice_dir.name)
        _print_report("Practice Ledger (1x)", practice_report)

        if args.save_practice_baseline:
            baseline_payload = {
                "leads": practice_report["leads"],
                "cleared": practice_report["cleared"],
            }
            Path(args.save_practice_baseline).write_text(
                json.dumps(baseline_payload, indent=2, sort_keys=True),
                encoding="utf-8",
            )
            print(f"Saved Practice baseline to {args.save_practice_baseline}")

        if args.assert_practice_baseline:
            expected = json.loads(Path(args.assert_practice_baseline).read_text(encoding="utf-8"))
            exp_leads = _normalize_leads_for_diff(expected["leads"])
            exp_cleared = _normalize_leads_for_diff(expected["cleared"], is_cleared=True)
            actual_leads = _normalize_leads_for_diff(practice_report["leads"])
            actual_cleared = _normalize_leads_for_diff(practice_report["cleared"], is_cleared=True)
            if actual_leads != exp_leads:
                raise AssertionError(
                    f"Practice leads mismatch! Expected {len(exp_leads)}, got {len(actual_leads)}."
                )
            if actual_cleared != exp_cleared:
                raise AssertionError(
                    f"Practice cleared mismatch! Expected {len(exp_cleared)}, got {len(actual_cleared)}."
                )
            print("PASS: Practice leads and cleared look-alikes are identical to baseline.")

        # 2. Generate ~1M synthetic dataset in a temp dir and benchmark it
        with tempfile.TemporaryDirectory(prefix="audit_clue_scale_1m_") as tmp_root:
            tmp_raw_dir = Path(tmp_root)
            synth_dir = tmp_raw_dir / "scale_1m"
            gen_stats = build_synthetic_dataset(
                practice_dir=practice_dir,
                target_dir=synth_dir,
                copies=args.copies,
                seed=args.seed,
            )
            print(
                f"\nGenerated synthetic dataset: {gen_stats['rows_written']:,} rows "
                f"({gen_stats['copies']}x, seed={gen_stats['seed']}, {gen_stats['ledger_gz_mb']} MB .csv.gz) "
                f"in {gen_stats['generation_seconds']:.2f}s"
            )

            scale_report = profile_full_scan(tmp_raw_dir, "scale_1m")
            _print_report(f"Synthetic Scale Ledger ({args.copies}x)", scale_report)

            pass_time = scale_report["total_seconds"] < SCALE_TARGET_SECONDS
            pass_mem = (scale_report["rss_peak_mb"] / 1024.0) < SCALE_TARGET_MEMORY_GB
            print(
                f"\nTarget check: time={scale_report['total_seconds']:.2f}s (<{SCALE_TARGET_SECONDS:.0f}s: "
                f"{'PASS' if pass_time else 'FAIL'}), "
                f"peak_rss={scale_report['rss_peak_mb'] / 1024.0:.2f} GB (<{SCALE_TARGET_MEMORY_GB:.0f} GB: "
                f"{'PASS' if pass_mem else 'FAIL'})"
            )

            if args.json_out:
                summary = {
                    "generation": gen_stats,
                    "practice": {k: v for k, v in practice_report.items() if k not in ("leads", "cleared")},
                    "scale_1m": {k: v for k, v in scale_report.items() if k not in ("leads", "cleared")},
                }
                Path(args.json_out).write_text(json.dumps(summary, indent=2), encoding="utf-8")
    finally:
        _reset_caches(orig_raw_data_dir)


if __name__ == "__main__":
    main()
