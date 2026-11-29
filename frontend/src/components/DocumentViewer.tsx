/**
 * Right-pane Exhibit Document Viewer (v7 floating-sheet design): lettered exhibit tabs (A, B, C...),
 * page pagination for raster PDFs, zoom controls, focus/split toggle, floating file-details popover,
 * and smooth scroll-to-quote anchoring across table, text/mail, and raster image views.
 */
import { ChevronLeft, ChevronRight, Info, Maximize2, Minimize2, Minus, Plus } from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { getDocumentView } from "../api/client";
import { DEFAULT_ZOOM, ZOOM_LEVELS } from "../config";
import { useKeyedFetch } from "../state/useKeyedFetch";
import type { DatasetKey, DocViewResponse, LeadDetail } from "../types/contract";
import { docDisplayName, exhibitLetter, isMailThreadBlocks } from "../utils/docHelpers";
import { indexQuotes, locatableQuotes, type IndexedQuote } from "../utils/highlight";
import { ImageDocView } from "./docview/ImageDocView";
import { TableDocView } from "./docview/TableDocView";
import { TextDocView } from "./docview/TextDocView";

export interface DocumentViewerProps {
  dataset: DatasetKey;
  lead: LeadDetail;
  activeDocId: string | null;
  activeQuote: IndexedQuote | null;
  quoteJumpSeq: number;
  focus: boolean;
  onSelectDoc: (documentId: string) => void;
  onToggleFocus: () => void;
  onGoToEntries: () => void;
  onJumpToEntry: (entryNumber: string) => void;
}

const docCache = new Map<string, DocViewResponse>();

const SKELETON_WIDTHS = ["92%", "84%", "96%", "72%", "88%", "78%", "94%", "64%", "80%"] as const;

/** Derives the human-readable exhibit heading from the loaded view or filename fallback. */
function resolveExhibitTitle(docView: DocViewResponse | null, filename: string): string {
  if (!docView) return docDisplayName(filename);
  const { view } = docView;
  if (view.kind === "table") {
    const docMeta = view.meta.find(([key]) => key === "Document");
    return docMeta?.[1]?.trim() || docDisplayName(filename);
  }
  if (view.kind === "text") {
    if (isMailThreadBlocks(view.blocks)) return "Correspondence";
    const first = view.blocks[0];
    if (first && first.type === "p" && first.text.length < 90) return first.text;
    return docDisplayName(filename);
  }
  return docDisplayName(filename);
}

