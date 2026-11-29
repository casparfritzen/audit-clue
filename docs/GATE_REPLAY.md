# Accusation Gate & Offline Replay (`Anron Manufacturing, Inc.`)

## What the Gate Checks (`pbc_ai/accusation_gate.py`)
1. **Active actor required (`no_active_actor`):** Candidate must appear in cited PBC documents as requester, approver, receiver, change-history actor, override actor, supplier onboarder, claimant, correspondence author, or beneficiary account holder — never passive registry ownership or surname alone.
2. **POL-EXP daily travel allowance (`pol_exp_allowance`):** Blocks expense-pattern accusations when all cited claim lines are manager-approved daily travel allowances under `POL-EXP` paid to a registered employee/household account with no falsified receipt or bank diversion.
3. **Prior disclosure (`prior_disclosure`):** Blocks accusations covered by a `disclosures/all.csv` filing dated on or before the cited posting date (ignores post-dated filings).
4. **No blind clerk transfer (`routine_clerk_cleared`):** Clearing a routine AP/GL/AR clerk in `gemini_verifier.py` clears the verdict instead of reassigning blame to `non_clerk_actors[0]`. Every block records a plain-language reason.

## Before vs After Replay (15 Cached Practice Leads, 0 PBC Requests)

| Lead | Typology | Before (No Gate) | After (With Gate) | Truth Match | Block Rule |
| --- | --- | --- | --- | --- | --- |
| lead-001 | duplicate_double_paid_invoice | accuse (Callum E. Northwood) | accuse (Callum E. Northwood) | match_correct | - |
| lead-002..004 | sod_self_approval | cleared (3) | cleared (3) | unlabeled | - |
| lead-005 | expense_threshold_structuring | accuse (Leslie K. Dunman) | cleared | blocked_wrong | pol_exp_allowance |
| lead-006 | expense_threshold_structuring | accuse (Kenji D. Oakley) | cleared | blocked_wrong | pol_exp_allowance |
| lead-007..014 | mixed (dup/rev/wire/split/exp/fast) | cleared (8) | cleared (8) | unlabeled | - |
| lead-015 | fast_pay_terms_violation | accuse (Omar V. Aldson) | cleared | blocked_wrong | no_active_actor |

**Totals:** Before: `1/1` correct, `3/3` wrong, `11` cleared. After: `1/1` correct kept, `3/3` known wrong blocked (`0` wrong), `14` cleared.
**Known limit:** Only 4 of 15 cached leads have ground-truth labels (`1` correct, `3` wrong); this proves the gate fixes known mistakes, not that it generalizes to unseen fraud schemes.

## How to Rerun
```bash
cd app/audit-clue
.venv/bin/python -m pbc_ai.replay_eval --compare
.venv/bin/python -m pytest pbc_ai/tests backend/test_api.py -q
```
