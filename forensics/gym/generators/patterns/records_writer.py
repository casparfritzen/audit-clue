"""Corporate governance and schedule writer for ``<case>/records/``.

Overview:
    Renders the complete ``records/`` tree matching ``raw_data/practice/records/``
    folder structure, filenames, CSV metadata blocks, CSV column names, HTML/PDF
    corporate policies, board resolutions, minutes, leases, loans, covenant
    certificates, property titles, and exact ledger-reconciled ``trial_balance/*.csv``
    files, plus ``records/index.csv``.

Use Cases:
    - Called by ``generate.py`` after all journal entries (normal + planted) have
      received their final sequential ``GJ-...`` ``Entry number``s.
"""

from __future__ import annotations

import csv
from collections import defaultdict
from pathlib import Path
from typing import Any

from forensics.gym.generators.patterns.company import CompanyWorld
from forensics.gym.generators.patterns.config import (
    ACCESS_RIGHTS_BY_ROLE,
    ROLE_DEFINITIONS,
)
from forensics.gym.generators.patterns.pdf_writer import (
    render_html_doc,
    render_metadata_csv,
    render_pdf_bytes,
)
from forensics.gym.generators.patterns.processes import ProcessOutputs, RawJournalEntry


def _write_doc_html_or_pdf(
    path: Path,
    *,
    title: str,
    company_name: str,
    legal_line: str,
    heading: str,
    kv_rows: list[tuple[str, str]],
    paragraphs: list[str] | None = None,
    table_headers: list[str] | None = None,
    table_rows: list[list[str]] | None = None,
) -> None:
    """Write either an HTML or PDF document at ``path`` based on suffix."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.suffix.lower() == ".pdf":
        lines: list[str] = [f"{company_name}", legal_line, heading, ""]
        for k, v in kv_rows:
            lines.append(f"{k} {v}")
        if paragraphs:
            lines.append("")
            lines.extend(paragraphs)
        if table_headers and table_rows:
            lines.append("")
            lines.append("  ".join(table_headers))
            for r in table_rows:
                lines.append("  ".join(str(x) for x in r))
        path.write_bytes(render_pdf_bytes(title, lines))
    else:
        html_str = render_html_doc(
            title=title,
            company_name=company_name,
            legal_line=legal_line,
            heading=heading,
            kv_rows=kv_rows,
            paragraphs=paragraphs or (),
            table_headers=table_headers or (),
            table_rows=table_rows or (),
        )
        path.write_text(html_str, encoding="utf-8")


def write_corporate_records(
    records_dir: Path,
    world: CompanyWorld,
    proc_out: ProcessOutputs,
    all_entries: list[RawJournalEntry],
    covenant_overrides: dict[str, dict[str, Any]] | None = None,
) -> None:
    """Write all ``records/`` CSV, HTML, and PDF corporate files and ``index.csv``."""
    records_dir.mkdir(parents=True, exist_ok=True)
    fy = world.fiscal_year
    co = world.company_name
    legal = world.legal_line
    index_entries: list[tuple[str, str, str, str]] = []

    def reg_file(rel_path: str, kind: str, subj: str, title: str) -> Path:
        index_entries.append((rel_path, kind, subj, title))
        full = records_dir / rel_path
        full.parent.mkdir(parents=True, exist_ok=True)
        return full

    # 1. Access rights & Authority matrix (both top-level folders and company/ mirror)
    role_title_map = {r[0]: r[1] for r in ROLE_DEFINITIONS}
    ar_rows: list[list[str]] = []
    for r_code in sorted(ACCESS_RIGHTS_BY_ROLE):
        r_title = role_title_map[r_code]
        for right in ACCESS_RIGHTS_BY_ROLE[r_code]:
            ar_rows.append([r_code, r_title, right])

    reg_file("access_rights/all.csv", "access_rights", "all", "System access rights listing").write_text(
        render_metadata_csv(
            [("Record", "System access rights listing"), ("Source", co), ("Number", "Access rights"), ("Filter", "all")],
            ["Role", "Title", "Right"],
            ar_rows,
        ),
        encoding="utf-8",
    )
    reg_file("company/access-rights.csv", "company", "", "Access rights").write_text(
        render_metadata_csv(
            [("Record", "System access rights listing"), ("Source", co), ("Number", "Access rights")],
            ["Role", "Title", "Right"],
            ar_rows,
        ),
        encoding="utf-8",
    )

    auth_rows: list[list[str]] = []
    for r_code, r_title, _, scope, _ in ROLE_DEFINITIONS:
        lim = world.role_limits[r_code]
        lim_str = "Unlimited" if lim is None else f"{lim:.2f}"
        auth_rows.append([r_code, r_title, lim_str, scope])

    reg_file("authority_matrix/all.csv", "authority_matrix", "all", "Authority matrix").write_text(
        render_metadata_csv(
            [("Record", "Authority matrix"), ("Source", co), ("Number", "Authority matrix")],
            ["Role", "Title", "Approval limit", "Scope"],
            auth_rows,
        ),
        encoding="utf-8",
    )
    reg_file("company/authority-matrix.csv", "company", "", "Authority matrix").write_text(
        render_metadata_csv(
            [("Record", "Authority matrix"), ("Source", co), ("Number", "Authority matrix")],
            ["Role", "Title", "Approval limit", "Scope"],
            auth_rows,
        ),
        encoding="utf-8",
    )

    # 2. Chart of accounts
    chart = world.chart
    id_style = chart.ids
    reg_file("chart_of_accounts/all.csv", "chart_of_accounts", "all", "Chart of accounts").write_text(
        render_metadata_csv(
            [("Record", "Chart of accounts"), ("Source", co), ("Number", "Chart of accounts")],
            ["Account", "Name"],
            [[code, name] for code, name in chart.accounts],
        ),
        encoding="utf-8",
    )

    # 3. Staff directory, Supplier list, Customer list
    staff_rows = [
        [e.person_id, e.employee_no, e.name, e.title, e.department, e.site_label, e.manager_pid]
        for e in world.employees
    ]
    reg_file("company/staff-directory.csv", "company", "", "Staff directory").write_text(
        render_metadata_csv(
            [("Record", "Staff directory"), ("Source", co), ("Number", "Staff directory")],
            ["Person ID", "Employee no", "Name", "Title", "Department", "Site", "Manager"],
            staff_rows,
        ),
        encoding="utf-8",
    )

    sup_rows = [[s.supplier_id, s.name, s.category, s.city] for s in world.suppliers]
    reg_file("company/supplier-list.csv", "company", "", "Supplier list").write_text(
        render_metadata_csv(
            [("Record", "Supplier list"), ("Source", co), ("Number", "Supplier list")],
            ["Supplier ID", "Name", "Category", "City"],
            sup_rows,
        ),
        encoding="utf-8",
    )

    cust_rows = [[c.customer_id, c.name, c.city] for c in world.customers]
    reg_file("company/customer-list.csv", "company", "", "Customer list").write_text(
        render_metadata_csv(
            [("Record", "Customer list"), ("Source", co), ("Number", "Customer list")],
            ["Customer ID", "Name", "City"],
            cust_rows,
        ),
        encoding="utf-8",
    )

    # 4. Organisation manual PDF
    ceo = next(e for e in world.employees if e.role == "ceo")
    cfo = next(e for e in world.employees if e.role == "cfo")
    coo = next(e for e in world.employees if e.role == "coo")
    dept_counts: dict[str, int] = defaultdict(int)
    active_staff = [e for e in world.employees if e.leave_date is None or e.leave_date.year > fy]
    for e in active_staff:
        dept_counts[e.department] += 1

    org_lines = [
        f"Document {id_style.org_doc_no}",
        f"As at {fy}-12-31",
        f"Headcount {len(active_staff)}",
        "COMPANY",
        f"Legal name {co}",
        f"Registration number {world.reg_no}",
        f"Registered address {world.hq_address}, {world.hq_city}",
        f"Parent company {world.parent_company}",
        f"Financial year {fy}",
        "MANAGEMENT STRUCTURE: THE FIRST THREE LEVELS",
        "LEVEL NAME TITLE DEPARTMENT DIRECT REPORTS",
        f"1 {ceo.name} Chief executive officer Management 4",
        f"2 - {cfo.name} Chief financial officer Finance 2",
        f"2 - {coo.name} Operations director Operations 3",
        "DEPARTMENTS",
    ]
    for d_name, d_cnt in sorted(dept_counts.items()):
        org_lines.append(f"{d_name} {d_cnt}")
    org_lines.append("SITES")
    for s in world.sites:
        org_lines.append(f"{s.site_id} {s.label}")
        org_lines.append(f"{s.headcount} {s.city}")

    reg_file("company/organisation-manual.pdf", "company", "", "Organisation manual").write_bytes(
        render_pdf_bytes(f"{co} ORGANISATION MANUAL", org_lines)
    )

    # 5. Policies (both policy/<CODE>.html and company/policy-*.pdf)
    policy_specs = chart.build_policy_specs(fy, world.control)
    for pol_id, comp_pdf_rel, pol_title, pol_kv in policy_specs:
        _write_doc_html_or_pdf(
            reg_file(f"policy/{pol_id}.html", "policy", pol_id, "Company policy"),
            title=f"{pol_title} {pol_id}",
            company_name=co,
            legal_line=legal,
            heading=pol_title,
            kv_rows=pol_kv,
        )
        _write_doc_html_or_pdf(
            reg_file(comp_pdf_rel, "company", "", pol_title),
            title=f"{co} {pol_id}",
            company_name=co,
            legal_line=legal,
            heading=pol_title,
            kv_rows=pol_kv,
        )

    # 6. Delegations & Disclosures
    del_rows = [
        [
            f"{d.from_name} ({d.from_pid})",
            f"{d.to_name} ({d.to_pid})",
            d.valid_from.isoformat(),
            d.valid_to.isoformat(),
            d.scope,
        ]
        for d in world.delegations
    ]
    reg_file("delegations/all.csv", "delegations", "all", "Register of delegated approval authority").write_text(
        render_metadata_csv(
            [
                ("Record", "Register of delegated approval authority"),
                ("Source", co),
                ("Number", "Delegations register"),
                ("Filter", "all"),
                ("Page", "1"),
                ("Further pages", "no"),
            ],
            ["From", "To", "Valid from", "Valid to", "Scope"],
            del_rows,
        ),
        encoding="utf-8",
    )

    disc_rows = [
        [d.filed_on, f"{d.employee_name} ({d.employee_pid})", d.supplier_name, d.supplier_id, d.nature]
        for d in world.disclosures
    ]
    reg_file("disclosures/all.csv", "disclosures", "all", "Register of disclosed outside interests").write_text(
        render_metadata_csv(
            [
                ("Record", "Register of disclosed outside interests"),
                ("Source", co),
                ("Number", "Disclosures register"),
                ("Filter", "all"),
                ("Page", "1"),
                ("Further pages", "no"),
            ],
            ["Filed on", "Employee", "Supplier", "Supplier ID", "Nature"],
            disc_rows,
        ),
        encoding="utf-8",
    )

    # 7. Item master, Opening items, Share register, Tax filings
    im_rows = [
        [it.item_code, it.description, it.unit, f"{it.standard_cost:.2f}", it.stocked_at, str(it.reorder_qty)]
        for it in world.items
    ]
    reg_file("item_master/list.csv", "item_master", "list", "Item master data").write_text(
        render_metadata_csv(
            [("Record", "Item master data"), ("Source", co), ("Number", "Item master data"), ("Page", "1"), ("Further pages", "no")],
            ["Item", "Description", "Unit", "Standard cost", "Stocked at", "Reorder quantity"],
            im_rows,
        ),
        encoding="utf-8",
    )

    oi_rows = [
        [
            it["type"],
            it["party"],
            it["document"],
            it["document_date"],
            f"{it['amount']:.2f}",
            it["entry_ref"].assigned_entry_no,
        ]
        for it in proc_out.opening_items
    ]
    reg_file("opening_items/all.csv", "opening_items", "all", "Opening receivables and payables").write_text(
        render_metadata_csv(
            [("Record", "Opening receivables and payables"), ("Source", co), ("Number", "Opening items"), ("Filter", "all"), ("Page", "1"), ("Further pages", "no")],
            ["Type", "Party", "Document", "Document date", "Amount", "Settled by"],
            oi_rows,
        ),
        encoding="utf-8",
    )

    reg_file("share_register/all.csv", "share_register", "all", "Share register").write_text(
        render_metadata_csv(
            [("Record", "Share register"), ("Source", co), ("Number", "Share register")],
            ["Holder", "Class", "Shares", "Par value", "Paid in", "Acquired on"],
            [
                [world.parent_company, "common", "10000", "200.00", "10100000.00", f"{fy - 14}-10-20"],
                [world.parent_company, "preferred A", "500", "0.00", "900000.00", f"{fy - 3}-04-15"],
            ],
        ),
        encoding="utf-8",
    )

    tf_rows = [
        [tf["filed_on"], tf["tax"], tf["period"], tf["authority"], f"{tf['amount']:.2f}", tf["entry_ref"].assigned_entry_no]
        for tf in proc_out.tax_filings
    ]
    reg_file("tax_filings/all.csv", "tax_filings", "all", "Tax filings register").write_text(
        render_metadata_csv(
            [("Record", "Tax filings register"), ("Source", co), ("Number", "Tax filings"), ("Filter", "all")],
            ["Filed on", "Tax", "Period", "Tax authority", "Amount", "Journal entry"],
            tf_rows,
        ),
        encoding="utf-8",
    )

    # 8. Leases, Rent schedules, Owned Property titles, Property purchase PT-01
    for s in world.sites:
        if s.owned:
            _write_doc_html_or_pdf(
                reg_file(f"property_title/{s.site_id}.html", "property_title", s.site_id, "Property title record"),
                title=f"Property title record {s.parcel_id}",
                company_name="County Land Registry",
                legal_line=world.jurisdiction,
                heading="Property title record",
                kv_rows=[
                    ("Parcel", s.parcel_id),
                    ("Property", f"{s.label} ({s.site_id}), {s.address}, {s.city}"),
                    ("Registered owner", co),
                    ("Acquired on", s.acquired_on),
                    ("Land cost", f"{s.land_cost:,.2f}"),
                    ("Building cost", f"{s.building_cost:,.2f}"),
                    ("Status", "freehold"),
                ],
                paragraphs=["Transfers recorded in the period: None recorded"],
            )
        else:
            ext = "pdf" if s.lease_id.endswith("03") else "html"
            _write_doc_html_or_pdf(
                reg_file(f"lease_agreement/{s.lease_id}.{ext}", "lease_agreement", s.lease_id, "Lease agreement"),
                title=f"Lease agreement {s.lease_id}",
                company_name=s.lessor_name,
                legal_line=f"{s.lessor_address} · {s.lessor_city} · {s.lessor_reg}",
                heading="Lease agreement",
                kv_rows=[
                    ("Lease", s.lease_id),
                    ("Lessor", s.lessor_name),
                    ("Tenant", co),
                    ("Premises", f"{s.label} ({s.site_id}), {s.address}, {s.city}"),
                    ("Signed on", s.lease_start),
                    ("Term starts", s.lease_start),
                    ("Term ends", s.lease_end),
                    ("Monthly rent", f"{s.monthly_rent:,.2f}"),
                ],
            )
            rs_rows = [
                [r["period"], r["paid_on"], f"{r['amount']:.2f}", r["entry_ref"].assigned_entry_no]
                for r in proc_out.rent_schedules[s.lease_id]
            ]
            reg_file(f"rent_schedule/{s.lease_id}.csv", "rent_schedule", s.lease_id, "Rent payment schedule").write_text(
                render_metadata_csv(
                    [
                        ("Record", "Rent payment schedule"),
                        ("Source", co),
                        ("Lease", s.lease_id),
                        ("Lessor", s.lessor_name),
                        ("Premises", f"{s.label} ({s.site_id}), {s.address}, {s.city}"),
                        ("Term starts", s.lease_start),
                        ("Term ends", s.lease_end),
                        ("Monthly rent", f"{s.monthly_rent:.2f}"),
                    ],
                    ["Period", "Paid on", "Amount", "Journal entry"],
                    rs_rows,
                ),
                encoding="utf-8",
            )

    if proc_out.property_purchase:
        pp = proc_out.property_purchase
        pp_id = pp["file_id"]
        br1_id = pp["resolution"]
        _write_doc_html_or_pdf(
            reg_file(f"property_purchase_file/{pp_id}.html", "property_purchase_file", pp_id, "Property purchase file"),
            title=f"Property purchase file {pp_id}",
            company_name=pp["seller"],
            legal_line=legal,
            heading="Property purchase file",
            kv_rows=[
                ("File", pp_id),
                ("Seller", pp["seller"]),
                ("Buyer", co),
                ("Agreement date", pp["agreement_date"]),
                ("Settlement date", pp["settlement_date"]),
                ("Price", f"{pp['price']:,.2f}"),
                ("Of which land", f"{pp['land']:,.2f}"),
                ("Of which building", f"{pp['building']:,.2f}"),
                ("Closing costs", f"{pp['closing_costs']:,.2f}"),
                ("Board resolution", br1_id),
                ("Settlement journal", pp["entry_ref"].assigned_entry_no),
            ],
        )
        _write_doc_html_or_pdf(
            reg_file(f"board_resolution/{br1_id}.html", "board_resolution", br1_id, "Board resolution"),
            title=f"Board resolution {br1_id}",
            company_name=co,
            legal_line=legal,
            heading="Board resolution",
            kv_rows=[
                ("Resolution", br1_id),
                ("Date", pp["agreement_date"]),
                ("Subject", "Purchase of Expansion annex"),
                ("Price", f"{pp['price']:,.2f}"),
                ("Settlement journal", pp["entry_ref"].assigned_entry_no),
            ],
        )

    if proc_out.capital_event:
        ce = proc_out.capital_event
        br2_id = ce["resolution"]
        _write_doc_html_or_pdf(
            reg_file(f"capital_event/{ce['event_id']}.html", "capital_event", ce["event_id"], "Dividend and capital event record"),
            title=f"Dividend and capital event record {ce['event_id']}",
            company_name=co,
            legal_line=legal,
            heading="Dividend and capital event record",
            kv_rows=[
                ("Event", ce["event_id"]),
                ("Type", "dividend"),
                ("Declared on", ce["declared_on"]),
                ("Paid on", ce["paid_on"]),
                ("Amount", f"{ce['amount']:,.2f}"),
                ("Board resolution", br2_id),
                ("Declared by journal", ce["decl_entry_ref"].assigned_entry_no),
                ("Paid by journal", ce["paid_entry_ref"].assigned_entry_no),
            ],
        )
        _write_doc_html_or_pdf(
            reg_file(f"board_resolution/{br2_id}.pdf", "board_resolution", br2_id, "Board resolution"),
            title=f"Board resolution {br2_id}",
            company_name=co,
            legal_line=legal,
            heading="Board resolution",
            kv_rows=[
                ("Resolution", br2_id),
                ("Date", ce["declared_on"]),
                ("Subject", "Declaration of interim dividend"),
                ("Amount", f"{ce['amount']:,.2f}"),
                ("Declared by journal", ce["decl_entry_ref"].assigned_entry_no),
            ],
        )

    # 9. Loan agreements, Loan statements, Covenant certificates, Insurance policies, Meeting minutes
    tl_id = id_style.term_loan_id
    rcf_id = id_style.rcf_id
    for fac_id, fac_type, fac_lim, fac_open, fac_rate, fac_acct in (
        (tl_id, "term loan", 5000000.0, world.term_loan_opening, world.term_loan_rate, chart.tb_account(chart.resolve_code("LOAN 001"))),
        (rcf_id, "revolving credit facility", world.rcf_limit, 0.0, world.rcf_rate, chart.tb_account(chart.resolve_code("LOAN 002"))),
    ):
        _write_doc_html_or_pdf(
            reg_file(f"loan_agreement/{fac_id}.html", "loan_agreement", fac_id, "Loan facility agreement"),
            title=f"Loan facility agreement {fac_id}",
            company_name=world.lender_name,
            legal_line=f"{world.lender_address} · {world.lender_city} · {world.lender_reg}",
            heading="Loan facility agreement",
            kv_rows=[
                ("Facility", fac_id),
                ("Lender", world.lender_name),
                ("Borrower", co),
                ("Facility type", fac_type),
                ("Facility limit", f"{fac_lim:,.2f}"),
                ("Interest rate", f"{fac_rate:.2f} percent a year"),
                ("Maturity", f"{fy + 4}-12-31"),
                ("Leverage covenant", "at most 3.00"),
                ("Interest cover covenant", "at least 4.00"),
            ],
        )
        ls_rows = [
            [
                r["date"],
                r["entry_ref"].assigned_entry_no,
                r["type"],
                r["period"],
                r["due_on"],
                f"{r['amount']:.2f}",
                f"{r['balance']:.2f}",
            ]
            for r in proc_out.loan_statements[fac_id]
        ]
        reg_file(f"loan_statement/{fac_id}.csv", "loan_statement", fac_id, "Loan account statement").write_text(
            render_metadata_csv(
                [
                    ("Record", "Loan account statement"),
                    ("Source", world.lender_name),
                    ("Facility", fac_id),
                    ("Facility type", fac_type),
                    ("Lender", world.lender_name),
                    ("Facility limit", f"{fac_lim:.2f}"),
                    ("Balance at 1 January", f"{fac_open:.2f}"),
                    ("Interest rate", f"{fac_rate:.2f} percent a year"),
                    ("Maturity", f"{fy + 4}-12-31"),
                    ("Ledger account", fac_acct),
                ],
                ["Date", "Journal entry", "Type", "Period", "Due on", "Amount", "Principal balance"],
                ls_rows,
            ),
            encoding="utf-8",
        )
        for q in range(1, 5):
            q_str = f"{fy}-Q{q}"
            ov = (covenant_overrides or {}).get(f"{fac_id}|{q_str}", {})
            lev_val = ov.get("leverage", f"{2.15 + q * 0.08:.2f}")
            ic_val = ov.get("interest_cover", f"{5.40 - q * 0.12:.2f}")
            ext = "pdf" if (fac_id == tl_id and q == 3) else "html"
            _write_doc_html_or_pdf(
                reg_file(f"covenant_certificate/{fac_id}-{q_str}.{ext}", "covenant_certificate", f"{fac_id}|{q_str}", "Covenant compliance certificate"),
                title=f"Covenant compliance certificate {fac_id}",
                company_name=co,
                legal_line=legal,
                heading="Covenant compliance certificate",
                kv_rows=[
                    ("To", world.lender_name),
                    ("Facility", fac_id),
                    ("Quarter", q_str),
                    ("Leverage", f"at most 3.00 | {lev_val}"),
                    ("Interest cover", f"at least 4.00 | {ic_val}"),
                    ("Covenants complied with", "Yes"),
                    ("Signed by", f"{cfo.name} ({cfo.person_id})"),
                ],
            )

    for pol in world.insurance_policies:
        pno = pol["policy_no"]
        ext = pol["ext"]
        inst_rows = [[per, f"{amt:,.2f}", eref.assigned_entry_no] for per, amt, eref in pol["journal_entries"]]
        _write_doc_html_or_pdf(
            reg_file(f"insurance_policy/{pno}.{ext}", "insurance_policy", pno, "Insurance policy schedule"),
            title=f"Policy schedule {pno}",
            company_name=world.insurer_name,
            legal_line=f"{world.insurer_address} · {world.insurer_city} · {world.insurer_reg}",
            heading="Policy schedule",
            kv_rows=[
                ("Policy", pno),
                ("Insurer", world.insurer_name),
                ("Insured", co),
                ("Insured site", pol["insured_site"]),
                ("Cover starts", f"January 1, {fy}"),
                ("Cover ends", f"December 31, {fy}"),
                ("Annual premium", f"{pol['annual_premium']:,.2f}"),
            ],
            table_headers=["Period", "Amount", "Journal entry"],
            table_rows=inst_rows,
        )

    for q in range(1, 5):
        ext = "pdf" if q in (2, 3) else "html"
        bm_id = id_style.meeting_board_id(fy, q)
        _write_doc_html_or_pdf(
            reg_file(f"meeting_minutes/{bm_id}.{ext}", "meeting_minutes", bm_id, "Meeting minutes"),
            title=f"Minutes of the board meeting {bm_id}",
            company_name=co,
            legal_line=legal,
            heading="Minutes of the board meeting",
            kv_rows=[
                ("Meeting", bm_id),
                ("Body", "Board"),
                ("Date", f"{fy}-{q * 3 - 1:02d}-17"),
                ("Present", f"{ceo.name}, {cfo.name}, {coo.name}"),
                ("Summary", f"Reviewed Q{q} operational performance, capital budget, and treasury compliance."),
            ],
        )
    for m in range(1, 13):
        ext = "pdf" if m in (2, 3, 4, 6, 10, 12) else "html"
        mm_id = id_style.meeting_mgmt_id(fy, m)
        _write_doc_html_or_pdf(
            reg_file(f"meeting_minutes/{mm_id}.{ext}", "meeting_minutes", mm_id, "Meeting minutes"),
            title=f"Management meeting minutes {mm_id}",
            company_name=co,
            legal_line=legal,
            heading="Management meeting minutes",
            kv_rows=[
                ("Meeting", mm_id),
                ("Body", "Executive Committee"),
                ("Date", f"{fy}-{m:02d}-12"),
                ("Present", f"{ceo.name}, {cfo.name}, {coo.name}"),
                ("Summary", f"Monthly review of sales pipeline, plant utilization, and working capital for {fy}-{m:02d}."),
            ],
        )

    # 10. Exact Trial Balances (FY-01..FY-12, FY annual, and (FY+1)-01) computed from all_entries
    open_by_acct: dict[str, float] = defaultdict(float)
    dr_by_period_acct: dict[tuple[str, str], float] = defaultdict(float)
    cr_by_period_acct: dict[tuple[str, str], float] = defaultdict(float)

    for entry in all_entries:
        ym = f"{entry.posting_date.year}-{entry.posting_date.month:02d}"
        if entry.is_opening:
            for code, dr, cr in entry.lines:
                open_by_acct[code] = round(open_by_acct[code] + dr - cr, 2)
        else:
            for code, dr, cr in entry.lines:
                if dr:
                    dr_by_period_acct[(ym, code)] = round(dr_by_period_acct[(ym, code)] + dr, 2)
                if cr:
                    cr_by_period_acct[(ym, code)] = round(cr_by_period_acct[(ym, code)] + cr, 2)

    running_bal: dict[str, float] = dict(open_by_acct)
    fy_dr_tot: dict[str, float] = defaultdict(float)
    fy_cr_tot: dict[str, float] = defaultdict(float)
    fy_close_snapshot: dict[str, float] = {}

    all_periods = [f"{fy}-{m:02d}" for m in range(1, 13)] + [f"{fy + 1}-01"]
    for ym in all_periods:
        tb_rows: list[list[str]] = []
        for code, _ in chart.accounts:
            op = round(running_bal.get(code, 0.0), 2)
            dr = round(dr_by_period_acct.get((ym, code), 0.0), 2)
            cr = round(cr_by_period_acct.get((ym, code), 0.0), 2)
            cl = round(op + dr - cr, 2)
            running_bal[code] = cl
            if ym.startswith(f"{fy}-"):
                fy_dr_tot[code] = round(fy_dr_tot[code] + dr, 2)
                fy_cr_tot[code] = round(fy_cr_tot[code] + cr, 2)
            if op != 0.0 or dr != 0.0 or cr != 0.0 or cl != 0.0:
                tb_rows.append([chart.tb_account(code), f"{op:.2f}", f"{dr:.2f}", f"{cr:.2f}", f"{cl:.2f}"])
        if ym == f"{fy}-12":
            fy_close_snapshot = dict(running_bal)

        reg_file(f"trial_balance/{ym}.csv", "trial_balance", ym, "Trial balance").write_text(
            render_metadata_csv(
                [
                    ("Record", "Trial balance"),
                    ("Source", co),
                    ("Period", ym),
                    ("Basis", "general ledger as downloaded; debit balances positive"),
                ],
                ["Account", "Opening balance", "Debits", "Credits", "Closing balance"],
                tb_rows,
            ),
            encoding="utf-8",
        )

    # Full financial year summary trial balance
    fy_tb_rows: list[list[str]] = []
    for code, _ in chart.accounts:
        op = round(open_by_acct.get(code, 0.0), 2)
        dr = round(fy_dr_tot.get(code, 0.0), 2)
        cr = round(fy_cr_tot.get(code, 0.0), 2)
        cl = round(fy_close_snapshot.get(code, op + dr - cr), 2)
        if op != 0.0 or dr != 0.0 or cr != 0.0 or cl != 0.0:
            fy_tb_rows.append([chart.tb_account(code), f"{op:.2f}", f"{dr:.2f}", f"{cr:.2f}", f"{cl:.2f}"])

    reg_file(f"trial_balance/{fy}.csv", "trial_balance", str(fy), "Trial balance").write_text(
        render_metadata_csv(
            [
                ("Record", "Trial balance"),
                ("Source", co),
                ("Period", f"financial year {fy}"),
                ("Basis", "general ledger as downloaded; debit balances positive"),
            ],
            ["Account", "Opening balance", "Debits", "Credits", "Closing balance"],
            fy_tb_rows,
        ),
        encoding="utf-8",
    )

    # Write sorted index.csv (plain CSV without metadata block, matching Practice)
    index_entries.sort(key=lambda x: x[0])
    idx_path = records_dir / "index.csv"
    with idx_path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh, lineterminator="\n")
        writer.writerow(["path", "kind", "subject ids", "title"])
        for row in index_entries:
            writer.writerow(list(row))
