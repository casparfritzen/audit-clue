/** The workbench's case-scoped evidence library, import list, and file selection. */
import {
  Check,
  Circle,
  CircleAlert,
  FileSearch,
  Layers,
  LoaderCircle,
  Minus,
  Plus,
  ScanText,
  Search,
  Upload,
  X,
} from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { CASE_UPLOAD_ACCEPT, EVIDENCE_ROLES, expandCaseUploads, normalizeEvidenceSearch, wasReadByModel, evidenceSize } from "../../state/caseIntake";
import {
  evidenceFilename,
  evidenceScopeKey,
  isEmptyTable,
  useCaseEvidence,
  type BusyAction,
  type EvidenceFile,
  type EvidenceScope,
} from "../../state/caseEvidence";
import { EvidenceDetail, EvidenceFileIcon, evidenceDate, evidenceDay } from "./EvidenceDetail";
import "./evidence.css";

export type { EvidenceScope };

interface EvidenceLibraryProps {
  open: boolean;
  scope: EvidenceScope;
  onClose: () => void;
  onSelectLead: (leadId: string) => void;
  onCountChange: (scopeKey: string, count: number | null) => void;
}

const FILTERS = [
  { id: "all", label: "All" },
  { id: "records", label: "Ledger & records" },
  { id: "documents", label: "Documents" },
  { id: "review", label: "Needs a look" },
] as const;

type Filter = (typeof FILTERS)[number]["id"];
type Catalog = ReturnType<typeof useCaseEvidence>;

const STATUS = {
  released: { name: "Released", tone: "good", Icon: Check },
  held: { name: "Held", tone: "muted", Icon: Circle },
  extracted: { name: "Extracted", tone: "good", Icon: Check },
  model: { name: "Read by model", tone: "warn", Icon: ScanText },
  failed: { name: "Couldn't be read", tone: "bad", Icon: CircleAlert },
  empty: { name: "Empty", tone: "muted", Icon: Minus },
  unprocessed: { name: "Not extracted", tone: "muted", Icon: Circle },
  pending: { name: "Extracting…", tone: "busy", Icon: LoaderCircle },
  repeat: { name: "Re-extracting…", tone: "busy", Icon: LoaderCircle },
  version: { name: "Extracting version…", tone: "busy", Icon: LoaderCircle },
} as const;

/** Reports whether a stored version's fields came from a model rather than a deterministic parser. */
function versionReadByModel(file: Extract<EvidenceFile, { kind: "version" }>): boolean {
  return file.document.model_version !== "deterministic";
}

/** Filters the library by the auditor's selected scope. */
function matchesFilter(file: EvidenceFile, filter: Filter): boolean {
  if (filter === "all") return true;
  if (file.kind === "version") return filter === "review" ? versionReadByModel(file) : filter === "documents";
  if (file.kind === "held") {
    if (filter === "review") return Boolean(file.reading?.quotes.some((quote) => quote.verified === "model_read_image"));
    return filter === "documents";
  }
  if (file.kind === "released") {
    if (filter === "review") return false;
    const structured = file.record.format.startsWith("csv");
    return filter === "records" ? structured : !structured;
  }
  if (filter === "review") return file.evidence.status !== "extracted" || wasReadByModel(file.evidence) || isEmptyTable(file.evidence);
  const isDocument = EVIDENCE_ROLES[file.evidence.role].group === "documents";
  return filter === "documents" ? isDocument : !isDocument;
}

/** Summarizes the stored status using only known extraction and reading results. */
function statusFor(file: EvidenceFile, busy: BusyAction | undefined) {
  if (busy) {
    if (file.kind === "local") return file.history.length > 1 ? STATUS.repeat : STATUS.pending;
    return busy === "version" ? STATUS.version : STATUS.repeat;
  }
  if (file.kind === "version") return versionReadByModel(file) ? STATUS.model : STATUS.extracted;
  if (file.kind === "released") return STATUS.released;
  if (file.kind === "local") {
    if (wasReadByModel(file.evidence)) return STATUS.model;
    return isEmptyTable(file.evidence) ? STATUS.empty : STATUS[file.evidence.status];
  }
  if (file.reading?.quotes.some((quote) => quote.verified === "model_read_image")) return STATUS.model;
  return STATUS.held;
}

