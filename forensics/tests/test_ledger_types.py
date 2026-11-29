"""Ledger file parsing (`ch_engine.read_ledger_file`), SQL translation and role resolution.

Overview:
    `read_ledger_file` turns a ledger CSV into canonical typed rows in Python before any
    ClickHouse load: header preamble, empty cells as NULL, the posting-date format that parses
    the most rows, and amounts with thousands separators or a dollar sign. `translate_sql`
    adapts standard-SQL text to ClickHouse lexing. Role-resolution tests run on a temporary
    ClickHouse `ledger` table and skip when `CLICKHOUSE_HOST` is unset.
"""

import datetime as dt
import gzip

from forensics.ch_engine import read_ledger_file, translate_sql
from forensics.tests.ch_ledger import ledger_session, requires_clickhouse

ROLE_COLUMNS = {"Account": "String", "Source": "String", "Debit": "Int64", "Credit": "Int64"}


def _read(tmp_path, text, name="ledger.csv"):
    """Write a ledger CSV and parse it; return rows as dicts keyed by canonical column."""
    path = tmp_path / name
    if name.endswith(".gz"):
        with gzip.open(path, "wt", encoding="utf-8", newline="") as fh:
            fh.write(text)
    else:
        path.write_text(text, encoding="utf-8")
    columns, rows, profile = read_ledger_file(path)
    return [dict(zip(columns, row)) for row in rows], profile


# --------------------------------------------------------------------------- read_ledger_file


def test_us_dates_and_text_amounts_are_converted(tmp_path):
    """MM/DD/YYYY text dates and comma- or dollar-formatted amounts become dates and floats."""
    rows, profile = _read(tmp_path, (
        "Posting date,Entry number,Account,Debit,Credit\n"
        '01/31/2040,A,X,"1,250.50",\n'
        "12/01/2040,B,X,,$99.00\n"
    ))
    assert profile["posting_date_format"] == "%m/%d/%Y"
    assert "%m/%d/%Y" in profile["type_normalization"]["Posting date"]
    assert profile["type_normalization"]["Debit"] == "converted to DOUBLE"
    assert profile["type_normalization"]["Credit"] == "converted to DOUBLE"
    assert [r["Posting date"] for r in rows] == [dt.date(2040, 1, 31), dt.date(2040, 12, 1)]
    assert [(r["Debit"], r["Credit"]) for r in rows] == [(1250.50, None), (None, 99.0)]


def test_day_first_and_iso_dates_are_detected(tmp_path):
    """The format that parses the most rows wins, so DD/MM/YYYY and ISO ledgers also load."""
    rows, profile = _read(tmp_path, "Posting date,Entry number,Account,Debit,Credit\n31/01/2031,A,X,1,\n15/02/2031,B,X,2,\n")
    assert profile["posting_date_format"] == "%d/%m/%Y"
    assert [r["Posting date"] for r in rows] == [dt.date(2031, 1, 31), dt.date(2031, 2, 15)]
    _, profile = _read(tmp_path, "Posting date,Entry number,Account,Debit,Credit\n2031-01-31,A,X,1,\n")
    assert profile["posting_date_format"] == "%Y-%m-%d"
    assert "%Y-%m-%d" in profile["type_normalization"]["Posting date"]


def test_clean_numeric_amounts_need_no_conversion(tmp_path):
    """Plain numeric amounts are parsed without a conversion note; only the date note remains."""
    rows, profile = _read(tmp_path, "Posting date,Entry number,Account,Debit,Credit,Line\n2025-01-01,A,X,1.0,2.0,3\n")
    assert set(profile["type_normalization"]) == {"Posting date"}
    assert (rows[0]["Debit"], rows[0]["Credit"], rows[0]["Line"]) == (1.0, 2.0, 3)


def test_empty_cells_and_missing_optional_columns_are_null(tmp_path):
    """Empty cells of any column and every column absent from the file read as None."""
    rows, profile = _read(tmp_path, (
        "Entry number,Posting date,Account,Debit,Credit,Memo,Line\n"
        "A,2031-01-02,Cash,,5,,\n"
    ), name="ledger.csv.gz")
    row = rows[0]
    assert (row["Debit"], row["Memo"], row["Line"]) == (None, None, None)
    assert row["Credit"] == 5.0
    assert row["Source"] is None and row["Preparer ID"] is None
    assert "Source" in profile["missing_columns"] and "Memo" not in profile["missing_columns"]
    assert profile["header_preamble_lines"] == 0
    assert profile["posting_date_unparsed_count"] == 0


