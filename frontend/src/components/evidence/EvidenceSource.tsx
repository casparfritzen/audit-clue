/** Safe source inspection for exact extracted tables, text blocks, and image pages. */
import { ChevronLeft, ChevronRight, ScanSearch } from "lucide-react";
import { useEffect, useState } from "react";
import { evidenceExtension } from "../../state/caseIntake";
import { evidenceFilename, type EvidenceFile } from "../../state/caseEvidence";
import type { DocViewResponse } from "../../types/contract";
import { rowQuoteMatches, type IndexedQuote } from "../../utils/highlight";
import { HighlightedText } from "../docview/HighlightedText";
import { ImageDocView } from "../docview/ImageDocView";
import type { DisplayField } from "./EvidenceDetail";

interface EvidenceSourceProps {
  file: EvidenceFile;
  fields: DisplayField[];
  parser: string | null;
  remoteDoc: DocViewResponse | null;
  pending: boolean;
  error: string | null;
  onRetry: () => void;
  onBack: () => void;
}

interface TableSource {
  headers: string[];
  rows: string[][];
  limited: boolean;
}

interface SourceCursor {
  label: string;
  value: string;
}

/** Resolves a structured preview only from a real parser response. */
function tableSource(file: EvidenceFile, doc: DocViewResponse | null): TableSource | null {
  if (file.kind !== "local") {
    return doc?.view.kind === "table"
      ? { headers: doc.view.columns, rows: doc.view.rows, limited: doc.view.truncated }
      : null;
  }
  const source = file.evidence.source;
  return source?.kind === "table" ? { headers: source.headers, rows: source.rows, limited: true } : null;
}

const MAX_IMAGE_PREVIEW_BYTES = 8 * 1024 * 1024;
const PNG_SIGNATURE = [0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a];
const JPEG_SIGNATURE = [0xff, 0xd8, 0xff];

/** Resolves a raster MIME type using the original bytes. */
function rasterType(bytes: Uint8Array): string | null {
  if (PNG_SIGNATURE.every((byte, index) => bytes[index] === byte)) return "image/png";
  if (JPEG_SIGNATURE.every((byte, index) => bytes[index] === byte)) return "image/jpeg";
  return null;
}

/** Shows bounded JPEG/PNG data URLs under the workbench's image CSP. */
function LocalImage({ original }: { original: File }) {
  const [preview, setPreview] = useState<string | null>(null);
  const [error, setError] = useState(false);
  const tooLarge = original.size > MAX_IMAGE_PREVIEW_BYTES;

  useEffect(() => {
    if (tooLarge) return;
    let cancelled = false;
    const reader = new FileReader();
    reader.addEventListener("load", () => {
      if (!cancelled && typeof reader.result === "string") setPreview(reader.result);
    });
    reader.addEventListener("error", () => {
      if (!cancelled) setError(true);
    });

    /** Reads the bytes as a validated raster image, independent of the supplied MIME type. */
    async function load() {
      try {
        const header = await original.slice(0, PNG_SIGNATURE.length).arrayBuffer();
        if (cancelled) return;
        const type = rasterType(new Uint8Array(header));
        if (type === null) {
          setError(true);
          return;
        }
        reader.readAsDataURL(original.slice(0, original.size, type));
      } catch {
        if (!cancelled) setError(true);
      }
    }

    void load();
    return () => {
      cancelled = true;
      if (reader.readyState === FileReader.LOADING) reader.abort();
    };
  }, [original, tooLarge]);

  if (tooLarge) return <p className="evidence-empty">Image exceeds the 8 MB preview limit. Download the original from the file details.</p>;
  if (error) return <p className="evidence-empty">The original image couldn't be displayed.</p>;
  if (preview === null) return <p className="evidence-empty" role="status">Loading the image…</p>;
  return <img className="evidence-local-image" src={preview} alt={original.name} onError={() => setError(true)} />;
}

