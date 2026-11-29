# Audit Clue: Forensic AI Audit Workbench

Audit Clue traces suspicious general-ledger entries back to the person who acted, the verbatim document exhibit that proves it, and the company policy that could clear them. ClickHouse Cloud ran three forensic aggregations on **1.08 million ledger rows in 3.16 seconds**, and our Gemini 4 investigator workflow found **59 of 60 culprits with zero wrong accusations** across three blind companies.

<p>
  <a href="https://bbh26-warroom-540563312067.europe-west1.run.app/workbench/">
    <img src="https://img.shields.io/badge/LAUNCH_LIVE_AUDIT_CLUE_WORKBENCH_%E2%86%92-16a34a?style=for-the-badge" alt="Launch Live Audit Clue Workbench" height="44" />
  </a>
  &nbsp;
  <a href="https://bbh26-warroom-540563312067.europe-west1.run.app/jury">
    <img src="https://img.shields.io/badge/LIVE_JURY_WALKTHROUGH-111827?style=for-the-badge" alt="Live Jury Walkthrough" height="44" />
  </a>
  &nbsp;
  <a href="https://www.loom.com/share/7f5b6dd6965746d2adcdca1ccaa76050">
    <img src="https://img.shields.io/badge/2--MIN_VIDEO_DEMO_(LOOM)-4f46e5?style=for-the-badge" alt="2-Min Video Demo (Loom)" height="44" />
  </a>
</p>

