/**
 * Floating bottom-center dark toast notification (Audit Clue Workbench v7).
 * Surfaces transient PBC pull outcomes, draft receipts, or action prompts with optional CTA.
 */
import { X } from "lucide-react";

export interface ToastNoticeData {
  title: string;
  detail: string;
  actionLabel?: string;
  onAction?: () => void;
}

export interface ToastNoticeProps {
  notice: ToastNoticeData | null;
  onDismiss: () => void;
}

/** Renders the centered dark status pill when a notice is active. */
export function ToastNotice({ notice, onDismiss }: ToastNoticeProps) {
  if (notice === null) return null;

  return (
    <div
      role="status"
      className="absolute bottom-3 left-1/2 z-20 flex w-max max-w-[min(480px,calc(100%-24px))] -translate-x-1/2 items-center gap-3 rounded-[8px] bg-ink px-3 py-2 text-[12px] text-on-ink shadow-[0_10px_30px_rgb(0_0_0/0.24)]"
    >
      <span className="min-w-0 text-[12px]">
        <span className="font-medium">{notice.title}</span>
        {notice.detail ? <span className="text-on-ink/80"> {notice.detail}</span> : null}
      </span>

      {notice.actionLabel && notice.onAction ? (
        <button
          type="button"
          onClick={notice.onAction}
          className="h-[24px] shrink-0 cursor-pointer rounded-[5px] border-none bg-paper px-2 text-[11.5px] font-medium whitespace-nowrap text-ink transition-colors hover:bg-selected"
        >
          {notice.actionLabel}
        </button>
      ) : null}

      <button
        type="button"
        onClick={onDismiss}
        aria-label="Dismiss"
        className="grid h-[22px] w-[22px] shrink-0 cursor-pointer place-items-center rounded-[5px] border-none bg-transparent text-on-ink/80 transition-colors hover:bg-on-ink/15"
      >
        <X size={12} aria-hidden="true" />
      </button>
    </div>
  );
}
