/**
 * Names the ledger engine from `/api/health` so the UI never claims ClickHouse when the
 * backend answered from its local DuckDB fallback (`engine.location === "unknown"`).
 */
import type { Loadable } from "../state/loadable";
import type { HealthResponse } from "../types/contract";

/** "ClickHouse Cloud" / "ClickHouse (local)" when ClickHouse serves ledger lookups, else "local ledger". */
export function ledgerEngineLabel(health: Loadable<HealthResponse>): string {
  const location = health.data?.engine.location;
  if (location === "cloud") return "ClickHouse Cloud";
  if (location === "local") return "ClickHouse (local)";
  return "local ledger";
}
