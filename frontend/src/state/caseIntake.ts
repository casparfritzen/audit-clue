/** Imports case evidence with bounded local parsing and an explicit connected document option. */
import { ApiError, TransportError } from "../api/client";
import { uploadIntakeDocument, type IntakeDocument, type IntakeDocumentType } from "../api/intake";
import { CONNECTED_INTAKE } from "../config";
import type { CaseDatasetKey } from "../types/contract";
import { archiveMembers, expandArchiveMember } from "../utils/zipArchive";

export { supportsConnectedIntake } from "../api/intake";
export const EVIDENCE_ROLES = {
  ledger: { label: "General ledger", group: "ledger" },
  staff: { label: "Staff directory", group: "records" },
  supplier: { label: "Supplier master", group: "records" },
  customer: { label: "Customer master", group: "records" },
  authority: { label: "Authority matrix", group: "records" },
  delegation: { label: "Delegations", group: "records" },
  disclosure: { label: "Conflict disclosures", group: "records" },
  access: { label: "Access rights", group: "records" },
  item: { label: "Item master", group: "records" },
  opening: { label: "Opening items", group: "records" },
  trial: { label: "Trial balance", group: "records" },
  record: { label: "Other corporate record", group: "records" },
  document: { label: "Supporting document", group: "documents" },
} as const;

export type EvidenceRole = keyof typeof EVIDENCE_ROLES;
export type EvidenceGroup = (typeof EVIDENCE_ROLES)[EvidenceRole]["group"];
export type EvidenceField = { label: string; value: string };
export type EvidenceSource =
  | { kind: "table"; headers: string[]; rows: string[][] }
  | { kind: "text"; text: string }
  | { kind: "file" };

export type EvidenceStage = "read" | "extract" | "index";

export interface PendingEvidence {
  id: string;
  file: File;
  role: EvidenceRole | null;
  intakeType?: IntakeDocumentType;
}

export interface ImportedEvidence {
  id: string;
  file: File;
  role: EvidenceRole;
  status: "extracted" | "failed" | "unprocessed";
  fields: EvidenceField[];
  detail: string;
  sha256: string | null;
  source: EvidenceSource | null;
  parser: string | null;
  intakeType?: IntakeDocumentType;
  intakeDocument?: IntakeDocument;
  searchText?: string;
  /** Distinct values per source column index, counted only for entry-number candidate columns. */
  distinctValues?: Record<number, number>;
}

export interface ImportedCase {
  id: string;
  client: string;
  fye: string;
  currency: string;
  refNo: string;
  importedAt: string;
  fileList: ImportedEvidence[];
  /** Server dataset holding this case's mined schemes; absent when mining did not run or failed. */
  minedDataset?: CaseDatasetKey;
  /** Why the case has no mined schemes, shown in place of the scheme queue. */
  miningNote?: string;
}

const ROLE_PATTERNS: ReadonlyArray<readonly [EvidenceRole, RegExp]> = [
  ["ledger", /\b(?:ledger|journal|gl)\b/],
  ["staff", /\b(?:staff|employees?|personnel)\b/],
  ["supplier", /\b(?:suppliers?|vendors?)\b/],
  ["customer", /\bcustomers?\b/],
  ["authority", /\bauthority\b/],
  ["delegation", /\bdelegations?\b/],
  ["disclosure", /\b(?:disclosures?|conflicts?)\b/],
  ["access", /\baccess\b/],
  ["item", /\b(?:item master|inventory|sku)\b/],
  ["opening", /\bopening\b/],
  ["trial", /\b(?:trial balance|tb)\b/],
  ["record", /\brecords?\b/],
];

/** Ledger fields the operator confirms before opening a case, with header aliases for suggestions. */
export const LEDGER_FIELDS = [
  { target: "Entry number", aliases: ["entry no", "entry id", "doc ref", "transaction id", "journal id"] },
  { target: "Posting date", aliases: ["posted on", "posting dt", "post date", "entry date"] },
] as const;

/** Normalizes a source column header for matching without changing its display. */
export function normalizedColumn(column: string): string {
  return column.trim().toLowerCase().replace(/[._-]+/g, " ").replace(/\s+/g, " ");
}

