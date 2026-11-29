/**
 * New case step 2: the evidence drop zone, the bundle file list with filter tabs and a grouped
 * type popover per file, and the coverage checklist. Untyped files sort to the top in crimson.
 */
import { Check, ChevronDown, CircleAlert, CircleCheck, CircleDashed, FolderUp, Package, Plus, X } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { DOCUMENT_TYPES, DOCUMENT_TYPE_LABEL, MAX_INTAKE_BYTES, type IntakeDocumentType } from "../../api/intake";
import { CONNECTED_INTAKE, MOCK_ENABLED } from "../../config";
import {
  CASE_UPLOAD_ACCEPT, EVIDENCE_ROLES, evidenceExtension, evidenceSize, supportsConnectedIntake,
  type EvidenceGroup, type EvidenceRole, type PendingEvidence,
} from "../../state/caseIntake";
import { evidenceIcon } from "./CaseExtractionStep";
import { focusSelected, moveFocusInList, usePopover } from "./usePopover";

const FILTERS = [
  ["all", "All"],
  ["untyped", "Needs type"],
  ["ledger", "Ledger"],
  ["records", "Records"],
  ["documents", "Documents"],
] as const;

type Filter = typeof FILTERS[number][0];

const EMPTY_FILTER_TEXT: Record<Filter, string> = {
  all: "No files here yet.",
  untyped: "No files here yet.",
  ledger: "No ledger yet. Drop a CSV, XLSX or GZ export.",
  records: "No files here yet.",
  documents: "No documents yet. They're optional.",
};

const COVERAGE: { role: EvidenceRole; note: string; required?: true }[] = [
  { role: "ledger", note: "Required · every check reads it", required: true },
  { role: "staff", note: "Payroll and approver checks" },
  { role: "supplier", note: "Vendor and bank-change checks" },
  { role: "authority", note: "Approval-limit checks" },
  { role: "access", note: "Segregation-of-duties checks" },
  { role: "item", note: "Inventory checks" },
];

const RECORD_ROLES = (Object.keys(EVIDENCE_ROLES) as EvidenceRole[]).filter((role) => EVIDENCE_ROLES[role].group === "records");
const ACCEPTED_TYPES = "CSV · XLSX · GZ · ZIP · PDF · JPG · PNG · EML · HTML" + (CONNECTED_INTAKE ? " · JSON" : "");

interface CaseEvidenceStepProps {
  files: readonly PendingEvidence[];
  errors: readonly string[];
  onAdd: (files: readonly File[]) => void;
  onRoleChange: (id: string, role: EvidenceRole | null, intakeType?: IntakeDocumentType) => void;
  onRemove: (id: string) => void;
  onClear: () => void;
}

/** Resolves the list group for a classified or unclassified item. */
function groupOf(file: PendingEvidence): EvidenceGroup | "untyped" {
  return file.role ? EVIDENCE_ROLES[file.role].group : "untyped";
}

/** Labels the current type: a connected extraction type, a role, or "Choose type". */
function typeLabel(file: PendingEvidence): string {
  if (file.intakeType) return DOCUMENT_TYPE_LABEL[file.intakeType];
  return file.role ? EVIDENCE_ROLES[file.role].label : "Choose type";
}

/** Synthetic dev-only files that run through the real local parsers (mock builds only). */
function practiceBundle(): File[] {
  return [
    new File(
      ["Doc ref,Posted on,Account,Debit,Credit\nSAMPLE-001,2025-11-01,Office supplies,120.00,0.00\nSAMPLE-001,2025-11-01,Accounts payable,0.00,120.00\nSAMPLE-002,2025-11-03,Travel,64.50,0.00\nSAMPLE-002,2025-11-03,Accounts payable,0.00,64.50\n"],
      "sample-general-ledger.csv",
      { type: "text/csv" }
    ),
    new File(["Supplier ID,Supplier name\nSAMPLE-SUP-001,Example Paper Co.\n"], "sample-supplier-master.csv", { type: "text/csv" }),
    new File(["Employee ID,Name,Department\nSAMPLE-E-01,Sample Auditor,Finance\n"], "sample-staff-directory.csv", { type: "text/csv" }),
    new File(["Code,Description\nX1,Unlabelled export\n"], "sample-misc-export.csv", { type: "text/csv" }),
    new File(
      ["Subject: Sample supplies order\r\nFrom: Sample Sender <sender@example.com>\r\nTo: Sample Auditor <auditor@example.com>\r\n\r\nSynthetic example correspondence for local intake.\r\n"],
      "sample-order.eml",
      { type: "message/rfc822" }
    ),
  ];
}

