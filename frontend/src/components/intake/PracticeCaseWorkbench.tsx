/** Routes the Practice evidence case and presents its saved, revision-bound audit workflow. */
import { useEffect, useRef, useState, type FormEvent } from "react";
import { ApiError, describeError, TransportError } from "../../api/client";
import { DOCUMENT_TYPE_LABEL } from "../../api/intake";
import {
  createPracticeCaseId,
  executePracticeCase,
  isPracticeCaseId,
  type PracticeCaseId,
  type PracticeCaseOperation,
  type PracticeMatchId,
  type PracticeSnapshot,
} from "../../api/practiceCase";
import { PRACTICE_CASE_HASH, PRACTICE_CASE_LIMITS } from "../../config";
import { formatDateTime } from "../../utils/format";
import { Banner } from "../ui/Banner";
import { Button } from "../ui/Button";
import { StateMessage } from "../ui/StateMessage";
import { PracticeMatchGrid, PracticeNeonReading } from "./PracticeCaseEvidence";

const CONTROL = "w-full rounded-[6px] border border-line-strong bg-paper px-2.5 py-2 text-[13px] font-normal";
const PANEL = "rounded-[10px] border border-card-border bg-paper";

type PracticeRoute = { kind: "index" } | { kind: "case"; id: PracticeCaseId } | { kind: "invalid" };
type CaseResult = { kind: "saved"; snapshot: PracticeSnapshot } | { kind: "failed"; error: unknown };
type InitialCreation = { id: PracticeCaseId; request: Promise<CaseResult> };
type CaseView =
  | { kind: "ready"; snapshot: PracticeSnapshot }
  | { kind: "pending"; snapshot: PracticeSnapshot | null; operation: PracticeCaseOperation }
  | { kind: "missing" }
  | {
    kind: "failed";
    snapshot: PracticeSnapshot | null;
    operation: PracticeCaseOperation;
    failure: "stale" | "unknown" | "error";
    detail: string;
  };

const OPERATION_COPY: Record<PracticeCaseOperation["kind"], { pending: string; failed: string; retry: string }> = {
  load: { pending: "Loading Practice case…", failed: "Couldn’t open the case", retry: "Retry loading case" },
  create: { pending: "Preparing Practice evidence…", failed: "Couldn’t prepare the case", retry: "Retry case setup" },
  confirm: { pending: "Saving matches…", failed: "Couldn’t confirm the matches", retry: "Retry confirmation" },
  read: { pending: "Running Neon review…", failed: "Couldn’t complete the Neon review", retry: "Retry Neon review" },
  signoff: { pending: "Saving sign-off…", failed: "Couldn’t save the sign-off", retry: "Retry sign-off" },
};

/** Reserves the Practice path while leaving regular intake document hashes to the intake queue. */
export function parsePracticeRoute(hash: string): PracticeRoute | null {
  if (hash === PRACTICE_CASE_HASH) return { kind: "index" };
  if (!hash.startsWith(`${PRACTICE_CASE_HASH}/`)) return null;
  const id = hash.slice(PRACTICE_CASE_HASH.length + 1);
  return isPracticeCaseId(id) ? { kind: "case", id } : { kind: "invalid" };
}

/** Keeps the result of a request that may resolve before the case route renders. */
function run(id: PracticeCaseId, operation: PracticeCaseOperation): Promise<CaseResult> {
  return executePracticeCase(id, operation).then(
    (snapshot): CaseResult => ({ kind: "saved", snapshot }),
    (error: unknown): CaseResult => ({ kind: "failed", error }),
  );
}