/** Lists the column indexes whose distinct values count ledger entries, by header name. */
function entryColumns(headers: readonly string[]): number[] {
  const { target, aliases } = LEDGER_FIELDS[0];
  const names = new Set<string>([normalizedColumn(target), ...aliases]);
  return headers.flatMap((header, index) => names.has(normalizedColumn(header)) ? [index] : []);
}

export const EVIDENCE_ACCEPT = ".csv,.xlsx,.gz,.pdf,.jpg,.jpeg,.png,.eml,.html,.htm,.txt" + (CONNECTED_INTAKE ? ",.json" : "");
/** File picker filter for case bundles: evidence formats plus ZIP bundles that expand into them. */
export const CASE_UPLOAD_ACCEPT = `${EVIDENCE_ACCEPT},.zip`;
export const MAX_EVIDENCE_FILE_BYTES = 64 * 1024 * 1024;
export const MAX_CASE_FILES = 100;
export const MAX_CASE_BYTES = 256 * 1024 * 1024;
/**
 * Bounds CPU time on a streamed table, not memory: parseCsv keeps only headers, a preview and
 * entry-number sets. The Practice ledger expands from 27 MB to 256 MB, so 192 MB rejected it.
 */
const MAX_DECOMPRESSED_BYTES = 1024 * 1024 * 1024;
const MAX_TEXT_BYTES = 512 * 1024;
const PREVIEW_ROWS = 16;
const PREVIEW_CELL_LENGTH = 768;
const MAX_COLUMNS = 256;
const MAX_CELL_LENGTH = 128 * 1024;
const MAX_DISTINCT_VALUES = 2_000_000;
const MAX_RECORD_NOTES = 32;
const PDF_PARSER = "PDF text layer";

type Extracted = Pick<ImportedEvidence, "status" | "fields" | "detail" | "source" | "parser" | "distinctValues">;

/** Names table rows as ledger "lines" or record "rows" in the extraction result. */
function rowNoun(count: number, ledger: boolean): string {
  return ledger ? (count === 1 ? "line" : "lines") : (count === 1 ? "row" : "rows");
}

/** Converts bounded distinct-value sets to counts, dropping any set that hit the cap. */
function distinctCounts(sets: ReadonlyMap<number, Set<string>>): Record<number, number> | undefined {
  const counts: Record<number, number> = {};
  for (const [index, values] of sets) if (values.size < MAX_DISTINCT_VALUES) counts[index] = values.size;
  return Object.keys(counts).length ? counts : undefined;
}

/** Reads a case-insensitive file extension from a display name. */
export function evidenceExtension(name: string): string {
  return /\.([a-z\d]+)$/i.exec(name)?.[1].toLowerCase() ?? "";
}

/** Classifies filenames conservatively so unknown tables require human confirmation. */
export function classifyEvidence(file: File): EvidenceRole | null {
  const ext = evidenceExtension(file.name);
  if (/^(pdf|jpg|jpeg|png|eml|html|htm|txt|json)$/.test(ext)) return "document";
  if (!/^(csv|xlsx|gz)$/.test(ext)) return null;
  const words = file.name.toLowerCase().replace(/[^a-z\d]+/g, " ");
  return ROLE_PATTERNS.find(([, pattern]) => pattern.test(words))?.[0] ?? null;
}

/** Returns a user-facing rejection reason before reading an input file. */
export function validateEvidence(file: File): string | null {
  if (!EVIDENCE_ACCEPT.split(",").includes(`.${evidenceExtension(file.name)}`)) return "Unsupported format";
  if (file.size === 0) return "Empty file";
  if (file.size > MAX_EVIDENCE_FILE_BYTES) return "File exceeds 64 MB";
  return null;
}

const ARCHIVE_MEDIA_TYPES: Readonly<Record<string, string>> = {
  csv: "text/csv", gz: "application/gzip", pdf: "application/pdf", jpg: "image/jpeg", jpeg: "image/jpeg",
  png: "image/png", eml: "message/rfc822", html: "text/html", htm: "text/html", txt: "text/plain",
  json: "application/json", xlsx: "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
};

/** Original archive path of each expanded member, used to rebuild `records/` for scheme mining. */
const ARCHIVE_PATHS = new WeakMap<File, string>();
const CASE_RECORD_EXTENSIONS = /^(csv|html|htm|pdf|txt|eml|png|jpg|jpeg)$/;

