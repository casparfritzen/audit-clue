"""Minimal pure-Python PDF 1.4 writer for renamed records and PBC documents.

Produces compact, valid, multi-page PDF files using the standard PDF Type 1
Helvetica font so that pypdf and other PDF readers extract clean text without
requiring external native PDF dependencies.
"""

from __future__ import annotations

import textwrap


def _escape_pdf_text(text: str) -> str:
    """Escape parentheses and backslashes and coerce to Latin-1 safe ASCII."""
    safe = (
        text.replace("\u2014", "-")
        .replace("\u2013", "-")
        .replace("\u00b7", " - ")
        .replace("\u2018", "'")
        .replace("\u2019", "'")
        .replace("\u201c", '"')
        .replace("\u201d", '"')
        .replace("\u00a0", " ")
    )
    safe = safe.encode("latin-1", errors="replace").decode("latin-1")
    return safe.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def write_text_pdf(text: str, title: str = "Document") -> bytes:
    """Render plain text into a valid multi-page PDF 1.4 byte stream.

    Args:
        text: Multi-line plain text body to render.
        title: Document title rendered as a header on page 1 if not already present.

    Returns:
        Raw bytes of a valid PDF document readable by pypdf.PdfReader.
    """
    raw_lines: list[str] = []
    if title and (not text.strip() or title.lower() not in text.splitlines()[0].lower()):
        raw_lines.append(title)
        raw_lines.append("")
    for line in text.splitlines():
        stripped = line.rstrip()
        if not stripped:
            raw_lines.append("")
        else:
            raw_lines.extend(textwrap.wrap(stripped, width=88, break_long_words=False) or [""])

    lines_per_page = 52
    pages_lines: list[list[str]] = [
        raw_lines[i : i + lines_per_page]
        for i in range(0, max(1, len(raw_lines)), lines_per_page)
    ]

    # Object numbering:
    # 1: Catalog, 2: Pages, 3: Font (Helvetica)
    # For each page idx k (0..N-1):
    #   page_obj = 4 + 2*k
    #   content_obj = 5 + 2*k
    objects: list[bytes] = []
    num_pages = len(pages_lines)
    kids_refs = " ".join(f"{4 + 2 * k} 0 R" for k in range(num_pages))

    objects.append(b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n")
    objects.append(
        f"2 0 obj\n<< /Type /Pages /Kids [{kids_refs}] /Count {num_pages} >>\nendobj\n".encode(
            "ascii"
        )
    )
    objects.append(
        b"3 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>\nendobj\n"
    )

    for k, plines in enumerate(pages_lines):
        page_id = 4 + 2 * k
        content_id = 5 + 2 * k
        stream_cmds = ["BT", "/F1 10 Tf", "50 750 Td", "13 TL"]
        first = True
        for ln in plines:
            esc = _escape_pdf_text(ln)
            if first:
                stream_cmds.append(f"({esc}) Tj")
                first = False
            else:
                stream_cmds.append(f"T* ({esc}) Tj")
        stream_cmds.append("ET")
        stream_bytes = ("\n".join(stream_cmds) + "\n").encode("latin-1", errors="replace")

        page_obj = (
            f"{page_id} 0 obj\n"
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            f"/Resources << /Font << /F1 3 0 R >> >> /Contents {content_id} 0 R >>\n"
            f"endobj\n"
        ).encode("ascii")
        content_obj = (
            f"{content_id} 0 obj\n"
            f"<< /Length {len(stream_bytes)} >>\n"
            f"stream\n".encode("ascii")
            + stream_bytes
            + b"endstream\nendobj\n"
        )
        objects.append(page_obj)
        objects.append(content_obj)

    header = b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n"
    body = bytearray(header)
    offsets: list[int] = [0]
    for obj in objects:
        offsets.append(len(body))
        body.extend(obj)

    xref_pos = len(body)
    body.extend(f"xref\n0 {len(offsets)}\n".encode("ascii"))
    body.extend(b"0000000000 65535 f \n")
    for off in offsets[1:]:
        body.extend(f"{off:010d} 00000 n \n".encode("ascii"))

    trailer = (
        f"trailer\n<< /Size {len(offsets)} /Root 1 0 R >>\n"
        f"startxref\n{xref_pos}\n%%EOF\n"
    ).encode("ascii")
    body.extend(trailer)
    return bytes(body)
