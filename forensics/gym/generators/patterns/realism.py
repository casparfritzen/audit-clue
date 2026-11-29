"""Side-by-side statistical realism comparison against the real Practice ledger.

Overview:
    Computes summary distributions for a generated case ledger alongside the
    Practice ledger (``raw_data/practice/ledger.csv.gz``):
    - Entries per ``Source`` (share of total entries)
    - Lines per entry distribution (`2`, `3`, `4`, `5+`) and mean
    - Debit amount quantiles (`p50`, `p90`, mean, whole-dollar share) per account family
    - Preparer and approver concentration (SYSTEM share, blank-approver share,
      human Top-1 share, human Top-5 share, human HHI)
    - Share of manual journals (``Source == 'General'`` and non-SYSTEM entries)
    Ranks and reports where the generated case differs most from Practice.

Use Cases:
    - CLI: ``python -m forensics.gym.generators.patterns.realism --case /tmp/case_101``
"""

from __future__ import annotations

import argparse
import csv
import gzip
import json
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from forensics.case_schema import LEDGER_FIELDS, resolve_headers
from forensics.gym.generators.patterns.config import DEFAULT_PRACTICE_DIR


def _account_family(acct: str) -> str:
    u = acct.upper()
    if any(k in u for k in ("CASH ", "BANK", "BNK-", "DEPOSIT INTEREST", "INTEREST 001", "INTEREST EARNED", "INTEREST RECEIVABLE")):
        return "cash_and_bank"
    if any(k in u for k in ("AR 001", "AP 001", "SALES TAX", "RECEIVABLE", "PAYABLE", "DEBTORS", "CREDITORS", "VAT", "GST")):
        return "working_capital_ar_ap"
    if any(k in u for k in ("REVENUE", "TURNOVER", "NET SALES", "SALES INCOME")):
        return "revenue"
    if any(k in u for k in ("INVENTORY", "COGS", "COST OF SALES", "COST OF GOODS", "STOCK", "CONSUMABLE STORES")):
        return "inventory_and_cogs"
    if any(k in u for k in ("WAGES", "SALAR", "PAYROLL", "WH PAYABLE", "STAFF COSTS", "EMPLOYEE COMPENSATION", "PAYE", "SOCIAL SECURITY")):
        return "payroll"
    if any(k in u for k in ("FIXED ASSET", "PLANT AND MACHINERY", "EQUIPMENT", "LAND", "BUILDINGS", "PREMISES", "DEPR", "LOAN", "BORROWINGS", "CREDIT", "INTEREST EXPENSE", "FINANCE COSTS", "CAPITAL", "SHARE", "DIVIDEND", "RETAINED")):
        return "capex_and_treasury"
    return "operating_expenses"


def _percentile(sorted_vals: list[float], q: float) -> float:
    if not sorted_vals:
        return 0.0
    idx = min(len(sorted_vals) - 1, max(0, int(round(q * (len(sorted_vals) - 1)))))
    return round(sorted_vals[idx], 2)


