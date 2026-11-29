/**
 * Entries tab (v8 handover §5): seven-column grid (min-width 972px, scrolls horizontally) with sticky header, diagnostic-first ordering,
 * inline ClickHouse journal drill-down, and metered single-entry PBC pulls.
 * Preparer and approver remain muted ledger metadata, never styled as findings.
 */
import { ChevronDown, ChevronRight } from "lucide-react";
import { useEffect, useMemo, useState } from "react";
import { HOSTED_WORKBENCH } from "../config";
import type { DatasetKey, LeadDetail } from "../types/contract";
import { formatUsd, plural } from "../utils/format";
import { PULL_STATE, TONE_BADGE } from "../utils/semantics";
import { EntryDrilldown } from "./EntryDrilldown";

export interface EntriesTableProps {
  dataset: DatasetKey;
  lead: LeadDetail;
  pendingPull: string | null;
  pbcLocked: boolean;
  initialOpenEntry?: string | null;
  /** Engine label for the drill-down, from `/api/health`. */
  engineLabel: string;
  onPull: (entryNumber: string) => void;
}

const GRID_COLS = "grid-cols-[176px_100px_minmax(190px,2fr)_116px_minmax(130px,1.3fr)_112px_148px]";

/** Renders the scheme's Entry table with inline drill-down and single-entry pull actions. */
export function EntriesTable({ dataset, lead, pendingPull, pbcLocked, initialOpenEntry, engineLabel, onPull }: EntriesTableProps) {
  const [openKeys, setOpenKeys] = useState<ReadonlySet<string>>(() =>
    initialOpenEntry ? new Set([`${dataset}:${initialOpenEntry}`]) : new Set()
  );

  useEffect(() => {
    if (!initialOpenEntry) return;
    const key = `${dataset}:${initialOpenEntry}`;
    setOpenKeys((prev) => {
      if (prev.has(key)) return prev;
      const next = new Set(prev);
      next.add(key);
      return next;
    });
  }, [dataset, initialOpenEntry]);

  const ordered = useMemo(
    () => [...lead.entries.filter((item) => item.diagnostic), ...lead.entries.filter((item) => !item.diagnostic)],
    [lead.entries]
  );

  const heldCount = useMemo(() => lead.entries.filter((item) => item.pull === "held").length, [lead.entries]);
  const signalText = useMemo(
    () => lead.signals.map((signal) => signal.summary).filter(Boolean).join(" "),
    [lead.signals]
  );

  const toggle = (entryNumber: string) => {
    const key = `${dataset}:${entryNumber}`;
    setOpenKeys((prev) => {
      const next = new Set(prev);
      if (next.has(key)) next.delete(key);
      else next.add(key);
      return next;
    });
  };

  const busy = pendingPull !== null;
  const entriesNote = HOSTED_WORKBENCH ? "Held evidence only" : pendingPull ? `Pulling ${pendingPull}…` : pbcLocked ? "PBC locked on Final" : "";
  const summaryPrefix = `${plural(lead.entries.length, "entry", "entries")} · ${heldCount} held`;

  return (
    <div className="flex min-h-0 flex-1 flex-col bg-paper">
      <div className="flex min-h-[42px] shrink-0 flex-wrap items-center gap-x-3 gap-y-1 px-4 py-2.5 text-[12px] text-ink-3">
        <span className="min-w-0 flex-1 wrap-anywhere">
          {summaryPrefix}
          {signalText ? ` · ${signalText}` : ""}
        </span>
        {entriesNote ? (
          <span
            role={pendingPull ? "status" : undefined}
            className={`ml-auto shrink-0 whitespace-nowrap ${pbcLocked && !pendingPull ? "text-warn" : "text-ink-3"}`}
          >
            {entriesNote}
          </span>
        ) : null}
      </div>

      {ordered.length === 0 ? (
        <div className="border-t border-line px-4 py-5 text-[12px] text-ink-3">
          The server listed no Entry numbers for this scheme.
        </div>
      ) : (
        <div className="min-h-0 flex-1 overflow-auto">
          <div className="min-w-[972px]">
          <div
            className={`sticky top-0 z-[2] grid ${GRID_COLS} h-[32px] items-center border-y border-line bg-paper text-[12px] text-ink-3`}
          >
            <span className="pl-4">Entry</span>
            <span className="flex h-full items-center border-l border-line px-2.5">Date</span>
            <span className="flex h-full items-center border-l border-line px-2.5">Memo</span>
            <span className="flex h-full items-center justify-end border-l border-line px-2.5">Amount</span>
            <span className="flex h-full items-center border-l border-line px-2.5">Ledger names</span>
            <span className="flex h-full items-center border-l border-line px-2.5">Documents</span>
            <span className="h-full border-l border-line" />
          </div>

          {ordered.map((entry) => {
            const key = `${dataset}:${entry.entry_number}`;
            const isOpen = openKeys.has(key);
            const pulling = pendingPull === entry.entry_number;
            const held = entry.pull === "held";
            const isNone = entry.pull === "no_evidence";
            const isPull = !HOSTED_WORKBENCH && !held && !isNone && !pbcLocked;
            const isLocked = !HOSTED_WORKBENCH && !held && !isNone && pbcLocked;
            const pullMeta = PULL_STATE[entry.pull];
            const people = [entry.preparer, entry.approver].filter(Boolean).join(", ");
            const pullLabel = pulling
              ? "Pulling…"
              : entry.pull === "unavailable"
                ? "Retry · 1 unit"
                : "Pull · 1 unit";
            const replayLabel = pulling ? "Replaying…" : "Replay · free";
            const drillId = `entry-lines-${entry.entry_number.replace(/[^A-Za-z0-9_-]/g, "_")}`;

            return (
              <div key={entry.entry_number} className="border-b border-line">
                <div
                  className={`grid ${GRID_COLS} items-stretch ${entry.diagnostic ? "bg-diagnostic" : "bg-transparent"}`}
                >
                  <span className="flex flex-col items-start gap-[2px] py-2.5 pr-2 pl-3">
                    <button
                      type="button"
                      aria-expanded={isOpen}
                      aria-controls={isOpen ? drillId : undefined}
                      onClick={() => toggle(entry.entry_number)}
                      className="flex cursor-pointer items-center gap-1 border-0 bg-transparent p-0 font-mono text-[11.5px] whitespace-nowrap text-ink tabular-nums"
                    >
                      {isOpen ? (
                        <ChevronDown size={12} className="shrink-0 text-ink-muted" aria-hidden="true" />
                      ) : (
                        <ChevronRight size={12} className="shrink-0 text-ink-muted" aria-hidden="true" />
                      )}
                      {entry.entry_number}
                    </button>
                    {entry.diagnostic ? (
                      <span className="ml-4 text-[11px] text-warn">Diagnostic entry</span>
                    ) : null}
                  </span>

                  <span className="border-l border-line p-2.5 text-[12px] text-ink-body tabular-nums">
                    {entry.posting_date}
                  </span>

                  <span className="min-w-0 border-l border-line p-2.5">
                    <span className="block text-[12px] leading-[1.4] text-ink wrap-anywhere">{entry.memo}</span>
                    <span className="mt-0.5 block text-[11px] text-ink-4 wrap-anywhere">
                      {entry.source}
                      {entry.document_number ? ` · ${entry.document_number}` : ""}
                    </span>
                  </span>

                  <span className="border-l border-line p-2.5 text-right font-mono text-[12px] text-ink tabular-nums">
                    {formatUsd(entry.amount)}
                  </span>

                  <span className="min-w-0 border-l border-line p-2.5 text-[11.5px] leading-[1.45] text-ink-4 wrap-anywhere">
                    {people || "—"}
                  </span>

                  <span className="border-l border-line p-2.5">
                    <span
                      className={`inline-flex h-[20px] items-center rounded-[5px] px-[7px] text-[11.5px] whitespace-nowrap ${
                        held ? "bg-ok-bg text-ok" : TONE_BADGE[pullMeta.tone]
                      }`}
                    >
                      {held ? `${entry.document_ids.length} held` : pullMeta.label}
                    </span>
                  </span>

                  <span className="border-l border-line py-[7px] pr-3 pl-2.5">
                    {isPull ? (
                      <button
                        type="button"
                        disabled={busy}
                        onClick={() => onPull(entry.entry_number)}
                        className={`h-[28px] w-full cursor-pointer rounded-[7px] border-0 text-[12px] font-medium whitespace-nowrap transition-colors disabled:cursor-not-allowed ${
                          entry.diagnostic
                            ? "bg-ink text-on-ink hover:bg-ink-hover"
                            : "bg-btn-secondary text-ink hover:bg-btn-secondary-hover"
                        } ${busy && !pulling ? "opacity-35" : ""}`}
                      >
                        {pullLabel}
                      </button>
                    ) : null}

                    {held && !HOSTED_WORKBENCH ? (
                      <button
                        type="button"
                        disabled={busy}
                        onClick={() => onPull(entry.entry_number)}
                        className={`h-[28px] w-full cursor-pointer rounded-[7px] border-0 bg-btn-secondary text-[12px] text-ink whitespace-nowrap transition-colors hover:bg-btn-secondary-hover disabled:cursor-not-allowed ${
                          busy && !pulling ? "opacity-35" : ""
                        }`}
                      >
                        {replayLabel}
                      </button>
                    ) : null}

                    {isLocked ? (
                      <span className="block pt-[5px] text-[11.5px] text-warn">PBC locked</span>
                    ) : null}

                    {isNone ? (
                      <span className="block pt-[5px] text-[11.5px] text-ink-muted">Nothing to pull</span>
                    ) : null}
                  </span>
                </div>

                {isOpen ? (
                  <div id={drillId}>
                    <EntryDrilldown dataset={dataset} entryNumber={entry.entry_number} engineLabel={engineLabel} />
                  </div>
                ) : null}
              </div>
            );
          })}
          </div>
        </div>
      )}
    </div>
  );
}
