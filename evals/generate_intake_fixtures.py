"""Generate synthetic source documents and expected citations for intake smoke tests."""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
from copy import deepcopy
from pathlib import Path


def _field(key: str, value: str | int, page: int, quote: str) -> dict:
    """Describe a fact and its literal source text for the fixture and smoke check."""
    return {"key": key, "value": value, "citation": {"page": page, "text": quote}}


INVOICE = {
    "document_type": "invoice",
    "page_count": 2,
    "fields": [
        _field("invoice_number", "INV-DEMO-042", 1, "Invoice number: INV-DEMO-042"),
        _field("supplier_name", "Example Fixture Parts Company", 1, "Supplier: Example Fixture Parts Company"),
        _field("invoice_date", "2026-11-05", 1, "Invoice date: 2026-11-05"),
        _field("due_date", "2026-11-19", 1, "Due date: 2026-11-19"),
        _field("currency", "EUR", 2, "Currency: EUR"),
        _field("subtotal_minor", 123450, 2, "Subtotal: EUR 1234.50"),
        _field("tax_minor", 24690, 2, "Tax: EUR 246.90"),
        _field("total_minor", 148140, 2, "Total due: EUR 1481.40"),
    ],
    "transactions": [],
}

PAYMENT_ROW = "2026-11-12  TRX-DEMO-01  Invoice INV-DEMO-042    1481.40         -"
DEPOSIT_ROW = "2026-11-22  TRX-DEMO-02  Test deposit                  -    345.00"

BANK_STATEMENT = {
    "document_type": "bank_statement",
    "page_count": 1,
    "fields": [
        _field("account_reference", "DEMO-ACCT-007", 1, "Account reference: DEMO-ACCT-007"),
        _field("statement_start", "2026-11-01", 1, "Statement start: 2026-11-01"),
        _field("statement_end", "2026-11-30", 1, "Statement end: 2026-11-30"),
        _field("currency", "EUR", 1, "Currency: EUR"),
        _field("opening_balance_minor", 250000, 1, "Opening balance: EUR 2500.00"),
        _field("closing_balance_minor", 136360, 1, "Closing balance: EUR 1363.60"),
    ],
    "transactions": [
        {
            "fields": [
                _field("posted_on", "2026-11-12", 1, "2026-11-12"),
                _field("reference", "TRX-DEMO-01", 1, "TRX-DEMO-01"),
                _field("description", "Invoice INV-DEMO-042", 1, "Invoice INV-DEMO-042"),
                _field("debit_minor", 148140, 1, "1481.40"),
                {"key": "credit_minor", "value": None, "citation": None},
            ],
        },
        {
            "fields": [
                _field("posted_on", "2026-11-22", 1, "2026-11-22"),
                _field("reference", "TRX-DEMO-02", 1, "TRX-DEMO-02"),
                _field("description", "Test deposit", 1, "Test deposit"),
                {"key": "debit_minor", "value": None, "citation": None},
                _field("credit_minor", 34500, 1, "345.00"),
            ],
        },
    ],
}


PRACTICE_INVOICE = {
    "document_type": "invoice",
    "page_count": 1,
    "fields": [
        _field("invoice_number", "MPR-INV-062", 1, "Invoice number: MPR-INV-062"),
        _field("supplier_name", "Pebblecross Gauge Works", 1, "Supplier: Pebblecross Gauge Works"),
        _field("invoice_date", "2026-10-14", 1, "Invoice date: 10/14/2026"),
        {"key": "due_date", "value": None, "citation": None},
        _field("currency", "USD", 1, "Currency: USD"),
        _field("subtotal_minor", 120000, 1, "Subtotal: $1,200.00"),
        _field("tax_minor", 8400, 1, "Sales tax: $84.00"),
        _field("total_minor", 128400, 1, "Total due: $1,284.00"),
    ],
    "transactions": [],
}

PRACTICE_STATEMENT_COLUMNS = "{:<10}  {:<10}  {:<23} {:>9} {:>9}"
PRACTICE_STATEMENT_HEADER = PRACTICE_STATEMENT_COLUMNS.format(
    "Posted", "Reference", "Description", "Debit", "Credit",
)
PRACTICE_PAYMENT_ROW = PRACTICE_STATEMENT_COLUMNS.format(
    "10/20/2026", "MPR-TX-10", "Invoice MPR-INV-062", "-1,284.00", "-",
)
PRACTICE_FEE_ROW = PRACTICE_STATEMENT_COLUMNS.format(
    "10/22/2026", "MPR-TX-11", "Equipment fee", "-96.00", "-",
)
PRACTICE_REFUND_ROW = PRACTICE_STATEMENT_COLUMNS.format(
    "10/29/2026", "MPR-TX-12", "Equipment fee refund", "-", "+96.00",
)

