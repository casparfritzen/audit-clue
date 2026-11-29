/** Reads the immutable, authenticated Final release catalog and its safe source views. */
import { API_BASE, TIMEOUTS_MS } from "../config";
import type { DocViewResponse } from "../types/contract";

export interface ReleasedRecord {
  id: string;
  path: string;
  title: string;
  bytes: number;
  sha256: string;
  format: "csv" | "html" | "pdf" | "csv.gz";
}

const RELEASE_URL = `${API_BASE}/api/datasets/final/released`;

/** Uses the Workbench session for same-origin access to one release resource. */
async function readRelease<T>(url: string, error: string): Promise<T> {
  const response = await fetch(url, { signal: AbortSignal.timeout(TIMEOUTS_MS.read) });
  if (!response.ok) throw new Error(error);
  return response.json() as Promise<T>;
}

/** Returns the released ledger and indexed record files in their release order. */
export async function listReleasedRecords(): Promise<ReleasedRecord[]> {
  const payload = await readRelease<{ files: ReleasedRecord[] }>(RELEASE_URL, "Couldn't load the released Final files.");
  if (!Array.isArray(payload.files)) throw new Error("The released Final files index is unavailable.");
  return payload.files;
}

/** Returns the table, inert text, or raster pages for one released file. */
export function getReleasedRecord(id: string): Promise<DocViewResponse> {
  return readRelease(`${RELEASE_URL}/${encodeURIComponent(id)}`, "Couldn't load the released file's source.");
}

/** Downloads an original release file through the authenticated Workbench. */
export function releasedRecordDownload(id: string): string {
  return `${RELEASE_URL}/${encodeURIComponent(id)}/download`;
}
