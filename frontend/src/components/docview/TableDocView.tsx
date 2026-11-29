/**
 * CSV document view (`kind: "table"`): renders change-history logs as an interactive
 * chronological timeline (with inline diffs, cross-row value ties, actor filtering, and
 * interleaved ledger postings) or as a structured grid/record view for all other CSV exhibits.
 */
import { Link2, ListTree, Table2 } from "lucide-react";
import { useMemo, useState } from "react";
import type { LeadDetail, LeadEntry, TableDocView as TableDocViewType } from "../../types/contract";
import {
  formatTime24,
  isChangeHistoryTable,
  parsePersonLabel,
  parseTimestamp,
  splitInlineDiff,
  type InlineDiffParts,
} from "../../utils/docHelpers";
import { formatUsd } from "../../utils/format";
import { rowQuoteMatches, type IndexedQuote } from "../../utils/highlight";
import { HighlightedText } from "./HighlightedText";

export interface TableDocViewProps {
  view: TableDocViewType;
  documentId: string;
  lead: LeadDetail;
  quotes: IndexedQuote[];
  activeQuoteIndex: number | null;
  wide: boolean;
  onJumpToEntry?: (entryNumber: string) => void;
}

interface ChangeEventItem {
  kind: "change";
  timestamp: Date | null;
  rawTime: string;
  rowIndex: number;
  who: { name: string; id: string };
  isNamedActor: boolean;
  field: string;
  record: string;
  oldEmpty: boolean;
  newValue: string;
  diff: InlineDiffParts;
  quoteIndices: number[];
  tieText: string | null;
}

interface LedgerEventItem {
  kind: "ledger";
  timestamp: Date | null;
  entry: LeadEntry;
}

type TimelineEvent = ChangeEventItem | LedgerEventItem;

/** Reads a cell safely by column index, returning an empty string when out of bounds. */
function cellAt(row: string[], index: number): string {
  return index >= 0 && index < row.length ? (row[index] ?? "") : "";
}

