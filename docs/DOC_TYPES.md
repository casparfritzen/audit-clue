# Cortea PBC Document Type Inventory (`DOC_TYPES.md`)

Inventory of all real Prepared-By-Client (PBC) documents cached during the Practice case (`Anron Manufacturing, Inc.`), grouped by filename prefix (`<doc_type>-<identifier>.<ext>`).

- **Source directory (read-only, gitignored):** `raw_data/pbc_cache/practice/documents/`
- **Total cached documents:** **317** across **33** distinct document types (**33** cached ledger entries)
- **Formats:** HTML (`190`), CSV (`108`), PDF (`19` — `15` text-layer PDFs + `4` scanned image-only PDFs with 0 extractable text characters via `pypdf`)
- **Parser coverage target:** All **29** document types appearing `>= 2` times (**313 / 317** documents, `98.7%`) have dedicated exact parsers in `pbc_ai/docparse/`, plus lightweight exact parsers for the **4** single-occurrence types (`asset_record`, `credit_note`, `stock_count_sheet`, `stock_movements`) so all `33` types are supported.

---

## Document Type Inventory Table

| # | Document Type | Count | MIME Types | Parser Built | Fields & Sections Carried |
| - | --- | ---: | --- | :---: | --- |
| 1 | `entry_change_history` | 33 | `text/csv` (33) | Yes | Meta: `Journal entry`, `Records`, `Further changes`, optional `Supplier onboarded on`, `Supplier onboarded by`. Table 1: `Changed at`, `Changed by`, `Record`, `Record type`, `Field`, `Old value`, `New value`. Optional Table 2 (`HR actions on the employee record`): `HR action`, `Effective on`, `Amount`, `Approved by`, `Reference`. |
| 2 | `entry_correspondence` | 33 | `text/html` (33) | Yes | Header: `Journal entry`. KV: `Mail archive search`, `Messages found`, `Further messages`. Repeated `.msg` blocks: sender (`Name (p-xxxxx)`), timestamp, `To:` recipient, subject, message body paragraphs. |
| 3 | `bank_statement` | 29 | `text/csv` (29) | Yes | Meta: `Source` (bank), `Period`, `Account`, `Period from`, `Period to`, `Filter`, `Items shown`, `Opening balance`. Table: `Date`, `Journal entry`, `Description`, `Paid out`, `Paid in`, `Balance`, `Counterparty`, `Account`. |
| 4 | `payee_setup` | 24 | `text/html` (24) | Yes | Ref: `Account`. Cells: `Payee name as keyed`, `Address as keyed`, `Set up from`, `First paid on`, `First payment`, `Account entered on that payment by`. |
| 5 | `registry_extract` | 21 | `text/html` (15), `application/pdf` (6) | Yes | Registrar header, `Registration number`. Core fields (`boxgrid` or `kv` table): `Entity`, `Legal form`, `Jurisdiction`, `Incorporated on`, `Status`, `Registered address`. Table 1 (`Shareholders` / `Members` / `Partners`): `Name`, `Holding`, `Since`. Table 2 (`Directors and officers` / `Managers and officers` / `Officers`): `Name`, `Role`, `Appointed on`. |
| 6 | `account_holder` | 16 | `text/html` (16) | Yes | Ref: `Account`. Cells: `Account holder`, `Holder address`, `Bank`. |
| 7 | `journal_voucher` | 13 | `text/csv` (13) | Yes | Meta: `Voucher`, `Posting date`, `Journal entry`, `Journal type`, `Purpose`, `Reason`, `Prepared by`, `Approved by`, `Approval route`, `Approval recorded by`, `Reverses entry`. Table: `Account`, `Debit`, `Credit` (plus `Total` row). |
| 8 | `wire_instruction` | 12 | `text/html` (10), `application/pdf` (2) | Yes | Header: `Wire reference`, `Value date`, `Amount` (currency + value), `To` (bank). KV: `Journal entry`, `Voucher`, `Debit account`, `Beneficiary name`, `Beneficiary account`, `Beneficiary bank`, `Purpose`, `Prepared by`, `Approved by`. |
| 9 | `ap_voucher` | 11 | `text/html` (11) | Yes | Ref: `Journal entry`. Cells: `Invoice date`, `Supplier` (`Name (supplier-xxxxx)`), `Supplier invoice`, `Purchase order`, `Invoice amount`, `Duplicate check result`, `Duplicate check overridden by`. Table: `Later adjustment`, `Journal entry`, `Posted on`, `Amount`. |
| 10 | `goods_receipt` | 11 | `text/html` (11) | Yes | KVM: `Purchase order`, `Accepted on`, `Supplier`, `Category`, `Accepted by`. Table 1: `Stores log entry`, `Logged by`, `Bay`, `Carrier`, `Site`. Table 2 (`Items logged by stores`): `Item`, `Description`, `Quantity`. |
| 11 | `payment_confirmation` | 11 | `text/html` (9), `application/pdf` (2) | Yes | Bank name, `Amount debited` (currency + value). KV: `Reference`, `Value date`, `Account holder` (name + address lines), `Debited account`, `Beneficiary name`, `Beneficiary account`, `Beneficiary bank`. |
| 12 | `payment_instruction` | 11 | `text/html` (11) | Yes | Ref: `Payment reference`. Cells: `Payment date`, `Journal entry`, `Payment run`, `Supplier` (`Name (supplier-xxxxx)`), `Supplier invoice`, `Purchase order`, `Beneficiary account`, `Beneficiary account keyed manually by`, `Amount`. |
| 13 | `purchase_order` | 11 | `text/html` (10), `application/pdf` (1) | Yes | Header KV: `No.`, `Order date`. Parties: `Supplier` (name, address, `REG-...`), `Ship to` (site, address). KV: `Supplier ID`, `Category`, `Requested by`, `Payment terms`, `Delivery terms`. Line table: `Item`, `Description`, `Quantity`, `Unit price`, `Amount`. Total: `Order total`. |
| 14 | `supplier_invoice` | 11 | `text/html` (5), `application/pdf` (6; 3 text, 3 image-only) | Yes | Issuer name/address/`REG-...`, `No.`, `Date`, `Bill to` party, `Purchase order`, `Payment terms`. Line table: `Item`, `Description`, `Quantity`, `Unit price`, `Amount`. Total: `Total due`. *(3 PDFs are scanned images with no text layer.)* |
| 15 | `supplier_contract_file` | 10 | `text/html` (9), `application/pdf` (1) | Yes | Header: `Party ID`, company & supplier names. Summary table: `Reference`, `Contract type`, `Signed on`, `Term start`, `Term end`, `Contract value`. Per-contract clause sections: `Pricing`, `Ordering`, `Payment`, `Termination`, `Signed for <Company>`, `Signed for <Supplier>`. |
| 16 | `vendor_change_history` | 10 | `text/csv` (10) | Yes | Meta: `Supplier ID`, `Supplier`, `Onboarded on`. Table: `Effective on`, `New remittance account`, `Reason given`. |
| 17 | `vendor_master` | 10 | `text/csv` (10) | Yes | Meta: `Number`. Table: `Supplier ID`, `Name`, `Remittance account`, `Category`, `Registry no`, `Registered address`, `Invoicing address`, `Onboarded on`, `Terms (days)`, `Delivery terms`. |
| 18 | `approval_record` | 6 | `text/html` (6) | Yes | Ref: `Journal entry`. Cells: `Decided on`. Table: `Item`, `Shown to the approver`. Footer `.appr`: `Approved by`. |
| 19 | `claim_form` | 6 | `text/html` (6) | Yes | Header KV: `Claim`, `Submitted on`. KV: `Claimant`, `Employee number`, `Person ID`, `Department`, `Approved by`, `Reimbursed on`, `Reimbursed to account`, `Later adjustments`. Line table: `Line`, `Category`, `Merchant`, `Expense date`, `Claimed`, `Note`. Total: `Total claimed`. |
| 20 | `contract_file` | 3 | `text/html` (2), `application/pdf` (1) | Yes | Header: `Party ID`, company & customer names. Summary table: `Reference`, `Contract type`, `Signed on`, `Term start`, `Term end`, `Contract value`. Per-contract clause sections: `Billing`, `Delivery`, `Title`, `Cancellation`, `Signed for <Company>`, `Signed for <Customer>`. |
| 21 | `customer_master` | 3 | `text/csv` (3) | Yes | Meta: `Number`. Table: `Customer ID`, `Name`, `Bank account`, `Terms (days)`, `Registry no`, `Registered address`, `Billing address`, `Delivery terms`, `Account rep`. |
| 22 | `expense_claims_list` | 3 | `text/csv` (3) | Yes | Meta: `Employee number`, `Name`, `Person ID`, `Page`, `Further pages`. Table: `Claim`, `Submitted on`, `Amount`, `Approved by`, `Reimbursed on`, `Journal entry`. |
| 23 | `personnel_file` | 3 | `text/html` (3) | Yes | Header: `Employee number`. KV: `Employee`, `Person ID`, `Title`, `Department`, `Role`, `Site`, `Manager`, `Hire date`, `Leave date`, `Approval limit`, `Home address`, `Payroll account`, `Expense reimbursement account`, `Monthly gross pay`. Table 1 (`Emergency contacts and household`): `Contact`, `Relationship`, `Address`. Table 2 (`HR actions`): `HR action`, `Effective on`, `Amount`, `Reference`. |
| 24 | `bonus_plan_statement` | 2 | `text/csv` (2) | Yes | Meta: `Employee number`, `Employee`, `Person ID`, `Title`, `Department`. Table: `Plan`, `Period`, `Target`, `Booked`, `Payout`, `Paid in`. |
| 25 | `customer_invoice` | 2 | `text/html` (1), `application/pdf` (1) | Yes | Header KV: `No.`, `Date`. Party: `Bill to`. KV: `Customer ID`, `Sales order`, `Customer order reference`, `Payment terms`, `Delivery terms`. Line table: `Item`, `Description`, `Quantity`, `Unit price`, `Amount`. Totals: `Net`, `Sales tax`, `Total`. |
| 26 | `dispatch_record` | 2 | `text/csv` (2) | Yes | Meta: `Sales order`, `Customer invoice`, `Order type`. Table: `Delivery note`, `Shipped on`, `Carrier`, `Site`, `Journal entry`. |
| 27 | `expense_receipt` | 2 | `text/html` (1), `application/pdf` (1; image-only) | Yes | Merchant name & address. KV table: `Receipt No.`, `Date`, `Paid by`. Line items table: description, amount. Totals table: `Tax`, `Total`. *(1 PDF is an image-only scan with 0 text chars.)* |
| 28 | `incentive_statement` | 2 | `text/csv` (2) | Yes | Meta: `Employee number`, `Employee`, `Person ID`, `Title`, `Department`. Table 1: `Period`, `Prior year booked`, `Target`, `Booked`, `Payout`, `Paid in`, `Credited after the period`, `Clawback due`, `Clawback period`. Table 2 (`Invoices credited after the period`): `Period`, `Invoice`, `Net amount`, `Credit note journal`, `Credited on`. |
| 29 | `sales_order` | 2 | `text/html` (2) | Yes | Ref: `Sales order`. Cells: `Customer` (`Name (customer-xxxxx)`), `Customer order reference`, `Order type`, `Sales representative`, `Billing release overridden by`. Line table: `Item`, `Description`, `Quantity`, `Unit price`, `Amount`. Total: `Net order value`. |
| 30 | `asset_record` *(singleton)* | 1 | `text/html` (1) | Yes | Ref/Cells: `Purchase order`, `Supplier invoice`. Table: `Asset`, `Cost`, `In service`, `Life (months)`, `Serial`. |
| 31 | `credit_note` *(singleton)* | 1 | `text/html` (1) | Yes | Header KV: `No.`, `Date`. Party: `Bill to`. KV: `Customer ID`, `Customer invoice`, `Reason`. Line table: `Description`, `Amount`. Total: `Amount credited`. |
| 32 | `stock_count_sheet` *(singleton)* | 1 | `text/html` (1) | Yes | Ref: `Count`. Cells: `Counted on`, `Site`, `Counted by`, `Adjustment journal`. Table: `Item`, `Description`, `Book quantity`, `Counted quantity`, `Unit cost`, `Variance`. Total: `Net variance`. |
| 33 | `stock_movements` *(singleton)* | 1 | `text/csv` (1) | Yes | Meta: `Period`, `Period from`, `Period to`, `Filter`, `Page`, `Further pages`. Table: `Date`, `Movement`, `Site`, `Item`, `Quantity`, `Document`, `Journal entry`. |

