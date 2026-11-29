/** Evidence metadata, provenance, and case-local file actions. */
import {
  ArrowLeft,
  ArrowUpRight,
  CircleAlert,
  CircleMinus,
  Download,
  FileCode,
  FileText,
  FileUp,
  Image as ImageIcon,
  Info,
  Mail,
  RefreshCw,
  ScanSearch,
  ScanText,
  Sheet,
  Table2,
} from "lucide-react";
import { useCallback, useRef, useState } from "react";
import { getDocumentView } from "../../api/client";
import { INTAKE_FILE_ACCEPT, type IntakeDocument } from "../../api/intake";
import { getReleasedRecord, releasedRecordDownload } from "../../api/releasedEvidence";
import { EVIDENCE_ACCEPT, EVIDENCE_ROLES, evidenceExtension, evidenceSize, wasReadByModel, type EvidenceField } from "../../state/caseIntake";
import { confirmedLedgerFields, evidenceFilename, isEmptyTable, type EvidenceFile, type EvidenceHistory } from "../../state/caseEvidence";
import { useKeyedFetch } from "../../state/useKeyedFetch";
import type { DocViewResponse } from "../../types/contract";
import { IntakeDocumentView } from "../intake/IntakeDocumentView";
import { EvidenceSource } from "./EvidenceSource";

type LocalFile = Extract<EvidenceFile, { kind: "local" }>;

export type DisplayField = EvidenceField & { tag?: "Quoted" | "Read by model" | "Confirmed" };

interface EvidenceDetailProps {
  file: EvidenceFile;
  source: boolean;
  sourcePin: string | null;
  busy: boolean;
  onViewSource: (pin?: string) => void;
  onBack: () => void;
  onUpdate: (file: LocalFile, replacement?: File) => void;
  onSelectLead: (leadId: string) => void;
}

/** Picks a source icon from the file's known role, release format, or extension. */
export function EvidenceFileIcon({ file, size }: { file: EvidenceFile; size: number }) {
  if (file.kind === "local" && file.evidence.role === "ledger") return <Sheet size={size} aria-hidden="true" />;
  const structured = file.kind === "local"
    ? file.evidence.source?.kind === "table" || EVIDENCE_ROLES[file.evidence.role].group !== "documents"
    : file.kind === "released" ? file.record.format.startsWith("csv") : /csv|spreadsheet/.test(file.meta.content_type);
  if (structured) return <Table2 size={size} aria-hidden="true" />;
  const ext = evidenceExtension(evidenceFilename(file));
  const type = file.kind === "held" ? file.meta.content_type : "";
  if (/^(jpe?g|png)$/.test(ext) || type.startsWith("image/")) return <ImageIcon size={size} aria-hidden="true" />;
  if (/^(eml|msg)$/.test(ext) || type === "message/rfc822") return <Mail size={size} aria-hidden="true" />;
  if (/^html?$/.test(ext) || type === "text/html") return <FileCode size={size} aria-hidden="true" />;
  return <FileText size={size} aria-hidden="true" />;
}

/** Formats a reported timestamp as "29 Nov, 13:10"; unknown or invalid times stay blank. */
export function evidenceDate(date: string | null): string | null {
  if (date === null || !Number.isFinite(Date.parse(date))) return null;
  const value = new Date(date);
  const day = new Intl.DateTimeFormat("en-GB", { day: "numeric", month: "short" }).format(value);
  const time = new Intl.DateTimeFormat("en-GB", { hour: "2-digit", minute: "2-digit" }).format(value);
  return `${day}, ${time}`;
}

/** Formats a reported timestamp as "29 Nov" for a file row. */
export function evidenceDay(date: string | null): string | null {
  if (date === null || !Number.isFinite(Date.parse(date))) return null;
  return new Intl.DateTimeFormat("en-GB", { day: "numeric", month: "short" }).format(new Date(date));
}

/** Shortens a reported SHA-256 to the eight characters shown beside type and size. */
function shortSha(sha256: string | null | undefined): string | null {
  return sha256 ? `sha ${sha256.slice(0, 8)}` : null;
}

