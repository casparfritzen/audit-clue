/** Reviews parsed evidence and confirms source columns against the local ledger schema. */
import { AlertCircle, Check, FileText } from "lucide-react";
import type { ImportedCase, ImportedEvidence } from "../../state/caseIntake";
import { formatElapsed } from "./CaseExtractionStep";

const LEDGER_COLUMNS = [
  { target: "Entry number", aliases: ["entry no", "entry id", "doc ref", "transaction id", "journal id"] },
  { target: "Posting date", aliases: ["posted on", "posting dt", "post date", "entry date"] },
] as const;

interface LedgerMapping {
  key: string;
  fileId: string;
  target: (typeof LEDGER_COLUMNS)[number]["target"];
  fileName: string;
  columns: string[];
  suggestion: number;
}

export type MappingSelections = Record<string, { column: number; confirmed: boolean }>;

interface CaseReviewProps {
  details: Pick<ImportedCase, "client" | "fye" | "currency">;
  files: readonly ImportedEvidence[];
  elapsed: number;
  mappings: readonly LedgerMapping[];
  selections: MappingSelections;
  onSelection: (key: string, column: number, confirmed: boolean) => void;
}

/** Normalizes a source column for identification without changing its display. */
function normalizedColumn(column: string): string {
  return column.trim().toLowerCase().replace(/[._-]+/g, " ").replace(/\s+/g, " ");
}

/** Finds the required ledger mappings from files with usable source rows. */
export function buildLedgerMappings(files: readonly ImportedEvidence[]): LedgerMapping[] {
  return files.flatMap((file) => {
    if (file.role !== "ledger" || file.source?.kind !== "table" || file.source.rows.length === 0) return [];
    const columns = file.source.headers;
    return LEDGER_COLUMNS.map(({ target, aliases }) => {
      const matching = columns.map((column, index) => ({ normalized: normalizedColumn(column), index }));
      const exact = matching.filter(({ normalized }) => normalized === normalizedColumn(target));
      const alternative = matching.filter(({ normalized }) => aliases.some((alias) => alias === normalized));
      const suggestion = exact.length === 1 ? exact[0].index : alternative.length === 1 ? alternative[0].index : -1;
      return { key: `${file.id}:${target}`, fileId: file.id, fileName: file.file.name, target, columns, suggestion };
    });
  });
}

/** Enforces completed mappings and prevents one column from fulfilling distinct ledger roles. */
export function canOpenCase(mappings: readonly LedgerMapping[], selections: MappingSelections): boolean {
  if (!mappings.length) return false;
  const usedColumns = new Set<string>();
  for (const mapping of mappings) {
    const selection = selections[mapping.key];
    if (!selection?.confirmed || !mapping.columns[selection.column]?.trim()) return false;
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
        const selection = selections[mapping.key];
        const value = selection?.confirmed ? mapping.columns[selection.column] : null;
        return value ? [{ label: mapping.target, value }] : [];
      });
    return confirmedFields.length ? { ...file, fields: [...file.fields, ...confirmedFields] } : file;
  });
}

/** Reads the actual number of rows from a parsed table's metadata. */
function rowCount(file: ImportedEvidence): number {
  return Number(file.fields.find(({ label }) => label === "Rows")?.value ?? 0);
}

