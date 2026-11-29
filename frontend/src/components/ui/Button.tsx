/**
 * Shared button primitive. Primary and danger actions keep >= 40 px hit height for stage demos.
 * `danger` is reserved strictly for accusation actions.
 */
import { LoaderCircle, type LucideIcon } from "lucide-react";
import type { ButtonHTMLAttributes, ReactNode } from "react";

type Variant = "primary" | "danger" | "secondary" | "ghost";
type Size = "md" | "sm";

interface ButtonProps extends ButtonHTMLAttributes<HTMLButtonElement> {
  variant?: Variant;
  size?: Size;
  icon?: LucideIcon;
  busy?: boolean;
  children: ReactNode;
}

const VARIANT: Record<Variant, string> = {
  primary:
    "bg-ink text-on-ink border-ink hover:bg-ink-hover disabled:bg-mute-bg disabled:text-ink-2 disabled:border-line",
  danger:
    "bg-bad text-on-danger border-bad hover:bg-bad/85 disabled:bg-mute-bg disabled:text-ink-2 disabled:border-line",
  secondary:
    "bg-paper text-ink border-line-strong hover:border-ink hover:bg-canvas disabled:text-ink-2 disabled:hover:border-line-strong disabled:hover:bg-paper",
  ghost:
    "bg-transparent text-ink-2 border-transparent hover:text-ink hover:bg-mute-bg disabled:text-ink-2/60 disabled:hover:bg-transparent",
};

const SIZE: Record<Size, string> = {
  md: "min-h-10 px-3.5 text-sm",
  sm: "min-h-7 px-2 text-xs",
};

/** Renders a v8 button: 8px radius, hairline border, semantic theme colours. */
export function Button({
  variant = "secondary",
  size = "md",
  icon: Icon,
  busy = false,
  disabled,
  className = "",
  children,
  type = "button",
  ...rest
}: ButtonProps) {
  return (
    <button
      type={type}
      disabled={disabled || busy}
      aria-busy={busy}
      className={`inline-flex shrink-0 cursor-pointer items-center justify-center gap-1.5 rounded-[8px] border font-medium whitespace-nowrap transition-colors disabled:cursor-not-allowed ${VARIANT[variant]} ${SIZE[size]} ${className}`}
      {...rest}
    >
      {busy ? (
        <LoaderCircle size={14} className="spin" aria-hidden="true" />
      ) : Icon ? (
        <Icon size={14} strokeWidth={2} aria-hidden="true" />
      ) : null}
      {children}
    </button>
  );
}
