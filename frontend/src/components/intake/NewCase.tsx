/** Four-step, browser-local case creation with real file intake and ledger review. */
import { ArrowLeft, ArrowRight, Check, LoaderCircle } from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";
import {
  classifyEvidence, extractEvidence, MAX_CASE_BYTES, MAX_CASE_FILES, validateEvidence,
  type EvidenceRole, type ImportedCase, type ImportedEvidence, type PendingEvidence,
} from "../../state/caseIntake";
import { CaseEvidenceStep } from "./CaseEvidenceStep";
import { CaseExtractionStep } from "./CaseExtractionStep";
import { buildLedgerMappings, canOpenCase, CaseReviewStep, withLedgerMappings, type MappingSelections } from "./CaseReviewStep";
import "./newCase.css";

const STEPS = ["Case", "Evidence", "Extraction", "Review"] as const;
type Step = typeof STEPS[number];

const CURRENCIES = [
  ["USD", "US dollar"],
  ["EUR", "Euro"],
  ["GBP", "Pound sterling"],
  ["CHF", "Swiss franc"],
] as const;

const PREVIOUS: Record<Step, Step> = { Case: "Case", Evidence: "Case", Extraction: "Evidence", Review: "Extraction" };

interface NewCaseProps {
  onCancel: () => void;
  onComplete: (caseData: ImportedCase) => void;
}

type Details = Pick<ImportedCase, "client" | "fye" | "currency" | "refNo">;

type Extraction =
  | { status: "idle" }
  | { status: "running"; startedAt: number; files: ImportedEvidence[] }
  | { status: "done"; elapsed: number; files: ImportedEvidence[] };

/** Collects engagement metadata using native date and currency controls. */
function CaseDetails({ details, onChange, onContinue }: {
  details: Details;
  onChange: (next: Details) => void;
  onContinue: () => void;
}) {
  return (
    <section className="nc-details">
      <div className="nc-heading">
        <h1 id="new-case-title" tabIndex={-1}>Start a new case</h1>
        <p>Name the engagement. You’ll add the ledger, corporate records and supporting documents next.</p>
      </div>
      <form className="nc-card nc-form" id="nc-details-form" onSubmit={(event) => {
        event.preventDefault();
        onContinue();
      }}>
        <label>
          Client entity
          <input placeholder="e.g. Anron Manufacturing, Inc." value={details.client} maxLength={160} required
            onChange={(event) => onChange({ ...details, client: event.currentTarget.value })} />
        </label>
        <div className="nc-form-grid">
          <label>
            Fiscal year end
            <input type="date" value={details.fye} min="1900-01-01" max="2199-12-31" required
              onChange={(event) => onChange({ ...details, fye: event.currentTarget.value })} />
          </label>
          <label>
            Reporting currency
            <select value={details.currency} onChange={(event) => onChange({ ...details, currency: event.currentTarget.value })}>
              {CURRENCIES.map(([code, name]) => <option key={code} value={code}>{code} · {name}</option>)}
            </select>
          </label>
        </div>
        <label>
          Engagement reference <span className="nc-muted">(optional)</span>
          <input className="nc-mono" placeholder="e.g. ENG-2025-104" value={details.refNo} maxLength={128}
            onChange={(event) => onChange({ ...details, refNo: event.currentTarget.value })} />
        </label>
      </form>
    </section>
  );
}

