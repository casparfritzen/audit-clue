/**
 * Checks & Reading Panel (v7 floating-sheet archival workbench).
 * Renders the top segmented check-count filter bar, blocking-check alert banner,
 * sticky 3-column grouped checks table (`Attribution`, `Exemptions`, `Ledger and evidence`)
 * with expandable details and inline exhibit quotes, collapsible `Quotes` group,
 * honest empty/loading/503 states, and the bottom draft-eligibility note strip.
 */
import { ChevronDown, ChevronRight, ChevronUp, X } from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";
import { BLOCKING_CHECKS, CHECK_GROUPS, CHECK_LABELS, PRACTICE_READ_ONLY } from "../config";
import type { ReadingUi } from "../state/useWorkbench";
import type { CheckCode, CheckStatus, DocMeta, LeadDetail } from "../types/contract";
import { docDisplayName, exhibitLetter, shortSourceName } from "../utils/docHelpers";
import { evaluateDraft, orderedChecks, type OrderedCheck } from "../utils/draftRules";
import { formatClock } from "../utils/format";
import { indexQuotes, type IndexedQuote } from "../utils/highlight";
import { CHECK_STATUS, QUOTE_VERIFIED, TONE_BADGE, TONE_BAR } from "../utils/semantics";

export interface ReadingPanelProps {
  lead: LeadDetail;
  readingUi: ReadingUi;
  inTray: boolean;
  activeQuoteIndex: number | null;
  externalToggleCheck: { code: CheckCode; seq: number } | null;
  onRunReading: (force: boolean) => void;
  onOpenDocument: (documentId: string) => void;
  onFocusQuote: (quote: IndexedQuote) => void;
  onGoToEntries: () => void;
}

/** Summarizes the worst status across a check group (`N failed`, `N warning(s)`, `N unknown`, or `All passed`). */
function groupSummaryText(items: OrderedCheck[]): string {
  const failCount = items.filter((check) => check.status === "fail").length;
  if (failCount > 0) return `${failCount} failed`;
  const warnCount = items.filter((check) => check.status === "warn").length;
  if (warnCount > 0) return `${warnCount} ${warnCount === 1 ? "warning" : "warnings"}`;
  const unknownCount = items.filter((check) => check.status === "unknown").length;
  if (unknownCount > 0) return `${unknownCount} unknown`;
  return "All passed";
}

