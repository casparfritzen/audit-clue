/**
 * Wire types for the frozen FastAPI contract (`app/audit-clue/CONTRACT.md` section 4).
 * Every interface mirrors the contract exactly. Fields the contract deleted (numeric scores,
 * verdicts, bounding boxes, HTML previews, client confirm flags) are intentionally absent.
 */

/** Released datasets that ship with the backend. */
export type ReleaseDatasetKey = "practice" | "final";
/** An auditor's uploaded ledger and records, mined by the same scanner (`POST /api/cases`). */
export type CaseDatasetKey = `case-${string}`;
export type DatasetKey = ReleaseDatasetKey | CaseDatasetKey;

/** Recognizes an uploaded-case dataset id. */
export function isCaseDataset(dataset: DatasetKey): dataset is CaseDatasetKey {
  return /^case-[0-9a-f]{16}$/.test(dataset);
}

/* ---------- 4.1 GET /api/health ---------- */

export type EngineLocation = "local" | "cloud" | "unknown";

export interface HealthResponse {
  engine: { name: "clickhouse"; location: EngineLocation; scan_seconds: number | null };
  gemini: { model: string; reachable: boolean | null };
  cortea: { token_expires_at: string | null };
  /** `true` means the Final write path is locked (env-driven, read-only). */
  locks: { final_pbc: boolean; final_accuse: boolean };
  datasets: ReleaseDatasetKey[];
}

/* ---------- 4.2 GET /api/datasets/{ds}/overview ---------- */

export interface Usage {
  metered_units: number;
  [k: string]: unknown;
}

export interface OverviewResponse {
  dataset: DatasetKey;
  ledger_rows: number;
  unique_entries: number;
  usage: Usage | null;
  usage_fetched_at: string | null;
  claims: Claim[] | null;
  claims_fetched_at: string | null;
}

/* ---------- 4.3 GET /api/datasets/{ds}/leads ---------- */

export interface Person {
  person_id: string | null;
  employee_id: string;
  name: string;
  title: string | null;
  department: string | null;
}

export type LedgerRole = "preparer" | "approver";
export type LedgerActor = Person & { ledger_role: LedgerRole };

export type EntityKind = "supplier" | "customer" | "employee" | "none";
export type LeadState = "no_docs" | "docs_held" | "actor_named" | "accused" | "lookalike";

export interface LeadSummary {
  lead_id: string;
  title: string;
  typologies: string[];
  entity: { id: string | null; name: string | null; kind: EntityKind };
  ledger_actors: LedgerActor[];
  entry_count: number;
  exposure_amount: number;
  held_entry_count: number;
  state: LeadState;
  named_actor: Person | null;
  cleared_reason: string | null;
}

export interface LeadsResponse {
  leads: LeadSummary[];
  lookalikes: LeadSummary[];
}

/* ---------- 4.4 GET /api/datasets/{ds}/leads/{lead_id} ---------- */

export interface LeadSignal {
  code: string;
  summary: string;
  record_paths: string[];
}

export type PullState = "not_pulled" | "held" | "no_evidence" | "unavailable";

export interface LeadEntry {
  entry_number: string;
  posting_date: string;
  source: string;
  document_number: string;
  memo: string;
  amount: number;
  preparer: string;
  approver: string;
  diagnostic: boolean;
  pull: PullState;
  document_ids: string[];
}

export interface DocMeta {
  document_id: string;
  entry_number: string;
  filename: string;
  content_type: string;
  sha256: string;
}

export type LeadDetail = LeadSummary & {
  signals: LeadSignal[];
  entries: LeadEntry[];
  documents: DocMeta[];
  reading: Reading | null;
  claims: Claim[];
};

/* ---------- 4.5 GET /api/datasets/{ds}/entries/{entry_number} ---------- */

export interface EntryLookupResponse {
  entry_number: string;
  columns: string[];
  rows: Record<string, unknown>[];
}

/* ---------- 4.6 POST /api/datasets/{ds}/pbc/request ---------- */

export interface PbcRequestBody {
  lead_id: string;
  transaction_id: string;
}

export type PbcOutcome = "fetched" | "cached" | "no_evidence" | "unavailable";

