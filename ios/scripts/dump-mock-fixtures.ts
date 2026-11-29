/**
 * Dumps every CONTRACT §4 payload shape that the web dev mock adapter
 * (`frontend/src/api/mockAdapter.ts`) answers into JSON files for the iOS
 * decoding tests and SwiftUI previews. The iOS app never loads these files at
 * runtime; they live in `AuditClue/Preview Content/Fixtures/` (a development
 * asset path) and in the unit-test bundle.
 *
 * Run from `app/audit-clue/ios`:  bun scripts/dump-mock-fixtures.ts
 */
import { mkdirSync, writeFileSync } from "node:fs";
import { join } from "node:path";

// The mock adapter sleeps with `window.setTimeout`. Bun has no `window`.
(globalThis as Record<string, unknown>).window = globalThis;

const { mockTransport } = await import("../../frontend/src/api/mockAdapter.ts");

const outDir = join(import.meta.dir, "..", "AuditClue", "Preview Content", "Fixtures");
mkdirSync(outDir, { recursive: true });

type Method = "GET" | "POST";

async function call(method: Method, path: string, body?: unknown): Promise<{ status: number; body: any }> {
  const res = await mockTransport({ method, path, body, timeoutMs: 60_000 });
  return res as { status: number; body: any };
}

function save(name: string, status: number, body: unknown): void {
  writeFileSync(join(outDir, `${name}.json`), `${JSON.stringify(body, null, 2)}\n`);
  console.log(`${status} ${name}.json`);
}

async function dump(name: string, method: Method, path: string, body?: unknown): Promise<any> {
  const res = await call(method, path, body);
  save(name, res.status, res.body);
  return res.body;
}

await dump("health", "GET", "/api/health");
for (const ds of ["practice", "final"]) {
  await dump(`overview-${ds}`, "GET", `/api/datasets/${ds}/overview`);
}
const leads = await dump("leads-practice", "GET", "/api/datasets/practice/leads");
await dump("accusations-practice", "GET", "/api/datasets/practice/accusations");

const all = [...leads.leads, ...leads.lookalikes];
const seenDocs = new Set<string>();
for (const lead of all) {
  const detail = await dump(`lead-${lead.lead_id}`, "GET", `/api/datasets/practice/leads/${lead.lead_id}`);
  for (const doc of detail.documents) {
    if (seenDocs.has(doc.document_id)) continue;
    seenDocs.add(doc.document_id);
    const view = await call("GET", `/api/datasets/practice/pbc/documents/${doc.document_id}`);
    save(`doc-${view.body.view.kind}-${doc.document_id}`, view.status, view.body);
  }
}

// Entry drill-down for the first entry of the attributed scheme.
const attributed = all.find((lead) => lead.state === "actor_named") ?? all[0];
const attributedDetail = (await call("GET", `/api/datasets/practice/leads/${attributed.lead_id}`)).body;
const firstEntry = attributedDetail.entries[0].entry_number;
await dump("entry-lookup", "GET", `/api/datasets/practice/entries/${firstEntry}`);

// PBC outcomes: cached replay, then each scripted outcome on the cut-off scheme.
const held = attributedDetail.entries.find((e: any) => e.pull === "held");
if (held) {
  await dump("pbc-cached", "POST", "/api/datasets/practice/pbc/request", {
    lead_id: attributed.lead_id,
    transaction_id: held.entry_number,
  });
}
const cutoff = all.find((lead) => lead.state === "no_docs");
if (cutoff) {
  const scripts: Array<[string, string]> = [
    ["pbc-no-evidence", "GJ-2095-0041911"],
    ["pbc-unavailable", "GJ-2096-0000316"],
    ["pbc-fetched", "GJ-2095-0041872"],
  ];
  for (const [name, entry] of scripts) {
    await dump(name, "POST", "/api/datasets/practice/pbc/request", { lead_id: cutoff.lead_id, transaction_id: entry });
  }
  await dump("reading", "POST", `/api/datasets/practice/leads/${cutoff.lead_id}/reading`, {});
}
await dump("error-pbc-locked", "POST", "/api/datasets/final/pbc/request", {
  lead_id: (await call("GET", "/api/datasets/final/leads")).body.leads.find((l: any) => l.state === "no_docs")?.lead_id ?? "x",
  transaction_id: "GJ-2095-0041911",
});

// 2FA: 401, 403, 422, 200, then confirm not verified, correct/wrong, rejected.
const reading = attributedDetail.reading;
const draft = {
  name: reading.named_actor.name,
  employee_id: reading.named_actor.employee_id,
  transaction_ids: attributedDetail.entries.filter((e: any) => e.pull === "held").map((e: any) => e.entry_number),
  document_ids: attributedDetail.documents.map((d: any) => d.document_id),
  reasoning: reading.draft_reasoning,
};
await dump("error-401", "POST", "/api/datasets/practice/accuse/start-2fa", { operator_passphrase: "wrong", drafts: [draft] });
await dump("error-403", "POST", "/api/datasets/practice/accuse/start-2fa", { operator_passphrase: "locked", drafts: [draft] });
await dump("error-422", "POST", "/api/datasets/practice/accuse/start-2fa", {
  operator_passphrase: "ok",
  drafts: [{ ...draft, reasoning: "short" }],
});
const challenge = await dump("start-2fa", "POST", "/api/datasets/practice/accuse/start-2fa", {
  operator_passphrase: "operator",
  drafts: [draft],
});
await dump("confirm-not-verified", "POST", "/api/datasets/practice/accuse/confirm", {
  request_id: challenge.request_id,
  code: "000000",
});
await dump("confirm-receipts", "POST", "/api/datasets/practice/accuse/confirm", {
  request_id: challenge.request_id,
  code: "123456",
});
await dump("accusations-after", "GET", "/api/datasets/practice/accusations");
