"""Resolve ledger account and journal roles once, then expose exact matches to SQL."""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter, defaultdict
from typing import Any

# These terms describe accounting functions independently of account numbering.
_ACCOUNT_TERMS = {
    "payables": r"\b(ap|accounts? payable|trade creditors?|creditors? control|trade payables?)\b",
    "receivables": r"\b(ar|accounts? receivable|trade debtors?|debtors? control|trade receivables?)\b",
    "cash": r"\b(cash|bank account|bank balance|operating bank|cash equivalents?|(?:payroll|wages) (?:clearing|funding|disbursement) bank)\b",
    "payroll_expense": r"\b(wages?|salar\w*|payroll expense|staff costs?|staff compensation|employee compensation)\b",
    "fixed_assets": r"\b(fixed assets?|property and equipment|plant (?:and )?(?:assets?|equipment|machinery)|machinery (?:and )?equipment|capital equipment|equipment additions|ppe)\b",
    "buildings": r"\b(buildings?|premises)$",
    "land": r"\bland(?: parcels?| holdings?)?$",
    "inventory_adjustment": r"\b(inventory adj\w*|stock count|stock variance|inventory variance|stock adjustments?)\b",
    "inventory": r"\b(inventory|stock on hand|merchandise stock|consumable stores)\b",
    "revenue": r"\b(revenue|product sales|net sales|sales income|turnover|sales of goods)\b",
    "rent": r"\b(rent|lease expense|occupancy expense|berth concessions)\b",
    "insurance": r"\b(insurance|insured premiums?)\b",
    "tax": r"\b(tax\w*|vat|gst|levy)\b",
    "withholding": r"\b(wh payable|withhold\w*|paye)\b",
    "sales_tax": r"\b(sales tax|output vat|gst payable)\b",
    "property_tax": r"\b(property tax|real estate tax)\b",
    "debt": r"\b(loans?|credit facility|borrowings?|facility principal)\b",
    "interest_expense": r"\b(interest expense|accrued (?:\w+ )*interest|accrued finance charges|finance costs?|facility interest)\b",
    "cost_of_sales": r"\b(cogs|cost of goods(?: sold)?|cost of sales)\b",
    "equity": r"\b(equity|share capital|share premium|paid in capital|retained (?:earnings|profits)|accumulated earnings|capital reserves?)\b",
    "share_capital": r"\b(share capital|ordinary shares|common stock)\b",
    "share_premium": r"\b(share premium|additional paid in capital)\b",
    "bank_fees": r"\b(bank(?:ing)?(?: (?:account|service|transaction))? (?:fees|charges|tariffs))\b",
    "deposit_interest": r"\b(deposit interest|interest (?:income|earned on deposits|received))\b",
    "dividends_payable": r"\b(dividends? payable|(?:proposed|unpaid) dividends?)\b",
}
_JOURNAL_TERMS = {
    "supplier_invoices": r"\b(accounts? payable|purchase ledger|purchase invoices?|supplier invoices?|vendor bills?|ap)\b",
    "supplier_payments": r"\b(cash disbursements?|outgoing payments?|supplier payments?|vendor payments?|payment runs?)\b",
    "customer_receipts": r"\b(cash receipts?|incoming payments?|customer receipts?|collections)\b",
    "expense_claims": r"\b(expense claims?|staff (?:expenses?|claims?)|expense reports?|employee reimbursements?)\b",
    "general": r"\b(general( ledger| journals?)?|manual journals?|journal entries|nominal(?: ledger)?|gl)\b",
    "inventory": r"\b(inventory|stock(?: movements?)?|warehouse (?:movements?|adjustments?|shipments?))\b",
    "payroll": r"\b(payroll|pay run|salary journals?|wages journals?)\b",
    "property": r"\b(property|fixed assets?|capital assets?|asset register)\b",
    "sales": r"\b(sales|customer invoices?|sales billing|accounts? receivable|ar)\b",
    "treasury": r"\b(treasury|financing journals?|cash management)\b",
    "bank": r"\b(bank|bank feed|bank statements?)\b",
}


def _words(value: str) -> str:
    """Normalize punctuation and case for role vocabulary."""
    return " ".join(re.findall(r"[^\W_]+", value.casefold()))


