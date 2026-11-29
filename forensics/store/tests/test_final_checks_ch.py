"""Test Final SQL construction and run logging without a database connection."""

from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from forensics.store.final_checks_ch import CHECKS, build_query, run_check


@pytest.mark.parametrize("check", CHECKS)
def test_dataset_is_bound_in_every_check(check: str) -> None:
    """Pass the partition and approver as values while qualifying tables with the database."""
    approver = "p-00123' OR 1=1 --"
    sql, params = build_query(
        check, dataset="final-fixture", database="audit_fixture", approver=approver, posting_date=date(2025, 3, 5),
    )
    assert "{ds:String}" in sql
    assert "audit_fixture." in sql
    assert "final-fixture" not in sql
    assert approver not in sql
    assert params["ds"] == "final-fixture"
    if check in {"delegation-coverage", "self-approval-outside-delegation"}:
        assert params["approver"] == approver


@pytest.mark.parametrize("argument", ["dataset", "database"])
def test_checks_reject_sql_in_identifiers(argument: str) -> None:
    """Keep identifier interpolation confined to validated database names."""
    kwargs = {"dataset": "final", argument: "invalid; DROP TABLE ledger"}
    with pytest.raises(ValueError):
        build_query("post-exit-payroll", **kwargs)


def test_payroll_uses_first_final_pay_and_keeps_trailing_pay_types() -> None:
    """Look beyond the first final pay and classify rather than discard later settlements."""
    sql, _ = build_query("post-exit-payroll", dataset="final")
    assert "min(posting_date) AS final_pay_date" in sql
    assert "p.posting_date > f.final_pay_date" in sql
    assert all(kind in sql for kind in ("'final_pay'", "'severance'", "'regular'"))
    assert "ON p.employee_no = s.employee_no" in sql


def test_duplicate_pairs_use_decimal_join_and_check_for_recurring_invoices() -> None:
    """Keep both entry IDs and check reference similarity before dropping a fixed-fee bucket."""
    sql, _ = build_query("duplicate-supplier-pairs", dataset="final")
    assert "sumIf(credit - debit" in sql
    assert "a.vnorm = b.vnorm AND a.amt = b.amt" in sql
    assert "similar_invoice_refs(c.refs[i], ref)" in sql
    assert "editDistance(lhs.3, rhs.3) <= 2" in sql
    assert "vp.entry_a AS entry_a" in sql
    assert "vp.entry_b AS entry_b" in sql


def test_delegation_coverage_requires_both_inputs() -> None:
    """Bind the date with ClickHouse's Date type and include both endpoints."""
    posting_date = date(2025, 12, 31)
    for arguments in ({"approver": "p-123"}, {"posting_date": posting_date}):
        with pytest.raises(ValueError, match="requires --approver and --date"):
            build_query("delegation-coverage", dataset="final", **arguments)
    sql, params = build_query("delegation-coverage", dataset="final", approver="p-123", posting_date=posting_date)
    assert "{posting_date:Date} BETWEEN valid_from AND valid_to" in sql
    assert params["posting_date"] == posting_date


def test_self_approval_excludes_any_covering_window() -> None:
    """Collapse journal lines and preserve self-approvals from actors with zero grants."""
    sql, params = build_query("self-approval-outside-delegation", dataset="final")
    assert "SELECT DISTINCT entry_number" in sql
    assert "approver_id != '' AND approver_id = preparer_id" in sql
    assert "LEFT JOIN grants" in sql
    assert "NOT arrayExists(w -> l.posting_date BETWEEN w.1 AND w.2, g.windows)" in sql
    assert params["approver"] == ""


def test_run_records_timing_without_using_accusation_fields() -> None:
    """Append a uniquely keyed check run and preserve exact Decimal evidence."""
    client = Mock()
    client.query.return_value = SimpleNamespace(column_names=["total_debit"], result_rows=[(Decimal("19.20"),)])
    result = run_check("post-exit-payroll", dataset="final", database="audit_fixture", client=client)
    table, (values,) = client.insert.call_args.args
    row = dict(zip(client.insert.call_args.kwargs["column_names"], values))
    assert table == "audit_fixture.pipeline_runs"
    assert row["run_id"] == result["run_id"]
    assert row["label"] == "sql-check/post-exit-payroll"
    assert row["dataset_id"] == "final"
    assert row["runtime_seconds"] == result["elapsed_ms"] / 1000
    assert row["culprits_found"] == row["wrong_accusations"] == row["document_units"] == 0
    assert result["rows"] == [{"total_debit": Decimal("19.20")}]


def test_failed_query_is_logged_without_hiding_its_error() -> None:
    """Record failed SQL attempts and surface the original failure to the caller."""
    client = Mock()
    failure = RuntimeError("query failed")
    client.query.side_effect = failure
    with pytest.raises(RuntimeError) as error:
        run_check("post-exit-payroll", dataset="final", client=client)
    _, (values,) = client.insert.call_args.args
    row = dict(zip(client.insert.call_args.kwargs["column_names"], values))
    assert row["label"] == "sql-check-failed/post-exit-payroll"
    assert error.value is failure
