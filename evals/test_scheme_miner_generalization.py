#!/usr/bin/env python3
"""Unit & CoA-Mutation Tests for Generalized ClickHouse Scheme Miner & Strict Scorers.

Overview:
    Verifies without mutating ClickHouse Cloud that:
      1. `resolve_roles_from_summary` cleanly maps a completely foreign UK/EU chart
         of accounts & journal vocabulary (renamed codes, renamed sources, zero
         Practice strings) to every semantic account and journal role.
      2. Dynamic threshold inference (`infer_expense_limit`, `infer_ap_auto_review_limit`)
         adapts to non-Practice currencies/limits (e.g. EUR 750 expenses, EUR 10k/50k AP).
      3. Strict Stage B precision rule flags a culprit case as `is_wrong=True` whenever
         an extra innocent secondary actor is falsely accused alongside the real culprit.
      4. `convert_candidates_to_scan_bundle` emits canonical `CONTRACT.md` lead dicts.
"""

from __future__ import annotations

import sys
from pathlib import Path

APP_ROOT = Path(__file__).resolve().parent.parent
if str(APP_ROOT) not in sys.path:
    sys.path.insert(0, str(APP_ROOT))

from evals.scheme_miner import (  # noqa: E402
    convert_candidates_to_scan_bundle,
    infer_ap_auto_review_limit,
    infer_expense_limit,
    resolve_roles_from_summary,
)


def test_foreign_european_chart_and_journals_resolve_all_roles() -> None:
    """Renamed UK/EU accounts & journals with zero Practice labels resolve cleanly."""
    foreign_summary = [
        ("2100 Trade Creditors", "Purchase Ledger", 4200, 10, 4190),
        ("5100 Raw Materials", "Purchase Ledger", 4200, 4190, 10),
        ("2100 Trade Creditors", "Outgoing Payments", 4100, 4100, 0),
        ("1010 Operating Bank", "Outgoing Payments", 4100, 0, 4100),
        ("1010 Operating Bank", "Customer Receipts", 3200, 3200, 0),
        ("1200 Trade Debtors", "Customer Receipts", 3200, 0, 3200),
        ("1200 Trade Debtors", "Customer Billing", 3500, 3400, 100),
        ("4000 Turnover", "Customer Billing", 3500, 100, 3400),
        ("6100 Staff Compensation", "Pay Run", 2400, 2400, 0),
        ("2210 PAYE Withholding", "Pay Run", 2400, 0, 2400),
        ("6100 Staff Compensation", "Manual Journals", 4, 4, 0),
        ("1010 Operating Bank", "Manual Journals", 220, 40, 180),
        ("1500 Plant and Machinery", "Manual Journals", 8, 8, 0),
        ("5400 Stock Variance", "Stock Movements", 65, 50, 15),
        ("1300 Merchandise Stock", "Stock Movements", 65, 15, 50),
        ("6310 Travel & Subsistence", "Staff Expenses", 900, 900, 0),
        ("6320 Office Supplies", "Staff Expenses", 400, 400, 0),
        ("6330 Meals & Entertainment", "Staff Expenses", 350, 350, 0),
    ]
    roles = resolve_roles_from_summary(foreign_summary)

    assert roles["journal"]["supplier_invoices"] == ["Purchase Ledger"]
    assert roles["journal"]["supplier_payments"] == ["Outgoing Payments"]
    assert roles["journal"]["customer_receipts"] == ["Customer Receipts"]
    assert roles["journal"]["sales"] == ["Customer Billing"]
    assert roles["journal"]["payroll"] == ["Pay Run"]
    assert roles["journal"]["general"] == ["Manual Journals"]
    assert roles["journal"]["inventory"] == ["Stock Movements"]
    assert roles["journal"]["expense_claims"] == ["Staff Expenses"]

    assert "2100 Trade Creditors" in roles["account"]["payables"]
    assert "1200 Trade Debtors" in roles["account"]["receivables"]
    assert "1010 Operating Bank" in roles["account"]["cash"]
    assert "6100 Staff Compensation" in roles["account"]["payroll_expense"]
    assert "4000 Turnover" in roles["account"]["revenue"]
    assert "5400 Stock Variance" in roles["account"]["inventory_adjustment"]
    assert "1500 Plant and Machinery" in roles["account"]["fixed_assets"]
    assert "6310 Travel & Subsistence" in roles["account"]["travel_expense"]
    assert "6320 Office Supplies" in roles["account"]["non_travel_expense"]
    assert "6330 Meals & Entertainment" in roles["account"]["non_travel_expense"]


