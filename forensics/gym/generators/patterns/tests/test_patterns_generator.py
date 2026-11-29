"""Unit and integration tests for ``forensics.gym.generators.patterns``.

Overview:
    Verifies seed determinism, cross-seed variation (company, fiscal year,
    people, vendors), ``GYM_CONTRACT.md`` validation, PDF/HTML/CSV parser
    compatibility, 15 fraud scheme & 13 look-alike family coverage, and
    near-50% anti-artifact classifier accuracy.
"""

from __future__ import annotations

import csv
import gzip
import json
from pathlib import Path

from forensics.case_schema import LEDGER_FIELDS, resolve_headers
from forensics.gym.generators.patterns.chart_conventions import (
    FOREIGN_CONVENTION_KEYS,
    PRACTICE_ACCOUNT_CODES,
    PRACTICE_ACCOUNT_NAMES,
    PRACTICE_JOURNAL_NAMES,
    PRACTICE_POLICY_CODES,
)
from forensics.gym.generators.patterns.config import (
    LEDGER_COLUMNS,
    LOOKALIKE_FAMILIES,
    SCHEME_FAMILIES,
)
from forensics.gym.generators.patterns.generate import generate_case
from forensics.gym.generators.patterns.pdf_writer import render_pdf_bytes
from forensics.gym.generators.patterns.realism import summarize_ledger
from forensics.gym.generators.patterns.routine_renderer import (
    RoutineBundleRenderer,
    bind_routine_case,
    render_routine_bundle,
)
from forensics.gym.generators.patterns.validate import validate_case
from forensics.records_parser import extract_document_text, parse_metadata_csv


def test_family_catalog_minimums() -> None:
    """Ensure >= 12 fraud scheme families and >= 10 innocent look-alike families."""
    assert len(SCHEME_FAMILIES) >= 12
    assert len(LOOKALIKE_FAMILIES) >= 10


def test_pdf_writer_pypdf_roundtrip(tmp_path: Path) -> None:
    """Verify zero-dependency PDF writer produces valid PDFs extractable by pypdf."""
    pdf_path = tmp_path / "sample.pdf"
    pdf_path.write_bytes(
        render_pdf_bytes(
            "Wire transfer instruction WIRE-9001",
            ["Beneficiary name Horizon Valves LLC", "AMOUNT USD 14,250.50"],
        )
    )
    extracted = extract_document_text(pdf_path)
    assert "WIRE-9001" in extracted
    assert "Horizon Valves LLC" in extracted
    assert "14,250.50" in extracted


def test_generate_determinism_and_cross_seed_diversity(tmp_path: Path) -> None:
    """Verify identical seeds match deterministically and distinct seeds vary company/year."""
    c1 = tmp_path / "s101_a"
    c2 = tmp_path / "s101_b"
    c3 = tmp_path / "s102"

    r1 = generate_case(seed=101, out_dir=c1, scale=1)
    r2 = generate_case(seed=101, out_dir=c2, scale=1)
    r3 = generate_case(seed=102, out_dir=c3, scale=1)

    assert r1["company"] == r2["company"]
    assert r1["ledger_lines"] == r2["ledger_lines"]
    assert (c1 / "truth.json").read_text() == (c2 / "truth.json").read_text()

    assert r1["company"] != r3["company"]
    assert r1["fiscal_year"] != r3["fiscal_year"]
    assert r1["fiscal_year"] != 2025
    assert r3["fiscal_year"] != 2025


def test_validate_and_records_parsing(tmp_path: Path) -> None:
    """Verify generated case passes full GYM_CONTRACT.md & anti-artifact validation."""
    case_dir = tmp_path / "case_103"
    generate_case(seed=103, out_dir=case_dir, scale=1)

    val = validate_case(case_dir)
    assert val["ok"] is True, f"Validation errors: {val.get('errors')}"
    assert val["planted_culprits"] == 10
    assert val["planted_lookalikes"] >= 10
    assert val["artifact_classifier"]["balanced_accuracy"] <= 0.62

    # Confirm trial balance & staff directory parse cleanly through forensics.records_parser
    meta, staff = parse_metadata_csv(case_dir / "records/company/staff-directory.csv")
    assert meta["Record"] == "Staff directory"
    assert len(staff) >= 250

    summary = summarize_ledger(case_dir / "ledger.csv.gz")
    assert summary["total_lines"] == val["ledger_lines"]
    case_meta = json.loads((case_dir / "case.json").read_text(encoding="utf-8"))
    assert set(summary["entries_per_source_pct"]) == set(case_meta["journals"])
    assert set(summary["entries_per_source_pct"]).isdisjoint(PRACTICE_JOURNAL_NAMES)


