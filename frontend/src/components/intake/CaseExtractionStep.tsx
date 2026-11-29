/**
 * New case step 3: the four-stage strip (Read, Extract, Index, Mine schemes) and per-file rows.
 * Counts and bars follow the real per-file stage events of the import run; the timer is wall clock.
 * "Mine schemes" uploads the ledger and records and runs the server scanner (state/caseMining.ts).
 */
import {
  BookOpen, Check, CircleAlert, CircleCheck, Clock3, Database, FileCode, FileQuestion, FileText,
  Image as ImageIcon, LoaderCircle, Mail, Minus, Radar, ScanText, Sheet, Table2, type LucideIcon,
} from "lucide-react";
import { DOCUMENT_TYPE_LABEL } from "../../api/intake";
import {
  EVIDENCE_ROLES, evidenceExtension, wasReadByModel,
  type EvidenceStage, type ImportedEvidence, type PendingEvidence,
} from "../../state/caseIntake";
import type { MiningState } from "../../state/caseMining";

export interface ActiveEvidence {
  id: string;
  stage: EvidenceStage;
}

interface CaseExtractionStepProps {
  files: readonly PendingEvidence[];
  results: readonly ImportedEvidence[];
  activeFile: ActiveEvidence | null;
  elapsed: number;
  running: boolean;
  onLeave: () => void;
  mining: MiningState;
  onRetryMining: () => void;
}

/** Fraction of a file's bar reached when each stage starts. */
const STAGE_PROGRESS = { read: 0.15, extract: 0.5, index: 0.85 } as const;

/** Formats elapsed milliseconds as mm:ss. */
export function formatElapsed(milliseconds: number): string {
  const seconds = Math.floor(milliseconds / 1000);
  return `${String(Math.floor(seconds / 60)).padStart(2, "0")}:${String(seconds % 60).padStart(2, "0")}`;
}

/** Picks the row icon from the role, or from the extension for documents. */
export function evidenceIcon(role: PendingEvidence["role"], name: string): LucideIcon {
  if (!role) return FileQuestion;
  if (role === "ledger") return Sheet;
  if (EVIDENCE_ROLES[role].group === "records") return Table2;
  const ext = evidenceExtension(name);
  if (/^(jpg|jpeg|png)$/.test(ext)) return ImageIcon;
  if (ext === "eml") return Mail;
  if (/^(html|htm|json)$/.test(ext)) return FileCode;
  return FileText;
}

/** Names the operation the active file has actually reached. */
function fileStageLabel(file: PendingEvidence, stage: EvidenceStage): string {
  if (stage === "read") return "Reading";
  if (stage === "index") return "Indexing";
  if (file.intakeType) return "Extracting fields";
  if (file.role === "ledger" || (file.role && EVIDENCE_ROLES[file.role].group === "records")) return "Parsing rows";
  return "Reading text";
}

/** Thin progress bar with an accessible value. */
function Bar({ value, label, tone, className }: { value: number; label: string; tone: string; className: string }) {
  const percent = Math.round(Math.max(0, Math.min(1, value)) * 100);
  return (
    <div className={className} role="progressbar" aria-label={label} aria-valuemin={0} aria-valuemax={100} aria-valuenow={percent}>
      <div data-tone={tone} style={{ width: `${percent}%` }} />
    </div>
  );
}

/** Presents the four stages and per-file outcomes for the current extraction run. */
/** Formats a byte count in MB with one decimal. */
function megabytes(bytes: number): string {
  return (bytes / (1024 * 1024)).toFixed(1);
}

/** The fourth stage: upload progress, then the server scan, then the scheme count or the reason. */
function MineStage({ mining, onRetry }: { mining: MiningState; onRetry: () => void }) {
  const number = new Intl.NumberFormat();
  const view = mining.status === "running" && mining.progress?.phase === "upload"
    ? {
        state: "active", count: `${mining.progress.filesDone}/${mining.progress.filesTotal}`,
        value: mining.progress.bytesTotal ? mining.progress.bytesDone / mining.progress.bytesTotal : 0,
        note: `Uploading ${megabytes(mining.progress.bytesDone)} of ${megabytes(mining.progress.bytesTotal)} MB`,
      }
    : mining.status === "running"
      ? { state: "active", count: "…", value: 1, note: mining.progress ? "Scanning on the workbench server" : "Starting" }
      : mining.status === "done"
        ? {
            state: "done", count: number.format(mining.scan.schemes), value: 1,
            note: `${mining.scan.schemes === 1 ? "scheme" : "schemes"} · ${number.format(mining.scan.ledger_rows)} lines in ${Math.round(mining.scan.seconds)} s`,
          }
        : mining.status === "idle"
          ? { state: "pending", count: "—", value: 0, note: "Starts after extraction" }
          : { state: mining.status === "failed" ? "failed" : "unavailable", count: "—", value: 0, note: mining.note };
  const busy = mining.status === "running";
  return (
    <div className="nc-stage" data-state={view.state}>
      <div className="nc-stage-title">
        {view.state === "done" ? <CircleCheck size={13} aria-hidden="true" />
          : busy ? <LoaderCircle size={13} className="spin" aria-hidden="true" />
          : view.state === "failed" ? <CircleAlert size={13} aria-hidden="true" />
          : <Radar size={13} aria-hidden="true" />}
        <span>Mine schemes</span>
      </div>
      <span className="nc-stage-count nc-mono">{view.count}</span>
      <Bar className="nc-stage-bar" value={view.value} label="Mine schemes progress" tone={view.state === "done" ? "ok" : view.state === "failed" ? "bad" : "ink"} />
      <span className="nc-stage-note" title={view.note}>
        {view.note}
        {mining.status === "failed" && (
          <> · <button type="button" className="nc-text-button" onClick={onRetry}>Retry</button></>
        )}
      </span>
    </div>
  );
}

