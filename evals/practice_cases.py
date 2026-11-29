"""Match Practice uploads to ClickHouse and record the auditor's reconciliation steps."""

from __future__ import annotations

import hashlib
import json
import logging
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timezone
from decimal import Decimal
from functools import partial
from threading import Lock
from typing import Annotated, Literal

import clickhouse_connect
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from evals.hydrogen_intake_store import DATABASE_NAME
from evals.hydrogen_intake_validation import MAX_MINOR_UNITS, IntakeError
from evals.practice_case_fixtures import practice_case_pdfs

logger = logging.getLogger(__name__)
EVENT_TABLE = "intake_practice_case_events"
CASE_PATH = "/practice-cases/{case_id}"
CASE_ID = re.compile(r"[0-9a-f]{32}")
REFERENCE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")
CASE_STAGES = ("proposed", "confirmed", "read", "signed")

CaseId = Annotated[str, Field(pattern=r"^[0-9a-f]{32}$")]
Digest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
Auditor = Annotated[str, Field(min_length=1, max_length=100)]
Note = Annotated[str, Field(min_length=1, max_length=500)]
Quote = Annotated[str, Field(min_length=1, max_length=400)]
DocumentType = Literal["invoice", "bank_statement"]
EvidenceLabel = Literal["Reference", "Posting date", "Amount"]


class CasePayload(BaseModel):
    """Constrain public Practice case commands and responses to their declared shape."""

    model_config = ConfigDict(extra="forbid", strict=True)


class CaseCommand(CasePayload):
    """Identify the currently displayed revision for an auditor command."""

    model_config = ConfigDict(str_strip_whitespace=True)
    revision: int = Field(ge=1)


class ConfirmCase(CaseCommand):
    """Confirm the two proposed matches by their stable IDs."""

    auditor: Auditor
    match_ids: list[Digest] = Field(min_length=2, max_length=2)


class SignoffCase(CaseCommand):
    """Record an internal sign-off with its auditor and note."""

    auditor: Auditor
    note: Note


class CaseEvidence(CasePayload):
    """A literal, verified source excerpt for one of the three matching fields."""

    label: EvidenceLabel
    page: Literal[1]
    text: Quote


class CaseMatch(CasePayload):
    """A verified source document, ledger line and three matching excerpts."""

    match_id: Digest
    document_id: Digest
    filename: str = Field(min_length=1, max_length=180)
    document_type: DocumentType
    entry_number: str = Field(pattern=r"^GJ-[0-9]{4}-[0-9]{7}$")
    line_id: str = Field(pattern=r"^JEL-[0-9]{8}$")
    reference: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
    posted_on: date
    amount_minor: int = Field(gt=0, le=MAX_MINOR_UNITS)
    currency: Literal["USD"] = "USD"
    evidence: list[CaseEvidence] = Field(min_length=3, max_length=3)


class Confirmation(CasePayload):
    """The person who confirmed both matches and when they did so."""

    auditor: Auditor
    confirmed_at: datetime


class ReadingCitation(CasePayload):
    """Reference one exact verified excerpt under its matching document."""

    match_id: Digest
    text: Quote


class CaseReading(CasePayload):
    """A provider-confirmed Neon reading with source coverage for both matches."""

    model_version: Literal["gemini-4-neon"]
    conclusion: Literal["reconciled", "needs_review"]
    summary: str = Field(min_length=1, max_length=600)
    citations: list[ReadingCitation] = Field(min_length=2, max_length=6)


class Signoff(CasePayload):
    """The final internal Practice receipt recorded from the workbench session."""

    auditor: Auditor
    note: Note
    signed_at: datetime


class CaseSnapshot(CasePayload):
    """The complete Practice case at one immutable revision."""

    case_id: CaseId
    dataset: Literal["practice"] = "practice"
    revision: int = Field(ge=1, le=len(CASE_STAGES))
    status: Literal["proposed", "confirmed", "read", "signed"]
    matches: list[CaseMatch] = Field(min_length=2, max_length=2)
    confirmation: Confirmation | None = None
    reading: CaseReading | None = None
    signoff: Signoff | None = None


