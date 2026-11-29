"""Tests for uploaded cases (backend/cases.py): upload bounds, path rules, dataset access and scan gating.

The scanner itself is stubbed: these tests need no ClickHouse. A real end-to-end scan of an uploaded
ledger and records tree is covered by the manual check recorded in app/docs/design-frontend.md.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from backend import cases, config, leads, main


@pytest.fixture()
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    """API client with an isolated raw-data directory."""
    monkeypatch.setattr(config, "RAW_DATA_DIR", tmp_path)
    leads.reset()
    return TestClient(main.app)


def _case(client: TestClient) -> str:
    """Create a case and return its id."""
    response = client.post("/api/cases")
    assert response.status_code == 201
    return response.json()["case_id"]


def test_create_case_returns_a_case_id(client: TestClient, tmp_path: Path) -> None:
    case_id = _case(client)
    assert cases.is_case_id(case_id)
    assert (tmp_path / case_id / "records").is_dir()


@pytest.mark.parametrize("path", ["ledger.csv.gz", "ledger.csv", "records/company/staff-directory.csv", "records/index.csv",
                                  "records/policy/POL-1.pdf", "records/board_resolution/BR-2025-01.html"])
def test_accepts_ledger_and_record_paths(client: TestClient, tmp_path: Path, path: str) -> None:
    case_id = _case(client)
    response = client.post(f"/api/cases/{case_id}/files", params={"path": path}, content=b"a,b\n1,2\n")
    assert response.status_code == 201, response.text
    assert (tmp_path / case_id / path).read_bytes() == b"a,b\n1,2\n"


@pytest.mark.parametrize("path", ["../ledger.csv.gz", "records/../../x.csv", "records/a/.hidden.csv", "records/x.exe",
                                  "x.csv", "/etc/passwd", "records/", "records/a//b.csv", "records/a/b/c/d/e/f.csv"])
def test_rejects_unsafe_or_unsupported_paths(client: TestClient, path: str) -> None:
    case_id = _case(client)
    response = client.post(f"/api/cases/{case_id}/files", params={"path": path}, content=b"x")
    assert response.status_code == 400


def test_rejects_empty_and_oversized_files(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    case_id = _case(client)
    assert client.post(f"/api/cases/{case_id}/files", params={"path": "ledger.csv"}, content=b"").status_code == 400
    monkeypatch.setattr(config, "CASE_UPLOAD_MAX_FILE_BYTES", 8)
    assert client.post(f"/api/cases/{case_id}/files", params={"path": "ledger.csv"}, content=b"123456789").status_code == 413


def test_limits_total_bytes_and_file_count(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    case_id = _case(client)
    monkeypatch.setattr(config, "CASE_UPLOAD_MAX_TOTAL_BYTES", 10)
    assert client.post(f"/api/cases/{case_id}/files", params={"path": "records/a.csv"}, content=b"123456").status_code == 201
    assert client.post(f"/api/cases/{case_id}/files", params={"path": "records/b.csv"}, content=b"123456").status_code == 413
    monkeypatch.setattr(config, "CASE_UPLOAD_MAX_FILES", 1)
    assert client.post(f"/api/cases/{case_id}/files", params={"path": "records/c.csv"}, content=b"1").status_code == 413
    assert client.post(f"/api/cases/{case_id}/files", params={"path": "records/a.csv"}, content=b"1").status_code == 201


def test_uploads_bypass_the_json_body_limit(client: TestClient) -> None:
    case_id = _case(client)
    body = b"x" * (config.MAX_REQUEST_BODY_BYTES + 1)
    assert client.post(f"/api/cases/{case_id}/files", params={"path": "ledger.csv"}, content=body).status_code == 201


def test_unknown_and_malformed_cases(client: TestClient) -> None:
    assert client.post("/api/cases/case-0000000000000000/files", params={"path": "ledger.csv"}, content=b"x").status_code == 404
    assert client.post("/api/cases/case-XYZ/scan").status_code == 400
    assert client.get("/api/datasets/case-0000000000000000/leads").status_code == 404
    assert client.get("/api/datasets/other/leads").status_code == 400


def test_scan_requires_ledger_and_records(client: TestClient) -> None:
    case_id = _case(client)
    assert client.post(f"/api/cases/{case_id}/scan").json()["error"] == "case_missing_ledger"
    client.post(f"/api/cases/{case_id}/files", params={"path": "ledger.csv"}, content=b"x")
    assert client.post(f"/api/cases/{case_id}/scan").json()["error"] == "case_missing_records"


def test_scan_returns_the_bundle_summary(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    case_id = _case(client)
    client.post(f"/api/cases/{case_id}/files", params={"path": "ledger.csv"}, content=b"x")
    client.post(f"/api/cases/{case_id}/files", params={"path": "records/index.csv"}, content=b"x")
    bundle = leads.DatasetBundle(dataset=case_id, ledger_rows=10, unique_entries=4, scan_seconds=1.0, source_mtime=0.0)
    bundle.leads = [object(), object()]  # type: ignore[list-item]
    monkeypatch.setattr(leads, "get_bundle", lambda dataset: bundle)
    body: dict[str, Any] = client.post(f"/api/cases/{case_id}/scan").json()
    assert body["schemes"] == 2 and body["ledger_rows"] == 10 and body["case_id"] == case_id


def test_new_files_invalidate_a_previous_scan(client: TestClient, tmp_path: Path) -> None:
    case_id = _case(client)
    leads_json = leads.leads_file(case_id)
    leads_json.write_text("{}", encoding="utf-8")
    client.post(f"/api/cases/{case_id}/files", params={"path": "records/index.csv"}, content=b"x")
    assert not leads_json.exists()


def test_case_datasets_cannot_reach_paid_routes(client: TestClient) -> None:
    case_id = _case(client)
    response = client.post(f"/api/datasets/{case_id}/pbc/request", json={"lead_id": "L-1234abcd", "transaction_id": "GJ-1"})
    assert response.status_code == 400 and response.json()["error"] == "unknown_dataset"
    reading = client.post(f"/api/datasets/{case_id}/leads/L-1234abcd/reading")
    assert reading.status_code == 400 and reading.json()["error"] == "unknown_dataset"


def test_case_overview_skips_cortea(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    case_id = _case(client)
    client.post(f"/api/cases/{case_id}/files", params={"path": "ledger.csv"}, content=b"Entry number\nGJ-1\n")
    monkeypatch.setattr(config, "cortea_token_configured", lambda: True)
    called: list[str] = []
    monkeypatch.setattr("backend.cortea.get_client", lambda dataset: called.append(dataset))
    monkeypatch.setattr("backend.ledger.ledger_counts", lambda dataset: (1, 1))
    body = client.get(f"/api/datasets/{case_id}/overview").json()
    assert body["dataset"] == case_id and body["usage"] is None and body["claims"] is None
    assert called == []