/**
 * Returns where a file goes in an uploaded case (`ledger.csv.gz`, `ledger.csv` or `records/<path>`),
 * or `null` when the scanner cannot use it. ZIP members keep their folders, which the scanner reads
 * to tell record kinds apart.
 */
export function caseUploadPath(evidence: Pick<ImportedEvidence, "file" | "role">): string | null {
  const ext = evidenceExtension(evidence.file.name);
  if (evidence.role === "ledger") return ext === "gz" ? "ledger.csv.gz" : ext === "csv" ? "ledger.csv" : null;
  if (!CASE_RECORD_EXTENSIONS.test(ext)) return null;
  const path = ARCHIVE_PATHS.get(evidence.file) ?? evidence.file.name.replace(/[^A-Za-z0-9_.[\]-]+/g, "-").replace(/^[.-]+/, "");
  return path ? `records/${path}` : null;
}

/** Skips folder entries and operating-system metadata that archive tools add. */
function isArchiveNoise(path: string): boolean {
  return path.endsWith("/") || path.startsWith("__MACOSX/") || path.split("/").some((part) => part.startsWith("."));
}

/**
 * Replaces each ZIP bundle with its member files so every member is validated, classified and
 * extracted like a file added on its own. Members keep their folder in a path-free name
 * (`records.zip` › `company/staff-directory.csv` becomes `records_company_staff-directory.csv`)
 * because the connected intake API rejects filenames with a path.
 */
export async function expandCaseUploads(selected: readonly File[]): Promise<{ files: File[]; errors: string[] }> {
  const files: File[] = [];
  const errors: string[] = [];
  for (const file of selected) {
    if (evidenceExtension(file.name) !== "zip") {
      files.push(file);
      continue;
    }
    try {
      if (file.size > MAX_EVIDENCE_FILE_BYTES) throw new Error("File exceeds 64 MB");
      if (typeof DecompressionStream !== "function") throw new Error("This browser cannot decompress ZIP files");
      const bytes = await file.arrayBuffer();
      const members = archiveMembers(bytes, {
        label: "ZIP",
        maxMembers: MAX_CASE_FILES * 2,
        maxMemberBytes: MAX_EVIDENCE_FILE_BYTES,
        maxExpandedBytes: MAX_CASE_BYTES,
        limitMessage: "Archive exceeds 64 MB per file or 256 MB expanded",
      }).filter(({ path }) => !isArchiveNoise(path));
      const stem = file.name.replace(/\.zip$/i, "").replace(/[^a-z\d_.-]+/gi, "-");
      let added = 0;
      for (const member of members) {
        const name = `${stem}_${member.path.replace(/\//g, "_")}`;
        const ext = evidenceExtension(member.path);
        if (!(ext in ARCHIVE_MEDIA_TYPES) || (ext === "json" && !CONNECTED_INTAKE)) {
          errors.push(`${name} · Unsupported format`);
          continue;
        }
        const data = await expandArchiveMember(bytes, member, "ZIP");
        const expanded = new File([data], name, { type: ARCHIVE_MEDIA_TYPES[ext], lastModified: file.lastModified });
        ARCHIVE_PATHS.set(expanded, member.path);
        files.push(expanded);
        added += 1;
      }
      if (added === 0) errors.push(`${file.name} · No supported files in the archive`);
    } catch (error) {
      errors.push(`${file.name} · ${error instanceof Error ? error.message : "The browser could not read this archive"}`);
    }
  }
  return { files, errors };
}

/** Formats the original file size in a compact label. */
export function evidenceSize(bytes: number): string {
  if (bytes >= 1024 * 1024) return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
  if (bytes >= 1024) return `${Math.round(bytes / 1024)} KB`;
  return `${bytes} B`;
}

