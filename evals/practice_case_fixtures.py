"""Generate the mock Practice invoice and statement used for ledger reconciliation."""

from evals.generate_intake_fixtures import make_pdf


def practice_case_pdfs() -> tuple[tuple[str, str, bytes], ...]:
    """Return the new deterministic sources for the normal Hydrogen intake path."""
    invoice = make_pdf([[
        "Mock Practice Invoice",
        "Supplier: Ostiton Seals Inc",
        "Invoice number: IN182263",
        "Invoice date: 2025-01-02",
        "Currency: USD",
        "",
        "Description: Industrial seal components",
        "Subtotal: 1,273.41",
        "Sales tax: 0.00",
        "Total due: 1,273.41",
    ]])
    statement = make_pdf([[
        "Mock Practice Bank Statement",
        "Practice Example Bank",
        "Account reference: PRACTICE-CASH-01",
        "Statement start: 2025-01-01",
        "Statement end: 2025-01-31",
        "Currency: USD",
        "Opening balance: 5,000.00",
        "",
        "Posted      Reference          Description        Debit",
        "2025-01-07  PAYREF-0318-00069   Invoice IN182263   -1,273.41",
        "",
        "Closing balance: 3,726.59",
    ]])
    return (
        ("invoice", "mock-practice-invoice-IN182263.pdf", invoice),
        ("bank_statement", "mock-practice-statement-PAYREF-0318-00069.pdf", statement),
    )
