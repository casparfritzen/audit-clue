/**
 * Builds a case's catalog from the published release, held documents, session uploads, and the
 * server-recorded Evidence actions (re-extractions and new versions of held and released files).
 */
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { describeError, getLeadDetail, postReading } from "../api/client";
import {
  listEvidenceHistory,
  reextractEvidence,
  uploadEvidenceVersion,
  validateVersionFile,
  type EvidenceEvent,
  type EvidenceSubject,
} from "../api/evidenceActions";
import type { IntakeDocument, IntakeDocumentType } from "../api/intake";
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
  leadId: string;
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
  /** Server-recorded re-extractions and new versions, oldest first. */
  events: EvidenceEvent[];
}

export interface ReleasedEvidenceFile {
  kind: "released";
  id: string;
  batchId: string;
  record: ReleasedRecord;
  events: EvidenceEvent[];
}

/** A replacement uploaded for a held or released file; the original stays unchanged. */
export interface VersionEvidenceFile {
  kind: "version";
  id: string;
  batchId: string;
  dataset: DatasetKey;
  subject: EvidenceSubject;
  originalName: string;
  event: EvidenceEvent;
  document: IntakeDocument;
}

/** Files the stored-file actions apply to. */
export type StoredEvidenceFile = HeldEvidenceFile | ReleasedEvidenceFile;
/** Files with a source view (local parse, held document view, or release preview). */
export type SourceEvidenceFile = LocalEvidenceFile | StoredEvidenceFile;
export type EvidenceFile = SourceEvidenceFile | VersionEvidenceFile;

