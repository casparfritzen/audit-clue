# Can an auditor tell the gym from Practice?

**Yes.** Even within the same document type and file format, a shallow decision tree identified the source with 87.9% to 100% balanced accuracy. All four generators offer shortcuts. Keep overnight score improvements provisional until they survive organizer evidence.

## Held-out scores

Balanced accuracy in percent. Parentheses give the number tested **per class**. Chance is 50%. Ledger compares Practice with generated background. Planted compares culprit **and** look-alike entries with ordinary entries from the same generator. Documents and bundles compare Practice with generated evidence.

| Generator | Seed | Ledger | Planted | Documents | Bundles |
|---|---:|---:|---:|---:|---:|
| inject | 101 | 74.4 (1121) | 75.0 (8) | 95.8 (24) | 90.0 (5) |
| inject | 102 | 75.3 (1132) | 77.8 (9) | 98.2 (28) | 70.0 (5) |
| patterns | 101 | 92.1 (1107) | 67.6 (17) | 100 (50) | 88.9 (9) |
| patterns | 102 | 92.8 (1097) | 61.5 (13) | 100 (34) | 100 (7) |
| adversary | 101 | 99.9 (852) | 86.8 (19) | 98.9 (46) | 100 (10) |
| adversary | 102 | 99.7 (823) | 76.9 (13) | 97.8 (46) | 100 (10) |
| core | 101 | 96.2 (1065) | 54.3 (35) | 87.9 (70) | 100 (10) |
| core | 102 | 96.0 (1063) | 66.7 (27) | 88.6 (70) | 100 (10) |

Scale 1, offline, base `f4c2647`. Each seed gets its own fixed one-third group holdout. Documents from one entry stay together. Connected planted entries stay with their actor. Exact duplicate document bodies count once per side. Within each fold, classes have equal counts per journal (ledger and bundle) or type plus extension (documents). Unmatched strata drop out. The tree has at most four splits along any path. Truth labels select the comparison groups and never enter the features. Graph and reference features use the observable whole ledger.

The same Practice company and cache anchor both seeds. These are within-case scores, with no estimate of accuracy on a new organizer company. Plant detection can reflect genuine anomalies as well as artifacts. Bundle scores are especially uncertain: one error moves inject by ten percentage points. The cache covers selected investigative leads. Its 31 single-entry ready responses have 5 to 16 documents each. We excluded the joint two-entry response from scoring because the cache attributes the combined packet to each entry. Ordinary-entry coverage in Practice is unknown.

## Five tells that change how to use the gym

1. **Having a bundle can give away a plant.** Across both inject seeds exactly 0 of 90,342 background entries had a bundle. Patterns covered 153/44,069 and 127/43,124, adversary 288/59,928 on each seed. Core returned evidence for all 800 sampled ordinary entries per seed.
2. **The same field list has different bytes.** All 31 single-entry Practice change histories used CRLF line endings. Every seed-101 inject and patterns change history used LF (10/10 and 26/26). Practice correspondence opened with two style blocks and a table. Core used one style block and nested divs. Adversary put a main element directly in the body and omitted the familiar challenge masthead.
3. **Posting habits identify the company before any investigation.** Practice had zero weekend postings. In seed 101, inject had 25.7% weekend background postings. All 2,519 adversary cash receipts used six digits after RCPT, versus five digits on all 7,069 Practice receipts. Successive suffixes within a document format differed by one or two on 66.1% of Practice entries, 6.5% of patterns and 0.5% of core. The prep-to-approver network also separated inject and patterns. Benford alone missed patterns: its background first-digit mean absolute deviation was 0.012 versus 0.014 in Practice.
4. **Packet composition discloses the renderer.** Payee setup appeared in 27/31 Practice packets. It appeared in none of 360 adversary, 212 patterns or 1,044 sampled core packets on seed 101. Four-document packets accounted for 112/212 in patterns. Real inventory provided the count sheet, movement list and an empty correspondence search.
5. **Messages sometimes finish the investigation.** Inject's manager says they verbally cleared the second disbursement. Adversary's service desk reconciles every claim and reports every visit canceled or confirmed. Real duplicate correspondence asks for ordinary processing. The investigator must identify who changed the instruction and where the money landed.

## Auditor's reading and truth shape

Seed 101 reading sample by entry-number suffix. For each generator the first three culprit and first two look-alike vignettes supplied one entry apiece. These are targeted examples, not prevalence estimates.

