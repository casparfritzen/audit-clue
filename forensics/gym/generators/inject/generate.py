"""CLI generator for the inject synthetic audit case generator.

Conforms to docs/GYM_CONTRACT.md:
    python -m forensics.gym.generators.inject.generate --seed N --out DIR [--scale 1|10]

Takes the read-only Practice dataset as the statistical background, renames
every entity and shifts the fiscal year, neutralizes original Practice anomalies,
plants fresh culprit schemes and innocent look-alikes blended chronologically
into the ledger, renumbers every Entry number and Line ID sequentially, updates
records/ cross-references, and writes complete Cortea-format PBC document bundles.
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import gzip
import json
import random
import re
from pathlib import Path
from typing import Any

from forensics.gym.generators.inject.config import (
    DEFAULT_CULPRIT_COUNT,
    DEFAULT_LOOKALIKE_COUNT,
    DEFAULT_ROUTINE_BUNDLES,
    DEFAULT_SCALE,
    GENERATOR_NAME,
    LEDGER_COLUMNS,
    ROUTINE_RENDERER_ENTRYPOINT,
    resolve_practice_dir,
)
from forensics.gym.generators.inject import doc_templates as dtpl
from forensics.gym.generators.inject.neutralizer import neutralize_practice_anomalies
from forensics.gym.generators.inject.renamer import (
    RenamePlan,
    build_rename_plan,
    rename_records_directory,
)
from forensics.gym.generators.inject.routine_renderer import RoutineBundleRenderer
from forensics.gym.generators.inject.schemes import PlantedRecord, plant_all_schemes


def _load_renamed_csv_rows(path: Path, plan: RenamePlan) -> list[dict[str, str]]:
    """Read a Practice metadata-prefixed CSV and apply the RenamePlan."""
    raw = plan.transform_text(path.read_text(encoding="utf-8", errors="replace"), replace_empno=True)
    lines = raw.splitlines()
    blank = next((i for i, l in enumerate(lines) if l.strip() == ""), None)
    data = [l for l in (lines[blank + 1 :] if blank is not None else lines) if l.strip()]
    return list(csv.DictReader(data)) if data else []


def _parse_mdy(raw: str) -> dt.date:
    return dt.datetime.strptime(raw.strip(), "%m/%d/%Y").date()


def _scale_background_entries(
    entries: list[list[dict[str, str]]],
    scale: int,
    rng: random.Random,
) -> list[list[dict[str, str]]]:
    """Replicate background entries (scale > 1) with jittered amounts and unique doc refs."""
    if scale <= 1:
        return entries
    out: list[list[dict[str, str]]] = list(entries)
    for copy_idx in range(1, scale):
        suffix = f"-S{copy_idx}"
        for ent in entries:
            # Do not duplicate the opening balance entry
            if ent[0]["Memo"].startswith("Opening balances"):
                continue
            factor = rng.uniform(0.88, 1.14)
            new_ent: list[dict[str, str]] = []
            deb_sum = 0.0
            cred_indices: list[int] = []
            for idx, r in enumerate(ent):
                nr = dict(r)
                dn = nr["Document number"]
                if dn and not dn.startswith("Not applicable"):
                    nr["Document number"] = f"{dn}{suffix}"
                    if dn in nr["Memo"]:
                        nr["Memo"] = nr["Memo"].replace(dn, nr["Document number"], 1)
                if nr["Debit"]:
                    val = round(float(nr["Debit"]) * factor, 2)
                    nr["Debit"] = f"{val:.2f}"
                    deb_sum = round(deb_sum + val, 2)
                if nr["Credit"]:
                    cred_indices.append(idx)
                new_ent.append(nr)
            if cred_indices:
                # Re-balance credits to match deb_sum exactly
                orig_cred_total = sum(float(ent[i]["Credit"]) for i in cred_indices)
                running = 0.0
                for i in cred_indices[:-1]:
                    share = float(ent[i]["Credit"]) / orig_cred_total if orig_cred_total else 1.0 / len(cred_indices)
                    cval = round(deb_sum * share, 2)
                    new_ent[i]["Credit"] = f"{cval:.2f}"
                    running = round(running + cval, 2)
                new_ent[cred_indices[-1]]["Credit"] = f"{max(0.01, round(deb_sum - running, 2)):.2f}"
            out.append(new_ent)
    return out


def _append_csv_rows(csv_path: Path, extra_rows: list[list[str]]) -> None:
    """Append formatted CSV rows to an existing Cortea metadata-prefixed CSV file."""
    if not extra_rows or not csv_path.exists():
        return
    with csv_path.open("a", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh, lineterminator="\n")
        for row in extra_rows:
            writer.writerow(row)


def _sample_ordinary_entries(
    entries_by_num: dict[str, list[dict[str, str]]],
    excluded: set[str],
    target_count: int,
    rng: random.Random,
) -> list[str]:
    """Deterministically sample ordinary non-truth entries across journals for on-disk bundles."""
    if target_count <= 0:
        return []
    buckets: dict[str, list[str]] = {
        "ap": [],
        "ec": [],
        "gen_wire": [],
        "inv_sc": [],
        "sales_inv": [],
        "sales_cn": [],
        "cd": [],
        "cr": [],
        "payroll": [],
        "other": [],
    }
    for en, rows in entries_by_num.items():
        if en in excluded:
            continue
        r0 = rows[0]
        src = r0["Source"]
        dn = r0["Document number"]
        if src == "Accounts Payable":
            buckets["ap"].append(en)
        elif src == "Expense Claims":
            buckets["ec"].append(en)
        elif src == "General" and dn.startswith("WIRE-"):
            buckets["gen_wire"].append(en)
        elif src == "Inventory" and dn.startswith("SC-"):
            buckets["inv_sc"].append(en)
        elif src == "Sales" and dn.startswith("CN-"):
            buckets["sales_cn"].append(en)
        elif src == "Sales":
            buckets["sales_inv"].append(en)
        elif src == "Cash Disbursements":
            buckets["cd"].append(en)
        elif src == "Cash Receipts":
            buckets["cr"].append(en)
        elif src == "Payroll":
            buckets["payroll"].append(en)
        elif src in ("Bank", "Property", "Treasury"):
            buckets["other"].append(en)

    # Stratified quotas matching Practice's investigative journal mix + broad background coverage
    weights = [
        ("ap", 0.30),
        ("ec", 0.16),
        ("gen_wire", 0.20),
        ("inv_sc", 0.05),
        ("sales_inv", 0.11),
        ("sales_cn", 0.03),
        ("cd", 0.05),
        ("cr", 0.04),
        ("payroll", 0.03),
        ("other", 0.03),
    ]
    chosen: list[str] = []
    chosen_set: set[str] = set()
    for bkey, frac in weights:
        pool = buckets[bkey]
        if not pool:
            continue
        want = min(len(pool), max(1, round(target_count * frac)))
        picked = rng.sample(pool, want)
        chosen.extend(picked)
        chosen_set.update(picked)

    # Top up from remaining AP/EC/Sales if needed
    if len(chosen) < target_count:
        rem = [e for k in ("ap", "ec", "gen_wire", "sales_inv", "cd") for e in buckets[k] if e not in chosen_set]
        if rem:
            extra = rng.sample(rem, min(len(rem), target_count - len(chosen)))
            chosen.extend(extra)
    return sorted(chosen)


def generate_case(
    seed: int,
    out_dir: Path,
    scale: int = DEFAULT_SCALE,
    num_culprits: int = DEFAULT_CULPRIT_COUNT,
    num_lookalikes: int = DEFAULT_LOOKALIKE_COUNT,
    practice_dir: Path | None = None,
    use_gemini: bool = False,
    num_routine_bundles: int = DEFAULT_ROUTINE_BUNDLES,
) -> dict[str, Any]:
    """Generate a full synthetic audit case under `out_dir` conforming to GYM_CONTRACT.md.

    Args:
        seed: Deterministic integer seed.
        out_dir: Destination directory for the generated case.
        scale: Background ledger scale factor (1 = ~108k lines, 10 = ~1M lines).
        num_culprits: Number of planted culprit schemes (default 8).
        num_lookalikes: Number of planted innocent look-alikes (default 9, must be >= num_culprits).
        practice_dir: Optional explicit path to read-only raw_data/practice/.
        use_gemini: Enable optional SHA-256 cached Gemini correspondence variation.

    Returns:
        Dictionary summarizing the generated case metadata and statistics.
    """
    if num_lookalikes < num_culprits:
        raise ValueError(f"num_lookalikes ({num_lookalikes}) must be >= num_culprits ({num_culprits})")

    src_dir = resolve_practice_dir(practice_dir)
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    rng = random.Random(seed * 104729 + 31)
    plan = build_rename_plan(src_dir, seed)

    # 1. Load & rename Practice staff, suppliers, customers, delegations
    rec_src = src_dir / "records"
    staff = _load_renamed_csv_rows(rec_src / "company/staff-directory.csv", plan)
    suppliers = _load_renamed_csv_rows(rec_src / "company/supplier-list.csv", plan)
    customers = _load_renamed_csv_rows(rec_src / "company/customer-list.csv", plan)
    delegations = _load_renamed_csv_rows(rec_src / "delegations/all.csv", plan)
    staff_by_pid = {r["Person ID"]: r for r in staff if r.get("Person ID")}

    # 2. Stream & rename Practice ledger grouped by Entry number
    grouped_entries: list[list[dict[str, str]]] = []
    current_en: str | None = None
    current_group: list[dict[str, str]] = []
    with gzip.open(src_dir / "ledger.csv.gz", "rt", encoding="utf-8") as fh:
        for raw_row in csv.DictReader(fh):
            renamed = plan.rename_ledger_row(raw_row)
            en = renamed["Entry number"]
            if en != current_en:
                if current_group:
                    grouped_entries.append(current_group)
                current_en = en
                current_group = [renamed]
            else:
                current_group.append(renamed)
        if current_group:
            grouped_entries.append(current_group)

    # 3. Neutralize known original Practice anomalies
    cleaned_entries, neutralization_stats = neutralize_practice_anomalies(
        grouped_entries, plan, staff_by_pid, delegations, rng
    )

    # 4. Optional scale multiplication (1 -> 1x, 10 -> ~1M lines)
    bg_entries = _scale_background_entries(cleaned_entries, scale, rng)

    # Collect existing document numbers so planted doc numbers blend inside real ranges without colliding
    existing_docs = {ent[0]["Document number"] for ent in bg_entries if ent and ent[0].get("Document number")}

    # 5. Plant culprit schemes and innocent look-alikes
    planted_records: list[PlantedRecord] = plant_all_schemes(
        plan=plan,
        staff=staff,
        suppliers=suppliers,
        customers=customers,
        existing_doc_numbers=existing_docs,
        num_culprits=num_culprits,
        num_lookalikes=num_lookalikes,
        rng=rng,
        use_gemini=use_gemini,
    )

    # 6. Interleave background and planted entries chronologically so IDs/file order have zero artifacts
    # Each sortable item: (posting_date, intra_day_key, origin_type, payload)
    # Keep opening balance strictly first on Jan 1.
    sortable: list[tuple[dt.date, float, str, Any]] = []
    # Count background entries per date to assign clean [0, 1) intra-day positions
    bg_by_date: dict[dt.date, list[list[dict[str, str]]]] = {}
    for ent in bg_entries:
        pdate = _parse_mdy(ent[0]["Posting date"])
        bg_by_date.setdefault(pdate, []).append(ent)

    for pdate, ents in bg_by_date.items():
        n = len(ents)
        for i, ent in enumerate(ents):
            is_opening = ent[0]["Memo"].startswith("Opening balances")
            slot = -1.0 if is_opening else (i + 0.5) / max(1, n)
            sortable.append((pdate, slot, "bg", ent))

    for rec_idx, prec in enumerate(planted_records):
        for tag, pdate, is_truth, rows in prec.entries:
            slot = rng.uniform(0.02, 0.98)
            sortable.append((pdate, slot, "planted", (rec_idx, tag, is_truth, rows)))

    sortable.sort(key=lambda item: (item[0], item[1]))

    # 6b. Renumber monotonic sequential document series chronologically so planted
    # entries inherit exact Practice sequence widths and gaps (no out-of-order jumps).
    seq_counters = {
        "EC": 5195,
        "WIRE": 3600,
        "RCPT": 22139,
        "DN": 11017,
        "SINV": 33782,
    }
    payrun_by_date: dict[dt.date, str] = {}
    payrun_seq: dict[str, int] = {}
    last_payrun = "0320"
    for pdate, _slot, kind, payload in sortable:
        if kind == "bg":
            r0 = payload[0]
            if r0["Source"] == "Cash Disbursements" and r0["Document number"].startswith("PAYREF-"):
                run_code = r0["Document number"].split("-")[1]
                payrun_by_date.setdefault(pdate, run_code)

    doc_remap: dict[str, str] = {}
    for pdate, _slot, kind, payload in sortable:
        rows = payload if kind == "bg" else payload[3]
        r0 = rows[0]
        src = r0["Source"]
        old_dn = r0["Document number"]
        new_dn: str | None = None
        if src == "Expense Claims" and old_dn.startswith("EC-"):
            seq_counters["EC"] += 1
            new_dn = f"EC-{seq_counters['EC']:04d}"
        elif src in ("General", "Property", "Treasury") and old_dn.startswith("WIRE-"):
            seq_counters["WIRE"] += 1
            new_dn = f"WIRE-{seq_counters['WIRE']:04d}"
        elif src == "Cash Receipts" and old_dn.startswith("RCPT-"):
            seq_counters["RCPT"] += 1
            new_dn = f"RCPT-{seq_counters['RCPT']:05d}"
        elif src == "Inventory" and old_dn.startswith("DN-"):
            seq_counters["DN"] += 1
            new_dn = f"DN-{seq_counters['DN']:05d}"
        elif src == "Sales" and old_dn.startswith("INV-") and len(old_dn) == 9:
            seq_counters["SINV"] += 1
            new_dn = f"INV-{seq_counters['SINV']:05d}"
        elif src == "Cash Disbursements" and old_dn.startswith("PAYREF-"):
            run_code = payrun_by_date.get(pdate) or last_payrun
            last_payrun = run_code
            payrun_seq[run_code] = payrun_seq.get(run_code, 0) + 1
            new_dn = f"PAYREF-{run_code}-{payrun_seq[run_code]:05d}"
        if new_dn and new_dn != old_dn:
            doc_remap[old_dn] = new_dn
            for row in rows:
                row["Document number"] = new_dn

    doc_token_re = re.compile(
        r"\b(?:EC-\d{4}|WIRE-\d{4}|RCPT-\d{5}|DN-\d{5}|INV-\d{5}|PAYREF-\d{4}-\d{5})\b"
    )
    if doc_remap:
        for _pdate, _slot, kind, payload in sortable:
            rows = payload if kind == "bg" else payload[3]
            old_memo = rows[0]["Memo"]
            new_memo = doc_token_re.sub(lambda m: doc_remap.get(m.group(0), m.group(0)), old_memo)
            if new_memo != old_memo:
                for row in rows:
                    row["Memo"] = new_memo

    # 7. Sequentially assign Entry numbers (GJ-{year}-{seq:07d}) and Line IDs (JEL-{seq:08d})
    entry_remap: dict[str, str] = {}
    planted_tag_maps: dict[int, dict[str, str]] = {i: {} for i in range(len(planted_records))}
    planted_truth_entries: dict[int, list[str]] = {i: [] for i in range(len(planted_records))}
    entries_by_num: dict[str, list[dict[str, str]]] = {}

    ledger_out = out_dir / "ledger.csv.gz"
    entry_seq = 0
    line_seq = 320  # Matches Practice's starting JEL-00000321 offset
    total_lines = 0

    with gzip.open(ledger_out, "wt", encoding="utf-8", newline="") as gz_fh:
        writer = csv.DictWriter(gz_fh, fieldnames=LEDGER_COLUMNS, lineterminator="\n")
        writer.writeheader()

        for pdate, _slot, kind, payload in sortable:
            entry_seq += 1
            new_en = f"GJ-{pdate.year:04d}-{entry_seq:07d}"
            if kind == "bg":
                rows = payload
                old_en = rows[0]["Entry number"]
                if old_en not in entry_remap:
                    entry_remap[old_en] = new_en
            else:
                rec_idx, tag, is_truth, rows = payload
                planted_tag_maps[rec_idx][tag] = new_en
                if is_truth:
                    planted_truth_entries[rec_idx].append(new_en)

            for l_idx, row in enumerate(rows, start=1):
                line_seq += 1
                lid = f"JEL-{line_seq:08d}"
                row["Entry number"] = new_en
                row["Line"] = str(l_idx)
                row["Line ID"] = lid
                row["Parent line ID"] = lid
                writer.writerow(row)
                total_lines += 1
            entries_by_num[new_en] = rows

    # 8. Copy & rename records/ with updated GJ-... cross-references + extra disclosures/delegations
    records_out = out_dir / "records"
    rename_records_directory(rec_src, records_out, plan, entry_remap=entry_remap)

    extra_disc: list[list[str]] = []
    extra_deleg: list[list[str]] = []
    for prec in planted_records:
        extra_disc.extend(prec.extra_disclosures)
        extra_deleg.extend(prec.extra_delegations)
    _append_csv_rows(records_out / "disclosures/all.csv", extra_disc)
    _append_csv_rows(records_out / "delegations/all.csv", extra_deleg)

    # 9. Materialize PBC document bundles (planted + sampled ordinary entries) & manifest.json + truth.json
    items_rows = _load_renamed_csv_rows(rec_src / "item_master/list.csv", plan)
    co_header = dtpl.CompanyHeader(
        name=plan.company_name,
        street=plan.company_street,
        city=plan.company_city,
        reg_no=plan.company_reg_no,
        primary_bank=plan.primary_bank,
        company_account=plan.company_bank_account,
    )
    routine_renderer = RoutineBundleRenderer(
        seed=seed,
        fiscal_year=plan.fiscal_year,
        company_header=co_header,
        entries=entries_by_num,
        staff=staff,
        suppliers=suppliers,
        customers=customers,
        items=items_rows,
    )

    docs_root = out_dir / "documents"
    docs_root.mkdir(parents=True, exist_ok=True)
    manifest: dict[str, list[dict[str, str]]] = {}
    truth_culprits: list[dict[str, Any]] = []
    truth_lookalikes: list[dict[str, Any]] = []
    all_planted_entries: set[str] = set()

    def _write_bundle_files(en: str, files: list[tuple[str, str, str, bytes]]) -> None:
        entry_dir = docs_root / en
        entry_dir.mkdir(parents=True, exist_ok=True)
        manifest_entries = manifest.setdefault(en, [])
        existing_fns = {m["filename"] for m in manifest_entries}
        for fname, mime, doc_type, content in files:
            (entry_dir / fname).write_bytes(content)
            if fname not in existing_fns:
                manifest_entries.append(
                    {
                        "filename": fname,
                        "mime_type": mime,
                        "document_type": doc_type,
                    }
                )
                existing_fns.add(fname)

    for rec_idx, prec in enumerate(planted_records):
        tag_map = planted_tag_maps[rec_idx]
        all_planted_entries.update(tag_map.values())
        entry_nums = planted_truth_entries[rec_idx]
        if prec.bundle_builder is not None:
            bundles = prec.bundle_builder(tag_map)
            for en, files in bundles.items():
                # Update any renumbered sequential doc references inside planted HTML/CSV docs
                remapped_files: list[tuple[str, str, str, bytes]] = []
                for fname, mime, doc_type, content in files:
                    if doc_remap and mime in ("text/html", "text/csv"):
                        txt = content.decode("utf-8", errors="replace")
                        new_txt = doc_token_re.sub(lambda m: doc_remap.get(m.group(0), m.group(0)), txt)
                        content = new_txt.encode("utf-8")
                    remapped_files.append((fname, mime, doc_type, content))
                # Top up planted bundles with any missing standard journal document types
                present_types = {dt_name for _, _, dt_name, _ in remapped_files}
                merged_files = list(remapped_files)
                if en in entries_by_num:
                    routine_companion = routine_renderer.render_routine_bundle(en)
                    for fname, mime, doc_type, content in routine_companion:
                        if doc_type not in present_types:
                            merged_files.append((fname, mime, doc_type, content))
                            present_types.add(doc_type)
                _write_bundle_files(en, merged_files)

        summary_text = (
            doc_token_re.sub(lambda m: doc_remap.get(m.group(0), m.group(0)), prec.summary)
            if doc_remap
            else prec.summary
        )
        if prec.is_culprit:
            truth_culprits.append(
                {
                    "person": prec.person_name,
                    "employee_id": prec.employee_id,
                    "scheme_family": prec.family,
                    "entry_numbers": entry_nums,
                    "proving_document_types": prec.proving_or_clearing_types,
                    "summary": summary_text,
                }
            )
        else:
            truth_lookalikes.append(
                {
                    "person": prec.person_name,
                    "employee_id": prec.employee_id,
                    "lookalike_family": prec.family,
                    "entry_numbers": entry_nums,
                    "clearing_document_types": prec.proving_or_clearing_types,
                    "summary": summary_text,
                }
            )

    # Materialize routine bundles for sampled ordinary background entries
    ordinary_sample = _sample_ordinary_entries(
        entries_by_num,
        excluded=all_planted_entries | set(manifest.keys()),
        target_count=num_routine_bundles,
        rng=rng,
    )
    for en in ordinary_sample:
        _write_bundle_files(en, routine_renderer.render_routine_bundle(en))

    (docs_root / "manifest.json").write_text(
        json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )

    case_json = {
        "generator": GENERATOR_NAME,
        "seed": seed,
        "company": plan.company_name,
        "fiscal_year": plan.fiscal_year,
        "ledger_lines": total_lines,
        "planted_culprits": len(truth_culprits),
        "planted_lookalikes": len(truth_lookalikes),
        "routine_renderer": ROUTINE_RENDERER_ENTRYPOINT,
    }
    (out_dir / "case.json").write_text(json.dumps(case_json, indent=2) + "\n", encoding="utf-8")

    truth_json = {
        "generator": GENERATOR_NAME,
        "seed": seed,
        "culprits": truth_culprits,
        "lookalikes": truth_lookalikes,
    }
    (out_dir / "truth.json").write_text(json.dumps(truth_json, indent=2) + "\n", encoding="utf-8")

    return {
        "case": case_json,
        "out_dir": str(out_dir),
        "unique_entries": entry_seq,
        "document_bundles": len(manifest),
        "neutralization": neutralization_stats,
    }


def main() -> None:
    """CLI entrypoint conforming to docs/GYM_CONTRACT.md."""
    parser = argparse.ArgumentParser(
        description="Generate a synthetic audit case by transplanting schemes into a renamed Practice background."
    )
    parser.add_argument("--seed", type=int, required=True, help="Deterministic RNG seed (e.g. 101)")
    parser.add_argument("--out", type=Path, required=True, help="Output case directory")
    parser.add_argument("--scale", type=int, default=DEFAULT_SCALE, help="Background ledger scale multiplier (1 or 10)")
    parser.add_argument("--culprits", type=int, default=DEFAULT_CULPRIT_COUNT, help="Number of culprit schemes to plant")
    parser.add_argument("--lookalikes", type=int, default=DEFAULT_LOOKALIKE_COUNT, help="Number of innocent look-alikes to plant")
    parser.add_argument("--practice-dir", type=Path, default=None, help="Optional explicit path to raw_data/practice")
    parser.add_argument("--use-gemini", action="store_true", help="Enable optional SHA-256 cached Gemini email wording variation")
    args = parser.parse_args()

    result = generate_case(
        seed=args.seed,
        out_dir=args.out,
        scale=args.scale,
        num_culprits=args.culprits,
        num_lookalikes=args.lookalikes,
        practice_dir=args.practice_dir,
        use_gemini=args.use_gemini,
    )
    c = result["case"]
    print(
        f"Generated {c['generator']} case seed={c['seed']} | {c['company']} (FY {c['fiscal_year']}) | "
        f"{c['ledger_lines']:,} lines ({result['unique_entries']:,} entries) | "
        f"{c['planted_culprits']} culprits, {c['planted_lookalikes']} look-alikes | "
        f"{result['document_bundles']} doc bundles -> {result['out_dir']}"
    )


if __name__ == "__main__":
    main()
