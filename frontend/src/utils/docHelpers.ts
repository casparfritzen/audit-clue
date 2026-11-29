/**
 * Document parsing and presentation helpers shared across the Checks table and Exhibit renderers.
 * All parsing operates purely on escaped plain-text arrays from the safe contract views
 * (`TableDocView`, `TextDocView`, `ImageDocView`). Never parses or emits raw HTML.
 */
import { EXHIBIT_LETTERS } from "../config";
import type { TableDocView, TextBlock } from "../types/contract";

/** Exhibit letter (`A`, `B`, `C`, ...) for a zero-based document index. */
export function exhibitLetter(index: number): string {
  return EXHIBIT_LETTERS[index] ?? String(index + 1);
}

/** Turns a Cortea filename like `entry_correspondence-33450.html` into `Correspondence`. */
export function docDisplayName(filename: string): string {
  const cleaned = filename
    .replace(/\.[a-z0-9]+$/i, "")
    .replace(/-[A-Z0-9-]*\d[\w-]*$/, "")
    .replace(/^entry_/, "")
    .replace(/[_-]+/g, " ")
    .trim();
  return cleaned.length > 0 ? cleaned.charAt(0).toUpperCase() + cleaned.slice(1) : filename;
}

/** Compact source display for the Checks table `Source` column. */
export function shortSourceName(source: string | null): string {
  if (!source) return "Server rule";
  if (source.startsWith("ledger")) return "Ledger";
  if (source.startsWith("GET")) return "Standing claims";
  if (source.startsWith("raw_data")) return "PBC cache";
  const parts = source.split("/").filter(Boolean);
  return parts[parts.length - 1] ?? source;
}

/** Parses `YYYY-MM-DD[ HH:MM]` or `MM/DD/YYYY` strings into local `Date` objects. */
export function parseTimestamp(value: string | null | undefined): Date | null {
  if (!value) return null;
  let match = /^(\d{4})-(\d{2})-(\d{2})(?:[ T](\d{2}):(\d{2}))?/.exec(value.trim());
  if (match) {
    return new Date(
      Number(match[1]),
      Number(match[2]) - 1,
      Number(match[3]),
      match[4] ? Number(match[4]) : 23,
      match[5] ? Number(match[5]) : 59
    );
  }
  match = /^(\d{2})\/(\d{2})\/(\d{4})$/.exec(value.trim());
  if (match) {
    return new Date(Number(match[3]), Number(match[1]) - 1, Number(match[2]), 23, 59);
  }
  return null;
}

/** Formats a `Date` as 24-hour `HH:MM`. */
export function formatTime24(date: Date): string {
  return `${String(date.getHours()).padStart(2, "0")}:${String(date.getMinutes()).padStart(2, "0")}`;
}

/** Parses `"Callum E. Northwood (685615)"` into `{ name, id }`. */
export function parsePersonLabel(raw: string | null | undefined): { name: string; id: string } {
  const text = (raw ?? "").trim();
  const match = /^(.*?)\s*\((\d+)\)\s*$/.exec(text);
  return match ? { name: match[1].trim(), id: match[2] } : { name: text || "Unknown", id: "" };
}

/** Parses `"Callum E. Northwood (Person ID P-5615)"` into `{ name, id }`. */
export function parseMailParticipant(raw: string | null | undefined): { name: string; id: string } {
  const text = (raw ?? "").trim();
  const match = /^(.*?)\s*\(Person ID ([^)]+)\)/.exec(text);
  return match ? { name: match[1].trim(), id: match[2].trim() } : { name: text, id: "" };
}

/** Extracts up to 2 uppercase initials from a person's display name (skipping middle initials like `E.`). */
export function initialsOf(name: string): string {
  const parts = name
    .trim()
    .split(/\s+/)
    .filter((word) => /^[A-Z]/.test(word) && !/\.$/.test(word));
  if (parts.length === 0) return name.slice(0, 2).toUpperCase() || "?";
  if (parts.length === 1) return parts[0].slice(0, 2).toUpperCase();
  return `${parts[0][0]}${parts[parts.length - 1][0]}`.toUpperCase();
}

export interface InlineDiffParts {
  prefix: string;
  removed: string;
  added: string;
  suffix: string;
}

