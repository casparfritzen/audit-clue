/**
 * Raster document view (`kind: "image"`): renders JPEG/PNG scans and server-rasterized PDF
 * pages exclusively via safe `<img src={resolveImageSrc(page)}>` URLs (never PDF.js or raw HTML).
 *
 * Below the page it shows, in this order:
 * - "Read from the image ✦ <model>": quotes the model read from a scan (no text layer backs them).
 * - For PDFs, "What the PDF says · from its embedded text": the server's pypdf text in reading
 *   order, with the first line as the header and `Label: value` lines as a two-column field grid.
 * - For other images that carry text, "Text in this file".
 *
 * The contract returns no text positions, so quotes are never drawn as boxes on the page image;
 * located quotes are highlighted in the embedded-text card instead.
 */
import { ScanText } from "lucide-react";
import { useMemo, useState } from "react";
import { resolveImageSrc } from "../../api/client";
import type { ImageDocView as ImageDocViewType } from "../../types/contract";
import { isPdfDocument, summarizePdfText } from "../../utils/docHelpers";
import { rowQuoteMatches, type IndexedQuote } from "../../utils/highlight";
import { HighlightedText } from "./HighlightedText";

export interface ImageDocViewProps {
  view: ImageDocViewType;
  filename: string;
  /**
   * True when the held document is a PDF; its `view.text` is then its embedded text layer.
   * Defaults to a `.pdf` filename check for callers that do not pass the content type.
   */
  isPdf?: boolean;
  pageIndex: number;
  zoom: number;
  readingModel: string | null;
  quotes: IndexedQuote[];
  activeQuoteIndex: number | null;
}

/** Row classes for a block that contains one or more located quotes (tint, crimson bar, active outline). */
function quoteRowClass(matched: number[], activeQuoteIndex: number | null): string {
  if (matched.length === 0) return "";
  const isActive = activeQuoteIndex !== null && matched.includes(activeQuoteIndex);
  return isActive
    ? "bg-rose-row shadow-[inset_3px_0_0_var(--color-rose-ink),inset_0_0_0_1px_var(--color-rose-ink)]"
    : "bg-rose-row shadow-[inset_3px_0_0_var(--color-rose-ink)]";
}