def test_all_15_schemes_exercised_across_tuning_seeds(tmp_path: Path) -> None:
    """Ensure rotating across tuning seeds 101-103 exercises all 15 scheme families."""
    seen_schemes: set[str] = set()
    seen_lookalikes: set[str] = set()
    for seed in (101, 102, 103):
        cdir = tmp_path / f"seed_{seed}"
        generate_case(seed=seed, out_dir=cdir, scale=1)
        truth = json.loads((cdir / "truth.json").read_text(encoding="utf-8"))
        seen_schemes.update(c["scheme_family"] for c in truth["culprits"])
        seen_lookalikes.update(la["lookalike_family"] for la in truth["lookalikes"])

    assert seen_schemes == set(SCHEME_FAMILIES)
    assert len(seen_lookalikes) >= 12


def test_routine_bundle_renderer_across_all_journals(tmp_path: Path) -> None:
    """Verify ``render_routine_bundle`` serves complete packets on demand for non-disk entries."""
    case_dir = tmp_path / "case_routine_101"
    generate_case(seed=101, out_dir=case_dir, scale=1)

    manifest = json.loads((case_dir / "documents/manifest.json").read_text(encoding="utf-8"))
    sample_by_source: dict[str, str] = {}
    with gzip.open(case_dir / "ledger.csv.gz", "rt", encoding="utf-8", newline="") as fh:
        for row in csv.DictReader(fh):
            eno = row["Entry number"]
            src = row["Source"]
            if eno not in manifest and src not in sample_by_source:
                sample_by_source[src] = eno

    case_meta = json.loads((case_dir / "case.json").read_text(encoding="utf-8"))
    assert len(sample_by_source) == case_meta["journal_count"]
    bind_routine_case(case_dir)
    renderer = RoutineBundleRenderer(case_dir)
    payee_setup_sources = {
        renderer.chart.resolve_journal(j)
        for j in ("Accounts Payable", "Cash Disbursements", "Expense Claims", "Payroll")
    }

    for src, eno in sorted(sample_by_source.items()):
        docs_a = render_routine_bundle(eno)
        docs_b = renderer.render_routine_bundle(eno)
        assert len(docs_a) >= 4, f"Too few routine docs for {src} ({eno})"
        assert [d["sha256"] for d in docs_a] == [d["sha256"] for d in docs_b]

        doc_types = {d["document_type"] for d in docs_a}
        assert "entry_correspondence" in doc_types
        assert "entry_change_history" in doc_types
        if src in payee_setup_sources:
            assert "payee_setup" in doc_types, f"Missing payee_setup on {src} ({eno})"

        for d in docs_a:
            if d["filename"].endswith(".csv"):
                assert b"\r\n" in d["content"], f"Expected CRLF in PBC CSV {d['filename']}"
            elif d["filename"].endswith(".html"):
                assert b"/* Shared components." in d["content"]


def test_two_record_indirect_proof_rule_all_families(tmp_path: Path) -> None:
    """Ensure all 15 schemes and 13 look-alikes require >= 2 records and never self-confess."""
    forbidden_phrases = (
        "override outside workflow",
        "override_outside_workflow",
        "recused from ordering",
        "allowance per travel policy; no receipt required",
        "single_unit_overhaul_quote",
        "instalment 1/3",
        "order cancelled prior to dispatch",
        "kickback",
        "bribe",
        "fake invoice",
        "shell company",
        "secretly own",
    )
    seen_schemes: set[str] = set()
    seen_lookalikes: set[str] = set()

    for seed in (101, 102, 103):
        cdir = tmp_path / f"indirect_{seed}"
        generate_case(seed=seed, out_dir=cdir, scale=1)
        truth = json.loads((cdir / "truth.json").read_text(encoding="utf-8"))
        manifest = json.loads((cdir / "documents/manifest.json").read_text(encoding="utf-8"))

        for c in truth["culprits"]:
            seen_schemes.add(c["scheme_family"])
            assert len(set(c["proving_document_types"])) >= 2, f"{c['scheme_family']} must require >= 2 proving record types"
        for la in truth["lookalikes"]:
            seen_lookalikes.add(la["lookalike_family"])
            assert len(set(la["clearing_document_types"])) >= 2, f"{la['lookalike_family']} must require >= 2 clearing record types"

        # Scan all planted PBC documents + disclosures register for forbidden self-confession/self-clearing text
        disc_txt = (cdir / "records/disclosures/all.csv").read_text(encoding="utf-8").lower()
        for phrase in forbidden_phrases:
            assert phrase not in disc_txt, f"Forbidden self-clearing phrase {phrase!r} in disclosures/all.csv"

        planted_enos = {
            eno
            for actor in truth["culprits"] + truth["lookalikes"]
            for eno in actor["entry_numbers"]
        }
        for eno in sorted(planted_enos):
            for item in manifest[eno]:
                fpath = cdir / "documents" / eno / item["filename"]
                if fpath.suffix.lower() in (".html", ".csv"):
                    txt = fpath.read_text(encoding="utf-8", errors="replace").lower()
                else:
                    txt = extract_document_text(fpath).lower()
                for phrase in forbidden_phrases:
                    assert phrase not in txt, f"Forbidden confession/self-clearing phrase {phrase!r} in {eno}/{item['filename']}"

    assert seen_schemes == set(SCHEME_FAMILIES)
    assert seen_lookalikes == set(LOOKALIKE_FAMILIES)


