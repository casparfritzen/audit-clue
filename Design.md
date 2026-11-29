# System Design — Audit Clue Workbench (`app/Design.md`)

The React v7 and native SwiftUI workbenches share a FastAPI contract. An investigator can follow each proposed claim back to a ledger entry, a held document and the words identifying the actor.

See also:
- Wire contract & domain rules: [`audit-clue/CONTRACT.md`](./CONTRACT.md)
- Detailed detector/reconciler specs: [`audit-clue/docs/RECONCILERS.md`](./docs/RECONCILERS.md), [`audit-clue/docs/LEAD_GENERATION.md`](./docs/LEAD_GENERATION.md)
- Accusation gate & offline replay: [`audit-clue/pbc_ai/replay_eval.py`](./pbc_ai/replay_eval.py)
- Synthetic evaluation gym: [`audit-clue/docs/GYM_CONTRACT.md`](./docs/GYM_CONTRACT.md)

---

## 1. Architecture Overview

Audit Clue separates **zero-cost anomaly generation** (general ledger + free corporate records), **metered document retrieval** (Cortea OpenAPI v1), **LLM interpretation + deterministic policy/evidence gating**, and **human-confirmed accusation sign-off**.

```mermaid
flowchart LR
  Data["Ledger CSV.gz & Free Records CSV/HTML/PDF"] --> Parser["Records Parser & 6 Reconcilers (forensics/records_parser.py, reconcilers.py)"]
  Data --> SQL["Local DuckDB"]
  Parser --> Detectors["0-PBC Detectors & Merger (forensics/detectors.py)"]
  SQL --> Detectors
  Detectors --> Leads["raw_data/{ds}_leads.json"]

  Leads --> Loop["Practice or Final CLI investigator"]
  Loop -->|"1 entry/req, Idempotency-Key"| CorteaClient["Cortea Client + SHA-256 Disk Cache (pbc_ai/cortea_client.py)"]
  CorteaClient <-->|"HTTPS"| CorteaAPI["Cortea API (audit-clue.exe.xyz)"]
  CorteaClient -->|"Full CSV/HTML/PDF bytes"| Gemini["Google Gemini via google-genai (503 retry + fallback)"]
  Gemini --> Gate["Accusation Gate (pbc_ai/accusation_gate.py)"]
  Gate -->|"Allow or Clear w/ Reason"| SignOff

  Leads --> API["FastAPI routes and validated schemas"]
  API --> CorteaClient
  API --> Loop
  API --> SignOff["2FA Gate (pbc_ai/vonage_guard.py: Vonage Verify v2 or Sandbox OTP)"]
  SignOff --> CorteaAPI
  UI["React v7 or SwiftUI workbench"] <-->|"/api/datasets/{ds}/* JSON"| API

  Gym["Synthetic Gym & Generators (forensics/gym/)"] -->|"LocalCorteaAPI MockTransport"| Loop
  Replay["Offline Replay (pbc_ai/replay_eval.py)"] --> Gate
  Preflight["Security & UI Preflight (evals/security_preflight.py)"] -.-> API
  Preflight -.-> UI
```

---

## 2. Implemented Components (`main`)

### 2.1 Zero-PBC Scanner (`forensics/detectors.py`, `forensics/config.py`, `forensics/run_scan.py`)

- Scans `ledger.csv.gz` (18-column double-entry general ledger) paired with parsed corporate records.
- Groups findings by **scheme / vendor / sales rep** rather than blindly attributing fraud to routine AP/GL/AR clerks (`Preparer ID`). Clerks remain in `related_people` as context with `ap_clerk_trap_warning` annotations; `primary_person` stays `null` until PBC documents establish an active perpetrator, and `candidate_actors` lists staff holding relevant ERP permissions (`company/access-rights.csv`).
- Runs 16+ typology detectors (duplicate double-paid AP invoices with altered refs, fast-pay terms violations, ghost/unlisted suppliers, off-AP wires, self-approval/delegation/authority breaches, split threshold structuring, supplier price drift, payroll post-termination / gap pay, expense peer outliers & second-approval gaps, year-end revenue cut-off / billing-hold releases, inventory count variance, improper capitalization, covenant padding/round-tripping).
- Uses dynamic fiscal-year bounds derived from posting dates, central ranking weights (`TYPOLOGY_WEIGHTS` in `forensics/config.py`), deterministic sorting, and writes `raw_data/{dataset}_leads.json`.
- CLI entrypoint: `python -m forensics.run_scan --dataset <name>`. Also benchmarked at 1M rows via `forensics/scale_bench.py`.

### 2.2 Records Parser & Reconcilers (`forensics/records_parser.py`, `forensics/reconcilers.py`, `forensics/reconciler_io.py`)

