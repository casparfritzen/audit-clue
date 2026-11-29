/**
 * Renders plain text as escaped React text nodes with exact-substring `<mark>` highlights for
 * verified quotes. No markup from any source document is ever interpreted.
 */
import { Fragment, useMemo } from "react";
import { splitByQuotes, type IndexedQuote } from "../../utils/highlight";

export interface HighlightedTextProps {
  text: string;
  quotes: IndexedQuote[];
  activeQuoteIndex: number | null;
  /** When true, marks use transparent bg so tinted table rows don't double-tint. */
  inline?: boolean;
}

/**
 * Splits `text` by verified quotes and wraps matches in `<mark data-quote-index>` anchors
 * used for smooth scroll-to-quote navigation.
 */
export function HighlightedText({ text, quotes, activeQuoteIndex, inline = false }: HighlightedTextProps) {
  const segments = useMemo(() => splitByQuotes(text, quotes), [text, quotes]);

  return (
    <>
      {segments.map((segment, index) => {
        if (segment.quoteIndex === null) {
          return <Fragment key={index}>{segment.text}</Fragment>;
        }
        const isActive = segment.quoteIndex === activeQuoteIndex;
        return (
          <mark
            key={index}
            data-quote-index={segment.quoteIndex}
            data-active={isActive ? "true" : undefined}
            className={inline ? "quote-mark-inline" : "quote-mark"}
          >
            {segment.text}
          </mark>
        );
      })}
    </>
  );
}