def test_load_renamed_case_with_metadata_and_missing_records(tmp_path) -> None:
    """Load reordered ledger fields and discover an indexed staff export at a new path."""
    from forensics.records_parser import read_case_records

    rows, profile = _read(tmp_path, (
        "Report,Ledger export\n\nCredit.Amount,Ledger Account,Transaction-ID,Debit Amount,Booking date\n"
        "0,4000,TX-A,123.45,2031-01-09\n"
    ))
    assert profile["resolved_columns"]["Entry number"] == "Transaction-ID"
    assert profile["header_preamble_lines"] == 2
    assert profile["posting_date_format"] == "%Y-%m-%d"
    assert (rows[0]["Entry number"], rows[0]["Debit"], rows[0]["Source"]) == ("TX-A", 123.45, None)

    records = tmp_path / "records"
    records.mkdir()
    (records / "index.csv").write_text("File location,Record type,Document title\nteam.csv,staff_directory,People\n")
    (records / "team.csv").write_text(
        "Record,Staff directory\nPerson key,Staff number,Display name,Job title\nxx,49,Alex J.,Auditor\n"
    )
    discovered = read_case_records(records)
    assert discovered["tables"]["team.csv"][0]["Person ID"] == "xx"
    assert discovered["tables"]["team.csv"][0]["Employee no"] == "49"
    assert "supplier_list" in discovered["missing"]


def test_case_policies_and_ids_use_case_values() -> None:
    """Read renamed policy rules and distinguish actual IDs from similar words."""
    from forensics.case_ids import find_references, split_person_reference
    from forensics.case_policy import parse_case_policies

    policies = parse_case_policies({
        "exports/guidance.txt": {
            "kind": "policy",
            "text": "Policy\nCONTROL-77\nDual approval threshold: EUR 750.00\n"
                    "Disbursement days: Monday and Friday\nPayment terms: net 45 days",
        }
    })
    assert policies["expense_second_approval_limit"] == 750
    assert policies["policy_ids"]["expense_second_approval_limit"] == "CONTROL-77"
    assert policies["payment_run_days"] == ["Monday", "Friday"]
    assert policies["payment_terms_days"] == 45
    assert split_person_reference("Someone (staff.70)") == ("Someone", "staff.70")
    assert find_references("Recorded TX-1 and TX-12.", {"TX-1", "TX-2"}) == {"TX-1"}


def test_learned_location_pattern_accepts_unlisted_sites() -> None:
    """Find another site code in a document number using the observed format."""
    from forensics.case_ids import learn_identifier_pattern
    from forensics.reconciler_io import extract_site_id

    pattern = learn_identifier_pattern({"FACILITY-03", "FACILITY-20"})
    assert extract_site_id("Count-2031-FACILITY-08", pattern) == "FACILITY-08"
    assert extract_site_id("Count-2031-REG-08", pattern) is None


def test_memo_directory_and_work_reference_do_not_depend_on_layout() -> None:
    """Resolve case names and a shared reference across invoice and payment formats."""
    from forensics.case_memos import MemoDirectory, shared_posting_reference

    directory = MemoDirectory([{"Name": "Oak Quay Logistics", "Supplier ID": "vendor.64"}], "Supplier ID")
    invoice = "Pallet service | Oak Quay Logistics | JOB-618042"
    settlement = "Settlement JOB-618042 pallet service - Oak Quay Logistics"
    assert directory.find(invoice) == directory.find(settlement) == "vendor.64"
    assert shared_posting_reference(invoice) == shared_posting_reference(settlement) == "JOB-618042"
    assert not directory.find("Oak Quay Logisticson")