- Parses Cortea metadata-prefixed CSV tables (skipping preamble key-value lines up to the first blank line) and extracts visible text from policy HTML and PDF files (`pypdf` + stdlib `HTMLParser`).
- Runs 6 zero-PBC reconcilers before spending any Cortea quota:
  1. `disclosures/all.csv` date-aware outside-interest check (`Filed on <= posting_date`)
  2. `delegations/all.csv` date-aware approval delegation & authority-limit check
  3. `item_master/list.csv` inventory count gain/loss & standard-cost threshold check
  4. Opening receivables/payables (`opening_items/all.csv`) and `tax_filings/all.csv` reconciliation
  5. Scheduled rent/loan/insurance/covenant schedules (`loan_statement/`, `rent_schedule/`, `covenant_certificate/`, `organisation-manual`)
  6. `POL-EXP` travel policy threshold parsing (`expense_second_approval_limit`, `expense_daily_allowance_no_receipt`).
- Separates cleanly explained leads into `cleared[]` with human-readable `cleared_reason` strings.

### 2.3 SQL Engine & ClickHouse Store (`forensics/sql_engine.py`, `forensics/store/`, `evals/`)

- **Local scan:** Detectors use embedded DuckDB. Entry drill-down in `backend/ledger.py` attempts a bounded ClickHouse query and can answer from the local ledger.
- **Cloud Schema & 0-PBC Miner (`evals/clickhouse_ingest.py`, `evals/scheme_miner.py`, `evals/stage_a_bench.py`):** Creates ClickHouse `MergeTree` tables (`ledger` + 10 corporate record tables partitioned by `dataset`), streams gzipped ledgers in batches, executes a dynamic-FY 11-family SQL miner directly in ClickHouse, and scores blind Stage A recall@K / look-alike precision.
- **ClickHouse Experiment & Pipeline Store (`forensics/store/`, `docs/CLICKHOUSE.md`):** Adds ClickHouse tables (`cases`, `truth` with hold-out guard, `pipeline_runs`, `lead_decisions`), strict regex/allowlist identifier validation (`forensics/store/config.py`), fast named queries (`hillclimb`, `by_family`, `fooled_by`, `units_per_conviction`, `gate_blocks`, `compare`), and optional ClickHouse aggregation backend (`forensics/store/scan_backend.py`).

### 2.4 Metered Cortea Client & Document Loop (`pbc_ai/cortea_client.py`, `pbc_ai/gemini_verifier.py`, `pbc_ai/practice_loop.py`, `pbc_ai/config.py`)

- **`CorteaClient` (`pbc_ai/cortea_client.py`):**
  - Enforces a 60 req/min sliding window + max-4 semaphore rate limit, deterministic `Idempotency-Key` headers, and automatic single-entry PBC requests (`default_chunk_size=1`) to avoid `422 too_broad` (>50 docs) errors.
  - Persists every response and downloaded document under `raw_data/pbc_cache/{dataset}/` using atomic writes and path-traversal confinement (`_resolve_within`). Cached entries return at 0 upstream units.
  - Enforces safety locks (`ALLOW_MAIN_CASE_PBC`, `ALLOW_SUBMIT_ACCUSATION`, plus explicit `confirm_live` / `confirm_submit` flags) so `final` cannot be spent accidentally.
- **`GeminiEvidenceVerifier` (`pbc_ai/gemini_verifier.py`) & `PracticeGeminiInvestigator` (`pbc_ai/practice_loop.py`):**
  - Calls Google Gemini (`google-genai`) with structured JSON schemas, passing extracted text for HTML/CSV/PDF plus raw PDF/image binary parts where applicable, stripping CSS boilerplate, and wrapping calls with exponential backoff and fallback on `429`/`503` (`gemini-4-neon` → `gemini-4-hydrogen` → `gemini-3.8-flash` → deterministic local fallback, configured in `pbc_ai/config.py`).
  - Logs calls to `raw_data/pbc_cache/practice/genai_audit.jsonl` (stripping binary bytes) and enforces Practice caps (`<= 150` PBC requests, `<= 400` Gemini calls, stop accusing at `>= 3` wrong accusations).

### 2.5 Accusation Gate (`pbc_ai/accusation_gate.py`)

Deterministic post-Gemini safety filter that runs before any accusation can be filed:
1. **Active transactional actor check (`no_active_actor`):** Verifies the proposed person appears in `company/staff-directory.csv` and in at least one cited PBC document in an active role (requester, approver, receiver, change-history actor, override actor, email author, claimant, or beneficiary account holder) — never passive shareholding or surname overlap alone.
2. **`POL-EXP` daily allowance check (`pol_exp_allowance`):** Blocks expense structuring accusations when cited claims match manager-approved daily travel allowances without falsified receipts or bank diversion.
3. **Date-aware disclosure check (`prior_disclosure`):** Blocks accusations covered by `disclosures/all.csv` filed on or before the transaction date.
4. **No routine clerk blame reassignment (`routine_clerk_cleared`):** Prevents reassigning blame to unrelated non-clerk actors when a routine AP/GL/AR clerk is cleared.

