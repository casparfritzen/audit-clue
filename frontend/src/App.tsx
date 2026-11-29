/**
 * Audit Clue Workbench — v7 floating-sheet light layout, one screen, no routing.
 * Left column: resizable floating SchemeQueue card with dataset switcher, search, 4 lanes,
 * Sign-off & Claims counters, and live status footer.
 * Right column: 58 px canvas command bar (scheme title, Checks/Entries toggle, Re-read,
 * Draft accusation) above the rounded white investigation sheet card.
 * Server state lives in `useWorkbench`; local drafts and receipts live in `useTray`.
 */
import { ListChecks, Lock, Table } from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { CaseStage } from "./components/CaseStage";
import { DraftComposer } from "./components/DraftComposer";
import { OfflinePanel } from "./components/OfflinePanel";
import { SchemeQueue } from "./components/SchemeQueue";
import { SignOffModal } from "./components/SignOffModal";
import { SignOffTray } from "./components/SignOffTray";
import { StandingClaimsDrawer } from "./components/StandingClaimsDrawer";
import { ToastNotice, type ToastNoticeData } from "./components/ToastNotice";
import { CHECK_ORDER, DATASETS, DRAFT_LIMITS, MOCK_ENABLED, SIDEBAR_BOUNDS } from "./config";
import { useTray, type TrayDraft } from "./state/useTray";
import { useWorkbench } from "./state/useWorkbench";
import type { CheckCode, DatasetKey } from "./types/contract";
import { evaluateDraft } from "./utils/draftRules";
import { ledgerEngineLabel } from "./utils/engine";
import type { IndexedQuote } from "./utils/highlight";

interface SignOffSession {
  dataset: DatasetKey;
  batch: TrayDraft[];
}

const SKELETON_ROWS: ReadonlyArray<{ w: string; ml: number; w2: string }> = [
  { w: "62%", ml: 0, w2: "96%" },
  { w: "78%", ml: 30, w2: "88%" },
  { w: "70%", ml: 30, w2: "92%" },
  { w: "74%", ml: 30, w2: "60%" },
  { w: "58%", ml: 0, w2: "94%" },
  { w: "80%", ml: 30, w2: "86%" },
  { w: "66%", ml: 30, w2: "90%" },
  { w: "72%", ml: 30, w2: "70%" },
  { w: "54%", ml: 0, w2: "40%" },
];

