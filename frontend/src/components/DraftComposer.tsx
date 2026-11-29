/**
 * Centered v7 accusation draft modal.
 * Starts from the server-assembled `draft_reasoning` (or the existing tray draft when editing),
 * lets the operator edit reasoning within CONTRACT.md §4.9 bounds (50..4,000 chars), inspect or
 * adjust cited entries and held documents in a compact collapsible panel, acknowledge any failed
 * blocking checks, and queue the draft locally in the sign-off tray.
 */
import { ChevronDown, ChevronRight, RotateCcw } from "lucide-react";
import { useEffect, useMemo, useState } from "react";
import { CHECK_LABELS, DATASET_LABELS, DRAFT_LIMITS } from "../config";
import type { AddDraftResult, TrayDraft } from "../state/useTray";
import type {
  AccusationDraft,
  CheckCode,
  DatasetKey,
  LeadDetail,
  Person,
  Reading,
  ReadingCheck,
} from "../types/contract";
import { reasoningState } from "../utils/draftRules";
import { formatUsd } from "../utils/format";
import { PULL_STATE, TONE_TEXT } from "../utils/semantics";

export interface DraftComposerProps {
  dataset: DatasetKey;
  lead: LeadDetail;
  reading: Reading;
  actor: Person;
  blocking: ReadingCheck[];
  existingDraft: TrayDraft | null;
  trayCount: number;
  onAdd: (draft: AccusationDraft, overridden: CheckCode[]) => AddDraftResult;
  onClose: () => void;
}

function initialDocuments(lead: LeadDetail, reading: Reading): Set<string> {
  const held = new Set(lead.documents.map((doc) => doc.document_id));
  const cited = reading.quotes
    .filter((quote) => quote.verified !== "not_found" && held.has(quote.document_id))
    .map((quote) => quote.document_id);
  const base = cited.length > 0 ? cited : lead.documents.map((doc) => doc.document_id);
  return new Set(base.slice(0, DRAFT_LIMITS.maxDocuments));
}

function toggleIn(set: ReadonlySet<string>, value: string): Set<string> {
  const next = new Set(set);
  if (next.has(value)) next.delete(value);
  else next.add(value);
  return next;
}