def _matches(terms: dict[str, str], labels: str) -> set[str]:
    """Return semantic roles found in the supplied labels."""
    return {role for role, pattern in terms.items() if re.search(pattern, labels)}


def _install_role_macro(con: Any, macro: str, roles: dict[str, list[str]]) -> None:
    """Compile exact role membership to a content-named ClickHouse function and alias `macro` to it."""
    def literal(value: str) -> str:
        """Quote a single standard-SQL string literal (the connection adapts backslashes)."""
        return "'" + value.replace("'", "''") + "'"

    branches = [
        f"role = {literal(role)}, [{', '.join(map(literal, values))}]"
        for role, values in roles.items() if values
    ]
    empty = "CAST([], 'Array(String)')"
    lookup = f"multiIf({', '.join(branches)}, {empty})" if branches else empty
    body = f"(val, role) -> coalesce(has({lookup}, toString(val)), false)"
    name = f"ac_{macro}_{hashlib.sha256(body.encode()).hexdigest()[:16]}"
    # Content-named, so an existing function is identical; a read-only runtime only calls it.
    try:
        con.execute(f"SELECT {name}('', '')")
    except Exception:
        con.execute(f"CREATE FUNCTION IF NOT EXISTS {name} AS {body}")
    con.register_alias(macro, name)


_PostingCounts = dict[str, list[tuple[str, int, int, int]]]
_RolesByLabel = dict[str, set[str]]


def _account_hints(description: str, classifications: list[str]) -> set[str]:
    """Interpret compound account names and chart groups as accounting concepts."""
    roles = _matches(_ACCOUNT_TERMS, description)
    for classification in classifications:
        roles.update(_matches(_ACCOUNT_TERMS, classification))
    if roles & {"inventory_adjustment", "tax"}:
        roles.discard("inventory")
    if "sales_tax" in roles:
        roles.discard("revenue")
    if "withholding" in roles:
        roles.discard("insurance")
    if "bank_fees" in roles:
        roles.discard("cash")
    if roles & {"interest_expense", "deposit_interest"}:
        roles.discard("debt")
    if roles & {"rent", "insurance", "tax"} or re.search(
        r"\b(depreciation|accumulated amortization|maintenance|repairs?)\b", description
    ):
        roles.difference_update({"land", "buildings", "fixed_assets"})
    if roles & {"share_capital", "share_premium"}:
        roles.add("equity")
    return roles


def _check_payroll_sides(
    by_journal: _PostingCounts, roles: _RolesByLabel,
) -> list[dict[str, Any]]:
    """Prefer a payroll bank's disbursement side to ambiguous wage vocabulary."""
    conflicts = []
    for journal, rows in by_journal.items():
        if "payroll" not in _matches(_JOURNAL_TERMS, _words(journal)):
            continue
        # A withholding credit anchors payroll. A known cash account can then
        # be distinguished from a wage expense without relying on its label alone.
        if not any(credits and "withholding" in roles[account] for account, _, _, credits in rows):
            continue
        for account, _, debits, credits in rows:
            hint = roles[account]
            if not {"cash", "payroll_expense"} <= hint:
                continue
            observed = "payroll_expense" if debits > 4 * credits else "cash"
            roles[account] = hint - ({"cash", "payroll_expense"} - {observed})
            if credits > 4 * debits or debits > 4 * credits:
                conflicts.append({
                    "dimension": "account", "label": account,
                    "label_roles": sorted(hint), "observed_roles": [observed],
                })
    return conflicts


