"""Deterministic per-person role classification and decisive fraud-pattern detection.

Overview:
    Operates strictly on extracted `Fact` lists (zero LLM calls, zero raw-case
    hardcoding) to compute:
    1. Per-person role profiles separating active actor roles (`requester`,
       `approver`, `changer`, `instructor`, `receiver`, `claimant`,
       `override_actor`, `supplier_onboarder`, `beneficiary_account_holder`,
       `preparer`, `stock_counter`) from passive roles (`shareholder`,
       `director_or_officer`, `posting_clerk_following_instruction`,
       `correspondence_recipient`, `household_contact`, `manager_on_file`,
       `sales_rep`).
    2. Decisive forensic patterns (e.g., supplier payment diverted to a
       non-master account held by an individual, unauthorized bank-detail change
       preceding payment, written instruction to override/bypass duplicate
       checks or use changed bank details, payment after a recorded leave date,
       receipt amount/date mismatch against claim, approval outside limit or
       self-approval outside delegation window), plus exculpatory patterns
       (compliant POL-EXP travel allowance, passive ownership only, advance
       billing permitted by contract).

Use Cases:
    - Drop-in deterministic role and signal engine for `accusation_gate.py`,
      `gemini_verifier.py`, and `practice_loop.py`.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import asdict, dataclass, field
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal

from .facts import Fact, extract_facts
from .types import ParsedDocument, PersonRef, clean_text, parse_date, parse_decimal

ACTIVE_ACTOR_ROLES: frozenset[str] = frozenset(
    {
        "requester",
        "approver",
        "changer",
        "instructor",
        "receiver",
        "claimant",
        "override_actor",
        "supplier_onboarder",
        "beneficiary_account_holder",
        "preparer",
        "stock_counter",
    }
)

# High-agency actor roles (excluding routine posting/preparation when following written instructions).
DECISIVE_ACTOR_ROLES: frozenset[str] = frozenset(
    {
        "requester",
        "approver",
        "changer",
        "instructor",
        "receiver",
        "claimant",
        "override_actor",
        "supplier_onboarder",
        "beneficiary_account_holder",
    }
)

PASSIVE_ROLES: frozenset[str] = frozenset(
    {
        "shareholder",
        "director_or_officer",
        "posting_clerk_following_instruction",
        "correspondence_recipient",
        "household_contact",
        "manager_on_file",
        "sales_rep",
        "contract_signer",
    }
)

RECEIPT_AMOUNT_TOLERANCE = Decimal("0.05")
BANK_FIELD_MARKERS = ("bank", "remittance", "account", "iban")


@dataclass(frozen=True)
class PersonRoleProfile:
    """Role summary and provenance-backed facts for one person in an entry bundle."""

    person: PersonRef
    actor_roles: tuple[str, ...] = ()
    passive_roles: tuple[str, ...] = ()
    supporting_facts: tuple[Fact, ...] = ()

    @property
    def has_active_role(self) -> bool:
        """Return True if the person has at least one active transactional role (not passive-only)."""
        return bool(set(self.actor_roles) & ACTIVE_ACTOR_ROLES)

    @property
    def is_passive_only(self) -> bool:
        """Return True if the person appears only in passive roles (e.g. registry shareholder)."""
        return not self.has_active_role and bool(self.passive_roles)

    def to_dict(self) -> dict[str, Any]:
        """Serialize to JSON-friendly dictionary."""
        return {
            "person": asdict(self.person),
            "actor_roles": list(self.actor_roles),
            "passive_roles": list(self.passive_roles),
            "has_active_role": self.has_active_role,
            "is_passive_only": self.is_passive_only,
            "supporting_facts": [f.source_span for f in self.supporting_facts],
        }


@dataclass(frozen=True)
class DecisiveSignal:
    """A high-precision forensic or exculpatory pattern derived strictly from parsed facts."""

    pattern: str
    polarity: Literal["incriminating", "warning", "exculpatory"]
    summary: str
    implicated_people: tuple[PersonRef, ...] = ()
    supporting_facts: tuple[Fact, ...] = ()
    details: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        """Serialize to JSON-friendly dictionary."""
        return {
            "pattern": self.pattern,
            "polarity": self.polarity,
            "summary": self.summary,
            "implicated_people": [asdict(p) for p in self.implicated_people],
            "supporting_facts": [
                {"document_id": f.document_id, "filename": f.filename, "source_span": f.source_span}
                for f in self.supporting_facts
            ],
            "details": dict(self.details),
        }


@dataclass(frozen=True)
class BundleAnalysis:
    """Complete deterministic analysis of one entry's PBC document bundle."""

    facts: tuple[Fact, ...]
    people: dict[str, PersonRoleProfile]
    signals: tuple[DecisiveSignal, ...]

    def person_profile(
        self,
        *,
        name: str | None = None,
        person_id: str | None = None,
        employee_id: str | None = None,
    ) -> PersonRoleProfile | None:
        """Look up a person's role profile by person_id, employee_id, or exact full name."""
        pid_low = (person_id or "").strip().lower()
        emp_clean = (employee_id or "").strip()
        name_low = clean_text(name).lower()
        for prof in self.people.values():
            p = prof.person
            if pid_low and p.person_id and p.person_id.lower() == pid_low:
                return prof
            if emp_clean and p.employee_id and p.employee_id.strip() == emp_clean:
                return prof
            if name_low and len(name_low.split()) >= 2 and clean_text(p.name).lower() == name_low:
                return prof
        return None

    def incriminating_signals(self) -> list[DecisiveSignal]:
        """Return only incriminating decisive signals."""
        return [s for s in self.signals if s.polarity == "incriminating"]

    def exculpatory_signals(self) -> list[DecisiveSignal]:
        """Return only exculpatory clearing signals."""
        return [s for s in self.signals if s.polarity == "exculpatory"]

    def to_dict(self) -> dict[str, Any]:
        """Serialize bundle analysis into JSON-friendly structure."""
        return {
            "fact_count": len(self.facts),
            "people": {k: v.to_dict() for k, v in self.people.items()},
            "signals": [s.to_dict() for s in self.signals],
        }


