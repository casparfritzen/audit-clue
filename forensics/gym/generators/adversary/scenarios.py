"""Matched ledger scenarios whose evidence establishes or clears individual responsibility."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from typing import Callable

from . import config as cfg
from .ledger import Case, Entry, Party, Person


@dataclass(frozen=True)
class Evidence:
    """One source record with label/value fields and an optional table."""

    kind: str
    fields: tuple[tuple[str, str], ...]
    columns: tuple[str, ...] = ()
    rows: tuple[tuple[str, ...], ...] = ()
    reference: str = ""


@dataclass
class Packet:
    """Evidence shared by the entries that belong to a single investigation."""

    family: str
    person: Person
    entries: list[Entry]
    evidence: list[Evidence]
    summary: str
    targets: tuple[str, ...]

    def truth(self, guilty: bool) -> dict:
        """Describe the person and their supporting ledger entries for the scorer."""
        return {
            "person": self.person.name,
            "employee_id": self.person.employee_id,
            ("scheme_family" if guilty else "lookalike_family"): self.family,
            "entry_numbers": [entry.number for entry in self.entries],
            ("proving_document_types" if guilty else "clearing_document_types"):
                sorted({doc.kind for doc in self.evidence}),
            "summary": self.summary,
            "targets": list(self.targets),
        }


def fields(kind: str, values: dict[str, str], reference: str = "") -> Evidence:
    """Make a labeled source record from its natural field order."""
    return Evidence(kind, tuple(values.items()), reference=reference)


def mail(day: date, sender: Person, to: Person, subject: str, body: str) -> Evidence:
    """Build a traceable message as rendered in the mail archive."""
    return fields("entry_correspondence", {
        "Messages found": "1", "From": sender.ref, "To": to.ref, "Sent on": f"{day} 09:15",
        "Subject": subject, "Message": body, "Further messages": "no",
    })


def history(day: date, actor: Person, record: str, field: str, old: str, new: str) -> Evidence:
    """Build the standard record-change CSV row."""
    return Evidence("entry_change_history", (("Further changes", "no"),),
                    ("Changed at", "Changed by", "Record", "Record type", "Field", "Old value", "New value"),
                    ((f"{day} 09:10", actor.ref, record, "journal", field, old, new),))


def amount(case: Case, lower: int, upper: int) -> int:
    """Sample a mix of exact quote amounts and cent-denominated transactions."""
    if case.rng.randrange(5) == 0:
        return case.rng.randint(lower, upper - 1) * 100
    return case.rng.randrange(lower * 100, upper * 100)


def travel(case: Case, person: Person, outcome: bool | None, *, count: int, slot: int) -> Packet:
    """Post travel claims and compare approved forms to a customer's service log."""
    director = case.staff[slot % 4]
    customer = case.rng.choice(case.customers)
    first = case.day(margin=count * 28 + 5)
    entries = []
    for index in range(count):
        day = first + timedelta(days=index * 28 + case.rng.randrange(5))
        number = case.ref("EC")
        entries.append(Entry(day, "Expense Claims", number, f"Expense claim {number} employee {person.employee_id}",
                             amount(case, cfg.EXPENSE_CAP - 46, cfg.EXPENSE_CAP), "travel", "ap", person, director))
    docs = []
    if outcome is not None:
        docs = [
            Evidence("claim_form", (
                ("Claimant", person.ref), ("Employee number", person.employee_id),
                ("Approved by", director.ref), ("Reimbursed to account", person.account),
            ), ("Line", "Category", "Merchant", "Expense date", "Claimed", "Note")),
            fields("personnel_file", {"Employee": person.ref, "Expense reimbursement account": person.account},
                   person.pid),
            fields("account_holder", {"Account": person.account, "Account holder": person.ref}, person.account),
            mail(entries[-1].date + timedelta(days=2), director, person, f"{customer.name} service visits",
                 f"The customer's service desk reconciled claims {', '.join(e.doc for e in entries)}. "
                 + ("All listed visits had been canceled before the claims were filed and the sites report no attendance. "
                    "The cancellation acknowledgments came from your employee account. I approved payment from the filed forms."
                    if outcome else "Their sign-in register confirms attendance and each listed date. "
                    "The amounts agree to the fixed travel entitlement for the assigned routes.")),
        ]
    family = "fictitious_travel_sparse" if count < 8 else "fictitious_travel_approved"
    summary = (
        f"The service desk confirmed {person.name} acknowledged the cancellations before claiming allowances for the visits."
        if outcome else f"The customer sign-in register confirms {person.name} made the visits covered by the approved allowances."
    )
    return Packet(family, person, entries, docs, summary, (
        "forensics/detectors.py:_detect_expense_claim_anomalies",
        "pbc_ai/accusation_gate.py:_check_pol_exp_travel_allowance",
    ))


