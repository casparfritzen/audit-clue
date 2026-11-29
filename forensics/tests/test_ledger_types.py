"""Tests for normalize_ledger_types: the ledger loader must survive text-typed dates and amounts."""
import duckdb

from forensics.sql_engine import normalize_ledger_types


def _table(rows):
    con = duckdb.connect(database=":memory:")
    con.execute('CREATE TABLE ledger ("Posting date" VARCHAR, "Debit" VARCHAR, "Credit" VARCHAR)')
    con.executemany("INSERT INTO ledger VALUES (?, ?, ?)", rows)
    return con


def test_us_dates_and_text_amounts_are_converted():
    """MM/DD/YYYY text dates and comma-formatted amounts become DATE and DOUBLE."""
    con = _table([("01/31/2040", "1,250.50", None), ("12/01/2040", None, "99.00")])
    actions = normalize_ledger_types(con)
    assert "%m/%d/%Y" in actions["Posting date"]
    year, debit = con.execute('SELECT EXTRACT(YEAR FROM MAX("Posting date"))::INT, SUM("Debit") FROM ledger').fetchone()
    assert year == 2040 and abs(debit - 1250.50) < 1e-9


def test_day_first_and_iso_dates_are_detected():
    """The format that parses the most rows wins, so DD/MM/YYYY and ISO ledgers also load."""
    con = _table([("31/01/2031", "1", None), ("15/02/2031", "2", None)])
    assert "%d/%m/%Y" in normalize_ledger_types(con)["Posting date"]
    con = _table([("2031-01-31", "1", None)])
    assert "%Y-%m-%d" in normalize_ledger_types(con)["Posting date"]


def test_already_typed_table_is_untouched():
    """A ledger DuckDB already typed correctly needs no conversion."""
    con = duckdb.connect(database=":memory:")
    con.execute('CREATE TABLE ledger AS SELECT DATE \'2025-01-01\' AS "Posting date", 1.0 AS "Debit", 2.0 AS "Credit"')
    assert normalize_ledger_types(con) == {}


def test_resolve_ledger_roles_from_chart_and_posting_sides() -> None:
    """Resolve opaque account codes and an unnamed sales journal using the case data."""
    from forensics.ledger_roles import resolve_ledger_roles

    con = duckdb.connect()
    con.execute("""
        CREATE TABLE ledger AS SELECT * FROM (VALUES
            ('014-a', 'Upload 27', 20, 0),
            ('019-b', 'Upload 27', 0, 20),
            ('001-c', 'Outgoing payments', 0, 10),
            ('002-d', 'Outgoing payments', 10, 0)
        ) AS source(Account, Source, Debit, Credit)
    """)
    chart = [
        {"Account": "014-a", "Name": "Trade debtors"},
        {"Account": "019-b", "Name": "Sales of goods"},
        {"Account": "002-d", "Name": "Trade creditors"},
    ]
    roles = resolve_ledger_roles(con, chart)
    assert roles["journal"]["sales"] == ["Upload 27"]
    assert roles["account"]["cash"] == ["001-c"]
    assert con.execute("SELECT journal_is('Upload 27', 'sales')").fetchone() == (True,)


def test_load_renamed_case_with_metadata_and_missing_records(tmp_path) -> None:
    """Load reordered ledger fields and discover an indexed staff export at a new path."""
    from forensics.records_parser import read_case_records
    from forensics.sql_engine import load_ledger_table

    ledger = tmp_path / "ledger.csv"
    ledger.write_text(
        "Report,Ledger export\n\nCredit.Amount,Ledger Account,Transaction-ID,Debit Amount,Booking date\n"
        "0,4000,TX-A,123.45,2031-01-09\n"
    )
    con = duckdb.connect()
    profile = load_ledger_table(con, ledger)
    assert profile["resolved_columns"]["Entry number"] == "Transaction-ID"
    assert profile["posting_date_format"] == "%Y-%m-%d"
    assert con.execute('SELECT "Entry number", "Debit", "Source" FROM ledger').fetchone() == ("TX-A", 123.45, None)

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