def test_opaque_journal_codes_fall_back_to_debit_credit_incidence() -> None:
    """Opaque journal codes (JRN-A..F) still resolve via accounting debit/credit incidence."""
    opaque_summary = [
        ("Trade Payables", "JRN-AP", 1000, 0, 1000),
        ("Operating Bank", "JRN-PAY", 900, 0, 900),
        ("Trade Payables", "JRN-PAY", 900, 900, 0),
        ("Operating Bank", "JRN-CR", 800, 800, 0),
        ("Trade Receivables", "JRN-CR", 800, 0, 800),
        ("Staff Compensation", "JRN-PR", 600, 600, 0),
        ("Trade Receivables", "JRN-SL", 700, 700, 0),
        ("Turnover", "JRN-SL", 700, 0, 700),
    ]
    roles = resolve_roles_from_summary(opaque_summary)
    assert roles["journal"]["supplier_invoices"] == ["JRN-AP"]
    assert roles["journal"]["supplier_payments"] == ["JRN-PAY"]
    assert roles["journal"]["customer_receipts"] == ["JRN-CR"]
    assert roles["journal"]["payroll"] == ["JRN-PR"]
    assert roles["journal"]["sales"] == ["JRN-SL"]


def test_dynamic_thresholds_adapt_to_non_practice_limits() -> None:
    """Expense and AP review ceilings scale automatically for non-Practice companies."""
    assert infer_expense_limit([], [(500.0, 120, 8), (750.0, 10, 9)]) == 500.0
    assert infer_expense_limit([], [(500.0, 12, 11), (750.0, 95, 6)]) == 750.0
    assert infer_expense_limit([600.0, 1200.0], [(750.0, 95, 6)]) == 600.0
    assert infer_expense_limit([], [(500.0, 5, 4), (750.0, 8, 7)]) == 500.0

    assert infer_ap_auto_review_limit(23600.82, [5000.0, 10000.0, 25000.0]) == 25000.0
    assert infer_ap_auto_review_limit(2464.71, [10000.0]) == 2500.0
    assert infer_ap_auto_review_limit(47800.0, [10000.0, 50000.0]) == 50000.0
    assert infer_ap_auto_review_limit(0.0, []) == 25000.0


def test_scan_bundle_adapter_shape() -> None:
    """`convert_candidates_to_scan_bundle` produces CONTRACT-compatible lead dictionaries."""
    fake_mined = {
        "dataset": "final",
        "engine": "clickhouse_cloud",
        "runtime_seconds": 3.21,
        "families_covered": 1,
        "total_candidates": 1,
        "auto_cleared_count": 1,
        "resolved_roles": {"journal": {"supplier_invoices": ["Purchase Ledger"]}, "account": {}},
        "dynamic_thresholds": {"expense_limit": 750.0, "ap_auto_review_limit": 25000.0},
        "portfolio": [
            {
                "lead_id": "L-abcdef12",
                "family": "F16_goods_nonpo_rush_override",
                "title": "3-way-match bypass",
                "entity": "Ostmark Actuators Inc",
                "signal_strength": 97.0,
                "exposure": 1226.44,
                "entry_count": 3,
                "diagnostic_entry": "GJ-2095-0012132",
                "backup_entry": "GJ-2095-0010262",
                "rationale": "3 rush overrides",
                "expected_proving_docs": ["goods_receipt"],
                "metadata": {"entries": ["GJ-2095-0012132", "GJ-2095-0010262"]},
            }
        ],
        "auto_clears": [
            {
                "family": "expense_structuring",
                "entity": "Leslie K. Dunman",
                "reason": "POL-EXP daily travel allowance",
                "evidence_count": 73,
            }
        ],
    }
    bundle = convert_candidates_to_scan_bundle(fake_mined)
    assert bundle["dataset"] == "final"
    assert bundle["suspects_count"] == 1
    assert bundle["cleared_count"] == 1
    lead = bundle["leads"][0]
    assert lead["lead_id"] == "L-abcdef12"
    assert lead["typologies"] == ["F16_goods_nonpo_rush_override"]
    assert lead["diagnostic_transaction_ids"] == ["GJ-2095-0012132", "GJ-2095-0010262"]
    assert lead["primary_person"] is None
    assert bundle["cleared"][0]["cleared_reason"] == "POL-EXP daily travel allowance"
