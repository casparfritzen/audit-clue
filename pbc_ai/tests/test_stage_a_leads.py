"""Offline tests for `pbc_ai.stage_a_leads` (opt-in ClickHouse Stage A leads in the Final scan).

Overview:
    Uses a fake ClickHouse client and a fake miner, so no test opens a network
    connection. Covers lead mapping, dedupe/promotion by Entry number, 1:1
    interleave order, every fallback path, and the `scan` -> `plan` wiring.
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

import pytest

from pbc_ai import stage_a_leads
from pbc_ai.config import load_final_config
from pbc_ai.final_run import run_plan_stage, run_scan_stage
from pbc_ai.stage_a_leads import (
    STAGE_A_SOURCE,
    apply_stage_a_leads,
    merge_stage_a_leads,
    stage_a_enabled,
)
from pbc_ai.tests.test_final_run import _build_fixture_dataset


class _Result:
    """Minimal stand-in for `clickhouse_connect` query results."""

    def __init__(self, rows: list[tuple[Any, ...]]) -> None:
        self.result_rows = rows


class FakeClickHouseClient:
    """Fake ClickHouse client: returns a fixed ledger row count or raises on every query."""

    def __init__(self, row_count: int = 0, *, error: Exception | None = None) -> None:
        self.row_count = row_count
        self.error = error
        self.queries: list[tuple[str, dict[str, Any]]] = []

    def query(self, sql: str, parameters: dict[str, Any] | None = None) -> _Result:
        """Record the query, then raise the configured error or return the row count."""
        self.queries.append((sql, dict(parameters or {})))
        if self.error is not None:
            raise self.error
        return _Result([(self.row_count,)])


def _candidate(lead_id: str, diag: str, *, backup: str | None = None, extra: list[str] | None = None,
               family: str = "F1_test", signal: float = 97.0) -> dict[str, Any]:
    """Build one miner portfolio candidate (same keys as `asdict(SchemeCandidate)`)."""
    return {
        "lead_id": lead_id,
        "family": family,
        "title": f"{family} {lead_id}",
        "entity": f"Entity {lead_id}",
        "signal_strength": signal,
        "exposure": 1234.5,
        "entry_count": 1 + len(extra or []),
        "diagnostic_entry": diag,
        "backup_entry": backup,
        "rationale": f"why {lead_id}",
        "expected_proving_docs": ("entry_change_history",),
        "metadata": {"entries": list(extra or [])},
    }


def _mined(*cands: dict[str, Any]) -> dict[str, Any]:
    """Wrap candidates in the `mine_schemes_clickhouse` return shape."""
    return {"dataset": "fixture", "engine": "clickhouse_cloud", "runtime_seconds": 0.1,
            "portfolio": list(cands), "auto_clears": []}


def _lead(lead_id: str, *diag: str) -> dict[str, Any]:
    """Build a minimal detector/reconciler lead."""
    return {"lead_id": lead_id, "diagnostic_transaction_ids": list(diag), "all_transaction_ids": list(diag),
            "typologies": ["detector"], "evoi_score": 80.0}


def _sa(lead_id: str, *diag: str) -> dict[str, Any]:
    """Build a minimal mapped Stage A lead."""
    return {"lead_id": lead_id, "source": STAGE_A_SOURCE, "diagnostic_transaction_ids": list(diag),
            "all_transaction_ids": list(diag)}


class _Cfg:
    """Config stand-in exposing only what `resolve_stage_a_dataset` reads."""

    dataset = "practice"
    local_case_dir = None


# ---------------------------------------------------------------------------
# Merge, dedupe, ordering
# ---------------------------------------------------------------------------


def test_merge_dedupes_by_entry_and_promotes_covering_lead() -> None:
    """A Stage A lead fully covered by an existing lead promotes that lead instead of adding a duplicate."""
    existing = [_lead("A", "E1", "E2"), _lead("B", "E3"), _lead("C", "E4")]
    stage_a = [_sa("S1", "X1"), _sa("S2", "E4"), _sa("S3", "E3", "X3")]

    merged, counts = merge_stage_a_leads(existing, stage_a)

    assert [m["lead_id"] for m in merged] == ["S1", "A", "C", "B", "S3"]
    assert [m["rank"] for m in merged] == [1, 2, 3, 4, 5]
    assert merged[2]["stage_a_corroborated_by"] == "S2"
    assert counts == {"stage_a_leads": 3, "added": 2, "corroborated_existing": 1, "skipped_duplicate": 0}
    assert "rank" not in existing[0]  # inputs are not mutated


def test_promoted_lead_keeps_its_higher_position() -> None:
    """Promotion never moves an existing lead later than its original slot."""
    existing = [_lead("A", "E1"), _lead("B", "E2")]
    stage_a = [_sa("S1", "X1"), _sa("S2", "X2"), _sa("S3", "E1")]

    merged, _ = merge_stage_a_leads(existing, stage_a)

    assert [m["lead_id"] for m in merged] == ["S1", "A", "S2", "B"]


def test_interleave_appends_tail_when_one_source_runs_out() -> None:
    """Interleave is 1:1 starting with Stage A; the longer list's tail follows in order."""
    existing = [_lead(f"D{i}", f"E{i}") for i in range(4)]
    stage_a = [_sa("S0", "X0")]

    merged, _ = merge_stage_a_leads(existing, stage_a)

    assert [m["lead_id"] for m in merged] == ["S0", "D0", "D1", "D2", "D3"]