def summarize_ledger(ledger_gz_path: Path) -> dict[str, Any]:
    """Compute entry-level and line-level statistical summaries from ``ledger.csv.gz``."""
    entries_by_source: Counter[str] = Counter()
    lines_per_entry: Counter[str] = Counter()
    entry_source: dict[str, str] = {}
    entry_prep: dict[str, str] = {}
    entry_app: dict[str, str] = {}
    amounts_by_family: dict[str, list[float]] = defaultdict(list)

    total_lines = 0
    with gzip.open(ledger_gz_path, "rt", encoding="utf-8") as fh:
        reader = csv.DictReader(fh)
        col_map = resolve_headers(list(reader.fieldnames or ()), LEDGER_FIELDS)
        c_eno = col_map.get("Entry number", "Entry number")
        c_src = col_map.get("Source", "Source")
        c_prep = col_map.get("Preparer", "Preparer")
        c_app = col_map.get("Approver", "Approver")
        c_dr = col_map.get("Debit", "Debit")
        c_acct = col_map.get("Account", "Account")
        for row in reader:
            total_lines += 1
            eno = row[c_eno]
            lines_per_entry[eno] += 1
            if eno not in entry_source:
                src = row[c_src]
                entry_source[eno] = src
                entries_by_source[src] += 1
                entry_prep[eno] = row[c_prep]
                entry_app[eno] = row[c_app]
            dr_s = row[c_dr]
            if dr_s:
                amt = float(dr_s)
                if amt > 0:
                    amounts_by_family[_account_family(row[c_acct])].append(amt)

    n_entries = max(1, len(entry_source))
    source_shares = {
        src: round(100.0 * cnt / n_entries, 2)
        for src, cnt in sorted(entries_by_source.items())
    }

    lpe_buckets: Counter[str] = Counter()
    for cnt in lines_per_entry.values():
        key = str(cnt) if cnt <= 4 else "5+"
        lpe_buckets[key] += 1
    lines_dist = {k: round(100.0 * lpe_buckets.get(k, 0) / n_entries, 2) for k in ("2", "3", "4", "5+")}
    mean_lpe = round(total_lines / n_entries, 3)

    fam_stats: dict[str, dict[str, float]] = {}
    for fam, vals in sorted(amounts_by_family.items()):
        svals = sorted(vals)
        whole = sum(1 for v in svals if abs(v - round(v)) < 1e-6)
        fam_stats[fam] = {
            "count": len(svals),
            "p50": _percentile(svals, 0.50),
            "p90": _percentile(svals, 0.90),
            "mean": round(sum(svals) / len(svals), 2),
            "whole_dollar_pct": round(100.0 * whole / len(svals), 2),
        }

    # Preparer & Approver concentration
    sys_prep = sum(1 for p in entry_prep.values() if p == "SYSTEM")
    human_preps = Counter(p for p in entry_prep.values() if p and p != "SYSTEM")
    tot_h_prep = max(1, sum(human_preps.values()))
    prep_top1 = round(100.0 * (human_preps.most_common(1)[0][1] / tot_h_prep), 2) if human_preps else 0.0
    prep_top5 = round(100.0 * sum(c for _, c in human_preps.most_common(5)) / tot_h_prep, 2) if human_preps else 0.0
    prep_hhi = round(sum((c / tot_h_prep) ** 2 for c in human_preps.values()), 4)

    blank_app = sum(1 for a in entry_app.values() if not a)
    human_apps = Counter(a for a in entry_app.values() if a)
    tot_h_app = max(1, sum(human_apps.values()))
    app_top1 = round(100.0 * (human_apps.most_common(1)[0][1] / tot_h_app), 2) if human_apps else 0.0
    app_top5 = round(100.0 * sum(c for _, c in human_apps.most_common(5)) / tot_h_app, 2) if human_apps else 0.0
    app_hhi = round(sum((c / tot_h_app) ** 2 for c in human_apps.values()), 4)

    return {
        "total_lines": total_lines,
        "unique_entries": len(entry_source),
        "mean_lines_per_entry": mean_lpe,
        "entries_per_source_pct": source_shares,
        "lines_per_entry_pct": lines_dist,
        "amount_distributions": fam_stats,
        "concentration": {
            "system_preparer_entry_pct": round(100.0 * sys_prep / n_entries, 2),
            "human_preparer_distinct": len(human_preps),
            "human_preparer_top1_pct": prep_top1,
            "human_preparer_top5_pct": prep_top5,
            "human_preparer_hhi": prep_hhi,
            "blank_approver_entry_pct": round(100.0 * blank_app / n_entries, 2),
            "human_approver_distinct": len(human_apps),
            "human_approver_top1_pct": app_top1,
            "human_approver_top5_pct": app_top5,
            "human_approver_hhi": app_hhi,
        },
        "manual_journals": {
            "general_source_entry_pct": round(100.0 * entries_by_source.get("General", 0) / n_entries, 2),
            "non_system_entry_pct": round(100.0 * (n_entries - sys_prep) / n_entries, 2),
        },
    }


def compare_realism(case_dir: str | Path, practice_dir: str | Path = DEFAULT_PRACTICE_DIR) -> dict[str, Any]:
    """Compare a generated case ledger against Practice and highlight largest differences."""
    gen_stats = summarize_ledger(Path(case_dir) / "ledger.csv.gz")
    prac_stats = summarize_ledger(Path(practice_dir) / "ledger.csv.gz")

    diffs: list[tuple[float, str]] = []

    all_sources = sorted(set(gen_stats["entries_per_source_pct"]) | set(prac_stats["entries_per_source_pct"]))
    source_table: dict[str, dict[str, float]] = {}
    for src in all_sources:
        gv = gen_stats["entries_per_source_pct"].get(src, 0.0)
        pv = prac_stats["entries_per_source_pct"].get(src, 0.0)
        delta = round(gv - pv, 2)
        source_table[src] = {"generated_pct": gv, "practice_pct": pv, "diff_pp": delta}
        diffs.append((abs(delta), f"Entries share for source '{src}': generated {gv:.2f}% vs Practice {pv:.2f}% ({delta:+.2f} pp)"))

    for k in ("2", "3", "4", "5+"):
        gv = gen_stats["lines_per_entry_pct"][k]
        pv = prac_stats["lines_per_entry_pct"][k]
        delta = round(gv - pv, 2)
        diffs.append((abs(delta), f"Lines-per-entry bucket '{k}': generated {gv:.2f}% vs Practice {pv:.2f}% ({delta:+.2f} pp)"))

    for ck, label in (
        ("human_preparer_top1_pct", "Top-1 human preparer share"),
        ("human_preparer_top5_pct", "Top-5 human preparer share"),
        ("human_approver_top1_pct", "Top-1 human approver share"),
        ("blank_approver_entry_pct", "Blank-approver entry share"),
        ("system_preparer_entry_pct", "SYSTEM preparer entry share"),
    ):
        gv = gen_stats["concentration"][ck]
        pv = prac_stats["concentration"][ck]
        delta = round(gv - pv, 2)
        diffs.append((abs(delta), f"{label}: generated {gv:.2f}% vs Practice {pv:.2f}% ({delta:+.2f} pp)"))

    fam_comparison: dict[str, Any] = {}
    for fam in sorted(set(gen_stats["amount_distributions"]) & set(prac_stats["amount_distributions"])):
        gf = gen_stats["amount_distributions"][fam]
        pf = prac_stats["amount_distributions"][fam]
        ratio_p50 = round(gf["p50"] / max(0.01, pf["p50"]), 2)
        fam_comparison[fam] = {
            "generated_p50": gf["p50"],
            "practice_p50": pf["p50"],
            "p50_ratio": ratio_p50,
            "generated_p90": gf["p90"],
            "practice_p90": pf["p90"],
        }
        pct_gap = abs(ratio_p50 - 1.0) * 15.0
        diffs.append((pct_gap, f"Median debit in '{fam}': generated ${gf['p50']:,.2f} vs Practice ${pf['p50']:,.2f} ({ratio_p50:.2f}x)"))

    diffs.sort(key=lambda x: x[0], reverse=True)
    largest_differences = [msg for _, msg in diffs[:6]]

    return {
        "generated": gen_stats,
        "practice": prac_stats,
        "source_share_comparison": source_table,
        "amount_median_comparison": fam_comparison,
        "largest_differences": largest_differences,
    }


