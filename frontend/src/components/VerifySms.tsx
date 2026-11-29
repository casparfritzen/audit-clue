/** A verification-only SMS flow for the hosted Workbench's enrolled operator. */
import { useEffect, useId, useRef, useState, type FormEvent } from "react";
import { API_BASE, OTP_LENGTH, TIMEOUTS_MS } from "../config";
import { formatClockSeconds } from "../utils/format";

const SMS_API = `${API_BASE}/api/datasets/final/sms`;
const BUTTON_CLASS = "h-[32px] cursor-pointer rounded-[7px] border-0 bg-ink px-3 text-[12px] font-medium text-paper hover:opacity-90 disabled:cursor-not-allowed disabled:opacity-40";

interface Challenge {
  challengeId: string;
  destinationHint: string;
  expiresAt: string;
}

class SmsError extends Error {
  constructor(readonly status: number) {
    super("The SMS request failed.");
    this.name = "SmsError";
  }
}

/** Uses the current Workbench session for a request to the live SMS verifier. */
async function requestSms(path: "status" | "start" | "verify", signal: AbortSignal, body?: object): Promise<unknown> {
  const response = await fetch(`${SMS_API}/${path}`, {
    method: body === undefined ? "GET" : "POST",
    headers: body === undefined ? undefined : { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
    cache: "no-store",
    signal,
  });
  if (!response.ok) throw new SmsError(response.status);
  return response.json();
}

/** Normalizes a successful start response without accepting a fallback challenge. */
function parseChallenge(value: unknown): Challenge {
  const data = value as Partial<Challenge> | null;
  if (typeof data?.challengeId !== "string" || !data.challengeId ||
      typeof data.destinationHint !== "string" || !data.destinationHint ||
      typeof data.expiresAt !== "string" || !Number.isFinite(Date.parse(data.expiresAt))) {
    throw new Error("Invalid SMS challenge.");
  }
  return { challengeId: data.challengeId, destinationHint: data.destinationHint, expiresAt: data.expiresAt };
}

/** Lists only safe, actionable errors without exposing upstream response data. */
function describeSmsError(error: unknown, action: "start" | "verify"): string {
  const status = error instanceof SmsError ? error.status : 0;
  if (status === 401) return "Your session expired. Sign in again to verify.";
  if (status === 403 || status === 503) return "Live SMS verification is unavailable for this sign-in.";
  if (status === 409 || status === 429) return "A recent verification is still active. Wait before trying again.";
  if (status === 404 || status === 410) return "This code can no longer be used. Request a new one.";
  return action === "start"
    ? "SMS delivery could not be confirmed. Wait before requesting another code."
    : "The code could not be checked. Try again before it expires.";
}

/** Renders the server-driven test without changing the accusation submission lock. */
export function VerifySms() {
  const headingId = useId();
  const codeId = useId();
  const codeInput = useRef<HTMLInputElement>(null);
  const actionPending = useRef(false);
  const [availability, setAvailability] = useState<"loading" | "available" | "unavailable" | "failed">("loading");
  const [statusAttempt, setStatusAttempt] = useState(0);
  const [challenge, setChallenge] = useState<Challenge | null>(null);
  const [code, setCode] = useState("");
  const [busy, setBusy] = useState(false);
  const [verified, setVerified] = useState(false);
  const [expired, setExpired] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    const controller = new AbortController();
    let active = true;
    const timer = window.setTimeout(() => controller.abort(), TIMEOUTS_MS.read);
    void requestSms("status", controller.signal)
      .then((value) => {
        if (!active) return;
        const available = (value as { available?: unknown } | null)?.available;
        setAvailability(available === true ? "available" : available === false ? "unavailable" : "failed");
      })
      .catch(() => {
        if (active) setAvailability("failed");
      })
      .finally(() => window.clearTimeout(timer));
    return () => {
      active = false;
      window.clearTimeout(timer);
      controller.abort();
    };
  }, [statusAttempt]);

  useEffect(() => {
    if (!challenge || verified) return;
    codeInput.current?.focus();
    const timer = window.setTimeout(() => {
      setExpired(true);
      setCode("");
    }, Math.max(0, Date.parse(challenge.expiresAt) - Date.now()));
    return () => window.clearTimeout(timer);
  }, [challenge, verified]);

  /** Starts one SMS at the operator's request. Timing failures never trigger an automatic retry. */
  async function start() {
    if (availability !== "available" || actionPending.current) return;
    actionPending.current = true;
    setBusy(true);
    setError(null);
    try {
      const nextChallenge = parseChallenge(await requestSms("start", AbortSignal.timeout(TIMEOUTS_MS.start2fa), {}));
      setExpired(false);
      setCode("");
      setChallenge(nextChallenge);
    } catch (error) {
      setError(describeSmsError(error, "start"));
    } finally {
      actionPending.current = false;
      setBusy(false);
    }
  }

  /** Accepts success only when the server reports verification for this challenge. */
  async function verify(event: FormEvent) {
    event.preventDefault();
    if (actionPending.current || !challenge || expired || code.length !== OTP_LENGTH) return;
    actionPending.current = true;
    setBusy(true);
    setError(null);
    const submittedCode = code;
    setCode("");
    try {
      const response = await requestSms("verify", AbortSignal.timeout(TIMEOUTS_MS.start2fa), {
        challengeId: challenge.challengeId,
        code: submittedCode,
      });
      const result = (response as { verified?: unknown } | null)?.verified;
      if (result === true) {
        setVerified(true);
        setChallenge(null);
      } else if (result === false) {
        setError("Code not verified. Check the SMS and try again.");
      } else {
        throw new Error("Invalid SMS verification result.");
      }
    } catch (error) {
      setError(describeSmsError(error, "verify"));
      if (error instanceof SmsError && (error.status === 404 || error.status === 410)) {
        setChallenge(null);
      }
    } finally {
      actionPending.current = false;
      setBusy(false);
    }
  }

  return (
    <section aria-labelledby={headingId} className="border-b border-line px-4 py-3.5">
      <h3 id={headingId} className="m-0 text-[13px] font-medium text-ink">SMS verification</h3>
      <p className="mt-1 mb-2.5 text-[12px] text-pretty text-ink-3">
        Verify a live code sent to the enrolled mobile. Submissions stay locked during this test.
      </p>
      {availability === "loading" && <p role="status" className="m-0 text-[12px] text-ink-3">Checking SMS availability…</p>}
      {availability === "unavailable" && (
        <p role="status" className="m-0 text-[12px] text-warn">Live SMS verification is unavailable for this sign-in.</p>
      )}
      {availability === "failed" && (
        <div className="flex flex-wrap items-center gap-2">
          <p role="alert" className="m-0 text-[12px] text-bad">SMS availability could not be checked.</p>
          <button type="button" className={BUTTON_CLASS} onClick={() => {
            setAvailability("loading");
            setStatusAttempt((attempt) => attempt + 1);
          }}>Retry</button>
        </div>
      )}
      {verified && <p role="status" className="m-0 text-[12px] font-medium text-good">Live SMS code verified.</p>}
      {availability === "available" && !verified && (challenge && !expired ? (
        <form className="grid gap-1.5" onSubmit={verify}>
          <p className="m-0 text-[12px] text-ink-3">
            Sent to {challenge.destinationHint} · expires at {formatClockSeconds(challenge.expiresAt)}
          </p>
          <label className="text-[12px] font-medium text-ink" htmlFor={codeId}>{OTP_LENGTH}-digit SMS code</label>
          <div className="flex flex-wrap items-center gap-2">
            <input
              ref={codeInput}
              id={codeId}
              type="text"
              inputMode="numeric"
              autoComplete="one-time-code"
              maxLength={OTP_LENGTH}
              value={code}
              readOnly={busy}
              onChange={(event) => setCode(event.currentTarget.value.replace(/\D/g, "").slice(0, OTP_LENGTH))}
              className="h-[32px] w-[9rem] rounded-[7px] border border-line-strong bg-paper px-2 font-mono text-[13px] text-ink"
            />
            <button type="submit" disabled={busy || code.length !== OTP_LENGTH} className={BUTTON_CLASS}>
              {busy ? "Checking code…" : "Verify code"}
            </button>
          </div>
        </form>
      ) : (
        <button type="button" disabled={busy} className={BUTTON_CLASS} onClick={() => void start()}>
          {busy ? "Requesting SMS…" : expired ? "Request a new code" : "Verify SMS"}
        </button>
      ))}
      {expired && !verified && <p role="status" className="mt-2 mb-0 text-[12px] text-warn">The SMS code expired.</p>}
      {error && <p role="alert" className="mt-2 mb-0 text-[12px] text-bad">{error}</p>}
    </section>
  );
}
