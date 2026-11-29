/**
 * Resizable left sidebar (Audit Clue Workbench v7): brand header, dataset switcher popover,
 * live search bar with Entry-number indexing, collapsible status lanes (Ready to draft,
 * Needs review, Needs documents, Sent), look-alikes disclosure, and Sign-off / Claims footer.
 */
import {
  ChevronDown,
  ChevronRight,
  ChevronsUpDown,
  Inbox,
  ScrollText,
  Search,
  X,
} from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";
import {
  DATASET_COMPANIES,
  DATASET_LABELS,
  DATASETS,
  DRAFT_LIMITS,
  ENTRY_SEARCH_MIN_DIGITS,
} from "../config";
import type { Loadable } from "../state/loadable";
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
          ? `${formatCount(overview.data.usage.metered_units)} PBC units used`
          : "Backend offline",
      title,
    };
  }

  if (overview.data?.usage != null) {
    const degraded = health.data?.gemini.reachable === false;
    return {
      dotClass: degraded ? "bg-warn-bar" : "bg-ok-bar",
      text: `${formatCount(overview.data.usage.metered_units)} PBC units used`,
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

/** Renders the floating left scheme-queue card and its right-edge column resize handle. */
export function SchemeQueue({
  dataset,
  availableDatasets,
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
}: SchemeQueueProps) {
  const [query, setQuery] = useState("");
  const [searchFocused, setSearchFocused] = useState(false);
  const [dsMenuOpen, setDsMenuOpen] = useState(false);
  const [laneClosed, setLaneClosed] = useState<Partial<Record<LaneKey, boolean>>>({});
  const [lookalikesOpen, setLookalikesOpen] = useState(false);

  const dsMenuRef = useRef<HTMLDivElement | null>(null);
  const needle = query.trim().toLowerCase();
  const wantsEntrySearch = DIGIT_RUN.test(needle);

  useEffect(() => {
    if (wantsEntrySearch) onNeedEntryIndex();
  }, [wantsEntrySearch, onNeedEntryIndex]);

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
  const dsLabel = DATASET_LABELS[dataset];
  const dsLetter = dsLabel.charAt(0).toUpperCase();
  const showLookalikes = lookalikesOpen || (needle.length > 0 && visibleLookalikes.length > 0);
  const status = buildStatusLine(health, overview);

  const toggleLane = (key: LaneKey) => {
    setLaneClosed((prev) => ({ ...prev, [key]: !prev[key] }));
  };

  return (
    <div className="relative flex min-h-0 p-[8px_0_8px_8px]">
      <aside
        aria-label="Scheme queue"
        className="relative flex min-h-0 min-w-0 flex-1 flex-col overflow-hidden rounded-[10px] border border-card-border bg-paper"
      >
        <div className="shrink-0 border-b border-line-soft p-[11px_11px_10px_11px]">
          <div className="flex items-center gap-[7px]">
            <span className="h-[17px] w-[17px] shrink-0 rounded-[4px] bg-ink" aria-hidden="true" />
            <span className="whitespace-nowrap text-[13px] font-semibold text-ink">Audit Clue</span>
          </div>

          <div ref={dsMenuRef} className="relative mt-2.5">
            <button
              type="button"
              aria-haspopup="listbox"
              aria-expanded={dsMenuOpen}
              onClick={() => setDsMenuOpen((open) => !open)}
              className="flex h-[34px] w-full cursor-pointer items-center gap-2 rounded-[7px] border border-line-strong bg-paper pr-2 pl-[5px] text-left transition-colors hover:bg-hover"
            >
              <span className="grid h-[22px] w-[22px] shrink-0 place-items-center rounded-[5px] bg-line-faint text-[11px] font-semibold text-mute">
                {dsLetter}
              </span>
              <span className="flex min-w-0 flex-1 flex-col leading-[1.2]">
                <span className="truncate text-[12px] font-medium text-ink">
                  {DATASET_COMPANIES[dataset]}
                </span>
                <span className="whitespace-nowrap text-[10.5px] text-ink-4">{dsLabel} dataset</span>
              </span>
              <ChevronsUpDown size={12} className="shrink-0 text-ink-muted" aria-hidden="true" />
            </button>

            {dsMenuOpen ? (
              <div
                role="listbox"
                aria-label="Select dataset"
                className="absolute top-[38px] right-0 left-0 z-40 rounded-[8px] border border-line-strong bg-paper p-1 shadow-[0_8px_24px_rgba(20,20,19,0.10)]"
              >
                {datasetOptions.map((option) => {
                  const isCurrent = option === dataset;
                  const optionLabel = DATASET_LABELS[option];
                  const subParts: string[] = [];
                  if (isCurrent && overview.data !== null) {
                    subParts.push(`${formatCount(overview.data.unique_entries)} entries`);
                  } else {
                    subParts.push(DATASET_COMPANIES[option]);
                  }
                  if (option === "final" && health.data?.locks.final_pbc) {
                    subParts.push("PBC locked");
                  }
                  return (
                    <button
                      key={option}
                      type="button"
                      role="option"
                      aria-selected={isCurrent}
                      onClick={() => {
                        setDsMenuOpen(false);
                        onSwitchDataset(option);
                      }}
                      className={`flex w-full cursor-pointer items-center gap-2 rounded-[6px] border-none p-1.5 text-left transition-colors hover:bg-selected ${
                        isCurrent ? "bg-selected" : "bg-transparent"
                      }`}
                    >
                      <span className="grid h-[22px] w-[22px] shrink-0 place-items-center rounded-[5px] bg-line-faint text-[11px] font-semibold text-mute">
                        {optionLabel.charAt(0).toUpperCase()}
                      </span>
                      <span className="min-w-0 flex-1">
                        <span className="block text-[12px] font-medium text-ink">{optionLabel}</span>
                        <span className="block truncate text-[10.5px] text-ink-4">
                          {subParts.join(" · ")}
                        </span>
                      </span>
                    </button>
                  );
                })}
              </div>
            ) : null}
          </div>

          <label
            className={`mt-1.5 flex h-[28px] items-center gap-1.5 overflow-hidden whitespace-nowrap rounded-[7px] border px-2 text-[12px] text-ink-muted transition-colors ${
              searchFocused
                ? "border-ink shadow-[0_0_0_2px_rgba(25,25,23,0.08)]"
                : "border-line-strong"
            }`}
          >
            <Search size={12} className="shrink-0" aria-hidden="true" />
            <input
              ref={searchInputRef}
              type="search"
              value={query}
              onChange={(event) => setQuery(event.target.value)}
              onFocus={() => setSearchFocused(true)}
              onBlur={() => setSearchFocused(false)}
              placeholder="Search"
              aria-label="Search schemes by person, entity or Entry number"
              className="min-w-0 flex-1 border-none bg-transparent text-[12px] text-ink outline-none"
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
                className="grid h-[15px] w-[15px] shrink-0 cursor-pointer place-items-center rounded-full border-none bg-line p-0 text-ink-3 hover:bg-btn-secondary-hover"
              >
                <X size={10} aria-hidden="true" />
              </button>
            ) : (
              <span
                aria-hidden="true"
                className="shrink-0 rounded-[3px] border border-line-strong px-[4px] text-[10px] text-ink-muted"
              >
                /
              </span>
            )}
          </label>

          {wantsEntrySearch && entryIndex.building ? (
            <p className="mt-1 text-[10.5px] text-warn tabular-nums" role="status">
              Indexing entries: {entryIndex.done} / {entryIndex.total}
            </p>
          ) : null}
        </div>

        <div className="flex min-h-0 flex-1 flex-col gap-[11px] overflow-x-hidden overflow-y-auto p-[10px_6px_6px_6px]">
          {leads.status === "loading" && leads.data === null ? (
            <div aria-busy="true" aria-label="Loading schemes" className="flex flex-col gap-1.5 px-1.5">
              {Array.from({ length: 4 }, (_, index) => (
                <div
                  key={index}
                  className="animate-pulse rounded-[7px] bg-surface-subtle px-2 py-2"
                >
                  <div className="h-[12px] w-4/5 rounded bg-line" />
                  <div className="mt-1.5 flex justify-between gap-2">
                    <div className="h-[10px] w-2/5 rounded bg-line-soft" />
                    <div className="h-[10px] w-1/4 rounded bg-line-soft" />
                  </div>
                </div>
              ))}
            </div>
          ) : leads.data === null ? (
            <div className="px-2 py-1 text-[11.5px] text-ink-4">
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
                    className="flex w-full cursor-pointer items-center gap-[6px] border-none bg-transparent px-[6px] pb-[4px] text-left text-[11px] whitespace-nowrap text-ink-3"
                  >
                    <span className={`h-[6px] w-[6px] shrink-0 rounded-full ${lane.dotClass}`} />
                    <span>{lane.label}</span>
                    {lane.open ? (
                      <ChevronDown size={11} className="text-ink-faint" aria-hidden="true" />
                    ) : (
                      <ChevronRight size={11} className="text-ink-faint" aria-hidden="true" />
                    )}
                    <span className="ml-auto font-mono text-[11px] text-ink-muted tabular-nums">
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
                            className={`mb-[2px] block w-full cursor-pointer rounded-[7px] border-none px-2 py-[6px] text-left transition-colors ${
                              selected ? "bg-selected" : "bg-transparent hover:bg-hover"
                            }`}
                          >
                            <span className="block truncate text-[12px] leading-[1.32] text-ink">
                              {lead.title}
                            </span>
                            <span className="mt-[2px] flex justify-between gap-2 whitespace-nowrap text-[11px] text-ink-4">
                              <span className="min-w-0 flex-1 truncate">
                                {actorSubtitle(lead, lane.key, inTray)}
                              </span>
                              <span className="shrink-0 font-mono text-[10.5px] tabular-nums">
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
                <div className="px-2 py-1 text-[11.5px] text-ink-4">No scheme matches.</div>
              ) : null}

              {visibleLookalikes.length > 0 ? (
                <div>
                  <button
                    type="button"
                    aria-expanded={showLookalikes}
                    onClick={() => setLookalikesOpen((open) => !open)}
                    className="flex cursor-pointer items-center gap-[5px] border-none bg-transparent px-[6px] text-left text-[11px] whitespace-nowrap text-ink-muted hover:text-ink-3"
                  >
                    {showLookalikes ? (
                      <ChevronDown size={11} aria-hidden="true" />
                    ) : (
                      <ChevronRight size={11} aria-hidden="true" />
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
                            className={`mt-1 block w-full cursor-pointer rounded-[7px] border-none px-2 py-[6px] text-left transition-colors ${
                              selected ? "bg-selected" : "bg-transparent hover:bg-hover"
                            }`}
                          >
                            <span className="block truncate text-[12px] leading-[1.32] text-ink-3">
                              {lead.title}
                            </span>
                            <span className="mt-[2px] block truncate text-[11px] text-ink-muted">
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

        <div className="flex shrink-0 flex-col gap-2 border-t border-line-soft p-[10px_11px]">
          <div className="grid grid-cols-2 gap-[6px]">
            <button
              type="button"
              aria-pressed={activeDrawer === "tray"}
              onClick={onOpenTray}
              className={`flex min-w-0 cursor-pointer flex-col items-start gap-[2px] rounded-[7px] border px-2 py-[6px] text-left transition-colors hover:bg-hover ${
                activeDrawer === "tray"
                  ? "border-[#CFCFCA] bg-selected"
                  : "border-line-strong bg-paper"
              }`}
            >
              <span className="flex w-full items-center gap-[5px] whitespace-nowrap text-[11px] text-ink-3">
                <Inbox size={11} className="shrink-0" aria-hidden="true" />
                Sign-off
              </span>
              <span
                className={`font-mono text-[13px] font-medium tabular-nums ${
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
              className={`flex min-w-0 cursor-pointer flex-col items-start gap-[2px] rounded-[7px] border px-2 py-[6px] text-left transition-colors hover:bg-hover ${
                activeDrawer === "claims"
                  ? "border-[#CFCFCA] bg-selected"
                  : "border-line-strong bg-paper"
              }`}
            >
              <span className="flex w-full items-center gap-[5px] whitespace-nowrap text-[11px] text-ink-3">
                <ScrollText size={11} className="shrink-0" aria-hidden="true" />
                Claims
              </span>
              <span className="font-mono text-[13px] font-medium text-ink tabular-nums">
                {claimsCount !== null ? String(claimsCount) : "—"}
              </span>
            </button>
          </div>

          <div
            title={status.title}
            className="flex items-center gap-[5px] overflow-hidden whitespace-nowrap text-[10.5px] text-ink-muted"
          >
            <span className={`h-[5px] w-[5px] shrink-0 rounded-full ${status.dotClass}`} />
            <span className="min-w-0 truncate">{status.text}</span>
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
        className="absolute top-[8px] -right-[7px] bottom-[8px] z-10 flex w-[14px] cursor-col-resize items-center justify-center"
      >
        <span
          className={`h-full w-[2px] rounded-[1px] transition-colors ${
            resizing ? "bg-ink" : "bg-transparent"
          }`}
        />
        <span
          className={`absolute top-1/2 flex h-[26px] w-[8px] -translate-y-1/2 flex-col items-center justify-center gap-[2.5px] rounded-[4px] border bg-paper shadow-[0_1px_3px_rgba(20,20,19,0.10)] ${
            resizing ? "border-ink" : "border-[#DCDCD8]"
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