def format_markdown_report(comp: dict[str, Any]) -> str:
    """Format a concise Markdown side-by-side comparison table."""
    g = comp["generated"]
    p = comp["practice"]
    lines = [
        "### Side-by-Side Realism Summary (Generated vs Practice)",
        f"- **Total lines / Unique entries**: Generated `{g['total_lines']:,}` / `{g['unique_entries']:,}` ({g['mean_lines_per_entry']} lines/entry) vs Practice `{p['total_lines']:,}` / `{p['unique_entries']:,}` ({p['mean_lines_per_entry']} lines/entry)",
        f"- **Manual journals (`General` source)**: Generated `{g['manual_journals']['general_source_entry_pct']}%` vs Practice `{p['manual_journals']['general_source_entry_pct']}%`",
        f"- **Non-SYSTEM entries**: Generated `{g['manual_journals']['non_system_entry_pct']}%` vs Practice `{p['manual_journals']['non_system_entry_pct']}%`",
        f"- **Human Preparer Top-1 / Top-5 / HHI**: Generated `{g['concentration']['human_preparer_top1_pct']}%` / `{g['concentration']['human_preparer_top5_pct']}%` / `{g['concentration']['human_preparer_hhi']}` vs Practice `{p['concentration']['human_preparer_top1_pct']}%` / `{p['concentration']['human_preparer_top5_pct']}%` / `{p['concentration']['human_preparer_hhi']}`",
        f"- **Human Approver Top-1 / Top-5 / HHI**: Generated `{g['concentration']['human_approver_top1_pct']}%` / `{g['concentration']['human_approver_top5_pct']}%` / `{g['concentration']['human_approver_hhi']}` vs Practice `{p['concentration']['human_approver_top1_pct']}%` / `{p['concentration']['human_approver_top5_pct']}%` / `{p['concentration']['human_approver_hhi']}`",
        "",
        "| Source | Generated (%) | Practice (%) | Diff (pp) |",
        "|---|---:|---:|---:|",
    ]
    for src, row in comp["source_share_comparison"].items():
        lines.append(f"| {src} | {row['generated_pct']:.2f} | {row['practice_pct']:.2f} | {row['diff_pp']:+.2f} |")
    lines.append("")
    lines.append("| Account Family | Generated p50 ($) | Practice p50 ($) | Generated p90 ($) | Practice p90 ($) |")
    lines.append("|---|---:|---:|---:|---:|")
    for fam in sorted(comp["amount_median_comparison"]):
        gf = g["amount_distributions"][fam]
        pf = p["amount_distributions"][fam]
        lines.append(f"| {fam} | {gf['p50']:,.2f} | {pf['p50']:,.2f} | {gf['p90']:,.2f} | {pf['p90']:,.2f} |")
    lines.append("")
    lines.append("#### Where Generated Differs Most")
    for item in comp["largest_differences"]:
        lines.append(f"- {item}")
    return "\n".join(lines)


def main() -> None:
    """CLI entrypoint for ``python -m forensics.gym.generators.patterns.realism``."""
    parser = argparse.ArgumentParser(description="Compare statistical realism of a generated case against Practice.")
    parser.add_argument("--case", required=True, help="Generated case directory")
    parser.add_argument("--practice", default=str(DEFAULT_PRACTICE_DIR), help="Practice dataset directory")
    parser.add_argument("--json", action="store_true", help="Print full JSON instead of Markdown summary")
    args = parser.parse_args()

    comp = compare_realism(args.case, args.practice)
    if args.json:
        print(json.dumps(comp, indent=2))
    else:
        print(format_markdown_report(comp))


if __name__ == "__main__":
    main()
