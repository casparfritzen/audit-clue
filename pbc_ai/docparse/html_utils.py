"""Pure-stdlib HTML DOM, CSV multi-section, and PDF text extraction helpers.

Overview:
    Provides zero-dependency HTML DOM parsing (using Python's `html.parser`),
    structured CSV metadata+table section splitting, and `pypdf` PDF text
    extraction with image-only scan detection. Tracks consumed vs. unconsumed
    content blocks so every document parser reports `unparsed_fragments`
    honestly without silently dropping fields.

Use Cases:
    - Stripping `<style>`, `<script>`, `<svg>`, and print-footer chrome from
      Cortea HTML documents before extracting key-value pairs, tables, and
      correspondence blocks.
    - Parsing multi-section Cortea CSVs that mix a metadata key-value header
      with one or more titled data tables.
    - Extracting PDF text layers via `pypdf` and flagging zero-text scanned
      PDFs cleanly as unreadable without guessing.
"""

from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass, field
from html.parser import HTMLParser
from typing import Any

from pypdf import PdfReader

from .types import clean_text

_VOID_TAGS: frozenset[str] = frozenset(
    {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}
)
_SKIP_TAGS: frozenset[str] = frozenset({"style", "script", "svg", "head"})


@dataclass
class HtmlNode:
    """Lightweight DOM node produced by `_MiniDomBuilder`."""

    tag: str
    attrs: dict[str, str] = field(default_factory=dict)
    children: list[HtmlNode | str] = field(default_factory=list)
    consumed: bool = False

    @property
    def classes(self) -> set[str]:
        """Return CSS class tokens on this node."""
        return set(self.attrs.get("class", "").split())

    def has_class(self, cls: str) -> bool:
        """Return True if node carries the given CSS class."""
        return cls in self.classes

    def text(self, sep: str = " ") -> str:
        """Return normalized inner text of this node."""
        parts: list[str] = []
        for child in self.children:
            if isinstance(child, str):
                if child.strip():
                    parts.append(child.strip())
            else:
                sub = child.text(sep=sep)
                if sub:
                    parts.append(sub)
        return clean_text(sep.join(parts))

    def lines(self) -> list[str]:
        """Return non-empty text lines preserving child block boundaries."""
        out: list[str] = []
        for child in self.children:
            if isinstance(child, str):
                txt = clean_text(child)
                if txt:
                    out.append(txt)
            else:
                if child.tag in ("div", "p", "li", "tr", "br", "h1", "h2", "h3", "h4"):
                    sub = child.text()
                    if sub:
                        out.append(sub)
                else:
                    out.extend(child.lines())
        return out

    def iter_elements(self) -> list[HtmlNode]:
        """Return all descendant `HtmlNode` elements in pre-order (including self)."""
        result: list[HtmlNode] = [self]
        for child in self.children:
            if isinstance(child, HtmlNode):
                result.extend(child.iter_elements())
        return result

    def find_all(self, *, tag: str | None = None, cls: str | None = None) -> list[HtmlNode]:
        """Find all descendant elements matching optional tag and/or CSS class."""
        matches: list[HtmlNode] = []
        for node in self.iter_elements():
            if tag is not None and node.tag != tag:
                continue
            if cls is not None and not node.has_class(cls):
                continue
            matches.append(node)
        return matches

    def mark_consumed(self) -> None:
        """Mark this node and all its descendants as consumed by a parser."""
        for node in self.iter_elements():
            node.consumed = True


