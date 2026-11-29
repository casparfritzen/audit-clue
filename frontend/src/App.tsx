/**
 * Session and view routing for the Audit Clue Workbench. Imported cases stay in the
 * browser session, while Practice and Final use the existing server-backed actions.
 */
import { FolderOpen, ListChecks, Lock, Table } from "lucide-react";
import { lazy, Suspense, useCallback, useEffect, useMemo, useRef, useState, type CSSProperties } from "react";
import { SignIn } from "./components/auth/SignIn";
import { CaseStage } from "./components/CaseStage";
import { DraftComposer } from "./components/DraftComposer";
import { EvidenceLibrary, type EvidenceScope } from "./components/evidence/EvidenceLibrary";
import { NewCase } from "./components/intake/NewCase";
import { KeyboardShortcuts } from "./components/KeyboardShortcuts";
import { OfflinePanel } from "./components/OfflinePanel";
import { SchemeQueue } from "./components/SchemeQueue";
import { SignOffModal } from "./components/SignOffModal";
import { SignOffTray } from "./components/SignOffTray";
import { StandingClaimsDrawer } from "./components/StandingClaimsDrawer";
import { ToastNotice, type ToastNoticeData } from "./components/ToastNotice";
import { CHECK_ORDER, CONNECTED_INTAKE, DEFAULT_DATASET, datasetCompany, DATASETS, DRAFT_LIMITS, HOSTED_WORKBENCH, INTAKE_HASH, MOCK_ENABLED, SIDEBAR_BOUNDS } from "./config";
import type { ImportedCase } from "./state/caseIntake";
import { useSession } from "./state/useSession";
import { useTheme, type Theme } from "./state/useTheme";
import { NO_DRAFTS, useTray, type TrayDraft } from "./state/useTray";
import { useWorkbench } from "./state/useWorkbench";
import { isCaseDataset, type CheckCode, type DatasetKey } from "./types/contract";
import { evaluateDraft } from "./utils/draftRules";
import { ledgerEngineLabel } from "./utils/engine";
import { formatClock } from "./utils/format";
import type { IndexedQuote } from "./utils/highlight";

const IntakeWorkbench = lazy(() => import("./components/intake/IntakeWorkbench"));

/** How long a toast that needs no action stays on screen (v8: 7 s). */
const TOAST_MS = 7000;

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

/** Gates the server-backed workbench and applies the shared theme at every step. */
export function App() {
  const { theme, toggleTheme } = useTheme();
  const session = useSession();
  const [hash, setHash] = useState(() => window.location.hash);

  useEffect(() => {
    if (!CONNECTED_INTAKE) return;
    const onHashChange = () => setHash(window.location.hash);
    window.addEventListener("hashchange", onHashChange);
    return () => window.removeEventListener("hashchange", onHashChange);
  }, []);

  if (session.state.status === "signed-in" && CONNECTED_INTAKE &&
      (hash === INTAKE_HASH || hash.startsWith(`${INTAKE_HASH}/`))) {
    return (
      <Suspense fallback={<p role="status">Loading document intake…</p>}>
        <IntakeWorkbench hash={hash} />
      </Suspense>
    );
  }

  return session.state.status === "signed-in" ? (
    <Workbench theme={theme} onToggleTheme={toggleTheme} onSignOut={session.signOut}
      signOutLabel={session.state.account?.email ? `Sign out ${session.state.account.email}` : "Sign out"} />
  ) : (
    <SignIn state={session.state} onSignIn={session.signIn} onRetry={session.retry} theme={theme} onToggleTheme={toggleTheme} />
  );
}

