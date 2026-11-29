/**
 * Raster document view (`kind: "image"`): renders JPEG/PNG scans and server-rasterized PDF
 * pages exclusively via safe `<img src={resolveImageSrc(page)}>` URLs (never PDF.js or raw HTML).
 * Displays model-read scan quotes and optional server-extracted text layers below the page.
 */
import { ScanLine } from "lucide-react";
import { useMemo, useState } from "react";
import { resolveImageSrc } from "../../api/client";
import type { ImageDocView as ImageDocViewType } from "../../types/contract";
import { rowQuoteMatches, type IndexedQuote } from "../../utils/highlight";
import { HighlightedText } from "./HighlightedText";

export interface ImageDocViewProps {
  view: ImageDocViewType;
  filename: string;
  pageIndex: number;
  zoom: number;
  readingModel: string | null;
  quotes: IndexedQuote[];
  activeQuoteIndex: number | null;
}

/** Renders one rasterized page image, model-read scan quotes, and optional embedded text. */
export function ImageDocView({
  view,
  filename,
  pageIndex,
  zoom,
  readingModel,
  quotes,
  activeQuoteIndex,
}: ImageDocViewProps) {
  const [failedSrc, setFailedSrc] = useState<string | null>(null);
  const [reloadKey, setReloadKey] = useState(0);

  const page = view.pages[pageIndex] ?? view.pages[0] ?? null;
  const src = page ? resolveImageSrc(page) : null;
  const safePageNum = view.pages[pageIndex] ? pageIndex + 1 : 1;

  const modelQuotes = useMemo(() => quotes.filter((quote) => quote.verified === "model_read_image"), [quotes]);
  const textLines = useMemo(() => {
    if (!view.text || view.text.trim().length === 0) return [];
    return view.text.split("\n");
  }, [view.text]);

  const widthPercent = `${Math.round(Math.min(zoom, 2) * 100)}%`;

  return (
    <div className="flex flex-col gap-4">
      {view.pages.length === 0 ? (
        <div className="rounded-[5px] border border-line bg-surface-subtle px-3.5 py-4 text-[11.5px] text-ink-3">
          No raster page image is available for this exhibit.
        </div>
      ) : src === null ? (
        <div
          role="alert"
          className="rounded-[5px] border border-bad-border bg-bad-banner px-3.5 py-3 text-[11.5px] text-ink-body"
        >
          <span className="font-medium text-bad-strong">Page image unavailable.</span> The server returned a page path
          outside <code className="font-mono text-[11px]">/api/</code>, so the browser will not load it.
        </div>
      ) : failedSrc === src ? (
        <div
          role="alert"
          className="flex items-center justify-between gap-2.5 rounded-[5px] border border-bad-border bg-bad-banner px-3.5 py-3 text-[11.5px] text-ink-body"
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
            className="shrink-0 cursor-pointer rounded-[5px] border border-line-strong bg-paper px-2.5 py-1 text-[11.5px] font-medium text-ink hover:bg-hover"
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
            zoom > 1 ? "max-w-none" : "max-w-full"
          }`}
          draggable={false}
        />
      )}

      {modelQuotes.length > 0 ? (
        <div className="flex flex-col gap-1.5">
          <div className="flex items-baseline gap-1.5">
            <span className="text-[12px] font-semibold whitespace-nowrap text-ink">Read from the image</span>
            <span className="inline-flex items-center gap-1 text-[11px] whitespace-nowrap text-ink-4">
              <ScanLine size={11} className="shrink-0 text-ink-faint" aria-hidden="true" />
              {readingModel ?? "Gemini"}
            </span>
          </div>
          {modelQuotes.map((quote) => {
            const isActive = activeQuoteIndex === quote.index;
            return (
              <p
                key={quote.index}
                data-quote-index={quote.index}
                className={`m-0 rounded-[5px] px-3 py-2 text-[12.5px] font-semibold leading-[1.48] text-ink wrap-anywhere ${
                  isActive ? "bg-rose-row shadow-[inset_3px_0_0_var(--color-rose-ink),inset_0_0_0_1px_var(--color-rose-ink)]" : "bg-canvas"
                }`}
              >
                “{quote.text}”
              </p>
            );
          })}
          <span className="text-[11px] text-ink-4 text-pretty">
            No text layer backs this line. It was read from the image by the model.
          </span>
        </div>
      ) : null}

      {textLines.length > 0 ? (
        <div className="flex flex-col gap-1.5">
          <span className="text-[12px] font-semibold text-ink">Text in this file</span>
          <div className="flex flex-col gap-[5px] rounded-[5px] border border-line bg-surface-subtle p-2.5 text-[12px] leading-[1.52] text-ink">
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