/** Splits two strings into shared prefix/suffix and changed middle segments for change-history diffs. */
export function splitInlineDiff(before: string, after: string): InlineDiffParts {
  let prefixLen = 0;
  while (prefixLen < before.length && prefixLen < after.length && before[prefixLen] === after[prefixLen]) {
    prefixLen += 1;
  }
  let suffixLen = 0;
  while (
    suffixLen < before.length - prefixLen &&
    suffixLen < after.length - prefixLen &&
    before[before.length - 1 - suffixLen] === after[after.length - 1 - suffixLen]
  ) {
    suffixLen += 1;
  }
  if (prefixLen < 3) prefixLen = 0;
  if (suffixLen < 3) suffixLen = 0;
  return {
    prefix: before.slice(0, prefixLen),
    removed: before.slice(prefixLen, before.length - suffixLen),
    added: after.slice(prefixLen, after.length - suffixLen),
    suffix: suffixLen > 0 ? before.slice(before.length - suffixLen) : "",
  };
}

/** True when a CSV table view represents a Cortea entry change history. */
export function isChangeHistoryTable(view: TableDocView): boolean {
  return view.columns[0] === "Changed at" && view.columns.includes("Old value") && view.columns.includes("New value");
}

export interface ParsedMailMessage {
  fromRaw: string;
  fromName: string;
  fromId: string;
  toName: string;
  sentRaw: string;
  sentLabel: string;
  subjectRaw: string;
  paragraphs: string[];
  hasOwnSubject: boolean;
}

export interface ParsedMailThread {
  title: string;
  threadSubject: string;
  metaLine: string;
  messages: ParsedMailMessage[];
}

function stripReplyPrefix(subject: string): string {
  return subject.replace(/^(re|fw|fwd):\s*/i, "").trim();
}

/** Detects whether a `TextDocView` block list is a structured Cortea mail archive thread. */
export function isMailThreadBlocks(blocks: TextBlock[]): boolean {
  return blocks.some((block) => block.type === "row" && block.cells[0] === "From");
}

/** Parses Cortea correspondence blocks into structured thread messages for clean rendering. */
export function parseMailThread(blocks: TextBlock[]): ParsedMailThread | null {
  if (!isMailThreadBlocks(blocks)) return null;

  const rawMessages: Array<{ hdr: Record<string, string>; paragraphs: string[] }> = [];
  let current: { hdr: Record<string, string>; paragraphs: string[] } | null = null;
  let preambleTitle = "Correspondence";

  blocks.forEach((block, idx) => {
    if (block.type === "row" && block.cells[0] === "From") {
      current = { hdr: {}, paragraphs: [] };
      rawMessages.push(current);
    }
    if (!current) {
      if (block.type === "p" && idx === 0 && block.text.length < 90) {
        preambleTitle = block.text;
      }
      return;
    }
    if (block.type === "row") {
      const key = (block.cells[0] ?? "").trim();
      const val = (block.cells[1] ?? "").trim();
      if (key) current.hdr[key] = val;
    } else if (block.text.trim().length > 0) {
      current.paragraphs.push(block.text);
    }
  });

  if (rawMessages.length === 0) return null;

  const threadSubject = stripReplyPrefix(rawMessages[0].hdr.Subject ?? "");
  const participants: string[] = [];

  const messages: ParsedMailMessage[] = rawMessages.map((msg, index) => {
    const from = parseMailParticipant(msg.hdr.From);
    const to = parseMailParticipant(msg.hdr.To);
    if (from.name && !participants.includes(from.name)) participants.push(from.name);
    const parsedTime = parseTimestamp(msg.hdr.Sent);
    const sentLabel = parsedTime
      ? `${parsedTime.toLocaleDateString("en-GB", { weekday: "short", day: "numeric", month: "short" })}, ${formatTime24(parsedTime)}`
      : msg.hdr.Sent ?? "";
    const subjectRaw = msg.hdr.Subject ?? "";
    const normalizedSubj = stripReplyPrefix(subjectRaw);
    return {
      fromRaw: msg.hdr.From ?? "",
      fromName: from.name,
      fromId: from.id,
      toName: to.name,
      sentRaw: msg.hdr.Sent ?? "",
      sentLabel,
      subjectRaw,
      paragraphs: msg.paragraphs,
      hasOwnSubject: index > 0 && normalizedSubj.length > 0 && normalizedSubj !== threadSubject,
    };
  });

  const countText = `${messages.length} ${messages.length === 1 ? "message" : "messages"}`;
  const metaLine = participants.length > 0 ? `${countText} · ${participants.join(", ")}` : countText;

  return {
    title: preambleTitle === "Correspondence" ? "Correspondence" : "Correspondence",
    threadSubject: threadSubject || preambleTitle,
    metaLine,
    messages,
  };
}

