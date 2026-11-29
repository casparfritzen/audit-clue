/** File selection, role assignment and bundle coverage for new case intake. */
import { Check, CircleDashed, FileSpreadsheet, FileText, FolderOpen, Plus, Upload, X } from "lucide-react";
import { useRef, useState } from "react";
import {
  EVIDENCE_ACCEPT, EVIDENCE_ROLES, evidenceExtension, evidenceSize,
  type EvidenceGroup, type EvidenceRole, type PendingEvidence,
} from "../../state/caseIntake";

const FILTERS = [
  ["all", "All"],
  ["untyped", "Needs type"],
  ["ledger", "Ledger"],
  ["records", "Records"],
  ["documents", "Documents"],
] as const;

type Filter = typeof FILTERS[number][0];

const COVERAGE: { role: EvidenceRole; note: string }[] = [
  { role: "ledger", note: "Required to start extraction" },
  { role: "staff", note: "Payroll and approver checks" },
  { role: "supplier", note: "Vendor and bank-change checks" },
  { role: "authority", note: "Approval-limit checks" },
  { role: "access", note: "Segregation-of-duties checks" },
  { role: "item", note: "Inventory checks" },
];

const ROLE_OPTIONS: EvidenceRole[] = Object.keys(EVIDENCE_ROLES).filter(isEvidenceRole);

interface CaseEvidenceStepProps {
  files: readonly PendingEvidence[];
  errors: readonly string[];
  dragging: boolean;
  onAdd: (files: readonly File[]) => void;
  onRoleChange: (id: string, role: EvidenceRole | null) => void;
  onRemove: (id: string) => void;
}

/** Checks a role key from the native select before using it in the typed store. */
function isEvidenceRole(value: string): value is EvidenceRole {
  return Object.hasOwn(EVIDENCE_ROLES, value);
}

/** Resolves the list group for a classified or unclassified item. */
function groupOf(file: PendingEvidence): EvidenceGroup | "untyped" {
  return file.role ? EVIDENCE_ROLES[file.role].group : "untyped";
}

/** Generates clearly labelled sample inputs that go through the regular extraction flow. */
function sampleBundle(): File[] {
  return [
    new File(
      ["Entry number,Posting date,Account,Debit,Credit\nSAMPLE-001,2025-11-01,Office supplies,120.00,0.00\nSAMPLE-001,2025-11-01,Accounts payable,0.00,120.00\n"],
      "sample-general-ledger.csv",
      { type: "text/csv" }
    ),
    new File(
      ["Supplier ID,Supplier name\nSAMPLE-SUP-001,Example Paper Co.\n"],
      "sample-supplier-master.csv",
      { type: "text/csv" }
    ),
    new File(
      ["Subject: Sample supplies order\r\nFrom: Sample Sender <sender@example.com>\r\nTo: Sample Auditor <auditor@example.com>\r\n\r\nSynthetic example correspondence for local intake.\r\n"],
      "sample-order.eml",
      { type: "message/rfc822" }
    ),
  ];
}

