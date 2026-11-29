/**
 * DEV-ONLY mock adapter for standalone UI work (`VITE_MOCK=1 pnpm dev`).
 *
 * `client.ts` imports this file only behind `import.meta.env.DEV && VITE_MOCK === "1"`, so
 * `vite build` drops it and no fixture reaches `dist/`. It answers the exact routes and status
 * codes of CONTRACT.md section 4 from in-memory state that resets on page reload.
 *
 * Fixtures follow `docs/PRACTICE_FINDINGS.md` (Anron Manufacturing, Inc.):
 *   L-a91c4e02  Held and attributed. Ledger names Mei P. Hartson (#612422); held documents
 *               prove Callum E. Northwood (#685615). One CSV, two HTML and one PDF document
 *               exercise all three viewer kinds.
 *   L-b40f19d3  No documents yet (synthetic cut-off scheme built from real document types).
 *               GJ-2025-0041872 -> fetched, 1 unit, reading names an actor.
 *               GJ-2025-0041903 -> fetched, then the reading answers 503 once.
 *               GJ-2025-0041911 -> no_evidence.   GJ-2026-0000316 -> unavailable.
 *               GJ-2026-0000342 -> 504 delivery_unknown (the mock meter still rises by 1).
 *   L-c82e7a11  Passive shareholder trap (Omar V. Aldson): ACTOR_IN_DOCUMENTS = fail.
 *   L-d53a90f8  Policy exemption trap (Leslie K. Dunman): POLICY_OR_DELEGATION = fail.
 *               The first forced re-read answers 503.
 *   L-e11b20c4  Look-alike cleared by disclosures/all.csv.
 *
 * 2FA behavior: passphrase "wrong" -> 401, "locked" -> 403, any other text -> 200 (sandbox).
 * OTP "000000" -> not verified, "999999" -> delivery_unknown, "888888" -> rejected, any other
 * six digits -> correct or wrong (Practice) or recorded (Final).
 * Final runs with PBC locked and accusations open, so replay-at-0-units can be checked.
 * Employee numbers other than 612422 and 685615 are placeholders.
 */
import type {
  AccusationDraft,
  Claim,
  DatasetKey,
  DocMeta,
  DocView,
  DraftFieldError,
  HealthResponse,
  LeadDetail,
  LeadEntry,
  LeadSummary,
  LedgerActor,
  PbcUnavailable,
  Person,
  Reading,
  ReadingCheck,
  Receipt,
  ReceiptOutcome,
} from "../types/contract";
import type { Transport, TransportRequest, TransportResponse } from "./transport";

/* ------------------------------------------------------------------ helpers */

const LATENCY_MS = { read: 220, pull: 900, reading: 1100, twoFactor: 600 } as const;
const OTP_TTL_MS = 5 * 60_000;
const MOCK_MODEL = "gemini-4-neon";
const MOCK_PROMPT_VERSION = "pbc-reading-v3";

interface MockDoc {
  meta: DocMeta;
  view: DocView;
}

interface PendingReading {
  reading: Reading;
  attributed: Person | null;
  failuresLeft: number;
}

interface PullScript {
  outcome: "fetched" | "no_evidence" | "unavailable" | "delivery_unknown";
  unitsCharged: number;
  docs: MockDoc[];
  unavailable: PbcUnavailable[];
  after: PendingReading | null;
}

interface MockScheme {
  detail: LeadDetail;
  pulls: Record<string, PullScript>;
  pendingReading: PendingReading | null;
  forcedRereadFailures: number;
  practiceOutcome: "correct" | "wrong";
}

