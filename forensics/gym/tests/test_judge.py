"""Offline tests for bundle parity, verdict gates, and judge restart behavior."""

import csv
import gzip
import json
from types import SimpleNamespace

import pytest

from forensics.gym import judge_box
from forensics.gym.accept import verdict
from forensics.gym.config import LEDGER_COLUMNS
from forensics.gym.local_api import LocalCorteaAPI
from forensics.gym.run_suite import agreement
from forensics.gym.suite import case_matrix, reserve_holdout

PLANTED = "GJ-2025-0000101"
BACKGROUND = "GJ-2025-0000102"


def write_json(path, payload):
    """Write case metadata or a fake judge receipt."""
    path.write_text(json.dumps(payload), encoding="utf-8")


@pytest.fixture
def contract_case(tmp_path):
    """Create two entries of the same journal with only one materialized bundle."""
    with gzip.open(tmp_path / "ledger.csv.gz", "wt", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=LEDGER_COLUMNS)
        writer.writeheader()
        for entry in (PLANTED, BACKGROUND):
            writer.writerow({
                "Entry number": entry, "Source": "General", "Debit": "137.25",
                "Posting date": "01/13/2025", "Account": "OFFICE 001",
                "Document number": "JV-321", "Memo": "Office supplies",
            })
    documents = tmp_path / "documents"
    (documents / PLANTED).mkdir(parents=True)
    filename = "journal_voucher-101.csv"
    (documents / PLANTED / filename).write_text("Account,Debit,Credit\nOFFICE 001,137.25,")
    (documents / PLANTED / "expense_receipt-101.txt").write_text("Unrelated meal receipt.")
    write_json(documents / "manifest.json", {
        PLANTED: [
            {"filename": filename, "mime_type": "text/csv", "document_type": "journal_voucher"},
            {"filename": "expense_receipt-101.txt", "mime_type": "text/plain", "document_type": "expense_receipt"},
        ],
        BACKGROUND: [],
    })
    write_json(tmp_path / "case.json", {"generator": "inject", "seed": 101, "company": "Test Inc.", "fiscal_year": 2025})
    write_json(tmp_path / "truth.json", {
        "seed": 101,
        "culprits": [{"person": "Taylor Roe", "employee_id": "102", "scheme_family": "test",
                      "entry_numbers": [PLANTED], "proving_document_types": ["journal_voucher"]}],
    })
    return LocalCorteaAPI(tmp_path)


def test_contract_bundles_and_routine_parity(contract_case):
    """Both a planted and unmaterialized entry return held documents and consume a unit."""
    api = contract_case
    for entry in (PLANTED, BACKGROUND):
        status, ready = api.post_pbc({"transaction_ids": [entry]}, idempotency_key=entry)
        assert status == 200
        assert ready["documents"]
        assert ready["metered"]["transaction_units"] == 1
        document = next(d for d in ready["documents"] if d["filename"].startswith("journal_voucher-"))
        assert api.get_document(document["document_id"])[0] == 200
        assert b"137.25" in api.get_document(document["document_id"])[1]
        assert api.post_pbc({"transaction_ids": [entry]}, idempotency_key=entry) == (status, ready)
    assert api.get_usage()["metered_units"] == 2
    assert api.post_pbc({"transaction_ids": ["missing"]})[0] == 422


def test_gate_blocks_use_proposal_and_cited_entry(contract_case):
    """Correctness uses the proposed actor and the exact entries the loop would cite."""
    proposals = {lead: {"name": "Taylor Roe", "employee_id": "102"} for lead in ("A", "B")}
    state = {"outcomes_by_lead": {
        lead: {"entries_pulled": [entry], "gate_result": {"allowed": False, "blocked_rules": ["policy"]}}
        for lead, entry in (("A", PLANTED), ("B", BACKGROUND))
    }}
    assert [item["right"] for item in contract_case.score_gate_blocks(proposals, state)] == [False, True]


def test_holdout_separate_and_one_shot(tmp_path):
    """Adversary's seed numbers do not overlap tuning case identities."""
    assert set(case_matrix("tuning")).isdisjoint(case_matrix("holdout"))
    assert len(case_matrix("tuning")) == 9
    assert len(case_matrix("holdout")) == 6
    reserve_holdout("Final check", tmp_path)
    with pytest.raises(ValueError, match="already been attempted"):
        reserve_holdout("  final CHECK  ", tmp_path)


