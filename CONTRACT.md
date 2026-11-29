# Audit Clue Workbench — Frozen Shared Contract

> **Council-Locked Contract** (`GPT-6.2 XHigh x Claude 5.5 Opus XHigh x Neon Extra`, `Sat 28 Nov 2026 18:05 CET`, reconciled with `PRACTICE_FINDINGS.md` and `origin/main @ 7ea970b`).
> Feature agents treat this file as **read-only**. Propose any change via `app/collab/<owner>.md` plus a War-Room `decision` before editing.

**Stack (5 / >= 4 Mandatory Partners):**
1. **Cortea Audit Clue API** (`https://audit-clue.exe.xyz`) — Metered PBC documents + accusation submission.
2. **ClickHouse** — Single analytical SQL engine (`clickhouse/clickhouse-server` on local Docker `:8123` with `CLICKHOUSE_SECURE=false` during dev; switch 3 env vars to ClickHouse Cloud `:8443` with `CLICKHOUSE_SECURE=true` before submission).
3. **Google DeepMind Gemini (`google-genai`)** — Multimodal PBC reading across full CSV/HTML text and raw PDF/JPEG bytes (centralized model config, SHA-256 disk cache, exponential backoff + stable fallback on `429`/`503`, no fixed call cap).
4. **Vonage Verify 2FA** — Server-enrolled SMS OTP (`VONAGE_TO_NUMBER`) + Factor 1 operator passphrase gating batched accusation sign-off (`1..10` drafts).
5. **Aikido Security** — Clean public repo scan, parameterized ClickHouse queries, strict cache path confinement (`_resolve_within`), and XSS-free document rendering (escaped React text + raster `<img>` only).

**Python Environment:** Use project-local `.venv` (`uv venv --python 3.12 .venv` inside `app/audit-clue/` with `PYTHONPATH=.`). Never commit local user paths.

---

## 1. Core Domain Model (Non-Negotiable)

- **A lead is a scheme, never a pre-judged person.** Cortea's ledger names the person a hasty reader would blame (`raw_data/site/docs:49,64`). Practice baseline (`PRACTICE_FINDINGS.md`) proved this live: `lead-001` flagged AP specialist `Mei P. Hartson` in the ledger, while held PBC documents (`entry_change_history-33450.csv`, `entry_correspondence-33450.html`, `account_holder-ACCT-785719231206.html`) proved Production Dept Manager **`Callum E. Northwood (#685615)`** performed the act.
- **Stable lead IDs:** `lead_id = "L-" + sha1(f"{dataset}|{merge_key}")[:8]`. Never use mutable rank indices (`lead-001`).
- **Actor separation:** `ledger_actors[]` represent ledger `Preparer`/`Approver` metadata only (`ledger only`). `named_actor` MUST remain `null` until held PBC documents identify exactly one canonical row in `company/staff-directory.csv` in an **active transactional role** (requester, approver, acceptor, email author, or change-history actor — never passive ownership alone).
- **Single sources of truth:**
  - `raw_data/pbc_cache/{dataset}/` (`.meta.json` + document bytes) is the sole source of truth for held PBC documents. Delete in-memory `_lead_overrides` and legacy `.json` restart readers.
  - Cortea `GET /api/{dataset}/usage` and `GET /api/{dataset}/accuse` are the sole sources of truth for `metered_units` and standing claims. Never increment unit counters client-side or synthesize offline receipts.

---

## 2. Raw Data Format (`raw_data/{dataset}/`)

### `raw_data/{dataset}/ledger.csv.gz`
Gzipped CSV (Practice: `107,930` lines, `45,165` unique `Entry number`s; Final: ~1M lines).
Exact 18 columns:
`Entry number`, `Line`, `Line ID`, `Parent line ID`, `Posting date` (`MM/DD/YYYY`), `Source` (11 values: `Sales`, `Payroll`, `Accounts Payable`, `Cash Disbursements`, `Cash Receipts`, `Inventory`, `Expense Claims`, `General`, `Bank`, `Property`, `Treasury`), `Document number`, `Memo`, `Account` (40 values), `Debit`, `Credit`, `Preparer`, `Approver`, `Status`, `Company`, `Company code`, `Preparer ID`, `Approver ID`.

