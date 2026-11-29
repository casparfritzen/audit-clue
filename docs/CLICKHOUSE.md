# ClickHouse Store & Final-Scale Analytics (`audit_clue`)

ClickHouse Cloud is the system of record for Audit Clue ledgers, corporate records, generated gym cases, and every pipeline run so hill-climbing progress is queryable in milliseconds and Sunday's ~1M-row Final runs without scattered JSON files.

## Tables (`audit_clue`)
- **Ledger & records (`evals/clickhouse_ingest.py`, `PARTITION BY dataset`):** `ledger`, `staff`, `suppliers`, `customers`, `disclosures`, `delegations`, `authority_matrix`, `access_rights`, `item_master`, `opening_items`, `trial_balance`.
- **Pipeline store (`forensics/store/schema.py`):** `cases` (`PARTITION BY dataset_id`), `truth` (`PARTITION BY dataset_id`, hold-out guarded unless `final_check=True`), `pipeline_runs` (`PARTITION BY run_id`), `lead_decisions` (`PARTITION BY run_id`).

## Core Commands (from `app/audit-clue`, `PYTHONPATH=.`)
```bash
.venv/bin/python -m forensics.store.schema
.venv/bin/python -m forensics.store.ingest_case --case /tmp/case --role tuning
.venv/bin/python -m forensics.store.record_run --scorecard raw_data/scorecard.json \
  --label "baseline round one" --dataset-id practice --kept baseline
```

## Named Queries (`python -m forensics.store.queries <name>`)
All queries are parameterized, exclude `holdout` truth unless `--final-check` is passed, and return in `<150 ms` on ClickHouse Cloud:
- `hillclimb` (122.9 ms): `baseline round one | runs=1 | found=1/6 | wrong=3 | units=22 | prec=0.25 | rec=0.1667`
- `by_family` (48.3 ms): `employee_owned_vendor | planted=1 | found=0 | missed=1 | recall=0.0` (8 tuning families)
- `fooled_by` (31.3 ms): `0 rows` (lists accused look-alike families once tuning runs are recorded)
- `units_per_conviction` (48.6 ms): `baseline round one | units=22 | found=1 | units_per_conviction=22.0`
- `gate_blocks` (47.5 ms): `0 rows` (counts blocked leads by `gate_rule` and truth accuracy)
- `compare --a L1 --b L2` (43.2 ms): side-by-side label totals, precision/recall, units, and avg runtime

## Scanner Backend (`use_clickhouse=True`) & 1M-Row Timings
`forensics.store.scan_backend.run_scan_aggregations(dataset, use_clickhouse=True)` runs three heavy aggregations in ClickHouse SQL without replacing DuckDB. On Practice (`107,930` rows), all three matched DuckDB identically (`10/10` duplicate-payment vendors, `2/2` post-termination payroll employees, `5/5` over-limit approvers, `1/1` wire approver):

| Aggregation | Practice CH (108k) | Practice DuckDB | Scale10 CH (1.08M) |
|---|---:|---:|---:|
| `duplicate_vendor_payments` | 730.1 ms | 51.4 ms | 2,732.6 ms (100 vendors) |
| `payroll_after_final_pay` | 60.3 ms | 15.1 ms | 170.8 ms (20 employees) |
| `approver_over_authority_limit` | 189.8 ms | 25.5 ms | 252.5 ms (50 approvers) |
| **Total (3 aggregations)** | **980.2 ms** | **92.0 ms** | **3,155.9 ms (3.16 s)** |

## Sunday 09:00 Final Load (Exact Commands)
```bash
cd app/audit-clue && export PYTHONPATH=.
# Unpack Cortea Final bundle to raw_data/final/{ledger.csv.gz,records/}, then load once (~28s for 1M rows):
.venv/bin/python -m forensics.store.ingest_case --case raw_data/final --role real \
  --dataset-id final --generator cortea --company "Final Case" --fiscal-year 2025
.venv/bin/python evals/clickhouse_ingest.py --dataset final --verify-only
.venv/bin/python -m forensics.store.scan_backend --dataset final --use-clickhouse
```