/** True when a held document is a PDF (by content type, or by extension when the type is generic). */
export function isPdfDocument(contentType: string | null | undefined, filename: string): boolean {
  const type = (contentType ?? "").toLowerCase();
  if (type === "application/pdf") return true;
  return (type === "" || type === "application/octet-stream") && /\.pdf$/i.test(filename);
}

/** One block of a PDF's embedded text: consecutive `Label: value` lines, or one plain line. */
export type PdfTextBlock =
  | { kind: "fields"; fields: Array<{ label: string; value: string; line: string }> }
  | { kind: "line"; line: string };

export interface PdfTextSummary {
  /** First non-empty line of the embedded text (usually the issuer), shown as the card header. */
  heading: string | null;
  blocks: PdfTextBlock[];
}

const PDF_FIELD_LINE = /^([A-Za-z][A-Za-z0-9 .#/&'()-]{0,31}):\s+(\S.*)$/;

/**
 * Splits server-extracted PDF text (`ImageDocView.text`, from pypdf) into display blocks in
 * reading order. Lines shaped `Label: value` are grouped into field grids; every other line is
 * kept verbatim. Nothing is reordered, inferred or dropped except blank lines.
 */
export function summarizePdfText(text: string | null | undefined): PdfTextSummary {
  const lines = (text ?? "")
    .split("\n")
    .map((line) => line.trim())
    .filter((line) => line.length > 0);
  if (lines.length === 0) return { heading: null, blocks: [] };

  const [first, ...rest] = lines;
  const headingIsField = PDF_FIELD_LINE.test(first);
  const heading = headingIsField ? null : first;
  const body = headingIsField ? lines : rest;

  const blocks: PdfTextBlock[] = [];
  for (const line of body) {
    const match = PDF_FIELD_LINE.exec(line);
    if (match) {
      const field = { label: match[1].trim(), value: match[2].trim(), line };
      const last = blocks[blocks.length - 1];
      if (last && last.kind === "fields") last.fields.push(field);
      else blocks.push({ kind: "fields", fields: [field] });
    } else {
      blocks.push({ kind: "line", line });
    }
  }
  return { heading, blocks };
}

/** One display group of a non-mail `TextDocView`, in source order. */
export type TextDocGroup =
  | { kind: "p"; text: string }
  | { kind: "pairs"; pairs: Array<{ label: string; value: string }> }
  | { kind: "rows"; rows: string[][] };

/** Longest line that can still read as a field label (`Accepted on`, `Supplier ID`). */
const FIELD_LABEL_MAX_CHARS = 40;
const FIELD_LABEL_MAX_WORDS = 5;
/** Longest line accepted as a field value; longer lines stay paragraphs. */
const FIELD_VALUE_MAX_CHARS = 160;
/** Letters, spaces and `' & / -` only, with an optional trailing colon. */
const FIELD_LABEL_SHAPE = /^\p{Lu}[\p{L} '&/-]*:?$/u;
/** A street line such as `8406 Cedar Avenue`; the next line is a town, not a label. */
const STREET_LINE = /^\d+[A-Za-z]?\s+\p{Lu}\p{Ll}+(\s+\p{Lu}\p{Ll}+)+$/u;
/**
 * Two sentences in one line (`... account. It is ...`) never read as one field value. The word
 * before the stop must be 2+ lowercase letters, so initials (`Zara K. Pemwood`) and `No.` pass.
 */
const MULTI_SENTENCE = /\p{Ll}{2,}[.!?]\s+\p{Lu}/u;

/**
 * True when a line is shaped like a form label: short, sentence case, no digits or punctuation.
 * Words after the first must start lowercase or be short acronyms (`ID`, `VAT`), which keeps
 * names and places such as `Dorway Bearings LLC` or `Ashby Cross` out.
 */
function isFieldLabel(text: string): boolean {
  if (text.length < 2 || text.length > FIELD_LABEL_MAX_CHARS) return false;
  if (!FIELD_LABEL_SHAPE.test(text) || !/\p{Ll}/u.test(text)) return false;
  const words = text.replace(/:$/, "").split(/\s+/);
  if (words.length > FIELD_LABEL_MAX_WORDS) return false;
  return words.slice(1).every((word) => /^[\p{Ll}&/]/u.test(word) || /^\p{Lu}{2,5}$/u.test(word));
}

/** True when a line can be the value under a label: one short sentence at most. */
function isFieldValue(text: string): boolean {
  return text.length > 0 && text.length <= FIELD_VALUE_MAX_CHARS && !MULTI_SENTENCE.test(text);
}

type RunItem = { kind: "p"; text: string } | { kind: "pair"; label: string; value: string };

/**
 * Pairs a run of consecutive paragraph lines into label/value fields. HTML forms laid out with
 * `<div>`s (`<div class="lb">Accepted on</div><div>7 February 2025</div>`) reach the browser as
 * one paragraph per line, so the label/value structure has to be recovered from the text.
 *
 * Rules, all conservative: the label line must pass `isFieldLabel`, must not follow a street
 * line, and the value line must pass `isFieldValue`. A dynamic programme picks the pairing with
 * the highest score (1 per pair, 0.5 when the value itself looks like a label, so a title line is
 * not paired with the real first label). Pairs that do not sit next to another pair revert to
 * paragraphs. No text is added, dropped or reordered.
 */
function pairParagraphRun(lines: string[]): RunItem[] {
  const n = lines.length;
  const canLabel = lines.map((line, i) => isFieldLabel(line) && !(i > 0 && STREET_LINE.test(lines[i - 1])));
  const best = new Array<number>(n + 2).fill(0);
  const pairAt = new Array<boolean>(n).fill(false);
  for (let i = n - 1; i >= 0; i -= 1) {
    best[i] = best[i + 1];
    if (canLabel[i] && i + 1 < n && isFieldValue(lines[i + 1])) {
      const score = (isFieldLabel(lines[i + 1]) ? 0.5 : 1) + best[i + 2];
      if (score > best[i]) {
        best[i] = score;
        pairAt[i] = true;
      }
    }
  }

  const items: RunItem[] = [];
  for (let i = 0; i < n; ) {
    if (pairAt[i]) {
      items.push({ kind: "pair", label: lines[i], value: lines[i + 1] });
      i += 2;
    } else {
      items.push({ kind: "p", text: lines[i] });
      i += 1;
    }
  }

  return items.flatMap((item, index): RunItem[] => {
    if (item.kind === "p") return [item];
    const hasNeighbour = items[index - 1]?.kind === "pair" || items[index + 1]?.kind === "pair";
    return hasNeighbour
      ? [item]
      : [
          { kind: "p", text: item.label },
          { kind: "p", text: item.value },
        ];
  });
}

/**
 * Groups `TextDocView` blocks for display: consecutive server table rows become one `rows`
 * group, consecutive paragraph lines that read as label/value fields become one `pairs` group,
 * and every other paragraph stays a paragraph. Source order is kept.
 */
export function groupTextBlocks(blocks: TextBlock[]): TextDocGroup[] {
  const groups: TextDocGroup[] = [];
  let pending: string[] = [];

  const flushParagraphs = () => {
    for (const item of pairParagraphRun(pending)) {
      const last = groups[groups.length - 1];
      if (item.kind === "p") groups.push({ kind: "p", text: item.text });
      else if (last && last.kind === "pairs") last.pairs.push({ label: item.label, value: item.value });
      else groups.push({ kind: "pairs", pairs: [{ label: item.label, value: item.value }] });
    }
    pending = [];
  };

  for (const block of blocks) {
    if (block.type === "p") {
      pending.push(block.text);
      continue;
    }
    flushParagraphs();
    const last = groups[groups.length - 1];
    if (last && last.kind === "rows") last.rows.push(block.cells);
    else groups.push({ kind: "rows", rows: [block.cells] });
  }
  flushParagraphs();
  return groups;
}
