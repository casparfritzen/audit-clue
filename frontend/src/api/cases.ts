/**
 * Uploaded-case API: create a case, upload its ledger and records, then mine schemes with the
 * server scanner. The mined case is then read through the normal dataset routes with its
 * `case-…` id. PBC pulls, readings and accusations stay unavailable for uploaded cases.
 */
import { CASES_PATH, TIMEOUTS_MS } from "../config";
import { isCaseDataset, type CaseDatasetKey } from "../types/contract";
import { ApiError, fetchTransport } from "./client";

export interface CaseScan {
  case_id: CaseDatasetKey;
  ledger_rows: number;
  unique_entries: number;
  schemes: number;
  seconds: number;
}

/** Reads the contract error message, falling back to the HTTP status. */
function errorFrom(status: number, body: unknown): ApiError {
  const record = typeof body === "object" && body !== null ? body as Record<string, unknown> : {};
  const message = typeof record.message === "string" ? record.message
    : typeof record.detail === "string" ? record.detail : `The case API returned HTTP ${status}.`;
  return new ApiError(status, typeof record.error === "string" ? record.error : null, message, body);
}

/** Sends one request and returns the JSON body of a 2xx answer. */
async function send(method: "POST", path: string, timeoutMs: number, body?: Blob): Promise<Record<string, unknown>> {
  const response = await fetchTransport({ method, path, body, timeoutMs });
  if (response.status < 200 || response.status >= 300) throw errorFrom(response.status, response.body);
  if (typeof response.body !== "object" || response.body === null) {
    throw new ApiError(response.status, "malformed_response", "The case API returned an unreadable response.", response.body);
  }
  return response.body as Record<string, unknown>;
}

/** Creates an empty case on the server. */
export async function createCase(): Promise<CaseDatasetKey> {
  const body = await send("POST", CASES_PATH, TIMEOUTS_MS.read);
  const id = typeof body.case_id === "string" ? body.case_id : "";
  if (!isCaseDataset(id as CaseDatasetKey)) throw new ApiError(201, "malformed_response", "The server returned an invalid case id.", body);
  return id as CaseDatasetKey;
}

/** Uploads one file as raw bytes to `ledger.csv.gz`, `ledger.csv` or `records/<path>`. */
export async function uploadCaseFile(caseId: CaseDatasetKey, path: string, file: File): Promise<void> {
  const query = new URLSearchParams({ path });
  const bytes = new Blob([file], { type: "application/octet-stream" });
  await send("POST", `${CASES_PATH}/${caseId}/files?${query}`, TIMEOUTS_MS.caseUpload, bytes);
}

/** Runs the zero-PBC scanner on the uploaded case. */
export async function scanCase(caseId: CaseDatasetKey): Promise<CaseScan> {
  const body = await send("POST", `${CASES_PATH}/${caseId}/scan`, TIMEOUTS_MS.caseScan);
  const numbers = ["ledger_rows", "unique_entries", "schemes", "seconds"] as const;
  if (body.case_id !== caseId || numbers.some((key) => typeof body[key] !== "number")) {
    throw new ApiError(200, "malformed_response", "The scan returned an unreadable summary.", body);
  }
  return body as unknown as CaseScan;
}
