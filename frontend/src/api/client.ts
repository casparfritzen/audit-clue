/**
 * Audit Clue API client for the frozen FastAPI contract (CONTRACT.md section 4).
 *
 * Rules this file enforces:
 * - It never invents documents, unit counts or accusation receipts. A timeout on a metered or
 *   write call raises `DeliveryUnknownError` so the UI asks the operator to reconcile.
 * - It calls only contract routes. The routes the contract deleted (entity graph, SQL copilot,
 *   browser demo toggle) do not exist here.
 * - The dev mock adapter loads only inside `vite dev` with `VITE_MOCK=1`. The guarded dynamic
 *   import is dead code in `vite build`, so no fixture reaches `dist/`.
 */
import { API_BASE, MOCK_ENABLED, HOSTED_WORKBENCH, TIMEOUTS_MS } from "../config";
import type {
  AccusationsResponse,
  ConfirmRequest,
  ConfirmResponse,
  DatasetKey,
  DocViewResponse,
  DraftFieldError,
  EntryLookupResponse,
  HealthResponse,
  LeadDetail,
  LeadsResponse,
  OverviewResponse,
  PbcRequestBody,
  PbcRequestResponse,
  Reading,
  Start2faRequest,
  Start2faResponse,
} from "../types/contract";
import type { Transport, TransportRequest } from "./transport";

/** Server answered with a non-2xx status. `code` is the contract error code when present. */
export class ApiError extends Error {
  readonly status: number;
  readonly code: string | null;
  readonly body: unknown;

  constructor(status: number, code: string | null, message: string, body: unknown) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
    this.body = body;
  }
}

/** The request did not complete: client timeout or network failure. */
export class TransportError extends Error {
  readonly kind: "timeout" | "network";

  constructor(kind: "timeout" | "network", message: string) {
    super(message);
    this.name = "TransportError";
    this.kind = kind;
  }
}

/**
 * A metered or write request may have reached Cortea, but no answer came back.
 * The UI must show an explicit unknown state and must not retry silently.
 */
export class DeliveryUnknownError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "DeliveryUnknownError";
  }
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function asArray<T>(value: unknown): T[] {
  return Array.isArray(value) ? (value as T[]) : [];
}

/** Real transport: `fetch` with an abort timeout. Bodies are parsed as JSON when possible. */
const fetchTransport: Transport = async ({ method, path, body, timeoutMs }) => {
  if (HOSTED_WORKBENCH && method !== "GET" && !path.endsWith("/reading")) {
    return { status: 405, body: { error: "Paid pulls and accusation submissions are locked" } };
  }
  const controller = new AbortController();
  let timedOut = false;
  const timer = window.setTimeout(() => {
    timedOut = true;
    controller.abort();
  }, timeoutMs);

  try {
    const response = await fetch(`${API_BASE}${path}`, {
      method,
      signal: controller.signal,
      headers: body !== undefined ? { "Content-Type": "application/json" } : undefined,
      body: body !== undefined ? JSON.stringify(body) : undefined,
    });
    const text = await response.text();
    let parsed: unknown = null;
    if (text.length > 0) {
      try {
        parsed = JSON.parse(text);
      } catch {
        parsed = null;
      }
    }
    return { status: response.status, body: parsed };
  } catch (err) {
    if (timedOut) {
      throw new TransportError("timeout", `No answer within ${Math.round(timeoutMs / 1000)} s`);
    }
    const reason = err instanceof Error ? err.message : "network failure";
    throw new TransportError("network", `Backend unreachable (${reason})`);
  } finally {
    window.clearTimeout(timer);
  }
};

let transportPromise: Promise<Transport> | null = null;

/** Picks the transport once and excludes the mock adapter from production builds. */
async function loadTransport(): Promise<Transport> {
  if (import.meta.env.DEV && import.meta.env.VITE_MOCK === "1") {
    const mod = await import("./mockAdapter");
    return mod.mockTransport;
  }
  return fetchTransport;
}

function getTransport(): Promise<Transport> {
  if (transportPromise === null) transportPromise = loadTransport();
  return transportPromise;
}

function extractErrorCode(body: unknown): string | null {
  if (!isRecord(body)) return null;
  if (typeof body.error === "string") return body.error;
  const detail = body.detail;
  if (typeof detail === "string") return detail;
  if (isRecord(detail) && typeof detail.error === "string") return detail.error;
  return null;
}

function extractErrorMessage(body: unknown, status: number): string {
  const code = extractErrorCode(body);
  if (isRecord(body)) {
    if (typeof body.message === "string") return body.message;
    const detail = body.detail;
    if (isRecord(detail) && typeof detail.message === "string") return detail.message;
  }
  return code !== null ? `HTTP ${status} · ${code}` : `HTTP ${status}`;
}

/**
 * Reads per-draft validation errors from a 422 body.
 * Accepts the contract shape `{ errors: [{ index, field, message }] }` and the FastAPI default
 * shape `{ detail: [{ loc: ["body", "drafts", 0, "reasoning"], msg }] }`.
 */