/** Retains the exact attempted operation until the user retries or reloads the persisted case. */
function settle(result: CaseResult, operation: PracticeCaseOperation, snapshot: PracticeSnapshot | null): CaseView {
  if (result.kind === "saved") return { kind: "ready", snapshot: result.snapshot };
  const { error } = result;
  if (operation.kind === "load" && error instanceof ApiError && error.status === 404) return { kind: "missing" };

  let failure: "stale" | "unknown" | "error" = "error";
  if (operation.kind !== "create" && operation.kind !== "load" && error instanceof ApiError && error.status === 409) {
    failure = "stale";
  } else if (operation.kind !== "load" && (error instanceof TransportError ||
    (error instanceof ApiError && (error.code === "malformed_response" ||
      (error.status >= 500 && operation.kind !== "read"))))) {
    failure = "unknown";
  }
  return { kind: "failed", snapshot, operation, failure, detail: describeError(error) };
}

/** Shows the active operation, or an explicit action to recover from a failure. */
function OperationStatus({ view, send }: { view: CaseView; send: (operation: PracticeCaseOperation) => void }) {
  switch (view.kind) {
    case "ready":
      return null;
    case "pending":
      return <StateMessage kind="loading" title={OPERATION_COPY[view.operation.kind].pending} className={PANEL} />;
    case "missing":
      return (
        <StateMessage
          kind="error"
          title="No saved case at this address"
          detail="If you were preparing this case, retry setup using the same case ID."
          action={<Button onClick={() => send({ kind: "create" })}>Retry case setup</Button>}
          className={PANEL}
        />
      );
    case "failed": {
      const copy = OPERATION_COPY[view.operation.kind];
      const canReload = view.operation.kind !== "load" && view.operation.kind !== "create";
      return (
        <Banner tone={view.failure === "error" ? "bad" : "warn"}
          title={view.failure === "unknown" ? "The save status is unknown" : copy.failed}>
          <p className="m-0">{view.detail}</p>
          <div className="mt-2 flex flex-wrap gap-2">
            {view.failure !== "stale" &&
              <Button size="sm" onClick={() => send(view.operation)}>{copy.retry}</Button>}
            {canReload && <Button size="sm" onClick={() => send({ kind: "load" })}>Load saved case</Button>}
          </div>
        </Banner>
      );
    }
  }
}

/** Collects a separate selection for each match and the auditor's explicit confirmation. */
function ConfirmMatches({
  snapshot,
  disabled,
  send,
}: {
  snapshot: Extract<PracticeSnapshot, { status: "proposed" }>;
  disabled: boolean;
  send: (operation: PracticeCaseOperation) => void;
}) {
  const [selection, setSelection] = useState<ReadonlySet<PracticeMatchId>>(() => new Set());
  const [auditor, setAuditor] = useState("");
  const canConfirm = snapshot.matches.every((match) => selection.has(match.match_id)) && auditor.trim().length > 0;

  /** Binds the confirmation to exactly the selections and revision visible on screen. */
  function confirm(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (disabled || !canConfirm) return;
    const [first, second] = snapshot.matches;
    send({
      kind: "confirm",
      body: { revision: snapshot.revision, auditor: auditor.trim(), match_ids: [first.match_id, second.match_id] },
    });
  }

  return (
    <form onSubmit={confirm}>
      <fieldset disabled={disabled} className="grid min-w-0 gap-3">
        <legend className="mb-2 text-base font-semibold">Review both matches</legend>
        <PracticeMatchGrid matches={snapshot.matches} renderSelection={(match) => (
          <label className="flex min-h-8 cursor-pointer items-center gap-2 text-sm font-medium">
            <input
              className="h-4 w-4 accent-ink"
              type="checkbox"
              checked={selection.has(match.match_id)}
              onChange={(event) => {
                const checked = event.currentTarget.checked;
                setSelection((previous) => {
                  const next = new Set(previous);
                  if (checked) next.add(match.match_id);
                  else next.delete(match.match_id);
                  return next;
                });
              }}
            />
            Confirm {DOCUMENT_TYPE_LABEL[match.document_type].toLowerCase()} match
          </label>
        )} />
        <div className={`${PANEL} flex flex-wrap items-end gap-3 p-4`}>
          <label className="grid w-full max-w-xs gap-1 text-xs font-medium">
            Auditor name
            <input className={CONTROL} value={auditor} maxLength={PRACTICE_CASE_LIMITS.auditor}
              onChange={(event) => setAuditor(event.currentTarget.value)} required />
          </label>
          <Button type="submit" variant="primary" disabled={!canConfirm}>Confirm matches</Button>
        </div>
      </fieldset>
    </form>
  );
}