/** Grouped type popover for one file; connected extraction types appear only when the file qualifies. */
function TypeSelect({ file, onRoleChange }: {
  file: PendingEvidence;
  onRoleChange: CaseEvidenceStepProps["onRoleChange"];
}) {
  const popover = usePopover<HTMLDivElement>();
  const menu = useRef<HTMLDivElement>(null);
  const connected = CONNECTED_INTAKE && supportsConnectedIntake(file.file) && file.file.size <= MAX_INTAKE_BYTES;
  const untyped = !file.role;

  useEffect(() => {
    if (popover.open) focusSelected(menu.current);
  }, [popover.open]);

  /** Applies a choice, closes the menu and returns focus to the trigger. */
  function choose(role: EvidenceRole, intakeType?: IntakeDocumentType) {
    onRoleChange(file.id, role, intakeType);
    popover.setOpen(false);
    popover.triggerRef.current?.focus();
  }

  /** Renders one checkable menu row. */
  const item = (key: string, label: string, on: boolean, onClick: () => void) => (
    <button type="button" key={key} role="menuitemradio" aria-checked={on} data-item data-selected={on}
      className="nc-option nc-menu-item" onClick={onClick}>
      <span className="nc-option-name">{label}</span>
      {on ? <Check size={13} aria-hidden="true" /> : <span className="nc-option-check" aria-hidden="true" />}
    </button>
  );

  return (
    <div className="nc-pop-root" ref={popover.rootRef}>
      <button type="button" ref={popover.triggerRef} className="nc-type" data-untyped={untyped}
        aria-haspopup="menu" aria-expanded={popover.open} aria-label={`File type for ${file.file.name}: ${typeLabel(file)}`}
        onClick={popover.toggle}
        onKeyDown={(event) => {
          if (event.key === "ArrowDown" && !popover.open) {
            event.preventDefault();
            popover.setOpen(true);
          }
        }}>
        <span>{typeLabel(file)}</span><ChevronDown size={13} aria-hidden="true" />
      </button>
      {popover.open && (
        <div className="nc-popover nc-type-popover" role="menu" aria-label={`Type for ${file.file.name}`} ref={menu}
          onKeyDown={(event) => moveFocusInList(event)}>
          {item("ledger", "General ledger", file.role === "ledger", () => choose("ledger"))}
          <div className="nc-menu-head" role="presentation">Corporate record</div>
          {RECORD_ROLES.map((role) => item(role, EVIDENCE_ROLES[role].label, file.role === role, () => choose(role)))}
          <div className="nc-menu-head" role="presentation">Other</div>
          {item("document", "Supporting document", file.role === "document" && !file.intakeType, () => choose("document"))}
          {connected && <>
            <div className="nc-menu-head" role="presentation">Send for extraction</div>
            {DOCUMENT_TYPES.map((type) => item(type, DOCUMENT_TYPE_LABEL[type], file.intakeType === type, () => choose("document", type)))}
          </>}
        </div>
      )}
    </div>
  );
}

