/**
 * Floating Sign-off tray drawer anchored beside the left sidebar (v7 style).
 * Lists 0..10 locally queued accusation drafts for the active dataset, displays the summary
 * of the latest server receipt batch, and launches the 2FA sign-off modal.
 */
import { X } from "lucide-react";
import { useEffect, useState } from "react";
import { getHostedBatchSignOffAvailability } from "../api/client";
import { DATASET_LABELS, DRAFT_LIMITS, HOSTED_WORKBENCH } from "../config";
import type { ReceiptBatch, TrayDraft } from "../state/useTray";
import type { DatasetKey, ReceiptOutcome } from "../types/contract";
import { formatClock } from "../utils/format";
import { RECEIPT_OUTCOME } from "../utils/semantics";
import { VerifySms } from "./VerifySms";

export interface SignOffTrayProps {
  dataset: DatasetKey;
  drafts: TrayDraft[];
  batch: ReceiptBatch | null;
  accuseLocked: boolean;
  leftOffsetPx: number;
  onRemove: (draftId: string) => void;
  onReview: () => void;
  onClose: () => void;
}

const OUTCOME_ORDER: readonly ReceiptOutcome[] = [
  "correct",
  "wrong",
  "recorded",
  "rejected",
  "delivery_unknown",
  "not_sent",
];

function summarizeBatch(batch: ReceiptBatch): string {
  return OUTCOME_ORDER.map((outcome) => ({
    outcome,
    count: batch.receipts.filter((receipt) => receipt.outcome === outcome).length,
  }))
    .filter((entry) => entry.count > 0)
    .map((entry) => `${entry.count} ${RECEIPT_OUTCOME[entry.outcome].label.toLowerCase()}`)
    .join(", ");
}

function clampLeft(leftOffsetPx: number): number {
  if (typeof window === "undefined") return Math.max(8, leftOffsetPx);
  return Math.max(10, Math.min(leftOffsetPx, Math.max(10, window.innerWidth - 450)));
}

