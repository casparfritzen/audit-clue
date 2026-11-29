"""Regression coverage for contractual terms and the payment timing queue."""

from datetime import date, timedelta
from types import SimpleNamespace

from forensics.case_policy import parse_supplier_payment_terms
from forensics.config import MAX_PAYMENT_TIMING_LEADS
from forensics.detectors import _detect_fast_pay_and_disclosures


def _context(*, days=(), supplier_terms=None, supplier_names=()):
    """Construct the record and identity inputs used by payment timing."""
    return SimpleNamespace(
        policies={"payment_run_days": list(days), "payment_terms_days": 30,
                  "sources": {}, "supplier_payment_terms_days": supplier_terms or {}},
        suppliers_by_name={name: {"Supplier ID": name, "Category": "services"} for name in supplier_names},
        match_disclosure=lambda *_: None,
        person_dict=lambda *_: None,
        build_ap_trap_warning=lambda *_: None,
    )


def test_contract_terms_take_precedence_without_overriding_unrelated_suppliers():
    """A valid short contract clears a chronic timing signal for its own supplier."""
    terms, conflicts = parse_supplier_payment_terms(
        [{"Supplier ID": "A", "Payment terms": "Net 30"}],
        [{"Supplier ID": "A", "Payment terms": "5 days"}],
        {
            "contract-b.pdf": {"kind": "supplier_contract", "text": "Supplier ID: B\nPayment terms: Net 45 days"},
            "contract-c.pdf": {"kind": "supplier_contract", "text": "Party ID C\nPayment terms: Net 10 days\nPayment terms: Net 15 days"},
        },
    )
    assert terms == {"a": 5, "b": 45}
    assert conflicts == ["c"]

    day = date(2030, 1, 1)
    invoices, payments = [], []
    for supplier, count, lag in (("a", 8, 5), ("b", 8, 5), ("routine", 20, 30)):
        for i in range(count):
            fields = {"vnorm": supplier, "vendor": supplier, "prep_id": "", "app_id": ""}
            doc = str(i)
            invoices.append(dict(fields, net_ap=20000, doc_upper=doc, entry_no=supplier+doc, dt=day))
            payments.append(dict(fields, net_paid=20000, inv_upper=doc, entry_no="pay-"+supplier+doc,
                                 dt=day + timedelta(days=lag)))
    leads, _ = _detect_fast_pay_and_disclosures(
        _context(supplier_terms=terms, supplier_names=("a", "b", "routine")), invoices, payments,
    )
    assert [lead.entity_id for lead in leads] == ["b"]


def test_off_cycle_leads_are_ranked_and_bounded():
    """An off-cycle exception can remain a lead without occupying the whole queue."""
    payments = [
        {"vnorm": str(i), "vendor": str(i), "net_paid": i + 1, "dt": date(2030, 1, 2),
         "inv_upper": "", "prep_id": "", "app_id": "", "entry_no": str(i)}
        for i in range(MAX_PAYMENT_TIMING_LEADS + 2)
    ]
    leads, _ = _detect_fast_pay_and_disclosures(_context(days=("Monday",)), [], payments)
    assert len(leads) == MAX_PAYMENT_TIMING_LEADS
    assert [int(lead.entity_name) for lead in leads] == list(range(MAX_PAYMENT_TIMING_LEADS + 1, 1, -1))
