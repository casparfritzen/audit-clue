# Inject Case Generator (`forensics/gym/generators/inject`)

Transplants fresh fraud schemes and innocent look-alikes into the real Practice ledger background after full entity renaming, business-calendar fiscal-year shifting, and anomaly neutralization, paired with Practice-matching PBC document bundles for both planted and ordinary entries.

## Approach
1. **Full Rename & Business-Calendar Shift (`renamer.py`):** Maps the Practice company, parent holding, code, addresses, cities, banks, registration IDs, all staff/employee numbers (order-preserving for payslip runs), suppliers, customers, and unlisted wire payees to seed-specific fictional identities. Maps posting dates and record dates through one shared whole-week business-calendar shift so all postings remain on weekdays (0% weekends), preserving Tuesday payment runs, month-end structure, and invoice-before-payment ordering across leap years.
2. **Neutralization (`neutralizer.py`):** Neutralizes known original Practice wrongdoing and extreme background anomalies while keeping debits == credits.
3. **Chronological Blending & Monotonic Sequences (`schemes.py`, `generate.py`):** Plants 8 culprits and 9 look-alikes using verbatim Practice memo formats, realistic journal-matched amounts and authority-tier approvers, and business-day dates; sorts chronologically, renumbers monotonic document series (`EC-`, `WIRE-`, `RCPT-`, `DN-`, Sales `INV-`, `PAYREF-`), and assigns sequential `Entry number` (`GJ-...`) and `Line ID` (`JEL-...`).
4. **Two-Document Rule (`schemes.py`):** No single email, voucher note, PO note, or receipt states wrongdoing or innocence outright. Every culprit requires combining at least two distinct documents (or a document plus a free record in `records/`), and every innocent look-alike is cleared the same indirect way.
5. **Practice-Format Documents & On-Demand Routine Bundles (`doc_templates.py`, `html_styles.py`, `routine_renderer.py`):** Renders all 33 Cortea document types with CRLF CSVs and Practice-matching HTML `<style>` blocks, SVG marks, semantic tables, date formats, and field labels. Materializes bundles for all planted entries plus 300 sampled ordinary background entries on disk, and exposes an on-demand renderer for every remaining entry.

## On-Demand Routine Renderer (`routine_renderer`)
`case.json` retains the exact `GYM_CONTRACT.md` fields and includes an optional entry point:
```json
"routine_renderer": "forensics.gym.generators.inject.routine_renderer:render_routine_bundle"
```
Local API stand-ins or evaluation harnesses can render a consistent, journal-matched, non-decisive bundle for any ledger `Entry number` on demand:
```python
from forensics.gym.generators.inject import render_routine_bundle, RoutineBundleRenderer

# Stateless convenience call (caches case index per case_dir):
docs = render_routine_bundle("GJ-2024-0002906", case_dir)
# Each item is (filename, mime_type, document_type, content_bytes).

# Or hold a renderer instance directly:
renderer = RoutineBundleRenderer(case_dir)
docs = renderer.render_routine_bundle("GJ-2024-0002906")
```
Per-journal packet mixes mirror Practice's cached packets (15-16 docs for AP including `payee_setup`, `payment_instruction`, `supplier_contract_file`, `vendor_change_history`, `registry_extract`; 8-10 docs for Expense Claims; 7-8 docs for General wires; 5 docs for Inventory stock counts; 8-10 docs for Sales).

## Families Covered
- **12 Culprit Scheme Families:** `bank_detail_diversion`, `manager_instructed_duplicate_payment`, `employee_owned_vendor`, `inflated_unit_price_kickback`, `pay_after_termination`, `falsified_expense_receipts`, `early_revenue`, `receivables_lapping`, `inventory_writeoff_phantom_count`, `improper_capitalization`, `wire_outside_delegation`, `late_disclosed_conflict`.
- **8 Innocent Look-Alike Families:** `routine_posting_clerk`, `properly_disclosed_interest`, `policy_travel_allowance`, `valid_delegation_window`, `advance_billing_contract`, `passive_shareholder`, `staged_billing`, `voided_duplicate`.

## Usage
```bash
python -m forensics.gym.generators.inject.generate --seed 101 --out raw_data/gym_inject_101 [--scale 1|10]
python -m forensics.gym.generators.inject.validate --case raw_data/gym_inject_101
```

## Known Unrealistic Aspects That Remain
- **Copied Practice background:** Background ledger entries are renamed and date-shifted from the single Practice company rather than simulated from scratch, so `inject` is not an independent hold-out for testing generalization to an unseen business model.
- **Unreconciled summary records:** Background trial balance CSVs and narrative meeting minutes are renamed/shifted copies of Practice rather than re-aggregated after neutralization and scheme injection.
- **PDF styling & scans:** Regenerated `records/` PDFs and optional PDF PBC extracts use clean Helvetica text layout rather than Practice's multi-column PDF typography or scanned image-only PDFs (no OCR-only scans are emitted).
- **Single-theme HTML variance:** Real Practice suppliers vary across multiple visual invoice/registry themes and occasional multi-month email threads; `inject` uses one consistent Practice theme per document family and compact correspondence threads (unless `--use-gemini` is enabled).
- **Small-sample planted variance:** Planted entries in some schemes (such as `PROF FEES 001` AP services or expense structuring near $500) still carry genuine forensic signals by design, which can cause small hold-out splits (`n=6..8`) to fluctuate around ~50-67%.
- **Background neutralization:** Removing original Practice anomaly clusters makes the remaining background slightly cleaner than an untouched real company.
