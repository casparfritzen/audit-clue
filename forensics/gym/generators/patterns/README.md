# Patterns Synthetic Case Generator (`forensics/gym/generators/patterns`)

Bottom-up Audit Clue case generator implementing `docs/GYM_CONTRACT.md`. Instead of cloning Practice, `patterns` simulates an independent mid-size operating company per seed (varying industry, product catalog, headcount `290–355`, site count `4–7`, fiscal year `2021–2024`, chart-of-accounts convention, journal naming, ID shapes, policies, approval limits, payment schedules, date format, and currency) across nine accounting processes: opening balances, purchase-to-pay, order-to-cash, payroll, expenses, inventory, property/capex, treasury/tax, and period-end close. Planted wrongdoing and innocent look-alikes execute through the same process formatters, shared batch sequence allocators, and intra-day shuffling before sequential entry and line numbering.

## CLI Usage

```bash
# Default: foreign chart convention chosen deterministically by seed, contract 18 ledger columns
python -m forensics.gym.generators.patterns.generate --seed 101 --out /tmp/case_101 [--scale 1|10]

# Reproduce legacy Practice chart, journals, ID prefixes, %m/%d/%Y dates, and USD currency
python -m forensics.gym.generators.patterns.generate --seed 101 --out /tmp/case_101_prac --chart practice

# Pick a specific foreign convention and also rename/reorder the 18 ledger headers using synonyms
python -m forensics.gym.generators.patterns.generate --seed 102 --out /tmp/case_102_fcols --chart skr04_german_numeric --columns foreign

python -m forensics.gym.generators.patterns.validate --case /tmp/case_101
python -m forensics.gym.generators.patterns.realism --case /tmp/case_101 [--practice $AUDIT_CLUE_PRACTICE_DIR]
python forensics/gym/realism/discriminate.py --real $AUDIT_CLUE_PRACTICE_DIR --case /tmp/case_101
```

## Foreign Chart Conventions (`--chart foreign`, Default)

By default (`--chart foreign`), each seed selects one of four realistic non-Practice accounting conventions (`(seed - 101) % 4`) and records the convention, account/journal counts, date format, currency, and column mode in `case.json`:

| Seed (mod 4) | Convention | Accounts | Journals | Date Format | Currency | ID & Policy Style |
|---|---|---:|---:|---|---|---|
| `101` (`0`) | `us_gaap_4digit` | 46 (site inventory sub-accounts) | 11 (`Vendor Bills`, `Outgoing Payments`, `Pay Run`, `General Ledger`, …) | `%Y-%m-%d` | `CAD` (`C$`) | `JE-`, `LN-`, `USR-`, `BK-`, `FIN-101..105` |
| `102` (`1`) | `skr04_german_numeric` | 43 (SKR04 `0xxx–7xxx` classes) | 10 (`Supplier Invoices`, `Payment Runs`, `Salary Journal`, `Financing Journals`, …) | `%d.%m.%Y` | `EUR` (`€`) | `BU-`, `POS-`, `MIT-`, `MA#####`, German IBANs, `GOV-01..05` |
| `103` (`2`) | `segmented_entity_dept` | 49 (`EE-DDD-AAAAA` + site/dept splits) | 12 (splits `Warehouse Shipments` vs `Warehouse Adjustments`) | `%Y/%m/%d` | `AUD` (`A$`) | `DOC.`, `ROW.`, `HR.`, `BA-####-########`, `SOP-A1..R5` |
| `104` (`3`) | `uk_mnemonic_compact` | 37 (compact UK/IFRS mnemonics) | 10 (`Purchase Ledger`, `Payments`, `Receipts`, `Stock`, `Nominal`, `Staff Claims`, …) | `%d/%m/%Y` | `GBP` (`£`) | `NL_`, `NLN_`, `STF_`, `UK#####`, UK IBANs, `CP-001..005` |

- Every ledger `Account` and `Source`, `records/chart_of_accounts/all.csv`, `records/trial_balance/*.csv`, `records/loan_statement/*.csv`, `records/policy/*`, and materialized/on-demand `journal_voucher-*.csv` uses the case's own chart consistently.
- `validate.py` verifies zero Practice account names/codes, journal names, policy codes, or ID prefixes in foreign cases, plus full double-entry balance and ledger-to-trial-balance reconciliation.
- Pass `--chart practice` to reproduce legacy Practice-chart cases (`40` accounts, `11` Practice journals, `%m/%d/%Y`, `USD`, `GJ-`/`JEL-`/`POL-`).
- Pass `--columns foreign` to rename and reorder all 18 ledger columns using synonyms compatible with `forensics.case_schema.LEDGER_FIELDS`.

## Optional `routine_renderer` Entry Point (On-Demand PBC Bundles)

On disk, `generate.py` materializes full supporting bundles under `documents/<entry_number>/` for 100% of truth culprits, look-alikes, sibling entries, and ~280 sampled routine entries across all journals (keeping `--scale 10` inode counts low and 1M-line generation fast).

To let the gym's local Cortea API or any evaluator request supporting documents for **any** `Entry number` in `ledger.csv.gz`—even when no directory exists on disk—`patterns` exposes an optional `routine_renderer` entry point in `routine_renderer.py` (re-exported from `forensics.gym.generators.patterns`):

