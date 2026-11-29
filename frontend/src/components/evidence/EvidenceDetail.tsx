/**
 * Evidence metadata, provenance, and file actions.
 * Session uploads re-extract in the browser. Held PBC documents and released records re-extract,
 * take a new version and download through the server (`api/evidenceActions.ts`, 0 PBC units).
 */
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
  LoaderCircle,
  Mail,
  RefreshCw,
  ScanSearch,
  ScanText,
  Sheet,
  Table2,
} from "lucide-react";
import { useCallback, useRef, useState } from "react";
import { getDocumentView } from "../../api/client";
import { downloadEvidence, heldDownloadPath, versionSourcePath, type EvidenceEvent } from "../../api/evidenceActions";
import {
  DOCUMENT_TYPE_LABEL,
  DOCUMENT_TYPES,
  INTAKE_FILE_ACCEPT,
  intakeMediaLabel,
  isStructuredIntakeMedia,
  type IntakeDocument,
  type IntakeDocumentType,
} from "../../api/intake";
import { getReleasedRecord, releasedRecordDownload } from "../../api/releasedEvidence";
import { EVIDENCE_ACCEPT, EVIDENCE_ROLES, evidenceExtension, evidenceSize, wasReadByModel, type EvidenceField } from "../../state/caseIntake";
import {
  confirmedLedgerFields,
  evidenceFilename,
  isEmptyTable,
  type BusyAction,
  type EvidenceFile,
  type EvidenceHistory,
  type StoredEvidenceFile,
} from "../../state/caseEvidence";
import { useKeyedFetch } from "../../state/useKeyedFetch";
import type { DocViewResponse } from "../../types/contract";
import { IntakeDocumentView } from "../intake/IntakeDocumentView";
import { EvidenceSource } from "./EvidenceSource";
import { heldViewFields, heldViewParser } from "./heldViewFields";

type LocalFile = Extract<EvidenceFile, { kind: "local" }>;
type VersionFile = Extract<EvidenceFile, { kind: "version" }>;

export type DisplayField = EvidenceField & { tag?: "Quoted" | "Read by model" | "Confirmed" };

interface EvidenceDetailProps {
  file: EvidenceFile;
  source: boolean;
  sourcePin: string | null;
  busy: BusyAction | undefined;
  onViewSource: (pin?: string) => void;
  onBack: () => void;
  onUpdate: (file: LocalFile, replacement?: File) => void;
  onReextract: (file: StoredEvidenceFile) => void;
  onNewVersion: (file: StoredEvidenceFile, documentType: IntakeDocumentType, upload: File) => void;
  onNotice: (notice: string | null) => void;
  onSelectLead: (leadId: string) => void;
}

/** The newest server re-extraction of a held or released file, if any. */
function latestReextract(file: EvidenceFile): EvidenceEvent | null {
  if (file.kind !== "held" && file.kind !== "released") return null;
  return file.events.filter((event) => event.action === "re_extracted").at(-1) ?? null;
}

/** Reports whether a stored version's fields came from a model. */
function versionByModel(file: VersionFile): boolean {
  return file.document.model_version !== "deterministic";
}

/** Picks a source icon from the file's known role, release format, or extension. */
export function EvidenceFileIcon({ file, size }: { file: EvidenceFile; size: number }) {
  if (file.kind === "version") {
    if (isStructuredIntakeMedia(file.document.media_type)) return <Table2 size={size} aria-hidden="true" />;
    return file.document.media_type.startsWith("image/") ? <ImageIcon size={size} aria-hidden="true" /> : <FileText size={size} aria-hidden="true" />;
  }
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
  if (file.kind === "version") {
    const { document_type, media_type } = file.document;
    return [DOCUMENT_TYPE_LABEL[document_type], intakeMediaLabel(media_type), shortSha(file.event.source_sha256)].filter(Boolean).join(" · ");
  }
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
  if (file.kind === "version") {
    return versionByModel(file)
      ? { tone: "warn", text: `${file.document.model_version} read this version. Check its fields against the source before citing them.` }
      : null;
  }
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
  if (file.kind === "version") {
    return file.document.fields.flatMap(({ key, value, citation }): DisplayField[] => value === null ? [] : [{
      label: key.replace(/_/g, " "),
      value: String(value),
      tag: citation === null ? undefined : citation.verification === "visual_review" ? "Read by model" : "Quoted",
    }]);
  }
  const reextracted = latestReextract(file);
  if (reextracted) {
    const quotes: DisplayField[] = file.kind === "held" ? heldQuotes(file) : [];
    return [...reextracted.fields, ...quotes];
  }
  if (!doc) return [];
  const { view } = doc;
  if (file.kind === "released") {
    if (view.kind === "table") {
      return [
        ...view.meta.map(([label, value]) => ({ label, value })),
        ...view.columns.map((value, index) => ({ label: `Column ${index + 1}`, value })),
      ];
    }
    if (view.kind === "image") return [{ label: "Pages", value: String(view.pages.length) }];
    return [{ label: "Title", value: file.record.title || evidenceFilename(file) }];
  }
  return [...heldViewFields(file.meta, view), ...heldQuotes(file)];
}

