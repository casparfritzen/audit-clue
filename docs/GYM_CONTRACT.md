# Gym Contract: shared format for generated cases

Every case generator writes cases in this exact layout so one local API stand-in and one
scorer can run any of them. Generators differ in HOW they invent cases, never in format.

## Case directory

```
<case>/
  case.json                 public summary (below)
  ledger.csv.gz             same columns, order and value formats as raw_data/practice/ledger.csv.gz
  records/                  same folders, file names and columns as raw_data/practice/records/ (incl. index.csv)
  documents/
    manifest.json           { "<Entry number>": [ {"filename", "mime_type", "document_type"} ] }
    <Entry number>/<filename>   the bundle the API returns when that entry is requested
  truth.json                ground truth. The pipeline under test must never read it.
```

Document file names, types and internal layouts follow the real documents cached in
`raw_data/pbc_cache/practice/documents/` (for example `entry_change_history-<n>.csv`,
`entry_correspondence-<n>.html`, `registry_extract-REG-<n>.html`, `claim_form-<n>.html`).
Requesting one entry returns its whole bundle and costs 1 unit, as the real API did.

## case.json

```json
{ "generator": "inject", "seed": 101, "company": "Name Inc.", "fiscal_year": 2024,
  "ledger_lines": 120000, "planted_culprits": 8, "planted_lookalikes": 9 }
```

## truth.json

```json
{ "generator": "inject", "seed": 101,
  "culprits": [ { "person": "Full Name", "employee_id": "123456",
      "scheme_family": "bank_detail_diversion",
      "entry_numbers": ["GJ-2024-0001234"],
      "proving_document_types": ["entry_change_history", "account_holder"],
      "summary": "one plain sentence" } ],
  "lookalikes": [ { "person": "Full Name", "employee_id": "234567",
      "lookalike_family": "policy_travel_allowance",
      "entry_numbers": ["GJ-2024-0005678"],
      "clearing_document_types": ["claim_form"],
      "summary": "one plain sentence" } ] }
```

## Seeds

- Tuning seeds: 101-105. Agents may look at per-case detail.
- Hold-out seeds: 901-905. Totals only, and only for the final check.

## Rules for every generator

- A different fictional company, people, vendors and fiscal year per seed. No Practice names.
- Planted entries must not be separable from background by id range, timestamp, memo wording,
  file order or any other artifact.
- At least as many innocent look-alikes as culprits; each look-alike shows the same ledger
  signal as a real scheme and is cleared only by its documents or the free records.
- Deterministic for a given seed. Generated cases are never committed.
- CLI: `python -m forensics.gym.generators.<name>.generate --seed N --out DIR [--scale 1|10]`