@dataclass(frozen=True)
class DocumentFacts:
    """Verified matching fields from the uploaded invoice or payment row."""

    reference: str
    posted_on: date
    amount_minor: int
    evidence: list[CaseEvidence]


@dataclass(frozen=True)
class CaseEvent:
    """Keep the command identity and original verified memo with the revision."""

    command_hash: str
    payment_memo: str
    snapshot: CaseSnapshot


def case_id_or_404(case_id: str) -> None:
    """Treat a malformed case ID as a missing case."""
    if CASE_ID.fullmatch(case_id) is None:
        raise IntakeError(404, "Practice case not found.")


def initialize_practice_case_schema(client: clickhouse_connect.driver.Client, database: str) -> None:
    """Provision the case table in an existing intake database using a setup client."""
    if DATABASE_NAME.fullmatch(database) is None:
        raise ValueError("Invalid ClickHouse intake database name.")
    client.command(f"""
        CREATE TABLE IF NOT EXISTS `{database}`.{EVENT_TABLE} (
            case_id String,
            revision UInt8,
            command_hash String,
            payment_memo String,
            snapshot String
        ) ENGINE = MergeTree
        ORDER BY (case_id, revision)
        SETTINGS non_replicated_deduplication_window = 1000
    """)


class ClickHousePracticeCaseStore:
    """Append case revisions and resolve the two supporting Practice ledger lines."""

    def __init__(
        self, client: clickhouse_connect.driver.Client, database: str, ledger_database: str,
    ) -> None:
        """Bind both operations to the existing ClickHouse instance and validated identifiers."""
        if not DATABASE_NAME.fullmatch(database) or not DATABASE_NAME.fullmatch(ledger_database):
            raise ValueError("Invalid ClickHouse database name for Practice cases.")
        self.client = client
        self.database = database
        self.ledger = f"`{ledger_database}`.ledger"
        self.events = f"`{database}`.{EVENT_TABLE}"

    def read_events(self, case_id: str) -> list[CaseEvent]:
        """Read the short event history and detect conflicts or partial state."""
        try:
            rows = self.client.query(f"""
                SELECT revision, command_hash, payment_memo, snapshot FROM {self.events}
                WHERE case_id = {{id:String}} ORDER BY revision LIMIT {len(CASE_STAGES) + 1}
            """, parameters={"id": case_id}).result_rows
            events = []
            for index, (revision, command_hash, memo, payload) in enumerate(rows):
                snapshot = CaseSnapshot.model_validate_json(payload)
                if (
                    index >= len(CASE_STAGES)
                    or revision != index + 1
                    or snapshot.revision != revision
                    or snapshot.case_id != case_id
                    or snapshot.status != CASE_STAGES[index]
                ):
                    raise ValueError("Unexpected Practice case history.")
                events.append(CaseEvent(command_hash, memo, snapshot))
            return events
        except Exception as error:
            logger.warning("practice_case_history_failed kind=%s", type(error).__name__)
            raise IntakeError(503, "Practice case storage is unavailable. Retry shortly.") from None

    def append_event(self, event: CaseEvent) -> None:
        """Insert one event and give an ambiguous write the same key on retry."""
        snapshot = event.snapshot
        try:
            self.client.insert(
                EVENT_TABLE,
                [[snapshot.case_id, snapshot.revision, event.command_hash, event.payment_memo,
                  snapshot.model_dump_json()]],
                database=self.database,
                column_names=("case_id", "revision", "command_hash", "payment_memo", "snapshot"),
                settings={
                    "async_insert": 0,
                    "insert_deduplicate": 1,
                    "insert_deduplication_token": event.command_hash,
                },
            )
        except Exception as error:
            logger.warning("practice_case_insert_failed kind=%s", type(error).__name__)
            raise IntakeError(503, "The Practice case write could not be confirmed. Retry shortly.") from None

    def match_line(self, document_type: DocumentType, facts: DocumentFacts) -> tuple[str, str, str]:
        """Resolve one qualifying, exact credit without reading unrelated ledger lines."""
        if document_type == "invoice":
            source = "Accounts Payable"
            account = "Source account AP 001 Accounts payable"
        else:
            source = "Cash Disbursements"
            account = "Source account CASH 001 Cash"
        try:
            rows = self.client.query(f"""
                SELECT entry_number, line_id, memo FROM {self.ledger}
                WHERE dataset = 'practice' AND source = {{source:String}}
                  AND posting_date = {{posted_on:Date}} AND document_number = {{reference:String}}
                  AND account = {{account:String}} AND credit = {{amount:Decimal(18, 2)}} AND debit = 0
                LIMIT 2
            """, parameters={
                "source": source,
                "posted_on": facts.posted_on,
                "reference": facts.reference,
                "account": account,
                "amount": Decimal(facts.amount_minor).scaleb(-2),
            }, settings={"max_execution_time": 5}).result_rows
        except Exception as error:
            logger.warning("practice_case_ledger_failed kind=%s", type(error).__name__)
            raise IntakeError(503, "The Practice ledger is unavailable. Retry shortly.") from None
        if len(rows) != 1:
            detail = "No matching" if not rows else "More than one matching"
            raise IntakeError(409, f"{detail} Practice ledger credit for {facts.reference}.")
        return rows[0]