---

## Layout & Parsing Observations

1. **HTML boilerplates & templates:**
   - Every HTML document begins with `<style>` CSS boilerplate (~1.5 KB) and footer chrome (`<div class="pfoot">...</div>`) plus decorative `<svg>` marks. Stripping `<style>`, `<script>`, `<svg>`, and `.pfoot` isolates the exact structured data.
   - Multiple visual themes exist for the same document type (for example, `registry_extract` uses either `.boxgrid .cell` or `<table class="kv">`, and `supplier_invoice` uses either `<header class="band">` + `.cards` or `<aside class="sb">` + `<div class="under">`). Parsers normalize across all layout variants by reading semantic containers (`.cell`, `.ref`, `.kvm`, `table.kv`, `table.lines`, `section.sec`, `.msg`).
2. **CSV section structure:**
   - All CSV documents use a `Key,Value` metadata header block, followed by a blank line and one or more CSV tables. Multi-table CSVs (`entry_change_history`, `incentive_statement`) separate subsequent tables with a blank line and a single-column section heading row.
3. **PDF text extractability (`pypdf`):**
   - **15 / 19** PDFs carry clean embedded text layers (`registry_extract`, `wire_instruction`, `payment_confirmation`, `contract_file`, `supplier_contract_file`, `customer_invoice`, `purchase_order`, and 3 of 6 `supplier_invoice` PDFs).
   - **4 / 19** PDFs (`3` `supplier_invoice` PDFs and `1` `expense_receipt` PDF) are raster image-only scans (`0` extracted text characters, `1` embedded image). The deterministic parsers explicitly mark these as `failed` (`image_only_pdf_no_text_layer`) rather than guessing, so callers know when a vision model or OCR fallback is needed.
4. **Placeholder / empty markers:**
   - Blank fields are consistently encoded as `-` or `None recorded` (normalized to `None`).
5. **People & entity normalization:**
   - Actor fields follow `"Full Name (p-00019)"` or separate `"Name"` / `"Person ID"` / `"Employee number"` fields. All parsers normalize people to `PersonRef(name, person_id, employee_id)`.
   - Counterparties in `ap_voucher`, `payment_instruction`, and `sales_order` follow `"Entity Name (supplier-00023)"` or `"Entity Name (customer-000389)"`.
