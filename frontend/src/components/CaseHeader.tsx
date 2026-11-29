/**
 * Compact case proof header (Audit Clue Workbench v8 case line): contrasts muted ledger-only names against
 * the proven actor from held documents, surfaces blocked status, counterparty exposure,
 * an expandable detector signals drawer, and any cleared-lookalike explanation banner.
 */
import { ArrowRight, ChevronDown, ChevronUp } from "lucide-react";
import { useEffect, useState } from "react";
import type { ReadingUi } from "../state/useWorkbench";
import type { LeadDetail } from "../types/contract";
import { formatUsd, humanizeCode } from "../utils/format";

export interface CaseHeaderProps {
  lead: LeadDetail;
  readingUi: ReadingUi;
  blockingCount: number;
}

/** Returns honest plain-language attribution status when no actor is proven. */
function unattributedLabel(lead: LeadDetail, readingUi: ReadingUi): string {
  if (lead.state === "lookalike") return "Cleared look-alike";
  if (lead.documents.length === 0) return "No one proven yet";
  if (readingUi.status === "loading") return "Reading documents…";
  if (lead.reading === null) return "Not read yet";
  return "No active actor proven";
}

/** Renders the case line, expandable signals panel, and optional cleared-reason strip. */
export function CaseHeader({ lead, readingUi, blockingCount }: CaseHeaderProps) {
  const [signalsOpen, setSignalsOpen] = useState(false);

  useEffect(() => {
    setSignalsOpen(false);
  }, [lead.lead_id]);

  const ledgerNames =
    lead.ledger_actors.length > 0
      ? lead.ledger_actors.map((actor) => actor.name).join(", ")
      : "No ledger names";
  const actor = lead.named_actor;
  const signalCount = lead.signals.length;

  return (
    <>
      <div className="flex min-h-[60px] shrink-0 flex-wrap items-center gap-x-3 gap-y-1 border-b border-line px-4 py-1.5">
        <div className="flex min-w-0 flex-1 items-baseline gap-2 overflow-hidden max-[760px]:basis-full">
          <span className="truncate text-[12px] text-ink-muted" title={ledgerNames}>
            {ledgerNames}
          </span>
          <ArrowRight size={12} className="shrink-0 self-center text-ink-faint" aria-hidden="true" />

          {actor !== null ? (
            <>
              <span className="min-w-0 truncate text-[18px] font-semibold tracking-[-0.015em] text-ink">
                {actor.name}
              </span>
              <span className="shrink-0 font-mono text-[13.5px] text-ink-3 tabular-nums">
                #{actor.employee_id}
              </span>
              {actor.title ? (
                <span className="min-w-0 truncate text-[12px] text-ink-3" title={actor.title}>
                  {actor.title}
                </span>
              ) : null}
            </>
          ) : (
            <span className="shrink-0 whitespace-nowrap text-[13px] text-ink-3">
              {unattributedLabel(lead, readingUi)}
            </span>
          )}

          {blockingCount > 0 ? (
            <span className="inline-flex h-[20px] shrink-0 items-center self-center whitespace-nowrap rounded-[5px] bg-bad-bg px-1.5 text-[11px] text-bad">
              Blocked
            </span>
          ) : null}
        </div>

        <span className="shrink-0 whitespace-nowrap text-[12px] text-ink-4 tabular-nums">
          {lead.entity.name ?? "No counterparty"} · {formatUsd(lead.exposure_amount)}
        </span>

        <button
          type="button"
          aria-expanded={signalsOpen}
          disabled={signalCount === 0}
          onClick={() => setSignalsOpen((open) => !open)}
          className="flex shrink-0 cursor-pointer items-center gap-1 border-none bg-transparent p-0 text-[12px] whitespace-nowrap text-ink underline decoration-line-dashed underline-offset-[3px] disabled:cursor-default disabled:text-ink-4 disabled:no-underline"
        >
          <span>
            {signalCount} {signalCount === 1 ? "signal" : "signals"}
          </span>
          {signalsOpen ? (
            <ChevronUp size={12} className="text-ink-4" aria-hidden="true" />
          ) : (
            <ChevronDown size={12} className="text-ink-4" aria-hidden="true" />
          )}
        </button>
      </div>

      {signalsOpen && signalCount > 0 ? (
        <div className="flex shrink-0 flex-col gap-2 border-b border-line bg-surface-subtle px-4 py-2.5">
          {lead.signals.map((signal, index) => (
            <div
              key={`${signal.code}-${index}`}
              className="grid grid-cols-[185px_minmax(0,1fr)] gap-3 text-[12px]"
            >
              <span className="font-medium text-ink">{humanizeCode(signal.code)}</span>
              <span className="min-w-0">
                <span className="text-ink-body [text-wrap:pretty]">{signal.summary}</span>
                {signal.record_paths.length > 0 ? (
                  <span className="mt-[2px] block font-mono text-[11px] text-ink-muted wrap-anywhere">
                    {signal.record_paths.join("   ")}
                  </span>
                ) : null}
              </span>
            </div>
          ))}
        </div>
      ) : null}

      {lead.cleared_reason ? (
        <p className="m-0 shrink-0 border-b border-line bg-surface-subtle px-4 py-2.5 text-[12px] text-ink-body [text-wrap:pretty]">
          {lead.cleared_reason}
        </p>
      ) : null}
    </>
  );
}