/** What a busy file is doing, so its chip and history say the right verb. */
export type BusyAction = "extract" | "re-extract" | "version";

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
  if (file.kind === "version") return file.document.filename;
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
        file = { kind: "held", id, batchId: `pbc:${meta.entry_number}`, dataset, meta, uses: [], reading: null, events: [] };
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
        file.reading = { leadId: detail.lead_id, model: reading.model, date: reading.read_at, quotes };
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
  const [refreshed, setRefreshed] = useState<ReadonlyMap<string, LeadDetail>>(() => new Map());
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
    for (const [key, detail] of refreshed) {
      if (key.startsWith(`${dataset}:`) && byLead.has(detail.lead_id)) byLead.set(detail.lead_id, detail);
    }
    return heldCatalog(dataset, [...byLead.values()]);
  }, [currentLead, dataset, idsKey, refreshed, scan, scanKey]);

  /** Reloads one lead after a new reading so its quotes and reading time replace the old ones. */
  const refreshLead = useCallback(async (leadId: string) => {
    if (dataset === null) return;
    const detail = await getLeadDetail(dataset, leadId);
    cache.current.set(`${dataset}:${leadId}`, detail);
    setRefreshed((before) => new Map(before).set(`${dataset}:${leadId}`, detail));
  }, [dataset]);

  return {
    files,
    pending: open && (scan.key === scanKey ? scan.pending : hasMissing),
    complete: scope.kind === "imported" || (scope.leadsKnown && !hasMissing),
    failed: scan.key === scanKey ? scan.failed : 0,
    retry: () => setAttempt((value) => value + 1),
    refreshLead,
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
  const releaseRecords = useMemo(() => release.state.data?.map((record): ReleasedEvidenceFile => ({
    kind: "released", id: `released:${record.id}`, batchId: RELEASE_BATCH.id, record, events: [],
  })) ?? [], [release.state.data]);
  const dataset = scope.kind === "dataset" ? scope.dataset : null;
  const historyCache = useRef(new Map<string, EvidenceEvent[]>());
  const loadHistory = useCallback(
    () => dataset === null ? Promise.resolve([]) : listEvidenceHistory(dataset), [dataset]);
  const history = useKeyedFetch(historyCache.current, open && dataset !== null ? `${dataset}:evidence-history` : null, loadHistory);
  const [recorded, setRecorded] = useState<Record<string, EvidenceEvent[]>>({});
  const events = useMemo(() => {
    const unique = new Map<string, EvidenceEvent>();
    for (const event of [...history.state.data ?? [], ...(dataset ? recorded[dataset] ?? [] : [])]) unique.set(event.event_id, event);
    return [...unique.values()].sort((a, b) => a.at.localeCompare(b.at));
  }, [dataset, history.state.data, recorded]);
  const eventsFor = useMemo(() => {
    const bySubject = new Map<string, EvidenceEvent[]>();
    for (const event of events) {
      const key = `${event.subject.kind}:${event.subject.id}`;
      bySubject.set(key, [...bySubject.get(key) ?? [], event]);
    }
    return (kind: EvidenceSubject["kind"], id: string) => bySubject.get(`${kind}:${id}`) ?? [];
  }, [events]);
  const releaseFiles = useMemo(() => releaseRecords.map((file) => ({ ...file, events: eventsFor("released", file.record.id) })),
    [eventsFor, releaseRecords]);
  const heldFiles = useMemo(() => catalog.files.map((file) => ({ ...file, events: eventsFor("held", file.meta.document_id) })),
    [catalog.files, eventsFor]);
  const versionFiles = useMemo(() => {
    if (dataset === null) return [];
    const names = new Map<string, string>([
      ...releaseRecords.map((file): [string, string] => [`released:${file.record.id}`, evidenceFilename(file)]),
      ...catalog.files.map((file): [string, string] => [`held:${file.meta.document_id}`, file.meta.filename]),
    ]);
    return events.flatMap((event): VersionEvidenceFile[] => event.action !== "new_version" || !event.version ? [] : [{
      kind: "version",
      id: `version:${event.event_id}`,
      batchId: `version:${event.event_id}`,
      dataset,
      subject: event.subject,
      originalName: names.get(`${event.subject.kind}:${event.subject.id}`) ?? event.subject.id,
      event,
      document: event.version,
    }]).reverse();
  }, [catalog.files, dataset, events, releaseRecords]);
  const [changesByCase, setChangesByCase] = useState<Record<string, SessionChanges>>({});
  const [busyIds, setBusyIds] = useState<ReadonlyMap<string, BusyAction>>(() => new Map());
  const processing = useRef(new Map<string, BusyAction>());
  const changes = changesByCase[scopeKey] ?? EMPTY_CHANGES;
  const caseData = scope.kind === "imported" ? scope.caseData : null;
  const initialFiles = useMemo(() => caseData ? importedFiles(caseData) : [], [caseData]);

  const files: EvidenceFile[] = useMemo(() => {
    const local = new Map(initialFiles.map((file) => [file.id, file]));
    for (const file of changes.files) local.set(file.id, file);
    const newest = [...local.values()].sort((a, b) => b.addedAt.localeCompare(a.addedAt));
    return [...newest, ...versionFiles, ...releaseFiles, ...heldFiles];
  }, [changes.files, heldFiles, initialFiles, releaseFiles, versionFiles]);

  const batches: EvidenceBatch[] = useMemo(() => {
    const held = new Map<string, EvidenceBatch>();
    for (const file of catalog.files) {
      held.set(file.batchId, { id: file.batchId, label: `PBC · ${file.meta.entry_number}`, date: null, kind: "held" });
    }
    const imported: EvidenceBatch[] = caseData
      ? [{ id: "initial", label: "Initial bundle", date: caseData.importedAt, kind: "upload" }]
      : [];
    const released = releaseFiles.length > 0 ? [RELEASE_BATCH] : [];
    const versions = versionFiles.map((file): EvidenceBatch =>
      ({ id: file.batchId, label: "Manual upload", date: file.event.at, kind: "upload" }));
    const uploads = [...changes.batches, ...versions].sort((a, b) => (b.date ?? "").localeCompare(a.date ?? ""));
    return [...uploads, ...imported, ...released, ...held.values()];
  }, [caseData, catalog.files, changes.batches, releaseFiles.length, versionFiles]);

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
    for (const file of queued) processing.current.set(file.id, "extract");
    setBusyIds(new Map(processing.current));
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
    setBusyIds(new Map(processing.current));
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
    processing.current.set(file.id, original === file.evidence.file ? "re-extract" : "version");
    setBusyIds(new Map(processing.current));
    void extractLocal(file, original, "Re-extracted");
    return null;
  };

  /** Marks a stored file busy for the duration of one server action. */
  const runStored = async (file: StoredEvidenceFile, action: BusyAction, work: () => Promise<string | null>) => {
    if (processing.current.has(file.id)) return null;
    processing.current.set(file.id, action);
    setBusyIds(new Map(processing.current));
    try {
      return await work();
    } finally {
      processing.current.delete(file.id);
      setBusyIds(new Map(processing.current));
    }
  };

  /** Keeps a confirmed event visible before the next history load. */
  const record = (event: EvidenceEvent) => {
    if (dataset === null) return;
    setRecorded((all) => ({ ...all, [dataset]: [...all[dataset] ?? [], event] }));
  };

  /**
   * Parses a held document or released record again on the server. For a held document that a
   * lead reading quoted, the reading runs again (Gemini, 0 PBC units) so its quotes refresh.
   * Resolves to an operator notice, or `null` when everything succeeded.
   */
  const reextractStored = (file: StoredEvidenceFile): Promise<string | null> => runStored(file, "re-extract", async () => {
    if (dataset === null) return null;
    const subject: EvidenceSubject = file.kind === "held"
      ? { kind: "held", id: file.meta.document_id }
      : { kind: "released", id: file.record.id };
    let event: EvidenceEvent;
    try {
      event = await reextractEvidence(dataset, subject);
    } catch (err) {
      return `Re-extract failed: ${describeError(err)}`;
    }
    record(event);
    if (file.kind === "released" && event.source_sha256 !== null && event.source_sha256 !== file.record.sha256) {
      return `Re-extracted, but the server's copy differs from the released file (sha ${event.source_sha256.slice(0, 8)}).`;
    }
    if (file.kind === "held" && file.reading) {
      try {
        await postReading(dataset, file.reading.leadId, true);
        await catalog.refreshLead(file.reading.leadId);
      } catch (err) {
        return `Re-extracted the file, but the lead reading did not run again: ${describeError(err)}`;
      }
    }
    return null;
  });

  /** Uploads a replacement for a held or released file; the server extracts and links it. */
  const addStoredVersion = (file: StoredEvidenceFile, documentType: IntakeDocumentType, upload: File): Promise<string | null> => {
    const invalid = validateVersionFile(upload);
    if (invalid) return Promise.resolve(invalid);
    return runStored(file, "version", async () => {
      if (dataset === null) return null;
      const subject: EvidenceSubject = file.kind === "held"
        ? { kind: "held", id: file.meta.document_id }
        : { kind: "released", id: file.record.id };
      try {
        const event = await uploadEvidenceVersion(dataset, subject, documentType, upload);
        record(event);
        return `${upload.name} was extracted and saved as a new version under Manual upload.`;
      } catch (err) {
        return `New version failed: ${describeError(err)}`;
      }
    });
  };

  return {
    files, batches, busyIds, addFiles, updateFile, reextractStored, addStoredVersion, catalog, release,
    history: { state: history.state, retry: history.retry },
  };
}
