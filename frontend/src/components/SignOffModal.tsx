/**
 * Centered v7 sign-off modal for batched accusation submission (1..10 drafts per Vonage SMS).
 *   Step 1  Frozen batch summary + Factor 1 operator passphrase -> POST /accuse/start-2fa.
 *   Step 2  Destination hint, channel and live expiry countdown + 6-digit OTP -> POST /accuse/confirm.
 *   Step 3  Per-draft server receipts or explicit delivery_unknown state + inline/drawer reconciliation.
 * The OTP is never displayed. Mock hints are strictly gated behind `MOCK_ENABLED`.
 */
import { X } from "lucide-react";
import { useEffect, useState, type FormEvent } from "react";
import {
  ApiError,
  DeliveryUnknownError,
  TransportError,
  confirmAccuse,
  describeError,
  extractFieldErrors,
  getAccusations,
  start2fa,
} from "../api/client";
import { DATASET_LABELS, MOCK_ENABLED, OTP_LENGTH } from "../config";
import { failed, idle, loading, ready, type Loadable } from "../state/loadable";
import type { TrayDraft } from "../state/useTray";
import type {
  AccusationDraft,
  AccusationsResponse,
  Claim,
  ConfirmResponse,
  DatasetKey,
  DraftFieldError,
  Receipt,
  Start2faResponse,
} from "../types/contract";
import { formatClockSeconds, secondsUntil } from "../utils/format";
import { CLAIM_STATUS, RECEIPT_OUTCOME, TONE_BADGE } from "../utils/semantics";

export interface SignOffModalProps {
  dataset: DatasetKey;
  batch: TrayDraft[];
  onClose: () => void;
  onReceipts: (draftIds: string[], receipts: Receipt[]) => void;
  onDeliveryUnknown: (draftIds: string[]) => void;
  onSettled: () => void;
  onOpenClaims: () => void;
}

type Step = "review" | "otp" | "receipts";

function matchClaim(claims: Claim[], draft: AccusationDraft | undefined): Claim | null {
  if (!draft) return null;
  return (
    claims.find(
      (claim) =>
        claim.status !== "withdrawn" &&
        claim.employee_id === draft.employee_id &&
        claim.transaction_ids.some((id) => draft.transaction_ids.includes(id))
    ) ?? null
  );
}

function ReconcileNote({
  claims,
  claim,
  fetchedAt,
}: {
  claims: Claim[] | null;
  claim: Claim | null;
  fetchedAt: string | null;
}) {
  if (claims === null) return <span className="text-ink-3">Not reconciled yet.</span>;
  if (claim === null) {
    return (
      <span className="text-ink-body">
        Not in standing claims as of <span className="font-mono tabular-nums">{formatClockSeconds(fetchedAt)}</span>.
      </span>
    );
  }
  const semantic = CLAIM_STATUS[claim.status];
  return (
    <span className="inline-flex flex-wrap items-center gap-1.5 text-ink">
      Found in standing claims: <span className="font-mono">{claim.accusation_id}</span>
      <span className={`inline-flex h-[18px] items-center rounded-[4px] px-1.5 text-[11px] ${TONE_BADGE[semantic.tone]}`}>
        {semantic.label}
      </span>
    </span>
  );
}

