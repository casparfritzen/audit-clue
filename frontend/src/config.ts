/**
 * Central frontend configuration: API origin, request timeouts, contract bounds, check groupings,
 * and layout constants. Components import limits from here and never hardcode them.
 */
import type { CheckCode, DatasetKey } from "./types/contract";

const envApiBase = import.meta.env.VITE_API_BASE?.trim();

/** FastAPI origin. Defaults to same-origin (`""`) so `/api` routes work via Vite dev/preview or reverse proxy. */
export const API_BASE: string =
  envApiBase && envApiBase.length > 0 ? envApiBase.replace(/\/+$/, "") : "";

/** True in `vite dev` with `VITE_MOCK=1`, or during staged War-Room preview builds. Always false in normal `vite build`. */
export const MOCK_ENABLED: boolean =
  (import.meta.env.DEV && import.meta.env.VITE_MOCK === "1") ||
  import.meta.env.VITE_WARROOM_PREVIEW === "1";

export const DATASETS: readonly DatasetKey[] = ["practice", "final"];
export const DEFAULT_DATASET: DatasetKey = "practice";
export const DATASET_LABELS: Record<DatasetKey, string> = { practice: "Practice", final: "Final" };
export const DATASET_COMPANIES: Record<DatasetKey, string> = {
  practice: "Anron Manufacturing, Inc.",
  final: "Final company",
};

/** Request timeouts in milliseconds. Metered and write calls use the 90 s contract timeout. */
export const TIMEOUTS_MS = {
  health: 6_000,
  read: 15_000,
  pbcRequest: 90_000,
  reading: 120_000,
  start2fa: 30_000,
  confirm: 90_000,
} as const;

/** Interval for the background `/api/health` refresh. */
export const HEALTH_POLL_MS = 60_000;

/** Bounds from CONTRACT.md section 4.9. */
export const DRAFT_LIMITS = {
  maxDrafts: 10,
  reasoningMin: 50,
  reasoningMax: 4000,
  maxEntries: 100,
  maxDocuments: 20,
} as const;

export const OTP_LENGTH = 6;

/** Zoom steps for exhibits (text, tables, and raster pages). `1` is 100%. */
export const ZOOM_LEVELS: readonly number[] = [0.75, 0.9, 1, 1.25, 1.5, 2];
export const DEFAULT_ZOOM = 1;

/** Resizable sidebar bounds in pixels (calibrated for 100% browser zoom). */
export const SIDEBAR_BOUNDS = {
  min: 196,
  max: 360,
  defaultWidth: 228,
} as const;

/** Exhibit letter markers assigned in order to held documents. */
export const EXHIBIT_LETTERS = "ABCDEFGHIJKLMNOPQRSTUVWXYZ";

/** Parallel lead-detail requests used to build the Entry-number search index. */
export const ENTRY_INDEX_CONCURRENCY = 4;

/** Maximum held schemes prefetched on dataset load to classify sidebar lanes accurately. */
export const PREFETCH_HELD_READINGS_LIMIT = 16;

/** Minimum consecutive digits in a search query that trigger the Entry-number index. */
export const ENTRY_SEARCH_MIN_DIGITS = 3;

/** Fixed render order of the nine deterministic server checks. */
export const CHECK_ORDER: readonly CheckCode[] = [
  "ACTOR_IN_DIRECTORY",
  "ACTOR_IN_DOCUMENTS",
  "ACTOR_NOT_ONLY_LEDGER",
  "DISCLOSURE",
  "POLICY_OR_DELEGATION",
  "ENABLING_RIGHT",
  "REVERSED_IN_LEDGER",
  "DOCS_HELD",
  "ALREADY_CLAIMED",
];

/** Plain-language question each check answers. */
export const CHECK_LABELS: Record<CheckCode, string> = {
  ACTOR_IN_DIRECTORY: "Actor is one staff-directory row",
  ACTOR_IN_DOCUMENTS: "Actor has an active role in held documents",
  ACTOR_NOT_ONLY_LEDGER: "Actor is not named by the ledger alone",
  DISCLOSURE: "No dated disclosure clears it",
  POLICY_OR_DELEGATION: "No policy or delegation exempts it",
  ENABLING_RIGHT: "Actor held the enabling right",
  REVERSED_IN_LEDGER: "Not voided or reversed in ledger",
  DOCS_HELD: "Held documents back the entries",
  ALREADY_CLAIMED: "No standing claim duplicates it",
};

/** Logical groups rendered in the checks table. */
export interface CheckGroupDef {
  key: "attr" | "exempt" | "ledger";
  label: string;
  codes: readonly CheckCode[];
}

export const CHECK_GROUPS: readonly CheckGroupDef[] = [
  { key: "attr", label: "Attribution", codes: ["ACTOR_IN_DIRECTORY", "ACTOR_IN_DOCUMENTS", "ACTOR_NOT_ONLY_LEDGER"] },
  { key: "exempt", label: "Exemptions", codes: ["DISCLOSURE", "POLICY_OR_DELEGATION", "ENABLING_RIGHT"] },
  { key: "ledger", label: "Ledger and evidence", codes: ["REVERSED_IN_LEDGER", "DOCS_HELD", "ALREADY_CLAIMED"] },
];

/** A `fail` on any of these shows the red warning and needs an explicit operator override. */
export const BLOCKING_CHECKS: readonly CheckCode[] = [
  "ACTOR_IN_DOCUMENTS",
  "POLICY_OR_DELEGATION",
  "DISCLOSURE",
  "ALREADY_CLAIMED",
];
