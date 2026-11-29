/**
 * Workbench sidebar with case switching, live scheme search, evidence, and sign-off controls.
 */
import {
  ChevronDown,
  ChevronRight,
  ChevronsUpDown,
  FolderOpen,
  Inbox,
  LogOut,
  Moon,
  Plus,
  ScrollText,
  Search,
  Sun,
  X,
} from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";
import {
  CONNECTED_INTAKE,
  INTAKE_HASH,
  datasetCompany,
  datasetLabel,
  DATASETS,
  DRAFT_LIMITS,
  ENTRY_SEARCH_MIN_DIGITS,
} from "../config";
import type { Loadable } from "../state/loadable";
import type { ImportedCase } from "../state/caseIntake";
import type { Theme } from "../state/useTheme";
import type { EntryIndexState } from "../state/useWorkbench";
import type {
  Claim,
  DatasetKey,
  HealthResponse,
  LeadSummary,
  LeadsResponse,
  OverviewResponse,
  Reading,
} from "../types/contract";
import { failedBlockingChecks } from "../utils/draftRules";
import { ledgerEngineLabel } from "../utils/engine";
import { formatClock, formatCount, formatSeconds, formatUsd } from "../utils/format";
import { deriveQueueChip, leadSearchText } from "../utils/leadState";

export interface SchemeQueueProps {
  dataset: DatasetKey;
  availableDatasets: DatasetKey[];
  importedCases: ImportedCase[];
  importedCase: ImportedCase | null;
  /** The selected imported case when it has no mined schemes (local evidence only). */
  localCase: ImportedCase | null;
  evidenceCount: number | null;
  evidenceOpen: boolean;
  theme: Theme;
  health: Loadable<HealthResponse>;
  overview: Loadable<OverviewResponse>;
  leads: Loadable<LeadsResponse>;
  selectedLeadId: string | null;
  standingClaims: Claim[] | null;
  leadClaims: Record<string, Claim[]>;
  leadReadings: Record<string, Reading | null>;
  trayLeadIds: ReadonlySet<string>;
  trayCount: number;
  claimsCount: number | null;
  activeDrawer: "tray" | "claims" | null;
  entryIndex: EntryIndexState;
  resizing: boolean;
  searchInputRef: React.RefObject<HTMLInputElement | null>;
  onStartResize: (e: React.MouseEvent) => void;
  onResetSidebar: () => void;
  onSwitchDataset: (ds: DatasetKey) => void;
  onSelect: (leadId: string) => void;
  onNeedEntryIndex: () => void;
  onOpenTray: () => void;
  onOpenClaims: () => void;
  onOpenEvidence: () => void;
  onNewCase: () => void;
  resumeImport: "running" | "ready" | null;
  onSelectImportedCase: (caseData: ImportedCase) => void;
  onToggleTheme: () => void;
  onSignOut: () => void;
  /** Sign-out button title, e.g. "Sign out jon@firm.com"; falls back to "Sign out". */
  signOutLabel?: string;
}

type LaneKey = "ready" | "review" | "docs" | "sent";

interface LaneDef {
  key: LaneKey;
  label: string;
  dotClass: string;
}

const LANE_DEFS: readonly LaneDef[] = [
  { key: "ready", label: "Ready to draft", dotClass: "bg-rose-ink" },
  { key: "review", label: "Needs review", dotClass: "bg-warn-bar" },
  { key: "docs", label: "Needs documents", dotClass: "bg-ink-faint" },
  { key: "sent", label: "Sent", dotClass: "bg-ink" },
];

const DIGIT_RUN = new RegExp(`\\d{${ENTRY_SEARCH_MIN_DIGITS},}`);

/** Classifies a non-lookalike scheme into one of the four queue lanes. */
function laneForLead(
  lead: LeadSummary,
  leadClaimList: Claim[] | undefined,
  standingClaims: Claim[] | null,
  inTray: boolean,
  reading: Reading | null
): LaneKey {
  const chip = deriveQueueChip(lead, leadClaimList, standingClaims, inTray);
  if (chip === "accused" || chip === "correct" || chip === "wrong") return "sent";
  if (failedBlockingChecks(reading).length > 0) return "review";
  if (lead.named_actor !== null) return "ready";
  return "docs";
}

