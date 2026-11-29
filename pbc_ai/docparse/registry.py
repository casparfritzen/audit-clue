"""Unified document-type dispatcher for Cortea PBC document parsing.

Overview:
    Routes raw or cached PBC document dicts (`filename`, `mime_type`,
    `raw_bytes`/`local_path`/`text`, `document_id`, `transaction_id`) to the
    exact deterministic parser for that document type and format (CSV, HTML,
    or text-layer PDF via `pypdf`). Reports honest `parse_status`
    (`full`, `partial`, `failed`) and `unparsed_fragments`.

Use Cases:
    - Parsing a single document or an entire entry bundle with one call:
      `parse_document(doc)` / `parse_bundle(documents)`.
    - Accepting the exact document dict layout used by `accusation_gate.py`,
      `gemini_verifier.py`, and `practice_loop.py`, or loading directly from
      cached `doc-*.meta.json` / `doc-*.bin` pairs.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from .html_utils import extract_pdf_text
from .parsers_csv import CSV_PARSERS
from .parsers_html_ops import (
    parse_account_holder_html,
    parse_approval_record_html,
    parse_claim_form_html,
    parse_contract_file_html,
    parse_contract_file_pdf,
    parse_entry_correspondence_html,
    parse_expense_receipt_html,
    parse_expense_receipt_pdf,
    parse_payee_setup_html,
    parse_personnel_file_html,
    parse_registry_extract_html,
    parse_registry_extract_pdf,
)
from .parsers_html_trans import (
    parse_ap_voucher_html,
    parse_asset_record_html,
    parse_credit_note_html,
    parse_customer_invoice_html,
    parse_customer_invoice_pdf,
    parse_goods_receipt_html,
    parse_payment_confirmation_html,
    parse_payment_confirmation_pdf,
    parse_payment_instruction_html,
    parse_purchase_order_html,
    parse_purchase_order_pdf,
    parse_sales_order_html,
    parse_stock_count_sheet_html,
    parse_supplier_invoice_html,
    parse_supplier_invoice_pdf,
    parse_wire_instruction_html,
    parse_wire_instruction_pdf,
)
from .types import ParseStatus, ParsedDocument

HTML_PARSERS: dict[str, Any] = {
    "entry_correspondence": parse_entry_correspondence_html,
    "payee_setup": parse_payee_setup_html,
    "account_holder": parse_account_holder_html,
    "registry_extract": parse_registry_extract_html,
    "approval_record": parse_approval_record_html,
    "claim_form": parse_claim_form_html,
    "personnel_file": parse_personnel_file_html,
    "expense_receipt": parse_expense_receipt_html,
    "contract_file": lambda txt: parse_contract_file_html(txt, party_kind="customer"),
    "supplier_contract_file": lambda txt: parse_contract_file_html(txt, party_kind="supplier"),
    "wire_instruction": parse_wire_instruction_html,
    "ap_voucher": parse_ap_voucher_html,
    "goods_receipt": parse_goods_receipt_html,
    "payment_confirmation": parse_payment_confirmation_html,
    "payment_instruction": parse_payment_instruction_html,
    "purchase_order": parse_purchase_order_html,
    "supplier_invoice": parse_supplier_invoice_html,
    "customer_invoice": parse_customer_invoice_html,
    "sales_order": parse_sales_order_html,
    "asset_record": parse_asset_record_html,
    "credit_note": parse_credit_note_html,
    "stock_count_sheet": parse_stock_count_sheet_html,
}

PDF_PARSERS: dict[str, Any] = {
    "registry_extract": parse_registry_extract_pdf,
    "wire_instruction": parse_wire_instruction_pdf,
    "payment_confirmation": parse_payment_confirmation_pdf,
    "purchase_order": parse_purchase_order_pdf,
    "supplier_invoice": parse_supplier_invoice_pdf,
    "customer_invoice": parse_customer_invoice_pdf,
    "expense_receipt": parse_expense_receipt_pdf,
    "contract_file": lambda txt: parse_contract_file_pdf(txt, party_kind="customer"),
    "supplier_contract_file": lambda txt: parse_contract_file_pdf(txt, party_kind="supplier"),
}

SUPPORTED_DOC_TYPES: frozenset[str] = frozenset(CSV_PARSERS) | frozenset(HTML_PARSERS) | frozenset(PDF_PARSERS)


def infer_doc_type(filename: str) -> str:
    """Extract the canonical document type prefix before the first hyphen in a filename."""
    stem = Path(filename or "").stem
    if "-" in stem:
        return stem.split("-", 1)[0].strip().lower()
    return stem.strip().lower()


def _infer_mime_type(filename: str, explicit_mime: str | None) -> str:
    """Resolve MIME type from explicit metadata or filename extension."""
    if explicit_mime:
        cleaned = str(explicit_mime).split(";", 1)[0].strip().lower()
        if cleaned:
            return cleaned
    ext = Path(filename or "").suffix.lower()
    return {
        ".csv": "text/csv",
        ".html": "text/html",
        ".htm": "text/html",
        ".pdf": "application/pdf",
        ".txt": "text/plain",
    }.get(ext, "application/octet-stream")


def _load_doc_payload(doc: dict[str, Any]) -> tuple[bytes | None, str | None]:
    """Read `(raw_bytes, raw_text)` from a document dict or its `local_path`."""
    raw_bytes: bytes | None = None
    for key in ("content_bytes", "raw_bytes", "bytes_data"):
        val = doc.get(key)
        if isinstance(val, (bytes, bytearray)):
            raw_bytes = bytes(val)
            break

    if raw_bytes is None:
        local_path = doc.get("local_path") or doc.get("path")
        if local_path:
            p = Path(str(local_path))
            if p.is_file():
                raw_bytes = p.read_bytes()

    raw_text: str | None = None
    for key in ("raw_text", "html", "csv_text", "content", "text"):
        val = doc.get(key)
        if isinstance(val, str) and val.strip():
            raw_text = val
            break

    return raw_bytes, raw_text


def load_cached_document(meta_path: Path) -> dict[str, Any]:
    """Load a cached Cortea `doc-*.meta.json` + sibling `.bin` into a standard doc dict."""
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    bin_path = meta_path.with_name(meta_path.name.replace(".meta.json", ".bin"))
    doc: dict[str, Any] = {
        "document_id": meta.get("document_id") or meta_path.name.replace(".meta.json", ""),
        "filename": meta.get("filename") or bin_path.name,
        "mime_type": meta.get("mime_type") or "",
        "transaction_id": meta.get("transaction_id"),
        "local_path": str(bin_path),
    }
    if bin_path.is_file():
        doc["raw_bytes"] = bin_path.read_bytes()
    return doc


def parse_document(doc: dict[str, Any] | Path) -> ParsedDocument:
    """Parse one PBC document into a typed `ParsedDocument` envelope.

    Accepts either a `Path` to a `.meta.json` file or a document dictionary
    carrying `filename`, `mime_type`, `document_id`, `transaction_id`, and
    payload (`raw_bytes`, `local_path`, or `text`/`content`).
    """
    if isinstance(doc, Path):
        if doc.name.endswith(".meta.json"):
            doc = load_cached_document(doc)
        else:
            doc = {
                "document_id": doc.stem,
                "filename": doc.name,
                "local_path": str(doc),
            }

    doc_id = str(doc.get("document_id") or "")
    filename = str(doc.get("filename") or doc_id or "unknown")
    mime_type = _infer_mime_type(filename, doc.get("mime_type") or doc.get("content_type"))
    tx_id = str(doc["transaction_id"]) if doc.get("transaction_id") else None
    doc_type = str(doc.get("doc_type") or infer_doc_type(filename)).lower()

    raw_bytes, raw_text = _load_doc_payload(doc)

    try:
        if mime_type == "text/csv":
            parser = CSV_PARSERS.get(doc_type)
            if parser is None:
                return ParsedDocument(
                    doc_type=doc_type,
                    document_id=doc_id,
                    filename=filename,
                    mime_type=mime_type,
                    transaction_id=tx_id,
                    parse_status="failed",
                    error=f"unsupported_csv_doc_type:{doc_type}",
                )
            text = raw_text if raw_text is not None else (raw_bytes.decode("utf-8", errors="replace") if raw_bytes else "")
            if not text.strip():
                return ParsedDocument(
                    doc_type=doc_type,
                    document_id=doc_id,
                    filename=filename,
                    mime_type=mime_type,
                    transaction_id=tx_id,
                    parse_status="failed",
                    error="empty_csv_payload",
                )
            record, unparsed = parser(text)
            status: ParseStatus = "full" if not unparsed else "partial"
            return ParsedDocument(
                doc_type=doc_type,
                document_id=doc_id,
                filename=filename,
                mime_type=mime_type,
                transaction_id=tx_id,
                parse_status=status,
                record=record,
                unparsed_fragments=unparsed,
            )

        if mime_type == "text/html":
            parser = HTML_PARSERS.get(doc_type)
            if parser is None:
                return ParsedDocument(
                    doc_type=doc_type,
                    document_id=doc_id,
                    filename=filename,
                    mime_type=mime_type,
                    transaction_id=tx_id,
                    parse_status="failed",
                    error=f"unsupported_html_doc_type:{doc_type}",
                )
            text = raw_text if raw_text is not None else (raw_bytes.decode("utf-8", errors="replace") if raw_bytes else "")
            if not text.strip():
                return ParsedDocument(
                    doc_type=doc_type,
                    document_id=doc_id,
                    filename=filename,
                    mime_type=mime_type,
                    transaction_id=tx_id,
                    parse_status="failed",
                    error="empty_html_payload",
                )
            record, unparsed = parser(text)
            status = "full" if not unparsed else "partial"
            return ParsedDocument(
                doc_type=doc_type,
                document_id=doc_id,
                filename=filename,
                mime_type=mime_type,
                transaction_id=tx_id,
                parse_status=status,
                record=record,
                unparsed_fragments=unparsed,
            )

        if mime_type == "application/pdf":
            parser = PDF_PARSERS.get(doc_type)
            if parser is None:
                return ParsedDocument(
                    doc_type=doc_type,
                    document_id=doc_id,
                    filename=filename,
                    mime_type=mime_type,
                    transaction_id=tx_id,
                    parse_status="failed",
                    error=f"unsupported_pdf_doc_type:{doc_type}",
                )
            if raw_bytes is not None:
                pdf_text, pages, img_count = extract_pdf_text(raw_bytes)
            else:
                pdf_text, pages, img_count = (raw_text or ""), 1, 0
            if not pdf_text.strip():
                reason = (
                    f"image_only_pdf_no_text_layer(pages={pages},images={img_count})"
                    if img_count > 0
                    else "empty_pdf_text_layer"
                )
                return ParsedDocument(
                    doc_type=doc_type,
                    document_id=doc_id,
                    filename=filename,
                    mime_type=mime_type,
                    transaction_id=tx_id,
                    parse_status="failed",
                    error=reason,
                )
            record, unparsed = parser(pdf_text)
            status = "full" if not unparsed else "partial"
            return ParsedDocument(
                doc_type=doc_type,
                document_id=doc_id,
                filename=filename,
                mime_type=mime_type,
                transaction_id=tx_id,
                parse_status=status,
                record=record,
                unparsed_fragments=unparsed,
            )

        return ParsedDocument(
            doc_type=doc_type,
            document_id=doc_id,
            filename=filename,
            mime_type=mime_type,
            transaction_id=tx_id,
            parse_status="failed",
            error=f"unsupported_mime_type:{mime_type}",
        )
    except Exception as exc:
        return ParsedDocument(
            doc_type=doc_type,
            document_id=doc_id,
            filename=filename,
            mime_type=mime_type,
            transaction_id=tx_id,
            parse_status="failed",
            error=f"parser_exception:{type(exc).__name__}:{exc}",
        )


def parse_bundle(documents: Sequence[dict[str, Any] | Path | ParsedDocument]) -> list[ParsedDocument]:
    """Parse a sequence of PBC documents (passing already-parsed `ParsedDocument` objects through)."""
    parsed: list[ParsedDocument] = []
    for doc in documents:
        if isinstance(doc, ParsedDocument):
            parsed.append(doc)
        else:
            parsed.append(parse_document(doc))
    return parsed
