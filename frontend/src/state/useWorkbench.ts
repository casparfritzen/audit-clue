/**
 * Workbench data orchestration: dataset switching, health, overview, scheme queue, selected
 * scheme, single-entry PBC pulls, decoupled readings, standing claims and the Entry-number
 * search index.
 *
 * Safety rules:
 * - `epochRef` is a monotonic sequence that increases on every dataset switch. Every async
 *   result compares its captured epoch before it writes state, so a stale Practice response
 *   never overwrites Final (and the reverse).
 * - Unit counts and standing claims come from server payloads only. Nothing is incremented or
 *   invented in the browser.
 * - One metered pull runs at a time. A pull with an unknown outcome always leaves a notice,
 *   even when the operator moved to another scheme or dataset in the meantime.
 */
import { useCallback, useEffect, useRef, useState } from "react";
import {
  ApiError,
  DeliveryUnknownError,
  TransportError,
  describeError,
  getAccusations,
  getHealth,
  getLeadDetail,
  getLeads,
  getOverview,
  postReading,
  requestPbc,
} from "../api/client";
import { DEFAULT_DATASET, ENTRY_INDEX_CONCURRENCY, HEALTH_POLL_MS, PREFETCH_HELD_READINGS_LIMIT } from "../config";
import type {
  Claim,
  DatasetKey,
  HealthResponse,
  LeadDetail,
  LeadSummary,
  LeadsResponse,
  OverviewResponse,
  PbcRequestResponse,
  PbcUnavailable,
  Reading,
} from "../types/contract";
import { QUEUE_LANE_ORDER, firstQueueLead, queueLane } from "../utils/leadState";
import type { Tone } from "../utils/semantics";
import { failed, idle, loading, ready, type Loadable } from "./loadable";

/** Result banner of the most recent PBC pull or replay. */
export interface PullNotice {
  tone: Tone;
  dataset: DatasetKey;
  leadId: string;
  entryNumber: string;
  title: string;
  detail: string;
  unavailable: PbcUnavailable[];
  /** True when the operator must refresh `/overview` to reconcile the Cortea meter. */
  needsReconcile: boolean;
  /** True while "Refresh usage" re-reads `/overview`. */
  reconciling?: boolean;
  /** Server-reported units used before the pull started, when `/overview` had loaded. */
  unitsBefore?: number | null;
}

/** UI state of the reading request for the selected scheme. */
export interface ReadingUi {
  status: "idle" | "loading" | "unavailable" | "error";
  message: string | null;
}

/** Latest standing claims, from `/overview` or `/accusations`, whichever is newer. */
export interface ClaimsSnapshot {
  status: "idle" | "loading" | "ready" | "error";
  claims: Claim[] | null;
  fetchedAt: string | null;
  error: string | null;
}

/** Entry numbers per scheme, filled from every lead detail the client has seen. */
export interface EntryIndexState {
  byLead: Record<string, string[]>;
  building: boolean;
  done: number;
  total: number;
}

const READING_IDLE: ReadingUi = { status: "idle", message: null };
const CLAIMS_EMPTY: ClaimsSnapshot = { status: "idle", claims: null, fetchedAt: null, error: null };
const INDEX_EMPTY: EntryIndexState = { byLead: {}, building: false, done: 0, total: 0 };

function toSummary(lead: LeadDetail): LeadSummary {
  return {
    lead_id: lead.lead_id,
    title: lead.title,
    typologies: lead.typologies,
    entity: lead.entity,
    ledger_actors: lead.ledger_actors,
    entry_count: lead.entry_count,
    exposure_amount: lead.exposure_amount,
    held_entry_count: lead.held_entry_count,
    state: lead.state,
    named_actor: lead.named_actor,
    cleared_reason: lead.cleared_reason,
  };
}

function patchSummary(list: LeadsResponse, lead: LeadDetail): LeadsResponse {
  const summary = toSummary(lead);
  const swap = (items: LeadSummary[]) => items.map((item) => (item.lead_id === summary.lead_id ? summary : item));
  return { leads: swap(list.leads), lookalikes: swap(list.lookalikes) };
}

function isNewer(candidate: string | null, current: string | null): boolean {
  if (current === null || candidate === null) return true;
  const a = Date.parse(candidate);
  const b = Date.parse(current);
  return Number.isNaN(a) || Number.isNaN(b) ? true : a >= b;
}