/** Returns the secondary attribution caption shown under each scheme title. */
function actorSubtitle(lead: LeadSummary, lane: LaneKey, inTray: boolean): string {
  if (lane === "review") return "Blocked check";
  if (lead.named_actor !== null) {
    return inTray ? `In tray · ${lead.named_actor.name}` : lead.named_actor.name;
  }
  return lead.held_entry_count > 0 ? "Not read yet" : "No one yet";
}

/** Builds the honest connection & PBC unit status indicator for the sidebar footer. */
function buildStatusLine(
  health: Loadable<HealthResponse>,
  overview: Loadable<OverviewResponse>
): { dotClass: string; text: string; title: string } {
  const scanPart = health.data
    ? `Scan ${formatSeconds(health.data.engine.scan_seconds)} · ${ledgerEngineLabel(health)}`
    : "Engine status unknown";
  const geminiPart = health.data
    ? `Gemini ${
        health.data.gemini.reachable === true
          ? "online"
          : health.data.gemini.reachable === false
            ? "offline"
            : "status unknown"
      }`
    : "Gemini status unknown";
  const usageTime = overview.data?.usage_fetched_at
    ? ` · Updated ${formatClock(overview.data.usage_fetched_at)}`
    : "";
  const title = `${scanPart} · ${geminiPart}${usageTime}`;

  if (health.status === "error") {
    return {
      dotClass: "bg-bad-bar",
      text:
        overview.data?.usage != null
          ? formatUsage(overview.data.usage.metered_units)
          : "Backend offline",
      title,
    };
  }

  if (overview.data?.usage != null) {
    const degraded = health.data?.gemini.reachable === false;
    return {
      dotClass: degraded ? "bg-warn-bar" : "bg-ok-bar",
      text: formatUsage(overview.data.usage.metered_units),
      title,
    };
  }

  if (overview.data !== null && overview.data.usage === null) {
    return {
      dotClass: "bg-warn-bar",
      text: "PBC usage unavailable",
      title,
    };
  }

  return {
    dotClass: health.status === "ready" ? "bg-warn-bar" : "bg-mute-bar",
    text: "Connecting…",
    title,
  };
}

/** Returns the switcher subtitle for an imported case: "FY2025 dataset" when the year end parses. */
function caseSubtitle(item: ImportedCase): string {
  const year = /^\d{4}/.exec(item.fye)?.[0];
  return year ? `FY${year} dataset` : "Imported case";
}

/** Returns the switcher menu subtitle for an imported case: fiscal year and file count. */
function caseMenuSub(item: ImportedCase): string {
  const year = /^\d{4}/.exec(item.fye)?.[0];
  const files = item.fileList.length;
  const fileText = `${formatCount(files)} ${files === 1 ? "file" : "files"}`;
  return year ? `FY${year} · ${fileText}` : `Imported case · ${fileText}`;
}

/** Formats the authoritative PBC meter, including a one-unit result. */
function formatUsage(units: number): string {
  return `${formatCount(units)} PBC ${units === 1 ? "unit" : "units"} used`;
}