/** Renders the v7 Checks & Reading split pane for the selected scheme. */
export function ReadingPanel({
  lead,
  readingUi,
  inTray,
  activeQuoteIndex,
  externalToggleCheck,
  onRunReading,
  onOpenDocument,
  onFocusQuote,
  onGoToEntries,
}: ReadingPanelProps) {
  const [filter, setFilter] = useState<CheckStatus | null>(null);
  const [closedGroups, setClosedGroups] = useState<Record<string, boolean>>({ quotes: true });
  const [openChecks, setOpenChecks] = useState<Record<string, boolean>>({});
  const lastExternalSeqRef = useRef<number | null>(null);

  const reading = lead.reading;
  const docCount = lead.documents.length;

  useEffect(() => {
    setFilter(null);
  }, [lead.lead_id]);

  useEffect(() => {
    if (externalToggleCheck === null || externalToggleCheck.seq === lastExternalSeqRef.current) return;
    lastExternalSeqRef.current = externalToggleCheck.seq;
    const { code } = externalToggleCheck;
    const group = CHECK_GROUPS.find((item) => item.codes.includes(code));
    const checkKey = `${lead.lead_id}:${code}`;
    setFilter(null);
    if (group) {
      setClosedGroups((prev) => (prev[group.key] ? { ...prev, [group.key]: false } : prev));
    }
    setOpenChecks((prev) => ({ ...prev, [checkKey]: !prev[checkKey] }));
  }, [externalToggleCheck, lead.lead_id]);

  const { checks, checkByCode, blocking, counts, eligibility, quotesAll, docByFilename, docById, letterByDocId } =
    useMemo(() => {
      const ordered = reading ? orderedChecks(reading) : [];
      const byCode = new Map<CheckCode, OrderedCheck>();
      const statusCounts: Record<CheckStatus, number> = { pass: 0, warn: 0, fail: 0, unknown: 0 };
      for (const check of ordered) {
        byCode.set(check.code, check);
        statusCounts[check.status] += 1;
      }

      const byFilename = new Map<string, DocMeta>();
      const byId = new Map<string, DocMeta>();
      const letters = new Map<string, string>();
      lead.documents.forEach((doc, idx) => {
        byFilename.set(doc.filename, doc);
        byId.set(doc.document_id, doc);
        letters.set(doc.document_id, exhibitLetter(idx));
      });

      return {
        checks: ordered,
        checkByCode: byCode,
        blocking: ordered.filter((check) => check.status === "fail" && BLOCKING_CHECKS.includes(check.code)),
        counts: statusCounts,
        eligibility: evaluateDraft(reading),
        quotesAll: indexQuotes(reading),
        docByFilename: byFilename,
        docById: byId,
        letterByDocId: letters,
      };
    }, [lead.documents, reading]);

  const chipStatuses: CheckStatus[] =
    counts.unknown > 0 ? ["pass", "warn", "fail", "unknown"] : ["pass", "warn", "fail"];

  const toggleGroup = (key: string, defaultClosed = false) => {
    setClosedGroups((prev) => ({ ...prev, [key]: !(prev[key] ?? defaultClosed) }));
  };

  const toggleCheck = (code: CheckCode) => {
    const checkKey = `${lead.lead_id}:${code}`;
    setOpenChecks((prev) => ({ ...prev, [checkKey]: !prev[checkKey] }));
  };

  const quotesClosed = closedGroups.quotes ?? true;
  const notFoundQuoteCount = quotesAll.filter((quote) => quote.verified === "not_found").length;

  return (
    <section className="flex flex-col min-h-0 min-w-0 border-r border-line bg-paper" aria-label="Checks and reading">
      {/* Top toolbar: segmented check-count filter chips + clear button + read timestamp */}
      <div className="h-[42px] shrink-0 flex items-center gap-2 px-3.5">
        <div
          role="group"
          aria-label="Filter checks by result"
          className="flex shrink-0 h-[28px] border border-line-strong rounded-[7px] overflow-hidden"
        >
          {chipStatuses.map((status) => {
            const sem = CHECK_STATUS[status];
            const count = counts[status];
            const active = filter === status;
            const ariaText = `${count} ${sem.label.toLowerCase()}`;
            return (
              <button
                key={status}
                type="button"
                aria-pressed={active}
                aria-label={ariaText}
                title={ariaText}
                onClick={() => setFilter((cur) => (cur === status ? null : status))}
                className={`flex items-center gap-1.5 px-[9px] border-l border-line-strong first:border-l-0 cursor-pointer ${
                  active ? "bg-selected" : "bg-paper hover:bg-canvas"
                }`}
              >
                <span className={`w-[15px] h-[15px] rounded-[3.5px] grid place-items-center ${TONE_BADGE[sem.tone]}`}>
                  <sem.Icon size={10} strokeWidth={2.25} aria-hidden="true" />
                </span>
                <span className="text-[12.5px] tabular-nums text-ink">{count}</span>
              </button>
            );
          })}
        </div>

        {filter !== null ? (
          <button
            type="button"
            onClick={() => setFilter(null)}
            className="h-[28px] px-2 border border-line-strong rounded-[7px] bg-paper hover:bg-hover flex items-center gap-1 text-[12px] text-ink cursor-pointer"
          >
            <X size={11} className="text-ink-3" aria-hidden="true" />
            Clear
          </button>
        ) : null}

        <span className="ml-auto text-[11.5px] text-ink-muted whitespace-nowrap">
          {reading ? `Read ${formatClock(reading.read_at)}${reading.cached ? " · cached" : ""}` : ""}
        </span>
      </div>

      {/* Scrollable body */}
      <div className="flex-1 min-h-0 overflow-y-auto overflow-x-hidden">
        {blocking.length > 0 ? (
          <div role="alert" className="mx-3.5 mb-2.5 px-3 py-2 rounded-[7px] bg-bad-banner">
            <div className="text-[12.5px] font-medium text-bad-strong">
              Do not accuse —{" "}
              {blocking.length === 1
                ? `${CHECK_LABELS[blocking[0].code].toLowerCase()} failed`
                : `${blocking.length} checks failed`}
            </div>
            {blocking.map((item) => (
              <p key={item.code} className="mt-1 text-[12px] text-ink-body [text-wrap:pretty]">
                {item.detail}
              </p>
            ))}
          </div>
        ) : null}

        {reading ? (
          <>
            {/* Sticky 3-column table header */}
            <div className="sticky top-0 z-[2] grid grid-cols-[minmax(0,1fr)_98px_94px] h-[32px] items-center bg-paper border-y border-line text-[12px] text-ink-3">
              <span className="pl-3.5 flex items-center gap-2">
                <ChevronDown size={12} className="text-ink-muted shrink-0" aria-hidden="true" />
                Name
              </span>
              <span className="h-full flex items-center px-2.5 border-l border-line">Result</span>
              <span className="h-full flex items-center px-2.5 border-l border-line">Source</span>
            </div>

            {/* 3 Check Groups */}
            {CHECK_GROUPS.map((group) => {
              const items = group.codes
                .map((code) => checkByCode.get(code))
                .filter((check): check is OrderedCheck => check !== undefined);
              const visible = filter === null ? items : items.filter((check) => check.status === filter);
              if (visible.length === 0) return null;

              const isClosed = Boolean(closedGroups[group.key]);
              const summary = groupSummaryText(items);

              return (
                <div key={group.key}>
                  <button
                    type="button"
                    aria-expanded={!isClosed}
                    onClick={() => toggleGroup(group.key, false)}
                    className="w-full text-left bg-transparent grid grid-cols-[minmax(0,1fr)_98px_94px] min-h-[34px] items-stretch border-b border-line cursor-pointer hover:bg-surface-subtle"
                  >
                    <span className="pl-3.5 flex items-center gap-2 text-[12.5px] text-ink">
                      {isClosed ? (
                        <ChevronRight size={12} className="text-ink-muted shrink-0" aria-hidden="true" />
                      ) : (
                        <ChevronDown size={12} className="text-ink-muted shrink-0" aria-hidden="true" />
                      )}
                      <span className="truncate">{group.label}</span>
                    </span>
                    <span className="border-l border-line px-2.5 flex items-center gap-1.5 min-w-0">
                      <span className="flex gap-[2px] w-[18px] shrink-0" aria-hidden="true">
                        {items.map((item) => (
                          <span
                            key={item.code}
                            className={`flex-1 h-[3px] rounded-[2px] ${TONE_BAR[CHECK_STATUS[item.status].tone]}`}
                          />
                        ))}
                      </span>
                      <span className="text-[12px] text-ink whitespace-nowrap">{summary}</span>
                    </span>
                    <span className="border-l border-line px-2.5 flex items-center">
                      <span className="w-10 h-[2px] rounded-[2px] bg-card-border" aria-hidden="true" />
                    </span>
                  </button>

                  {!isClosed
                    ? visible.map((check) => {
                        const sem = CHECK_STATUS[check.status];
                        const isOpen = Boolean(openChecks[`${lead.lead_id}:${check.code}`]);
                        const doc = check.source ? (docByFilename.get(check.source) ?? null) : null;
                        const letter = doc ? (letterByDocId.get(doc.document_id) ?? "?") : null;
                        const matchedQuote = doc
                          ? (quotesAll.find(
                              (quote) => quote.document_id === doc.document_id && quote.verified !== "not_found"
                            ) ?? null)
                          : null;

                        return (
                          <div key={check.code} className="border-b border-line relative">
                            <span
                              aria-hidden="true"
                              className="absolute left-[19px] top-0 bottom-0 w-px bg-card-border"
                            />
                            <div
                              role="button"
                              tabIndex={0}
                              aria-expanded={isOpen}
                              onClick={() => toggleCheck(check.code)}
                              onKeyDown={(e) => {
                                if (e.key === "Enter" || e.key === " ") {
                                  e.preventDefault();
                                  toggleCheck(check.code);
                                }
                              }}
                              className="grid grid-cols-[minmax(0,1fr)_98px_94px] min-h-[34px] items-stretch cursor-pointer hover:bg-surface-subtle"
                            >
                              <span className="flex items-center py-[6px] pr-2.5 pl-[38px] text-[12.5px] leading-[1.35] text-ink">
                                {CHECK_LABELS[check.code]}
                              </span>
                              <span className="flex items-center justify-between gap-1 px-2.5 border-l border-line">
                                <span
                                  className={`inline-flex items-center h-[20px] px-[7px] rounded-[5px] text-[11.5px] whitespace-nowrap ${TONE_BADGE[sem.tone]}`}
                                >
                                  {sem.label}
                                </span>
                                {isOpen ? (
                                  <ChevronUp size={12} className="text-ink-muted shrink-0" aria-hidden="true" />
                                ) : (
                                  <ChevronDown size={12} className="text-ink-muted shrink-0" aria-hidden="true" />
                                )}
                              </span>
                              <span className="flex items-center min-w-0 px-2.5 border-l border-line">
                                {doc && letter ? (
                                  <button
                                    type="button"
                                    title={check.source ?? undefined}
                                    onClick={(e) => {
                                      e.stopPropagation();
                                      onOpenDocument(doc.document_id);
                                    }}
                                    className="min-w-0 p-0 border-0 bg-transparent text-left text-ink underline underline-offset-[3px] decoration-ink-faint cursor-pointer text-[11.5px] truncate"
                                  >
                                    Exhibit {letter}
                                  </button>
                                ) : (
                                  <span
                                    title={check.source ?? "Server rule"}
                                    className="min-w-0 text-[11.5px] text-ink-4 truncate"
                                  >
                                    {shortSourceName(check.source)}
                                  </span>
                                )}
                              </span>
                            </div>

                            {isOpen ? (
                              <>
                                <p className="m-0 pb-2 pl-[38px] pr-6 text-[12px] leading-[1.48] text-ink-2 [text-wrap:pretty]">
                                  {check.detail}
                                </p>
                                {matchedQuote && letter ? (
                                  <button
                                    type="button"
                                    onClick={(e) => {
                                      e.stopPropagation();
                                      onFocusQuote(matchedQuote);
                                    }}
                                    className="shadow-[inset_2px_0_0_var(--color-rose-ink)] ml-[38px] mr-6 mb-2.5 py-1 pl-2.5 w-[calc(100%-62px)] bg-transparent hover:bg-surface-subtle flex items-baseline gap-2 text-left cursor-pointer"
                                  >
                                    <span className="flex-1 min-w-0 font-serif text-[13px] leading-[1.38] text-ink wrap-anywhere">
                                      “{matchedQuote.text}”
                                    </span>
                                    <span className="text-[11px] text-rose-ink whitespace-nowrap shrink-0">
                                      Exhibit {letter} →
                                    </span>
                                  </button>
                                ) : null}
                              </>
                            ) : null}
                          </div>
                        );
                      })
                    : null}
                </div>
              );
            })}

            {/* Collapsible Quotes group (default collapsed, hidden when status filter is active) */}
            {filter === null && quotesAll.length > 0 ? (
              <div>
                <button
                  type="button"
                  aria-expanded={!quotesClosed}
                  onClick={() => toggleGroup("quotes", true)}
                  className="w-full text-left bg-transparent grid grid-cols-[minmax(0,1fr)_98px_94px] min-h-[34px] items-stretch border-b border-line cursor-pointer hover:bg-surface-subtle"
                >
                  <span className="pl-3.5 flex items-center gap-2 text-[12.5px] text-ink">
                    {quotesClosed ? (
                      <ChevronRight size={12} className="text-ink-muted shrink-0" aria-hidden="true" />
                    ) : (
                      <ChevronDown size={12} className="text-ink-muted shrink-0" aria-hidden="true" />
                    )}
                    <span>Quotes</span>
                  </span>
                  <span className="border-l border-line px-2.5 flex items-center gap-1.5 min-w-0">
                    <span className="flex gap-[2px] w-[18px] shrink-0" aria-hidden="true">
                      {quotesAll.map((quote) => (
                        <span
                          key={quote.index}
                          className={`flex-1 h-[3px] rounded-[2px] ${TONE_BAR[QUOTE_VERIFIED[quote.verified].tone]}`}
                        />
                      ))}
                    </span>
                    <span className="text-[12px] text-ink whitespace-nowrap">
                      {notFoundQuoteCount > 0 ? `${notFoundQuoteCount} not found` : `${quotesAll.length} located`}
                    </span>
                  </span>
                  <span className="border-l border-line px-2.5 flex items-center">
                    <span className="w-10 h-[2px] rounded-[2px] bg-card-border" aria-hidden="true" />
                  </span>
                </button>

                {!quotesClosed
                  ? quotesAll.map((quote) => {
                      const ver = QUOTE_VERIFIED[quote.verified];
                      const doc = docById.get(quote.document_id) ?? null;
                      const letter = doc ? (letterByDocId.get(doc.document_id) ?? "?") : null;
                      const docLabel = doc && letter ? `${letter} · ${docDisplayName(doc.filename)}` : quote.document_id;
                      const isActive = activeQuoteIndex === quote.index;

                      return (
                        <button
                          key={quote.index}
                          type="button"
                          aria-pressed={isActive}
                          onClick={() => onFocusQuote(quote)}
                          className={`w-full text-left grid grid-cols-[minmax(0,1fr)_98px_94px] items-stretch border-b border-line cursor-pointer hover:bg-surface-subtle relative ${
                            isActive ? "bg-hover" : "bg-transparent"
                          }`}
                        >
                          <span
                            aria-hidden="true"
                            className="absolute left-[19px] top-0 bottom-0 w-px bg-card-border"
                          />
                          <span className="py-2 pr-2.5 pl-[38px] text-[12px] leading-[1.42] text-ink wrap-anywhere">
                            “{quote.text}”
                          </span>
                          <span className="flex items-start pt-2 px-2.5 border-l border-line min-w-0">
                            <span
                              title={ver.label}
                              className={`inline-flex items-center h-[20px] px-[7px] rounded-[5px] text-[11.5px] whitespace-nowrap max-w-full truncate ${TONE_BADGE[ver.tone]}`}
                            >
                              {ver.label}
                            </span>
                          </span>
                          <span
                            title={doc ? doc.filename : quote.document_id}
                            className="pt-2.5 px-2.5 border-l border-line min-w-0 text-[11.5px] text-ink-3 truncate"
                          >
                            {docLabel}
                          </span>
                        </button>
                      );
                    })
                  : null}
              </div>
            ) : null}

            {/* Keep unused `checks` count referenced only via groups; guard against empty filtered result */}
            {checks.length > 0 && filter !== null && counts[filter] === 0 ? (
              <div className="px-6 py-6 text-[12px] text-ink-3">
                No checks with status “{CHECK_STATUS[filter].label.toLowerCase()}”.
              </div>
            ) : null}
          </>
        ) : (
          /* Empty / loading / unavailable / unread state */
          <div className="flex flex-col items-start gap-1.5 px-6 py-7">
            {docCount === 0 ? (
              <>
                <span className="text-[14px] font-medium text-ink">Nothing to check yet</span>
                <span className="max-w-[340px] text-[12.5px] text-ink-3 [text-wrap:pretty]">
                  {lead.state === "lookalike"
                    ? "A dated disclosure clears this scheme."
                    : PRACTICE_READ_ONLY
                      ? "This preview shows checks from previously held evidence. This scheme has no held documents."
                      : "The nine checks run on held documents. Pull one entry first."}
                </span>
                {lead.state !== "lookalike" ? (
                  <button
                    type="button"
                    onClick={onGoToEntries}
                    className="h-[30px] px-3 mt-1.5 rounded-[7px] bg-ink text-paper text-[12.5px] font-medium cursor-pointer hover:opacity-90"
                  >
                    Go to Entries
                  </button>
                ) : null}
              </>
            ) : PRACTICE_READ_ONLY ? (
              <>
                <span className="text-[14px] font-medium text-ink">No saved reading</span>
                <span className="max-w-[340px] text-[12.5px] text-ink-3">
                  Open the held exhibits to review the evidence directly.
                </span>
              </>
            ) : readingUi.status === "loading" ? (
              <>
                <span className="text-[14px] font-medium text-ink">
                  Reading {docCount} {docCount === 1 ? "document" : "documents"}…
                </span>
                <span className="max-w-[340px] text-[12.5px] text-ink-3 [text-wrap:pretty]">
                  No PBC units are used for reading.
                </span>
              </>
            ) : readingUi.status === "unavailable" || readingUi.status === "error" ? (
              <>
                <span className="text-[14px] font-medium text-ink">Reading unavailable</span>
                <span className="max-w-[340px] text-[12.5px] text-ink-3 [text-wrap:pretty]">
                  {readingUi.message ?? "Gemini returned 503. Nothing is guessed in its place."}
                </span>
                <button
                  type="button"
                  onClick={() => onRunReading(false)}
                  className="h-[30px] px-3 mt-1.5 rounded-[7px] bg-ink text-paper text-[12.5px] font-medium cursor-pointer hover:opacity-90"
                >
                  Retry reading
                </button>
              </>
            ) : (
              <>
                <span className="text-[14px] font-medium text-ink">Not read yet</span>
                <span className="max-w-[340px] text-[12.5px] text-ink-3 [text-wrap:pretty]">
                  {docCount} {docCount === 1 ? "document is" : "documents are"} ready.
                </span>
                <button
                  type="button"
                  onClick={() => onRunReading(false)}
                  className="h-[30px] px-3 mt-1.5 rounded-[7px] bg-ink text-paper text-[12.5px] font-medium cursor-pointer hover:opacity-90"
                >
                  Run reading
                </button>
              </>
            )}
          </div>
        )}
      </div>

      {/* Bottom draft eligibility / tray note strip */}
      {reading && (!eligibility.eligible || inTray) ? (
        <div className="shrink-0 px-3.5 py-2 border-t border-line text-[11.5px] text-ink-3 truncate">
          {!eligibility.eligible
            ? `Draft locked — ${eligibility.unmet.join(", ")}.`
            : "In the sign-off tray."}
        </div>
      ) : null}
    </section>
  );
}
