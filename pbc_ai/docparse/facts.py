"""Provenance-preserving forensic fact extraction from parsed Cortea PBC documents.

Overview:
    Transforms a bundle of `ParsedDocument` objects (or raw document dicts) into
    a flat, auditable list of `Fact` records. Every `Fact` carries its exact
    `document_id`, `filename`, `doc_type`, and verbatim `source_span` quote so
    downstream signal detectors and accusation gates never guess or hallucinate.

Use Cases:
    - Extracting normalized transactional actions (`requested`, `approved`,
      `prepared`, `received`, `claimed`, `changed_field`, `correspondence_sent`,
      `control_override`, `payment_routed`, `account_held_by`,
      `company_ownership`, `company_officer`, `contract_clause`,
      `policy_clause`, `employment_record`, `receipt_recorded`,
      `shipment_recorded`) for a single ledger entry's PBC bundle.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import asdict, dataclass, field
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

from .registry import parse_bundle
from .types import (
    AccountHolder,
    ApVoucher,
    ApprovalRecord,
    AssetRecord,
    BankStatement,
    BonusPlanStatement,
    ClaimForm,
    ContractFile,
    CreditNote,
    CustomerInvoice,
    CustomerMaster,
    DispatchRecord,
    EntryChangeHistory,
    EntryCorrespondence,
    ExpenseClaimsList,
    ExpenseReceipt,
    GoodsReceipt,
    IncentiveStatement,
    JournalVoucher,
    ParsedDocument,
    PayeeSetup,
    PaymentConfirmation,
    PaymentInstruction,
    PersonRef,
    PersonnelFile,
    PurchaseOrder,
    RegistryExtract,
    SalesOrder,
    StockCountSheet,
    SupplierInvoice,
    VendorChangeHistory,
    VendorMaster,
    WireInstruction,
)

_INSTRUCTION_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "bank_change_instruction",
        re.compile(r"\b(changed\s+bank|new\s+bank|bank\s+notice|remittance\s+account|use\s+it\s+for)\b", re.IGNORECASE),
    ),
    (
        "duplicate_or_reissue_instruction",
        re.compile(
            r"\b(reissued?\s+(?:an\s+)?invoice|new\s+number|same\s+(?:order|po)|override\s+duplicate|duplicate\s+check|both\s+stages|process\s+(?:it|the\s+invoices?)\s+against)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "hold_release_instruction",
        re.compile(r"\b(release\s+(?:the\s+)?hold|override\s+(?:the\s+)?(?:billing\s+)?hold|bill\s+in\s+advance)\b", re.IGNORECASE),
    ),
    (
        "priority_payment_instruction",
        re.compile(r"\b(please\s+prioriti[sz]e|urgent\s+payment|pay\s+today)\b", re.IGNORECASE),
    ),
)

_POLICY_ALLOWANCE_RE = re.compile(
    r"(daily\s+travel\s+allowance|allowance\s+per\s+travel\s+policy|no\s+receipt\s+required|per\s+diem)",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class Fact:
    """Single provenance-backed forensic fact extracted from a parsed PBC document."""

    kind: str
    document_id: str
    filename: str
    doc_type: str
    source_span: str
    subject_person: PersonRef | None = None
    target_person: PersonRef | None = None
    entity: str | None = None
    entity_id: str | None = None
    account: str | None = None
    field_name: str | None = None
    old_value: str | None = None
    new_value: str | None = None
    amount: Decimal | None = None
    event_date: date | None = None
    timestamp: str | None = None
    quote: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        """Serialize Fact into a JSON-friendly dictionary."""
        d = asdict(self)
        if self.amount is not None:
            d["amount"] = str(self.amount)
        if self.event_date is not None:
            d["event_date"] = self.event_date.isoformat()
        return d


def _classify_correspondence(subject: str, body: str) -> list[str]:
    """Identify directive/instruction categories present in an email's subject and body."""
    blob = f"{subject}\n{body}"
    tags: list[str] = []
    for tag, pat in _INSTRUCTION_PATTERNS:
        if pat.search(blob):
            tags.append(tag)
    return tags


def _first_matching_sentence(text: str, patterns: Sequence[re.Pattern[str]]) -> str:
    """Return the first sentence matching any instruction pattern, or the full text trimmed."""
    sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+", text.strip()) if s.strip()]
    for sent in sentences:
        if any(p.search(sent) for p in patterns):
            return sent
    return text.strip()


