"""Unit tests for the deterministic accusation gate and offline replay harness.

Overview:
    Verifies every post-model gate rule with small, self-contained fixtures and
    zero live HTTP or Gemini calls:
    1. Active-actor requirement (requester, approver, receiver, change-history
       actor, correspondence author, beneficiary account holder; never passive
       shareholder ownership or surname alone).
    2. POL-EXP daily travel allowance exemption (blocks compliant allowances paid
       to registered employee/household accounts; allows accusations when receipts
       are falsified, bank accounts are diverted, or claims are self-approved).
    3. Prior disclosure timing (blocks when filed on or before posting date;
       allows when filed after posting date or for an unrelated entity).
    4. Removal of blind AP-clerk-to-first-name reassignment in GeminiEvidenceVerifier.
    5. Offline replay harness scoring against known ground truth.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from pbc_ai.accusation_gate import evaluate_accusation_gate, extract_actor_evidence
from pbc_ai.config import PracticeLoopConfig
from pbc_ai.gemini_verifier import GeminiEvidenceVerifier
from pbc_ai.replay_eval import _decide_lead_replay, format_before_after_table
from pbc_ai.practice_loop import PracticeLeadDecision, StaffAndPolicyIndex


def _make_lead(
    *,
    lead_id: str = "lead-test",
    typology: str = "fast_pay_terms_violation",
    primary_name: str = "Morgan T. Fairbrook",
    primary_pid: str = "p-00050",
    primary_title: str = "Procurement analyst",
    entity_name: str = "Quorport Consulting Inc",
    entity_id: str = "supplier-00223",
) -> dict[str, Any]:
    """Build a minimal lead dictionary fixture."""
    return {
        "lead_id": lead_id,
        "typologies": [typology],
        "primary_person": {
            "name": primary_name,
            "person_id": primary_pid,
            "employee_id": "500001",
            "title": primary_title,
        },
        "related_people": [],
        "entity_name": entity_name,
        "entity_id": entity_id,
        "risk_score": 90.0,
        "signals": [],
    }


# ---------------------------------------------------------------------------
# Rule 1: Active actor required (never ownership or surname alone)
# ---------------------------------------------------------------------------


def test_gate_blocks_passive_shareholder_with_no_transactional_action() -> None:
    """A passive 50% shareholder who never acted on the cited entry must be blocked."""
    docs = [
        {
            "document_id": "doc-reg",
            "filename": "registry_extract-REG-19685340.html",
            "extracted_text": (
                "Company registry extract REG-19685340\n"
                "Entity | Quorport Consulting Inc |\n"
                "Shareholders\n"
                "Name | Holding | Since |\n"
                "Omar V. Aldson | 50 percent | 07/30/2016 |\n"
                "Yuki Y. Drayton | 50 percent | 02/11/1999 |\n"
            ),
        },
        {
            "document_id": "doc-po",
            "filename": "purchase_order-12069.html",
            "extracted_text": "Purchase order PO-62203\nRequested by |\nAisha A. Langwell (p-00117)\n|",
        },
        {
            "document_id": "doc-gr",
            "filename": "goods_receipt-12069.html",
            "extracted_text": "Goods receipt PO-62203\nAccepted by ....... :\nAisha A. Langwell (p-00117)",
        },
        {
            "document_id": "doc-acct",
            "filename": "account_holder-ACCT-838135884024.html",
            "extracted_text": "Bank details on file\nAccount\nACCT-838135884024\nAccount holder\nQuorport Consulting Inc",
        },
        {
            "document_id": "doc-chg",
            "filename": "entry_change_history-12069.csv",
            "extracted_text": (
                "Supplier onboarded by,Aisha A. Langwell (p-00117)\n\n"
                "Changed at | Changed by | Record | Record type | Field | Old value | New value\n"
                "None recorded | - | - | - | - | - | -\n"
            ),
        },
    ]
    res = evaluate_accusation_gate(
        lead=_make_lead(),
        candidate_name="Omar V. Aldson",
        candidate_person_id="p-00210",
        documents=docs,
    )
    assert res.allowed is False
    assert "no_active_actor" in res.blocked_rules
    assert "shareholder" in res.actor_evidence.passive_only_roles
    assert any("passive shareholder" in r.lower() for r in res.reasons)


def test_gate_blocks_surname_only_match_and_recipient_only_email() -> None:
    """Surname overlap or being only an email recipient does not prove active involvement."""
    docs = [
        {
            "document_id": "doc-po",
            "filename": "purchase_order-99.html",
            "extracted_text": "Purchase order PO-1\nRequested by |\nElena M. Aldson (p-00999)\n|",
        },
        {
            "document_id": "doc-mail",
            "filename": "entry_correspondence-99.html",
            "extracted_text": (
                "Correspondence about a ledger entry GJ-2095-0000099\n"
                "Elena M. Aldson (p-00999) 2025-03-01 09:00\n"
                "To: Omar V. Aldson (p-00210)\n"
                "Status update\n"
                "FYI the invoice is posted.\n"
            ),
        },
    ]
    res = evaluate_accusation_gate(
        lead=_make_lead(),
        candidate_name="Omar V. Aldson",
        candidate_person_id="p-00210",
        documents=docs,
    )
    assert res.allowed is False
    assert "no_active_actor" in res.blocked_rules
    assert res.reasons


def test_gate_allows_every_valid_active_actor_role() -> None:
    """Candidate acting as requester, approver, change-history actor, correspondence author, or beneficiary passes."""
    role_fixtures = [
        (
            "requester",
            "purchase_order-33450.html",
            "Purchase order PO-65428\nRequested by |\nCallum E. Northwood (p-00019)\n|",
        ),
        (
            "approver",
            "approval_record-33450.html",
            "Approval record GJ-2095-0033450\nApproved by\nCallum E. Northwood (p-00019)",
        ),
        (
            "change_history_actor",
            "entry_change_history-33450.csv",
            "Changed at | Changed by | Record | Record type | Field | Old value | New value\n"
            "2025-01-22 10:40 | Callum E. Northwood (p-00019) | supplier-00023 | vendors | bank_notice | - | ACCT-785719231206\n",
        ),
        (
            "correspondence_author",
            "entry_correspondence-33450.html",
            "Callum E. Northwood (p-00019) 2025-02-09 15:51\nTo: Mei P. Hartson (p-00169)\nBank details\nPlease use the new bank account.\n",
        ),
        (
            "beneficiary_account_holder",
            "account_holder-ACCT-785719231206.html",
            "Bank details on file\nAccount\nACCT-785719231206\nAccount holder\nCallum E. Northwood\n",
        ),
    ]
    for expected_role, filename, text in role_fixtures:
        docs = [{"document_id": f"doc-{expected_role}", "filename": filename, "extracted_text": text}]
        res = evaluate_accusation_gate(
            lead=_make_lead(typology="duplicate_double_paid_invoice"),
            candidate_name="Callum E. Northwood",
            candidate_person_id="p-00019",
            documents=docs,
        )
        assert res.allowed is True, f"Expected role {expected_role} to pass gate; got {res}"
        assert expected_role in res.actor_evidence.roles


# ---------------------------------------------------------------------------
# Rule 2: POL-EXP daily travel allowance protection
# ---------------------------------------------------------------------------


def _travel_allowance_docs(
    *,
    claimant: str = "Leslie K. Dunman",
    claimant_pid: str = "p-00115",
    approver: str = "Signe H. Marlcombe (p-00089)",
    reimbursed_acct: str = "ACCT-377540027400",
    payroll_acct: str = "ACCT-377540027400",
    expense_acct: str = "None recorded",
    acct_holder: str = "Leslie K. Dunman",
    spouse_contact: str = "Leslie P. Carrwood | spouse | 2956 Station Lane; Dunmore",
    line_row: str = "1 | Travel | Daily travel allowance | 2025-11-05 | 493.00 | allowance per travel policy; no receipt required |",
    extra_docs: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Construct minimal Cortea-format expense claim fixtures."""
    docs = [
        {
            "document_id": "doc-claim",
            "filename": "claim_form-36054.html",
            "extracted_text": (
                "Expense claim form EC-6918\n"
                "Submitted on |\n2025-11-05\n|\n"
                f"Claimant |\n{claimant}\n|\n"
                f"Person ID |\n{claimant_pid}\n|\n"
                f"Approved by |\n{approver}\n|\n"
                f"Reimbursed to account |\n{reimbursed_acct}\n|\n"
                "Line | Category | Merchant | Expense date | Claimed | Note |\n"
                f"{line_row}\n"
                "Total claimed | USD 493.00 |\n"
            ),
        },
        {
            "document_id": "doc-pf",
            "filename": f"personnel_file-{claimant_pid}.html",
            "extracted_text": (
                f"Personnel file\nEmployee |\n{claimant}\n|\n"
                f"Person ID |\n{claimant_pid}\n|\n"
                f"Payroll account |\n{payroll_acct}\n|\n"
                f"Expense reimbursement account |\n{expense_acct}\n|\n"
                "Emergency contacts and household\n"
                "Contact | Relationship | Address |\n"
                f"{spouse_contact}\n"
            ),
        },
        {
            "document_id": "doc-acct",
            "filename": f"account_holder-{reimbursed_acct}.html",
            "extracted_text": (
                f"Bank details on file\nAccount\n{reimbursed_acct}\n"
                f"Account holder\n{acct_holder}\n"
            ),
        },
    ]
    if extra_docs:
        docs.extend(extra_docs)
    return docs


