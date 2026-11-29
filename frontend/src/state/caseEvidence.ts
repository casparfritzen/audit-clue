/** Builds a case's catalog from the published release, held documents, and session uploads. */
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { getLeadDetail } from "../api/client";
import { listReleasedRecords, type ReleasedRecord } from "../api/releasedEvidence";
import { HOSTED_WORKBENCH } from "../config";
import type { DatasetKey, DocMeta, LeadDetail, ReadingQuote } from "../types/contract";
import {
  classifyEvidence,
  extractEvidence,
  MAX_CASE_BYTES,
  MAX_CASE_FILES,
  supportsConnectedIntake,
  validateEvidence,
  wasReadByModel,
  type EvidenceField,
  type ImportedCase,
  type ImportedEvidence,
} from "./caseIntake";
import { useKeyedFetch } from "./useKeyedFetch";

export type EvidenceScope =
  | {
      kind: "dataset";
      dataset: DatasetKey;
      caseName: string;
      leadsKnown: boolean;
      heldLeadIds: readonly string[];
      currentLead: LeadDetail | null;
    }
  | { kind: "imported"; caseData: ImportedCase };

export interface EvidenceHistory {
  action: string;
  date: string | null;
  detail: string;
}

interface LocalEvidenceFile {
  kind: "local";
  id: string;
  batchId: string;
  addedAt: string;
  evidence: ImportedEvidence;
  history: EvidenceHistory[];
}

interface EvidenceUse {
  leadId: string;
  title: string;
}

interface HeldReading {
  model: string;
  date: string;
  quotes: ReadingQuote[];
}

export interface HeldEvidenceFile {
  kind: "held";
  id: string;
  batchId: string;
  dataset: DatasetKey;
  meta: DocMeta;
  uses: EvidenceUse[];
  reading: HeldReading | null;
}

interface ReleasedEvidenceFile {
  kind: "released";
  id: string;
  batchId: string;
  record: ReleasedRecord;
}

export type EvidenceFile = LocalEvidenceFile | HeldEvidenceFile | ReleasedEvidenceFile;

export interface EvidenceBatch {
  id: string;
  label: string;
  date: string | null;
  kind: "upload" | "held" | "released";
}

/** Reports a rejected batch and the first queued file, which the library selects. */
export interface AddFilesResult {
  notice: string | null;
  firstId: string | null;
}

const MAX_PARALLEL_READS = 4;
const RELEASE_BATCH: EvidenceBatch = { id: "released-final", label: "Released Final dataset", date: null, kind: "released" };

/** Derives the same stable key for the sidebar's count and session changes. */
export function evidenceScopeKey(scope: EvidenceScope): string {
  return scope.kind === "dataset" ? scope.dataset : scope.caseData.id;
}

/** Displays the file's basename and keeps the directory available for search and provenance. */
export function evidenceFilename(file: EvidenceFile): string {
  if (file.kind === "released") return file.record.path.split("/").at(-1) || file.record.path;
  return file.kind === "held" ? file.meta.filename : file.evidence.file.name;
}

/** Groups known held documents by the Entry number used to request them. */
function heldCatalog(dataset: DatasetKey, details: readonly LeadDetail[]): HeldEvidenceFile[] {
  const known = new Map<string, HeldEvidenceFile>();
  for (const detail of details) {
    for (const meta of detail.documents) {
      const id = `held:${meta.document_id}`;
      let file = known.get(id);
      if (!file) {
        file = { kind: "held", id, batchId: `pbc:${meta.entry_number}`, dataset, meta, uses: [], reading: null };
        known.set(id, file);
      }
      const reading = detail.reading;
      const quotes = reading?.quotes.filter((quote) => quote.document_id === meta.document_id) ?? [];
      const uniqueFilename = detail.documents.filter((doc) => doc.filename === meta.filename).length === 1;
      const usedInCheck = uniqueFilename && reading?.checks.some((check) => check.source === meta.filename);
      const usedInClaim = detail.claims.some((claim) => claim.document_ids.includes(meta.document_id));
      if (usedInCheck || usedInClaim || quotes.some((quote) => quote.verified !== "not_found")) {
        file.uses.push({ leadId: detail.lead_id, title: detail.title });
      }
      if (reading && (quotes.length > 0 || usedInCheck) && (!file.reading || reading.read_at >= file.reading.date)) {
        file.reading = { model: reading.model, date: reading.read_at, quotes };
      }
    }
  }
  return [...known.values()].sort((a, b) => a.meta.entry_number.localeCompare(b.meta.entry_number));
}