def _merge_person_key(person: PersonRef, registry: dict[str, PersonRef]) -> str:
    """Resolve a stable canonical key across facts where one doc has person_id and another has name only."""
    for key, existing in registry.items():
        if existing.matches(person):
            # Upgrade stored PersonRef if new one carries person_id or employee_id
            if (person.person_id and not existing.person_id) or (person.employee_id and not existing.employee_id):
                registry[key] = PersonRef(
                    name=existing.name if len(existing.name) >= len(person.name) else person.name,
                    person_id=existing.person_id or person.person_id,
                    employee_id=existing.employee_id or person.employee_id,
                    raw=existing.raw or person.raw,
                )
            return key
    key = person.normalized_key()
    registry[key] = person
    return key


def _compute_people_profiles(facts: Sequence[Fact]) -> dict[str, PersonRoleProfile]:
    """Build per-person active and passive role profiles strictly from `facts`."""
    person_canon: dict[str, PersonRef] = {}
    actor_roles: dict[str, list[str]] = defaultdict(list)
    passive_roles: dict[str, list[str]] = defaultdict(list)
    person_facts: dict[str, list[Fact]] = defaultdict(list)

    def _add_actor(p: PersonRef | None, role: str, f: Fact) -> None:
        if p is None:
            return
        k = _merge_person_key(p, person_canon)
        if role not in actor_roles[k]:
            actor_roles[k].append(role)
        person_facts[k].append(f)

    def _add_passive(p: PersonRef | None, role: str, f: Fact) -> None:
        if p is None:
            return
        k = _merge_person_key(p, person_canon)
        if role not in passive_roles[k]:
            passive_roles[k].append(role)
        person_facts[k].append(f)

    # Identify who received a written instruction (e.g., AP clerk directed to process a reissued invoice / bank change).
    instructed_recipients: set[str] = set()
    # Identify accounts that actually received a payment in this bundle.
    paid_accounts: set[str] = {
        f.account.upper()
        for f in facts
        if f.kind == "payment_routed" and f.account and f.metadata.get("direction") != "paid_in"
    }

    directive_tags = {"bank_change_instruction", "duplicate_or_reissue_instruction", "hold_release_instruction"}
    for f in facts:
        if f.kind == "correspondence_sent":
            tags = set(f.metadata.get("instruction_tags") or [])
            if tags & directive_tags:
                _add_actor(f.subject_person, "instructor", f)
                if f.target_person:
                    rk = _merge_person_key(f.target_person, person_canon)
                    instructed_recipients.add(rk)
                    _add_passive(f.target_person, "correspondence_recipient", f)
            else:
                # Routine operational correspondence (e.g. claim approved notices or run-priority reminders)
                if f.subject_person:
                    _add_passive(f.subject_person, "correspondence_sender_routine", f)
                if f.target_person:
                    _add_passive(f.target_person, "correspondence_recipient", f)
        elif f.kind == "requested":
            _add_actor(f.subject_person, "requester", f)
        elif f.kind == "approved":
            _add_actor(f.subject_person, "approver", f)
        elif f.kind == "prepared":
            _add_actor(f.subject_person, "preparer", f)
        elif f.kind == "received":
            _add_actor(f.subject_person, "receiver", f)
        elif f.kind == "claimed":
            _add_actor(f.subject_person, "claimant", f)
        elif f.kind == "onboarded_supplier":
            _add_actor(f.subject_person, "supplier_onboarder", f)
        elif f.kind == "changed_field":
            _add_actor(f.subject_person, "changer", f)
        elif f.kind == "control_override":
            _add_actor(f.subject_person, "override_actor", f)
        elif f.kind == "stock_counted":
            _add_actor(f.subject_person, "stock_counter", f)
        elif f.kind == "account_held_by":
            # Only treat an individual account holder as a beneficiary_account_holder if that account was paid
            if f.subject_person and f.account and f.account.upper() in paid_accounts:
                if f.metadata.get("source") not in {"personnel_file_payroll", "personnel_file_expense"}:
                    _add_actor(f.subject_person, "beneficiary_account_holder", f)
        elif f.kind == "company_ownership":
            _add_passive(f.subject_person, "shareholder", f)
        elif f.kind == "company_officer":
            _add_passive(f.subject_person, "director_or_officer", f)
        elif f.kind == "household_contact":
            _add_passive(f.subject_person, "household_contact", f)
        elif f.kind == "employment_record":
            if f.target_person:
                _add_passive(f.target_person, "manager_on_file", f)
        elif f.kind == "sales_rep":
            _add_passive(f.subject_person, "sales_rep", f)
        elif f.kind == "contract_signed":
            _add_passive(f.subject_person, "contract_signer", f)

    # Demote a person who ONLY followed a written instruction (e.g., AP clerk who overrode dup check after
    # receiving an email from a manager) by recording `posting_clerk_following_instruction` in passive_roles.
    for k in list(person_canon):
        if k in instructed_recipients:
            roles_set = set(actor_roles.get(k, []))
            if roles_set and roles_set.issubset({"preparer", "override_actor"}):
                if "posting_clerk_following_instruction" not in passive_roles[k]:
                    passive_roles[k].append("posting_clerk_following_instruction")

    profiles: dict[str, PersonRoleProfile] = {}
    for k, pref in person_canon.items():
        profiles[k] = PersonRoleProfile(
            person=pref,
            actor_roles=tuple(actor_roles.get(k, ())),
            passive_roles=tuple(passive_roles.get(k, ())),
            supporting_facts=tuple(person_facts.get(k, ())),
        )
    return profiles


