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
      className="absolute bottom-3 left-1/2 z-20 flex max-w-[480px] -translate-x-1/2 items-center gap-3 rounded-[8px] bg-ink px-3 py-2 text-[12px] text-white shadow-[0_10px_30px_rgba(20,20,19,0.18)]"
    >
      <span className="min-w-0 text-[12px]">
        <span className="font-medium">{notice.title}</span>
        {notice.detail ? <span className="text-[#B9B9B4]"> {notice.detail}</span> : null}
      </span>

      {notice.actionLabel && notice.onAction ? (
        <button
          type="button"
          onClick={notice.onAction}
          className="h-[24px] shrink-0 cursor-pointer rounded-[5px] border-none bg-white px-2 text-[11.5px] font-medium whitespace-nowrap text-ink transition-colors hover:bg-selected"
        >
          {notice.actionLabel}
        </button>
      ) : null}

      <button
        type="button"
        onClick={onDismiss}
        aria-label="Dismiss"
        className="grid h-[22px] w-[22px] shrink-0 cursor-pointer place-items-center rounded-[5px] border-none bg-transparent text-[#B9B9B4] transition-colors hover:bg-[#2E2E2B]"
      >
        <X size={12} aria-hidden="true" />
      </button>
    </div>
  );
}