/** Root component: wires server state, local tray, floating drawers, modals, and keyboard navigation. */
export function App() {
  const wb = useWorkbench();
  const tray = useTray();

  const [sidebarWidth, setSidebarWidth] = useState<number>(SIDEBAR_BOUNDS.defaultWidth);
  const [resizing, setResizing] = useState(false);
  const [tabsByKey, setTabsByKey] = useState<Record<string, "checks" | "entries">>({});
  const [docSelByKey, setDocSelByKey] = useState<Record<string, string>>({});
  const [focus, setFocus] = useState(false);
  const [activeQuote, setActiveQuote] = useState<IndexedQuote | null>(null);
  const [quoteJumpSeq, setQuoteJumpSeq] = useState(0);
  const [externalToggleCheck, setExternalToggleCheck] = useState<{ code: CheckCode; seq: number } | null>(null);
  const [initialOpenEntry, setInitialOpenEntry] = useState<string | null>(null);

  const [drawer, setDrawer] = useState<"tray" | "claims" | null>(null);
  const [draftModalOpen, setDraftModalOpen] = useState(false);
  const [signOff, setSignOff] = useState<SignOffSession | null>(null);
  const [localNotice, setLocalNotice] = useState<ToastNoticeData | null>(null);
  const [offlineLatch, setOfflineLatch] = useState(false);

  const searchInputRef = useRef<HTMLInputElement | null>(null);
  const noticeTimerRef = useRef<number | null>(null);

  const { dataset } = wb;
  const drafts = tray.drafts[dataset];
  const trayLeadIds = useMemo(() => new Set(drafts.map((item) => item.leadId)), [drafts]);

  const liveHealth = wb.health.status === "error" ? null : wb.health.data;
  const availableDatasets = useMemo(
    () => (liveHealth && liveHealth.datasets.length > 0 ? liveHealth.datasets : [...DATASETS]),
    [liveHealth]
  );
  const pbcLocked = dataset === "final" && liveHealth?.locks.final_pbc === true;
  const accuseLocked = dataset === "final" && liveHealth?.locks.final_accuse === true;

  const bootCalls = useMemo(
    () => [
      { path: "/api/health", state: wb.health },
      { path: `/api/datasets/${dataset}/overview`, state: wb.overview },
      { path: `/api/datasets/${dataset}/leads`, state: wb.leads },
    ],
    [dataset, wb.health, wb.leads, wb.overview]
  );
  const hardFailure = bootCalls.some((call) => call.state.status === "error" && call.state.data === null);
  const allLoaded = bootCalls.every((call) => call.state.data !== null);
  const staleFailures = bootCalls.filter((call) => call.state.status === "error" && call.state.data !== null);
  const refreshing = bootCalls.some((call) => call.state.status === "loading");

  useEffect(() => {
    if (hardFailure) setOfflineLatch(true);
    else if (allLoaded) setOfflineLatch(false);
  }, [hardFailure, allLoaded]);
  const offline = hardFailure || offlineLatch;

  const lead = wb.detail.data !== null && wb.detail.data.lead_id === wb.selectedLeadId ? wb.detail.data : null;
  const leadKey = lead ? `${dataset}:${lead.lead_id}` : "";
  const activeTab: "checks" | "entries" = lead
    ? tabsByKey[leadKey] ?? (lead.documents.length > 0 ? "checks" : "entries")
    : "checks";
  const activeDocId = lead
    ? (docSelByKey[leadKey] && lead.documents.some((d) => d.document_id === docSelByKey[leadKey])
        ? docSelByKey[leadKey]
        : lead.documents[0]?.document_id ?? null)
    : null;

  const eligibility = useMemo(() => evaluateDraft(lead?.reading ?? null), [lead]);
  const inTray = lead !== null && trayLeadIds.has(lead.lead_id);
  const existingDraft = useMemo(
    () => (lead ? drafts.find((item) => item.leadId === lead.lead_id) ?? null : null),
    [drafts, lead]
  );

  const showLocalNotice = useCallback((notice: ToastNoticeData) => {
    if (noticeTimerRef.current !== null) window.clearTimeout(noticeTimerRef.current);
    setLocalNotice(notice);
    noticeTimerRef.current = window.setTimeout(() => {
      setLocalNotice(null);
      noticeTimerRef.current = null;
    }, 6500);
  }, []);

  useEffect(() => {
    return () => {
      if (noticeTimerRef.current !== null) window.clearTimeout(noticeTimerRef.current);
    };
  }, []);

  // Reset per-lead ephemeral quote/entry jump state on lead or dataset change.
  const selectLead = useCallback(
    (leadId: string) => {
      setActiveQuote(null);
      setInitialOpenEntry(null);
      setDraftModalOpen(false);
      wb.selectLead(leadId);
    },
    [wb]
  );

  const switchDataset = useCallback(
    (next: DatasetKey) => {
      setActiveQuote(null);
      setInitialOpenEntry(null);
      setFocus(false);
      setDrawer(null);
      setDraftModalOpen(false);
      wb.switchDataset(next);
    },
    [wb]
  );

  const setLeadTab = useCallback(
    (tab: "checks" | "entries") => {
      if (!leadKey) return;
      setTabsByKey((prev) => ({ ...prev, [leadKey]: tab }));
    },
    [leadKey]
  );

  const selectDoc = useCallback(
    (documentId: string) => {
      if (!leadKey) return;
      setDocSelByKey((prev) => ({ ...prev, [leadKey]: documentId }));
    },
    [leadKey]
  );

  const handleFocusQuote = useCallback(
    (quote: IndexedQuote) => {
      if (leadKey) setDocSelByKey((prev) => ({ ...prev, [leadKey]: quote.document_id }));
      setFocus(false);
      setActiveQuote(quote);
      setQuoteJumpSeq((seq) => seq + 1);
    },
    [leadKey]
  );

  const handleJumpToEntry = useCallback(
    (entryNumber: string) => {
      setInitialOpenEntry(entryNumber);
      setLeadTab("entries");
    },
    [setLeadTab]
  );

  // When a live PBC pull brings back fresh documents on the current lead, jump straight to Checks.
  const prevDocCountRef = useRef<number>(0);
  const prevLeadIdRef = useRef<string | null>(null);
  useEffect(() => {
    if (!lead) {
      prevLeadIdRef.current = null;
      prevDocCountRef.current = 0;
      return;
    }
    const sameLead = prevLeadIdRef.current === lead.lead_id;
    const prevCount = prevDocCountRef.current;
    prevLeadIdRef.current = lead.lead_id;
    prevDocCountRef.current = lead.documents.length;
    if (sameLead && prevCount === 0 && lead.documents.length > 0) {
      setTabsByKey((prev) => ({ ...prev, [leadKey]: "checks" }));
      setDocSelByKey((prev) => ({ ...prev, [leadKey]: lead.documents[0].document_id }));
    }
  }, [lead, leadKey]);

  const startResize = useCallback(
    (event: React.MouseEvent) => {
      event.preventDefault();
      const startX = event.clientX;
      const startWidth = sidebarWidth;
      setResizing(true);
      const onMove = (moveEvent: MouseEvent) => {
        const next = Math.max(SIDEBAR_BOUNDS.min, Math.min(SIDEBAR_BOUNDS.max, startWidth + (moveEvent.clientX - startX)));
        setSidebarWidth(next);
      };
      const onUp = () => {
        window.removeEventListener("mousemove", onMove);
        window.removeEventListener("mouseup", onUp);
        setResizing(false);
      };
      window.addEventListener("mousemove", onMove);
      window.addEventListener("mouseup", onUp);
    },
    [sidebarWidth]
  );

  const openClaims = useCallback(() => {
    setDrawer("claims");
    void wb.refreshClaims();
  }, [wb]);

  const openTray = useCallback(() => {
    setDrawer((prev) => (prev === "tray" ? null : "tray"));
  }, []);

  const settle = useCallback(() => {
    wb.refreshAll();
    void wb.refreshClaims();
  }, [wb]);

  // Global keyboard navigation (v7 spec: /, Escape, j/k, 1-9, [/], c/e, f).
  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      const target = event.target as HTMLElement | null;
      if (target && (target.tagName === "INPUT" || target.tagName === "TEXTAREA" || target.isContentEditable)) {
        return;
      }
      if (event.metaKey || event.ctrlKey || event.altKey) return;

      if (event.key === "Escape") {
        if (!signOff) {
          setDraftModalOpen(false);
          setDrawer(null);
        }
        return;
      }
      if (event.key === "/") {
        if (searchInputRef.current) {
          event.preventDefault();
          searchInputRef.current.focus();
        }
        return;
      }
      if (signOff || draftModalOpen) return;

      if (event.key === "j" || event.key === "k") {
        const all = wb.leads.data ? [...wb.leads.data.leads, ...wb.leads.data.lookalikes] : [];
        if (all.length === 0) return;
        const currentIdx = all.findIndex((item) => item.lead_id === wb.selectedLeadId);
        const nextIdx = Math.max(0, Math.min(all.length - 1, currentIdx + (event.key === "j" ? 1 : -1)));
        const targetLead = all[nextIdx];
        if (targetLead && targetLead.lead_id !== wb.selectedLeadId) {
          event.preventDefault();
          selectLead(targetLead.lead_id);
        }
        return;
      }

      if (!lead) return;

      if (/^[1-9]$/.test(event.key) && lead.reading) {
        const code = CHECK_ORDER[Number(event.key) - 1];
        if (code) {
          event.preventDefault();
          setLeadTab("checks");
          setFocus(false);
          setExternalToggleCheck((prev) => ({ code, seq: (prev?.seq ?? 0) + 1 }));
        }
      } else if ((event.key === "[" || event.key === "]") && lead.documents.length > 0) {
        event.preventDefault();
        const docs = lead.documents;
        const cur = Math.max(
          0,
          docs.findIndex((d) => d.document_id === activeDocId)
        );
        const next = docs[(cur + (event.key === "]" ? 1 : -1) + docs.length) % docs.length];
        selectDoc(next.document_id);
        setLeadTab("checks");
      } else if (event.key === "e") {
        event.preventDefault();
        setLeadTab("entries");
      } else if (event.key === "c") {
        event.preventDefault();
        setLeadTab("checks");
      } else if (event.key === "f" && lead.documents.length > 0) {
        event.preventDefault();
        setFocus((prev) => !prev);
      }
    };

    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [activeDocId, draftModalOpen, lead, selectDoc, selectLead, setLeadTab, signOff, wb.leads.data, wb.selectedLeadId]);

  // Combine server pull notice (takes priority when reconcile is needed) with transient local notices.
  const activeToast: ToastNoticeData | null = useMemo(() => {
    if (wb.pullNotice) {
      const n = wb.pullNotice;
      const unavailableNote =
        n.unavailable.length > 0
          ? ` ${n.unavailable.map((u) => `${u.reference}: ${u.reason}`).join(" · ")}`
          : "";
      return {
        title: n.title,
        detail: `${n.entryNumber} · ${n.detail}${unavailableNote}`,
        actionLabel: n.needsReconcile ? "Refresh usage" : undefined,
        onAction: n.needsReconcile ? wb.refreshOverview : undefined,
      };
    }
    return localNotice;
  }, [localNotice, wb.pullNotice, wb.refreshOverview]);

  const dismissToast = useCallback(() => {
    if (wb.pullNotice) wb.dismissPullNotice();
    else setLocalNotice(null);
  }, [wb]);

  const docsCount = lead?.documents.length ?? 0;
  const readingLoading = wb.readingUi.status === "loading";
  const rereadDisabled = !lead || docsCount === 0 || readingLoading;
  const rereadLabel = readingLoading ? "Reading…" : lead?.reading ? "Re-read" : "Run reading";
  const draftDisabled = !lead || !eligibility.eligible;
  const draftLabel = inTray ? "Edit draft" : "Draft accusation";

  return (
    <div
      className="grid h-screen min-h-[540px] min-w-[960px] bg-canvas text-ink"
      style={{ gridTemplateColumns: `${sidebarWidth}px minmax(0,1fr)` }}
    >
      <SchemeQueue
        dataset={dataset}
        availableDatasets={availableDatasets}
        health={wb.health}
        overview={wb.overview}
        leads={wb.leads}
        selectedLeadId={wb.selectedLeadId}
        standingClaims={wb.claims.claims}
        leadClaims={wb.leadClaims}
        leadReadings={wb.leadReadings}
        trayLeadIds={trayLeadIds}
        trayCount={drafts.length}
        claimsCount={wb.claims.claims ? wb.claims.claims.length : null}
        activeDrawer={drawer}
        entryIndex={wb.entryIndex}
        resizing={resizing}
        searchInputRef={searchInputRef}
        onStartResize={startResize}
        onResetSidebar={() => setSidebarWidth(SIDEBAR_BOUNDS.defaultWidth)}
        onSwitchDataset={switchDataset}
        onSelect={selectLead}
        onNeedEntryIndex={wb.ensureEntryIndex}
        onOpenTray={openTray}
        onOpenClaims={openClaims}
      />

      <div className="flex min-h-0 min-w-0 flex-col px-[8px] pb-[8px] pt-0">
        <header className="flex h-[46px] shrink-0 items-center gap-3 pl-[12px] pr-[2px]">
          <div className="flex min-w-0 flex-1 items-baseline gap-2">
            <h1 className="m-0 min-w-0 truncate text-[13.5px] font-medium text-ink">
              {lead?.title ?? (offline ? "Audit Clue Workbench" : "Loading scheme…")}
            </h1>
            {dataset === "final" && liveHealth ? (
              <span className="inline-flex shrink-0 items-center gap-1 whitespace-nowrap text-[11.5px] text-warn">
                <Lock size={11} aria-hidden="true" />
                Final · {pbcLocked ? "PBC locked" : "PBC open"} · {accuseLocked ? "accusations locked" : "accusations open"}
              </span>
            ) : null}
            {MOCK_ENABLED ? (
              <span className="shrink-0 rounded bg-warn-bg px-1.5 py-0.5 font-mono text-[10px] font-medium text-warn">
                MOCK
              </span>
            ) : null}
          </div>

          <div className="flex shrink-0 items-center gap-[2px]">
            <button
              type="button"
              onClick={() => setLeadTab("checks")}
              disabled={!lead}
              className={`flex h-[28px] cursor-pointer items-center gap-[6px] whitespace-nowrap rounded-[7px] border-none px-2.5 text-[12.5px] text-ink disabled:cursor-default disabled:opacity-40 ${
                activeTab === "checks" ? "bg-tab-active" : "bg-transparent hover:bg-btn-secondary"
              }`}
            >
              <ListChecks size={13} className="text-ink-3" aria-hidden="true" />
              Checks
            </button>
            <button
              type="button"
              onClick={() => setLeadTab("entries")}
              disabled={!lead}
              className={`flex h-[28px] cursor-pointer items-center gap-[6px] whitespace-nowrap rounded-[7px] border-none px-2.5 text-[12.5px] text-ink disabled:cursor-default disabled:opacity-40 ${
                activeTab === "entries" ? "bg-tab-active" : "bg-transparent hover:bg-btn-secondary"
              }`}
            >
              <Table size={13} className="text-ink-3" aria-hidden="true" />
              Entries
            </button>
          </div>

          <div className="ml-2 flex shrink-0 items-center gap-1.5">
            <button
              type="button"
              disabled={rereadDisabled}
              onClick={() => wb.runReading(Boolean(lead?.reading))}
              className="h-[28px] cursor-pointer whitespace-nowrap rounded-[7px] border-none bg-btn-secondary px-2.5 text-[12.5px] text-ink hover:bg-btn-secondary-hover disabled:cursor-not-allowed disabled:opacity-40"
            >
              {rereadLabel}
            </button>
            <button
              type="button"
              disabled={draftDisabled}
              onClick={() => setDraftModalOpen(true)}
              title={draftDisabled && eligibility.unmet.length > 0 ? eligibility.unmet.join(" · ") : undefined}
              className="h-[28px] cursor-pointer whitespace-nowrap rounded-[7px] border-none bg-ink px-3 text-[12.5px] font-medium text-white hover:bg-[#2c2c29] disabled:cursor-not-allowed disabled:opacity-30"
            >
              {draftLabel}
            </button>
          </div>
        </header>

        <main className="relative flex min-h-0 flex-1 flex-col overflow-hidden rounded-[10px] border border-card-border bg-paper">
          {offline ? (
            <OfflinePanel dataset={dataset} calls={bootCalls} onRetry={wb.refreshAll} />
          ) : (
            <div className="flex min-h-0 flex-1 flex-col">
              {staleFailures.length > 0 ? (
                <div
                  role="alert"
                  className="flex shrink-0 items-baseline gap-2.5 border-b border-bad-border bg-bad-banner px-4 py-2 text-[12px]"
                >
                  <span className="shrink-0 font-medium text-bad-strong">Connection failed.</span>
                  <span className="min-w-0 flex-1 text-ink-body">
                    {staleFailures.map((c) => `GET ${c.path}`).join(", ")} failed ({staleFailures[0].state.error}).
                    Values on screen are from the last successful load and may be out of date.
                  </span>
                  <button
                    type="button"
                    disabled={refreshing}
                    onClick={wb.refreshAll}
                    className="shrink-0 cursor-pointer border-none bg-transparent p-0 text-[12px] text-ink underline underline-offset-[3px] disabled:opacity-50"
                  >
                    {refreshing ? "Retrying…" : "Retry connection"}
                  </button>
                </div>
              ) : null}

              {lead ? (
                <CaseStage
                  key={`${dataset}:${lead.lead_id}`}
                  dataset={dataset}
                  lead={lead}
                  tab={activeTab}
                  focus={focus}
                  activeDocId={activeDocId}
                  activeQuote={activeQuote}
                  quoteJumpSeq={quoteJumpSeq}
                  externalToggleCheck={externalToggleCheck}
                  initialOpenEntry={initialOpenEntry}
                  engineLabel={ledgerEngineLabel(wb.health)}
                  readingUi={wb.readingUi}
                  pendingPull={wb.pendingPull}
                  pbcLocked={pbcLocked}
                  inTray={inTray}
                  onTabChange={setLeadTab}
                  onToggleFocus={() => setFocus((prev) => !prev)}
                  onSelectDoc={selectDoc}
                  onFocusQuote={handleFocusQuote}
                  onJumpToEntry={handleJumpToEntry}
                  onPull={(entryNumber) => void wb.pullEntry(entryNumber)}
                  onRunReading={wb.runReading}
                />
              ) : wb.selectedLeadId !== null && wb.detail.status === "error" ? (
                <div className="flex flex-1 flex-col items-start justify-center gap-2 px-10 py-10">
                  <div className="text-[18px] font-medium text-ink">Scheme unavailable</div>
                  <p className="m-0 max-w-[420px] text-[14px] text-ink-3">
                    {wb.detail.error ?? "The server could not load this scheme."}
                  </p>
                  <button
                    type="button"
                    onClick={() => wb.selectedLeadId && wb.selectLead(wb.selectedLeadId)}
                    className="mt-2 h-[36px] cursor-pointer rounded-[8px] border-none bg-ink px-4 text-[14px] font-medium text-white"
                  >
                    Retry scheme
                  </button>
                </div>
              ) : wb.selectedLeadId !== null || wb.leads.data === null ? (
                <div aria-busy="true" className="grid min-h-0 flex-1 grid-cols-[minmax(0,58fr)_minmax(0,42fr)]">
                  <div className="flex flex-col gap-4 border-r border-line px-4 py-5">
                    <span className="h-[30px] w-[140px] rounded-[8px] bg-line-faint" />
                    {SKELETON_ROWS.map((row, idx) => (
                      <span
                        key={idx}
                        className="h-[13px] rounded-[4px] bg-line-faint"
                        style={{ width: row.w, marginLeft: `${row.ml}px` }}
                      />
                    ))}
                  </div>
                  <div className="bg-[#EDEDEA] p-[18px]">
                    <div className="flex h-full flex-col gap-3 bg-paper p-[30px]">
                      <span className="h-[18px] w-[55%] rounded-[4px] bg-line-soft" />
                      <span className="mb-[10px] h-[11px] w-[35%] rounded-[4px] bg-[#F3F3F1]" />
                      {SKELETON_ROWS.map((row, idx) => (
                        <span key={idx} className="h-[11px] rounded-[4px] bg-[#F3F3F1]" style={{ width: row.w2 }} />
                      ))}
                    </div>
                  </div>
                </div>
              ) : (
                <div className="flex flex-1 flex-col items-start justify-center gap-2 px-10 py-10">
                  <div className="text-[18px] font-medium text-ink">No scheme selected</div>
                  <p className="m-0 max-w-[380px] text-[14px] text-ink-3">
                    The queue is empty for this dataset, or no scheme is selected.
                  </p>
                </div>
              )}
            </div>
          )}

          <ToastNotice notice={activeToast} onDismiss={dismissToast} />
        </main>
      </div>

      {drawer === "tray" ? (
        <SignOffTray
          dataset={dataset}
          drafts={drafts}
          batch={tray.batches[dataset]}
          accuseLocked={accuseLocked}
          leftOffsetPx={sidebarWidth + 14}
          onRemove={(draftId) => tray.removeDraft(dataset, draftId)}
          onReview={() => {
            setDrawer(null);
            setSignOff({ dataset, batch: [...drafts] });
          }}
          onClose={() => setDrawer(null)}
        />
      ) : null}

      {drawer === "claims" ? (
        <StandingClaimsDrawer
          dataset={dataset}
          claims={wb.claims}
          leftOffsetPx={sidebarWidth + 14}
          onRefresh={() => void wb.refreshClaims()}
          onClose={() => setDrawer(null)}
        />
      ) : null}

      {draftModalOpen && lead && lead.reading && lead.reading.named_actor ? (
        <DraftComposer
          dataset={dataset}
          lead={lead}
          reading={lead.reading}
          actor={lead.reading.named_actor}
          blocking={eligibility.blocking}
          existingDraft={existingDraft}
          trayCount={drafts.length}
          onAdd={(draft, overridden) => {
            const result = tray.addDraft(dataset, {
              leadId: lead.lead_id,
              leadTitle: lead.title,
              draft,
              overridden,
            });
            if (result !== "full") {
              const nextCount = result === "added" ? drafts.length + 1 : drafts.length;
              showLocalNotice({
                title: result === "replaced" ? "Draft updated." : "Added to the sign-off tray.",
                detail: `${nextCount} of ${DRAFT_LIMITS.maxDrafts} queued.`,
              });
            }
            return result;
          }}
          onClose={() => setDraftModalOpen(false)}
        />
      ) : null}

      {signOff ? (
        <SignOffModal
          dataset={signOff.dataset}
          batch={signOff.batch}
          onClose={() => setSignOff(null)}
          onReceipts={(draftIds, receipts) => tray.applyReceipts(signOff.dataset, draftIds, receipts)}
          onDeliveryUnknown={(draftIds) => tray.markDeliveryUnknown(signOff.dataset, draftIds)}
          onSettled={settle}
          onOpenClaims={() => {
            setSignOff(null);
            openClaims();
          }}
        />
      ) : null}
    </div>
  );
}
