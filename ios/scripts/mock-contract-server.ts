/**
 * DEV-ONLY contract mock server for exercising the iOS app's document, reading and sign-off
 * screens when the local backend holds no PBC documents. It serves the web dev mock adapter
 * (`frontend/src/api/mockAdapter.ts`) over HTTP on 127.0.0.1, so the app runs its real network
 * code path against CONTRACT §4 shapes. The app itself contains no fixtures.
 *
 * Raster pages in the mock are inline SVG `data:` URIs. This server rewrites them to the contract
 * route `/api/datasets/{ds}/pbc/documents/{doc_id}/image/{page}` and serves a PNG rendered from
 * the SVG with macOS QuickLook (`qlmanage`), or answers 404 when no PNG could be made.
 *
 * Run from `app/audit-clue/ios`:  bun scripts/mock-contract-server.ts [port]   (default 8020)
 * Point the app at it in Settings. Screenshots taken this way are labelled "mock contract server".
 */
import { execFileSync } from "node:child_process";
import { existsSync, mkdtempSync, readFileSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

(globalThis as Record<string, unknown>).window = globalThis;
const { mockTransport } = await import("../../frontend/src/api/mockAdapter.ts");

const port = Number(process.argv[2] ?? 8020);
const workDir = mkdtempSync(join(tmpdir(), "auditclue-mock-"));
const pages = new Map<string, string>(); // "ds:doc:page" -> data URI

function rewritePages(path: string, body: any): any {
  const ds = /^\/api\/datasets\/([^/]+)/.exec(path)?.[1] ?? "practice";
  if (body && typeof body === "object" && body.view?.kind === "image" && Array.isArray(body.view.pages)) {
    body.view.pages = body.view.pages.map((page: string, index: number) => {
      if (!page.startsWith("data:")) return page;
      pages.set(`${ds}:${body.document_id}:${index}`, page);
      return `/api/datasets/${ds}/pbc/documents/${body.document_id}/image/${index}`;
    });
  }
  return body;
}

function renderPng(key: string): Uint8Array | null {
  const uri = pages.get(key);
  if (!uri) return null;
  const safe = key.replace(/[^A-Za-z0-9_-]/g, "_");
  const svgPath = join(workDir, `${safe}.svg`);
  const pngPath = `${svgPath}.png`;
  if (!existsSync(pngPath)) {
    const svg = decodeURIComponent(uri.slice(uri.indexOf(",") + 1));
    writeFileSync(svgPath, svg);
    try {
      execFileSync("qlmanage", ["-t", "-s", "1100", "-o", workDir, svgPath], { stdio: "ignore" });
    } catch {
      return null;
    }
  }
  return existsSync(pngPath) ? new Uint8Array(readFileSync(pngPath)) : null;
}

Bun.serve({
  hostname: "127.0.0.1",
  port,
  async fetch(request) {
    const url = new URL(request.url);
    const path = url.pathname;
    const image = /^\/api\/datasets\/([^/]+)\/pbc\/documents\/([^/]+)\/image\/(\d+)$/.exec(path);
    if (image) {
      const png = renderPng(`${image[1]}:${image[2]}:${image[3]}`);
      return png
        ? new Response(png, { headers: { "Content-Type": "image/png" } })
        : Response.json({ error: "page_not_found" }, { status: 404 });
    }
    const method = request.method === "POST" ? "POST" : "GET";
    let body: unknown = undefined;
    if (method === "POST") {
      try {
        body = await request.json();
      } catch {
        body = {};
      }
    }
    const result = await mockTransport({ method, path, body, timeoutMs: 90_000 });
    console.log(`${result.status} ${method} ${path}`);
    return Response.json(rewritePages(path, result.body), { status: result.status });
  },
});
console.log(`mock contract server on http://127.0.0.1:${port}`);