def _infer_journals(
    by_journal: _PostingCounts, account_roles: _RolesByLabel,
) -> tuple[_RolesByLabel, list[dict[str, Any]]]:
    """Resolve journal functions from posting signatures, with labels as fallback."""
    resolved = {}
    conflicts = []
    for journal, rows in by_journal.items():
        hints = _matches(_JOURNAL_TERMS, _words(journal))
        side_counts: Counter[tuple[str, str]] = Counter()
        for account, _, debits, credits in rows:
            for role in account_roles[account]:
                side_counts[role, "debit"] += debits
                side_counts[role, "credit"] += credits
        total = sum(count for _, count, _, _ in rows)
        signatures = (
            ("supplier_invoices", (("payables", "credit"),)),
            ("supplier_payments", (("cash", "credit"), ("payables", "debit"))),
            ("customer_receipts", (("cash", "debit"), ("receivables", "credit"))),
            ("payroll", (("payroll_expense", "debit"), ("withholding", "credit"))),
            ("sales", (("receivables", "debit"), ("revenue", "credit"))),
            ("inventory", (("inventory_adjustment", "debit"), ("inventory", "credit"))),
            ("inventory", (("cost_of_sales", "debit"), ("inventory", "credit"))),
        )
        observed = {
            role for role, requirements in signatures
            if all(side_counts[key] * 5 >= total for key in requirements)
        }
        if side_counts["cash", "credit"] and side_counts["cash", "debit"]:
            # A mixed bank book can contain both fees/deposit interest and debt servicing.
            if side_counts["bank_fees", "debit"] * 20 >= total and side_counts["deposit_interest", "credit"]:
                observed.add("bank")
            if side_counts["debt", "debit"] + side_counts["debt", "credit"] and side_counts["interest_expense", "debit"]:
                observed.add("treasury")

        cash_management = {"bank", "treasury"}
        if observed and hints and not observed & hints and not (observed | hints) <= cash_management:
            conflicts.append({
                "dimension": "journal", "label": journal,
                "label_roles": sorted(hints), "observed_roles": sorted(observed),
            })
        if observed and (observed | hints) <= cash_management:
            resolved[journal] = observed | hints
        else:
            resolved[journal] = observed or hints
    return resolved, conflicts


def _infer_accounts(by_journal: _PostingCounts, account_roles: _RolesByLabel, journal_roles: _RolesByLabel) -> None:
    """Fill missing account roles from the current journal assignments."""
    for role, journal_role, side in (
        ("payables", "supplier_invoices", 3),
        ("receivables", "sales", 2),
        ("payroll_expense", "payroll", 2),
        ("revenue", "sales", 3),
        ("cash", "supplier_payments", 3),
    ):
        if any(role in roles for roles in account_roles.values()):
            continue
        votes: Counter[str] = Counter()
        for journal, rows in by_journal.items():
            if journal_role in journal_roles[journal]:
                for row in rows:
                    if not account_roles[row[0]]:
                        votes[row[0]] += row[side]
        ranked = votes.most_common(2)
        if ranked and ranked[0][1] > 0 and (len(ranked) == 1 or ranked[0][1] >= 2 * ranked[1][1]):
            account_roles[ranked[0][0]].add(role)

    activity = Counter()
    for rows in by_journal.values():
        for account, count, _, _ in rows:
            activity[account] += count
    for journal, rows in by_journal.items():
        if "sales" not in journal_roles[journal]:
            continue
        if not any("receivables" in account_roles[account] and debits for account, _, debits, _ in rows):
            continue
        for account, _, debits, credits in rows:
            if not account_roles[account] and credits > 0 and credits >= 4 * max(1, debits) and credits * 5 >= activity[account] * 4:
                account_roles[account].add("revenue")


def _confirm_settlement_accounts(
    by_journal: _PostingCounts, account_roles: _RolesByLabel, journal_roles: _RolesByLabel,
    confirmed: set[str],
) -> tuple[set[str], list[dict[str, Any]]]:
    """Use repeated opposite-side postings across billing and settlement to check account hints."""
    signatures = {
        "payables": (("supplier_invoices", 3), ("supplier_payments", 2)),
        "receivables": (("sales", 2), ("customer_receipts", 3)),
        "cash": (("supplier_payments", 3), ("customer_receipts", 2)),
    }
    observed: dict[str, set[str]] = defaultdict(set)
    for role, pairs in signatures.items():
        winners = []
        for journal_role, side in pairs:
            counts: Counter[str] = Counter()
            for journal, rows in by_journal.items():
                # An uncertain or mixed-function journal cannot confirm a control account.
                if journal_roles[journal] == {journal_role}:
                    for row in rows:
                        counts[row[0]] += row[side]
            total = counts.total()
            winners.append({
                account for account, count in counts.items()
                if count >= 3 and count * 5 >= total * 4
            })
        for account in winners[0] & winners[1]:
            observed[account].add(role)

    changed = set()
    conflicts = []
    for account, evidence in sorted(observed.items()):
        hints = account_roles[account]
        if account in confirmed or len(evidence) != 1 or hints & evidence:
            continue
        if hints:
            conflicts.append({
                "dimension": "account", "label": account,
                "label_roles": sorted(hints), "observed_roles": sorted(evidence),
            })
        account_roles[account] = evidence
        changed.add(account)
    return changed, conflicts


