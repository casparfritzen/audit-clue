"""Tests for the inject synthetic audit case generator, routine renderer, and validator.

Verifies PDF generation, business-calendar renaming (0% weekends), deterministic
reproducibility across runs, full coverage of all 12 scheme families and 8
look-alike families, GYM_CONTRACT.md compliance, on-demand `render_routine_bundle`
across all journals, the two-document rule (no single-document verdict giveaways),
CRLF CSVs and Practice-matching HTML structure, and zero Practice name leakage.
"""

from __future__ import annotations

import csv
import datetime as dt
import gzip
import io
import json
from pathlib import Path

import pypdf
import pytest

from forensics.gym.generators.inject import RoutineBundleRenderer, render_routine_bundle
from forensics.gym.generators.inject.config import (
    LOOKALIKE_FAMILIES,
    ROUTINE_RENDERER_ENTRYPOINT,
    SCHEME_FAMILIES,
    resolve_practice_dir,
)
from forensics.gym.generators.inject.generate import generate_case
from forensics.gym.generators.inject.pdf_writer import write_text_pdf
from forensics.gym.generators.inject.renamer import build_rename_plan
from forensics.gym.generators.inject.validate import validate_case

_GIVEAWAY_PHRASES = (
    "verbally cleared",
    "override the duplicate",
    "do not attach",
    "without a scrap",
    "do not solicit",
    "consulting rebate",
    "covenant threshold",
    "self-approved outside",
    "no active delegation",
    "prior to any conflict",
    "recused",
    "recusal verified",
    "non-executive passive",
    "contractual advance billing",
    "signed by the cfo",
    "paid only once",
    "manually reallocated",
    "side gate so stores",
    "credit it back",
    "quota target",
    "original merchant total",
    "badge deactivated",
)


def _has_practice_data() -> bool:
    try:
        resolve_practice_dir()
        return True
    except FileNotFoundError:
        return False


def test_pdf_writer_roundtrip() -> None:
    """Generated PDF bytes must parse cleanly with pypdf and preserve text."""
    body = "Calder Precision Systems, Inc.\nInvoice INV-901234\nTotal USD 18,450.75\nSection 4 advance billing."
    pdf_bytes = write_text_pdf(body, title="Test Invoice")
    assert pdf_bytes.startswith(b"%PDF-1.4")
    reader = pypdf.PdfReader(io.BytesIO(pdf_bytes))
    assert len(reader.pages) == 1
    extracted = reader.pages[0].extract_text() or ""
    assert "Calder Precision Systems, Inc." in extracted
    assert "INV-901234" in extracted
    assert "18,450.75" in extracted


@pytest.mark.skipif(not _has_practice_data(), reason="Practice raw_data not available")
def test_renamer_business_calendar_and_seed_isolation() -> None:
    """Renamer must shift dates via a weekday-preserving business calendar per seed."""
    p_dir = resolve_practice_dir()
    plan_a = build_rename_plan(p_dir, seed=101)
    plan_a2 = build_rename_plan(p_dir, seed=101)
    plan_b = build_rename_plan(p_dir, seed=102)

    assert plan_a.company_name == plan_a2.company_name
    assert plan_a.fiscal_year == plan_a2.fiscal_year
    assert plan_a.company_name != plan_b.company_name
    assert plan_a.fiscal_year != 2025
    assert plan_b.fiscal_year != 2025

    # Weekday preservation and chronological monotonicity across leap years
    d1 = dt.date(2025, 1, 15)  # Wednesday
    d2 = dt.date(2025, 3, 4)   # Tuesday (payment run)
    s1 = plan_a.shift_date(d1)
    s2 = plan_a.shift_date(d2)
    assert s1.weekday() == d1.weekday()
    assert s2.weekday() == d2.weekday()
    assert s1 < s2
    assert s1.year == plan_a.fiscal_year

    sample = f"Anron Manufacturing, Inc. GJ-{d1.year}-0001234 01/15/2025 2025-01-15 trial_balance/2025-12.csv 2026-01"
    shifted = plan_a.transform_text(sample, replace_empno=False)
    fy = plan_a.fiscal_year
    assert "Anron" not in shifted
    assert f"GJ-{fy}-0001234" in shifted
    assert f"{s1.month:02d}/{s1.day:02d}/{s1.year:04d}" in shifted
    assert f"{s1.year:04d}-{s1.month:02d}-{s1.day:02d}" in shifted
    assert f"trial_balance/{fy}-12.csv" in shifted
    assert f"{fy + 1}-01" in shifted


