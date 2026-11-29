/** The workbench's case-scoped evidence library, import list, and file selection. */
import {
  AlertCircle,
  Check,
  Circle,
  FileText,
  FolderOpen,
  LoaderCircle,
  Plus,
  Search,
  Upload,
  X,
} from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { EVIDENCE_ACCEPT, EVIDENCE_ROLES, evidenceSize } from "../../state/caseIntake";
import {
  evidenceFilename,
  evidenceScopeKey,
  isEmptyTable,
  useCaseEvidence,
  type EvidenceFile,
  type EvidenceScope,
} from "../../state/caseEvidence";
import { EvidenceDetail, EvidenceFileIcon, evidenceDate } from "./EvidenceDetail";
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
  model: { name: "Read by model", tone: "warn", Icon: FileText },
  failed: { name: "Couldn't be read", tone: "bad", Icon: AlertCircle },
  empty: { name: "Empty", tone: "muted", Icon: Circle },
  unprocessed: { name: "Saved", tone: "muted", Icon: Circle },
  pending: { name: "Extracting…", tone: "muted", Icon: LoaderCircle },
};

/** Filters the library by the auditor's selected scope. */
function matchesFilter(file: EvidenceFile, filter: Filter): boolean {
  if (filter === "all") return true;
  if (file.kind === "held") {
    if (filter === "review") return Boolean(file.reading?.quotes.some((quote) => quote.verified === "model_read_image"));
    return filter === "documents";
  }
  if (file.kind === "released") {
    if (filter === "review") return false;
    const structured = file.record.format.startsWith("csv");
    return filter === "records" ? structured : !structured;
  }
  if (filter === "review") return file.evidence.status !== "extracted" || isEmptyTable(file.evidence);
  const isDocument = EVIDENCE_ROLES[file.evidence.role].group === "documents";
  return filter === "documents" ? isDocument : !isDocument;
}