export function extractFieldErrors(body: unknown): DraftFieldError[] {
  if (!isRecord(body)) return [];
  const direct = Array.isArray(body.errors)
    ? body.errors
    : isRecord(body.detail) && Array.isArray(body.detail.errors)
      ? body.detail.errors
      : null;
  if (direct !== null) {
    return direct.filter(isRecord).map((item) => ({
      index: typeof item.index === "number" ? item.index : -1,
      field: typeof item.field === "string" ? item.field : "draft",
      message: typeof item.message === "string" ? item.message : "Invalid value",
    }));
  }
  if (Array.isArray(body.detail)) {
    return body.detail.filter(isRecord).map((item) => {
      const loc = Array.isArray(item.loc) ? item.loc : [];
      const index = loc.find((part): part is number => typeof part === "number");
      const field = [...loc].reverse().find((part): part is string => typeof part === "string");
      return {
        index: index ?? -1,
        field: field ?? "draft",
        message: typeof item.msg === "string" ? item.msg : "Invalid value",
      };
    });
  }
  return [];
}

async function request<T>(req: TransportRequest): Promise<T> {
  const transport = await getTransport();
  const response = await transport(req);
  if (response.status < 200 || response.status >= 300) {
    throw new ApiError(
      response.status,
      extractErrorCode(response.body),
      extractErrorMessage(response.body, response.status),
      response.body
    );
  }
  if (!isRecord(response.body)) {
    throw new ApiError(response.status, "malformed_response", "Malformed response body", response.body);
  }
  return response.body as T;
}

function datasetPath(dataset: DatasetKey, suffix: string): string {
  return `/api/datasets/${encodeURIComponent(dataset)}${suffix}`;
}

/** Fills arrays the UI iterates so a missing field never crashes rendering. */
function normalizeLeadDetail(lead: LeadDetail): LeadDetail {
  return {
    ...lead,
    typologies: asArray<string>(lead.typologies),
    ledger_actors: asArray<LeadDetail["ledger_actors"][number]>(lead.ledger_actors),
    signals: asArray<LeadDetail["signals"][number]>(lead.signals).map((signal) => ({
      ...signal,
      record_paths: asArray<string>(signal.record_paths),
    })),
    entries: asArray<LeadDetail["entries"][number]>(lead.entries).map((entry) => ({
      ...entry,
      document_ids: asArray<string>(entry.document_ids),
    })),
    documents: asArray<LeadDetail["documents"][number]>(lead.documents),
    reading: lead.reading ? normalizeReading(lead.reading) : null,
    claims: asArray<LeadDetail["claims"][number]>(lead.claims),
  };
}

function normalizeReading(reading: Reading): Reading {
  return {
    ...reading,
    quotes: asArray<Reading["quotes"][number]>(reading.quotes),
    checks: asArray<Reading["checks"][number]>(reading.checks),
    draft_reasoning: typeof reading.draft_reasoning === "string" ? reading.draft_reasoning : "",
  };
}

/** `GET /api/health` — engine, Gemini, Cortea token and read-only lock status. */
export function getHealth(): Promise<HealthResponse> {
  return request<HealthResponse>({ method: "GET", path: "/api/health", timeoutMs: TIMEOUTS_MS.health });
}

/** `GET /overview` — authoritative Cortea meter and standing claims (`null` when unreachable). */
export function getOverview(dataset: DatasetKey): Promise<OverviewResponse> {
  return request<OverviewResponse>({
    method: "GET",
    path: datasetPath(dataset, "/overview"),
    timeoutMs: TIMEOUTS_MS.read,
  });
}

/** `GET /leads` — server-ordered schemes plus cleared look-alikes. Order is preserved. */
export async function getLeads(dataset: DatasetKey): Promise<LeadsResponse> {
  const payload = await request<LeadsResponse>({
    method: "GET",
    path: datasetPath(dataset, "/leads"),
    timeoutMs: TIMEOUTS_MS.read,
  });
  return {
    leads: asArray<LeadsResponse["leads"][number]>(payload.leads),
    lookalikes: asArray<LeadsResponse["lookalikes"][number]>(payload.lookalikes),
  };
}

/** `GET /leads/{lead_id}` — full investigation bundle for one scheme. */
export async function getLeadDetail(dataset: DatasetKey, leadId: string): Promise<LeadDetail> {
  const payload = await request<LeadDetail>({
    method: "GET",
    path: datasetPath(dataset, `/leads/${encodeURIComponent(leadId)}`),
    timeoutMs: TIMEOUTS_MS.read,
  });
  return normalizeLeadDetail(payload);
}

/** `GET /entries/{entry_number}` — all journal lines of one Entry number from ClickHouse. */
export async function getEntry(dataset: DatasetKey, entryNumber: string): Promise<EntryLookupResponse> {
  const payload = await request<EntryLookupResponse>({
    method: "GET",
    path: datasetPath(dataset, `/entries/${encodeURIComponent(entryNumber)}`),
    timeoutMs: TIMEOUTS_MS.read,
  });
  return {
    entry_number: payload.entry_number,
    columns: asArray<string>(payload.columns),
    rows: asArray<Record<string, unknown>>(payload.rows),
  };
}

