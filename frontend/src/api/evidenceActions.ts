/**
 * Evidence library actions on stored files: held PBC documents and released Final records.
 *
 * Routes (additive to CONTRACT.md section 4, served by `backend/evidence_actions.py`, 0 PBC units):
 * - `GET  /api/datasets/{ds}/evidence/history` lists recorded re-extractions and new versions.
 * - `POST /api/datasets/{ds}/evidence/{held|released}/{id}/re-extract` parses the stored original again.
 * - `POST /api/datasets/{ds}/evidence/{held|released}/{id}/versions` extracts a replacement with Hydrogen intake.
 * - `GET  /api/datasets/{ds}/evidence/held/{id}/download` and `.../evidence/versions/{id}/source` download bytes.
 * Every answer is validated before use; a timeout never turns into a reported success.
 */
import { API_BASE, TIMEOUTS_MS } from "../config";
import type { DatasetKey } from "../types/contract";
import { ApiError, request, TransportError } from "./client";
import {
  INTAKE_FILE_LABELS,
  isIntakeDocument,
  MAX_INTAKE_BYTES,
  uploadMediaType,
  type IntakeDocument,
  type IntakeDocumentType,
} from "./intake";

export type EvidenceSubjectKind = "held" | "released";

export interface EvidenceSubject {
  kind: EvidenceSubjectKind;
  id: string;
}

export interface EvidenceEvent {
  event_id: string;
  subject: EvidenceSubject;
  action: "re_extracted" | "new_version";
  at: string;
  parser: string;
  model: string | null;
  fields: { label: string; value: string }[];
  source_sha256: string | null;
  version: IntakeDocument | null;
}

/** What a download delivered: the stored original or, for a held document without bytes, its extracted text. */
export type DownloadRepresentation = "original" | "extracted-text";

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

/** Checks one event row from the history, re-extract or new-version answer. */
function isEvent(value: unknown): value is EvidenceEvent {
  if (!isRecord(value) || !isRecord(value.subject)) return false;
  const { subject, action, fields, version } = value;
  return typeof value.event_id === "string" && /^[a-f\d]{64}$/.test(value.event_id) &&
    (subject.kind === "held" || subject.kind === "released") && typeof subject.id === "string" &&
    (action === "re_extracted" || action === "new_version") &&
    typeof value.at === "string" && Number.isFinite(Date.parse(value.at)) &&
    typeof value.parser === "string" && (value.model === null || typeof value.model === "string") &&
    Array.isArray(fields) && fields.every((field) => isRecord(field) && typeof field.label === "string" && typeof field.value === "string") &&
    (value.source_sha256 === null || typeof value.source_sha256 === "string") &&
    (action === "new_version" ? isIntakeDocument(version) : version === null);
}

function subjectPath(dataset: DatasetKey, subject: EvidenceSubject, action: "re-extract" | "versions"): string {
  return `/api/datasets/${encodeURIComponent(dataset)}/evidence/${subject.kind}/${encodeURIComponent(subject.id)}/${action}`;
}

/** Reads the `event` member of an action answer, or raises a malformed-response error. */
function eventOf(body: Record<string, unknown>, subject: EvidenceSubject, action: EvidenceEvent["action"]): EvidenceEvent {
  const event = body.event;
  if (!isEvent(event) || event.action !== action || event.subject.kind !== subject.kind || event.subject.id !== subject.id) {
    throw new ApiError(200, "malformed_response", "The server did not confirm the recorded action.", body);
  }
  return event;
}

/** Loads the dataset's recorded Evidence actions, oldest first. */
export async function listEvidenceHistory(dataset: DatasetKey): Promise<EvidenceEvent[]> {
  const body = await request<Record<string, unknown>>({
    method: "GET",
    path: `/api/datasets/${encodeURIComponent(dataset)}/evidence/history`,
    timeoutMs: TIMEOUTS_MS.read,
  });
  if (!Array.isArray(body.events) || !body.events.every(isEvent)) {
    throw new ApiError(200, "malformed_response", "The evidence history was unreadable.", body);
  }
  return body.events;
}