/** Wires dataset actions, case intake, the evidence library, and audit review controls. */
function Workbench({ theme, onToggleTheme, onSignOut, signOutLabel }: {
  theme: Theme;
  onToggleTheme: () => void;
  onSignOut: () => void;
  signOutLabel: string;
}) {
  const wb = useWorkbench();
  const tray = useTray();

  const [importedCases, setImportedCases] = useState<ImportedCase[]>([]);
  const [importedCaseId, setImportedCaseId] = useState<string | null>(null);
  const [intakeView, setIntakeView] = useState<"closed" | "open" | "minimized">("closed");
  const [intakeReady, setIntakeReady] = useState(false);
  const intakeOpen = intakeView === "open";
  const [evidenceOpen, setEvidenceOpen] = useState(false);
  const [evidenceCounts, setEvidenceCounts] = useState<Record<string, number | null>>({});
  const [shortcutsOpen, setShortcutsOpen] = useState(false);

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
  const [lastRetryAt, setLastRetryAt] = useState<string | null>(null);
  const [lastLoadedAt, setLastLoadedAt] = useState<string | null>(null);

  const searchInputRef = useRef<HTMLInputElement | null>(null);
  const noticeTimerRef = useRef<number | null>(null);

  const { dataset } = wb;
  const importedCase = importedCases.find((item) => item.id === importedCaseId) ?? null;
  /** An imported case whose schemes were not mined: it has local evidence only. */
  const localCase = importedCase && !importedCase.minedDataset ? importedCase : null;
  const drafts = tray.drafts[dataset] ?? NO_DRAFTS;
  const trayLeadIds = useMemo(() => new Set(drafts.map((item) => item.leadId)), [drafts]);

  const liveHealth = wb.health.status === "error" ? null : wb.health.data;
  const availableDatasets = useMemo(
    (): DatasetKey[] => HOSTED_WORKBENCH ? [DEFAULT_DATASET] : liveHealth?.datasets.length ? liveHealth.datasets : [...DATASETS],
    [liveHealth]
  );
  // Uploaded cases have no Cortea account: PBC pulls and accusations never apply to them.
  const pbcLocked = HOSTED_WORKBENCH || isCaseDataset(dataset) || dataset === "final" && liveHealth?.locks.final_pbc === true;
  const accuseLocked = HOSTED_WORKBENCH || isCaseDataset(dataset) || dataset === "final" && liveHealth?.locks.final_accuse === true;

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

  // Time of the last load where every boot call succeeded; the stale strip quotes it.
  const allReady = bootCalls.every((call) => call.state.status === "ready");
  useEffect(() => setLastLoadedAt(null), [dataset]);
  useEffect(() => {
    if (allReady) setLastLoadedAt(new Date().toISOString());
  }, [allReady, wb.health, wb.overview, wb.leads]);

  /** Retries every boot call and records the time for the offline panel. */
  const retryConnection = useCallback(() => {
    setLastRetryAt(new Date().toISOString());
    wb.refreshAll();
  }, [wb]);

  const lead = wb.detail.data !== null && wb.detail.data.lead_id === wb.selectedLeadId ? wb.detail.data : null;
  const heldLeadIds = useMemo(() => {
    if (!wb.leads.data) return [];
    return [...wb.leads.data.leads, ...wb.leads.data.lookalikes]
      .filter((item) => item.held_entry_count > 0)
      .map((item) => item.lead_id);
  }, [wb.leads.data]);
  const evidenceScope: EvidenceScope = importedCase
    ? { kind: "imported", caseData: importedCase }
    : { kind: "dataset", dataset, caseName: datasetCompany(dataset), heldLeadIds, currentLead: lead, leadsKnown: wb.leads.data !== null };
  const evidenceCount = importedCase
    ? evidenceCounts[importedCase.id] ?? importedCase.fileList.length
    : evidenceCounts[dataset] ?? (!HOSTED_WORKBENCH && heldLeadIds.length === 0 && wb.leads.status === "ready" ? 0 : null);

  /** Remembers the library's count without using an unenumerated dataset as a total. */
  const updateEvidenceCount = useCallback((scopeKey: string, count: number | null) => {
    setEvidenceCounts((previous) => previous[scopeKey] === count ? previous : { ...previous, [scopeKey]: count });
  }, []);

  /** Opens evidence and prevents background review drawers from intercepting input. */
  const openEvidence = useCallback(() => {
    setDrawer(null);
    setEvidenceOpen(true);
  }, []);
  const closeEvidence = useCallback(() => setEvidenceOpen(false), []);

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
    }, TOAST_MS);
  }, []);

  useEffect(() => {
    return () => {
      if (noticeTimerRef.current !== null) window.clearTimeout(noticeTimerRef.current);
    };
  }, []);

  /** Opens a new import or restores the import still running in this tab. */
  const openIntake = useCallback(() => {
    setEvidenceOpen(false);
    setIntakeView("open");
  }, []);

  useEffect(() => {
    if (intakeView === "minimized" && intakeReady) {
      showLocalNotice({ title: "Extraction complete", detail: "Your evidence is ready to review.", actionLabel: "Return to import", onAction: openIntake });
    }
  }, [intakeView, intakeReady, openIntake, showLocalNotice]);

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
      setImportedCaseId(null);
      setEvidenceOpen(false);
      setActiveQuote(null);
      setInitialOpenEntry(null);
      setFocus(false);
      setDrawer(null);
      setDraftModalOpen(false);
      wb.switchDataset(next);
    },
    [wb]
  );

  /** Selects an imported case, and loads its mined schemes when the server scanned it. */
  function selectImportedCase(caseData: ImportedCase) {
    setImportedCaseId(caseData.id);
    setEvidenceOpen(false);
    setDrawer(null);
    setDraftModalOpen(false);
    if (caseData.minedDataset) {
      setActiveQuote(null);
      setInitialOpenEntry(null);
      wb.switchDataset(caseData.minedDataset);
    }
  }

  /** Registers the reviewed import and makes it the selected case. */
  function completeIntake(caseData: ImportedCase) {
    setImportedCases((previous) => [caseData, ...previous]);
    selectImportedCase(caseData);
    setIntakeView("closed");
    setIntakeReady(false);
  }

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

  // Capture workbench shortcuts without intercepting file inputs or active dialogs.
  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.defaultPrevented || event.metaKey || event.ctrlKey || event.altKey || event.isComposing) return;
      if (signOff || intakeOpen || shortcutsOpen) return;

      if (event.key === "Escape") {
        if (!evidenceOpen) {
          setDraftModalOpen(false);
          setDrawer(null);
        }
        return;
      }
      const target = event.target;
      if (target instanceof HTMLElement && target.closest("input, textarea, select, [contenteditable='true']")) return;
      if (draftModalOpen) return;

      if (event.key === "d" && !event.repeat) {
        event.preventDefault();
        onToggleTheme();
        return;
      }
      if (event.key === "?" && !event.repeat) {
        event.preventDefault();
        setShortcutsOpen(true);
        return;
      }
      if (event.key === "v" && !event.repeat) {
        // Stop the key from typing "v" into whichever field takes focus next.
        event.preventDefault();
        if (evidenceOpen) closeEvidence();
        else openEvidence();
        return;
      }
      if (drawer || evidenceOpen || localCase) return;

      if (event.key === "/") {
        if (searchInputRef.current) {
          event.preventDefault();
          searchInputRef.current.focus();
        }
        return;
      }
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
  }, [activeDocId, closeEvidence, draftModalOpen, drawer, evidenceOpen, localCase, intakeOpen, lead, onToggleTheme,
    openEvidence, selectDoc, selectLead, setLeadTab, shortcutsOpen, signOff, wb.leads.data, wb.selectedLeadId]);

  // Combine server pull notice (takes priority when reconcile is needed) with transient local notices.
  const refreshUsage = wb.refreshUsage;
  const activeToast: ToastNoticeData | null = useMemo(() => {
    if (wb.pullNotice) {
      const n = wb.pullNotice;
      const unavailableNote =
        n.unavailable.length > 0
          ? ` ${n.unavailable.map((u) => `${u.reference}: ${u.reason}`).join(" · ")}`
          : "";
      return {
        title: n.title,
        detail: n.detail ? `${n.entryNumber} · ${n.detail}${unavailableNote}` : "",
        actionLabel: n.needsReconcile ? "Refresh usage" : undefined,
        onAction: n.needsReconcile ? () => void refreshUsage() : undefined,
        busy: n.reconciling === true,
      };
    }
    return localNotice;
  }, [localNotice, refreshUsage, wb.pullNotice]);

  // A pull notice that needs no action closes on its own; delivery-unknown stays until reconciled.
  const pullNotice = wb.pullNotice;
  const dismissPullNotice = wb.dismissPullNotice;
  useEffect(() => {
    if (pullNotice === null || pullNotice.needsReconcile || pullNotice.reconciling) return;
    const timer = window.setTimeout(dismissPullNotice, TOAST_MS);
    return () => window.clearTimeout(timer);
  }, [pullNotice, dismissPullNotice]);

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

  const workbenchStyle: CSSProperties & { "--sidebar-width": string } = { "--sidebar-width": `${sidebarWidth}px` };

  return (
    <>
    <div
      className="workbench-shell bg-canvas text-ink"
      style={workbenchStyle}
      inert={intakeOpen}
      hidden={intakeOpen}
    >
      <SchemeQueue
        dataset={dataset}
        availableDatasets={availableDatasets}
        importedCases={importedCases}
        importedCase={importedCase}
        localCase={localCase}
        evidenceCount={evidenceCount}
        evidenceOpen={evidenceOpen}
        theme={theme}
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
        onOpenEvidence={openEvidence}
        onNewCase={openIntake}
        resumeImport={intakeView === "minimized" ? (intakeReady ? "ready" : "running") : null}
        onSelectImportedCase={selectImportedCase}
        onToggleTheme={onToggleTheme}
        onSignOut={onSignOut}
        signOutLabel={signOutLabel}
      />

      <div className="flex min-h-0 min-w-0 flex-col px-2.5 pb-2.5">
        <header className="flex min-h-[58px] shrink-0 flex-wrap items-center gap-x-4 gap-y-1 py-1 pr-0.5 pl-3.5 max-[760px]:gap-x-1.5 max-[760px]:pl-2">
          <div className="flex min-w-0 flex-1 items-baseline gap-[10px] max-[760px]:basis-full">
            <h1 className="m-0 min-w-0 truncate text-[15.5px] font-medium text-ink">
              {localCase?.client ?? lead?.title ?? (offline || wb.leads.data ? "Audit Clue Workbench" : "Loading scheme…")}
            </h1>
            {!localCase && !HOSTED_WORKBENCH && dataset === "final" && liveHealth ? (
              <span className="inline-flex shrink-0 items-center gap-[5px] whitespace-nowrap text-[13px] text-warn">
                <Lock size={12} aria-hidden="true" />
                Final · {pbcLocked ? "PBC locked" : "PBC open"} · {accuseLocked ? "accusations locked" : "accusations open"}
              </span>
            ) : null}
            {MOCK_ENABLED ? (
              <span className="shrink-0 rounded bg-warn-bg px-1.5 py-0.5 font-mono text-[11px] font-medium text-warn">
                MOCK
              </span>
            ) : null}
            {HOSTED_WORKBENCH && !importedCase ? (
              <span className="inline-flex shrink-0 items-center gap-[5px] whitespace-nowrap text-[13px] text-warn">
                <Lock size={12} aria-hidden="true" /> Final · PBC locked
              </span>
            ) : null}
          </div>

          {!localCase ? <>
          <div className="flex shrink-0 items-center gap-[2px]">
            <button
              type="button"
              onClick={() => setLeadTab("checks")}
              disabled={!lead}
              className={`flex h-[34px] cursor-pointer items-center gap-[7px] whitespace-nowrap rounded-[8px] border-none px-3 text-[14.5px] text-ink disabled:cursor-default disabled:opacity-40 ${
                activeTab === "checks" ? "bg-tab-active" : "bg-transparent hover:bg-btn-secondary"
              }`}
            >
              <ListChecks size={15} className="text-ink-3" aria-hidden="true" />
              Checks
            </button>
            <button
              type="button"
              onClick={() => setLeadTab("entries")}
              disabled={!lead}
              className={`flex h-[34px] cursor-pointer items-center gap-[7px] whitespace-nowrap rounded-[8px] border-none px-3 text-[14.5px] text-ink disabled:cursor-default disabled:opacity-40 ${
                activeTab === "entries" ? "bg-tab-active" : "bg-transparent hover:bg-btn-secondary"
              }`}
            >
              <Table size={15} className="text-ink-3" aria-hidden="true" />
              Entries
            </button>
          </div>

          <div className="flex shrink-0 items-center gap-2 min-[761px]:ml-3">
            <button
              type="button"
              disabled={rereadDisabled}
              onClick={() => wb.runReading(Boolean(lead?.reading))}
              className="h-[34px] cursor-pointer whitespace-nowrap rounded-[8px] border-none bg-btn-secondary px-3 text-[14.5px] text-ink hover:bg-btn-secondary-hover disabled:cursor-not-allowed disabled:opacity-40"
            >
              {rereadLabel}
            </button>
            <button
              type="button"
              disabled={draftDisabled}
              onClick={() => setDraftModalOpen(true)}
              title={draftDisabled && eligibility.unmet.length > 0 ? eligibility.unmet.join(" · ") : undefined}
              className="h-[34px] cursor-pointer whitespace-nowrap rounded-[8px] border-none bg-ink px-3.5 text-[14.5px] font-medium text-on-ink hover:bg-ink-hover disabled:cursor-not-allowed disabled:opacity-30"
            >
              {draftLabel}
            </button>
          </div>
          </> : null}
        </header>

        <main className="relative flex min-h-0 flex-1 flex-col overflow-hidden rounded-xl border border-card-border bg-paper">
          <div className="flex min-h-0 flex-1 flex-col" inert={evidenceOpen}>
          {localCase ? (
            <section className="flex flex-1 flex-col items-start justify-center gap-2 p-8">
              <h2 className="font-serif text-[28px]">No schemes yet</h2>
              <p className="max-w-[440px] text-[14px] text-ink-3">
                Imported evidence is available in this browser session.{" "}
                {localCase.miningNote ? `Schemes were not mined: ${localCase.miningNote}` : "Schemes were not mined for this case."}
              </p>
              <button type="button" onClick={openEvidence} className="mt-2 inline-flex cursor-pointer items-center gap-2 rounded-lg bg-ink px-3.5 py-2 text-on-ink hover:bg-ink-hover">
                <FolderOpen size={15} aria-hidden="true" /> Open Evidence
              </button>
            </section>
          ) : offline ? (
            <OfflinePanel dataset={dataset} calls={bootCalls} lastTriedAt={lastRetryAt} onRetry={retryConnection} />
          ) : (
            <div className="flex min-h-0 flex-1 flex-col">
              {staleFailures.length > 0 ? (
                <div
                  role="alert"
                  className="flex shrink-0 items-baseline gap-3 border-b border-bad-border bg-bad-banner px-5 py-[10px] text-[14px]"
                >
                  <span className="shrink-0 font-medium text-bad-strong">Connection failed.</span>
                  <span className="min-w-0 flex-1 text-ink-body">
                    {staleFailures.map((c) => `GET ${c.path}`).join(", ")} failed ({staleFailures[0].state.error}).
                    Values on screen are from the last successful load{lastLoadedAt ? ` at ${formatClock(lastLoadedAt)}` : ""} and may be out of date.
                  </span>
                  <button
                    type="button"
                    disabled={refreshing}
                    onClick={retryConnection}
                    className="shrink-0 cursor-pointer border-none bg-transparent p-0 text-[14px] text-ink underline underline-offset-[3px] disabled:opacity-50"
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
                    className="mt-2 h-[36px] cursor-pointer rounded-[8px] border-none bg-ink px-4 text-[14px] font-medium text-on-ink"
                  >
                    Retry scheme
                  </button>
                </div>
              ) : wb.selectedLeadId !== null || wb.leads.data === null ? (
                <div aria-busy="true" aria-label="Loading scheme" className="grid min-h-0 flex-1 grid-cols-[minmax(0,58fr)_minmax(0,42fr)]">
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
                  <div className="bg-exhibit-mat p-[18px]">
                    <div className="flex h-full flex-col gap-3 bg-paper p-[30px]">
                      <span className="h-[18px] w-[55%] rounded-[4px] bg-line-soft" />
                      <span className="mb-[10px] h-[11px] w-[35%] rounded-[4px] bg-line-faint" />
                      {SKELETON_ROWS.map((row, idx) => (
                        <span key={idx} className="h-[11px] rounded-[4px] bg-line-faint" style={{ width: row.w2 }} />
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

          {!localCase && !evidenceOpen ? <ToastNotice notice={activeToast} onDismiss={dismissToast} /> : null}
          </div>
          <EvidenceLibrary
            open={evidenceOpen}
            scope={evidenceScope}
            onClose={closeEvidence}
            onSelectLead={(id) => {
              setEvidenceOpen(false);
              selectLead(id);
            }}
            onCountChange={updateEvidenceCount}
          />
        </main>
      </div>

      {drawer === "tray" ? (
        <SignOffTray
          dataset={dataset}
          drafts={drafts}
          batch={tray.batches[dataset] ?? null}
          accuseLocked={accuseLocked}
          leftOffsetPx={sidebarWidth + 18}
          onRemove={(draftId) => tray.removeDraft(dataset, draftId)}
          onReview={() => {
            if (drafts.length === 0 || (!HOSTED_WORKBENCH && accuseLocked)) return;
            setDrawer(null);
            setSignOff({ dataset, batch: structuredClone(drafts) });
          }}
          onClose={() => setDrawer(null)}
        />
      ) : null}

      {drawer === "claims" ? (
        <StandingClaimsDrawer
          dataset={dataset}
          claims={wb.claims}
          leftOffsetPx={sidebarWidth + 18}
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
      {shortcutsOpen ? <KeyboardShortcuts onClose={() => setShortcutsOpen(false)} /> : null}
    </div>
    {intakeView !== "closed" && (
      <div hidden={!intakeOpen} inert={!intakeOpen}>
        <NewCase visible={intakeOpen} onLeave={() => setIntakeView("minimized")} onExtractionReady={setIntakeReady}
          onCancel={() => { setIntakeView("closed"); setIntakeReady(false); }} onComplete={completeIntake} />
      </div>
    )}
    </>
  );
}
