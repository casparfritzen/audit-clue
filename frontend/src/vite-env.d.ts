/// <reference types="vite/client" />

interface ImportMetaEnv {
  /** Optional FastAPI origin override, e.g. "http://localhost:8000". */
  readonly VITE_API_BASE?: string;
  /** Set to "1" in `vite dev` only to serve the dev mock adapter instead of FastAPI. */
  readonly VITE_MOCK?: string;
  /** Set to "1" for the Google-gated, Practice-only Workbench build. */
  readonly VITE_WARROOM_PRACTICE?: string;
}

interface ImportMeta {
  readonly env: ImportMetaEnv;
}
