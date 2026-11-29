/**
 * Inline single-entry drill-down: all journal lines of one Entry number from the ledger engine
 * that `/api/health` reports (ClickHouse when reachable, otherwise the local DuckDB ledger)
 * (`GET /api/datasets/{ds}/entries/{entry_number}`, parameterized server-side).
 * Values shared by every line render in a compact metadata strip; varying columns form a
 * clean border-bottom table indented along a vertical tree guide line.
 */
import { Loader2 } from "lucide-react";
import { useCallback } from "react";
import { getEntry } from "../api/client";
import { useKeyedFetch } from "../state/useKeyedFetch";
import type { DatasetKey, EntryLookupResponse } from "../types/contract";
import { cellText, formatUsd } from "../utils/format";

export interface EntryDrilldownProps {
  dataset: DatasetKey;
  entryNumber: string;
  /** Engine named in the UI, from `/api/health` `engine.location` ("ClickHouse" or "local ledger"). */
  engineLabel: string;
}

const entryCache = new Map<string, EntryLookupResponse>();
const NUMERIC = /^-?[\d,]+(\.\d+)?$/;
const AMOUNT_COLUMN = /\b(debit|credit|amount|dr|cr)\b/i;
const LINE_NUM_COLUMN = /^(line|row|seq|#)$/i;
const ID_COLUMN = /\bid\b/i;

function splitColumns(data: EntryLookupResponse): { shared: Array<[string, string]>; varying: string[] } {
  const shared: Array<[string, string]> = [];
  const varying: string[] = [];
  for (const column of data.columns) {
    const values = data.rows.map((row) => cellText(row[column]));
    const first = values[0] ?? "";
    if (data.rows.length <= 1 || values.every((value) => value === first)) shared.push([column, first]);
    else varying.push(column);
  }
  return { shared, varying };
}

function isZeroAmount(value: string): boolean {
  const trimmed = value.trim();
  return trimmed === "0" || trimmed === "0.00" || trimmed === "0.0";
}

function formatCellValue(column: string, raw: string): string {
  if (AMOUNT_COLUMN.test(column)) {
    if (isZeroAmount(raw)) return "";
    const parsed = Number(raw.replace(/,/g, ""));
    if (Number.isFinite(parsed)) return formatUsd(parsed);
  }
  return raw;
}

/** Renders the journal lines of one Entry with explicit loading, empty and error states. */
export function EntryDrilldown({ dataset, entryNumber, engineLabel }: EntryDrilldownProps) {
  const load = useCallback(() => getEntry(dataset, entryNumber), [dataset, entryNumber]);
  const { state, retry } = useKeyedFetch(entryCache, `${dataset}:${entryNumber}`, load);

  const guide = <span aria-hidden="true" className="absolute top-0 bottom-3 left-[18px] w-px bg-card-border" />;

  if (state.status === "error") {
    return (
      <div className="relative pt-1 pr-4 pb-3 pl-[36px]">
        {guide}
        <div role="alert" className="flex flex-wrap items-center gap-2.5 py-1.5 text-[11.5px] text-bad-strong">
          <span>
            Ledger lines for <span className="font-mono">{entryNumber}</span> unavailable
            {state.error ? ` — ${state.error}` : "."}
          </span>
          <button
            type="button"
            onClick={retry}
            className="h-6 cursor-pointer rounded-[6px] border-0 bg-btn-secondary px-2 text-[11.5px] font-medium text-ink hover:bg-btn-secondary-hover"
          >
            Retry lookup
          </button>
        </div>
      </div>
    );
  }

  if (state.data === null) {
    return (
      <div className="relative pt-1 pr-4 pb-3 pl-[36px]">
        {guide}
        <p className="flex items-center gap-1.5 py-1.5 text-[11.5px] text-ink-3" role="status">
          <Loader2 size={12} className="spin shrink-0 text-ink-muted" aria-hidden="true" />
          Reading <span className="font-mono">{entryNumber}</span> from {engineLabel}…
        </p>
      </div>
    );
  }

  const data = state.data;
  if (data.rows.length === 0) {
    return (
      <div className="relative pt-1 pr-4 pb-3 pl-[36px]">
        {guide}
        <p className="py-1.5 text-[11.5px] text-ink-3">
          {engineLabel} returned 0 lines for <span className="font-mono">{entryNumber}</span>.
        </p>
      </div>
    );
  }

  const { shared, varying } = splitColumns(data);
  const nonEmptyShared = shared.filter(([, value]) => value.length > 0);

  return (
    <div className="relative pt-1 pr-4 pb-3 pl-[36px]">
      {guide}
      <div className="flex flex-wrap items-baseline gap-x-3 gap-y-0.5 pb-1.5 text-[11px] text-ink-3">
        <span className="font-medium text-ink-body">
          {data.rows.length} {data.rows.length === 1 ? "line" : "lines"} · {engineLabel}
        </span>
        {nonEmptyShared.map(([column, value]) => (
          <span key={column} className="min-w-0 wrap-anywhere">
            <span className="text-ink-muted">{column}:</span>{" "}
            <span className="font-mono text-ink-body tabular-nums">{value}</span>
          </span>
        ))}
      </div>

      {varying.length > 0 ? (
        <table className="w-full table-auto border-collapse text-[12px]">
          <thead>
            <tr className="border-b border-line text-left text-[11px] text-ink-muted">
              {varying.map((column) => {
                const isAmount = AMOUNT_COLUMN.test(column);
                return (
                  <th
                    key={column}
                    scope="col"
                    className={`py-1 pr-2.5 font-normal first:pl-0 last:pr-0 ${isAmount ? "text-right" : ""}`}
                  >
                    {column}
                  </th>
                );
              })}
            </tr>
          </thead>
          <tbody>
            {data.rows.map((row, rowIndex) => (
              <tr key={rowIndex} className="border-b border-line-faint align-top">
                {varying.map((column) => {
                  const raw = cellText(row[column]);
                  const value = formatCellValue(column, raw);
                  const isAmount = AMOUNT_COLUMN.test(column);
                  const isLine = LINE_NUM_COLUMN.test(column.trim());
                  const isId = ID_COLUMN.test(column);
                  const isNumeric = isAmount || (value.length > 0 && NUMERIC.test(value));
                  return (
                    <td
                      key={column}
                      className={`py-[5px] pr-2.5 first:pl-0 last:pr-0 ${
                        isLine
                          ? "w-8 text-[11.5px] text-ink-muted tabular-nums whitespace-nowrap"
                          : isId
                            ? "font-mono text-[11.5px] text-ink-3 tabular-nums whitespace-nowrap"
                            : isNumeric
                              ? "text-right font-mono text-[11.5px] text-ink tabular-nums whitespace-nowrap"
                              : "text-[12px] text-ink wrap-anywhere"
                      }`}
                    >
                      {value}
                    </td>
                  );
                })}
              </tr>
            ))}
          </tbody>
        </table>
      ) : null}
    </div>
  );
}
