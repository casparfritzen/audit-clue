/// <reference types="vite/client" />

interface ImportMetaEnv {
  /** Optional FastAPI origin override, e.g. "http://localhost:8000". */
  readonly VITE_API_BASE?: string;
  /** Set to "1" in `vite dev` only to serve the dev mock adapter instead of FastAPI. */
  readonly VITE_MOCK?: string;
  /** Set to "1" ONLY by `scripts/deploy-warroom.sh` when staging the password-gated War-Room preview. */
  readonly VITE_WARROOM_PREVIEW?: string;
}

interface ImportMeta {
  readonly env: ImportMetaEnv;
}
