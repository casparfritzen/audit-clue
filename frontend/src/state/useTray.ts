/**
 * Sign-off tray state: 0..10 local accusation drafts per dataset plus the latest batch of
 * server receipts. Drafts never leave the browser until the operator passes both factors.
 * Receipts are stored exactly as the server returned them.
 */
import { useCallback, useState } from "react";
import { DRAFT_LIMITS } from "../config";
import type { AccusationDraft, CheckCode, DatasetKey, Receipt, ReceiptOutcome } from "../types/contract";

/** One queued draft. `overridden` lists failed blocking checks the operator acknowledged. */
export interface TrayDraft {
  draftId: string;
  leadId: string;
  leadTitle: string;
  draft: AccusationDraft;
  overridden: CheckCode[];
  /** Outcome of the last submission attempt when the draft stayed in the tray. */
  lastOutcome: ReceiptOutcome | null;
}

/** Receipts of one confirmed batch, with the local time they arrived. */
export interface ReceiptBatch {
  receivedAt: string;
  receipts: Receipt[];
}

export type AddDraftResult = "added" | "replaced" | "full";

// Uploaded cases add keys at runtime, so every read must handle a missing dataset.
type PerDataset<T> = Partial<Record<DatasetKey, T>>;

/** Shared empty tray for datasets without drafts. */
export const NO_DRAFTS: TrayDraft[] = [];

/** Outcomes after which a draft leaves the tray: Cortea answered for it. */
const SETTLED: readonly ReceiptOutcome[] = ["correct", "wrong", "recorded"];

let draftCounter = 0;

function nextDraftId(): string {
  draftCounter += 1;
  return `draft-${Date.now().toString(36)}-${draftCounter}`;
}

/** Manages tray drafts and receipt batches for both datasets. */
export function useTray() {
  const [drafts, setDrafts] = useState<PerDataset<TrayDraft[]>>({ practice: [], final: [] });
  const [batches, setBatches] = useState<PerDataset<ReceiptBatch | null>>({ practice: null, final: null });

  /** Adds a draft, or replaces the existing draft of the same scheme. Refuses an 11th draft. */
  const addDraft = useCallback(
    (
      dataset: DatasetKey,
      input: { leadId: string; leadTitle: string; draft: AccusationDraft; overridden: CheckCode[] }
    ): AddDraftResult => {
      const current = drafts[dataset] ?? NO_DRAFTS;
      const existing = current.find((item) => item.leadId === input.leadId);
      if (!existing && current.length >= DRAFT_LIMITS.maxDrafts) return "full";
      const entry: TrayDraft = { ...input, draftId: existing?.draftId ?? nextDraftId(), lastOutcome: null };
      setDrafts((prev) => ({
        ...prev,
        [dataset]: existing
          ? (prev[dataset] ?? NO_DRAFTS).map((item) => (item.leadId === input.leadId ? entry : item))
          : [...(prev[dataset] ?? NO_DRAFTS), entry],
      }));
      return existing ? "replaced" : "added";
    },
    [drafts]
  );

  const removeDraft = useCallback((dataset: DatasetKey, draftId: string) => {
    setDrafts((prev) => ({ ...prev, [dataset]: (prev[dataset] ?? NO_DRAFTS).filter((item) => item.draftId !== draftId) }));
  }, []);

  /**
   * Stores a receipt batch. Drafts with a settled outcome leave the tray; all others stay and
   * carry their last outcome so the operator reconciles before a resend.
   * @param batchDraftIds Draft IDs in the order they were submitted (receipt `index` order).
   */
  const applyReceipts = useCallback((dataset: DatasetKey, batchDraftIds: string[], receipts: Receipt[]) => {
    const outcomeByDraft = new Map<string, ReceiptOutcome>();
    for (const receipt of receipts) {
      const draftId = batchDraftIds[receipt.index];
      if (draftId !== undefined) outcomeByDraft.set(draftId, receipt.outcome);
    }
    setDrafts((prev) => ({
      ...prev,
      [dataset]: (prev[dataset] ?? NO_DRAFTS)
        .filter((item) => {
          const outcome = outcomeByDraft.get(item.draftId);
          return outcome === undefined || !SETTLED.includes(outcome);
        })
        .map((item) => {
          const outcome = outcomeByDraft.get(item.draftId);
          return outcome === undefined ? item : { ...item, lastOutcome: outcome };
        }),
    }));
    setBatches((prev) => ({ ...prev, [dataset]: { receivedAt: new Date().toISOString(), receipts } }));
  }, []);

  /**
   * Flags drafts whose submission got no answer. This is a local warning, not a receipt:
   * no batch is stored and the drafts stay in the tray.
   */
  const markDeliveryUnknown = useCallback((dataset: DatasetKey, draftIds: string[]) => {
    setDrafts((prev) => ({
      ...prev,
      [dataset]: (prev[dataset] ?? NO_DRAFTS).map((item) =>
        draftIds.includes(item.draftId) ? { ...item, lastOutcome: "delivery_unknown" as const } : item
      ),
    }));
  }, []);

  return { drafts, batches, addDraft, removeDraft, applyReceipts, markDeliveryUnknown };
}