def test_second_stage_a_lead_on_same_owner_is_skipped() -> None:
    """Two Stage A leads covered by the same existing lead promote it once."""
    merged, counts = merge_stage_a_leads([_lead("A", "E1", "E2")], [_sa("S1", "E1"), _sa("S2", "E2")])

    assert [m["lead_id"] for m in merged] == ["A"]
    assert counts["corroborated_existing"] == 1 and counts["skipped_duplicate"] == 1


def test_apply_maps_miner_output_to_plan_shape() -> None:
    """Miner candidates become leads with the fields `plan` and `investigate` read."""
    client = FakeClickHouseClient(row_count=100)
    mined = _mined(_candidate("L-1", "E9", backup="E8", extra=["E7"]), _candidate("L-2", "E1"))
    existing = [_lead("lead-001", "E1")]

    merged, info = apply_stage_a_leads(
        _Cfg(), existing, ledger_rows=100, verbose=False,
        miner=lambda ds, db: mined, client_factory=lambda: client,
    )

    assert info["status"] == "ok" and info["added"] == 1 and info["corroborated_existing"] == 1
    assert client.queries[0][1] == {"ds": "practice"}
    first = merged[0]
    assert first["lead_id"] == "L-1" and first["source"] == STAGE_A_SOURCE
    assert first["diagnostic_transaction_ids"] == ["E9", "E8"]
    assert first["all_transaction_ids"] == ["E9", "E8", "E7"]
    assert first["recommended_pbc"]["entry_number"] == "E9"
    assert first["primary_person"] is None and first["candidate_actors"] == []
    assert first["typologies"] == ["F1_test"] and first["evoi_score"] == 97.0
    assert merged[1]["lead_id"] == "lead-001" and merged[1]["stage_a_corroborated_by"] == "L-2"


# ---------------------------------------------------------------------------
# Fallbacks: Stage A must never stop the scan
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("client_factory", "miner", "reason_part"),
    [
        (lambda: FakeClickHouseClient(error=ConnectionError("unreachable")), None, "ConnectionError"),
        (lambda: (_ for _ in ()).throw(RuntimeError("CLICKHOUSE_HOST is not set")), None, "CLICKHOUSE_HOST"),
        (lambda: FakeClickHouseClient(row_count=0), None, "not ingested"),
        (lambda: FakeClickHouseClient(row_count=99), None, "local ledger has 100"),
        (lambda: FakeClickHouseClient(row_count=100), lambda ds, db: (_ for _ in ()).throw(ValueError("bad sql")),
         "bad sql"),
    ],
    ids=["unreachable", "no-credentials", "not-ingested", "row-mismatch", "miner-error"],
)
def test_apply_falls_back_to_existing_leads(client_factory, miner, reason_part, capsys) -> None:
    """Every failure prints one [STAGE-A] line and returns the existing leads unchanged."""
    existing = [_lead("lead-001", "E1"), _lead("lead-002", "E2")]

    merged, info = apply_stage_a_leads(
        _Cfg(), existing, ledger_rows=100, verbose=False,
        miner=miner or (lambda ds, db: pytest.fail("miner must not run")), client_factory=client_factory,
    )

    assert merged == existing
    assert info["status"] == "fallback" and reason_part in info["reason"]
    out_lines = [ln for ln in capsys.readouterr().out.splitlines() if ln.startswith("[STAGE-A]")]
    assert len(out_lines) == 1 and "fallback to detector-only leads" in out_lines[0]


