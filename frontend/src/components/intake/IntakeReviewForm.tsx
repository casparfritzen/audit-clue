/** Auditor review form with persisted event details and an explicit stale-save recovery flow. */
import { Circle, CircleCheck, CircleX, Save, TriangleAlert } from "lucide-react";
import { useState, type FormEvent } from "react";
import { ApiError, describeError, TransportError } from "../../api/client";
import { getIntakeDocument, REVIEW_DECISIONS, saveIntakeReview, type IntakeDocument, type ReviewDecision } from "../../api/intake";
import { formatDateTime } from "../../utils/format";
import type { Semantic } from "../../utils/semantics";
import { Banner } from "../ui/Banner";
import { Button } from "../ui/Button";
import { StatusBadge } from "../ui/StatusBadge";

export const REVIEW_STATUS: Record<ReviewDecision | "pending", Semantic> = {
  approved: { label: "Approved", tone: "ok", Icon: CircleCheck },
  rejected: { label: "Rejected", tone: "bad", Icon: CircleX },
  needs_evidence: { label: "Needs evidence", tone: "warn", Icon: TriangleAlert },
  pending: { label: "Awaiting review", tone: "mute", Icon: Circle },
};

const CONTROL = "w-full rounded-[6px] border border-line-strong bg-paper px-2.5 py-2 text-[13px]";

type ReviewAction =
  | { kind: "idle" | "saving" | "saved" | "reloaded" }
  | { kind: "error"; message: string }
  | { kind: "reconcile" | "reloading"; message: string };

/** Edits a decision against the version the auditor can see. */
export function IntakeReviewForm({
  document,
  onUpdate,
}: {
  document: IntakeDocument;
  onUpdate: (latest: IntakeDocument) => void;
}) {
  const previous = document.review;
  const [reviewer, setReviewer] = useState(previous?.reviewer ?? "");
  const [decision, setDecision] = useState<ReviewDecision | "">(previous?.decision ?? "");
  const [note, setNote] = useState(previous?.note ?? "");
  const [action, setAction] = useState<ReviewAction>({ kind: "idle" });
  const changed = !previous || previous.reviewer !== reviewer.trim() ||
    previous.decision !== decision || previous.note !== note.trim();
  const needsReload = action.kind === "reconcile" || action.kind === "reloading";
  const busy = action.kind === "saving" || action.kind === "reloading";

  /** Saves a new review event and reconciles before retrying a stale or ambiguous write. */
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy || needsReload || !changed || !decision || !reviewer.trim() || !note.trim()) return;
    setAction({ kind: "saving" });
    try {
      const latest = await saveIntakeReview(document, { reviewer: reviewer.trim(), decision, note: note.trim() });
      onUpdate(latest);
      setAction({ kind: "saved" });
    } catch (error) {
      if (error instanceof ApiError && error.status === 409) {
        setAction({ kind: "reconcile", message: "A newer review was saved. Load it to compare with your edits." });
      } else if (error instanceof TransportError || (error instanceof ApiError &&
        (error.status >= 500 || error.code === "malformed_response"))) {
        setAction({ kind: "reconcile", message: "The save status is unknown. Load the latest review before retrying." });
      } else {
        setAction({ kind: "error", message: describeError(error) });
      }
    }
  }

  /** Refreshes the saved version while keeping the auditor's unsaved edits in the form. */
  async function loadSavedReview() {
    if (action.kind !== "reconcile") return;
    setAction({ kind: "reloading", message: action.message });
    try {
      onUpdate(await getIntakeDocument(document.document_id));
      setAction({ kind: "reloaded" });
    } catch (error) {
      setAction({ kind: "reconcile", message: `Couldn’t load the latest review. ${describeError(error)}` });
    }
  }

  return (
    <aside aria-labelledby="intake-review-title" className="min-w-0 rounded-[10px] border border-card-border bg-paper">
      <div className="border-b border-line-soft px-4 py-3">
        <h2 id="intake-review-title" className="m-0 text-[14px] font-semibold">Auditor review</h2>
      </div>
      <div className="grid gap-4 p-4">
        <div aria-label="Latest saved review" className="grid gap-1 rounded-[7px] bg-surface-subtle p-3">
          <p className="m-0 text-[11.5px] font-medium text-ink-2">Latest saved review</p>
          <StatusBadge semantic={previous ? REVIEW_STATUS[previous.decision] : REVIEW_STATUS.pending} />
          {previous ? (
            <>
              <p className="m-0 text-[12px] text-ink-2 wrap-anywhere">
                {previous.reviewer} · <time dateTime={previous.reviewed_at}>{formatDateTime(previous.reviewed_at)}</time>
              </p>
              <p className="m-0 text-[13px] whitespace-pre-wrap wrap-anywhere">{previous.note}</p>
            </>
          ) : null}
        </div>
        <form onSubmit={submit} onChange={() => {
          if (!busy && !needsReload && action.kind !== "idle") setAction({ kind: "idle" });
        }}>
          <fieldset disabled={busy} className="grid gap-3">
            <label className="grid gap-1 font-medium">
              Reviewer
              <input value={reviewer} onChange={(event) => setReviewer(event.target.value)} required className={CONTROL} />
            </label>
            <label className="grid gap-1 font-medium">
              Decision
              <select
                value={decision}
                onChange={(event) => {
                  const value = event.target.value;
                  setDecision(REVIEW_DECISIONS.find((option) => option === value) ?? "");
                }}
                required
                className={CONTROL}
              >
                <option value="" disabled>Select a decision</option>
                {REVIEW_DECISIONS.map((value) => <option key={value} value={value}>{REVIEW_STATUS[value].label}</option>)}
              </select>
            </label>
            <label className="grid gap-1 font-medium">
              Review note
              <textarea
                rows={4}
                value={note}
                onChange={(event) => setNote(event.target.value)}
                required
                className={`${CONTROL} resize-y font-normal`}
              />
            </label>
            <Button
              type="submit"
              variant="primary"
              icon={Save}
              busy={action.kind === "saving"}
              disabled={needsReload || !changed || !decision || !reviewer.trim() || !note.trim()}
            >
              {action.kind === "saving" ? "Saving review…" : "Save review"}
            </Button>
          </fieldset>
        </form>
        {action.kind === "saved" ? (
          <Banner tone="ok" title="Review saved" />
        ) : action.kind === "error" ? (
          <Banner tone="bad" title="Couldn’t save the review">{action.message}</Banner>
        ) : action.kind === "reconcile" || action.kind === "reloading" ? (
          <Banner tone="warn" title="Check the saved review">
            <p className="m-0">{action.message}</p>
            <Button className="mt-2" size="sm" busy={action.kind === "reloading"} onClick={loadSavedReview}>
              Reload saved review
            </Button>
          </Banner>
        ) : action.kind === "reloaded" ? (
          <Banner tone="mute" title="Latest review loaded">
            {changed ? "Your edits are still in the form." : "The saved review matches the form."}
          </Banner>
        ) : null}
      </div>
    </aside>
  );
}
