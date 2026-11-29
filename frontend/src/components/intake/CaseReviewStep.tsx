/**
 * New case step 4: four measured stat cells, the "Needs your attention" cards (ledger column
 * confirmation, unreadable files, files read by model) and the "Schemes found" lanes.
 * When the server mined the case, the summary shows the scheme count from that scan; otherwise every
 * lane shows 0 and the note says why, the same as the workbench sidebar.
 */
import { Check, Circle, CircleAlert, Columns3, FileText, Minus, ScanText, X } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import {
  LEDGER_FIELDS, normalizedColumn, wasReadByModel,
  type ImportedCase, type ImportedEvidence,
} from "../../state/caseIntake";
import type { MiningState } from "../../state/caseMining";
import { formatElapsed } from "./CaseExtractionStep";
import { IntakeDocumentView } from "./IntakeDocumentView";

interface LedgerMapping {
  key: string;
  fileId: string;
  target: (typeof LEDGER_FIELDS)[number]["target"];
  fileName: string;
  columns: string[];
  sample: string[];
  suggestion: number;
  /** True when exactly one header equals the expected field name; it starts confirmed. */
  exact: boolean;
}

export type MappingSelections = Record<string, { column: number; confirmed: boolean }>;

/** Same dots as the sidebar lanes, shown with 0 counts when the case was not mined. */
const LANES = [
  { label: "Ready to draft", tone: "ready" },
  { label: "Needs review", tone: "review" },
  { label: "Needs documents", tone: "documents" },
] as const;

interface CaseReviewProps {
  details: Pick<ImportedCase, "client" | "fye" | "currency">;
  files: readonly ImportedEvidence[];
  elapsed: number;
  mappings: readonly LedgerMapping[];
  selections: MappingSelections;
  onEditEvidence: () => void;
  onSkipFile: (id: string) => void;
  onSelection: (key: string, column: number, confirmed: boolean) => void;
  mining: MiningState;
}

/** Finds the required ledger mappings from files with usable source rows. */
export function buildLedgerMappings(files: readonly ImportedEvidence[]): LedgerMapping[] {
  return files.flatMap((file) => {
    if (file.role !== "ledger" || file.source?.kind !== "table" || file.source.rows.length === 0) return [];
    const { headers: columns, rows: [sample] } = file.source;
    return LEDGER_FIELDS.map(({ target, aliases }) => {
      const matching = columns.map((column, index) => ({ normalized: normalizedColumn(column), index }));
      const exact = matching.filter(({ normalized }) => normalized === normalizedColumn(target));
      const alternative = matching.filter(({ normalized }) => aliases.some((alias) => alias === normalized));
      const suggestion = exact.length === 1 ? exact[0].index : alternative.length === 1 ? alternative[0].index : -1;
      return {
        key: `${file.id}:${target}`, fileId: file.id, fileName: file.file.name, target, columns, sample, suggestion,
        exact: exact.length === 1,
      };
    });
  });
}

/** Returns the operator's choice for a mapping, defaulting to the suggestion (confirmed when exact). */
export function selectionFor(mapping: LedgerMapping, selections: MappingSelections): { column: number; confirmed: boolean } {
  return selections[mapping.key] ?? { column: mapping.suggestion, confirmed: mapping.exact };
}

/** Enforces completed mappings and prevents one column from fulfilling distinct ledger roles. */
export function canOpenCase(mappings: readonly LedgerMapping[], selections: MappingSelections): boolean {
  if (!mappings.length) return false;
  const usedColumns = new Set<string>();
  for (const mapping of mappings) {
    const selection = selectionFor(mapping, selections);
    if (!selection.confirmed || !mapping.columns[selection.column]?.trim()) return false;
    const used = `${mapping.fileId}:${selection.column}`;
    if (usedColumns.has(used)) return false;
    usedColumns.add(used);
  }
  return true;
}

/** Returns stable ledger mapping fields for the Evidence source view. */
export function withLedgerMappings(
  files: readonly ImportedEvidence[],
  mappings: readonly LedgerMapping[],
  selections: MappingSelections
): ImportedEvidence[] {
  return files.map((file) => {
    const confirmedFields = mappings
      .filter((mapping) => mapping.fileId === file.id)
      .flatMap((mapping) => {
        const selection = selectionFor(mapping, selections);
        const value = selection.confirmed ? mapping.columns[selection.column] : null;
        return value ? [{ label: mapping.target, value }] : [];
      });
    return confirmedFields.length ? { ...file, fields: [...file.fields, ...confirmedFields] } : file;
  });
}