def test_apply_falls_back_on_miner_timeout() -> None:
    """A miner slower than the timeout is abandoned and the scan continues."""
    def slow_miner(ds: str, db: str | None) -> dict[str, Any]:
        time.sleep(2)
        return _mined(_candidate("L-1", "E9"))

    merged, info = apply_stage_a_leads(
        _Cfg(), [_lead("lead-001", "E1")], ledger_rows=5, verbose=False,
        miner=slow_miner, client_factory=lambda: FakeClickHouseClient(row_count=5), timeout_s=0.05,
    )

    assert [m["lead_id"] for m in merged] == ["lead-001"]
    assert info["status"] == "fallback" and "TimeoutError" in info["reason"]


def test_real_miner_falls_back_when_its_client_fails(monkeypatch) -> None:
    """The real `mine_schemes_clickhouse` path falls back when its own ClickHouse client errors."""
    import evals.scheme_miner as scheme_miner

    monkeypatch.setattr(
        scheme_miner, "get_clickhouse_client",
        lambda **_: FakeClickHouseClient(error=ConnectionError("network down")),
    )
    merged, info = apply_stage_a_leads(
        _Cfg(), [_lead("lead-001", "E1")], ledger_rows=10, verbose=False,
        client_factory=lambda: FakeClickHouseClient(row_count=10),
    )

    assert [m["lead_id"] for m in merged] == ["lead-001"]
    assert info["status"] == "fallback" and "network down" in info["reason"]


def test_stage_a_enabled_reads_flag_and_env(monkeypatch) -> None:
    """The flag or a truthy `AUDIT_CLUE_STAGE_A` turns Stage A on; default is off."""
    monkeypatch.delenv("AUDIT_CLUE_STAGE_A", raising=False)
    assert stage_a_enabled(False) is False
    assert stage_a_enabled(True) is True
    monkeypatch.setenv("AUDIT_CLUE_STAGE_A", "1")
    assert stage_a_enabled(False) is True
    monkeypatch.setenv("AUDIT_CLUE_STAGE_A", "0")
    assert stage_a_enabled(False) is False


# ---------------------------------------------------------------------------
# final_run wiring: scan -> plan
# ---------------------------------------------------------------------------


def test_scan_default_off_never_touches_clickhouse(tmp_path: Path, monkeypatch) -> None:
    """Without the flag or env, the scan never calls the Stage A adapter."""
    monkeypatch.delenv("AUDIT_CLUE_STAGE_A", raising=False)
    monkeypatch.setattr(stage_a_leads, "apply_stage_a_leads", lambda *a, **k: pytest.fail("Stage A ran"))
    raw_dir = tmp_path / "raw_data"
    _build_fixture_dataset(raw_dir, "final")
    cfg = load_final_config(dataset="final", raw_data_dir=raw_dir, state_dir=tmp_path / "state")

    scan = run_scan_stage(cfg, verbose=False)

    assert "stage_a" not in scan


