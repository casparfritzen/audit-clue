/** Same-origin War-Room session operations. Google credentials stay in the server's HttpOnly cookie. */
import { TIMEOUTS_MS } from "../config";

export interface SessionAccount {
  email: string;
  name: string;
}

export type SignInProblem = "unauthorized-account" | "cancelled" | "failed";

export type SessionResult =
  | { status: "signed-in"; account: SessionAccount }
  | { status: "signed-out"; code?: SignInProblem };

/** Reads and clears display-only feedback sent by the OAuth callback. */
export function takeSignInProblem(): SignInProblem | undefined {
  const url = new URL(window.location.href);
  const reason = url.searchParams.get("sign-in");
  if (reason === null) return;
  url.searchParams.delete("sign-in");
  window.history.replaceState(window.history.state, "", url);
  if (reason === "denied") return "unauthorized-account";
  if (reason === "cancelled" || reason === "failed") return reason;
}

/** Reads session identity from the hosting server, independently of the workbench data API. */
export async function readSession(signal?: AbortSignal): Promise<SessionResult> {
  const timeout = AbortSignal.timeout(TIMEOUTS_MS.session);
  const response = await fetch("/api/auth/me", {
    credentials: "same-origin",
    cache: "no-store",
    redirect: "error",
    headers: { Accept: "application/json" },
    signal: signal ? AbortSignal.any([timeout, signal]) : timeout,
  });
  if (response.status === 401) return { status: "signed-out" };
  if (response.status === 403) return { status: "signed-out", code: "unauthorized-account" };
  if (!response.ok) throw new Error("Session unavailable");

  const data: unknown = await response.json();
  if (
    !data || typeof data !== "object" || !("ok" in data) || data.ok !== true ||
    !("authenticated" in data) || data.authenticated !== true || !("kind" in data) ||
    typeof data.kind !== "string"
  ) {
    throw new Error("Unexpected session response");
  }
  if (data.kind !== "google") return { status: "signed-out" };
  if (!("email" in data) || typeof data.email !== "string" || !data.email.trim()) {
    throw new Error("The session did not identify an account");
  }
  const name = "name" in data && typeof data.name === "string" ? data.name : "";
  return { status: "signed-in", account: { email: data.email, name } };
}

/** Starts Google authorization, returning to the workbench after the server verifies the account. */
export function startGoogleSignIn(): void {
  const url = new URL("/auth/google", window.location.origin);
  url.searchParams.set("next", window.location.pathname);
  window.location.assign(url);
}

/** Clears the server cookie and checks the result before showing a signed-out state. */
export async function endGoogleSession(): Promise<void> {
  const response = await fetch("/auth/logout", {
    method: "POST",
    credentials: "same-origin",
    cache: "no-store",
    redirect: "manual",
    signal: AbortSignal.timeout(TIMEOUTS_MS.session),
  });
  if (response.type !== "opaqueredirect" && !response.ok) throw new Error("Sign-out unavailable");
  if ((await readSession()).status !== "signed-out") throw new Error("The session is still active");
}