def test_gate_blocks_pol_exp_travel_allowance_payroll_and_registered_spouse_account() -> None:
    """Compliant daily travel allowances paid to registered payroll or spouse accounts are blocked."""
    lead_leslie = _make_lead(
        lead_id="lead-005",
        typology="expense_threshold_structuring",
        primary_name="Leslie K. Dunman",
        primary_pid="p-00115",
        entity_name="Leslie K. Dunman",
        entity_id="",
    )
    res_leslie = evaluate_accusation_gate(
        lead=lead_leslie,
        candidate_name="Leslie K. Dunman",
        candidate_person_id="p-00115",
        documents=_travel_allowance_docs(),
    )
    assert res_leslie.allowed is False
    assert "pol_exp_allowance" in res_leslie.blocked_rules
    assert any("pol-exp" in r.lower() for r in res_leslie.reasons)

    # Kenji-style registered household spouse account with initial setup change log.
    lead_kenji = _make_lead(
        lead_id="lead-006",
        typology="expense_threshold_structuring",
        primary_name="Kenji D. Oakley",
        primary_pid="p-00152",
        entity_name="Kenji D. Oakley",
        entity_id="",
    )
    docs_kenji = _travel_allowance_docs(
        claimant="Kenji D. Oakley",
        claimant_pid="p-00152",
        approver="Emil K. Merwood (p-00339)",
        reimbursed_acct="ACCT-920433406372",
        payroll_acct="ACCT-245576544283",
        expense_acct="ACCT-920433406372",
        acct_holder="Sofia T. Elmworth",
        spouse_contact="Sofia T. Elmworth | spouse | 3515 Granary Road; Eastmere",
        extra_docs=[
            {
                "document_id": "doc-chg",
                "filename": "entry_change_history-2974.csv",
                "extracted_text": (
                    "Changed at | Changed by | Record | Record type | Field | Old value | New value\n"
                    "2025-01-02 10:46 | Kenji D. Oakley (p-00152) | p-00152 | people | expense_bank_ref | - | ACCT-920433406372\n"
                ),
            }
        ],
    )
    res_kenji = evaluate_accusation_gate(
        lead=lead_kenji,
        candidate_name="Kenji D. Oakley",
        candidate_person_id="p-00152",
        documents=docs_kenji,
    )
    assert res_kenji.allowed is False
    assert "pol_exp_allowance" in res_kenji.blocked_rules