**[Live App (/workbench)](https://bbh26-warroom-540563312067.europe-west1.run.app/workbench/)** · **[Live Jury Walkthrough](https://bbh26-warroom-540563312067.europe-west1.run.app/jury)** · **[2-Minute Video Demo (Loom)](https://www.loom.com/share/7f5b6dd6965746d2adcdca1ccaa76050)** · **[System Architecture](Design.md)** · **[Wire Contract](CONTRACT.md)** · **[Security Report](docs/SECURITY.md)**

![5 partner technologies](https://img.shields.io/badge/partners-5-24384b)
![279 regression tests passed](https://img.shields.io/badge/regression_tests-279_passed-23684d)
[![Aikido scan on Nov 29: 0 open dependency CVEs](https://img.shields.io/badge/dependency_CVEs-0_reported-23684d)](docs/SECURITY.md)
![Web Workbench and Native SwiftUI](https://img.shields.io/badge/clients-React_Web_%2B_SwiftUI-365d83)

---

## Audit Clue Web Workbench (React 19 + TypeScript + FastAPI)

Investigators work through a single deterministic-to-multimodal flow in the **Web Workbench** ([`frontend/`](frontend/package.json), backed by [`backend/main.py`](backend/main.py)). Every lead stays bound to its underlying ledger rows, cached exhibits, verbatim quotes, and nine server-side exoneration checks before any claim can be signed off:

1. **[`SchemeQueue`](frontend/src/components/SchemeQueue.tsx)** ranks forensic leads mined from ledger anomalies and free corporate records (zero metered document units spent).
2. **[`CaseHeader`](frontend/src/components/CaseHeader.tsx)** & **[`EntriesTable`](frontend/src/components/EntriesTable.tsx)** expose entry-level drilldowns, counterparty trails, and free delegation/policy context.
3. **[`DocumentViewer`](frontend/src/components/DocumentViewer.tsx)** renders held Cortea exhibits safely (escaped text, structured HTML/CSV tables via [`backend/docview.py`](backend/docview.py), and server-rendered PDF/image pages via `pypdfium2`).
4. **[`ReadingPanel`](frontend/src/components/ReadingPanel.tsx)** pairs Gemini 4 multimodal extraction with the **9 deterministic exoneration checks** and quote-integrity verification ([`backend/reading.py`](backend/reading.py)), surfacing exactly which checks passed, which require more proof, and whether a quote failed verbatim verification.
5. **[`DraftComposer`](frontend/src/components/DraftComposer.tsx)** builds an evidence-grounded claim narrative from verified quotes, entry numbers, and document IDs.
6. **[`SignOffTray`](frontend/src/components/SignOffTray.tsx)** queues claims that cleared the proof threshold for operator review.
7. **[`SignOffModal`](frontend/src/components/SignOffModal.tsx)** executes the **3-step human-in-the-loop sign-off**: operator passphrase verification, **Vonage Verify v2 live SMS 2FA** OTP confirmation ([`backend/accuse.py`](backend/accuse.py)), and audited Cortea filing receipts.

Try the interactive fixture-backed Web Workbench locally in one command (zero credentials required):

```bash
(cd frontend && pnpm install --frozen-lockfile && VITE_MOCK=1 pnpm run dev)
```

Or explore the hosted walkthrough directly at **[bbh26-warroom-540563312067.europe-west1.run.app/jury](https://bbh26-warroom-540563312067.europe-west1.run.app/jury)**.

---

## System Architecture

```mermaid
flowchart TB
    subgraph S1 ["1. Ledger Scale (ClickHouse Cloud + DuckDB)"]
        direction LR
        L1["1.08M Ledger Rows & Free Corporate Records"]
        L2["Deterministic Forensic Detectors & Scheme Miner"]
        L1 --> L2
    end

    subgraph S2 ["2. Multimodal Evidence & Verification (Google Gemini 4)"]
        direction LR
        E1["Cortea Metered PBC Pull (1 Entry / Request)"]
        E2["Gemini 4 Neon & Hydrogen Multimodal Reader"]
        E3{"9-Check Exoneration & Quote-Integrity Gate"}
        E1 --> E2 --> E3
    end

    subgraph S3 ["3. Human-in-the-Loop Governance"]
        direction TB
        H1["Web Workbench v7 & Native SwiftUI Review"]
        H2["Vonage Verify v2 Live SMS 2FA Sign-Off"]
        H3["Audited Filing Receipt & Exoneration Log"]
        H4["Record Exoneration & Hold (0 Wrong Filings)"]
        H1 --> H2 --> H3
    end

    L2 --> E1
    E3 -->|"Cleared / Insufficient Proof"| H4
    E3 -->|"Proven Act + Benefit"| H1

    classDef stage1 fill:#e8f0fe,stroke:#3b82f6,stroke-width:1.5px,color:#0f172a
    classDef stage2 fill:#f3e8ff,stroke:#7c3aed,stroke-width:1.5px,color:#0f172a
    classDef gate fill:#fef3c7,stroke:#d97706,stroke-width:1.8px,color:#0f172a
    classDef signoff fill:#dcfce7,stroke:#16a34a,stroke-width:1.5px,color:#0f172a
    classDef hold fill:#f1f5f9,stroke:#64748b,stroke-width:1.5px,color:#0f172a

    class L1,L2 stage1
    class E1,E2 stage2
    class E3 gate
    class H1,H2,H3 signoff
    class H4 hold
```

The scanner ranks leads using the ledger and free corporate records first, spending metered Cortea document units only when an exhibit can resolve an open forensic question. Repeat reads reuse the SHA-256 disk cache so model retries cost zero PBC units. See [Auditor agent method](Design.md#auditor-agent-method).

---

## Google Gemini 4 Architecture

Audit Clue uses the `google-genai` SDK as a precision multimodal evidence reader bounded by deterministic accounting rules, never as an unconstrained accusation generator.

### Explicit Model Routing & `503` Resilience

All model identifiers, call caps, retry policies, and HTTP timeouts live in one centralized config module ([`pbc_ai/config.py`](pbc_ai/config.py)):

| Pipeline Stage | Model Routing | Reliability & Fallback Behavior | Implementation |
|---|---|---|---|
| **Workbench Multimodal Reader** | `gemini-4-neon` (primary) -> `gemini-4-hydrogen` (fallback) | Reads `<style>`-stripped HTML/CSV exhibits plus raw PDF and JPEG bytes. Decoupled from Cortea pulls via SHA-256 disk caching; transient `429`/`503` spikes retry with exponential backoff (`GEMINI_BACKOFF_BASE_SECONDS` to `GEMINI_BACKOFF_MAX_SECONDS`) before surfacing an explicit `503` (never silently fabricates a verdict). | [`backend/reading.py`](backend/reading.py), [`evals/reading_eval.py`](evals/reading_eval.py) |
| **Practice & Final CLI Investigators** | `gemini-4-neon` -> `gemini-4-hydrogen` -> `gemini-3.8-flash` (plus configurable `GEMINI_FALLBACK_MODEL`, e.g. `gemini-2.5-flash`, for `503` overload spikes) | Bounded HTTP timeouts, exponential backoff on `503`, hard per-run call budgets (`PRACTICE_MAX_GEMINI_CALLS`, `FINAL_MAX_GEMINI_CALLS`), and deterministic fallback gating. | [`pbc_ai/config.py`](pbc_ai/config.py), [`pbc_ai/gemini_verifier.py`](pbc_ai/gemini_verifier.py), [`pbc_ai/practice_loop.py`](pbc_ai/practice_loop.py) |
| **Dual-Judge Auditor Jury** | Independent `gemini-4-neon` + `gemini-4-carbon` verdicts | Both judges must return `PROVEN` for the exact same employee, act, and act/benefit document IDs; challenger doubt holds the claim. | [`Design.md`](Design.md#auditor-agent-method) |

### Zero-Hallucination Guardrails

1. **Deterministic Ledger & Policy Pre-Filtering:** Free corporate records, authority matrices, delegation tables, and 33 typed Cortea document parsers ([`forensics/detectors.py`](forensics/detectors.py), [`pbc_ai/docparse/registry.py`](pbc_ai/docparse/registry.py)) eliminate policy-covered exceptions (such as daily travel allowances or routine clerk approvals) before Gemini is called.
2. **Verbatim Quote-Integrity Verification & 9-Check Exoneration Gate:** Every structured Gemini quote is matched verbatim against the underlying exhibit text and evaluated alongside nine deterministic server checks ([`backend/reading.py`](backend/reading.py), [`pbc_ai/accusation_gate.py`](pbc_ai/accusation_gate.py)). Missing quotes, unresolved staff IDs, or active delegations automatically hold the lead.
3. **Structured `genai` Audit Logging:** Every model call writes structured JSONL audit records capturing requested vs. actual model, prompt version, latency, token/quote counts, and verdict status while stripping inline binary/media bytes ([`pbc_ai/gemini_verifier.py`](pbc_ai/gemini_verifier.py)).

---

## Measured Results

| Benchmark / Check | Verified Metric | Context & Reference |
|---|---|---|
| **Cold Practice Verifier** | **6/6 culprits**, **0/8 false positives** | Fresh model verdicts on held Practice exhibits against known look-alike traps (compared to 8 wrong filings accumulated during the initial unguarded baseline). |
| **Blind Rehearsals (3 Unseen 1M-Row-Class Companies)** | **59/60 culprits**, **0 wrong accusations** | Investigator-led method across 3 unseen blind companies using 104 metered document units. [Per-company breakdown](Design.md#blind-rehearsal-results) |
| **Synthetic Gym Safety Gate (9 Tuning Cases)** | **35/78 culprits**, **0 wrong accusations** | Strict precision gate held 43 insufficiently proven leads across 9 synthetic cases (385 units). [Gym contract](docs/GYM_CONTRACT.md) |
| **ClickHouse Cloud (`Scale10` Ledger)** | **3.16 s** across **1.08M rows** | Combined runtime across duplicate-payment, post-termination payroll, and approval-limit SQL aggregations. [Query timings](docs/CLICKHOUSE.md) |
| **Automated Test Suite** | **279 passed**, **1 skipped** | Full regression suite over organizer Practice fixtures (live ClickHouse smoke test skipped offline). [Test commands](#quick-start-clean-clone) |
| **Aikido Security & Local Preflight** | **0 open dependency CVEs**, **0 exposed secrets** | Verified Nov 29 public repository scan plus strict source/bundle preflight. [Security report](docs/SECURITY.md) |

---

## Five Partner Integrations

| Partner | Role in Audit Clue | Verified Implementation |
|---|---|---|
| **Google DeepMind (Gemini 4)** | `gemini-4-neon`, `gemini-4-hydrogen`, `gemini-4-carbon`, and `gemini-3.8-flash` multimodal exhibit reading, quote extraction, `503` backoff/fallback, and structured `genai` audit logging. | [`pbc_ai/config.py`](pbc_ai/config.py) · [`backend/reading.py`](backend/reading.py) · [`pbc_ai/gemini_verifier.py`](pbc_ai/gemini_verifier.py) |
| **Cortea** | General ledger source, metered 1-entry-per-request PBC document bundles with SHA-256 caching, idempotency keys, and audited filing receipts. | [`pbc_ai/cortea_client.py`](pbc_ai/cortea_client.py) · [`pbc_ai/docparse/registry.py`](pbc_ai/docparse/registry.py) |
| **ClickHouse Cloud** | High-speed SQL ledger aggregations (`1.08M` rows in `3.16 s`), Stage A scheme mining, entry drilldowns, and experiment tracking. | [`forensics/store/scan_backend.py`](forensics/store/scan_backend.py) · [`evals/scheme_miner.py`](evals/scheme_miner.py) · [`backend/ledger.py`](backend/ledger.py) |
| **Vonage Verify v2** | Live SMS 2FA operator challenge gating every final accusation sign-off (with local server-stderr sandbox OTP for offline testing). | [`pbc_ai/vonage_guard.py`](pbc_ai/vonage_guard.py) · [`backend/accuse.py`](backend/accuse.py) |
| **Aikido Security** | Automated repository dependency/code scanning (`0` open dependency CVEs) paired with our strict local secret, SVG/HTML rendering, and bundle preflight. | [`docs/SECURITY.md`](docs/SECURITY.md) · [`evals/security_preflight.py`](evals/security_preflight.py) · [`backend/docview.py`](backend/docview.py) |

---

## Native iOS & iPadOS Companion (SwiftUI)

Alongside the primary React Web Workbench, Audit Clue ships a native SwiftUI client sharing the exact same FastAPI wire contract ([`CONTRACT.md`](CONTRACT.md)) for mobile executive sign-off and exhibit review:

| Follow the Transaction on iPad | Verify the 9 Checks on iPhone |
|:---|:---|
| <img src="ios/screenshots/ipad-mock-02-three-column-change-history.png" alt="Scheme queue, selected duplicate payment and supplier account change history on iPad" width="760"> | <img src="ios/screenshots/iphone-mock-03-reading-nine-checks.png" alt="iPhone reading panel showing nine deterministic checks and missing quote warning" width="215"> |
| The ledger shows the payment clerk; the change history exhibit reveals the manager who modified supplier bank details. | Reviewers see which checks passed, which need supporting proof, and any quote that failed verbatim verification. |

Both captures use native simulators with Practice fixtures. See [`ios/README.md`](ios/README.md) for the full simulator gallery and Xcode build steps.

---

## Repository Map

```text
frontend/    React 19 + TypeScript + Tailwind Web Workbench (primary UI)
backend/     FastAPI routes for leads, ledger drilldowns, docview, Gemini readings & 2FA sign-off
pbc_ai/      Centralized Gemini routing, Cortea client/cache, 33 doc parsers, accusation gates & CLI drivers
forensics/   Deterministic ledger detectors, ClickHouse store backends & standalone synthetic gym generators
evals/       ClickHouse benchmarks, multimodal reading evals, scheme miner & strict security preflight
ios/         Native SwiftUI iPad/iPhone companion app, fixtures & simulator captures
docs/        Architecture notes, ClickHouse timings, doc formats, gym contract & Aikido security report
```

---

## Quick Start (Clean Clone)

Requires **Python 3.12** and **Node.js 20+ with `pnpm`**.

```bash
git clone https://github.com/casparfritzen/audit-clue.git
cd audit-clue

# 1. Python environment
python3.12 -m venv .venv
.venv/bin/python -m pip install --upgrade pip
.venv/bin/pip install -r requirements-dev.txt

# 2. Frontend dependencies & production build
(cd frontend && pnpm install --frozen-lockfile && pnpm run build)

# 3. Generate a standalone synthetic Practice dataset (zero private data required)
PYTHONPATH=. .venv/bin/python -m forensics.gym.generate_case --seed 101 --out raw_data/practice --scale 1
PYTHONPATH=. .venv/bin/python -m forensics.run_scan --dataset practice

# 4. Run the FastAPI backend + React Web Workbench
PYTHONPATH=. .venv/bin/uvicorn backend.main:app --host 127.0.0.1 --port 8000
# In a second terminal:
(cd frontend && pnpm run dev)
```

For an instant fixture-backed demo without starting the backend, run `(cd frontend && VITE_MOCK=1 pnpm run dev)`.

### Verification & Security Pre-Flight

```bash
# Fixture-independent API smoke tests (works on any clean clone with synthetic data)
PYTHONPATH=. .venv/bin/python -m pytest backend/test_api.py -q -k 'health_shape or deleted_endpoints or invalid_dataset or body_limit'

# Strict secret-leak, unsafe rendering & production-bundle preflight
.venv/bin/python evals/security_preflight.py --strict-v2 --check-dist

# Full 279-test regression suite (requires official organizer Practice dataset in raw_data/practice/)
PYTHONPATH=. .venv/bin/python -m pytest forensics pbc_ai/tests backend/test_api.py -q
```

---

<details>
<summary><strong>Advanced CLI Pipelines, Datasets &amp; ClickHouse Cloud Commands</strong></summary>

### Datasets (Organizer Download or Standalone Synthetic)

Private organizer datasets (`raw_data/practice/`, `raw_data/final/`) and cached PBC files (`raw_data/pbc_cache/`) are excluded from the public repository.

- **Official Organizer Datasets:** Download `ledger.csv.gz` and `records/` from `https://audit-clue.exe.xyz/datasets` into `raw_data/practice/` (or `raw_data/final/`).
- **Standalone Synthetic Generators (zero private files required):**
  - `PYTHONPATH=. .venv/bin/python -m forensics.gym.generate_case --seed 101 --out raw_data/practice --scale 1` (~39k rows at `--scale 1`; ~300k at `--scale 10`)
  - `PYTHONPATH=. .venv/bin/python -m forensics.gym.generators.patterns.generate --seed 101 --out raw_data/sample_patterns --scale 1` (15 fraud families, 13 look-alikes)
- **Practice-Backed Generators (require `raw_data/practice/`):** `forensics.gym.generators.inject.generate` and `forensics.gym.generators.adversary.generate`.

### Practice Document Loop, Replay & Synthetic Gym

```bash
# Pull uncached Practice documents and read with Gemini without filing accusations
PYTHONPATH=. .venv/bin/python -m pbc_ai.practice_loop --max-leads 3 --dry-run

# Offline before/after accusation gate replay on cached Practice leads (0 HTTP calls, 0 units)
PYTHONPATH=. .venv/bin/python -m pbc_ai.replay_eval --compare

# End-to-end synthetic gym evaluation against LocalCorteaAPI (hold-out seeds 901-905 protected)
PYTHONPATH=. .venv/bin/python -m forensics.gym.run_eval --seeds 101,102,103 --pipeline practice_loop
```

### ClickHouse Cloud Ingest & Scheme Mining

With `CLICKHOUSE_HOST`, `CLICKHOUSE_USER`, and `CLICKHOUSE_PASSWORD` set in `.env`:

```bash
PYTHONPATH=. .venv/bin/python evals/clickhouse_ingest.py --dataset practice
PYTHONPATH=. .venv/bin/python -m forensics.store.schema
PYTHONPATH=. .venv/bin/python evals/scheme_miner.py --dataset practice
PYTHONPATH=. .venv/bin/python evals/stage_a_bench.py --datasets practice
PYTHONPATH=. .venv/bin/python -m forensics.store.queries hillclimb
```

### Additional Technical Documentation

- [System Architecture & Blind Results](Design.md)
- [33 Typed Cortea Document Formats](docs/DOC_TYPES.md)
- [ClickHouse Cloud Benchmarks](docs/CLICKHOUSE.md)
- [Optional Appeal Court Rules](docs/APPEAL.md) and [Per-Person Authority Screen](docs/PERSON_SCREEN.md)
- [Final Recovery & Driver](pbc_ai/final_run.py) · [Recovery Tool](pbc_ai/final_recovery.py)

</details>

<details>
<summary><strong>Environment Variables Reference (Live Services &amp; Safety Locks)</strong></summary>

Set live-service values in a gitignored local `.env` or process environment (never commit `.env`):

| Variable | Purpose | Required For | Default |
|---|---|---|---|
| `CORTEA_API_TOKEN` | Bearer token for `https://audit-clue.exe.xyz` | Live PBC pulls & accusations | empty |
| `GEMINI_API_KEY` | Google AI / Tier 3 API key for `google-genai` | Live Gemini document reading | empty |
| `CLICKHOUSE_HOST` | ClickHouse Cloud (or Docker) hostname | ClickHouse SQL | empty |
| `CLICKHOUSE_PORT` | ClickHouse HTTP(S) port | ClickHouse connection | `8443` |
| `CLICKHOUSE_USER` | ClickHouse username | ClickHouse connection | `default` |
| `CLICKHOUSE_PASSWORD` | ClickHouse password | ClickHouse connection | empty |
| `CLICKHOUSE_DATABASE` | Target ClickHouse database name | ClickHouse ingest & queries | `audit_clue` |
| `CLICKHOUSE_SECURE` | Set `false` for local HTTP `:8123` | Local Docker ClickHouse | `true` |
| `VONAGE_API_KEY` | Vonage Verify v2 API key | Live SMS OTP on sign-off | empty (sandbox OTP) |
| `VONAGE_API_SECRET` | Vonage Verify v2 API secret | Live SMS OTP on sign-off | empty (sandbox OTP) |
| `VONAGE_BRAND_NAME` | SMS sender label in Verify v2 payload | Live Vonage SMS | `AuditClue` |
| `VONAGE_TO_NUMBER` | Default recipient phone number | Live Vonage SMS | empty |
| `ALLOW_MAIN_CASE_PBC` | Safety lock enabling live Final PBC calls | Final dataset PBC requests | `false` |
| `ALLOW_SUBMIT_ACCUSATION` | Safety lock enabling live Final accusations | Final dataset accusations | `false` |
| `PRACTICE_MAX_PBC_REQUESTS`, `PRACTICE_MAX_GEMINI_CALLS` | Practice investigator budgets | Practice loop | 150 pulls, 400 calls max |
| `OPERATOR_PASSPHRASE` | First factor checked by the backend | Workbench sign-off (including sandbox) | empty (sign-off refused) |
| `READING_LIVE_GEMINI` | Permit live workbench Gemini calls | New model readings | `true` |
| `AUDIT_CLUE_ENABLE_API_DOCS` | Serve interactive FastAPI `/api/docs` | Local API exploration | `false` |
| `AUDIT_CLUE_ENV_PATH`, `GEMINI_API_KEY_FILE` | Alternate dotenv or key file path | Optional local config | empty |
| `AUDIT_CLUE_PRACTICE_DIR`, `AUDIT_CLUE_PBC_CACHE_DIR` | Override data and document cache locations | Worktrees | empty |
| `AUDIT_CLUE_DOCPARSE_ACTORS` | Use typed document facts for actor checks | Optional gate config | unset |
| `AUDIT_CLUE_STAGE_A`, `AUDIT_CLUE_STAGE_A_TIMEOUT_SECONDS` | Enable and bound ClickHouse Stage A scan | Final driver | unset |

</details>

## Aikido Security Scan Report

Final Aikido scan on `audit-clue/main`: **0 Critical, 0 Dependency CVEs, 0 Exposed Secrets** (19 open findings total across SAST/mobile/code quality: 0 Critical, 2 High, 13 Medium, 4 Low; full details in [docs/SECURITY.md](docs/SECURITY.md)).

![Aikido Final Security Report](docs/aikido-final-security-report.png)
