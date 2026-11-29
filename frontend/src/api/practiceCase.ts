/** Practice evidence case API, with checked IDs and lifecycle snapshots at the HTTP boundary. */
import { PRACTICE_CASE_MODEL, PRACTICE_CASES_PATH, TIMEOUTS_MS } from "../config";
import { requestIntake, type IntakeDocumentType } from "./intake";
import type { TransportRequest } from "./transport";

export type PracticeCaseId = string & { readonly __brand: "PracticeCaseId" };
export type PracticeMatchId = string & { readonly __brand: "PracticeMatchId" };

type PracticeEvidence = {
  label: "Reference" | "Posting date" | "Amount";
  page: number;
  text: string;
};

export type PracticeMatch = {
  match_id: PracticeMatchId;
  document_id: string;
  filename: string;
  document_type: IntakeDocumentType;
  entry_number: string;
  line_id: string;
  reference: string;
  posted_on: string;
  amount_minor: number;
  currency: "USD";
  evidence: PracticeEvidence[];
};

type Confirmation = { auditor: string; confirmed_at: string };
type Signoff = { auditor: string; note: string; signed_at: string };
type ReadingCitation = { match_id: PracticeMatchId; text: string };
type Conclusion = "reconciled" | "needs_review";

export type PracticeReading<C extends Conclusion = Conclusion> = {
  model_version: typeof PRACTICE_CASE_MODEL;
  conclusion: C;
  summary: string;
  citations: ReadingCitation[];
};

type CaseMatches = [PracticeMatch, PracticeMatch];

export type PracticeSnapshot = {
  case_id: PracticeCaseId;
  dataset: "practice";
  revision: number;
  matches: CaseMatches;
} & (
  | { status: "proposed"; confirmation: null; reading: null; signoff: null }
  | { status: "confirmed"; confirmation: Confirmation; reading: null; signoff: null }
  | { status: "read"; confirmation: Confirmation; reading: PracticeReading; signoff: null }
  | { status: "signed"; confirmation: Confirmation; reading: PracticeReading<"reconciled">; signoff: Signoff }
);

export type PracticeCaseOperation =
  | { kind: "load" }
  | { kind: "create" }
  | { kind: "confirm"; body: { revision: number; auditor: string; match_ids: [PracticeMatchId, PracticeMatchId] } }
  | { kind: "read"; body: { revision: number } }
  | { kind: "signoff"; body: { revision: number; auditor: string; note: string } };