def test_gate_allows_expense_accusation_when_bank_diverted_or_receipt_falsified() -> None:
    """POL-EXP exemption must NOT block when bank account is diverted or receipt is falsified."""
    lead = _make_lead(
        lead_id="lead-exp-fraud",
        typology="expense_threshold_structuring",
        primary_name="Leslie K. Dunman",
        primary_pid="p-00115",
        entity_name="",
        entity_id="",
    )
    # 1) Diverted to unregistered third-party account
    diverted_docs = _travel_allowance_docs(
        reimbursed_acct="ACCT-999999999999",
        payroll_acct="ACCT-377540027400",
        expense_acct="None recorded",
        acct_holder="Victor X. Outside",
    )
    res_diverted = evaluate_accusation_gate(
        lead=lead,
        candidate_name="Leslie K. Dunman",
        candidate_person_id="p-00115",
        documents=diverted_docs,
    )
    assert res_diverted.allowed is True
    assert "pol_exp_allowance" not in res_diverted.blocked_rules

    # 2) Falsified/mismatched receipt
    mismatched_receipt_docs = _travel_allowance_docs(
        extra_docs=[
            {
                "document_id": "doc-rcpt",
                "filename": "expense_receipt-36054.1.html",
                "extracted_text": "Receipt No. | R-999 |\nTotal | USD 120.00 |",
            }
        ]
    )
    res_receipt = evaluate_accusation_gate(
        lead=lead,
        candidate_name="Leslie K. Dunman",
        candidate_person_id="p-00115",
        documents=mismatched_receipt_docs,
    )
    assert res_receipt.allowed is True
    assert "pol_exp_allowance" not in res_receipt.blocked_rules

    # 3) Self-approved expense claim
    self_approved_docs = _travel_allowance_docs(approver="Leslie K. Dunman (p-00115)")
    res_self = evaluate_accusation_gate(
        lead=lead,
        candidate_name="Leslie K. Dunman",
        candidate_person_id="p-00115",
        documents=self_approved_docs,
    )
    assert res_self.allowed is True


