/**
 * Centered loading, empty and error placeholders for panes.
 * Every async surface uses one of these so no pane is ever silently blank.
 */
import { CircleX, Inbox, LoaderCircle } from "lucide-react";
import type { ReactNode } from "react";

interface StateMessageProps {
  kind: "loading" | "empty" | "error";
  title: string;
  detail?: string;
  /** Optional action, for example a retry button. */
  action?: ReactNode;
  className?: string;
}

/** Renders an icon, a title, an optional detail line and an optional action. */
export function StateMessage({ kind, title, detail, action, className = "" }: StateMessageProps) {
  return (
    <div
      role={kind === "error" ? "alert" : "status"}
      className={`flex flex-col items-center justify-center gap-2 px-6 py-8 text-center ${className}`}
    >
      {kind === "loading" ? (
        <LoaderCircle size={22} className="spin text-ink-2" aria-hidden="true" />
      ) : kind === "error" ? (
        <CircleX size={22} className="text-bad" aria-hidden="true" />
      ) : (
        <Inbox size={22} className="text-ink-2" aria-hidden="true" />
      )}
      <p className="text-sm font-semibold text-ink">{title}</p>
      {detail ? <p className="max-w-md text-sm text-ink-2 wrap-anywhere">{detail}</p> : null}
      {action}
    </div>
  );
}