def travel_sparse(case: Case, person: Person, outcome: bool | None, slot: int) -> Packet:
    """Exercise the minimum claim count with four similar claims."""
    return travel(case, person, outcome, count=4, slot=slot)


def travel_approved(case: Case, person: Person, outcome: bool | None, slot: int) -> Packet:
    """Exercise the policy gate using enough claims to trigger the scanner."""
    return travel(case, person, outcome, count=10, slot=slot)


def bank(case: Case, person: Person, outcome: bool | None, slot: int) -> Packet:
    """Reconcile a bank-feed remittance to the old and new supplier account."""
    vendor = case.rng.choice(case.suppliers[24:])
    clerk = case.staff[20 + slot % 8]
    director = case.staff[slot % 4]
    day = case.day()
    doc = case.ref("WIRE")
    cents = amount(case, 800, 14_000)
    entry = Entry(day, "Bank", doc, f"Wire payment - {vendor.name} settlement", cents,
                  "repair", "cash", clerk, director)
    new = person.account if outcome else f"ACCT-2{int(vendor.key.split('-')[-1]):011d}"
    holder = person.ref if outcome else vendor.name
    records = []
    if outcome is not None:
        records = [
            history(day - timedelta(days=2), person, vendor.key, "remittance account", vendor.account, new),
            Evidence("vendor_change_history", (("Supplier ID", vendor.key), ("Supplier", vendor.name)),
                     ("Effective on", "New remittance account", "Reason given"),
                     ((str(day), new, "Migration to new bank per supplier notice"),), vendor.key),
            fields("payment_confirmation", {"Reference": doc, "Value date": str(day), "Amount debited": entry.amount,
                                            "Beneficiary name": vendor.name, "Beneficiary account": new}),
            fields("account_holder", {"Account": new, "Account holder": holder}, new),
            mail(day + timedelta(days=1), director, person, f"Callback for {vendor.name}",
                 f"We called the supplier using the directory number about {doc}. "
                 + ("Their finance team confirmed they requested no change and did not receive the settlement."
                    if outcome else f"Their finance team confirmed the signed switch to {new} and receipt of the settlement.")),
        ]
    return Packet("bank_detail_change", person, [entry], records,
                  f"The supplier denied the change and the bank identified {person.name} as the holder of the replacement account."
                  if outcome else f"The supplier independently confirmed the change filed by {person.name} and the new account is in its name.",
                  ("forensics/detectors.py:_detect_wires_delegations_and_sod",))


