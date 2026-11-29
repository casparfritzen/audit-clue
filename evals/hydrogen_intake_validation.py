"""Validate upload bytes and constrain extracted invoice and bank statement evidence."""

from __future__ import annotations

import hashlib
import io
import re
import unicodedata
import zlib
from dataclasses import dataclass
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from pypdf import PdfReader
from pypdf.generic import DictionaryObject

from pbc_ai.config import GEMINI_FALLBACK_MODEL, GEMINI_LAST_FALLBACK_MODEL

HYDROGEN_MODEL = GEMINI_FALLBACK_MODEL
MAX_SOURCE_BYTES = 8 * 1024 * 1024
MAX_PDF_PAGES = 20
MAX_PAGE_TEXT = 250_000
MAX_IMAGE_PIXELS = 20_000_000
MAX_TRANSACTIONS = 80
MAX_MINOR_UNITS = 9_007_199_254_740_991
MAX_REVIEW_BYTES = 12_000
CSV_MIME = "text/csv"
JSON_MIME = "application/json"
XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
STRUCTURED_MIME_TYPES = frozenset({CSV_MIME, JSON_MIME, XLSX_MIME})
MIME_EXTENSIONS = {
    "application/pdf": (".pdf",),
    "image/png": (".png",),
    "image/jpeg": (".jpg", ".jpeg"),
    CSV_MIME: (".csv",),
    JSON_MIME: (".json",),
    XLSX_MIME: (".xlsx",),
}
DOCUMENT_FIELDS = {
    "invoice": (
        "invoice_number", "supplier_name", "invoice_date", "due_date", "currency",
        "subtotal_minor", "tax_minor", "total_minor",
    ),
    "bank_statement": (
        "account_reference", "statement_start", "statement_end", "currency",
        "opening_balance_minor", "closing_balance_minor",
    ),
}
TRANSACTION_FIELDS = ("posted_on", "reference", "description", "debit_minor", "credit_minor")
DIGEST = re.compile(r"[0-9a-f]{64}")
_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
_JPEG_FRAME_MARKERS = {0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF}
_ACTIVE_PDF_ACTIONS = {"/JavaScript", "/Launch", "/SubmitForm", "/ImportData", "/Rendition"}


class IntakeError(Exception):
    """Carry a status and deliberately authored client-safe detail."""

    def __init__(self, status: int, detail: str) -> None:
        """Store only safe strings authored by the service."""
        super().__init__(detail)
        self.status = status


@dataclass(frozen=True)
class Upload:
    """An immutable upload with its original bytes and verified page boundaries."""

    document_type: str
    filename: str
    media_type: str
    source: bytes
    page_texts: tuple[str | None, ...]
    source_sha256: str
    document_id: str


class CandidateQuote(BaseModel):
    """The page and literal excerpt proposed by the extractor."""

    model_config = ConfigDict(extra="forbid", strict=True)
    page: int
    text: str = Field(min_length=1, max_length=400)


class CandidateField(BaseModel):
    """One field from the controlled extraction schema."""

    model_config = ConfigDict(extra="forbid", strict=True)
    key: str = Field(min_length=1, max_length=40)
    value: Annotated[str, Field(min_length=1, max_length=300)] | int | None
    citation: CandidateQuote | None


class CandidateTransaction(BaseModel):
    """One bank statement row with bounded, controlled fields."""

    model_config = ConfigDict(extra="forbid", strict=True)
    fields: list[CandidateField] = Field(max_length=len(TRANSACTION_FIELDS))


class CandidatePayload(BaseModel):
    """The normalized extraction supplied to citation verification."""

    model_config = ConfigDict(extra="forbid", strict=True)
    fields: list[CandidateField] = Field(max_length=max(map(len, DOCUMENT_FIELDS.values())))
    transactions: list[CandidateTransaction] = Field(max_length=MAX_TRANSACTIONS)


class CandidateResult(CandidatePayload):
    """Combine structured content with the provider-returned model identity."""

    model_version: str


class ReviewRequest(BaseModel):
    """An optimistic-concurrency review request from the local auditor."""

    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)
    decision: Literal["approved", "rejected", "needs_evidence"]
    reviewer: str = Field(min_length=1, max_length=100)
    note: str = Field(max_length=2000)
    expected_review_id: str | None