/** Renders measured summary values and allows review of source columns before opening the case. */
export function CaseReviewStep({ details, files, elapsed, mappings, selections, onSelection }: CaseReviewProps) {
  const ledgers = files.filter((file) => file.role === "ledger" && file.source?.kind === "table");
  const records = files.filter((file) => file.role !== "ledger" && file.role !== "document" && file.source?.kind === "table");
  const documents = files.filter((file) => file.role === "document");
  const needingAttention = files.filter((file) => file.status !== "extracted");
  const unconfirmed = mappings.filter((mapping) => !selections[mapping.key]?.confirmed).length;
  const allConfirmed = mappings.length > 0 && unconfirmed === 0;
  const mayOpen = canOpenCase(mappings, selections);
  const stats = [
    { label: "Ledger lines", value: ledgers.reduce((total, file) => total + rowCount(file), 0).toLocaleString(), detail: `${ledgers.length} parsed ${ledgers.length === 1 ? "table" : "tables"}` },
    { label: "Records", value: String(records.length), detail: `${records.reduce((total, file) => total + rowCount(file), 0).toLocaleString()} rows across tables` },
    { label: "Documents read", value: `${documents.filter((file) => file.status === "extracted").length}/${documents.length}`, detail: "Text and table files" },
    { label: "Schemes found", value: "—", detail: "Scheme mining unavailable" },
  ];

  return (
    <section className="nc-section">
      <div className="nc-heading">
        <h1 id="new-case-title" tabIndex={-1}>Review before you start</h1>
        <p>{details.client.trim()} · FY ending {details.fye} · {details.currency} · extracted in <span className="nc-mono">{formatElapsed(elapsed)}</span></p>
      </div>
      <div className="nc-card nc-stages" aria-label="Extraction summary">
        {stats.map(({ label, value, detail }) => (
          <div className="nc-stage nc-stat" key={label}>
            <span className="nc-muted">{label}</span>
            <strong className="nc-mono">{value}</strong>
            <span className="nc-muted">{detail}</span>
          </div>
        ))}
      </div>
      <div className="nc-split">
        <section className="nc-card nc-review-card" aria-label="Needs your attention">
          <h2>Needs your attention</h2>
          {mappings.length === 0 ? (
            <div className="nc-alert" role="alert">Add a readable ledger with data rows to open the workbench. Go back to replace the ledger.</div>
          ) : (
            <div className="nc-review-group">
              <strong>{allConfirmed ? "Ledger columns confirmed" : `Confirm ${unconfirmed} ledger ${unconfirmed === 1 ? "column" : "columns"}`}</strong>
              {mappings.map((mapping) => {
                const selection = selections[mapping.key] ?? { column: mapping.suggestion, confirmed: false };
                return (
                  <div className="nc-mapping" key={mapping.key}>
                    <span className="nc-file-name">
                      <strong>{mapping.target}</strong>
                      <span className="nc-muted">{mapping.fileName}</span>
                    </span>
                    <select
                      value={selection.column}
                      aria-label={`Source column for ${mapping.target} in ${mapping.fileName}`}
                      className="nc-role nc-mono"
                      onChange={(event) => onSelection(mapping.key, Number(event.currentTarget.value), false)}
                    >
                      <option value={-1}>Choose source column</option>
                      {mapping.columns.map((column, index) => (
                        column ? <option key={index} value={index}>{column}</option> : null
                      ))}
                    </select>
                    {selection.confirmed ? (
                      <span className="nc-flag nc-ok"><Check size={13} aria-hidden="true" /> Confirmed</span>
                    ) : (
                      <button
                        type="button"
                        className="nc-button nc-secondary nc-small"
                        disabled={selection.column < 0}
                        onClick={() => onSelection(mapping.key, selection.column, true)}
                      >
                        Confirm
                      </button>
                    )}
                  </div>
                );
              })}
              {allConfirmed && !mayOpen && <p className="nc-alert" role="alert">Choose a different source column for each required ledger field.</p>}
            </div>
          )}
          {needingAttention.length > 0 && (
            <div className="nc-review-group">
              <strong>Files to check</strong>
              {needingAttention.map((file) => (
                <div className="nc-review-file" key={file.id}>
                  {file.status === "failed" ? <AlertCircle size={16} className="nc-bad" aria-hidden="true" /> : <FileText size={16} className="nc-muted" aria-hidden="true" />}
                  <span className="nc-file-name"><strong>{file.file.name}</strong><span className="nc-muted">{file.detail}</span></span>
                </div>
              ))}
            </div>
          )}
        </section>

        <section className="nc-card nc-review-card" aria-label="Schemes found">
          <h2>Schemes found</h2>
          <p className="nc-muted">Scheme mining is unavailable for cases imported in this browser. You can still open the case and inspect its evidence.</p>
        </section>
      </div>
    </section>
  );
}