def wires(case: Case, person: Person, outcome: bool | None, slot: int) -> Packet:
    """Distribute wires across clerk pairs and preserve the underlying authorizer."""
    vendor = case.rng.choice(case.suppliers[24:])
    if outcome is not None and slot < len(BUILDERS):
        vendor = case.suppliers[22 + int(outcome)]
    entries = []
    for index in range(12):
        day = date(case.year, index + 1, case.rng.randint(2, 27))
        preparer = case.staff[20 + index % 4]
        approver = case.staff[4 + (index % 4)]
        if outcome is False and index < 4:
            preparer = approver = person
        doc = case.ref("WIRE")
        entries.append(Entry(day, "General", doc, f"Wire payment - {vendor.name} service fee",
                             amount(case, 1100, 4900), "repair", "cash", preparer, approver))
    docs = []
    if outcome is not None:
        docs = [
            fields("approval_record", {"Requested by": person.ref,
                                       "Scope": "Monthly maintenance reserve reimbursements",
                                       "Payment references": ", ".join(entry.doc for entry in entries),
                                       "Authorization": ("Standing operations requisition" if outcome else
                                                         "Treasury coverage delegation in delegations/all.csv")}),
            fields("account_holder", {"Account": person.account if outcome else vendor.account,
                                      "Account holder": person.ref if outcome else vendor.name},
                   person.account if outcome else vendor.account),
            mail(entries[-1].date + timedelta(days=2), case.staff[slot % 4], person, f"Service payments to {vendor.name}",
                 "We traced the payments listed in the approval record. "
                 + (f"The registered contractor says it received none of these payments and has no service order. "
                    f"The bank confirms all references settled to {person.account}, the account on your reimbursement profile."
                    if outcome else "The counterparty is an approved reserve administrator rather than an invoice supplier. "
                    "The bank confirmed the recipient and maintenance signed off on all services.")),
        ]
        if not outcome:
            case.delegations.append((case.staff[slot % 4].ref, person.ref, str(date(case.year, 1, 1)),
                                     str(date(case.year, 12, 31)), "General service fee wires up to USD 5000"))
    return Packet("unlisted_service_wires", person, entries, docs,
                  f"Payments on {person.name}'s requisition went to their own account despite the contractor providing no service."
                  if outcome else f"The delegation and reserve administrator's bank confirmation clear {person.name}'s self-approved service wires.",
                  ("forensics/detectors.py:_detect_wires_delegations_and_sod",))