function unitText(units: number): string {
  return `${units} new PBC unit${units === 1 ? "" : "s"}`;
}

function noticeFromResponse(dataset: DatasetKey, leadId: string, response: PbcRequestResponse): PullNotice {
  const base = {
    dataset,
    leadId,
    entryNumber: response.transaction_id,
    unavailable: response.unavailable,
    needsReconcile: false,
  };
  const docs = response.documents.length;
  switch (response.outcome) {
    case "cached":
      return {
        ...base,
        tone: "ok",
        title: "Saved Cortea evidence · 0 new PBC units",
        detail: `${docs} held document${docs === 1 ? "" : "s"} served from the local cache.`,
      };
    case "fetched":
      return {
        ...base,
        tone: "ok",
        title: `Cortea returned ${docs} document${docs === 1 ? "" : "s"} · ${unitText(response.units_charged)}`,
        detail: "Documents are held in the local cache. The reading starts automatically at 0 units.",
      };
    case "no_evidence":
      return {
        ...base,
        tone: "mute",
        title: `Cortea holds no evidence for this Entry · ${unitText(response.units_charged)}`,
        detail: "No document was returned. Pull a different Entry of this scheme.",
      };
    case "unavailable":
      return {
        ...base,
        tone: "warn",
        title: `Evidence unavailable · ${unitText(response.units_charged)}`,
        detail: "Cortea listed evidence but did not deliver a usable document.",
      };
  }
}

function noticeFromError(
  dataset: DatasetKey,
  leadId: string,
  entryNumber: string,
  err: unknown,
  unitsBefore: number | null
): PullNotice {
  const base = { dataset, leadId, entryNumber, unavailable: [] as PbcUnavailable[], unitsBefore };
  if (err instanceof DeliveryUnknownError) {
    return {
      ...base,
      tone: "warn",
      title: "No answer from Cortea.",
      detail: "The request may have been charged. Refresh usage before retrying.",
      needsReconcile: true,
    };
  }
  if (err instanceof ApiError && err.status === 403) {
    return {
      ...base,
      tone: "warn",
      title: "Final PBC is locked · 0 units charged",
      detail: "The server blocks live Final pulls (ALLOW_MAIN_CASE_PBC is off). Held entries can still be replayed at 0 units.",
      needsReconcile: false,
    };
  }
  if (err instanceof ApiError && err.status === 422) {
    return {
      ...base,
      tone: "bad",
      title: "Pull rejected · 0 units charged",
      detail: `The server refused the Entry for this scheme (${err.code ?? "validation error"}).`,
      needsReconcile: false,
    };
  }
  if (err instanceof ApiError && err.status === 503) {
    return {
      ...base,
      tone: "bad",
      title: "Pull not dispatched · 0 units charged",
      detail: `The request failed before it reached Cortea (${err.code ?? "pre_dispatch_error"}). You can retry.`,
      needsReconcile: false,
    };
  }
  return {
    ...base,
    tone: "bad",
    title: "Pull failed.",
    detail: `${describeError(err)}. Refresh usage before retrying.`,
    needsReconcile: true,
  };
}

/**
 * Owns all server-backed workbench state and exposes the operator actions.
 * Local-only state (sign-off tray, modals) lives in `useTray` and `App`.
 */
