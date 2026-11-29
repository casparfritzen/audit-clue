/** Reports measured intake progress and each file's actual parser outcome. */
import { AlertCircle, Check, Clock3, FileSpreadsheet, FileText, LoaderCircle, Minus } from "lucide-react";
import { EVIDENCE_ROLES, type ImportedEvidence, type PendingEvidence } from "../../state/caseIntake";

interface CaseExtractionStepProps {
  files: readonly PendingEvidence[];
  results: readonly ImportedEvidence[];
  elapsed: number;
  running: boolean;
}

/** Formats elapsed milliseconds without deriving progress from a timer. */
export function formatElapsed(milliseconds: number): string {
  const seconds = Math.floor(milliseconds / 1000);
  return `${String(Math.floor(seconds / 60)).padStart(2, "0")}:${String(seconds % 60).padStart(2, "0")}`;
}

/** Displays a stream of finished files plus an explicit unavailable mining stage. */
export function CaseExtractionStep({ files, results, elapsed, running }: CaseExtractionStepProps) {
  const extracted = results.filter((file) => file.status === "extracted").length;
  const failed = results.filter((file) => file.status === "failed").length;
  const stages = [
    { label: "Read", summary: "Files processed", count: `${results.length}/${files.length}`, progress: results.length, state: running ? "active" : "done" },
    { label: "Extract", summary: failed ? `${failed} couldn't be read` : "Tables and text", count: String(extracted), progress: results.length, state: running ? "active" : "done" },
    { label: "Index", summary: "Local source previews", count: String(extracted), progress: results.length, state: running ? "pending" : "done" },
    { label: "Mine schemes", summary: "Unavailable for local cases", count: "—", progress: 0, state: "unavailable" },
  ];
  const resultById = new Map(results.map((file) => [file.id, file]));

  return (
    <section className="nc-section">
      <div className="nc-heading nc-heading-row">
        <div>
          <h1 id="new-case-title" tabIndex={-1}>{running ? "Extracting evidence" : "Extraction complete"}</h1>
          <p>{running ? "Keep this tab open while the browser reads your files." : "Review the files, ledger columns and any items that still need attention."}</p>
        </div>
        <span className="nc-mono nc-muted nc-elapsed"><Clock3 size={15} aria-hidden="true" /> {formatElapsed(elapsed)}</span>
      </div>
      <div className="nc-card nc-stages" aria-label="Extraction stages">
        {stages.map(({ label, summary, count, progress, state }) => (
          <div className="nc-stage" key={label} data-state={state}>
            <div className="nc-stage-title">
              <strong>{label}</strong>
              {state === "done" ? <Check size={15} className="nc-ok" aria-hidden="true" /> : <span className="nc-mono nc-muted">{count}</span>}
            </div>
            <progress max={Math.max(1, files.length)} value={progress} aria-label={label} />
            <span className="nc-muted">{state === "done" && `${count} · `}{summary}</span>
          </div>
        ))}
      </div>

      <div className="nc-card" aria-label="File extraction results" aria-live="polite">
        {files.map(({ id, file, role }, index) => {
          const result = resultById.get(id);
          const reading = running && index === results.length;
          const Icon = role === "document" ? FileText : FileSpreadsheet;
          return (
            <div className="nc-file-row nc-result-row" key={id}>
              <span className="nc-file-icon"><Icon size={16} aria-hidden="true" /></span>
              <span className="nc-file-name">
                <strong>{file.name}</strong>
                <span className="nc-muted">{role ? EVIDENCE_ROLES[role].label : "File"}</span>
              </span>
              <progress className="nc-file-progress" max={1} value={reading ? undefined : Number(Boolean(result))} aria-label={`Progress for ${file.name}`} />
              <span className="nc-result-status" data-outcome={result?.status}>
                {reading ? <LoaderCircle size={15} className="spin" aria-hidden="true" /> :
                  result?.status === "extracted" ? <Check size={15} aria-hidden="true" /> :
                    result?.status === "failed" ? <AlertCircle size={15} aria-hidden="true" /> :
                      <Minus size={15} aria-hidden="true" />}
                {result?.detail ?? (reading ? "Reading source" : "Waiting")}
              </span>
            </div>
          );
        })}
      </div>
    </section>
  );
}
