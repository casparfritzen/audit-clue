/**
 * Semantic status indicator: restrained glyph + text label, always paired so meaning never relies
 * on color alone. Uses quiet typographic styling instead of noisy bordered pill boxes.
 */
import type { Semantic } from "../../utils/semantics";
import { TONE_TEXT } from "../../utils/semantics";

interface StatusBadgeProps {
  semantic: Semantic;
  /** Overrides the default label of the semantic. */
  label?: string;
  className?: string;
}

/** Renders one status inline with an icon and crisp label. */
export function StatusBadge({ semantic, label, className = "" }: StatusBadgeProps) {
  const { Icon, tone } = semantic;
  return (
    <span
      className={`inline-flex shrink-0 items-center gap-1 text-xs font-semibold whitespace-nowrap ${TONE_TEXT[tone]} ${className}`}
    >
      <Icon size={12.5} strokeWidth={2.25} aria-hidden="true" />
      {label ?? semantic.label}
    </span>
  );
}
