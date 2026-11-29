/**
 * Display formatters for amounts, counts, timestamps and codes.
 * Every formatter returns an explicit placeholder ("—" or "unknown") for missing values.
 */

const USD = new Intl.NumberFormat("en-US", {
  style: "currency",
  currency: "USD",
  minimumFractionDigits: 2,
  maximumFractionDigits: 2,
});

const COUNT = new Intl.NumberFormat("en-US");

/** Formats a ledger amount as US dollars, e.g. `$31,014.83`. */
export function formatUsd(amount: number | null | undefined): string {
  return typeof amount === "number" && Number.isFinite(amount) ? USD.format(amount) : "—";
}

/** Formats an integer count with thousands separators. */
export function formatCount(value: number | null | undefined): string {
  return typeof value === "number" && Number.isFinite(value) ? COUNT.format(value) : "—";
}

/**
 * Count plus correctly pluralised noun, e.g. `plural(1, "entry", "entries")` → `1 entry`,
 * `plural(3, "PBC unit")` → `3 PBC units`. Counts use thousands separators.
 */
export function plural(count: number, singular: string, pluralForm: string = `${singular}s`): string {
  return `${formatCount(count)} ${count === 1 ? singular : pluralForm}`;
}

function parseIso(iso: string | null | undefined): Date | null {
  if (!iso) return null;
  const date = new Date(iso);
  return Number.isNaN(date.getTime()) ? null : date;
}

function pad(value: number): string {
  return value.toString().padStart(2, "0");
}

/** Local 24-hour clock time `HH:MM`, or "—" when the timestamp is missing. */
export function formatClock(iso: string | null | undefined): string {
  const date = parseIso(iso);
  return date ? `${pad(date.getHours())}:${pad(date.getMinutes())}` : "—";
}

/** Local 24-hour clock time with seconds `HH:MM:SS`. */
export function formatClockSeconds(iso: string | null | undefined): string {
  const date = parseIso(iso);
  return date ? `${pad(date.getHours())}:${pad(date.getMinutes())}:${pad(date.getSeconds())}` : "—";
}

const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

/** Local date and time, e.g. `28 Nov 18:02`. */
export function formatDateTime(iso: string | null | undefined): string {
  const date = parseIso(iso);
  if (!date) return "—";
  return `${date.getDate()} ${MONTHS[date.getMonth()]} ${pad(date.getHours())}:${pad(date.getMinutes())}`;
}

/** Scan duration, e.g. `0.7s`. */
export function formatSeconds(seconds: number | null | undefined): string {
  return typeof seconds === "number" && Number.isFinite(seconds) ? `${seconds.toFixed(1)}s` : "—";
}

/** Turns a detector code such as `duplicate_double_paid_invoice` into sentence case. */
export function humanizeCode(code: string): string {
  const text = code.replace(/[_-]+/g, " ").trim();
  return text.length > 0 ? text.charAt(0).toUpperCase() + text.slice(1) : code;
}

/** Short format label for a Cortea MIME type. */
export function contentTypeLabel(contentType: string): string {
  const type = contentType.toLowerCase();
  if (type.includes("csv")) return "CSV";
  if (type.includes("html")) return "HTML";
  if (type.includes("pdf")) return "PDF";
  if (type.includes("jpeg") || type.includes("jpg")) return "JPEG";
  if (type.includes("png")) return "PNG";
  return "FILE";
}

/** Renders one ClickHouse cell value as plain text. */
export function cellText(value: unknown): string {
  if (value === null || value === undefined) return "";
  if (typeof value === "string") return value;
  if (typeof value === "number" || typeof value === "boolean") return String(value);
  return JSON.stringify(value);
}

/** Seconds from now until an ISO timestamp. Negative when it is in the past, null if unparsable. */
export function secondsUntil(iso: string | null | undefined, nowMs: number): number | null {
  const date = parseIso(iso);
  return date ? Math.round((date.getTime() - nowMs) / 1000) : null;
}