# ---------------------------------------------------------------------------
# Rule 3: Disclosures filed before the posting date
# ---------------------------------------------------------------------------


def test_gate_respects_disclosure_filed_before_posting_date_and_rejects_late_disclosure() -> None:
    """Disclosures filed on/before posting date block accusation; post-dated disclosures do not."""
    lead = _make_lead(
        lead_id="lead-disc",
        primary_name="Pavel N. Blackbrook",
        primary_pid="p-00056",
        entity_name="Falvard Propellant Systems Inc",
        entity_id="supplier-00077",
    )
    docs = [
        {
            "document_id": "doc-po",
            "filename": "purchase_order-100.html",
            "extracted_text": "Purchase order PO-1\nRequested by |\nPavel N. Blackbrook (p-00056)\n|",
        }
    ]
    ledger_rows = [{"Entry number": "GJ-2095-0000100", "Posting date": "2025-05-10"}]

    # Filed BEFORE posting date (2022-05-14 <= 2025-05-10) -> BLOCK
    prior_disclosure = [
        {
            "Filed on": "2022-05-14",
            "Employee": "Pavel N. Blackbrook (p-00056)",
            "Supplier": "Falvard Propellant Systems Inc",
            "Supplier ID": "supplier-00077",
            "Nature": "ownership, family or signing interest in supplier",
        }
    ]
    res_prior = evaluate_accusation_gate(
        lead=lead,
        candidate_name="Pavel N. Blackbrook",
        candidate_person_id="p-00056",
        documents=docs,
        disclosures=prior_disclosure,
        ledger_rows=ledger_rows,
    )
    assert res_prior.allowed is False
    assert "prior_disclosure" in res_prior.blocked_rules
    assert any("2022-05-14" in r and "2025-05-10" in r for r in res_prior.reasons)

    # Filed AFTER posting date (2025-06-01 > 2025-05-10) -> MUST NOT BLOCK
    late_disclosure = [
        {
            **prior_disclosure[0],
            "Filed on": "2025-06-01",
        }
    ]
    res_late = evaluate_accusation_gate(
        lead=lead,
        candidate_name="Pavel N. Blackbrook",
        candidate_person_id="p-00056",
        documents=docs,
        disclosures=late_disclosure,
        ledger_rows=ledger_rows,
    )
    assert res_late.allowed is True
    assert "prior_disclosure" not in res_late.blocked_rules


# ---------------------------------------------------------------------------
# Rule 4: Cleared AP clerk never transfers blame to first other name
# ---------------------------------------------------------------------------


def test_cleared_clerk_never_transfers_blame_to_other_name_in_verifier(tmp_path: Path) -> None:
    """When an AP clerk is cleared, GeminiEvidenceVerifier must clear rather than blame non_clerk_actors[0]."""

    class _FakeResp:
        def __init__(self, payload: dict[str, Any]) -> None:
            self.parsed = payload
            self.text = None

    class _FakeClient:
        def __init__(self, payload: dict[str, Any]) -> None:
            self._payload = payload
            self.models = self

        def generate_content(self, **kwargs: Any) -> Any:
            return _FakeResp(self._payload)

    payload = {
        "document_analyses": [
            {
                "document_id": "DOC-1",
                "extracted_claims": {
                    "beneficial_owner": "Omar V. Aldson",
                    "requester": "Aisha A. Langwell",
                    "approver": "Aisha A. Langwell",
                },
                "highlights": [],
            }
        ],
        "verdict": {
            "prosecutor_confidence": 0.94,
            "defense_benign_score": 0.05,
            "recommended_action": "accuse",
            "culprit_name": "Mei P. Hartson",
            "culprit_employee_id": "612422",
            "prosecutor_summary": "Posted AP voucher.",
            "defense_counterargument": "",
            "ap_clerk_cleared": False,
            "cited_document_ids": ["DOC-1"],
            "cited_record_paths": [],
        },
    }
    verifier = GeminiEvidenceVerifier(
        api_key="fake-key",
        cache_dir=tmp_path / "clerk-no-transfer",
        genai_client=_FakeClient(payload),
        load_env=False,
    )
    lead = _make_lead(
        lead_id="lead-clerk-transfer",
        primary_name="Mei P. Hartson",
        primary_pid="p-00169",
        primary_title="Accounts payable specialist",
    )
    lead["ap_clerk_trap_warning"] = "Preparer Mei P. Hartson posted AP voucher only."
    res = verifier.verify_lead(
        lead,
        [
            {
                "document_id": "DOC-1",
                "filename": "purchase_order-1.html",
                "mime_type": "text/html",
                "extracted_text": "Purchase order PO-1\nRequested by |\nAisha A. Langwell (p-00117)\n|",
            }
        ],
        disclosures=[],
    )
    assert res["ap_clerk_cleared"] is True
    assert res["culprit_name"] is None
    assert res["recommended_action"] == "clear_innocent"
    assert "not transferred" in res["defense_counterargument"].lower()