def test_scan_with_stage_a_puts_its_top_entry_first_in_plan(tmp_path: Path, monkeypatch) -> None:
    """With `stage_a=True`, Stage A's top diagnostic entry becomes the first planned unit."""
    raw_dir = tmp_path / "raw_data"
    _build_fixture_dataset(raw_dir, "final")
    cfg = load_final_config(dataset="final", raw_data_dir=raw_dir, state_dir=tmp_path / "state")
    baseline = run_scan_stage(cfg, verbose=False)
    baseline_diag = {tx for lead in baseline["leads"] for tx in lead.get("diagnostic_transaction_ids") or []}
    target = next(f"GJ-2026-000000{i}" for i in range(4, 0, -1) if f"GJ-2026-000000{i}" not in baseline_diag)

    client = FakeClickHouseClient(row_count=int(baseline["ledger_rows"]))
    monkeypatch.setattr(stage_a_leads, "_default_client_factory", lambda: client)
    monkeypatch.setattr(stage_a_leads, "_default_miner", lambda ds, db: _mined(_candidate("L-top", target)))

    scan = run_scan_stage(cfg, verbose=False, stage_a=True)
    plan = run_plan_stage(cfg, verbose=False)

    assert scan["stage_a"]["status"] == "ok" and scan["stage_a"]["dataset"] == "final"
    assert scan["leads"][0]["lead_id"] == "L-top"
    assert plan["items"][0]["first_entry"] == target
    assert plan["items"][0]["estimated_first_pull_units"] == 1


def test_scan_with_stage_a_survives_clickhouse_outage(tmp_path: Path, monkeypatch) -> None:
    """An unreachable ClickHouse leaves the scan output identical to detector-only leads."""
    raw_dir = tmp_path / "raw_data"
    _build_fixture_dataset(raw_dir, "final")
    cfg = load_final_config(dataset="final", raw_data_dir=raw_dir, state_dir=tmp_path / "state")
    baseline_ids = [lead["lead_id"] for lead in run_scan_stage(cfg, verbose=False)["leads"]]

    monkeypatch.setattr(
        stage_a_leads, "_default_client_factory",
        lambda: FakeClickHouseClient(error=OSError("Name or service not known")),
    )
    scan = run_scan_stage(cfg, verbose=False, stage_a=True)

    assert [lead["lead_id"] for lead in scan["leads"]] == baseline_ids
    assert scan["stage_a"]["status"] == "fallback"


# --- Regression tests from the pre-landing review (approval guard, caution, IDs, timeouts, stale data) ---


def test_approval_family_keeps_shortlist_bystander_warning() -> None:
    """An F11 Stage A lead maps to `sod_self_approval`, so `_approval_only_warning` still fires for approvers."""
    from pbc_ai.config import FINAL_APPROVAL_ONLY_TYPOLOGIES
    from pbc_ai.final_run import _approval_only_warning
    from pbc_ai.stage_a_leads import STAGE_A_TYPOLOGY_MAP, map_stage_a_lead

    lead = map_stage_a_lead(
        {"lead_id": "L-f11", "typologies": ["F11_undelegated_sod"], "diagnostic_transaction_ids": ["E1"]}, {}
    )
    assert lead["typologies"] == ["sod_self_approval"] and lead["stage_a_family"] == "F11_undelegated_sod"
    assert _approval_only_warning({"typologies": lead["typologies"], "actor_roles": ["approver"]}) is not None
    assert set(STAGE_A_TYPOLOGY_MAP.values()) <= FINAL_APPROVAL_ONLY_TYPOLOGIES


def test_stage_a_lead_carries_nameless_caution() -> None:
    """Every Stage A lead carries the ledger-names caution, and the caution names nobody."""
    from pbc_ai.stage_a_leads import STAGE_A_LEDGER_NAMES_CAUTION, map_stage_a_lead

    lead = map_stage_a_lead(
        {"lead_id": "L-x", "title": "Undelegated self-approved GJ entries (Nora S. Keston)",
         "typologies": ["F11_undelegated_sod"], "diagnostic_transaction_ids": ["E1"]}, {}
    )
    assert lead["ap_clerk_trap_warning"] == STAGE_A_LEDGER_NAMES_CAUTION
    assert "Keston" not in STAGE_A_LEDGER_NAMES_CAUTION and "Preparer " not in STAGE_A_LEDGER_NAMES_CAUTION


