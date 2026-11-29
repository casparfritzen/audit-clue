/**
 * Single source for semantic status rendering (v7 soft-pill + segment-bar palette).
 * Every status maps to a tone, a glyph, a human label, and bar/pill classes so color
 * never carries meaning alone.
 */
import {
  Ban,
  Check,
  Circle,
  CircleCheck,
  CircleHelp,
  CircleMinus,
  CircleSlash,
  CircleX,
  Clock,
  FileText,
  Inbox,
  Minus,
  ScanLine,
  TriangleAlert,
  UserRound,
  X,
  type LucideIcon,
} from "lucide-react";
import type {
  CheckStatus,
  ClaimStatus,
  PullState,
  QuoteSupports,
  QuoteVerified,
  ReceiptOutcome,
} from "../types/contract";

export type Tone = "ok" | "bad" | "warn" | "mute";

export interface Semantic {
  tone: Tone;
  Icon: LucideIcon;
  label: string;
}

/** Soft-tinted rounded status pill classes matching v7 (`#E6F4EA`, `#FCE8E8`, `#FAF0DA`, `#EFEFEC`). */
export const TONE_BADGE: Record<Tone, string> = {
  ok: "bg-ok-bg text-ok",
  bad: "bg-bad-bg text-bad",
  warn: "bg-warn-bg text-warn",
  mute: "bg-mute-bg text-mute",
};

/** Text color classes for bare glyphs and labels. */
export const TONE_TEXT: Record<Tone, string> = {
  ok: "text-ok",
  bad: "text-bad",
  warn: "text-warn",
  mute: "text-mute",
};

/** Bar segment fill colors for check group progress strips. */
export const TONE_BAR: Record<Tone, string> = {
  ok: "bg-ok-bar",
  bad: "bg-bad-bar",
  warn: "bg-warn-bar",
  mute: "bg-mute-bar",
};

export const CHECK_STATUS: Record<CheckStatus, Semantic> = {
  pass: { tone: "ok", Icon: Check, label: "Passed" },
  fail: { tone: "bad", Icon: X, label: "Failed" },
  warn: { tone: "warn", Icon: Minus, label: "Warning" },
  unknown: { tone: "mute", Icon: CircleHelp, label: "Unknown" },
};

export const QUOTE_VERIFIED: Record<QuoteVerified, Semantic> = {
  text_match: { tone: "ok", Icon: Check, label: "Located" },
  model_read_image: { tone: "warn", Icon: ScanLine, label: "Read from scan" },
  not_found: { tone: "bad", Icon: TriangleAlert, label: "Not found" },
};

export const QUOTE_SUPPORTS: Record<QuoteSupports, string> = {
  actor: "supports actor",
  scheme: "supports scheme",
  innocent: "supports innocent reading",
};

export const RECEIPT_OUTCOME: Record<ReceiptOutcome, Semantic> = {
  correct: { tone: "ok", Icon: CircleCheck, label: "Correct" },
  wrong: { tone: "bad", Icon: CircleX, label: "Wrong" },
  recorded: { tone: "warn", Icon: Clock, label: "Recorded" },
  rejected: { tone: "bad", Icon: Ban, label: "Rejected" },
  delivery_unknown: { tone: "warn", Icon: CircleHelp, label: "Delivery unknown" },
  not_sent: { tone: "mute", Icon: CircleMinus, label: "Not sent" },
};

export const CLAIM_STATUS: Record<ClaimStatus, Semantic> = {
  correct: { tone: "ok", Icon: CircleCheck, label: "Correct" },
  wrong: { tone: "bad", Icon: CircleX, label: "Wrong" },
  recorded: { tone: "warn", Icon: Clock, label: "Recorded" },
  withdrawn: { tone: "mute", Icon: CircleMinus, label: "Withdrawn" },
};

export const PULL_STATE: Record<PullState, Semantic> = {
  not_pulled: { tone: "mute", Icon: Circle, label: "Not pulled" },
  held: { tone: "ok", Icon: CircleCheck, label: "Held" },
  no_evidence: { tone: "mute", Icon: CircleSlash, label: "No evidence" },
  unavailable: { tone: "warn", Icon: TriangleAlert, label: "Unavailable" },
};

/** Queue state chips. `in_tray`, `correct` and `wrong` are derived in `utils/leadState.ts`. */
export type QueueChip =
  | "no_docs"
  | "docs_held"
  | "actor_named"
  | "in_tray"
  | "accused"
  | "correct"
  | "wrong"
  | "lookalike";

export const QUEUE_CHIP: Record<QueueChip, Semantic> = {
  no_docs: { tone: "mute", Icon: Circle, label: "No documents" },
  docs_held: { tone: "mute", Icon: FileText, label: "Documents held" },
  actor_named: { tone: "warn", Icon: UserRound, label: "Actor proven" },
  in_tray: { tone: "warn", Icon: Inbox, label: "In tray" },
  accused: { tone: "warn", Icon: Clock, label: "Accused" },
  correct: { tone: "ok", Icon: CircleCheck, label: "Correct" },
  wrong: { tone: "bad", Icon: CircleX, label: "Wrong" },
  lookalike: { tone: "mute", Icon: CircleSlash, label: "Look-alike" },
};
