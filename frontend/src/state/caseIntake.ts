/** Browser-local evidence intake: bounded reads, filename-based roles and source previews. */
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

export interface PendingEvidence {
  id: string;
  file: File;
  role: EvidenceRole | null;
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
}

export interface ImportedCase {
  id: string;
  client: string;
  fye: string;
  currency: string;
  refNo: string;
  importedAt: string;
  fileList: ImportedEvidence[];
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
];

export const EVIDENCE_ACCEPT = ".csv,.xlsx,.gz,.pdf,.jpg,.jpeg,.png,.eml,.html,.htm,.txt";
export const MAX_EVIDENCE_FILE_BYTES = 64 * 1024 * 1024;
export const MAX_CASE_FILES = 100;
export const MAX_CASE_BYTES = 256 * 1024 * 1024;
const MAX_DECOMPRESSED_BYTES = 192 * 1024 * 1024;
const MAX_TEXT_BYTES = 512 * 1024;
const PREVIEW_ROWS = 16;
const PREVIEW_CELL_LENGTH = 768;
const MAX_COLUMNS = 256;
const MAX_CELL_LENGTH = 128 * 1024;

type Extracted = Pick<ImportedEvidence, "status" | "fields" | "detail" | "source" | "parser">;

/** Reads a case-insensitive file extension from a display name. */
export function evidenceExtension(name: string): string {
  return /\.([a-z\d]+)$/i.exec(name)?.[1].toLowerCase() ?? "";
}

/** Classifies filenames conservatively so unknown tables require human confirmation. */
export function classifyEvidence(file: File): EvidenceRole | null {
  const ext = evidenceExtension(file.name);
  if (/^(pdf|jpg|jpeg|png|eml|html|htm|txt)$/.test(ext)) return "document";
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

/** Formats the original file size in a compact label. */
export function evidenceSize(bytes: number): string {
  if (bytes >= 1024 * 1024) return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
  if (bytes >= 1024) return `${Math.round(bytes / 1024)} KB`;
  return `${bytes} B`;
}

/** Returns a bounded-fidelity CSV table and counts without retaining every source line. */
async function parseCsv(stream: ReadableStream<Uint8Array>, parser: string): Promise<Extracted> {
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

  /** Finishes one column, with hard bounds on both memory and preview text. */
  function finishCell() {
    if (row.length >= MAX_COLUMNS) throw new Error("Table exceeds 256 columns");
    row.push(cell);
    cell = "";
    state = "plain";
  }

  /** Finishes one record, retaining only the original headers and a small preview. */
  function finishRow() {
    finishCell();
    if (row.length === 1 && row[0].trim() === "") {
      row = [];
      return;
    }
    if (!headers) {
      headers = row.map((column) => column.trim().slice(0, PREVIEW_CELL_LENGTH));
    } else {
      if (row.length !== headers.length) throw new Error("A table row has a different number of columns from the header");
      lines += 1;
      if (preview.length < PREVIEW_ROWS) preview.push(row.map((value) => value.slice(0, PREVIEW_CELL_LENGTH)));
    }
    row = [];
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
      if (bytes > MAX_DECOMPRESSED_BYTES) throw new Error("Expanded table exceeds 192 MB");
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
    detail: `${number.format(lines)} ${lines === 1 ? "row" : "rows"} · ${columns.length} ${columns.length === 1 ? "column" : "columns"}`,
    fields: [{ label: "Rows", value: String(lines) }, { label: "Columns", value: String(columns.length) }],
    source: { kind: "table", headers: columns, rows: preview },
    parser,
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

/** Extracts only what browser-local parsers can substantiate and retains original source. */
export async function extractEvidence({ id, file, role }: PendingEvidence & { role: EvidenceRole }): Promise<ImportedEvidence> {
  const invalid = validateEvidence(file);
  let sha256: string | null = null;
  try {
    if (invalid) throw new Error(invalid);
    sha256 = await evidenceDigest(file).catch(() => null);

    const ext = evidenceExtension(file.name);
    const base = { id, file, role, sha256 };
    if (ext === "csv") return { ...base, ...await parseCsv(file.stream(), "CSV parser") };
    if (ext === "gz") {
      if (typeof DecompressionStream !== "function") throw new Error("This browser cannot decompress GZ files");
      const stream = file.stream().pipeThrough(new DecompressionStream("gzip"));
      return { ...base, ...await parseCsv(stream, "Gzip and CSV parser") };
    }
    if (/^(eml|html|htm|txt)$/.test(ext)) return { ...base, ...await readText(file, ext) };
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
      return {
        ...base, status: "extracted",
        detail: `First sheet · ${data.length.toLocaleString()} ${data.length === 1 ? "row" : "rows"} · ${headers.length} ${headers.length === 1 ? "column" : "columns"}`,
        fields: [{ label: "Rows", value: String(data.length) }, { label: "Columns", value: String(headers.length) }],
        source: { kind: "table", headers, rows: data.slice(0, PREVIEW_ROWS).map((row) => row.map(toText)) },
        parser: "XLSX first worksheet",
      };
    }


    return {
      ...base,
      status: "unprocessed",
      fields: [],
      detail: ext === "pdf" ? "PDF retained as source · text extraction unavailable" : "Image retained as source · OCR unavailable",
      parser: null,
      source: { kind: "file" },
    };
  } catch (error) {
    return {
      id, file, role, sha256,
      status: "failed",
      fields: [],
      detail: error instanceof Error ? error.message : "The browser could not read this file",
      parser: null,
      source: null,
    };
  }
}
