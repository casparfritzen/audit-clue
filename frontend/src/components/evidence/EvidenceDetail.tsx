/** Evidence metadata, provenance, and case-local file actions. */
import { ArrowUpRight, Download, FileText, FileUp, RefreshCw, ScanSearch, Table2, TriangleAlert } from "lucide-react";
import { useCallback, useRef } from "react";
import { getDocumentView } from "../../api/client";
import { getReleasedRecord, releasedRecordDownload } from "../../api/releasedEvidence";
import { EVIDENCE_ACCEPT, EVIDENCE_ROLES, evidenceSize, type EvidenceField } from "../../state/caseIntake";
import { confirmedLedgerFields, evidenceFilename, isEmptyTable, type EvidenceFile } from "../../state/caseEvidence";
import { useKeyedFetch } from "../../state/useKeyedFetch";
import type { DocViewResponse } from "../../types/contract";
import { EvidenceSource } from "./EvidenceSource";

type LocalFile = Extract<EvidenceFile, { kind: "local" }>;

export type DisplayField = EvidenceField & { tag?: "Quoted" | "Read by model" | "Confirmed" };

interface EvidenceDetailProps {
  file: EvidenceFile;
  source: boolean;
  busy: boolean;
  onViewSource: () => void;
  onBack: () => void;
  onUpdate: (file: LocalFile, replacement?: File) => void;
  onSelectLead: (leadId: string) => void;
}

/** Picks a source icon for the file's known role. */
export function EvidenceFileIcon({ file, size }: { file: EvidenceFile; size: number }) {
  const isStructured = file.kind === "local"
    ? file.evidence.source?.kind === "table" || EVIDENCE_ROLES[file.evidence.role].group !== "documents"
    : file.kind === "released" ? file.record.format.startsWith("csv") : /csv|spreadsheet/.test(file.meta.content_type);
  return isStructured ? <Table2 size={size} aria-hidden="true" /> : <FileText size={size} aria-hidden="true" />;
}

/** Formats a timestamp only when an import or reading reported one. */
export function evidenceDate(date: string | null): string | null {
  if (date === null || !Number.isFinite(Date.parse(date))) return null;
  return new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short" }).format(new Date(date));
}

/** Formats only metadata actually supplied by the file or the held-document contract. */
function metadata(file: EvidenceFile): string {
  if (file.kind === "released") {
    const { format, bytes, sha256 } = file.record;
    return `${format.toUpperCase()} · ${evidenceSize(bytes)} · SHA ${sha256.slice(0, 12)}`;
  }
  if (file.kind === "local") {
    const { role, file: original, sha256 } = file.evidence;
    return [EVIDENCE_ROLES[role].label, evidenceSize(original.size), sha256 ? `SHA ${sha256.slice(0, 12)}` : null]
      .filter(Boolean).join(" · ");
  }
  const { content_type, entry_number, sha256 } = file.meta;
  return [content_type, entry_number, sha256 ? `SHA ${sha256.slice(0, 12)}` : null].filter(Boolean).join(" · ");
}

/** Uses server-rendered metadata and verified quotes as extracted values. */
function displayFields(file: EvidenceFile, doc: DocViewResponse | null): DisplayField[] {
  if (file.kind === "local") {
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

/** Renders a selected file's details or safe source, with the corresponding available actions. */
export function EvidenceDetail({ file, source, busy, onViewSource, onBack, onUpdate, onSelectLead }: EvidenceDetailProps) {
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
  const history = file.kind === "local"
    ? file.history
    : file.kind === "released"
      ? [{ action: "Released with the Final dataset", detail: file.record.path, date: null }]
      : [
        { action: "Held via PBC", date: null, detail: file.meta.entry_number },
        ...(file.reading ? [{ action: "Read", date: file.reading.date, detail: file.reading.model }] : []),
      ];
  const hasSource = file.kind !== "local" || file.evidence.source !== null;
  const remoteError = state.status === "error" ? state.error : null;

  if (source) {
    return (
      <EvidenceSource
        file={file}
        fields={fields}
        parser={parser}
        remoteDoc={state.data}
        pending={state.status === "loading"}
        error={remoteError}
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
        {file.kind === "local" && (file.evidence.status !== "extracted" || isEmptyTable(file.evidence)) && (
          <div className="evidence-detail-note" data-tone={file.evidence.status === "failed" ? "bad" : undefined}>
            <TriangleAlert size={16} aria-hidden="true" />
            <span>{busy ? "Extracting this file…" : isEmptyTable(file.evidence) ? "The file has column headers and no data rows." : file.evidence.detail}</span>
          </div>
        )}
        {file.kind === "held" && file.reading?.quotes.some((quote) => quote.verified === "model_read_image") && (
          <div className="evidence-detail-note" data-tone="warn">
            <TriangleAlert size={16} aria-hidden="true" />
            <span>The model read a quote from the image. Check it against the source.</span>
          </div>
        )}
        <div className="evidence-section">
          <div className="evidence-section-heading">
            <h3>Extracted</h3>
            {hasSource && (
              <button className="evidence-button evidence-small" type="button" onClick={onViewSource}>
                <ScanSearch size={14} aria-hidden="true" /> View in source
              </button>
            )}
          </div>
          {fields.length > 0 && (
            <dl className="evidence-fields">
              {fields.map((field, index) => (
                <div key={index}>
                  <dt>{field.label}</dt>
                  <dd>{field.value}{field.tag && <span className="evidence-field-tag" data-status={field.tag}>{field.tag}</span>}</dd>
                </div>
              ))}
            </dl>
          )}
          {fields.length === 0 && (
            <p className="evidence-quiet">
              {state.status === "loading" ? "Loading the source…" : remoteError ?? "No extracted fields are available."}
              {remoteError && <> <button type="button" className="evidence-text-button" onClick={retry}>Retry</button></>}
            </p>
          )}
        </div>
        <div className="evidence-section">
          <h3>Used in</h3>
          {file.kind === "held" && file.uses.length > 0 ? (
            file.uses.map(({ leadId, title }) => (
              <button type="button" className="evidence-use" key={leadId} onClick={() => onSelectLead(leadId)}>
                <span aria-hidden="true" /><strong>{title}</strong><ArrowUpRight size={14} aria-hidden="true" />
              </button>
            ))
          ) : <p className="evidence-quiet">No verified scheme citations are available.</p>}
        </div>
        <div className="evidence-section">
          <h3>History</h3>
          <ol className="evidence-history">
            {history.map(({ action, date, detail }, index) => (
              <li key={index}><strong>{action}</strong>{date && <time dateTime={date}> · {evidenceDate(date)}</time>}<small>{detail}</small></li>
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
            accept={EVIDENCE_ACCEPT}
            onChange={(event) => {
              const original = event.currentTarget.files?.[0];
              event.currentTarget.value = "";
              if (original) onUpdate(file, original);
            }}
          />
          <button className="evidence-button" type="button" disabled={busy} onClick={() => onUpdate(file)}>
            <RefreshCw className={busy ? "evidence-spin" : undefined} size={14} aria-hidden="true" /> Re-extract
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
          ><Download size={15} aria-hidden="true" /></button>
        </footer>
      )}
      {file.kind === "released" && (
        <footer className="evidence-actions">
          <a className="evidence-button" href={releasedRecordDownload(file.record.id)} download={name}>
            <Download size={15} aria-hidden="true" /> Download original
          </a>
        </footer>
      )}
    </aside>
  );
}