/** Renders the empty drop zone or populated evidence bundle with editable role assignments. */
export function CaseEvidenceStep({ files, errors, dragging, onAdd, onRoleChange, onRemove }: CaseEvidenceStepProps) {
  const filePicker = useRef<HTMLInputElement>(null);
  const [filter, setFilter] = useState<Filter>("all");
  const classified = new Set(files.map((file) => file.role));
  const coverageCount = COVERAGE.filter(({ role }) => classified.has(role)).length;
  const visible = files
    .filter((file) => filter === "all" || groupOf(file) === filter)
    .sort((left, right) => Number(Boolean(left.role)) - Number(Boolean(right.role)));

  return (
    <section className="nc-section">
      <div className="nc-heading">
        <h1 id="new-case-title" tabIndex={-1}>Add evidence</h1>
        <p>Drop everything at once. Sort files into ledger, records and documents.</p>
      </div>

      <input
        type="file"
        aria-label="Choose evidence files"
        className="sr-only"
        tabIndex={-1}
        accept={EVIDENCE_ACCEPT}
        multiple
        ref={filePicker}
        onChange={(event) => {
          const items = event.currentTarget.files;
          if (items) onAdd(Array.from(items));
          event.currentTarget.value = "";
        }}
      />

      {errors.length > 0 && (
        <div className="nc-alert" role="alert">
          {errors.map((error) => <div key={error}>{error}</div>)}
        </div>
      )}

      {files.length === 0 ? (
        <div className="nc-dropzone" data-dragging={dragging}>
          <span className="nc-folder"><FolderOpen size={25} aria-hidden="true" /></span>
          <div className="nc-dropcopy">
            <h2>Drop your evidence bundle</h2>
            <p>Upload the general ledger, corporate records and supporting documents.</p>
          </div>
          <button type="button" className="nc-button nc-primary" onClick={() => filePicker.current?.click()}>
            <Upload size={15} aria-hidden="true" /> Browse files
          </button>
          <span className="nc-mono nc-muted">CSV · XLSX · GZ · PDF · JPG · PNG · EML · HTML · TXT</span>
          <button type="button" className="nc-link" onClick={() => onAdd(sampleBundle())}>Try a sample bundle</button>
        </div>
      ) : (
        <div className="nc-split">
          <section className="nc-card nc-file-list" aria-label="Bundle files" data-dragging={dragging}>
            <header className="nc-file-toolbar">
              <div className="nc-filters" aria-label="Filter bundle files">
                {FILTERS.map(([value, label]) => {
                  const count = value === "all" ? files.length : files.filter((file) => groupOf(file) === value).length;
                  return (
                    <button type="button" key={value} className="nc-filter" aria-pressed={filter === value} onClick={() => setFilter(value)}>
                      {label} <span className="nc-mono">{count}</span>
                    </button>
                  );
                })}
              </div>
              <button type="button" className="nc-button nc-secondary nc-small" onClick={() => filePicker.current?.click()}>
                <Plus size={14} aria-hidden="true" /> Add files
              </button>
            </header>
            {visible.length === 0 && <p className="nc-list-empty">No files in this category.</p>}
            {visible.map((file) => {
              const Icon = groupOf(file) === "documents" ? FileText : FileSpreadsheet;
              return (
                <div key={file.id} className="nc-file-row">
                  <span className="nc-file-icon"><Icon size={16} aria-hidden="true" /></span>
                  <span className="nc-file-name">
                    <strong>{file.file.name}</strong>
                    <span className="nc-mono nc-muted">{evidenceSize(file.file.size)} · {evidenceExtension(file.file.name).toUpperCase()}</span>
                  </span>
                  <select
                    className="nc-role"
                    data-untyped={!file.role}
                    aria-label={`File type for ${file.file.name}`}
                    value={file.role ?? ""}
                    onChange={(event) => {
                      const value = event.currentTarget.value;
                      onRoleChange(file.id, isEvidenceRole(value) ? value : null);
                    }}
                  >
                    <option value="">Choose type</option>
                    <option value="ledger">General ledger</option>
                    <optgroup label="Corporate records">
                      {ROLE_OPTIONS.filter((role) => EVIDENCE_ROLES[role].group === "records").map((role) => (
                        <option key={role} value={role}>{EVIDENCE_ROLES[role].label}</option>
                      ))}
                    </optgroup>
                    <option value="document">Supporting document</option>
                  </select>
                  <button type="button" className="nc-icon-button" aria-label={`Remove ${file.file.name}`} onClick={() => onRemove(file.id)}>
                    <X size={16} aria-hidden="true" />
                  </button>
                </div>
              );
            })}
          </section>
          <section className="nc-card nc-checklist" aria-label="Coverage checklist">
            <header className="nc-card-heading"><h2>Checklist</h2><span className="nc-mono nc-muted">{coverageCount}/{COVERAGE.length}</span></header>
            {COVERAGE.map(({ role, note }) => (
              <div className="nc-checklist-row" key={role}>
                {classified.has(role) ? <Check size={16} className="nc-ok" aria-hidden="true" /> : <CircleDashed size={16} className="nc-muted" aria-hidden="true" />}
                <div><strong>{EVIDENCE_ROLES[role].label}</strong><span>{note}</span></div>
              </div>
            ))}
          </section>
        </div>
      )}
    </section>
  );
}
