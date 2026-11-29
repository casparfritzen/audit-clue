"""CLI and orchestrator for the bottom-up 'patterns' synthetic case generator.

Overview:
    Generates a complete Audit Clue synthetic case conforming to
    ``docs/GYM_CONTRACT.md``:
    - ``case.json`` public case metadata
    - ``ledger.csv.gz`` 18-column general ledger (~108k lines at ``--scale 1``,
      ~1M lines at ``--scale 10`` in well under 5 minutes)
    - ``records/`` corporate governance, schedules, policies, and trial balances
    - ``documents/`` PBC bundles + ``manifest.json``
    - ``truth.json`` planted culprits and innocent look-alikes

Use Cases:
    - CLI: ``python -m forensics.gym.generators.patterns.generate --seed 101 --out /tmp/case_101``
    - High-scale benchmark: ``python -m forensics.gym.generators.patterns.generate --seed 101 --out /tmp/case_101_10x --scale 10``
"""

from __future__ import annotations

import argparse
import csv
import gzip
import json
import random
import re
import shutil
import time
from collections import defaultdict
from pathlib import Path
from typing import Any

from forensics.gym.generators.patterns.chart_conventions import IdStyle
from forensics.gym.generators.patterns.company import build_company_world
from forensics.gym.generators.patterns.config import (
    DEFAULT_CULPRITS,
    DEFAULT_LOOKALIKES,
    GENERATOR_NAME,
    LEDGER_COLUMNS,
)
from forensics.gym.generators.patterns.llm_phrasing import PhrasingEngine
from forensics.gym.generators.patterns.processes import (
    IdAllocator,
    RawJournalEntry,
    simulate_normal_processes,
)
from forensics.gym.generators.patterns.records_writer import write_corporate_records
from forensics.gym.generators.patterns.schemes import (
    plant_schemes_and_lookalikes,
    write_pbc_documents,
)


def _replace_tokens_in_obj(
    obj: Any,
    token_map: dict[str, str],
    seen_ids: set[int],
    seq_re: re.Pattern[str],
    id_style: IdStyle,
) -> Any:
    """Recursively substitute renumbered ERP document references inside ``bundle_spec``."""
    if isinstance(obj, str):
        return seq_re.sub(lambda m: token_map.get(m.group(0), m.group(0)), obj)
    oid = id(obj)
    if isinstance(obj, list):
        if oid in seen_ids:
            return obj
        seen_ids.add(oid)
        for i, v in enumerate(obj):
            obj[i] = _replace_tokens_in_obj(v, token_map, seen_ids, seq_re, id_style)
        return obj
    if isinstance(obj, tuple):
        return tuple(_replace_tokens_in_obj(x, token_map, seen_ids, seq_re, id_style) for x in obj)
    if isinstance(obj, dict):
        if oid in seen_ids:
            return obj
        seen_ids.add(oid)
        for k, v in list(obj.items()):
            obj[k] = _replace_tokens_in_obj(v, token_map, seen_ids, seq_re, id_style)
        for p_key, r_key in (("payref", "run_no"), ("payref1", "run1"), ("payref2", "run2")):
            pv = obj.get(p_key)
            if isinstance(pv, str) and id_style.is_payref(pv) and r_key in obj:
                parsed_run = id_style.parse_payref_run(pv)
                if parsed_run is not None:
                    obj[r_key] = parsed_run
        return obj
    return obj


