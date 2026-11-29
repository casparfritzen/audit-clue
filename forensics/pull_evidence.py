"""Select the record that can test a ledger deviation, carrying the case policy citation."""

from __future__ import annotations

from typing import Any


def evidence_target(typologies: list[str], policies: dict[str, Any]) -> dict[str, str]:
    """Describe the evidence to inspect, keeping policy requirements conditional on source text."""
    rules: list[tuple[str, str]] = []
    if "improper_capitalization" in typologies:
        document = "asset_record"
        rules = [
            ("capital_request", "compare the dated capital request to the posting date"),
            ("asset_number", "trace the asset number to the asset register"),
        ]
        reason = "Reconcile the capitalized cost to the asset record and supplier invoice."
    elif any(t.startswith("inventory_") for t in typologies):
        document = "stock_count_sheet"
        tolerance = policies.get("recount_above_percent")
        rules = [
            ("recount_above_percent", f"compare book quantity to both tallies if variance exceeds {tolerance}%"),
            ("tally_amendment_reason", "inspect the filed reason for any amended tally"),
        ]
        reason = "Compare the signed count sheet with the posted adjustment."
    else:
        checks = (
            (("payroll", "ghost_employee"), "personnel_file", "Check employment dates and the authorized payroll account."),
            (("revenue", "billing"), "dispatch_record", "Compare shipment date with recognition and any signed hold agreement."),
            (("expense",), "claim_form", "Inspect receipts, allowance class and second approval."),
            (("duplicate", "fast_pay", "supplier_price", "split_", "ghost_supplier"), "supplier_invoice",
             "Compare invoice, order, receipt and beneficiary with the posted transaction."),
            (("unlisted_wire",), "payment_instruction", "Identify the beneficiary and the basis for this transfer."),
        )
        for prefixes, document, reason in checks:
            if any(t.startswith(prefixes) for t in typologies):
                return {"document_type": document, "reason": reason}
        return {"document_type": "entry_change_history", "reason": "Identify the operator and reconcile the approval trail."}

    sources = []
    for key, instruction in rules:
        source = policies.get("sources", {}).get(key)
        if key in policies and source:
            sources.append(source)
            reason += " " + instruction.capitalize() + "."
    result = {"document_type": document, "reason": reason}
    if sources:
        result["policy"] = ", ".join(dict.fromkeys(sources))
    return result