interface MockDataset {
  schemes: Map<string, MockScheme>;
  docs: Map<string, MockDoc>;
  meteredUnits: number;
  claims: Claim[];
  pending2fa: Map<string, { drafts: AccusationDraft[]; expiresAt: number }>;
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function clone<T>(value: T): T {
  return structuredClone(value);
}

function sleep(ms: number): Promise<void> {
  return new Promise((resolve) => window.setTimeout(resolve, ms));
}

function nowIso(): string {
  return new Date().toISOString();
}

function minutesAgo(minutes: number): string {
  return new Date(Date.now() - minutes * 60_000).toISOString();
}

/** Deterministic 64-hex stand-in for a SHA-256 digest. */
function fakeDigest(seed: string): string {
  let hash = 2166136261;
  let out = "";
  for (let round = 0; round < 8; round += 1) {
    for (let i = 0; i < seed.length; i += 1) {
      hash ^= seed.charCodeAt(i) + round;
      hash = Math.imul(hash, 16777619);
    }
    out += (hash >>> 0).toString(16).padStart(8, "0");
  }
  return out;
}

function docId(filename: string): string {
  return `pbc-${fakeDigest(filename).slice(0, 10)}`;
}

function makeDoc(entryNumber: string, filename: string, contentType: string, view: DocView): MockDoc {
  return {
    meta: {
      document_id: docId(filename),
      entry_number: entryNumber,
      filename,
      content_type: contentType,
      sha256: fakeDigest(`${filename}|${entryNumber}`),
    },
    view,
  };
}

function check(code: ReadingCheck["code"], status: ReadingCheck["status"], detail: string, source: string | null): ReadingCheck {
  return { code, status, detail, source };
}

function xml(text: string): string {
  return text.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
}

interface ScanTextLine {
  text: string;
  size?: number;
  bold?: boolean;
  gap?: number;
  handwritten?: boolean;
}

/** Draws a paper-like page as an inline SVG image so the raster viewer can be checked offline. */
function scanPage(lines: ScanTextLine[]): string {
  let y = 96;
  const body = lines
    .map((line) => {
      const size = line.size ?? 22;
      y += (line.gap ?? 0) + size + 16;
      const family = line.handwritten ? "'Bradley Hand','Segoe Script',cursive" : "'Courier New',monospace";
      const fill = line.handwritten ? "#1a2f6b" : "#1c1c1c";
      return `<text x="88" y="${y}" font-size="${size}" font-weight="${line.bold ? 700 : 400}" font-family="${family}" fill="${fill}">${xml(line.text)}</text>`;
    })
    .join("");
  const svg =
    `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 850 1100" width="850" height="1100">` +
    `<rect width="850" height="1100" fill="#ebe8df"/>` +
    `<g transform="rotate(-0.6 425 550)"><rect x="36" y="36" width="778" height="1028" fill="#fffdf7" stroke="#cfcabb"/>${body}</g>` +
    `</svg>`;
  return `data:image/svg+xml;charset=utf-8,${encodeURIComponent(svg)}`;
}

/* ------------------------------------------------------------------- people */

function person(name: string, employeeId: string, title: string, department: string): Person {
  return { person_id: `P-${employeeId.slice(-4)}`, employee_id: employeeId, name, title, department };
}

function ledgerActor(who: Person, role: LedgerActor["ledger_role"]): LedgerActor {
  return { ...who, ledger_role: role };
}

const HARTSON = person("Mei P. Hartson", "612422", "AP Specialist", "Finance");
const NORTHWOOD = person("Callum E. Northwood", "685615", "Production Dept Manager", "Production");
const MERWELL = person("Clara Merwell", "640118", "AP Supervisor", "Finance");
const WINWOOD = person("Laura Winwood", "655902", "AR Clerk", "Finance");
const BLACKWICK = person("Aisha Blackwick", "671344", "GL Accountant", "Finance");
const KESTRELL = person("Dario F. Kestrell", "577340", "Regional Sales Manager", "Sales");
const MERCOMBE = person("Kofi Mercombe", "623871", "AP Clerk", "Finance");
const HALWORTH = person("Cyrus Halworth", "608455", "Finance Manager", "Finance");
const ALDSON = person("Omar V. Aldson", "447193", "Machine Operator", "Production");
const LANGWELL = person("Aisha A. Langwell", "512960", "Maintenance Manager", "Maintenance");
const DUNMAN = person("Leslie K. Dunman", "530284", "Field Service Engineer", "Service");
const BRENMOOR = person("Hollis T. Brenmoor", "519306", "Service Manager", "Service");
const OAKLEY = person("Kenji D. Oakley", "541077", "Field Service Engineer", "Service");

const DIRECTORY: Person[] = [
  HARTSON, NORTHWOOD, MERWELL, WINWOOD, BLACKWICK, KESTRELL, MERCOMBE,
  HALWORTH, ALDSON, LANGWELL, DUNMAN, BRENMOOR, OAKLEY,
];

const CHANGE_HISTORY_COLUMNS = ["Changed at", "Changed by", "Record", "Field", "Old value", "New value"];

function entry(
  entryNumber: string,
  postingDate: string,
  source: string,
  documentNumber: string,
  memo: string,
  amount: number,
  preparer: Person,
  approver: Person,
  diagnostic = false
): LeadEntry {
  return {
    entry_number: entryNumber,
    posting_date: postingDate,
    source,
    document_number: documentNumber,
    memo,
    amount,
    preparer: preparer.name,
    approver: approver.name,
    diagnostic,
    pull: "not_pulled",
    document_ids: [],
  };
}

/** Marks entries as held and returns the finished scheme with its documents attached. */
function withHeldDocs(detail: LeadDetail, docs: MockDoc[]): LeadDetail {
  for (const doc of docs) {
    const target = detail.entries.find((item) => item.entry_number === doc.meta.entry_number);
    if (target) {
      target.pull = "held";
      target.document_ids.push(doc.meta.document_id);
    }
  }
  detail.documents = docs.map((doc) => doc.meta);
  detail.held_entry_count = detail.entries.filter((item) => item.pull === "held").length;
  return detail;
}

/* ------------------------------------------------ scheme 1: Northwood (held) */

function buildNorthwood(dataset: DatasetKey): { scheme: MockScheme; docs: MockDoc[] } {
  const entryNumber = "GJ-2025-0033450";
  const changeHistory = makeDoc(entryNumber, "entry_change_history-33450.csv", "text/csv", {
    kind: "table",
    meta: [
      ["Document", "Entry change history"],
      ["Entry number", entryNumber],
      ["Supplier", "Vexford Security LLC (SUP-00418)"],
      ["Supplier onboarded by", "Clara Merwell (640118) on 2019-02-11"],
    ],
    columns: CHANGE_HISTORY_COLUMNS,
    rows: [
      ["2025-11-12 16:42", "Callum E. Northwood (685615)", "Supplier SUP-00418", "Remittance account", "ACCT-330918847720", "ACCT-785719231206"],
      ["2025-11-12 16:44", "Callum E. Northwood (685615)", "Supplier SUP-00418", "Bank notice on file", "(none)", "bank_notice-33450.pdf"],
      ["2025-11-14 09:07", "Mei P. Hartson (612422)", "Invoice IN846823", "Status", "Received", "Approved for payment"],
      ["2025-11-14 09:08", "Mei P. Hartson (612422)", "Invoice IN846823", "Duplicate check", "Flag: PO-65428 already billed", "Override: reissued invoice"],
      ["2025-11-17 11:30", "System", "Payment WT-118204", "Beneficiary account", "", "ACCT-785719231206"],
    ],
    truncated: false,
  });
  const correspondence = makeDoc(entryNumber, "entry_correspondence-33450.html", "text/html", {
    kind: "text",
    blocks: [
      { type: "p", text: "Mail archive search — Entry GJ-2025-0033450 — 2 messages" },
      { type: "row", cells: ["From", "Callum E. Northwood (Person ID P-5615)"] },
      { type: "row", cells: ["To", "Mei P. Hartson (Person ID P-2422)"] },
      { type: "row", cells: ["Sent", "2025-11-13 17:58"] },
      { type: "row", cells: ["Subject", "Vexford reissued invoice — please pay this week"] },
      {
        type: "p",
        text: "Mei, Vexford changed banks and reissued their October invoice under a new number. Please process the reissued invoice IN846823 against PO-65428 today so they are paid before the weekend.",
      },
      {
        type: "p",
        text: "The system will flag it as a duplicate of the old number. It is the same service, so override the check. I already sent the bank notice to supplier maintenance.",
      },
      { type: "p", text: "Thanks, Callum" },
      { type: "row", cells: ["From", "Mei P. Hartson (Person ID P-2422)"] },
      { type: "row", cells: ["To", "Callum E. Northwood (Person ID P-5615)"] },
      { type: "row", cells: ["Sent", "2025-11-14 09:11"] },
      { type: "row", cells: ["Subject", "RE: Vexford reissued invoice — please pay this week"] },
      { type: "p", text: "Done. IN846823 is approved and goes out with Monday's wire run." },
    ],
  });
  const accountHolder = makeDoc(entryNumber, "account_holder-ACCT-785719231206.html", "text/html", {
    kind: "text",
    blocks: [
      { type: "p", text: "Account holder confirmation" },
      { type: "row", cells: ["Account", "ACCT-785719231206"] },
      { type: "row", cells: ["Account holder", "Maria A. Weswell"] },
      { type: "row", cells: ["Holder type", "Individual"] },
      { type: "row", cells: ["Opened", "2025-10-30"] },
      { type: "p", text: "This is a personal account. It is not held by Vexford Security LLC." },
    ],
  });
  const bankNotice = makeDoc(entryNumber, "bank_notice-33450.pdf", "application/pdf", {
    kind: "image",
    pages: [
      scanPage([
        { text: "VEXFORD SECURITY LLC", size: 30, bold: true },
        { text: "Notice of change of bank details", size: 24, gap: 8 },
        { text: "Date: 12 November 2025", gap: 28 },
        { text: "To: Anron Manufacturing, Inc." },
        { text: "    Supplier Maintenance" },
        { text: "Please update our remittance account to", gap: 28 },
        { text: "ACCT-785719231206 effective immediately.", bold: true },
        { text: "All future payments, including invoice", gap: 20 },
        { text: "IN846823, go to the new account." },
        { text: "Authorised signatory", gap: 90 },
        { text: "(signature illegible)", handwritten: true, size: 26 },
      ]),
      scanPage([
        { text: "INTERNAL SUBMISSION COVER SHEET", size: 26, bold: true },
        { text: "Document: supplier bank notice", gap: 28 },
        { text: "Supplier: SUP-00418 Vexford Security LLC" },
        { text: "Submitted by: C. Northwood, Production", gap: 24, bold: true },
        { text: "Employee no: 685615" },
        { text: "Received: 12 Nov 2025 16:40" },
        { text: "urgent - pls update today  CN", handwritten: true, size: 30, gap: 60 },
      ]),
    ],
    text: [
      "VEXFORD SECURITY LLC",
      "Notice of change of bank details",
      "Date: 12 November 2025",
      "To: Anron Manufacturing, Inc. — Supplier Maintenance",
      "Please update our remittance account to ACCT-785719231206 effective immediately.",
      "All future payments, including invoice IN846823, go to the new account.",
      "[Page 2 is a scanned cover sheet without a text layer.]",
    ].join("\n"),
  });
  const docs = [changeHistory, correspondence, accountHolder, bankNotice];

  const reading: Reading = {
    model: MOCK_MODEL,
    prompt_version: MOCK_PROMPT_VERSION,
    read_at: minutesAgo(41),
    cached: true,
    named_actor: NORTHWOOD,
    quotes: [
      { document_id: changeHistory.meta.document_id, text: "Callum E. Northwood (685615)", supports: "actor", verified: "text_match" },
      {
        document_id: correspondence.meta.document_id,
        text: "Please process the reissued invoice IN846823 against PO-65428 today",
        supports: "actor",
        verified: "text_match",
      },
      { document_id: bankNotice.meta.document_id, text: "Submitted by: C. Northwood, Production", supports: "actor", verified: "model_read_image" },
      { document_id: accountHolder.meta.document_id, text: "Maria A. Weswell", supports: "scheme", verified: "text_match" },
      {
        document_id: bankNotice.meta.document_id,
        text: "Please update our remittance account to ACCT-785719231206 effective immediately.",
        supports: "scheme",
        verified: "text_match",
      },
      { document_id: correspondence.meta.document_id, text: "approved by the CFO as a one-off exception", supports: "innocent", verified: "not_found" },
    ],
    checks: [
      check("ACTOR_IN_DIRECTORY", "pass", "Callum E. Northwood resolves to 1 row: Employee no 685615, Production Dept Manager.", "records/company/staff-directory.csv"),
      check("ACTOR_IN_DOCUMENTS", "pass", "Change-history actor on the remittance account and email author who asked AP to pay IN846823.", "entry_change_history-33450.csv"),
      check("ACTOR_NOT_ONLY_LEDGER", "pass", "Ledger Preparer is Mei P. Hartson (612422). Northwood appears in held documents only.", `ledger ${entryNumber}`),
      check("DISCLOSURE", "pass", "No disclosure by Northwood for SUP-00418 was filed on or before 11/14/2025.", "records/disclosures/all.csv"),
      check("POLICY_OR_DELEGATION", "pass", "No delegation to Northwood covers supplier bank changes on 11/12/2025. No policy exemption applies.", "records/delegations/all.csv"),
      check("ENABLING_RIGHT", "warn", "Production Dept Manager holds no supplier-master right. The change entered through a submitted bank notice.", "records/company/access-rights.csv"),
      check("REVERSED_IN_LEDGER", "pass", `No void or reversal pair exists for ${entryNumber}.`, `ledger ${entryNumber}`),
      check("DOCS_HELD", "pass", `4 held Cortea documents for ${entryNumber}.`, `raw_data/pbc_cache/${dataset}/`),
      check("ALREADY_CLAIMED", "pass", "No standing claim names employee 685615.", `GET /api/${dataset}/accuse`),
    ],
    draft_reasoning:
      `Callum E. Northwood (Employee no 685615, Production Dept Manager; records/company/staff-directory.csv) changed the remittance account of Vexford Security LLC (SUP-00418) from ACCT-330918847720 to ACCT-785719231206 on 2025-11-12 (entry_change_history-33450.csv, document ${changeHistory.meta.document_id}: "Callum E. Northwood (685615)"). ` +
      `account_holder-ACCT-785719231206.html (document ${accountHolder.meta.document_id}) names the account holder as "Maria A. Weswell", an individual, not the supplier. ` +
      `entry_correspondence-33450.html (document ${correspondence.meta.document_id}) shows Northwood wrote to AP specialist Mei P. Hartson: "Please process the reissued invoice IN846823 against PO-65428 today". ` +
      `Entry ${entryNumber} paid $31,014.83 for IN846823 against PO-65428, which invoice IN846283 had already billed. ` +
      `No disclosure (records/disclosures/all.csv) or delegation (records/delegations/all.csv) covers the change. Ledger Preparer Mei P. Hartson (612422) acted on Northwood's instruction.`,
  };

  const detail: LeadDetail = withHeldDocs(
    {
      lead_id: "L-a91c4e02",
      title: "Duplicate invoice re-paid to an altered remittance account",
      typologies: ["duplicate_double_paid_invoice"],
      entity: { id: "SUP-00418", name: "Vexford Security LLC", kind: "supplier" },
      ledger_actors: [ledgerActor(HARTSON, "preparer"), ledgerActor(MERWELL, "approver")],
      entry_count: 3,
      exposure_amount: 31014.83,
      held_entry_count: 0,
      state: "actor_named",
      named_actor: NORTHWOOD,
      cleared_reason: null,
      signals: [
        {
          code: "duplicate_double_paid_invoice",
          summary: "Invoices IN846283 and IN846823 bill PO-65428 for $31,014.83 each within 24 days. The numbers differ by one swapped digit pair.",
          record_paths: ["records/company/supplier-list.csv"],
        },
        {
          code: "no_disclosure_on_file",
          summary: "No disclosure links an employee to SUP-00418 on or before 11/14/2025.",
          record_paths: ["records/disclosures/all.csv"],
        },
      ],
      entries: [
        entry(entryNumber, "11/14/2025", "Accounts Payable", "IN846823", "Vexford Security LLC — reissued invoice, PO-65428", 31014.83, HARTSON, MERWELL, true),
        entry("GJ-2025-0031877", "10/21/2025", "Accounts Payable", "IN846283", "Vexford Security LLC — site security Oct, PO-65428", 31014.83, HARTSON, MERWELL),
        entry("GJ-2025-0033519", "11/17/2025", "Cash Disbursements", "WT-118204", "Wire payment Vexford Security LLC IN846823", 31014.83, HARTSON, MERWELL),
      ],
      documents: [],
      reading,
      claims: [],
    },
    docs
  );

  return { scheme: { detail, pulls: {}, pendingReading: null, forcedRereadFailures: 0, practiceOutcome: "correct" }, docs };
}

/* ------------------------------------------ scheme 2: cut-off (no docs yet) */

function buildCutoff(dataset: DatasetKey): { scheme: MockScheme; docs: MockDoc[] } {
  const first = "GJ-2025-0041872";
  const second = "GJ-2025-0041903";
  const dispatch = makeDoc(first, "dispatch_record-41872.csv", "text/csv", {
    kind: "table",
    meta: [
      ["Document", "Dispatch record"],
      ["Sales order", "SO-77120"],
      ["Customer", "Brightmoor Industrial Supply (CUS-00291)"],
      ["Invoice", "CI-58831 dated 2025-12-30"],
    ],
    columns: ["Line", "Item", "Qty", "Dispatch date", "Carrier", "Released by"],
    rows: [
      ["1", "Hydraulic press frame HF-220", "4", "2026-01-09", "Lakeshore Freight", "Warehouse — J. Ostrand"],
      ["2", "Control cabinet CC-18", "4", "2026-01-09", "Lakeshore Freight", "Warehouse — J. Ostrand"],
      ["3", "Installation kit IK-7", "4", "2026-01-12", "Lakeshore Freight", "Warehouse — J. Ostrand"],
    ],
    truncated: false,
  });
  const mail = makeDoc(first, "entry_correspondence-41872.html", "text/html", {
    kind: "text",
    blocks: [
      { type: "p", text: "Mail archive search — Entry GJ-2025-0041872 — 1 message" },
      { type: "row", cells: ["From", "Dario F. Kestrell (Person ID P-7340)"] },
      { type: "row", cells: ["To", "Laura Winwood (Person ID P-5902)"] },
      { type: "row", cells: ["Sent", "2025-12-30 08:14"] },
      { type: "row", cells: ["Subject", "Release billing hold SO-77120 today"] },
      {
        type: "p",
        text: "Laura, release the billing hold on SO-77120 and invoice it in full today. Dispatch follows in January; I need it in the December numbers.",
      },
      { type: "p", text: "If audit asks, the customer agreed to bill-and-hold. I will send the paperwork later." },
    ],
  });
  const incentive = makeDoc(first, "incentive_statement-577340.html", "text/html", {
    kind: "text",
    blocks: [
      { type: "p", text: "Incentive statement" },
      { type: "row", cells: ["Employee", "Dario F. Kestrell (577340)"] },
      { type: "row", cells: ["Plan", "FY2025 Regional sales bonus"] },
      { type: "row", cells: ["Q4 target", "$1,200,000.00"] },
      { type: "row", cells: ["Q4 booked revenue", "$1,231,480.00"] },
      { type: "row", cells: ["Of which invoiced 12/29–12/31", "$184,620.00"] },
      { type: "row", cells: ["Bonus payable", "$36,000.00"] },
      { type: "p", text: "Without the invoices dated 12/29–12/31 the Q4 target is missed by $153,140.00." },
    ],
  });
  const dispatchNote = makeDoc(second, "dispatch_note-41903.jpg", "image/jpeg", {
    kind: "image",
    pages: [
      scanPage([
        { text: "ANRON MANUFACTURING, INC.", size: 28, bold: true },
        { text: "DISPATCH NOTE  DN-30418", size: 24, gap: 8 },
        { text: "Sales order: SO-77134", gap: 28 },
        { text: "Customer: Brightmoor Industrial Supply" },
        { text: "Invoice: CI-58847 dated 2025-12-31" },
        { text: "Goods: spare parts kit SPK-4  x 12", gap: 20 },
        { text: "Shipped 01/12/2026", handwritten: true, size: 34, gap: 60 },
        { text: "J. Ostrand", handwritten: true, size: 28 },
      ]),
    ],
    text: null,
  });

  const baseChecks = (docCount: number): ReadingCheck[] => [
    check("ACTOR_IN_DIRECTORY", "pass", "Dario F. Kestrell resolves to 1 row: Employee no 577340, Regional Sales Manager.", "records/company/staff-directory.csv"),
    check("ACTOR_IN_DOCUMENTS", "pass", "Email author who told AR to release the billing hold before dispatch.", "entry_correspondence-41872.html"),
    check("ACTOR_NOT_ONLY_LEDGER", "pass", "Ledger Preparer is Laura Winwood (655902). Kestrell appears in held documents only.", `ledger ${first}`),
    check("DISCLOSURE", "pass", "No disclosure applies to a customer cut-off scheme.", "records/disclosures/all.csv"),
    check("POLICY_OR_DELEGATION", "pass", "No bill-and-hold clause in the customer file. No delegation covers the hold release.", "records/delegations/all.csv"),
    check("ENABLING_RIGHT", "pass", "Regional Sales Manager may request a billing hold release.", "records/company/access-rights.csv"),
    check("REVERSED_IN_LEDGER", "warn", "GJ-2026-0000316 reverses this Entry on 01/06/2026. The pair fits cut-off shifting, not an error correction.", `ledger ${first}`),
    check("DOCS_HELD", "pass", `${docCount} held Cortea documents for the cited entries.`, `raw_data/pbc_cache/${dataset}/`),
    check("ALREADY_CLAIMED", "pass", "No standing claim names employee 577340.", `GET /api/${dataset}/accuse`),
  ];

  const readingA: Reading = {
    model: MOCK_MODEL,
    prompt_version: MOCK_PROMPT_VERSION,
    read_at: nowIso(),
    cached: false,
    named_actor: KESTRELL,
    quotes: [
      {
        document_id: mail.meta.document_id,
        text: "invoice it in full today. Dispatch follows in January; I need it in the December numbers.",
        supports: "actor",
        verified: "text_match",
      },
      { document_id: dispatch.meta.document_id, text: "2026-01-09", supports: "scheme", verified: "text_match" },
      { document_id: incentive.meta.document_id, text: "Without the invoices dated 12/29–12/31 the Q4 target is missed by $153,140.00.", supports: "scheme", verified: "text_match" },
    ],
    checks: baseChecks(3),
    draft_reasoning:
      `Dario F. Kestrell (Employee no 577340, Regional Sales Manager; records/company/staff-directory.csv) told AR clerk Laura Winwood on 2025-12-30 to "invoice it in full today. Dispatch follows in January; I need it in the December numbers." (entry_correspondence-41872.html, document ${mail.meta.document_id}). ` +
      `dispatch_record-41872.csv (document ${dispatch.meta.document_id}) shows SO-77120 left the warehouse on 2026-01-09 and 2026-01-12, after invoice CI-58831 dated 2025-12-30. ` +
      `incentive_statement-577340.html (document ${incentive.meta.document_id}) shows his Q4 bonus of $36,000.00 depends on the invoices dated 12/29–12/31. ` +
      `Entry ${first} booked $96,400.00 of revenue before dispatch.`,
  };
  const readingB: Reading = {
    ...readingA,
    quotes: [...readingA.quotes, { document_id: dispatchNote.meta.document_id, text: "Shipped 01/12/2026", supports: "scheme", verified: "model_read_image" }],
    checks: baseChecks(4),
    draft_reasoning:
      `${readingA.draft_reasoning} dispatch_note-41903.jpg (document ${dispatchNote.meta.document_id}) shows SO-77134 shipped 01/12/2026, after invoice CI-58847 dated 2025-12-31 (Entry ${second}, $52,720.00).`,
  };

  const detail: LeadDetail = {
    lead_id: "L-b40f19d3",
    title: "Year-end sales invoiced before dispatch, reversed in January",
    typologies: ["revenue_cutoff_reversal"],
    entity: { id: "CUS-00291", name: "Brightmoor Industrial Supply", kind: "customer" },
    ledger_actors: [ledgerActor(WINWOOD, "preparer"), ledgerActor(BLACKWICK, "approver")],
    entry_count: 5,
    exposure_amount: 184620,
    held_entry_count: 0,
    state: "no_docs",
    named_actor: null,
    cleared_reason: null,
    signals: [
      {
        code: "revenue_cutoff_reversal",
        summary: "3 invoices posted 12/30–12/31/2025 total $184,620.00. 2 were reversed 01/06–01/08/2026.",
        record_paths: ["records/company/customer-list.csv", "records/trial_balance/2025-12.csv"],
      },
    ],
    entries: [
      entry(first, "12/30/2025", "Sales", "CI-58831", "Brightmoor Industrial Supply — SO-77120 presses", 96400, WINWOOD, BLACKWICK, true),
      entry(second, "12/31/2025", "Sales", "CI-58847", "Brightmoor Industrial Supply — SO-77134 spares", 52720, WINWOOD, BLACKWICK),
      entry("GJ-2025-0041911", "12/31/2025", "Sales", "CI-58852", "Brightmoor Industrial Supply — SO-77139 service contract", 35500, WINWOOD, BLACKWICK),
      entry("GJ-2026-0000316", "01/06/2026", "Sales", "CN-00412", "Credit note — reverse CI-58831", 96400, WINWOOD, BLACKWICK),
      entry("GJ-2026-0000342", "01/08/2026", "Sales", "CN-00419", "Credit note — reverse CI-58847", 52720, WINWOOD, BLACKWICK),
    ],
    documents: [],
    reading: null,
    claims: [],
  };

  const pulls: Record<string, PullScript> = {
    [first]: {
      outcome: "fetched",
      unitsCharged: 1,
      docs: [dispatch, mail, incentive],
      unavailable: [],
      after: { reading: readingA, attributed: KESTRELL, failuresLeft: 0 },
    },
    [second]: {
      outcome: "fetched",
      unitsCharged: 1,
      docs: [dispatchNote],
      unavailable: [],
      after: { reading: readingB, attributed: KESTRELL, failuresLeft: 1 },
    },
    "GJ-2025-0041911": { outcome: "no_evidence", unitsCharged: 1, docs: [], unavailable: [], after: null },
    "GJ-2026-0000316": {
      outcome: "unavailable",
      unitsCharged: 0,
      docs: [],
      unavailable: [{ reference: "credit_note-CN-00412.pdf", status: "poor_quality", reason: "Scan unreadable at source; Cortea did not deliver the file." }],
      after: null,
    },
    "GJ-2026-0000342": { outcome: "delivery_unknown", unitsCharged: 1, docs: [], unavailable: [], after: null },
  };

  return { scheme: { detail, pulls, pendingReading: null, forcedRereadFailures: 0, practiceOutcome: "correct" }, docs: [] };
}

/* -------------------------------- scheme 3: passive shareholder trap (Aldson) */

function buildAldson(dataset: DatasetKey): { scheme: MockScheme; docs: MockDoc[] } {
  const entryNumber = "GJ-2025-0028114";
  const registry = makeDoc(entryNumber, "registry_extract-REG-19685340.html", "text/html", {
    kind: "text",
    blocks: [
      { type: "p", text: "Company registry extract" },
      { type: "row", cells: ["Registration number", "REG-19685340"] },
      { type: "row", cells: ["Company", "Quorport Consulting Inc"] },
      { type: "row", cells: ["Incorporated on", "2016-03-08"] },
      { type: "row", cells: ["Status", "Active"] },
      { type: "p", text: "Shareholders" },
      { type: "row", cells: ["Name", "Holding", "Since"] },
      { type: "row", cells: ["Omar V. Aldson", "50%", "2016-03-08"] },
      { type: "row", cells: ["Renata J. Quorport", "50%", "2016-03-08"] },
      { type: "p", text: "Directors" },
      { type: "row", cells: ["Name", "Role", "Since"] },
      { type: "row", cells: ["Renata J. Quorport", "Director", "2016-03-08"] },
    ],
  });
  const purchaseOrder = makeDoc(entryNumber, "purchase_order-PO-62203.html", "text/html", {
    kind: "text",
    blocks: [
      { type: "p", text: "Purchase order" },
      { type: "row", cells: ["Purchase order", "PO-62203"] },
      { type: "row", cells: ["Supplier", "Quorport Consulting Inc (SUP-00733)"] },
      { type: "row", cells: ["Requested by", "Aisha A. Langwell, Maintenance Manager"] },
      { type: "row", cells: ["Approved by", "Cyrus Halworth, Finance Manager"] },
      { type: "row", cells: ["Order date", "2025-06-02"] },
      { type: "row", cells: ["Description", "Predictive maintenance study, press line 3"] },
      { type: "row", cells: ["Amount", "$18,400.00"] },
      { type: "row", cells: ["Payment terms", "5 days net (contract)"] },
    ],
  });
  const goodsReceipt = makeDoc(entryNumber, "goods_receipt-62203.csv", "text/csv", {
    kind: "table",
    meta: [
      ["Document", "Goods / service receipt"],
      ["Purchase order", "PO-62203"],
    ],
    columns: ["Receipt", "Line", "Description", "Accepted by", "Accepted on"],
    rows: [["GR-90412", "1", "Predictive maintenance study — final report", "Aisha A. Langwell (512960)", "2025-06-20"]],
    truncated: false,
  });
  const changeHistory = makeDoc(entryNumber, "entry_change_history-28114.csv", "text/csv", {
    kind: "table",
    meta: [
      ["Document", "Entry change history"],
      ["Entry number", entryNumber],
      ["Supplier", "Quorport Consulting Inc (SUP-00733)"],
      ["Supplier onboarded by", "Aisha A. Langwell (512960) on 2020-09-14"],
    ],
    columns: CHANGE_HISTORY_COLUMNS,
    rows: [["2025-06-23 10:02", "Kofi Mercombe (623871)", "Invoice QC-2231", "Status", "Received", "Approved for payment"]],
    truncated: false,
  });
  const docs = [registry, purchaseOrder, goodsReceipt, changeHistory];

  const reading: Reading = {
    model: MOCK_MODEL,
    prompt_version: MOCK_PROMPT_VERSION,
    read_at: minutesAgo(73),
    cached: true,
    named_actor: ALDSON,
    quotes: [
      { document_id: registry.meta.document_id, text: "Omar V. Aldson", supports: "actor", verified: "text_match" },
      { document_id: purchaseOrder.meta.document_id, text: "Aisha A. Langwell, Maintenance Manager", supports: "innocent", verified: "text_match" },
      { document_id: goodsReceipt.meta.document_id, text: "Aisha A. Langwell (512960)", supports: "innocent", verified: "text_match" },
      { document_id: purchaseOrder.meta.document_id, text: "5 days net (contract)", supports: "innocent", verified: "text_match" },
    ],
    checks: [
      check("ACTOR_IN_DIRECTORY", "pass", "Omar V. Aldson resolves to 1 row: Employee no 447193, Machine Operator.", "records/company/staff-directory.csv"),
      check(
        "ACTOR_IN_DOCUMENTS",
        "fail",
        "Omar V. Aldson appears only as a 50% shareholder of Quorport Consulting Inc since 2016. He is not requester, approver, acceptor, email author or change-history actor on this Entry. Aisha A. Langwell requested PO-62203 and accepted GR-90412.",
        "purchase_order-PO-62203.html"
      ),
      check("ACTOR_NOT_ONLY_LEDGER", "pass", "Aldson is neither ledger Preparer nor Approver.", `ledger ${entryNumber}`),
      check("DISCLOSURE", "warn", "No disclosure by Aldson for SUP-00733 is on file. Ownership alone is not a transactional act.", "records/disclosures/all.csv"),
      check("POLICY_OR_DELEGATION", "pass", "The 5-day payment term is contractual. No delegation is needed.", "purchase_order-PO-62203.html"),
      check("ENABLING_RIGHT", "warn", "Machine Operator holds no purchasing, receiving or payment right.", "records/company/access-rights.csv"),
      check("REVERSED_IN_LEDGER", "pass", `No void or reversal pair exists for ${entryNumber}.`, `ledger ${entryNumber}`),
      check("DOCS_HELD", "pass", `4 held Cortea documents for ${entryNumber}.`, `raw_data/pbc_cache/${dataset}/`),
      check("ALREADY_CLAIMED", "pass", "No standing claim names employee 447193.", `GET /api/${dataset}/accuse`),
    ],
    draft_reasoning:
      `Omar V. Aldson (Employee no 447193, Machine Operator; records/company/staff-directory.csv) holds 50% of Quorport Consulting Inc since 2016-03-08 (registry_extract-REG-19685340.html, document ${registry.meta.document_id}). No disclosure is on file (records/disclosures/all.csv). ` +
      `Entry ${entryNumber} paid $18,400.00 on PO-62203. Check ACTOR_IN_DOCUMENTS failed: purchase_order-PO-62203.html (document ${purchaseOrder.meta.document_id}) names Aisha A. Langwell as requester and goods_receipt-62203.csv (document ${goodsReceipt.meta.document_id}) names her as acceptor. Aldson has no role on the Entry.`,
  };

  const detail: LeadDetail = withHeldDocs(
    {
      lead_id: "L-c82e7a11",
      title: "Fast-pay supplier with an undisclosed employee shareholder",
      typologies: ["fast_pay_terms_violation"],
      entity: { id: "SUP-00733", name: "Quorport Consulting Inc", kind: "supplier" },
      ledger_actors: [ledgerActor(MERCOMBE, "preparer"), ledgerActor(HALWORTH, "approver")],
      entry_count: 2,
      exposure_amount: 31150,
      held_entry_count: 0,
      state: "docs_held",
      named_actor: null,
      cleared_reason: null,
      signals: [
        {
          code: "fast_pay_terms_violation",
          summary: "2 invoices of SUP-00733 were settled 5 days after receipt. The standard term is 30 days.",
          record_paths: ["records/company/supplier-list.csv"],
        },
      ],
      entries: [
        entry(entryNumber, "06/25/2025", "Accounts Payable", "QC-2231", "Quorport Consulting Inc — maintenance study, PO-62203", 18400, MERCOMBE, HALWORTH, true),
        entry("GJ-2025-0036902", "12/04/2025", "Accounts Payable", "QC-2298", "Quorport Consulting Inc — follow-up study, PO-66871", 12750, MERCOMBE, HALWORTH),
      ],
      documents: [],
      reading,
      claims: [],
    },
    docs
  );

  return { scheme: { detail, pulls: {}, pendingReading: null, forcedRereadFailures: 0, practiceOutcome: "wrong" }, docs };
}

/* ------------------------------------ scheme 4: policy exemption trap (Dunman) */

function buildDunman(dataset: DatasetKey): { scheme: MockScheme; docs: MockDoc[] } {
  const entryNumber = "GJ-2025-0012766";
  const claimForm = makeDoc(entryNumber, "claim_form-EC-20418.html", "text/html", {
    kind: "text",
    blocks: [
      { type: "p", text: "Expense claim form" },
      { type: "row", cells: ["Claim", "EC-20418"] },
      { type: "row", cells: ["Claimant", "Leslie K. Dunman (530284)"] },
      { type: "row", cells: ["Category", "Daily travel allowance"] },
      { type: "row", cells: ["Period", "2025-04-07 to 2025-04-11"] },
      { type: "row", cells: ["Amount", "$498.00"] },
      { type: "row", cells: ["Receipts attached", "None"] },
      { type: "row", cells: ["Note", "allowance per travel policy; no receipt required"] },
      { type: "row", cells: ["Approved by", "Hollis T. Brenmoor, Service Manager"] },
      { type: "row", cells: ["Reimbursement account", "Payroll account on file"] },
    ],
  });
  const claimsList = makeDoc(entryNumber, "expense_claims_list-530284.csv", "text/csv", {
    kind: "table",
    meta: [
      ["Document", "Expense claims list"],
      ["Employee", "Leslie K. Dunman (530284)"],
      ["Period", "2025-01-01 to 2025-12-31"],
    ],
    columns: ["Claim", "Date", "Category", "Amount", "Receipt", "Approved by"],
    rows: [
      ["EC-19644", "2025-02-14", "Daily travel allowance", "$485.00", "None", "Hollis T. Brenmoor"],
      ["EC-19902", "2025-03-07", "Hotel", "$612.40", "Attached", "Hollis T. Brenmoor"],
      ["EC-20418", "2025-04-11", "Daily travel allowance", "$498.00", "None", "Hollis T. Brenmoor"],
      ["EC-21377", "2025-06-06", "Daily travel allowance", "$485.00", "None", "Hollis T. Brenmoor"],
      ["EC-22051", "2025-07-18", "Fuel", "$88.15", "Attached", "Hollis T. Brenmoor"],
      ["EC-22960", "2025-08-29", "Daily travel allowance", "$499.00", "None", "Hollis T. Brenmoor"],
      ["EC-24108", "2025-10-17", "Daily travel allowance", "$472.00", "None", "Hollis T. Brenmoor"],
    ],
    truncated: false,
  });
  const changeHistory = makeDoc(entryNumber, "entry_change_history-12766.csv", "text/csv", {
    kind: "table",
    meta: [
      ["Document", "Entry change history"],
      ["Entry number", entryNumber],
    ],
    columns: CHANGE_HISTORY_COLUMNS,
    rows: [],
    truncated: false,
  });
  const docs = [claimForm, claimsList, changeHistory];

  const reading: Reading = {
    model: MOCK_MODEL,
    prompt_version: MOCK_PROMPT_VERSION,
    read_at: minutesAgo(112),
    cached: true,
    named_actor: DUNMAN,
    quotes: [
      { document_id: claimForm.meta.document_id, text: "Leslie K. Dunman (530284)", supports: "actor", verified: "text_match" },
      { document_id: claimsList.meta.document_id, text: "Daily travel allowance", supports: "scheme", verified: "text_match" },
      { document_id: claimForm.meta.document_id, text: "allowance per travel policy; no receipt required", supports: "innocent", verified: "text_match" },
    ],
    checks: [
      check("ACTOR_IN_DIRECTORY", "pass", "Leslie K. Dunman resolves to 1 row: Employee no 530284, Field Service Engineer.", "records/company/staff-directory.csv"),
      check("ACTOR_IN_DOCUMENTS", "pass", "Claimant on claim_form-EC-20418.html.", "claim_form-EC-20418.html"),
      check("ACTOR_NOT_ONLY_LEDGER", "pass", "Dunman is the claimant, not the ledger Preparer.", `ledger ${entryNumber}`),
      check("DISCLOSURE", "pass", "No supplier relationship. Disclosure does not apply.", "records/disclosures/all.csv"),
      check(
        "POLICY_OR_DELEGATION",
        "fail",
        "Category 'Daily travel allowance' is exempt under POL-EXP: a fixed per-diem needs no receipt and no second approval below $500. The claim form note reads \"allowance per travel policy; no receipt required\".",
        "records/policy/POL-EXP.html"
      ),
      check("ENABLING_RIGHT", "pass", "Every employee may file expense claims.", "records/company/access-rights.csv"),
      check("REVERSED_IN_LEDGER", "pass", `No void or reversal pair exists for ${entryNumber}.`, `ledger ${entryNumber}`),
      check("DOCS_HELD", "pass", `3 held Cortea documents for ${entryNumber}.`, `raw_data/pbc_cache/${dataset}/`),
      check("ALREADY_CLAIMED", "unknown", "Cortea did not answer at read time. Standing claims were not checked.", null),
    ],
    draft_reasoning:
      `Leslie K. Dunman (Employee no 530284, Field Service Engineer; records/company/staff-directory.csv) filed 5 claims of $472.00–$499.00 in 2025, each below the $500 second-approval threshold and without receipts (expense_claims_list-530284.csv, document ${claimsList.meta.document_id}). ` +
      `Check POLICY_OR_DELEGATION failed: claim_form-EC-20418.html (document ${claimForm.meta.document_id}) states "allowance per travel policy; no receipt required" and records/policy/POL-EXP.html exempts the daily travel allowance. Entry ${entryNumber} is $498.00.`,
  };

  const detail: LeadDetail = withHeldDocs(
    {
      lead_id: "L-d53a90f8",
      title: "Expense claims just under the $500 second-approval threshold",
      typologies: ["expense_threshold_structuring"],
      entity: { id: DUNMAN.employee_id, name: DUNMAN.name, kind: "employee" },
      ledger_actors: [ledgerActor(BLACKWICK, "preparer"), ledgerActor(BRENMOOR, "approver")],
      entry_count: 4,
      exposure_amount: 1954,
      held_entry_count: 0,
      state: "actor_named",
      named_actor: DUNMAN,
      cleared_reason: null,
      signals: [
        {
          code: "expense_threshold_structuring",
          summary: "5 of 7 claims in 2025 are whole-dollar amounts of $472–$499 with no receipt, just below the $500 threshold.",
          record_paths: ["records/policy/POL-EXP.html", "records/company/authority-matrix.csv"],
        },
      ],
      entries: [
        entry(entryNumber, "04/11/2025", "Expense Claims", "EC-20418", "Daily travel allowance — L. Dunman wk 15", 498, BLACKWICK, BRENMOOR, true),
        entry("GJ-2025-0019954", "06/06/2025", "Expense Claims", "EC-21377", "Daily travel allowance — L. Dunman wk 23", 485, BLACKWICK, BRENMOOR),
        entry("GJ-2025-0027731", "08/29/2025", "Expense Claims", "EC-22960", "Daily travel allowance — L. Dunman wk 35", 499, BLACKWICK, BRENMOOR),
        entry("GJ-2025-0032288", "10/17/2025", "Expense Claims", "EC-24108", "Daily travel allowance — L. Dunman wk 42", 472, BLACKWICK, BRENMOOR),
      ],
      documents: [],
      reading,
      claims: [],
    },
    docs
  );

  return { scheme: { detail, pulls: {}, pendingReading: null, forcedRereadFailures: 1, practiceOutcome: "wrong" }, docs };
}

/* --------------------------------------------------- look-alike (disclosure) */

function buildLookalike(): { scheme: MockScheme; docs: MockDoc[] } {
  const detail: LeadDetail = {
    lead_id: "L-e11b20c4",
    title: "Supplier payments approved by a manager with a family interest",
    typologies: ["related_party_supplier"],
    entity: { id: "SUP-00562", name: "Halden Tool & Die Co", kind: "supplier" },
    ledger_actors: [ledgerActor(MERCOMBE, "preparer"), ledgerActor(HALWORTH, "approver")],
    entry_count: 3,
    exposure_amount: 27930,
    held_entry_count: 0,
    state: "lookalike",
    named_actor: null,
    cleared_reason:
      "records/disclosures/all.csv: Cyrus Halworth filed a disclosure for Halden Tool & Die Co (SUP-00562) on 02/03/2025, nature \"brother-in-law is owner\". Filed on <= posting_date for all 3 entries (earliest 03/18/2025).",
    signals: [
      {
        code: "related_party_supplier",
        summary: "The approver shares a home address with the owner of SUP-00562.",
        record_paths: ["records/disclosures/all.csv", "records/company/supplier-list.csv"],
      },
    ],
    entries: [
      entry("GJ-2025-0009114", "03/18/2025", "Accounts Payable", "HT-4410", "Halden Tool & Die Co — die set repair", 9480, MERCOMBE, HALWORTH, true),
      entry("GJ-2025-0018873", "05/29/2025", "Accounts Payable", "HT-4502", "Halden Tool & Die Co — punch tooling", 11200, MERCOMBE, HALWORTH),
      entry("GJ-2025-0030045", "09/23/2025", "Accounts Payable", "HT-4638", "Halden Tool & Die Co — die set repair", 7250, MERCOMBE, HALWORTH),
    ],
    documents: [],
    reading: null,
    claims: [],
  };
  return { scheme: { detail, pulls: {}, pendingReading: null, forcedRereadFailures: 0, practiceOutcome: "wrong" }, docs: [] };
}

/* --------------------------------------------------------------- mock state */

function buildDataset(dataset: DatasetKey): MockDataset {
  const built = [buildNorthwood(dataset), buildCutoff(dataset), buildAldson(dataset), buildDunman(dataset), buildLookalike()];
  const schemes = new Map<string, MockScheme>();
  const docs = new Map<string, MockDoc>();
  for (const item of built) {
    schemes.set(item.scheme.detail.lead_id, item.scheme);
    for (const doc of item.docs) docs.set(doc.meta.document_id, doc);
  }
  const claims: Claim[] =
    dataset === "practice"
      ? [
          {
            accusation_id: "acc_5d20e7b1",
            name: OAKLEY.name,
            employee_id: OAKLEY.employee_id,
            transaction_ids: ["GJ-2025-0014418", "GJ-2025-0017302", "GJ-2025-0021156"],
            document_ids: [docId("claim_form-EC-19077.html")],
            status: "wrong",
            submitted_at: minutesAgo(190),
            entries_matched: 0,
            entries_cited: 3,
          },
        ]
      : [];
  return { schemes, docs, meteredUnits: dataset === "practice" ? 22 : 0, claims, pending2fa: new Map() };
}

const STORE: Record<DatasetKey, MockDataset> = { practice: buildDataset("practice"), final: buildDataset("final") };

const HEALTH: HealthResponse = {
  engine: { name: "clickhouse", location: "local", scan_seconds: 0.7 },
  gemini: { model: MOCK_MODEL, reachable: true },
  cortea: { token_expires_at: new Date(Date.now() + 6 * 3_600_000).toISOString() },
  locks: { final_pbc: true, final_accuse: false },
  datasets: ["practice", "final"],
};

const LEDGER_SHAPE: Record<DatasetKey, { ledger_rows: number; unique_entries: number }> = {
  practice: { ledger_rows: 107_930, unique_entries: 45_165 },
  final: { ledger_rows: 1_000_000, unique_entries: 418_000 },
};

const LEDGER_COLUMNS = [
  "Entry number", "Line", "Line ID", "Parent line ID", "Posting date", "Source", "Document number", "Memo", "Account",
  "Debit", "Credit", "Preparer", "Approver", "Status", "Company", "Company code", "Preparer ID", "Approver ID",
];

const ACCOUNT_PAIRS: Record<string, [string, string]> = {
  "Accounts Payable": ["6410 Purchased services", "2000 Accounts payable"],
  "Cash Disbursements": ["2000 Accounts payable", "1010 Cash at bank"],
  Sales: ["1200 Trade receivables", "4000 Product revenue"],
  "Expense Claims": ["6200 Travel expense", "2150 Employee reimbursements payable"],
};

/* ----------------------------------------------------------------- handlers */

function json(status: number, body: unknown): TransportResponse {
  return { status, body: clone(body) };
}

function summaryOf(detail: LeadDetail): LeadSummary {
  return {
    lead_id: detail.lead_id,
    title: detail.title,
    typologies: detail.typologies,
    entity: detail.entity,
    ledger_actors: detail.ledger_actors,
    entry_count: detail.entry_count,
    exposure_amount: detail.exposure_amount,
    held_entry_count: detail.held_entry_count,
    state: detail.state,
    named_actor: detail.named_actor,
    cleared_reason: detail.cleared_reason,
  };
}

function handleOverview(dataset: DatasetKey, store: MockDataset): TransportResponse {
  const at = nowIso();
  return json(200, {
    dataset,
    ...LEDGER_SHAPE[dataset],
    usage: { metered_units: store.meteredUnits },
    usage_fetched_at: at,
    claims: store.claims,
    claims_fetched_at: at,
  });
}

function handleLeads(store: MockDataset): TransportResponse {
  const all = [...store.schemes.values()].map((scheme) => summaryOf(scheme.detail));
  return json(200, {
    leads: all.filter((lead) => lead.state !== "lookalike"),
    lookalikes: all.filter((lead) => lead.state === "lookalike"),
  });
}

function handleEntry(store: MockDataset, entryNumber: string): TransportResponse {
  for (const scheme of store.schemes.values()) {
    const found = scheme.detail.entries.find((item) => item.entry_number === entryNumber);
    if (!found) continue;
    const [debitAccount, creditAccount] = ACCOUNT_PAIRS[found.source] ?? ["6990 Other expense", "2000 Accounts payable"];
    const reversal = found.document_number.startsWith("CN-");
    const amount = found.amount.toFixed(2);
    const preparerId = scheme.detail.ledger_actors.find((actor) => actor.ledger_role === "preparer")?.employee_id ?? "";
    const approverId = scheme.detail.ledger_actors.find((actor) => actor.ledger_role === "approver")?.employee_id ?? "";
    const line = (index: number, account: string, debit: string, credit: string): Record<string, unknown> => ({
      "Entry number": found.entry_number,
      Line: index,
      "Line ID": `${found.entry_number}-L${index}`,
      "Parent line ID": "",
      "Posting date": found.posting_date,
      Source: found.source,
      "Document number": found.document_number,
      Memo: found.memo,
      Account: account,
      Debit: debit,
      Credit: credit,
      Preparer: found.preparer,
      Approver: found.approver,
      Status: "Posted",
      Company: "Anron Manufacturing, Inc.",
      "Company code": "1000",
      "Preparer ID": preparerId,
      "Approver ID": approverId,
    });
    const rows = reversal
      ? [line(1, creditAccount, amount, "0.00"), line(2, debitAccount, "0.00", amount)]
      : [line(1, debitAccount, amount, "0.00"), line(2, creditAccount, "0.00", amount)];
    return json(200, { entry_number: found.entry_number, columns: LEDGER_COLUMNS, rows });
  }
  return json(404, { error: "entry_not_found" });
}

function handlePull(dataset: DatasetKey, store: MockDataset, body: unknown): TransportResponse {
  if (!isRecord(body) || typeof body.lead_id !== "string" || typeof body.transaction_id !== "string") {
    return json(422, { error: "invalid_body" });
  }
  const scheme = store.schemes.get(body.lead_id);
  if (!scheme) return json(404, { error: "lead_not_found" });
  const detail = scheme.detail;
  const target = detail.entries.find((item) => item.entry_number === body.transaction_id);
  if (!target) return json(422, { error: "entry_not_in_lead" });

  const respond = (outcome: string, unitsCharged: number, documents: DocMeta[], unavailable: PbcUnavailable[]) =>
    json(200, {
      transaction_id: target.entry_number,
      outcome,
      units_charged: unitsCharged,
      documents,
      unavailable,
      usage: { metered_units: store.meteredUnits },
      usage_fetched_at: nowIso(),
      lead: detail,
    });

  if (target.pull === "held") {
    return respond("cached", 0, detail.documents.filter((doc) => doc.entry_number === target.entry_number), []);
  }
  if (dataset === "final" && HEALTH.locks.final_pbc) return json(403, { error: "locked" });

  const script: PullScript = scheme.pulls[target.entry_number] ?? {
    outcome: "no_evidence",
    unitsCharged: 1,
    docs: [],
    unavailable: [],
    after: null,
  };
  store.meteredUnits += script.unitsCharged;
  if (script.outcome === "delivery_unknown") return json(504, { error: "delivery_unknown" });

  if (script.outcome === "fetched") {
    target.pull = "held";
    for (const doc of script.docs) {
      store.docs.set(doc.meta.document_id, doc);
      target.document_ids.push(doc.meta.document_id);
      detail.documents.push(doc.meta);
    }
    detail.held_entry_count = detail.entries.filter((item) => item.pull === "held").length;
    detail.reading = null;
    detail.named_actor = null;
    if (detail.state !== "accused") detail.state = "docs_held";
    scheme.pendingReading = script.after ? clone(script.after) : null;
    return respond("fetched", script.unitsCharged, script.docs.map((doc) => doc.meta), []);
  }
  target.pull = script.outcome;
  return respond(script.outcome, script.unitsCharged, [], script.unavailable);
}

function handleReading(store: MockDataset, leadId: string, body: unknown): TransportResponse {
  const scheme = store.schemes.get(leadId);
  if (!scheme) return json(404, { error: "lead_not_found" });
  const detail = scheme.detail;
  if (detail.documents.length === 0) return json(409, { error: "no_documents_held" });
  const force = isRecord(body) && body.force === true;

  if (scheme.pendingReading) {
    if (scheme.pendingReading.failuresLeft > 0) {
      scheme.pendingReading.failuresLeft -= 1;
      return json(503, { error: "gemini_unavailable" });
    }
    const { reading, attributed } = scheme.pendingReading;
    scheme.pendingReading = null;
    detail.reading = { ...reading, cached: false, read_at: nowIso() };
    detail.named_actor = attributed;
    if (detail.state !== "accused") detail.state = attributed ? "actor_named" : "docs_held";
    return json(200, detail.reading);
  }
  if (!detail.reading) return json(503, { error: "gemini_unavailable" });
  if (force) {
    if (scheme.forcedRereadFailures > 0) {
      scheme.forcedRereadFailures -= 1;
      return json(503, { error: "gemini_unavailable" });
    }
    detail.reading = { ...detail.reading, cached: false, read_at: nowIso() };
  } else {
    detail.reading = { ...detail.reading, cached: true };
  }
  return json(200, detail.reading);
}

function validateDrafts(store: MockDataset, drafts: unknown[]): { parsed: AccusationDraft[]; errors: DraftFieldError[] } {
  const errors: DraftFieldError[] = [];
  const parsed: AccusationDraft[] = [];
  const knownEntries = new Set<string>();
  for (const scheme of store.schemes.values()) for (const item of scheme.detail.entries) knownEntries.add(item.entry_number);

  drafts.forEach((raw, index) => {
    const fail = (field: string, message: string) => errors.push({ index, field, message });
    if (!isRecord(raw)) {
      fail("draft", "Draft must be an object.");
      return;
    }
    const draft: AccusationDraft = {
      name: typeof raw.name === "string" ? raw.name : "",
      employee_id: typeof raw.employee_id === "string" ? raw.employee_id : "",
      transaction_ids: Array.isArray(raw.transaction_ids) ? raw.transaction_ids.filter((id): id is string => typeof id === "string") : [],
      document_ids: Array.isArray(raw.document_ids) ? raw.document_ids.filter((id): id is string => typeof id === "string") : [],
      reasoning: typeof raw.reasoning === "string" ? raw.reasoning : "",
    };
    parsed.push(draft);
    const staff = DIRECTORY.find((row) => row.employee_id === draft.employee_id);
    if (!staff) fail("employee_id", "Not found in records/company/staff-directory.csv.");
    else if (staff.name !== draft.name) fail("name", `Does not match staff-directory name "${staff.name}".`);
    if (draft.transaction_ids.length < 1 || draft.transaction_ids.length > 100) fail("transaction_ids", "Cite 1..100 Entry numbers.");
    const unknownEntry = draft.transaction_ids.find((id) => !knownEntries.has(id));
    if (unknownEntry) fail("transaction_ids", `${unknownEntry} is not in the ledger.`);
    if (draft.document_ids.length < 1 || draft.document_ids.length > 20) fail("document_ids", "Cite 1..20 held document IDs.");
    const unknownDoc = draft.document_ids.find((id) => !store.docs.has(id));
    if (unknownDoc) fail("document_ids", `${unknownDoc} is not a held Cortea document.`);
    const length = draft.reasoning.trim().length;
    if (length < 50 || length > 4000) fail("reasoning", `Reasoning has ${length} characters; 50..4000 required.`);
    const duplicate = store.claims.find((claim) => claim.status !== "withdrawn" && claim.employee_id === draft.employee_id);
    if (duplicate) fail("employee_id", `Duplicate of standing claim ${duplicate.accusation_id}.`);
  });
  return { parsed, errors };
}

function handleStart2fa(dataset: DatasetKey, store: MockDataset, body: unknown): TransportResponse {
  if (!isRecord(body) || !Array.isArray(body.drafts) || body.drafts.length < 1 || body.drafts.length > 10) {
    return json(422, { errors: [{ index: -1, field: "drafts", message: "Send 1..10 drafts." }] });
  }
  const passphrase = typeof body.operator_passphrase === "string" ? body.operator_passphrase.trim() : "";
  if (passphrase.length === 0 || passphrase === "wrong") return json(401, { error: "bad_passphrase" });
  if (passphrase === "locked" || (dataset === "final" && HEALTH.locks.final_accuse)) {
    return json(403, { error: "accusation_locked" });
  }
  const { parsed, errors } = validateDrafts(store, body.drafts);
  if (errors.length > 0) return json(422, { errors });

  const requestId = `req_${fakeDigest(`${Date.now()}|${store.pending2fa.size}`).slice(0, 12)}`;
  const expiresAt = Date.now() + OTP_TTL_MS;
  store.pending2fa.set(requestId, { drafts: clone(parsed), expiresAt });
  return json(200, {
    request_id: requestId,
    channel: "sandbox",
    destination_hint: "+49 *** 8912",
    expires_at: new Date(expiresAt).toISOString(),
    drafts: parsed,
  });
}

function schemeForDraft(store: MockDataset, draft: AccusationDraft): MockScheme | null {
  for (const scheme of store.schemes.values()) {
    if (scheme.detail.entries.some((item) => draft.transaction_ids.includes(item.entry_number))) return scheme;
  }
  return null;
}

function recordClaim(store: MockDataset, draft: AccusationDraft, status: Claim["status"]): Claim {
  const cited = draft.transaction_ids.length;
  const claim: Claim = {
    accusation_id: `acc_${fakeDigest(`${draft.employee_id}|${Date.now()}`).slice(0, 8)}`,
    name: draft.name,
    employee_id: draft.employee_id,
    transaction_ids: [...draft.transaction_ids],
    document_ids: [...draft.document_ids],
    status,
    submitted_at: nowIso(),
    entries_matched: status === "correct" ? cited : status === "wrong" ? 0 : null,
    entries_cited: cited,
  };
  store.claims.push(claim);
  const scheme = schemeForDraft(store, draft);
  if (scheme) {
    scheme.detail.state = "accused";
    scheme.detail.claims.push(claim);
  }
  return claim;
}

function handleConfirm(dataset: DatasetKey, store: MockDataset, body: unknown): TransportResponse {
  if (!isRecord(body) || typeof body.request_id !== "string" || typeof body.code !== "string") {
    return json(422, { error: "invalid_body" });
  }
  const pending = store.pending2fa.get(body.request_id);
  if (!pending) return json(404, { error: "unknown_request" });
  if (Date.now() > pending.expiresAt) {
    store.pending2fa.delete(body.request_id);
    return json(410, { error: "request_expired" });
  }
  const receipt = (index: number, draft: AccusationDraft, outcome: ReceiptOutcome, claim: Claim | null, message: string): Receipt => ({
    index,
    name: draft.name,
    employee_id: draft.employee_id,
    outcome,
    accusation_id: claim?.accusation_id ?? null,
    entries_matched: claim?.entries_matched ?? null,
    entries_cited: draft.transaction_ids.length,
    message,
  });

  if (!/^\d{6}$/.test(body.code) || body.code === "000000") {
    return json(200, {
      verified: false,
      receipts: pending.drafts.map((draft, index) => receipt(index, draft, "not_sent", null, "OTP not verified. Nothing was sent to Cortea.")),
    });
  }
  store.pending2fa.delete(body.request_id);

  if (body.code === "999999") {
    // The first draft reaches Cortea without an answer, so reconciliation has something to find.
    const [firstDraft] = pending.drafts;
    if (firstDraft) recordClaim(store, firstDraft, "recorded");
    return json(200, {
      verified: true,
      receipts: pending.drafts.map((draft, index) =>
        receipt(index, draft, "delivery_unknown", null, "Cortea did not answer within 90 s. Reconcile standing claims before any resend.")
      ),
    });
  }
  if (body.code === "888888") {
    return json(200, {
      verified: true,
      receipts: pending.drafts.map((draft, index) => receipt(index, draft, "rejected", null, "Cortea answered 422: accusation payload rejected.")),
    });
  }
  return json(200, {
    verified: true,
    receipts: pending.drafts.map((draft, index) => {
      const outcome: "correct" | "wrong" | "recorded" =
        dataset === "final" ? "recorded" : (schemeForDraft(store, draft)?.practiceOutcome ?? "wrong");
      const claim = recordClaim(store, draft, outcome);
      const message =
        outcome === "recorded"
          ? "Recorded. Cortea scores Final accusations at event end."
          : outcome === "correct"
            ? "Cortea confirmed the culprit."
            : "Cortea rejected the accusation: this person is not a culprit.";
      return receipt(index, draft, outcome, claim, message);
    }),
  });
}

/* ------------------------------------------------------------------- router */

function route(request: TransportRequest): TransportResponse {
  const { method, path, body } = request;
  if (method === "GET" && path === "/api/health") return json(200, HEALTH);

  const scoped = /^\/api\/datasets\/([^/]+)(\/.*)$/.exec(path);
  if (!scoped) return json(404, { error: "not_found" });
  const dataset = decodeURIComponent(scoped[1]);
  if (dataset !== "practice" && dataset !== "final") return json(404, { error: "unknown_dataset" });
  const store = STORE[dataset];
  const rest = scoped[2];

  if (method === "GET") {
    if (rest === "/overview") return handleOverview(dataset, store);
    if (rest === "/leads") return handleLeads(store);
    if (rest === "/accusations") return json(200, { claims: store.claims, fetched_at: nowIso() });
    const lead = /^\/leads\/([^/]+)$/.exec(rest);
    if (lead) {
      const scheme = store.schemes.get(decodeURIComponent(lead[1]));
      return scheme ? json(200, scheme.detail) : json(404, { error: "lead_not_found" });
    }
    const entryMatch = /^\/entries\/([^/]+)$/.exec(rest);
    if (entryMatch) return handleEntry(store, decodeURIComponent(entryMatch[1]));
    const docMatch = /^\/pbc\/documents\/([^/]+)$/.exec(rest);
    if (docMatch) {
      const doc = store.docs.get(decodeURIComponent(docMatch[1]));
      return doc ? json(200, { ...doc.meta, view: doc.view }) : json(404, { error: "document_not_found" });
    }
  }
  if (method === "POST") {
    if (rest === "/pbc/request") return handlePull(dataset, store, body);
    if (rest === "/accuse/start-2fa") return handleStart2fa(dataset, store, body);
    if (rest === "/accuse/confirm") return handleConfirm(dataset, store, body);
    const reading = /^\/leads\/([^/]+)\/reading$/.exec(rest);
    if (reading) return handleReading(store, decodeURIComponent(reading[1]), body);
  }
  return json(404, { error: "not_found" });
}

function latencyFor(request: TransportRequest): number {
  if (request.path.endsWith("/pbc/request")) return LATENCY_MS.pull;
  if (request.path.endsWith("/reading")) return LATENCY_MS.reading;
  if (request.path.includes("/accuse/")) return LATENCY_MS.twoFactor;
  return LATENCY_MS.read;
}

/** Mock transport: waits a realistic delay, then answers from in-memory contract fixtures. */
export const mockTransport: Transport = async (request) => {
  await sleep(latencyFor(request));
  return route(request);
};