def _field(fields: list[dict], key: str) -> tuple[str | int, int, str]:
    """Return an extracted value only if the upload verified a literal source excerpt."""
    for field in fields:
        if field["key"] != key:
            continue
        value, citation = field["value"], field["citation"]
        if value is not None and citation and citation["verification"] == "text_match" and citation["page"] == 1:
            return value, citation["page"], citation["text"]
        break
    raise IntakeError(409, "The Practice upload is missing a verified reference, date, currency, or amount.")


def _has_token(text: str, token: str) -> bool:
    """Require a complete case-sensitive reference, including any hyphens."""
    return re.search(rf"(?<![\w-]){re.escape(token)}(?![\w-])", text) is not None


def _match_facts(
    fields: list[dict], *, reference_key: str, date_key: str, amount_key: str, debit: bool = False,
) -> DocumentFacts:
    """Ground the normalized matching fields in the corresponding PDF text."""
    reference, ref_page, ref_text = _field(fields, reference_key)
    posted, date_page, date_text = _field(fields, date_key)
    amount, amount_page, amount_text = _field(fields, amount_key)
    if not isinstance(reference, str) or not REFERENCE.fullmatch(reference) or not _has_token(ref_text, reference):
        raise IntakeError(409, "The Practice reference does not match its PDF citation.")
    try:
        posted_on = date.fromisoformat(posted) if isinstance(posted, str) else None
    except ValueError:
        posted_on = None
    if posted_on is None or not _has_token(date_text, posted_on.isoformat()):
        raise IntakeError(409, "The Practice posting date does not match its PDF citation.")
    if type(amount) is not int or (amount >= 0 if debit else amount <= 0):
        raise IntakeError(409, "The Practice invoice requires a positive total and the payment requires a negative debit.")
    displayed_amount = f"{Decimal(amount).scaleb(-2):,.2f}"
    if re.search(rf"(?<![0-9.,-]){re.escape(displayed_amount)}(?![0-9.,])", amount_text) is None:
        raise IntakeError(409, "The Practice amount does not match its PDF citation.")
    return DocumentFacts(reference, posted_on, abs(amount), [
        CaseEvidence(label="Reference", page=ref_page, text=ref_text),
        CaseEvidence(label="Posting date", page=date_page, text=date_text),
        CaseEvidence(label="Amount", page=amount_page, text=amount_text),
    ])


def _require_usd(document: dict) -> None:
    """Require USD in both the extracted value and its verified currency excerpt."""
    currency, _, quote = _field(document["fields"], "currency")
    if currency != "USD" or not _has_token(quote, "USD"):
        raise IntakeError(409, "Both Practice uploads must show a verified USD currency.")


def _invoice_facts(invoice: dict) -> DocumentFacts:
    """Verify the case-critical invoice extraction before saving its document."""
    _require_usd(invoice)
    return _match_facts(
        invoice["fields"], reference_key="invoice_number", date_key="invoice_date", amount_key="total_minor",
    )


