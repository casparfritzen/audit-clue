"""Offline tests for promotion metrics, guard ordering and blind result minimization."""

from types import SimpleNamespace

from forensics.gym.accept import silent_regressions
from forensics.gym.metrics import decisive_coverage, detector_metrics, dispositions, planned_entries, supported_actor
from forensics.gym.portability import same_schemes
from forensics.gym.run_suite import aggregate


def test_plan_is_unique_and_coverage_uses_proving_types():
    """Only the first twenty unique planned entries with matching proof count."""
    leads = [{"planned": ["e0", f"e{i}"]} for i in range(24)]
    plan = planned_entries(leads, lambda lead, _: lead["planned"], 3)
    assert plan == [f"e{i}" for i in range(20)]
    schemes = [
        {"entry_numbers": [entry], "proving_document_types": ["wire"]}
        for entry in ("e1", "e19", "e20")
    ]
    assert decisive_coverage(
        schemes, plan, lambda entry: [{"document_type": "receipt" if entry == "e19" else "wire"}],
    ) == 1


def test_dispositions_recover_without_crediting_pending():
    """Separate true recovery, wrongly closed, cap-pending and unexamined schemes."""
    schemes = [{"scheme_id": letter, "entry_numbers": [letter]} for letter in "abcd"]
    outcomes = {
        "1": {"verdict": "cleared", "entries_pulled": ["a", "b"]},
        "2": {"verdict": "accused_correct", "entries_pulled": ["a"], "accusation_id": "proof"},
        "3": {"verdict": "need_more", "entries_pulled": ["c"]},
    }
    score = dispositions(schemes, "abc", outcomes,
                         [{"accusation_id": "proof", "proven_scheme_id": "a"}], True)
    assert score == dict(examined=3, wrongly_cleared=1, never_examined=1,
                         unresolved=1, unresolved_at_cap=1, recovered=1)


def test_proof_needs_held_entry_and_unique_actor(monkeypatch):
    """A passive, missing, off-entry or ambiguous observation provides no proof."""
    from forensics.gym import metrics
    from pbc_ai import docparse

    match = SimpleNamespace(person=docparse.PersonRef("Morgan Roe"), has_active_role=True)
    profiles = {"one": match}
    reader = SimpleNamespace(PersonRef=docparse.PersonRef, analyze_bundle=lambda _: SimpleNamespace(people=profiles))
    monkeypatch.setattr(metrics, "proof_reader", lambda: reader)
    acc = {"name": "Morgan Roe", "document_ids": ["d"], "transaction_ids": ["entry"]}
    held = {"d": {"entry_number": "entry", "document_type": "claim_form", "content": b"test"}}
    assert supported_actor(acc, held)
    assert not supported_actor(acc, {})
    profiles["two"] = match
    assert not supported_actor(acc, held)
    del profiles["two"]
    match.has_active_role = False
    assert not supported_actor(acc, held)
    match.has_active_role = True
    held["d"]["entry_number"] = "other"
    assert not supported_actor(acc, held)


def test_native_detector_profile_and_per_case_loss():
    """Native rows take precedence, and a loss on one case matters even if another emits."""
    raw = {"data_profile": {"detectors": {"ap": {"rows_matched": 5, "leads_produced": 2}}}}
    assert detector_metrics(raw, {}) == {"ap": {"rows_examined": 5, "leads_produced": 2}}
    baseline = [{"generator": "core", "seed": i, "detectors": detector_metrics(raw, {})} for i in (1, 2)]
    candidate = [{**baseline[0], "detectors": {}}, baseline[1]]
    assert silent_regressions(candidate, baseline) == [{"generator": "core", "seed": 1, "detector": "ap"}]


def test_aggregate_rates_are_weighted_and_empty_claims_are_explicit():
    """Use case counts over their denominators and preserve the no-claim distinction."""
    stats = aggregate([
        {"examined": 3, "wrongly_cleared": 1, "found_culprits": 1, "planted_culprits": 4,
         "decisive_covered": 2, "detectors": {"empty": {"leads_produced": 0}}},
        {"examined": 1, "planted_culprits": 6, "decisive_covered": 1},
    ])
    assert stats["proof_quality"] == "no claims"
    assert stats["wrongly_cleared_rate"] == 0.25
    assert stats["recall_at_cap"] == 0.1
    assert stats["decisive_entry_coverage"] == 0.3
    assert stats["detectors_silent_on_all_cases"] == ["empty"]


def test_portability_compares_exact_scheme_set():
    """Equal counts cannot hide a changed scheme, and empty sets supply no evidence."""
    a = {"found_schemes": [{"scheme_id": "a"}]}
    assert same_schemes(a, a)
    assert not same_schemes(a, {"found_schemes": [{"scheme_id": "other"}]})
    assert not same_schemes({"found_schemes": []}, {"found_schemes": []})


def test_missing_variant_builder_fails_closed(tmp_path, monkeypatch):
    """An unavailable portability tool must never produce an approval."""
    from forensics.gym import portability

    monkeypatch.setattr(portability, "PROJECT_ROOT", tmp_path)
    report = portability.check_portability(tmp_path, tmp_path, tmp_path, "fast", 45)
    assert report["passed"] is False and "builder is unavailable" in report["reason"]


def test_judge_rechecks_old_acceptance_receipts(tmp_path, monkeypatch):
    """A prior policy's pending acceptance cannot bypass the new gates."""
    import json

    from forensics.gym import judge_box

    branch, head, baseline = "refs/remotes/origin/hill/change", "candidate", "main"
    receipt = tmp_path / f"{judge_box.label_key(branch)}-{head}.json"
    receipt.write_text(json.dumps({"verdict": "ACCEPT", "baseline": baseline, "merge_sha": "stale"}))
    calls = []

    def reject(*args):
        """Run the new gate and reject the previously accepted candidate."""
        calls.append(args)
        return {"verdict": "REJECT", "reason": "Portability failed."}

    monkeypatch.setattr(judge_box, "resolve", lambda _: baseline)
    monkeypatch.setattr(judge_box, "is_ancestor", lambda *_: False)
    monkeypatch.setattr(judge_box, "accept_head", reject)
    judge_box.judge_head(branch, head, tmp_path, 1)
    saved = json.loads(receipt.read_text())
    assert len(calls) == 1
    assert saved["verdict"] == "REJECT" and saved["policy"] == judge_box.JUDGE_POLICY_VERSION