| Evidence | Five reads and the inference they permit |
|---|---|
| Practice | **33450** (joint response with 32522): the same AP clerk handled two overrides. One settled to the established supplier. In the other a manager filed the bank notice, the holder was a different individual and the linked payment settled there. **36054** and **2974**: both allowances were $493. A personal account, even a spouse's account, and a missing receipt coexisted with a policy exemption. **12069**: a 50% shareholder looked implicated until the PO, receipt and onboarding record identified the people who actually acted. **41828**: the mailbox and change log both returned empty; the count and movement records still needed reconciliation. |
| inject | **7602** names the duplicate override and approving manager in one email. **30605** asks staff to omit count sheets and volunteers that no scrap ticket exists. **36221** supplies the old and new price and mentions a separate rebate. **25793** puts disclosure and recusal directly on the PO. **41309** repeats the advance-billing explanation on the order and invoice. A single pull usually supplies the decisive narrative in these examples. |
| patterns | **4155** genuinely requires joining ownership to requester and acceptor, although the change log labels acceptance without a stores log. **25406** gives both the redirecting actor and same-name account holder, plus the clerk's override. **7013** combines a missing registry, matching home address and personal account. **7032** and **14594** require comparing shareholders to the actual purchasing participants. The passive-owner trap is close to Practice. Most of the needed comparisons arrive in a curated first packet. |
| adversary | **18621** and **10948** retain policy-compliant forms and approvals. A retrospective service-desk email resolves every visit. **31668** puts the redirecting employee's name on the destination account and includes the failed supplier callback. **2432** and **2157** reverse the service-desk conclusion and affirm attendance. Matching innocent and guilty ledger signals is valuable, but one repeated email pattern resolves four cases. |
| core | **334** pairs an inflated price with a request to confirm a separate retainer. **2724** pairs a receipt reallocation with a remittance email and personal holder. **6417** preserves the clerk decoy, manager notice and reissued invoice, close to Practice. **1278** has an empty mail search and unrelated corporate payee. **1072** needs the shareholder, purchasing actors and disclosure compared. Generic item descriptions and identical AP packet structure remove incidental distractions. |

The organizer graded one correct person and three wrong in the saved state. In the confirmed case, one link from flagged invoice to change history identifies the manager behind the clerk. A second link through the related payment and account holder corroborates diversion. These are evidence links, not necessarily extra paid requests. The allowance and passive-shareholder accusations were graded wrong. Five culprit constructions remain unknown. Source: `raw_data/pbc_cache/practice/practice_loop_state.json` and [measured Practice results](../README.md#measured-results).

## Verdicts and ranked builder requests

Paths below are relative to `forensics/gym/`. Each ranking is within its generator.

**inject: do not trust yet.** Copied background preserves the best ledger resemblance but makes this an unsuitable independent Practice holdout.

1. In `generators/inject/generate.py::generate_case`, render by business process on demand for ordinary and planted entries alike. A routine AP voucher must yield the same categories of master, receipt and payment records as the benign side of the Practice duplicate pair.
2. In `generators/inject/schemes.py::_plant_culprit` and `_plant_lookalike`, split instructions, actions and outcomes. Have the manager request routine processing, the change log name the actor, and the linked payment establish settlement. Put recusal dates in disclosure records.
3. In `generators/inject/renamer.py::RenamePlan.shift_years_in_text` and its ledger date conversion, share one business-calendar mapping across entries and records. Preserve invoice-before-payment order and Practice's weekday posting pattern through leap years.

**patterns: trust only as hold-out** for checking attribution on ownership traps. Its document score reached 100% on both seeds.

1. In `generators/patterns/schemes.py::write_pbc_documents`, choose common records by journal before adding scenario facts. A mundane AP pull should include history, payee setup and payment records alongside unrelated or empty correspondence.
2. In `generators/patterns/schemes.py::_doc_bundle_writer` and its HTML helpers, match type-specific field order, line endings and layout. Recreate the Practice change-history CRLF header sequence and mail archive's table framing with fresh fictional contents.
3. In `generators/patterns/processes.py::simulate_normal_processes`, allocate sequential references in posting batches. Keep exceptions for late invoices. Compare within-format suffix jumps and approver counts per preparer against the Practice distribution after sorting.

**adversary: trust only as hold-out** for testing whether an agent resists accusing solely on a ledger signal. Familiarity with its email templates compromises that test.

1. In `generators/adversary/scenarios.py::travel`, split corroboration across individual dated visits, acknowledgments and an incomplete attendance register. Keep the valid allowance note in both outcomes. Require linking the claimant to the canceled visit.
2. In `generators/adversary/ledger.py::Case.ref` and `Case.day`, use journal-specific widths, sequence counters and working-day calendars. A receipt should resemble Practice's five-digit RCPT series. Invoice, receipt and payment dates should reconcile.
3. In `generators/adversary/documents.py::render_bundle` and `write_html`, build standard packets independently of accusation status, with ordinary-entry access. Include payee setup with bank evidence and the archive's field order, empty searches and incidental messages.

**core: trust only as hold-out** for an offline regression on resolving a clerk decoy. Its complete on-demand background is useful for exercising request logic.

1. In `doc_renderer.py::render_entry_documents`, follow the actual payment entry reference from the AP voucher. Show holder, payee setup and payment confirmation where applicable, including routine accounts. Check that the bank line cites the payment journal entry.
2. In `schemes.py::build_all_events`, allocate sequential document IDs by posting run and calibrate daily journal volumes. Recheck the 0.5% versus 66.1% small-suffix-gap difference on an ordinary seed.
3. In `doc_renderer.py::_html_page` and `schemes.py::build_all_events`, recreate the correspondence layout and distribute clues over dated messages, records and settlement. Replace the explicit separate-retainer request with an ordinary price approval plus independently discoverable payment evidence.

## Reproduce

From `app/audit-clue` with the app virtualenv active, set `real` to the Practice directory with its sibling `pbc_cache/practice/`. Use the read-only organizer files locally.

```sh
for seed in 101 102; do
  for gen in inject patterns adversary core; do
    module=forensics.gym.generators.$gen.generate
    if [ "$gen" = core ]; then module=forensics.gym.generate_case; fi
    case_dir=raw_data/realism/$gen-$seed
    python -m "$module" --seed "$seed" --out "$case_dir"
    python forensics/gym/realism/discriminate.py --real "$real" --case "$case_dir"
  done
done
python -m pytest -q forensics/gym/realism
```