def test_chart_code_keeps_land_transport_out_of_fixed_assets() -> None:
    """A transport expense must not become real estate because it contains the word land."""
    from forensics.ledger_roles import resolve_ledger_roles

    con = duckdb.connect()
    con.execute("""
        CREATE TABLE ledger AS SELECT * FROM (VALUES
            ('Ledger E-632 Land transport', 'General', 20, 0),
            ('Ledger P-45 Freehold land', 'General', 10, 0),
            ('Ledger P-46 Plant and machinery', 'General', 30, 0)
        ) AS source(Account, Source, Debit, Credit)
    """)
    chart = [
        {"Account": "E-632", "Name": "Land transport", "Account type": "Expense"},
        {"Account": "P-45", "Name": "Freehold land", "Account type": "Fixed asset"},
        {"Account": "P-46", "Name": "Plant and machinery"},
    ]
    roles = resolve_ledger_roles(con, chart)["account"]
    assert roles["land"] == ["Ledger P-45 Freehold land"]
    assert "Ledger E-632 Land transport" not in roles["fixed_assets"]
    assert "Ledger P-46 Plant and machinery" in roles["fixed_assets"]


def test_memo_directory_and_work_reference_do_not_depend_on_layout() -> None:
    """Resolve case names and a shared reference across invoice and payment formats."""
    from forensics.case_memos import MemoDirectory, shared_posting_reference

    directory = MemoDirectory([{"Name": "Oak Quay Logistics", "Supplier ID": "vendor.64"}], "Supplier ID")
    invoice = "Pallet service | Oak Quay Logistics | JOB-618042"
    settlement = "Settlement JOB-618042 pallet service - Oak Quay Logistics"
    assert directory.find(invoice) == directory.find(settlement) == "vendor.64"
    assert shared_posting_reference(invoice) == shared_posting_reference(settlement) == "JOB-618042"
    assert not directory.find("Oak Quay Logisticson")


def test_load_dates_outside_inference_sample(tmp_path, monkeypatch):
    """Mixed and unknown dates after the CSV sample remain safe for date arithmetic."""
    import datetime as dt

    from forensics import sql_engine

    monkeypatch.setattr(sql_engine, "DUCKDB_CSV_SAMPLE_SIZE", 2000)
    ledger = tmp_path / "ledger.csv"
    ledger.write_text(
        "Posting date,Entry number,Account,Debit,Credit\n"
        + "2031-01-09,X,A,1,0\n" * 6000
        + "31.01.2031,Y,A,1,0\nunknown,Z,A,1,0\n"
    )
    con = duckdb.connect()
    profile = sql_engine.load_ledger_table(con, ledger)
    assert "1 unparseable" in profile["type_normalization"]["Posting date"]
    assert con.execute(
        'SELECT "Posting date" FROM ledger WHERE "Entry number" IN (\'Y\', \'Z\') ORDER BY "Entry number"'
    ).fetchall() == [(dt.date(2031, 1, 31),), (None,)]


def test_all_unknown_dates_still_produce_date_column():
    """A ledger with no parseable dates remains queryable by date detectors."""
    con = _table([("unknown", "1", None), ("", "2", None), (None, "3", None)])
    actions = normalize_ledger_types(con)
    assert "1 unparseable" in actions["Posting date"]
    assert con.execute('SELECT COUNT(year("Posting date")) FROM ledger').fetchone() == (0,)


def test_inferred_control_account_resolves_unlabelled_payments() -> None:
    """A journal can depend on an account established by an earlier inference pass."""
    from forensics.ledger_roles import resolve_ledger_roles

    with duckdb.connect() as con:
        con.execute("""
            CREATE TABLE ledger AS SELECT * FROM (VALUES
                ('Supplies', 'Supplier invoices', 10, 0),
                ('Creditors control', 'Supplier invoices', 0, 10),
                ('Creditors control', 'Batch 14', 10, 0),
                ('Operating bank', 'Batch 14', 0, 10)
            ) AS source(Account, Source, Debit, Credit)
        """)
        roles = resolve_ledger_roles(con, [])
    assert roles["account"]["payables"] == ["Creditors control"]
    assert roles["journal"]["supplier_payments"] == ["Batch 14"]


