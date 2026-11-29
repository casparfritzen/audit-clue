# Audit Clue · Forensic AI Audit Workbench

Audit Clue traces suspicious ledger entries back to the person who acted, the document that proves it and the policy that could clear them. ClickHouse Cloud ran three checks on **1.08 million ledger rows in 3.16 seconds**, and the investigator-led method found **59 of 60 culprits with zero wrong accusations** across three blind synthetic companies.

**[Live Jury Walkthrough](https://bbh26-warroom-540563312067.europe-west1.run.app/jury)** · **[System Architecture](Design.md)** · **[iOS/iPadOS App](ios/README.md)**

![5 partner technologies](https://img.shields.io/badge/partners-5-24384b)
![279 tests passed in the recorded suite](https://img.shields.io/badge/regression_tests-279_passed-23684d)
[![Aikido scan on Nov 29: 0 open dependency CVEs](https://img.shields.io/badge/dependency_CVEs-0_reported-23684d)](docs/SECURITY.md)
![Web and native SwiftUI](https://img.shields.io/badge/clients-Web_%2B_SwiftUI-365d83)

## Who changed the bank account?

| Follow the transaction on iPad | Check the evidence on iPhone |
|:---|:---|
| <img src="ios/screenshots/ipad-mock-02-three-column-change-history.png" alt="Scheme queue, selected duplicate payment and the supplier’s account change history on iPad" width="760"> | <img src="ios/screenshots/iphone-mock-03-reading-nine-checks.png" alt="iPhone reading panel with a warning on the actor’s authority and a missing quote" width="215"> |
| The ledger identifies the payment clerk. The change history identifies the manager who edited the supplier’s bank details. | The reviewer can see which checks passed, which need evidence and which quote could not be found. |

Both captures use the native simulator with Practice fixtures. The React and SwiftUI clients share one FastAPI contract. [Simulator gallery and build instructions](ios/README.md)

## How a lead becomes a claim

```mermaid
flowchart LR
    CH["ClickHouse Cloud<br/>1.08M ledger rows"] --> D["Deterministic detectors<br/>and record reconciliation"]
    D --> C["Cortea<br/>one entry per request"]
    C --> G["Gemini 4<br/>multimodal reading"]
    G --> E["9-check<br/>exoneration gate"]
    E -->|Cleared or missing proof| H["Record reason or hold"]
    E -->|Evidence supports claim| S["Human sign-off<br/>Vonage Verify v2 SMS 2FA"]
```

The scanner ranks leads using the ledger and free corporate records. Investigators spend document units only when an exhibit can resolve a question. Repeat requests reuse the cached bundle. [Evidence protocol and proof threshold](Design.md#auditor-agent-method)

## Measured results

| Evaluation | Result | How to read it |
|---|---|---|
| Cold Practice verifier | **6/6 culprits**, **0/8** known look-alikes flagged | Fresh model verdicts on held Practice documents. The original live investigation accumulated eight wrong filings while finding all six culprits. Its first run found one culprit and filed three wrong claims. |
| Blind rehearsals, three unseen companies | **59/60**, **0 wrong** | Investigator-led method, 104 document units. The automatic pipeline found 0/60 on the same cases and 0/20 on a fourth. [Per-company scores](Design.md#blind-rehearsal-results) |
| Full synthetic gym safety gate | **35/78**, **0 wrong** | Across nine tuning cases, the gate left 43 planted culprits unproven and used 385 units. [Gym contract](docs/GYM_CONTRACT.md) |
| ClickHouse Cloud, Scale10 | **3.16 s** across **1.08M rows** | Combined time for duplicate payments, post-termination payroll and approval-limit checks. [Query timings](docs/CLICKHOUSE.md) |
| Recorded regression run | **279 passed**, **1 skipped** | The full suite used organizer Practice fixtures. The live ClickHouse smoke test was skipped. [Test commands](#test-suite--security-pre-flight) |

## Five partner integrations

| Partner | Role in the investigation | Implementation |
|---|---|---|
| Cortea | Supplies the ledger and metered document bundles. Single-entry requests use idempotency keys and retain filing receipts. | [API client and cache](pbc_ai/cortea_client.py) |
| Google DeepMind | Gemini 4 Neon and Hydrogen read exhibits, with 3.8 Flash available in the CLI. Structured GenAI logs record requested and actual models, prompt version, latency and quote count. | [Workbench reader](backend/reading.py) · [CLI investigator](pbc_ai/practice_loop.py) · [model routing](pbc_ai/config.py) |
| ClickHouse Cloud | Hosts ledger and record tables for reconciliation, candidate mining, entry drill-down and experiment tracking. | [SQL aggregations](forensics/store/scan_backend.py) · [scheme miner](evals/scheme_miner.py) · [ledger API](backend/ledger.py) |
| Vonage Verify v2 | Live SMS 2FA challenges the enrolled operator. The local sign-off sandbox emits its test code on server stderr. | [Verify client](pbc_ai/vonage_guard.py) · [sign-off route](backend/accuse.py) |
| Aikido Security | Scans the repository. The companion local preflight checks credential signatures, unsafe document rendering and production-bundle hygiene. | [Repository scan results](docs/SECURITY.md) · [local preflight](evals/security_preflight.py) · [document rendering](backend/docview.py) |

## Repository map

```text
backend/     FastAPI routes for ledger entries, exhibits, readings and sign-off
forensics/   Ledger detectors, reconcilers, ClickHouse queries and case generators
pbc_ai/      Cortea requests, Gemini readers, evidence gates and claim replay
frontend/    React and TypeScript investigation workbench
ios/         Native SwiftUI clients, simulator fixtures and screenshots
evals/       Benchmarks, grading tools and security preflight
docs/        Detector specifications, document formats and benchmark results
```

## Clean-Clone Quick Start

Clone the repository and run the remaining commands from its root.

```bash
git clone https://github.com/casparfritzen/audit-clue.git
cd audit-clue
```

### 1. Create a Python Virtual Environment

Use Python 3.12.

```bash
python3.12 -m venv .venv
.venv/bin/python -m pip install --upgrade pip
.venv/bin/pip install -r requirements.txt
```

For running tests (`pytest`), install development dependencies too:

```bash
.venv/bin/pip install -r requirements-dev.txt
```

Or with `uv`:

```bash
uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python -r requirements-dev.txt
```

### 2. Install and Build the Frontend

Requires Node.js (20+) and `pnpm`.

```bash
(cd frontend && pnpm install --frozen-lockfile && pnpm run build)
```

### 3. Open the fixture-backed workbench

```bash
(cd frontend && VITE_MOCK=1 pnpm run dev)
```

Open the local URL printed by Vite and choose **Open practice demo**. For a real local scan, generate the synthetic dataset below. Both paths work without service credentials. For live services, create a local `.env` with the variables you need. [Environment variables](#environment-variables)

---

## Getting Data (Organizer Download or Standalone Synthetic Sample)

Private organizer datasets (`raw_data/practice/`, `raw_data/final/`) and cached PBC files (`raw_data/pbc_cache/`) are excluded from the public repository export.

### Option A: Official Practice / Final Datasets

1. Download the organizer Practice dataset (or Final dataset when released) from **https://audit-clue.exe.xyz/datasets** (or via the Cortea portal after authenticating with your team token).
2. Unpack `ledger.csv.gz` and `records/` into:
   - `raw_data/practice/`
   - `raw_data/final/` (for Final evaluation)

### Option B: Standalone Synthetic Case (No Private Data Required)

On a clean clone, use the first generator to populate the Practice slot that the backend reads. Use an empty destination to preserve any existing dataset. Both generators create a full synthetic dataset (`ledger.csv.gz`, `records/`, ground-truth `truth.json`, and local PBC bundles) with **zero private organizer data**:

```bash
# Primary gym generator (~39k rows at --scale 1; ~300k at --scale 10)
PYTHONPATH=. .venv/bin/python -m forensics.gym.generate_case --seed 101 --out raw_data/practice --scale 1

# Alternative bottom-up patterns generator (15 fraud families, 13 look-alikes)
PYTHONPATH=. .venv/bin/python -m forensics.gym.generators.patterns.generate --seed 101 --out raw_data/sample_patterns --scale 1
```

**Generator data requirements (honest breakdown):**
- `forensics.gym.generate_case`: Standalone (zero private files required).
- `forensics.gym.generators.patterns.generate`: Standalone (zero private files required).
- `forensics.gym.generators.inject.generate`: Requires `raw_data/practice/` (renames and injects into the real Practice background ledger).
- `forensics.gym.generators.adversary.generate`: Requires `raw_data/practice/` schema headers (`records_dir` defaults to Practice unless `--records-dir` is supplied).

---

## How to Run

### Zero-PBC Forensic Scan

Run the deterministic ledger scanner and reconcilers on either the standalone synthetic case or `practice`:

```bash
# Scan the generated Practice slot or the official Practice download
PYTHONPATH=. .venv/bin/python -m forensics.run_scan --dataset practice
```

Output is written to `raw_data/<dataset>_leads.json`.

### Practice Document Loop & Offline Accusation Gate Replay

For organizer Practice data only. Requires `raw_data/practice/`, `CORTEA_API_TOKEN`, and `GEMINI_API_KEY` for live Practice pulls, or runs offline against existing disk caches:

```bash
# Pull uncached documents and read with Gemini, without filing accusations
PYTHONPATH=. .venv/bin/python -m pbc_ai.practice_loop --max-leads 3 --dry-run

# Offline before/after gate replay over already-cached Practice leads (0 HTTP calls, 0 units)
PYTHONPATH=. .venv/bin/python -m pbc_ai.replay_eval --compare
```

### Synthetic Evaluation Gym (End-to-End Against `LocalCorteaAPI`)

Runs `forensics.run_scan` + `pbc_ai.practice_loop` against the in-process `LocalCorteaAPI` mock transport (requires `GEMINI_API_KEY` unless cached verdicts are reused):

```bash
PYTHONPATH=. .venv/bin/python -m forensics.gym.run_eval --seeds 101,102,103 --pipeline practice_loop
```

Hold-out seeds (`901`–`905`) are blocked from per-case output unless `--final-check` is passed.

### Start Backend API & Frontend Workbench

```bash
# Terminal 1: FastAPI backend on http://127.0.0.1:8000
PYTHONPATH=. .venv/bin/uvicorn backend.main:app --host 127.0.0.1 --port 8000

# Terminal 2: React Vite frontend on http://localhost:5173 (proxies /api to :8000)
cd frontend
pnpm run dev
```

Set `AUDIT_CLUE_ENABLE_API_DOCS=true` before starting the backend to enable `http://127.0.0.1:8000/api/docs`. To explore the workbench without a backend, run `VITE_MOCK=1 pnpm run dev` from `frontend/`.

### ClickHouse Cloud Ingest, Pipeline Store & Scheme Mining

When `CLICKHOUSE_HOST`, `CLICKHOUSE_USER`, and `CLICKHOUSE_PASSWORD` are configured in `.env`:

```bash
PYTHONPATH=. .venv/bin/python evals/clickhouse_ingest.py --dataset practice
PYTHONPATH=. .venv/bin/python -m forensics.store.schema
PYTHONPATH=. .venv/bin/python evals/scheme_miner.py --dataset practice
PYTHONPATH=. .venv/bin/python evals/stage_a_bench.py --datasets practice
PYTHONPATH=. .venv/bin/python -m forensics.store.queries hillclimb
```

ClickHouse Cloud is the data layer for ledger reconciliation, Stage A scheme mining, entry drill-down and experiment tracking. The standalone synthetic scanner and local ledger drill-down can run without cloud credentials.

### Test Suite & Security Pre-Flight

With a generated Practice dataset, run the scanner and the fixture-independent API smoke tests:

```bash
PYTHONPATH=. .venv/bin/python -m pytest backend/test_api.py -q -k 'health_shape or deleted_endpoints or invalid_dataset or body_limit'
```

The full regression suite requires official Practice data because it asserts organizer row counts, identifiers and amounts.

```bash
PYTHONPATH=. .venv/bin/python -m pytest forensics pbc_ai/tests backend/test_api.py -q

# Secret-leak, frontend source, and production bundle checks (build frontend/dist first)
.venv/bin/python evals/security_preflight.py --strict-v2 --check-dist
```

---

## Environment Variables

Set live-service values in a gitignored local `.env` or in the process environment.

| Variable | Purpose | Required For | Default |
|---|---|---|---|
| `CORTEA_API_TOKEN` | Bearer token for `https://audit-clue.exe.xyz` | Live PBC pulls & accusations | empty |
| `GEMINI_API_KEY` | Google AI / Tier 3 API key for `google-genai` | Live Gemini document reading | empty |
| `CLICKHOUSE_HOST` | ClickHouse Cloud (or Docker) hostname | ClickHouse SQL | empty |
| `CLICKHOUSE_PORT` | ClickHouse HTTP(S) interface port | ClickHouse connection | `8443` |
| `CLICKHOUSE_USER` | ClickHouse username | ClickHouse connection | `default` |
| `CLICKHOUSE_PASSWORD` | ClickHouse password | ClickHouse connection | empty |
| `CLICKHOUSE_DATABASE` | Target ClickHouse database name | ClickHouse ingest & queries | `audit_clue` |
| `CLICKHOUSE_SECURE` | Set `false` for unencrypted local HTTP `:8123` | Local Docker ClickHouse | `true` |
| `VONAGE_API_KEY` | Vonage Verify v2 API key | Live SMS OTP on accusation sign-off | empty (sandbox OTP) |
| `VONAGE_API_SECRET` | Vonage Verify v2 API secret | Live SMS OTP on accusation sign-off | empty (sandbox OTP) |
| `VONAGE_BRAND_NAME` | SMS sender label in Verify v2 payload | Live Vonage SMS | `AuditClue` |
| `VONAGE_TO_NUMBER` | Default recipient phone number for Verify v2 | Live Vonage SMS | empty |
| `ALLOW_MAIN_CASE_PBC` | Safety lock enabling live Final PBC calls | Final dataset PBC requests | `false` |
| `ALLOW_SUBMIT_ACCUSATION` | Safety lock enabling live Final accusations | Final dataset accusations | `false` |
| `MAX_GEMINI_CALLS` | Legacy reference setting | Reference | `0` |
| `PRACTICE_MAX_PBC_REQUESTS`, `PRACTICE_MAX_GEMINI_CALLS` | Practice investigator budgets | Practice loop | 150 pulls, 400 calls maximum |
| `OPERATOR_PASSPHRASE` | First factor checked by the backend | Workbench sign-off, including sandbox | empty (sign-off refused) |
| `READING_LIVE_GEMINI` | Permit live workbench reading with a configured key | New model readings | `true` |
| `AUDIT_CLUE_ENABLE_API_DOCS` | Serve interactive FastAPI documentation | Local API exploration | `false` |
| `AUDIT_CLUE_ENV_PATH`, `GEMINI_API_KEY_FILE` | Alternate dotenv or key file | Optional local configuration | empty |
| `AUDIT_CLUE_PRACTICE_DIR`, `AUDIT_CLUE_PBC_CACHE_DIR` | Override data and document cache locations | Worktrees | empty |
| `AUDIT_CLUE_DOCPARSE_ACTORS` | Use typed document facts for actor checks | Optional gate configuration | unset |
| `AUDIT_CLUE_STAGE_A`, `AUDIT_CLUE_STAGE_A_TIMEOUT_SECONDS` | Enable and bound the ClickHouse Stage A scan | Final driver | unset |

## Google Gemini models used

| Reader | Model routing | Result |
|---|---|---|
| Workbench, `backend/reading.py` and `evals/reading_eval.py` | `gemini-4-neon`, then `gemini-4-hydrogen` | Validates structured quotes and runs nine checks. If live reading fails, the API reports that failure. |
| Practice and Final CLI investigators | `gemini-4-neon`, `gemini-4-hydrogen`, then `gemini-3.8-flash` | Retries transient failures with backoff and supports a deterministic fallback. |
| Auditor agent jury | Gemini Neon and Gemini Carbon | Independent verdicts must agree on person, act, and act and benefit document IDs. |

## From a lead to a signed claim

The FastAPI backend routes through `backend/main.py` to `leads.py`, `ledger.py`, `held.py`, `pbc.py`, `docview.py`, `reading.py` and `accuse.py`. The React 19 client uses TypeScript, Vite and Tailwind CSS. Its `SchemeQueue`, `CaseStage` and `DocumentViewer` keep the selected lead tied to the cited exhibit. `ReadingPanel` shows the evidence checks and `SignOffModal` handles confirmation. [Wire contract](CONTRACT.md)

`pbc_ai/docparse/` implements typed parsers for 33 Cortea document types. The backend exposes escaped text, tables and server-rendered PDF pages via `pypdfium2`. The CLI driver `pbc_ai/final_run.py` coordinates scanning, budgeted requests, shortlists and approved submissions. `pbc_ai/final_recovery.py` supports recovery after an interrupted operation. [Document formats](docs/DOC_TYPES.md)

The optional Appeal Court reviews clearances and allowed claims and defaults off. The per-person authority screen checks staff permissions against transactions. [Appeal rules](docs/APPEAL.md) and [authority screen](docs/PERSON_SCREEN.md)

## Auditor agent method

```text
AI auditor agent
  -> Free records + ClickHouse Cloud SQL -> ranked people
  -> Cortea evidence waves -> re-rank -> evidence checks
  -> Independent Neon + Carbon verdicts -> challenge -> operator sign-off
```

The agent reads all free records, reconciles the ledger, checks innocent explanations and full delegation coverage, then orders one entry per metered call. It re-ranks after each wave and stops when it has enough proof, the next pull cannot resolve a live question, or the budget is exhausted. The Workbench highlights verbatim quotes alongside nine deterministic checks and the claim must clear the citation gate. Both judges must say `PROVEN` for the same person and act with matching act and benefit document IDs. Doubt from the challenger puts the claim on hold. The human protocol requires the operator passphrase, Vonage SMS code, and an exact `SUBMIT <employee_id>` for each claim on the guarded CLI path. [Method and blind results](Design.md#auditor-agent-method)
