# Lead Generation Hardening (`forensics/`)

## What Changed

1. **Entity & Sales-Rep Grouping (`detectors.py`):** Grouped AP duplicate-invoice, off-cycle payment, wire, and capex leads by normalized vendor/payee name instead of `Preparer ID`, and sales cut-off / credit-note leads by the Memo sales rep instead of the AR clerk. Routine clerks are kept as context in `related_people` and never named `primary_person`; unknown suspects set `primary_person: null`, `suspect_status: "unknown"`, and list `candidate_actors`.
2. **Removed Hard Caps (`config.py`, `detectors.py`):** Replaced `[:3]`, `[:4]`, and `[:5]` candidate slices in fast-pay, split-purchase, and price-drift detectors with score thresholds and `MAX_LEADS_PER_DETECTOR = 60`.
3. **Dynamic Fiscal Dates (`detectors.py`):** Removed hardcoded `2025`, `2026-01-01`, `2025-Q4`, and `[entry withheld]` literals; fiscal year, year-end, cut-off window, and opening entries are derived from ledger posting dates and memos.
4. **Post-Termination & Gap Payroll (`detectors.py`):** Added one lead per employee receiving regular payslips after a `final pay`/`severance` memo or resuming after a skipped month, with suspect unknown and `candidate_actors` populated from payroll status/bank-detail rights in `company/access-rights.csv`.
5. **Expense Claims (`detectors.py`, `records_parser.py`):** Parsed `POL-EXP` daily-allowance exemption and stopped flagging under-$500 whole-dollar allowances; replaced with same-title peer comparison (`>=3.0x` median and `>=$10k` excess) and `>=$500` claims lacking required second approval.
6. **Centralized Ranking Weights (`config.py`):** Added `TYPOLOGY_WEIGHTS` so post-termination payroll, altered-ref duplicate invoices, unlisted off-AP wires, inventory shrinkage, and capex anomalies outrank noisy self-approval, chronic fast-pay, and expense patterns.
7. **Deterministic Output (`detectors.py`):** Replaced `ANY_VALUE` with `MIN`, added unique `ORDER BY` tie-breakers across SQL queries, and sorted all dict/counter iterations so repeated runs are byte-identical.

## Practice & 1M Scale Before / After

| Metric | Before | After |
|---|---:|---:|
| Suspect leads (Practice) | 30 | 71 |
| Cleared look-alikes (Practice) | 20 | 20 |
| Routine clerks named `primary_person` | 9 | 0 |
| Vexford Security LLC / `[entry withheld]` (Callum Northwood scheme) | #1 (collapsed across 9 vendors under AP clerk Mei Hartson) | #4 (dedicated Vexford lead, `primary=unknown`, `diag[0]=[entry withheld]`) |
| Payroll emp `700018` (post-final-pay + gap) | Missed (no lead) | #1 (`primary=unknown`, 13 payroll-rights candidates) |
| Payroll emp `158341` (post-final-pay) | Missed (no lead) | #2 (`primary=unknown`, 13 payroll-rights candidates) |
| Leslie K. Dunman (innocent look-alike) | #5 (expense structuring) & #24 (bonus spike) | #55 (sales billing-hold only; expense lead gone) |
| Kenji D. Oakley (innocent look-alike) | #6 (expense structuring) | Eliminated (no lead) |
| Omar V. Aldson / Quorport Consulting Inc | #15 (Quorport chronic fast-pay; Aldson not named) | #62 (Quorport chronic fast-pay; Aldson not named) |
| Practice scan time (cold `scale_bench` / warm) | 2.90 s / 0.99 s | 3.08 s / 0.97 s |
| 1M synthetic ledger scan (`scale_bench.py`, target `<60s`) | 9.72 s (1.21 GB RSS) | 11.16 s (1.22 GB RSS) |
| Two consecutive runs byte-identical | No (diff in `leads[4]` & `cleared[1]`) | Yes (`True`) |
| Pytest suite (`pbc_ai/tests`, `backend/test_api.py`, `forensics/test_detectors.py`) | 37 passed | 40 passed |