/** Renders a CSV exhibit as a change-history timeline, stacked records, or a weighted grid table. */
export function TableDocView({
  view,
  documentId,
  lead,
  quotes,
  activeQuoteIndex,
  wide,
  onJumpToEntry,
}: TableDocViewProps) {
  const [viewModeByDoc, setViewModeByDoc] = useState<Record<string, "timeline" | "table">>({});
  const [actorFilter, setActorFilter] = useState<"all" | "actor">("all");
  const [showLedger, setShowLedger] = useState(true);

  const isChangeHistory = useMemo(() => isChangeHistoryTable(view), [view]);
  const viewMode: "timeline" | "table" = viewModeByDoc[documentId] ?? "timeline";

  const metaRows = useMemo(
    () => view.meta.filter(([key]) => key !== "Document" && key !== "Entry number"),
    [view.meta]
  );

  const rowMatches = useMemo(() => view.rows.map((cells) => rowQuoteMatches(cells, quotes)), [view.rows, quotes]);

  const colTemplate = useMemo(() => {
    const weights = view.columns.map((col, colIndex) => {
      let maxLen = col.length;
      for (const row of view.rows) {
        const len = (row[colIndex] ?? "").length;
        if (len > maxLen) maxLen = len;
      }
      return Math.max(6, Math.min(26, maxLen));
    });
    return `34px ${weights.map((weight) => `minmax(0,${weight}fr)`).join(" ")}`;
  }, [view.columns, view.rows]);

  const timelineData = useMemo(() => {
    if (!isChangeHistory) return null;

    const changedByIdx = view.columns.indexOf("Changed by");
    const fieldIdx = view.columns.indexOf("Field");
    const recordIdx = view.columns.indexOf("Record");
    const oldValIdx = view.columns.indexOf("Old value");
    const newValIdx = view.columns.indexOf("New value");
    const namedActor = lead.named_actor;

    const allChangeEvents: ChangeEventItem[] = view.rows.map((row, rowIndex) => {
      const who = parsePersonLabel(cellAt(row, changedByIdx));
      const oldValue = cellAt(row, oldValIdx);
      const newValue = cellAt(row, newValIdx);
      const oldEmpty = !oldValue || oldValue === "(none)";
      const diff = splitInlineDiff(oldEmpty ? "" : oldValue, newValue);
      const isNamedActor = Boolean(
        namedActor && (who.id ? who.id === namedActor.employee_id : who.name === namedActor.name)
      );

      let tieText: string | null = null;
      if (newValue.length > 4) {
        for (let prevIdx = rowIndex - 1; prevIdx >= 0; prevIdx -= 1) {
          const prevRow = view.rows[prevIdx];
          if (cellAt(prevRow, newValIdx) === newValue) {
            const earlierWho = parsePersonLabel(cellAt(prevRow, changedByIdx));
            const earlierTime = parseTimestamp(prevRow[0]);
            const earlierField = (cellAt(prevRow, fieldIdx) || "value").toLowerCase();
            const when = earlierTime
              ? ` on ${earlierTime.toLocaleDateString("en-GB", { day: "numeric", month: "short" })} ${formatTime24(earlierTime)}`
              : "";
            tieText = `Same value as the ${earlierField} set by ${earlierWho.name}${when}`;
            break;
          }
        }
      }

      return {
        kind: "change",
        timestamp: parseTimestamp(row[0]),
        rawTime: row[0] ?? "",
        rowIndex,
        who,
        isNamedActor,
        field: cellAt(row, fieldIdx),
        record: cellAt(row, recordIdx),
        oldEmpty,
        newValue,
        diff,
        quoteIndices: rowMatches[rowIndex] ?? [],
        tieText,
      };
    });

    const allCount = allChangeEvents.length;
    const actorCount = namedActor ? allChangeEvents.filter((ev) => ev.isNamedActor).length : 0;

    let combined: TimelineEvent[] =
      actorFilter === "actor" && namedActor ? allChangeEvents.filter((ev) => ev.isNamedActor) : [...allChangeEvents];

    if (showLedger) {
      for (const entry of lead.entries) {
        const ts = parseTimestamp(entry.posting_date);
        if (ts) {
          combined.push({ kind: "ledger", timestamp: ts, entry });
        }
      }
    }

    combined.sort((a, b) => {
      const timeDiff = (a.timestamp?.getTime() ?? 0) - (b.timestamp?.getTime() ?? 0);
      if (timeDiff !== 0) return timeDiff;
      return (a.kind === "ledger" ? 1 : 0) - (b.kind === "ledger" ? 1 : 0);
    });

    let lastDay: string | null = null;
    const decorated = combined.map((event, index) => {
      const dayKey = event.timestamp ? event.timestamp.toDateString() : "";
      const firstOfDay = Boolean(dayKey && dayKey !== lastDay);
      if (dayKey) lastDay = dayKey;
      const dayLabel =
        firstOfDay && event.timestamp
          ? event.timestamp.toLocaleDateString("en-GB", { day: "numeric", month: "short" })
          : "";
      return {
        event,
        index,
        firstOfDay,
        dayLabel,
        hasSep: firstOfDay && index > 0,
      };
    });

    const lastName = namedActor ? namedActor.name.trim().split(/\s+/).slice(-1)[0] ?? namedActor.name : "";

    return {
      allCount,
      actorCount,
      lastName,
      events: decorated,
    };
  }, [isChangeHistory, view.columns, view.rows, lead.named_actor, lead.entries, rowMatches, actorFilter, showLedger]);

  const setViewMode = (mode: "timeline" | "table") => {
    setViewModeByDoc((prev) => ({ ...prev, [documentId]: mode }));
  };

  const showTimeline = isChangeHistory && viewMode === "timeline";
  const showChangeHistoryTableToggle = isChangeHistory && viewMode === "table";
  const showAsTable = !showTimeline && (wide || isChangeHistory);
  const showAsRecords = !showTimeline && !showAsTable;

  return (
    <div>
      {metaRows.length > 0 ? (
        <div className="mb-4 flex flex-col gap-[2px] text-[11.5px] text-ink">
          {metaRows.map(([key, value], index) => (
            <div key={`${key}-${index}`} className="wrap-anywhere">
              <span className="text-ink-muted">{key}</span>
              {"  "}
              {value}
            </div>
          ))}
        </div>
      ) : null}

      {showTimeline && timelineData ? (
        <div>
          <div role="toolbar" aria-label="Change history filters" className="mb-3 flex flex-wrap items-center gap-2.5">
            <div className="flex h-[26px] overflow-hidden rounded-[6px] border border-line-strong text-[11.5px]">
              <button
                type="button"
                onClick={() => setActorFilter("all")}
                aria-pressed={actorFilter === "all"}
                className={`flex cursor-pointer items-center gap-1 border-none px-2 whitespace-nowrap transition-colors ${
                  actorFilter === "all" ? "bg-selected text-ink" : "bg-paper text-ink-3 hover:text-ink"
                }`}
              >
                All changes
                <span className="font-mono text-[10.5px] text-ink-muted tabular-nums">{timelineData.allCount}</span>
              </button>
              {lead.named_actor ? (
                <button
                  type="button"
                  onClick={() => setActorFilter("actor")}
                  aria-pressed={actorFilter === "actor"}
                  className={`flex cursor-pointer items-center gap-1 border-l border-line-strong px-2 whitespace-nowrap transition-colors ${
                    actorFilter === "actor" ? "bg-selected text-ink" : "bg-paper text-ink-3 hover:text-ink"
                  }`}
                >
                  By {timelineData.lastName}
                  <span className="font-mono text-[10.5px] text-ink-muted tabular-nums">{timelineData.actorCount}</span>
                </button>
              ) : null}
            </div>

            <label className="flex cursor-pointer items-center gap-1 text-[11.5px] whitespace-nowrap text-ink-2">
              <input
                type="checkbox"
                checked={showLedger}
                onChange={() => setShowLedger((prev) => !prev)}
                className="m-0 h-[12px] w-[12px] accent-ink"
              />
              Ledger postings
            </label>

            <div className="ml-auto flex h-[26px] overflow-hidden rounded-[6px] border border-line-strong">
              <button
                type="button"
                onClick={() => setViewMode("timeline")}
                aria-label="Timeline view"
                title="Timeline view"
                aria-pressed={true}
                className="grid w-[26px] cursor-pointer place-items-center border-none bg-selected text-ink"
              >
                <ListTree size={12.5} aria-hidden="true" />
              </button>
              <button
                type="button"
                onClick={() => setViewMode("table")}
                aria-label="Table view"
                title="Table view"
                aria-pressed={false}
                className="grid w-[26px] cursor-pointer place-items-center border-l border-line-strong bg-paper text-ink-4 hover:text-ink"
              >
                <Table2 size={12.5} aria-hidden="true" />
              </button>
            </div>
          </div>

          {view.truncated ? (
            <p className="m-0 mb-3 bg-warn-bg px-2.5 py-1.5 text-[11.5px] text-warn text-pretty">
              Showing the first {view.rows.length} rows only. Quotes beyond that point are not visible here.
            </p>
          ) : null}

          {view.rows.length === 0 ? (
            <p className="m-0 mb-3 max-w-[400px] text-[12px] text-ink-2 text-pretty">
              No change was logged for this entry. That shows nothing was recorded after posting; it does not prove
              nothing was edited.
            </p>
          ) : null}

          <div>
            {timelineData.events.map(({ event, index, firstOfDay, dayLabel, hasSep }) => {
              const isFirst = index === 0;
              const isLast = index === timelineData.events.length - 1;
              const dotTop = hasSep ? "17px" : "12px";

              if (event.kind === "change") {
                const isActiveQuote = activeQuoteIndex !== null && event.quoteIndices.includes(activeQuoteIndex);
                const hasQuotes = event.quoteIndices.length > 0;
                const timeLabel = event.timestamp ? formatTime24(event.timestamp) : event.rawTime;

                return (
                  <div
                    key={`change-${event.rowIndex}`}
                    data-quote-index={hasQuotes ? event.quoteIndices.join(" ") : undefined}
                    className={`-ml-[4px] grid grid-cols-[40px_18px_minmax(0,1fr)] ${
                      isActiveQuote ? "bg-rose-row shadow-[inset_0_0_0_1px_var(--color-rose-ink)]" : ""
                    }`}
                  >
                    <span
                      className={`flex flex-col items-end gap-[1px] pr-1.5 leading-[1.35] ${
                        hasSep ? "border-t border-line-soft pt-[12px]" : "pt-[8px]"
                      }`}
                    >
                      {firstOfDay ? (
                        <span className="text-[11px] font-semibold whitespace-nowrap text-ink">{dayLabel}</span>
                      ) : null}
                      <span className="font-mono text-[10.5px] text-ink-4 tabular-nums">{timeLabel}</span>
                    </span>

                    <span className="relative" aria-hidden="true">
                      <span
                        className="absolute left-[8.5px] w-px bg-line-strong"
                        style={{
                          top: isFirst ? "15px" : "0",
                          bottom: isLast ? "calc(100% - 15px)" : "0",
                        }}
                      />
                      <span
                        className={
                          event.isNamedActor
                            ? "absolute left-[4.5px] box-border h-[9px] w-[9px] rounded-full bg-rose-ink"
                            : "absolute left-[5.5px] box-border h-[7px] w-[7px] rounded-full border-[1.5px] border-ink-muted bg-paper"
                        }
                        style={{ top: dotTop }}
                      />
                    </span>

                    <span
                      className={`min-w-0 pr-3 pb-3 pl-[5px] ${
                        hasSep ? "border-t border-line-soft pt-[11px]" : "pt-[7px]"
                      }`}
                    >
                      <span className="flex flex-wrap items-baseline gap-1.5">
                        <span className="text-[12.5px] font-semibold text-ink">{event.who.name}</span>
                        {event.who.id ? (
                          <span className="font-mono text-[11px] text-ink-4">#{event.who.id}</span>
                        ) : null}
                        {event.isNamedActor ? (
                          <span className="rounded-[4px] bg-rose-row px-1.5 py-[1px] text-[11px] whitespace-nowrap text-rose-ink">
                            Proven actor
                          </span>
                        ) : null}
                      </span>

                      <span className="mt-[1px] block text-[11.5px] text-ink-3">
                        {event.oldEmpty ? "Set" : "Changed"}{" "}
                        <span className="font-medium text-ink">{event.field}</span>
                        {event.record ? ` · ${event.record}` : ""}
                      </span>

                      <span className="mt-1.5 grid grid-cols-[42px_minmax(0,1fr)] gap-y-0.5 rounded-[5px] bg-hover px-2 py-1.5 text-[11px] leading-[1.45]">
                        <span className="text-[11px] text-ink-muted">Before</span>
                        <span className="font-mono wrap-anywhere">
                          {event.oldEmpty ? (
                            <span className="font-sans italic text-ink-muted">empty</span>
                          ) : (
                            <>
                              <span className="text-ink-3">{event.diff.prefix}</span>
                              <span className="bg-bad-bg text-bad-strong line-through decoration-bad">
                                {event.diff.removed}
                              </span>
                              <span className="text-ink-3">{event.diff.suffix}</span>
                            </>
                          )}
                        </span>
                        <span className="text-[11px] text-ink-muted">After</span>
                        <span className="font-mono wrap-anywhere text-ink">
                          <span>{event.diff.prefix}</span>
                          <span className="bg-ok-bg text-ok">{event.diff.added}</span>
                          <span>{event.diff.suffix}</span>
                        </span>
                      </span>

                      {event.tieText ? (
                        <span className="mt-1.5 flex items-start gap-[5px] text-[11.5px] leading-[1.4] text-rose-ink">
                          <Link2 size={11.5} className="mt-[2px] shrink-0" aria-hidden="true" />
                          <span className="text-pretty">{event.tieText}</span>
                        </span>
                      ) : null}
                    </span>
                  </div>
                );
              }

              const clickable = typeof onJumpToEntry === "function";
              return (
                <div
                  key={`ledger-${event.entry.entry_number}`}
                  role={clickable ? "button" : undefined}
                  tabIndex={clickable ? 0 : undefined}
                  onClick={clickable ? () => onJumpToEntry(event.entry.entry_number) : undefined}
                  onKeyDown={
                    clickable
                      ? (e) => {
                          if (e.key === "Enter" || e.key === " ") {
                            e.preventDefault();
                            onJumpToEntry(event.entry.entry_number);
                          }
                        }
                      : undefined
                  }
                  className={`-ml-[4px] grid grid-cols-[40px_18px_minmax(0,1fr)] ${
                    clickable ? "cursor-pointer hover:bg-hover/60" : ""
                  }`}
                >
                  <span
                    className={`flex flex-col items-end gap-[1px] pr-1.5 leading-[1.35] ${
                      hasSep ? "border-t border-line-soft pt-[12px]" : "pt-[8px]"
                    }`}
                  >
                    {firstOfDay ? (
                      <span className="text-[11px] font-semibold whitespace-nowrap text-ink">{dayLabel}</span>
                    ) : null}
                  </span>

                  <span className="relative" aria-hidden="true">
                    <span
                      className="absolute left-[8.5px] w-px bg-line-strong"
                      style={{
                        top: isFirst ? "15px" : "0",
                        bottom: isLast ? "calc(100% - 15px)" : "0",
                      }}
                    />
                    <span
                      className="absolute left-[5.5px] box-border h-[7px] w-[7px] rounded-[1px] bg-ink-faint"
                      style={{ top: dotTop }}
                    />
                  </span>

                  <span
                    className={`min-w-0 pr-3 pb-3 pl-[5px] ${
                      hasSep ? "border-t border-line-soft pt-[11px]" : "pt-[7px]"
                    }`}
                  >
                    <span className="flex flex-wrap items-baseline gap-x-1.5 gap-y-0.5">
                      <span className="shrink-0 text-[12.5px] font-semibold text-ink">Ledger posting</span>
                      <span className="shrink-0 font-mono text-[11px] whitespace-nowrap text-ink-4">
                        {event.entry.entry_number}
                      </span>
                      <span className="ml-auto shrink-0 font-mono text-[11.5px] whitespace-nowrap text-ink tabular-nums">
                        {formatUsd(event.entry.amount)}
                      </span>
                    </span>
                    <span className="mt-[1px] block text-[11.5px] text-ink-3 wrap-anywhere">{event.entry.memo}</span>
                  </span>
                </div>
              );
            })}
          </div>
        </div>
      ) : null}

      {showChangeHistoryTableToggle ? (
        <div className="mb-3 flex">
          <div className="ml-auto flex h-[26px] overflow-hidden rounded-[6px] border border-line-strong">
            <button
              type="button"
              onClick={() => setViewMode("timeline")}
              aria-label="Timeline view"
              title="Timeline view"
              aria-pressed={false}
              className="grid w-[26px] cursor-pointer place-items-center border-none bg-paper text-ink-4 hover:text-ink"
            >
              <ListTree size={12.5} aria-hidden="true" />
            </button>
            <button
              type="button"
              onClick={() => setViewMode("table")}
              aria-label="Table view"
              title="Table view"
              aria-pressed={true}
              className="grid w-[26px] cursor-pointer place-items-center border-l border-line-strong bg-selected text-ink"
            >
              <Table2 size={12.5} aria-hidden="true" />
            </button>
          </div>
        </div>
      ) : null}

      {!showTimeline && view.truncated ? (
        <p className="m-0 mb-3 bg-warn-bg px-2.5 py-1.5 text-[11.5px] text-warn text-pretty">
          Showing the first {view.rows.length} rows only. Quotes beyond that point are not visible here.
        </p>
      ) : null}

      {showAsRecords ? (
        <div>
          {view.rows.map((cells, rowIndex) => {
            const matchedQuotes = rowMatches[rowIndex] ?? [];
            const hasMatch = matchedQuotes.length > 0;
            const isActive = activeQuoteIndex !== null && matchedQuotes.includes(activeQuoteIndex);
            const headText = cells.slice(0, 2).filter(Boolean).join(" · ");
            const pairs = cells.slice(2).map((cell, ci) => ({
              key: view.columns[ci + 2] ?? `Column ${ci + 3}`,
              value: cell || "—",
            }));

            return (
              <div
                key={rowIndex}
                data-quote-index={hasMatch ? matchedQuotes.join(" ") : undefined}
                className={`grid grid-cols-[minmax(0,1fr)] border-t border-line-faint px-2.5 py-2.5 ${
                  hasMatch ? "bg-rose-row" : ""
                } ${
                  isActive
                    ? "shadow-[inset_3px_0_0_var(--color-rose-ink),inset_0_0_0_1px_var(--color-rose-ink)]"
                    : hasMatch
                      ? "shadow-[inset_3px_0_0_var(--color-rose-ink)]"
                      : ""
                }`}
              >
                <span className="min-w-0">
                  <span className="block text-[12px] font-medium leading-[1.45] text-ink wrap-anywhere">
                    <HighlightedText text={headText} quotes={quotes} activeQuoteIndex={activeQuoteIndex} inline />
                  </span>
                  {pairs.length > 0 ? (
                    <span className="mt-[2px] flex flex-wrap gap-x-3.5 gap-y-[2px] text-[11.5px] leading-[1.45]">
                      {pairs.map((pair, pairIndex) => (
                        <span key={pairIndex} className="wrap-anywhere text-ink">
                          <span className="text-ink-muted">{pair.key}</span>{" "}
                          <HighlightedText
                            text={pair.value}
                            quotes={quotes}
                            activeQuoteIndex={activeQuoteIndex}
                            inline
                          />
                        </span>
                      ))}
                    </span>
                  ) : null}
                </span>
              </div>
            );
          })}
        </div>
      ) : null}

      {showAsTable ? (
        <div>
          <div
            className="grid gap-x-2.5 border-t border-ink border-b border-card-border py-1.5 text-[11px] text-ink-3"
            style={{ gridTemplateColumns: colTemplate }}
          >
            <span />
            {view.columns.map((column, colIndex) => (
              <span key={`${column}-${colIndex}`} className="wrap-anywhere">
                {column}
              </span>
            ))}
          </div>
          {view.rows.map((cells, rowIndex) => {
            const matchedQuotes = rowMatches[rowIndex] ?? [];
            const hasMatch = matchedQuotes.length > 0;
            const isActive = activeQuoteIndex !== null && matchedQuotes.includes(activeQuoteIndex);

            return (
              <div
                key={rowIndex}
                data-quote-index={hasMatch ? matchedQuotes.join(" ") : undefined}
                className={`grid gap-x-2.5 border-b border-line-faint py-1.5 text-[11.5px] leading-[1.45] ${
                  hasMatch ? "bg-rose-row" : ""
                } ${
                  isActive
                    ? "shadow-[inset_3px_0_0_var(--color-rose-ink),inset_0_0_0_1px_var(--color-rose-ink)]"
                    : hasMatch
                      ? "shadow-[inset_3px_0_0_var(--color-rose-ink)]"
                      : ""
                }`}
                style={{ gridTemplateColumns: colTemplate }}
              >
                <span
                  className={`text-center font-mono text-[11px] tabular-nums ${
                    hasMatch ? "text-rose-ink" : "text-ink-faint"
                  }`}
                >
                  {rowIndex + 1}
                </span>
                {cells.map((cell, cellIndex) => (
                  <span key={cellIndex} className="text-ink wrap-anywhere">
                    <HighlightedText text={cell} quotes={quotes} activeQuoteIndex={activeQuoteIndex} inline />
                  </span>
                ))}
              </div>
            );
          })}
        </div>
      ) : null}

      {!showTimeline && view.rows.length === 0 ? (
        <p className="m-0 text-[12px] text-ink-3">The file has a header and no rows.</p>
      ) : null}
    </div>
  );
}