/** Reads the actual number of rows from a parsed table's metadata. */
function rowCount(file: ImportedEvidence): number {
  return Number(file.fields.find(({ label }) => label === "Rows")?.value ?? 0);
}

/** Pluralises a count with its noun. */
function plural(count: number, one: string, many: string): string {
  return `${count.toLocaleString("en-US")} ${count === 1 ? one : many}`;
}

/** Focuses the source and review panel only when requested from the summary. */
function ConnectedDocumentReview({ file, onClose }: {
  file: ImportedEvidence & { intakeDocument: NonNullable<ImportedEvidence["intakeDocument"]> };
  onClose: () => void;
}) {
  const heading = useRef<HTMLHeadingElement>(null);
  const [page, setPage] = useState<number>();

  useEffect(() => {
    heading.current?.focus();
  }, []);

  return (
    <section id="nc-connected-review" className="nc-connected-review" aria-labelledby="nc-connected-review-title">
      <div className="nc-heading-row">
        <h2 id="nc-connected-review-title" tabIndex={-1} ref={heading}>Document review · {file.file.name}</h2>
        <button type="button" className="nc-button nc-secondary nc-small" onClick={onClose}>
          <X size={14} aria-hidden="true" /> Close review
        </button>
      </div>
      <IntakeDocumentView
        documentId={file.intakeDocument.document_id}
        autoFocus={false}
        selectedPage={page}
        onSelectPage={setPage}
      />
    </section>
  );
}