def _check_delegation_coverage(
    approver: PersonRef,
    tx_date: date | None,
    amount: Decimal | None,
    delegations: Sequence[dict[str, Any]],
) -> bool:
    """Return True if an active delegation row covers `(approver, tx_date, amount)`."""
    if not delegations:
        return False
    for row in delegations:
        delegate_raw = str(row.get("Delegate") or row.get("delegate") or row.get("To") or "")
        delegate_ref = PersonRef(
            name=clean_text(delegate_raw.split("(")[0]),
            person_id=(row.get("delegate_person_id") or None),
        )
        # Match by person_id in string or full name
        matched = False
        if approver.person_id and approver.person_id.lower() in delegate_raw.lower():
            matched = True
        elif approver.matches(delegate_ref):
            matched = True
        if not matched:
            continue

        start_dt = parse_date(row.get("From") or row.get("Start date") or row.get("start_date") or row.get("Valid from"))
        end_dt = parse_date(row.get("To") or row.get("End date") or row.get("end_date") or row.get("Valid to"))
        if tx_date is not None:
            if start_dt is not None and tx_date < start_dt:
                continue
            if end_dt is not None and tx_date > end_dt:
                continue

        limit_val = parse_decimal(row.get("Limit") or row.get("Approval limit") or row.get("limit"))
        if amount is not None and limit_val is not None and amount > limit_val:
            continue
        return True
    return False


