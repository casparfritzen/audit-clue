/** Live document intake over the workbench API, with validation at the HTTP boundary. */
import { API_BASE, CONNECTED_INTAKE, INTAKE_DOCUMENTS_PATH, TIMEOUTS_MS } from "../config";
import { ApiError, fetchTransport } from "./client";
import type { TransportRequest } from "./transport";

export const DOCUMENT_TYPES = ["invoice", "bank_statement"] as const;
export const DOCUMENT_TYPE_LABEL = { invoice: "Invoice", bank_statement: "Bank statement" };
export const REVIEW_DECISIONS = ["approved", "rejected", "needs_evidence"] as const;
export const INTAKE_FIELD_KEYS = {
  invoice: [
    "invoice_number", "supplier_name", "invoice_date", "due_date", "currency",
    "subtotal_minor", "tax_minor", "total_minor",
  ],
  bank_statement: [
    "account_reference", "statement_start", "statement_end", "currency",
    "opening_balance_minor", "closing_balance_minor",
  ],
} as const;
export const INTAKE_TRANSACTION_KEYS = ["posted_on", "reference", "description", "debit_minor", "credit_minor"] as const;

const FILE_FORMATS = [
  { mediaType: "application/pdf", extensions: [".pdf"], label: "PDF", kind: "paged" },
  { mediaType: "image/png", extensions: [".png"], label: "PNG", kind: "paged" },
  { mediaType: "image/jpeg", extensions: [".jpg", ".jpeg"], label: "JPEG", kind: "paged" },
  { mediaType: "text/csv", extensions: [".csv"], label: "CSV", kind: "structured" },
  { mediaType: "application/json", extensions: [".json"], label: "JSON", kind: "structured" },
  {
    mediaType: "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    extensions: [".xlsx"], label: "XLSX", kind: "structured",
  },
] as const;
export const MAX_INTAKE_BYTES = 8 * 1024 * 1024;
const INTAKE_PRACTICE_DEMO_PATH = "/api/intake/demo/practice";

export type IntakeDocumentType = (typeof DOCUMENT_TYPES)[number];
export type ReviewDecision = (typeof REVIEW_DECISIONS)[number];
type MediaType = (typeof FILE_FORMATS)[number]["mediaType"];

export const INTAKE_FILE_ACCEPT = FILE_FORMATS.flatMap(({ extensions, mediaType }) => [...extensions, mediaType]).join(",");
export const INTAKE_FILE_LABELS = FILE_FORMATS.map(({ label }) => label).join(", ");

export type IntakeCitation =
  | { page: number; text: string; verification: "text_match" | "visual_review" }
  | { locator: string; text: string; verification: "exact_value" };

export interface IntakeField {
  key: string;
  value: string | number | null;
  citation: IntakeCitation | null;
}

interface IntakeReviewInput {
  reviewer: string;
  decision: ReviewDecision;
  note: string;
}

export interface IntakeReview extends IntakeReviewInput {
  review_id: string;
  reviewed_at: string;
}

export interface IntakeDocumentSummary {
  document_id: string;
  document_type: IntakeDocumentType;
  filename: string;
  media_type: MediaType;
  model_version: string;
  created_at: string;
  review: IntakeReview | null;
}

export interface IntakeDocument extends IntakeDocumentSummary {
  page_count: number;
  fields: IntakeField[];
  transactions: { fields: IntakeField[] }[];
}

interface PracticeDemoResponse {
  documents: [IntakeDocumentSummary, IntakeDocumentSummary];
}

/** Narrows a JSON object before its fields are checked. */
function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

/** Checks an array and all its items without widening the element type. */
function isListOf<T>(value: unknown, isItem: (item: unknown) => item is T): value is T[] {
  return Array.isArray(value) && value.every(isItem);
}

/** Checks the API's hexadecimal document or review ID format. */
function isDigest(value: unknown): value is string {
  return typeof value === "string" && /^[a-f\d]+$/i.test(value);
}