/** Renders the empty drop zone or the populated bundle with editable types and coverage. */
export function CaseEvidenceStep({ files, errors, onAdd, onRoleChange, onRemove, onClear }: CaseEvidenceStepProps) {
  const filePicker = useRef<HTMLInputElement>(null);
  const [filter, setFilter] = useState<Filter>("all");
  const classified = new Set(files.map((file) => file.role));
  const coverageCount = COVERAGE.filter(({ role }) => classified.has(role)).length;
  const counts: Record<Filter, number> = {
    all: files.length,
    untyped: files.filter((file) => !file.role).length,
    ledger: files.filter((file) => groupOf(file) === "ledger").length,
    records: files.filter((file) => groupOf(file) === "records").length,
    documents: files.filter((file) => groupOf(file) === "documents").length,
  };
  const active: Filter = filter === "untyped" && counts.untyped === 0 ? "all" : filter;
  const visible = files
    .filter((file) => active === "all" || groupOf(file) === active)
    .sort((left, right) => Number(Boolean(left.role)) - Number(Boolean(right.role)));
  const totalBytes = files.reduce((bytes, { file }) => bytes + file.size, 0);

  return (
    <section className="nc-section nc-evidence nc-enter">
      <div className="nc-heading">
        <h1 id="new-case-title" tabIndex={-1}>Add evidence</h1>
        <p>Drop everything at once. We sort it into ledger, records and documents.</p>
        {CONNECTED_INTAKE && <p>Set a PDF, image or table to Invoice or Bank statement to extract fields and source citations.</p>}
      </div>

      <input
        type="file"
        aria-label="Choose evidence files"
        className="sr-only"
        tabIndex={-1}
        accept={CASE_UPLOAD_ACCEPT}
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
        <div className="nc-drop-wrap">
          <button type="button" className="nc-dropzone" onClick={() => filePicker.current?.click()}>
            <span className="nc-folder"><FolderUp size={24} aria-hidden="true" /></span>
            <span className="nc-dropcopy">
              <span className="nc-drop-title">Drop your evidence bundle</span>
              <span className="nc-drop-sub">General ledger, corporate records, invoices, receipts and emails</span>
            </span>
            <span className="nc-browse"><Plus size={14} aria-hidden="true" />Browse files</span>
            <span className="nc-mono nc-accepted">{ACCEPTED_TYPES}</span>
          </button>
          {MOCK_ENABLED && (
            <button type="button" className="nc-practice" onClick={() => onAdd(practiceBundle())}>
              <Package size={14} aria-hidden="true" />Or start from the practice bundle
            </button>
          )}
        </div>
      ) : (
        <div className="nc-split">
          <section className="nc-card nc-file-list" aria-label="Bundle files">
            <header className="nc-file-toolbar">
              <div className="nc-tabs" role="group" aria-label="Filter bundle files">
                {FILTERS.filter(([value]) => value !== "untyped" || counts.untyped > 0).map(([value, label]) => (
                  <button type="button" key={value} className="nc-tab" data-untyped={value === "untyped"}
                    aria-pressed={active === value} onClick={() => setFilter(value)}>
                    {label}<span className="nc-mono nc-tab-count">{counts[value]}</span>
                  </button>
                ))}
              </div>
              <button type="button" className="nc-add-files" onClick={() => filePicker.current?.click()}>
                <Plus size={14} aria-hidden="true" />Add files
              </button>
            </header>
            {visible.length === 0 && <p className="nc-list-empty">{EMPTY_FILTER_TEXT[active]}</p>}
            {visible.map((file) => {
              const Icon = evidenceIcon(file.role, file.file.name);
              const overExtractionLimit = CONNECTED_INTAKE && supportsConnectedIntake(file.file) && file.file.size > MAX_INTAKE_BYTES;
              return (
                <div key={file.id} className="nc-file-row nc-bundle-row" data-untyped={!file.role}>
                  <span className="nc-file-icon"><Icon size={14} aria-hidden="true" /></span>
                  <span className="nc-file-name">
                    <strong title={file.file.name}>{file.file.name}</strong>
                    <span className="nc-file-meta">
                      {evidenceSize(file.file.size)} · {evidenceExtension(file.file.name).toUpperCase() || "FILE"}
                      {overExtractionLimit && ` · over the ${MAX_INTAKE_BYTES / (1024 * 1024)} MiB extraction limit`}
                    </span>
                  </span>
                  <TypeSelect file={file} onRoleChange={onRoleChange} />
                  <button type="button" className="nc-icon-button" aria-label={`Remove ${file.file.name}`} onClick={() => onRemove(file.id)}>
                    <X size={14} aria-hidden="true" />
                  </button>
                </div>
              );
            })}
          </section>
          <aside className="nc-checklist-col">
            <section className="nc-card nc-checklist" aria-labelledby="nc-checklist-title">
              <header className="nc-checklist-head">
                <h2 id="nc-checklist-title">Checklist</h2>
                <span className="nc-mono" aria-label={`${coverageCount} of ${COVERAGE.length} present`}>{coverageCount}/{COVERAGE.length}</span>
              </header>
              {COVERAGE.map(({ role, note, required }) => {
                const present = classified.has(role);
                const Icon = present ? CircleCheck : required ? CircleAlert : CircleDashed;
                return (
                  <div className="nc-checklist-row" key={role} data-state={present ? "present" : required ? "required" : "missing"}>
                    <Icon size={15} aria-hidden="true" />
                    <div>
                      <strong>{EVIDENCE_ROLES[role].label}<span className="sr-only">{present ? ", present" : ", missing"}</span></strong>
                      <span>{note}</span>
                    </div>
                  </div>
                );
              })}
            </section>
            <div className="nc-bundle-total">
              <span>{files.length} {files.length === 1 ? "file" : "files"} · {evidenceSize(totalBytes)}</span>
              <button type="button" onClick={() => { setFilter("all"); onClear(); }}>Clear all</button>
            </div>
          </aside>
        </div>
      )}
    </section>
  );
}