/** Parses a held document or released record again on the server and returns the recorded event. */
export async function reextractEvidence(dataset: DatasetKey, subject: EvidenceSubject): Promise<EvidenceEvent> {
  try {
    const body = await request<Record<string, unknown>>({
      method: "POST",
      path: subjectPath(dataset, subject, "re-extract"),
      body: {},
      timeoutMs: TIMEOUTS_MS.reextract,
    });
    return eventOf(body, subject, "re_extracted");
  } catch (err) {
    if (err instanceof TransportError && err.kind === "timeout") {
      throw new TransportError("timeout", `${err.message}. The re-extraction may have finished; reopen Evidence to check.`);
    }
    throw err;
  }
}

/** Returns why a replacement cannot go to connected extraction, or `null` when it can. */
export function validateVersionFile(file: File): string | null {
  if (!uploadMediaType(file)) return `Choose a ${INTAKE_FILE_LABELS} file for a new version.`;
  if (file.size === 0) return "The selected file is empty.";
  if (file.size > MAX_INTAKE_BYTES) return "A new version can be up to 8 MiB.";
  return null;
}

/** Uploads a replacement linked to the original; the server extracts it with Hydrogen intake and stores it. */
export async function uploadEvidenceVersion(
  dataset: DatasetKey, subject: EvidenceSubject, documentType: IntakeDocumentType, file: File,
): Promise<EvidenceEvent> {
  const invalid = validateVersionFile(file);
  const mediaType = uploadMediaType(file);
  if (invalid || !mediaType) throw new Error(invalid ?? "Unsupported file.");
  const query = new URLSearchParams({ document_type: documentType, filename: file.name });
  try {
    const body = await request<Record<string, unknown>>({
      method: "POST",
      path: `${subjectPath(dataset, subject, "versions")}?${query}`,
      body: file.slice(0, file.size, mediaType),
      timeoutMs: TIMEOUTS_MS.intake,
    });
    return eventOf(body, subject, "new_version");
  } catch (err) {
    if (err instanceof TransportError) {
      throw new TransportError(err.kind, `${err.message}. The version may still have been stored; reopen Evidence to check.`);
    }
    throw err;
  }
}

export function heldDownloadPath(dataset: DatasetKey, documentId: string): string {
  return `/api/datasets/${encodeURIComponent(dataset)}/evidence/held/${encodeURIComponent(documentId)}/download`;
}

export function versionSourcePath(dataset: DatasetKey, documentId: string): string {
  return `/api/datasets/${encodeURIComponent(dataset)}/evidence/versions/${encodeURIComponent(documentId)}/source`;
}

/** Saves a server download and reports whether it was the original or the stored extracted text. */
export async function downloadEvidence(path: string, fallbackName: string): Promise<DownloadRepresentation> {
  let response: Response;
  try {
    response = await fetch(`${API_BASE}${path}`, { signal: AbortSignal.timeout(TIMEOUTS_MS.read) });
  } catch {
    throw new Error("The download did not complete. Check the connection and retry.");
  }
  if (!response.ok) {
    const body: unknown = await response.json().catch(() => null);
    const message = isRecord(body) && typeof body.message === "string" ? body.message
      : isRecord(body) && typeof body.error === "string" ? body.error : `HTTP ${response.status}`;
    throw new Error(`Download failed: ${message}`);
  }
  const representation: DownloadRepresentation =
    response.headers.get("X-Evidence-Representation") === "extracted-text" ? "extracted-text" : "original";
  const named = /filename="([A-Za-z0-9._-]{1,180})"/.exec(response.headers.get("Content-Disposition") ?? "")?.[1];
  const url = URL.createObjectURL(await response.blob());
  const link = document.createElement("a");
  link.href = url;
  link.download = named ?? fallbackName;
  link.click();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
  return representation;
}