/** Highlights exact overlaps between known fields and a bounded source table. */
function SourceTable({
  table,
  cursor,
  onCursor,
  quotes,
}: {
  table: TableSource;
  cursor: SourceCursor | null;
  onCursor: (cursor: SourceCursor | null) => void;
  quotes: IndexedQuote[];
}) {
  return (
    <div className="evidence-table-area">
      {table.limited && <p className="evidence-quiet">Preview of the source rows</p>}
      <div className="evidence-table-scroll">
        <table className="evidence-source-table">
          <thead>
            <tr>{table.headers.map((header, index) => (
              <th key={index} scope="col" data-link={cursor !== null && (header === cursor.label || header === cursor.value)}>
                {header}
              </th>
            ))}</tr>
          </thead>
          <tbody>
            {table.rows.map((row, rowIndex) => {
              const activeQuote = cursor ? quotes.find((quote) => quote.text === cursor.value)?.index ?? null : null;
              const linkedQuote = activeQuote !== null && rowQuoteMatches(row, quotes).includes(activeQuote);
              return (
                <tr key={rowIndex} data-link={linkedQuote}>
                  {row.map((cell, column) => {
                    const header = table.headers[column] ?? "";
                    return (
                      <td
                        key={column}
                        data-link={cursor !== null && (header === cursor.label || header === cursor.value || cell === cursor.value)}
                        onMouseEnter={() => onCursor(cell ? { label: header, value: cell } : null)}
                        onMouseLeave={() => onCursor(null)}
                      >
                        <HighlightedText text={cell} quotes={quotes} activeQuoteIndex={activeQuote} />
                      </td>
                    );
                  })}
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
      {table.rows.length === 0 && <p className="evidence-quiet">The source has column headers and no data rows.</p>}
    </div>
  );
}

/** Marks a value only when its exact parsed text is present in the original preview. */
function LinkedSourceText({ text, value }: { text: string; value: string | null }) {
  if (!value) return text;
  const offset = text.indexOf(value);
  if (offset < 0) return text;
  return <>{text.slice(0, offset)}<mark className="quote-mark">{value}</mark>{text.slice(offset + value.length)}</>;
}

/** Displays exact source data and the matching extracted values side by side. */
export function EvidenceSource({ file, fields, parser, remoteDoc, pending, error, onRetry, onBack }: EvidenceSourceProps) {
  const [mode, setMode] = useState<"fields" | "json">("fields");
  const [cursor, setCursor] = useState<SourceCursor | null>(null);
  const [page, setPage] = useState(0);
  const name = evidenceFilename(file);
  const table = tableSource(file, remoteDoc);
  const source = file.kind === "local" ? file.evidence.source : null;
  const view = remoteDoc?.view;
  const quotes: IndexedQuote[] = file.kind === "held"
    ? (file.reading?.quotes ?? []).flatMap((quote, index) => quote.verified === "not_found" ? [] : [{ ...quote, index }])
    : [];
  const activeQuoteIndex = cursor ? quotes.find((quote) => quote.text === cursor.value)?.index ?? null : null;
  const linkedFields = fields.filter((field) =>
    field.tag === "Confirmed" || field.tag === "Quoted" ||
    (file.kind === "released" && table?.headers.includes(field.value)) ||
    (source?.kind === "text" && field.value !== "" && source.text.includes(field.value)));
  const original = file.kind === "local" ? file.evidence.file : null;
  const showOriginal = original && /^(png|jpg|jpeg)$/.test(evidenceExtension(original.name));

  return (
    <section className="evidence-source" aria-label="Evidence source">
      <header className="evidence-source-header">
        <button className="evidence-button evidence-small" type="button" onClick={onBack}><ChevronLeft size={15} aria-hidden="true" /> Files</button>
        <div><strong>{name}</strong>{parser && <small>Parsed by {parser}</small>}</div>
        {linkedFields.length > 0 && <span className="evidence-legend"><i aria-hidden="true" /> Extracted value · hover to link</span>}
      </header>
      <div className="evidence-source-grid">
        <div className="evidence-source-document">
          {pending && <p className="evidence-empty" role="status">Loading the evidence source…</p>}
          {error && <p className="evidence-empty" role="alert">{error} <button type="button" className="evidence-text-button" onClick={onRetry}>Retry</button></p>}
          {table && <SourceTable table={table} cursor={cursor} onCursor={setCursor} quotes={quotes} />}
          {!table && source?.kind === "text" && (
            <pre className="evidence-source-text"><LinkedSourceText text={source.text} value={cursor?.value ?? null} /></pre>
          )}
          {showOriginal && <LocalImage key={`${original.name}:${original.lastModified}`} original={original} />}
          {view?.kind === "text" && (
            <div className="evidence-source-text">
              {view.blocks.map((block, index) => {
                if (block.type === "p") {
                  return <p key={index}><HighlightedText text={block.text} quotes={quotes} activeQuoteIndex={activeQuoteIndex} /></p>;
                }
                return (
                  <div key={index} className="evidence-source-text-row">
                    {block.cells.map((cell, cellIndex) => (
                      <span key={cellIndex}><HighlightedText text={cell} quotes={quotes} activeQuoteIndex={activeQuoteIndex} /></span>
                    ))}
                  </div>
                );
              })}
            </div>
          )}
          {view?.kind === "image" && (
            <>
              {view.pages.length > 1 && (
                <div className="evidence-page-picker">
                  <button className="evidence-button evidence-small" type="button" aria-label="Previous page" disabled={page === 0} onClick={() => setPage(page - 1)}><ChevronLeft size={15} aria-hidden="true" /></button>
                  <span>{page + 1} / {view.pages.length}</span>
                  <button className="evidence-button evidence-small" type="button" aria-label="Next page" disabled={page >= view.pages.length - 1} onClick={() => setPage(page + 1)}><ChevronRight size={15} aria-hidden="true" /></button>
                </div>
              )}
              <ImageDocView
                view={view}
                filename={name}
                pageIndex={page}
                zoom={1}
                readingModel={file.kind === "held" ? file.reading?.model ?? null : null}
                quotes={quotes}
                activeQuoteIndex={activeQuoteIndex}
              />
            </>
          )}
          {!pending && !error && !view && !table && source?.kind !== "text" && !showOriginal && (
            <p className="evidence-empty">Preview unavailable. Download the original from the file details.</p>
          )}
        </div>
        <aside className="evidence-source-fields" aria-label="Extracted values">
          <div className="evidence-source-fields-top">
            <span><ScanSearch size={15} aria-hidden="true" /> Extracted</span>
            <div className="evidence-filters" role="group" aria-label="Extracted field format">
              <button type="button" aria-pressed={mode === "fields"} onClick={() => setMode("fields")}>Fields</button>
              <button type="button" aria-pressed={mode === "json"} onClick={() => setMode("json")}>JSON</button>
            </div>
          </div>
          {mode === "json" ? (
            <pre className="evidence-source-text">{JSON.stringify(fields, null, 2)}</pre>
          ) : fields.length > 0 ? (
            <dl className="evidence-fields">
              {fields.map((field, index) => (
                <div
                  key={index}
                  data-link={linkedFields.includes(field) && cursor !== null && (field.value === cursor.value || field.value === cursor.label)}
                  onMouseEnter={() => setCursor(linkedFields.includes(field) ? field : null)}
                  onMouseLeave={() => setCursor(null)}
                >
                  <dt>{field.label}</dt>
                  <dd>{field.value}{field.tag && <span className="evidence-field-tag" data-status={field.tag}>{field.tag}</span>}</dd>
                </div>
              ))}
            </dl>
          ) : <p className="evidence-quiet">No extracted fields are available.</p>}
        </aside>
      </div>
    </section>
  );
}
