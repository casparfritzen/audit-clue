/** Owns the workbench's login gate and keeps local development separate from deployed sessions. */
import { useCallback, useEffect, useState } from "react";
import { endGoogleSession, readSession, startGoogleSignIn, takeSignInProblem, type SessionAccount, type SessionResult } from "../api/session";
import { MOCK_ENABLED, PRACTICE_READ_ONLY } from "../config";

export type SessionState =
  | { status: "loading" }
  | { status: "signing-in" }
  | { status: "signing-out" }
  | Extract<SessionResult, { status: "signed-out" }>
  | { status: "signed-in"; account: SessionAccount | null }
  | { status: "error"; operation: "check" | "sign-out"; message: string };

export type SessionMode = "google" | "demo" | "local";

/** The War-Room has a Google session endpoint. A standalone production build uses its backend directly. */
export function getSessionMode(): SessionMode {
  const loopback = ["localhost", "127.0.0.1", "[::1]"].includes(window.location.hostname);
  if (PRACTICE_READ_ONLY || (import.meta.env.DEV && !loopback)) {
    return "google";
  }
  return MOCK_ENABLED ? "demo" : "local";
}

/** Validates the same-origin session on launch and provides the account switch actions. */
export function useSession() {
  const mode = getSessionMode();
  const [state, setState] = useState<SessionState>(() => {
    if (mode === "local") return { status: "signed-in", account: null };
    return { status: mode === "demo" ? "signed-out" : "loading" };
  });
  const [retryCount, setRetryCount] = useState(0);
  const failedSignOut = state.status === "error" && state.operation === "sign-out";

  useEffect(() => {
    if (mode !== "google") return;
    const controller = new AbortController();
    void readSession(controller.signal).then(
      (session) => {
        if (controller.signal.aborted) return;
        const problem = takeSignInProblem();
        setState(session.status === "signed-out" && problem ? { ...session, code: problem } : session);
      },
      () => {
        if (!controller.signal.aborted) {
          setState({ status: "error", operation: "check", message: "Couldn't reach the sign-in service." });
        }
      },
    );
    return () => controller.abort();
  }, [mode, retryCount]);

  const signIn = useCallback(() => {
    if (mode !== "google") {
      setState({ status: "signed-in", account: null });
      return;
    }
    setState({ status: "signing-in" });
    startGoogleSignIn();
  }, [mode]);

  const signOut = useCallback(() => {
    if (mode !== "google") {
      setState({ status: "signed-out" });
      return;
    }
    setState({ status: "signing-out" });
    void endGoogleSession().then(
      () => setState({ status: "signed-out" }),
      () => setState({ status: "error", operation: "sign-out", message: "Try again to clear this session." }),
    );
  }, [mode]);

  const retry = useCallback(() => {
    if (failedSignOut) {
      signOut();
      return;
    }
    setState({ status: "loading" });
    setRetryCount((count) => count + 1);
  }, [failedSignOut, signOut]);

  useEffect(() => {
    if (mode !== "google" || state.status === "signing-out") return;
    /** A cached page can return from OAuth with a changed or expired cookie. */
    const checkRestoredPage = (event: PageTransitionEvent) => {
      if (event.persisted) retry();
    };
    window.addEventListener("pageshow", checkRestoredPage);
    return () => window.removeEventListener("pageshow", checkRestoredPage);
  }, [mode, retry, state.status]);

  return { state, signIn, signOut, retry };
}