BASELINE = {
    "found_culprits": 20, "planted_culprits": 100, "wrong_accusations": 2,
    "proof_unsupported": 1, "wrongly_cleared": 3, "examined": 10,
    "decisive_covered": 50, "units_spent": 40,
}


@pytest.mark.parametrize(("delta", "gates", "expected", "reason"), [
    ({"wrong_accusations": 3}, {"tests_pass": False}, "REJECT", "Tests failed"),
    ({"wrong_accusations": 3, "proof_unsupported": 2}, {}, "REJECT", "Wrong accusations"),
    ({"proof_unsupported": 2, "wrongly_cleared": 4}, {}, "REJECT", "Unsupported"),
    ({"wrongly_cleared": 4}, {"portability_pass": False}, "REJECT", "Wrongly cleared"),
    ({"examined": 9}, {}, "REJECT", "Wrongly cleared"),
    ({"decisive_covered": 49}, {"detector_losses": ["expense"], "portability_pass": False}, "REJECT", "detector"),
    ({"decisive_covered": 49}, {"portability_pass": False}, "REJECT", "portability"),
    ({"decisive_covered": 49, "found_culprits": 21}, {}, "REJECT", "coverage"),
    ({"found_culprits": 21, "units_spent": 45}, {}, "ACCEPT", "recall at the cap rose"),
    ({"units_spent": 39}, {}, "ACCEPT", "fewer units"),
    ({"found_culprits": 19, "units_spent": 39}, {}, "NEUTRAL", "No qualifying"),
    ({"wrong_accusations": 0}, {}, "NEUTRAL", "No qualifying"),
    ({"wrongly_cleared": 2, "unresolved_at_cap": 1}, {}, "NEUTRAL", "No qualifying"),
    ({"wrongly_cleared": 2, "unresolved": 2, "found_culprits": 21}, {}, "REJECT", "Wrongly cleared"),
    ({}, {}, "NEUTRAL", "No qualifying"),
])
def test_verdict_order(delta, gates, expected, reason):
    """Apply rejection precedence and require a recall or budget improvement."""
    result, why = verdict({**BASELINE, **delta}, BASELINE, **{"tests_pass": True, **gates})
    assert result == expected and reason in why


def test_agreement_counts_found_overlap_and_both_missed():
    """Found overlap distinguishes meaningful agreement from joint misses."""
    case = {"generator": "core", "seed": 101, "planted_culprits": 5, "wrong_accusations": 0}
    score = agreement(
        [{**case, "found_schemes": [{"scheme_id": "a"}, {"scheme_id": "b"}]}],
        [{**case, "found_schemes": [{"scheme_id": "a"}, {"scheme_id": "c"}]}],
    )
    assert (score["schemes_agreed"], score["found_by_both"], score["found_by_either"]) == (3, 1, 3)


def test_judge_resumes_after_push_without_rescoring(tmp_path, monkeypatch):
    """A saved merge SHA records success if the process died right after pushing."""
    branch, head, baseline = judge_box.HILL_REF_PREFIX + "fix", "a" * 40, "b" * 40
    rebased = "c" * 40
    main = [baseline]
    attempts = []
    pushes = []

    def fake_accept(*args):
        """Claim the same tested revision on every call."""
        attempts.append(args)
        return {"verdict": "ACCEPT", "merge_sha": rebased, "baseline": baseline, "reason": "ok"}

    def fake_git(*args, **kwargs):
        """Simulate a push that succeeded remotely just before the local process exited."""
        if args[0] == "push":
            pushes.append(args[2])
            main[0] = rebased
            raise KeyboardInterrupt
        return SimpleNamespace(returncode=0, stdout=head)

    monkeypatch.setattr(judge_box, "resolve", lambda ref: main[0])
    monkeypatch.setattr(judge_box, "is_ancestor", lambda a, b: (a, b) in {(baseline, rebased), (rebased, rebased)})
    monkeypatch.setattr(judge_box, "accept_head", fake_accept)
    monkeypatch.setattr(judge_box, "git", fake_git)
    with pytest.raises(KeyboardInterrupt):
        judge_box.judge_head(branch, head, tmp_path, 1)
    judge_box.judge_head(branch, head, tmp_path, 1)
    judge_box.judge_head(branch, head, tmp_path, 1)
    assert len(attempts) == 1
    assert pushes == [f"{rebased}:refs/heads/main"]
    assert json.loads(next(tmp_path.glob("*.json")).read_text())["done"] is True