def test_load_dates_outside_inference_sample(tmp_path):
    """Rows in a minority date format use the other formats; unknown text becomes None."""
    rows, profile = _read(tmp_path, (
        "Posting date,Entry number,Account,Debit,Credit\n"
        + "2031-01-09,X,A,1,0\n" * 6000
        + "31.01.2031,Y,A,1,0\nunknown,Z,A,1,0\n"
    ))
    assert profile["posting_date_format"] == "%Y-%m-%d"
    assert profile["posting_date_unparsed_count"] == 1
    assert "1 unparseable" in profile["type_normalization"]["Posting date"]
    by_entry = {r["Entry number"]: r["Posting date"] for r in rows}
    assert by_entry["Y"] == dt.date(2031, 1, 31) and by_entry["Z"] is None


def test_all_unknown_dates_still_produce_date_column(tmp_path):
    """A ledger with no parseable dates loads with every date None; empty cells are not counted."""
    rows, profile = _read(tmp_path, "Posting date,Entry number,Account,Debit,Credit\nunknown,A,X,1,\n,B,X,2,\n")
    assert profile["posting_date_format"] is None
    assert profile["posting_date_format_candidates"] == []
    assert profile["posting_date_unparsed_count"] == 1
    assert "1 unparseable" in profile["type_normalization"]["Posting date"]
    assert [r["Posting date"] for r in rows] == [None, None]


def test_load_ledger_uses_late_date_evidence_and_reports_a_tie(tmp_path) -> None:
    """A later disambiguating day determines the date order for every earlier row."""
    header = "Entry number,Account,Posting date,Debit,Credit\n"
    ambiguous = "".join(f"E{i},Cash,02/01/2031,10,0\n" for i in range(70))
    rows, profile = _read(tmp_path, header + ambiguous + "E70,Cash,15/01/2031,10,0\n")
    assert profile["posting_date_format"] == "%d/%m/%Y"
    assert not profile["posting_date_format_ambiguous"]
    assert min(r["Posting date"] for r in rows) == dt.date(2031, 1, 2)

    rows, profile = _read(tmp_path, header + ambiguous)
    assert profile["posting_date_format_ambiguous"]
    assert profile["posting_date_format_candidates"] == ["%m/%d/%Y", "%d/%m/%Y"]
    assert profile["posting_date_format"] == "%m/%d/%Y"
    assert {r["Posting date"] for r in rows} == {dt.date(2031, 2, 1)}


def test_majority_date_order_wins_and_minority_rows_still_parse(tmp_path) -> None:
    """Day-first rows outnumber month-first rows; the month-first row parses by the fallback order."""
    rows, profile = _read(tmp_path, (
        "Entry number,Account,Posting date,Debit,Credit\n"
        "A,Cash,13/01/2031,1,0\nB,Cash,14/01/2031,1,0\nC,Cash,01/13/2031,1,0\n"
    ))
    assert profile["posting_date_format"] == "%d/%m/%Y"
    assert profile["posting_date_format_candidates"] == ["%d/%m/%Y"]
    assert not profile["posting_date_format_ambiguous"]
    assert profile["posting_date_unparsed_count"] == 0
    assert {r["Entry number"]: r["Posting date"] for r in rows} == {
        "A": dt.date(2031, 1, 13), "B": dt.date(2031, 1, 14), "C": dt.date(2031, 1, 13),
    }


# --------------------------------------------------------------------------- translate_sql


def test_translate_sql_doubles_backslashes_only_inside_string_literals():
    """Standard SQL has no backslash escapes, so `\\s` must reach ClickHouse's regex engine intact."""
    assert translate_sql("SELECT match(x, '\\bvoid\\s+') FROM t", bind=False) == "SELECT match(x, '\\\\bvoid\\\\s+') FROM t"
    assert translate_sql('SELECT "a\\b" FROM t', bind=False) == 'SELECT "a\\b" FROM t'


def test_translate_sql_binds_placeholders_outside_literals():
    """`?` becomes `%s` only outside quotes and only when binding."""
    assert translate_sql("SELECT ? WHERE a = '?'", bind=True) == "SELECT %s WHERE a = '?'"
    assert translate_sql("SELECT ? WHERE a = '?'", bind=False) == "SELECT ? WHERE a = '?'"
    assert translate_sql('SELECT "col?" FROM t WHERE x = ?', bind=True) == 'SELECT "col?" FROM t WHERE x = %s'