class _MiniDomBuilder(HTMLParser):
    """Build an `HtmlNode` tree while stripping `<style>`, `<script>`, `<svg>`, and `<head>`."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.root = HtmlNode(tag="document")
        self._stack: list[HtmlNode] = [self.root]
        self._skip_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag_l = tag.lower()
        if self._skip_depth > 0:
            if tag_l not in _VOID_TAGS:
                self._skip_depth += 1
            return
        if tag_l in _SKIP_TAGS:
            self._skip_depth = 1
            return
        node = HtmlNode(tag=tag_l, attrs={k.lower(): (v or "") for k, v in attrs})
        self._stack[-1].children.append(node)
        if tag_l not in _VOID_TAGS:
            self._stack.append(node)

    def handle_endtag(self, tag: str) -> None:
        tag_l = tag.lower()
        if self._skip_depth > 0:
            self._skip_depth -= 1
            return
        if tag_l in _VOID_TAGS:
            return
        for idx in range(len(self._stack) - 1, 0, -1):
            if self._stack[idx].tag == tag_l:
                del self._stack[idx:]
                break

    def handle_data(self, data: str) -> None:
        if self._skip_depth > 0:
            return
        if data:
            self._stack[-1].children.append(data)


def parse_html_tree(html_text: str) -> HtmlNode:
    """Parse an HTML string into a clean `HtmlNode` tree with boilerplate chrome marked consumed."""
    builder = _MiniDomBuilder()
    builder.feed(html_text)
    builder.close()
    body_nodes = builder.root.find_all(tag="body")
    root = body_nodes[0] if body_nodes else builder.root

    # Mark standard print-footer and running-header chrome as consumed so it never pollutes unparsed_fragments.
    for chrome_cls in ("pfoot", "foot", "rh", "rn", "sb-bg", "orn", "cut", "dash", "eq", "accent"):
        for node in root.find_all(cls=chrome_cls):
            node.mark_consumed()
    return root


def _normalize_label(raw: str) -> str:
    """Normalize an extracted HTML label by stripping trailing dots, colons, and excess spaces."""
    txt = clean_text(raw)
    txt = re.sub(r"[\s.:]+$", "", txt).strip()
    return txt


def extract_kv_pairs(root: HtmlNode, *, include_totals: bool = True) -> dict[str, list[str]]:
    """Extract all structured key-value fields from `.cell`, `.ref`, `.kvm`, `table.kv`, and `table.totals`.

    Marks consumed DOM nodes in-place. Returns `{normalized_label_lower: [values...]}` preserving order.
    """
    kv: dict[str, list[str]] = {}

    def _add(label: str, value: str) -> None:
        key = _normalize_label(label).lower()
        val = clean_text(value)
        if key:
            kv.setdefault(key, []).append(val)

    # 1. .cell and .ref containers with .lb + .vl children
    for cls in ("cell", "ref"):
        for box in root.find_all(cls=cls):
            if box.consumed:
                continue
            lbs = [n for n in box.children if isinstance(n, HtmlNode) and n.has_class("lb")]
            vls = [n for n in box.children if isinstance(n, HtmlNode) and n.has_class("vl")]
            if lbs and vls:
                _add(lbs[0].text(), vls[0].text())
                box.mark_consumed()

    # 2. .kvm containers: <div><span class="k">Label ...:</span><b><div>Value</div></b></div>
    for kvm in root.find_all(cls="kvm"):
        if kvm.consumed:
            continue
        for row_div in kvm.children:
            if not isinstance(row_div, HtmlNode) or row_div.tag != "div":
                continue
            k_nodes = row_div.find_all(cls="k")
            b_nodes = row_div.find_all(tag="b")
            if k_nodes and b_nodes:
                # Exclude `.dots` span text from label
                for d in k_nodes[0].find_all(cls="dots"):
                    d.children = []
                _add(k_nodes[0].text(), b_nodes[0].text())
                row_div.mark_consumed()

    # 3. <table class="kv ..."> and optionally <table class="totals ...">
    for tbl in root.find_all(tag="table"):
        if tbl.consumed:
            continue
        is_kv = tbl.has_class("kv")
        is_totals = include_totals and tbl.has_class("totals")
        if not (is_kv or is_totals):
            continue
        for tr in tbl.find_all(tag="tr"):
            ths = [c for c in tr.children if isinstance(c, HtmlNode) and c.tag == "th"]
            tds = [c for c in tr.children if isinstance(c, HtmlNode) and c.tag == "td"]
            if ths and tds:
                # Preserve multi-line address values separated by '; '
                td_lines = tds[0].lines()
                val = "; ".join(td_lines) if len(td_lines) > 1 else tds[0].text()
                _add(ths[0].text(), val)
                tr.mark_consumed()
        tbl.mark_consumed()

    # 4. .appr footer blocks: <div class="appr"><div><div class="lb">...</div><div class="vl">...</div></div></div>
    for appr in root.find_all(cls="appr"):
        if appr.consumed:
            continue
        for child in appr.children:
            if not isinstance(child, HtmlNode):
                continue
            lbs = child.find_all(cls="lb")
            vls = child.find_all(cls="vl")
            if lbs and vls:
                _add(lbs[0].text(), vls[0].text())
                child.mark_consumed()
        appr.mark_consumed()

    # 5. .hero blocks (e.g., wire_instruction amount): <div><div class="lb">Amount</div><div class="big">USD ...</div></div>
    for hero in root.find_all(cls="hero"):
        if hero.consumed:
            continue
        lbs = hero.find_all(cls="lb")
        bigs = hero.find_all(cls="big")
        if lbs and bigs:
            _add(lbs[0].text(), bigs[0].text())
            hero.mark_consumed()

    return kv


@dataclass(frozen=True)
class ExtractedHtmlTable:
    """Structured table extracted from an HTML document with optional section heading."""

    heading: str | None
    headers: tuple[str, ...]
    rows: tuple[dict[str, str], ...]


def extract_tables(root: HtmlNode) -> list[ExtractedHtmlTable]:
    """Extract all `<table class="lines ...">` tables, preserving enclosing `<section><h3>` titles."""
    tables: list[ExtractedHtmlTable] = []

    # First handle tables nested inside <section class="sec"> so we capture their <h3> title.
    for sec in root.find_all(tag="section"):
        h3s = sec.find_all(tag="h3")
        heading = h3s[0].text() if h3s else None
        for tbl in sec.find_all(tag="table"):
            if tbl.consumed or not tbl.has_class("lines"):
                continue
            parsed = _parse_html_table_node(tbl, heading=heading)
            if parsed is not None:
                tables.append(parsed)
                tbl.mark_consumed()
                for h3 in h3s:
                    h3.mark_consumed()

    # Then any standalone <table class="lines"> outside sections.
    for tbl in root.find_all(tag="table"):
        if tbl.consumed or not tbl.has_class("lines"):
            continue
        parsed = _parse_html_table_node(tbl, heading=None)
        if parsed is not None:
            tables.append(parsed)
            tbl.mark_consumed()

    return tables


def _parse_html_table_node(tbl: HtmlNode, *, heading: str | None) -> ExtractedHtmlTable | None:
    """Convert a single `HtmlNode` table into an `ExtractedHtmlTable`."""
    headers: list[str] = []
    theads = tbl.find_all(tag="thead")
    if theads:
        headers = [_normalize_label(th.text()).lower() for th in theads[0].find_all(tag="th")]
    rows: list[dict[str, str]] = []
    tbodies = tbl.find_all(tag="tbody")
    row_containers = tbodies[0].find_all(tag="tr") if tbodies else tbl.find_all(tag="tr")
    for tr in row_containers:
        if not headers:
            ths = tr.find_all(tag="th")
            if ths:
                headers = [_normalize_label(th.text()).lower() for th in ths]
                continue
        tds = [c for c in tr.children if isinstance(c, HtmlNode) and c.tag == "td"]
        if not tds or not headers:
            continue
        row_dict: dict[str, str] = {}
        for idx, hdr in enumerate(headers):
            row_dict[hdr] = tds[idx].text() if idx < len(tds) else ""
        rows.append(row_dict)
    if not headers:
        return None
    return ExtractedHtmlTable(heading=heading, headers=tuple(headers), rows=tuple(rows))


def extract_parties(root: HtmlNode) -> dict[str, list[str]]:
    """Extract `.party` blocks (`Bill to`, `Supplier`, `Ship to`, `To`) as `{label_lower: [lines...]}`."""
    parties: dict[str, list[str]] = {}
    for party in root.find_all(cls="party"):
        if party.consumed:
            continue
        lbs = party.find_all(cls="lb")
        addrs = party.find_all(cls="addr")
        if lbs and addrs:
            label = _normalize_label(lbs[0].text()).lower()
            parties[label] = addrs[0].lines()
            party.mark_consumed()
    return parties


def collect_unparsed_fragments(root: HtmlNode, *, ignore_exact: set[str] | None = None) -> list[str]:
    """Return unconsumed visible text blocks left in the HTML tree so nothing is silently dropped."""
    ignored = {clean_text(x).lower() for x in (ignore_exact or set()) if x}
    fragments: list[str] = []

    def _walk(node: HtmlNode) -> None:
        if node.consumed:
            return
        # Collect direct text children if any
        direct_texts = [clean_text(c) for c in node.children if isinstance(c, str) and clean_text(c)]
        child_nodes = [c for c in node.children if isinstance(c, HtmlNode)]
        if direct_texts and not child_nodes:
            joined = clean_text(" ".join(direct_texts))
            if joined and joined.lower() not in ignored:
                fragments.append(joined)
            return
        for dt in direct_texts:
            if dt.lower() not in ignored:
                fragments.append(dt)
        for ch in child_nodes:
            _walk(ch)

    _walk(root)
    # Deduplicate preserving order
    return list(dict.fromkeys(fragments))


# ---------------------------------------------------------------------------
# CSV multi-section parser
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class CsvSectionTable:
    """One CSV table section with optional title, normalized headers, and row dicts."""

    title: str | None
    headers: tuple[str, ...]
    rows: tuple[dict[str, str], ...]


def parse_csv_sections(csv_text: str) -> tuple[dict[str, str], list[CsvSectionTable], list[str]]:
    """Split a Cortea CSV into `(metadata_kv, tables, unparsed_fragments)`.

    Cortea CSVs consist of:
    1. A metadata block of `Key,Value` rows before the first blank line.
    2. One or more tables separated by blank lines; a secondary table may begin
       with a single-cell section title row followed by its column header row.
    """
    normalized = csv_text.replace("\r\n", "\n").replace("\r", "\n").strip()
    if not normalized:
        return {}, [], []

    blocks = [blk.strip() for blk in re.split(r"\n[ \t]*\n+", normalized) if blk.strip()]
    meta: dict[str, str] = {}
    tables: list[CsvSectionTable] = []
    unparsed: list[str] = []

    if not blocks:
        return meta, tables, unparsed

    # First block: metadata key/value rows (2 columns per row)
    first_rows = [r for r in csv.reader(io.StringIO(blocks[0])) if any(c.strip() for c in r)]
    is_meta_block = bool(first_rows) and all(len(r) == 2 for r in first_rows) and first_rows[0][0].strip().lower() == "record"
    start_idx = 1 if is_meta_block else 0
    if is_meta_block:
        for row in first_rows:
            k = clean_text(row[0]).lower()
            v = clean_text(row[1])
            if k:
                meta[k] = v

    for blk in blocks[start_idx:]:
        rows = [r for r in csv.reader(io.StringIO(blk)) if any(c.strip() for c in r)]
        if not rows:
            continue
        title: str | None = None
        if len(rows[0]) == 1 and len(rows) >= 2:
            title = clean_text(rows[0][0])
            header_row = rows[1]
            data_rows = rows[2:]
        else:
            header_row = rows[0]
            data_rows = rows[1:]
        headers = tuple(clean_text(h).lower() for h in header_row)
        if not headers:
            unparsed.append(blk[:200])
            continue
        parsed_rows: list[dict[str, str]] = []
        for raw_row in data_rows:
            if len(raw_row) > len(headers):
                extra = ", ".join(raw_row[len(headers) :])
                unparsed.append(f"Extra CSV cells in row: {extra}")
            row_dict = {headers[i]: (raw_row[i].strip() if i < len(raw_row) else "") for i in range(len(headers))}
            parsed_rows.append(row_dict)
        tables.append(CsvSectionTable(title=title, headers=headers, rows=tuple(parsed_rows)))

    return meta, tables, unparsed


# ---------------------------------------------------------------------------
# PDF extraction via pypdf
# ---------------------------------------------------------------------------


def extract_pdf_text(raw_bytes: bytes) -> tuple[str, int, int]:
    """Extract text from PDF bytes using `pypdf`.

    Returns:
        `(text, page_count, image_count)` where `text` is empty when the PDF is
        a raster image scan with no embedded text layer.
    """
    reader = PdfReader(io.BytesIO(raw_bytes))
    page_texts: list[str] = []
    image_count = 0
    for page in reader.pages:
        page_texts.append(page.extract_text() or "")
        try:
            image_count += len(page.images)
        except Exception:
            pass
    combined = "\n".join(page_texts).strip()
    return combined, len(reader.pages), image_count
