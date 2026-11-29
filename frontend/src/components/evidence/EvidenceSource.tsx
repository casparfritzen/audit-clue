/**
 * Source view for one evidence file: the parsed source on the left (table, email, document page,
 * or scan) and its extracted values on the right as Fields or JSON. Hovering an extracted value
 * highlights where it sits in the source, and hovering a linked part of the source highlights the
 * value. All source text renders as escaped React text; no document markup is interpreted.
 */
import { ChevronLeft, ChevronRight, File as FileIcon } from "lucide-react";
import { useEffect, useMemo, useState, type MouseEvent } from "react";
import { evidenceExtension } from "../../state/caseIntake";
import { evidenceFilename, type SourceEvidenceFile as EvidenceFile } from "../../state/caseEvidence";
import type { DocViewResponse } from "../../types/contract";
import { rowQuoteMatches, type IndexedQuote } from "../../utils/highlight";
import { HighlightedText } from "../docview/HighlightedText";
import { ImageDocView } from "../docview/ImageDocView";
import { EvidenceFileIcon, type DisplayField } from "./EvidenceDetail";

interface EvidenceSourceProps {
  file: EvidenceFile;
  fields: DisplayField[];
  parser: string | null;
  remoteDoc: DocViewResponse | null;
  pending: boolean;
  error: string | null;
  /** A link key ("val:<value>" or "col:<index>") to pin when the view opens. */
  initialPin: string | null;
  onRetry: () => void;
  onBack: () => void;
}

interface TableSource {
  headers: string[];
  rows: string[][];
  limited: boolean;
}

interface LinkItem {
  id: string | null;
  label: string;
  value: string;
  labelMono?: boolean;
  tag?: string;
}

interface Section {
  title: string;
  items: LinkItem[];
}