def test_load_ledger_uses_late_date_evidence_and_reports_a_tie(tmp_path) -> None:
    """A later disambiguating day determines the date order for every earlier row."""
    from forensics.sql_engine import load_ledger_table

    path = tmp_path / "ledger.csv"
    header = "Entry number,Account,Posting date,Debit,Credit\n"
    ambiguous = "".join(f"E{i},Cash,02/01/2031,10,0\n" for i in range(70))
    path.write_text(header + ambiguous + "E70,Cash,15/01/2031,10,0\n")
    with duckdb.connect() as con:
        profile = load_ledger_table(con, path)
        assert profile["posting_date_format"] == "%d/%m/%Y"
        assert not profile["posting_date_format_ambiguous"]
        assert con.execute('SELECT MIN("Posting date")::VARCHAR FROM ledger').fetchone() == ("2031-01-02",)

    path.write_text(header + ambiguous)
    with duckdb.connect() as con:
        profile = load_ledger_table(con, path)
        assert profile["posting_date_format_ambiguous"]
        assert profile["posting_date_format_candidates"] == ["%m/%d/%Y", "%d/%m/%Y"]


def test_journal_structure_overrides_labels_and_supports_combined_bank_book() -> None:
    """Payment incidence wins over a misleading name, and one book can have two uses."""
    from forensics.ledger_roles import read_ledger_role_conflicts, resolve_ledger_roles

    with duckdb.connect() as con:
        con.execute("""
            CREATE TABLE ledger AS SELECT * FROM (VALUES
                ('Trade creditors', 'Customer receipts', 100, 0),
                ('Cash', 'Customer receipts', 0, 100),
                ('Cash', 'Financing Journals', 0, 5),
                ('Bank tariffs', 'Financing Journals', 5, 0),
                ('Cash', 'Financing Journals', 10, 0),
                ('Deposit interest', 'Financing Journals', 0, 10),
                ('Cash', 'Financing Journals', 0, 100),
                ('Term loan', 'Financing Journals', 100, 0),
                ('Interest expense', 'Financing Journals', 3, 0),
                ('Cash', 'Financing Journals', 0, 3),
                ('Travel', 'Staff Claims', 12, 0),
                ('Cash', 'Staff Claims', 0, 12),
                ('Repairs', 'Nominal', 100, 0),
                ('Cash', 'Nominal', 0, 100)
            ) AS source(Account, Source, Debit, Credit)
        """)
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
    with duckdb.connect() as con:
        con.execute("CREATE TABLE ledger (Account VARCHAR, Source VARCHAR, Debit INT, Credit INT)")
        con.executemany("INSERT INTO ledger VALUES (?, ?, ?, ?)", [
            (name, "Payroll" if i < 4 else "General", int(i == 2 or i >= 4), int(i in {0, 1, 3}))
            for i, (_, name, _) in enumerate(cases)
        ])
        roles = resolve_ledger_roles(con, [])["account"]
        conflicts = read_ledger_role_conflicts(con)
    for expected, name, excluded in cases:
        if expected is not None:
            assert name in roles[expected]
        assert all(name not in roles[role] for role in excluded)
    assert any(c["label"] == "Wages clearing bank" and c["observed_roles"] == ["cash"] for c in conflicts)


def test_billing_and_settlement_evidence_overrides_mislabelled_control_account() -> None:
    """Repeated postings on both sides distinguish a control account from a misleading label."""
    from forensics.ledger_roles import read_ledger_role_conflicts, resolve_ledger_roles

    rows = [
        ("Insurance", "Vendor Bills", 0, 10),
        ("Supplies", "Vendor Bills", 10, 0),
        ("Insurance", "Supplier Payments", 10, 0),
        ("Operating bank", "Supplier Payments", 0, 10),
    ]
    with duckdb.connect() as con:
        con.execute("CREATE TABLE ledger (Account VARCHAR, Source VARCHAR, Debit INT, Credit INT)")
        con.executemany("INSERT INTO ledger VALUES (?, ?, ?, ?)", rows * 4)
        roles = resolve_ledger_roles(con, [])["account"]
        assert roles["payables"] == ["Insurance"]
        assert roles["insurance"] == []
        assert read_ledger_role_conflicts(con) == [{
            "dimension": "account", "label": "Insurance",
            "label_roles": ["insurance"], "observed_roles": ["payables"],
        }]
