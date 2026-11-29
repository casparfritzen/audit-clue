/**
 * Accusation draft rules from ui-spec.md section 3.6.
 * Drafting unlocks only on documentary proof. A failed blocking check never hides the draft
 * action; it forces an explicit operator override instead.
 */
import { BLOCKING_CHECKS, CHECK_ORDER, DRAFT_LIMITS } from "../config";
import type { CheckCode, Reading, ReadingCheck } from "../types/contract";

export interface DraftEligibility {
  eligible: boolean;
  /** Conditions that are not met, in plain words. Empty when eligible. */
  unmet: string[];
  /** Blocking checks with status `fail`. Each needs an operator override. */
  blocking: ReadingCheck[];
}

export interface OrderedCheck extends ReadingCheck {
  /** False when the server response did not include this check. */
  reported: boolean;
}

/** Returns all nine checks in the fixed order. A check the server omitted renders as `unknown`. */
export function orderedChecks(reading: Reading): OrderedCheck[] {
  const byCode = new Map<CheckCode, ReadingCheck>();
  for (const check of reading.checks) byCode.set(check.code, check);
  return CHECK_ORDER.map((code) => {
    const check = byCode.get(code);
    return check
      ? { ...check, reported: true }
      : { code, status: "unknown", detail: "Not reported by the server.", source: null, reported: false };
  });
}

/** Blocking checks (`ACTOR_IN_DOCUMENTS`, `POLICY_OR_DELEGATION`, `DISCLOSURE`, `ALREADY_CLAIMED`) that failed. */
export function failedBlockingChecks(reading: Reading | null): ReadingCheck[] {
  if (reading === null) return [];
  return reading.checks.filter((check) => BLOCKING_CHECKS.includes(check.code) && check.status === "fail");
}

/**
 * Evaluates the three unlock conditions for `[Draft Accusation]`:
 * a named actor, at least one located actor quote, and `DOCS_HELD` = pass.
 */
export function evaluateDraft(reading: Reading | null): DraftEligibility {
  if (reading === null) {
    return { eligible: false, unmet: ["No reading yet"], blocking: [] };
  }
  const unmet: string[] = [];
  if (reading.named_actor === null) unmet.push("Reading names no actor");
  const hasActorQuote = reading.quotes.some((quote) => quote.supports === "actor" && quote.verified !== "not_found");
  if (!hasActorQuote) unmet.push("No located quote supports the actor");
  const docsHeld = reading.checks.find((check) => check.code === "DOCS_HELD");
  if (docsHeld?.status !== "pass") unmet.push("DOCS_HELD is not pass");
  return { eligible: unmet.length === 0, unmet, blocking: failedBlockingChecks(reading) };
}

export type ReasoningState = "short" | "ok" | "long";

/** Validates reasoning length against the 50..4000 character contract bound (trimmed). */
export function reasoningState(text: string): { length: number; state: ReasoningState } {
  const length = text.trim().length;
  if (length < DRAFT_LIMITS.reasoningMin) return { length, state: "short" };
  if (length > DRAFT_LIMITS.reasoningMax) return { length, state: "long" };
  return { length, state: "ok" };
}
