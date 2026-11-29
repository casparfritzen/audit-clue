/**
 * Derives the queue state chip and search text for a scheme.
 * The server `state` stays authoritative. The UI adds only `in tray` (a local draft exists)
 * and `correct` / `wrong` (the status of a standing claim on an accused scheme).
 */
import type { Claim, LeadSummary } from "../types/contract";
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
