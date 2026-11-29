# Appeal Court (`pbc_ai/appeal.py`)

Deterministic-first second-look review for both clearances (**Prosecutor**) and gate-allowed accusations (**Defence**), gated by `ENABLE_APPEAL_COURT` (`AUDIT_CLUE_ENABLE_APPEAL_COURT`, default off) at one call site each in `pbc_ai/practice_loop.py` and `pbc_ai/final_run.py`. Zero company names, IDs, entries, or policy text are hardcoded.

## Prosecutor Pass (Tests Clearances Against Held Facts)
Classifies each stated clearing reason and runs concrete checks over held PBC documents, `pbc_ai.docparse` typed facts, free records (`delegations/all.csv`, `authority_matrix`, `disclosures/all.csv`, case policies), `forensics.person_screen`, and all ledger entries of the lead:
- **Delegation & override:** Verifies valid date window, scope (`period-end close` does not cover external wire/payment disbursements), delegator approval limit across *every* entry of the lead, and flags approval overrides recorded in another employee's name.
- **Payee vs staff records:** Cross-checks beneficiary accounts and `payee_setup` addresses against held `personnel_file` and payroll `bank_change_history` (including former accounts); requests one payroll entry if an unlisted manual wire lacks a registry extract and budget allows.
- **Disclosure:** Checks `Filed on <= earliest posting` and whether the disclosed employee took an active role.
- **Policy allowance:** Checks policy rules against receipt mismatches, self-approval, bank diversion, and cancelled-trip notes.
- **Clerk followed instructions:** Identifies an active non-clerk instructor/changer with a concrete incriminating fact behind a cleared clerk.
- **Contract clause & missing docs:** Verifies contract term dates/amounts/advance-billing clauses; requests at most 1 linked entry when core decisive doc types or an uncovered entry on the lead were not pulled.
- **Free-text model check (optional):** Runs `gemini-4-neon` (with fallback chain) only on substantive prose after deterministic checks; claims are rejected unless the quote appears verbatim in a held doc and maps to an active employee.

Outcomes: `upheld`, `overturned` (re-checked by `evaluate_accusation_gate` and Defence — the gate still decides), or `needs_one_more_document` (at most 1 extra unit per lead).

## Defence Pass (Tests Gate-Allowed Accusations)
Tries to break an allowed accusation without ever creating a new one (`upheld` or `downgraded`):
- Timely prior disclosure (including related employee disclosure with verified stores receipt).
- Valid written delegation covering date, scope, and amount.
- Compliant policy travel allowance, bona fide void/reversal, or signed in-term contract clause.
- Routine clerk who only followed written instructions.
- Historical pre-period supplier onboarding only (zero in-period action).
- Routine correspondence author only, where goods shipped on time or incentive statement shows missed target (`$0` bonus).

## Telemetry Recorded Per Lead
Every cleared and accused lead stores `appeal_result` (`original_decision`, `final_decision`, `appeal_side`, `appeal_outcome`, `clearing_reason_kind`, `checks`, `written_reason`, `units_spent`) alongside `appeal_outcome`, `appeal_checks`, and `appeal_units_spent`.