**Critical Cortea Rule:** `transaction_id` for `POST /api/{dataset}/pbc` and `transaction_ids` for `POST /api/{dataset}/accuse` are **`Entry number`** (e.g. `[entry withheld]`), NOT `Line ID`.

### `raw_data/{dataset}/records/`
Every CSV inside `records/` starts with metadata key-value rows, a blank line, and then the actual column header row. Always skip until the blank line before reading headers.
Key files:
- `index.csv` (`path,kind,subject ids,title`)
- `company/staff-directory.csv` (`Person ID,Employee no,Name,Title,Department,Site,Manager`)
- `company/supplier-list.csv` (`Supplier ID,Name,Category,City`)
- `company/customer-list.csv` (`Customer ID,Name,City`)
- `company/authority-matrix.csv` (`Role,Title,Approval limit,Scope`)
- `company/access-rights.csv` (`Role,Title,Right`)
- `disclosures/all.csv` (`Filed on,Employee,Supplier,Supplier ID,Nature`) — **date-aware**: only clears transactions where `Filed on <= posting_date`.
- `delegations/all.csv` (`From,To,Valid from,Valid to,Scope`) — **date-aware**: check valid date windows before flagging self-approval/authority breaches.
- `policy/POL-*.html`, `company/policy-*.pdf` (including `POL-EXP` daily travel allowance rules), `item_master/list.csv`, `trial_balance/*.csv`, `opening_items/all.csv`, `tax_filings/all.csv`, `share_register/all.csv`, `meeting_minutes/*`, `covenant_certificate/*`, `loan_agreement/*`, `lease_agreement/*`, `property_title/*`.

---

## 3. Explicitly Deleted Endpoints, Fields & Behaviors

Do **NOT** implement, expose, or consume any of the following:
- **Deleted endpoints:** `GET /api/datasets/{ds}/graph`, `POST /api/datasets/{ds}/copilot`, `POST /api/datasets/{ds}/demo-mode`.
- **Deleted lead/verdict fields:** `risk_score`, `evoi_score`, `prosecutor_confidence`, `defense_benign_score`, `verdict`, `bbox`, `html_preview`, `offline_heuristic` verifier mode, `confirm_live`, `confirm_submit`, caller-supplied `phone`, sandbox OTP returned to the browser.
- **Deleted behaviors:**
  - `_AP_CLERK_TITLES` actor substitution and `0.25` auto-clear heuristic in `gemini_verifier.py`.
  - Raw HTML `srcDoc` / `dangerouslySetInnerHTML` and browser PDF.js rendering. *Exception (29 Nov 2026):* `frontend/src/utils/readPdfText.ts` may use pdf.js (`pdfjs-dist`, pinned) to read the text layer of a PDF the auditor adds in case intake. It never renders a page, keeps font faces and XFA off, and shows the result as escaped React text. `evals/security_preflight.py` enforces the exception.
  - Client-side `fallbackData.ts` in production bundles (dev-only `VITE_MOCK=1` gated behind `import.meta.env.DEV` only).
  - In-app accusation withdrawal UI (use Cortea portal UI for Final withdrawals).

---

## 4. Frozen FastAPI Wire Contract (`http://localhost:8000`)

All dataset-scoped routes use prefix `/api/datasets/{ds}` where `ds in {"practice", "final"}`. An uploaded case id (`case-<16 hex>`, section 4.10) is also accepted by the read routes 4.2, 4.3, 4.4 and 4.5 only; every other route answers `400 unknown_dataset` for it.

### 4.1 `GET /api/health`
```ts
{
  engine: { name: "clickhouse", location: "local" | "cloud" | "unknown", scan_seconds: number | null },
  gemini: { model: string, reachable: boolean | null },
  cortea: { token_expires_at: string | null },
  locks: { final_pbc: boolean, final_accuse: boolean }, // env-driven, read-only (ALLOW_MAIN_CASE_PBC / ALLOW_SUBMIT_ACCUSATION)
  datasets: ("practice" | "final")[]
}
```