def test_judge_does_not_retry_a_neutral_head(tmp_path, monkeypatch):
    """Repeated polls skip a head with a completed non-merging verdict."""
    attempts = []
    monkeypatch.setattr(judge_box, "resolve", lambda ref: "base")
    monkeypatch.setattr(judge_box, "is_ancestor", lambda a, b: False)

    def fake_accept(*args):
        """Return neutral without accessing Git or the hub."""
        attempts.append(args)
        return {"verdict": "NEUTRAL", "reason": "No qualifying improvement."}

    monkeypatch.setattr(judge_box, "accept_head", fake_accept)
    for _ in range(2):
        judge_box.judge_head("origin/hill/test", "test-head", tmp_path, 1)
    assert len(attempts) == 1


def test_judge_only_dispatches_exact_trusted_heads(tmp_path, monkeypatch):
    """A new head on the same branch requires its own authorization before execution."""
    branch = judge_box.HILL_REF_PREFIX + "reviewed"
    trusted, replacement = "a" * 40, "b" * 40
    remote_heads = [f"{branch} {trusted}"]
    dispatched = []

    def fake_git(command, *_):
        """Supply each fetch with the current remote snapshot."""
        return SimpleNamespace(stdout=remote_heads[0] if command == "for-each-ref" else "")

    monkeypatch.setattr(judge_box, "git", fake_git)
    monkeypatch.setattr(judge_box, "judge_head", lambda *args: dispatched.append(args))
    judge_box.scan_branches(tmp_path, 1, set())
    judge_box.scan_branches(tmp_path, 1, {trusted})
    remote_heads[0] = f"{branch} {replacement}"
    judge_box.scan_branches(tmp_path, 1, {trusted})

    assert dispatched == [(branch, trusted, tmp_path, 1)]


def test_holdout_report_has_totals_only(tmp_path, monkeypatch):
    """Per-case evidence stays out of the hold-out JSON."""
    from forensics.gym import run_suite

    monkeypatch.setattr(run_suite, "EXTERNAL_HOLDOUT", tmp_path)
    monkeypatch.setattr(run_suite, "git_commit", lambda _: "test-sha")

    def fake_score(task):
        """Return an identifiable private field that must never enter the report."""
        generator, seed, *_ = task
        return {
            "score": {"generator": generator, "seed": seed, "found_culprits": 1,
                      "planted_culprits": 3, "secret": "private benchmark output"},
            "decisions": {"candidate_name": "private benchmark output"},
        }

    monkeypatch.setattr(run_suite, "score_case", fake_score)
    card, _ = run_suite.evaluate("holdout", "final", "fast", 2)
    assert card["totals"]["found_culprits"] == 6
    assert "cases" not in card and "generators" not in card
    assert "private benchmark output" not in json.dumps(card)


def test_external_grade_has_separate_usage(tmp_path):
    """The bridge invokes its official scripts using temporary usage and strict JSON grading."""
    from forensics.gym.external import ExternalCaseAPI

    mock_dir = tmp_path / "blind"
    mock_dir.mkdir()
    (mock_dir / "pbc.py").write_text('''
import json
from pathlib import Path
USAGE = "mock-write-must-be-redirected"
def main(args):
    if args == ["--usage"]:
        print(json.dumps({"metered_units": int(Path(USAGE).exists())}))
    elif args[0] == "--get":
        assert Path(USAGE).exists()
        print("held evidence", end="")
    else:
        Path(USAGE).write_text("metered")
        print(json.dumps({"documents": [{"document_id": "d-1", "content_type": "text/plain",
                                         "local_path": "opaque", "filename": "memo.txt"}],
                          "unavailable": [{"reference": "entry-2"}]}))
    return 0
''', encoding="utf-8")
    (mock_dir / "grade.py").write_text('''
import json
from pathlib import Path
USAGE = "mock-write-must-be-redirected"
def main(args):
    assert args[1:] == ["--json"]
    assert Path(USAGE).read_text() == "metered"
    assert json.loads(Path(args[0]).read_text())[0]["document_ids"] == ["d-1"]
    print(json.dumps({"recall_band": "15%", "fp_band": "0"}))
    return 0
''', encoding="utf-8")
    api = ExternalCaseAPI(mock_dir, tmp_path / "state")
    assert api.get_usage() == {"metered_units": 0}
    status, payload = api.post_pbc({"transaction_ids": ["entry-1", "entry-2"]}, idempotency_key="abc")
    assert status == 200
    assert "local_path" not in payload["documents"][0]
    assert payload["unavailable"][0]["source"] == "entry-2"
    assert api.get_document("d-1")[:2] == (200, b"held evidence")
    assert api.get_usage() == {"metered_units": 1}
    assert api.post_accuse({"document_ids": ["d-1"]})[1]["correct"] is None
    assert api.build_case_score()["recall_band"] == "15%"
    assert not (mock_dir / ".pbc_usage.json").exists()