def analyze_entry_signals(
    bundle_or_facts: Sequence[ParsedDocument | dict[str, Any] | Path | Fact],
    *,
    delegations: Sequence[dict[str, Any]] = (),
    known_employees: Sequence[PersonRef] = (),
) -> BundleAnalysis:
    """Compute per-person role profiles and decisive forensic patterns from a bundle or Fact list.

    Args:
        bundle_or_facts: Either a sequence of `Fact` objects or a document bundle
            (raw dicts, `.meta.json` paths, or `ParsedDocument` objects).
        delegations: Optional rows from `records/delegations/all.csv` for
            checking whether self-approvals or over-limit approvals fall inside
            an active delegation window.
        known_employees: Optional employee directory (`PersonRef`s) used to
            identify whether an individual beneficiary account holder is an
            employee.
    """
    if bundle_or_facts and all(isinstance(x, Fact) for x in bundle_or_facts):
        facts: list[Fact] = list(bundle_or_facts)  # type: ignore[arg-type]
    else:
        facts = extract_facts(bundle_or_facts)  # type: ignore[arg-type]

    people = _compute_people_profiles(facts)
    signals: list[DecisiveSignal] = []

    # Index key facts for cross-document checks
    vendor_master_facts = [f for f in facts if f.kind == "account_held_by" and f.metadata.get("source") == "vendor_master"]
    account_holder_facts = [f for f in facts if f.kind == "account_held_by" and f.doc_type == "account_holder"]
    payment_facts = [f for f in facts if f.kind == "payment_routed" and f.metadata.get("direction") != "paid_in"]
    change_facts = [f for f in facts if f.kind == "changed_field"]
    onboard_facts = [f for f in facts if f.kind == "onboarded_supplier"]
    corr_facts = [f for f in facts if f.kind == "correspondence_sent"]
    override_facts = [f for f in facts if f.kind == "control_override"]
    employment_facts = [f for f in facts if f.kind == "employment_record"]
    claim_facts = [f for f in facts if f.kind == "claimed" and f.doc_type == "claim_form"]
    claim_line_facts = [f for f in facts if f.kind == "claim_line"]
    receipt_facts = [f for f in facts if f.kind == "receipt_recorded"]
    approval_facts = [f for f in facts if f.kind == "approved"]
    contract_facts = [f for f in facts if f.kind == "contract_clause"]
    household_facts = [f for f in facts if f.kind == "household_contact"]

    holder_by_acct: dict[str, Fact] = {f.account.upper(): f for f in account_holder_facts if f.account}

    # --- Pattern 1: Payment account differs from supplier's registered remittance account ---
    master_accounts = {f.account.upper() for f in vendor_master_facts if f.account}
    if master_accounts:
        for pf in payment_facts:
            if not pf.account:
                continue
            paid_acct = pf.account.upper()
            if paid_acct not in master_accounts:
                holder_fact = holder_by_acct.get(paid_acct)
                is_indiv = bool(holder_fact and holder_fact.metadata.get("is_individual"))
                holder_person = holder_fact.subject_person if holder_fact else None
                is_emp_holder = bool(
                    holder_person and any(holder_person.matches(emp) for emp in known_employees)
                )
                supporting = list(vendor_master_facts[:1]) + [pf]
                if holder_fact:
                    supporting.append(holder_fact)
                implicated: list[PersonRef] = []
                if holder_person:
                    implicated.append(holder_person)
                holder_desc = (
                    f"held by individual {holder_fact.entity}"
                    + (" (employee)" if is_emp_holder else "")
                    if holder_fact and is_indiv
                    else (f"held by {holder_fact.entity}" if holder_fact else "account holder unverified")
                )
                signals.append(
                    DecisiveSignal(
                        pattern="payment_diverted_from_supplier_master",
                        polarity="incriminating",
                        summary=(
                            f"Payment routed to {paid_acct} ({holder_desc}), which differs from the "
                            f"supplier master remittance account ({', '.join(sorted(master_accounts))})."
                        ),
                        implicated_people=tuple(implicated),
                        supporting_facts=tuple(supporting),
                        details={
                            "paid_account": paid_acct,
                            "master_accounts": sorted(master_accounts),
                            "holder_is_individual": is_indiv,
                            "holder_is_employee": is_emp_holder,
                            "holder_name": holder_fact.entity if holder_fact else None,
                        },
                    )
                )
                break  # One signal per diverted account per entry

    # --- Pattern 2: Bank-detail change by someone other than supplier-data owner ---
    onboarders = [f.subject_person for f in onboard_facts if f.subject_person]
    payment_dates = [f.event_date for f in payment_facts if f.event_date]
    for cf in change_facts:
        fld = (cf.field_name or "").lower()
        if not any(m in fld for m in BANK_FIELD_MARKERS):
            continue
        rec_type = (cf.metadata.get("record_type") or "").lower()
        changer = cf.subject_person
        if changer is None:
            continue
        # Distinguish employee updating their own personal expense bank ref on their own `people` record
        if rec_type == "people" and cf.entity_id and changer.person_id and cf.entity_id.lower() == changer.person_id.lower():
            # Check if changed to an unknown third party (not self and not listed household contact)
            new_acct = (cf.new_value or "").upper()
            holder_fact = holder_by_acct.get(new_acct)
            allowed_names = {clean_text(changer.name).lower()}
            for hf in household_facts:
                if hf.subject_person:
                    allowed_names.add(clean_text(hf.subject_person.name).lower())
            if holder_fact and holder_fact.entity and clean_text(holder_fact.entity).lower() not in allowed_names:
                signals.append(
                    DecisiveSignal(
                        pattern="employee_bank_changed_to_third_party",
                        polarity="incriminating",
                        summary=f"{changer.name} changed expense bank account to {new_acct}, held by unrelated party {holder_fact.entity}.",
                        implicated_people=(changer,),
                        supporting_facts=(cf, holder_fact),
                        details={"new_account": new_acct, "holder_name": holder_fact.entity},
                    )
                )
            continue

        # Supplier / vendor bank detail change
        is_owner = any(changer.matches(ob) for ob in onboarders)
        precedes_payment = bool(cf.event_date and any(pd >= cf.event_date for pd in payment_dates))
        if not is_owner:
            supporting = [cf] + list(onboard_facts[:1])
            signals.append(
                DecisiveSignal(
                    pattern="unauthorized_bank_detail_change",
                    polarity="incriminating",
                    summary=(
                        f"{changer.name} changed supplier bank details ({cf.field_name} -> {cf.new_value}) "
                        f"on {cf.event_date or cf.timestamp or 'unknown date'}, despite not being the "
                        f"supplier onboarder ({', '.join(o.name for o in onboarders) or 'unknown'})."
                    ),
                    implicated_people=(changer,),
                    supporting_facts=tuple(supporting),
                    details={
                        "field": cf.field_name,
                        "new_value": cf.new_value,
                        "precedes_payment": precedes_payment,
                    },
                )
            )

    # --- Pattern 3: Written instruction to override duplicate check or use changed bank details ---
    suspicious_instr_tags = {"bank_change_instruction", "duplicate_or_reissue_instruction", "hold_release_instruction"}
    has_diversion = any(
        s.pattern in {"payment_diverted_from_supplier_master", "unauthorized_bank_detail_change"} for s in signals
    )
    has_staged_billing_contract = any(
        "framework" in (cf.metadata.get("contract_type") or "").lower()
        or "advance_billing" in (cf.metadata.get("contract_type") or "").lower()
        for cf in contract_facts
    )
    for mf in corr_facts:
        tags = set(mf.metadata.get("instruction_tags") or [])
        hit_tags = tags & suspicious_instr_tags
        if not hit_tags or mf.subject_person is None:
            continue
        # If bank change instruction OR duplicate/reissue instruction combined with bank diversion -> incriminating;
        # otherwise if staged billing under contract -> warning/context only.
        is_bank_instr = "bank_change_instruction" in hit_tags
        if is_bank_instr or has_diversion:
            polarity: Literal["incriminating", "warning", "exculpatory"] = "incriminating"
        elif "duplicate_or_reissue_instruction" in hit_tags and has_staged_billing_contract:
            polarity = "warning"
        else:
            polarity = "warning"
        signals.append(
            DecisiveSignal(
                pattern="instruction_to_override_or_divert",
                polarity=polarity,
                summary=(
                    f"{mf.subject_person.name} emailed "
                    f"{mf.target_person.name if mf.target_person else 'staff'} "
                    f"({', '.join(sorted(hit_tags))}): \"{mf.quote}\""
                ),
                implicated_people=(mf.subject_person,),
                supporting_facts=(mf,),
                details={"tags": sorted(hit_tags), "quote": mf.quote},
            )
        )

    # --- Pattern 4: Duplicate-check override ---
    dup_overrides = [f for f in override_facts if f.metadata.get("override_type") in {"duplicate_check", "dup_check"}]
    if dup_overrides:
        actor = dup_overrides[0].subject_person
        # Check whether the actor was only a clerk following a written instruction
        actor_key = actor.normalized_key() if actor else None
        is_instructed_clerk = bool(
            actor_key and actor_key in people and "posting_clerk_following_instruction" in people[actor_key].passive_roles
        )
        polarity = "warning" if (is_instructed_clerk or not has_diversion) else "incriminating"
        signals.append(
            DecisiveSignal(
                pattern="duplicate_check_overridden",
                polarity=polarity,
                summary=(
                    f"Duplicate check overridden by {actor.name if actor else 'unknown'}"
                    + (" (following written instruction)" if is_instructed_clerk else "")
                    + (" with no bank diversion detected." if not has_diversion else " on a diverted payment.")
                ),
                implicated_people=(actor,) if actor else (),
                supporting_facts=tuple(dup_overrides),
                details={"is_instructed_clerk": is_instructed_clerk, "has_diversion": has_diversion},
            )
        )

    # --- Pattern 5: Payment or claim continuing after recorded leave date ---
    for ef in employment_facts:
        leave_str = ef.metadata.get("leave_date")
        leave_dt = parse_date(leave_str) if leave_str else None
        if leave_dt is None or ef.subject_person is None:
            continue
        emp = ef.subject_person
        emp_accounts = {
            a.upper()
            for a in (ef.metadata.get("payroll_account"), ef.metadata.get("expense_reimbursement_account"))
            if a
        }
        late_facts: list[Fact] = []
        for pf in payment_facts:
            if pf.event_date and pf.event_date > leave_dt:
                acct_match = bool(pf.account and pf.account.upper() in emp_accounts)
                person_match = bool(pf.subject_person and pf.subject_person.matches(emp))
                entity_match = bool(pf.entity and clean_text(pf.entity).lower() == clean_text(emp.name).lower())
                if acct_match or person_match or entity_match:
                    late_facts.append(pf)
        if late_facts:
            signals.append(
                DecisiveSignal(
                    pattern="pay_after_leave_date",
                    polarity="incriminating",
                    summary=(
                        f"Payment(s) to {emp.name} continued on {late_facts[0].event_date} "
                        f"after recorded leave date {leave_dt.isoformat()}."
                    ),
                    implicated_people=(emp,),
                    supporting_facts=tuple([ef] + late_facts),
                    details={"leave_date": leave_dt.isoformat(), "late_payment_dates": [str(f.event_date) for f in late_facts]},
                )
            )

    # --- Pattern 6: Expense receipt amount or date mismatch against claim form ---
    if receipt_facts and claim_line_facts:
        claimed_amounts = [f.amount for f in claim_line_facts if f.amount is not None]
        claimed_dates = [f.event_date for f in claim_line_facts if f.event_date is not None]
        claimant = claim_facts[0].subject_person if claim_facts else claim_line_facts[0].subject_person
        for rf in receipt_facts:
            amt_mismatch = (
                rf.amount is not None
                and bool(claimed_amounts)
                and not any(abs(rf.amount - ca) <= RECEIPT_AMOUNT_TOLERANCE for ca in claimed_amounts)
            )
            date_mismatch = (
                rf.event_date is not None
                and bool(claimed_dates)
                and rf.event_date not in claimed_dates
            )
            if amt_mismatch or date_mismatch:
                parts = []
                if amt_mismatch:
                    parts.append(f"receipt total {rf.amount} does not match claimed line(s) {[str(a) for a in claimed_amounts]}")
                if date_mismatch:
                    parts.append(f"receipt date {rf.event_date} does not match claimed date(s) {[str(d) for d in claimed_dates]}")
                signals.append(
                    DecisiveSignal(
                        pattern="receipt_claim_mismatch",
                        polarity="incriminating",
                        summary=f"Receipt mismatch: {'; '.join(parts)}.",
                        implicated_people=(claimant,) if claimant else (),
                        supporting_facts=tuple([rf] + claim_line_facts),
                        details={"amount_mismatch": amt_mismatch, "date_mismatch": date_mismatch},
                    )
                )

    # --- Pattern 7: Approval outside limit or self-approval outside delegation window ---
    limit_by_person: dict[str, Decimal] = {}
    for ef in employment_facts:
        if ef.subject_person and ef.amount is not None:
            limit_by_person[ef.subject_person.normalized_key()] = ef.amount

    for af in approval_facts:
        if af.subject_person is None:
            continue
        approver = af.subject_person
        covered = _check_delegation_coverage(approver, af.event_date, af.amount, delegations)
        if af.metadata.get("self_approved") and not covered:
            signals.append(
                DecisiveSignal(
                    pattern="approval_outside_limit_or_delegation",
                    polarity="warning",
                    summary=(
                        f"{approver.name} self-approved {af.amount if af.amount is not None else 'transaction'} "
                        f"on {af.event_date or 'unknown date'} with no matching delegation in input."
                    ),
                    implicated_people=(approver,),
                    supporting_facts=(af,),
                    details={"reason": "self_approved", "delegation_checked": bool(delegations)},
                )
            )
        p_limit = limit_by_person.get(approver.normalized_key())
        if p_limit is not None and af.amount is not None and af.amount > p_limit and not covered:
            signals.append(
                DecisiveSignal(
                    pattern="approval_outside_limit_or_delegation",
                    polarity="incriminating",
                    summary=(
                        f"{approver.name} approved {af.amount}, exceeding their recorded approval limit of {p_limit}."
                    ),
                    implicated_people=(approver,),
                    supporting_facts=(af,),
                    details={"reason": "exceeds_approval_limit", "amount": str(af.amount), "limit": str(p_limit)},
                )
            )

    # --- Exculpatory Pattern A: Compliant POL-EXP daily travel allowance ---
    if claim_facts and claim_line_facts:
        all_policy_allowance = all(f.metadata.get("is_policy_allowance") for f in claim_line_facts)
        any_self_approved = any(f.metadata.get("self_approved") for f in approval_facts if f.doc_type == "claim_form")
        has_claim_manager_approval = any(f.doc_type == "claim_form" and f.subject_person for f in approval_facts)
        has_receipt_mismatch = any(s.pattern == "receipt_claim_mismatch" for s in signals)
        has_third_party_bank = any(s.pattern == "employee_bank_changed_to_third_party" for s in signals)

        # Verify reimbursed account belongs to employee or registered household contact
        claimant = claim_facts[0].subject_person
        reimb_accts = {f.account.upper() for f in claim_facts if f.account}
        registered_emp_accts = {
            f.account.upper()
            for f in facts
            if f.kind == "account_held_by"
            and f.metadata.get("source") in {"personnel_file_payroll", "personnel_file_expense"}
            and f.account
        }
        allowed_holder_names: set[str] = set()
        if claimant:
            allowed_holder_names.add(clean_text(claimant.name).lower())
        for hf in household_facts:
            if hf.subject_person:
                allowed_holder_names.add(clean_text(hf.subject_person.name).lower())

        acct_ok = True
        if reimb_accts and registered_emp_accts and not reimb_accts.issubset(registered_emp_accts):
            acct_ok = False
        for acct in reimb_accts:
            hf = holder_by_acct.get(acct)
            if hf and hf.entity and clean_text(hf.entity).lower() not in allowed_holder_names:
                acct_ok = False

        if (
            all_policy_allowance
            and has_claim_manager_approval
            and not any_self_approved
            and not has_receipt_mismatch
            and not has_third_party_bank
            and acct_ok
        ):
            signals.append(
                DecisiveSignal(
                    pattern="pol_exp_travel_allowance_compliant",
                    polarity="exculpatory",
                    summary=(
                        f"All claimed lines for {claimant.name if claimant else 'claimant'} are manager-approved "
                        "daily travel allowances under POL-EXP (no receipt required), paid to a registered "
                        "employee/household account with no receipt mismatch or bank diversion."
                    ),
                    implicated_people=(claimant,) if claimant else (),
                    supporting_facts=tuple(claim_facts + claim_line_facts[:2]),
                )
            )

    # --- Exculpatory Pattern B: Passive registry ownership only ---
    for prof in people.values():
        if prof.is_passive_only and ({"shareholder", "director_or_officer"} & set(prof.passive_roles)):
            own_facts = [f for f in prof.supporting_facts if f.kind in {"company_ownership", "company_officer"}]
            signals.append(
                DecisiveSignal(
                    pattern="passive_ownership_only",
                    polarity="exculpatory",
                    summary=(
                        f"{prof.person.name} appears only as a passive {', '.join(prof.passive_roles)} "
                        "in company registry records, with zero active roles on this entry."
                    ),
                    implicated_people=(prof.person,),
                    supporting_facts=tuple(own_facts),
                )
            )

    # --- Exculpatory Pattern C: Advance billing authorized by customer contract ---
    billing_overrides = [f for f in override_facts if f.metadata.get("override_type") in {"billing_release", "release_hold"}]
    advance_clauses = [
        f
        for f in contract_facts
        if "advance_billing" in (f.metadata.get("contract_type") or "").lower()
        or "in advance of delivery" in (f.quote or "").lower()
    ]
    if billing_overrides and advance_clauses:
        signals.append(
            DecisiveSignal(
                pattern="advance_billing_per_contract",
                polarity="exculpatory",
                summary="Billing hold release is authorized by an explicit advance-billing clause in the customer contract.",
                supporting_facts=tuple(billing_overrides[:1] + advance_clauses[:1]),
            )
        )

    return BundleAnalysis(facts=tuple(facts), people=people, signals=tuple(signals))
