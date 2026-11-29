/**
 * Floating Standing Claims drawer anchored beside the left sidebar (v7 style).
 * Displays live read-only claims from `GET /api/datasets/{ds}/accusations`, their server
 * status pills, match counts, fetch timestamp, and a manual Refresh control.
 */
import { Loader2, X } from "lucide-react";
import { useEffect } from "react";
import { DATASET_LABELS } from "../config";
import type { ClaimsSnapshot } from "../state/useWorkbench";
import type { DatasetKey } from "../types/contract";
import { formatClock } from "../utils/format";
import { CLAIM_STATUS, TONE_BADGE } from "../utils/semantics";

export interface StandingClaimsDrawerProps {
  dataset: DatasetKey;
  claims: ClaimsSnapshot;
  leftOffsetPx: number;
  onRefresh: () => void;
  onClose: () => void;
}

function clampLeft(leftOffsetPx: number): number {
  if (typeof window === "undefined") return Math.max(8, leftOffsetPx);
  return Math.max(10, Math.min(leftOffsetPx, Math.max(10, window.innerWidth - 450)));
}

/** Renders the floating left-anchored standing claims drawer. */
export function StandingClaimsDrawer({
  dataset,
  claims,
  leftOffsetPx,
  onRefresh,
  onClose,
}: StandingClaimsDrawerProps) {
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);

  const list = claims.claims;
  const busy = claims.status === "loading";

  return (
    <div className="fixed inset-0 z-50 bg-[var(--color-scrim-drawer,color-mix(in_srgb,var(--color-backdrop)_14%,transparent))]" onClick={onClose}>
      <aside
        role="dialog"
        aria-modal="true"
        aria-labelledby="standing-claims-title"
        onClick={(event) => event.stopPropagation()}
        style={{ left: clampLeft(leftOffsetPx) }}
        className="absolute top-2.5 bottom-2.5 flex w-[440px] max-w-[calc(100vw-20px)] flex-col overflow-hidden rounded-xl border border-line-strong bg-paper shadow-[16px_0_48px_var(--color-shadow-panel,rgb(0_0_0/0.18))]"
      >
        <header className="flex h-[58px] shrink-0 items-center gap-2.5 border-b border-line pr-3 pl-5">
          <h2 id="standing-claims-title" className="text-[15.5px] font-medium whitespace-nowrap text-ink">
            Standing claims
          </h2>
          <span className="min-w-0 truncate text-[13px] text-ink-muted">{DATASET_LABELS[dataset]}</span>
          <button
            type="button"
            onClick={onClose}
            aria-label="Close"
            autoFocus
            className="ml-auto grid size-[30px] shrink-0 cursor-pointer place-items-center rounded-[7px] border-0 bg-transparent text-ink-3 hover:bg-selected hover:text-ink"
          >
            <X size={16} aria-hidden="true" />
          </button>
        </header>

        <div className="min-h-0 flex-1 overflow-y-auto">
          {claims.status === "error" ? (
            <p
              role="alert"
              className="mx-5 mt-4 mb-0 rounded-[8px] bg-bad-banner px-3 py-2.5 text-[13.5px] text-bad-strong"
            >
              Refresh failed: {claims.error ?? "request error"}.
              {list !== null ? " Showing the last fetched list." : ""}
            </p>
          ) : null}

          {list === null ? (
            busy ? (
              <p className="m-0 flex items-center gap-2 p-5 text-[14px] text-ink-3" role="status">
                <Loader2 size={14} className="spin shrink-0 text-ink-muted" aria-hidden="true" />
                Loading standing claims…
              </p>
            ) : (
              <p className="m-0 p-5 text-[14px] text-ink-3">
                Standing claims unavailable. Use Refresh to check Cortea.
              </p>
            )
          ) : list.length === 0 ? (
            <p className="m-0 p-5 text-[14px] text-ink-3">No standing claims on this dataset.</p>
          ) : (
            list.map((claim) => {
              const status = CLAIM_STATUS[claim.status];
              const entryCount = claim.transaction_ids.length;
              return (
                <div key={claim.accusation_id} className="border-b border-line px-5 py-4">
                  <div className="flex items-center gap-2">
                    <span className="min-w-0 text-[14.5px] font-medium text-ink wrap-anywhere">{claim.name}</span>
                    <span className="shrink-0 font-mono text-[13px] text-ink-3 tabular-nums">
                      #{claim.employee_id}
                    </span>
                    <span
                      className={`ml-auto inline-flex h-6 shrink-0 items-center rounded-[6px] px-2 text-[14px] whitespace-nowrap ${TONE_BADGE[status.tone]}`}
                    >
                      {status.label}
                    </span>
                  </div>
                  <div className="mt-1 text-[13px] text-ink-4">
                    {entryCount} {entryCount === 1 ? "entry" : "entries"} · {claim.entries_matched ?? "—"} matched ·
                    sent {formatClock(claim.submitted_at)}
                  </div>
                </div>
              );
            })
          )}
        </div>

        <footer className="flex shrink-0 items-center gap-2.5 border-t border-line px-5 py-3.5">
          <span className="text-[13px] whitespace-nowrap text-ink-muted">
            {claims.fetchedAt ? `Fetched ${formatClock(claims.fetchedAt)}` : "Not fetched yet"}
          </span>
          <button
            type="button"
            disabled={busy}
            onClick={onRefresh}
            className="ml-auto h-9 shrink-0 cursor-pointer rounded-[8px] border-0 bg-btn-secondary px-3.5 text-[14px] text-ink hover:bg-btn-secondary-hover disabled:cursor-not-allowed disabled:opacity-50"
          >
            {busy ? "Refreshing…" : "Refresh"}
          </button>
        </footer>
      </aside>
    </div>
  );
}
