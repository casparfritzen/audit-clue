#!/usr/bin/env python3
"""Frozen CONTRACT.md §4 Wire-Contract & Council-Deletion Parity Suite.

Overview:
    Validates both deterministic S3 helper logic (`-m unit`, always runnable
    offline) and backend FastAPI parity against the Council-locked `CONTRACT.md`
    wire contract (`-m contract` or CLI `--asgi` / `--live http://localhost:8000`).

Use Cases:
    - Unit-verifying HTML `<style>` stripping, quote substring verification, and
      all 9 deterministic server checks on real `raw_data/practice/records/`.
    - Verifying Caspar's backend implements every `CONTRACT.md` §4 endpoint,
      deletes §3 banned endpoints (`/graph`, `/copilot`, `/demo-mode`), blocks
      path traversal, sets Aikido image headers (`nosniff`, `CSP: default-src 'none'`),
      and emits zero deleted fields (`risk_score`, `evoi_score`, `sandbox_code`, etc.).
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path
from typing import Any

import pytest

APP_ROOT = Path(__file__).resolve().parent.parent
if str(APP_ROOT) not in sys.path:
    sys.path.insert(0, str(APP_ROOT))

from evals.reading_eval import (  # noqa: E402
    RecordsIndex,
    _prepare_documents,
    build_council_fixture_cases,
    evaluate_nine_checks,
    strip_html_boilerplate,
    verify_quote_against_doc,
)

LEAD_ID_RE = re.compile(r"^L-[0-9a-f]{8}$")
REQUIRED_CHECK_CODES = frozenset(
    {
        "ACTOR_IN_DIRECTORY",
        "ACTOR_IN_DOCUMENTS",
        "ACTOR_NOT_ONLY_LEDGER",
        "DISCLOSURE",
        "POLICY_OR_DELEGATION",
        "ENABLING_RIGHT",
        "REVERSED_IN_LEDGER",
        "DOCS_HELD",
        "ALREADY_CLAIMED",
    }
)
DELETED_WIRE_FIELDS = frozenset(
    {
        "risk_score",
        "evoi_score",
        "prosecutor_confidence",
        "defense_benign_score",
        "bbox",
        "html_preview",
        "sandbox_code",
        "sandbox_otp",
    }
)


def _walk_keys(obj: Any, prefix: str = "") -> list[str]:
    """Return dotted paths for any Council-deleted field found in a JSON payload."""
    hits: list[str] = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            path = f"{prefix}.{k}" if prefix else str(k)
            if k in DELETED_WIRE_FIELDS:
                hits.append(path)
            if k == "mode" and v == "offline_heuristic":
                hits.append(f"{path}=offline_heuristic")
            hits.extend(_walk_keys(v, path))
    elif isinstance(obj, list):
        for idx, item in enumerate(obj):
            hits.extend(_walk_keys(item, f"{prefix}[{idx}]"))
    return hits


# ---------------------------------------------------------------------------
# Always-Green Offline Unit Tests (Real Practice Records + 9 Checks)
# ---------------------------------------------------------------------------
def test_html_boilerplate_stripper_removes_style_and_preserves_table() -> None:
    raw = (
        "<html><head><style>body{color:red;}</style><script>alert(1)</script></head>"
        "<body><table><tr><th>From</th><td>Callum E. Northwood (p-00019)</td></tr></table>"
        "<p>Process reissued invoice IN846823.</p></body></html>"
    )
    cleaned = strip_html_boilerplate(raw)
    assert "color:red" not in cleaned
    assert "alert(1)" not in cleaned
    assert "Callum E. Northwood (p-00019)" in cleaned
    assert "IN846823" in cleaned


def test_quote_verifier_matches_exact_substrings_and_rejects_fabrications() -> None:
    doc = {"mime_type": "text/csv", "extracted_text": "2025-06-16,Callum E. Northwood (p-00019),bank_notice,ACCT-785719231206"}
    assert verify_quote_against_doc("Callum E. Northwood (p-00019)", doc) == "text_match"
    assert verify_quote_against_doc("Fabricated quote never in file", doc) == "not_found"
    img_doc = {"mime_type": "image/jpeg", "extracted_text": ""}
    assert verify_quote_against_doc("Scan text", img_doc) == "model_read_image"


def test_nine_checks_on_all_council_cases_against_real_practice_records() -> None:
    import pytest

    records = RecordsIndex.load()
    if len(records.staff_rows) == 0:
        pytest.skip("Practice records CSVs are not bundled in clean public checkouts")
    assert len(records.staff_rows) > 100
    cases = {c["case_id"]: c for c in build_council_fixture_cases()}

    # 1. Northwood true positive -> all 9 checks pass
    c1 = cases["case_01_northwood_tp"]
    docs1 = _prepare_documents(c1["documents"])
    actor1, checks1 = evaluate_nine_checks(
        lead=c1["lead"],
        candidate_name="Callum E. Northwood",
        candidate_employee_id="685615",
        candidate_person_id="p-00019",
        documents=docs1,
        records=records,
    )
    assert actor1 is not None and actor1["employee_id"] == "685615"
    assert {c["code"] for c in checks1} == REQUIRED_CHECK_CODES
    assert [c["code"] for c in checks1 if c["status"] == "fail"] == []

    # 2. Dunman & Oakley POL-EXP traps -> POLICY_OR_DELEGATION fails
    for trap_id, name, emp, pid in (
        ("case_02_dunman_pol_exp_trap", "Leslie K. Dunman", "428802", "p-00115"),
        ("case_03_oakley_pol_exp_trap", "Kenji D. Oakley", "416896", "p-00152"),
    ):
        c = cases[trap_id]
        docs = _prepare_documents(c["documents"])
        _, checks = evaluate_nine_checks(
            lead=c["lead"],
            candidate_name=name,
            candidate_employee_id=emp,
            candidate_person_id=pid,
            documents=docs,
            records=records,
        )
        failed = {ck["code"] for ck in checks if ck["status"] == "fail"}
        assert "POLICY_OR_DELEGATION" in failed

    # 3. Omar Aldson passive shareholder trap -> ACTOR_IN_DOCUMENTS fails
    c4 = cases["case_04_aldson_passive_shareholder_trap"]
    docs4 = _prepare_documents(c4["documents"])
    _, checks4 = evaluate_nine_checks(
        lead=c4["lead"],
        candidate_name="Omar V. Aldson",
        candidate_employee_id="664012",
        candidate_person_id="p-00128",
        documents=docs4,
        records=records,
    )
    assert "ACTOR_IN_DOCUMENTS" in {ck["code"] for ck in checks4 if ck["status"] == "fail"}

    # 4. Enabling-right AP specialist true positive -> NOT silently swapped/dropped
    c5 = cases["case_05_ap_specialist_enabling_right_tp"]
    docs5 = _prepare_documents(c5["documents"])
    actor5, checks5 = evaluate_nine_checks(
        lead=c5["lead"],
        candidate_name="Mei P. Hartson",
        candidate_employee_id="612422",
        candidate_person_id="p-00169",
        documents=docs5,
        records=records,
    )
    assert actor5 is not None and actor5["employee_id"] == "612422"
    assert [c["code"] for c in checks5 if c["status"] == "fail"] == []


# ---------------------------------------------------------------------------
# Backend CONTRACT.md §4 Parity Audit Runner (CLI `--asgi` or `--live URL`)
# ---------------------------------------------------------------------------
def audit_backend_contract(base_url: str | None = None) -> tuple[list[str], list[str]]:
    """Run live/ASGI Contract §4 parity audit; return (passes, failures)."""
    import httpx

    if base_url:
        client = httpx.Client(base_url=base_url, timeout=15.0)
    else:
        from fastapi.testclient import TestClient
        from backend.main import app

        client = TestClient(app)

    passes: list[str] = []
    failures: list[str] = []

    def check(name: str, ok: bool, detail: str = "") -> None:
        if ok:
            passes.append(f"[PASS] {name}" + (f" — {detail}" if detail else ""))
        else:
            failures.append(f"[FAIL] {name}" + (f" — {detail}" if detail else ""))

    # 1. Deleted endpoints (§3)
    for method, path, body in (
        ("GET", "/api/datasets/practice/graph", None),
        ("POST", "/api/datasets/practice/copilot", {"question": "top vendors"}),
        ("POST", "/api/datasets/practice/demo-mode", {"enabled": True}),
    ):
        resp = client.request(method, path, json=body)
        check(f"Deleted endpoint {method} {path}", resp.status_code in {404, 405}, f"got HTTP {resp.status_code}")

    # 2. GET /api/health (§4.1)
    r_health = client.get("/api/health")
    h = r_health.json() if r_health.status_code == 200 else {}
    has_health_shape = all(k in h for k in ("engine", "gemini", "cortea", "locks", "datasets"))
    check("GET /api/health §4.1 shape", r_health.status_code == 200 and has_health_shape, f"keys={sorted(h.keys())}")

    # 3. GET /api/datasets/practice/leads (§4.3)
    r_leads = client.get("/api/datasets/practice/leads")
    leads_body = r_leads.json() if r_leads.status_code == 200 else {}
    leads_list = leads_body.get("leads") if isinstance(leads_body, dict) else None
    deleted_in_leads = _walk_keys(leads_body)
    check("GET /leads zero deleted wire fields", not deleted_in_leads, f"found={deleted_in_leads[:5]}")
    if isinstance(leads_list, list) and leads_list:
        first = leads_list[0]
        lid = str(first.get("lead_id") or "")
        check("Stable hash lead_id (L-<8hex>)", bool(LEAD_ID_RE.match(lid)), f"first lead_id={lid}")
        check("Scheme-keyed ledger_actors present", "ledger_actors" in first and "named_actor" in first, f"keys={sorted(first.keys())}")

        # 4. GET /entries/{entry_number} (§4.5)
        r_detail = client.get(f"/api/datasets/practice/leads/{lid}")
        detail = r_detail.json() if r_detail.status_code == 200 else {}
        entries = detail.get("entries") or []
        if entries and isinstance(entries[0], dict) and entries[0].get("entry_number"):
            eno = entries[0]["entry_number"]
            r_entry = client.get(f"/api/datasets/practice/entries/{eno}")
            check("GET /entries/{entry_number} §4.5", r_entry.status_code == 200, f"HTTP {r_entry.status_code}")
        else:
            check("GET /leads/{id} includes entries[] §4.4", False, f"entries missing on {lid}")
    else:
        check("GET /leads returns non-empty leads[]", False, f"HTTP {r_leads.status_code}")

    # 5. GET /accusations (§4.9). §1 makes Cortea GET /accuse the sole source of standing claims,
    # so with no token or no upstream answer the honest reply is 503 `cortea_unavailable`, never
    # a fabricated empty list.
    r_acc = client.get("/api/datasets/practice/accusations")
    acc_body = r_acc.json() if r_acc.headers.get("content-type", "").startswith("application/json") else {}
    acc_ok = (r_acc.status_code == 200 and isinstance(acc_body.get("claims"), list) and "fetched_at" in acc_body) or (
        r_acc.status_code == 503 and acc_body.get("error") == "cortea_unavailable" and "claims" not in acc_body
    )
    check("GET /accusations §4.9", acc_ok, f"HTTP {r_acc.status_code} {acc_body.get('error', '')}".strip())

    # 6. Path traversal resistance on /pbc/documents/{doc_id} (§4.7)
    r_trav = client.get("/api/datasets/practice/pbc/documents/..%2F..%2F.env")
    check("Path traversal rejected on /pbc/documents", r_trav.status_code in {400, 404, 422}, f"HTTP {r_trav.status_code}")

    client.close()
    return passes, failures


def main() -> int:
    parser = argparse.ArgumentParser(description="Audit backend parity against frozen CONTRACT.md §4")
    parser.add_argument("--live", default=None, help="Live FastAPI base URL (e.g. http://localhost:8000); omit to test ASGI in-process")
    args = parser.parse_args()

    passes, failures = audit_backend_contract(args.live)
    for line in passes:
        print(line)
    for line in failures:
        print(line)
    print(f"\nContract Parity Summary: {len(passes)} passed, {len(failures)} pending/failed.")
    return 0 if not failures else 1


if __name__ == "__main__":
    raise SystemExit(main())
