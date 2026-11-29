# Audit Clue Workbench design

The React and SwiftUI workbenches share the FastAPI contract. Each claim ties a person and an act to ledger entries, held documents and exact quotes. [Wire contract](CONTRACT.md) · [Implemented architecture](docs/ARCHITECTURE.md)

## Auditor agent method

The AI auditor agent directs the investigation using the same ledger, retrieval, evidence and validation tools as the automatic pipeline.

1. **Free phase.** Read all available corporate records before spending any document units. Reconcile the ledger in ClickHouse Cloud, then rank people by the evidence for a specific act. Check innocent explanations against policies, refunds, ordinary workflow and disclosures. Review the full delegation chain, including overlapping grants, effective dates, scope and authority.
2. **Paid phase.** Request one diagnostic entry per Cortea call and retain the link from entry to each returned document ID. Request documents in bounded waves. Read the full bundle, then re-rank people and choose the next wave from unresolved questions. Stop pulling for a claim once the act and benefit are supported or an innocent explanation clears it. End the wave sequence when no next entry can resolve a specific question or the unit budget is exhausted.
3. **Evidence.** The Workbench highlights verified verbatim quotes in the held exhibits. Its reading panel exposes nine deterministic checks, and the citation gate requires grounded references to held documents and transactions. [Document formats](docs/DOC_TYPES.md) · [Accusation gate and replay](docs/GATE_REPLAY.md)
4. **Jury.** Gemini Neon and Gemini Carbon judge independently. A claim can proceed only if both return `PROVEN` for the same person and act and cite matching act and benefit document IDs. A second model challenges the proposed finding. Hold the claim on disagreement, missing proof or doubt raised by the challenger.
5. **Human gate.** The operator provides the passphrase and the SMS code delivered by Vonage Verify v2 for Workbench sign-off. Hand-verified CLI filing has a separate per-claim control. `python -m pbc_ai.final_run submit --claims-file <claims.jsonl> --drop-list <drop-list>` validates the claims and exclusions, checks live locks and standing claims, requires an interactive terminal and prompts for the exact `SUBMIT <employee_id>` for each claim. The operator protocol requires all three confirmations.

### Architecture diagram

<details>
<summary>Architecture diagram</summary>

```mermaid
flowchart LR
    Agent["AI auditor agent"] --> Free["Read all free records and reconcile in ClickHouse Cloud"]
    Free --> Rank["Check innocent explanations and delegations, then rank people"]
    Rank --> Pull["Cortea: one entry per metered call"]
    Pull --> Review["Read wave, update evidence and re-rank"]
    Review -->|"A specific question remains and budget allows"| Rank
    Review -->|"Evidence supports a claim"| Evidence["Verbatim quotes, nine checks and citation gate"]
    Review -->|"No useful pull or budget exhausted"| Hold["Hold"]
    Evidence --> Neon["Gemini Neon"]
    Evidence --> Carbon["Gemini Carbon"]
    Neon --> Match["Both PROVEN: same person, act and act/benefit document IDs"]
    Carbon --> Match
    Match --> Challenge["Independent challenge"]
    Challenge -->|"Doubt or disagreement"| Hold
    Challenge -->|"Evidence survives"| Human["Operator passphrase, Vonage SMS and typed CLI confirmation"]
```

</details>

### Blind rehearsal results

Each paired run used the same unseen synthetic company and a 45-unit budget. Counts are grader results for the investigator-led method and automatic pipeline.

| Blind case | Automatic pipeline found | Auditor method found | Auditor units | Auditor wrong |
|---|---:|---:|---:|---:|
| 4 | 0/20 | 20/20 | 43 | 0 |
| 3 | 0/20 | 20/20 | 16 | 0 |
| 2 | 0/20 | 19/20 | 45 | 0 |
| **Paired total** | **0/60** | **59/60** | **104** | **0** |

The automatic pipeline also found 0/20 on a fourth blind company. Sources are the private run notes `blind_method_case2.md`, `blind_method_case3.md`, `blind_method_case4.md` and `night_table.md`. The public export omits the private run files.

## Tools and partner integrations

All five partner integrations are live in the submission stack.

| Partner | Role |
|---|---|
| Cortea | Metered single-entry document pulls, idempotency keys, held evidence and filing receipts. |
| ClickHouse Cloud | Ledger and structured company records, SQL reconciliation, lead mining and journal-entry drill-down. `final_checks_ch.py` exposes payroll, duplicate supplier payment and delegation checks. |
| Google Gemini | Multimodal reading of held exhibits and independent Neon and Carbon verdicts. |
| Aikido Security | Repository scanning with a local strict preflight for secret signatures, unsafe rendering and the production bundle. |
| Vonage Verify v2 | SMS challenge to the enrolled operator phone. Local sandbox sends its test code only to server stderr. |

FastAPI exposes lead, ledger, held-document, PBC, document-view, reading and sign-off routes. The React Workbench and native SwiftUI iPhone and iPad clients consume them. `pbc_ai/docparse/` covers 33 Cortea formats. `backend/docview.py` uses `pypdfium2` to rasterize PDF pages server-side. `pbc_ai/final_run.py` handles planning, investigation, shortlisting and operator-approved submission. `pbc_ai/final_recovery.py` reconciles interrupted operations. [Native client](ios/README.md) · [Setup and dependencies](README.md#clean-clone-quick-start)
