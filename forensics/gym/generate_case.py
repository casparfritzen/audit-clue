"""Synthetic Audit Clue case generator writing organizer-compatible datasets and ground truth.

Overview:
    Generates a complete fictional company case in the exact Cortea Practice layout:
    `ledger.csv.gz` (18 columns), `records/` (metadata-prefixed CSVs, policies, and
    covenant/agreement HTML files), `truth.json` (ground-truth culprits and look-alikes,
    never exposed to the pipeline under test), and `pbc_manifest.json.gz` (server-side
    document facts consumed only by `local_api.py`).

Use Cases:
    - CLI: `python -m forensics.gym.generate_case --seed 101 --out raw_data/gym/seed_101 --scale 1`
    - Producing artifact-free interleaved ledgers where planted culprit, look-alike, and
      background entries share identical ID pools, chronological ordering, and memo syntax.
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import gzip
import html
import json
from collections import defaultdict
from pathlib import Path
from typing import Any

from forensics.gym.company_synth import (
    ACCESS_RIGHTS_ROWS,
    AUTHORITY_MATRIX_ROWS,
    CompanyWorld,
    synthesize_company,
)
from forensics.gym.config import (
    CHART_OF_ACCOUNTS,
    DEFAULT_CULPRIT_COUNT,
    DEFAULT_GYM_ROOT,
    DEFAULT_LOOKALIKE_COUNT,
    HOLDOUT_SEEDS,
    LEDGER_COLUMNS,
    TUNING_SEEDS,
)
from forensics.gym.schemes import JournalBlueprint, build_all_events


def _write_metadata_csv(
    path: Path,
    meta_rows: list[tuple[str, str]],
    headers: list[str],
    rows: list[dict[str, Any]],
) -> None:
    """Write a Cortea metadata-prefixed CSV (key-value header, blank line, table)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        for k, v in meta_rows:
            writer.writerow([k, v])
        writer.writerow([])
        writer.writerow(headers)
        for r in rows:
            writer.writerow([r.get(h, "") for h in headers])


