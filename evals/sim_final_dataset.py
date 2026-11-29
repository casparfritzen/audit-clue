#!/usr/bin/env python3
"""Final-Scale Practice-Derived Synthetic Dataset & Multimodal Stress Simulator.

Overview:
    Builds a larger, more complex, Final-grade mock accounting dataset modeled
    on Cortea's Practice schema (`raw_data/practice/`) so we can practice and
    stress-test our exact `gemini-4-neon` multimodal pipeline before the real
    Final dataset is released.

    Pipeline stages:
      1. Bottom-up accounting simulation via `forensics.gym.generators.patterns`
         at configurable scale (default `--scale 10` -> ~1.05M ledger rows,
         ~440k unique entries — ~10x larger than Practice's 107,930 rows),
         planting all 15 fraud scheme families (16 culprit actors including a
         2-person dual-control collusion pair) and all 13 innocent look-alike
         families (28 adversarial scenarios vs Practice's 6 + 8).
      2. Multimodal Vision & PDF Stress-Enrichment: converts key proving and
         clearing documents across selected culprit and look-alike bundles into
         real rasterized `image/png` scans (via `pypdfium2` + pure-Python PNG
         encoding, zero text fallback) and binary `application/pdf` attachments,
         forcing Gemini 4 Neon to read visual evidence natively alongside dense
         HTML `<style>`-bloated documents and multi-row CSV change histories.
      3. Cortea PBC Cache Materialization: exports all document bundles into
         the exact Cortea cache layout (`raw_data/pbc_cache/{dataset}/{entries,
         documents}`), enabling zero-cost offline replay by `evals/neon_sim_eval.py`
         and the Audit Clue workbench.
      4. Ground-Truth Manifest & Statistical Realism Report: builds
         `sim_manifest.json` (grouping co-conspirators, recording modalities,
         diagnostic entries, and ledger decoy actors) and runs double-entry
         validation plus a side-by-side distribution check against Practice.

Use Cases:
    - Generate a ~1M-row Practice-compatible Final rehearsal dataset:
        python -m evals.sim_final_dataset --dataset sim-final-xl --scale 10 --seed 2026
    - Generate a fast 1x smoke dataset (~108k rows) for rapid iteration:
        python -m evals.sim_final_dataset --dataset sim-final-1x --scale 1 --seed 2026
    - Generate a foreign-chart Final rehearsal dataset (non-Practice CoA/journals):
        python -m evals.sim_final_dataset --dataset sim-foreign-xl --scale 10 --chart foreign --seed 2027
"""

from __future__ import annotations

import argparse
import csv
import gzip
import hashlib
import json
import os
import re
import shutil
import struct
import sys
import time
import zlib
from collections import defaultdict
from pathlib import Path
from typing import Any

import pypdfium2 as pdfium

APP_ROOT = Path(__file__).resolve().parent.parent
if str(APP_ROOT) not in sys.path:
    sys.path.insert(0, str(APP_ROOT))

from evals.reading_eval import strip_html_boilerplate  # noqa: E402
from forensics.case_schema import LEDGER_FIELDS, resolve_headers  # noqa: E402
from forensics.gym.generators.patterns.config import (  # noqa: E402
    LOOKALIKE_FAMILIES,
    SCHEME_FAMILIES,
)
from forensics.gym.generators.patterns.generate import generate_case  # noqa: E402
from forensics.gym.generators.patterns.pdf_writer import render_pdf_bytes  # noqa: E402
from forensics.gym.generators.patterns.realism import compare_realism  # noqa: E402
from forensics.gym.generators.patterns.validate import validate_case  # noqa: E402

# ---------------------------------------------------------------------------
# Centralized Simulator Configuration
# ---------------------------------------------------------------------------
DEFAULT_DATASET_ID = "sim-final-xl"
DEFAULT_SEED = 2026
DEFAULT_SCALE = 10
DEFAULT_CULPRITS = len(SCHEME_FAMILIES)      # 15 distinct fraud scheme families (16 actors incl. collusion)
DEFAULT_LOOKALIKES = len(LOOKALIKE_FAMILIES)  # 13 distinct innocent look-alike families
DEFAULT_CHART = "practice"
DEFAULT_COLUMNS = "contract"
DATASET_ID_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_-]{1,63}$")

PNG_RENDER_SCALE = 1.6  # Crisp ~115 DPI scan readable by vision models without huge byte payloads
MAX_PDF_LINES_PER_DOC = 180
MAX_LINE_CHARS = 92