def _payment_facts(statement: dict, *, invoice: DocumentFacts) -> DocumentFacts:
    """Verify the payment extraction and the supporting invoice link before saving it."""
    _require_usd(statement)
    if len(statement["transactions"]) != 1:
        raise IntakeError(409, "The Practice statement must show exactly one verified payment row.")
    fields = statement["transactions"][0]["fields"]
    payment = _match_facts(fields, reference_key="reference", date_key="posted_on", amount_key="debit_minor", debit=True)
    description, _, description_quote = _field(fields, "description")
    if not isinstance(description, str) or not _has_token(description, invoice.reference) or not _has_token(
        description_quote, invoice.reference,
    ):
        raise IntakeError(409, "The statement payment does not cite the exact invoice reference.")
    if payment.posted_on < invoice.posted_on or invoice.amount_minor != payment.amount_minor:
        raise IntakeError(409, "The Practice payment must match the invoice total and post on or after the invoice date.")
    return payment


def _command_hash(case_id: str, action: str, command: CaseCommand | None = None) -> str:
    """Fingerprint the normalized command, independent of selected match ordering."""
    payload = command.model_dump(mode="json") if command is not None else {}
    if isinstance(command, ConfirmCase):
        payload["match_ids"] = sorted(command.match_ids)
    encoded = json.dumps([case_id, action, payload], sort_keys=True, separators=(",", ":")).encode("ascii")
    return hashlib.sha256(encoded).hexdigest()