/** Renders the floating left scheme-queue card and its right-edge column resize handle. */
export function SchemeQueue({
  dataset,
  availableDatasets,
  importedCases,
  importedCase,
  localCase,
  evidenceCount,
  evidenceOpen,
  theme,
  health,
  overview,
  leads,
  selectedLeadId,
  standingClaims,
  leadClaims,
  leadReadings,
  trayLeadIds,
  trayCount,
  claimsCount,
  activeDrawer,
  entryIndex,
  resizing,
  searchInputRef,
  onStartResize,
  onResetSidebar,
  onSwitchDataset,
  onSelect,
  onNeedEntryIndex,
  onOpenTray,
  onOpenClaims,
  onOpenEvidence,
  onNewCase,
  resumeImport,
  onSelectImportedCase,
  onToggleTheme,
  onSignOut,
  signOutLabel = "Sign out",
}: SchemeQueueProps) {
  const [query, setQuery] = useState("");
  const [searchFocused, setSearchFocused] = useState(false);
  const [dsMenuOpen, setDsMenuOpen] = useState(false);
  const [laneClosed, setLaneClosed] = useState<Partial<Record<LaneKey, boolean>>>({});
  const [lookalikesOpen, setLookalikesOpen] = useState(false);
  const [entryCounts, setEntryCounts] = useState<Partial<Record<DatasetKey, number>>>({});

  const dsMenuRef = useRef<HTMLDivElement | null>(null);
  const needle = query.trim().toLowerCase();
  const wantsEntrySearch = DIGIT_RUN.test(needle);

  useEffect(() => {
    if (!localCase && wantsEntrySearch) onNeedEntryIndex();
  }, [localCase, wantsEntrySearch, onNeedEntryIndex]);

  // Remember each dataset's entry count once its overview has loaded, so the switcher can show
  // observed counts for both datasets. A dataset never loaded falls back to its company name.
  const overviewData = overview.data;
  useEffect(() => {
    if (overviewData === null) return;
    setEntryCounts((prev) =>
      prev[overviewData.dataset] === overviewData.unique_entries
        ? prev
        : { ...prev, [overviewData.dataset]: overviewData.unique_entries }
    );
  }, [overviewData]);

  useEffect(() => {
    if (!dsMenuOpen) return;
    const handleMouseDown = (event: MouseEvent) => {
      if (dsMenuRef.current && !dsMenuRef.current.contains(event.target as Node)) {
        setDsMenuOpen(false);
      }
    };
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") setDsMenuOpen(false);
    };
    document.addEventListener("mousedown", handleMouseDown);
    document.addEventListener("keydown", handleKeyDown);
    return () => {
      document.removeEventListener("mousedown", handleMouseDown);
      document.removeEventListener("keydown", handleKeyDown);
    };
  }, [dsMenuOpen]);

  const { visibleLeads, visibleLookalikes } = useMemo(() => {
    const data = leads.data;
    if (data === null) return { visibleLeads: [], visibleLookalikes: [] };
    const matches = (lead: LeadSummary) =>
      needle.length === 0 || leadSearchText(lead, entryIndex.byLead[lead.lead_id]).includes(needle);
    return {
      visibleLeads: data.leads.filter(matches),
      visibleLookalikes: data.lookalikes.filter(matches),
    };
  }, [leads.data, needle, entryIndex.byLead]);

  const groupedLanes = useMemo(() => {
    const buckets: Record<LaneKey, LeadSummary[]> = {
      ready: [],
      review: [],
      docs: [],
      sent: [],
    };
    for (const lead of visibleLeads) {
      const key = laneForLead(
        lead,
        leadClaims[lead.lead_id],
        standingClaims,
        trayLeadIds.has(lead.lead_id),
        leadReadings[lead.lead_id] ?? null
      );
      buckets[key].push(lead);
    }
    return LANE_DEFS.map((def) => ({
      ...def,
      items: buckets[def.key],
      open: !laneClosed[def.key] || needle.length > 0,
    })).filter((lane) => lane.items.length > 0);
  }, [visibleLeads, leadClaims, standingClaims, trayLeadIds, leadReadings, laneClosed, needle]);

  const datasetOptions = availableDatasets.length > 0 ? availableDatasets : DATASETS;
  const dsLabel = datasetLabel(dataset);
  const companyName = importedCase?.client ?? datasetCompany(dataset);
  const dsLetter = (importedCase?.client ?? dsLabel).charAt(0).toUpperCase();
  const showLookalikes = lookalikesOpen || (needle.length > 0 && visibleLookalikes.length > 0);
  const status = buildStatusLine(health, overview);
  const themeTitle = theme === "dark" ? "Light mode (d)" : "Dark mode (d)";

  const toggleLane = (key: LaneKey) => {
    setLaneClosed((prev) => ({ ...prev, [key]: !prev[key] }));
  };

  return (
    <div className="relative flex min-h-0 p-[10px_0_10px_10px]">
      <aside
        aria-label="Scheme queue"
        className="relative flex min-h-0 min-w-0 flex-1 flex-col rounded-xl border border-card-border bg-paper"
      >
        <div className="shrink-0 border-b border-line-soft p-[14px_14px_12px_14px]">
          <div className="flex items-center gap-[9px]">
            <span className="size-5 shrink-0 rounded-[5px] bg-ink" aria-hidden="true" />
            <span className="mr-auto whitespace-nowrap text-[15px] font-semibold text-ink">Audit Clue</span>
            <button type="button" onClick={onToggleTheme} aria-label={themeTitle} title={themeTitle}
              className="grid size-7 shrink-0 cursor-pointer place-items-center rounded-[7px] border-none bg-transparent text-ink-3 hover:bg-selected hover:text-ink">
              {theme === "dark" ? <Sun size={15} aria-hidden="true" /> : <Moon size={15} aria-hidden="true" />}
            </button>
            <button type="button" onClick={onSignOut} aria-label={signOutLabel} title={signOutLabel}
              className="-ml-1.5 grid size-7 shrink-0 cursor-pointer place-items-center rounded-[7px] border-none bg-transparent text-ink-3 hover:bg-selected hover:text-ink">
              <LogOut size={15} aria-hidden="true" />
            </button>
          </div>

          <div ref={dsMenuRef} className="relative mt-3">
            <button
              type="button"
              aria-expanded={dsMenuOpen}
              aria-haspopup="true"
              aria-label={`Switch case · ${companyName}`}
              onClick={() => setDsMenuOpen((open) => !open)}
              className="flex h-10 w-full cursor-pointer items-center gap-2.5 rounded-[9px] border border-line-strong bg-paper pr-2.5 pl-[6px] text-left transition-colors hover:bg-hover"
            >
              <span className="grid size-[26px] shrink-0 place-items-center rounded-[6px] bg-line-faint text-[12px] font-semibold text-mute">
                {dsLetter}
              </span>
              <span className="flex min-w-0 flex-1 flex-col leading-[1.2]">
                <span className="truncate text-[13.5px] font-medium text-ink">
                  {companyName}
                </span>
                <span className="truncate whitespace-nowrap text-[12px] text-ink-4">{importedCase ? caseSubtitle(importedCase) : `${dsLabel} dataset`}</span>
              </span>
              <ChevronsUpDown size={14} className="shrink-0 text-ink-muted" aria-hidden="true" />
            </button>

            {dsMenuOpen ? (
              <div
                role="group"
                aria-label="Select case or dataset"
                className="absolute top-[46px] right-0 left-0 z-40 max-h-[min(46dvh,360px)] overflow-auto rounded-[10px] border border-line-strong bg-paper p-1 shadow-[0_8px_24px_var(--color-shadow-menu)]"
              >
                {importedCases.map((item) => (
                  <button key={item.id} type="button" aria-current={importedCase?.id === item.id ? "true" : undefined}
                    onClick={() => {
                      setDsMenuOpen(false);
                      onSelectImportedCase(item);
                    }}
                    className={`flex w-full cursor-pointer items-center gap-2.5 rounded-[7px] border-none p-2 text-left transition-colors hover:bg-menu-hover ${importedCase?.id === item.id ? "bg-menu-hover" : "bg-transparent"}`}>
                    <span className="grid size-[26px] shrink-0 place-items-center rounded-[6px] bg-line-faint text-[12px] font-semibold text-mute" aria-hidden="true">
                      {item.client.charAt(0).toUpperCase()}
                    </span>
                    <span className="min-w-0 flex-1">
                      <span className="block truncate text-[13.5px] font-medium text-ink">{item.client}</span>
                      <span className="block truncate text-[12px] text-ink-4">{caseMenuSub(item)}</span>
                    </span>
                  </button>
                ))}
                {datasetOptions.map((option) => {
                  const isCurrent = !importedCase && option === dataset;
                  const optionLabel = datasetLabel(option);
                  const subParts: string[] = [];
                  const count = entryCounts[option];
                  if (count !== undefined) {
                    subParts.push(`${formatCount(count)} ${count === 1 ? "entry" : "entries"}`);
                  } else {
                    subParts.push(datasetCompany(option));
                  }
                  if (option === "final" && health.data?.locks.final_pbc) {
                    subParts.push("PBC locked");
                  }
                  return (
                    <button
                      key={option}
                      type="button"
                      aria-current={isCurrent ? "true" : undefined}
                      onClick={() => {
                        setDsMenuOpen(false);
                        onSwitchDataset(option);
                      }}
                      className={`flex w-full cursor-pointer items-center gap-2.5 rounded-[7px] border-none p-2 text-left transition-colors hover:bg-menu-hover ${
                        isCurrent ? "bg-menu-hover" : "bg-transparent"
                      }`}
                    >
                      <span className="grid size-[26px] shrink-0 place-items-center rounded-[6px] bg-line-faint text-[12px] font-semibold text-mute" aria-hidden="true">
                        {optionLabel.charAt(0).toUpperCase()}
                      </span>
                      <span className="min-w-0 flex-1">
                        <span className="block text-[13.5px] font-medium text-ink">{optionLabel}</span>
                        <span className="block truncate text-[12px] text-ink-4">
                          {subParts.join(" · ")}
                        </span>
                      </span>
                    </button>
                  );
                })}
                <div className="mx-0.5 my-1 h-px bg-line-soft" aria-hidden="true" />
                <button type="button" onClick={() => {
                  setDsMenuOpen(false);
                  onNewCase();
                }} className="flex w-full cursor-pointer items-center gap-2.5 rounded-[7px] border-none bg-transparent p-2 text-left text-[13.5px] font-medium text-ink transition-colors hover:bg-menu-hover">
                  <span className="grid size-[26px] shrink-0 place-items-center rounded-[6px] border border-dashed border-line-dashed text-ink-3" aria-hidden="true">
                    <Plus size={14} />
                  </span>
                  {resumeImport ? "Resume import" : "New case"}
                </button>
                {CONNECTED_INTAKE && <a href={INTAKE_HASH} target="_blank" rel="noopener noreferrer"
                  onClick={() => setDsMenuOpen(false)}
                  className="flex w-full items-center gap-2.5 rounded-[7px] p-2 text-left text-[13.5px] font-medium text-ink no-underline! transition-colors hover:bg-menu-hover">
                  <span className="grid size-[26px] shrink-0 place-items-center rounded-[6px] text-ink-3" aria-hidden="true">
                    <Inbox size={14} />
                  </span>
                  Saved intake reviews
                </a>}
              </div>
            ) : null}
          </div>

          {!localCase ? <label
            className={`mt-2 flex h-[34px] items-center gap-2 overflow-hidden whitespace-nowrap rounded-[9px] border px-2.5 text-[13.5px] text-ink-muted transition-[border-color,box-shadow] ${
              searchFocused
                ? "border-ink shadow-[0_0_0_3px_var(--color-focus-ring)]"
                : "border-line-strong"
            }`}
          >
            <Search size={14} className="shrink-0" aria-hidden="true" />
            <input
              ref={searchInputRef}
              type="search"
              value={query}
              onChange={(event) => setQuery(event.target.value)}
              onFocus={() => setSearchFocused(true)}
              onBlur={() => setSearchFocused(false)}
              placeholder="Search"
              aria-label="Search schemes by person, entity or Entry number"
              className="min-w-0 flex-1 border-none bg-transparent text-[13.5px] text-ink outline-none [&::-webkit-search-cancel-button]:hidden"
            />
            {query.length > 0 ? (
              <button
                type="button"
                aria-label="Clear search"
                onClick={(event) => {
                  event.preventDefault();
                  setQuery("");
                  searchInputRef.current?.focus();
                }}
                className="grid size-[18px] shrink-0 cursor-pointer place-items-center rounded-full border-none bg-line p-0 text-ink-3 hover:bg-btn-secondary-hover"
              >
                <X size={11} aria-hidden="true" />
              </button>
            ) : (
              <span
                aria-hidden="true"
                className="shrink-0 rounded-[4px] border border-line-strong px-[5px] text-[11px] leading-[16px] text-ink-muted"
              >
                /
              </span>
            )}
          </label> : null}

          {!localCase && wantsEntrySearch && entryIndex.building ? (
            <p className="mt-1.5 text-[12px] text-warn tabular-nums" role="status">
              Indexing entries: {entryIndex.done} / {entryIndex.total}
            </p>
          ) : null}
        </div>

        <div className="flex min-h-0 flex-1 flex-col gap-3.5 overflow-x-hidden overflow-y-auto p-[12px_8px_8px_8px]">
          {localCase ? (
            <div className="px-2.5 py-1.5 text-[13px] text-ink-4">No schemes yet.</div>
          ) : leads.status === "loading" && leads.data === null ? (
            <div aria-busy="true" aria-label="Loading schemes" className="flex flex-col gap-0.5">
              {Array.from({ length: 4 }, (_, index) => (
                <div
                  key={index}
                  className="animate-pulse rounded-[9px] px-2.5 py-[9px]"
                >
                  <div className="h-[13px] w-4/5 rounded bg-line" />
                  <div className="mt-2 flex justify-between gap-2">
                    <div className="h-[11px] w-2/5 rounded bg-line-soft" />
                    <div className="h-[11px] w-1/4 rounded bg-line-soft" />
                  </div>
                </div>
              ))}
            </div>
          ) : leads.data === null ? (
            <div className="px-2.5 py-1.5 text-[13px] text-ink-4">
              {leads.error ?? "Schemes unavailable."}
            </div>
          ) : (
            <>
              {groupedLanes.map((lane) => (
                <div key={lane.key}>
                  <button
                    type="button"
                    aria-expanded={lane.open}
                    onClick={() => toggleLane(lane.key)}
                    className="flex w-full cursor-pointer items-center gap-[7px] border-none bg-transparent px-2 pb-1.5 text-left text-[12.5px] whitespace-nowrap text-ink-3"
                  >
                    <span className={`size-[7px] shrink-0 rounded-full ${lane.dotClass}`} aria-hidden="true" />
                    <span>{lane.label}</span>
                    {lane.open ? (
                      <ChevronDown size={12} className="text-ink-faint" aria-hidden="true" />
                    ) : (
                      <ChevronRight size={12} className="text-ink-faint" aria-hidden="true" />
                    )}
                    <span className="ml-auto font-mono text-[12.5px] text-ink-muted tabular-nums">
                      {lane.items.length}
                    </span>
                  </button>

                  {lane.open ? (
                    <div>
                      {lane.items.map((lead) => {
                        const selected = lead.lead_id === selectedLeadId;
                        const inTray = trayLeadIds.has(lead.lead_id);
                        return (
                          <button
                            key={lead.lead_id}
                            type="button"
                            aria-current={selected ? "true" : undefined}
                            onClick={() => onSelect(lead.lead_id)}
                            className={`mb-[2px] block w-full cursor-pointer rounded-[9px] border-none px-2.5 py-[9px] text-left transition-colors ${
                              selected ? "bg-selected" : "bg-transparent hover:bg-hover"
                            }`}
                          >
                            <span className="block truncate text-[14px] leading-[1.35] text-ink">
                              {lead.title}
                            </span>
                            <span className="mt-[2px] flex justify-between gap-2 whitespace-nowrap text-[12.5px] text-ink-4">
                              <span className="min-w-0 flex-1 truncate">
                                {actorSubtitle(lead, lane.key, inTray)}
                              </span>
                              <span className="shrink-0 font-mono text-[12px] tabular-nums">
                                {formatUsd(lead.exposure_amount)}
                              </span>
                            </span>
                          </button>
                        );
                      })}
                    </div>
                  ) : null}
                </div>
              ))}

              {visibleLeads.length === 0 ? (
                <div className="px-2.5 py-1.5 text-[13px] text-ink-4">No scheme matches.</div>
              ) : null}

              {visibleLookalikes.length > 0 ? (
                <div>
                  <button
                    type="button"
                    aria-expanded={showLookalikes}
                    onClick={() => setLookalikesOpen((open) => !open)}
                    className="flex cursor-pointer items-center gap-1.5 border-none bg-transparent px-2 text-left text-[12.5px] whitespace-nowrap text-ink-muted hover:text-ink-3"
                  >
                    {showLookalikes ? (
                      <ChevronDown size={12} aria-hidden="true" />
                    ) : (
                      <ChevronRight size={12} aria-hidden="true" />
                    )}
                    <span>
                      {visibleLookalikes.length}{" "}
                      {visibleLookalikes.length === 1 ? "look-alike" : "look-alikes"} cleared by
                      records
                    </span>
                  </button>

                  {showLookalikes ? (
                    <div>
                      {visibleLookalikes.map((lead) => {
                        const selected = lead.lead_id === selectedLeadId;
                        const sublabel =
                          lead.cleared_reason && /disclos/i.test(lead.cleared_reason)
                            ? "Cleared by disclosure"
                            : "Cleared by records";
                        return (
                          <button
                            key={lead.lead_id}
                            type="button"
                            aria-current={selected ? "true" : undefined}
                            onClick={() => onSelect(lead.lead_id)}
                            className={`mt-1.5 block w-full cursor-pointer rounded-[9px] border-none px-2.5 py-[9px] text-left transition-colors ${
                              selected ? "bg-selected" : "bg-transparent hover:bg-hover"
                            }`}
                          >
                            <span className="block truncate text-[14px] leading-[1.35] text-ink-3">
                              {lead.title}
                            </span>
                            <span className="mt-[2px] block truncate text-[12.5px] text-ink-muted">
                              {sublabel}
                            </span>
                          </button>
                        );
                      })}
                    </div>
                  ) : null}
                </div>
              ) : null}
            </>
          )}
        </div>

        <div className="flex shrink-0 flex-col gap-2.5 border-t border-line-soft p-[12px_14px]">
          {resumeImport && (
            <button type="button" onClick={onNewCase}
              className="flex h-9 min-w-0 cursor-pointer items-center gap-2 rounded-[9px] border border-line-strong bg-paper px-2.5 text-left text-[13px] text-ink transition-colors hover:bg-hover">
              <FolderOpen size={14} className="shrink-0 text-ink-3" aria-hidden="true" />
              <span aria-live="polite">{resumeImport === "ready" ? "Review completed import" : "Resume extraction"}</span>
            </button>
          )}
          <button type="button" onClick={onOpenEvidence} aria-expanded={evidenceOpen}
            aria-label={evidenceCount === null ? "Evidence (v)" : `Evidence · ${evidenceCount} ${evidenceCount === 1 ? "file" : "files"} (v)`}
            className="flex h-9 min-w-0 cursor-pointer items-center gap-2 rounded-[9px] border border-line-strong bg-paper px-2.5 text-left text-ink transition-colors hover:bg-hover aria-expanded:bg-selected">
            <FolderOpen size={14} className="shrink-0 text-ink-3" aria-hidden="true" />
            <span className="text-[13px] whitespace-nowrap">Evidence</span>
            <span className="ml-auto font-mono text-[12.5px] whitespace-nowrap text-ink-4 tabular-nums" title={evidenceCount === null ? "File count available after opening" : undefined}>{evidenceCount ?? "—"}</span>
            <kbd aria-hidden="true" className="rounded-[4px] border border-line-strong px-[5px] font-sans text-[11px] leading-[16px] text-ink-muted">v</kbd>
          </button>
          {!localCase ? <div className="grid grid-cols-2 gap-[6px]">
            <button
              type="button"
              aria-pressed={activeDrawer === "tray"}
              onClick={onOpenTray}
              className={`flex min-w-0 cursor-pointer flex-col items-start gap-[2px] rounded-[9px] border px-2.5 py-2 text-left transition-colors hover:bg-hover ${
                activeDrawer === "tray"
                  ? "border-line-dashed bg-selected"
                  : "border-line-strong bg-paper"
              }`}
            >
              <span className="flex w-full items-center gap-1.5 whitespace-nowrap text-[12.5px] text-ink-3">
                <Inbox size={13} className="shrink-0" aria-hidden="true" />
                Sign-off
              </span>
              <span
                className={`font-mono text-[15px] font-medium tabular-nums ${
                  trayCount > 0 ? "text-rose-ink" : "text-ink"
                }`}
              >
                {trayCount}/{DRAFT_LIMITS.maxDrafts}
              </span>
            </button>

            <button
              type="button"
              aria-pressed={activeDrawer === "claims"}
              onClick={onOpenClaims}
              className={`flex min-w-0 cursor-pointer flex-col items-start gap-[2px] rounded-[9px] border px-2.5 py-2 text-left transition-colors hover:bg-hover ${
                activeDrawer === "claims"
                  ? "border-line-dashed bg-selected"
                  : "border-line-strong bg-paper"
              }`}
            >
              <span className="flex w-full items-center gap-1.5 whitespace-nowrap text-[12.5px] text-ink-3">
                <ScrollText size={13} className="shrink-0" aria-hidden="true" />
                Claims
              </span>
              <span className="font-mono text-[15px] font-medium text-ink tabular-nums">
                {claimsCount !== null ? String(claimsCount) : "—"}
              </span>
            </button>
          </div> : null}

          <div
            title={localCase ? "Local files remain available while this workbench is open" : importedCase ? "Schemes mined on the workbench server; PBC is not available for uploaded cases" : status.title}
            className="flex items-center gap-1.5 overflow-hidden whitespace-nowrap text-[12px] text-ink-muted"
          >
            <span className={`size-1.5 shrink-0 rounded-full ${importedCase ? "bg-mute-bar" : status.dotClass}`} />
            <span className="min-w-0 truncate">{localCase ? "0 PBC units used · Local case" : importedCase ? "Uploaded case · no PBC" : status.text}</span>
          </div>
        </div>
      </aside>

      <div
        role="separator"
        aria-orientation="vertical"
        aria-label="Resize sidebar"
        onMouseDown={onStartResize}
        onDoubleClick={onResetSidebar}
        title="Drag to resize · double-click to reset"
        className="workbench-resize absolute top-[10px] -right-[7px] bottom-[10px] z-10 flex w-[14px] cursor-col-resize items-center justify-center"
      >
        <span
          className={`h-full w-[2px] rounded-[1px] transition-colors ${
            resizing ? "bg-ink" : "bg-transparent"
          }`}
        />
        <span
          className={`absolute top-1/2 flex h-8 w-2.5 -translate-y-1/2 flex-col items-center justify-center gap-[3px] rounded-[5px] border bg-paper shadow-[0_1px_3px_rgb(0_0_0/0.10)] ${
            resizing ? "border-ink" : "border-line-strong"
          }`}
        >
          <span className="h-[2px] w-[2px] rounded-full bg-ink-muted" />
          <span className="h-[2px] w-[2px] rounded-full bg-ink-muted" />
          <span className="h-[2px] w-[2px] rounded-full bg-ink-muted" />
        </span>
      </div>
    </div>
  );
}
