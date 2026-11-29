"""Prove the private Final bridge consumes only live batch proof without live network calls."""

from __future__ import annotations

import json
import time

import httpx
import pytest

from backend.security import ApiError
from evals import cloud_verified_signoff as bridge

_CHALLENGE_ID = "a" * 32
_PROVIDER_ID = "3b4363c9-1234-567a-90ab-c45a134561bc"
_REAL_HTTPX_CLIENT = httpx.Client


def _draft(employee_id: str = "1001") -> dict:
    """Return a structurally valid synthetic draft."""
    return {
        "name": "Fixture Employee",
        "employee_id": employee_id,
        "transaction_ids": ["GJ-2095-0000001"],
        "document_ids": ["held-test-id"],
        "reasoning": "A synthetic reason long enough for the contract, containing no real case material.",
    }


@pytest.fixture
def dispatch(monkeypatch):
    """Replace metadata, GCS, case validation and Cortea with independent local fixtures."""
    monkeypatch.setenv("WORKBENCH_BATCH_SUBMIT_ENABLED", "true")
    monkeypatch.setenv("WORKBENCH_BATCH_SMS_BUCKET", "private-test-bucket")
    monkeypatch.setenv("CORTEA_API_TOKEN", "offline-fixture")
    now = time.time_ns() // 1_000_000
    fixture = {
        "state": {
            "id": _CHALLENGE_ID,
            "purpose": "batch",
            "state": "verified",
            "providerId": _PROVIDER_ID,
            "startedAt": now - 2000,
            "verifiedAt": now - 1000,
            "expiresAt": now + 10000,
            "sessionKey": "fixture-session",
            "attempts": 1,
            "drafts": [_draft()],
        },
        "generation": "19",
        "conflict": False,
        "validated": [],
        "submitted": [],
        "errors": [],
        "outcome": "recorded",
    }

    def storage(request: httpx.Request) -> httpx.Response:
        """Use one in-memory object and enforce its compare-and-set generation."""
        url = request.url
        if url.host == "metadata.google.internal":
            assert request.headers["Metadata-Flavor"] == "Google"
            return httpx.Response(200, json={"access_token": "metadata-fixture"})
        assert url.host == "storage.googleapis.com"
        assert request.headers["Authorization"] == "Bearer metadata-fixture"
        if request.method == "GET":
            assert url.raw_path == b"/storage/v1/b/private-test-bucket/o/workbench-sms%2Fchallenge.json?alt=media"
            return httpx.Response(200, json=fixture["state"], headers={"x-goog-generation": fixture["generation"]})
        assert url.path == "/upload/storage/v1/b/private-test-bucket/o"
        assert request.method == "POST"
        assert url.params.get("name") == "workbench-sms/challenge.json"
        assert url.params.get("ifGenerationMatch") == fixture["generation"]
        assert url.params.get("uploadType") == "media"
        assert json.loads(request.content)["state"] == "consumed"
        assert "drafts" not in json.loads(request.content)
        if fixture["conflict"]:
            return httpx.Response(412)
        fixture["state"] = json.loads(request.content)
        fixture["generation"] = str(int(fixture["generation"]) + 1)
        return httpx.Response(200, json={})

    def storage_client(**kwargs) -> httpx.Client:
        """Disable network access for every request made by the storage adapter."""
        return _REAL_HTTPX_CLIENT(transport=httpx.MockTransport(storage), **kwargs)

    def validate(dataset: str, drafts: list[dict]) -> list[dict]:
        """Record the revalidation order without reading a ledger or standing claims."""
        assert dataset == "final"
        fixture["validated"].append((fixture["state"]["state"], drafts))
        return fixture["errors"]

    class NoNetworkCortea:
        """Make a real Cortea client impossible to construct during a fixture test."""

        def __init__(self, **kwargs):
            """Require dispatch scope and keep PBC disabled in the fixture."""
            assert kwargs["dataset"] == "final"
            assert kwargs["allow_main_case_pbc"] is False
            assert kwargs["allow_submit_accusation"] is True

        def __enter__(self):
            """Return a fixture instance."""
            return self

        def __exit__(self, *_args):
            """Exit without an external connection."""

    def submit_one(dataset: str, client: NoNetworkCortea, index: int, draft: dict) -> dict:
        """Record a call only after the persisted approval has been consumed."""
        assert isinstance(client, NoNetworkCortea)
        assert dataset == "final"
        assert fixture["state"]["state"] == "consumed"
        assert "drafts" not in fixture["state"]
        fixture["submitted"].append(draft)
        return bridge.accuse._receipt(index, draft, fixture["outcome"], "Fixture only.")

    monkeypatch.setattr(bridge.httpx, "Client", storage_client)
    monkeypatch.setattr(bridge, "CorteaClient", NoNetworkCortea)
    monkeypatch.setattr(bridge.accuse, "validate_drafts", validate)
    monkeypatch.setattr(bridge.accuse, "_submit_one", submit_one)
    monkeypatch.setattr(bridge.cortea, "invalidate", lambda _dataset: None)
    return fixture