/** Narrows an untrusted value to a JSON object. */
function isObject(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

/** Checks a required display string. */
function hasText(value: unknown): value is string {
  return typeof value === "string" && value.trim().length > 0;
}

/** Checks the case identifier allowed in both URLs and API snapshots. */
export function isPracticeCaseId(value: unknown): value is PracticeCaseId {
  return typeof value === "string" && /^[0-9a-f]{32}$/.test(value);
}

/** Builds a fresh route-safe identifier from 128 random bits. */
export function createPracticeCaseId(): PracticeCaseId {
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  const id = Array.from(bytes, (byte) => byte.toString(16).padStart(2, "0")).join("");
  if (!isPracticeCaseId(id)) throw new Error("Couldn’t generate a Practice case ID.");
  return id;
}

/** Checks the digest wire format used for matches. */
function isMatchId(value: unknown): value is PracticeMatchId {
  return typeof value === "string" && /^[0-9a-f]{64}$/.test(value);
}

/** Checks a safe integer suitable for amounts and PDF page anchors. */
function isPositiveInteger(value: unknown): value is number {
  return typeof value === "number" && Number.isSafeInteger(value) && value > 0;
}

/** Checks a named, one-based PDF citation. */
function isEvidence(value: unknown): value is PracticeEvidence {
  return isObject(value) &&
    (value.label === "Reference" || value.label === "Posting date" || value.label === "Amount") &&
    isPositiveInteger(value.page) && hasText(value.text);
}

/** Checks matching wire data before showing it as ledger or PDF evidence. */
function isMatch(value: unknown): value is PracticeMatch {
  return isObject(value) && isMatchId(value.match_id) &&
    typeof value.document_id === "string" && /^[0-9a-f]{64}$/.test(value.document_id) &&
    hasText(value.filename) && (value.document_type === "invoice" || value.document_type === "bank_statement") &&
    hasText(value.entry_number) && hasText(value.line_id) && hasText(value.reference) &&
    typeof value.posted_on === "string" && /^[0-9]{4}-[0-9]{2}-[0-9]{2}$/.test(value.posted_on) &&
    isPositiveInteger(value.amount_minor) && value.currency === "USD" &&
    Array.isArray(value.evidence) && value.evidence.length === 3 && value.evidence.every(isEvidence) &&
    new Set(value.evidence.map((item) => item.label)).size === 3;
}

/** Checks that the snapshot contains distinct invoice and statement matches. */
function isMatchPair(value: unknown): value is CaseMatches {
  if (!Array.isArray(value) || value.length !== 2) return false;
  const [first, second]: unknown[] = value;
  return isMatch(first) && isMatch(second) && first.match_id !== second.match_id &&
    first.document_id !== second.document_id && first.document_type !== second.document_type;
}

/** Checks a timestamp before rendering its saved event. */
function isTimestamp(value: unknown): value is string {
  return typeof value === "string" && Number.isFinite(Date.parse(value));
}

/** Checks the auditor identity and time recorded with a confirmation. */
function isConfirmation(value: unknown): value is Confirmation {
  return isObject(value) && hasText(value.auditor) && isTimestamp(value.confirmed_at);
}

/** Checks the actor, note and time on a saved internal receipt. */
function isSignoff(value: unknown): value is Signoff {
  return isObject(value) && hasText(value.auditor) && hasText(value.note) && isTimestamp(value.signed_at);
}

/** Checks a reading citation's reference to a confirmed match. */
function isReadingCitation(value: unknown): value is ReadingCitation {
  return isObject(value) && isMatchId(value.match_id) && hasText(value.text);
}

/** Checks that the reported reading cites saved excerpts from both PDFs. */
function isReading(value: unknown, matches: CaseMatches): value is PracticeReading {
  if (!isObject(value) || value.model_version !== PRACTICE_CASE_MODEL || !hasText(value.summary) ||
    (value.conclusion !== "reconciled" && value.conclusion !== "needs_review")) return false;
  const citations: unknown = value.citations;
  if (!Array.isArray(citations) || !citations.every(isReadingCitation)) return false;
  return citations.every((citation) => matches.some((match) => match.match_id === citation.match_id &&
    match.evidence.some((evidence) => evidence.text === citation.text))) &&
    matches.every((match) => citations.some((citation) => citation.match_id === match.match_id));
}

/** Checks exactly the event shape allowed by the saved case status. */
function isSnapshot(value: unknown, id: PracticeCaseId): value is PracticeSnapshot {
  if (!isObject(value) || value.case_id !== id || value.dataset !== "practice" ||
    typeof value.revision !== "number" || !Number.isSafeInteger(value.revision) ||
    value.revision < 1 || !isMatchPair(value.matches)) return false;
  switch (value.status) {
    case "proposed":
      return value.confirmation === null && value.reading === null && value.signoff === null;
    case "confirmed":
      return isConfirmation(value.confirmation) && value.reading === null && value.signoff === null;
    case "read":
      return isConfirmation(value.confirmation) && isReading(value.reading, value.matches) && value.signoff === null;
    case "signed":
      return isConfirmation(value.confirmation) && isReading(value.reading, value.matches) &&
        value.reading.conclusion === "reconciled" && isSignoff(value.signoff);
    default:
      return false;
  }
}

/** Loads a case or sends one exact revision-bound command through the authenticated intake API. */
export function executePracticeCase(id: PracticeCaseId, operation: PracticeCaseOperation): Promise<PracticeSnapshot> {
  const path = `${PRACTICE_CASES_PATH}/${id}`;
  let request: TransportRequest;
  switch (operation.kind) {
    case "load":
      request = { method: "GET", path, timeoutMs: TIMEOUTS_MS.read };
      break;
    case "create":
      request = { method: "POST", path, timeoutMs: TIMEOUTS_MS.reading * 2 };
      break;
    case "confirm":
    case "read":
    case "signoff":
      request = {
        method: "POST",
        path: `${path}/${operation.kind}`,
        timeoutMs: operation.kind === "read" ? TIMEOUTS_MS.reading : TIMEOUTS_MS.read,
        body: operation.body,
      };
      break;
  }
  return requestIntake(request, (body): body is PracticeSnapshot => isSnapshot(body, id));
}