/** Names a count at its point of use. */
function countText(count: number, singular: string): string {
  return `${count.toLocaleString("en-US")} ${singular}${count === 1 ? "" : "s"}`;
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

const DATE_VALUE = /^(\d{4}-\d{2}-\d{2}([ T]\d{2}:\d{2}(:\d{2})?)?|\d{1,2}[/.-]\d{1,2}[/.-]\d{2,4})$/;
const NUMBER_VALUE = /^[-+(]?[$€£]?\s?\d[\d,]*(\.\d+)?\)?$/;

/** Infers a column's type from the preview rows actually read, never from the header name. */
function columnType(rows: string[][], index: number): string {
  const values = rows.map((row) => (row[index] ?? "").trim()).filter(Boolean);
  if (values.length === 0) return "empty";
  if (values.every((value) => DATE_VALUE.test(value))) return "date";
  if (values.every((value) => NUMBER_VALUE.test(value))) return "number";
  return "text";
}

/** Converts sections to a JSON-ready object, keeping repeated labels as arrays. */
function sectionsJson(sections: Section[]): Record<string, Record<string, string | string[]>> {
  const result: Record<string, Record<string, string | string[]>> = {};
  for (const section of sections) {
    const key = section.title.split(" ·")[0].toLowerCase().replace(/\s+/g, "_");
    const group: Record<string, string | string[]> = {};
    for (const { label, value } of section.items) {
      const prior = group[label];
      group[label] = prior === undefined ? value : Array.isArray(prior) ? [...prior, value] : [prior, value];
    }
    result[key] = group;
  }
  return result;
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

interface LinkProps {
  active: string | null;
  onHover: (id: string | null) => void;
}

/** Splits text at the first occurrence of each linked value so only exact source text is marked. */
function linkSegments(text: string, values: readonly string[]): Array<{ text: string; value: string | null }> {
  const candidates = [...new Set(values.filter((value) => value.trim().length > 1))].sort((a, b) => b.length - a.length);
  const segments: Array<{ text: string; value: string | null }> = [];
  let position = 0;
  while (position < text.length && candidates.length > 0) {
    let best = -1;
    let match = "";
    for (const value of candidates) {
      const index = text.indexOf(value, position);
      if (index >= 0 && (best < 0 || index < best)) {
        best = index;
        match = value;
      }
    }
    if (best < 0) break;
    if (best > position) segments.push({ text: text.slice(position, best), value: null });
    segments.push({ text: match, value: match });
    position = best + match.length;
  }
  if (position < text.length) segments.push({ text: text.slice(position), value: null });
  return segments;
}

/** Marks exact linked values inside plain text, each tied to its extracted field on hover. */
function LinkedText({ text, values, active, onHover }: LinkProps & { text: string; values: readonly string[] }) {
  const segments = useMemo(() => linkSegments(text, values), [text, values]);
  return (
    <>
      {segments.map((segment, index) => segment.value === null ? segment.text : (
        <mark
          key={index}
          className="evidence-link"
          data-active={active === `val:${segment.value}` ? "true" : undefined}
          onMouseEnter={() => onHover(`val:${segment.value}`)}
          onMouseLeave={() => onHover(null)}
        >{segment.text}</mark>
      ))}
    </>
  );
}

/** Renders the first source rows with a sticky header; linked columns and values highlight both ways. */
function SourceTable({
  table,
  linkedValues,
  columnLinks,
  quotes,
  active,
  onHover,
}: LinkProps & {
  table: TableSource;
  linkedValues: ReadonlySet<string>;
  columnLinks: boolean;
  quotes: IndexedQuote[];
}) {
  const types = table.headers.map((_, index) => columnType(table.rows, index));
  const activeQuote = active?.startsWith("val:") ? quotes.find((quote) => quote.text === active.slice(4))?.index ?? null : null;
  return (
    <div className="evidence-table-scroll">
      <table className="evidence-source-table">
        <thead>
          <tr>{table.headers.map((header, index) => {
            const id = columnLinks ? `col:${index}` : null;
            return (
              <th
                key={index}
                scope="col"
                data-link={id !== null && active === id ? "strong" : undefined}
                onMouseEnter={id ? () => onHover(id) : undefined}
                onMouseLeave={id ? () => onHover(null) : undefined}
              >{header}</th>
            );
          })}</tr>
        </thead>
        <tbody>
          {table.rows.map((row, rowIndex) => {
            const quoted = activeQuote !== null && rowQuoteMatches(row, quotes).includes(activeQuote);
            return (
              <tr key={rowIndex} data-link={quoted ? "strong" : undefined}>
                {row.map((cell, column) => {
                  const value = cell.trim();
                  const valueId = linkedValues.has(value) ? `val:${value}` : null;
                  const columnId = columnLinks ? `col:${column}` : null;
                  const id = valueId ?? columnId;
                  const link = valueId !== null
                    ? active === valueId ? "strong" : "soft"
                    : columnId !== null && active === columnId ? "soft" : undefined;
                  return (
                    <td
                      key={column}
                      data-link={link}
                      data-mono={types[column] === "date" || types[column] === "number" ? "true" : undefined}
                      onMouseEnter={id ? () => onHover(id) : undefined}
                      onMouseLeave={id ? () => onHover(null) : undefined}
                    >
                      {quotes.length > 0
                        ? <HighlightedText text={cell} quotes={quotes} activeQuoteIndex={activeQuote} />
                        : cell}
                    </td>
                  );
                })}
              </tr>
            );
          })}
        </tbody>
      </table>
      {table.rows.length === 0 && <p className="evidence-table-empty">Header only — no rows in this file.</p>}
    </div>
  );
}

interface EmailMessage {
  from: string;
  to: string;
  date: string;
  subject: string;
  body: string;
}

/** Decodes one MIME body part's transfer encoding; unknown encodings keep the raw text. */
function decodeBody(headers: string, body: string): string {
  const encoding = /^content-transfer-encoding:[ \t]*([^\s;]+)/im.exec(headers)?.[1]?.toLowerCase();
  if (encoding === "quoted-printable") {
    return body.replace(/=\r?\n/g, "").replace(/=([0-9A-F]{2})/gi, (_, hex: string) => String.fromCharCode(parseInt(hex, 16)));
  }
  if (encoding === "base64") {
    try {
      const bytes = Uint8Array.from(atob(body.replace(/\s+/g, "")), (character) => character.charCodeAt(0));
      return new TextDecoder("utf-8").decode(bytes);
    } catch {
      return body;
    }
  }
  return body;
}

/** Reads the visible headers and the first plain-text body of a raw .eml file. */
function parseEmail(text: string): EmailMessage {
  const split = /\r?\n\r?\n/.exec(text);
  const head = (split ? text.slice(0, split.index) : text).replace(/\r?\n[\t ]+/g, " ");
  let body = split ? text.slice(split.index + split[0].length) : "";
  let bodyHeaders = head;
  const boundary = /boundary="?([^";\r\n]+)"?/i.exec(head)?.[1];
  if (boundary) {
    const parts = body.split(`--${boundary}`).slice(1).filter((part) => !part.startsWith("--"));
    const parsed = parts.map((part) => {
      const gap = /\r?\n\r?\n/.exec(part);
      return gap ? { headers: part.slice(0, gap.index), body: part.slice(gap.index + gap[0].length) } : { headers: part, body: "" };
    });
    const plain = parsed.find((part) => /content-type:[ \t]*text\/plain/i.test(part.headers)) ?? parsed[0];
    if (plain) {
      body = plain.body;
      bodyHeaders = plain.headers;
    }
  }
  const header = (name: string) => new RegExp(`^${name}:[ \\t]*(.+)$`, "im").exec(head)?.[1]?.trim() ?? "";
  return {
    from: header("From"),
    to: header("To"),
    date: header("Date"),
    subject: header("Subject"),
    body: decodeBody(bodyHeaders, body).trim(),
  };
}