/** Formats "type · size · sha" using only metadata the file or the held-document contract supplied. */
function metadata(file: EvidenceFile): string {
  if (file.kind === "released") {
    const { format, bytes, sha256 } = file.record;
    return [format.toUpperCase(), evidenceSize(bytes), shortSha(sha256)].filter(Boolean).join(" · ");
  }
  if (file.kind === "local") {
    const { role, file: original, sha256 } = file.evidence;
    return [EVIDENCE_ROLES[role].label, evidenceSize(original.size), shortSha(sha256)].filter(Boolean).join(" · ");
  }
  const { content_type, entry_number, sha256 } = file.meta;
  return [content_type, entry_number, shortSha(sha256)].filter(Boolean).join(" · ");
}

type NoteTone = "warn" | "bad" | "muted";

/** Picks the banner for a file that a model read, that failed, that was empty, or that was not extracted. */
function noteFor(file: EvidenceFile, busy: boolean): { tone: NoteTone; text: string } | null {
  if (busy) return null;
  const modelRead = file.kind === "local"
    ? file.evidence.status === "extracted" && wasReadByModel(file.evidence)
    : file.kind === "held" && Boolean(file.reading?.quotes.some((quote) => quote.verified === "model_read_image"));
  if (modelRead) {
    return { tone: "warn", text: "No text layer, so a model read this file. Check low-confidence fields against the image before citing them." };
  }
  if (file.kind !== "local") return null;
  if (file.evidence.status === "failed") {
    return { tone: "bad", text: "Nothing could be extracted from this file. Upload a clearer version to include it." };
  }
  if (isEmptyTable(file.evidence)) {
    return { tone: "muted", text: "The file parsed, but there was nothing in it. Request it again if you expected entries." };
  }
  return file.evidence.status === "unprocessed" ? { tone: "muted", text: file.evidence.detail } : null;
}

const NOTE_ICON = { warn: ScanText, bad: CircleAlert, muted: CircleMinus } as const;

/** Uses server-rendered metadata and verified quotes as extracted values. */
function displayFields(file: EvidenceFile, doc: DocViewResponse | null): DisplayField[] {
  if (file.kind === "local") {
    if (file.evidence.status === "failed") {
      return [{ label: "Status", value: "Couldn't be read" }, { label: "Reason", value: file.evidence.detail || "No readable content" }];
    }
    const confirmed = new Set(confirmedLedgerFields(file.evidence));
    return file.evidence.fields.map((field) => confirmed.has(field) ? { ...field, tag: "Confirmed" } : field);
  }
  if (!doc) return [];
  const { view } = doc;
  const metadataFields: DisplayField[] = view.kind === "table"
    ? view.meta.map(([label, value]) => ({ label, value }))
    : [];
  if (file.kind === "released") {
    if (view.kind === "table") {
      return [...metadataFields, ...view.columns.map((value, index) => ({ label: `Column ${index + 1}`, value }))];
    }
    if (view.kind === "image") return [{ label: "Pages", value: String(view.pages.length) }];
    return [{ label: "Title", value: file.record.title || evidenceFilename(file) }];
  }
  const quotes: DisplayField[] = file.reading?.quotes.flatMap((quote) => {
    if (quote.verified === "not_found") return [];
    return [{ label: "Quote", value: quote.text, tag: quote.verified === "text_match" ? "Quoted" : "Read by model" }];
  }) ?? [];
  return [...metadataFields, ...quotes];
}

/** Downloads the operator's exact original file from its temporary object URL. */
function downloadOriginal(file: File) {
  const url = URL.createObjectURL(file);
  const link = document.createElement("a");
  link.href = url;
  link.download = file.name;
  link.click();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}

/** Opens the saved evidence and its review in the evidence library's full-width detail area. */
function ConnectedEvidenceView({ document, onBack }: { document: IntakeDocument; onBack: () => void }) {
  const [page, setPage] = useState<number>();
  return (
    <section aria-label="Connected extraction" className="min-h-0 overflow-y-auto p-3">
      <button className="evidence-button evidence-small mb-3" type="button" onClick={onBack}>
        <ArrowLeft size={14} aria-hidden="true" /> Back to files
      </button>
      <IntakeDocumentView documentId={document.document_id} selectedPage={page} onSelectPage={setPage} />
    </section>
  );
}