def validate_upload_metadata(document_type: str, filename: str, media_type: str) -> None:
    """Reject invalid document types, MIME types and path-like filenames."""
    if document_type not in DOCUMENT_FIELDS:
        raise IntakeError(400, "Choose invoice or bank_statement.")
    if media_type not in MIME_EXTENSIONS:
        raise IntakeError(415, "Upload a PDF, PNG, JPEG, CSV, JSON, or XLSX.")
    if (
        not 1 <= len(filename) <= 180
        or filename != filename.strip()
        or filename.startswith(".")
        or any(char in '/\\' or unicodedata.category(char) in {"Cc", "Cf", "Cs"} for char in filename)
    ):
        raise IntakeError(400, "Provide a valid filename without a path.")
    if not filename.lower().endswith(MIME_EXTENSIONS[media_type]):
        raise IntakeError(415, "The filename extension must match the upload type.")


def _normalized_text(text: str) -> str:
    """Normalize Unicode and whitespace in PDF text without changing word order."""
    return " ".join(unicodedata.normalize("NFKC", text).split())


def _pdf_pages(source: bytes) -> tuple[str | None, ...]:
    """Read bounded text by page and reject encrypted or active PDF content."""
    if not source.startswith(b"%PDF-") or not source.rstrip().endswith(b"%%EOF"):
        raise IntakeError(415, "The file does not have a valid PDF signature.")
    try:
        reader = PdfReader(io.BytesIO(source), strict=True)
        if reader.is_encrypted:
            raise IntakeError(422, "Upload a PDF without password protection.")
        catalog = reader.root_object
        declared_count = catalog["/Pages"].get("/Count")
        if isinstance(declared_count, int) and declared_count > MAX_PDF_PAGES:
            raise IntakeError(422, f"Upload a PDF with 1 to {MAX_PDF_PAGES} pages.")
        if not 1 <= len(reader.pages) <= MAX_PDF_PAGES:
            raise IntakeError(422, f"Upload a PDF with 1 to {MAX_PDF_PAGES} pages.")
        names = catalog.get("/Names")
        names = names.get_object() if names else None
        form = catalog.get("/AcroForm")
        form = form.get_object() if form else None
        opening = catalog.get("/OpenAction")
        opening_action = opening.get_object() if opening else None
        if (
            "/AA" in catalog
            or "/AF" in catalog
            or isinstance(names, DictionaryObject) and ("/JavaScript" in names or "/EmbeddedFiles" in names)
            or isinstance(form, DictionaryObject) and "/XFA" in form
            or isinstance(opening_action, DictionaryObject) and opening_action.get("/S") != "/GoTo"
        ):
            raise IntakeError(422, "Upload a PDF without active actions or attachments.")

        texts = []
        for page in reader.pages:
            if "/AA" in page or "/AF" in page:
                raise IntakeError(422, "Upload a PDF without active actions or attachments.")
            annotations = page.get("/Annots")
            for reference in annotations.get_object() if annotations else ():
                annotation = reference.get_object()
                action = annotation.get("/A")
                if (
                    "/AA" in annotation
                    or annotation.get("/Subtype") in {"/FileAttachment", "/RichMedia", "/Screen", "/Movie", "/Sound"}
                    or action and (
                        action.get_object().get("/S") in _ACTIVE_PDF_ACTIONS
                        or "/Next" in action.get_object()
                    )
                ):
                    raise IntakeError(422, "Upload a PDF without active actions or attachments.")
            text = page.extract_text()
            if len(text) > MAX_PAGE_TEXT:
                raise IntakeError(422, "A PDF page exceeds the supported text size.")
            texts.append(_normalized_text(text) or None)
        return tuple(texts)
    except IntakeError:
        raise
    except Exception:
        raise IntakeError(422, "The PDF could not be read.") from None


def _valid_dimensions(width: int, height: int) -> bool:
    """Bound image dimensions even when the encoded source is small."""
    return width > 0 and height > 0 and width * height <= MAX_IMAGE_PIXELS


def _valid_png(source: bytes) -> bool:
    """Check PNG framing, dimensions, checksums and the terminal chunk."""
    if not source.startswith(_PNG_SIGNATURE):
        return False
    offset = len(_PNG_SIGNATURE)
    has_pixels = False
    while offset + 12 <= len(source):
        length = int.from_bytes(source[offset:offset + 4], "big")
        chunk_end = offset + 8 + length
        if chunk_end + 4 > len(source):
            return False
        chunk = source[offset + 4:chunk_end]
        if zlib.crc32(chunk) != int.from_bytes(source[chunk_end:chunk_end + 4], "big"):
            return False

        chunk_type = chunk[:4]
        if offset == len(_PNG_SIGNATURE) and (
            chunk_type != b"IHDR" or length != 13 or not _valid_dimensions(
                int.from_bytes(chunk[4:8], "big"), int.from_bytes(chunk[8:12], "big")
            )
        ):
            return False
        if chunk_type == b"IDAT" and length:
            has_pixels = True
        if chunk_type == b"IEND":
            return has_pixels and length == 0 and chunk_end + 4 == len(source)
        offset = chunk_end + 4
    return False