/** Returns a file's byte size only when the import or release reported it. */
function knownSize(file: EvidenceFile): number | null {
  if (file.kind === "local") return file.evidence.file.size;
  return file.kind === "released" ? file.record.bytes : null;
}

/** Describes a row as "date · summary" from the file's own extraction result. */
function rowSubtitle(file: EvidenceFile, busy: BusyAction | undefined): string {
  if (file.kind === "version") return [evidenceDay(file.event.at), `New version of ${file.originalName}`].filter(Boolean).join(" · ");
  if (file.kind !== "local" && busy) return busy === "version" ? "Extracting the new version…" : "Parsing the stored original again…";
  if (file.kind === "held") return `${file.meta.entry_number} · PBC document`;
  if (file.kind === "released") return `[${file.record.format.toUpperCase()}] ${file.record.title || file.record.path}`;
  const summary = busy
    ? "Reading and extracting…"
    : file.evidence.detail || `${EVIDENCE_ROLES[file.evidence.role].label} · ${evidenceSize(file.evidence.file.size)}`;
  return [evidenceDay(file.addedAt), summary].filter(Boolean).join(" · ");
}

/** Names a count at its point of use. */
function countText(count: number, singular: string): string {
  return `${count} ${singular}${count === 1 ? "" : "s"}`;
}