/** Returns a bounded-fidelity CSV table and counts without retaining every source line. */
async function parseCsv(stream: ReadableStream<Uint8Array>, parser: string, ledger = false): Promise<Extracted> {
  const reader = stream.getReader();
  const decoder = new TextDecoder("utf-8", { fatal: true });
  const preview: string[][] = [];
  let row: string[] = [];
  let cell = "";
  let headers: string[] | null = null;
  let lines = 0;
  let bytes = 0;
  let state: "plain" | "quoted" | "closed" = "plain";
  let sawCr = false;
  const distinct = new Map<number, Set<string>>();
  // Record exports (records.zip) wrap the table in "label,value" lines: a block that starts with
  // "Record,<title>" before the header, and optional totals after the last row.
  const notes: EvidenceField[] = [];
  let section: "start" | "preamble" | "header" | "table" | "footer" = "start";

  /** Keeps one record-export label and value as an extracted field. */
  function addNote([label, value]: string[]) {
    if (notes.length < MAX_RECORD_NOTES) notes.push({ label: label.trim().slice(0, PREVIEW_CELL_LENGTH), value: value.trim().slice(0, PREVIEW_CELL_LENGTH) });
  }

  /** Finishes one column, with hard bounds on both memory and preview text. */
  function finishCell() {
    if (row.length >= MAX_COLUMNS) throw new Error("Table exceeds 256 columns");
    row.push(cell);
    cell = "";
    state = "plain";
  }

  /** Finishes one record, retaining only the original headers, record-export notes and a small preview. */
  function finishRow() {
    finishCell();
    const current = row;
    row = [];
    if (current.length === 1 && current[0].trim() === "") {
      if (section === "preamble") section = "header";
      return;
    }
    if (section === "start" && !ledger && current.length === 2 && current[0].trim() === "Record") section = "preamble";
    if (section === "preamble" && current.length === 2) {
      addNote(current);
      return;
    }
    if (!headers) {
      headers = current.map((column) => column.trim().slice(0, PREVIEW_CELL_LENGTH));
      if (ledger) for (const index of entryColumns(headers)) distinct.set(index, new Set());
      if (section !== "start") section = "table";
      return;
    }
    if (section === "table" && current.length === 2 && headers.length !== 2) section = "footer";
    if (section === "footer") {
      if (current.length !== 2) throw new Error("A table row follows the record totals");
      addNote(current);
      return;
    }
    if (current.length !== headers.length) throw new Error("A table row has a different number of columns from the header");
    lines += 1;
    for (const [index, values] of distinct) {
      if (values.size < MAX_DISTINCT_VALUES) values.add(current[index].trim());
    }
    if (preview.length < PREVIEW_ROWS) preview.push(current.map((value) => value.slice(0, PREVIEW_CELL_LENGTH)));
  }

  /** Advances the CSV parser across chunk boundaries and quoted line breaks. */
  function consume(chunk: string) {
    for (const character of chunk) {
      if (sawCr) {
        sawCr = false;
        if (character === "\n") continue;
      }
      if (character === "\0") throw new Error("Table contains binary data");
      if (state === "quoted") {
        if (character === '"') state = "closed";
        else cell += character;
      } else if (character === "," || character === "\n" || character === "\r") {
        if (character === ",") finishCell();
        else {
          finishRow();
          sawCr = character === "\r";
        }
      } else if (state === "closed") {
        if (character !== '"') throw new Error("Unexpected text after a quoted table value");
        cell += '"';
        state = "quoted";
      } else if (character === '"') {
        if (cell) throw new Error("Unexpected quote in an unquoted table value");
        state = "quoted";
      } else {
        cell += character;
      }
      if (cell.length > MAX_CELL_LENGTH) throw new Error("A table value exceeds the extraction limit");
    }
  }

  try {
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      bytes += value.byteLength;
      if (bytes > MAX_DECOMPRESSED_BYTES) throw new Error("Expanded table exceeds 1 GB");
      consume(decoder.decode(value, { stream: true }));
    }
    consume(decoder.decode());
    const isQuoted = () => state === "quoted";
    if (isQuoted()) throw new Error("A quoted table value was never closed");
    if (cell || row.length > 0) finishRow();
  } catch (error) {
    await reader.cancel().catch(() => {});
    throw error;
  } finally {
    reader.releaseLock();
  }

  const columns = previewColumns(headers);
  if (!columns) throw new Error("No header row found");
  const number = new Intl.NumberFormat();
  return {
    status: "extracted",
    detail: `${number.format(lines)} ${rowNoun(lines, ledger)} · ${columns.length} ${columns.length === 1 ? "column" : "columns"}`,
    fields: [{ label: "Rows", value: String(lines) }, { label: "Columns", value: String(columns.length) }, ...notes],
    source: { kind: "table", headers: columns, rows: preview },
    parser: notes.length ? `${parser} · record export` : parser,
    distinctValues: distinctCounts(distinct),
  };
}