/** Validates a step and opens a locally isolated case after review completes. */
export function NewCase({ onCancel, onComplete }: NewCaseProps) {
  const [details, setDetails] = useState<Details>({ client: "", fye: "2025-12-31", currency: "USD", refNo: "" });
  const [step, setStep] = useState<Step>("Case");
  const [files, setFiles] = useState<PendingEvidence[]>([]);
  const [fileErrors, setFileErrors] = useState<string[]>([]);
  const [dragging, setDragging] = useState(false);
  const [extraction, setExtraction] = useState<Extraction>({ status: "idle" });
  const [now, setNow] = useState(0);
  const [selections, setSelections] = useState<MappingSelections>({});
  const mainPane = useRef<HTMLElement>(null);
  const run = useRef(0);
  const dragDepth = useRef(0);
  const stepIndex = STEPS.indexOf(step);
  const running = extraction.status === "running";
  const validDetails = Boolean(details.client.trim()) && details.fye >= "1900-01-01" && details.fye <= "2199-12-31";
  const hasLedger = files.some((file) => file.role === "ledger");
  const readyToExtract = hasLedger && files.every((file) => file.role !== null);
  const mappings = useMemo(
    () => extraction.status === "done" ? buildLedgerMappings(extraction.files) : [],
    [extraction]
  );
  const elapsed = extraction.status === "done"
    ? extraction.elapsed
    : extraction.status === "running" ? Math.max(0, now - extraction.startedAt) : 0;

  useEffect(() => {
    mainPane.current?.scrollTo({ top: 0 });
    const focusTarget = step === "Case" ? "input" : "#new-case-title";
    mainPane.current?.querySelector<HTMLElement>(focusTarget)?.focus({ preventScroll: true });
  }, [step]);

  useEffect(() => {
    if (!running) return;
    const timer = window.setInterval(() => setNow(performance.now()), 250);
    return () => window.clearInterval(timer);
  }, [running]);

  useEffect(() => () => { run.current += 1; }, []);

  /** Appends distinct, supported files without reading them until extraction begins. */
  function addFiles(incoming: readonly File[]) {
    const accepted = [...files];
    const errors = new Set<string>();
    let size = accepted.reduce((bytes, { file }) => bytes + file.size, 0);
    for (const file of incoming) {
      const invalid = validateEvidence(file);
      if (invalid) {
        errors.add(`${file.name} · ${invalid}`);
        continue;
      }
      if (accepted.some((item) => item.file.name === file.name && item.file.size === file.size &&
          item.file.lastModified === file.lastModified)) {
        errors.add(`${file.name} · Already in this bundle`);
        continue;
      }
      if (accepted.length >= MAX_CASE_FILES || size + file.size > MAX_CASE_BYTES) {
        errors.add("Bundle limit reached · 100 files or 256 MB");
        break;
      }
      accepted.push({ id: crypto.randomUUID(), file, role: classifyEvidence(file) });
      size += file.size;
    }
    setFiles(accepted);
    setFileErrors([...errors]);
  }

  /** Extracts serially so file limits also bound simultaneous browser work. */
  async function startExtraction() {
    const classified = files.filter((file): file is PendingEvidence & { role: EvidenceRole } => file.role !== null);
    if (!readyToExtract || running || classified.length !== files.length) return;
    const runId = ++run.current;
    const startedAt = performance.now();
    setNow(startedAt);
    setExtraction({ status: "running", startedAt, files: [] });
    setSelections({});
    setStep("Extraction");
    const results: ImportedEvidence[] = [];

    for (const file of classified) {
      // Yield between files so the active row can paint even for tiny inputs.
      await new Promise<void>((resolve) => window.setTimeout(resolve, 0));
      if (runId !== run.current) return;
      const result = await extractEvidence(file);
      if (runId !== run.current) return;
      results.push(result);
      setExtraction({ status: "running", startedAt, files: [...results] });
    }

    setExtraction({ status: "done", elapsed: performance.now() - startedAt, files: results });
  }

  /** Releases the current case to the workbench when every required mapping is confirmed. */
  function completeCase() {
    if (extraction.status !== "done" || !canOpenCase(mappings, selections)) return;
    onComplete({
      ...details,
      id: crypto.randomUUID(),
      client: details.client.trim(),
      refNo: details.refNo.trim(),
      importedAt: new Date().toISOString(),
      fileList: withLedgerMappings(extraction.files, mappings, selections),
    });
  }

  const next = {
    Case: { label: "Continue", allow: validDetails, action: () => { if (validDetails) setStep("Evidence"); } },
    Evidence: { label: "Start extraction", allow: readyToExtract, action: () => void startExtraction() },
    Extraction: { label: "Review results", allow: extraction.status === "done", action: () => setStep("Review") },
    Review: { label: "Open workbench", allow: canOpenCase(mappings, selections), action: completeCase },
  }[step];

  return (
    <div className="nc-flow">
      <header className="nc-topbar">
        <div className="nc-brand">
          <span className="nc-logo" aria-hidden="true" />
          <strong>Audit Clue</strong><span className="nc-muted">/</span>
          <span className="nc-crumb">{details.client.trim() || "New case"}</span>
        </div>
        <nav className="nc-stepper" aria-label="New case progress">
          {STEPS.map((name, index) => {
            const current = stepIndex === index;
            const done = stepIndex > index;
            return (
              <div className="nc-step" key={name}>
                {index > 0 && <span className="nc-step-line" data-filled={current || done} aria-hidden="true" />}
                <button type="button" aria-current={current ? "step" : undefined} className="nc-step-button"
                  data-state={current ? "active" : done ? "done" : "pending"}
                  disabled={!done || running} onClick={() => setStep(name)}>
                  <span className="nc-step-dot" aria-hidden="true">{done ? <Check size={14} /> : current && running ? <LoaderCircle size={13} className="spin" /> : index + 1}</span>
                  <span>{name}</span>
                </button>
              </div>
            );
          })}
        </nav>
        <div className="nc-cancel">
          <button type="button" className="nc-button nc-secondary nc-small" onClick={onCancel}>Cancel</button>
        </div>
      </header>

      <main className="nc-main" ref={mainPane} aria-labelledby="new-case-title"
        onDragEnter={(event) => {
          if (!event.dataTransfer.types.includes("Files")) return;
          event.preventDefault();
          dragDepth.current += 1;
          setDragging(step === "Evidence");
        }}
        onDragOver={(event) => { if (event.dataTransfer.types.includes("Files")) event.preventDefault(); }}
        onDragLeave={() => {
          dragDepth.current = Math.max(0, dragDepth.current - 1);
          if (dragDepth.current === 0) setDragging(false);
        }}
        onDrop={(event) => {
          if (!event.dataTransfer.types.includes("Files")) return;
          event.preventDefault();
          dragDepth.current = 0;
          setDragging(false);
          if (step === "Evidence") addFiles(Array.from(event.dataTransfer.files));
        }}>
        <div className="nc-content" data-step={step}>
          {step === "Case" && <CaseDetails details={details} onChange={setDetails} onContinue={next.action} />}
          {step === "Evidence" && (
            <CaseEvidenceStep files={files} errors={fileErrors} dragging={dragging} onAdd={addFiles}
              onRoleChange={(id, role) => setFiles((current) => current.map((file) => file.id === id ? { ...file, role } : file))}
              onRemove={(id) => setFiles((current) => current.filter((file) => file.id !== id))} />
          )}
          {step === "Extraction" && extraction.status !== "idle" && (
            <CaseExtractionStep files={files} results={extraction.files} elapsed={elapsed} running={running} />
          )}
          {step === "Review" && extraction.status === "done" && (
            <CaseReviewStep details={details} files={extraction.files} elapsed={elapsed} mappings={mappings} selections={selections}
              onSelection={(key, column, confirmed) => setSelections((previous) => ({ ...previous, [key]: { column, confirmed } }))} />
          )}
        </div>
      </main>

      <footer className="nc-footer">
        <span className="nc-muted">Files stay in this tab.</span>
        <div>
          {step !== "Case" && <button type="button" className="nc-button nc-secondary" disabled={running} onClick={() => setStep(PREVIOUS[step])}><ArrowLeft size={15} aria-hidden="true" /> Back</button>}
          <button type={step === "Case" ? "submit" : "button"}
            form={step === "Case" ? "nc-details-form" : undefined}
            className="nc-button nc-primary" disabled={!next.allow}
            onClick={step === "Case" ? undefined : next.action}>
            {next.label} <ArrowRight size={15} aria-hidden="true" />
          </button>
        </div>
      </footer>
    </div>
  );
}