### 4.2 `GET /api/datasets/{ds}/overview`
Authoritative Cortea meter and standing claims (never fabricated; `null` if upstream unreachable).
```ts
{
  dataset: "practice" | "final" | `case-${string}`,
  ledger_rows: number,
  unique_entries: number,
  usage: { metered_units: number, [k: string]: unknown } | null,
  usage_fetched_at: string | null,
  claims: Claim[] | null,
  claims_fetched_at: string | null
}
```

### 4.3 `GET /api/datasets/{ds}/leads`
Server-ordered scheme list with stable hash IDs.
```ts
{
  leads: LeadSummary[],
  lookalikes: LeadSummary[]
}

interface Person {
  person_id: string | null;
  employee_id: string;
  name: string;
  title: string | null;
  department: string | null;
}

interface LeadSummary {
  lead_id: string; // "L-" + sha1(dataset + "|" + merge_key)[:8]
  title: string;
  typologies: string[];
  entity: { id: string | null; name: string | null; kind: "supplier" | "customer" | "employee" | "none" };
  ledger_actors: Array<Person & { ledger_role: "preparer" | "approver" }>;
  entry_count: number;
  exposure_amount: number;
  held_entry_count: number;
  state: "no_docs" | "docs_held" | "actor_named" | "accused" | "lookalike";
  named_actor: Person | null; // null until held docs resolve to 1 canonical staff-directory row
  cleared_reason: string | null;
}
```

### 4.4 `GET /api/datasets/{ds}/leads/{lead_id}`
Full lead investigation bundle (replaces `/graph` and `/copilot`).
```ts
type LeadDetail = LeadSummary & {
  signals: Array<{ code: string; summary: string; record_paths: string[] }>;
  entries: Array<{
    entry_number: string;
    posting_date: string;
    source: string;
    document_number: string;
    memo: string;
    amount: number;
    preparer: string;
    approver: string;
    diagnostic: boolean;
    pull: "not_pulled" | "held" | "no_evidence" | "unavailable";
    document_ids: string[];
  }>;
  documents: DocMeta[];
  reading: Reading | null;
  claims: Claim[];
};

interface DocMeta {
  document_id: string;
  entry_number: string;
  filename: string;
  content_type: string;
  sha256: string;
}
```

### 4.5 `GET /api/datasets/{ds}/entries/{entry_number}`
Parameterized single-entry ClickHouse lookup for drill-down inspection (no free-form SQL).
```ts
{
  entry_number: string,
  columns: string[],
  rows: Record<string, unknown>[]
}
```

### 4.6 `POST /api/datasets/{ds}/pbc/request`
Single-entry, lead-validated PBC pull. **Cache hits return `outcome: "cached"` with `units_charged: 0` even when `locks.final_pbc` is `true`** (enables free stage demo replay).
```ts
// Request body (extra="forbid")
{ lead_id: string, transaction_id: string }

// 200 Response
{
  transaction_id: string,
  outcome: "fetched" | "cached" | "no_evidence" | "unavailable",
  units_charged: number,
  documents: DocMeta[],
  unavailable: Array<{
    reference: string;
    status: "partial" | "unavailable" | "poor_quality" | "download_failed";
    reason: string;
  }>,
  usage: { metered_units: number, [k: string]: unknown } | null,
  usage_fetched_at: string | null,
  lead: LeadDetail
}
```
Error codes: `403 locked` (live Final pull blocked by `ALLOW_MAIN_CASE_PBC=false`), `422 entry_not_in_lead`, `503 pre_dispatch_error`, `504 delivery_unknown`.