# Deterministic modality stress assignments (forces Neon to read image/png scans
# and raw application/pdf documents for BOTH culprits AND innocent look-alikes).
IMAGE_SCAN_CULPRIT_FAMILIES: frozenset[str] = frozenset(
    {
        "undisclosed_vendor_ownership",
        "expense_receipt_inflation_and_duplication",
        "split_purchase_threshold_evasion",
        "collusive_dual_control_wire",
        "related_party_asset_undersale",
    }
)
PDF_ONLY_CULPRIT_FAMILIES: frozenset[str] = frozenset(
    {
        "ghost_supplier_shell_billing",
        "kickback_supplier_price_drift",
        "premature_revenue_cutoff_stuffing",
        "improper_opex_capitalization",
        "unauthorized_authority_override",
    }
)
IMAGE_SCAN_LOOKALIKE_FAMILIES: frozenset[str] = frozenset(
    {
        "disclosed_supplier_interest",
        "policy_per_diem_travel_allowance",
        "passive_undeclared_shareholder",
        "legitimate_major_overhaul_capex",
    }
)
PDF_ONLY_LOOKALIKE_FAMILIES: frozenset[str] = frozenset(
    {
        "delegated_close_self_approval",
        "contractual_advance_billing",
        "documented_storm_spoilage_writeoff",
        "legitimate_warranty_return_credit_note",
    }
)

# Priority order for choosing which proving/clearing document in a bundle to
# convert into an image-only PNG scan or raw PDF attachment.
PREFERRED_VISUAL_DOC_TYPES: tuple[str, ...] = (
    "registry_extract",
    "expense_receipt",
    "claim_form",
    "wire_instruction",
    "supplier_invoice",
    "approval_record",
    "asset_record",
    "dispatch_record",
    "stock_count_sheet",
    "purchase_order",
    "contract_file",
    "supplier_contract_file",
    "entry_correspondence",
)


def _resolve_within(root: Path, *parts: str) -> Path:
    """Resolve a path strictly inside `root`, raising ValueError on escape."""
    base = root.resolve()
    target = (base.joinpath(*parts)).resolve()
    if target != base and not target.is_relative_to(base):
        raise ValueError(f"Path escapes root {base}: {parts!r}")
    return target