def resolve_ledger_roles(con: Any, chart: list[dict[str, str]]) -> dict[str, dict[str, list[str]]]:
    """Resolve roles by chart descriptions, journal labels and debit/credit incidence."""
    chart_by_account = {_words(row.get("Account", "")): row for row in chart if row.get("Account")}
    chart_by_name = {_words(row.get("Name", "")): row for row in chart if row.get("Name")}
    account_codes = "|".join(re.escape(code) for code in sorted(chart_by_account, key=lambda x: (-len(x), x)))
    code_pattern = re.compile(r"(?<!\w)(?:" + account_codes + r")(?!\w)") if account_codes else None
    account_roles: dict[str, set[str]] = {}
    by_journal: dict[str, list[tuple[str, int, int, int]]] = defaultdict(list)
    for account, journal, count, debits, credits in con.execute(
        """
        SELECT CAST("Account" AS VARCHAR), CAST("Source" AS VARCHAR), COUNT(*),
               COUNT(*) FILTER (WHERE "Debit" > 0), COUNT(*) FILTER (WHERE "Credit" > 0)
        FROM ledger GROUP BY 1, 2 ORDER BY 1, 2
        """
    ).fetchall():
        if not account:
            continue
        labels = _words(account)
        code_hit = code_pattern.search(labels) if code_pattern else None
        chart_row = chart_by_account.get(labels) or chart_by_name.get(labels)
        if chart_row is None and code_hit:
            chart_row = chart_by_account[code_hit[0]]
        classes = []
        if chart_row is not None:
            # Use the chart row linked by account code instead of matching words in the code.
            description = _words(chart_row.get("Name", ""))
            classes = [
                _words(value) for key, value in chart_row.items()
                if key.casefold().strip() in {"type", "classification", "category", "account type", "statement group"}
            ]
        else:
            description = re.sub(r"^(?:source account )?(.+?) [0-9]+(?: \1)?$", r"\1", labels)
        account_roles[account] = _account_hints(description, classes)
        if journal:
            by_journal[journal].append((account, count, debits, credits))

    account_conflicts = _check_payroll_sides(by_journal, account_roles)
    confirmed: set[str] = set()
    # Fill empty roles and allow each account at most one evidence-backed correction.
    while True:
        assigned = sum(map(bool, account_roles.values()))
        journal_roles, conflicts = _infer_journals(by_journal, account_roles)
        _infer_accounts(by_journal, account_roles, journal_roles)
        if assigned != sum(map(bool, account_roles.values())):
            continue
        changed, settlement_conflicts = _confirm_settlement_accounts(
            by_journal, account_roles, journal_roles, confirmed,
        )
        if not changed:
            break
        confirmed.update(changed)
        account_conflicts.extend(settlement_conflicts)

    resolved: dict[str, dict[str, list[str]]] = {}
    for dimension, terms, by_value in (
        ("account", _ACCOUNT_TERMS, account_roles),
        ("journal", _JOURNAL_TERMS, journal_roles),
    ):
        resolved[dimension] = {
            role: sorted(value for value, roles in by_value.items() if role in roles) for role in terms
        }
        _install_role_macro(con, f"{dimension}_is", resolved[dimension])
    con.role_profile = resolved
    con.role_conflicts = account_conflicts + conflicts
    return resolved


def _owning_connection(con: Any) -> Any:
    """Return the connection that holds the resolved roles for a connection or cursor."""
    return getattr(con, "_connection", con)


def read_ledger_roles(con: Any) -> dict[str, dict[str, list[str]]]:
    """Read the immutable role mapping associated with this case connection."""
    return _owning_connection(con).role_profile


def read_ledger_role_conflicts(con: Any) -> list[dict[str, Any]]:
    """Read disagreements between role hints and observed posting behavior."""
    return _owning_connection(con).role_conflicts