/** Narrows the CSV headers supplied by the streaming parser after its callbacks finish. */
function previewColumns(headers: string[] | null): string[] | null {
  return headers?.some(Boolean) ? headers : null;
}

/** Reads the start of a text file as inert source and extracts visible email headers. */
async function readText(file: File, ext: string): Promise<Extracted> {
  const text = await file.slice(0, MAX_TEXT_BYTES).text();
  if (!text.trim() || text.includes("\0")) throw new Error("No readable text found");
  const fields: EvidenceField[] = [];
  if (ext === "eml") {
    const header = text.split(/\r?\n\r?\n/, 1)[0].replace(/\r?\n[\t ]+/g, " ");
    for (const label of ["From", "To", "Date", "Subject"]) {
      const value = new RegExp(`^${label}:[ \\t]*(.+)$`, "im").exec(header)?.[1];
      if (value) fields.push({ label, value: value.trim().slice(0, PREVIEW_CELL_LENGTH) });
    }
  }
  const truncated = file.size > MAX_TEXT_BYTES;
  return {
    status: "extracted",
    fields,
    detail: truncated ? "Text preview · first 512 KB" : "Text preview",
    source: { kind: "text", text },
    parser: ext === "eml" ? "Email headers" : "Plain text preview",
  };
}

/** Computes a SHA-256 fingerprint when the browser exposes Web Crypto. */
async function evidenceDigest(file: File): Promise<string | null> {
  if (!globalThis.crypto?.subtle) return null;
  const digest = await crypto.subtle.digest("SHA-256", await file.arrayBuffer());
  return Array.from(new Uint8Array(digest), (value) => value.toString(16).padStart(2, "0")).join("");
}

/** Normalizes matching text consistently for the index and the operator's query. */
export function normalizeEvidenceSearch(value: string): string {
  return value.normalize("NFC").toLowerCase().replace(/\s+/g, " ").trim();
}

/** Identifies a document whose fields came from a model response. */
export function wasReadByModel(evidence: ImportedEvidence): boolean {
  return Boolean(evidence.intakeDocument && evidence.intakeDocument.model_version !== "deterministic");
}

/** Indexes extracted fields and source quotes for the current case's Evidence search. */
function indexEvidence(evidence: ImportedEvidence): string {
  const document = evidence.intakeDocument;
  const citations = document
    ? [...document.fields, ...document.transactions.flatMap((row) => row.fields)]
        .flatMap(({ citation, value }) => citation ? [citation.text, String(value ?? "")] : [])
    : [];
  const pdfText = evidence.parser === PDF_PARSER && evidence.source?.kind === "text" ? [evidence.source.text] : [];
  return [
    ...evidence.fields.map(({ label, value }) => `${label} ${value}`),
    ...citations,
    ...pdfText,
  ].map(normalizeEvidenceSearch).filter(Boolean).join("\n");
}

/** Reads, extracts and indexes one file through its selected parser. */
export async function extractEvidence(
  file: PendingEvidence & { role: EvidenceRole },
  onStage?: (stage: EvidenceStage) => void,
): Promise<ImportedEvidence> {
  onStage?.("read");
  const evidence = await readAndExtract(file, () => onStage?.("extract"));
  if (evidence.status !== "extracted") return evidence;
  onStage?.("index");
  return { ...evidence, searchText: indexEvidence(evidence) };
}

