/**
 * Honest backend-offline panel (Audit Clue Workbench v8). Shown when initial boot calls
 * (`/api/health`, `/overview`, `/leads`) cannot reach the API and no data is loaded.
 * Displays each endpoint's live request status without inventing or caching values.
 */
import { DATASET_LABELS } from "../config";
import type { Loadable } from "../state/loadable";
import type { DatasetKey } from "../types/contract";
import { formatClock } from "../utils/format";

export interface OfflinePanelProps {
  dataset: DatasetKey;
  calls: Array<{ path: string; state: Loadable<unknown> }>;
  /** ISO time the operator last pressed Retry; null until the first manual retry. */
  lastTriedAt: string | null;
  onRetry: () => void;
}

/** Returns right-aligned status copy and semantic color class for a boot endpoint call. */
function callStatusDisplay(state: Loadable<unknown>): { label: string; colorClass: string } {
  if (state.status === "ready") return { label: "OK", colorClass: "text-ok" };
  if (state.status === "error") {
    return { label: state.error ?? "Failed", colorClass: "text-bad-strong" };
  }
  return { label: "Trying…", colorClass: "text-ink-4" };
}

/** Renders the centered offline notice with per-endpoint diagnostics and retry action. */
export function OfflinePanel({ dataset, calls, lastTriedAt, onRetry }: OfflinePanelProps) {
  const retrying = calls.some((call) => call.state.status === "loading");

  return (
    <div
      role="alert"
      className="flex flex-1 items-center justify-center bg-surface-subtle p-8"
    >
      <div className="w-[460px] max-w-full">
        <h1 className="m-0 font-serif text-[23px] leading-[1.2] font-normal text-ink">
          Backend offline
        </h1>
        <p className="mt-1.5 mb-0 text-[12.5px] text-ink-2 [text-wrap:pretty]">
          Audit Clue could not reach the API for {DATASET_LABELS[dataset]}, so nothing is shown. No
          values are guessed or cached in their place.
        </p>

        <div className="mt-4 border-t border-line-strong">
          {calls.map((call) => {
            const { label, colorClass } = callStatusDisplay(call.state);
            return (
              <div
                key={call.path}
                className="flex items-baseline gap-3 border-b border-line py-2 text-[11.5px]"
              >
                <span className="min-w-0 flex-1 font-mono text-[11.5px] text-ink wrap-anywhere">
                  GET {call.path}
                </span>
                <span className={`shrink-0 text-right text-[11.5px] ${colorClass}`}>{label}</span>
              </div>
            );
          })}
        </div>

        <div className="mt-4 flex items-center gap-3">
          <button
            type="button"
            disabled={retrying}
            onClick={onRetry}
            className="h-[32px] cursor-pointer rounded-[8px] border-none bg-ink px-3.5 text-[12.5px] font-medium text-on-ink transition-opacity hover:bg-ink-hover disabled:cursor-default disabled:opacity-50"
          >
            {retrying ? "Retrying…" : "Retry connection"}
          </button>
          <span className="text-[11.5px] text-ink-muted">
            {lastTriedAt ? `Last tried ${formatClock(lastTriedAt)}` : "Health is polled every 60 seconds."}
          </span>
        </div>
      </div>
    </div>
  );
}