/** Renders the three-step 2FA sign-off dialog in the v7 card layout. */
export function SignOffModal({
  dataset,
  batch,
  onClose,
  onReceipts,
  onDeliveryUnknown,
  onSettled,
  onOpenClaims,
}: SignOffModalProps) {
  const [step, setStep] = useState<Step>("review");
  const [passphrase, setPassphrase] = useState("");
  const [code, setCode] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [fieldErrors, setFieldErrors] = useState<DraftFieldError[]>([]);
  const [challenge, setChallenge] = useState<Start2faResponse | null>(null);
  const [result, setResult] = useState<ConfirmResponse | null>(null);
  const [noAnswer, setNoAnswer] = useState(false);
  const [reconcile, setReconcile] = useState<Loadable<AccusationsResponse>>(idle());
  const [nowMs, setNowMs] = useState(() => Date.now());

  const draftIds = batch.map((item) => item.draftId);
  const localDrafts = batch.map((item) => item.draft);
  const frozenDrafts = challenge?.drafts ?? localDrafts;

  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape" && !busy) onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [busy, onClose]);

  useEffect(() => {
    if (step !== "otp") return;
    const timer = window.setInterval(() => setNowMs(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, [step]);

  const remaining = challenge ? secondsUntil(challenge.expires_at, nowMs) : null;
  const expired = remaining !== null && remaining <= 0;

  const submitPassphrase = async (event: FormEvent) => {
    event.preventDefault();
    if (busy || passphrase.trim().length === 0) return;
    setBusy(true);
    setError(null);
    setFieldErrors([]);
    try {
      const response = await start2fa(dataset, { operator_passphrase: passphrase, drafts: localDrafts });
      setChallenge(response);
      setPassphrase("");
      setCode("");
      setNowMs(Date.now());
      setStep("otp");
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) {
        setError("Passphrase rejected (401 bad_passphrase). No code was sent.");
      } else if (err instanceof ApiError && err.status === 403) {
        setError("Accusations are locked on the server (403 accusation_locked). No code was sent.");
      } else if (err instanceof ApiError && err.status === 422) {
        const errors = extractFieldErrors(err.body);
        setFieldErrors(errors);
        setError(
          errors.length > 0
            ? `The server rejected ${errors.length} field${errors.length === 1 ? "" : "s"} (422). No code was sent.`
            : "The server rejected the batch (422). No code was sent."
        );
      } else if (err instanceof TransportError) {
        setError(`${err.message}. No code is confirmed as sent.`);
      } else {
        setError(describeError(err));
      }
    } finally {
      setBusy(false);
    }
  };

  const submitCode = async (event: FormEvent) => {
    event.preventDefault();
    if (busy || challenge === null || code.length !== OTP_LENGTH || expired) return;
    setBusy(true);
    setError(null);
    try {
      const response = await confirmAccuse(dataset, { request_id: challenge.request_id, code });
      if (!response.verified) {
        setError("Code not verified. Nothing was submitted to Cortea. Check the code and try again.");
        setCode("");
        return;
      }
      setResult(response);
      setStep("receipts");
      onReceipts(draftIds, response.receipts);
      onSettled();
    } catch (err) {
      if (err instanceof DeliveryUnknownError) {
        setNoAnswer(true);
        setStep("receipts");
        onDeliveryUnknown(draftIds);
        onSettled();
      } else {
        setError(`${describeError(err)}. Nothing is confirmed as submitted.`);
      }
    } finally {
      setBusy(false);
    }
  };

  const runReconcile = async () => {
    setReconcile((prev) => loading(prev.data));
    try {
      const payload = await getAccusations(dataset);
      setReconcile(ready(payload));
      onSettled();
    } catch (err) {
      setReconcile((prev) => failed(describeError(err), prev.data));
    }
  };

  const stepNum = step === "review" ? 1 : step === "otp" ? 2 : 3;
  const heading =
    step === "review"
      ? `Confirm ${localDrafts.length} accusation${localDrafts.length === 1 ? "" : "s"}`
      : step === "otp"
        ? "Enter the SMS code"
        : "Receipts";

  const receipts = result?.receipts ?? [];
  const hasUnknown = noAnswer || receipts.some((receipt) => receipt.outcome === "delivery_unknown");
  const reconciledClaims = reconcile.data?.claims ?? null;
  const unindexedErrors = fieldErrors.filter((item) => item.index < 0 || item.index >= localDrafts.length);

  return (
    <div className="fixed inset-0 z-[60] grid place-items-center bg-backdrop/50 p-5">
      <div
        role="dialog"
        aria-modal="true"
        aria-labelledby="signoff-title"
        className="flex max-h-[calc(100vh-40px)] w-[560px] max-w-full flex-col overflow-hidden rounded-[12px] bg-paper shadow-[0_24px_64px_rgb(0_0_0/0.4)]"
      >
        <header className="shrink-0 px-5 pt-[18px]">
          <div className="flex items-center">
            <span className="text-[11.5px] text-ink-muted">
              Sign-off · {DATASET_LABELS[dataset]} · step {stepNum} of 3
            </span>
            <button
              type="button"
              disabled={busy}
              onClick={onClose}
              aria-label="Close"
              className="ml-auto grid h-[26px] w-[26px] cursor-pointer place-items-center rounded-[6px] border-0 bg-transparent text-ink-3 hover:bg-selected disabled:cursor-not-allowed disabled:opacity-40"
            >
              <X size={14} aria-hidden="true" />
            </button>
          </div>
          <h2 id="signoff-title" className="mt-0.5 text-[17px] font-semibold tracking-[-0.015em] text-ink">
            {heading}
          </h2>
          <div className="mt-3 flex gap-1" aria-hidden="true">
            {[1, 2, 3].map((n) => (
              <span
                key={n}
                className={`h-[3px] flex-1 rounded-[2px] ${n <= stepNum ? "bg-ink" : "bg-card-border"}`}
              />
            ))}
          </div>
        </header>

        <div className="min-h-0 flex-1 overflow-y-auto px-5 py-3.5">
          {step === "review" ? (
            <form id="signoff-review" onSubmit={submitPassphrase}>
              <div>
                {batch.map((item, index) => {
                  const rowErrors = fieldErrors.filter((err) => err.index === index);
                  const entryCount = item.draft.transaction_ids.length;
                  return (
                    <div key={item.draftId} className="border-b border-line py-2 text-[12.5px]">
                      <div className="font-medium text-ink wrap-anywhere">
                        {item.draft.name}{" "}
                        <span className="font-mono text-[11.5px] font-normal text-ink-3 tabular-nums">
                          #{item.draft.employee_id}
                        </span>
                      </div>
                      <div className="text-[11.5px] text-ink-4 wrap-anywhere">
                        {item.leadTitle} · {entryCount} {entryCount === 1 ? "entry" : "entries"}
                      </div>
                      {item.overridden.length > 0 ? (
                        <div className="mt-0.5 text-[11.5px] text-bad">
                          Overrides failed check: {item.overridden.join(", ")}
                        </div>
                      ) : null}
                      {rowErrors.map((err, errorIdx) => (
                        <div key={errorIdx} className="mt-0.5 text-[11.5px] text-bad wrap-anywhere">
                          422 · <span className="font-mono">{err.field}</span>: {err.message}
                        </div>
                      ))}
                    </div>
                  );
                })}
              </div>

              {unindexedErrors.length > 0 ? (
                <ul className="mt-2 m-0 list-none space-y-1 p-0 text-[11.5px] text-bad">
                  {unindexedErrors.map((item, index) => (
                    <li key={index}>
                      422 · <span className="font-mono">{item.field}</span>: {item.message}
                    </li>
                  ))}
                </ul>
              ) : null}

              <label className="mt-3.5 block">
                <span className="mb-1 block text-[12px] text-ink-3">Operator passphrase</span>
                <input
                  type="password"
                  value={passphrase}
                  onChange={(event) => setPassphrase(event.target.value)}
                  autoComplete="off"
                  autoFocus
                  className="h-[36px] w-full rounded-[7px] border border-line-strong bg-paper px-2.5 text-[13px] text-ink outline-none focus:border-ink"
                />
              </label>
              {MOCK_ENABLED ? (
                <p className="mt-1.5 mb-0 text-[11.5px] text-ink-muted">
                  Mock: &quot;wrong&quot; returns 401, &quot;locked&quot; returns 403.
                </p>
              ) : null}
            </form>
          ) : null}

          {step === "otp" && challenge ? (
            <form id="signoff-otp" onSubmit={submitCode}>
              <p className="m-0 text-[12.5px] text-ink-body">
                A code was sent to <span className="font-mono text-ink">{challenge.destination_hint}</span> via{" "}
                {challenge.channel === "sms" ? "SMS" : "sandbox"}. It expires at{" "}
                <span className="font-mono text-ink tabular-nums">{formatClockSeconds(challenge.expires_at)}</span>
                {remaining !== null ? (expired ? " (expired)" : ` (${remaining} s left)`) : ""} and signs all{" "}
                {frozenDrafts.length} draft{frozenDrafts.length === 1 ? "" : "s"}.
              </p>

              {challenge.channel === "sandbox" ? (
                <p className="mt-1.5 mb-0 text-[11.5px] text-ink-3">
                  Sandbox channel: the code is written to the server log only. This screen never shows a code.
                </p>
              ) : null}

              <input
                type="text"
                inputMode="numeric"
                pattern={`[0-9]{${OTP_LENGTH}}`}
                maxLength={OTP_LENGTH}
                value={code}
                onChange={(event) => setCode(event.target.value.replace(/\D/g, "").slice(0, OTP_LENGTH))}
                placeholder={"0".repeat(OTP_LENGTH)}
                autoComplete="one-time-code"
                autoFocus
                disabled={expired}
                aria-label={`${OTP_LENGTH}-digit verification code`}
                className="mt-3.5 block h-[44px] w-[172px] rounded-[8px] border border-line-strong bg-paper px-3 font-mono text-[20px] tracking-[0.28em] text-ink tabular-nums outline-none focus:border-ink disabled:bg-mute-bg"
              />

              {MOCK_ENABLED ? (
                <p className="mt-1.5 mb-0 text-[11.5px] text-ink-muted">
                  Mock: 000000 not verified · 999999 delivery unknown · 888888 rejected.
                </p>
              ) : null}

              {expired ? (
                <div
                  role="alert"
                  className="mt-3 flex flex-wrap items-center justify-between gap-2.5 rounded-[8px] bg-warn-bg px-3 py-2 text-[11.5px] text-warn"
                >
                  <span>The code expired. Nothing was submitted.</span>
                  <button
                    type="button"
                    onClick={() => {
                      setChallenge(null);
                      setError(null);
                      setStep("review");
                    }}
                    className="h-[28px] cursor-pointer rounded-[6px] border-0 bg-paper px-2.5 text-[11.5px] font-medium text-ink hover:bg-selected"
                  >
                    Back to step 1
                  </button>
                </div>
              ) : null}

              {busy ? (
                <p role="status" className="mt-2.5 mb-0 text-[11.5px] text-ink-3">
                  Submitting to Cortea (timeout 90 s). Keep this window open.
                </p>
              ) : null}
            </form>
          ) : null}

          {step === "receipts" ? (
            <div>
              {noAnswer ? (
                <div
                  role="alert"
                  className="mb-2.5 rounded-[8px] bg-warn-bg px-3 py-2.5 text-[12px] text-warn"
                >
                  <div className="font-medium">Delivery unknown — the submission got no answer</div>
                  <p className="mt-1 mb-0 text-ink-body">
                    No receipt arrived, so none is shown. Cortea may have recorded some or all of the{" "}
                    {frozenDrafts.length} draft{frozenDrafts.length === 1 ? "" : "s"}. Reconcile standing claims before
                    any resend. The drafts stay in the tray.
                  </p>
                </div>
              ) : null}

              {noAnswer
                ? frozenDrafts.map((draft, index) => {
                    const unknownSemantic = RECEIPT_OUTCOME.delivery_unknown;
                    const claim = reconciledClaims ? matchClaim(reconciledClaims, draft) : null;
                    return (
                      <div key={index} className="border-b border-line py-2.5 text-[12.5px]">
                        <div className="flex items-center gap-1.5">
                          <span className="min-w-0 font-medium text-ink wrap-anywhere">{draft.name}</span>
                          <span className="shrink-0 font-mono text-[11.5px] text-ink-3 tabular-nums">
                            #{draft.employee_id}
                          </span>
                          <span
                            className={`ml-auto inline-flex h-[20px] shrink-0 items-center rounded-[5px] px-[7px] text-[11.5px] whitespace-nowrap ${TONE_BADGE[unknownSemantic.tone]}`}
                          >
                            {unknownSemantic.label}
                          </span>
                        </div>
                        <div className="mt-0.5 text-[12px] text-ink-body">
                          <ReconcileNote
                            claims={reconciledClaims}
                            claim={claim}
                            fetchedAt={reconcile.data?.fetched_at ?? null}
                          />
                        </div>
                        <div className="mt-0.5 text-[11.5px] text-ink-muted">
                          No accusation ID · — of {draft.transaction_ids.length} entries matched
                        </div>
                      </div>
                    );
                  })
                : receipts.map((receipt) => {
                    const semantic = RECEIPT_OUTCOME[receipt.outcome];
                    const claim =
                      reconciledClaims && receipt.outcome === "delivery_unknown"
                        ? matchClaim(reconciledClaims, frozenDrafts[receipt.index])
                        : null;
                    return (
                      <div key={receipt.index} className="border-b border-line py-2.5 text-[12.5px]">
                        <div className="flex items-center gap-1.5">
                          <span className="min-w-0 font-medium text-ink wrap-anywhere">
                            {receipt.name}
                          </span>
                          <span className="shrink-0 font-mono text-[11.5px] text-ink-3 tabular-nums">
                            #{receipt.employee_id}
                          </span>
                          <span
                            className={`ml-auto inline-flex h-[20px] shrink-0 items-center rounded-[5px] px-[7px] text-[11.5px] whitespace-nowrap ${TONE_BADGE[semantic.tone]}`}
                          >
                            {semantic.label}
                          </span>
                        </div>
                        <div className="mt-0.5 text-[12px] text-ink-body wrap-anywhere">{receipt.message}</div>
                        <div className="mt-0.5 text-[11.5px] text-ink-muted">
                          {receipt.accusation_id ?? "No accusation ID"} · {receipt.entries_matched ?? "—"} of{" "}
                          {receipt.entries_cited ?? "—"} entries matched
                        </div>
                        {receipt.outcome === "delivery_unknown" && reconciledClaims !== null ? (
                          <div className="mt-1 text-[11.5px]">
                            <ReconcileNote
                              claims={reconciledClaims}
                              claim={claim}
                              fetchedAt={reconcile.data?.fetched_at ?? null}
                            />
                          </div>
                        ) : null}
                      </div>
                    );
                  })}

              {!noAnswer && receipts.length === 0 ? (
                <p className="py-2.5 text-[12px] text-ink-3">
                  The server verified the code but returned 0 receipts. Reconcile standing claims.
                </p>
              ) : null}

              {hasUnknown || receipts.length === 0 || reconcile.data !== null ? (
                <div className="mt-3 flex flex-wrap items-center gap-2">
                  <button
                    type="button"
                    disabled={reconcile.status === "loading"}
                    onClick={runReconcile}
                    className="h-[32px] cursor-pointer rounded-[7px] border-0 bg-btn-secondary px-3 text-[12px] text-ink hover:bg-btn-secondary-hover disabled:cursor-not-allowed disabled:opacity-50"
                  >
                    {reconcile.status === "loading" ? "Reconciling…" : "Reconcile standing claims"}
                  </button>
                  <button
                    type="button"
                    onClick={onOpenClaims}
                    className="h-[32px] cursor-pointer rounded-[7px] border-0 bg-transparent px-2.5 text-[12px] text-ink-3 hover:bg-selected hover:text-ink"
                  >
                    Open standing claims
                  </button>
                  {reconcile.status === "error" ? (
                    <span role="alert" className="w-full text-[11.5px] text-bad">
                      Reconcile failed: {reconcile.error}
                    </span>
                  ) : reconcile.data ? (
                    <span className="w-full text-[11.5px] text-ink-3">
                      Cortea lists {reconcile.data.claims.length} standing claim
                      {reconcile.data.claims.length === 1 ? "" : "s"} · fetched{" "}
                      <span className="font-mono tabular-nums">{formatClockSeconds(reconcile.data.fetched_at)}</span>
                    </span>
                  ) : null}
                </div>
              ) : null}
            </div>
          ) : null}

          {error ? (
            <p
              role="alert"
              className="mt-3 mb-0 rounded-[7px] bg-bad-banner px-3 py-2 text-[11.5px] text-bad-strong"
            >
              {error}
            </p>
          ) : null}
        </div>

        <footer className="flex shrink-0 items-center justify-end gap-2 px-5 pt-2.5 pb-4">
          <button
            type="button"
            disabled={busy}
            onClick={onClose}
            className="h-[34px] cursor-pointer rounded-[7px] border-0 bg-btn-secondary px-3.5 text-[12.5px] text-ink hover:bg-btn-secondary-hover disabled:cursor-not-allowed disabled:opacity-40"
          >
            {step === "receipts" ? "Done" : "Cancel"}
          </button>

          {step === "review" ? (
            <button
              type="submit"
              form="signoff-review"
              disabled={busy || passphrase.trim().length === 0}
              className="h-[34px] cursor-pointer rounded-[7px] border-0 bg-rose-ink px-3.5 text-[12.5px] font-medium text-on-rose transition-opacity hover:bg-rose-ink/90 disabled:cursor-not-allowed disabled:opacity-40"
            >
              {busy ? "Sending code…" : "Send code"}
            </button>
          ) : null}

          {step === "otp" ? (
            <button
              type="submit"
              form="signoff-otp"
              disabled={busy || code.length !== OTP_LENGTH || expired}
              className="h-[34px] cursor-pointer rounded-[7px] border-0 bg-rose-ink px-3.5 text-[12.5px] font-medium text-on-rose transition-opacity hover:bg-rose-ink/90 disabled:cursor-not-allowed disabled:opacity-40"
            >
              {busy ? "Sending…" : "Confirm and send"}
            </button>
          ) : null}
        </footer>
      </div>
    </div>
  );
}