/** Reads local evidence or sends an explicitly selected document to the connected service. */
async function readAndExtract(
  { id, file, role, intakeType }: PendingEvidence & { role: EvidenceRole },
  onExtract: () => void,
): Promise<ImportedEvidence> {
  const invalid = validateEvidence(file);
  let sha256: string | null = null;
  try {
    if (invalid) throw new Error(invalid);
    sha256 = await evidenceDigest(file).catch(() => null);
    onExtract();

    const ext = evidenceExtension(file.name);
    const base = { id, file, role, sha256, intakeType };
    if (role === "document" && intakeType) {
      const intakeDocument = await uploadIntakeDocument(intakeType, file);
      const fields = intakeDocument.fields.flatMap(({ key, value }) =>
        value === null ? [] : [{ label: key.replace(/_/g, " "), value: String(value) }]);
      return {
        ...base,
        intakeDocument,
        status: "extracted",
        fields,
        detail: `${fields.length} ${fields.length === 1 ? "field" : "fields"} from ${intakeDocument.model_version}`,
        parser: intakeDocument.model_version,
        source: { kind: "file" },
      };
    }
    const ledger = role === "ledger";
    if (ext === "csv") return { ...base, ...await parseCsv(file.stream(), "CSV parser", ledger) };
    if (ext === "gz") {
      if (typeof DecompressionStream !== "function") throw new Error("This browser cannot decompress GZ files");
      const stream = file.stream().pipeThrough(new DecompressionStream("gzip"));
      return { ...base, ...await parseCsv(stream, "Gzip and CSV parser", ledger) };
    }
    if (/^(eml|html|htm|txt|json)$/.test(ext)) return { ...base, ...await readText(file, ext) };
    if (ext === "pdf") {
      const { readPdfText } = await import("../utils/readPdfText");
      const pdf = await readPdfText(file);
      const pages = `${pdf.pages} ${pdf.pages === 1 ? "page" : "pages"}`;
      if (!pdf.text) {
        return {
          ...base, status: "unprocessed", fields: [{ label: "Pages", value: String(pdf.pages) }],
          detail: `${pages} · no text layer (scanned)`, parser: PDF_PARSER, source: { kind: "file" },
        };
      }
      return {
        ...base, status: "extracted",
        fields: [{ label: "Pages", value: String(pdf.pages) }, { label: "Characters", value: String(pdf.text.length) }],
        detail: pdf.truncated ? `${pages} · text from first ${pdf.pagesRead}` : `${pages} · text extracted`,
        parser: PDF_PARSER,
        source: { kind: "text", text: pdf.text },
      };
    }
    if (ext === "xlsx") {
      const { readWorkbook } = await import("../utils/readWorkbook");
      const rows = await readWorkbook(file);
      const [firstRow, ...data] = rows;
      if (!firstRow) throw new Error("No rows found in the first worksheet");
      const toText = (value: typeof firstRow[number]) => {
        if (value instanceof Date) return value.toISOString().slice(0, 10);
        return String(value ?? "").slice(0, PREVIEW_CELL_LENGTH);
      };
      const headers = firstRow.map((cell) => toText(cell).trim());
      if (!headers.some(Boolean)) throw new Error("No header row found in the first worksheet");
      const distinct = new Map<number, Set<string>>(
        (ledger ? entryColumns(headers) : []).map((index) => [index, new Set(data.map((row) => toText(row[index]).trim()))]));
      return {
        ...base, status: "extracted",
        distinctValues: distinctCounts(distinct),
        detail: `First sheet · ${data.length.toLocaleString()} ${rowNoun(data.length, ledger)} · ${headers.length} ${headers.length === 1 ? "column" : "columns"}`,
        fields: [{ label: "Rows", value: String(data.length) }, { label: "Columns", value: String(headers.length) }],
        source: { kind: "table", headers, rows: data.slice(0, PREVIEW_ROWS).map((row) => row.map(toText)) },
        parser: "XLSX first worksheet",
      };
    }

    return {
      ...base,
      status: "unprocessed",
      fields: [],
      detail: "Image stored · text not extracted",
      parser: null,
      source: { kind: "file" },
    };
  } catch (error) {
    const uploadUnknown = intakeType !== undefined &&
      (error instanceof TransportError || (error instanceof ApiError && error.code === "malformed_response"));
    return {
      id, file, role, intakeType, sha256,
      status: uploadUnknown ? "unprocessed" : "failed",
      fields: [],
      detail: uploadUnknown
        ? "The upload result is unknown. Re-extract to check for a saved result or retry."
        : error instanceof Error ? error.message : "The browser could not read this file",
      parser: null,
      source: intakeType ? { kind: "file" } : null,
    };
  }
}