/** Renders the floating left-anchored sign-off tray drawer. */
export function SignOffTray({
  dataset,
  drafts,
  batch,
  accuseLocked,
  leftOffsetPx,
  onRemove,
  onReview,
  onClose,
}: SignOffTrayProps) {
  const [hostedAvailable, setHostedAvailable] = useState(false);
  useEffect(() => {
    if (!HOSTED_WORKBENCH || dataset !== "final") return;
    let mounted = true;
    void getHostedBatchSignOffAvailability().then(
      (available) => {
        if (mounted) setHostedAvailable(available);
      },
      () => {
        if (mounted) setHostedAvailable(false);
      }
    );
    return () => {
      mounted = false;
    };
  }, [dataset]);

  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);

  const batchSummary = batch ? summarizeBatch(batch) : "";
  const signoffLocked = HOSTED_WORKBENCH ? dataset !== "final" || !hostedAvailable : accuseLocked;
  const signoffDisabled = signoffLocked || drafts.length === 0;
  const signoffStatus = signoffLocked
    ? HOSTED_WORKBENCH ? "Submissions locked" : "Accusations locked on Final"
    : HOSTED_WORKBENCH ? "Live SMS required to submit" : "One SMS code signs the batch";

  return (
    <div className="fixed inset-0 z-50 bg-[var(--color-scrim-drawer,color-mix(in_srgb,var(--color-backdrop)_14%,transparent))]" onClick={onClose}>
      <aside
        role="dialog"
        aria-modal="true"
        aria-labelledby="signoff-tray-title"
        onClick={(event) => event.stopPropagation()}
        style={{ left: clampLeft(leftOffsetPx) }}
        className="absolute top-2.5 bottom-2.5 flex w-[440px] max-w-[calc(100vw-20px)] flex-col overflow-hidden rounded-xl border border-line-strong bg-paper shadow-[16px_0_48px_var(--color-shadow-panel,rgb(0_0_0/0.18))]"
      >
        <header className="flex h-[58px] shrink-0 items-center gap-2.5 border-b border-line pr-3 pl-5">
          <h2 id="signoff-tray-title" className="text-[15.5px] font-medium whitespace-nowrap text-ink">
            Sign-off tray
          </h2>
          <span className="min-w-0 truncate text-[13px] text-ink-muted">
            {DATASET_LABELS[dataset]} · {drafts.length} of {DRAFT_LIMITS.maxDrafts}
          </span>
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
          {HOSTED_WORKBENCH && dataset === "final" && <VerifySms />}
          {drafts.length === 0 ? (
            <p className="m-0 p-5 text-[14px] text-pretty text-ink-3">
              Nothing queued. Open a scheme where the documents prove an actor, then use Draft accusation.
            </p>
          ) : (
            drafts.map((item) => {
              const entryCount = item.draft.transaction_ids.length;
              const docCount = item.draft.document_ids.length;
              const hasOverride = item.overridden.length > 0;
              return (
                <div key={item.draftId} className="flex items-start gap-3 border-b border-line px-5 py-4">
                  <span className="min-w-0 flex-1">
                    <span className="block text-[14.5px] font-medium text-ink wrap-anywhere">
                      {item.draft.name}{" "}
                      <span className="font-mono text-[13px] font-normal text-ink-3 tabular-nums">
                        #{item.draft.employee_id}
                      </span>
                    </span>
                    <span className="mt-0.5 block text-[13.5px] text-ink-3 wrap-anywhere">{item.leadTitle}</span>
                    <span className="mt-0.5 block text-[13px] text-ink-muted">
                      {entryCount} {entryCount === 1 ? "entry" : "entries"} · {docCount}{" "}
                      {docCount === 1 ? "document" : "documents"}
                    </span>
                    {hasOverride ? (
                      <span className="mt-1 block text-[13px] text-bad">
                        Overrides a failed check ({item.overridden.join(", ")})
                      </span>
                    ) : null}
                    {item.lastOutcome ? (
                      <span className="mt-1 block text-[13px] text-warn">
                        Last attempt: {RECEIPT_OUTCOME[item.lastOutcome].label.toLowerCase()}
                        {item.lastOutcome === "delivery_unknown" ? " — reconcile standing claims first" : ""}
                      </span>
                    ) : null}
                  </span>
                  <button
                    type="button"
                    onClick={() => onRemove(item.draftId)}
                    aria-label={`Remove ${item.draft.name}`}
                    className="h-[30px] shrink-0 cursor-pointer rounded-[7px] border-0 bg-line-faint px-2.5 text-[13.5px] text-ink hover:bg-tab-active"
                  >
                    Remove
                  </button>
                </div>
              );
            })
          )}

          {batch !== null ? (
            <p className="m-0 px-5 py-3.5 text-[13.5px] text-ink-3">
              Last receipts {formatClock(batch.receivedAt)}
              {batchSummary ? ` — ${batchSummary}` : ""}
            </p>
          ) : null}
        </div>

        <footer className="flex shrink-0 items-center gap-2.5 border-t border-line px-5 py-3.5">
          <span className={`min-w-0 text-[13px] text-balance ${signoffLocked ? "text-warn" : "text-ink-muted"}`}>
            {signoffStatus}
          </span>
          <button
            type="button"
            disabled={signoffDisabled}
            onClick={onReview}
            className="ml-auto h-[38px] shrink-0 cursor-pointer rounded-[8px] border-0 bg-rose-ink px-4 text-[14.5px] font-medium whitespace-nowrap text-on-rose transition-opacity hover:bg-rose-ink/90 disabled:cursor-not-allowed disabled:opacity-35"
          >
            {HOSTED_WORKBENCH ? "Review batch" : "Review and send"}
          </button>
        </footer>
      </aside>
    </div>
  );
}
