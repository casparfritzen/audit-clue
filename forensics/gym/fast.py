"""A deterministic document-only substitute for the Practice Gemini decision."""

from __future__ import annotations

import re
from collections import defaultdict

from pbc_ai.accusation_gate import extract_actor_evidence
from pbc_ai.gemini_verifier import extract_document_text
from pbc_ai.practice_loop import PracticeLeadDecision

try:
    from pbc_ai.docparse import PersonRef, analyze_bundle
except ModuleNotFoundError as exc:
    if exc.name != "pbc_ai.docparse":
        raise
    analyze_bundle = None

# Positive indications with explicit wording, rather than the ledger's anomaly score.
CONTRADICTION = re.compile(
    r"\b(?:personal account|duplicate override\s*[|:]?\s*yes|"
    r"forged|fabricated|falsified|backdate|backdated|"
    r"no (?:supporting receipt|goods received|active written delegation)|"
    r"after (?:their )?termination|not (?:delivered|shipped)|override(?:n)? by)\b",
    re.IGNORECASE,
)
DIRECT_ROLES = {"override_actor", "beneficiary_account_holder"}


class FastInvestigator:
    """Read documents locally and return a decision in the production loop's schema."""

    def __init__(self, config):
        """Accept the same construction arguments as the Practice investigator."""

    def preflight(self):
        """Fast scoring calls no model, so there is no primary model to check."""
        return None

    def get_call_count(self):
        """Report zero model calls."""
        return 0

    def evaluate_lead(self, *, documents, staff_index, can_pull_more, **_):
        """Require a documented actor and a concrete transaction contradiction."""
        if analyze_bundle is not None:
            result = self._decide_from_facts(documents, staff_index)
            if result:
                return result, "docparse", False
            return self._clear_or_followup(can_pull_more), "docparse", False
        prepared = []
        for doc in documents:
            content, *_ = extract_document_text(doc)
            prepared.append({**doc, "text": content})
        combined = "\n".join(d["text"] for d in prepared).casefold()
        signals = [d for d in prepared if CONTRADICTION.search(d["text"])]
        ranked = []
        for person in staff_index.staff_rows:
            name = person.get("Name") or ""
            pid = person.get("Person ID") or ""
            emp = person.get("Employee no") or ""
            if not any(value and value.casefold() in combined for value in (name, pid, emp)):
                continue
            evidence = extract_actor_evidence(
                name, prepared, candidate_person_id=pid, candidate_employee_id=emp,
            )
            roles = set(evidence.roles)
            direct = roles & DIRECT_ROLES
            if direct or (signals and evidence.has_active_role):
                ranked.append(((len(direct), len(roles - {"correspondence_author"})), person, evidence))
        ranked.sort(key=lambda row: row[0], reverse=True)
        if not ranked or (len(ranked) > 1 and ranked[0][0] == ranked[1][0]):
            return self._clear_or_followup(can_pull_more), "deterministic", False

        _, person, evidence = ranked[0]
        cited = [doc for doc in prepared if any(
            snippet.startswith(doc["filename"] + ":") for snippet in evidence.snippets
        )]
        summary = "Document evidence identifies an active actor. " + " ".join(evidence.snippets[:3])
        return PracticeLeadDecision(
            decision="accuse", culprit_name=person["Name"],
            culprit_employee_id=person.get("Employee no"),
            culprit_role_in_scheme=", ".join(evidence.roles),
            prosecutor_confidence=1, defense_benign_score=0,
            proving_or_clearing_document_ids=list(dict.fromkeys(
                d["document_id"] for d in [*cited, *signals]
            ))[:20],
            proving_or_clearing_summary=summary, evidence_reasoning=summary,
        ), "deterministic", False

    def _decide_from_facts(self, documents, staff_index):
        """Require one known actor and provenance-backed incriminating signals."""
        people = [
            PersonRef(row["Name"], row.get("Person ID"), row.get("Employee no"))
            for row in staff_index.staff_rows if row.get("Name")
        ]
        by_entry = defaultdict(list)
        for doc in documents:
            entry = doc.get("transaction_id")
            key = (entry,) if entry else tuple(doc.get("transaction_ids") or ())
            by_entry[key].append(doc)

        evidence_by_person = defaultdict(list)
        held_ids = {doc["document_id"] for doc in documents}
        for bundle in by_entry.values():
            analysis = analyze_bundle(bundle, delegations=staff_index.delegations, known_employees=people)
            for signal in analysis.incriminating_signals():
                cited_ids = [fact.document_id for fact in signal.supporting_facts if fact.document_id in held_ids]
                if not cited_ids:
                    continue
                for actor in signal.implicated_people:
                    profile = analysis.person_profile(name=actor.name, person_id=actor.person_id,
                                                      employee_id=actor.employee_id)
                    staff = staff_index.resolve_person(name=actor.name, employee_id=actor.employee_id or actor.person_id)
                    if profile and profile.has_active_role and staff:
                        evidence_by_person[(staff["Name"], staff.get("Employee no"))].append((signal.summary, cited_ids))
        if len(evidence_by_person) != 1:
            return None
        (name, employee_id), evidence = next(iter(evidence_by_person.items()))
        summary = " ".join(dict.fromkeys(description for description, _ in evidence))
        citations = list(dict.fromkeys(doc_id for _, ids in evidence for doc_id in ids))
        return PracticeLeadDecision(
            decision="accuse", culprit_name=name, culprit_employee_id=employee_id,
            prosecutor_confidence=1, defense_benign_score=0,
            proving_or_clearing_document_ids=citations[:20],
            proving_or_clearing_summary=summary, evidence_reasoning=summary,
        )

    @staticmethod
    def _clear_or_followup(can_pull_more):
        """Ask for another entry only when the pipeline has one available."""
        return PracticeLeadDecision(
            decision="need_more" if can_pull_more else "clear",
            prosecutor_confidence=0, defense_benign_score=1,
            proving_or_clearing_summary="No unique actor with concrete adverse document evidence.",
        )