/** Returns ledger fields whose source headers the operator already confirmed. */
export function confirmedLedgerFields(evidence: ImportedEvidence): EvidenceField[] {
  if (evidence.role !== "ledger" || evidence.source?.kind !== "table") return [];
  const { headers } = evidence.source;
  return evidence.fields.filter(({ label, value }) =>
    (label === "Entry number" || label === "Posting date") && headers.includes(value));
}

/** Distinguishes a successfully read header from a table with evidence rows. */
export function isEmptyTable(evidence: ImportedEvidence): boolean {
  return evidence.source?.kind === "table" && evidence.source.rows.length === 0;
}

/** Names the actual local parser outcome in persistent session history. */
function extractionEvent(evidence: ImportedEvidence, verb: string, date: string | null): EvidenceHistory {
  const byModel = wasReadByModel(evidence);
  const read = verb === "Re-extracted" ? "Re-read by model" : "Read by model";
  return {
    action: evidence.status === "extracted" ? (byModel ? read : verb)
      : evidence.status === "failed" ? "Parser couldn't read it" : "Not extracted",
    date,
    detail: [evidence.parser, evidence.detail].filter(Boolean).join(" · "),
  };
}

/** Creates the initial evidence records returned by the new-case review. */
function importedFiles(caseData: ImportedCase): LocalEvidenceFile[] {
  return caseData.fileList.map((evidence) => ({
    kind: "local",
    id: evidence.id,
    batchId: "initial",
    addedAt: caseData.importedAt,
    evidence,
    history: [
      { action: "Uploaded", date: caseData.importedAt, detail: "Initial bundle" },
      extractionEvent(evidence, "Extracted", null),
    ],
  }));
}

interface Scan {
  key: string;
  pending: boolean;
  failed: number;
  details: LeadDetail[];
}

/** Loads held leads in bounded groups through the cache-only detail route. */
function useHeldCatalog(scope: EvidenceScope, open: boolean) {
  const cache = useRef(new Map<string, LeadDetail>());
  const [scan, setScan] = useState<Scan>({ key: "", pending: false, failed: 0, details: [] });
  const [attempt, setAttempt] = useState(0);
  const dataset = scope.kind === "dataset" ? scope.dataset : null;
  const currentLead = scope.kind === "dataset" ? scope.currentLead : null;
  const idsKey = scope.kind === "dataset" ? [...new Set(scope.heldLeadIds)].sort().join("|") : "";
  const scanKey = dataset === null ? "" : `${dataset}:${idsKey}`;
  const hasMissing = dataset !== null && idsKey !== "" && idsKey.split("|").some((id) =>
    id !== currentLead?.lead_id && !cache.current.has(`${dataset}:${id}`));

  useEffect(() => {
    if (dataset !== null && currentLead !== null) cache.current.set(`${dataset}:${currentLead.lead_id}`, currentLead);
  }, [dataset, currentLead]);

  useEffect(() => {
    if (!open || dataset === null) return;
    const ids = idsKey ? idsKey.split("|") : [];
    const missing = ids.filter((id) => !cache.current.has(`${dataset}:${id}`));
    let active = true;
    let failed = 0;

    /** Publishes only the current case's known results and progress. */
    const publish = (pending: boolean) => {
      if (!active) return;
      const details = ids.flatMap((id) => {
        const detail = cache.current.get(`${dataset}:${id}`);
        return detail ? [detail] : [];
      });
      setScan({ key: scanKey, pending, failed, details });
    };

    /** Retrieves the current catalog without issuing new PBC requests. */
    const load = async () => {
      publish(missing.length > 0);
      for (let start = 0; active && start < missing.length; start += MAX_PARALLEL_READS) {
        await Promise.all(missing.slice(start, start + MAX_PARALLEL_READS).map(async (id) => {
          try {
            const detail = await getLeadDetail(dataset, id);
            const key = `${dataset}:${id}`;
            if (!cache.current.has(key)) cache.current.set(key, detail);
          } catch {
            failed += 1;
          }
        }));
        publish(start + MAX_PARALLEL_READS < missing.length);
      }
    };
    void load();
    return () => { active = false; };
  }, [attempt, dataset, idsKey, open, scanKey]);

  const files = useMemo(() => {
    if (dataset === null) return [];
    const details = scan.key === scanKey ? scan.details : [];
    const cachedDetails = idsKey.split("|").flatMap((id) => {
      const detail = cache.current.get(`${dataset}:${id}`);
      return detail ? [detail] : [];
    });
    const byLead = new Map([...details, ...cachedDetails].map((detail) => [detail.lead_id, detail]));
    if (currentLead) byLead.set(currentLead.lead_id, currentLead);
    return heldCatalog(dataset, [...byLead.values()]);
  }, [currentLead, dataset, idsKey, scan, scanKey]);

  return {
    files,
    pending: open && (scan.key === scanKey ? scan.pending : hasMissing),
    complete: scope.kind === "imported" || (scope.leadsKnown && !hasMissing),
    failed: scan.key === scanKey ? scan.failed : 0,
    retry: () => setAttempt((value) => value + 1),
  };
}