/** Renders one rasterized page image, model-read scan quotes, and the embedded text card. */
export function ImageDocView({
  view,
  filename,
  isPdf: isPdfProp,
  pageIndex,
  zoom,
  readingModel,
  quotes,
  activeQuoteIndex,
}: ImageDocViewProps) {
  const isPdf = isPdfProp ?? isPdfDocument(null, filename);
  const [failedSrc, setFailedSrc] = useState<string | null>(null);
  const [reloadKey, setReloadKey] = useState(0);

  const page = view.pages[pageIndex] ?? view.pages[0] ?? null;
  const src = page ? resolveImageSrc(page) : null;
  const safePageNum = view.pages[pageIndex] ? pageIndex + 1 : 1;

  const modelQuotes = useMemo(() => quotes.filter((quote) => quote.verified === "model_read_image"), [quotes]);
  const pdfText = useMemo(() => (isPdf ? summarizePdfText(view.text) : null), [isPdf, view.text]);
  const textLines = useMemo(() => {
    if (isPdf || !view.text || view.text.trim().length === 0) return [];
    return view.text.split("\n");
  }, [isPdf, view.text]);

  const widthPercent = `${Math.round(Math.min(zoom, 2) * 100)}%`;
  const hasPdfText = pdfText !== null && (pdfText.heading !== null || pdfText.blocks.length > 0);
  const headingQuotes = pdfText?.heading ? rowQuoteMatches([pdfText.heading], quotes) : [];

  return (
    <div className="flex flex-col gap-5">
      {view.pages.length === 0 ? (
        <div className="rounded-[6px] border border-line bg-surface-subtle px-4 py-6 text-[13.5px] text-ink-3">
          {isPdf
            ? "The server returned no rendered page for this PDF."
            : "No raster page image is available for this exhibit."}
        </div>
      ) : src === null ? (
        <div
          role="alert"
          className="rounded-[6px] border border-bad-border bg-bad-banner px-4 py-4 text-[13.5px] text-ink-body"
        >
          <span className="font-medium text-bad-strong">Page image unavailable.</span> The server returned a page path
          outside <code className="font-mono text-[12.5px]">/api/</code>, so the browser will not load it.
        </div>
      ) : failedSrc === src ? (
        <div
          role="alert"
          className="flex items-center justify-between gap-3 rounded-[6px] border border-bad-border bg-bad-banner px-4 py-4 text-[13.5px] text-ink-body"
        >
          <span>
            <span className="font-medium text-bad-strong">Page {safePageNum} failed to load.</span> Check the backend
            image route and try again.
          </span>
          <button
            type="button"
            onClick={() => {
              setFailedSrc(null);
              setReloadKey((prev) => prev + 1);
            }}
            className="shrink-0 cursor-pointer rounded-[6px] border border-line-strong bg-paper px-3 py-1 text-[13px] font-medium text-ink hover:bg-hover"
          >
            Retry
          </button>
        </div>
      ) : (
        <img
          key={`${src}-${reloadKey}`}
          src={src}
          alt={`${filename} page ${safePageNum}`}
          onError={() => setFailedSrc(src)}
          style={{ width: widthPercent }}
          className={`block rounded-[4px] border border-card-border bg-paper ${
            isPdf ? "shadow-[0_1px_3px_rgb(0_0_0/0.08)]" : ""
          } ${zoom > 1 ? "max-w-none" : "max-w-full"}`}
          draggable={false}
        />
      )}

      {modelQuotes.length > 0 ? (
        <div className="flex flex-col gap-2">
          <div className="flex items-baseline gap-2">
            <span className="text-[13.5px] font-semibold whitespace-nowrap text-ink">Read from the image</span>
            <span className="inline-flex items-center gap-[5px] text-[12.5px] whitespace-nowrap text-ink-4">
              <ScanText size={12} className="shrink-0 self-center text-ink-faint" aria-hidden="true" />
              {readingModel ?? "the model"}
            </span>
          </div>
          {modelQuotes.map((quote) => {
            const isActive = activeQuoteIndex === quote.index;
            return (
              <p
                key={quote.index}
                data-quote-index={quote.index}
                className={`m-0 rounded-[6px] px-[14px] py-[10px] text-[14.5px] font-semibold leading-[1.5] text-ink wrap-anywhere ${
                  isActive
                    ? "bg-rose-row shadow-[inset_3px_0_0_var(--color-rose-ink),inset_0_0_0_1px_var(--color-rose-ink)]"
                    : "bg-canvas"
                }`}
              >
                “{quote.text}”
              </p>
            );
          })}
          <span className="text-[12.5px] text-ink-4 text-pretty">
            No text layer backs this line. It was read from the image by the model.
          </span>
        </div>
      ) : null}

      {hasPdfText && pdfText ? (
        <div className="flex flex-col gap-[10px]">
          <div className="flex items-baseline gap-2">
            <span className="text-[13.5px] font-semibold whitespace-nowrap text-ink">What the PDF says</span>
            <span className="text-[12.5px] whitespace-nowrap text-ink-4">from its embedded text</span>
          </div>
          <div className="overflow-hidden rounded-[10px] border border-line">
            {pdfText.heading !== null ? (
              <div
                data-quote-index={headingQuotes.length > 0 ? headingQuotes.join(" ") : undefined}
                className={`border-b border-line-faint px-[14px] py-3 text-[14px] font-semibold text-ink wrap-anywhere ${quoteRowClass(
                  headingQuotes,
                  activeQuoteIndex
                )}`}
              >
                <HighlightedText text={pdfText.heading} quotes={quotes} activeQuoteIndex={activeQuoteIndex} />
              </div>
            ) : null}
            {pdfText.blocks.map((block, blockIndex) => {
              if (block.kind === "fields") {
                return (
                  <div
                    key={blockIndex}
                    className="grid grid-cols-2 border-b border-line-faint last:border-b-0 max-[520px]:grid-cols-1"
                  >
                    {block.fields.map((field, fieldIndex) => {
                      const matched = rowQuoteMatches([field.line], quotes);
                      return (
                        <div
                          key={fieldIndex}
                          data-quote-index={matched.length > 0 ? matched.join(" ") : undefined}
                          className={`flex min-w-0 flex-col gap-px border-b border-line-faint px-[14px] py-[9px] last:border-b-0 ${quoteRowClass(
                            matched,
                            activeQuoteIndex
                          )}`}
                        >
                          <span className="text-[11.5px] text-ink-muted wrap-anywhere">
                            <HighlightedText text={field.label} quotes={quotes} activeQuoteIndex={activeQuoteIndex} inline />
                          </span>
                          <span className="text-[13.5px] text-ink wrap-anywhere">
                            <HighlightedText text={field.value} quotes={quotes} activeQuoteIndex={activeQuoteIndex} />
                          </span>
                        </div>
                      );
                    })}
                  </div>
                );
              }
              const matched = rowQuoteMatches([block.line], quotes);
              return (
                <div
                  key={blockIndex}
                  data-quote-index={matched.length > 0 ? matched.join(" ") : undefined}
                  className={`border-b border-line-faint px-[14px] py-1.5 text-[12.5px] leading-[1.5] text-ink-body last:border-b-0 wrap-anywhere ${quoteRowClass(
                    matched,
                    activeQuoteIndex
                  )}`}
                >
                  <HighlightedText text={block.line} quotes={quotes} activeQuoteIndex={activeQuoteIndex} />
                </div>
              );
            })}
          </div>
        </div>
      ) : null}

      {isPdf && !hasPdfText && modelQuotes.length === 0 && view.pages.length > 0 ? (
        <p className="m-0 text-[12.5px] text-ink-4 text-pretty">
          This PDF has no embedded text layer. Quotes from it can only be read from the image.
        </p>
      ) : null}

      {textLines.length > 0 ? (
        <div className="flex flex-col gap-2">
          <span className="text-[13.5px] font-semibold text-ink">Text in this file</span>
          <div className="flex flex-col gap-[6px] rounded-[6px] border border-line bg-surface-subtle px-[14px] py-[12px] text-[14px] leading-[1.55] text-ink">
            {textLines.map((line, lineIndex) => {
              const lineQuotes = rowQuoteMatches([line], quotes);
              return (
                <span
                  key={lineIndex}
                  data-quote-index={lineQuotes.length > 0 ? lineQuotes.join(" ") : undefined}
                  className="wrap-anywhere"
                >
                  <HighlightedText text={line} quotes={quotes} activeQuoteIndex={activeQuoteIndex} />
                </span>
              );
            })}
          </div>
        </div>
      ) : null}
    </div>
  );
}