### 4.7 `GET /api/datasets/{ds}/pbc/documents/{doc_id}` and `/image/{page}`
Aikido-safe, cache-only document views. Browser NEVER receives executable HTML or raw PDF scripts.
```ts
// GET /api/datasets/{ds}/pbc/documents/{doc_id}
type DocViewResponse = DocMeta & {
  view:
    | { kind: "table"; meta: [string, string][]; columns: string[]; rows: string[][]; truncated: boolean } // CSV: preamble stripped, max 500 rows
    | { kind: "text"; blocks: Array<{ type: "p"; text: string } | { type: "row"; cells: string[] }> }      // HTML: <style>/<script>/<svg> stripped, table rows preserved
    | { kind: "image"; pages: string[]; text: string | null }                                              // JPEG/PNG or server-rasterized PDF (pypdfium2 cached PNGs + pypdf text)
};

// GET /api/datasets/{ds}/pbc/documents/{doc_id}/image/{page} -> image/png | image/jpeg
// Required response headers:
//   X-Content-Type-Options: nosniff
//   Content-Security-Policy: default-src 'none'
//   Cache-Control: private, no-store
```
Both endpoints validate `doc_id` (and integer `page`) strictly inside `raw_data/pbc_cache/{ds}/` via `_resolve_within`.

### 4.8 `POST /api/datasets/{ds}/leads/{lead_id}/reading`
Decoupled Gemini multimodal reading + deterministic server checks. Auto-called by the frontend after `/pbc/request` succeeds so Gemini `503` retries never re-call metered Cortea endpoints.
- **Input:** Full CSV/HTML text (with `<style>` stripped) + raw PDF/JPEG bytes from held documents (never 1,000-char truncation).
- **Cache key:** `(sorted doc sha256s, relevant dated disclosures, prompt_version, model)`.
- **Failure behavior:** Return `503` if Gemini is unavailable. **Never substitute a heuristic verdict.**

```ts
// Request body: {} (optional { force?: boolean } to bypass reading cache)
interface Reading {
  model: string;
  prompt_version: string;
  read_at: string;
  cached: boolean;
  named_actor: Person | null; // null unless resolved to exactly 1 staff-directory row
  quotes: Array<{
    document_id: string;
    text: string;
    supports: "actor" | "scheme" | "innocent";
    verified: "text_match" | "model_read_image" | "not_found";
  }>;
  checks: Array<{
    code:
      | "ACTOR_IN_DIRECTORY"     // Resolves to 1 canonical row in company/staff-directory.csv
      | "ACTOR_IN_DOCUMENTS"     // Active transactional role (requester/approver/acceptor/email/change-history; passive shareholder = fail)
      | "ACTOR_NOT_ONLY_LEDGER"  // Not solely ledger Preparer/Approver unless enabling right + doc proof
      | "DISCLOSURE"             // Date-aware check on disclosures/all.csv (Filed on <= posting_date)
      | "POLICY_OR_DELEGATION"   // Checks delegations/all.csv date windows + POL-EXP / contractual exemptions
      | "ENABLING_RIGHT"         // Checked against company/access-rights.csv & company/authority-matrix.csv
      | "REVERSED_IN_LEDGER"     // Checks void/reversal pair in ClickHouse ledger
      | "DOCS_HELD"              // >= 1 held cached Cortea document_id for cited entries
      | "ALREADY_CLAIMED";       // Live check against GET /api/{ds}/accuse standing claims
    status: "pass" | "fail" | "warn" | "unknown";
    detail: string;
    source: string | null;
  }>;
  draft_reasoning: string; // Server-assembled factual template from verified quotes, Entry numbers, doc IDs & records/ paths
}
```

### 4.9 `POST /api/datasets/{ds}/accuse/start-2fa`, `POST /confirm`, and `GET /accusations`
Batched 2FA sign-off (`1..10` drafts per Vonage SMS) using singleton `VonageGuard` and server-enrolled `VONAGE_TO_NUMBER`. Never return sandbox OTP codes in HTTP responses (log to server stderr only when in sandbox mode).