interface SessionChanges {
  files: LocalEvidenceFile[];
  batches: EvidenceBatch[];
}

const EMPTY_CHANGES: SessionChanges = { files: [], batches: [] };

/** Holds browser-local changes by case so switching cases never mixes their evidence. */
export function useCaseEvidence(scope: EvidenceScope, open: boolean) {
  const scopeKey = evidenceScopeKey(scope);
  const catalog = useHeldCatalog(scope, open);
  const releaseKey = HOSTED_WORKBENCH && scope.kind === "dataset" && scope.dataset === "final" ? RELEASE_BATCH.id : null;
  const releaseCache = useRef(new Map<string, ReleasedRecord[]>());
  const release = useKeyedFetch(releaseCache.current, releaseKey, listReleasedRecords);
  const releaseFiles = useMemo(() => release.state.data?.map((record): ReleasedEvidenceFile => ({
    kind: "released", id: `released:${record.id}`, batchId: RELEASE_BATCH.id, record,
  })) ?? [], [release.state.data]);
  const [changesByCase, setChangesByCase] = useState<Record<string, SessionChanges>>({});
  const [busyIds, setBusyIds] = useState<ReadonlySet<string>>(() => new Set());
  const processing = useRef(new Set<string>());
  const changes = changesByCase[scopeKey] ?? EMPTY_CHANGES;
  const caseData = scope.kind === "imported" ? scope.caseData : null;
  const initialFiles = useMemo(() => caseData ? importedFiles(caseData) : [], [caseData]);

  const files: EvidenceFile[] = useMemo(() => {
    const local = new Map(initialFiles.map((file) => [file.id, file]));
    for (const file of changes.files) local.set(file.id, file);
    const newest = [...local.values()].sort((a, b) => b.addedAt.localeCompare(a.addedAt));
    return [...newest, ...releaseFiles, ...catalog.files];
  }, [catalog.files, changes.files, initialFiles, releaseFiles]);

  const batches: EvidenceBatch[] = useMemo(() => {
    const held = new Map<string, EvidenceBatch>();
    for (const file of catalog.files) {
      held.set(file.batchId, { id: file.batchId, label: `PBC · ${file.meta.entry_number}`, date: null, kind: "held" });
    }
    const imported: EvidenceBatch[] = caseData
      ? [{ id: "initial", label: "Initial bundle", date: caseData.importedAt, kind: "upload" }]
      : [];
    const released = releaseFiles.length > 0 ? [RELEASE_BATCH] : [];
    return [...changes.batches, ...imported, ...released, ...held.values()];
  }, [caseData, catalog.files, changes.batches, releaseFiles.length]);

  const update = useCallback((apply: (before: SessionChanges) => SessionChanges) => {
    setChangesByCase((all) => ({ ...all, [scopeKey]: apply(all[scopeKey] ?? EMPTY_CHANGES) }));
  }, [scopeKey]);

  /** Adds a "Manual upload" batch immediately and replaces pending rows with real extraction outcomes. */
  const addFiles = (selected: File[]): AddFilesResult => {
    if (selected.length === 0) return { notice: null, firstId: null };
    const supported = selected.filter((file) => validateEvidence(file) === null);
    if (supported.length === 0) return { notice: validateEvidence(selected[0]), firstId: null };
    const local = files.filter((file) => file.kind === "local");
    if (local.length + supported.length > MAX_CASE_FILES) {
      return { notice: `A case can keep up to ${MAX_CASE_FILES} files in this session.`, firstId: null };
    }
    const bytes = local.reduce((total, file) => total + file.evidence.file.size, 0)
      + supported.reduce((total, file) => total + file.size, 0);
    if (bytes > MAX_CASE_BYTES) return { notice: "This batch exceeds the case's 256 MB session limit.", firstId: null };

    const id = crypto.randomUUID();
    const date = new Date().toISOString();
    const queued = supported.map((file): LocalEvidenceFile => {
      const fileId = crypto.randomUUID();
      return {
        kind: "local",
        id: fileId,
        batchId: id,
        addedAt: date,
        evidence: {
          id: fileId,
          file,
          role: classifyEvidence(file) ?? "document",
          status: "unprocessed",
          detail: "Queued for extraction",
          fields: [],
          sha256: null,
          source: null,
          parser: null,
        },
        history: [{ action: "Uploaded", date, detail: "Manual upload" }],
      };
    });
    for (const file of queued) processing.current.add(file.id);
    setBusyIds(new Set(processing.current));
    update((before) => ({
      files: [...before.files, ...queued],
      batches: [{ id, label: "Manual upload", date, kind: "upload" }, ...before.batches],
    }));
    void (async () => {
      for (const file of queued) await extractLocal(file, file.evidence.file, "Extracted");
    })();
    const ignored = selected.length - supported.length;
    return {
      notice: ignored === 0 ? null : `${ignored} invalid ${ignored === 1 ? "file was" : "files were"} skipped.`,
      firstId: queued[0]?.id ?? null,
    };
  };

  /** Stores one new parse result, retaining the file's prior history. */
  const extractLocal = async (file: LocalEvidenceFile, original: File, verb: string) => {
    const startedAt = new Date().toISOString();
    const version: EvidenceHistory[] = original === file.evidence.file
      ? []
      : [{ action: "New version", date: startedAt, detail: original.name }];
    let evidence: ImportedEvidence;
    try {
      evidence = await extractEvidence({
        id: file.id, file: original, role: file.evidence.role, intakeType: file.evidence.intakeType,
      });
    } catch {
      evidence = {
        id: file.id,
        file: original,
        role: file.evidence.role,
        intakeType: file.evidence.intakeType,
        status: "failed",
        fields: [],
        detail: "The browser couldn't read this file.",
        sha256: null,
        source: null,
        parser: null,
      };
    }
    if (original === file.evidence.file && evidence.status === "extracted") {
      evidence = { ...evidence, fields: [...evidence.fields, ...confirmedLedgerFields(file.evidence)] };
    }
    const next: LocalEvidenceFile = { ...file, evidence, history: [...file.history, ...version, extractionEvent(evidence, verb, new Date().toISOString())] };
    update((before) => ({
      ...before,
      files: [...before.files.filter((old) => old.id !== file.id), next],
    }));
    processing.current.delete(file.id);
    setBusyIds(new Set(processing.current));
  };

  /** Re-extracts or replaces a file using the processing mode selected at import. */
  const updateFile = (file: LocalEvidenceFile, original = file.evidence.file): string | null => {
    const invalid = validateEvidence(original);
    if (invalid) return invalid;
    if (file.evidence.intakeType && !supportsConnectedIntake(original)) {
      return "Choose a PDF, PNG, JPEG, CSV, JSON, or XLSX file for connected extraction.";
    }
    if (original !== file.evidence.file) {
      const retainedBytes = files.reduce((total, item) =>
        item.kind === "local" && item.id !== file.id ? total + item.evidence.file.size : total, 0);
      if (retainedBytes + original.size > MAX_CASE_BYTES) return "This version exceeds the case's 256 MB session limit.";
    }
    if (processing.current.has(file.id)) return null;
    processing.current.add(file.id);
    setBusyIds(new Set(processing.current));
    void extractLocal(file, original, "Re-extracted");
    return null;
  };

  return { files, batches, busyIds, addFiles, updateFile, catalog, release };
}
