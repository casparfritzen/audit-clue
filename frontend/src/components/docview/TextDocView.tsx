/**
 * HTML/text document view (`kind: "text"`): renders server-extracted plain-text blocks either
 * as a structured correspondence mail thread (avatars, proven-actor pills, timestamps, paragraphs)
 * or as clean prose paragraphs, label/value field grids and key-value/multi-column tables.
 * HTML forms built from `<div>` label/value pairs arrive as one paragraph per line; the
 * `groupTextBlocks` helper pairs them back into fields without adding or dropping text.
 * Never interprets raw HTML.
 */
import { useMemo } from "react";
import type { LeadDetail, TextDocView as TextDocViewType } from "../../types/contract";
import { groupTextBlocks, initialsOf, parseMailThread } from "../../utils/docHelpers";
import { rowQuoteMatches, type IndexedQuote } from "../../utils/highlight";
import { HighlightedText } from "./HighlightedText";

export interface TextDocViewProps {
  view: TextDocViewType;
  lead: LeadDetail;
  quotes: IndexedQuote[];
  activeQuoteIndex: number | null;
}

/** True when a short final paragraph is a closing email signature (e.g. `Thanks, Callum`). */
function isClosingSignature(text: string, index: number, total: number): boolean {
  return index === total - 1 && text.length < 40 && /^(thanks|regards|best|cheers|thank you)/i.test(text.trim());
}

