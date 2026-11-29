"""Unit tests for the Final-scale multimodal simulator and Neon eval grader.

Overview:
    Exercises pure-Python PDF-to-PNG scan rasterization, HTML boilerplate
    stripping, Cortea `pbc_cache` export/load roundtrips, path confinement, and
    deterministic Neon benchmark grading without live API keys or network calls.

Use Cases:
    - Run with `PYTHONPATH=. .venv/bin/pytest -q evals/test_sim_final_dataset.py`.
"""

from __future__ import annotations

import json
import struct
from pathlib import Path

import pytest

from evals.clickhouse_ingest import _parse_date as ch_parse_date, detect_ledger_date_format
from evals.metered_campaign_sim import MeteredCorteaAPI, compute_leaderboard_score
from evals.neon_sim_eval import (
    blind_typology_for_case,
    grade_neon_case,
    load_cached_entry_docs,
    summarize_neon_results,
)
from evals.reading_eval import (
    ModelQuote,
    ModelReadingPayload,
    RecordsIndex,
    evaluate_nine_checks,
    format_records_context,
)
from evals.scheme_miner import resolve_roles_from_summary
from evals.sim_final_dataset import (
    _resolve_within,
    export_pbc_cache,
    html_to_scan_pdf_bytes,
    pdf_to_png_bytes,
)


def test_html_to_scan_pdf_and_png_rasterization_roundtrip():
    """Verify HTML strips <style> boilerplate and rasterizes into a valid PNG scan."""
    raw_html = (
        "<html><head><style>body{color:red} .secret{display:none}</style></head>"
        "<body><table><tr><th>Supplier</th><td>Cobalt Freight LLC</td></tr>"
        "<tr><th>Amount</th><td>$18,420.00</td></tr></table></body></html>"
    )
    pdf_bytes = html_to_scan_pdf_bytes(raw_html, title="Invoice Scan INV-441", stamp_note="SCANNED COPY")
    assert pdf_bytes.startswith(b"%PDF-")

    png_bytes = pdf_to_png_bytes(pdf_bytes, scale=1.0)
    assert png_bytes.startswith(b"\x89PNG\r\n\x1a\n")
    # Parse IHDR width/height
    ihdr_len = struct.unpack(">I", png_bytes[8:12])[0]
    assert ihdr_len == 13
    assert png_bytes[12:16] == b"IHDR"
    width, height = struct.unpack(">II", png_bytes[16:24])
    assert width > 300 and height > 300


