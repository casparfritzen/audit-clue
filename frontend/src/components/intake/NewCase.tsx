/**
 * Full-screen new case flow (Case → Evidence → Extraction → Review) with a clickable stepper,
 * whole-page file drop on the Evidence step, local ledger parsing and optional connected
 * document extraction. Completing it hands the case to the workbench.
 */
import { ArrowRight, Briefcase, Check, FolderDown, FolderUp, ListChecks, LoaderCircle, ScanText, type LucideIcon } from "lucide-react";
import { useEffect, useMemo, useRef, useState, type DragEvent } from "react";
import type { IntakeDocumentType } from "../../api/intake";
import { CASE_MINING, CONNECTED_INTAKE } from "../../config";
import { mineCase, planMining, type MiningState } from "../../state/caseMining";
import {
  classifyEvidence, expandCaseUploads, extractEvidence, MAX_CASE_BYTES, MAX_CASE_FILES, validateEvidence,
  type EvidenceRole, type ImportedCase, type ImportedEvidence, type PendingEvidence,
} from "../../state/caseIntake";
import { CaseDetailsStep, type CaseDetailsValue } from "./CaseDetailsStep";
import { CaseEvidenceStep } from "./CaseEvidenceStep";
import { CaseExtractionStep, type ActiveEvidence } from "./CaseExtractionStep";
import { buildLedgerMappings, canOpenCase, CaseReviewStep, withLedgerMappings, type MappingSelections } from "./CaseReviewStep";
import "./newCase.css";

const STEPS: readonly { name: Step; icon: LucideIcon }[] = [
  { name: "Case", icon: Briefcase },
  { name: "Evidence", icon: FolderUp },
  { name: "Extraction", icon: ScanText },
  { name: "Review", icon: ListChecks },
];
type Step = "Case" | "Evidence" | "Extraction" | "Review";

const PREVIOUS: Record<Step, Step> = { Case: "Case", Evidence: "Case", Extraction: "Evidence", Review: "Extraction" };

interface NewCaseProps {
  visible: boolean;
  onLeave: () => void;
  onExtractionReady: (ready: boolean) => void;
  onCancel: () => void;
  onComplete: (caseData: ImportedCase) => void;
}

type Extraction =
  | { status: "idle" }
  | { status: "running"; startedAt: number; files: ImportedEvidence[]; activeFile: ActiveEvidence | null }
  | { status: "done"; elapsed: number; files: ImportedEvidence[] };

/** True when a drag carries files (not text or links). */
function carriesFiles(event: DragEvent): boolean {
  return Array.from(event.dataTransfer.types).includes("Files");
}