/** Summarizes the stored status using only known extraction and reading results. */
function statusFor(file: EvidenceFile, busy: boolean) {
  if (busy) return STATUS.pending;
  if (file.kind === "released") return STATUS.released;
  if (file.kind === "local") return isEmptyTable(file.evidence) ? STATUS.empty : STATUS[file.evidence.status];
  if (file.reading?.quotes.some((quote) => quote.verified === "model_read_image")) return STATUS.model;
  return STATUS.held;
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
  const [notice, setNotice] = useState<string | null>(null);
  const uploadRef = useRef<HTMLInputElement>(null);
  const searchRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    const previous = document.activeElement;
    searchRef.current?.focus();
    return () => {
      if (previous instanceof HTMLElement && previous.isConnected) previous.focus();
    };
  }, []);

  useEffect(() => {
    /** Closes the whole library even when its search field holds focus. */
    function onEscape(event: KeyboardEvent) {
      if (event.key === "Escape" && !event.defaultPrevented) {
        event.preventDefault();
        onClose();
      }
    }
    window.addEventListener("keydown", onEscape);
    return () => window.removeEventListener("keydown", onEscape);
  }, [onClose]);

  const { files, batches, busyIds, addFiles, updateFile, catalog, release } = data;
  const caseName = scope.kind === "imported" ? scope.caseData.client : scope.caseName;
  const phrase = query.trim().toLowerCase();
  const byBatch = batchId === null ? files : files.filter((file) => file.batchId === batchId);
  const searched = byBatch.filter((file) => [
    evidenceFilename(file),
    file.kind === "held" ? file.meta.entry_number : file.kind === "released" ? file.record.path : EVIDENCE_ROLES[file.evidence.role].label,
    file.kind === "released" ? file.record.title : "",
  ].some((value) => value.toLowerCase().includes(phrase)));
  const visible = searched.filter((file) => matchesFilter(file, filter));
  const inSource = files.find((file) => file.id === sourceId);
  const selected = inSource ?? visible.find((file) => file.id === selectedId) ?? visible[0] ?? null;

  /** Filters to an import and returns to the file list. */
  function chooseBatch(id: string | null) {
    setBatchId(id);
    setSelectedId(null);
    setSourceId(null);
  }

  /** Opens one selected file in its safe source view. */
  function openSource(id: string) {
    setSelectedId(id);
    setSourceId(id);
  }

  return (
    <section className="evidence-panel" role="dialog" aria-label="Evidence">
      <header className="evidence-header">
        <div className="evidence-title-group">
          <h1>Evidence</h1>
          <span title={caseName}>{caseName} · {countText(files.length, "file")} · {countText(batches.length, "import")}</span>
        </div>
        <label className="evidence-search">
          <Search size={15} aria-hidden="true" />
          <input
            ref={searchRef}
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
          accept={EVIDENCE_ACCEPT}
          onChange={(event) => {
            const selectedFiles = Array.from(event.currentTarget.files ?? []);
            event.currentTarget.value = "";
            if (selectedFiles.length === 0) return;
            setNotice(addFiles(selectedFiles));
            setQuery("");
            setFilter("all");
            chooseBatch(null);
          }}
        />
        <button type="button" className="evidence-button evidence-primary" onClick={() => uploadRef.current?.click()}>
          <Plus size={15} aria-hidden="true" /> Add files
        </button>
        <button type="button" className="evidence-button evidence-close" aria-label="Close evidence" title="Close evidence" onClick={onClose}>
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
                <span className="evidence-icon"><FolderOpen size={13} aria-hidden="true" /></span>
                <span><strong>All files</strong><small>{countText(files.length, "file")}</small></span>
              </button>
              {batches.map((batch) => {
                const size = files.filter((file) => file.batchId === batch.id).length;
                const date = evidenceDate(batch.date);
                return (
                  <button key={batch.id} type="button" className="evidence-import" aria-pressed={batchId === batch.id} onClick={() => chooseBatch(batch.id)}>
                    <span className="evidence-icon" data-tone={batch.kind === "held" ? "accent" : undefined}>
                      {batch.kind === "upload" ? <Upload size={13} aria-hidden="true" /> : <FileText size={13} aria-hidden="true" />}
                    </span>
                    <span>
                      <strong title={batch.label}>{batch.label}</strong>
                      <small title={[date, countText(size, "file")].filter(Boolean).join(" · ")}>
                        {date && `${date} · `}{countText(size, "file")}
                      </small>
                    </span>
                  </button>
                );
              })}
            </aside>
            <section className="evidence-list" aria-label="Evidence files">
              <div className="evidence-filter-wrap">
                <div className="evidence-filters" role="group" aria-label="Filter files">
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
                  const { name, tone, Icon } = statusFor(file, busyIds.has(file.id));
                  const filename = evidenceFilename(file);
                  const subtitle = file.kind === "held"
                    ? `${file.meta.entry_number} · PBC document`
                    : file.kind === "released"
                      ? `[${file.record.format.toUpperCase()}] ${file.record.title || file.record.path}`
                      : `${EVIDENCE_ROLES[file.evidence.role].label} · ${evidenceSize(file.evidence.file.size)}`;
                  return (
                    <button
                      className="evidence-file"
                      key={file.id}
                      type="button"
                      aria-pressed={selected?.id === file.id}
                      onClick={() => setSelectedId(file.id)}
                      onDoubleClick={() => openSource(file.id)}
                    >
                      <span className="evidence-icon"><EvidenceFileIcon file={file} size={15} /></span>
                      <span className="evidence-file-text">
                        <strong title={file.kind === "released" ? file.record.path : filename}>{filename}</strong><small title={subtitle}>{subtitle}</small>
                      </span>
                      <span className="evidence-status" data-tone={tone}>
                        <Icon size={12} className={busyIds.has(file.id) ? "evidence-spin" : undefined} aria-hidden="true" /> {name}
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
            busy={busyIds.has(selected.id)}
            onViewSource={() => openSource(selected.id)}
            onBack={() => setSourceId(null)}
            onSelectLead={(id) => {
              onClose();
              onSelectLead(id);
            }}
            onUpdate={(file, replacement) => setNotice(updateFile(file, replacement))}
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
