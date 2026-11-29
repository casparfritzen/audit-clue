# Adversary case probes

Ranked by likely impact on recall or unnecessary document requests. Scanner and gate findings
describe current code paths. A scan can surface an entry without identifying the responsible person.

| Rank | Pipeline location | Case feature | Smallest fix |
|---|---|---|---|
| 1 | `forensics/sql_engine.py` · `get_duckdb_connection`; `forensics/detectors.py` · `_detect_revenue_cutoff_and_billing_holds` | DuckDB infers a valid MM/DD/YYYY posting-date column as text on seed 101 and the revenue detector aborts before scoring. | Supply the declared posting date format to the CSV loader. |
| 2 | `forensics/detectors.py` · `_detect_revenue_cutoff_and_billing_holds` | A short December-to-January delivery gap outside 2025 falls below the five-day fallback. | Derive the boundary from the case fiscal period, then test period membership independently of day lag. |
| 3 | `forensics/detectors.py` · `_detect_wires_delegations_and_sod` | A bank feed posts the same two-sided transfer as a manual wire, and an unlisted payee spans several authorized clerk pairs. | Search across cash account families and aggregate by payee before adding actor context. |
| 4 | `pbc_ai/accusation_gate.py` · `_check_pol_exp_travel_allowance` | Properly coded claims with valid manager approval reimburse a canceled trip. | Require independent evidence the trip occurred before clearing when itinerary or work logs conflict. |
| 5 | `forensics/detectors.py` · `_detect_fast_pay_and_disclosures`; `pbc_ai/accusation_gate.py` · `_check_prior_disclosure` | A supplier relationship was duly disclosed but the employee later confirmed a delivery that did not happen. | Clear the disclosed interest alone and preserve any independent transaction-specific allegations. |
| 6 | `forensics/detectors.py` · `_detect_improper_capitalization` | Routine maintenance is charged to a local plant-asset account whose label differs from Practice. | Resolve asset account codes from the case chart before applying the memo and vendor tests. |
| 7 | `pbc_ai/accusation_gate.py` · `extract_actor_evidence`; `pbc_ai/gemini_verifier.py` · `_verify_offline` | A clerk sends the instruction from their account under a documented manager order. | Treat sender, originator and authorizer as separate roles and require evidence of knowing participation. |
| 8 | `forensics/detectors.py` · `_detect_expense_claim_anomalies` | Several supported claims for nonexistent visits stay under the minimum count for the threshold band. | Evaluate a low-count queue separately, grouping by trip or project when the record contains it. |
| 9 | `forensics/detectors.py` · `_detect_wires_delegations_and_sod` | A valid delegation covers an unusual payee, which the supplier directory omits by design. | Apply the scope and an independent payee register before ranking these wires. |
| 10 | `forensics/detectors.py` · `_merge_and_score_leads`; `pbc_ai/practice_loop.py` · `_pick_initial_entries` | The top two associated entries can repeat one actor or show only the clerical leg of a case. | Keep one example for each distinct actor or evidence role in the diagnostic list. |