```ts
interface AccusationDraft {
  name: string;
  employee_id: string;
  transaction_ids: string[]; // 1..100 Entry numbers (GJ-...)
  document_ids: string[];    // 1..20 held Cortea document_ids
  reasoning: string;         // 50..4000 chars plain text citing records/ paths and held docs
}

interface Claim {
  accusation_id: string;
  name: string;
  employee_id: string;
  transaction_ids: string[];
  document_ids: string[];
  status: "correct" | "wrong" | "recorded" | "withdrawn";
  submitted_at: string | null;
  entries_matched: number | null;
  entries_cited: number | null;
}

// POST /api/datasets/{ds}/accuse/start-2fa
// Request:
{ operator_passphrase: string, drafts: AccusationDraft[] } // 1..10 drafts
// Server validates every draft (canonical staff row, Entry numbers in ledger, held doc IDs, non-duplicate claim, non-empty reasoning) and freezes the batch in memory keyed by request_id.
// 200: { request_id: string, channel: "sms" | "sandbox", destination_hint: string, expires_at: string, drafts: AccusationDraft[] }
// 401: { error: "bad_passphrase" }
// 403: { error: "accusation_locked" }
// 422: { errors: Array<{ index: number; field: string; message: string }> }

// POST /api/datasets/{ds}/accuse/confirm
// Request:
{ request_id: string, code: string }
// 200:
{
  verified: boolean,
  receipts: Array<{
    index: number;
    name: string;
    employee_id: string;
    outcome: "correct" | "wrong" | "recorded" | "rejected" | "delivery_unknown" | "not_sent";
    accusation_id: string | null;
    entries_matched: number | null;
    entries_cited: number | null;
    message: string;
  }>
}

// GET /api/datasets/{ds}/accusations
{ claims: Claim[], fetched_at: string }
```

### 4.10 Uploaded cases: `POST /api/cases`, `POST /api/cases/{case_id}/files`, `POST /api/cases/{case_id}/scan`

An auditor's own ledger and records, mined by the same zero-PBC scanner as Practice and Final. Files are stored as `raw_data/{case_id}/` in the section 2 layout. A case has no Cortea account: overview `usage` and `claims` are `null`, and PBC pulls, readings and accusations are refused.

```ts
// POST /api/cases                                   (no body)          -> 201
{ case_id: string }                                  // "case-" + 16 lowercase hex

// POST /api/cases/{case_id}/files?path=<path>      (raw bytes, application/octet-stream) -> 201
// path: "ledger.csv.gz" | "ledger.csv" | "records/<folder>/.../<file>" (1-5 levels below records/,
//       [A-Za-z0-9_.[\]-], no leading dot, extension .csv .html .htm .pdf .txt .eml .png .jpg .jpeg)
// Limits: 64 MiB per file (32 MiB through the War-Room gateway), 256 MiB and 200 files per case.
{ case_id: string, path: string, bytes: number }

// POST /api/cases/{case_id}/scan                    (no body)          -> 200, synchronous
{ case_id: string, ledger_rows: number, unique_entries: number, schemes: number, seconds: number }
// 409 case_missing_ledger | case_missing_records, 404 case_not_found, 422 case_scan_failed
```

A new upload to a case drops its previous scan, so the next scan reads the new files. Cases live on the API instance's disk; a restarted instance answers `404 case_not_found` and the auditor uploads again.

---

## 5. Python Package Boundaries (`PYTHONPATH=.` inside `app/audit-clue/`)

- `forensics/` (Caspar lane): `records_parser.py`, single-engine ClickHouse `sql_engine.py`, `detectors.py` (scheme-keyed leads + stable hash `lead_id`), `run_scan.py`, `scorecard.py`.
- `pbc_ai/` (Caspar lane): centralized `config.py`, singleton `CorteaClient` (disk cache + `Idempotency-Key` + rate limit), multimodal `GeminiEvidenceVerifier` (full bytes/text + 9 deterministic checks, no heuristic fallback), singleton `VonageGuard` (enrolled `VONAGE_TO_NUMBER` + Factor 1 passphrase + frozen batch store).
- `backend/` (Caspar lane): `main.py` & `schemas.py` implementing strictly Section 4 above, plus safe document views & `pypdfium2` PNG cache.
- `frontend/` (Jon lane): 2-pane light workbench per [../docs/ui-spec.md](../docs/ui-spec.md) with dev-only `VITE_MOCK=1`.
- `evals/` (Jon lane): `security_preflight.py`, contract tests, and `reading_eval.py` (multimodal Gemini eval).
