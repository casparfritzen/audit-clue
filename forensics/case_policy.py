"""Read approval and payment rules from case policies and infer absent limits from postings."""

from __future__ import annotations

import calendar
import logging
import re
from collections import defaultdict
from pathlib import Path
from typing import Any

from forensics.config import (
    PAYMENT_SCHEDULE_MIN_COVERAGE,
    PAYMENT_SCHEDULE_WEEKDAY_CONCENTRATION,
    POLICY_ESTIMATE_QUANTILE,
)

_AMOUNT = r"(?:USD|EUR|GBP|CAD|AUD|[$€£])?\s*([0-9][0-9,]*(?:\.[0-9]+)?)"
_RULES = {
    "expense_second_approval_limit": r"(?:second approval (?:from|at|above)|second approval threshold|dual approval threshold)",
    "expense_receipt_limit": r"(?:receipt required (?:from|at|above)|receipt threshold)",
    "capital_approval_limit": r"(?:capital(?: expenditure)? approval (?:from|at|above)|capex approval threshold)",
}


def parse_case_policies(documents: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """Extract explicit amounts, weekday schedules and allowances from policy documents."""
    policies: dict[str, Any] = {"policy_texts": {}, "policy_ids": {}, "sources": {}}
    for path, doc in sorted(documents.items()):
        if doc.get("kind") != "policy":
            continue
        text = doc["text"]
        stem = Path(path).stem
        ref = re.search(r"(?im)^Policy\s*[:| ]*\n\s*([\w./-]+)\s*$", text)
        policies["policy_texts"][stem] = text
        prose = " ".join(text.split())
        record_rules = {
            "capital_request": r"capital request\s*(?:[|:]\s*)?required before",
            "asset_number": r"asset register.{0,80}(?:has|requires) an asset number",
            "tally_amendment_reason": r"(?:amendments|counted quantity).{0,110}reason on file",
        }
        for rule, wording in record_rules.items():
            if re.search(wording, prose, re.I):
                policies[rule] = True
                policies["sources"][rule] = path
        tolerance = re.search(r"within (\d+(?:\.\d+)?)\s*% of book quantity", prose, re.I)
        if tolerance and re.search(r"recount.{0,12}required above tolerance", prose, re.I):
            policies["recount_above_percent"] = float(tolerance[1])
            policies["sources"]["recount_above_percent"] = path
        for key, pattern in _RULES.items():
            match = re.search(pattern + r"\s*[:|]?\s*" + _AMOUNT, text, flags=re.I)
            if match:
                policies[key] = float(match[1].replace(",", ""))
                policies["sources"][key] = path
                policies["policy_ids"][key] = ref[1] if ref else stem
        if re.search(r"(?:daily allowance|per diem)[\s\S]{0,80}(?:without receipt|no receipt required)", text, re.I):
            policies["expense_daily_allowance_no_receipt"] = True
            policies["sources"]["expense_daily_allowance_no_receipt"] = path
        line = re.search(r"(?:payment runs?|payment schedule|disbursement days)\s*[:|]?\s*([^\n]+)", text, re.I)
        days = [day for day in calendar.day_name if line and re.search(rf"\b{day}\b", line[1], re.I)]
        if days:
            policies["payment_run_days"] = days
            policies["sources"]["payment_run_days"] = path
            policies["policy_ids"]["payment_run_days"] = ref[1] if ref else stem
        terms = re.search(r"(?:payment terms|standard settlement terms)\s*[:|]?\s*(?:net\s*)?(\d+)\s*(?:days)?", text, re.I)
        if terms:
            policies["payment_terms_days"] = int(terms[1])
            policies["sources"]["payment_terms_days"] = path
    return policies


def parse_supplier_payment_terms(
    suppliers: list[dict[str, str]], contracts: list[dict[str, str]], documents: dict[str, dict[str, Any]],
) -> tuple[dict[str, int], list[str]]:
    """Read explicit supplier-level net days, preferring contracts to the supplier directory."""
    directory_terms: dict[str, set[int]] = defaultdict(set)
    contract_terms: dict[str, set[int]] = defaultdict(set)

    def add(target: dict[str, set[int]], supplier_id: str, term: str) -> None:
        """Accept explicit day counts and due-on-receipt terms."""
        sid = supplier_id.strip().casefold()
        days = re.fullmatch(r"(?:net\s*)?(\d{1,3})(?:\s*days?)?", term.strip(), re.I)
        if sid and days:
            target[sid].add(int(days[1]))
        elif sid and term.strip().casefold() in {"due on receipt", "on receipt"}:
            target[sid].add(0)

    for target, rows in ((directory_terms, suppliers), (contract_terms, contracts)):
        for row in rows:
            add(target, row.get("Supplier ID", ""), row.get("Payment terms", ""))
    for doc in documents.values():
        if doc["kind"] != "supplier_contract":
            continue
        sid = re.search(r"\b(?:supplier|vendor|party)\s+ID\s*[:|]?\s*([\w.-]+)", doc["text"], re.I)
        terms = re.findall(
            r"\b(?:payment|settlement)\s+terms\s*[:|]?\s*((?:net\s*)?\d{1,3}\s*days?\b|due on receipt)",
            doc["text"], re.I,
        )
        if sid:
            for term in terms:
                add(contract_terms, sid[1], term)

    resolved = {}
    conflicts = []
    for sid, terms in sorted((directory_terms | contract_terms).items()):
        if len(terms) == 1:
            resolved[sid] = next(iter(terms))
        else:
            conflicts.append(sid)
    return resolved, conflicts


def resolve_case_policies(con: Any, policies: dict[str, Any], authority: list[dict[str, Any]]) -> dict[str, Any]:
    """Fill missing case rules with clearly labeled estimates, where observations support them."""
    resolved = {**policies, "sources": dict(policies.get("sources") or {})}

    def assign(key: str, value: Any, source: str) -> None:
        """Record a fallback and log any statistically inferred rule."""
        if key in resolved or value is None:
            return
        resolved[key] = value
        resolved["sources"][key] = source
        if source == "ledger estimate":
            logging.getLogger(__name__).warning("Policy value %s inferred from ledger postings.", key)

    def amounts(role: str) -> list[float]:
        """Return observed positive debit totals in a named journal."""
        return [float(row[0]) for row in con.execute("""
            SELECT SUM("Debit") FROM ledger
            WHERE journal_is("Source", ?) GROUP BY "Entry number" HAVING SUM("Debit") > 0
            ORDER BY 1
        """, [role]).fetchall()]

    limits = sorted({float(row["limit_amount"]) for row in authority if row.get("limit_amount")})
    if limits:
        assign("authority_limits", limits, "authority matrix")
        scoped_limits = [
            float(row["limit_amount"]) for row in authority
            if row.get("limit_amount") and re.search(r"department manager|payables? supervisor", row.get("Title", ""), re.I)
        ]
        assign("capital_approval_limit", min(scoped_limits or limits), "authority matrix")
    else:
        invoices = amounts("supplier_invoices")
        if invoices:
            estimated = invoices[int((len(invoices) - 1) * POLICY_ESTIMATE_QUANTILE)]
            assign("authority_limits", [estimated], "ledger estimate")
            assign("capital_approval_limit", estimated, "ledger estimate")

    if "expense_second_approval_limit" not in resolved:
        claims = amounts("expense_claims")
        if claims:
            assign("expense_second_approval_limit", claims[int((len(claims) - 1) * POLICY_ESTIMATE_QUANTILE)], "ledger estimate")
    if "payment_run_days" not in resolved:
        counts = con.execute("""
            SELECT dateName('weekday', "Posting date"), COUNT(DISTINCT "Entry number")
            FROM ledger WHERE journal_is("Source", 'supplier_payments') AND "Posting date" IS NOT NULL
            GROUP BY 1 ORDER BY 2 DESC, 1
        """).fetchall()
        total = sum(count for _, count in counts)
        # An evenly distributed schedule does not support inferring off-cycle days.
        regular = [(day, count) for day, count in counts if count * len(calendar.day_name) > total * PAYMENT_SCHEDULE_WEEKDAY_CONCENTRATION]
        if regular and sum(count for _, count in regular) >= total * PAYMENT_SCHEDULE_MIN_COVERAGE:
            assign("payment_run_days", [day for day, _ in regular], "ledger estimate")
        elif total:
            resolved["sources"]["payment_run_days"] = "no concentrated payment days in ledger"
            logging.getLogger(__name__).warning("Payment schedule unresolved. Skipping the off-cycle subcheck.")
    return resolved