def test_corroborate_only_when_one_existing_lead_holds_all_entries() -> None:
    """A Stage A lead spanning two existing leads is added as its own lead, not folded into the first."""
    existing = [_lead("lead-001", "E1"), _lead("lead-002", "E2")]
    stage_a = [{"lead_id": "L-span", "diagnostic_transaction_ids": ["E1", "E2"], "all_transaction_ids": ["E1", "E2"]}]
    merged, counts = merge_stage_a_leads(existing, stage_a)
    assert counts["added"] == 1 and counts["corroborated_existing"] == 0
    assert "L-span" in [m["lead_id"] for m in merged]


def test_renamed_stage_a_ids_stay_unique() -> None:
    """Repeated ID collisions never produce duplicate lead IDs."""
    existing = [_lead("L-x", "E1"), _lead("L-x-sa", "E2")]
    stage_a = [
        {"lead_id": "L-x", "diagnostic_transaction_ids": ["E8"], "all_transaction_ids": ["E8"]},
        {"lead_id": "L-x", "diagnostic_transaction_ids": ["E9"], "all_transaction_ids": ["E9"]},
    ]
    merged, _ = merge_stage_a_leads(existing, stage_a)
    ids = [m["lead_id"] for m in merged]
    assert len(ids) == len(set(ids))


def test_timeout_env_is_clamped(monkeypatch) -> None:
    """Bad, infinite, tiny and huge timeout values never reach Thread.join unclamped."""
    from pbc_ai import stage_a_leads as m

    for raw, want in [("abc", 300.0), ("inf", 300.0), ("-5", 300.0), ("0.01", 5.0), ("99999", 1800.0), ("", 300.0)]:
        monkeypatch.setenv(m.STAGE_A_TIMEOUT_ENV, raw)
        assert m._timeout_seconds() == want, raw


def test_miner_system_exit_falls_back() -> None:
    """A miner that raises SystemExit falls back instead of stopping the scan."""
    def exiting_miner(ds: str, db: str | None) -> dict[str, Any]:
        raise SystemExit(2)

    merged, info = apply_stage_a_leads(
        _Cfg(), [_lead("lead-001", "E1")], ledger_rows=5, verbose=False,
        miner=exiting_miner, client_factory=lambda: FakeClickHouseClient(row_count=5),
    )
    assert [m["lead_id"] for m in merged] == ["lead-001"] and info["status"] == "fallback"


def test_unknown_ledger_rows_falls_back() -> None:
    """An unknown local row count (0) cannot be matched to ClickHouse, so Stage A is not applied."""
    merged, info = apply_stage_a_leads(
        _Cfg(), [_lead("lead-001", "E1")], ledger_rows=0, verbose=False,
        miner=lambda ds, db: _mined(_candidate("L-1", "E9")), client_factory=lambda: FakeClickHouseClient(row_count=5),
    )
    assert info["status"] == "fallback" and [m["lead_id"] for m in merged] == ["lead-001"]


def test_stage_a_leads_citing_missing_entries_are_dropped() -> None:
    """Stage A leads whose diagnostic entries are not in the local ledger are dropped (stale partition guard)."""
    merged, info = apply_stage_a_leads(
        _Cfg(), [_lead("lead-001", "E1")], ledger_rows=5, verbose=False,
        miner=lambda ds, db: _mined(_candidate("L-good", "E9"), _candidate("L-stale", "X404")),
        client_factory=lambda: FakeClickHouseClient(row_count=5),
        known_entries=lambda ids: {i for i in ids if i != "X404"},
    )
    ids = [m["lead_id"] for m in merged]
    assert info["status"] == "ok" and "L-good" in ids and "L-stale" not in ids
    assert info["dropped_unknown_entries"] == 1


def test_scan_parser_has_stage_a_flag() -> None:
    """`scan --stage-a` parses to stage_a=True and defaults to False."""
    from pbc_ai.final_run import build_arg_parser

    parser = build_arg_parser()
    assert parser.parse_args(["scan", "--stage-a"]).stage_a is True
    assert parser.parse_args(["scan"]).stage_a is False
