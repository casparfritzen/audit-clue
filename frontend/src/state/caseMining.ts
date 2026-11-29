/**
 * Mines schemes for a New Case: uploads the ledger and the records tree to the server, then runs
 * the same zero-PBC scanner the released datasets use. Used by the Extraction step's
 * "Mine schemes" stage; the workbench then opens the case's `case-…` dataset.
 */
import { createCase, scanCase, uploadCaseFile, type CaseScan } from "../api/cases";
import type { CaseDatasetKey } from "../types/contract";
import { caseUploadPath, type ImportedEvidence } from "./caseIntake";

const PARALLEL_UPLOADS = 4;

export type MiningProgress =
  | { phase: "upload"; filesDone: number; filesTotal: number; bytesDone: number; bytesTotal: number }
  | { phase: "scan" };

/** The New Case "Mine schemes" stage. */
export type MiningState =
  | { status: "idle" }
  | { status: "running"; progress: MiningProgress | null }
  | { status: "done"; dataset: CaseDatasetKey; scan: CaseScan }
  | { status: "failed"; note: string }
  | { status: "unavailable"; note: string };

export interface MiningPlan {
  uploads: { path: string; file: File }[];
  /** Why mining cannot run for this bundle, or `null` when it can. */
  blocked: string | null;
}

/** Chooses the files the scanner reads; mining needs a CSV ledger and at least one record. */
export function planMining(files: readonly ImportedEvidence[]): MiningPlan {
  const uploads = files.flatMap((evidence) => {
    if (evidence.status === "failed") return [];
    const path = caseUploadPath(evidence);
    return path ? [{ path, file: evidence.file }] : [];
  });
  const unique = [...new Map(uploads.map((item) => [item.path, item])).values()];
  const hasLedger = unique.some(({ path }) => !path.startsWith("records/"));
  const hasRecords = unique.some(({ path }) => path.startsWith("records/"));
  const blocked = !hasLedger
    ? "Mining needs the general ledger as CSV or CSV.GZ."
    : !hasRecords ? "Mining needs the corporate records, for example records.zip." : null;
  return { uploads: unique, blocked };
}

/** Uploads the plan's files (ledger first) and scans them. Throws on the first failed request. */
export async function mineCase(
  plan: MiningPlan,
  onProgress: (progress: MiningProgress) => void,
  isCancelled: () => boolean,
): Promise<{ dataset: CaseDatasetKey; scan: CaseScan } | null> {
  const caseId = await createCase();
  const ordered = [...plan.uploads].sort((a, b) => Number(a.path.startsWith("records/")) - Number(b.path.startsWith("records/")));
  const bytesTotal = ordered.reduce((sum, { file }) => sum + file.size, 0);
  let filesDone = 0;
  let bytesDone = 0;
  const report = () => onProgress({ phase: "upload", filesDone, filesTotal: ordered.length, bytesDone, bytesTotal });
  report();

  const [ledger, ...records] = ordered;
  await uploadCaseFile(caseId, ledger.path, ledger.file);
  filesDone += 1;
  bytesDone += ledger.file.size;
  report();

  let next = 0;
  /** Uploads records one at a time; several of these run side by side. */
  async function worker(): Promise<void> {
    while (next < records.length && !isCancelled()) {
      const item = records[next++];
      await uploadCaseFile(caseId, item.path, item.file);
      filesDone += 1;
      bytesDone += item.file.size;
      report();
    }
  }
  await Promise.all(Array.from({ length: Math.min(PARALLEL_UPLOADS, records.length) }, worker));
  if (isCancelled()) return null;

  onProgress({ phase: "scan" });
  return { dataset: caseId, scan: await scanCase(caseId) };
}
