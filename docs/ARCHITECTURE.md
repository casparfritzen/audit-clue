# Audit Clue — System Architecture

Audit Clue scans a company's books for free, pulls one document bundle at a time, and blocks every accusation unless a record shows the person acting.

This document describes the system as implemented on `main` and explicitly marks work that is still **in progress** or **not measured**.

---

## 1. System Flow

```mermaid
flowchart LR
  Ledger["Ledger & free records<br/>(Free · ClickHouse Cloud)"] --> Scan["Scan (free)<br/>(0 units · ClickHouse Cloud)"]
  Scan --> Schemes["Ranked schemes<br/>(Schemes, not clerks)"]
  Schemes --> Request["Request 1 bundle<br/>(Costs 1 unit · Cortea API)"]
  Request --> Read["Read bundle<br/>(Model · Exact parsers, then Gemini 4 Neon)"]
  Read --> Gate{"Gate:<br/>did this person act?"}
  Gate -->|"No / exempt"| Cleared["Cleared with<br/>written reason"]
  Gate -->|"Yes, active act"| Human["Human approves<br/>(Human · Shortlist + Vonage 2FA)"]
  Human --> Accuse["Accusation filed<br/>(Cortea API)"]
```

**Partner technologies:**
- **ClickHouse Cloud** — Stores the ledger, corporate records, synthetic gym cases, and every experiment run, and runs the whole forensic scan: each case ledger is loaded once into its own content-addressed database (`forensics/ch_engine.py`), and every detector, reconciler and person-screen query runs there.
- **Cortea API** — Metered single-entry document bundle retrieval (`1` unit per entry, permanently disk-cached) and accusation filing.
- **Google Gemini** — Multimodal document bundle reading (`google-genai`) with exponential backoff and model fallback.
- **Vonage Verify v2** — Two-factor SMS sign-off in the web workbench (`pbc_ai/vonage_guard.py`, with local sandbox OTP fallback when credentials are unset).
- **Aikido Security** — Read-only SQL validation, cache path confinement, escaped text rendering, and pre-flight secret scanning ahead of the submission security scan.

### Stage Breakdown