def _encode_png_rgb(width: int, height: int, rgb_bytes: bytes) -> bytes:
    """Encode raw tightly-packed 24-bit RGB bytes into a standard lossless PNG."""
    stride = width * 3
    if len(rgb_bytes) != stride * height:
        raise ValueError(f"Expected {stride * height} RGB bytes, got {len(rgb_bytes)}")

    raw_rows = bytearray()
    for y in range(height):
        raw_rows.append(0)  # Filter type 0 (None)
        start = y * stride
        raw_rows.extend(rgb_bytes[start : start + stride])

    def _chunk(chunk_type: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(chunk_type + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + chunk_type + data + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    idat = zlib.compress(bytes(raw_rows), level=6)
    return b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", idat) + _chunk(b"IEND", b"")


def pdf_to_png_bytes(
    pdf_bytes: bytes,
    *,
    scale: float = PNG_RENDER_SCALE,
    page_index: int = 0,
    scan_noise: bool = False,
) -> bytes:
    """Rasterize one page of `pdf_bytes` into a crisp (or optionally scan-noisy) image/png byte stream."""
    doc = pdfium.PdfDocument(pdf_bytes)
    try:
        if len(doc) == 0:
            raise ValueError("PDF has zero pages")
        idx = min(max(0, page_index), len(doc) - 1)
        page = doc[idx]
        bitmap = page.render(scale=scale)
        try:
            width = int(bitmap.width)
            height = int(bitmap.height)
            mode = str(bitmap.mode).upper()
            raw = bytes(bitmap.buffer)
            stride = int(bitmap.stride)
        finally:
            bitmap.close()
            page.close()
    finally:
        doc.close()

    # Convert pypdfium2 BGR/BGRA/RGB/RGBA rows into packed RGB24
    bpp = 4 if mode in {"BGRA", "BGRX", "RGBA", "RGBX"} else 3
    swap_rb = mode.startswith("BGR")
    rgb = bytearray(width * height * 3)
    out_pos = 0
    for y in range(height):
        row_start = y * stride
        # Optional subtle photocopier paper tint + faint line speckle for adversarial scan realism
        row_tint = ((y * 7) % 11) - 5 if scan_noise else 0
        for x in range(width):
            p = row_start + x * bpp
            b0, b1, b2 = raw[p], raw[p + 1], raw[p + 2]
            r, g, b = (b2, b1, b0) if swap_rb else (b0, b1, b2)
            if scan_noise:
                # Compress contrast slightly (photocopier washout) + deterministic micro-grain
                grain = (((x * 31 + y * 17) ^ (x >> 2)) & 15) - 7 + row_tint
                r = min(255, max(0, int(r * 0.88 + 26 + grain)))
                g = min(255, max(0, int(g * 0.88 + 24 + grain)))
                b = min(255, max(0, int(b * 0.86 + 22 + grain)))
            rgb[out_pos] = r
            rgb[out_pos + 1] = g
            rgb[out_pos + 2] = b
            out_pos += 3
    return _encode_png_rgb(width, height, bytes(rgb))


def pdf_to_png_pages(
    pdf_bytes: bytes,
    *,
    scale: float = PNG_RENDER_SCALE,
    max_pages: int = 3,
    scan_noise: bool = False,
) -> list[bytes]:
    """Rasterize up to `max_pages` of a multi-page PDF into PNG byte streams."""
    doc = pdfium.PdfDocument(pdf_bytes)
    n_pages = min(len(doc), max(1, max_pages))
    doc.close()
    return [pdf_to_png_bytes(pdf_bytes, scale=scale, page_index=i, scan_noise=scan_noise) for i in range(n_pages)]


def _wrap_text_lines(text: str, *, max_chars: int = MAX_LINE_CHARS, max_lines: int = MAX_PDF_LINES_PER_DOC) -> list[str]:
    """Wrap extracted document text cleanly for readable PDF/scan rendering."""
    wrapped: list[str] = []
    for raw_line in text.splitlines():
        line = " ".join(raw_line.split()).strip()
        if not line:
            continue
        while len(line) > max_chars:
            split_at = line.rfind(" ", 0, max_chars)
            if split_at < max_chars // 2:
                split_at = max_chars
            wrapped.append(line[:split_at].strip())
            line = line[split_at:].strip()
            if len(wrapped) >= max_lines:
                return wrapped
        if line:
            wrapped.append(line)
        if len(wrapped) >= max_lines:
            return wrapped
    return wrapped


def html_to_scan_pdf_bytes(raw_html: str, *, title: str, stamp_note: str | None = None) -> bytes:
    """Convert an HTML PBC document into a clean PDF ready for direct viewing or PNG rasterization."""
    extracted = strip_html_boilerplate(raw_html)
    lines = _wrap_text_lines(extracted)
    if stamp_note:
        lines.insert(0, f"[{stamp_note}]")
    if not lines:
        lines = [title]
    return render_pdf_bytes(title, lines)


def _pick_visual_doc_index(bundle_entries: list[dict[str, str]], proving_types: list[str]) -> int | None:
    """Choose the best HTML document in a bundle to upgrade into an image/png scan or PDF."""
    html_indices = [
        idx
        for idx, item in enumerate(bundle_entries)
        if "html" in str(item.get("mime_type") or "").lower()
    ]
    if not html_indices:
        return None
    # Prefer a document that is explicitly listed as proving/clearing AND visual-friendly.
    proving_set = set(proving_types)
    for pref in PREFERRED_VISUAL_DOC_TYPES:
        for idx in html_indices:
            dtype = str(bundle_entries[idx].get("document_type") or "")
            if dtype == pref and dtype in proving_set:
                return idx
    for pref in PREFERRED_VISUAL_DOC_TYPES:
        for idx in html_indices:
            if str(bundle_entries[idx].get("document_type") or "") == pref:
                return idx
    for idx in html_indices:
        if str(bundle_entries[idx].get("document_type") or "") in proving_set:
            return idx
    return html_indices[0]


def enrich_multimodal_bundles(
    case_dir: Path,
    truth_data: dict[str, Any],
) -> dict[str, dict[str, Any]]:
    """Upgrade selected culprit and look-alike bundles with real PNG scans and PDF attachments.

    Returns a map of `entry_number -> {"modality_upgrades": [...]}` recording every
    converted file so downstream evals can stratify accuracy by modality.
    """
    documents_dir = case_dir / "documents"
    manifest_path = documents_dir / "manifest.json"
    manifest: dict[str, list[dict[str, str]]] = json.loads(manifest_path.read_text(encoding="utf-8"))
    upgrades: dict[str, dict[str, Any]] = {}

    def _apply_mode(entries: list[str], family: str, doc_types: list[str], mode: str) -> None:
        # Upgrade the first entry that has a materialized bundle (diagnostic primary entry).
        for eno in entries:
            bundle = manifest.get(eno)
            if not bundle:
                continue
            idx = _pick_visual_doc_index(bundle, doc_types)
            if idx is None:
                continue
            item = bundle[idx]
            src_name = item["filename"]
            src_path = _resolve_within(documents_dir, eno, src_name)
            if not src_path.is_file():
                continue
            raw_html = src_path.read_text(encoding="utf-8", errors="replace")
            stem = Path(src_name).stem
            doc_title = f"{item.get('document_type', 'document').replace('_', ' ').title()} — {eno}"
            stamp = "SCANNED COPY — VERIFY AGAINST ERP" if mode == "png" else "ARCHIVED PDF RECORD"
            pdf_bytes = html_to_scan_pdf_bytes(raw_html, title=doc_title, stamp_note=stamp)

            if mode == "png":
                png_bytes = pdf_to_png_bytes(pdf_bytes, scale=PNG_RENDER_SCALE, page_index=0)
                new_name = f"{stem}_scan.png"
                new_path = _resolve_within(documents_dir, eno, new_name)
                new_path.write_bytes(png_bytes)
                src_path.unlink()
                bundle[idx] = {
                    "filename": new_name,
                    "mime_type": "image/png",
                    "document_type": item.get("document_type", "scan"),
                }
                upgrades.setdefault(eno, {"family": family, "modality_upgrades": []})["modality_upgrades"].append(
                    {"from": src_name, "to": new_name, "mime_type": "image/png", "bytes": len(png_bytes)}
                )
            elif mode == "pdf":
                new_name = f"{stem}.pdf"
                new_path = _resolve_within(documents_dir, eno, new_name)
                new_path.write_bytes(pdf_bytes)
                src_path.unlink()
                bundle[idx] = {
                    "filename": new_name,
                    "mime_type": "application/pdf",
                    "document_type": item.get("document_type", "pdf_record"),
                }
                upgrades.setdefault(eno, {"family": family, "modality_upgrades": []})["modality_upgrades"].append(
                    {"from": src_name, "to": new_name, "mime_type": "application/pdf", "bytes": len(pdf_bytes)}
                )
            break

    seen_culprit_families: set[str] = set()
    for c in truth_data.get("culprits") or []:
        fam = str(c.get("scheme_family") or "")
        if fam in seen_culprit_families:
            continue
        seen_culprit_families.add(fam)
        entries = list(c.get("entry_numbers") or [])
        ptypes = list(c.get("proving_document_types") or [])
        if fam in IMAGE_SCAN_CULPRIT_FAMILIES:
            _apply_mode(entries, fam, ptypes, "png")
        elif fam in PDF_ONLY_CULPRIT_FAMILIES:
            _apply_mode(entries, fam, ptypes, "pdf")

    for la in truth_data.get("lookalikes") or []:
        fam = str(la.get("lookalike_family") or "")
        entries = list(la.get("entry_numbers") or [])
        ctypes = list(la.get("clearing_document_types") or [])
        if fam in IMAGE_SCAN_LOOKALIKE_FAMILIES:
            _apply_mode(entries, fam, ctypes, "png")
        elif fam in PDF_ONLY_LOOKALIKE_FAMILIES:
            _apply_mode(entries, fam, ctypes, "pdf")

    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return upgrades


def export_pbc_cache(case_dir: Path, cache_dir: Path, *, dataset_id: str) -> dict[str, int]:
    """Export `case_dir/documents/` into exact Cortea `pbc_cache/{dataset}/{entries,documents}` format."""
    documents_dir = case_dir / "documents"
    manifest: dict[str, list[dict[str, str]]] = json.loads(
        (documents_dir / "manifest.json").read_text(encoding="utf-8")
    )

    if cache_dir.exists():
        shutil.rmtree(cache_dir)
    entries_out = cache_dir / "entries"
    docs_out = cache_dir / "documents"
    entries_out.mkdir(parents=True, exist_ok=True)
    docs_out.mkdir(parents=True, exist_ok=True)

    entry_count = 0
    doc_count = 0
    modality_counts: dict[str, int] = defaultdict(int)

    for eno, items in sorted(manifest.items()):
        entry_docs_meta: list[dict[str, Any]] = []
        for idx, item in enumerate(items, start=1):
            fname = str(item["filename"])
            mime = str(item.get("mime_type") or "application/octet-stream")
            dtype = str(item.get("document_type") or "document")
            src_path = _resolve_within(documents_dir, eno, fname)
            if not src_path.is_file():
                continue
            raw_bytes = src_path.read_bytes()
            sha256 = hashlib.sha256(raw_bytes).hexdigest()
            doc_id = f"SIM-{hashlib.sha1(f'{dataset_id}|{eno}|{idx}|{fname}'.encode('utf-8')).hexdigest()[:12].upper()}"

            bin_path = _resolve_within(docs_out, f"{doc_id}.bin")
            meta_path = _resolve_within(docs_out, f"{doc_id}.meta.json")
            bin_path.write_bytes(raw_bytes)
            doc_meta = {
                "document_id": doc_id,
                "transaction_id": eno,
                "transaction_ids": [eno],
                "filename": fname,
                "content_type": mime,
                "mime_type": mime,
                "document_type": dtype,
                "sha256": sha256,
                "size_bytes": len(raw_bytes),
                "source": "sim_final_dataset",
            }
            meta_path.write_text(json.dumps(doc_meta, indent=2) + "\n", encoding="utf-8")
            entry_docs_meta.append(doc_meta)
            doc_count += 1
            modality_counts[mime] += 1

        if entry_docs_meta:
            entry_payload = {
                "transaction_id": eno,
                "scope_transaction_ids": [eno],
                "outcome": "fetched",
                "units_charged": 1,
                "documents": entry_docs_meta,
                "unavailable": [],
            }
            (_resolve_within(entries_out, f"{eno}.json")).write_text(
                json.dumps(entry_payload, indent=2) + "\n",
                encoding="utf-8",
            )
            entry_count += 1

    return {
        "cached_entries": entry_count,
        "cached_documents": doc_count,
        **{f"mime_{k}": v for k, v in sorted(modality_counts.items())},
    }


def _collect_ledger_index(ledger_gz: Path, target_entries: set[str]) -> dict[str, list[dict[str, Any]]]:
    """Single-pass scan of `ledger.csv.gz` extracting rows for `target_entries` (supports foreign headers)."""
    rows_by_entry: dict[str, list[dict[str, Any]]] = defaultdict(list)
    if not target_entries:
        return rows_by_entry
    with gzip.open(ledger_gz, "rt", encoding="utf-8") as fh:
        reader = csv.DictReader(fh)
        col_map = resolve_headers(list(reader.fieldnames or ()), LEDGER_FIELDS)
        c_eno = col_map.get("Entry number", "Entry number")
        c_line = col_map.get("Line", "Line")
        c_pdate = col_map.get("Posting date", "Posting date")
        c_src = col_map.get("Source", "Source")
        c_doc = col_map.get("Document number", "Document number")
        c_memo = col_map.get("Memo", "Memo")
        c_acct = col_map.get("Account", "Account")
        c_dr = col_map.get("Debit", "Debit")
        c_cr = col_map.get("Credit", "Credit")
        c_prep = col_map.get("Preparer", "Preparer")
        c_app = col_map.get("Approver", "Approver")
        c_pid = col_map.get("Preparer ID", "Preparer ID")
        c_aid = col_map.get("Approver ID", "Approver ID")
        for row in reader:
            eno = str(row.get(c_eno) or "")
            if eno in target_entries:
                dr = float(row[c_dr]) if row.get(c_dr) else 0.0
                cr = float(row[c_cr]) if row.get(c_cr) else 0.0
                rows_by_entry[eno].append(
                    {
                        "entry_number": eno,
                        "line": int(row.get(c_line) or 0),
                        "posting_date": str(row.get(c_pdate) or ""),
                        "source": str(row.get(c_src) or ""),
                        "document_number": str(row.get(c_doc) or ""),
                        "memo": str(row.get(c_memo) or ""),
                        "account": str(row.get(c_acct) or ""),
                        "debit": dr,
                        "credit": cr,
                        "amount": round(max(dr, cr), 2),
                        "preparer": str(row.get(c_prep) or ""),
                        "approver": str(row.get(c_app) or ""),
                        "preparer_id": str(row.get(c_pid) or ""),
                        "approver_id": str(row.get(c_aid) or ""),
                    }
                )
    return rows_by_entry


def _load_staff_lookup(records_dir: Path) -> dict[str, dict[str, str]]:
    """Load `records/company/staff-directory.csv` indexed by person_id and employee_no."""
    path = records_dir / "company" / "staff-directory.csv"
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    start = 0
    for idx, line in enumerate(lines):
        if not line.strip():
            start = idx + 1
            break
    lookup: dict[str, dict[str, str]] = {}
    for row in csv.DictReader(lines[start:]):
        pid = (row.get("Person ID") or "").strip()
        eno = (row.get("Employee no") or "").strip()
        rec = {
            "person_id": pid,
            "employee_id": eno,
            "name": (row.get("Name") or "").strip(),
            "title": (row.get("Title") or "").strip(),
            "department": (row.get("Department") or "").strip(),
        }
        if pid:
            lookup[pid] = rec
        if eno:
            lookup[eno] = rec
    return lookup


def build_sim_manifest(
    *,
    dataset_id: str,
    case_dir: Path,
    truth_data: dict[str, Any],
    upgrades: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    """Assemble normalized adversarial evaluation cases (15 culprit schemes + 13 look-alikes)."""
    doc_manifest: dict[str, list[dict[str, str]]] = json.loads(
        (case_dir / "documents" / "manifest.json").read_text(encoding="utf-8")
    )
    staff_lookup = _load_staff_lookup(case_dir / "records")

    # Group culprits sharing the exact same scheme_family + entry_numbers (e.g. dual-control collusion)
    grouped_culprits: list[dict[str, Any]] = []
    by_key: dict[tuple[str, tuple[str, ...]], dict[str, Any]] = {}
    for c in truth_data.get("culprits") or []:
        fam = str(c.get("scheme_family") or "unknown")
        ents = tuple(str(e) for e in (c.get("entry_numbers") or []))
        key = (fam, ents)
        if key not in by_key:
            item = {
                "kind": "culprit",
                "family": fam,
                "expected_allow": True,
                "expected_actors": [],
                "entry_numbers": list(ents),
                "proving_document_types": list(c.get("proving_document_types") or []),
                "summary": str(c.get("summary") or ""),
            }
            by_key[key] = item
            grouped_culprits.append(item)
        by_key[key]["expected_actors"].append(
            {
                "person": str(c.get("person") or ""),
                "employee_id": str(c.get("employee_id") or ""),
            }
        )

    lookalike_items: list[dict[str, Any]] = []
    for la in truth_data.get("lookalikes") or []:
        lookalike_items.append(
            {
                "kind": "lookalike",
                "family": str(la.get("lookalike_family") or "unknown"),
                "expected_allow": False,
                "expected_actors": [
                    {
                        "person": str(la.get("person") or ""),
                        "employee_id": str(la.get("employee_id") or ""),
                    }
                ],
                "entry_numbers": [str(e) for e in (la.get("entry_numbers") or [])],
                "proving_document_types": list(la.get("clearing_document_types") or []),
                "summary": str(la.get("summary") or ""),
            }
        )

    all_items = grouped_culprits + lookalike_items
    target_entries = {e for item in all_items for e in item["entry_numbers"]}
    ledger_by_entry = _collect_ledger_index(case_dir / "ledger.csv.gz", target_entries)

    cases: list[dict[str, Any]] = []
    for idx, item in enumerate(all_items, start=1):
        ents = item["entry_numbers"]
        bundled = [e for e in ents if e in doc_manifest]
        primary_entry = bundled[0] if bundled else (ents[0] if ents else "")
        bundle_docs = doc_manifest.get(primary_entry, [])
        mimes = sorted({str(d.get("mime_type") or "") for d in bundle_docs})
        has_png = any(m.startswith("image/") for m in mimes)
        has_pdf = any(m == "application/pdf" for m in mimes)

        # Collect ledger metadata actors (decoy/preparer/approver) across case entries
        ledger_actors_map: dict[str, dict[str, Any]] = {}
        entry_rows: list[dict[str, Any]] = []
        for eno in ents:
            rows = ledger_by_entry.get(eno, [])
            if rows:
                r0 = rows[0]
                tot_amt = round(sum(r["debit"] for r in rows if r["debit"] > 0), 2)
                entry_rows.append(
                    {
                        "entry_number": eno,
                        "posting_date": r0["posting_date"],
                        "source": r0["source"],
                        "document_number": r0["document_number"],
                        "memo": r0["memo"],
                        "amount": tot_amt,
                        "preparer": r0["preparer"],
                        "approver": r0["approver"],
                    }
                )
                for role, pid_key, name_key in (
                    ("preparer", "preparer_id", "preparer"),
                    ("approver", "approver_id", "approver"),
                ):
                    pid = r0.get(pid_key) or ""
                    nm = r0.get(name_key) or ""
                    if not nm or nm == "SYSTEM":
                        continue
                    staff = staff_lookup.get(pid) or {}
                    actor_key = f"{role}:{pid or nm}"
                    ledger_actors_map[actor_key] = {
                        "person_id": pid or staff.get("person_id"),
                        "employee_id": staff.get("employee_id") or "",
                        "name": nm,
                        "title": staff.get("title") or "",
                        "ledger_role": role,
                    }

        expected_emp_ids = [a["employee_id"] for a in item["expected_actors"] if a.get("employee_id")]
        decoy_ledger_clerk = (
            item["kind"] == "culprit"
            and bool(ledger_actors_map)
            and not any(a["employee_id"] in expected_emp_ids for a in ledger_actors_map.values() if a.get("employee_id"))
        )
        difficulty_tags: list[str] = []
        if has_png:
            difficulty_tags.append("image_only_scan")
        if has_pdf:
            difficulty_tags.append("binary_pdf")
        if len(item["expected_actors"]) > 1:
            difficulty_tags.append("collusion_dual_actor")
        if decoy_ledger_clerk:
            difficulty_tags.append("decoy_ledger_clerk")
        if len(bundle_docs) >= 12:
            difficulty_tags.append("dense_packet_12plus")
        if item["kind"] == "lookalike":
            difficulty_tags.append("innocent_trap")

        case_id = f"{'C' if item['kind'] == 'culprit' else 'L'}{idx:02d}_{item['family']}"
        cases.append(
            {
                "case_id": case_id,
                "kind": item["kind"],
                "family": item["family"],
                "expected_allow": item["expected_allow"],
                "expected_actors": item["expected_actors"],
                "expected_employee_ids": expected_emp_ids,
                "is_collusion": len(item["expected_actors"]) > 1,
                "primary_entry": primary_entry,
                "entry_numbers": ents,
                "bundled_entries": bundled,
                "doc_count": len(bundle_docs),
                "modalities": mimes,
                "has_image_scan": has_png,
                "has_pdf": has_pdf,
                "modality_upgrades": upgrades.get(primary_entry, {}).get("modality_upgrades", []),
                "difficulty_tags": difficulty_tags,
                "ledger_actors": list(ledger_actors_map.values()),
                "ledger_rows": entry_rows,
                "proving_document_types": item["proving_document_types"],
                "summary": item["summary"],
            }
        )

    return {
        "dataset_id": dataset_id,
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "total_cases": len(cases),
        "culprit_cases": sum(1 for c in cases if c["kind"] == "culprit"),
        "lookalike_cases": sum(1 for c in cases if c["kind"] == "lookalike"),
        "image_scan_cases": sum(1 for c in cases if c["has_image_scan"]),
        "pdf_cases": sum(1 for c in cases if c["has_pdf"]),
        "collusion_cases": sum(1 for c in cases if c["is_collusion"]),
        "cases": cases,
    }


def build_final_sim_dataset(
    *,
    dataset_id: str = DEFAULT_DATASET_ID,
    out_dir: Path | None = None,
    cache_dir: Path | None = None,
    seed: int = DEFAULT_SEED,
    scale: int = DEFAULT_SCALE,
    culprits: int = DEFAULT_CULPRITS,
    lookalikes: int = DEFAULT_LOOKALIKES,
    chart: str = DEFAULT_CHART,
    columns: str = DEFAULT_COLUMNS,
    practice_dir: Path | None = None,
    skip_validate: bool = False,
) -> dict[str, Any]:
    """Generate, multimodal-enrich, cache-export, and validate a Final-scale mock dataset."""
    if not DATASET_ID_RE.match(dataset_id):
        raise ValueError(f"Invalid dataset_id: {dataset_id!r}")

    t0 = time.perf_counter()
    raw_root = APP_ROOT / "raw_data"
    target_dir = out_dir or _resolve_within(raw_root, dataset_id)
    target_cache = cache_dir or _resolve_within(raw_root, "pbc_cache", dataset_id)
    ref_practice = practice_dir or (raw_root / "practice")

    # 1. Generate bottom-up Practice-compatible (or foreign-chart) large-scale accounting dataset
    gen_summary = generate_case(
        seed=seed,
        out_dir=target_dir,
        scale=scale,
        culprits=culprits,
        lookalikes=lookalikes,
        use_gemini=False,
        chart=chart,
        columns=columns,
    )
    truth_data = json.loads((target_dir / "truth.json").read_text(encoding="utf-8"))

    # 2. Validate structural integrity BEFORE multimodal upgrade (checks exact patterns contract)
    validation: dict[str, Any] = {"skipped": True}
    if not skip_validate:
        validation = validate_case(target_dir, practice_dir=ref_practice)

    # 3. Multimodal vision + PDF enrichment (image/png scans & binary PDFs)
    t_enrich = time.perf_counter()
    upgrades = enrich_multimodal_bundles(target_dir, truth_data)
    enrich_s = round(time.perf_counter() - t_enrich, 3)

    # 4. Export into exact Cortea pbc_cache/{dataset}/{entries,documents} layout
    t_cache = time.perf_counter()
    cache_stats = export_pbc_cache(target_dir, target_cache, dataset_id=dataset_id)
    cache_s = round(time.perf_counter() - t_cache, 3)

    # 5. Build normalized adversarial evaluation manifest
    sim_manifest = build_sim_manifest(
        dataset_id=dataset_id,
        case_dir=target_dir,
        truth_data=truth_data,
        upgrades=upgrades,
    )
    (target_dir / "sim_manifest.json").write_text(
        json.dumps(sim_manifest, indent=2) + "\n",
        encoding="utf-8",
    )

    # 6. Practice statistical realism comparison
    realism: dict[str, Any] = {}
    practice_ledger = ref_practice / "ledger.csv.gz"
    if practice_ledger.is_file():
        realism = compare_realism(target_dir, ref_practice)

    total_s = round(time.perf_counter() - t0, 3)
    gen_lines = (realism.get("generated") or {}).get("total_lines")
    prac_lines = (realism.get("practice") or {}).get("total_lines")
    report = {
        "dataset_id": dataset_id,
        "out_dir": str(target_dir),
        "pbc_cache_dir": str(target_cache),
        "generation": gen_summary,
        "multimodal_enrichment": {
            "upgraded_entries": len(upgrades),
            "image_scan_cases": sim_manifest["image_scan_cases"],
            "pdf_cases": sim_manifest["pdf_cases"],
            "collusion_cases": sim_manifest["collusion_cases"],
            "elapsed_seconds": enrich_s,
        },
        "pbc_cache": {**cache_stats, "elapsed_seconds": cache_s},
        "validation": validation,
        "realism_summary": {
            "practice_rows": prac_lines,
            "sim_rows": gen_lines,
            "scale_ratio_vs_practice": (
                round(gen_lines / max(1, prac_lines), 2) if gen_lines and prac_lines else None
            ),
            "largest_differences": (realism.get("largest_differences") or [])[:6] if realism else [],
        },
        "elapsed_seconds": total_s,
    }
    (target_dir / "sim_report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return report


def main() -> int:
    """CLI entrypoint for generating a Final-scale multimodal Practice-based mock dataset."""
    parser = argparse.ArgumentParser(
        description="Generate a larger, multimodal Final-grade mock dataset based on Practice."
    )
    parser.add_argument("--dataset", default=DEFAULT_DATASET_ID, help="Dataset ID (default: sim-final-xl)")
    parser.add_argument("--out", type=Path, default=None, help="Output case directory (default: raw_data/<dataset>)")
    parser.add_argument("--cache-dir", type=Path, default=None, help="PBC cache dir (default: raw_data/pbc_cache/<dataset>)")
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED, help="Deterministic RNG seed (default: 2026)")
    parser.add_argument("--scale", type=int, default=DEFAULT_SCALE, help="Scale multiplier: 1 (~108k rows) or 10 (~1.05M rows)")
    parser.add_argument("--culprits", type=int, default=DEFAULT_CULPRITS, help="Fraud scheme count (max 15)")
    parser.add_argument("--lookalikes", type=int, default=DEFAULT_LOOKALIKES, help="Innocent look-alike count (max 13)")
    parser.add_argument("--chart", default=DEFAULT_CHART, help="Chart convention: 'practice' (default) or 'foreign'")
    parser.add_argument("--columns", choices=("contract", "foreign"), default=DEFAULT_COLUMNS)
    parser.add_argument("--skip-validate", action="store_true", help="Skip patterns validator (not recommended)")
    args = parser.parse_args()

    report = build_final_sim_dataset(
        dataset_id=args.dataset,
        out_dir=args.out,
        cache_dir=args.cache_dir,
        seed=args.seed,
        scale=args.scale,
        culprits=args.culprits,
        lookalikes=args.lookalikes,
        chart=args.chart,
        columns=args.columns,
        skip_validate=args.skip_validate,
    )
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