export function CaseExtractionStep({ files, results, activeFile, elapsed, running, onLeave, mining, onRetryMining }: CaseExtractionStepProps) {
  const total = files.length;
  const read = results.length + Number(activeFile !== null && activeFile.stage !== "read");
  const extracted = results.filter((file) => file.status === "extracted").length + Number(activeFile?.stage === "index");
  const indexed = results.filter((file) => file.searchText).length;
  const connected = files.some((file) => file.intakeType);
  const failed = results.filter((file) => file.status === "failed").length;
  const stages = [
    { key: "read", label: "Read", icon: BookOpen, count: read, note: "Parsing rows and pages" },
    {
      key: "extract", label: "Extract", icon: ScanText, count: extracted,
      note: failed ? `${failed} couldn't be read` : connected ? "Fields, OCR on scans" : "Fields and rows",
    },
    { key: "index", label: "Index", icon: Database, count: indexed, note: connected ? "Searchable by quote" : "Searchable by field" },
  ] as const;
  // Settled files can't advance further, so a stage is done once every settled file has left it.
  const settled = results.length;
  let activeFound = false;
  const stageStates = stages.map(({ count }) => {
    const done = !running || settled === total || count === total;
    const active = !done && !activeFound;
    if (active) activeFound = true;
    return done ? "done" : active ? "active" : "pending";
  });
  const resultById = new Map(results.map((file) => [file.id, file]));
  const mineBusy = mining.status === "running";
  const title = running ? "Extracting evidence" : mineBusy ? "Mining schemes" : "Extraction complete";
  const subtitle = running || mineBusy
    ? "You can leave this page — we'll keep going and tell you when it's ready."
    : failed
      ? `${failed} ${failed === 1 ? "file" : "files"} couldn't be read. Review what we found before you start.`
      : "Everything is indexed. Review what we found before you start.";

  return (
    <section className="nc-section nc-enter">
      <div className="nc-heading-row">
        <div className="nc-heading">
          <h1 id="new-case-title" tabIndex={-1}>{title}</h1>
          <p>{subtitle}</p>
          {(running || mineBusy) && (
            <button type="button" className="nc-button nc-secondary nc-small nc-leave" onClick={onLeave}>Back to workbench</button>
          )}
        </div>
        <span className="nc-mono nc-elapsed" role="timer" aria-label={`Elapsed ${formatElapsed(elapsed)}`}>{formatElapsed(elapsed)}</span>
      </div>

      <div className="nc-card nc-stages" aria-label="Extraction stages">
        {stages.map(({ key, label, icon: Icon, count, note }, index) => {
          const state = stageStates[index];
          return (
            <div className="nc-stage" key={key} data-state={state}>
              <div className="nc-stage-title">
                {state === "done" ? <CircleCheck size={13} aria-hidden="true" /> : <Icon size={13} aria-hidden="true" />}
                <span>{label}</span>
              </div>
              <span className="nc-stage-count nc-mono">{count}/{total}</span>
              <Bar className="nc-stage-bar" value={total ? count / total : 0} label={`${label} progress`} tone={state === "done" ? "ok" : "ink"} />
              <span className="nc-stage-note">{note}</span>
            </div>
          );
        })}
        <MineStage mining={mining} onRetry={onRetryMining} />
      </div>

      <div className="nc-card nc-results" aria-label="File extraction results" aria-live="polite">
        {files.map((item) => {
          const { id, file, role, intakeType } = item;
          const result = resultById.get(id);
          const stage = activeFile?.id === id ? activeFile.stage : null;
          const model = Boolean(result && wasReadByModel(result));
          const unknown = result?.status === "unprocessed" && intakeType !== undefined;
          const outcome = model ? "model" : unknown ? "unknown" : result?.status ?? (stage ? "running" : "waiting");
          const Icon = evidenceIcon(role, file.name);
          const StatusIcon = stage ? LoaderCircle : model ? ScanText : result?.status === "extracted" ? Check :
            result?.status === "failed" || unknown ? CircleAlert : result ? Minus : Clock3;
          const progress = result ? (result.status === "failed" ? 0.62 : 1) : stage ? STAGE_PROGRESS[stage] : 0;
          const tone = outcome === "extracted" ? "ok" : outcome === "model" || outcome === "unknown" ? "warn"
            : outcome === "failed" ? "bad" : outcome === "unprocessed" ? "mute" : "ink";
          const status = model
            ? `${result?.fields.length ?? 0} ${result?.fields.length === 1 ? "field" : "fields"} · read by model`
            : result?.detail ?? (stage ? fileStageLabel(item, stage) : "Waiting");
          return (
            <div className="nc-result-row" key={id} data-outcome={outcome}>
              <span className="nc-file-icon"><Icon size={15} aria-hidden="true" /></span>
              <span className="nc-file-name">
                <strong title={file.name}>{file.name}</strong>
                <span className="nc-file-meta">{intakeType ? DOCUMENT_TYPE_LABEL[intakeType] : role ? EVIDENCE_ROLES[role].label : "File"}</span>
              </span>
              <Bar className="nc-file-bar" value={progress} label={`Progress for ${file.name}`} tone={tone} />
              <span className="nc-result-status" title={status}>
                <StatusIcon size={13} className={stage ? "spin" : undefined} aria-hidden="true" />
                <span>{status}</span>
              </span>
            </div>
          );
        })}
      </div>
    </section>
  );
}