/** Checks one-based page counts and references for paged documents. */
function isPage(value: unknown): value is number {
  return typeof value === "number" && Number.isSafeInteger(value) && value >= 1;
}

/** Checks either an exact-value locator or a verified page reference. */
function isCitation(value: unknown): value is IntakeCitation {
  if (!isRecord(value) || typeof value.text !== "string") return false;
  if (value.verification === "exact_value") {
    return typeof value.locator === "string" && value.locator.length > 0 && value.page === undefined;
  }
  return isPage(value.page) && value.locator === undefined &&
    (value.verification === "text_match" || value.verification === "visual_review");
}

/** Checks the scalar value and optional citation attached to an extracted field. */
function isField(value: unknown): value is IntakeField {
  return isRecord(value) && typeof value.key === "string" &&
    (value.value === null || typeof value.value === "string" ||
      (typeof value.value === "number" && Number.isSafeInteger(value.value))) &&
    (value.citation === null || isCitation(value.citation));
}

/** Checks one bank transaction's extracted fields. */
function isTransaction(value: unknown): value is IntakeDocument["transactions"][number] {
  return isRecord(value) && isListOf(value.fields, isField);
}

/** Checks the shape of a persisted reviewer decision. */
function isReview(value: unknown): value is IntakeReview {
  return isRecord(value) && isDigest(value.review_id) &&
    REVIEW_DECISIONS.some((decision) => value.decision === decision) &&
    typeof value.reviewer === "string" && typeof value.note === "string" && typeof value.reviewed_at === "string";
}

/** Checks metadata shared by a queue row and an open document. */
function isSummary(value: unknown): value is Record<string, unknown> & IntakeDocumentSummary {
  return isRecord(value) && isDigest(value.document_id) && typeof value.filename === "string" &&
    DOCUMENT_TYPES.some((type) => value.document_type === type) &&
    FILE_FORMATS.some(({ mediaType }) => value.media_type === mediaType) && typeof value.model_version === "string" &&
    typeof value.created_at === "string" && (value.review === null || isReview(value.review));
}

/** Checks a document detail response before rendering. */
export function isIntakeDocument(value: unknown): value is IntakeDocument {
  if (!isSummary(value)) return false;
  const pageCountValid = isStructuredIntakeMedia(value.media_type)
    ? value.page_count === 0 && value.model_version === "deterministic"
    : isPage(value.page_count);
  return pageCountValid && isListOf(value.fields, isField) && isListOf(value.transactions, isTransaction);
}

/** Checks the list response and all of its summaries. */
function isQueue(value: unknown): value is { documents: IntakeDocumentSummary[] } {
  return isRecord(value) && isListOf(value.documents, isSummary);
}

/** Confirms the demo returned a stored invoice and a distinct bank statement. */
function isPracticeDemo(value: unknown): value is PracticeDemoResponse {
  if (!isQueue(value) || value.documents.length !== 2) return false;
  const [first, second] = value.documents;
  return first.document_id !== second.document_id && first.document_type !== second.document_type;
}

/** Uses the same-origin intake API only in a connected workbench build. */
export async function requestIntake<T>(options: TransportRequest, validate: (body: unknown) => body is T): Promise<T> {
  if (!CONNECTED_INTAKE) throw new Error("Connected document intake is unavailable in this workbench.");
  const { status, body } = await fetchTransport(options);
  if (status < 200 || status >= 300) {
    const detail = isRecord(body) && typeof body.detail === "string" ? body.detail : null;
    throw new ApiError(status, null, detail || `The intake API returned HTTP ${status}.`, body);
  }
  if (!validate(body)) {
    throw new ApiError(status, "malformed_response", "The intake API returned an unreadable response.", body);
  }
  return body;
}

/** Builds a trusted server path from a document identifier. */
function documentPath(id: string): string {
  return `${INTAKE_DOCUMENTS_PATH}/${encodeURIComponent(id)}`;
}

