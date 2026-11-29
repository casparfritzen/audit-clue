/**
 * Inline banner for results, warnings and errors.
 * The tone sets the color; the icon and the bold title state the meaning in words.
 */
import { CircleCheck, CircleX, Info, TriangleAlert, X, type LucideIcon } from "lucide-react";
import type { ReactNode } from "react";
import type { Tone } from "../../utils/semantics";

interface BannerProps {
  tone: Tone;
  title: string;
  children?: ReactNode;
  /** Buttons shown on the right side. */
  actions?: ReactNode;
  onDismiss?: () => void;
  /** Puts title and body on one wrapping line to save vertical space. */
  compact?: boolean;
  className?: string;
}

const TONE_BOX: Record<Tone, string> = {
  ok: "bg-ok-bg border-ok/40 text-ink",
  bad: "bg-bad-bg border-bad/50 text-ink",
  warn: "bg-warn-bg border-warn/50 text-ink",
  mute: "bg-mute-bg border-line-strong text-ink",
};

const TONE_ICON: Record<Tone, { Icon: LucideIcon; color: string }> = {
  ok: { Icon: CircleCheck, color: "text-ok" },
  bad: { Icon: CircleX, color: "text-bad" },
  warn: { Icon: TriangleAlert, color: "text-warn" },
  mute: { Icon: Info, color: "text-ink-2" },
};

/** Renders a bordered message box with an icon, a title, body text and optional actions. */
export function Banner({ tone, title, children, actions, onDismiss, compact = false, className = "" }: BannerProps) {
  const { Icon, color } = TONE_ICON[tone];
  return (
    <div
      role={tone === "bad" || tone === "warn" ? "alert" : "status"}
      className={`flex items-start gap-2 rounded-[10px] border px-3 ${compact ? "py-1" : "py-2"} ${TONE_BOX[tone]} ${className}`}
    >
      <Icon size={18} strokeWidth={2.25} className={`shrink-0 ${compact ? "mt-1" : "mt-0.5"} ${color}`} aria-hidden="true" />
      {compact ? (
        <p className="min-w-0 flex-1 text-sm wrap-anywhere">
          <span className="font-semibold">{title}</span>
          {children ? <span className="text-[13px]"> — {children}</span> : null}
        </p>
      ) : (
        <div className="min-w-0 flex-1">
          <p className="text-sm font-semibold wrap-anywhere">{title}</p>
          {children ? <div className="mt-0.5 text-sm wrap-anywhere">{children}</div> : null}
        </div>
      )}
      {actions ? <div className="flex shrink-0 items-center gap-2">{actions}</div> : null}
      {onDismiss ? (
        <button
          type="button"
          onClick={onDismiss}
          className="inline-flex h-8 shrink-0 cursor-pointer items-center gap-1 rounded px-2 text-[13px] font-semibold text-ink hover:bg-hover"
        >
          <X size={14} aria-hidden="true" />
          Dismiss
        </button>
      ) : null}
    </div>
  );
}
