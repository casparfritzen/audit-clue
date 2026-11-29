/**
 * HTTP transport seam shared by the real `fetch` transport and the dev-only mock adapter.
 * Both return the raw status and parsed JSON body so `client.ts` handles success and error
 * codes on one code path.
 */

export interface TransportRequest {
  method: "GET" | "POST";
  /** Path that starts with `/api/`. */
  path: string;
  body?: unknown;
  timeoutMs: number;
}

export interface TransportResponse {
  status: number;
  body: unknown;
}

export type Transport = (request: TransportRequest) => Promise<TransportResponse>;