### 2.6 Offline Replay & Scorecard (`pbc_ai/replay_eval.py`, `forensics/scorecard.py`)

- `pbc_ai/replay_eval.py` replays cached Practice leads (`raw_data/pbc_cache/practice/`) at 0 HTTP requests and 0 PBC units, scoring old vs gated decisions against labeled Practice outcomes (`1` confirmed true culprit, `3` known false positives blocked).
- `forensics/scorecard.py` provides scorecard formatting and persistence utilities under `raw_data/scorecard.json`.

### 2.7 Synthetic Case Gym & Generators (`forensics/gym/`)

- **`LocalCorteaAPI` (`forensics/gym/local_api.py`):** In-process `httpx.MockTransport` implementing Cortea OpenAPI metering (`transaction_units`, `question_documents`), idempotency replay, 50-doc ceiling, and ground-truth accusation scoring.
- **Four generators:**
  - `forensics/gym/generate_case.py`: Standalone synthetic company builder (12 fraud families, 9 innocent look-alikes, `--scale 1|10`).
  - `forensics/gym/generators/patterns/`: Bottom-up 9-process accounting simulator (15 fraud families, 13 look-alikes, optional `--use-gemini` prose, standalone).
  - `forensics/gym/generators/inject/`: Neutralizes original Practice anomalies, renames entities, shifts dates, and injects fresh culprit/look-alike schemes (requires `raw_data/practice/`).
  - `forensics/gym/generators/adversary/`: Adversarial balance-paired scenario generator for precision/recall calibration (requires `raw_data/practice/` schema).
- **Eval runner (`forensics/gym/run_eval.py`):** Evaluates `forensics.run_scan` + `pbc_ai.practice_loop` on tuning seeds (`101`–`105`) and blind hold-out seeds (`901`–`905`). Also enforces an anti-artifact AUC check in `forensics/gym/tests/test_no_artifacts.py`.

### 2.8 Workbench API and clients

`backend/main.py` exposes the routes in section 4 of the [wire contract](./CONTRACT.md). Pydantic schemas constrain inputs. The security and request-limit modules handle path validation, redaction and body size limits.

| Action | Backend modules | Workbench behavior |
|---|---|---|
| Triage a scheme | `leads.py`, `ledger.py` | React’s SchemeQueue and CaseStage show the case and its journal entries. |
| Request or inspect evidence | `cortea.py`, `pbc.py`, `held.py`, `docview.py` | DocumentViewer displays text, structured tables and PDF pages rasterized server-side with pypdfium2. |
| Read an exhibit | `reading.py`, `reading_store.py` | ReadingPanel presents quotes and nine checks. Workbench readings use Neon with Hydrogen fallback. The CLI investigators also support 3.8 Flash. |
| Review and file | `accuse.py`, `pbc_ai/vonage_guard.py` | SignOffModal checks the operator passphrase and Vonage Verify v2 challenge before confirmation. |

The Swift 6 client mirrors these operations using native views and URLSession. It lays out three columns on iPad and pushes successive views on iPhone. Its Google login stores the session in Keychain. [Native client and build instructions](./ios/README.md)

## 3. Following the evidence

A duplicate-payment lead can identify a suspicious vendor while leaving the actor open. Pulling one diagnostic entry costs one Cortea unit on a cache miss. The change history can identify who altered a bank account, and correspondence can show who instructed the clerk to pay. Typed parsers in `pbc_ai/docparse/` cover 33 Cortea formats. The gate checks the proposed actor against cited evidence and tests policy exemptions and prior disclosures. A cleared lead retains its reason. [Parser inventory](./docs/DOC_TYPES.md)

## 4. Operator controls and partner integrations

The CLI driver `pbc_ai/final_run.py` separates planning, investigation, shortlist review and submission. `pbc_ai/final_recovery.py` supports reconciliation after interrupted operations. The default configuration locks metered Final pulls and submissions. In the workbench, sandbox 2FA sends the code only to server stderr.

Cortea supplies the evidence and receives filings. Google DeepMind Gemini reads documents through the GenAI SDK, with structured audit logs. ClickHouse Cloud hosts scheme mining, experiments and entry queries. Vonage Verify v2 handles SMS sign-off. Aikido Security scans the repository, complemented by local strict preflight checks for credential signatures and unsafe frontend behavior. [ClickHouse measurements](./docs/CLICKHOUSE.md)
