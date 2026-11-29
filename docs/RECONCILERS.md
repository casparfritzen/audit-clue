# Corporate Records Reconcilers (`forensics/reconcilers.py`)

Zero-PBC reconciliation layer that cross-checks the general ledger against free files in `records/` before spending metered Cortea PBC requests. Never hardcodes Practice file names, company names, or years, and skips gracefully when any record type is absent.

## Entry Points
- `run_reconcilers(dataset_dir) -> list[dict]`: suspect leads in `detectors.py` dict shape (`lead_id`, `status`, `title`, `primary_person`, `related_people`, `typologies`, `risk_score`, `evoi_score`, `exposure_amount`, `diagnostic_transaction_ids`, `all_transaction_ids`, `signals`, `ap_clerk_trap_warning`, `cleared_reason`), plus `reconciler` and `recommended_pbc` (cheapest decisive entry + document type).
- `run_auto_clears(dataset_dir) -> list[dict]`: routine ledger entries proven clean against schedules, opening items, org manual headcount, item master, delegations/disclosures, share register, and property titles.
- Thresholds live at the end of `forensics/config.py`.

## Priority Pipeline & Practice Measurements (`107,930` rows)
| # | Reconciler | Records Read | Auto-Cleared | Leads (New vs `practice_leads.json`) | Cheapest Decisive PBC |
|---|---|---|---:|---:|---|
| 1 | `schedule_reconciliation` | `rent_schedule/*`, `lease_agreement/*`, `loan_statement/*`, `loan_agreement/*`, `tax_filings/*` (`Tax authority`), `insurance_policy/*` | 174 | 2 (0 strictly new; 20 new entries) | `payee_setup` / `payment_instruction` |
| 2 | `opening_items` | `opening_items/all.csv` | 1,254 | 0 (0) | `bank_statement` / `payment_confirmation` |
| 3 | `headcount_payroll` | `organisation-manual.*`, `staff-directory.csv` | 317 | 1 (1 new) | `personnel_file` |
| 4 | `item_master` | `item_master/list.csv` | 16 | 6 (2 new; 4 new entries) | `stock_count_sheet` |
| 5 | `authority_disclosures` | `authority-matrix.csv`, `delegations/all.csv`, `disclosures/all.csv` | 764 | 6 (3 new; 90 new entries) | `entry_change_history` / `vendor_master` |
| 6 | `share_register_property` | `share_register/all.csv`, `property_title/*`, `property_purchase_file/*` | 4 | 0 (0) | `settlement_statement` / `purchase_order` |

- **Totals (Practice):** `15` leads (`6` strictly new, `9` introducing `115` new entries not in `practice_leads.json`), `2,520` unique entries auto-cleared at `0` PBC cost. We do not know which leads are true culprits until verified with PBC.
- **Runtime:** Practice `0.784s` cold (`0.319s` reconcilers pass); 10x replicated ledger (`1,079,300` rows) `3.326s` cold (`2.111s` reconcilers pass, well under the `20s` budget).