/** Renders the centered accusation draft modal with live CONTRACT.md §4.9 validation. */
export function DraftComposer({
  dataset,
  lead,
  reading,
  actor,
  blocking,
  existingDraft,
  trayCount,
  onAdd,
  onClose,
}: DraftComposerProps) {
  const heldEntries = useMemo(
    () => lead.entries.filter((item) => item.pull === "held").map((item) => item.entry_number),
    [lead.entries]
  );

  const [reasoning, setReasoning] = useState(() => existingDraft?.draft.reasoning ?? reading.draft_reasoning);
  const [entries, setEntries] = useState<ReadonlySet<string>>(() =>
    existingDraft ? new Set(existingDraft.draft.transaction_ids) : new Set(heldEntries)
  );
  const [documents, setDocuments] = useState<ReadonlySet<string>>(() =>
    existingDraft ? new Set(existingDraft.draft.document_ids) : initialDocuments(lead, reading)
  );
  const [acknowledged, setAcknowledged] = useState(() =>
    existingDraft !== null &&
    blocking.length > 0 &&
    blocking.every((check) => existingDraft.overridden.includes(check.code))
  );
  const [showCited, setShowCited] = useState(false);
  const [trayFull, setTrayFull] = useState(false);

  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);

  const inTray = existingDraft !== null;
  const text = reasoningState(reasoning);
  const entriesValid = entries.size >= 1 && entries.size <= DRAFT_LIMITS.maxEntries;
  const docsValid = documents.size >= 1 && documents.size <= DRAFT_LIMITS.maxDocuments;
  const full = !inTray && trayCount >= DRAFT_LIMITS.maxDrafts;
  const canSubmit =
    text.state === "ok" &&
    entriesValid &&
    docsValid &&
    (blocking.length === 0 || acknowledged) &&
    !full;

  const orderedEntries = useMemo(
    () => lead.entries.map((item) => item.entry_number).filter((id) => entries.has(id)),
    [entries, lead.entries]
  );

  const entrySummary =
    orderedEntries.length === 0
      ? "0 entries"
      : orderedEntries.length <= 3
        ? orderedEntries.join(", ")
        : `${orderedEntries.slice(0, 3).join(", ")} +${orderedEntries.length - 3} more`;

  const blockingTitle =
    blocking.length === 1
      ? `${CHECK_LABELS[blocking[0].code]} failed`
      : `${blocking.length} checks failed`;

  const submit = () => {
    if (!canSubmit) return;
    const result = onAdd(
      {
        name: actor.name,
        employee_id: actor.employee_id,
        transaction_ids: orderedEntries,
        document_ids: lead.documents.map((doc) => doc.document_id).filter((id) => documents.has(id)),
        reasoning: reasoning.trim(),
      },
      blocking.map((item) => item.code)
    );
    if (result === "full") {
      setTrayFull(true);
      return;
    }
    onClose();
  };

  return (
    <div
      className="fixed inset-0 z-[60] grid place-items-center bg-[var(--color-scrim-modal,color-mix(in_srgb,var(--color-backdrop)_35%,transparent))] p-6"
      onClick={onClose}
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-labelledby="draft-composer-title"
        onClick={(event) => event.stopPropagation()}
        className="flex max-h-[calc(100vh-48px)] w-[640px] max-w-full flex-col overflow-hidden rounded-[14px] bg-paper shadow-[0_24px_64px_var(--color-shadow-modal,rgb(0_0_0/0.4))]"
      >
        <header className="shrink-0 px-6 pt-[22px]">
          <div className="text-[13px] text-ink-muted">Draft accusation · {DATASET_LABELS[dataset]}</div>
          <div className="mt-1 flex flex-wrap items-baseline gap-2.5">
            <h2 id="draft-composer-title" className="text-[20px] font-semibold tracking-[-0.015em] text-ink">
              {actor.name}
            </h2>
            <span className="font-mono text-[14px] text-ink-3 tabular-nums">#{actor.employee_id}</span>
          </div>
          <div className="mt-0.5 text-[14px] text-ink-3 wrap-anywhere">
            {entrySummary} · {documents.size} {documents.size === 1 ? "document" : "documents"}
          </div>
        </header>

        <div className="flex min-h-0 flex-1 flex-col gap-3.5 overflow-y-auto px-6 py-[18px]">
          {blocking.length > 0 ? (
            <div role="alert" className="rounded-[9px] bg-bad-banner px-3.5 py-3">
              <div className="text-[14.5px] font-medium text-bad-strong">{blockingTitle}</div>
              {blocking.map((item) => (
                <p key={item.code} className="mt-1 mb-0 text-[13.5px] text-ink-body wrap-anywhere">
                  {item.detail}
                  {item.source ? (
                    <span className="mt-0.5 block font-mono text-[12px] text-ink-3">{item.source}</span>
                  ) : null}
                </p>
              ))}
              <label className="mt-2.5 flex cursor-pointer items-center gap-2 text-[14px] text-ink">
                <input
                  type="checkbox"
                  checked={acknowledged}
                  onChange={(event) => setAcknowledged(event.target.checked)}
                  className="size-4 shrink-0 accent-rose-ink"
                />
                Override this failed check for this draft
              </label>
            </div>
          ) : null}

          <div className="rounded-[9px] border border-line bg-surface-subtle text-[13px]">
            <button
              type="button"
              aria-expanded={showCited}
              onClick={() => setShowCited((prev) => !prev)}
              className="flex w-full cursor-pointer items-center justify-between gap-2.5 rounded-[9px] border-0 bg-transparent px-3.5 py-2.5 text-left text-[13.5px] text-ink"
            >
              <span className="flex items-center gap-1.5 font-medium">
                {showCited ? (
                  <ChevronDown size={13} className="text-ink-muted" aria-hidden="true" />
                ) : (
                  <ChevronRight size={13} className="text-ink-muted" aria-hidden="true" />
                )}
                Cited entries &amp; documents
              </span>
              <span className={`font-mono text-[12px] tabular-nums ${entriesValid && docsValid ? "text-ink-3" : "text-bad"}`}>
                {entries.size} / {lead.entries.length} entries · {documents.size} / {lead.documents.length} docs
              </span>
            </button>

            {showCited ? (
              <div className="flex flex-col gap-3 border-t border-line px-3.5 py-3">
                <fieldset className="m-0 border-0 p-0">
                  <legend className="flex w-full items-center gap-2 text-[13px] font-medium text-ink-3">
                    <span>
                      Entry numbers ({entries.size} / {lead.entries.length})
                    </span>
                    <span className="ml-auto flex gap-1.5">
                      <button
                        type="button"
                        onClick={() => setEntries(new Set(heldEntries))}
                        className="h-[22px] cursor-pointer rounded-[5px] border-0 bg-btn-secondary px-1.5 text-[11px] text-ink hover:bg-btn-secondary-hover"
                      >
                        Held only
                      </button>
                      <button
                        type="button"
                        onClick={() =>
                          setEntries(
                            new Set(lead.entries.slice(0, DRAFT_LIMITS.maxEntries).map((item) => item.entry_number))
                          )
                        }
                        className="h-[22px] cursor-pointer rounded-[5px] border-0 bg-btn-secondary px-1.5 text-[11px] text-ink hover:bg-btn-secondary-hover"
                      >
                        All
                      </button>
                    </span>
                  </legend>
                  <ul className="mt-1.5 m-0 list-none space-y-0.5 p-0">
                    {lead.entries.map((item) => {
                      const pull = PULL_STATE[item.pull];
                      return (
                        <li key={item.entry_number}>
                          <label className="flex cursor-pointer items-center gap-2 py-0.5 text-[13px] text-ink">
                            <input
                              type="checkbox"
                              checked={entries.has(item.entry_number)}
                              onChange={() => setEntries((prev) => toggleIn(prev, item.entry_number))}
                              className="h-3.5 w-3.5 shrink-0 accent-ink"
                            />
                            <span className="font-mono text-[13px] tabular-nums">{item.entry_number}</span>
                            <span className="font-mono text-[12px] text-ink-3 tabular-nums">
                              {formatUsd(item.amount)}
                            </span>
                            <span className={`ml-auto text-[12.5px] ${TONE_TEXT[pull.tone]}`}>{pull.label}</span>
                          </label>
                        </li>
                      );
                    })}
                  </ul>
                </fieldset>

                <fieldset className="m-0 border-0 border-t border-line p-0 pt-2">
                  <legend className="text-[13px] font-medium text-ink-3">
                    Held documents ({documents.size} / {lead.documents.length})
                  </legend>
                  <ul className="mt-1.5 m-0 list-none space-y-1 p-0">
                    {lead.documents.map((doc) => (
                      <li key={doc.document_id}>
                        <label className="flex cursor-pointer items-start gap-2 text-[13px] text-ink">
                          <input
                            type="checkbox"
                            checked={documents.has(doc.document_id)}
                            onChange={() => setDocuments((prev) => toggleIn(prev, doc.document_id))}
                            className="mt-0.5 h-3.5 w-3.5 shrink-0 accent-ink"
                          />
                          <span className="min-w-0">
                            <span className="block font-mono text-[12.5px] text-ink wrap-anywhere">{doc.filename}</span>
                            <span className="block font-mono text-[12px] text-ink-muted wrap-anywhere">
                              {doc.document_id}
                            </span>
                          </span>
                        </label>
                      </li>
                    ))}
                  </ul>
                </fieldset>
              </div>
            ) : null}
          </div>

          <div>
            <div className="mb-1.5 flex items-baseline gap-2">
              <label htmlFor="draft-reasoning" className="text-[14px] text-ink-3">
                Reasoning
              </label>
              {reasoning !== reading.draft_reasoning ? (
                <button
                  type="button"
                  onClick={() => setReasoning(reading.draft_reasoning)}
                  className="inline-flex cursor-pointer items-center gap-1 rounded-[6px] border-0 bg-transparent px-1.5 py-0.5 text-[13px] text-ink-3 hover:bg-selected hover:text-ink"
                >
                  <RotateCcw size={12} aria-hidden="true" />
                  Reset
                </button>
              ) : null}
              <span
                aria-live="polite"
                className={`ml-auto shrink-0 text-[13px] whitespace-nowrap tabular-nums ${
                  text.state === "ok" ? "text-ink-muted" : "text-bad"
                }`}
              >
                {text.length.toLocaleString("en-US")} / {DRAFT_LIMITS.reasoningMax.toLocaleString("en-US")}
              </span>
            </div>
            <textarea
              id="draft-reasoning"
              rows={11}
              value={reasoning}
              onChange={(event) => setReasoning(event.target.value)}
              spellCheck={false}
              aria-invalid={text.state !== "ok"}
              aria-describedby="draft-reasoning-note"
              className="w-full resize-y rounded-[9px] border border-line-strong bg-paper px-3.5 py-3 text-[14px] leading-[1.6] text-ink outline-none focus:border-ink"
            />
            <p id="draft-reasoning-note" className="mt-1.5 mb-0 text-[13px] text-ink-muted">
              Assembled by the server from verified quotes, entries and held documents.
            </p>
          </div>

          {!entriesValid || !docsValid || full || trayFull ? (
            <div role="alert" className="space-y-1 text-[13px] text-bad">
              {entries.size < 1 ? <p className="m-0">Select at least 1 Entry number.</p> : null}
              {entries.size > DRAFT_LIMITS.maxEntries ? (
                <p className="m-0">Select at most {DRAFT_LIMITS.maxEntries} Entry numbers.</p>
              ) : null}
              {documents.size < 1 ? <p className="m-0">Select at least 1 held document.</p> : null}
              {documents.size > DRAFT_LIMITS.maxDocuments ? (
                <p className="m-0">Select at most {DRAFT_LIMITS.maxDocuments} held documents.</p>
              ) : null}
              {full || trayFull ? (
                <p className="m-0">
                  Tray is full ({DRAFT_LIMITS.maxDrafts} of {DRAFT_LIMITS.maxDrafts}). Remove a draft first.
                </p>
              ) : null}
            </div>
          ) : null}
        </div>

        <footer className="flex shrink-0 items-center justify-end gap-2 px-6 pt-3.5 pb-[18px]">
          <button
            type="button"
            onClick={onClose}
            className="h-[38px] cursor-pointer rounded-[8px] border-0 bg-btn-secondary px-3.5 text-[14.5px] text-ink hover:bg-btn-secondary-hover"
          >
            Cancel
          </button>
          <button
            type="button"
            disabled={!canSubmit}
            onClick={submit}
            className="h-[38px] shrink-0 cursor-pointer rounded-[8px] border-0 bg-ink px-4 text-[14.5px] font-medium whitespace-nowrap text-on-ink transition-opacity hover:bg-ink-hover disabled:cursor-not-allowed disabled:opacity-30"
          >
            {inTray ? "Update draft" : "Add to tray"}
          </button>
        </footer>
      </div>
    </div>
  );
}