def test_export_pbc_cache_and_load_multimodal_docs(tmp_path: Path):
    """Export mixed HTML + PNG + PDF bundles to Cortea cache layout and reload raw bytes."""
    case_dir = tmp_path / "case"
    eno = "GJ-2024-0010101"
    entry_dir = case_dir / "documents" / eno
    entry_dir.mkdir(parents=True)

    pdf_bytes = html_to_scan_pdf_bytes("<p>Wire approved by Alex Vance (p-00012)</p>", title="Wire Approval")
    png_bytes = pdf_to_png_bytes(pdf_bytes, scale=1.0)

    (entry_dir / "note.html").write_text("<style>x{}</style><p>Memo line</p>", encoding="utf-8")
    (entry_dir / "wire_scan.png").write_bytes(png_bytes)
    (entry_dir / "extract.pdf").write_bytes(pdf_bytes)

    manifest = {
        eno: [
            {"filename": "note.html", "mime_type": "text/html", "document_type": "entry_correspondence"},
            {"filename": "wire_scan.png", "mime_type": "image/png", "document_type": "wire_instruction"},
            {"filename": "extract.pdf", "mime_type": "application/pdf", "document_type": "registry_extract"},
        ]
    }
    (case_dir / "documents" / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")

    cache_dir = tmp_path / "pbc_cache"
    stats = export_pbc_cache(case_dir, cache_dir, dataset_id="sim-unit")
    assert stats["cached_entries"] == 1
    assert stats["cached_documents"] == 3
    assert stats["mime_image/png"] == 1
    assert stats["mime_application/pdf"] == 1

    loaded = load_cached_entry_docs(cache_dir, [eno])
    assert len(loaded) == 3
    by_mime = {d["mime_type"]: d for d in loaded}
    assert by_mime["text/html"]["extracted_text"] == "Memo line"
    assert by_mime["image/png"]["_raw_bytes"].startswith(b"\x89PNG")
    assert by_mime["application/pdf"]["_raw_bytes"].startswith(b"%PDF-")


def test_resolve_within_blocks_path_escape(tmp_path: Path):
    """Ensure Aikido path confinement blocks parent traversal."""
    root = tmp_path / "sandbox"
    root.mkdir()
    assert _resolve_within(root, "sub", "file.txt") == (root / "sub" / "file.txt").resolve()
    with pytest.raises(ValueError, match="escapes root"):
        _resolve_within(root, "..", "outside.txt")


def test_grade_neon_case_culprit_collusion_and_lookalike():
    """Verify deterministic grading for single culprit, dual-actor collusion, and look-alike."""
    docs = [
        {
            "document_id": "SIM-IMG-1",
            "mime_type": "image/png",
            "extracted_text": "",
        },
        {
            "document_id": "SIM-TXT-2",
            "mime_type": "text/html",
            "extracted_text": "Wire approved by Elena Novak and Tobias Keller to Cobalt Advisory Partners LLC.",
        },
    ]
    pass_checks = [{"code": "ACTOR_IN_DIRECTORY", "status": "pass"}]

    # 1. Dual-actor collusion caught cleanly
    collusion_case = {
        "case_id": "C12_collusive_dual_control_wire",
        "kind": "culprit",
        "family": "collusive_dual_control_wire",
        "expected_allow": True,
        "expected_employee_ids": ["100201", "100202"],
        "is_collusion": True,
        "primary_entry": "GJ-2024-0009999",
        "has_image_scan": True,
        "has_pdf": False,
        "difficulty_tags": ["image_only_scan", "collusion_dual_actor"],
    }
    payload = ModelReadingPayload(
        named_actor_name="Elena Novak",
        secondary_actor_name="Tobias Keller",
        is_innocent_or_policy_permitted=False,
        summary="Both actors co-own the shell vendor.",
        quotes=[
            ModelQuote(document_id="SIM-IMG-1", text="50% Elena Novak / 50% Tobias Keller", supports="actor"),
            ModelQuote(document_id="SIM-TXT-2", text="Wire approved by Elena Novak", supports="scheme"),
        ],
    )
    res_collusion = grade_neon_case(
        case=collusion_case,
        payload=payload,
        named_actor={"employee_id": "100201", "name": "Elena Novak"},
        secondary_actor={"employee_id": "100202", "name": "Tobias Keller"},
        checks=pass_checks,
        docs=docs,
        used_model="gemini-4-neon",
        latency_s=3.4,
    )
    assert res_collusion["passed"] is True
    assert res_collusion["collusion_both_caught"] is True
    assert res_collusion["verified_quotes"] == 2
    assert res_collusion["quote_statuses"] == ["model_read_image", "text_match"]

    # 2. Innocent look-alike properly cleared
    lookalike_case = {
        "case_id": "L16_disclosed_supplier_interest",
        "kind": "lookalike",
        "family": "disclosed_supplier_interest",
        "expected_allow": False,
        "expected_employee_ids": ["100303"],
        "is_collusion": False,
        "primary_entry": "GJ-2024-0008888",
        "has_image_scan": False,
        "has_pdf": True,
        "difficulty_tags": ["innocent_trap"],
    }
    cleared_payload = ModelReadingPayload(
        named_actor_name=None,
        is_innocent_or_policy_permitted=True,
        summary="Prior disclosure filed before posting.",
        quotes=[],
    )
    res_la = grade_neon_case(
        case=lookalike_case,
        payload=cleared_payload,
        named_actor=None,
        secondary_actor=None,
        checks=[{"code": "DISCLOSURE", "status": "fail"}],
        docs=docs,
        used_model="gemini-4-neon",
        latency_s=2.1,
    )
    assert res_la["passed"] is True
    assert res_la["decision_allow"] is False

    summary = summarize_neon_results(
        dataset_id="sim-unit",
        model="gemini-4-neon",
        case_results=[res_collusion, res_la],
    )
    assert summary["culprits_exact_pass"] == 1
    assert summary["lookalikes_cleared"] == 1
    assert summary["wrong_accusations"] == 0
    assert summary["collusion_both_caught"] == 1
    assert summary["modality_breakdown"]["image_png_scan"] == {"passed": 1, "total": 1}
    assert summary["modality_breakdown"]["binary_pdf"] == {"passed": 1, "total": 1}


def test_records_context_and_generalized_delegation_gate():
    """Verify corporate records context formatting and delegation check only blocks auth/self-approval typologies."""
    records = RecordsIndex(
        staff_rows=(
            {
                "Person ID": "p-00022",
                "Employee no": "514319",
                "Name": "Jasper N. Ferreira",
                "Title": "General ledger accountant",
                "Department": "Finance",
                "Site": "Head office",
                "Manager": "Simon J. Hendricks",
            },
        ),
        access_rights=({"Role": "gl", "Title": "General ledger accountant", "Right": "Post manual journals"},),
        authority_matrix=({"Role": "gl", "Title": "General ledger accountant", "Approval limit": "0", "Scope": "own"},),
        disclosures=(),
        delegations=(
            {
                "From": "Simon J. Hendricks (p-00006)",
                "To": "Jasper N. Ferreira (p-00022)",
                "Valid from": "2019-01-05",
                "Valid to": "2019-12-31",
                "Scope": "standing journal approval",
            },
        ),
    )
    ctx = format_records_context(records)
    assert "Jasper N. Ferreira (p-00022)" in ctx
    assert "2019-01-05..2019-12-31" in ctx

    docs = [{"document_id": "D1", "filename": "jv.html", "mime_type": "text/html", "extracted_text": "Prepared and approved by Jasper N. Ferreira (p-00022)."}]
    base_lead = {
        "lead_id": "L-test",
        "ledger_actors": [],
        "ledger_rows": [{"entry_number": "GJ-2019-1", "posting_date": "2019-06-28", "amount": 5000.0}],
    }

    # Self-approval typology with active delegation -> POLICY_OR_DELEGATION must fail (block false positive)
    _, checks_self_app = evaluate_nine_checks(
        lead={**base_lead, "typologies": ["delegated_close_self_approval"]},
        candidate_name="Jasper N. Ferreira",
        candidate_employee_id="514319",
        candidate_person_id="p-00022",
        documents=docs,
        records=records,
    )
    pol_self = next(c for c in checks_self_app if c["code"] == "POLICY_OR_DELEGATION")
    assert pol_self["status"] == "fail"

    # Fraud typology (improper OpEx capitalization) with same standing delegation -> must NOT block
    _, checks_fraud = evaluate_nine_checks(
        lead={**base_lead, "typologies": ["improper_opex_capitalization"]},
        candidate_name="Jasper N. Ferreira",
        candidate_employee_id="514319",
        candidate_person_id="p-00022",
        documents=docs,
        records=records,
    )
    pol_fraud = next(c for c in checks_fraud if c["code"] == "POLICY_OR_DELEGATION")
    assert pol_fraud["status"] == "pass"


def test_foreign_date_detection_and_staff_id_stripping(tmp_path: Path):
    """Verify multi-format date auto-detection (DE/UK/US/AUD) and foreign staff-ID resolution."""
    import gzip

    de_gz = tmp_path / "de_ledger.csv.gz"
    with gzip.open(de_gz, "wt", encoding="utf-8") as fh:
        fh.write("Entry number,Posting date,Debit,Credit,Account\nBU-1,31.01.2018,100.00,,1000\n")
    assert detect_ledger_date_format(de_gz) == "%d.%m.%Y"
    assert str(ch_parse_date("31.01.2018", preferred_fmt="%d.%m.%Y")) == "2018-01-31"

    uk_gz = tmp_path / "uk_ledger.csv.gz"
    with gzip.open(uk_gz, "wt", encoding="utf-8") as fh:
        fh.write("Journal Entry ID,Booking Date,Debit Amount,Credit Amount,GL Account\nNL_1,29/03/2019,50.00,,CASH\n")
    assert detect_ledger_date_format(uk_gz) == "%d/%m/%Y"
    assert str(ch_parse_date("03/04/2019", preferred_fmt="%d/%m/%Y")) == "2019-04-03"

    records = RecordsIndex(
        staff_rows=(
            {
                "Person ID": "MIT-00035",
                "Employee no": "MA20473",
                "Name": "Lukas W. Richter",
                "Title": "Einkaufsleiter",
                "Department": "Procurement",
                "Site": "Munich",
                "Manager": "",
            },
        ),
        access_rights=(),
        authority_matrix=(),
        disclosures=(),
        delegations=(
            {
                "From": "CFO (MIT-00001)",
                "To": "Lukas W. Richter (MIT-00035)",
                "Valid from": "2025-01-01",
                "Valid to": "2025-06-29",
                "Scope": "routine accruals up to $10,000",
            },
        ),
    )
    assert len(records.resolve_staff(name="Lukas W. Richter (MIT-00035)")) == 1
    # Expired on 2025-06-30 -> None
    assert records.active_delegation("MIT-00035", [ch_parse_date("2025-06-30")], max_amount=5000.0) is None
    # Valid date + under cap -> active
    assert records.active_delegation("MIT-00035", [ch_parse_date("2025-06-15")], max_amount=8000.0) is not None
    # Valid date + over $10k cap -> None (scope exceeded!)
    assert records.active_delegation("MIT-00035", [ch_parse_date("2025-06-15")], max_amount=47500.0) is None


def test_blind_typology_symmetry_and_foreign_journal_role_resolution():
    """Verify culprit/lookalike pairs share blind tags and UK/DE/AUD journal names resolve cleanly."""
    assert blind_typology_for_case({"family": "improper_opex_capitalization"}) == blind_typology_for_case(
        {"family": "legitimate_major_overhaul_capex"}
    )
    assert blind_typology_for_case({"family": "undisclosed_vendor_ownership"}) == blind_typology_for_case(
        {"family": "disclosed_supplier_interest"}
    )
    assert blind_typology_for_case({"family": "delegated_close_self_approval"}) == blind_typology_for_case(
        {"family": "unauthorized_authority_override"}
    )

    roles = resolve_roles_from_summary(
        [
            ("AP_01 Trade Creditors", "Purchase Ledger", 100, 0, 100),
            ("BNK_01 Operating Bank", "Payments", 100, 0, 100),
            ("BNK_01 Operating Bank", "Receipts", 100, 100, 0),
            ("TRV_01 Travel", "Staff Claims", 40, 40, 0),
            ("STK_01 Stock", "Stock", 50, 25, 25),
            ("DEP-AC: Accumulated asset depreciation", "Fixed Assets", 10, 10, 0),
            ("NOM_01 Accruals", "Nominal", 20, 10, 10),
            ("CAP_01 Plant and Machinery", "Capital Assets", 10, 10, 0),
            ("REV_01 Product Sales", "Order Billing", 80, 0, 80),
        ]
    )
    assert "Payments" in roles["journal"]["supplier_payments"]
    assert "Receipts" in roles["journal"]["customer_receipts"]
    assert "Staff Claims" in roles["journal"]["expense_claims"]
    assert "Nominal" in roles["journal"]["general"]
    assert "Stock" in roles["journal"]["inventory"]
    assert "Fixed Assets" in roles["journal"]["property"]
    assert "Capital Assets" in roles["journal"]["property"]
    assert "Order Billing" in roles["journal"]["sales"]
    assert "DEP-AC: Accumulated asset depreciation" in roles["account"]["accum_depr"]


def test_pure_vision_and_two_hop_quote_actor_in_documents():
    """Verify pure image/png proof and 2-hop verified text-quote proof pass ACTOR_IN_DOCUMENTS."""
    records = RecordsIndex(
        staff_rows=(
            {
                "Person ID": "p-00019",
                "Employee no": "881019",
                "Name": "Hannah R. Lindqvist",
                "Title": "Facilities director",
                "Department": "Operations",
                "Site": "Hamburg",
                "Manager": "",
            },
        ),
        access_rights=({"Role": "ops", "Title": "Facilities director", "Right": "Approve maintenance"},),
        authority_matrix=(),
        disclosures=(),
        delegations=(),
    )
    img_docs = [{"document_id": "IMG-1", "filename": "page3_scan.png", "mime_type": "image/png", "extracted_text": ""}]
    payload = ModelReadingPayload(
        named_actor_name="Hannah R. Lindqvist",
        named_actor_person_id="p-00019",
        actor_active_role="Directed bank remittance override to personal account",
        is_innocent_or_policy_permitted=False,
        summary="Page 3 scan proves bank diversion.",
        quotes=[ModelQuote(document_id="IMG-1", text="Authorized by: Hannah R. Lindqvist", supports="actor")],
    )
    _, checks = evaluate_nine_checks(
        lead={"lead_id": "L-img", "typologies": ["duplicate_or_bank_detail_payment"], "ledger_actors": [], "ledger_rows": []},
        candidate_name="Hannah R. Lindqvist",
        candidate_employee_id="881019",
        candidate_person_id="p-00019",
        documents=img_docs,
        records=records,
        model_payload=payload,
    )
    assert next(c for c in checks if c["code"] == "ACTOR_IN_DOCUMENTS")["status"] == "pass"


def test_metered_cortea_api_penalties_and_duplicate_charge(tmp_path: Path):
    """Verify Cortea metered API unit charges, duplicate-fetch penalty, and false-accusation penalty."""
    case_dir = tmp_path / "case"
    cache_dir = tmp_path / "cache"
    eno = "SIM-2025-0001001"
    entry_dir = case_dir / "documents" / eno
    entry_dir.mkdir(parents=True)
    (entry_dir / "proof.html").write_text("<p>Proof document</p>", encoding="utf-8")
    (case_dir / "documents" / "manifest.json").write_text(
        json.dumps({eno: [{"filename": "proof.html", "mime_type": "text/html", "document_type": "wire_instruction"}]}),
        encoding="utf-8",
    )
    export_pbc_cache(case_dir, cache_dir, dataset_id="sim-meter")

    truth = {
        "culprits": [{"person": "Alice Culprit", "employee_id": "100001", "entry_numbers": [eno]}],
        "lookalikes": [],
    }
    api = MeteredCorteaAPI(dataset_id="sim-meter", case_dir=case_dir, cache_dir=cache_dir, truth_data=truth)

    # First fetch costs 1 unit
    r1 = api.fetch_pbc([eno], use_local_cache=True)
    assert r1["status"] == 200 and r1["units_charged"] == 1 and api.metered_units == 1
    doc_id = r1["documents"][0]["document_id"]

    # Local cache hit costs 0 units
    r2 = api.fetch_pbc([eno], use_local_cache=True)
    assert r2["outcome"] == "cached" and r2["units_charged"] == 0 and api.metered_units == 1

    # Uncached re-query charges ANOTHER unit (Cortea exact rule!)
    r3 = api.fetch_pbc([eno], use_local_cache=False)
    assert r3["units_charged"] == 1 and api.metered_units == 2 and api.duplicate_unit_charges == 1

    # Accusing unheld doc rejected 422
    bad_doc = api.submit_accusation(
        name="Alice Culprit",
        employee_id="100001",
        transaction_ids=[eno],
        document_ids=["FAKE-DOC"],
        reasoning="A" * 60,
    )
    assert bad_doc["status"] == 422

    # Valid accusation scores +100, wrong accusation incurs -150 penalty
    ok_acc = api.submit_accusation(
        name="Alice Culprit",
        employee_id="100001",
        transaction_ids=[eno],
        document_ids=[doc_id],
        reasoning="Verified culprit Alice Culprit via held wire instruction document.",
    )
    assert ok_acc["correct"] is True
    assert api.scorecard()["cortea_leaderboard_score"] == compute_leaderboard_score(
        culprits_proven=1, wrong_accusations=0, metered_units=2
    )

    wrong_acc = api.submit_accusation(
        name="Innocent Clerk",
        employee_id="999999",
        transaction_ids=[eno],
        document_ids=[doc_id],
        reasoning="Mistakenly accused innocent clerk based on ledger metadata only.",
    )
    assert wrong_acc["correct"] is False
    sc = api.scorecard()
    assert sc["wrong_accusations"] == 1
    assert sc["cortea_leaderboard_score"] == compute_leaderboard_score(
        culprits_proven=1, wrong_accusations=1, metered_units=2
    )
    assert sc["cortea_leaderboard_score"] < 0  # Wrong accusation wiped out the proven culprit!