/** Lists history newest first, with a live entry while the file is in the extraction pipeline. */
function historyFor(file: EvidenceFile, busy: boolean): Array<EvidenceHistory & { live?: boolean }> {
  const past: EvidenceHistory[] = file.kind === "local"
    ? file.history
    : file.kind === "released"
      ? [{ action: "Released with the Final dataset", detail: file.record.path, date: null }]
      : [
        { action: "Pulled via PBC request", date: null, detail: file.meta.entry_number },
        ...(file.reading ? [{ action: "Read", date: file.reading.date, detail: file.reading.model }] : []),
      ];
  const live = busy && file.kind === "local"
    ? [{
      action: file.history.length > 1 ? "Re-extracting" : "Extracting",
      date: null,
      detail: file.history.length > 1 ? "Running the parser again on the original file" : "Reading and extracting",
      live: true,
    }]
    : [];
  return [...past, ...live].reverse();
}

/** Renders a selected file's details or safe source, with the corresponding available actions. */
export function EvidenceDetail({ file, source, sourcePin, busy, onViewSource, onBack, onUpdate, onSelectLead }: EvidenceDetailProps) {
  const replacementRef = useRef<HTMLInputElement>(null);
  const cache = useRef(new Map<string, DocViewResponse>());
  const heldDataset = file.kind === "held" ? file.dataset : null;
  const heldId = file.kind === "held" ? file.meta.document_id : null;
  const releasedId = file.kind === "released" ? file.record.id : null;
  const load = useCallback(() => {
    if (releasedId !== null) return getReleasedRecord(releasedId);
    if (heldDataset === null || heldId === null) return Promise.reject(new Error("A held document was not selected."));
    return getDocumentView(heldDataset, heldId);
  }, [heldDataset, heldId, releasedId]);
  const { state, retry } = useKeyedFetch(cache.current, file.kind === "local" ? null : file.id, load);

  const name = evidenceFilename(file);
  const fields = displayFields(file, state.data);
  const parser = file.kind === "local" ? file.evidence.parser
    : state.data && file.kind === "released" ? { table: "CSV reader", text: "HTML text extraction", image: "PDF rasterizer" }[state.data.view.kind]
      : state.data ? "Cortea document view" : null;
  const history = historyFor(file, busy);
  const connected = file.kind === "local" ? file.evidence.intakeDocument : undefined;
  const hasSource = file.kind !== "local" || file.evidence.source !== null;
  const remoteError = state.status === "error" ? state.error : null;
  const note = noteFor(file, busy);
  const NoteIcon = note ? NOTE_ICON[note.tone] : Info;
  const uses = file.kind === "held" ? file.uses : [];

  if (source && connected) {
    return <ConnectedEvidenceView key={connected.document_id} document={connected} onBack={onBack} />;
  }
  if (source) {
    return (
      <EvidenceSource
        file={file}
        fields={fields}
        parser={parser}
        remoteDoc={state.data}
        pending={state.status === "loading"}
        error={remoteError}
        initialPin={sourcePin}
        onRetry={retry}
        onBack={onBack}
      />
    );
  }

  return (
    <aside className="evidence-detail" aria-label="Selected file details">
      <div className="evidence-detail-scroll">
        <div className="evidence-file-heading">
          <span className="evidence-icon"><EvidenceFileIcon file={file} size={18} /></span>
          <div>
            <h2>{name}</h2>
            <p>{metadata(file)}</p>
            {file.kind === "released" && file.record.title && file.record.title !== name && <p>{file.record.title}</p>}
          </div>
        </div>
        {note && (
          <div className="evidence-detail-note" data-tone={note.tone}>
            <NoteIcon size={15} aria-hidden="true" />
            <span>{note.text}</span>
          </div>
        )}
        <div className="evidence-section">
          <div className="evidence-section-heading">
            <h3>Extracted</h3>
            {hasSource && (
              <button className="evidence-button evidence-small" type="button" onClick={() => onViewSource()}>
                <ScanSearch size={13} aria-hidden="true" /> {connected ? "Review extraction" : "View in source"}
              </button>
            )}
          </div>
          {busy ? (
            <dl className="evidence-fields">
              <div><dt>Status</dt><dd>Extracting…</dd></div>
            </dl>
          ) : fields.length > 0 ? (
            <dl className="evidence-fields">
              {fields.map((field, index) => {
                const content = (
                  <>
                    <dt>{field.label}</dt>
                    <dd>{field.value}{field.tag && <span className="evidence-field-tag" data-status={field.tag}>{field.tag}</span>}</dd>
                  </>
                );
                return hasSource && !connected ? (
                  <div
                    key={index}
                    role="button"
                    tabIndex={0}
                    className="evidence-field-link"
                    title="Show in source"
                    onClick={() => onViewSource(`val:${field.value}`)}
                    onKeyDown={(event) => {
                      if (event.key !== "Enter" && event.key !== " ") return;
                      event.preventDefault();
                      onViewSource(`val:${field.value}`);
                    }}
                  >{content}</div>
                ) : <div key={index}>{content}</div>;
              })}
            </dl>
          ) : (
            <p className="evidence-quiet">
              {state.status === "loading" ? "Loading the source…" : remoteError ?? "No extracted fields are available."}
              {remoteError && <> <button type="button" className="evidence-text-button" onClick={retry}>Retry</button></>}
            </p>
          )}
        </div>
        <div className="evidence-section">
          <h3>Used in</h3>
          {uses.length > 0 ? (
            uses.map(({ leadId, title }) => (
              <button type="button" className="evidence-use" key={leadId} onClick={() => onSelectLead(leadId)}>
                <span aria-hidden="true" /><strong title={title}>{title}</strong><ArrowUpRight size={14} aria-hidden="true" />
              </button>
            ))
          ) : <p className="evidence-quiet">Not cited by any scheme yet.</p>}
        </div>
        <div className="evidence-section">
          <h3>History</h3>
          <ol className="evidence-history">
            {history.map(({ action, date, detail, live }, index) => (
              <li key={index} data-state={live ? "live" : index === 0 ? "latest" : undefined}>
                <span className="evidence-history-rail" aria-hidden="true"><i /></span>
                <div>
                  <p><strong>{action}</strong>{date && <> <time dateTime={date}>· {evidenceDate(date)}</time></>}</p>
                  {detail && <small>{detail}</small>}
                </div>
              </li>
            ))}
          </ol>
        </div>
      </div>
      {file.kind === "local" && (
        <footer className="evidence-actions">
          <input
            type="file"
            hidden
            ref={replacementRef}
            accept={file.evidence.intakeType ? INTAKE_FILE_ACCEPT : EVIDENCE_ACCEPT}
            onChange={(event) => {
              const original = event.currentTarget.files?.[0];
              event.currentTarget.value = "";
              if (original) onUpdate(file, original);
            }}
          />
          <button className="evidence-button" type="button" disabled={busy} onClick={() => onUpdate(file)}>
            <RefreshCw className={busy ? "evidence-spin" : undefined} size={14} aria-hidden="true" /> {!busy ? "Re-extract" : file.history.length > 1 ? "Re-extracting…" : "Extracting…"}
          </button>
          <button className="evidence-button" type="button" disabled={busy} onClick={() => replacementRef.current?.click()}>
            <FileUp size={14} aria-hidden="true" /> New version
          </button>
          <button
            className="evidence-button evidence-download"
            type="button"
            title="Download original"
            aria-label="Download original"
            onClick={() => downloadOriginal(file.evidence.file)}
          ><Download size={14} aria-hidden="true" /></button>
        </footer>
      )}
      {file.kind === "released" && (
        <footer className="evidence-actions">
          <a className="evidence-button" href={releasedRecordDownload(file.record.id)} download={name}>
            <Download size={14} aria-hidden="true" /> Download original
          </a>
        </footer>
      )}
    </aside>
  );
}