def test_all_four_foreign_chart_conventions_and_consistency(tmp_path: Path) -> None:
    """Verify seeds 101-104 cover all 4 foreign conventions cleanly across ledger, records, and docs."""
    conventions_seen: list[str] = []
    date_formats_seen: set[str] = set()
    currencies_seen: set[str] = set()
    account_counts: list[int] = []
    journal_counts: list[int] = []

    for seed in (101, 102, 103, 104):
        cdir = tmp_path / f"foreign_{seed}"
        res = generate_case(seed=seed, out_dir=cdir, scale=1, chart="foreign")
        val = validate_case(cdir)
        assert val["ok"] is True, f"Seed {seed} ({res['chart_convention']}) failed validation: {val['errors']}"

        meta = json.loads((cdir / "case.json").read_text(encoding="utf-8"))
        conventions_seen.append(meta["chart_convention"])
        date_formats_seen.add(meta["ledger_date_format"])
        currencies_seen.add(meta["currency_code"])
        account_counts.append(meta["chart_account_count"])
        journal_counts.append(meta["journal_count"])

        # Chart of accounts and policies must have zero Practice leakage
        _, coa_rows = parse_metadata_csv(cdir / "records/chart_of_accounts/all.csv")
        coa_codes = {r["Account"] for r in coa_rows}
        coa_names = {r["Name"].casefold() for r in coa_rows}
        assert coa_codes.isdisjoint(PRACTICE_ACCOUNT_CODES)
        assert coa_names.isdisjoint(PRACTICE_ACCOUNT_NAMES)
        assert len(coa_rows) == meta["chart_account_count"]

        pol_files = {p.stem for p in (cdir / "records/policy").glob("*.html")}
        assert pol_files.isdisjoint(PRACTICE_POLICY_CODES)
        assert len(pol_files) == 5

        # On-demand routine renderer works across every journal and uses case chart accounts
        renderer = RoutineBundleRenderer(cdir)
        seen_src: dict[str, str] = {}
        for eno, rec in renderer._entries.items():
            if eno not in renderer._disk_manifest and rec["source"] not in seen_src:
                seen_src[rec["source"]] = eno
        assert set(seen_src) == set(meta["journals"])
        for src, eno in seen_src.items():
            assert src not in PRACTICE_JOURNAL_NAMES
            docs = renderer.render_routine_bundle(eno)
            assert len(docs) >= 4
            for d in docs:
                if d["document_type"] == "journal_voucher":
                    text = d["content"].decode("utf-8")
                    for p_code in PRACTICE_ACCOUNT_CODES:
                        assert p_code not in text, f"Leaked Practice code {p_code} in routine JV for seed {seed}"

    assert conventions_seen == list(FOREIGN_CONVENTION_KEYS)
    assert len(date_formats_seen) == 4
    assert len(currencies_seen) == 4
    assert min(account_counts) < 40 < max(account_counts)
    assert len(set(journal_counts)) >= 3


def test_practice_chart_mode_and_foreign_columns_option(tmp_path: Path) -> None:
    """Verify ``--chart practice`` reproduces Practice chart and ``--columns foreign`` renames/reorders headers."""
    prac_dir = tmp_path / "practice_101"
    prac_res = generate_case(seed=101, out_dir=prac_dir, scale=1, chart="practice")
    prac_val = validate_case(prac_dir)
    assert prac_val["ok"] is True, f"Practice mode validation errors: {prac_val['errors']}"
    assert prac_res["chart_mode"] == "practice"
    assert prac_res["chart_convention"] == "practice"
    assert prac_res["chart_account_count"] == 40
    assert prac_res["ledger_date_format"] == "%m/%d/%Y"
    assert prac_res["currency_code"] == "USD"
    assert set(prac_res["journals"]) == set(PRACTICE_JOURNAL_NAMES)

    fcol_dir = tmp_path / "foreign_cols_102"
    fcol_res = generate_case(seed=102, out_dir=fcol_dir, scale=1, chart="foreign", columns="foreign")
    fcol_val = validate_case(fcol_dir)
    assert fcol_val["ok"] is True, f"Foreign columns validation errors: {fcol_val['errors']}"
    assert fcol_res["columns_mode"] == "foreign"
    assert tuple(fcol_res["ledger_columns"]) != LEDGER_COLUMNS
    with gzip.open(fcol_dir / "ledger.csv.gz", "rt", encoding="utf-8") as fh:
        hdr = next(csv.reader(fh))
    assert hdr == fcol_res["ledger_columns"]
    resolved = resolve_headers(hdr, LEDGER_FIELDS)
    assert set(resolved.keys()) == set(LEDGER_COLUMNS)

    # Routine renderer also supports foreign columns seamlessly
    rr = RoutineBundleRenderer(fcol_dir)
    sample_eno = next(e for e in rr._entries if e not in rr._disk_manifest)
    assert len(rr.render_routine_bundle(sample_eno)) >= 4