/** Takes up to two initials from a sender's display name or mailbox. */
function initials(from: string): string {
  const name = from.replace(/<.*>/, "").replace(/"/g, "").trim() || from.replace(/@.*/, "");
  return name.split(/[\s._-]+/).filter(Boolean).map((word) => word[0].toUpperCase()).slice(0, 2).join("");
}

/** Renders a raw email as a message card; linked header and body values highlight on hover. */
function EmailSource({ text, values, active, onHover }: LinkProps & { text: string; values: readonly string[] }) {
  const message = useMemo(() => parseEmail(text), [text]);
  return (
    <div className="evidence-email">
      <article className="evidence-email-message">
        <div className="evidence-email-head">
          <span className="evidence-email-avatar" aria-hidden="true">{initials(message.from) || "?"}</span>
          <div>
            <strong><LinkedText text={message.from || "Unknown sender"} values={values} active={active} onHover={onHover} /></strong>
            {message.to && <small>to <LinkedText text={message.to} values={values} active={active} onHover={onHover} /></small>}
          </div>
          {message.date && <time><LinkedText text={message.date} values={values} active={active} onHover={onHover} /></time>}
        </div>
        {message.subject && (
          <p className="evidence-email-subject"><LinkedText text={message.subject} values={values} active={active} onHover={onHover} /></p>
        )}
        <p className="evidence-email-body">
          {message.body ? <LinkedText text={message.body} values={values} active={active} onHover={onHover} /> : "No message body."}
        </p>
      </article>
    </div>
  );
}

/** Picks the source note shown beside the "Source" label from the data actually rendered. */
function sourceNote(file: EvidenceFile, table: TableSource | null, doc: DocViewResponse | null, page: number, email: boolean): string | null {
  if (table) {
    const shown = table.rows.length;
    if (shown === 0) return "0 rows";
    const total = file.kind === "local" ? Number(file.evidence.fields.find((field) => field.label === "Rows")?.value) : NaN;
    if (Number.isFinite(total) && total > shown) return `First ${shown} of ${countText(total, "row")}`;
    return table.limited ? `First ${countText(shown, "row")}` : countText(shown, "row");
  }
  if (email) return "1 message";
  if (file.kind === "local") return file.evidence.source?.kind === "text" ? file.evidence.detail : "Image";
  if (doc?.view.kind === "image") {
    const model = file.kind === "held" && file.reading?.quotes.some((quote) => quote.verified === "model_read_image");
    return `Page ${page + 1} of ${doc.view.pages.length}${model ? " · read by model" : ""}`;
  }
  return doc?.view.kind === "text" ? "Document" : null;
}

/** Displays exact source data and the matching extracted values side by side. */
export function EvidenceSource({ file, fields, parser, remoteDoc, pending, error, initialPin, onRetry, onBack }: EvidenceSourceProps) {
  const [mode, setMode] = useState<"fields" | "json">("fields");
  const [hover, setHover] = useState<string | null>(null);
  const [page, setPage] = useState(0);
  const name = evidenceFilename(file);
  const table = tableSource(file, remoteDoc);
  const source = file.kind === "local" ? file.evidence.source : null;
  const view = remoteDoc?.view;
  const isEmail = source?.kind === "text" && evidenceExtension(name) === "eml";
  const quotes: IndexedQuote[] = useMemo(() => file.kind === "held"
    ? (file.reading?.quotes ?? []).flatMap((quote, index) => quote.verified === "not_found" ? [] : [{ ...quote, index }])
    : [], [file]);
  const original = file.kind === "local" ? file.evidence.file : null;
  const showOriginal = original && /^(png|jpg|jpeg)$/.test(evidenceExtension(original.name));

  const cellValues = useMemo(() => new Set(table?.rows.flat().map((cell) => cell.trim()).filter(Boolean) ?? []), [table]);
  const headerIndex = useMemo(() => new Map(table?.headers.map((header, index) => [header, index]) ?? []), [table]);

  /** Returns a field's link key only when its exact value is present in the rendered source. */
  const linkFor = (field: DisplayField): string | null => {
    const value = field.value.trim();
    if (!value) return null;
    if (table && cellValues.has(value)) return `val:${value}`;
    if (source?.kind === "text" && value.length > 1 && source.text.includes(value)) return `val:${value}`;
    if (quotes.some((quote) => quote.text === field.value)) return `val:${field.value}`;
    return null;
  };

  const sections: Section[] = [];
  if (table) {
    const confirmed = new Map(fields.filter((field) => field.tag === "Confirmed").map((field) => [field.value, field.label]));
    const isLedger = file.kind === "local" && file.evidence.role === "ledger";
    sections.push({
      title: isLedger
        ? `Column mapping · ${confirmed.size} of ${table.headers.length} confirmed`
        : `Schema · ${countText(table.headers.length, "column")}`,
      items: table.headers.map((header, index) => {
        const type = columnType(table.rows, index);
        return {
          id: `col:${index}`,
          label: header || `Column ${index + 1}`,
          labelMono: true,
          value: isLedger ? `${confirmed.get(header) ?? header} · ${type}` : type,
          tag: confirmed.has(header) ? "Confirmed" : undefined,
        };
      }),
    });
    const rest = fields.filter((field) => field.tag !== "Confirmed" &&
      !(file.kind === "released" && /^Column \d+$/.test(field.label) && headerIndex.has(field.value)));
    if (rest.length > 0) {
      sections.push({
        title: file.kind === "held" ? "Fields" : "Summary",
        items: rest.map((field) => ({ id: linkFor(field), label: field.label, value: field.value, tag: field.tag })),
      });
    }
  } else {
    sections.push({ title: "Fields", items: fields.map((field) => ({ id: linkFor(field), label: field.label, value: field.value, tag: field.tag })) });
  }
  const itemCount = sections.reduce((total, section) => total + section.items.length, 0);
  const linkedIds = new Set(sections.flatMap((section) => section.items.flatMap((item) => item.id ? [item.id] : [])));
  const linkedKey = [...linkedIds].flatMap((id) => id.startsWith("val:") ? [id.slice(4)] : []).join("\u0000");
  const linkedValues = useMemo(() => linkedKey ? linkedKey.split("\u0000") : [], [linkedKey]);
  const linkedValueSet = useMemo(() => new Set(linkedValues), [linkedValues]);

  const [pin, setPin] = useState<string | null>(() => {
    if (!initialPin) return null;
    const header = initialPin.startsWith("val:") ? headerIndex.get(initialPin.slice(4)) : undefined;
    if (header !== undefined) return `col:${header}`;
    return linkedIds.has(initialPin) ? initialPin : null;
  });
  const active = hover ?? pin;
  const activeQuoteIndex = active?.startsWith("val:") ? quotes.find((quote) => quote.text === active.slice(4))?.index ?? null : null;
  const hasLinks = linkedIds.size > 0;

  /** Links a hovered quote mark in a rendered document page to its extracted value. */
  const onPageHover = (event: MouseEvent<HTMLElement>) => {
    const target = event.target instanceof Element ? event.target.closest("mark[data-quote-index]") : null;
    const index = target ? Number(target.getAttribute("data-quote-index")) : NaN;
    const quote = quotes.find((item) => item.index === index);
    setHover(quote ? `val:${quote.text}` : null);
  };

  const json = {
    file: name,
    ...(file.kind === "local" ? { sha256: file.evidence.sha256 } : file.kind === "released" ? { sha256: file.record.sha256 } : { sha256: file.meta.sha256 }),
    extractor: parser,
    ...sectionsJson(sections),
  };
  const note = sourceNote(file, table, remoteDoc, page, isEmail);
  const extractor = file.kind === "held" && file.reading?.quotes.some((quote) => quote.verified === "model_read_image")
    ? `Read by ${file.reading.model}`
    : parser ? `Parsed by ${parser}` : null;

  return (
    <section className="evidence-source" aria-label="Evidence source">
      <header className="evidence-source-header">
        <button className="evidence-crumb" type="button" onClick={onBack}><ChevronLeft size={15} aria-hidden="true" /> Files</button>
        <span className="evidence-crumb-divider" aria-hidden="true" />
        <span className="evidence-crumb-icon"><EvidenceFileIcon file={file} size={15} /></span>
        <strong title={name}>{name}</strong>
        {extractor && <small>{extractor}</small>}
        {hasLinks && <span className="evidence-legend"><i aria-hidden="true" /> Extracted value · hover to link</span>}
      </header>
      <div className="evidence-source-grid">
        <div className="evidence-source-document">
          <div className="evidence-source-label">
            <FileIcon size={13} aria-hidden="true" /> Source
            {note && <span>{note}</span>}
          </div>
          {pending && <p className="evidence-empty" role="status">Loading the evidence source…</p>}
          {error && <p className="evidence-empty" role="alert">{error} <button type="button" className="evidence-text-button" onClick={onRetry}>Retry</button></p>}
          {table && (
            <SourceTable
              table={table}
              linkedValues={linkedValueSet}
              columnLinks
              quotes={quotes}
              active={active}
              onHover={setHover}
            />
          )}
          {!table && isEmail && source?.kind === "text" && (
            <EmailSource text={source.text} values={linkedValues} active={active} onHover={setHover} />
          )}
          {!table && !isEmail && source?.kind === "text" && (
            <pre className="evidence-source-text"><LinkedText text={source.text} values={linkedValues} active={active} onHover={setHover} /></pre>
          )}
          {showOriginal && <div className="evidence-scan"><LocalImage key={`${original.name}:${original.lastModified}`} original={original} /></div>}
          {view?.kind === "text" && (
            <article className="evidence-page" onMouseOver={onPageHover} onMouseLeave={() => setHover(null)}>
              {view.blocks.map((block, index) => {
                if (block.type === "p") {
                  return <p key={index}><HighlightedText text={block.text} quotes={quotes} activeQuoteIndex={activeQuoteIndex} /></p>;
                }
                return (
                  <div key={index} className="evidence-page-row">
                    {block.cells.map((cell, cellIndex) => (
                      <span key={cellIndex}><HighlightedText text={cell} quotes={quotes} activeQuoteIndex={activeQuoteIndex} /></span>
                    ))}
                  </div>
                );
              })}
            </article>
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
            <h3>Extracted</h3>
            <span className="evidence-count">{itemCount}</span>
            <div className="evidence-segmented evidence-segmented-small" role="group" aria-label="Extracted value format">
              <button type="button" aria-pressed={mode === "fields"} onClick={() => setMode("fields")}>Fields</button>
              <button type="button" aria-pressed={mode === "json"} onClick={() => setMode("json")}>JSON</button>
            </div>
          </div>
          <div className="evidence-source-fields-body">
            {mode === "json" ? (
              <pre className="evidence-json">{JSON.stringify(json, null, 2)}</pre>
            ) : itemCount > 0 ? sections.map((section) => (
              <div className="evidence-source-section" key={section.title}>
                <h4>{section.title}</h4>
                <div className="evidence-source-items">
                  {section.items.map((item, index) => {
                    const linked = item.id !== null;
                    return (
                      <div
                        key={index}
                        className="evidence-source-item"
                        data-active={linked && active === item.id ? "true" : undefined}
                        data-pinned={linked && pin === item.id ? "true" : undefined}
                        role={linked ? "button" : undefined}
                        tabIndex={linked ? 0 : undefined}
                        aria-pressed={linked ? pin === item.id : undefined}
                        onMouseEnter={linked ? () => setHover(item.id) : undefined}
                        onMouseLeave={linked ? () => setHover(null) : undefined}
                        onClick={linked ? () => setPin((current) => current === item.id ? null : item.id) : undefined}
                        onKeyDown={linked ? (event) => {
                          if (event.key !== "Enter" && event.key !== " ") return;
                          event.preventDefault();
                          setPin((current) => current === item.id ? null : item.id);
                        } : undefined}
                      >
                        <span data-mono={item.labelMono ? "true" : undefined}>{item.label}</span>
                        <span>{item.value}{item.tag && <span className="evidence-field-tag" data-status={item.tag}>{item.tag}</span>}</span>
                      </div>
                    );
                  })}
                </div>
              </div>
            )) : <p className="evidence-quiet">No extracted fields are available.</p>}
          </div>
        </aside>
      </div>
    </section>
  );
}