export function useWorkbench() {
  const [dataset, setDataset] = useState<DatasetKey>(DEFAULT_DATASET);
  const [health, setHealth] = useState<Loadable<HealthResponse>>(loading());
  const [overview, setOverview] = useState<Loadable<OverviewResponse>>(loading());
  const [leads, setLeads] = useState<Loadable<LeadsResponse>>(loading());
  const [selectedLeadId, setSelectedLeadId] = useState<string | null>(null);
  const [detail, setDetail] = useState<Loadable<LeadDetail>>(idle());
  const [pendingPull, setPendingPull] = useState<string | null>(null);
  const [pullNotice, setPullNotice] = useState<PullNotice | null>(null);
  const [readingUi, setReadingUi] = useState<ReadingUi>(READING_IDLE);
  const [claims, setClaims] = useState<ClaimsSnapshot>(CLAIMS_EMPTY);
  const [entryIndex, setEntryIndex] = useState<EntryIndexState>(INDEX_EMPTY);
  const [leadClaims, setLeadClaims] = useState<Record<string, Claim[]>>({});
  const [leadReadings, setLeadReadings] = useState<Record<string, Reading | null>>({});

  /** Monotonic dataset sequence. Async results from an older epoch are dropped. */
  const epochRef = useRef(0);
  const datasetRef = useRef<DatasetKey>(DEFAULT_DATASET);
  const selectedRef = useRef<string | null>(null);
  /** Scheme the workbench picked by itself. Null once the operator selects a scheme. */
  const autoPickedRef = useRef<string | null>(null);
  const pendingPullRef = useRef<string | null>(null);
  const indexEpochRef = useRef(-1);
  const leadsRef = useRef(leads);
  leadsRef.current = leads;
  const overviewRef = useRef(overview);
  overviewRef.current = overview;
  const entryIndexRef = useRef(entryIndex);
  entryIndexRef.current = entryIndex;
  const claimsRef = useRef(claims);
  claimsRef.current = claims;
  const leadClaimsRef = useRef(leadClaims);
  leadClaimsRef.current = leadClaims;
  const leadReadingsRef = useRef(leadReadings);
  leadReadingsRef.current = leadReadings;

  const ingestDetail = useCallback((lead: LeadDetail) => {
    setEntryIndex((prev) => ({
      ...prev,
      byLead: { ...prev.byLead, [lead.lead_id]: lead.entries.map((entry) => entry.entry_number) },
    }));
    setLeadClaims((prev) => ({ ...prev, [lead.lead_id]: lead.claims }));
    setLeadReadings((prev) => ({ ...prev, [lead.lead_id]: lead.reading }));
    setLeads((prev) => (prev.data ? { ...prev, data: patchSummary(prev.data, lead) } : prev));
  }, []);

  const loadHealth = useCallback(async () => {
    setHealth((prev) => loading(prev.data));
    try {
      const payload = await getHealth();
      setHealth(ready(payload));
    } catch (err) {
      setHealth((prev) => failed(describeError(err), prev.data));
    }
  }, []);

  const loadLead = useCallback(
    async (ds: DatasetKey, leadId: string, epoch: number, quiet: boolean) => {
      const isActive = () => epochRef.current === epoch && selectedRef.current === leadId;
      if (isActive()) setDetail((prev) => loading(quiet ? prev.data : null));
      try {
        const lead = await getLeadDetail(ds, leadId);
        if (epochRef.current !== epoch) return;
        ingestDetail(lead);
        if (isActive()) setDetail(ready(lead));
      } catch (err) {
        if (isActive()) setDetail((prev) => failed(describeError(err), quiet ? prev.data : null));
      }
    },
    [ingestDetail]
  );

  /** Selects a scheme and loads its investigation bundle. */
  const openLead = useCallback(
    (leadId: string) => {
      selectedRef.current = leadId;
      setSelectedLeadId(leadId);
      setReadingUi(READING_IDLE);
      // A plain result notice belongs to the scheme it came from. A notice that asks the
      // operator to reconcile the meter stays until it is dismissed.
      setPullNotice((prev) => (prev !== null && prev.needsReconcile ? prev : null));
      void loadLead(datasetRef.current, leadId, epochRef.current, false);
    },
    [loadLead]
  );

  /** Operator selection. It ends automatic picking for this dataset. */
  const selectLead = useCallback(
    (leadId: string) => {
      autoPickedRef.current = null;
      openLead(leadId);
    },
    [openLead]
  );

  /** Opens the first row the sidebar shows (lane order, see `firstQueueLead`). */
  const autoPickLead = useCallback(
    (list: LeadsResponse, standing: Claim[] | null) => {
      const first = firstQueueLead(list, standing, leadClaimsRef.current, leadReadingsRef.current);
      if (first === null) return;
      autoPickedRef.current = first.lead_id;
      openLead(first.lead_id);
    },
    [openLead]
  );

  const loadDataset = useCallback(
    async (ds: DatasetKey, epoch: number) => {
      setOverview((prev) => loading(prev.data));
      setLeads((prev) => loading(prev.data));
      const [overviewResult, leadsResult] = await Promise.allSettled([getOverview(ds), getLeads(ds)]);
      if (epochRef.current !== epoch) return;

      if (overviewResult.status === "fulfilled") {
        const payload = overviewResult.value;
        setOverview(ready(payload));
        if (payload.claims !== null) {
          setClaims((prev) =>
            isNewer(payload.claims_fetched_at, prev.fetchedAt)
              ? { status: "ready", claims: payload.claims, fetchedAt: payload.claims_fetched_at, error: null }
              : prev
          );
        }
      } else {
        setOverview((prev) => failed(describeError(overviewResult.reason), prev.data));
      }

      if (leadsResult.status === "fulfilled") {
        const payload = leadsResult.value;
        setLeads(ready(payload));
        indexEpochRef.current = -1;
        if (selectedRef.current === null) {
          const standing =
            overviewResult.status === "fulfilled" && overviewResult.value.claims !== null
              ? overviewResult.value.claims
              : claimsRef.current.claims;
          autoPickLead(payload, standing);
        }
        // Gently prefetch read-only details for held schemes so sidebar lanes
        // distinguish "Ready to draft" vs "Needs review" immediately (0 PBC units).
        const heldToPrefetch = payload.leads
          .filter((item) => item.held_entry_count > 0 && item.lead_id !== selectedRef.current)
          .slice(0, PREFETCH_HELD_READINGS_LIMIT)
          .map((item) => item.lead_id);
        if (heldToPrefetch.length > 0) {
          let cursor = 0;
          const worker = async () => {
            while (cursor < heldToPrefetch.length) {
              const id = heldToPrefetch[cursor];
              cursor += 1;
              try {
                const fetched = await getLeadDetail(ds, id);
                if (epochRef.current !== epoch) return;
                ingestDetail(fetched);
              } catch {
                // Non-fatal background classification prefetch
              }
            }
          };
          const count = Math.min(ENTRY_INDEX_CONCURRENCY, heldToPrefetch.length);
          for (let i = 0; i < count; i += 1) void worker();
        }
      } else {
        setLeads((prev) => failed(describeError(leadsResult.reason), prev.data));
      }
    },
    [autoPickLead, ingestDetail]
  );

  /** Switches dataset. Bumps the epoch first so in-flight responses for the old dataset are dropped. */
  const switchDataset = useCallback(
    (next: DatasetKey) => {
      if (next === datasetRef.current) return;
      epochRef.current += 1;
      datasetRef.current = next;
      selectedRef.current = null;
      autoPickedRef.current = null;
      indexEpochRef.current = -1;
      setDataset(next);
      setSelectedLeadId(null);
      setDetail(idle());
      setOverview(loading());
      setLeads(loading());
      setReadingUi(READING_IDLE);
      setClaims(CLAIMS_EMPTY);
      setEntryIndex(INDEX_EMPTY);
      setLeadClaims({});
      setLeadReadings({});
      void loadDataset(next, epochRef.current);
    },
    [loadDataset]
  );

  /** Reloads health, overview, the queue and the selected scheme. Visible data stays on screen. */
  const refreshAll = useCallback(() => {
    const epoch = epochRef.current;
    const ds = datasetRef.current;
    void loadHealth();
    void loadDataset(ds, epoch);
    if (selectedRef.current !== null) void loadLead(ds, selectedRef.current, epoch, true);
  }, [loadDataset, loadHealth, loadLead]);

  /** Re-reads `/overview` and the queue. */
  const refreshOverview = useCallback(() => {
    void loadDataset(datasetRef.current, epochRef.current);
  }, [loadDataset]);

  /**
   * "Refresh usage" on a delivery-unknown notice: re-reads `/overview` and reports the server
   * meter in the same toast. It never infers whether the lost request was charged.
   */
  const refreshUsage = useCallback(async () => {
    const epoch = epochRef.current;
    const ds = datasetRef.current;
    setPullNotice((prev) =>
      prev !== null && prev.needsReconcile ? { ...prev, title: "Refreshing usage…", detail: "", reconciling: true } : prev
    );
    setOverview((prev) => loading(prev.data));
    try {
      const payload = await getOverview(ds);
      if (epochRef.current !== epoch) return;
      setOverview(ready(payload));
      const units = payload.usage?.metered_units ?? null;
      setPullNotice((prev) => {
        if (prev === null || !prev.reconciling) return prev;
        if (units === null) {
          return {
            ...prev,
            reconciling: false,
            title: "Usage unknown.",
            detail: "The server did not report PBC usage. Try again before you pull.",
          };
        }
        const before = prev.unitsBefore ?? null;
        const change =
          before === null
            ? ""
            : units === before
              ? " No change since before the pull."
              : ` ${units - before > 0 ? "Up" : "Down"} from ${before} before the pull.`;
        return {
          ...prev,
          tone: "ok",
          reconciling: false,
          needsReconcile: false,
          title: "Usage refreshed.",
          detail: `${units} PBC unit${units === 1 ? "" : "s"} used.${change}`,
        };
      });
    } catch (err) {
      if (epochRef.current !== epoch) return;
      setOverview((prev) => failed(describeError(err), prev.data));
      setPullNotice((prev) =>
        prev !== null && prev.reconciling
          ? { ...prev, reconciling: false, title: "Usage refresh failed.", detail: `${describeError(err)}. Try again before you pull.` }
          : prev
      );
    }
  }, []);

  /** Fetches live standing claims from `GET /accusations`. */
  const refreshClaims = useCallback(async () => {
    const epoch = epochRef.current;
    const ds = datasetRef.current;
    setClaims((prev) => ({ ...prev, status: "loading", error: null }));
    try {
      const payload = await getAccusations(ds);
      if (epochRef.current !== epoch) return;
      setClaims({ status: "ready", claims: payload.claims, fetchedAt: payload.fetched_at, error: null });
    } catch (err) {
      if (epochRef.current !== epoch) return;
      setClaims((prev) => ({ ...prev, status: "error", error: describeError(err) }));
    }
  }, []);

  const runReadingFor = useCallback(
    async (ds: DatasetKey, leadId: string, epoch: number, force: boolean) => {
      const isActive = () => epochRef.current === epoch && selectedRef.current === leadId;
      if (isActive()) setReadingUi({ status: "loading", message: null });
      try {
        const reading = await postReading(ds, leadId, force);
        if (epochRef.current !== epoch) return;
        let fresh: LeadDetail | null = null;
        try {
          fresh = await getLeadDetail(ds, leadId);
        } catch {
          fresh = null;
        }
        if (epochRef.current !== epoch) return;
        if (fresh !== null) {
          const merged: LeadDetail = { ...fresh, reading };
          ingestDetail(merged);
          if (isActive()) setDetail(ready(merged));
        } else if (isActive()) {
          setDetail((prev) => (prev.data ? ready({ ...prev.data, reading }) : prev));
        }
        if (isActive()) setReadingUi(READING_IDLE);
      } catch (err) {
        if (!isActive()) return;
        const unavailable = (err instanceof ApiError && err.status === 503) || err instanceof TransportError;
        setReadingUi({ status: unavailable ? "unavailable" : "error", message: describeError(err) });
      }
    },
    [ingestDetail]
  );

  /** Runs or re-runs the Gemini reading for the selected scheme. Costs 0 PBC units. */
  const runReading = useCallback(
    (force: boolean) => {
      const leadId = selectedRef.current;
      if (leadId === null) return;
      void runReadingFor(datasetRef.current, leadId, epochRef.current, force);
    },
    [runReadingFor]
  );

  /**
   * Pulls or replays PBC documents for exactly one Entry number of the selected scheme,
   * then starts the reading when new documents arrived or no reading exists.
   */
  const pullEntry = useCallback(
    async (entryNumber: string) => {
      const leadId = selectedRef.current;
      if (leadId === null || pendingPullRef.current !== null) return;
      const epoch = epochRef.current;
      const ds = datasetRef.current;
      pendingPullRef.current = entryNumber;
      setPendingPull(entryNumber);
      setPullNotice(null);
      const unitsBefore = overviewRef.current.data?.usage?.metered_units ?? null;
      try {
        const response = await requestPbc(ds, { lead_id: leadId, transaction_id: entryNumber });
        setPullNotice(noticeFromResponse(ds, leadId, response));
        if (epochRef.current !== epoch) return;
        setOverview((prev) =>
          prev.data
            ? { ...prev, data: { ...prev.data, usage: response.usage, usage_fetched_at: response.usage_fetched_at } }
            : prev
        );
        ingestDetail(response.lead);
        if (selectedRef.current === leadId) setDetail(ready(response.lead));
        const hasDocuments = response.lead.documents.length > 0;
        if (hasDocuments && (response.outcome === "fetched" || response.lead.reading === null)) {
          void runReadingFor(ds, leadId, epoch, false);
        }
      } catch (err) {
        setPullNotice(noticeFromError(ds, leadId, entryNumber, err, unitsBefore));
      } finally {
        pendingPullRef.current = null;
        setPendingPull(null);
      }
    },
    [ingestDetail, runReadingFor]
  );

  const dismissPullNotice = useCallback(() => setPullNotice(null), []);

  /** Loads the Entry numbers of every scheme not yet indexed so the queue can search by Entry. */
  const ensureEntryIndex = useCallback(() => {
    const epoch = epochRef.current;
    const list = leadsRef.current.data;
    if (list === null || indexEpochRef.current === epoch) return;
    indexEpochRef.current = epoch;
    const ds = datasetRef.current;
    const known = entryIndexRef.current.byLead;
    const pending = [...list.leads, ...list.lookalikes].map((lead) => lead.lead_id).filter((id) => !(id in known));
    if (pending.length === 0) return;
    setEntryIndex((prev) => ({ ...prev, building: true, done: 0, total: pending.length }));

    let cursor = 0;
    const worker = async () => {
      while (cursor < pending.length) {
        const leadId = pending[cursor];
        cursor += 1;
        let entries: string[] | null = null;
        let leadClaimList: Claim[] | null = null;
        try {
          const lead = await getLeadDetail(ds, leadId);
          entries = lead.entries.map((entry) => entry.entry_number);
          leadClaimList = lead.claims;
        } catch {
          entries = null;
        }
        if (epochRef.current !== epoch) return;
        const found = entries;
        setEntryIndex((prev) => ({
          ...prev,
          byLead: found !== null ? { ...prev.byLead, [leadId]: found } : prev.byLead,
          done: prev.done + 1,
        }));
        if (leadClaimList !== null) {
          const claimList = leadClaimList;
          setLeadClaims((prev) => ({ ...prev, [leadId]: claimList }));
        }
      }
    };
    const workers = Array.from({ length: Math.min(ENTRY_INDEX_CONCURRENCY, pending.length) }, () => worker());
    void Promise.all(workers).then(() => {
      if (epochRef.current === epoch) setEntryIndex((prev) => ({ ...prev, building: false }));
    });
  }, []);

  // Lanes are known only roughly at load: readings and claims arrive later. While the selection
  // is still the automatic pick, move it when it drops below the topmost non-empty lane
  // (for example its reading shows a failed blocking check). An operator selection never moves.
  useEffect(() => {
    const list = leads.data;
    const picked = autoPickedRef.current;
    if (list === null || picked === null || picked !== selectedLeadId) return;
    const lanes = list.leads.map((lead) =>
      queueLane(lead, leadClaims[lead.lead_id], claims.claims, false, leadReadings[lead.lead_id] ?? null)
    );
    const pickedIndex = list.leads.findIndex((lead) => lead.lead_id === picked);
    if (pickedIndex < 0 || lanes.length === 0) return;
    const topRank = Math.min(...lanes.map((lane) => QUEUE_LANE_ORDER.indexOf(lane)));
    if (QUEUE_LANE_ORDER.indexOf(lanes[pickedIndex]) > topRank) autoPickLead(list, claims.claims);
  }, [autoPickLead, claims.claims, leadClaims, leadReadings, leads.data, selectedLeadId]);

  useEffect(() => {
    void loadHealth();
    void loadDataset(datasetRef.current, epochRef.current);
    const timer = window.setInterval(() => void loadHealth(), HEALTH_POLL_MS);
    return () => window.clearInterval(timer);
  }, [loadDataset, loadHealth]);

  return {
    dataset,
    health,
    overview,
    leads,
    selectedLeadId,
    detail,
    pendingPull,
    pullNotice,
    readingUi,
    claims,
    entryIndex,
    leadClaims,
    leadReadings,
    switchDataset,
    selectLead,
    refreshAll,
    refreshOverview,
    refreshUsage,
    refreshClaims,
    runReading,
    pullEntry,
    dismissPullNotice,
    ensureEntryIndex,
  };
}

export type Workbench = ReturnType<typeof useWorkbench>;