/** Renders the lettered exhibit tabs, toolbar controls, metadata popover, and safe exhibit body. */
export function DocumentViewer({
  dataset,
  lead,
  activeDocId,
  activeQuote,
  quoteJumpSeq,
  focus,
  onSelectDoc,
  onToggleFocus,
  onGoToEntries,
  onJumpToEntry,
}: DocumentViewerProps) {
  const [zoom, setZoom] = useState<number>(DEFAULT_ZOOM);
  const [pageByDoc, setPageByDoc] = useState<Record<string, number>>({});
  const [infoOpen, setInfoOpen] = useState(false);

  const scrollRef = useRef<HTMLDivElement>(null);
  const infoContainerRef = useRef<HTMLSpanElement>(null);

  const activeDocIndex = useMemo(() => {
    if (lead.documents.length === 0) return -1;
    const found = activeDocId ? lead.documents.findIndex((doc) => doc.document_id === activeDocId) : -1;
    return found >= 0 ? found : 0;
  }, [lead.documents, activeDocId]);

  const activeDoc = activeDocIndex >= 0 ? lead.documents[activeDocIndex] : null;
  const resolvedDocId = activeDoc?.document_id ?? null;

  const loadDoc = useCallback(
    () => getDocumentView(dataset, resolvedDocId ?? ""),
    [dataset, resolvedDocId]
  );

  const { state, retry } = useKeyedFetch(
    docCache,
    resolvedDocId !== null ? `${dataset}:${resolvedDocId}` : null,
    loadDoc
  );

  const docView = state.data;

  // Close the file-details popover when switching exhibits, and reset zoom to 100% on widen toggle.
  useEffect(() => {
    setInfoOpen(false);
  }, [resolvedDocId]);

  useEffect(() => {
    setZoom(DEFAULT_ZOOM);
  }, [focus]);

  useEffect(() => {
    if (!infoOpen) return;
    const handlePointerDown = (event: MouseEvent) => {
      if (infoContainerRef.current && !infoContainerRef.current.contains(event.target as Node)) {
        setInfoOpen(false);
      }
    };
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") setInfoOpen(false);
    };
    document.addEventListener("mousedown", handlePointerDown);
    document.addEventListener("keydown", handleKeyDown);
    return () => {
      document.removeEventListener("mousedown", handlePointerDown);
      document.removeEventListener("keydown", handleKeyDown);
    };
  }, [infoOpen]);

  const allQuotes = useMemo(() => indexQuotes(lead.reading), [lead.reading]);
  const docQuotes = useMemo(
    () => (resolvedDocId !== null ? locatableQuotes(allQuotes, resolvedDocId) : []),
    [allQuotes, resolvedDocId]
  );

  const activeQuoteHere =
    activeQuote !== null && resolvedDocId !== null && activeQuote.document_id === resolvedDocId ? activeQuote : null;
  const activeQuoteIndex = activeQuoteHere ? activeQuoteHere.index : null;

  // Scroll smoothly to the highlighted quote whenever the operator jumps to a quote or the doc loads.
  useEffect(() => {
    if (activeQuoteIndex === null || state.status !== "ready" || !scrollRef.current) return;
    const container = scrollRef.current;
    const target =
      container.querySelector(`mark[data-quote-index="${activeQuoteIndex}"]`) ??
      container.querySelector(`[data-quote-index~="${activeQuoteIndex}"]`);
    if (target) {
      target.scrollIntoView({ behavior: "smooth", block: "center" });
    }
  }, [quoteJumpSeq, activeQuoteIndex, state.status, resolvedDocId]);

  if (lead.documents.length === 0 || activeDoc === null) {
    return (
      <section className="flex h-full min-h-0 min-w-0 flex-col border-l border-line bg-paper" aria-label="Exhibits">
        <div className="flex flex-1 flex-col justify-center p-7">
          <div className="text-[18px] font-normal text-ink">No exhibits yet</div>
          <p className="mt-1.5 mb-0 max-w-[300px] text-[12.5px] text-ink-3 text-pretty">
            Pull one entry to request its source documents. The ledger names alone are not evidence.
          </p>
          <button
            type="button"
            onClick={onGoToEntries}
            className="mt-3.5 h-[32px] self-start cursor-pointer rounded-[3px] border border-ink bg-transparent px-3.5 text-[12.5px] text-ink transition-colors hover:bg-hover"
          >
            Go to entries
          </button>
        </div>
      </section>
    );
  }

  const imageView = docView?.view.kind === "image" ? docView.view : null;
  const isImageDoc = imageView !== null;
  const pageCount = imageView ? imageView.pages.length : 1;
  const rawPage = pageByDoc[activeDoc.document_id] ?? 0;
  const pageIndex = Math.max(0, Math.min(pageCount - 1, rawPage));

  const setPageDelta = (delta: number) => {
    const next = Math.max(0, Math.min(pageCount - 1, pageIndex + delta));
    setPageByDoc((prev) => ({ ...prev, [activeDoc.document_id]: next }));
  };

  const zoomIdx = ZOOM_LEVELS.indexOf(zoom);
  const effectiveZoomIdx = zoomIdx >= 0 ? zoomIdx : ZOOM_LEVELS.indexOf(DEFAULT_ZOOM);
  const canZoomOut = effectiveZoomIdx > 0;
  const canZoomIn = effectiveZoomIdx < ZOOM_LEVELS.length - 1;

  const handleZoomOut = () => {
    if (canZoomOut) setZoom(ZOOM_LEVELS[effectiveZoomIdx - 1]);
  };

  const handleZoomIn = () => {
    if (canZoomIn) setZoom(ZOOM_LEVELS[effectiveZoomIdx + 1]);
  };

  const handleToggleFocus = () => {
    setZoom(DEFAULT_ZOOM);
    onToggleFocus();
  };

  const docTitle = resolveExhibitTitle(docView, activeDoc.filename);
  const diagnosticEntry = lead.entries.find((entry) => entry.diagnostic);
  const sourceLabel =
    diagnosticEntry && activeDoc.entry_number === diagnosticEntry.entry_number
      ? "PBC request · diagnostic entry"
      : "PBC request · related entry";

  const showQuoteNotFound =
    activeQuoteHere !== null && activeQuoteHere.verified === "not_found";

  return (
    <section className="flex h-full min-h-0 min-w-0 flex-col border-l border-line bg-paper" aria-label="Exhibits">
      <div className="flex shrink-0 items-center gap-1 border-b border-line bg-paper pt-2.5 pr-3 pl-4">
        <div role="tablist" aria-label="Held exhibits" className="flex min-w-0 flex-1 gap-3 overflow-hidden">
          {lead.documents.map((doc, index) => {
            const isActive = doc.document_id === activeDoc.document_id;
            const showName = isActive || focus;
            return (
              <button
                key={doc.document_id}
                type="button"
                role="tab"
                aria-selected={isActive}
                title={doc.filename}
                onClick={() => onSelectDoc(doc.document_id)}
                className={`flex cursor-pointer items-baseline gap-1.5 border-none bg-transparent pt-[3px] pb-[8px] transition-colors hover:text-ink ${
                  isActive
                    ? "min-w-[36px] flex-[0_1_auto] text-ink shadow-[inset_0_-2px_0_#191917]"
                    : "flex-none text-[#7A7873]"
                }`}
              >
                <span
                  className={`inline-grid h-[18px] w-[18px] shrink-0 place-items-center self-center rounded-[4px] text-[10.5px] font-semibold ${
                    isActive ? "bg-rose-row text-rose-ink" : "bg-transparent text-ink-muted"
                  }`}
                >
                  {exhibitLetter(index)}
                </span>
                {showName ? (
                  <span className="min-w-0 truncate text-[12px]">{docDisplayName(doc.filename)}</span>
                ) : null}
              </button>
            );
          })}
        </div>

        <div className="ml-2 flex shrink-0 items-center gap-[2px] pb-[5px]">
          {isImageDoc && pageCount > 1 ? (
            <>
              <button
                type="button"
                onClick={() => setPageDelta(-1)}
                disabled={pageIndex <= 0}
                aria-label="Previous page"
                className="grid h-[24px] w-[24px] cursor-pointer place-items-center border-none bg-transparent text-ink-3 transition-colors hover:text-ink disabled:cursor-default disabled:opacity-35"
              >
                <ChevronLeft size={12.5} aria-hidden="true" />
              </button>
              <span className="min-w-[34px] text-center font-mono text-[11px] text-ink-3 tabular-nums">
                {pageIndex + 1}/{pageCount}
              </span>
              <button
                type="button"
                onClick={() => setPageDelta(1)}
                disabled={pageIndex >= pageCount - 1}
                aria-label="Next page"
                className="mr-1.5 grid h-[24px] w-[24px] cursor-pointer place-items-center border-none bg-transparent text-ink-3 transition-colors hover:text-ink disabled:cursor-default disabled:opacity-35"
              >
                <ChevronRight size={12.5} aria-hidden="true" />
              </button>
            </>
          ) : null}

          <button
            type="button"
            onClick={handleZoomOut}
            disabled={!canZoomOut}
            aria-label="Zoom out"
            className="grid h-[24px] w-[24px] cursor-pointer place-items-center border-none bg-transparent text-ink-3 transition-colors hover:text-ink disabled:cursor-default disabled:opacity-35"
          >
            <Minus size={12.5} aria-hidden="true" />
          </button>
          <span className="min-w-[34px] text-center font-mono text-[11px] text-ink-3 tabular-nums">
            {Math.round(zoom * 100)}%
          </span>
          <button
            type="button"
            onClick={handleZoomIn}
            disabled={!canZoomIn}
            aria-label="Zoom in"
            className="grid h-[24px] w-[24px] cursor-pointer place-items-center border-none bg-transparent text-ink-3 transition-colors hover:text-ink disabled:cursor-default disabled:opacity-35"
          >
            <Plus size={12.5} aria-hidden="true" />
          </button>

          <button
            type="button"
            onClick={handleToggleFocus}
            aria-label={focus ? "Show checks" : "Widen exhibit"}
            title={focus ? "Show checks" : "Widen exhibit"}
            aria-pressed={focus}
            className="ml-1 grid h-[24px] w-[24px] cursor-pointer place-items-center border-none bg-transparent text-ink-3 transition-colors hover:text-ink"
          >
            {focus ? <Minimize2 size={12.5} aria-hidden="true" /> : <Maximize2 size={12.5} aria-hidden="true" />}
          </button>
        </div>
      </div>

      <div ref={scrollRef} className="min-h-0 flex-1 overflow-x-auto overflow-y-auto">
        {showQuoteNotFound ? (
          <div
            role="alert"
            className="mx-5 mt-3 rounded-[7px] bg-bad-banner px-3 py-2 text-[12px] shadow-[inset_3px_0_0_#B42A28] text-pretty"
          >
            <span className="font-medium text-bad-strong">Quote not found in this exhibit.</span>{" "}
            <span className="text-ink-body">{activeQuoteHere.text}</span>
          </div>
        ) : null}

        <div className="bg-paper px-5 pt-4 pb-8" style={{ zoom: isImageDoc ? 1 : zoom }}>
          <div className="mb-4 flex items-center gap-2.5">
            <span className="grid h-[20px] w-[20px] shrink-0 place-items-center rounded-[5px] bg-rose-row text-[11.5px] font-semibold text-rose-ink">
              {exhibitLetter(activeDocIndex)}
            </span>
            <h2 className="m-0 min-w-0 flex-1 text-[15px] font-semibold leading-[1.3] tracking-[-0.01em] text-ink wrap-anywhere">
              {docTitle}
            </h2>

            <span ref={infoContainerRef} className="relative shrink-0">
              <button
                type="button"
                onClick={() => setInfoOpen((open) => !open)}
                aria-label="File details"
                title="File details"
                aria-expanded={infoOpen}
                className={`grid h-[24px] w-[24px] cursor-pointer place-items-center rounded-[6px] border text-ink-3 transition-colors hover:text-ink ${
                  infoOpen ? "border-[#CFCFCA] bg-selected" : "border-line-strong bg-paper hover:bg-hover"
                }`}
              >
                <Info size={12.5} aria-hidden="true" />
              </button>

              {infoOpen ? (
                <div
                  role="dialog"
                  aria-label="File details"
                  className="absolute top-[30px] right-0 z-30 grid w-[260px] grid-cols-[66px_minmax(0,1fr)] gap-x-2 gap-y-[6px] rounded-[8px] border border-line-strong bg-paper p-2.5 text-[11.5px] leading-[1.4] shadow-[0_10px_30px_rgba(20,20,19,0.12)]"
                >
                  <span className="text-ink-4">File</span>
                  <span className="font-mono text-ink wrap-anywhere">{activeDoc.filename}</span>

                  <span className="text-ink-4">Entry</span>
                  <span className="font-mono text-ink wrap-anywhere">{activeDoc.entry_number}</span>

                  <span className="text-ink-4">Type</span>
                  <span className="font-mono text-ink wrap-anywhere">{activeDoc.content_type}</span>

                  <span className="text-ink-4">Document</span>
                  <span className="font-mono text-ink wrap-anywhere">{activeDoc.document_id}</span>

                  <span className="text-ink-4">SHA-256</span>
                  <span className="font-mono text-ink wrap-anywhere" title={activeDoc.sha256}>
                    {activeDoc.sha256 ? `${activeDoc.sha256.slice(0, 16)}…` : "—"}
                  </span>

                  <span className="text-ink-4">Source</span>
                  <span className="text-ink wrap-anywhere">{sourceLabel}</span>
                </div>
              ) : null}
            </span>
          </div>

          {state.status === "error" ? (
            <div
              role="alert"
              className="rounded-[7px] border border-bad-border bg-bad-banner px-3.5 py-3 text-[12px] text-ink-body"
            >
              <div className="font-semibold text-bad-strong">{activeDoc.filename} unavailable</div>
              {state.error ? <p className="mt-1 mb-0 text-[11.5px] text-ink-2">{state.error}</p> : null}
              <button
                type="button"
                onClick={retry}
                className="mt-2.5 cursor-pointer rounded-[5px] border border-line-strong bg-paper px-2.5 py-1 text-[11.5px] font-medium text-ink hover:bg-hover"
              >
                Retry exhibit
              </button>
            </div>
          ) : state.status === "loading" || docView === null ? (
            <div aria-busy="true" aria-label={`Loading ${activeDoc.filename}`} className="flex flex-col gap-2.5">
              <span className="h-[15px] w-[55%] rounded-[4px] bg-line-soft" />
              <span className="mb-2 h-[9px] w-[35%] rounded-[4px] bg-[#F3F3F1]" />
              {SKELETON_WIDTHS.map((width, index) => (
                <span key={index} style={{ width }} className="h-[9px] rounded-[4px] bg-[#F3F3F1]" />
              ))}
            </div>
          ) : docView.view.kind === "table" ? (
            <TableDocView
              view={docView.view}
              documentId={activeDoc.document_id}
              lead={lead}
              quotes={docQuotes}
              activeQuoteIndex={activeQuoteIndex}
              wide={focus}
              onJumpToEntry={onJumpToEntry}
            />
          ) : docView.view.kind === "text" ? (
            <TextDocView
              view={docView.view}
              lead={lead}
              quotes={docQuotes}
              activeQuoteIndex={activeQuoteIndex}
            />
          ) : docView.view.kind === "image" ? (
            <ImageDocView
              view={docView.view}
              filename={activeDoc.filename}
              pageIndex={pageIndex}
              zoom={zoom}
              readingModel={lead.reading?.model ?? null}
              quotes={docQuotes}
              activeQuoteIndex={activeQuoteIndex}
            />
          ) : (
            <div
              role="alert"
              className="rounded-[7px] border border-bad-border bg-bad-banner px-3.5 py-3 text-[12px] text-bad-strong"
            >
              Unsupported exhibit view returned by server.
            </div>
          )}
        </div>
      </div>
    </section>
  );
}