| Stage | What it does | Modules on `main` | Practice example (`Anron Manufacturing, Inc.`) | Known weakness |
|---|---|---|---|---|
| **Ledger & free records** | Loads the gzipped general ledger and free corporate records (staff directory, suppliers, policies, delegations, conflict disclosures) at zero unit cost. | `forensics/records_parser.py`, `forensics/sql_engine.py`, `evals/clickhouse_ingest.py` | `107,930` ledger lines (`45,165` entries) and `88` record files, including `disclosures/all.csv` (`20` rows) and `POL-EXP`. | Tolerant column and file resolution writes a data profile listing every detector it had to skip and why (for example inventory checks on a ledger with no inventory accounts). |
| **Scan (free)** | Runs 16+ fraud-pattern detectors and 6 record reconcilers over the full ledger in ClickHouse Cloud at zero unit cost (`forensics/ch_engine.py` loads each case once into `ac_case_<sha>`; Practice: detectors `2.3 s`, reconcilers `2.8 s`, person screen `1.7 s`, first load `7.4 s`). | `forensics/ch_engine.py`, `forensics/detectors.py`, `forensics/reconcilers.py`, `forensics/run_scan.py` | Auto-cleared `2,520` routine entries (`0.78 s` cold) and flagged post-termination payroll employees `700018` and `158341` at ranks #1–#2. | Rehearsal on a different company scored `0` of `20` when detectors matched Practice account names; fixed on `main` (`80` leads instead of `5`), not yet re-graded. |
| **Ranked schemes** | Groups anomalies by vendor, supplier, or sales rep instead of blaming the routine clerk who typed the posting, and moves cleared look-alikes to a separate list. | `forensics/detectors.py`, `forensics/config.py`, `pbc_ai/final_run.py` (`plan`) | Grouped `Vexford Security LLC` (`[entry withheld]`, `$31,014.83`) with clerk `Mei P. Hartson` kept out of `primary_person` (`0` clerks named primary), and cleared `Dev P. Aldridge`'s `$2.27M` disclosed supplier free. | Still produces `71` suspect leads on Practice for `6` culprits, so lead ordering controls unit spend. |
| **Request 1 bundle (`1 unit`)** | Requests documents for one diagnostic ledger entry at a time via Cortea API with an `Idempotency-Key` and permanent disk cache so cache hits cost zero units. | `pbc_ai/cortea_client.py`, `pbc_ai/final_run.py` (`investigate`) | Pulling `[entry withheld]` (`1` unit) returned `entry_change_history-33450.csv`, `entry_correspondence-33450.html`, and `account_holder-ACCT-785719231206.html`. | Batching `> 1` entry per request pollutes the cache because Cortea returns a flat document list; `final_run.py` enforces `chunk_size=1`. |
| **Read bundle (`Model`)** | Exact Python parsers extract structured facts from all 33 Cortea CSV, HTML, and text-PDF types (`pbc_ai/docparse/`, typed actor extraction is configurable); Google Gemini reads the bundle with retry and fallback to identify who acted and quote exact lines. | `pbc_ai/docparse/`, `pbc_ai/practice_loop.py`, `pbc_ai/gemini_verifier.py`, `pbc_ai/config.py`, `evals/stage_b_model_bench.py` | Quoted change history and email proving Production Dept Manager `Callum E. Northwood` (`685615`) diverted Vexford's bank account and asked `Mei P. Hartson` to pay altered invoice `IN846823`. | Gemini chain is `gemini-4-neon`, then `gemini-4-hydrogen`, then `gemini-3.8-flash`; typed `docparse` actor extraction is behind a flag; `4` of `19` Practice PDFs are image-only scans. |
| **Gate ("did this person act?")** | Runs four deterministic Python checks after Gemini: active role in cited documents, `POL-EXP` daily travel-allowance exemption, prior conflict disclosure date, and no blind blame transfer off a cleared clerk. | `pbc_ai/accusation_gate.py`, `pbc_ai/replay_eval.py` | On 15 cached Practice leads, kept `Callum E. Northwood` (`1/1` correct) and blocked all `3/3` wrong claims (`Omar V. Aldson`, `Leslie K. Dunman`, `Kenji D. Oakley`). | Relies on Cortea field labels (`Changed by`, `Requested by`, `Accepted by`) and does not yet auto-block bare approval-limit overruns when goods were genuinely delivered. |
| **Cleared with written reason** | Saves a plain-language reason citing the policy, disclosure, or missing active role whenever a reconciler or the gate clears a lead. | `forensics/reconcilers.py`, `pbc_ai/accusation_gate.py`, `pbc_ai/final_run.py` (`shortlist`) | Machine operator `Omar V. Aldson` (`50%` owner of `Quorport Consulting Inc` since 2016) was cleared because he had zero role ordering, approving, or receiving `PO-62203`. | Only `4` of `15` cached Practice leads have organizer ground-truth labels, so replay proves known traps are fixed, not every unseen scheme. |
| **Human approves (`Human`)** | Final-day CLI writes human review sheets (`SHORTLIST.md` + `approvals.json` defaulting to `approved: false`); the web workbench adds Vonage Verify v2 SMS 2FA (sandbox OTP fallback when keys are unset). | `pbc_ai/final_run.py`, `pbc_ai/vonage_guard.py`, `backend/main.py`, `frontend/src/components/SignOffModal.tsx` | `shortlist` visibly flags approval-only bystanders and ranks them below covert diversion or falsification cases for manual review. | React v7 and SwiftUI both use the sign-off contract. Sandbox mode prints the code only to server stderr. |
| **Accusation filed** | Submits only approved drafts to `POST /api/{dataset}/accuse` after re-deriving gate verdicts from saved investigation state, citing verified entry numbers and held document IDs. Final claims can be withdrawn via `DELETE`. | `pbc_ai/cortea_client.py`, `pbc_ai/final_run.py` (`submit`, `withdraw`) | Filed `Callum E. Northwood` (`685615`) on Practice citing `[entry withheld]` and its held documents (`correct: true`). | Final accusation grading stays hidden until after the event, so accuracy depends completely on gate discipline and manual review. |
| **Aikido security layer** | Enforces read-only SQL validation, cache path confinement (`_resolve_within`), 1 MiB body limits, error redaction, escaped text rendering, and pre-flight secret scanning. | `evals/security_preflight.py`, `backend/main.py`, `forensics/sql_engine.py`, `frontend/src/components/DocumentViewer.tsx` | Strips `<script>`, `<style>`, `<svg>`, and inline event handlers from cached HTML before rendering plain escaped text. | Run `python evals/security_preflight.py --strict-v2` to check the frontend source. |