class PracticeCaseService:
    """Create and advance cases under the single workbench process's writer lock."""

    def __init__(
        self,
        store: ClickHousePracticeCaseStore,
        ingest: Callable[[str, str, str, bytes, Callable[[dict], object]], tuple[int, dict]],
        neon_reader: Callable[[list[dict], str], dict],
    ) -> None:
        """Reuse normal intake and the repo Vertex client with one case writer."""
        self.store = store
        self.ingest = ingest
        self.neon_reader = neon_reader
        self.write_lock = Lock()

    def _load(self, case_id: str) -> list[CaseEvent]:
        """Validate the namespace and retrieve the durable event history."""
        case_id_or_404(case_id)
        return self.store.read_events(case_id)

    def _save(self, command_hash: str, memo: str, snapshot: CaseSnapshot) -> CaseSnapshot:
        """Append and return only a revision confirmed in the case table."""
        self.store.append_event(CaseEvent(command_hash, memo, snapshot))
        saved = self._load(snapshot.case_id)
        if not saved or saved[-1].command_hash != command_hash or saved[-1].snapshot != snapshot:
            raise IntakeError(503, "The Practice case write could not be confirmed. Retry shortly.")
        return saved[-1].snapshot

    def get(self, case_id: str) -> CaseSnapshot:
        """Read the newest saved snapshot for this Practice case."""
        history = self._load(case_id)
        if not history:
            raise IntakeError(404, "Practice case not found.")
        return history[-1].snapshot

    def _propose(self) -> tuple[list[CaseMatch], str]:
        """Ingest both sources, resolve both ledger credits and check their relationship."""
        (invoice_type, invoice_name, invoice_source), (payment_type, payment_name, payment_source) = practice_case_pdfs()
        _, invoice = self.ingest(invoice_type, invoice_name, "application/pdf", invoice_source, _invoice_facts)
        invoice_facts = _invoice_facts(invoice)
        validate_payment = partial(_payment_facts, invoice=invoice_facts)
        _, statement = self.ingest(payment_type, payment_name, "application/pdf", payment_source, validate_payment)
        payment_facts = validate_payment(statement)

        invoice_line = self.store.match_line("invoice", invoice_facts)
        payment_line = self.store.match_line("bank_statement", payment_facts)
        memo = payment_line[2]
        if not _has_token(memo, invoice_facts.reference):
            raise IntakeError(409, "The Practice payment ledger memo does not cite the exact invoice reference.")

        matches = []
        for document, facts, (entry, line, _) in zip(
            (invoice, statement), (invoice_facts, payment_facts), (invoice_line, payment_line), strict=True,
        ):
            document_id = document["document_id"]
            match_id = hashlib.sha256(f"{document_id}:{entry}:{line}".encode("ascii")).hexdigest()
            matches.append(CaseMatch(
                match_id=match_id,
                document_id=document_id,
                filename=document["filename"],
                document_type=document["document_type"],
                entry_number=entry,
                line_id=line,
                reference=facts.reference,
                posted_on=facts.posted_on,
                amount_minor=facts.amount_minor,
                evidence=facts.evidence,
            ))
        return matches, memo

    def create(self, case_id: str) -> CaseSnapshot:
        """Create the single proposal or replay the latest snapshot for its client ID."""
        with self.write_lock:
            history = self._load(case_id)
            if history:
                return history[-1].snapshot
            matches, memo = self._propose()
            snapshot = CaseSnapshot(case_id=case_id, revision=1, status="proposed", matches=matches)
            return self._save(_command_hash(case_id, "create"), memo, snapshot)

    def _read_neon(self, case: CaseSnapshot, memo: str) -> CaseReading:
        """Store only a Neon result with a verified excerpt from each proposed match."""
        try:
            result = self.neon_reader([match.model_dump(mode="json") for match in case.matches], memo)
            reading = CaseReading.model_validate(result)
        except IntakeError:
            raise
        except ValidationError:
            raise IntakeError(502, "Neon returned an invalid Practice case reading. Retry the reading.") from None
        except Exception as error:
            logger.warning("practice_case_neon_failed kind=%s", type(error).__name__)
            raise IntakeError(503, "Neon is unavailable. Retry the reading.") from None

        matched_ids = {match.match_id for match in case.matches}
        source_quotes = {(match.match_id, quote.text) for match in case.matches for quote in match.evidence}
        if (
            {citation.match_id for citation in reading.citations} != matched_ids
            or any((citation.match_id, citation.text) not in source_quotes for citation in reading.citations)
        ):
            raise IntakeError(502, "Neon did not cite verified excerpts from both uploads. Retry the reading.")
        return reading

    def _advance(
        self, case_id: str, action: Literal["confirm", "read", "signoff"], command: CaseCommand,
    ) -> CaseSnapshot:
        """Reject stale and illegal writes while replaying exact historical commands."""
        with self.write_lock:
            history = self._load(case_id)
            if not history:
                raise IntakeError(404, "Practice case not found.")
            event = history[-1]
            case, memo = event.snapshot, event.payment_memo
            command_hash = _command_hash(case_id, action, command)
            if any(old.command_hash == command_hash for old in history):
                return case
            if command.revision != case.revision:
                raise IntakeError(409, "The Practice case changed. Reload it before trying again.")

            update: dict = {"revision": case.revision + 1}
            if isinstance(command, ConfirmCase) and case.status == "proposed":
                if set(command.match_ids) != {match.match_id for match in case.matches}:
                    raise IntakeError(409, "Select both distinct Practice matches to confirm them.")
                update.update(
                    status="confirmed",
                    confirmation=Confirmation(auditor=command.auditor, confirmed_at=datetime.now(timezone.utc)),
                )
            elif isinstance(command, SignoffCase) and case.status == "read":
                if case.reading is None or case.reading.conclusion != "reconciled":
                    raise IntakeError(409, "Sign-off requires a reconciled Neon reading.")
                update.update(
                    status="signed",
                    signoff=Signoff(auditor=command.auditor, note=command.note, signed_at=datetime.now(timezone.utc)),
                )
            elif action == "read" and case.status == "confirmed":
                update.update(status="read", reading=self._read_neon(case, memo))
            else:
                raise IntakeError(409, "That action is unavailable at the current Practice case stage.")
            return self._save(command_hash, memo, case.model_copy(update=update))

    def confirm(self, case_id: str, command: ConfirmCase) -> CaseSnapshot:
        """Record the auditor's explicit confirmation of the two matches."""
        return self._advance(case_id, "confirm", command)

    def read(self, case_id: str, command: CaseCommand) -> CaseSnapshot:
        """Read the confirmed snapshot with Neon."""
        return self._advance(case_id, "read", command)

    def signoff(self, case_id: str, command: SignoffCase) -> CaseSnapshot:
        """Record a final internal receipt after a reconciled reading."""
        return self._advance(case_id, "signoff", command)