# ---------------------------------------------------------------------------
# Offline replay helper test
# ---------------------------------------------------------------------------


def test_replay_decision_helper_blocks_wrong_and_keeps_correct() -> None:
    """Offline replay helper compares no-gate vs with-gate decisions without network calls."""
    staff_index = StaffAndPolicyIndex(
        {
            "staff": [
                {
                    "Name": "Omar V. Aldson",
                    "Employee no": "664012",
                    "Person ID": "p-00210",
                    "Title": "Machine operator",
                    "Department": "Production",
                },
                {
                    "Name": "Callum E. Northwood",
                    "Employee no": "685615",
                    "Person ID": "p-00019",
                    "Title": "Department manager",
                    "Department": "Production",
                },
            ],
            "disclosures": [],
            "delegations": [],
            "authority_matrix": [],
            "access_rights": [],
        }
    )
    cfg = PracticeLoopConfig()

    # Passive shareholder lead: no-gate accuses, with-gate clears
    omar_lead = _make_lead(lead_id="lead-015")
    omar_decision = PracticeLeadDecision(
        decision="accuse",
        culprit_name="Omar V. Aldson",
        culprit_employee_id="664012",
        prosecutor_confidence=0.95,
        defense_benign_score=0.05,
        proving_or_clearing_document_ids=["doc-reg"],
    )
    omar_docs = [
        {
            "document_id": "doc-reg",
            "filename": "registry_extract-REG-19685340.html",
            "extracted_text": "Company registry extract\nShareholders\nName | Holding | Since |\nOmar V. Aldson | 50 percent | 07/30/2016 |",
        }
    ]
    before_dec, before_who, _, _, _ = _decide_lead_replay(
        lead=omar_lead,
        decision=omar_decision,
        documents=omar_docs,
        entries_pulled=["GJ-2095-0012069"],
        ledger_rows=[],
        staff_index=staff_index,
        cfg=cfg,
        apply_gate=False,
    )
    after_dec, after_who, _, gate_res, reasons = _decide_lead_replay(
        lead=omar_lead,
        decision=omar_decision,
        documents=omar_docs,
        entries_pulled=["GJ-2095-0012069"],
        ledger_rows=[],
        staff_index=staff_index,
        cfg=cfg,
        apply_gate=True,
    )
    assert before_dec == "accuse" and before_who == "Omar V. Aldson"
    assert after_dec == "cleared" and after_who is None
    assert gate_res is not None and "no_active_actor" in gate_res.blocked_rules
    assert reasons

    # Active actor lead: both before and after accuse Callum E. Northwood
    callum_lead = _make_lead(lead_id="lead-001", typology="duplicate_double_paid_invoice")
    callum_decision = PracticeLeadDecision(
        decision="accuse",
        culprit_name="Callum E. Northwood",
        culprit_employee_id="685615",
        prosecutor_confidence=0.99,
        defense_benign_score=0.01,
        proving_or_clearing_document_ids=["doc-chg"],
    )
    callum_docs = [
        {
            "document_id": "doc-chg",
            "filename": "entry_change_history-33450.csv",
            "extracted_text": (
                "Changed at | Changed by | Record | Record type | Field | Old value | New value\n"
                "2025-01-22 10:40 | Callum E. Northwood (p-00019) | supplier-00023 | vendors | bank_notice | - | ACCT-785719231206\n"
            ),
        }
    ]
    c_dec, c_who, _, c_gate, _ = _decide_lead_replay(
        lead=callum_lead,
        decision=callum_decision,
        documents=callum_docs,
        entries_pulled=["GJ-2095-0033450"],
        ledger_rows=[],
        staff_index=staff_index,
        cfg=cfg,
        apply_gate=True,
    )
    assert c_dec == "accuse" and c_who == "Callum E. Northwood"
    assert c_gate is not None and c_gate.allowed is True

    # Verify table formatter works on minimal synthetic before/after dicts
    dummy_before = {
        "apply_gate": False,
        "totals": {"would_accuse_correct": 1, "known_correct_total": 1, "would_accuse_wrong": 1, "known_wrong_total": 1, "cleared": 0},
        "leads": [{"lead_id": "lead-015", "typology": "fast_pay_terms_violation", "new_decision": "accuse", "would_accuse": "Omar V. Aldson", "matches_truth": "still_wrong", "blocked_rules": []}],
    }
    dummy_after = {
        "apply_gate": True,
        "totals": {"would_accuse_correct": 1, "known_correct_total": 1, "would_accuse_wrong": 0, "known_wrong_total": 1, "known_wrong_blocked": 1, "cleared": 1},
        "leads": [{"lead_id": "lead-015", "typology": "fast_pay_terms_violation", "new_decision": "cleared", "would_accuse": None, "matches_truth": "blocked_wrong", "blocked_rules": ["no_active_actor"]}],
    }
    table = format_before_after_table(dummy_before, dummy_after)
    assert "lead-015" in table and "no_active_actor" in table