/** Renders the review summary with measured counts, required confirmations and file actions. */
export function CaseReviewStep({
  details, files, elapsed, mappings, selections, onSelection, onEditEvidence, onSkipFile, mining,
}: CaseReviewProps) {
  const mined = mining.status === "done" ? mining.scan : null;
  const miningNote = mining.status === "failed" || mining.status === "unavailable" ? mining.note : null;
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const reviewTrigger = useRef<HTMLButtonElement | null>(null);
  const ledgers = files.filter((file) => file.role === "ledger" && file.source?.kind === "table");
  const records = files.filter((file) => file.role !== "ledger" && file.role !== "document" && file.source?.kind === "table");
  const documents = files.filter((file) => file.role === "document");
  type ConnectedFile = ImportedEvidence & { intakeDocument: NonNullable<ImportedEvidence["intakeDocument"]> };
  const connected = documents.filter((file): file is ConnectedFile => file.intakeDocument !== undefined);
  const modelRead = connected.filter(wasReadByModel);
  const otherConnected = connected.filter((file) => !wasReadByModel(file));
  const selected = connected.find((file) => file.id === selectedId);
  const failed = files.filter((file) => file.status === "failed");
  const unprocessed = files.filter((file) => file.status === "unprocessed");
  const unconfirmed = mappings.filter((mapping) => !selectionFor(mapping, selections).confirmed).length;
  const needsConfirm = mappings.some((mapping) => !mapping.exact);
  const mayOpen = canOpenCase(mappings, selections);
  const attentionCount = Number(!mayOpen) + failed.length + unprocessed.length + Number(modelRead.length > 0);

  const ledgerLines = ledgers.reduce((sum, file) => sum + rowCount(file), 0);
  const entryCounts = mappings.filter((mapping) => mapping.target === "Entry number").map((mapping) => {
    const column = selectionFor(mapping, selections).column;
    return files.find((file) => file.id === mapping.fileId)?.distinctValues?.[column];
  });
  const entries = entryCounts.length && entryCounts.every((count) => count !== undefined)
    ? entryCounts.reduce<number>((sum, count) => sum + (count ?? 0), 0)
    : null;
  const docsRead = documents.filter((file) => file.status === "extracted").length;
  const stats = [
    {
      label: "Ledger entries",
      value: entries === null ? "—" : entries.toLocaleString("en-US"),
      detail: ledgers.length ? plural(ledgerLines, "line", "lines") : "No readable ledger",
    },
    { label: "Records", value: String(records.length), detail: `${plural(records.reduce((sum, file) => sum + rowCount(file), 0), "row", "rows")} across tables` },
    {
      label: "Documents read",
      value: `${docsRead}/${documents.length}`,
      detail: modelRead.length ? `${modelRead.length} read by model`
        : !documents.length ? "None added"
          : docsRead === documents.length ? "All from text layer" : `${documents.length - docsRead} not read`,
    },
    mined
      ? { label: "Schemes found", value: mined.schemes.toLocaleString("en-US"), detail: `Mined on the server in ${Math.round(mined.seconds)} s` }
      : { label: "Schemes found", value: "—", detail: miningNote ? "Not mined" : "Not mined for imported cases" },
  ];

  /** Opens or closes the inline review for one connected document. */
  function toggleReview(trigger: HTMLButtonElement, id: string) {
    reviewTrigger.current = trigger;
    setSelectedId(selectedId === id ? null : id);
  }

  /** One file row inside a grouped attention card, with its review button. */
  const reviewRow = (file: ConnectedFile) => (
    <div className="nc-attention-file" key={file.id}>
      <span className="nc-mono">{file.file.name}</span>
      <span className="nc-attention-detail">{file.detail}</span>
      <button type="button" className="nc-button nc-secondary nc-small"
        aria-expanded={selectedId === file.id} aria-controls={selectedId === file.id ? "nc-connected-review" : undefined}
        onClick={(event) => toggleReview(event.currentTarget, file.id)}>
        Review fields<span className="sr-only"> for {file.file.name}</span>
      </button>
    </div>
  );

  return (
    <section className="nc-section nc-enter">
      <div className="nc-heading">
        <h1 id="new-case-title" tabIndex={-1}>Review before you start</h1>
        <p>{[
          details.client.trim(),
          `FY ending ${new Date(`${details.fye}T00:00:00`).toLocaleDateString("en-GB", { day: "numeric", month: "short", year: "numeric" })}`,
          details.currency,
          `extracted in ${formatElapsed(elapsed)}`,
        ].filter(Boolean).join(" · ")}</p>
      </div>
      <div className="nc-card nc-stats" aria-label="Extraction summary">
        {stats.map(({ label, value, detail }) => (
          <div className="nc-stat" key={label}>
            <span className="nc-stat-label">{label}</span>
            <strong className="nc-mono">{value}</strong>
            <span className="nc-stat-detail">{detail}</span>
          </div>
        ))}
      </div>
      <div className="nc-review-grid">
        <section className="nc-review-stack" aria-labelledby="nc-attention-title">
          <h2 id="nc-attention-title">Needs your attention <span className="nc-mono nc-count">{attentionCount}</span></h2>
          {mappings.length === 0 ? (
            <div className="nc-card nc-attention">
              <CircleAlert size={16} className="nc-bad" aria-hidden="true" />
              <div><strong>A readable ledger is required</strong><p>Add a ledger with data rows to open the workbench.</p></div>
              <button type="button" className="nc-button nc-secondary nc-small" onClick={onEditEvidence}>Add files</button>
            </div>
          ) : (
            <div className="nc-card nc-mapping-card">
              <div className="nc-attention nc-attention-flat">
                <Columns3 size={16} className="nc-mapping-icon" aria-hidden="true" />
                <div>
                  <strong>{unconfirmed
                    ? `Confirm ${unconfirmed} ledger ${unconfirmed === 1 ? "column" : "columns"}`
                    : `${mappings.length} ledger columns confirmed`}</strong>
                  <p>{needsConfirm
                    ? "These headers didn't match the expected names exactly. Check what we matched them to — every check depends on them."
                    : "These headers matched the expected names. Change a column if it's wrong."}</p>
                </div>
              </div>
              {mappings.map((mapping) => {
                const selection = selectionFor(mapping, selections);
                const header = mapping.columns[selection.column];
                const example = header ? mapping.sample[selection.column] : undefined;
                return (
                  <div className="nc-mapping" key={mapping.key}>
                    <div className="nc-mapping-text">
                      <div><span className="nc-mono">{header || "No column chosen"}</span><span className="nc-arrow" aria-hidden="true"> → </span>{mapping.target}</div>
                      <span className="nc-file-meta">{example ? `e.g. ${example}` : mapping.fileName}</span>
                    </div>
                    <button type="button" className="nc-confirm" data-confirmed={selection.confirmed}
                      aria-pressed={selection.confirmed} disabled={!header}
                      aria-label={selection.confirmed ? `${mapping.target} confirmed as ${header}. Press to undo.` : `Confirm ${header ?? "column"} as ${mapping.target}`}
                      onClick={() => onSelection(mapping.key, selection.column, !selection.confirmed)}>
                      {selection.confirmed ? <Check size={13} aria-hidden="true" /> : <Circle size={13} aria-hidden="true" />}
                      {selection.confirmed ? "Confirmed" : "Confirm"}
                    </button>
                    <select
                      value={selection.column}
                      aria-label={`Source column for ${mapping.target} in ${mapping.fileName}`}
                      className="nc-column-select nc-mono"
                      onChange={(event) => onSelection(mapping.key, Number(event.currentTarget.value), false)}
                    >
                      <option value={-1}>Choose source column</option>
                      {mapping.columns.map((column, index) => (
                        column ? <option key={index} value={index}>{column}</option> : null
                      ))}
                    </select>
                  </div>
                );
              })}
              {unconfirmed === 0 && !mayOpen && <p className="nc-alert nc-mapping-alert" role="alert">Choose a different source column for each required ledger field.</p>}
            </div>
          )}
          {failed.map((file) => (
            <div className="nc-card nc-attention" key={file.id}>
              <CircleAlert size={16} className="nc-bad" aria-hidden="true" />
              <div>
                <strong><span className="nc-mono">{file.file.name}</span> couldn't be read</strong>
                <p>{file.detail.replace(/\.$/, "")}. {file.role === "ledger" ? "Fix the export and add it again." : "Re-scan it, or carry on without it."}</p>
              </div>
              {file.role === "ledger"
                ? <button type="button" className="nc-button nc-secondary nc-small" onClick={onEditEvidence}>Edit evidence</button>
                : <button type="button" className="nc-button nc-secondary nc-small"
                    aria-label={`Remove ${file.file.name} from case`} onClick={() => onSkipFile(file.id)}>Remove</button>}
            </div>
          ))}
          {unprocessed.map((file) => {
            const uploadUnknown = file.intakeType !== undefined;
            return (
              <div className="nc-card nc-attention" key={file.id}>
                {uploadUnknown ? <CircleAlert size={16} className="nc-model-ink" aria-hidden="true" /> : <Minus size={16} className="nc-faint" aria-hidden="true" />}
                <div>
                  <strong><span className="nc-mono">{file.file.name}</span> {uploadUnknown ? "has an unknown result" : "kept as source only"}</strong>
                  <p>{file.detail}</p>
                </div>
                <div className="nc-attention-actions">
                  {uploadUnknown && <button type="button" className="nc-button nc-secondary nc-small" onClick={onEditEvidence}>Retry extraction</button>}
                  <button type="button" className="nc-button nc-secondary nc-small"
                    aria-label={`Remove ${file.file.name} from case`} onClick={() => onSkipFile(file.id)}>Remove</button>
                </div>
              </div>
            );
          })}
          {modelRead.length > 0 && (
            <div className="nc-card nc-attention nc-attention-group">
              <ScanText size={16} className="nc-model-ink" aria-hidden="true" />
              <div>
                <strong>{modelRead.length} {modelRead.length === 1 ? "file was" : "files were"} read by model</strong>
                <p>Fields from these are marked "read by model" in Evidence. Check low-confidence fields against the source before you draft.</p>
                {modelRead.map(reviewRow)}
              </div>
            </div>
          )}
          {otherConnected.length > 0 && (
            <div className="nc-card nc-attention nc-attention-group">
              <FileText size={16} className="nc-faint" aria-hidden="true" />
              <div>
                <strong>{otherConnected.length} {otherConnected.length === 1 ? "document" : "documents"} extracted</strong>
                <p>Review extracted fields and source locations.</p>
                {otherConnected.map(reviewRow)}
              </div>
            </div>
          )}
        </section>

        <aside className="nc-review-stack nc-lanes-col" aria-labelledby="nc-schemes-title">
          <h2 id="nc-schemes-title">Schemes found</h2>
          {mined ? (
            <p className="nc-lanes-note">
              {mined.schemes.toLocaleString("en-US")} {mined.schemes === 1 ? "scheme" : "schemes"} from {mined.ledger_rows.toLocaleString("en-US")} ledger
              lines open in the workbench, ranked by the same scanner as Practice and Final. Evidence pulls (PBC) and accusations
              are not available for uploaded cases.
            </p>
          ) : (
            <>
              <div className="nc-card nc-lanes">
                {LANES.map(({ label, tone }) => (
                  <div className="nc-lane" key={label}>
                    <span className="nc-lane-dot" data-tone={tone} aria-hidden="true" />{label}
                    <span className="nc-mono nc-lane-count">0</span>
                  </div>
                ))}
              </div>
              <p className="nc-lanes-note">
                {miningNote ? `Schemes were not mined: ${miningNote}` : "Schemes were not mined for this case."} The workbench opens with no schemes. Your files stay searchable in Evidence.
              </p>
            </>
          )}
        </aside>
      </div>
      {selected && <ConnectedDocumentReview key={selected.id} file={selected}
        onClose={() => { setSelectedId(null); reviewTrigger.current?.focus(); }} />}
    </section>
  );
}
