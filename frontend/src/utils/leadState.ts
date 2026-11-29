/**
 * Derives the queue state chip and search text for a scheme.
 * The server `state` stays authoritative. The UI adds only `in tray` (a local draft exists)
 * and `correct` / `wrong` (the status of a standing claim on an accused scheme).
 */
import type { Claim, LeadSummary, LeadsResponse, Reading } from "../types/contract";
import { failedBlockingChecks } from "./draftRules";
import type { QueueChip } from "./semantics";

/** Picks the claim that decides the chip of an accused scheme. Withdrawn claims are ignored. */
function decidingClaim(lead: LeadSummary, leadClaims: Claim[] | undefined, standing: Claim[] | null): Claim | null {
  const live = (claims: Claim[]) => claims.filter((claim) => claim.status !== "withdrawn");
  if (leadClaims && leadClaims.length > 0) {
    const own = live(leadClaims);
    return own.find((claim) => claim.status !== "recorded") ?? own[0] ?? null;
  }
  const actor = lead.named_actor;
  if (actor === null || standing === null) return null;
  return live(standing).find((claim) => claim.employee_id === actor.employee_id) ?? null;
}

/**
 * Returns the chip for one queue card.
 * @param leadClaims Claims from the scheme's own detail bundle, when it has been loaded.
 * @param standing All standing claims of the dataset, or null when unknown.
 * @param inTray True when a local draft for this scheme waits in the sign-off tray.
 */
export function deriveQueueChip(
  lead: LeadSummary,
  leadClaims: Claim[] | undefined,
  standing: Claim[] | null,
  inTray: boolean
): QueueChip {
  if (lead.state === "lookalike") return "lookalike";
  if (lead.state === "accused") {
    const claim = decidingClaim(lead, leadClaims, standing);
    if (claim?.status === "correct") return "correct";
    if (claim?.status === "wrong") return "wrong";
    return "accused";
  }
  if (inTray) return "in_tray";
  return lead.state;
}

/** Lower-case haystack for queue search: title, entity, people, IDs and known Entry numbers. */
export function leadSearchText(lead: LeadSummary, entryNumbers: string[] | undefined): string {
  const parts: string[] = [lead.title, lead.lead_id, lead.entity.name ?? "", lead.entity.id ?? "", ...lead.typologies];
  for (const actor of lead.ledger_actors) parts.push(actor.name, actor.employee_id);
  if (lead.named_actor) parts.push(lead.named_actor.name, lead.named_actor.employee_id);
  if (entryNumbers) parts.push(...entryNumbers);
  return parts.join(" \n ").toLowerCase();
}

/** Sidebar lane of a non-lookalike scheme. */
export type QueueLane = "ready" | "review" | "docs" | "sent";

/** Lane order from top to bottom of the sidebar. */
export const QUEUE_LANE_ORDER: readonly QueueLane[] = ["ready", "review", "docs", "sent"];

/**
 * Classifies a non-lookalike scheme into one of the four sidebar lanes.
 * Same rule as `laneForLead` in `components/SchemeQueue.tsx`; keep the two in step.
 */
export function queueLane(
  lead: LeadSummary,
  leadClaimList: Claim[] | undefined,
  standingClaims: Claim[] | null,
  inTray: boolean,
  reading: Reading | null
): QueueLane {
  const chip = deriveQueueChip(lead, leadClaimList, standingClaims, inTray);
  if (chip === "accused" || chip === "correct" || chip === "wrong") return "sent";
  if (failedBlockingChecks(reading).length > 0) return "review";
  if (lead.named_actor !== null) return "ready";
  return "docs";
}

/**
 * Returns the first row the sidebar shows: the first scheme of the topmost non-empty lane,
 * in server order inside the lane. Falls back to the first lookalike when no scheme exists.
 * The tray flag is not needed: it changes the chip only, never the lane.
 */
export function firstQueueLead(
  list: LeadsResponse,
  standingClaims: Claim[] | null,
  leadClaims: Record<string, Claim[]>,
  leadReadings: Record<string, Reading | null>
): LeadSummary | null {
  let best: LeadSummary | null = null;
  let bestRank = QUEUE_LANE_ORDER.length;
  for (const lead of list.leads) {
    const lane = queueLane(lead, leadClaims[lead.lead_id], standingClaims, false, leadReadings[lead.lead_id] ?? null);
    const rank = QUEUE_LANE_ORDER.indexOf(lane);
    if (rank < bestRank) {
      best = lead;
      bestRank = rank;
      if (rank === 0) break;
    }
  }
  return best ?? list.lookalikes[0] ?? null;
}