PRACTICE_STATEMENT = {
    "document_type": "bank_statement",
    "page_count": 2,
    "fields": [
        _field("account_reference", "MPR-ACCT-143", 1, "Account reference: MPR-ACCT-143"),
        _field("statement_start", "2026-10-01", 1, "Statement start: 10/01/2026"),
        _field("statement_end", "2026-10-31", 1, "Statement end: 10/31/2026"),
        _field("currency", "USD", 1, "Currency: USD"),
        _field("opening_balance_minor", 575000, 1, "Opening balance: $5,750.00"),
        _field("closing_balance_minor", 446600, 2, "Closing balance: $4,466.00"),
    ],
    "transactions": [
        {
            "fields": [
                _field("posted_on", "2026-10-20", 1, "10/20/2026"),
                _field("reference", "MPR-TX-10", 1, "MPR-TX-10"),
                _field("description", "Invoice MPR-INV-062", 1, "Invoice MPR-INV-062"),
                _field("debit_minor", -128400, 1, "-1,284.00"),
                {"key": "credit_minor", "value": None, "citation": None},
            ],
        },
        {
            "fields": [
                _field("posted_on", "2026-10-22", 1, "10/22/2026"),
                _field("reference", "MPR-TX-11", 1, "MPR-TX-11"),
                _field("description", "Equipment fee", 1, "Equipment fee"),
                _field("debit_minor", -9600, 1, "-96.00"),
                {"key": "credit_minor", "value": None, "citation": None},
            ],
        },
        {
            "fields": [
                _field("posted_on", "2026-10-29", 2, "10/29/2026"),
                _field("reference", "MPR-TX-12", 2, "MPR-TX-12"),
                _field("description", "Equipment fee refund", 2, "Equipment fee refund"),
                {"key": "debit_minor", "value": None, "citation": None},
                _field("credit_minor", 9600, 2, "+96.00"),
            ],
        },
    ],
}


def _pdf_text(line: str) -> str:
    """Escape fixture text for a PDF literal string."""
    return line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def make_pdf(pages: list[list[str]]) -> bytes:
    """Write a deterministic text PDF using built-in fonts and a classic xref table."""
    page_ids = " ".join(f"{object_id} 0 R" for object_id in range(5, 5 + len(pages) * 2, 2))
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        f"<< /Type /Pages /Kids [{page_ids}] /Count {len(pages)} >>".encode("ascii"),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Courier >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold >>",
    ]
    for lines in pages:
        title, *body = lines
        commands = [
            f"BT /Title 26 Tf 44 729 Td ({_pdf_text(title)}) Tj ET",
            "0.32 g BT /Body 10 Tf 44 703 Td (SYNTHETIC DEMO DOCUMENT) Tj ET 0 g",
            "0.72 G 44 685 m 568 685 l S",
            "BT /Body 12 Tf 18 TL 44 654 Td",
        ]
        commands.extend(f"({_pdf_text(line)}) Tj T*" for line in body)
        commands.append("ET")
        stream = "\n".join(commands).encode("ascii")
        stream_id = len(objects) + 2
        objects.extend([
            (f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
             f"/Resources << /Font << /Body 3 0 R /Title 4 0 R >> >> /Contents {stream_id} 0 R >>").encode("ascii"),
            f"<< /Length {len(stream)} >>\nstream\n".encode("ascii") + stream + b"\nendstream",
        ])

    pdf = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = []
    for object_id, obj in enumerate(objects, 1):
        offsets.append(len(pdf))
        pdf.extend(f"{object_id} 0 obj\n".encode("ascii") + obj + b"\nendobj\n")
    xref_offset = len(pdf)
    pdf.extend(f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode("ascii"))
    for offset in offsets:
        pdf.extend(f"{offset:010d} 00000 n \n".encode("ascii"))
    pdf.extend(
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref_offset}\n%%EOF\n".encode("ascii")
    )
    return bytes(pdf)