```python
from forensics.gym.generators.patterns import (
    RoutineBundleRenderer,
    bind_routine_case,
    render_routine_bundle,
)

# Option 1: bind a case directory once (or set env AUDIT_CLUE_CASE_DIR) and call with 1 argument
bind_routine_case("/tmp/case_101")
docs = render_routine_bundle("GJ-2021-0000125")

# Option 2: pass case_dir explicitly or instantiate RoutineBundleRenderer directly
renderer = RoutineBundleRenderer("/tmp/case_101")
docs = renderer.render_routine_bundle("GJ-2021-0000125")
```

- If `entry_number` already has a materialized packet in `documents/manifest.json`, `render_routine_bundle` returns those exact on-disk files.
- Otherwise, `RoutineBundleRenderer` deterministically reconstructs the journal-matched PBC packet (including `payee_setup`, cross-entry `payment_confirmation` / `ap_voucher` / `goods_receipt` links, multi-row employee `expense_claims_list`, CRLF CSVs, Cortea HTML containers, and vector PDFs) directly from `case.json`, `CompanyWorld`, and `ledger.csv.gz`.
- Each returned item is a dict with `document_id`, `document_type`, `filename`, `mime_type`, `content_type`, `content` (`bytes`), `bytes`, `sha256`, and `download_path`.

## Families Covered (15 Fraud Schemes, 13 Innocent Look-Alikes)

Every family follows the **two-record indirect proof rule**: no email, memo, or history note confesses wrongdoing or states innocence directly; proving a culprit or clearing a look-alike always requires combining at least two distinct records (for example, joining `registry_extract` ownership against `purchase_order` requester, `goods_receipt` stores acceptor, and `disclosures/all.csv`, or joining split `purchase_order` references against a lump-sum `supplier_contract_file` work order and `authority_matrix`).

- **Fraud schemes (15):** `undisclosed_vendor_ownership`, `bank_detail_diversion_double_pay`, `ghost_supplier_shell_billing`, `expense_receipt_inflation_and_duplication`, `ghost_payroll_kept_leaver`, `split_purchase_threshold_evasion`, `kickback_supplier_price_drift`, `premature_revenue_cutoff_stuffing`, `inventory_shrinkage_theft_writeoff`, `improper_opex_capitalization`, `round_trip_covenant_manipulation`, `collusive_dual_control_wire`, `ghost_customer_credit_note_diversion`, `related_party_asset_undersale`, `unauthorized_authority_override`.
- **Innocent look-alikes (13):** `disclosed_supplier_interest`, `passive_undeclared_shareholder`, `voided_duplicate_invoice`, `policy_per_diem_travel_allowance`, `delegated_close_self_approval`, `contractual_fast_pay_supplier`, `contractual_advance_billing`, `emergency_multi_site_repairs`, `commodity_surcharge_amendment`, `documented_storm_spoilage_writeoff`, `legitimate_major_overhaul_capex`, `legitimate_warranty_return_credit_note`, `retroactive_hiring_backpay`.

## Realism Calibration vs. Remaining Differences

### Calibrated Structural Parity
1. **Comparable supporting packets per journal:** Routine and planted entries in the same journal emit the same document types, incidental records (including `payee_setup` across AP/CD, Expense Claims, Payroll, Sales Credit Notes, and General wires), and multi-row employee `expense_claims_list` histories (`bundles` discriminator `50–55%`).
2. **Exact document containers:** HTML files match Cortea's shared CSS header, per-template `<style>` rules, body classes, SVG marks, and registrar date formats; PBC CSVs use `\r\n` (CRLF) line endings while corporate `records/` CSVs use `\n`.
3. **Batch ledger texture:** Sequential document numbers (`INV-#####`, `RCPT-#####`, `DN-#####`, `EC-####`, `PAYREF-RRRR-SSSSS`, `WIRE-####`, `CN-#####`) are assigned in post-shuffle batch order with realistic held-item local swaps; external AP vendor invoices use diverse 6-digit formats (`INV-######`, `SI-######`, `999999`, `A999999`, `YYYY-999999`); weekend postings are zero across all journals; approver pools are concentrated in Finance/Controller/Treasury roles with 3-way match `approver=None` parity between planted and ordinary AP vouchers.

### Legitimate Differences (Different Company, Not a Practice Clone)
- **Company scale, industry, and catalog prices:** Each seed generates its own industry (`marine_subsea_equipment`, `industrial_automation`, `specialty_chemicals`, `medical_diagnostics`, `clean_energy_components`), SKU unit prices, COGS margins, salary bands, headcount (`290–355`), site count (`4–7`), fiscal year (`2021–2024`), payment-run weekdays, and role approval limits (`limit_mult`).
- **Entity and counterparty naming:** Company legal names (`3–5` words) and generated supplier/customer names differ from Practice's specific entity names, creating expected word-count and amount-quantile differences (`ledger` discriminator `60–69%`, `documents` `55–58%`).

### Remaining Generator Artifacts
1. **Vector-only PDFs:** Generated `supplier_invoice.pdf` and `expense_receipt.pdf` files are clean single-page vector-text PDFs (`pypdf`-extractable), whereas Practice includes a small minority of rasterized/scanned PDFs with zero extractable text words.
2. **Template correspondence when offline:** With `--use-gemini` disabled (default for speed and strict seed determinism), email bodies use deterministic combinator prose rather than multi-turn free-form threads, and routine correspondence files default to empty search results unless sampled.
3. **Parametric seasonality and 2-line AP/CD vouchers:** Daily order and voucher volumes follow lumpy quarter-end surges and holiday dips rather than idiosyncratic multi-week plant shutdowns or ERP cutover spikes, and routine AP/CD entries post one 2-line voucher per `Entry number` rather than occasional 10+ line manual clearing batches.