/** Records a human decision only after a reconciled reading is visible. */
function SignoffForm({
  revision,
  disabled,
  send,
}: {
  revision: number;
  disabled: boolean;
  send: (operation: PracticeCaseOperation) => void;
}) {
  const [auditor, setAuditor] = useState("");
  const [note, setNote] = useState("");
  const canSign = auditor.trim().length > 0 && note.trim().length > 0;

  /** Submits the sign-off on the same revision as the auditor's reading. */
  function signoff(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (disabled || !canSign) return;
    send({ kind: "signoff", body: { revision, auditor: auditor.trim(), note: note.trim() } });
  }

  return (
    <form onSubmit={signoff} className={`${PANEL} p-4`}>
      <fieldset disabled={disabled} className="grid min-w-0 gap-3">
        <legend className="mb-1 text-base font-semibold">Internal sign-off</legend>
        <label className="grid max-w-xs gap-1 text-xs font-medium">
          Auditor name
          <input className={CONTROL} value={auditor} maxLength={PRACTICE_CASE_LIMITS.auditor}
            onChange={(event) => setAuditor(event.currentTarget.value)} required />
        </label>
        <label className="grid gap-1 text-xs font-medium">
          Sign-off note
          <textarea className={`${CONTROL} resize-y`} rows={3} value={note}
            maxLength={PRACTICE_CASE_LIMITS.signoffNote} onChange={(event) => setNote(event.currentTarget.value)} required />
        </label>
        <Button type="submit" variant="primary" className="justify-self-start" disabled={!canSign}>Sign off</Button>
      </fieldset>
    </form>
  );
}

/** Displays the persisted internal decision and its recorded actor and time. */
function Receipt({ signoff }: { signoff: NonNullable<PracticeSnapshot["signoff"]> }) {
  return (
    <section aria-labelledby="practice-receipt-heading" className={`${PANEL} p-4`}>
      <h3 id="practice-receipt-heading" className="m-0 text-base font-semibold text-ok">Sign-off receipt</h3>
      <p className="m-0 mt-1 text-sm">
        Signed by <strong>{signoff.auditor}</strong> · <time dateTime={signoff.signed_at}>{formatDateTime(signoff.signed_at)}</time>
      </p>
      <p className="m-0 mt-2 text-sm whitespace-pre-wrap wrap-anywhere">{signoff.note}</p>
    </section>
  );
}

/** Limits the next action to the lifecycle status returned by the server. */
function CaseContents({
  snapshot,
  disabled,
  send,
}: {
  snapshot: PracticeSnapshot;
  disabled: boolean;
  send: (operation: PracticeCaseOperation) => void;
}) {
  if (snapshot.status === "proposed") return <ConfirmMatches snapshot={snapshot} disabled={disabled} send={send} />;
  return (
    <>
      {snapshot.signoff && <Receipt signoff={snapshot.signoff} />}
      <PracticeMatchGrid matches={snapshot.matches} />
      <p className="m-0 px-1 text-xs text-ink-2">
        Matches confirmed by <strong>{snapshot.confirmation.auditor}</strong> ·{" "}
        <time dateTime={snapshot.confirmation.confirmed_at}>{formatDateTime(snapshot.confirmation.confirmed_at)}</time>
      </p>
      {snapshot.status === "confirmed" ? (
        <section className={`${PANEL} flex flex-wrap items-center justify-between gap-3 p-4`}>
          <h3 className="m-0 text-base font-semibold">Review the confirmed evidence</h3>
          <Button variant="primary" disabled={disabled} onClick={() => send({ kind: "read", body: { revision: snapshot.revision } })}>
            Run Neon review
          </Button>
        </section>
      ) : (
        <PracticeNeonReading reading={snapshot.reading} matches={snapshot.matches} />
      )}
      {snapshot.status === "read" && (
        snapshot.reading.conclusion === "reconciled"
          ? <SignoffForm revision={snapshot.revision} disabled={disabled} send={send} />
          : <Banner tone="warn" title="Internal sign-off is blocked">A reconciled Neon reading is required.</Banner>
      )}
    </>
  );
}

