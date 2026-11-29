/** Workbench entry screen for verified Google sessions and explicit local previews. */
import { CircleAlert, Moon, Sun } from "lucide-react";
import { useEffect } from "react";
import { getSessionMode, type SessionState } from "../../state/useSession";
import type { Theme } from "../../state/useTheme";
import "./signIn.css";

interface SignInProps {
  state: SessionState;
  theme: Theme;
  onToggleTheme: () => void;
  onSignIn: () => void;
  onRetry: () => void;
}

/** Static Google mark for the OAuth action. */
function GoogleMark() {
  return (
    <svg width="18" height="18" viewBox="0 0 24 24" aria-hidden="true">
      <path fill="#4285F4" d="M23.49 12.27c0-.79-.07-1.54-.19-2.27H12v4.51h6.47a5.53 5.53 0 0 1-2.4 3.63v3h3.88c2.27-2.09 3.54-5.17 3.54-8.87z" />
      <path fill="#34A853" d="M12 24c3.24 0 5.95-1.08 7.93-2.91l-3.88-3c-1.08.72-2.45 1.16-4.05 1.16-3.12 0-5.77-2.11-6.72-4.96H1.29v3.09A12 12 0 0 0 12 24z" />
      <path fill="#FBBC05" d="M5.28 14.29a7.2 7.2 0 0 1 0-4.58V6.62H1.29a12 12 0 0 0 0 10.76l3.99-3.09z" />
      <path fill="#EA4335" d="M12 4.75c1.77 0 3.35.61 4.6 1.8l3.42-3.42C17.95 1.19 15.24 0 12 0A12 12 0 0 0 1.29 6.62l3.99 3.09c.95-2.85 3.6-4.96 6.72-4.96z" />
    </svg>
  );
}

const copy = {
  google: {
    title: "Sign in to your workbench",
    subtitle: "Use any Google account to view schemes, evidence and drafts.",
    action: "Continue with Google",
    footer: "Sign-ins use a verified Google email. Final submissions still need the operator’s SMS code.",
  },
  demo: {
    title: "Explore the workbench",
    subtitle: "Try the practice case with sample schemes, documents and checks.",
    action: "Open practice demo",
    footer: "Practice uses sample data.",
  },
  local: {
    title: "Open your workbench",
    subtitle: "Connect to the audit service running on this machine.",
    action: "Open local workbench",
    footer: "Local development session.",
  },
} as const;

const signInNotices = {
  "unauthorized-account": {
    title: "That account couldn't sign in",
    message: "Google didn't return a verified email for this account. Try another Google account.",
  },
  cancelled: { title: "Google sign-in was cancelled", message: "Choose Continue with Google to try again." },
  failed: { title: "Google sign-in could not finish", message: "Try again to start a new sign-in session." },
};

/** Shows the initial login action, pending Google redirect, or recoverable connection failure. */
export function SignIn({ state, theme, onToggleTheme, onSignIn, onRetry }: SignInProps) {
  const mode = getSessionMode();
  const description = copy[mode];
  const themeLabel = theme === "dark" ? "Light mode" : "Dark mode";
  const checking = state.status === "loading";
  const signingIn = state.status === "signing-in";
  const signingOut = state.status === "signing-out";
  const busy = checking || signingIn || signingOut;
  const error = state.status === "error";
  const notice = state.status === "signed-out" && state.code ? signInNotices[state.code] : state.status === "error" ? {
    title: state.operation === "sign-out" ? "Sign-out couldn't be confirmed" : "Sign-in service unavailable",
    message: state.message,
  } : null;

  useEffect(() => {
    /** Toggles the theme with the same shortcut used inside the workbench. */
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === "d" && !event.metaKey && !event.ctrlKey && !event.altKey && !event.repeat) onToggleTheme();
    };
    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, [onToggleTheme]);
  let actionLabel: string = description.action;
  if (checking) actionLabel = "Checking session…";
  if (signingIn) actionLabel = "Signing in…";
  if (signingOut) actionLabel = "Signing out…";
  if (error) actionLabel = "Try again";

  return (
    <main className="acw-sign-in" aria-labelledby="acw-sign-in-title">
      <button type="button" className="acw-sign-in-theme" aria-label={themeLabel} aria-keyshortcuts="d" title={`${themeLabel} (d)`} onClick={onToggleTheme}>
        {theme === "dark" ? <Sun size={15} /> : <Moon size={15} />}
      </button>
      <div className="acw-sign-in-content">
        <div className="acw-sign-in-brand"><span aria-hidden="true" />Audit Clue</div>
        <div className="acw-sign-in-copy">
          <h1 id="acw-sign-in-title">{description.title}</h1>
          <p>{description.subtitle}</p>
        </div>
        <div className="acw-sign-in-actions">
          <button
            type="button"
            className="acw-sign-in-action"
            disabled={busy}
            aria-busy={busy}
            onClick={error ? onRetry : onSignIn}
          >
            {mode === "google" && !error && <GoogleMark />}
            {actionLabel}
          </button>
          {notice && (
            <div className="acw-sign-in-error" role="alert">
              <CircleAlert size={16} aria-hidden="true" />
              <div>
                <strong>{notice.title}</strong>
                <p>{notice.message}</p>
              </div>
            </div>
          )}
        </div>
        <p className="acw-sign-in-footnote">{description.footer}</p>
      </div>
    </main>
  );
}