/** Loads the newest-first list of stored documents. */
export async function listIntakeDocuments(): Promise<IntakeDocumentSummary[]> {
  return (await requestIntake({ method: "GET", path: INTAKE_DOCUMENTS_PATH, timeoutMs: TIMEOUTS_MS.read }, isQueue)).documents;
}

/** Runs the synthetic Practice files through the same extraction and storage path as uploads. */
export function loadPracticeIntakeDemo(): Promise<PracticeDemoResponse> {
  return requestIntake({
    method: "POST",
    path: INTAKE_PRACTICE_DEMO_PATH,
    timeoutMs: TIMEOUTS_MS.intake * 2,
  }, isPracticeDemo);
}

/** Loads the extraction and latest saved review for a document. */
export function getIntakeDocument(id: string): Promise<IntakeDocument> {
  return requestIntake(
    { method: "GET", path: documentPath(id), timeoutMs: TIMEOUTS_MS.read },
    (body): body is IntakeDocument => isIntakeDocument(body) && body.document_id === id,
  );
}

/** Uses the required filename suffix to canonicalize blank and platform-specific browser MIME types. */
export function uploadMediaType(file: File): MediaType | null {
  const filename = file.name.toLowerCase();
  return FILE_FORMATS.find(({ extensions }) => extensions.some((extension) => filename.endsWith(extension)))?.mediaType ?? null;
}

/** Reports whether a filename maps to a supported document format. */
export function supportsConnectedIntake(file: File): boolean {
  return uploadMediaType(file) !== null;
}

/** Sends the original bytes for extraction. The API deduplicates repeated uploads. */
export function uploadIntakeDocument(documentType: IntakeDocumentType, file: File): Promise<IntakeDocument> {
  const mediaType = uploadMediaType(file);
  if (!mediaType) throw new Error(`Select a supported file. Accepted formats are ${INTAKE_FILE_LABELS}.`);
  if (file.size === 0) throw new Error("The selected file is empty.");
  if (file.size > MAX_INTAKE_BYTES) throw new Error("Connected extraction accepts files up to 8 MiB.");
  const query = new URLSearchParams({ document_type: documentType, filename: file.name });
  return requestIntake({
    method: "POST",
    path: `${INTAKE_DOCUMENTS_PATH}?${query}`,
    body: file.slice(0, file.size, mediaType),
    timeoutMs: TIMEOUTS_MS.intake,
  }, (body): body is IntakeDocument => isIntakeDocument(body) && body.document_type === documentType);
}

/** Appends a review only if the server still holds the review the auditor saw. */
export function saveIntakeReview(doc: IntakeDocument, review: IntakeReviewInput): Promise<IntakeDocument> {
  const expected = doc.review?.review_id ?? null;
  return requestIntake({
    method: "POST",
    path: `${documentPath(doc.document_id)}/reviews`,
    body: { ...review, expected_review_id: expected },
    timeoutMs: TIMEOUTS_MS.read,
  }, (body): body is IntakeDocument =>
    isIntakeDocument(body) && body.document_id === doc.document_id && body.review !== null &&
    body.review.review_id !== expected && body.review.decision === review.decision &&
    body.review.reviewer === review.reviewer && body.review.note === review.note,
  );
}

/** Checks whether the supported format has exact locators and an attachment source. */
export function isStructuredIntakeMedia(mediaType: MediaType): boolean {
  return FILE_FORMATS.some((format) => format.mediaType === mediaType && format.kind === "structured");
}

/** Gives a short format label for any supported original. */
export function intakeMediaLabel(mediaType: MediaType): string {
  return FILE_FORMATS.find((format) => format.mediaType === mediaType)?.label ?? mediaType;
}

/** Links to original bytes, with a page anchor only for PDF previews. */
export function intakeSourceUrl(doc: Pick<IntakeDocumentSummary, "document_id" | "media_type">, page?: number): string {
  const anchor = doc.media_type === "application/pdf" && page ? `#page=${page}` : "";
  return `${API_BASE}${documentPath(doc.document_id)}/source${anchor}`;
}