def _extract_from_doc(pdoc: ParsedDocument) -> list[Fact]:
    """Extract all structured `Fact` items from a single `ParsedDocument`."""
    rec = pdoc.record
    if rec is None:
        return []

    doc_id = pdoc.document_id
    fn = pdoc.filename
    dt = pdoc.doc_type
    facts: list[Fact] = []

    def _add(kind: str, source_span: str, **kwargs: Any) -> None:
        facts.append(
            Fact(
                kind=kind,
                document_id=doc_id,
                filename=fn,
                doc_type=dt,
                source_span=source_span,
                **kwargs,
            )
        )

    # 1. entry_change_history
    if isinstance(rec, EntryChangeHistory):
        if rec.supplier_onboarded_by:
            span = f"Supplier onboarded by: {rec.supplier_onboarded_by.raw}"
            if rec.supplier_onboarded_on:
                span += f" on {rec.supplier_onboarded_on.isoformat()}"
            _add(
                "onboarded_supplier",
                span,
                subject_person=rec.supplier_onboarded_by,
                event_date=rec.supplier_onboarded_on,
                metadata={"records": list(rec.records), "journal_entry": rec.journal_entry},
            )
        for ev in rec.changes:
            span = (
                f"{ev.changed_at_raw} | {ev.changed_by.raw if ev.changed_by else '-'} | "
                f"{ev.record or '-'} ({ev.record_type or '-'}) | {ev.field_name or '-'}: "
                f"{ev.old_value or '-'} -> {ev.new_value or '-'}"
            )
            ev_date = ev.changed_at.date() if ev.changed_at else None
            acct = ev.new_value if (ev.new_value and ev.new_value.upper().startswith("ACCT-")) else None
            _add(
                "changed_field",
                span,
                subject_person=ev.changed_by,
                entity_id=ev.record,
                account=acct,
                field_name=ev.field_name,
                old_value=ev.old_value,
                new_value=ev.new_value,
                event_date=ev_date,
                timestamp=ev.changed_at_raw or None,
                metadata={"record_type": ev.record_type, "journal_entry": rec.journal_entry},
            )
            # Also record explicit control_override fact when dup_check / release_hold / approval changed
            fld_low = (ev.field_name or "").lower()
            new_low = (ev.new_value or "").lower()
            if fld_low in {"dup_check", "release_hold"} and ("overrid" in new_low or "releas" in new_low):
                _add(
                    "control_override",
                    span,
                    subject_person=ev.changed_by,
                    entity_id=ev.record,
                    field_name=ev.field_name,
                    old_value=ev.old_value,
                    new_value=ev.new_value,
                    event_date=ev_date,
                    timestamp=ev.changed_at_raw or None,
                    metadata={"override_type": fld_low, "record_type": ev.record_type},
                )
        for act in rec.hr_actions:
            span = (
                f"HR action: {act.action} | Effective: {act.effective_on} | "
                f"Approved by: {act.approved_by.raw if act.approved_by else '-'}"
            )
            if act.approved_by:
                _add(
                    "approved",
                    span,
                    subject_person=act.approved_by,
                    field_name="hr_action",
                    new_value=act.action,
                    amount=act.amount,
                    event_date=act.effective_on,
                    metadata={"reference": act.reference},
                )

    # 2. entry_correspondence
    elif isinstance(rec, EntryCorrespondence):
        for msg in rec.messages:
            tags = _classify_correspondence(msg.subject, msg.body)
            is_instruction = bool(tags)
            quote = (
                _first_matching_sentence(msg.body, [p for _, p in _INSTRUCTION_PATTERNS])
                if is_instruction
                else msg.body.strip()
            )
            recip_str = ", ".join(r.raw for r in msg.recipients) if msg.recipients else "-"
            span = (
                f"From {msg.sender.raw if msg.sender else '-'} to {recip_str} "
                f"({msg.sent_at_raw}) | Subject: {msg.subject} | \"{msg.body.strip()}\""
            )
            ev_date = msg.sent_at.date() if msg.sent_at else None
            targets = msg.recipients or (None,)
            for tgt in targets:
                _add(
                    "correspondence_sent",
                    span,
                    subject_person=msg.sender,
                    target_person=tgt,
                    event_date=ev_date,
                    timestamp=msg.sent_at_raw or None,
                    quote=quote,
                    metadata={
                        "subject": msg.subject,
                        "body": msg.body.strip(),
                        "instruction_tags": tags,
                        "is_instruction": is_instruction,
                        "journal_entry": rec.journal_entry,
                    },
                )

    # 3. account_holder
    elif isinstance(rec, AccountHolder):
        if rec.account and rec.holder_name:
            span = f"Account {rec.account} held by {rec.holder_name}" + (f" ({rec.bank})" if rec.bank else "")
            _add(
                "account_held_by",
                span,
                subject_person=rec.holder_person,
                entity=rec.holder_name,
                account=rec.account,
                metadata={
                    "holder_address": rec.holder_address,
                    "bank": rec.bank,
                    "is_individual": rec.holder_person is not None,
                },
            )

    # 4. payee_setup
    elif isinstance(rec, PayeeSetup):
        if rec.account and rec.payee_name:
            span = (
                f"Payee setup {rec.account}: {rec.payee_name} "
                f"(set up from {rec.set_up_from or '-'}, first paid {rec.first_paid_on or '-'})"
            )
            _add(
                "account_held_by",
                span,
                entity=rec.payee_name,
                account=rec.account,
                event_date=rec.first_paid_on,
                metadata={
                    "source": "payee_setup",
                    "set_up_from": rec.set_up_from,
                    "first_payment": rec.first_payment,
                    "address": rec.address,
                },
            )
        if rec.entered_by:
            span = f"Account {rec.account or '-'} entered on payment by {rec.entered_by.raw}"
            _add(
                "control_override",
                span,
                subject_person=rec.entered_by,
                entity=rec.payee_name,
                account=rec.account,
                event_date=rec.first_paid_on,
                metadata={"override_type": "manual_payee_account_entry", "first_payment": rec.first_payment},
            )

    # 5. registry_extract
    elif isinstance(rec, RegistryExtract):
        for own in rec.owners:
            span = (
                f"Registry {rec.registration_number or '-'} ({rec.entity or '-'}): "
                f"Owner {own.name.raw} holds {own.holding or '-'}"
                + (f" since {own.since.isoformat()}" if own.since else "")
            )
            _add(
                "company_ownership",
                span,
                subject_person=own.name,
                entity=rec.entity,
                entity_id=rec.registration_number,
                event_date=own.since,
                metadata={
                    "holding": own.holding,
                    "holding_percent": str(own.holding_percent) if own.holding_percent is not None else None,
                    "status": rec.status,
                    "incorporated_on": rec.incorporated_on.isoformat() if rec.incorporated_on else None,
                },
            )
        for off in rec.officers:
            span = (
                f"Registry {rec.registration_number or '-'} ({rec.entity or '-'}): "
                f"Officer {off.name.raw} role={off.role or '-'}"
                + (f" appointed {off.appointed_on.isoformat()}" if off.appointed_on else "")
            )
            _add(
                "company_officer",
                span,
                subject_person=off.name,
                entity=rec.entity,
                entity_id=rec.registration_number,
                event_date=off.appointed_on,
                metadata={"role": off.role, "status": rec.status},
            )

    # 6. purchase_order
    elif isinstance(rec, PurchaseOrder):
        if rec.requested_by:
            span = (
                f"Purchase order {rec.po_number or '-'} ({rec.supplier_name or '-'}, "
                f"total {rec.order_total}): Requested by {rec.requested_by.raw}"
            )
            _add(
                "requested",
                span,
                subject_person=rec.requested_by,
                entity=rec.supplier_name,
                entity_id=rec.supplier_id,
                amount=rec.order_total,
                event_date=rec.order_date,
                metadata={
                    "po_number": rec.po_number,
                    "category": rec.category,
                    "payment_terms": rec.payment_terms,
                },
            )

    # 7. goods_receipt
    elif isinstance(rec, GoodsReceipt):
        if rec.accepted_by:
            span = (
                f"Goods receipt for {rec.purchase_order or '-'} ({rec.supplier_name or '-'}): "
                f"Accepted by {rec.accepted_by.raw} on {rec.accepted_on or '-'}"
            )
            _add(
                "received",
                span,
                subject_person=rec.accepted_by,
                entity=rec.supplier_name,
                event_date=rec.accepted_on,
                metadata={"purchase_order": rec.purchase_order, "category": rec.category},
            )
        for slog in rec.stores_logs:
            if slog.logged_by:
                span = f"Stores log {slog.entry_id or '-'} for {rec.purchase_order or '-'}: Logged by {slog.logged_by.raw}"
                _add(
                    "received",
                    span,
                    subject_person=slog.logged_by,
                    entity=rec.supplier_name,
                    event_date=rec.accepted_on,
                    metadata={"stores_log_entry": slog.entry_id, "site": slog.site},
                )

    # 8. ap_voucher
    elif isinstance(rec, ApVoucher):
        if rec.duplicate_check_overridden_by:
            span = (
                f"AP voucher {rec.journal_entry or '-'} (invoice {rec.supplier_invoice or '-'}, "
                f"PO {rec.purchase_order or '-'}): Duplicate check result={rec.duplicate_check_result or '-'}, "
                f"overridden by {rec.duplicate_check_overridden_by.raw}"
            )
            _add(
                "control_override",
                span,
                subject_person=rec.duplicate_check_overridden_by,
                entity=rec.supplier_name,
                entity_id=rec.supplier_id,
                amount=rec.invoice_amount,
                event_date=rec.invoice_date,
                metadata={
                    "override_type": "duplicate_check",
                    "duplicate_check_result": rec.duplicate_check_result,
                    "supplier_invoice": rec.supplier_invoice,
                    "purchase_order": rec.purchase_order,
                },
            )

    # 9. payment_instruction
    elif isinstance(rec, PaymentInstruction):
        if rec.beneficiary_account:
            span = (
                f"Payment instruction {rec.payment_reference or '-'} ({rec.journal_entry or '-'}): "
                f"{rec.amount} to {rec.beneficiary_account} for {rec.supplier_name or '-'}"
            )
            _add(
                "payment_routed",
                span,
                entity=rec.supplier_name,
                entity_id=rec.supplier_id,
                account=rec.beneficiary_account,
                amount=rec.amount,
                event_date=rec.payment_date,
                metadata={
                    "payment_reference": rec.payment_reference,
                    "supplier_invoice": rec.supplier_invoice,
                    "purchase_order": rec.purchase_order,
                    "journal_entry": rec.journal_entry,
                },
            )
        if rec.account_keyed_manually_by:
            span = (
                f"Payment instruction {rec.payment_reference or '-'}: "
                f"Beneficiary account {rec.beneficiary_account or '-'} keyed manually by "
                f"{rec.account_keyed_manually_by.raw}"
            )
            _add(
                "control_override",
                span,
                subject_person=rec.account_keyed_manually_by,
                entity=rec.supplier_name,
                entity_id=rec.supplier_id,
                account=rec.beneficiary_account,
                amount=rec.amount,
                event_date=rec.payment_date,
                metadata={"override_type": "manual_beneficiary_account"},
            )

    # 10. payment_confirmation
    elif isinstance(rec, PaymentConfirmation):
        if rec.beneficiary_account:
            span = (
                f"Bank payment confirmation {rec.reference or '-'}: "
                f"{rec.currency or ''} {rec.amount_debited} debited from {rec.debited_account or '-'} "
                f"to {rec.beneficiary_name or '-'} ({rec.beneficiary_account})"
            ).strip()
            _add(
                "payment_routed",
                span,
                entity=rec.beneficiary_name,
                account=rec.beneficiary_account,
                amount=rec.amount_debited,
                event_date=rec.value_date,
                metadata={
                    "reference": rec.reference,
                    "debited_account": rec.debited_account,
                    "beneficiary_bank": rec.beneficiary_bank,
                },
            )

    # 11. wire_instruction
    elif isinstance(rec, WireInstruction):
        if rec.prepared_by:
            span = (
                f"Wire {rec.wire_reference or '-'} ({rec.journal_entry or '-'}): "
                f"Prepared by {rec.prepared_by.raw} for {rec.amount} to {rec.beneficiary_name or '-'}"
            )
            _add(
                "prepared",
                span,
                subject_person=rec.prepared_by,
                entity=rec.beneficiary_name,
                account=rec.beneficiary_account,
                amount=rec.amount,
                event_date=rec.value_date,
                metadata={"wire_reference": rec.wire_reference, "purpose": rec.purpose},
            )
        if rec.approved_by:
            span = (
                f"Wire {rec.wire_reference or '-'} ({rec.journal_entry or '-'}): "
                f"Approved by {rec.approved_by.raw} for {rec.amount} to {rec.beneficiary_name or '-'}"
            )
            _add(
                "approved",
                span,
                subject_person=rec.approved_by,
                entity=rec.beneficiary_name,
                account=rec.beneficiary_account,
                amount=rec.amount,
                event_date=rec.value_date,
                metadata={"wire_reference": rec.wire_reference, "purpose": rec.purpose},
            )
        if rec.beneficiary_account:
            span = (
                f"Wire {rec.wire_reference or '-'}: {rec.currency or ''} {rec.amount} "
                f"to {rec.beneficiary_name or '-'} ({rec.beneficiary_account})"
            ).strip()
            _add(
                "payment_routed",
                span,
                entity=rec.beneficiary_name,
                account=rec.beneficiary_account,
                amount=rec.amount,
                event_date=rec.value_date,
                metadata={
                    "wire_reference": rec.wire_reference,
                    "debit_account": rec.debit_account,
                    "purpose": rec.purpose,
                },
            )

    # 12. journal_voucher
    elif isinstance(rec, JournalVoucher):
        amt = rec.total_debit if rec.total_debit is not None else rec.total_credit
        if rec.prepared_by:
            span = f"Journal voucher {rec.voucher or '-'} ({rec.journal_entry or '-'}): Prepared by {rec.prepared_by.raw}"
            _add(
                "prepared",
                span,
                subject_person=rec.prepared_by,
                amount=amt,
                event_date=rec.posting_date,
                metadata={
                    "voucher": rec.voucher,
                    "journal_type": rec.journal_type,
                    "purpose": rec.purpose,
                    "approval_route": rec.approval_route,
                },
            )
        if rec.approved_by:
            span = (
                f"Journal voucher {rec.voucher or '-'} ({rec.journal_entry or '-'}): "
                f"Approved by {rec.approved_by.raw} (route={rec.approval_route or '-'})"
            )
            _add(
                "approved",
                span,
                subject_person=rec.approved_by,
                amount=amt,
                event_date=rec.posting_date,
                metadata={
                    "voucher": rec.voucher,
                    "approval_route": rec.approval_route,
                    "prepared_by": rec.prepared_by.raw if rec.prepared_by else None,
                    "self_approved": bool(rec.prepared_by and rec.prepared_by.matches(rec.approved_by)),
                },
            )
        if rec.approval_route and rec.approval_route.lower() == "override":
            actor = rec.approval_recorded_by or rec.approved_by
            span = (
                f"Journal voucher {rec.voucher or '-'} ({rec.journal_entry or '-'}): "
                f"Approval route=override recorded by {actor.raw if actor else '-'}"
            )
            _add(
                "control_override",
                span,
                subject_person=actor,
                amount=amt,
                event_date=rec.posting_date,
                metadata={"override_type": "journal_approval_override", "voucher": rec.voucher},
            )

    # 13. approval_record
    elif isinstance(rec, ApprovalRecord):
        if rec.approved_by:
            span = (
                f"Approval record {rec.journal_entry or '-'}: Approved by {rec.approved_by.raw} "
                f"on {rec.decided_on or '-'} (items: {', '.join(rec.items_shown)})"
            )
            _add(
                "approved",
                span,
                subject_person=rec.approved_by,
                event_date=rec.decided_on,
                metadata={"journal_entry": rec.journal_entry, "items_shown": list(rec.items_shown)},
            )

    # 14. bank_statement
    elif isinstance(rec, BankStatement):
        for ln in rec.lines:
            amt = ln.paid_out if ln.paid_out is not None else ln.paid_in
            direction = "paid_out" if ln.paid_out is not None else "paid_in"
            span = (
                f"Bank statement {rec.account or '-'}: {ln.tx_date or '-'} | {ln.journal_entry or '-'} | "
                f"{direction}={amt} | counterparty={ln.counterparty or '-'} ({ln.account or '-'}) | {ln.description or '-'}"
            )
            _add(
                "payment_routed",
                span,
                entity=ln.counterparty,
                account=ln.account,
                amount=amt,
                event_date=ln.tx_date,
                metadata={
                    "direction": direction,
                    "journal_entry": ln.journal_entry,
                    "description": ln.description,
                    "statement_account": rec.account,
                },
            )

    # 15. vendor_master
    elif isinstance(rec, VendorMaster):
        if rec.remittance_account:
            span = (
                f"Supplier master {rec.supplier_id or '-'} ({rec.name or '-'}): "
                f"Remittance account={rec.remittance_account}, terms={rec.terms_days} days"
            )
            _add(
                "account_held_by",
                span,
                entity=rec.name,
                entity_id=rec.supplier_id,
                account=rec.remittance_account,
                event_date=rec.onboarded_on,
                metadata={
                    "source": "vendor_master",
                    "terms_days": rec.terms_days,
                    "registry_no": rec.registry_no,
                    "category": rec.category,
                },
            )

    # 16. vendor_change_history
    elif isinstance(rec, VendorChangeHistory):
        for ch in rec.changes:
            span = (
                f"Supplier bank change notice {rec.supplier_id or '-'} ({rec.supplier_name or '-'}): "
                f"Effective {ch.effective_on or '-'} -> {ch.new_remittance_account or '-'} "
                f"(reason: {ch.reason_given or '-'})"
            )
            _add(
                "changed_field",
                span,
                entity=rec.supplier_name,
                entity_id=rec.supplier_id,
                account=ch.new_remittance_account,
                field_name="remittance_account",
                new_value=ch.new_remittance_account,
                event_date=ch.effective_on,
                quote=ch.reason_given or "",
                metadata={"source": "vendor_change_history"},
            )

    # 17. customer_master
    elif isinstance(rec, CustomerMaster):
        if rec.bank_account:
            span = f"Customer master {rec.customer_id or '-'} ({rec.name or '-'}): Bank account={rec.bank_account}"
            _add(
                "account_held_by",
                span,
                entity=rec.name,
                entity_id=rec.customer_id,
                account=rec.bank_account,
                metadata={"source": "customer_master", "terms_days": rec.terms_days, "registry_no": rec.registry_no},
            )
        if rec.account_rep:
            span = f"Customer master {rec.customer_id or '-'} ({rec.name or '-'}): Account rep={rec.account_rep.raw}"
            _add(
                "sales_rep",
                span,
                subject_person=rec.account_rep,
                entity=rec.name,
                entity_id=rec.customer_id,
            )

    # 18. claim_form
    elif isinstance(rec, ClaimForm):
        if rec.claimant:
            span = (
                f"Claim {rec.claim_id or '-'}: Claimant {rec.claimant.raw}, "
                f"submitted {rec.submitted_on or '-'}, total {rec.total_claimed}, "
                f"reimbursed to {rec.reimbursed_to_account or '-'}"
            )
            _add(
                "claimed",
                span,
                subject_person=rec.claimant,
                account=rec.reimbursed_to_account,
                amount=rec.total_claimed,
                event_date=rec.submitted_on,
                metadata={
                    "claim_id": rec.claim_id,
                    "reimbursed_on": rec.reimbursed_on.isoformat() if rec.reimbursed_on else None,
                    "department": rec.department,
                    "line_count": len(rec.lines),
                },
            )
        if rec.approved_by:
            span = f"Claim {rec.claim_id or '-'}: Approved by {rec.approved_by.raw} (total {rec.total_claimed})"
            _add(
                "approved",
                span,
                subject_person=rec.approved_by,
                target_person=rec.claimant,
                amount=rec.total_claimed,
                event_date=rec.submitted_on,
                metadata={
                    "claim_id": rec.claim_id,
                    "self_approved": bool(rec.claimant and rec.claimant.matches(rec.approved_by)),
                },
            )
        if rec.reimbursed_to_account:
            span = (
                f"Claim {rec.claim_id or '-'} reimbursed {rec.total_claimed} to {rec.reimbursed_to_account} "
                f"on {rec.reimbursed_on or '-'}"
            )
            _add(
                "payment_routed",
                span,
                subject_person=rec.claimant,
                account=rec.reimbursed_to_account,
                amount=rec.total_claimed,
                event_date=rec.reimbursed_on or rec.submitted_on,
                metadata={"claim_id": rec.claim_id, "source": "claim_form"},
            )
        for ln in rec.lines:
            line_blob = f"{ln.category or ''} | {ln.merchant or ''} | {ln.note or ''}"
            span = (
                f"Claim {rec.claim_id or '-'} line {ln.line_no}: {ln.category or '-'} / {ln.merchant or '-'} "
                f"on {ln.expense_date or '-'} claimed {ln.claimed} (note: {ln.note or '-'})"
            )
            _add(
                "claim_line",
                span,
                subject_person=rec.claimant,
                entity=ln.merchant,
                amount=ln.claimed,
                event_date=ln.expense_date,
                quote=ln.note or "",
                metadata={
                    "claim_id": rec.claim_id,
                    "line_no": ln.line_no,
                    "category": ln.category,
                    "is_policy_allowance": bool(_POLICY_ALLOWANCE_RE.search(line_blob)),
                },
            )
            if _POLICY_ALLOWANCE_RE.search(line_blob):
                _add(
                    "policy_clause",
                    span,
                    subject_person=rec.claimant,
                    quote=ln.note or ln.merchant or "",
                    metadata={"policy_code": "POL-EXP", "clause": "daily_travel_allowance_no_receipt"},
                )

    # 19. expense_claims_list
    elif isinstance(rec, ExpenseClaimsList):
        if rec.employee and rec.claims:
            approvers = sorted({c.approved_by.name for c in rec.claims if c.approved_by})
            span = (
                f"Expense claims list for {rec.employee.raw}: {len(rec.claims)} claims shown "
                f"(approvers: {', '.join(approvers) or '-'})"
            )
            _add(
                "claimed",
                span,
                subject_person=rec.employee,
                metadata={"claim_count": len(rec.claims), "approvers": approvers, "source": "expense_claims_list"},
            )

    # 20. expense_receipt
    elif isinstance(rec, ExpenseReceipt):
        span = (
            f"Expense receipt {rec.receipt_no or '-'} from {rec.merchant_name or '-'} "
            f"on {rec.receipt_date or '-'}: total {rec.currency or ''} {rec.total}"
        ).strip()
        _add(
            "receipt_recorded",
            span,
            entity=rec.merchant_name,
            amount=rec.total,
            event_date=rec.receipt_date,
            metadata={"receipt_no": rec.receipt_no, "paid_by": rec.paid_by, "tax": str(rec.tax) if rec.tax else None},
        )

    # 21. personnel_file
    elif isinstance(rec, PersonnelFile):
        if rec.employee:
            span = (
                f"Personnel file {rec.employee.raw} ({rec.title or '-'}, {rec.department or '-'}): "
                f"hire={rec.hire_date or '-'}, leave={rec.leave_date or 'None recorded'}, "
                f"approval_limit={rec.approval_limit}, payroll_acct={rec.payroll_account or '-'}, "
                f"expense_acct={rec.expense_reimbursement_account or '-'}"
            )
            _add(
                "employment_record",
                span,
                subject_person=rec.employee,
                target_person=rec.manager,
                account=rec.payroll_account,
                amount=rec.approval_limit,
                event_date=rec.leave_date or rec.hire_date,
                metadata={
                    "title": rec.title,
                    "department": rec.department,
                    "role": rec.role,
                    "hire_date": rec.hire_date.isoformat() if rec.hire_date else None,
                    "leave_date": rec.leave_date.isoformat() if rec.leave_date else None,
                    "approval_limit": str(rec.approval_limit) if rec.approval_limit is not None else None,
                    "home_address": rec.home_address,
                    "payroll_account": rec.payroll_account,
                    "expense_reimbursement_account": rec.expense_reimbursement_account,
                },
            )
            if rec.payroll_account:
                _add(
                    "account_held_by",
                    f"Personnel file {rec.employee.raw}: Payroll account={rec.payroll_account}",
                    subject_person=rec.employee,
                    account=rec.payroll_account,
                    metadata={"source": "personnel_file_payroll"},
                )
            if rec.expense_reimbursement_account:
                _add(
                    "account_held_by",
                    f"Personnel file {rec.employee.raw}: Expense reimbursement account={rec.expense_reimbursement_account}",
                    subject_person=rec.employee,
                    account=rec.expense_reimbursement_account,
                    metadata={"source": "personnel_file_expense"},
                )
            for hc in rec.contacts:
                _add(
                    "household_contact",
                    f"Personnel file {rec.employee.raw}: {hc.relationship or 'contact'} {hc.contact.raw} ({hc.address or '-'})",
                    subject_person=hc.contact,
                    target_person=rec.employee,
                    metadata={"relationship": hc.relationship, "address": hc.address},
                )
            for act in rec.hr_actions:
                if act.approved_by:
                    _add(
                        "approved",
                        f"Personnel file HR action {act.action}: approved by {act.approved_by.raw}",
                        subject_person=act.approved_by,
                        target_person=rec.employee,
                        amount=act.amount,
                        event_date=act.effective_on,
                    )

    # 22. contract_file & supplier_contract_file
    elif isinstance(rec, ContractFile):
        for cs in rec.contracts:
            span = (
                f"Contract {cs.reference or '-'} ({rec.party_kind} {rec.counterparty_name or '-'}): "
                f"type={cs.contract_type or '-'}, term={cs.term_start or '-'}..{cs.term_end or '-'}, "
                f"value={cs.contract_value}"
            )
            _add(
                "contract_clause",
                span,
                entity=rec.counterparty_name,
                entity_id=rec.party_id,
                amount=cs.contract_value,
                event_date=cs.signed_on,
                metadata={
                    "reference": cs.reference,
                    "contract_type": cs.contract_type,
                    "term_start": cs.term_start.isoformat() if cs.term_start else None,
                    "term_end": cs.term_end.isoformat() if cs.term_end else None,
                    "party_kind": rec.party_kind,
                },
            )
        for blk in rec.clause_blocks:
            clause_str = "; ".join(f"{k}: {v}" for k, v in blk.clauses.items())
            if clause_str:
                _add(
                    "contract_clause",
                    f"Contract {blk.heading}: {clause_str}",
                    entity=rec.counterparty_name,
                    entity_id=rec.party_id,
                    quote=clause_str,
                    metadata={"heading": blk.heading, "clauses": dict(blk.clauses), "party_kind": rec.party_kind},
                )
            for party_label, signer in blk.signers.items():
                _add(
                    "contract_signed",
                    f"Contract {blk.heading}: Signed for {party_label} by {signer.raw}",
                    subject_person=signer,
                    entity=party_label,
                    entity_id=rec.party_id,
                    metadata={"heading": blk.heading, "party_kind": rec.party_kind},
                )

    # 23. sales_order
    elif isinstance(rec, SalesOrder):
        if rec.sales_rep:
            _add(
                "sales_rep",
                f"Sales order {rec.sales_order or '-'} ({rec.customer_name or '-'}): Sales rep {rec.sales_rep.raw}",
                subject_person=rec.sales_rep,
                entity=rec.customer_name,
                entity_id=rec.customer_id,
                amount=rec.net_order_value,
            )
        if rec.billing_release_overridden_by:
            _add(
                "control_override",
                f"Sales order {rec.sales_order or '-'}: Billing release overridden by {rec.billing_release_overridden_by.raw}",
                subject_person=rec.billing_release_overridden_by,
                entity=rec.customer_name,
                entity_id=rec.customer_id,
                amount=rec.net_order_value,
                metadata={"override_type": "billing_release", "sales_order": rec.sales_order},
            )

    # 24. dispatch_record
    elif isinstance(rec, DispatchRecord):
        for sh in rec.shipments:
            _add(
                "shipment_recorded",
                f"Dispatch {sh.delivery_note or '-'} for {rec.sales_order or '-'} / {rec.customer_invoice or '-'}: shipped {sh.shipped_on or '-'}",
                event_date=sh.shipped_on,
                metadata={
                    "delivery_note": sh.delivery_note,
                    "sales_order": rec.sales_order,
                    "customer_invoice": rec.customer_invoice,
                    "site": sh.site,
                },
            )

    # 25. customer_invoice / supplier_invoice / bonus / incentive / singletons
    elif isinstance(rec, CustomerInvoice):
        _add(
            "invoice_recorded",
            f"Customer invoice {rec.invoice_no or '-'} ({rec.customer_id or '-'}): date={rec.invoice_date or '-'}, total={rec.total_amount}",
            entity=rec.bill_to,
            entity_id=rec.customer_id,
            amount=rec.total_amount,
            event_date=rec.invoice_date,
            metadata={"sales_order": rec.sales_order, "invoice_no": rec.invoice_no},
        )
    elif isinstance(rec, SupplierInvoice):
        _add(
            "invoice_recorded",
            f"Supplier invoice {rec.invoice_no or '-'} from {rec.supplier_name or '-'} (PO {rec.purchase_order or '-'}): date={rec.invoice_date or '-'}, total={rec.total_due}",
            entity=rec.supplier_name,
            amount=rec.total_due,
            event_date=rec.invoice_date,
            metadata={"purchase_order": rec.purchase_order, "invoice_no": rec.invoice_no, "payment_terms": rec.payment_terms},
        )
    elif isinstance(rec, StockCountSheet):
        if rec.counted_by:
            _add(
                "stock_counted",
                f"Stock count {rec.count_id or '-'} ({rec.site or '-'}): Counted by {rec.counted_by.raw} on {rec.counted_on or '-'}, net variance={rec.net_variance}",
                subject_person=rec.counted_by,
                amount=rec.net_variance,
                event_date=rec.counted_on,
                metadata={"count_id": rec.count_id, "adjustment_journal": rec.adjustment_journal},
            )
    elif isinstance(rec, (BonusPlanStatement, IncentiveStatement, AssetRecord, CreditNote)):
        # No direct transactional actor overrides; incentive/credit context captured if needed.
        if isinstance(rec, IncentiveStatement) and rec.employee:
            for ci in rec.credited_invoices:
                _add(
                    "credited_after_period",
                    f"Incentive statement for {rec.employee.raw}: invoice {ci.invoice} credited {ci.net_amount} on {ci.credited_on}",
                    subject_person=rec.employee,
                    amount=ci.net_amount,
                    event_date=ci.credited_on,
                    metadata={"invoice": ci.invoice, "credit_note_journal": ci.credit_note_journal},
                )

    return facts


def extract_facts(bundle: Sequence[ParsedDocument | dict[str, Any] | Path]) -> list[Fact]:
    """Extract all provenance-backed `Fact` records from an entry's document bundle.

    Accepts either pre-parsed `ParsedDocument` objects or raw document dicts /
    `.meta.json` paths (which are parsed deterministically first).
    """
    parsed_docs = parse_bundle(bundle)
    all_facts: list[Fact] = []
    for pdoc in parsed_docs:
        all_facts.extend(_extract_from_doc(pdoc))
    return all_facts