/** Renders escaped text blocks as either a mail thread or clean document prose and tables. */
export function TextDocView({ view, lead, quotes, activeQuoteIndex }: TextDocViewProps) {
  const mailThread = useMemo(() => parseMailThread(view.blocks), [view.blocks]);
  const plainGroups = useMemo(() => {
    if (mailThread !== null) return [];
    const grouped = groupTextBlocks(view.blocks);
    const first = grouped[0];
    if (first && first.kind === "p" && first.text.length < 90) {
      return grouped.slice(1);
    }
    return grouped;
  }, [mailThread, view.blocks]);

  if (mailThread !== null) {
    const namedActorName = lead.named_actor?.name ?? "";

    return (
      <div className="flex flex-col">
        <div className="border-b border-line pb-4">
          <div className="text-[16px] font-semibold leading-[1.35] tracking-[-0.005em] text-ink wrap-anywhere">
            <HighlightedText text={mailThread.threadSubject} quotes={quotes} activeQuoteIndex={activeQuoteIndex} />
          </div>
          <div className="mt-1 text-[13px] text-ink-4">{mailThread.metaLine}</div>
        </div>

        {mailThread.messages.map((message, messageIndex) => {
          const isNamedActor = Boolean(namedActorName && message.fromName === namedActorName);
          const msgQuoteIndices = rowQuoteMatches(
            [message.fromRaw, message.subjectRaw, ...message.paragraphs],
            quotes
          );

          return (
            <div
              key={messageIndex}
              data-quote-index={msgQuoteIndices.length > 0 ? msgQuoteIndices.join(" ") : undefined}
              className="relative grid grid-cols-[32px_minmax(0,1fr)] gap-x-3 border-b border-line-faint py-[18px] last:border-b-0"
            >
              <span className="relative flex justify-center">
                <span
                  aria-hidden="true"
                  className={`relative z-[1] grid h-8 w-8 place-items-center rounded-full text-[12px] font-semibold shadow-[0_0_0_3px_var(--color-paper)] ${
                    isNamedActor ? "bg-rose-row text-rose-ink" : "bg-line-faint text-ink-2"
                  }`}
                >
                  {initialsOf(message.fromName)}
                </span>
              </span>

              <span className="min-w-0">
                <span className="flex items-baseline gap-2">
                  <span className="min-w-0 truncate text-[14px] font-semibold text-ink">
                    <HighlightedText text={message.fromName} quotes={quotes} activeQuoteIndex={activeQuoteIndex} />
                  </span>
                  {isNamedActor ? (
                    <span className="shrink-0 rounded-[4px] bg-rose-row px-[6px] py-[1px] text-[12px] whitespace-nowrap text-rose-ink">
                      Proven actor
                    </span>
                  ) : null}
                  {message.sentLabel ? (
                    <span className="ml-auto shrink-0 text-[12.5px] whitespace-nowrap text-ink-4">
                      {message.sentLabel}
                    </span>
                  ) : null}
                </span>

                {message.toName ? (
                  <span className="mt-[1px] block truncate text-[12.5px] text-ink-muted">
                    {messageIndex === 0 ? "to" : "replied to"} {message.toName}
                  </span>
                ) : null}

                {message.hasOwnSubject ? (
                  <span className="mt-[10px] block text-[13.5px] font-semibold text-ink wrap-anywhere">
                    <HighlightedText text={message.subjectRaw} quotes={quotes} activeQuoteIndex={activeQuoteIndex} />
                  </span>
                ) : null}

                <span className="mt-3 flex flex-col gap-[10px]">
                  {message.paragraphs.map((paragraph, paragraphIndex) => {
                    const paraQuotes = rowQuoteMatches([paragraph], quotes);
                    const sig = isClosingSignature(paragraph, paragraphIndex, message.paragraphs.length);
                    return (
                      <p
                        key={paragraphIndex}
                        data-quote-index={paraQuotes.length > 0 ? paraQuotes.join(" ") : undefined}
                        className={`m-0 text-[14.5px] leading-[1.65] wrap-anywhere text-pretty ${
                          sig ? "text-ink-4" : "text-ink-body"
                        }`}
                      >
                        <HighlightedText text={paragraph} quotes={quotes} activeQuoteIndex={activeQuoteIndex} />
                      </p>
                    );
                  })}
                </span>
              </span>
            </div>
          );
        })}
      </div>
    );
  }

  if (view.blocks.length === 0) {
    return <p className="m-0 text-[14px] text-ink-3">The server extracted 0 text blocks from this file.</p>;
  }

  return (
    <div className="flex flex-col gap-[18px]">
      {plainGroups.map((group, groupIndex) => {
        if (group.kind === "p") {
          const pQuotes = rowQuoteMatches([group.text], quotes);
          return (
            <p
              key={groupIndex}
              data-quote-index={pQuotes.length > 0 ? pQuotes.join(" ") : undefined}
              className="m-0 text-[14.5px] leading-[1.6] text-ink wrap-anywhere text-pretty"
            >
              <HighlightedText text={group.text} quotes={quotes} activeQuoteIndex={activeQuoteIndex} />
            </p>
          );
        }

        if (group.kind === "pairs") {
          return (
            <div key={groupIndex}>
              {group.pairs.map((pair, pairIndex) => {
                const matchedQuotes = rowQuoteMatches([pair.label, pair.value], quotes);
                const hasMatch = matchedQuotes.length > 0;
                const isActive = activeQuoteIndex !== null && matchedQuotes.includes(activeQuoteIndex);
                return (
                  <div
                    key={pairIndex}
                    data-quote-index={hasMatch ? matchedQuotes.join(" ") : undefined}
                    className={`grid grid-cols-[minmax(0,32fr)_minmax(0,68fr)] items-baseline gap-x-[14px] px-2 py-[5px] leading-[1.5] ${
                      hasMatch ? "bg-rose-row" : ""
                    } ${
                      isActive
                        ? "shadow-[inset_3px_0_0_var(--color-rose-ink),inset_0_0_0_1px_var(--color-rose-ink)]"
                        : hasMatch
                          ? "shadow-[inset_3px_0_0_var(--color-rose-ink)]"
                          : ""
                    }`}
                  >
                    <span className="text-[13.5px] text-ink-muted wrap-anywhere">
                      <HighlightedText text={pair.label} quotes={quotes} activeQuoteIndex={activeQuoteIndex} inline />
                    </span>
                    <span className="text-[14.5px] text-ink wrap-anywhere">
                      <HighlightedText text={pair.value} quotes={quotes} activeQuoteIndex={activeQuoteIndex} inline />
                    </span>
                  </div>
                );
              })}
            </div>
          );
        }

        return (
          <div key={groupIndex}>
            {group.rows.map((cells, rowIndex) => {
              const matchedQuotes = rowQuoteMatches(cells, quotes);
              const hasMatch = matchedQuotes.length > 0;
              const isActive = activeQuoteIndex !== null && matchedQuotes.includes(activeQuoteIndex);
              const isKeyValue = cells.length === 2;
              const gridCols = isKeyValue
                ? "minmax(0,32fr) minmax(0,68fr)"
                : `repeat(${Math.max(cells.length, 1)}, minmax(0, 1fr))`;

              return (
                <div
                  key={rowIndex}
                  data-quote-index={hasMatch ? matchedQuotes.join(" ") : undefined}
                  className={`grid gap-x-[14px] px-2 py-[5px] text-[13.5px] leading-[1.5] ${
                    hasMatch ? "bg-rose-row" : ""
                  } ${
                    isActive
                      ? "shadow-[inset_3px_0_0_var(--color-rose-ink),inset_0_0_0_1px_var(--color-rose-ink)]"
                      : hasMatch
                        ? "shadow-[inset_3px_0_0_var(--color-rose-ink)]"
                        : ""
                  }`}
                  style={{ gridTemplateColumns: gridCols }}
                >
                  {cells.map((cell, cellIndex) => (
                    <span
                      key={cellIndex}
                      className={`wrap-anywhere ${isKeyValue && cellIndex === 0 ? "text-ink-muted" : "text-ink"}`}
                    >
                      <HighlightedText text={cell} quotes={quotes} activeQuoteIndex={activeQuoteIndex} inline />
                    </span>
                  ))}
                </div>
              );
            })}
          </div>
        );
      })}
    </div>
  );
}