def test_lock_blocks_before_proof_read(dispatch, monkeypatch):
    """Missing configuration leaves the route unavailable even with synthetic proof."""
    monkeypatch.delenv("CORTEA_API_TOKEN")
    assert bridge.batch_status() == {"available": False}
    with pytest.raises(ApiError, match="accusation_locked"):
        bridge.submit_verified_batch(bridge.SubmitBatch(challenge_id=_CHALLENGE_ID))
    assert dispatch["state"]["state"] == "verified"
    assert not dispatch["submitted"]


def test_prepare_normalizes_and_validates_without_submitting(dispatch):
    """Preflight returns the exact normalized drafts that the gateway should freeze."""
    normalized = _draft()
    request = bridge.PrepareBatch(drafts=[{**normalized, "name": "  Fixture Employee  "}])
    assert bridge.prepare_batch(request) == {"drafts": [normalized]}
    assert dispatch["validated"] == [("verified", [normalized])]
    assert not dispatch["submitted"]


@pytest.mark.parametrize(("field", "value"), [
    ("state", "pending"),
    ("purpose", "test"),
    ("id", "b" * 32),
    ("providerId", "not-a-provider-id"),
    ("expiresAt", 0),
    ("verifiedAt", True),
    ("drafts", []),
])
def test_nonmatching_proof_never_dispatches(dispatch, field, value):
    """Diagnostic, stale, mismatched and malformed proof all fail before validation."""
    dispatch["state"][field] = value
    with pytest.raises(ApiError, match="batch_not_verified"):
        bridge.submit_verified_batch(bridge.SubmitBatch(challenge_id=_CHALLENGE_ID))
    assert not dispatch["validated"]
    assert not dispatch["submitted"]


def test_lost_generation_never_dispatches(dispatch):
    """A concurrent generation change leaves the loser with no dispatch authority."""
    dispatch["conflict"] = True
    with pytest.raises(ApiError, match="batch_not_verified"):
        bridge.submit_verified_batch(bridge.SubmitBatch(challenge_id=_CHALLENGE_ID))
    assert not dispatch["validated"]
    assert not dispatch["submitted"]


def test_verified_batch_is_submitted_once(dispatch):
    """One live proof consumes the exact frozen draft set and replay is refused."""
    request = bridge.SubmitBatch(challenge_id=_CHALLENGE_ID)
    assert bridge.batch_status() == {"available": True}
    result = bridge.submit_verified_batch(request)
    assert result["verified"]
    assert [receipt["outcome"] for receipt in result["receipts"]] == ["recorded"]
    assert dispatch["validated"] == [("consumed", [_draft()])]
    assert dispatch["submitted"] == [_draft()]
    with pytest.raises(ApiError, match="batch_not_verified"):
        bridge.submit_verified_batch(request)
    assert dispatch["submitted"] == [_draft()]


def test_invalid_standing_claim_blocks_after_sms(dispatch):
    """A new standing claim blocks the verified batch before any accusation is sent."""
    dispatch["errors"] = [{"index": 0, "field": "employee_id", "message": "Already claimed."}]
    with pytest.raises(bridge.accuse.DraftErrors):
        bridge.submit_verified_batch(bridge.SubmitBatch(challenge_id=_CHALLENGE_ID))
    assert dispatch["state"]["state"] == "consumed"
    assert not dispatch["submitted"]


def test_unknown_delivery_halts_the_rest_of_the_batch(dispatch):
    """The next draft must wait for reconciliation if the first delivery is unknown."""
    dispatch["state"]["drafts"].append(_draft("1002"))
    dispatch["outcome"] = "delivery_unknown"
    result = bridge.submit_verified_batch(bridge.SubmitBatch(challenge_id=_CHALLENGE_ID))
    assert dispatch["submitted"] == [_draft()]
    assert [receipt["outcome"] for receipt in result["receipts"]] == ["delivery_unknown", "not_sent"]