export interface PbcUnavailable {
  reference: string;
  status: "partial" | "unavailable" | "poor_quality" | "download_failed";
  reason: string;
}

export interface PbcRequestResponse {
  transaction_id: string;
  outcome: PbcOutcome;
  units_charged: number;
  documents: DocMeta[];
  unavailable: PbcUnavailable[];
  usage: Usage | null;
  usage_fetched_at: string | null;
  lead: LeadDetail;
}

/* ---------- 4.7 GET /api/datasets/{ds}/pbc/documents/{doc_id} ---------- */

export type TextBlock = { type: "p"; text: string } | { type: "row"; cells: string[] };

export interface TableDocView {
  kind: "table";
  meta: [string, string][];
  columns: string[];
  rows: string[][];
  truncated: boolean;
}

export interface TextDocView {
  kind: "text";
  blocks: TextBlock[];
}

export interface ImageDocView {
  kind: "image";
  pages: string[];
  text: string | null;
}

export type DocView = TableDocView | TextDocView | ImageDocView;

export type DocViewResponse = DocMeta & { view: DocView };

/* ---------- 4.8 POST /api/datasets/{ds}/leads/{lead_id}/reading ---------- */

export type QuoteSupports = "actor" | "scheme" | "innocent";
export type QuoteVerified = "text_match" | "model_read_image" | "not_found";

export interface ReadingQuote {
  document_id: string;
  text: string;
  supports: QuoteSupports;
  verified: QuoteVerified;
}

export type CheckCode =
  | "ACTOR_IN_DIRECTORY"
  | "ACTOR_IN_DOCUMENTS"
  | "ACTOR_NOT_ONLY_LEDGER"
  | "DISCLOSURE"
  | "POLICY_OR_DELEGATION"
  | "ENABLING_RIGHT"
  | "REVERSED_IN_LEDGER"
  | "DOCS_HELD"
  | "ALREADY_CLAIMED";

export type CheckStatus = "pass" | "fail" | "warn" | "unknown";

export interface ReadingCheck {
  code: CheckCode;
  status: CheckStatus;
  detail: string;
  source: string | null;
}

export interface Reading {
  model: string;
  prompt_version: string;
  read_at: string;
  cached: boolean;
  named_actor: Person | null;
  quotes: ReadingQuote[];
  checks: ReadingCheck[];
  draft_reasoning: string;
}

export interface ReadingRequestBody {
  force?: boolean;
}

/* ---------- 4.9 accuse/start-2fa, accuse/confirm, accusations ---------- */

export interface AccusationDraft {
  name: string;
  employee_id: string;
  transaction_ids: string[];
  document_ids: string[];
  reasoning: string;
}

export type ClaimStatus = "correct" | "wrong" | "recorded" | "withdrawn";

export interface Claim {
  accusation_id: string;
  name: string;
  employee_id: string;
  transaction_ids: string[];
  document_ids: string[];
  status: ClaimStatus;
  submitted_at: string | null;
  entries_matched: number | null;
  entries_cited: number | null;
}

export interface Start2faRequest {
  operator_passphrase: string;
  drafts: AccusationDraft[];
}

export type TwoFactorChannel = "sms" | "sandbox";

export interface Start2faResponse {
  request_id: string;
  channel: TwoFactorChannel;
  destination_hint: string;
  expires_at: string;
  drafts: AccusationDraft[];
}

export interface DraftFieldError {
  index: number;
  field: string;
  message: string;
}

export interface ConfirmRequest {
  request_id: string;
  code: string;
}

export type ReceiptOutcome =
  | "correct"
  | "wrong"
  | "recorded"
  | "rejected"
  | "delivery_unknown"
  | "not_sent";

export interface Receipt {
  index: number;
  name: string;
  employee_id: string;
  outcome: ReceiptOutcome;
  accusation_id: string | null;
  entries_matched: number | null;
  entries_cited: number | null;
  message: string;
}

export interface ConfirmResponse {
  verified: boolean;
  receipts: Receipt[];
}

export interface AccusationsResponse {
  claims: Claim[];
  fetched_at: string;
}