def test_translate_sql_escapes_percent_only_when_binding():
    """Every literal `%` doubles for client-side binding, inside and outside quotes."""
    sql = "SELECT 5 % 2, x LIKE '%pay%' FROM t WHERE y = ?"
    assert translate_sql(sql, bind=True) == "SELECT 5 %% 2, x LIKE '%%pay%%' FROM t WHERE y = %s"
    assert translate_sql(sql, bind=False) == sql


def test_translate_sql_keeps_doubled_quotes_inside_literals():
    """A doubled quote stays one literal, so a `?` after it is still literal text."""
    assert translate_sql("SELECT 'it''s ?', ?", bind=True) == "SELECT 'it''s ?', %s"
    assert translate_sql("SELECT 'a''\\b'", bind=False) == "SELECT 'a''\\\\b'"


# --------------------------------------------------------------------------- ledger roles (ClickHouse)


@requires_clickhouse
def test_resolve_ledger_roles_from_chart_and_posting_sides() -> None:
    """Resolve opaque account codes and an unnamed sales journal using the case data."""
    from forensics.ledger_roles import resolve_ledger_roles

    rows = [
        ("014-a", "Upload 27", 20, 0),
        ("019-b", "Upload 27", 0, 20),
        ("001-c", "Outgoing payments", 0, 10),
        ("002-d", "Outgoing payments", 10, 0),
    ]
    chart = [
        {"Account": "014-a", "Name": "Trade debtors"},
        {"Account": "019-b", "Name": "Sales of goods"},
        {"Account": "002-d", "Name": "Trade creditors"},
    ]
    with ledger_session(ROLE_COLUMNS, rows) as con:
        roles = resolve_ledger_roles(con, chart)
        assert roles["journal"]["sales"] == ["Upload 27"]
        assert roles["account"]["cash"] == ["001-c"]
        assert con.execute("SELECT journal_is('Upload 27', 'sales')").fetchone() == (True,)


@requires_clickhouse
def test_chart_code_keeps_land_transport_out_of_fixed_assets() -> None:
    """A transport expense must not become real estate because it contains the word land."""
    from forensics.ledger_roles import resolve_ledger_roles

    rows = [
        ("Ledger E-632 Land transport", "General", 20, 0),
        ("Ledger P-45 Freehold land", "General", 10, 0),
        ("Ledger P-46 Plant and machinery", "General", 30, 0),
    ]
    chart = [
        {"Account": "E-632", "Name": "Land transport", "Account type": "Expense"},
        {"Account": "P-45", "Name": "Freehold land", "Account type": "Fixed asset"},
        {"Account": "P-46", "Name": "Plant and machinery"},
    ]
    with ledger_session(ROLE_COLUMNS, rows) as con:
        roles = resolve_ledger_roles(con, chart)["account"]
    assert roles["land"] == ["Ledger P-45 Freehold land"]
    assert "Ledger E-632 Land transport" not in roles["fixed_assets"]
    assert "Ledger P-46 Plant and machinery" in roles["fixed_assets"]


@requires_clickhouse
def test_inferred_control_account_resolves_unlabelled_payments() -> None:
    """A journal can depend on an account established by an earlier inference pass."""
    from forensics.ledger_roles import resolve_ledger_roles

    rows = [
        ("Supplies", "Supplier invoices", 10, 0),
        ("Creditors control", "Supplier invoices", 0, 10),
        ("Creditors control", "Batch 14", 10, 0),
        ("Operating bank", "Batch 14", 0, 10),
    ]
    with ledger_session(ROLE_COLUMNS, rows) as con:
        roles = resolve_ledger_roles(con, [])
    assert roles["account"]["payables"] == ["Creditors control"]
    assert roles["journal"]["supplier_payments"] == ["Batch 14"]