/** The lead reading's located quotes from a held document. */
function heldQuotes(file: Extract<EvidenceFile, { kind: "held" }>): DisplayField[] {
  return file.reading?.quotes.flatMap((quote): DisplayField[] => {
    if (quote.verified === "not_found") return [];
    return [{ label: "Quote", value: quote.text, tag: quote.verified === "text_match" ? "Quoted" : "Read by model" }];
  }) ?? [];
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

/** Names one server-recorded action as a history entry with its time and parser or model. */
function eventHistory(event: EvidenceEvent): EvidenceHistory {
  if (event.action === "re_extracted") return { action: "Re-extracted", date: event.at, detail: event.parser };
  return {
    action: "New version",
    date: event.at,
    detail: [event.version?.filename, event.model ?? event.parser].filter(Boolean).join(" · "),
  };
}

/** Orders undated provenance first, then dated events oldest to newest. */
function byDate(items: EvidenceHistory[]): EvidenceHistory[] {
  const undated = items.filter((item) => item.date === null);
  const dated = items.filter((item) => item.date !== null).sort((a, b) => (a.date ?? "").localeCompare(b.date ?? ""));
  return [...undated, ...dated];
}

/** Lists history newest first, with a live entry while the file is in the extraction pipeline. */
function historyFor(file: EvidenceFile, busy: BusyAction | undefined): Array<EvidenceHistory & { live?: boolean }> {
  let past: EvidenceHistory[];
  if (file.kind === "local") past = file.history;
  else if (file.kind === "version") {
    past = [
      { action: "Uploaded", date: file.event.at, detail: `New version of ${file.originalName}` },
      { action: versionByModel(file) ? "Read by model" : "Extracted", date: file.event.at, detail: [file.event.parser, file.event.model].filter(Boolean).join(" · ") },
    ];
  } else if (file.kind === "released") {
    past = byDate([{ action: "Released with the Final dataset", detail: file.record.path, date: null }, ...file.events.map(eventHistory)]);
  } else {
    past = byDate([
      { action: "Pulled via PBC request", date: null, detail: file.meta.entry_number },
      ...(file.reading ? [{ action: "Read", date: file.reading.date, detail: file.reading.model }] : []),
      ...file.events.map(eventHistory),
    ]);
  }
  let live: Array<EvidenceHistory & { live: true }> = [];
  if (busy && file.kind === "local") {
    live = [{
      action: file.history.length > 1 ? "Re-extracting" : "Extracting",
      date: null,
      detail: file.history.length > 1 ? "Running the parser again on the original file" : "Reading and extracting",
      live: true,
    }];
  } else if (busy && file.kind !== "version") {
    live = [busy === "version"
      ? { action: "Extracting new version", date: null, detail: "Hydrogen intake", live: true }
      : { action: "Re-extracting", date: null, detail: file.kind === "held" && file.reading ? "Parsing the stored original, then reading the lead again" : "Parsing the stored original again", live: true }];
  }
  return [...past, ...live].reverse();
}

/** Asks which intake schema a chosen replacement uses before it is sent. */
function VersionTypeChoice({ upload, onChoose, onCancel }: {
  upload: File;
  onChoose: (documentType: IntakeDocumentType) => void;
  onCancel: () => void;
}) {
  return (
    <div className="evidence-version-choice" role="group" aria-label="New version document type">
      <span title={upload.name}>Extract <strong>{upload.name}</strong> as</span>
      {DOCUMENT_TYPES.map((type) => (
        <button key={type} className="evidence-button evidence-small" type="button" onClick={() => onChoose(type)}>
          {DOCUMENT_TYPE_LABEL[type]}
        </button>
      ))}
      <button className="evidence-text-button" type="button" onClick={onCancel}>Cancel</button>
    </div>
  );
}

/** Saves a server download and reports a stand-in representation or an error in the library notice. */
function DownloadButton({ path, name, onNotice }: { path: string; name: string; onNotice: (notice: string | null) => void }) {
  const [pending, setPending] = useState(false);
  return (
    <button
      className="evidence-button evidence-download"
      type="button"
      title="Download original"
      aria-label="Download original"
      disabled={pending}
      onClick={() => {
        setPending(true);
        downloadEvidence(path, name)
          .then((representation) => onNotice(representation === "extracted-text"
            ? "The server does not hold this document's original bytes, so the download is its stored extracted text (.txt)."
            : null))
          .catch((err: unknown) => onNotice(err instanceof Error ? err.message : "Download failed."))
          .finally(() => setPending(false));
      }}
    >{pending ? <LoaderCircle className="evidence-spin" size={14} aria-hidden="true" /> : <Download size={14} aria-hidden="true" />}</button>
  );
}

/** Renders a selected file's details or safe source, with the corresponding available actions. */
export function EvidenceDetail({
  file, source, sourcePin, busy, onViewSource, onBack, onUpdate, onReextract, onNewVersion, onNotice, onSelectLead,
}: EvidenceDetailProps) {
  const replacementRef = useRef<HTMLInputElement>(null);
  const [pendingVersion, setPendingVersion] = useState<File | null>(null);
  const cache = useRef(new Map<string, DocViewResponse>());
  const heldDataset = file.kind === "held" ? file.dataset : null;
  const heldId = file.kind === "held" ? file.meta.document_id : null;
  const releasedId = file.kind === "released" ? file.record.id : null;
  const load = useCallback(() => {
    if (releasedId !== null) return getReleasedRecord(releasedId);
    if (heldDataset === null || heldId === null) return Promise.reject(new Error("A held document was not selected."));
    return getDocumentView(heldDataset, heldId);
  }, [heldDataset, heldId, releasedId]);
  // A re-extraction re-renders held PDF pages, so the view is fetched again under a new key.
  const reextracted = latestReextract(file);
  const viewKey = file.kind === "local" || file.kind === "version" ? null : `${file.id}:${reextracted?.event_id ?? "release"}`;
  const { state, retry } = useKeyedFetch(cache.current, viewKey, load);

  const name = evidenceFilename(file);
  const fields = displayFields(file, state.data);
  const parser = file.kind === "local" ? file.evidence.parser
    : file.kind === "version" ? [file.event.parser, file.event.model].filter(Boolean).join(" · ")
      : reextracted ? reextracted.parser
        : state.data && file.kind === "released" ? { table: "CSV reader", text: "HTML text extraction", image: "PDF rasterizer" }[state.data.view.kind]
          : state.data && file.kind === "held" ? heldViewParser(file.meta, state.data.view) : null;
  const history = historyFor(file, busy);
  const connected = file.kind === "local" ? file.evidence.intakeDocument : undefined;
  const hasSource = file.kind === "local" ? file.evidence.source !== null : file.kind !== "version";
  const remoteError = state.status === "error" ? state.error : null;
  const note = noteFor(file, Boolean(busy));
  const NoteIcon = note ? NOTE_ICON[note.tone] : Info;
  const uses = file.kind === "held" ? file.uses : [];

  if (source && connected) {
    return <ConnectedEvidenceView key={connected.document_id} document={connected} onBack={onBack} />;
  }
  if (source && file.kind !== "version") {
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
                return hasSource && !connected && !busy ? (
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
          <button className="evidence-button" type="button" disabled={Boolean(busy)} onClick={() => onUpdate(file)}>
            <RefreshCw className={busy ? "evidence-spin" : undefined} size={14} aria-hidden="true" /> {!busy ? "Re-extract" : file.history.length > 1 ? "Re-extracting…" : "Extracting…"}
          </button>
          <button className="evidence-button" type="button" disabled={Boolean(busy)} onClick={() => replacementRef.current?.click()}>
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
      {(file.kind === "held" || file.kind === "released") && (
        <footer className="evidence-actions">
          <input
            type="file"
            hidden
            ref={replacementRef}
            accept={INTAKE_FILE_ACCEPT}
            onChange={(event) => {
              const upload = event.currentTarget.files?.[0];
              event.currentTarget.value = "";
              if (upload) setPendingVersion(upload);
            }}
          />
          {pendingVersion && !busy && (
            <VersionTypeChoice
              upload={pendingVersion}
              onCancel={() => setPendingVersion(null)}
              onChoose={(documentType) => {
                setPendingVersion(null);
                onNewVersion(file, documentType, pendingVersion);
              }}
            />
          )}
          <button className="evidence-button" type="button" disabled={Boolean(busy)} onClick={() => onReextract(file)}>
            <RefreshCw className={busy === "re-extract" ? "evidence-spin" : undefined} size={14} aria-hidden="true" /> {busy === "re-extract" ? "Re-extracting…" : "Re-extract"}
          </button>
          <button className="evidence-button" type="button" disabled={Boolean(busy)} onClick={() => replacementRef.current?.click()}>
            {busy === "version" ? <LoaderCircle className="evidence-spin" size={14} aria-hidden="true" /> : <FileUp size={14} aria-hidden="true" />}
            {busy === "version" ? " Extracting…" : " New version"}
          </button>
          {file.kind === "released" ? (
            <a
              className="evidence-button evidence-download"
              href={releasedRecordDownload(file.record.id)}
              download={name}
              title="Download original"
              aria-label="Download original"
            ><Download size={14} aria-hidden="true" /></a>
          ) : <DownloadButton path={heldDownloadPath(file.dataset, file.meta.document_id)} name={name} onNotice={onNotice} />}
        </footer>
      )}
      {file.kind === "version" && (
        <footer className="evidence-actions">
          <DownloadButton path={versionSourcePath(file.dataset, file.document.document_id)} name={name} onNotice={onNotice} />
        </footer>
      )}
    </aside>
  );
}