def test_gate_reads_alternative_actor_headers_and_flags_unknown_layout() -> None:
    """Recognize change-history synonyms and disclose ambiguous evidence coverage."""
    docs = [
        {
            "document_id": "known",
            "filename": "entry_change_history.csv",
            "extracted_text": "Event time,Modified by,Attribute,Replacement value\n"
                              "2031-02-15,Jamie R. Finch (staff.14),Payment account,BK-938012",
        },
        {
            "document_id": "opaque",
            "filename": "approval_record.txt",
            "extracted_text": "X09: Jamie R. Finch (staff.14)",
        },
    ]
    gate = evaluate_accusation_gate(lead={}, candidate_name="Jamie R. Finch", documents=docs)
    assert gate.allowed
    assert gate.actor_evidence.roles == ("change_history_actor",)
    assert gate.to_dict()["actor_layout_confidence"] == "limited"
    assert gate.to_dict()["unrecognized_actor_layouts"] == ["opaque"]
    assert not evaluate_accusation_gate(lead={}, candidate_name="Jamie R. Finch", documents=docs[1:]).allowed


def test_gate_uses_opt_in_typed_document_parser_and_falls_back(monkeypatch) -> None:
    """Typed facts can supply an actor while unparsed forms use field aliases."""
    monkeypatch.setenv("AUDIT_CLUE_DOCPARSE_ACTORS", "1")
    document = {
        "document_id": "typed",
        "filename": "purchase_order-11.html",
        "raw_text": '<h1>Purchase Order</h1><table class="kv"><tr><th>Requested by</th>'
                    "<td>Jamie R. Finch (p-01234)</td></tr></table>",
    }
    gate = evaluate_accusation_gate(lead={}, candidate_name="Jamie R. Finch", documents=[document])
    assert gate.allowed
    assert gate.actor_evidence.roles == ("requester",)

    alternate = {"filename": "purchase_order.txt", "text": "Raised by: Jamie R. Finch (staff.911)"}
    gate = evaluate_accusation_gate(lead={}, candidate_name="Jamie R. Finch", documents=[alternate])
    assert gate.allowed


@pytest.mark.parametrize("routine_record", [
    "Approved by: Jamie Finch",
    "Requested by: Jamie Finch",
    "Supplier onboarded by: Jamie Finch",
    "Claimant: Jamie Finch\nAccount holder: Jamie Finch",
])
def test_practice_requires_documented_intervention(routine_record):
    """Ordinary participation requires more evidence before automatic submission."""
    routine = {"filename": "claim_form.html", "text": routine_record}
    kwargs = {"lead": {}, "candidate_name": "Jamie Finch", "require_documented_intervention": True}
    result = evaluate_accusation_gate(documents=[routine], **kwargs)
    assert "routine_participation_only" in result.blocked_rules

    override = {"filename": "entry_change_history.csv", "text": "Duplicate check overridden by: Jamie Finch"}
    assert evaluate_accusation_gate(documents=[routine, override], **kwargs).allowed