def test_docparse_fast_uses_held_provenance_and_active_actor(monkeypatch):
    """A structured signal can support a proposed accusation only with held evidence."""
    from forensics.gym import fast
    from pbc_ai.docparse import PersonRef
    from pbc_ai.practice_loop import StaffAndPolicyIndex

    staff = StaffAndPolicyIndex({"staff": [{"Name": "Taylor Roe", "Person ID": "p-10", "Employee no": "102"}]})
    actor = PersonRef("Taylor Roe", "p-10", "102")
    cited = SimpleNamespace(document_id="doc-held")
    signal = SimpleNamespace(implicated_people=(actor,), supporting_facts=(cited,), summary="Bank routing override.")
    role = SimpleNamespace(has_active_role=True)
    analysis = SimpleNamespace(
        person_profile=lambda **_: role, incriminating_signals=lambda: [signal],
    )
    monkeypatch.setattr(fast, "analyze_bundle", lambda *_, **__: analysis)
    investigator = fast.FastInvestigator(None)
    docs = [{"document_id": "doc-held", "transaction_id": PLANTED}]
    decide = investigator.evaluate_lead
    decision, reader, _ = decide(documents=docs, staff_index=staff, can_pull_more=True)
    assert reader == "docparse"
    assert decision.decision == "accuse"
    assert decision.culprit_employee_id == "102"
    assert decision.proving_or_clearing_document_ids == ["doc-held"]

    cited.document_id = "doc-never-received"
    decision, _, _ = decide(documents=docs, staff_index=staff, can_pull_more=True)
    assert decision.decision == "need_more"


def test_proof_grade_keeps_organizer_response_shape(contract_case):
    """Proving types must be granted and tied to a cited scheme entry."""
    api = contract_case
    _, routine = api.post_pbc({"transaction_ids": [BACKGROUND]})
    _, planted = api.post_pbc({"transaction_ids": [PLANTED]})
    held_routine = routine["documents"][0]["document_id"]
    held_proof, held_receipt = (document["document_id"] for document in planted["documents"])
    payload = {"name": "Taylor Roe", "employee_id": "102", "transaction_ids": [PLANTED],
               "reasoning": "Documentary records connect the actor to this financial journal entry."}

    assert api.post_accuse({**payload, "document_ids": ["unreceived"]})[0] == 422
    status, response = api.post_accuse({**payload, "document_ids": [held_routine]})
    assert status == 200 and response["correct"] is True and response["found"] == 1
    assert "grade" not in response
    score = api.build_case_score()
    assert score["accusations"][0]["grade"] == "correct_without_proof"
    assert score["correct_without_proof"] == 1 and score["found_culprits"] == 0

    grade, _ = api.grade_accusation({**payload, "document_ids": [held_receipt]}, api._granted_docs)
    assert grade == "correct_without_proof"

    grade, scheme = api.grade_accusation({**payload, "document_ids": [held_proof]}, api._granted_docs)
    assert grade == "correct_with_proof" and scheme["person"] == payload["name"]
    grade, _ = api.grade_accusation(
        {**payload, "name": "Someone Else", "employee_id": "901", "document_ids": [held_proof]}, api._granted_docs,
    )
    assert grade == "wrong"


def test_right_person_without_their_entries_counts_as_wrong(contract_case):
    """The organizer answers 'Not established' when no cited entry is the culprit's; the scorecard must agree."""
    api = contract_case
    _, routine = api.post_pbc({"transaction_ids": [BACKGROUND]})
    api.post_pbc({"transaction_ids": [PLANTED]})
    payload = {"name": "Taylor Roe", "employee_id": "102", "transaction_ids": [BACKGROUND],
               "document_ids": [routine["documents"][0]["document_id"]],
               "reasoning": "Documentary records connect the actor to this financial journal entry."}
    status, response = api.post_accuse(payload)
    assert status == 200 and response["correct"] is False
    score = api.build_case_score()
    assert score["accusations"][0]["grade"] == "wrong"
    assert score["wrong_accusations"] == 1 and score["correct_without_proof"] == 0 and score["found_culprits"] == 0