def _renumber_posting_sequences(
    ordered_entries: list[RawJournalEntry],
    scale: int,
    rng: random.Random,
    id_style: IdStyle,
) -> None:
    """Assign sequential internal ERP document numbers in final ledger posting order."""
    token_map: dict[str, str] = {}
    rcpt_seq = 22100 if scale == 1 else 10000
    dn_seq = 11200 if scale == 1 else 10000
    ec_seq = 5200 if scale == 1 else 10000
    wire_seq = 3600 if scale == 1 else 10000
    cn_seq = 40100 if scale == 1 else 10000

    sales_inv_docs: list[str] = []
    ec_docs: list[str] = []
    pay_run_by_day: dict[Any, int] = {}
    pay_seq_by_day: dict[Any, int] = {}
    next_run = 315

    sinv_len = len(id_style.sales_inv_prefix) + 5

    for entry in ordered_entries:
        src = entry.source
        doc = entry.doc_no
        if src == "Cash Receipts" and doc.startswith(id_style.receipt_prefix):
            rcpt_seq += 1
            token_map[doc] = f"{id_style.receipt_prefix}{rcpt_seq:05d}"
        elif src == "Inventory" and doc.startswith(id_style.delivery_note_prefix):
            dn_seq += 1
            token_map[doc] = f"{id_style.delivery_note_prefix}{dn_seq:05d}"
        elif src == "Expense Claims" and doc.startswith(id_style.expense_claim_prefix):
            ec_docs.append(doc)
        elif doc.startswith(id_style.wire_prefix) and src in ("General", "Property", "Treasury"):
            wire_seq += 1
            w_fmt = f"{id_style.wire_prefix}{wire_seq:04d}" if wire_seq < 10000 else f"{id_style.wire_prefix}{wire_seq:05d}"
            token_map[doc] = w_fmt
        elif src == "Cash Disbursements" and id_style.is_payref(doc):
            pdt = entry.posting_date
            if pdt not in pay_run_by_day:
                pay_run_by_day[pdt] = next_run
                next_run += 1
                pay_seq_by_day[pdt] = 0
            pay_seq_by_day[pdt] += 1
            token_map[doc] = id_style.payref_no(pay_run_by_day[pdt], pay_seq_by_day[pdt])
        elif src == "Sales" and doc.startswith(id_style.credit_note_prefix):
            cn_seq += 1
            token_map[doc] = f"{id_style.credit_note_prefix}{cn_seq:05d}"
        elif src == "Sales" and doc.startswith(id_style.sales_inv_prefix) and len(doc) == sinv_len:
            sales_inv_docs.append(doc)

    # Expense claims: sequential with ~0.6% held-claim local swap
    ec_nums = [ec_seq + i + 1 for i in range(len(ec_docs))]
    for i in range(len(ec_nums) - 1):
        if rng.random() < 0.006:
            ec_nums[i], ec_nums[i + 1] = ec_nums[i + 1], ec_nums[i]
    for old_d, num in zip(ec_docs, ec_nums):
        token_map[old_d] = f"{id_style.expense_claim_prefix}{num:04d}" if num < 10000 else f"{id_style.expense_claim_prefix}{num:05d}"

    # Sales invoices: sequential in batch with ~8.5% held-for-release local swaps (~83% +1 step)
    inv_base = 34000 if scale == 1 else 10500
    inv_nums = [inv_base + i + 1 for i in range(len(sales_inv_docs))]
    idx_s = 0
    while idx_s < len(inv_nums) - 1:
        if rng.random() < 0.085:
            inv_nums[idx_s], inv_nums[idx_s + 1] = inv_nums[idx_s + 1], inv_nums[idx_s]
            idx_s += 2
        else:
            idx_s += 1
    for old_d, num in zip(sales_inv_docs, inv_nums):
        token_map[old_d] = f"{id_style.sales_inv_prefix}{num:05d}"

    seq_re = id_style.seq_token_regex()
    sub_fn = lambda m: token_map.get(m.group(0), m.group(0))
    seen_spec_ids: set[int] = set()
    for entry in ordered_entries:
        if entry.doc_no in token_map:
            entry.doc_no = token_map[entry.doc_no]
        if any(sep in entry.memo for sep in ("-", "_")):
            entry.memo = seq_re.sub(sub_fn, entry.memo)
        if entry.bundle_spec is not None:
            _replace_tokens_in_obj(entry.bundle_spec, token_map, seen_spec_ids, seq_re, id_style)