/** Holds the visible panel selection and returns focus when it closes. */
function EvidencePanel({
  scope,
  data,
  onClose,
  onSelectLead,
}: Omit<EvidenceLibraryProps, "open" | "onCountChange"> & { data: Catalog }) {
  const [query, setQuery] = useState("");
  const [batchId, setBatchId] = useState<string | null>(null);
  const [filter, setFilter] = useState<Filter>("all");
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [sourceId, setSourceId] = useState<string | null>(null);
  const [sourcePin, setSourcePin] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const uploadRef = useRef<HTMLInputElement>(null);
  const panelRef = useRef<HTMLElement>(null);

  useEffect(() => {
    const previous = document.activeElement;
    // Focus the dialog, not the search field, so the "v" that opened it is not typed into search.
    panelRef.current?.focus({ preventScroll: true });
    return () => {
      if (previous instanceof HTMLElement && previous.isConnected) previous.focus();
    };
  }, []);

  useEffect(() => {
    /** Leaves the source view first, then closes the library, even while its search field holds focus. */
    function onEscape(event: KeyboardEvent) {
      if (event.key !== "Escape" || event.defaultPrevented) return;
      event.preventDefault();
      if (sourceId !== null) {
        setSourceId(null);
        setSourcePin(null);
      } else {
        onClose();
      }
    }
    window.addEventListener("keydown", onEscape);
    return () => window.removeEventListener("keydown", onEscape);
  }, [onClose, sourceId]);

  const { files, batches, busyIds, addFiles, updateFile, reextractStored, addStoredVersion, catalog, release, history } = data;
  const caseName = scope.kind === "imported" ? scope.caseData.client : scope.caseName;
  const phrase = normalizeEvidenceSearch(query);
  const byBatch = batchId === null ? files : files.filter((file) => file.batchId === batchId);
  const searched = byBatch.filter((file) => [
    evidenceFilename(file),
    file.kind === "held" ? file.meta.entry_number : file.kind === "released" ? file.record.path
      : file.kind === "version" ? file.originalName : EVIDENCE_ROLES[file.evidence.role].label,
    file.kind === "released" ? file.record.title : "",
  ].some((value) => normalizeEvidenceSearch(value).includes(phrase)) ||
    (file.kind === "local" && file.evidence.searchText?.includes(phrase)));
  const visible = searched.filter((file) => matchesFilter(file, filter));
  const inSource = files.find((file) => file.id === sourceId);
  const selected = inSource ?? visible.find((file) => file.id === selectedId) ?? visible[0] ?? null;
  const sizes = files.map(knownSize);
  const totalSize = sizes.every((size) => size !== null)
    ? sizes.reduce<number>((total, size) => total + (size ?? 0), 0)
    : null;

  /** Filters to an import and returns to the file list. */
  function chooseBatch(id: string | null) {
    setBatchId(id);
    setSelectedId(null);
    setSourceId(null);
    setSourcePin(null);
  }

  /** Opens one selected file in its safe source view, optionally with one extracted value pinned. */
  function openSource(id: string, pin: string | null = null) {
    setSelectedId(id);
    setSourceId(id);
    setSourcePin(pin);
  }

  return (
    <section ref={panelRef} className="evidence-panel" role="dialog" aria-label="Evidence" tabIndex={-1}>
      <header className="evidence-header">
        <div className="evidence-title-group">
          <h1>Evidence</h1>
          <span title={caseName}>{caseName} · {countText(files.length, "file")} · {countText(batches.length, "import")}</span>
        </div>
        <label className="evidence-search">
          <Search size={14} aria-hidden="true" />
          <input
            type="search"
            aria-label="Search evidence"
            placeholder="Search files"
            value={query}
            onChange={(event) => {
              setQuery(event.currentTarget.value);
              setSourceId(null);
            }}
          />
        </label>
        <input
          ref={uploadRef}
          type="file"
          multiple
          hidden
          accept={CASE_UPLOAD_ACCEPT}
          onChange={async (event) => {
            const chosen = Array.from(event.currentTarget.files ?? []);
            event.currentTarget.value = "";
            if (chosen.length === 0) return;
            const { files: selectedFiles, errors } = await expandCaseUploads(chosen);
            if (selectedFiles.length === 0) {
              setNotice(errors[0] ?? null);
              return;
            }
            const result = addFiles(selectedFiles);
            setNotice(result.notice ?? (errors.length ? `${errors.length} archive ${errors.length === 1 ? "member was" : "members were"} skipped · ${errors[0]}` : null));
            if (result.firstId === null) return;
            setQuery("");
            setFilter("all");
            chooseBatch(null);
            setSelectedId(result.firstId);
          }}
        />
        <button type="button" className="evidence-button evidence-primary" onClick={() => uploadRef.current?.click()}>
          <Plus size={14} aria-hidden="true" /> Add files
        </button>
        <button type="button" className="evidence-close" aria-label="Close evidence" title="Close evidence (Esc)" onClick={onClose}>
          <X size={17} aria-hidden="true" />
        </button>
      </header>
      {notice && <p className="evidence-notice" role="status">{notice}</p>}
      {release.state.status === "loading" && <p className="evidence-notice" role="status">Loading released Final files…</p>}
      {release.state.status === "error" && (
        <div className="evidence-notice" role="alert">
          {release.state.error}
          {" "}<button type="button" className="evidence-text-button" onClick={release.retry}>Retry</button>
        </div>
      )}
      {catalog.pending && <p className="evidence-notice" role="status">Loading held documents…</p>}
      {history.state.status === "error" && (
        <div className="evidence-notice" role="status">
          Saved re-extractions and versions are unavailable: {history.state.error}
          {" "}<button type="button" className="evidence-text-button" onClick={history.retry}>Retry</button>
        </div>
      )}
      {!catalog.pending && catalog.failed > 0 && (
        <div className="evidence-notice" role="status">
          Couldn't load held documents for {countText(catalog.failed, "scheme")}.
          {" "}<button type="button" className="evidence-text-button" onClick={catalog.retry}>Retry</button>
        </div>
      )}
      <div className={inSource ? "evidence-body evidence-body-source" : "evidence-body"}>
        {!inSource && (
          <>
            <aside className="evidence-imports" aria-label="Imports">
              <h2>Imports</h2>
              <button className="evidence-import" aria-pressed={batchId === null} type="button" onClick={() => chooseBatch(null)}>
                <span className="evidence-icon"><Layers size={12} aria-hidden="true" /></span>
                <span>
                  <strong>All files</strong>
                  <small>{countText(files.length, "file")}{totalSize !== null && files.length > 0 && ` · ${evidenceSize(totalSize)}`}</small>
                </span>
              </button>
              {batches.map((batch) => {
                const inBatch = files.filter((file) => file.batchId === batch.id);
                const busy = inBatch.some((file) => busyIds.has(file.id));
                const date = busy ? "Extracting…" : evidenceDate(batch.date);
                const sub = [date, countText(inBatch.length, "file")].filter(Boolean).join(" · ");
                return (
                  <button key={batch.id} type="button" className="evidence-import" aria-pressed={batchId === batch.id} onClick={() => chooseBatch(batch.id)}>
                    <span className="evidence-icon" data-tone={batch.kind === "held" ? "accent" : undefined}>
                      {busy
                        ? <LoaderCircle size={12} className="evidence-spin" aria-hidden="true" />
                        : batch.kind === "held" ? <FileSearch size={12} aria-hidden="true" /> : <Upload size={12} aria-hidden="true" />}
                    </span>
                    <span>
                      <strong>{batch.label}</strong>
                      <small title={sub}>{sub}</small>
                    </span>
                  </button>
                );
              })}
            </aside>
            <section className="evidence-list" aria-label="Evidence files">
              <div className="evidence-filter-wrap">
                <div className="evidence-segmented" role="group" aria-label="Filter files">
                  {FILTERS.map(({ id, label }) => (
                    <button
                      type="button"
                      aria-pressed={id === filter}
                      key={id}
                      onClick={() => setFilter(id)}
                    >
                      {label} <span>{searched.filter((file) => matchesFilter(file, id)).length}</span>
                    </button>
                  ))}
                </div>
              </div>
              <div className="evidence-rows">
                {visible.map((file) => {
                  const busy = busyIds.get(file.id);
                  const { name, tone, Icon } = statusFor(file, busy);
                  const filename = evidenceFilename(file);
                  const subtitle = rowSubtitle(file, busy);
                  return (
                    <button
                      className="evidence-file"
                      key={file.id}
                      type="button"
                      aria-pressed={selected?.id === file.id}
                      title={file.kind === "version" ? undefined : "Double-click to view in source"}
                      onClick={() => setSelectedId(file.id)}
                      onDoubleClick={() => { if (file.kind !== "version") openSource(file.id); }}
                    >
                      <span className="evidence-icon"><EvidenceFileIcon file={file} size={14} /></span>
                      <span className="evidence-file-text">
                        <strong title={file.kind === "released" ? file.record.path : filename}>{filename}</strong><small title={subtitle}>{subtitle}</small>
                      </span>
                      <span className="evidence-status" data-tone={tone}>
                        <Icon size={12} className={tone === "busy" ? "evidence-spin" : undefined} aria-hidden="true" /> {name}
                      </span>
                    </button>
                  );
                })}
                {visible.length === 0 && (
                  <p className="evidence-empty">
                    {files.length > 0 ? "No files match." : catalog.pending || release.state.status === "loading" ? "Loading files…" : "No evidence files are available for this case yet."}
                  </p>
                )}
              </div>
            </section>
          </>
        )}
        {selected ? (
          <EvidenceDetail
            key={selected.id}
            file={selected}
            source={Boolean(inSource)}
            sourcePin={sourcePin}
            busy={busyIds.get(selected.id)}
            onViewSource={(pin) => openSource(selected.id, pin ?? null)}
            onBack={() => {
              setSourceId(null);
              setSourcePin(null);
            }}
            onSelectLead={(id) => {
              onClose();
              onSelectLead(id);
            }}
            onUpdate={(file, replacement) => setNotice(updateFile(file, replacement))}
            onReextract={(file) => { void reextractStored(file).then(setNotice); }}
            onNewVersion={(file, documentType, upload) => { void addStoredVersion(file, documentType, upload).then(setNotice); }}
            onNotice={setNotice}
          />
        ) : <aside className="evidence-detail evidence-empty">Select a file to inspect its source and history.</aside>}
      </div>
    </section>
  );
}

/** Keeps uploaded evidence scoped to the signed-in workbench session, including while closed. */
export function EvidenceLibrary({ open, scope, onCountChange, ...props }: EvidenceLibraryProps) {
  const data = useCaseEvidence(scope, open);
  const key = evidenceScopeKey(scope);
  const releasePending = data.release.state.status === "loading" || data.release.state.status === "error";
  const count = data.catalog.complete && !releasePending ? data.files.length : null;

  useEffect(() => {
    onCountChange(key, count);
  }, [key, count, onCountChange]);

  return open ? <EvidencePanel key={key} scope={scope} data={data} {...props} /> : null;
}