def test_declared_generator_routine_renderer(contract_case, monkeypatch):
    """Use the generator's authored bundle for a missing static entry."""
    from forensics.gym import case_loader

    root = contract_case.case_dir
    metadata = case_loader.read_json(root / "case.json")
    metadata["routine_renderer"] = "forensics.gym.generators.inject.routine_renderer:render_routine_bundle"
    write_json(root / "case.json", metadata)
    calls = []

    def render(entry, directory):
        """Return a distinctive routine artifact from the public interface."""
        calls.append((entry, directory))
        return [("routine.txt", "text/plain", "routine_memo", b"Ordinary accounting review.")]

    monkeypatch.setattr(case_loader, "import_module", lambda name: SimpleNamespace(render_routine_bundle=render))
    api = LocalCorteaAPI(root)
    status, ready = api.post_pbc({"transaction_ids": [BACKGROUND]})
    assert status == 200 and ready["documents"][0]["filename"] == "routine.txt"
    assert calls == [(BACKGROUND, root)]
    assert api.get_usage()["metered_units"] == 1


def test_routine_renderer_may_return_document_dicts(contract_case, monkeypatch):
    """A generator may return routine documents as dicts with filename, mime_type, document_type and content."""
    from forensics.gym import case_loader

    def render(entry, directory):
        """Return one routine document in the dict shape the patterns generator uses."""
        return [{"filename": "routine.csv", "mime_type": "text/csv", "document_type": "journal_voucher",
                 "content": b"Account,Debit,Credit", "sha256": "ignored"}]

    monkeypatch.setattr(case_loader, "import_module", lambda name: SimpleNamespace(render_routine_bundle=render))
    api = LocalCorteaAPI(contract_case.case_dir)
    status, ready = api.post_pbc({"transaction_ids": [BACKGROUND]})
    assert status == 200 and ready["documents"][0]["filename"] == "routine.csv"


def test_unit_cap_trims_batch_then_stops_requests(contract_case, tmp_path, monkeypatch):
    """Stop by units rather than request count and never issue the over-cap entry."""
    from forensics.gym import adapter
    from pbc_ai.cortea_client import CorteaAPIError

    (contract_case.case_dir / "records").mkdir()
    lead = {"lead_id": "lead", "planned": [PLANTED, BACKGROUND]}
    scan = {"leads": [lead]}
    original_post = contract_case.post_pbc
    requested = []

    def traced_post(body, **kwargs):
        """Track transport requests reaching the metered API."""
        requested.extend(body["transaction_ids"])
        return original_post(body, **kwargs)

    def scan_stub(_):
        """Provide the scanner's normal saved lead output."""
        write_json(adapter.run_scan.RAW_DATA_DIR / "practice_leads.json", scan)
        return scan

    def run_stub(*, client_factory, **_):
        """Exercise the wrapped production client at and after the cap."""
        selection = adapter.practice_loop._pick_initial_entries(lead, 3)
        assert selection == [PLANTED]
        with client_factory(dataset="practice", cache_root=tmp_path / "client") as client:
            client.request_pbc(selection, confirm_live=True)
            with pytest.raises(CorteaAPIError, match="document-unit cap"):
                client.request_pbc([BACKGROUND], confirm_live=True)
        return {"outcomes_by_lead": {}}

    monkeypatch.setattr(contract_case, "post_pbc", traced_post)
    monkeypatch.setattr(adapter.run_scan, "run_zero_pbc_scan", scan_stub)
    monkeypatch.setattr(adapter.practice_loop, "run_practice_loop", run_stub)
    monkeypatch.setattr(adapter.practice_loop, "_pick_initial_entries", lambda item, _: item["planned"])
    score, _, _ = adapter.run_practice_loop_on_gym_case(
        case_dir=contract_case.case_dir, eval_work_dir=tmp_path / "eval",
        mode="fast", document_cap=1, api=contract_case,
    )
    assert requested == [PLANTED]
    assert score["units_spent"] == 1 and score["unresolved_at_cap"] == 1