---

## 2. Evaluation

The full gym safety gate proved 35 of 78 planted culprits with zero wrong accusations. The cold Practice verifier found all six known culprits and flagged zero of eight known look-alikes. The README separates these evaluations from live Practice filings and investigator-led blind rehearsals. [Results and limitations](../README.md#measured-results-and-limitations)

The three ClickHouse aggregations took 3.16 seconds in total on the 1.08M-row scale benchmark. [Benchmark breakdown](CLICKHOUSE.md)

## 3. How We Improve It Overnight

```mermaid
flowchart LR
  Gen["Generators<br/>(Planted culprits +<br/>innocent look-alikes)"] --> Builder["Builder branch<br/>(Changes 1 thing)"]
  Builder --> Judge["Judge runs test set<br/>(Recall, wrong claims, units)"]
  Judge --> Accept{"Accept rule:<br/>wrong claims<br/>do not rise?"}
  Accept -->|"Next change"| Builder
  Accept -->|"Pass"| Holdout["Hold-out<br/>(Seeds 901–905,<br/>never tuned on)"]
  Holdout --> Reality["Reality check<br/>(Real Practice<br/>graded answers)"]
```

**Agent roles used in the loop:**
- **Builders** — Change one detector, parser, or rule at a time on an isolated branch.
- **Independent verifier** — Re-derives every claimed score from scratch before merging to `main`.
- **Red-team generator** — Crafts innocent look-alike traps designed to fool detectors and the gate.
- **Realism critic** — Measures whether generated ledgers, documents, and bundles can still be told apart from real Practice evidence (`forensics/gym/realism/discriminate.py`).

---

## 4. Why It Is Safe

1. **No act, no claim** — An accusation is blocked unless a cited document shows the person actively requesting, approving, changing, emailing, or receiving.
2. **Written reason for every clear** — Every cleared look-alike records a plain-language reason tied to policy, disclosure, or missing active role.
3. **Human approves every claim** — `approvals.json` defaults every candidate to `approved: false`; the web workbench adds Vonage Verify v2 two-factor sign-off (sandbox OTP fallback locally).
4. **Unit ceiling, two locks, and a kill switch** — `pbc_ai/final_run.py` caps spending at `60` units, requires both `ALLOW_MAIN_CASE_PBC=true` and `--i-am-sure-final`, re-derives gate verdicts on submit, and halts cleanly when a `KILL_SWITCH` file exists.
5. **Zero secrets in git** — `.env*` is gitignored, error handlers redact tokens and filesystem paths, and `evals/security_preflight.py` plus Aikido scan the public repository.

---

## 5. Glossary

- **Ledger entry** — One balanced accounting event (such as `[entry withheld]`), grouping its debit and credit lines.
- **Document bundle** — The invoices, emails, change logs, and bank records returned for one ledger entry.
- **Unit** — Metered cost of requesting one entry's bundle from Cortea unless served from cache.
- **Lead** — One suspicious scheme or supplier cluster ranked by the free scan before naming anyone.
- **Look-alike** — An innocent person or supplier whose books look suspicious until records clear them.
- **Gate** — Deterministic Python rules after Gemini that block claims without an active documented role.
- **Hold-out** — Unseen synthetic cases (`seeds 901–905`) locked from tuning to test real generalization.
