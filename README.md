# Audit Clue Workbench

Investigate suspicious ledger entries and trace each proposed claim back to the original evidence before signing off.

<img src="docs/images/workbench.webp" width="960" alt="Audit Clue Workbench in light mode, showing the schemes queue and evidence library">

<table>
  <tr>
    <th>Conclusion</th>
    <th>Highlighted quote</th>
    <th>Ledger entry</th>
  </tr>
  <tr>
    <td><a href="docs/images/conclusion.webp"><img src="docs/images/conclusion.webp" width="240" alt="A proposed conclusion with its evidence checks"></a></td>
    <td><a href="docs/images/highlighted-quote.webp"><img src="docs/images/highlighted-quote.webp" width="240" alt="The supporting sentence highlighted in the original correspondence"></a></td>
    <td><a href="docs/images/ledger-entry.webp"><img src="docs/images/ledger-entry.webp" width="240" alt="Expanded journal entry showing debit and credit lines"></a></td>
  </tr>
</table>

## Results

- **59/60** culprits proven by the auditor agent across three unseen synthetic companies.
- **0** wrong accusations in those three runs.
- **6/6** culprits found in the cold Practice replay.
- [Live jury page](https://bbh26-warroom-540563312067.europe-west1.run.app/jury) · [Workbench](https://bbh26-warroom-540563312067.europe-west1.run.app/workbench/) · [2-minute demo](https://www.loom.com/share/7f5b6dd6965746d2adcdca1ccaa76050) · [Evaluation details](Design.md#blind-rehearsal-results)

[Quick start](#clean-clone-quick-start) · [Getting data](#getting-data) · [Run and test](#how-to-run) · [Architecture](#architecture) · [Evaluation notes](#evaluation-notes)

---

## Clean-Clone Quick Start

Run every command below from the repository root. (In the private team workspace the app lives in `app/audit-clue/`; in the public repository it is the root.)

### 1. Create a Python Virtual Environment

Requires Python 3.12+.

```bash
python3 -m venv .venv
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

### 3. Configure Environment Variables

```bash
cp .env.example .env
```

Edit `.env` locally with your own credentials (never commit `.env`). See [Environment Variables](#environment-variables) below.

---

## Getting data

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
# Dry-run on top 3 Practice leads (pulls PBC docs if not cached, evaluates with Gemini, does not accuse)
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

Copy `.env.example` to `.env` and set values locally. Never commit `.env` files.

| Variable | Purpose | Required For | Default |
|---|---|---|---|
| `CORTEA_API_TOKEN` | Bearer token for `https://audit-clue.exe.xyz` | Live PBC pulls & accusations | empty |
| `GEMINI_API_KEY` | Google AI / Tier 3 API key for `google-genai` | Live Gemini document reading | empty |
| `CLICKHOUSE_HOST` | ClickHouse Cloud (or Docker) hostname | ClickHouse SQL | empty |
| `CLICKHOUSE_PORT` | ClickHouse HTTP(S) interface port | ClickHouse connection | `8443` |
| `CLICKHOUSE_USER` | ClickHouse username | ClickHouse connection | `default` |
| `CLICKHOUSE_PASSWORD` | ClickHouse password | ClickHouse connection | empty |
| `CLICKHOUSE_DATABASE` | Target ClickHouse database name | ClickHouse ingest & queries | `audit_clue` in template |
| `CLICKHOUSE_SECURE` | Set `false` for unencrypted local HTTP `:8123` | Local Docker ClickHouse | `true` |
| `VONAGE_API_KEY` | Vonage Verify v2 API key | Live SMS OTP on accusation sign-off | empty (sandbox OTP) |
| `VONAGE_API_SECRET` | Vonage Verify v2 API secret | Live SMS OTP on accusation sign-off | empty (sandbox OTP) |
| `VONAGE_BRAND_NAME` | SMS sender label in Verify v2 payload | Live Vonage SMS | `AuditClue` |
| `VONAGE_TO_NUMBER` | Default recipient phone number for Verify v2 | Live Vonage SMS | empty |
| `ALLOW_MAIN_CASE_PBC` | Safety lock enabling live Final PBC calls | Final dataset PBC requests | `false` |
| `ALLOW_SUBMIT_ACCUSATION` | Safety lock enabling live Final accusations | Final dataset accusations | `false` |
| `MAX_GEMINI_CALLS` | Legacy optional cap documented in `.env.example` | Reference | `0` |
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

## Partner technologies

All five are live in the submission stack.

| Partner | Where it runs | What it contributes |
|---|---|---|
| Cortea | `pbc_ai/cortea_client.py` | Rate-limited, idempotent single-entry document requests, cached evidence and accusation receipts. |
| Google DeepMind | `google-genai` in the readers above | Structured evidence extraction. Workbench JSONL audit records include requested and actual model, prompt version, latency and quote count. |
| ClickHouse Cloud | `forensics/store/`, `evals/scheme_miner.py`, `backend/ledger.py` | Hosts the ledger and record tables, reconciles transactions, mines candidates and serves entry drill-down. |
| Vonage Verify v2 | `backend/accuse.py`, `pbc_ai/vonage_guard.py` | Challenges the enrolled phone after the operator enters the passphrase. In sandbox mode the code is printed only on server stderr. |
| Aikido Security | Repository security scanning and `evals/security_preflight.py` | The local preflight checks credential signatures, unsafe rendering and retired UI behavior ahead of the external scan. |

[Aikido submission scan screenshot](docs/aikido-final-security-report.png)

## Native iPhone and iPad workbench

The SwiftUI client uses the same FastAPI contract as the v7 React workbench. On iPad, an investigator can keep the queue, case and exhibit in view together. On iPhone the same investigation opens as a navigation stack. Team Google sign-in gates the app. The first capture uses the local Practice backend. The second uses simulator fixtures to show document checks. [Build instructions and simulator gallery](ios/README.md)

![iPad queue alongside a selected Practice case and its ledger entries](ios/screenshots/ipad-live-01-queue-case-entries.png)

![iPhone reading panel showing the nine evidence checks on fixture documents](ios/screenshots/iphone-mock-03-reading-nine-checks.png)

## Architecture

Documents → Extraction → Evidence checks → Gemini jury → Human sign-off

Built for the Cortea track at Big Berlin Hack 2026. [Architecture diagram and design](Design.md#architecture-diagram)

The FastAPI backend routes through `backend/main.py` to `leads.py`, `ledger.py`, `held.py`, `pbc.py`, `docview.py`, `reading.py` and `accuse.py`. The React 19 client uses TypeScript, Vite and Tailwind CSS. Its `SchemeQueue`, `CaseStage` and `DocumentViewer` keep the selected lead tied to the cited exhibit. `ReadingPanel` shows the evidence checks and `SignOffModal` handles confirmation. [Wire contract](CONTRACT.md)

`pbc_ai/docparse/` implements typed parsers for 33 Cortea document types. The backend exposes escaped text, tables and server-rendered PDF pages via `pypdfium2`. The CLI driver `pbc_ai/final_run.py` coordinates scanning, budgeted requests, shortlists and approved submissions. `pbc_ai/final_recovery.py` supports recovery after an interrupted operation. [Document formats](docs/DOC_TYPES.md)

The optional Appeal Court reviews clearances and allowed claims and defaults off. The per-person authority screen checks staff permissions against transactions. [Appeal rules](docs/APPEAL.md) and [authority screen](docs/PERSON_SCREEN.md)

### Auditor agent method

The agent reads all free records, reconciles the ledger, checks innocent explanations and full delegation coverage, then orders one entry per metered call. It re-ranks after each wave and stops when it has enough proof, the next pull cannot resolve a live question, or the budget is exhausted. The Workbench highlights verbatim quotes alongside nine deterministic checks and the claim must clear the citation gate. Both judges must say `PROVEN` for the same person and act with matching act and benefit document IDs. Doubt from the challenger puts the claim on hold. The human protocol requires the operator passphrase, Vonage SMS code, and an exact `SUBMIT <employee_id>` for each claim on the guarded CLI path. [Method and blind results](Design.md#auditor-agent-method)

## Evaluation notes

| Evaluation | Outcome | Scope |
|---|---|---|
| Practice Run 1 | 1/6 culprits, 3 wrong | First live run, before the accusation gate. The completed Practice investigation eventually found 6/6 with 8 wrong accusations cumulatively. |
| Cold Practice verifier | 0/8 known look-alikes flagged | Cold replay reads held Practice documents and requests fresh model verdicts against known labels. Historical live filings remain in the cumulative total. |
| Full synthetic gym safety gate | 35/78 proven, 0 wrong, 385 units | Nine tuning cases. The gate left 43 planted culprits unproven. |
| Automatic pipeline | 0/60 on the same three unseen companies | The pipeline also scored 0/20 on a fourth blind company. |

The public export omits organizer records and held evidence. Generated data exercises the scanner locally. Live Practice grading, SMS delivery and cloud services require their respective credentials.
