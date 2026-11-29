"""Render Practice-style evidence bundles with safe HTML, CSV metadata, and text PDFs."""

from __future__ import annotations

import csv
from html import escape
from pathlib import Path

from . import config as cfg
from .ledger import Case, Entry
from .scenarios import Evidence, Packet


def write_csv(path: Path, metadata: tuple, columns: tuple, rows: tuple | list) -> None:
    """Write metadata rows, their blank separator, and the CSV table."""
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerows(metadata)
        writer.writerow(())
        writer.writerow(columns)
        writer.writerows(rows)


def write_html(path: Path, title: str, labels: tuple, columns: tuple = (), rows: tuple = ()) -> None:
    """Render escaped labels and tabular evidence in a standalone page."""
    parts = [
        '<!doctype html><html lang="en"><meta charset="utf-8">',
        f"<title>{escape(title)}</title><body><main><h1>{escape(title)}</h1><table><tbody>",
    ]
    for name, value in labels:
        parts.append(f'<tr><th scope="row">{escape(name)}</th><td>{escape(value)}</td></tr>')
    parts.append("</tbody></table>")
    if columns:
        parts.append("<table><thead><tr>" + "".join(f"<th>{escape(col)}</th>" for col in columns) + "</tr></thead><tbody>")
        for row in rows:
            parts.append("<tr>" + "".join(f"<td>{escape(value)}</td>" for value in row) + "</tr>")
        parts.append("</tbody></table>")
    parts.append("</main></body></html>")
    path.write_text("\n".join(parts) + "\n", encoding="utf-8")


def write_pdf(path: Path, title: str, labels: tuple) -> None:
    """Write a deterministic single-page PDF with extractable text."""
    from textwrap import wrap

    lines = [title, ""] + [line for key, value in labels for line in wrap(f"{key}: {value}", 86)]
    escaped = [line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)") for line in lines]
    commands = "BT /F1 11 Tf 14 TL 54 760 Td " + " T* ".join(f"({line}) Tj" for line in escaped) + " ET"
    stream = commands.encode("ascii", errors="replace")
    objects = (
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
    )
    content = bytearray(b"%PDF-1.4\n")
    offsets = []
    for number, obj in enumerate(objects, 1):
        offsets.append(len(content))
        content.extend(f"{number} 0 obj\n".encode() + obj + b"\nendobj\n")
    xref = len(content)
    content.extend(b"xref\n0 6\n0000000000 65535 f \n")
    for offset in offsets:
        content.extend(f"{offset:010d} 00000 n \n".encode())
    content.extend(f"trailer\n<< /Size 6 /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode())
    path.write_bytes(content)


def render_bundle(out: Path, case: Case, entry: Entry, packet: Packet) -> list[dict[str, str]]:
    """Render all supporting records for a single metered entry request."""
    out.mkdir()
    result = []
    for doc in packet.evidence:
        kind = doc.kind
        title = cfg.EVIDENCE_TITLES[kind]
        meta = (("Record", title), ("Source", case.company), ("Journal entry", entry.number))
        labels = doc.fields
        columns, rows = doc.columns, doc.rows
        if kind == "claim_form":
            labels = (("Claim", entry.doc), ("Submitted on", str(entry.date))) + labels
            rows = (("1", "Daily travel allowance", "-", str(entry.date), f"USD {entry.amount}",
                     "Allowance per travel policy POL-EXP; no receipt required"),)
        if kind == "entry_correspondence":
            labels = (("Mail archive search", f"{entry.number}, {entry.doc}"),) + labels
        if kind == "dispatch_record":
            columns += ("Journal entry",)
            rows = tuple(row + (packet.entries[-1].number,) for row in rows)
        extension, mime = "html", "text/html"
        if kind in cfg.CSV_TYPES:
            extension, mime = "csv", "text/csv"
        elif kind in cfg.PDF_TYPES:
            extension, mime = "pdf", "application/pdf"
        path = out / f"{kind}-{doc.reference or entry.serial}.{extension}"
        if extension == "csv":
            write_csv(path, meta + labels, columns, rows)
        elif extension == "pdf":
            write_pdf(path, title, meta[1:] + labels)
        else:
            write_html(path, title, meta[1:] + labels, columns, rows)
        result.append({"filename": path.name, "mime_type": mime, "document_type": kind})
    return result
