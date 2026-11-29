# 1M-Row Forensic Scan Scale Benchmark

Synthetic 10x Practice ledger (`1,079,300` rows, `451,650` entries, `seed=2026`, temp dir). Target `<60s` & `<8 GB`: **PASS** (`13.82s -> 9.57s`, `1.22 GB` peak RSS; Practice 30 suspects / 20 cleared unchanged; 37/37 tests pass).

| Stage | Before (s) | After (s) | Peak RSS (MB) |
|---|---:|---:|---:|
| `parse_records` | 1.784 | 1.814 | 368.8 |
| `load_case_database` | 2.207 | 2.195 | 703.8 |
| `build_context` | 0.860 | 0.934 | 851.1 |
| `fetch_ap_cd` | 1.339 | 1.721 | 1187.5 |
| `detect_duplicate_invoices` | 1.269 | 0.571 | 1212.8 |
| `detect_fast_pay_disclosures` | 2.011 | 0.581 | 1212.8 |
| `detect_ghost_suppliers` | 0.782 | 0.160 | 1212.8 |
| `detect_wires_sod` | 1.395 | 0.113 | 1212.8 |
| `detect_expense_claims` | 0.513 | 0.503 | 1214.2 |
| `detect_revenue_cutoff` | 0.055 | 0.055 | 1226.9 |
| `detect_payroll` | 0.495 | 0.489 | 1246.3 |
| `detect_split_purchases` | 0.593 | 0.208 | 1246.3 |
| `detect_price_drift` | 0.400 | 0.114 | 1246.3 |
| `detect_inventory_shrinkage` | 0.022 | 0.020 | 1246.3 |
| `detect_improper_capex` | 0.021 | 0.018 | 1246.3 |
| `detect_round_trip_covenants` | 0.020 | 0.022 | 1246.3 |
| `merge_and_score` + `build_graph` | 0.050 | 0.052 | 1246.3 |
| **TOTAL** | **13.816** | **9.570** | **1246.3 (1.22 GB)** |

**Changes:** Memoized `_norm_name` and precomputed `vnorm`/`doc_upper`/`inv_upper` once in `_fetch_ap_cd_rows`; replaced `strftime("%A")` with `date.weekday()`; pre-parsed delegation dates and deduplicated wire disclosure lookups; fixed `_detect_duplicate_invoices` quadratic loop (deferred similarity check, stem-hash fast path, `break` on `gap > 45`); converted `_detect_split_purchases_14d` to an $O(M)$ two-pointer window and `repeat_entries` lookup to a `set`; centralized config in `forensics/config.py`.

**Still scales poorly:** `load_case_database` (`2.20s`), `fetch_ap_cd` (`1.72s`, +140 MB Python dicts), and `build_context` `entry_amounts` (`0.93s`, 451k-key dict) scale $O(N)$ with rows; `parse_records` (`1.81s`) is `pypdf`-bound; `_any_similar_invoice_refs` edit-distance fallback can still be $O(K^2)$ if one `(vendor, amount)` bucket has thousands of distinct near-length invoice numbers.

**Rerun:** `PYTHONPATH=. .venv/bin/python forensics/scale_bench.py --practice-dir raw_data/practice`
