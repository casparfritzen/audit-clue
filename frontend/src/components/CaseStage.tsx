/**
 * Investigation stage for one selected scheme inside the workbench card.
 * Renders the actor proof-transition header above either the split Checks + Exhibit view
 * (58/42 or widened full-width exhibit) or the Entries + ClickHouse drill-down table.
 */
import type { CheckCode, DatasetKey, LeadDetail } from "../types/contract";
import type { ReadingUi } from "../state/useWorkbench";
import { evaluateDraft } from "../utils/draftRules";
import type { IndexedQuote } from "../utils/highlight";
import { CaseHeader } from "./CaseHeader";
import { DocumentViewer } from "./DocumentViewer";
import { EntriesTable } from "./EntriesTable";
import { ReadingPanel } from "./ReadingPanel";

export interface CaseStageProps {
  dataset: DatasetKey;
  lead: LeadDetail;
  tab: "checks" | "entries";
  focus: boolean;
  activeDocId: string | null;
  activeQuote: IndexedQuote | null;
  quoteJumpSeq: number;
  externalToggleCheck: { code: CheckCode; seq: number } | null;
  initialOpenEntry: string | null;
  /** Ledger engine label for entry drill-downs, from `/api/health`. */
  engineLabel: string;
  readingUi: ReadingUi;
  pendingPull: string | null;
  pbcLocked: boolean;
  inTray: boolean;
  onTabChange: (tab: "checks" | "entries") => void;
  onToggleFocus: () => void;
  onSelectDoc: (documentId: string) => void;
  onFocusQuote: (quote: IndexedQuote) => void;
  onJumpToEntry: (entryNumber: string) => void;
  onPull: (entryNumber: string) => void;
  onRunReading: (force: boolean) => void;
}

/** Renders the CaseHeader plus the active Checks/Exhibit split or Entries table. */
export function CaseStage({
  dataset,
  lead,
  tab,
  focus,
  activeDocId,
  activeQuote,
  quoteJumpSeq,
  externalToggleCheck,
  initialOpenEntry,
  engineLabel,
  readingUi,
  pendingPull,
  pbcLocked,
  inTray,
  onTabChange,
  onToggleFocus,
  onSelectDoc,
  onFocusQuote,
  onJumpToEntry,
  onPull,
  onRunReading,
}: CaseStageProps) {
  const eligibility = evaluateDraft(lead.reading);
  const hasDocs = lead.documents.length > 0;
  const hideChecklist = focus && hasDocs;

  return (
    <div className="flex min-h-0 flex-1 flex-col">
      <CaseHeader lead={lead} readingUi={readingUi} blockingCount={eligibility.blocking.length} />

      {tab === "checks" ? (
        <div
          className={`grid min-h-0 flex-1 ${
            hideChecklist ? "grid-cols-1" : "grid-cols-[minmax(0,58fr)_minmax(0,42fr)] max-[760px]:grid-cols-1 max-[760px]:grid-rows-[minmax(0,1fr)_minmax(0,1fr)]"
          }`}
        >
          {!hideChecklist ? (
            <ReadingPanel
              lead={lead}
              readingUi={readingUi}
              inTray={inTray}
              activeQuoteIndex={activeQuote?.index ?? null}
              externalToggleCheck={externalToggleCheck}
              onRunReading={onRunReading}
              onOpenDocument={(documentId) => {
                onSelectDoc(documentId);
                onTabChange("checks");
              }}
              onFocusQuote={(quote) => {
                onFocusQuote(quote);
                onTabChange("checks");
              }}
              onGoToEntries={() => onTabChange("entries")}
            />
          ) : null}

          <DocumentViewer
            dataset={dataset}
            lead={lead}
            activeDocId={activeDocId}
            activeQuote={activeQuote}
            quoteJumpSeq={quoteJumpSeq}
            focus={focus}
            onSelectDoc={(documentId) => {
              onSelectDoc(documentId);
              onTabChange("checks");
            }}
            onToggleFocus={onToggleFocus}
            onJumpToEntry={onJumpToEntry}
          />
        </div>
      ) : (
        <EntriesTable
          dataset={dataset}
          lead={lead}
          pendingPull={pendingPull}
          pbcLocked={pbcLocked}
          initialOpenEntry={initialOpenEntry}
          engineLabel={engineLabel}
          onPull={onPull}
        />
      )}
    </div>
  );
}