/** Loads a case on navigation and keeps pending writes scoped to this case ID. */
function PracticeCase({ id, initialCreation }: { id: PracticeCaseId; initialCreation?: Promise<CaseResult> }) {
  const [creation] = useState(() => initialCreation);
  const [view, setView] = useState<CaseView>(() => ({
    kind: "pending", snapshot: null, operation: { kind: creation ? "create" : "load" },
  }));
  const sending = useRef(false);
  const snapshot = view.kind === "missing" ? null : view.snapshot;

  useEffect(() => {
    let current = true;
    const operation: PracticeCaseOperation = { kind: creation ? "create" : "load" };
    void (creation ?? run(id, operation)).then((result) => {
      if (current) setView(settle(result, operation, null));
    });
    return () => { current = false; };
  }, [creation, id]);

  /** Sends a user-selected command once and renders only the resulting saved snapshot. */
  async function send(operation: PracticeCaseOperation) {
    if (sending.current || view.kind === "pending") return;
    sending.current = true;
    setView({ kind: "pending", snapshot, operation });
    const result = await run(id, operation);
    setView(settle(result, operation, snapshot));
    sending.current = false;
  }

  return (
    <>
      {snapshot && <CaseContents snapshot={snapshot} disabled={view.kind !== "ready"} send={send} />}
      <OperationStatus view={view} send={send} />
    </>
  );
}

/** Opens a case through an explicit creation click or reads it from its bookmarkable hash. */
export function PracticeCaseWorkbench({ route }: { route: PracticeRoute }) {
  const [creation, setCreation] = useState<InitialCreation | null>(null);

  useEffect(() => {
    if (creation && route.kind === "case" && route.id === creation.id) setCreation(null);
  }, [creation, route]);

  /** Saves the client-generated ID in the URL before sending the idempotent create request. */
  function start() {
    if (window.location.hash !== PRACTICE_CASE_HASH) return;
    const id = createPracticeCaseId();
    window.location.hash = `${PRACTICE_CASE_HASH}/${id}`;
    setCreation({ id, request: run(id, { kind: "create" }) });
  }

  return (
    <main className="mx-auto grid max-w-[1040px] gap-3 px-3 pb-6 md:px-5">
      <header className="grid gap-1 px-1 py-2">
        <h2 className="m-0 text-[24px] leading-tight font-semibold tracking-tight">Practice evidence case</h2>
        <p className="m-0 text-sm text-ink-2">Review a synthetic invoice and bank statement against the Practice ledger.</p>
        {route.kind === "case" && <p className="m-0 font-mono text-xs text-ink-2 wrap-anywhere">Case {route.id}</p>}
      </header>
      {route.kind === "index" ? (
        <section className={`${PANEL} p-4`}>
          <p className="m-0 mb-3 text-sm">Check both ledger matches, run the Neon review, and record an internal sign-off.</p>
          <Button variant="primary" onClick={start}>Start Practice case</Button>
        </section>
      ) : route.kind === "case" ? (
        <PracticeCase key={route.id} id={route.id}
          initialCreation={creation?.id === route.id ? creation.request : undefined} />
      ) : (
        <StateMessage kind="error" title="Invalid Practice case link"
          action={<a href={PRACTICE_CASE_HASH}>Open Practice evidence cases</a>} className={PANEL} />
      )}
    </main>
  );
}