def fixture_pdf(document_type: str) -> bytes:
    """Render the synthetic invoice or statement from its cited facts."""
    if document_type == "invoice":
        return make_pdf([
            ["Invoice", *(field["citation"]["text"] for field in INVOICE["fields"][:4]),
             "", "Item: Replacement fixture parts (one lot)", "See page 2 for amounts."],
            ["Invoice totals", *(field["citation"]["text"] for field in INVOICE["fields"][4:])],
        ])
    return make_pdf([[
        "Bank statement", "Example Fixture Bank", "",
        *(field["citation"]["text"] for field in BANK_STATEMENT["fields"][:-1]),
        "", "Posted      Reference    Description             Debit    Credit",
        PAYMENT_ROW, DEPOSIT_ROW, "", BANK_STATEMENT["fields"][-1]["citation"]["text"],
    ]])


def _expected(document: dict, verification: str) -> dict:
    """Attach the verification mode expected for every non-null citation."""
    expected = deepcopy(document)
    for fields in [expected["fields"], *(row["fields"] for row in expected["transactions"])]:
        for field in fields:
            if field["citation"] is not None:
                field["citation"]["verification"] = verification
    return expected


def practice_pdfs() -> tuple[tuple[str, str, bytes], ...]:
    """Build the linked mock Practice documents as type, filename, and source triples."""
    invoice_fields = PRACTICE_INVOICE["fields"]
    statement_fields = PRACTICE_STATEMENT["fields"]
    invoice = make_pdf([[
        "Mock Practice Invoice",
        *(field["citation"]["text"] for field in invoice_fields[:3]),
        "Bill to: Harbor Loom Motor Works",
        "Terms: Net 30",
        invoice_fields[4]["citation"]["text"],
        "",
        "Description                  Qty      Rate    Amount",
        "Pressure gauge calibration     8   $120.00   $960.00",
        "Bench flow verification        2   $120.00   $240.00",
        "",
        *(field["citation"]["text"] for field in invoice_fields[5:]),
    ]])
    statement = make_pdf([
        [
            "Mock Practice Bank Statement", "Alderfiction Commercial Bank",
            "Harbor Loom Motor Works  |  Page 1 of 2", "",
            *(field["citation"]["text"] for field in statement_fields[:-1]),
            "", PRACTICE_STATEMENT_HEADER, PRACTICE_PAYMENT_ROW, PRACTICE_FEE_ROW,
            "", "Continued on page 2.",
        ],
        [
            "Mock Practice Bank Statement", "Alderfiction Commercial Bank",
            "Harbor Loom Motor Works  |  Page 2 of 2", "",
            PRACTICE_STATEMENT_HEADER, PRACTICE_REFUND_ROW,
            "", statement_fields[-1]["citation"]["text"],
        ],
    ])
    return (
        ("invoice", "mock-practice-invoice.pdf", invoice),
        ("bank_statement", "mock-practice-bank-statement.pdf", statement),
    )


def _generate_practice(out: Path) -> None:
    """Write the shared mock Practice PDFs and their expected extracted facts."""
    expected_documents = {"invoice": PRACTICE_INVOICE, "bank_statement": PRACTICE_STATEMENT}
    out.mkdir(parents=True, exist_ok=True)
    expected = {}
    for document_type, filename, source in practice_pdfs():
        (out / filename).write_bytes(source)
        expected[filename] = _expected(expected_documents[document_type], "text_match")
    (out / "expected.json").write_text(json.dumps(expected, indent=2) + "\n", encoding="utf-8")


def generate(out: Path, *, practice: bool = False) -> None:
    """Write the selected synthetic fixture profile and its expected extracted facts."""
    if practice:
        _generate_practice(out)
        return
    rasterizer = shutil.which("pdftoppm")
    if rasterizer is None:
        raise RuntimeError("Install Poppler (pdftoppm) to generate the PNG statement fixture.")
    out.mkdir(parents=True, exist_ok=True)
    (out / "invoice.pdf").write_bytes(fixture_pdf("invoice"))
    statement_path = out / "bank-statement.pdf"
    statement_path.write_bytes(fixture_pdf("bank_statement"))
    subprocess.run([
        rasterizer, "-png", "-r", "144", "-singlefile", str(statement_path), str(out / "bank-statement"),
    ], check=True, timeout=20)
    (out / "expected.json").write_text(json.dumps({
        "invoice.pdf": _expected(INVOICE, "text_match"),
        "bank-statement.pdf": _expected(BANK_STATEMENT, "text_match"),
        "bank-statement.png": _expected(BANK_STATEMENT, "visual_review"),
    }, indent=2) + "\n", encoding="utf-8")


def main() -> None:
    """Parse the output directory and fixture profile."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--practice", action="store_true", help="Generate linked mock Practice PDFs.")
    args = parser.parse_args()
    generate(args.out, practice=args.practice)


if __name__ == "__main__":
    main()
