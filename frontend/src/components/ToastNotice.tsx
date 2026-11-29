/**
 * Floating bottom-centre toast (Audit Clue Workbench v8). Surfaces PBC pull outcomes, draft
 * receipts and the delivery-unknown "Refresh usage" prompt. The toast is ink on light and light
 * on dark, so its detail and hover colours use their own theme tokens.
 */
import { X } from "lucide-react";

export interface ToastNoticeData {
  title: string;
  detail: string;
  actionLabel?: string;
  onAction?: () => void;
  /** True while the action is running. The action button is hidden so it cannot fire twice. */
  busy?: boolean;
}

export interface ToastNoticeProps {
  notice: ToastNoticeData | null;
  onDismiss: () => void;
}

/** Renders the centred status toast when a notice is active. */
export function ToastNotice({ notice, onDismiss }: ToastNoticeProps) {
  if (notice === null) return null;

  return (
    <div
      role="status"
      aria-busy={notice.busy || undefined}
      className="absolute bottom-4 left-1/2 z-20 flex w-max max-w-[min(560px,calc(100%-24px))] -translate-x-1/2 items-center gap-3.5 rounded-[10px] bg-ink py-2 pr-2 pl-3.5 text-on-ink shadow-[0_10px_30px_var(--color-shadow-toast)]"
    >
      <span className="min-w-0 text-[12.5px] [text-wrap:pretty]">
        <span className="font-medium">{notice.title}</span>
        {notice.detail ? <span className="text-toast-detail"> {notice.detail}</span> : null}
      </span>

      {notice.actionLabel && notice.onAction && !notice.busy ? (
        <button
          type="button"
          onClick={notice.onAction}
          className="h-[26px] shrink-0 cursor-pointer rounded-[6px] border-none bg-paper px-2.5 text-[12px] font-medium whitespace-nowrap text-ink transition-colors hover:bg-hover"
        >
          {notice.actionLabel}
        </button>
      ) : null}

      <button
        type="button"
        onClick={onDismiss}
        aria-label="Dismiss"
        className="grid h-[24px] w-[24px] shrink-0 cursor-pointer place-items-center rounded-[6px] border-none bg-transparent text-toast-detail transition-colors hover:bg-toast-hover"
      >
        <X size={13} aria-hidden="true" />
      </button>
    </div>
  );
}