/**
 * `POST /pbc/request` — pulls or replays PBC documents for exactly one Entry number.
 * A timeout, network failure or `504 delivery_unknown` raises `DeliveryUnknownError`.
 */
export async function requestPbc(dataset: DatasetKey, body: PbcRequestBody): Promise<PbcRequestResponse> {
  try {
    const payload = await request<PbcRequestResponse>({
      method: "POST",
      path: datasetPath(dataset, "/pbc/request"),
      body,
      timeoutMs: TIMEOUTS_MS.pbcRequest,
    });
    return {
      ...payload,
      documents: asArray<PbcRequestResponse["documents"][number]>(payload.documents),
      unavailable: asArray<PbcRequestResponse["unavailable"][number]>(payload.unavailable),
      lead: normalizeLeadDetail(payload.lead),
    };
  } catch (err) {
    if (err instanceof TransportError || (err instanceof ApiError && err.status === 504)) {
      throw new DeliveryUnknownError(
        `The PBC request for ${body.transaction_id} got no answer. Cortea may have charged 1 unit.`
      );
    }
    throw err;
  }
}

/** `GET /pbc/documents/{doc_id}` — cache-only safe view (table, text blocks or raster pages). */
export function getDocumentView(dataset: DatasetKey, documentId: string): Promise<DocViewResponse> {
  return request<DocViewResponse>({
    method: "GET",
    path: datasetPath(dataset, `/pbc/documents/${encodeURIComponent(documentId)}`),
    timeoutMs: TIMEOUTS_MS.read,
  });
}

/**
 * `POST /leads/{lead_id}/reading` — Gemini reading plus the nine deterministic checks.
 * Costs 0 PBC units. The server answers `503` when Gemini is unavailable.
 */
export async function postReading(dataset: DatasetKey, leadId: string, force: boolean): Promise<Reading> {
  const payload = await request<Reading>({
    method: "POST",
    path: datasetPath(dataset, `/leads/${encodeURIComponent(leadId)}/reading`),
    body: force ? { force: true } : {},
    timeoutMs: TIMEOUTS_MS.reading,
  });
  return normalizeReading(payload);
}

/** `POST /accuse/start-2fa` — validates and freezes 1..10 drafts, then sends one Vonage OTP. */
export function start2fa(dataset: DatasetKey, body: Start2faRequest): Promise<Start2faResponse> {
  return request<Start2faResponse>({
    method: "POST",
    path: datasetPath(dataset, "/accuse/start-2fa"),
    body,
    timeoutMs: TIMEOUTS_MS.start2fa,
  });
}

/**
 * `POST /accuse/confirm` — verifies the OTP and submits the frozen batch.
 * A timeout, network failure or `504` raises `DeliveryUnknownError`; no receipt is invented.
 */
export async function confirmAccuse(dataset: DatasetKey, body: ConfirmRequest): Promise<ConfirmResponse> {
  try {
    const payload = await request<ConfirmResponse>({
      method: "POST",
      path: datasetPath(dataset, "/accuse/confirm"),
      body,
      timeoutMs: TIMEOUTS_MS.confirm,
    });
    return { verified: payload.verified === true, receipts: asArray<ConfirmResponse["receipts"][number]>(payload.receipts) };
  } catch (err) {
    if (err instanceof TransportError || (err instanceof ApiError && err.status === 504)) {
      throw new DeliveryUnknownError(
        "The submission got no answer. Cortea may have recorded some or all accusations."
      );
    }
    throw err;
  }
}

/** `GET /accusations` — live standing claims from Cortea. */
export async function getAccusations(dataset: DatasetKey): Promise<AccusationsResponse> {
  const payload = await request<AccusationsResponse>({
    method: "GET",
    path: datasetPath(dataset, "/accusations"),
    timeoutMs: TIMEOUTS_MS.read,
  });
  return { claims: asArray<AccusationsResponse["claims"][number]>(payload.claims), fetched_at: payload.fetched_at };
}

/**
 * Turns a contract page reference into an `<img>` source.
 * Only server paths under `/api/` are accepted. Inline image data is accepted in dev mock mode
 * alone. Anything else returns `null` and the viewer shows an explicit unavailable state.
 */
export function resolveImageSrc(page: string): string | null {
  if (page.startsWith("/api/")) return `${API_BASE}${page}`;
  if (API_BASE.length > 0 && page.startsWith(`${API_BASE}/api/`)) return page;
  if (MOCK_ENABLED && page.startsWith("data:image/")) return page;
  return null;
}

/** Short operator-facing text for any error thrown by this client. */
export function describeError(err: unknown): string {
  if (err instanceof ApiError || err instanceof TransportError || err instanceof DeliveryUnknownError) {
    return err.message;
  }
  return err instanceof Error ? err.message : "Unexpected error";
}