@requires_clickhouse
def test_journal_structure_overrides_labels_and_supports_combined_bank_book() -> None:
    """Payment incidence wins over a misleading name, and one book can have two uses."""
    from forensics.ledger_roles import read_ledger_role_conflicts, resolve_ledger_roles

    rows = [
        ("Trade creditors", "Customer receipts", 100, 0),
        ("Cash", "Customer receipts", 0, 100),
        ("Cash", "Financing Journals", 0, 5),
        ("Bank tariffs", "Financing Journals", 5, 0),
        ("Cash", "Financing Journals", 10, 0),
        ("Deposit interest", "Financing Journals", 0, 10),
        ("Cash", "Financing Journals", 0, 100),
        ("Term loan", "Financing Journals", 100, 0),
        ("Interest expense", "Financing Journals", 3, 0),
        ("Cash", "Financing Journals", 0, 3),
        ("Travel", "Staff Claims", 12, 0),
        ("Cash", "Staff Claims", 0, 12),
        ("Repairs", "Nominal", 100, 0),
        ("Cash", "Nominal", 0, 100),
    ]
    with ledger_session(ROLE_COLUMNS, rows) as con:
        roles = resolve_ledger_roles(con, [])["journal"]
        assert roles["supplier_payments"] == ["Customer receipts"]
        assert roles["customer_receipts"] == []
        assert roles["bank"] == roles["treasury"] == ["Financing Journals"]
        assert roles["expense_claims"] == ["Staff Claims"]
        assert roles["general"] == ["Nominal"]
        assert read_ledger_role_conflicts(con) == [{
            "dimension": "journal", "label": "Customer receipts",
            "label_roles": ["customer_receipts"], "observed_roles": ["supplier_payments"],
        }]


@requires_clickhouse
def test_compound_account_roles_and_payroll_posting_evidence() -> None:
    """Resolve specific ledger concepts without confusing their broader shared words."""
    from forensics.ledger_roles import read_ledger_role_conflicts, resolve_ledger_roles

    cases = [
        ("cash", "Wages clearing bank", ("payroll_expense",)),
        ("cash", "Payroll funding bank", ("payroll_expense",)),
        ("payroll_expense", "Staff costs", ()),
        ("withholding", "PAYE and national insurance", ("insurance",)),
        (None, "Fixed asset depreciation", ("fixed_assets",)),
        ("bank_fees", "Bank account fees", ("cash",)),
        ("interest_expense", "Accrued loan interest", ("debt",)),
        ("interest_expense", "Borrowing finance costs", ("debt",)),
        ("land", "Regional freehold land", ()),
        ("buildings", "Division A owned commercial buildings", ()),
        ("equity", "Share premium reserve", ()),
        ("equity", "Capital reserve", ()),
        ("equity", "Retained profits", ()),
        ("equity", "Accumulated earnings", ()),
        ("dividends_payable", "Proposed dividends", ()),
        ("dividends_payable", "Unpaid dividends", ()),
        ("cost_of_sales", "Direct cost of goods", ()),
    ]
    rows = [
        (name, "Payroll" if i < 4 else "General", int(i == 2 or i >= 4), int(i in {0, 1, 3}))
        for i, (_, name, _) in enumerate(cases)
    ]
    with ledger_session(ROLE_COLUMNS, rows) as con:
        roles = resolve_ledger_roles(con, [])["account"]
        conflicts = read_ledger_role_conflicts(con)
    for expected, name, excluded in cases:
        if expected is not None:
            assert name in roles[expected]
        assert all(name not in roles[role] for role in excluded)
    assert any(c["label"] == "Wages clearing bank" and c["observed_roles"] == ["cash"] for c in conflicts)


@requires_clickhouse
def test_billing_and_settlement_evidence_overrides_mislabelled_control_account() -> None:
    """Repeated postings on both sides distinguish a control account from a misleading label."""
    from forensics.ledger_roles import read_ledger_role_conflicts, resolve_ledger_roles

    rows = [
        ("Insurance", "Vendor Bills", 0, 10),
        ("Supplies", "Vendor Bills", 10, 0),
        ("Insurance", "Supplier Payments", 10, 0),
        ("Operating bank", "Supplier Payments", 0, 10),
    ]
    with ledger_session(ROLE_COLUMNS, rows * 4) as con:
        roles = resolve_ledger_roles(con, [])["account"]
        assert roles["payables"] == ["Insurance"]
        assert roles["insurance"] == []
        assert read_ledger_role_conflicts(con) == [{
            "dimension": "account", "label": "Insurance",
            "label_roles": ["insurance"], "observed_roles": ["payables"],
        }]