@pytest.mark.skipif(not _has_practice_data(), reason="Practice raw_data not available")
def test_generate_validate_calendar_and_file_tells(tmp_path: Path) -> None:
    """Default generation must pass validation, have 0% weekends, CRLF CSVs, and Practice HTML."""
    out = tmp_path / "case_101"
    res = generate_case(seed=101, out_dir=out, num_routine_bundles=40)
    assert res["case"]["generator"] == "inject"
    assert res["case"]["planted_culprits"] == 8
    assert res["case"]["planted_lookalikes"] == 9
    assert res["case"]["routine_renderer"] == ROUTINE_RENDERER_ENTRYPOINT

    report = validate_case(out)
    assert report["passed"], f"Validation errors: {report['errors']}"
    assert report["practice_leaks"] == 0
    assert report["unbalanced_entries"] == 0
    assert report["manifest_bundles"] >= 55  # planted + sampled ordinary bundles

    # Zero weekend postings across the entire ledger
    seen: set[str] = set()
    weekends = 0
    with gzip.open(out / "ledger.csv.gz", "rt", encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            en = row["Entry number"]
            if en in seen:
                continue
            seen.add(en)
            if dt.datetime.strptime(row["Posting date"], "%m/%d/%Y").date().weekday() >= 5:
                weekends += 1
    assert weekends == 0

    # File-level tells: CRLF on CSVs and Practice <style> + .pfoot table on HTMLs
    manifest = json.loads((out / "documents/manifest.json").read_text(encoding="utf-8"))
    checked_csv = 0
    checked_html = 0
    for en, docs in list(manifest.items())[:15]:
        for d in docs:
            raw = (out / "documents" / en / d["filename"]).read_bytes()
            if d["filename"].endswith(".csv"):
                assert b"\r\n" in raw, f"CSV missing CRLF: {d['filename']}"
                checked_csv += 1
            elif d["filename"].endswith(".html"):
                assert b'<div class="pfoot"><table class="pfrow">' in raw, f"HTML missing pfoot table: {d['filename']}"
                assert b"/* Shared components." in raw, f"HTML missing Practice stylesheet header: {d['filename']}"
                checked_html += 1
    assert checked_csv > 0 and checked_html > 0


@pytest.mark.skipif(not _has_practice_data(), reason="Practice raw_data not available")
def test_routine_renderer_on_demand_for_any_entry(tmp_path: Path) -> None:
    """render_routine_bundle must render consistent, non-decisive bundles for any unmaterialized entry."""
    out = tmp_path / "case_routine"
    generate_case(seed=101, out_dir=out, num_routine_bundles=10)
    manifest = json.loads((out / "documents/manifest.json").read_text(encoding="utf-8"))
    truth = json.loads((out / "truth.json").read_text(encoding="utf-8"))
    excluded = set(manifest.keys()) | {
        en for item in truth["culprits"] + truth["lookalikes"] for en in item["entry_numbers"]
    }

    # Find unmaterialized ordinary entries across all major journals
    picked: dict[str, str] = {}
    with gzip.open(out / "ledger.csv.gz", "rt", encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            en = row["Entry number"]
            if en in excluded:
                continue
            src = row["Source"]
            dn = row["Document number"]
            if src == "Accounts Payable" and "AP" not in picked:
                picked["AP"] = en
            elif src == "Expense Claims" and "EC" not in picked:
                picked["EC"] = en
            elif src == "General" and dn.startswith("WIRE-") and "GEN_WIRE" not in picked:
                picked["GEN_WIRE"] = en
            elif src == "Inventory" and dn.startswith("SC-") and "INV_SC" not in picked:
                picked["INV_SC"] = en
            elif src == "Sales" and dn.startswith("INV-") and "SALES_INV" not in picked:
                picked["SALES_INV"] = en
            if len(picked) == 5:
                break

    assert len(picked) == 5
    renderer = RoutineBundleRenderer(out)

    # Check journal-matched packet composition, payee_setup presence, determinism, and non-decisiveness
    ap_docs = render_routine_bundle(picked["AP"], out)
    ap_docs_2 = renderer.render_routine_bundle(picked["AP"])
    assert ap_docs == ap_docs_2
    ap_types = {dt_name for _, _, dt_name, _ in ap_docs}
    assert {"payee_setup", "account_holder", "ap_voucher", "payment_instruction", "payment_confirmation", "vendor_master", "registry_extract"}.issubset(ap_types)
    assert len(ap_docs) >= 15

    ec_types = {dt_name for _, _, dt_name, _ in renderer.render_routine_bundle(picked["EC"])}
    assert {"claim_form", "expense_claims_list", "personnel_file", "payee_setup", "account_holder", "bank_statement"}.issubset(ec_types)

    gen_types = {dt_name for _, _, dt_name, _ in renderer.render_routine_bundle(picked["GEN_WIRE"])}
    assert {"wire_instruction", "journal_voucher", "payee_setup", "bank_statement", "entry_change_history", "entry_correspondence"}.issubset(gen_types)

    inv_types = {dt_name for _, _, dt_name, _ in renderer.render_routine_bundle(picked["INV_SC"])}
    assert inv_types == {"entry_change_history", "entry_correspondence", "journal_voucher", "stock_count_sheet", "stock_movements"}

    sales_types = {dt_name for _, _, dt_name, _ in renderer.render_routine_bundle(picked["SALES_INV"])}
    assert {"customer_invoice", "sales_order", "dispatch_record", "contract_file", "bonus_plan_statement", "incentive_statement"}.issubset(sales_types)

    # Routine bundles contain nothing decisive (empty correspondence & empty change history)
    for en in picked.values():
        for fname, _mime, dt_name, content in renderer.render_routine_bundle(en):
            txt = content.decode("utf-8", errors="replace")
            if dt_name == "entry_correspondence":
                assert "None recorded" in txt, f"Routine correspondence should be empty: {fname}"
            if dt_name == "entry_change_history":
                assert "None recorded,-,-,-,-,-,-" in txt, f"Routine change history should be empty: {fname}"


@pytest.mark.skipif(not _has_practice_data(), reason="Practice raw_data not available")
def test_two_document_rule_all_schemes_and_determinism(tmp_path: Path) -> None:
    """All 12 scheme + 8 look-alike families must satisfy the two-document rule deterministically."""
    out1 = tmp_path / "run1"
    out2 = tmp_path / "run2"
    generate_case(seed=103, out_dir=out1, num_culprits=12, num_lookalikes=12, num_routine_bundles=20)
    generate_case(seed=103, out_dir=out2, num_culprits=12, num_lookalikes=12, num_routine_bundles=20)

    t1 = json.loads((out1 / "truth.json").read_text(encoding="utf-8"))
    t2 = json.loads((out2 / "truth.json").read_text(encoding="utf-8"))
    assert t1 == t2
    assert (out1 / "case.json").read_text() == (out2 / "case.json").read_text()
    assert (out1 / "documents/manifest.json").read_text() == (out2 / "documents/manifest.json").read_text()

    planted_schemes = {c["scheme_family"] for c in t1["culprits"]}
    planted_lookalikes = {l["lookalike_family"] for l in t1["lookalikes"]}
    assert planted_schemes == set(SCHEME_FAMILIES)
    assert planted_lookalikes == set(LOOKALIKE_FAMILIES)

    manifest = json.loads((out1 / "documents/manifest.json").read_text(encoding="utf-8"))
    for group_key, req_key in (("culprits", "proving_document_types"), ("lookalikes", "clearing_document_types")):
        for item in t1[group_key]:
            # Every culprit and look-alike requires combining at least 2 distinct document types
            assert len(set(item[req_key])) >= 2, f"{item} must require >= 2 doc types"
            for en in item["entry_numbers"]:
                for doc in manifest[en]:
                    fp = out1 / "documents" / en / doc["filename"]
                    if fp.suffix in (".html", ".csv"):
                        txt = fp.read_text(encoding="utf-8", errors="replace").lower()
                        for phrase in _GIVEAWAY_PHRASES:
                            assert phrase not in txt, (
                                f"Single-doc giveaway phrase '{phrase}' found in {en}/{doc['filename']}"
                            )

    report = validate_case(out1)
    assert report["passed"], f"Validation errors: {report['errors']}"