def generate_case(
    *,
    seed: int,
    out_dir: str | Path,
    scale: int = 1,
    culprits: int = DEFAULT_CULPRITS,
    lookalikes: int = DEFAULT_LOOKALIKES,
    use_gemini: bool = False,
    chart: str = "foreign",
    columns: str = "contract",
) -> dict[str, Any]:
    """Generate a complete deterministic case directory for ``seed`` at ``out_dir``."""
    if scale not in (1, 10) and scale < 1:
        raise ValueError(f"Invalid --scale {scale}; expected positive integer (typically 1 or 10).")
    if lookalikes < culprits:
        lookalikes = culprits

    t0 = time.perf_counter()
    target = Path(out_dir).resolve()
    if target.exists():
        shutil.rmtree(target)
    target.mkdir(parents=True, exist_ok=True)

    rng = random.Random(seed * 99991 + 17)
    phrasing = PhrasingEngine(use_gemini=use_gemini)
    world = build_company_world(seed=seed, scale=scale, chart=chart, columns=columns)
    chart_prof = world.chart
    id_style = chart_prof.ids
    ids = IdAllocator(
        fy_start=world.employees[0].hire_date.replace(year=world.fiscal_year, month=1, day=1),
        scale=scale,
        ids=id_style,
    )

    # 1. Simulate background business processes & planted schemes/look-alikes
    proc_out = simulate_normal_processes(world, ids, rng)
    planted_out = plant_schemes_and_lookalikes(
        world=world,
        ids=ids,
        rng=rng,
        phrasing=phrasing,
        target_culprits=culprits,
        target_lookalikes=lookalikes,
    )

    # 2. Merge and shuffle intra-day BEFORE assigning Entry numbers & Line IDs
    #    (guarantees planted entries have zero ID-range or file-order separability).
    by_day: dict[Any, list[RawJournalEntry]] = defaultdict(list)
    opening_entries: list[RawJournalEntry] = []
    for e in proc_out.entries:
        if e.is_opening:
            opening_entries.append(e)
        else:
            by_day[e.posting_date].append(e)
    for e in planted_out.entries:
        by_day[e.posting_date].append(e)

    ordered_entries: list[RawJournalEntry] = list(opening_entries)
    shuffle_rng = random.Random(seed * 31337 + 99)
    for day in sorted(by_day):
        day_list = by_day[day]
        payroll_rows = [e for e in day_list if e.source == "Payroll"]
        other_rows = [e for e in day_list if e.source != "Payroll"]
        shuffle_rng.shuffle(other_rows)
        if payroll_rows:
            # Payroll runs post in ascending employee-number order within the run batch
            def _emp_sort_key(ent: RawJournalEntry) -> tuple[int, str]:
                tail = re.split(r"[-_.]", ent.doc_no)[-1]
                digits = re.sub(r"\D+", "", tail)
                return (int(digits) if digits else 0, tail)

            payroll_rows.sort(key=_emp_sort_key)
            insert_pos = shuffle_rng.randint(0, len(other_rows))
            day_ordered = other_rows[:insert_pos] + payroll_rows + other_rows[insert_pos:]
        else:
            day_ordered = other_rows
        ordered_entries.extend(day_ordered)

    # 3. Assign sequential internal ERP batch references & Entry numbers
    _renumber_posting_sequences(ordered_entries, scale=scale, rng=shuffle_rng, id_style=id_style)
    for idx, entry in enumerate(ordered_entries, start=1):
        entry.assigned_entry_no = id_style.entry_no(entry.posting_date.year, idx)

    # Fill accrual reversal memos now that original accrual entry numbers are finalized
    for orig_acc, rev_acc in proc_out.accrual_pairs:
        tail = orig_acc.memo.split(" - ", 1)[1].rsplit(" ", 1)[0] if " - " in orig_acc.memo else "accrual"
        rev_acc.memo = f"Reversal of {orig_acc.assigned_entry_no} accrual - {tail}"

    # 3b. Translate canonical journal names & account codes to this case's own chart consistently
    for entry in ordered_entries:
        entry.source = chart_prof.resolve_journal(entry.source, doc_no=entry.doc_no)
        entry.lines = [
            (chart_prof.resolve_code(acode, site_idx=entry.site_idx), dr, cr)
            for acode, dr, cr in entry.lines
        ]

    # 4. Stream ledger.csv.gz with compresslevel=1 for fast 1M-line writes
    ledger_path = target / "ledger.csv.gz"
    line_seq = 320 + (seed % 50)
    total_lines = 0
    co_name = world.company_name
    co_code = world.company_code
    acct_str_cache = {code: chart_prof.ledger_account(code) for code in {ln[0] for e in ordered_entries for ln in e.lines}}
    date_fmt = chart_prof.date_format
    out_cols = list(chart_prof.ledger_columns)
    inv_col_map = {actual: canon for canon, actual in chart_prof.canonical_to_ledger_col.items()}
    canon_order_idx = [LEDGER_COLUMNS.index(inv_col_map[c]) for c in out_cols]
    is_default_col_order = canon_order_idx == list(range(len(LEDGER_COLUMNS)))

    with gzip.open(ledger_path, "wt", encoding="utf-8", newline="", compresslevel=1) as gz_fh:
        writer = csv.writer(gz_fh, lineterminator="\n")
        writer.writerow(out_cols)
        for entry in ordered_entries:
            eno = entry.assigned_entry_no
            pdate_str = entry.posting_date.strftime(date_fmt)
            doc_no = entry.doc_no
            memo = entry.memo
            prep = entry.preparer_name
            prep_id = entry.preparer_id
            app = entry.approver_name
            app_id = entry.approver_id
            src = entry.source
            for l_num, (acode, dr, cr) in enumerate(entry.lines, start=1):
                line_seq += 1
                lid = id_style.line_id(line_seq)
                dr_s = f"{dr:.2f}" if dr > 0 else ""
                cr_s = f"{cr:.2f}" if cr > 0 else ""
                canon_row = [
                    eno,
                    str(l_num),
                    lid,
                    lid,
                    pdate_str,
                    src,
                    doc_no,
                    memo,
                    acct_str_cache[acode],
                    dr_s,
                    cr_s,
                    prep,
                    app,
                    "posted",
                    co_name,
                    co_code,
                    prep_id,
                    app_id,
                ]
                writer.writerow(canon_row if is_default_col_order else [canon_row[i] for i in canon_order_idx])
                total_lines += 1

    # 5. Write corporate records/ and PBC documents/
    write_corporate_records(
        records_dir=target / "records",
        world=world,
        proc_out=proc_out,
        all_entries=ordered_entries,
        covenant_overrides=planted_out.covenant_overrides,
    )
    write_pbc_documents(
        documents_dir=target / "documents",
        world=world,
        all_entries=ordered_entries,
        phrasing=phrasing,
        rng=rng,
    )

    # 6. Write case.json and truth.json per GYM_CONTRACT.md
    culprits_json = [
        {
            "person": c["person"],
            "employee_id": c["employee_id"],
            "scheme_family": c["scheme_family"],
            "entry_numbers": [e.assigned_entry_no for e in c["entry_refs"]],
            "proving_document_types": list(c["proving_document_types"]),
            "summary": c["summary"],
        }
        for c in planted_out.culprit_specs
    ]
    lookalikes_json = [
        {
            "person": la["person"],
            "employee_id": la["employee_id"],
            "lookalike_family": la["lookalike_family"],
            "entry_numbers": [e.assigned_entry_no for e in la["entry_refs"]],
            "clearing_document_types": list(la["clearing_document_types"]),
            "summary": la["summary"],
        }
        for la in planted_out.lookalike_specs
    ]

    case_summary = {
        "generator": GENERATOR_NAME,
        "seed": seed,
        "company": world.company_name,
        "fiscal_year": world.fiscal_year,
        "ledger_lines": total_lines,
        "planted_culprits": len(culprits_json),
        "planted_lookalikes": len(lookalikes_json),
        "chart_mode": chart_prof.mode,
        "chart_convention": chart_prof.convention,
        "chart_account_count": len(chart_prof.accounts),
        "journal_count": len(chart_prof.distinct_journals),
        "journals": chart_prof.distinct_journals,
        "ledger_date_format": chart_prof.date_format,
        "currency_code": chart_prof.currency_code,
        "currency_symbol": chart_prof.currency_symbol,
        "columns_mode": chart_prof.columns_mode,
        "ledger_columns": out_cols,
    }
    truth_payload = {
        "generator": GENERATOR_NAME,
        "seed": seed,
        "culprits": culprits_json,
        "lookalikes": lookalikes_json,
    }

    (target / "case.json").write_text(json.dumps(case_summary, indent=2) + "\n", encoding="utf-8")
    (target / "truth.json").write_text(json.dumps(truth_payload, indent=2) + "\n", encoding="utf-8")

    elapsed = round(time.perf_counter() - t0, 3)
    return {
        **case_summary,
        "unique_entries": len(ordered_entries),
        "elapsed_seconds": elapsed,
        "out_dir": str(target),
    }


