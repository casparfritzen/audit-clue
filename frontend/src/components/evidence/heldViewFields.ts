/**
 * Extracted fields for a held PBC document, derived from the document view the detail panel loads.
 * Mirrors the server re-extract parser (`backend/evidence_actions.py` `reparse`, `_text_fields`,
 * `_csv_fields`) so a held document shows its fields on first view without writing a history row.
 * A saved re-extraction still replaces these fields when one exists.
 */
import type { EvidenceField } from "../../state/caseIntake";
import type { DocMeta, DocView } from "../../types/contract";

/** Server caps mirrored for display: `MAX_FIELD_CHARS` and `MAX_META_FIELDS`. */
const MAX_FIELD_CHARS = 300;
const MAX_META_FIELDS = 12;

/** One label/value pair with collapsed whitespace and the server's value length cap. */
function field(label: string, value: string | number): EvidenceField {
  const text = String(value).split(/\s+/).filter(Boolean).join(" ");
  return { label, value: text.length > MAX_FIELD_CHARS ? `${text.slice(0, MAX_FIELD_CHARS)}…` : text };
}

/** Reports whether the held file is a JPEG or PNG image rather than a rasterized PDF. */
function isRaster(meta: DocMeta): boolean {
  return meta.content_type.startsWith("image/") || /\.(jpe?g|png)$/i.test(meta.filename);
}

/** Names the parser that built the view, or null when the server has no parser for the file type. */
export function heldViewParser(meta: DocMeta, view: DocView): string | null {
  if (view.kind === "table") return "CSV reader";
  if (view.kind === "image") return isRaster(meta) ? "Image view" : "pypdf text layer · pdfium raster";
  if (meta.content_type.includes("html") || /\.html?$/i.test(meta.filename)) return "HTML text extraction";
  if (meta.content_type.startsWith("text/") || /\.txt$/i.test(meta.filename)) return "Plain-text reader";
  return null;
}

/** Title, block and row counts, columns, or pages from the held document's view. */
export function heldViewFields(meta: DocMeta, view: DocView): EvidenceField[] {
  if (heldViewParser(meta, view) === null) return [];
  if (view.kind === "table") {
    const fields = view.meta.filter(([key]) => key).slice(0, MAX_META_FIELDS).map(([key, value]) => field(key, value));
    if (view.columns.length > 0) fields.push(field("Columns", view.columns.join(", ")));
    fields.push(field("Rows", view.truncated ? `More than ${view.rows.length}` : view.rows.length));
    return fields;
  }
  if (view.kind === "image") {
    if (isRaster(meta)) return [field("Pages", view.pages.length), field("Text layer", "None (image)")];
    return [
      field("Rendered pages", view.pages.length),
      field("Text layer", view.text ? `${view.text.length.toLocaleString("en-GB")} characters` : "None (scanned pages)"),
    ];
  }
  const paragraphs = view.blocks.flatMap((block) => block.type === "p" ? [block.text] : []);
  const fields = paragraphs.length > 0 ? [field("Title", paragraphs[0])] : [];
  fields.push(field("Text blocks", paragraphs.length));
  const rows = view.blocks.filter((block) => block.type === "row").length;
  if (rows > 0) fields.push(field("Table rows", rows));
  return fields;
}