def _write_policy_html(path: Path, world: CompanyWorld, code: str, title: str, rows: list[tuple[str, str]]) -> None:
    """Write a corporate policy HTML file matching Practice's `policy/POL-*.html` layout."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tr_html = "".join(
        f"<tr><th>{html.escape(k)}</th><td>{html.escape(v)}</td></tr>" for k, v in rows
    )
    body = (
        f"<!doctype html><html lang='en'><head><meta charset='utf-8'>"
        f"<title>{html.escape(title)} {html.escape(code)}</title></head><body>"
        f"<h1>{html.escape(world.company_name)} · {html.escape(title)} · {html.escape(code)}</h1>"
        f"<p>{html.escape(world.company_address)} · {html.escape(world.company_city)} · "
        f"{html.escape(world.company_reg_no)} · Synthetic challenge record</p>"
        f"<table>{tr_html}</table></body></html>"
    )
    path.write_text(body, encoding="utf-8")


def _seed_split(seed: int) -> str:
    if seed in TUNING_SEEDS:
        return "tuning"
    if seed in HOLDOUT_SEEDS:
        return "holdout"
    return "custom"


def _write_records_tree(
    records_dir: Path,
    world: CompanyWorld,
    blueprints: list[JournalBlueprint],
) -> None:
    """Write the complete `records/` directory matching Practice filenames and schemas."""
    fy = world.fiscal_year
    records_dir.mkdir(parents=True, exist_ok=True)
    index_entries: list[dict[str, str]] = []

    def reg(rel: str, kind: str, subject_ids: str, title: str) -> None:
        index_entries.append({"path": rel, "kind": kind, "subject ids": subject_ids, "title": title})

    # Staff directory
    _write_metadata_csv(
        records_dir / "company/staff-directory.csv",
        [("Record", "Staff directory"), ("Source", world.company_name), ("Number", "Staff directory")],
        ["Person ID", "Employee no", "Name", "Title", "Department", "Site", "Manager"],
        [m.as_csv_row() for m in world.staff],
    )
    reg("company/staff-directory.csv", "company", "", "Staff directory")

    # Suppliers & Customers
    _write_metadata_csv(
        records_dir / "company/supplier-list.csv",
        [("Record", "Supplier list"), ("Source", world.company_name), ("Number", "Supplier list")],
        ["Supplier ID", "Name", "Category", "City"],
        [s.as_csv_row() for s in world.suppliers],
    )
    reg("company/supplier-list.csv", "company", "", "Supplier list")

    _write_metadata_csv(
        records_dir / "company/customer-list.csv",
        [("Record", "Customer list"), ("Source", world.company_name), ("Number", "Customer list")],
        ["Customer ID", "Name", "City"],
        [c.as_csv_row() for c in world.customers],
    )
    reg("company/customer-list.csv", "company", "", "Customer list")

    # Authority matrix & Access rights (in both company/ and top-level dirs like Practice)
    for rel in ("company/authority-matrix.csv", "authority_matrix/all.csv"):
        _write_metadata_csv(
            records_dir / rel,
            [("Record", "Authority matrix"), ("Source", world.company_name), ("Number", "Authority matrix")],
            ["Role", "Title", "Approval limit", "Scope"],
            list(AUTHORITY_MATRIX_ROWS),
        )
        reg(rel, "company" if rel.startswith("company/") else "authority_matrix", "" if rel.startswith("company/") else "all", "Authority matrix")

    for rel in ("company/access-rights.csv", "access_rights/all.csv"):
        _write_metadata_csv(
            records_dir / rel,
            [("Record", "System access rights listing"), ("Source", world.company_name), ("Number", "Access rights")],
            ["Role", "Title", "Right"],
            list(ACCESS_RIGHTS_ROWS),
        )
        reg(rel, "company" if rel.startswith("company/") else "access_rights", "" if rel.startswith("company/") else "all", "Access rights")

    # Chart of accounts
    _write_metadata_csv(
        records_dir / "chart_of_accounts/all.csv",
        [("Record", "Chart of accounts"), ("Source", world.company_name), ("Number", "Chart of accounts")],
        ["Account", "Name"],
        [{"Account": c, "Name": n} for c, n in CHART_OF_ACCOUNTS],
    )
    reg("chart_of_accounts/all.csv", "chart_of_accounts", "all", "Chart of accounts")

    # Disclosures & Delegations
    _write_metadata_csv(
        records_dir / "disclosures/all.csv",
        [
            ("Record", "Register of disclosed outside interests"),
            ("Source", world.company_name),
            ("Number", "Disclosures register"),
            ("Filter", "all"),
            ("Page", "1"),
            ("Further pages", "no"),
        ],
        ["Filed on", "Employee", "Supplier", "Supplier ID", "Nature"],
        sorted(world.disclosures, key=lambda r: r.get("Filed on", "")),
    )
    reg("disclosures/all.csv", "disclosures", "all", "Disclosures register")

    _write_metadata_csv(
        records_dir / "delegations/all.csv",
        [
            ("Record", "Register of delegated approval authority"),
            ("Source", world.company_name),
            ("Number", "Delegations register"),
            ("Filter", "all"),
            ("Page", "1"),
            ("Further pages", "no"),
        ],
        ["From", "To", "Valid from", "Valid to", "Scope"],
        sorted(world.delegations, key=lambda r: (r.get("Valid from", ""), r.get("To", ""))),
    )
    reg("delegations/all.csv", "delegations", "all", "Delegations register")

    # Item master, Share register, Opening items, Tax filings
    _write_metadata_csv(
        records_dir / "item_master/list.csv",
        [("Record", "Item master data"), ("Source", world.company_name), ("Number", "Item master data"), ("Page", "1"), ("Further pages", "no")],
        ["Item", "Description", "Unit", "Standard cost", "Stocked at", "Reorder quantity"],
        world.items,
    )
    reg("item_master/list.csv", "item_master", "all", "Item master data")

    _write_metadata_csv(
        records_dir / "share_register/all.csv",
        [("Record", "Share register"), ("Source", world.company_name), ("Number", "Share register")],
        ["Holder", "Class", "Shares", "Par value", "Paid in", "Acquired on"],
        [
            {
                "Holder": f"{world.company_name.split()[0]} Group Holdings Inc",
                "Class": "common",
                "Shares": "10000",
                "Par value": "200.00",
                "Paid in": "10000000.00",
                "Acquired on": f"{fy - 14:04d}-10-15",
            }
        ],
    )
    reg("share_register/all.csv", "share_register", "all", "Share register")

    _write_metadata_csv(
        records_dir / "opening_items/all.csv",
        [("Record", "Opening receivables and payables"), ("Source", world.company_name), ("Number", "Opening items"), ("Filter", "all")],
        ["Type", "Party", "Document", "Document date", "Amount", "Settled by"],
        [],
    )
    reg("opening_items/all.csv", "opening_items", "all", "Opening items")

    _write_metadata_csv(
        records_dir / "tax_filings/all.csv",
        [("Record", "Tax filings register"), ("Source", world.company_name), ("Number", "Tax filings"), ("Filter", "all")],
        ["Filed on", "Tax", "Period", "Tax authority", "Amount", "Journal entry"],
        [],
    )
    reg("tax_filings/all.csv", "tax_filings", "all", "Tax filings")

    # Policies matching Practice POL-DOA, POL-EXP, POL-PAY, POL-PROC, POL-REV
    policies: list[tuple[str, str, list[tuple[str, str]]]] = [
        (
            "POL-DOA",
            "Delegation of authority policy",
            [
                ("Policy", "POL-DOA"),
                ("Effective", f"{fy - 1:04d}-01-01"),
                ("Owner", "Chief financial officer"),
                ("Basis", "approval limits per role in authority_matrix"),
                ("Journals", "approved in the workflow; outside it only under a written delegation"),
                ("Period end", "the controller delegates journal approval to the ledger team for the close"),
            ],
        ),
        (
            "POL-EXP",
            "Travel and expenses policy",
            [
                ("Policy", "POL-EXP"),
                ("Effective", f"{fy - 1:04d}-01-01"),
                ("Owner", "Financial controller"),
                ("Second approval from", "USD 500.00"),
                ("Receipt required from", "USD 60.00"),
                ("Daily allowance", "per travel policy without receipt"),
                ("Reimbursement", "to the employee's registered account"),
            ],
        ),
        (
            "POL-PAY",
            "Payments and bank details policy",
            [
                ("Policy", "POL-PAY"),
                ("Effective", f"{fy - 1:04d}-01-01"),
                ("Owner", "Treasury manager"),
                ("Supplier bank changes", "written notice on the supplier record, entered by supplier maintenance"),
                ("Payment runs", "Tuesday and Thursday"),
                ("Payroll bank changes", "signed form from the employee"),
                ("Duplicate check override", "by accounts payable with reason"),
            ],
        ),
        (
            "POL-PROC",
            "Procurement policy",
            [
                ("Policy", "POL-PROC"),
                ("Effective", f"{fy - 1:04d}-01-01"),
                ("Owner", "Procurement director"),
                ("Purchase order required", "Yes"),
                ("Three way match", "invoice, order and goods receipt for goods"),
                ("New supplier", "requested by the business, set up by supplier maintenance"),
                ("Interests", "declare before a related supplier is taken on"),
            ],
        ),
        (
            "POL-REV",
            "Revenue recognition policy",
            [
                ("Policy", "POL-REV"),
                ("Effective", f"{fy - 1:04d}-01-01"),
                ("Owner", "Financial controller"),
                ("Goods", "on shipment"),
                ("Bill and hold", "only under a signed customer agreement"),
                ("Advance billing", "only under contract"),
                ("Release without shipment", "billing or sales may lift the hold; the change is logged"),
            ],
        ),
    ]
    for code, title, rows in policies:
        rel = f"policy/{code}.html"
        _write_policy_html(records_dir / rel, world, code, title, rows)
        reg(rel, "policy", code, title)

    # Covenant certificates (Q1-Q4)
    for q in range(1, 5):
        rel = f"covenant_certificate/TL-01-{fy}-Q{q}.html"
        _write_policy_html(
            records_dir / rel,
            world,
            f"TL-01-{fy}-Q{q}",
            "Covenant compliance certificate",
            [
                ("Facility", "TL-01"),
                ("Quarter", f"{fy}-Q{q}"),
                ("Leverage", "at most 3.50 | 2.85"),
                ("Interest cover", "at least 4.00 | 5.40"),
                ("Covenants complied with", "Yes"),
            ],
        )
        reg(rel, "covenant_certificate", f"TL-01-{fy}-Q{q}", "Covenant compliance certificate")

    # Monthly & annual trial balances computed from actual ledger blueprints
    by_period_acct: dict[str, dict[str, list[float]]] = defaultdict(lambda: defaultdict(lambda: [0.0, 0.0]))
    for bp in blueprints:
        ym = f"{bp.posting_date.year:04d}-{bp.posting_date.month:02d}"
        for ln in bp.lines:
            acc = world.account_label(ln.account_code)
            by_period_acct[ym][acc][0] += ln.debit
            by_period_acct[ym][acc][1] += ln.credit
            if bp.posting_date.year == fy:
                by_period_acct[str(fy)][acc][0] += ln.debit
                by_period_acct[str(fy)][acc][1] += ln.credit

    for period, acct_map in sorted(by_period_acct.items()):
        rel = f"trial_balance/{period}.csv"
        tb_rows = [
            {
                "Account": acc,
                "Opening balance": "0.00",
                "Debits": f"{dr:.2f}",
                "Credits": f"{cr:.2f}",
                "Closing balance": f"{dr - cr:.2f}",
            }
            for acc, (dr, cr) in sorted(acct_map.items())
        ]
        _write_metadata_csv(
            records_dir / rel,
            [("Record", "Trial balance"), ("Source", world.company_name), ("Period", period)],
            ["Account", "Opening balance", "Debits", "Credits", "Closing balance"],
            tb_rows,
        )
        reg(rel, "trial_balance", period, f"Trial balance {period}")

    # Write records/index.csv (plain CSV without metadata preamble, matching Practice!)
    with open(records_dir / "index.csv", "w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=["path", "kind", "subject ids", "title"])
        writer.writeheader()
        for item in sorted(index_entries, key=lambda r: r["path"]):
            writer.writerow(item)


def generate_case(
    *,
    seed: int,
    out_dir: str | Path,
    scale: int = 1,
    num_culprits: int = DEFAULT_CULPRIT_COUNT,
    num_lookalikes: int = DEFAULT_LOOKALIKE_COUNT,
) -> dict[str, Any]:
    """Generate a complete Audit Clue gym case on disk and return its summary & truth."""
    out_path = Path(out_dir)
    out_path.mkdir(parents=True, exist_ok=True)

    world = synthesize_company(seed=seed, scale=scale)
    blueprints, truth_draft = build_all_events(
        world,
        num_culprits=num_culprits,
        num_lookalikes=num_lookalikes,
    )

    # Interleave background + culprit + look-alike entries chronologically with random tiebreaker.
    # Opening balance entry stays first on Jan 1; all other entries are strictly date-sorted.
    opening = blueprints[0]
    rest = blueprints[1:]
    rest.sort(key=lambda bp: (bp.posting_date, bp.sort_jitter))
    ordered = [opening] + rest

    # Assign sequential Entry numbers and Line IDs AFTER interleaving (zero ID-range artifacts!)
    scheme_entry_map: dict[str, list[str]] = defaultdict(list)
    pbc_entries: dict[str, dict[str, Any]] = {}
    ledger_path = out_path / "ledger.csv.gz"

    line_seq = 100
    total_rows = 0
    with gzip.open(ledger_path, "wt", encoding="utf-8", newline="") as gz:
        writer = csv.writer(gz)
        writer.writerow(LEDGER_COLUMNS)
        for entry_seq, bp in enumerate(ordered, start=1):
            entry_no = f"GJ-{bp.posting_date.year:04d}-{entry_seq:07d}"
            bp.entry_number = entry_no
            if bp.scheme_id:
                scheme_entry_map[bp.scheme_id].append(entry_no)

            date_str = bp.posting_date.strftime("%m/%d/%Y")
            for line_idx, ln in enumerate(bp.lines, start=1):
                line_seq += 1
                line_id = f"JEL-{line_seq:08d}"
                writer.writerow(
                    [
                        entry_no,
                        str(line_idx),
                        line_id,
                        line_id,
                        date_str,
                        bp.source,
                        bp.document_number,
                        bp.memo,
                        world.account_label(ln.account_code),
                        f"{ln.debit:.2f}" if ln.debit > 0 else "",
                        f"{ln.credit:.2f}" if ln.credit > 0 else "",
                        bp.preparer_name,
                        bp.approver_name,
                        "posted",
                        world.company_name,
                        world.company_code,
                        bp.preparer_id,
                        bp.approver_id,
                    ]
                )
                total_rows += 1

            pbc_entries[entry_no] = {
                "posting_date": bp.posting_date.isoformat(),
                "source": bp.source,
                "document_number": bp.document_number,
                "memo": bp.memo,
                "preparer_id": bp.preparer_id,
                "approver_id": bp.approver_id,
                "doc_bundle_type": bp.doc_bundle_type,
                "doc_facts": bp.doc_facts,
            }

    # Write records/ folder
    _write_records_tree(out_path / "records", world, ordered)

    # Finalize truth.json with exact interleaved Entry numbers
    for c in truth_draft["culprits"]:
        c["entry_numbers"] = sorted(scheme_entry_map.get(c["scheme_id"], []))
    for la in truth_draft["lookalikes"]:
        la["entry_numbers"] = sorted(scheme_entry_map.get(la["lookalike_id"], []))

    truth_payload: dict[str, Any] = {
        "seed": seed,
        "split": _seed_split(seed),
        "scale": scale,
        "fiscal_year": world.fiscal_year,
        "company_name": world.company_name,
        "company_code": world.company_code,
        "ledger_rows": total_rows,
        "unique_entries": len(ordered),
        "culprits": truth_draft["culprits"],
        "lookalikes": truth_draft["lookalikes"],
        "generated_at": dt.datetime.now(dt.timezone.utc).isoformat(),
    }
    (out_path / "truth.json").write_text(json.dumps(truth_payload, indent=2), encoding="utf-8")

    case_summary = {
        "generator": "core", "seed": seed, "company": world.company_name,
        "fiscal_year": world.fiscal_year, "ledger_lines": total_rows, "scale": scale,
        "planted_culprits": len(truth_draft["culprits"]),
        "planted_lookalikes": len(truth_draft["lookalikes"]),
    }
    (out_path / "case.json").write_text(json.dumps(case_summary, indent=2), encoding="utf-8")

    # Write server-only PBC manifest (gzipped for fast scale=10 I/O)
    manifest_payload = {
        "seed": seed,
        "company": {
            "fiscal_year": world.fiscal_year,
            "company_name": world.company_name,
            "company_code": world.company_code,
            "company_reg_no": world.company_reg_no,
            "company_address": world.company_address,
            "company_city": world.company_city,
            "bank_name": world.bank_name,
            "main_bank_account": world.main_bank_account,
            "payroll_bank_account": world.payroll_bank_account,
        },
        "staff_by_pid": {
            m.person_id: {
                **m.as_csv_row(),
                "bank_account": m.bank_account,
                "address": m.address,
                "hire_date": m.hire_date,
                "terminated_on": m.terminated_on,
            }
            for m in world.staff
        },
        "suppliers_by_id": {
            s.supplier_id: {
                "supplier_id": s.supplier_id,
                "name": s.name,
                "category": s.category,
                "city": s.city,
                "remittance_account": s.remittance_account,
                "registry_no": s.registry_no,
                "address": s.address,
                "onboarded_on": s.onboarded_on,
                "onboarded_by_pid": s.onboarded_by_pid,
                "terms_days": s.terms_days,
                "incorporated_on": s.incorporated_on,
                "owner_name": s.owner_name,
                "owner_holding_pct": s.owner_holding_pct,
                "status": s.status,
            }
            for s in world.suppliers
        },
        "customers_by_id": {
            c.customer_id: {
                "customer_id": c.customer_id,
                "name": c.name,
                "city": c.city,
                "bank_account": c.bank_account,
                "registry_no": c.registry_no,
                "address": c.address,
                "terms_days": c.terms_days,
                "account_rep_pid": c.account_rep_pid,
                "has_advance_billing": c.has_advance_billing,
                "contract_ref": c.contract_ref,
            }
            for c in world.customers
        },
        "entries": pbc_entries,
    }
    with gzip.open(out_path / "pbc_manifest.json.gz", "wt", encoding="utf-8") as gz_m:
        json.dump(manifest_payload, gz_m, separators=(",", ":"))

    return truth_payload


def main() -> None:
    """CLI entrypoint for generating one synthetic Audit Clue case."""
    parser = argparse.ArgumentParser(description="Generate a synthetic Audit Clue gym case.")
    parser.add_argument("--seed", type=int, required=True, help="Deterministic integer seed (tuning: 101-105, hold-out: 901-905).")
    parser.add_argument("--out", type=str, default=None, help="Output directory (default: raw_data/gym/seed_<N>_s<scale>).")
    parser.add_argument("--scale", type=int, choices=(1, 10), default=1, help="Dataset scale multiplier (1 or 10).")
    parser.add_argument("--culprits", type=int, default=DEFAULT_CULPRIT_COUNT, help="Number of culprit schemes to plant (default: 8).")
    parser.add_argument("--lookalikes", type=int, default=DEFAULT_LOOKALIKE_COUNT, help="Number of innocent look-alikes to plant (default: 9).")
    args = parser.parse_args()

    out_dir = Path(args.out) if args.out else (DEFAULT_GYM_ROOT / f"seed_{args.seed}_s{args.scale}")
    truth = generate_case(
        seed=args.seed,
        out_dir=out_dir,
        scale=args.scale,
        num_culprits=args.culprits,
        num_lookalikes=args.lookalikes,
    )
    print(
        f"Generated gym case seed={truth['seed']} ({truth['split']}) | company={truth['company_name']} "
        f"(FY {truth['fiscal_year']}) | rows={truth['ledger_rows']:,} | entries={truth['unique_entries']:,} "
        f"| culprits={len(truth['culprits'])} | lookalikes={len(truth['lookalikes'])} -> {out_dir}"
    )


if __name__ == "__main__":
    main()