/** Validates each step and opens a locally isolated case after review completes. */
export function NewCase({ visible, onLeave, onExtractionReady, onCancel, onComplete }: NewCaseProps) {
  const [details, setDetails] = useState<CaseDetailsValue>({ client: "", fye: "2025-12-31", currency: "USD", refNo: "" });
  const [step, setStep] = useState<Step>("Case");
  const [files, setFiles] = useState<PendingEvidence[]>([]);
  const [fileErrors, setFileErrors] = useState<string[]>([]);
  const [dragging, setDragging] = useState(false);
  const [extraction, setExtraction] = useState<Extraction>({ status: "idle" });
  const [now, setNow] = useState(0);
  const [selections, setSelections] = useState<MappingSelections>({});
  const [mining, setMining] = useState<MiningState>({ status: "idle" });
  const mainPane = useRef<HTMLElement>(null);
  const run = useRef(0);
  const inFlight = useRef(false);
  const completedFiles = useRef(new Map<string, ImportedEvidence>());
  const dragDepth = useRef(0);
  const stepIndex = STEPS.findIndex(({ name }) => name === step);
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
    if (!visible) return;
    mainPane.current?.scrollTo({ top: 0 });
    const focusTarget = step === "Case" ? "input" : "#new-case-title";
    mainPane.current?.querySelector<HTMLElement>(focusTarget)?.focus({ preventScroll: true });
  }, [step, visible]);

  useEffect(() => {
    if (!running) return;
    const timer = window.setInterval(() => setNow(performance.now()), 250);
    return () => window.clearInterval(timer);
  }, [running]);

  useEffect(() => () => { run.current += 1; }, []);

  /** Appends distinct, supported files, expanding ZIP bundles first; other files are read only at extraction. */
  async function addFiles(selected: readonly File[]) {
    const { files: incoming, errors: archiveErrors } = await expandCaseUploads(selected);
    const accepted = [...files];
    const errors = new Set<string>(archiveErrors);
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

  /** Keeps connected extraction an explicit choice for each supporting document. */
  function selectRole(id: string, role: EvidenceRole | null, intakeType?: IntakeDocumentType) {
    setFiles((current) => current.map((file) => file.id === id ? { ...file, role, intakeType } : file));
  }

  /** Removes the file and any result retained for a repeated extraction. */
  function removeFile(id: string) {
    completedFiles.current.delete(id);
    setFiles((current) => current.filter((file) => file.id !== id));
  }

  /** Empties the bundle and any cached results. */
  function clearFiles() {
    completedFiles.current.clear();
    setFiles([]);
    setFileErrors([]);
  }

  /** Processes one file at a time and reuses completed results for unchanged files. */
  async function startExtraction() {
    const classified = files.filter((file): file is PendingEvidence & { role: EvidenceRole } => file.role !== null);
    if (!readyToExtract || inFlight.current || classified.length !== files.length) return;
    inFlight.current = true;
    const runId = ++run.current;
    const startedAt = performance.now();
    setNow(startedAt);
    onExtractionReady(false);
    setExtraction({ status: "running", startedAt, files: [], activeFile: null });
    setSelections({});
    setMining({ status: "idle" });
    setStep("Extraction");
    const results: ImportedEvidence[] = [];

    try {
      for (const file of classified) {
        // Yield between files so the active row can paint even for tiny inputs.
        await new Promise<void>((resolve) => window.setTimeout(resolve, 0));
        if (runId !== run.current) return;
        const cached = completedFiles.current.get(file.id);
        const result = cached?.file === file.file && cached.role === file.role && cached.intakeType === file.intakeType
          ? cached
          : await extractEvidence(file, (stage) => {
              if (runId === run.current) {
                setExtraction({ status: "running", startedAt, files: [...results], activeFile: { id: file.id, stage } });
              }
            });
        if (runId !== run.current) return;
        if (result.status === "extracted" || (result.status === "unprocessed" && !file.intakeType)) {
          completedFiles.current.set(file.id, result);
        }
        results.push(result);
        setExtraction({ status: "running", startedAt, files: [...results], activeFile: null });
      }

      setExtraction({ status: "done", elapsed: performance.now() - startedAt, files: results });
      onExtractionReady(true);
    } finally {
      inFlight.current = false;
    }
    if (runId === run.current) void startMining(runId, results);
  }

  /** Uploads the ledger and records and mines schemes on the server, after local extraction. */
  async function startMining(runId: number, results: readonly ImportedEvidence[]) {
    if (!CASE_MINING) {
      setMining({ status: "unavailable", note: "Scheme mining needs the workbench server. It does not run on demo data." });
      return;
    }
    const plan = planMining(results);
    if (plan.blocked) {
      setMining({ status: "unavailable", note: plan.blocked });
      return;
    }
    setMining({ status: "running", progress: null });
    try {
      const mined = await mineCase(
        plan,
        (progress) => { if (runId === run.current) setMining({ status: "running", progress }); },
        () => runId !== run.current,
      );
      if (mined && runId === run.current) setMining({ status: "done", dataset: mined.dataset, scan: mined.scan });
    } catch (error) {
      if (runId !== run.current) return;
      const reason = error instanceof Error ? error.message : "The server could not mine this case.";
      setMining({ status: "failed", note: reason });
    }
  }

  /** Removes an optional file from this case without changing its stored source or review. */
  function skipFile(id: string) {
    removeFile(id);
    setExtraction((current) => current.status === "done"
      ? { ...current, files: current.files.filter((file) => file.id !== id) }
      : current);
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
      ...(mining.status === "done" ? { minedDataset: mining.dataset } : {}),
      ...(mining.status === "failed" || mining.status === "unavailable" ? { miningNote: mining.note } : {}),
    });
  }

  const next = {
    Case: { label: "Continue", allow: validDetails, action: () => { if (validDetails) setStep("Evidence"); } },
    Evidence: { label: "Start extraction", allow: readyToExtract, action: () => void startExtraction() },
    Extraction: { label: "Review results", allow: extraction.status === "done" && mining.status !== "running" && mining.status !== "idle", action: () => setStep("Review") },
    Review: { label: "Open workbench", allow: canOpenCase(mappings, selections), action: completeCase },
  }[step];
  const acceptsDrop = step === "Evidence";

  return (
    <div className="nc-flow"
      onDragEnter={(event) => {
        if (!carriesFiles(event)) return;
        event.preventDefault();
        dragDepth.current += 1;
        setDragging(acceptsDrop);
      }}
      onDragOver={(event) => {
        if (!carriesFiles(event)) return;
        event.preventDefault();
        event.dataTransfer.dropEffect = acceptsDrop ? "copy" : "none";
      }}
      onDragLeave={(event) => {
        if (!carriesFiles(event)) return;
        dragDepth.current = Math.max(0, dragDepth.current - 1);
        if (dragDepth.current === 0) setDragging(false);
      }}
      onDrop={(event) => {
        if (!carriesFiles(event)) return;
        event.preventDefault();
        dragDepth.current = 0;
        setDragging(false);
        if (acceptsDrop) void addFiles(Array.from(event.dataTransfer.files));
      }}>
      <header className="nc-topbar">
        <div className="nc-brand">
          <span className="nc-logo" aria-hidden="true" />
          <strong>Audit Clue</strong><span className="nc-slash" aria-hidden="true">/</span>
          <span className="nc-crumb">{details.client.trim() || "New case"}</span>
        </div>
        <nav className="nc-stepper" aria-label="New case progress">
          <ol>
            {STEPS.map(({ name, icon: Icon }, index) => {
              const current = stepIndex === index;
              const done = stepIndex > index;
              const spinning = current && running;
              const DotIcon = done ? Check : spinning ? LoaderCircle : Icon;
              return (
                <li className="nc-step" key={name}>
                  {index > 0 && <span className="nc-step-line" aria-hidden="true"><span data-filled={index <= stepIndex} /></span>}
                  <button type="button" aria-current={current ? "step" : undefined} className="nc-step-button"
                    data-state={current ? "active" : done ? "done" : "pending"}
                    disabled={!done || running} onClick={() => setStep(name)}
                    aria-label={`${name}${done ? ", completed" : current ? ", current step" : ""}`}>
                    <span className="nc-step-dot" aria-hidden="true">
                      <DotIcon size={12} className={spinning ? "spin" : done ? "nc-pop" : undefined} />
                    </span>
                    <span>{name}</span>
                  </button>
                </li>
              );
            })}
          </ol>
        </nav>
        <div className="nc-cancel">
          <button type="button" className="nc-cancel-button" onClick={onCancel}>Cancel</button>
        </div>
      </header>

      <main className="nc-main" ref={mainPane} aria-labelledby="new-case-title">
        <div className="nc-content" data-step={step}>
          {step === "Case" && <CaseDetailsStep details={details} onChange={setDetails} onContinue={next.action} />}
          {step === "Evidence" && (
            <CaseEvidenceStep files={files} errors={fileErrors} onAdd={addFiles}
              onRoleChange={selectRole} onRemove={removeFile} onClear={clearFiles} />
          )}
          {step === "Extraction" && extraction.status !== "idle" && (
            <CaseExtractionStep files={files} results={extraction.files} elapsed={elapsed} running={running}
              activeFile={extraction.status === "running" ? extraction.activeFile : null} onLeave={onLeave}
              mining={mining} onRetryMining={() => extraction.status === "done" && void startMining(run.current, extraction.files)} />
          )}
          {step === "Review" && extraction.status === "done" && (
            <CaseReviewStep details={details} files={extraction.files} elapsed={elapsed} mappings={mappings} selections={selections}
              onEditEvidence={() => setStep("Evidence")} onSkipFile={skipFile} mining={mining}
              onSelection={(key, column, confirmed) => setSelections((previous) => ({ ...previous, [key]: { column, confirmed } }))} />
          )}
        </div>
      </main>

      <footer className="nc-footer">
        <span className="nc-footer-note">
          {CASE_MINING
            ? "To mine schemes, the ledger and records are uploaded to the workbench server."
              + (CONNECTED_INTAKE ? " Files set to Invoice or Bank statement are stored for review." : "")
            : CONNECTED_INTAKE
              ? "Files set to Invoice or Bank statement are sent to the workbench and stored for review. Other files stay in this tab."
              : "Files stay in this tab."}
        </span>
        <div>
          {step !== "Case" && !running && (
            <button type="button" className="nc-button nc-secondary nc-footer-button" onClick={() => setStep(PREVIOUS[step])}>Back</button>
          )}
          <button type={step === "Case" ? "submit" : "button"}
            form={step === "Case" ? "nc-details-form" : undefined}
            className="nc-button nc-primary nc-footer-button" disabled={!next.allow}
            onClick={step === "Case" ? undefined : next.action}>
            {next.label} <ArrowRight size={15} aria-hidden="true" />
          </button>
        </div>
      </footer>

      {dragging && (
        <div className="nc-drop-overlay" aria-hidden="true">
          <div>
            <FolderDown size={36} />
            <span>Drop to add files</span>
          </div>
        </div>
      )}
    </div>
  );
}