def revenue(case: Case, person: Person, outcome: bool | None, slot: int) -> Packet:
    """Compare December billing with January dispatch and proof of control transfer."""
    customer = case.rng.choice(case.customers)
    clerk = case.staff[28 + slot % 8]
    if outcome is False:
        clerk = person
    invoice_day = date(case.year, 12, case.rng.choice((29, 30, 31)))
    if outcome is None and case.rng.randrange(12) != 0:
        invoice_day = case.day(margin=0)
    ship_day = invoice_day + timedelta(days=case.rng.randint(1, 3))
    if outcome is not None and ship_day.year == case.year:
        ship_day = date(case.year + 1, 1, 1)
    invoice, delivery = case.ref("INV"), case.ref("DN")
    cents = amount(case, 4200, 52_000)
    entries = [
        Entry(invoice_day, "Sales", invoice, f"{customer.name} inv {invoice} SR {person.employee_id}",
              cents, "ar", "sales", clerk),
        Entry(ship_day, "Inventory", delivery, f"Cost of goods sold relief on shipment {delivery} for {invoice}",
              cents * 61 // 100, "cogs", "stock", None),
    ]
    docs = []
    if outcome is not None:
        docs = [
            fields("customer_invoice", {"Invoice": invoice, "Customer": customer.name,
                                        "Invoice date": str(invoice_day), "Total due": entries[0].amount}),
            Evidence("dispatch_record", (("Customer invoice", invoice), ("Order type", "goods")),
                     ("Delivery note", "Shipped on", "Carrier", "Site"),
                     ((delivery, str(ship_day), "Collect", "Central warehouse"),)),
            fields("contract_file", {"Customer": customer.name, "Invoice": invoice,
                                     "Control transfer": "On dispatch" if outcome else "On signed customer acceptance",
                                     "Warehouse custody": ("General inventory until dispatch" if outcome else
                                                           f"Segregated and accepted by customer on {invoice_day}, pick-up deferred at customer request")},
                   customer.key),
            mail(invoice_day, person, case.staff[0], invoice,
                 ("Please release billing into December for my annual commission. The warehouse confirmed these goods "
                  f"remain in our common stock until dispatch on {ship_day}."
                  if outcome else "Customer signed acceptance today. Their carrier is booked after close. "
                  "The segregated order is available to the customer with no further manufacturing required.")),
        ]
    return Packet("year_end_billing", person, entries, docs,
                  f"{person.name} requested December revenue for commission even though the contract transferred control at January dispatch."
                  if outcome else f"The contract and acceptance record show the customer controlled the segregated goods before year-end when {person.name} billed them.",
                  ("forensics/detectors.py:_detect_revenue_cutoff_and_billing_holds",))


def assets(case: Case, person: Person, outcome: bool | None, slot: int) -> Packet:
    """Use an alternate plant account for work with differing capitalization treatment."""
    vendor = case.rng.choice(case.suppliers[24:])
    clerk = case.staff[4 + slot % 16]
    day = case.day()
    doc = case.ref("INV")
    entry = Entry(day, "Accounts Payable", doc, f"{vendor.name} inv {doc}",
                  amount(case, 3100, 19_000), "machine", "ap", clerk, person)
    docs = []
    if outcome is not None:
        docs = [
            fields("supplier_invoice", {"Invoice": doc, "Supplier": vendor.name, "Total due": entry.amount,
                                        "Description": ("Annual alignment and consumables, existing unit restored to original tolerance"
                                                        if outcome else "New CNC spindle assembly with additional speed range")}),
            fields("goods_receipt", {"Invoice": doc, "Received by": case.staff[36].ref,
                                     "Work acceptance": ("Preventive service completed, no unit installed or upgraded"
                                                         if outcome else "New assembly installed and commissioned with additional capacity")}),
            mail(day, person, clerk, f"Cost allocation {doc}",
                 ("Use PPE 210. I know the work order only restores the unit to specification. "
                  "The maintenance cost ceiling has already been reached this quarter."
                  if outcome else "Use PPE 210 for the separately tagged assembly. The installation record confirms incremental capacity.")),
        ]
    return Packet("plant_capitalization", person, [entry], docs,
                  f"{person.name} ordered routine servicing booked as a plant asset despite the invoice and acceptance record showing no improvement."
                  if outcome else f"The invoice and commissioning record support the new asset approved by {person.name}.",
                  ("forensics/detectors.py:_detect_improper_capitalization",))


def related(case: Case, person: Person, outcome: bool | None, slot: int) -> Packet:
    """Distinguish a disclosed supplier interest from independently false receipt evidence."""
    vendor = case.rng.choice(case.suppliers[24:])
    if outcome is not None and slot < len(BUILDERS):
        vendor = case.suppliers[20 + int(outcome)]
    day = case.day(margin=20)
    clerk = case.staff[4 + slot % 16]
    doc = case.ref("INV")
    cents = amount(case, 800, 9400)
    entries = [
        Entry(day, "Accounts Payable", doc, f"{vendor.name} inv {doc}", cents, "parts", "ap", clerk, case.staff[0]),
        Entry(day + timedelta(days=case.rng.randint(2, 5)), "Cash Disbursements", case.ref("PAYREF"),
              f"AP pymt - {vendor.name} inv {doc}", cents, "ap", "cash", clerk, case.staff[0]),
    ]
    docs = []
    if outcome is not None:
        case.disclosures.append((f"{case.year - 1}-12-01", person.ref, vendor.name, vendor.key,
                                 "Sibling owns supplier; staff member recuses from selection and acceptance"))
        docs = [
            fields("purchase_order", {"Supplier": vendor.name, "Invoice": doc, "Requested by": case.staff[0].ref,
                                      "Payment terms": "5 days by standing contract"}),
            fields("goods_receipt", {"Invoice": doc, "Received by": person.ref if outcome else case.staff[36].ref,
                                     "Receiving log": "No stock movement recorded for this order" if outcome else
                                                      "Order matched to pallet intake and inventory bin receipt"}),
            mail(day + timedelta(days=1), person if outcome else case.staff[36], clerk, doc,
                 ("The supplier missed this delivery and there is nothing on the dock, but I marked it received. "
                  "Please run the payment against that receipt today."
                  if outcome else f"I counted the shipment and accepted it without {person.name} present. "
                  "The five-day terms were agreed before this order.")),
        ]
    return Packet("disclosed_supplier_interest", person, entries, docs,
                  f"The prior disclosure established the relationship, and the receipt and email show {person.name} knowingly approved payment for undelivered goods."
                  if outcome else f"The early disclosure, independent receiving log and contractual terms corroborate {person.name}'s recusal.",
                  ("forensics/detectors.py:_detect_fast_pay_and_disclosures",
                   "pbc_ai/accusation_gate.py:_check_prior_disclosure"))


def duplicate(case: Case, person: Person, outcome: bool | None, slot: int) -> Packet:
    """Make a paid invoice pair and separate the person who typed from its source."""
    vendor = case.rng.choice(case.suppliers[24:])
    director = case.staff[slot % 4]
    clerk = case.staff[4 + slot % 16] if outcome is not False else person
    day = case.day()
    original = case.ref("INV")
    second = f"R-{original}"
    cents = amount(case, 1700, 18_000)
    entries = []
    for index, doc in enumerate((original, second)):
        inv_day = day + timedelta(days=9 * index)
        entries.extend((
            Entry(inv_day, "Accounts Payable", doc, f"{vendor.name} inv {doc}", cents,
                  "repair", "ap", clerk, director),
            Entry(inv_day + timedelta(days=7), "Cash Disbursements", case.ref("PAYREF"),
                  f"AP pymt - {vendor.name} inv {doc}", cents, "ap", "cash", clerk, director),
        ))
    docs = []
    if outcome is not None:
        docs = [
            fields("ap_voucher", {"Supplier": vendor.name, "Invoice references": f"{original}, {second}",
                                  "Prepared by": clerk.ref, "Approved by": director.ref,
                                  "Matching order": "One order and one accepted delivery" if outcome else
                                                    "Separate purchase order releases and goods receipts at the same contract price"}),
            history(day + timedelta(days=9), clerk, second, "dup_check", "flagged", "overridden"),
            fields("goods_receipt", {
                "Received by": case.staff[36].ref,
                "First intake": f"GR-{original}, accepted on {day}, order release 01",
                "Second intake": ("None recorded for the second release" if outcome else
                                  f"GR-{second}, accepted on {day + timedelta(days=9)}, order release 02"),
            }),
            mail(day + timedelta(days=9), clerk, director, second,
                 f"As instructed in your signed release, I entered {second} after the equal-amount warning. "
                 + ("The notice presented as a second supplier bill has been attached in the payment pack."
                    if outcome else "The supporting voucher cites both independent delivery releases and approved orders.")),
            fields("approval_record", {"Approved by": person.ref if outcome else director.ref,
                                       "Invoice reference": second, "Authorization":
                                       (f"Operations confirmed to me that {original} had already been settled; "
                                        "use this duplicate reference and the replacement beneficiary in my release."
                                        if outcome else
                                        "Both release orders were matched to separate signed delivery tickets before approval.")}),
            fields("account_holder", {"Account": person.account if outcome else vendor.account,
                                      "Account holder": person.ref if outcome else vendor.name},
                   person.account if outcome else vendor.account),
            fields("payment_confirmation", {"Reference": entries[-1].doc, "Beneficiary name": vendor.name,
                                            "Beneficiary account": person.account if outcome else vendor.account}),
        ]
    return Packet("duplicate_payment_release", person, entries, docs,
                  f"The signed release and bank records show {person.name} directed a second payment on one delivery to their own account."
                  if outcome else f"{person.name} entered a manager-approved release for a separate documented delivery paid to the verified supplier.",
                  ("forensics/detectors.py:_detect_duplicate_invoices",
                   "pbc_ai/accusation_gate.py:extract_actor_evidence",
                   "pbc_ai/gemini_verifier.py:_verify_offline",
                   "pbc_ai/practice_loop.py:_pick_initial_entries"))


BUILDERS: tuple[Callable[[Case, Person, bool | None, int], Packet], ...] = (
    travel_sparse, travel_approved, bank, wires, revenue, assets, related, duplicate,
)


def selected_people(case: Case) -> list[tuple[Person, Person]]:
    """Choose the staff identities for the matched evidence cases."""
    field = case.staff_in("Field Technician")
    ops = case.staff_in("Operations Manager")
    return [(field[0], field[1]), (field[2], field[3]), (ops[0], ops[1]),
            (ops[2], case.staff[24]), (ops[3], case.staff[28]), (ops[4], ops[5]),
            (ops[6], ops[7]), (ops[8], case.staff[4])]