def main() -> None:
    """CLI entrypoint for ``python -m forensics.gym.generators.patterns.generate``."""
    parser = argparse.ArgumentParser(description="Generate a synthetic Audit Clue case using bottom-up business processes.")
    parser.add_argument("--seed", type=int, required=True, help="Deterministic integer seed (e.g. 101)")
    parser.add_argument("--out", type=str, required=True, help="Target output directory for generated case")
    parser.add_argument("--scale", type=int, default=1, help="Volume scale factor: 1 (~108k lines) or 10 (~1M lines)")
    parser.add_argument("--culprits", type=int, default=DEFAULT_CULPRITS, help="Planted culprits count (default: 10)")
    parser.add_argument("--lookalikes", type=int, default=DEFAULT_LOOKALIKES, help="Planted look-alikes count (default: 12)")
    parser.add_argument(
        "--chart",
        type=str,
        default="foreign",
        help="Chart convention: 'foreign' (default, chosen by seed), 'practice', or a named convention",
    )
    parser.add_argument(
        "--columns",
        type=str,
        choices=("contract", "foreign"),
        default="contract",
        help="Ledger header style: 'contract' (default 18 names) or 'foreign' (renamed & reordered synonyms)",
    )
    parser.add_argument("--use-gemini", action="store_true", help="Use cached Gemini API rephrasing for correspondence")
    args = parser.parse_args()

    res = generate_case(
        seed=args.seed,
        out_dir=args.out,
        scale=args.scale,
        culprits=args.culprits,
        lookalikes=args.lookalikes,
        use_gemini=args.use_gemini,
        chart=args.chart,
        columns=args.columns,
    )
    print(json.dumps(res, indent=2))


if __name__ == "__main__":
    main()
