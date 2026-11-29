# Per-Person Authority Screen (`forensics/person_screen.py`)

Zero-model, zero-PBC deterministic screen that builds one row per person in the staff directory or ledger (`Preparer`/`Approver`) and asks: *which of this person's own actions does their authority NOT cover?*

## Measures & Resolution
Discovers free records via `records/index.csv` with case-/punctuation-insensitive header matching; skips missing inputs with a recorded reason instead of crashing.
1. **Self-approvals:** `Preparer == Approver` entries split into covered vs uncovered (outside every valid delegation date window or outside delegation scope such as external wire disbursements under `period-end close`).
2. **Over-limit & out-of-scope approvals:** Approvals above the role's `authority_matrix` limit with no covering delegation, plus `Scope=none`, narrow-scope mismatches, or cross-department expense approvals outside the reporting chain.
3. **Access-rights mismatch:** Ledger actions (`Source` + actor role) not granted by `access_rights`. Mapping is derived dynamically from the company's listed rights; off-ledger ERP edits (bank details, master data) are noted as unobserved uncertainty.
4. **Self / related-party payments & ownership:** Non-payroll payments whose payee matches an employee, active postings to disclosed related parties, disclosures filed *after* the first related posting, and `share_register` staff matches.
5. **Payroll oddities:** Payslips after a `final pay`/`severance` memo, or resumed regular monthly pay after a multi-month gap.
6. **Counterparty concentration:** Excess share of a vendor/payee handled by one actor vs peers in the same role.

Each measure stores capped `entry_numbers` plus total count, and each flagged person includes one decisive `entry_number`, `document_type`, and reason.

## Scoring & Outputs
- **Score:** `opportunity_score (1.0..2.5) * uncovered_action_score` using weights in `forensics/config.py` (no learned weights, no hardcoded names).
- **JSON & ClickHouse:** `python -m forensics.person_screen --dataset <dir> [--out person_screen.json] [--load-clickhouse --dataset-id <id>]` loads `audit_clue.person_screen` (partitioned by `dataset_id`, parameterized SQL only).
- **Loop APIs:** `as_leads(screen_result)` returns top flagged people in scanner lead dict shape (`typology: uncovered_authority`); `reopen_candidates(cleared_leads, screen_result)` returns cleared leads whose person still has unaddressed uncovered actions (e.g. cleared "by delegation" while entries fall outside delegation dates/scope).

## Benchmarks (Frozen at `3b31b1b`)
- **Practice (`107,930` lines, `0.93s`):** 13/350 flagged. Clara N. Merwell `#1` (19/78 uncovered self-approvals), Cyrus C. Halworth `#2` (18/68), Kofi D. Mercombe `#202` (`0/106` uncovered, not flagged); 3 confirmed innocents at `#122`, `#135`, `#159` (all `0.0`, outside top 30).
- **Patterns seed 101 (`105,439` lines, `0.77s`):** All 6 measures resolved `ok`; 20/342 flagged; 4/10 planted culprits in top 30 (all 4 flagged), 5/12 look-alikes in top 30 (3 flagged; `delegated_close_self_approval` scored `0.0`).
- **Blind rehearsal (`1,000,000` lines, `4.27s`):** All 6 measures resolved `ok`; 0/1,024 flagged (all entries prepared by posting clerks and approved by unlimited controllers).
- **Blind spots:** Cannot see culprits who act through others (e.g. emailing AP to alter vendor bank details, HR keeping a leaver on payroll) or stay within their approval authority; pair with transaction detectors and reconcilers.