def _valid_jpeg(source: bytes) -> bool:
    """Check JPEG marker framing, dimensions, scan start and terminal marker."""
    if not source.startswith(b"\xff\xd8") or not source.endswith(b"\xff\xd9"):
        return False
    offset = 2
    has_frame = False
    while offset + 4 < len(source):
        if source[offset] != 0xFF:
            return False
        while offset < len(source) and source[offset] == 0xFF:
            offset += 1
        if offset + 2 >= len(source):
            return False
        marker = source[offset]
        length = int.from_bytes(source[offset + 1:offset + 3], "big")
        end = offset + 1 + length
        if length < 2 or end >= len(source) - 2:
            return False
        if marker in _JPEG_FRAME_MARKERS:
            if length < 8 or not _valid_dimensions(
                int.from_bytes(source[offset + 6:offset + 8], "big"),
                int.from_bytes(source[offset + 4:offset + 6], "big"),
            ):
                return False
            has_frame = True
        if marker == 0xDA:
            return has_frame and length >= 6
        offset = end
    return False


def validate_upload(document_type: str, filename: str, media_type: str, source: bytes) -> Upload:
    """Validate the complete source and derive its stable, type-scoped identifier."""
    validate_upload_metadata(document_type, filename, media_type)
    if not source:
        raise IntakeError(400, "Choose a non-empty file.")
    if len(source) > MAX_SOURCE_BYTES:
        raise IntakeError(413, "The file exceeds the 8 MiB upload limit.")
    if media_type in STRUCTURED_MIME_TYPES:
        pages = ()
    elif media_type == "application/pdf":
        pages = _pdf_pages(source)
    else:
        valid = _valid_png(source) if media_type == "image/png" else _valid_jpeg(source)
        if not valid:
            raise IntakeError(415, "The file does not have a valid image signature and structure.")
        pages = (None,)
    digest = hashlib.sha256(source).hexdigest()
    document_id = hashlib.sha256(f"{document_type}:{digest}".encode("ascii")).hexdigest()
    return Upload(document_type, filename, media_type, source, pages, digest, document_id)


def _verified_fields(
    fields: list[CandidateField], keys: tuple[str, ...], page_texts: tuple[str | None, ...]
) -> list[dict]:
    """Accept only known keys and preserve values only with a scoped citation."""
    by_key = {field.key: field for field in fields}
    if by_key.keys() != set(keys) or len(fields) != len(keys):
        raise IntakeError(502, "Gemini returned unexpected extraction fields.")

    verified = []
    for key in keys:
        field = by_key[key]
        value, citation = field.value, field.citation
        if value is not None:
            if key.endswith("_minor"):
                if type(value) is not int or abs(value) > MAX_MINOR_UNITS:
                    raise IntakeError(502, "Gemini returned an invalid minor-unit amount.")
            elif not isinstance(value, str) or not value.strip():
                raise IntakeError(502, "Gemini returned an invalid field value.")
        match = None
        if value is not None and citation and 1 <= citation.page <= len(page_texts):
            page_text = page_texts[citation.page - 1]
            quote = _normalized_text(citation.text)
            if quote and (page_text is None or quote in page_text):
                match = {
                    "page": citation.page,
                    "text": citation.text.strip(),
                    "verification": "visual_review" if page_text is None else "text_match",
                }
        verified.append({"key": key, "value": value if match else None, "citation": match})
    return verified


def verify_extraction(upload: Upload, candidate: dict) -> dict:
    """Recheck the exact model, candidate shape and every citation before persistence."""
    try:
        result = CandidateResult.model_validate(candidate)
    except ValidationError:
        raise IntakeError(502, "Gemini returned an invalid extraction response.") from None
    if result.model_version not in (HYDROGEN_MODEL, GEMINI_LAST_FALLBACK_MODEL):
        raise IntakeError(502, "The provider did not confirm a supported Gemini extraction model.")
    if upload.document_type == "invoice" and result.transactions:
        raise IntakeError(502, "Gemini returned transactions for an invoice.")
    if len(result.transactions) == MAX_TRANSACTIONS:
        raise IntakeError(
            422,
            f"The extraction reached {MAX_TRANSACTIONS} transactions. Split this bank statement into smaller files.",
        )
    transactions = []
    for row in result.transactions:
        fields = _verified_fields(row.fields, TRANSACTION_FIELDS, upload.page_texts)
        if any(field["citation"] for field in fields):
            transactions.append({"fields": fields})
    return {
        "model_version": result.model_version,
        "fields": _verified_fields(
            result.fields, DOCUMENT_FIELDS[upload.document_type], upload.page_texts
        ),
        "transactions": transactions,
    }
