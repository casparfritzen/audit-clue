"""Aikido-hardened FastAPI app implementing the frozen wire contract (CONTRACT.md section 4).

Overview:
    Thin routes over focused modules: `leads` (scanner -> scheme leads), `ledger`
    (parameterized lookups), `held` (PBC disk cache), `pbc` (single-entry pulls), `docview`
    (inert document views), `reading` (Gemini reading + nine checks), `accuse` (2FA sign-off)
    and `cortea` (live meter and claims). Deleted endpoints (`/graph`, `/copilot`,
    `/demo-mode`) do not exist.
    Hardening: 1 MiB JSON body cap, loopback-only CORS, security headers on every answer,
    sanitized error bodies (`{ error, message }`), API docs off unless
    `AUDIT_CLUE_ENABLE_API_DOCS=true`, allowlisted identifiers, confined cache paths and
    bound SQL parameters only. Final PBC pulls and Final accusations stay locked unless
    `ALLOW_MAIN_CASE_PBC` / `ALLOW_SUBMIT_ACCUSATION` are true.

Use cases:
    - `PYTHONPATH=. uvicorn backend.main:app --host 127.0.0.1 --port 8000` for the v7 UI.
    - `evals/contract_test.py` (ASGI or `--live`) and `backend/test_api.py`.
"""

from __future__ import annotations

import logging
import re
import threading
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response

from backend import accuse, cases, config, cortea, docview, evidence_actions, leads, ledger, pbc, reading
from backend.request_limit import RequestBodyLimit
from backend.schemas import (
    AccusationsResponse,
    ConfirmRequest,
    ConfirmResponse,
    DocViewResponse,
    EntryLookupResponse,
    HealthResponse,
    LeadDetail,
    LeadsResponse,
    OverviewResponse,
    PbcRequestBody,
    PbcRequestResponse,
    Reading,
    ReadingRequestBody,
    Start2faRequest,
    Start2faResponse,
)
from backend.security import (
    ApiError,
    sanitize_error_message,
    validate_dataset,
    validate_entry_number,
    validate_read_dataset,
    validate_safe_id,
)
from evals.hydrogen_intake_app import UPLOAD_PATH, _read_body, install_workbench_intake
from evals.hydrogen_intake_validation import MAX_SOURCE_BYTES, validate_upload_metadata

config.load_env_file()
logger = logging.getLogger("audit_clue.backend")


def _warm_leads() -> None:
    """Build the Practice lead bundle in the background so the first `/leads` is fast."""
    for dataset in ledger.available_datasets():
        try:
            leads.get_bundle(dataset)
        except Exception as exc:  # noqa: BLE001 - warm-up is best effort
            logger.warning("Lead warm-up failed for %s: %s", dataset, type(exc).__name__)


@asynccontextmanager
async def _lifespan(_app: FastAPI) -> AsyncIterator[None]:
    """Start the background lead warm-up; nothing to tear down."""
    threading.Thread(target=_warm_leads, name="leads-warmup", daemon=True).start()
    threading.Thread(target=ledger.probe_clickhouse, name="clickhouse-probe", daemon=True).start()
    yield


_docs = config.api_docs_enabled()
app = FastAPI(
    title="Audit Clue Workbench API",
    version="0.4.0",
    docs_url="/api/docs" if _docs else None,
    redoc_url=None,
    openapi_url="/api/openapi.json" if _docs else None,
    lifespan=_lifespan,
)

app.add_middleware(
    RequestBodyLimit,
    max_bytes=config.MAX_REQUEST_BODY_BYTES,
    streamed_post_paths=frozenset({UPLOAD_PATH}),
    streamed_post_pattern=re.compile(
        f"(?:{evidence_actions.VERSION_UPLOAD_PATH.pattern})|(?:{cases.CASE_FILE_UPLOAD_PATH.pattern})"
    ),
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=list(config.CORS_ALLOWED_ORIGINS),
    allow_credentials=False,
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["Content-Type", "Accept", "X-Request-Id"],
)
install_workbench_intake(app)
cases.install_case_routes(app)


@app.middleware("http")
async def security_headers_middleware(request: Request, call_next: Any) -> Any:
    """Apply security headers to every answer; route-specific values win."""
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    response.headers.setdefault("Cache-Control", "no-store")
    response.headers.setdefault("Permissions-Policy", "geolocation=(), microphone=(), camera=()")
    if request.scope["path"].startswith("/api/"):
        response.headers.setdefault("Content-Security-Policy", "default-src 'none'; frame-ancestors 'none'")
    return response


@app.exception_handler(ApiError)
async def api_error_handler(_request: Request, exc: ApiError) -> JSONResponse:
    """Contract error body: `{ "error": code, "message": text }`."""
    return JSONResponse(status_code=exc.status_code, content={"error": exc.code, "message": exc.message})


@app.exception_handler(accuse.DraftErrors)
async def draft_errors_handler(_request: Request, exc: accuse.DraftErrors) -> JSONResponse:
    """422 `{ errors: [{ index, field, message }] }` for semantic draft failures."""
    return JSONResponse(status_code=422, content={"error": "invalid_drafts", "errors": exc.errors})


@app.exception_handler(RequestValidationError)
async def validation_error_handler(_request: Request, exc: RequestValidationError) -> JSONResponse:
    """422 with per-field errors. Input values are never echoed (they may hold a passphrase)."""
    errors = []
    for item in exc.errors():
        loc = [part for part in item.get("loc", ()) if part != "body"]
        index = next((p for p in loc if isinstance(p, int)), -1)
        field = next((p for p in reversed(loc) if isinstance(p, str)), "body")
        errors.append({"index": index, "field": field, "message": sanitize_error_message(str(item.get("msg") or "Invalid value"))})
    return JSONResponse(status_code=422, content={"error": "invalid_body", "message": "Request body failed validation.", "errors": errors})


@app.exception_handler(Exception)
async def unhandled_exception_handler(_request: Request, exc: Exception) -> JSONResponse:
    """Never expose tracebacks, filesystem paths or env secrets."""
    logger.exception("Unhandled error: %s", type(exc).__name__)
    return JSONResponse(status_code=500, content={"error": "internal_error", "message": "Internal server error."})


# ---------------------------------------------------------------------------
# 4.1 - 4.5 read endpoints
# ---------------------------------------------------------------------------


@app.get("/api/health", response_model=HealthResponse)
def health() -> dict[str, Any]:
    """Engine, Gemini, Cortea token expiry, read-only Final locks and local datasets."""
    datasets = ledger.available_datasets()
    scan_seconds = next((b.scan_seconds for ds in datasets if (b := leads.cached_bundle(ds)) is not None), None)
    return {
        "engine": {"name": "clickhouse", "location": ledger.engine_location(), "scan_seconds": scan_seconds},
        "gemini": {"model": config.READING_MODEL, "reachable": None},
        "cortea": {"token_expires_at": cortea.token_expires_at()},
        "locks": {"final_pbc": not config.allow_main_case_pbc(), "final_accuse": not config.allow_submit_accusation()},
        "datasets": datasets,
    }


@app.get("/api/datasets/{dataset}/overview", response_model=OverviewResponse)
def get_overview(dataset: str) -> dict[str, Any]:
    """Ledger size plus Cortea's live meter and standing claims (`null` when unreachable)."""
    ds = validate_read_dataset(dataset)
    if ledger.ledger_path(ds) is None:
        raise ApiError(404, "dataset_not_loaded", f"No ledger for dataset '{ds}' on this server.")
    bundle = leads.cached_bundle(ds)
    rows, uniq = (bundle.ledger_rows, bundle.unique_entries) if bundle else ledger.ledger_counts(ds)
    usage, usage_at = cortea.fetch_usage(ds)
    claims, claims_at = cortea.fetch_claims(ds)
    return {
        "dataset": ds,
        "ledger_rows": rows,
        "unique_entries": uniq,
        "usage": usage,
        "usage_fetched_at": usage_at,
        "claims": claims,
        "claims_fetched_at": claims_at,
    }


@app.get("/api/datasets/{dataset}/leads", response_model=LeadsResponse)
def list_leads(dataset: str) -> dict[str, Any]:
    """Server-ordered schemes plus cleared look-alikes."""
    return leads.list_leads(validate_read_dataset(dataset))


@app.get("/api/datasets/{dataset}/leads/{lead_id}", response_model=LeadDetail)
def get_lead_detail(dataset: str, lead_id: str) -> dict[str, Any]:
    """Full investigation bundle for one scheme."""
    ds = validate_read_dataset(dataset)
    return leads.lead_detail(ds, validate_safe_id(lead_id, "lead_id"))


@app.get("/api/datasets/{dataset}/entries/{entry_number}", response_model=EntryLookupResponse)
def get_entry(dataset: str, entry_number: str) -> dict[str, Any]:
    """All journal lines of one Entry number (bound parameter, no free-form SQL)."""
    ds = validate_read_dataset(dataset)
    entry = validate_entry_number(entry_number)
    if ledger.ledger_path(ds) is None:
        raise ApiError(404, "dataset_not_loaded", f"No ledger for dataset '{ds}' on this server.")
    result = ledger.lookup_entry(ds, entry)
    if not result["rows"]:
        raise ApiError(404, "entry_not_found", f"{entry} is not in the {ds} ledger.")
    return result


# ---------------------------------------------------------------------------
# 4.6 - 4.8 PBC, documents, reading
# ---------------------------------------------------------------------------


@app.post("/api/datasets/{dataset}/pbc/request", response_model=PbcRequestResponse)
def request_pbc(dataset: str, body: PbcRequestBody) -> dict[str, Any]:
    """Pull or replay PBC documents for exactly one Entry number of one lead."""
    ds = validate_dataset(dataset)
    logger.info("pbc.request dataset=%s lead_id=%s transaction_id=%s", ds, body.lead_id, body.transaction_id)
    return pbc.request_pbc(ds, body.lead_id, body.transaction_id)


@app.get("/api/datasets/{dataset}/pbc/documents/{doc_id}", response_model=DocViewResponse)
def get_document_view(dataset: str, doc_id: str) -> dict[str, Any]:
    """Cache-only inert view of one held document."""
    ds = validate_dataset(dataset)
    return docview.document_view(ds, validate_safe_id(doc_id, "doc_id"))


@app.get("/api/datasets/{dataset}/pbc/documents/{doc_id}/image/{page}")
def get_document_image(dataset: str, doc_id: str, page: int) -> Response:
    """One raster page (PNG/JPEG) of a held document with locked-down headers."""
    ds = validate_dataset(dataset)
    data, media_type = docview.document_image(ds, validate_safe_id(doc_id, "doc_id"), page)
    return Response(content=data, media_type=media_type, headers=dict(docview.IMAGE_HEADERS))


@app.post("/api/datasets/{dataset}/leads/{lead_id}/reading", response_model=Reading)
def post_reading(dataset: str, lead_id: str, body: ReadingRequestBody | None = None) -> dict[str, Any]:
    """Gemini reading + nine deterministic checks over held documents (0 PBC units)."""
    ds = validate_dataset(dataset)
    clean = validate_safe_id(lead_id, "lead_id")
    force = bool(body.force) if body else False
    logger.info("reading dataset=%s lead_id=%s force=%s", ds, clean, force)
    return reading.run_reading(ds, clean, force)


# ---------------------------------------------------------------------------
# Evidence library actions (additive; see backend/evidence_actions.py). 0 PBC units.
# ---------------------------------------------------------------------------


@app.get("/api/datasets/{dataset}/evidence/history")
def evidence_history(dataset: str, request: Request) -> dict[str, Any]:
    """Recorded re-extractions and new versions of held documents and released records."""
    ds = validate_dataset(dataset)
    _, events = evidence_actions.services(request.app)
    return {"events": evidence_actions.history(events, ds)}


@app.post("/api/datasets/{dataset}/evidence/{kind}/{subject_id}/re-extract")
def evidence_reextract(dataset: str, kind: str, subject_id: str, request: Request) -> dict[str, Any]:
    """Parse a stored original again on the server and record a `re_extracted` event."""
    evidence_actions.require_same_origin(request)
    ds = validate_dataset(dataset)
    kind, clean = evidence_actions.validate_subject(kind, subject_id)
    _, events = evidence_actions.services(request.app)
    logger.info("evidence.re_extract dataset=%s kind=%s subject=%s", ds, kind, clean)
    return {"event": evidence_actions.reextract(events, ds, kind, clean)}


@app.post("/api/datasets/{dataset}/evidence/{kind}/{subject_id}/versions", status_code=201)
async def evidence_new_version(dataset: str, kind: str, subject_id: str, request: Request) -> JSONResponse:
    """Extract an uploaded replacement with Hydrogen intake and link it to the untouched original."""
    evidence_actions.require_same_origin(request)
    ds = validate_dataset(dataset)
    kind, clean = evidence_actions.validate_subject(kind, subject_id)
    document_type = request.query_params.get("document_type", "")
    filename = request.query_params.get("filename", "")
    media_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    with evidence_actions.intake_errors():
        validate_upload_metadata(document_type, filename, media_type)
    await run_in_threadpool(evidence_actions.subject_filename, ds, kind, clean)
    intake, events = await run_in_threadpool(evidence_actions.services, request.app)
    with evidence_actions.intake_errors():
        source = await _read_body(request, MAX_SOURCE_BYTES, "The file exceeds the 8 MiB upload limit.")
    logger.info("evidence.new_version dataset=%s kind=%s subject=%s bytes=%d", ds, kind, clean, len(source))
    event = await run_in_threadpool(
        evidence_actions.add_version, intake, events, ds, kind, clean, document_type, filename, media_type, source
    )
    return JSONResponse({"event": event}, status_code=201, headers={"Cache-Control": "no-store"})


@app.get("/api/datasets/{dataset}/evidence/held/{doc_id}/download")
def evidence_held_download(dataset: str, doc_id: str) -> Response:
    """Original bytes of a held document, or its stored extracted text when the bytes are absent."""
    ds = validate_dataset(dataset)
    data, media_type, filename, representation = evidence_actions.held_download(ds, validate_safe_id(doc_id, "doc_id"))
    headers = {
        **evidence_actions.DOWNLOAD_HEADERS,
        "Content-Disposition": f'attachment; filename="{filename}"',
        "X-Evidence-Representation": representation,
    }
    return Response(content=data, media_type=media_type, headers=headers)


@app.get("/api/datasets/{dataset}/evidence/versions/{document_id}/source")
def evidence_version_source(dataset: str, document_id: str, request: Request) -> Response:
    """Original bytes of a new version linked to one of this dataset's files."""
    ds = validate_dataset(dataset)
    intake, events = evidence_actions.services(request.app)
    data, filename = evidence_actions.version_source(intake, events, ds, document_id)
    headers = {
        **evidence_actions.DOWNLOAD_HEADERS,
        "Content-Disposition": f'attachment; filename="{filename}"',
        "X-Evidence-Representation": "original",
    }
    return Response(content=data, media_type="application/octet-stream", headers=headers)


# ---------------------------------------------------------------------------
# 4.9 accusations
# ---------------------------------------------------------------------------


@app.post("/api/datasets/{dataset}/accuse/start-2fa", response_model=Start2faResponse)
def accuse_start_2fa(dataset: str, body: Start2faRequest) -> dict[str, Any]:
    """Factor 1 passphrase, draft validation, frozen batch, one OTP."""
    ds = validate_dataset(dataset)
    drafts = [d.model_dump() for d in body.drafts]
    logger.info("accuse.start_2fa dataset=%s drafts=%d", ds, len(drafts))
    return accuse.start_2fa(ds, body.operator_passphrase, drafts)


@app.post("/api/datasets/{dataset}/accuse/confirm", response_model=ConfirmResponse)
def accuse_confirm(dataset: str, body: ConfirmRequest) -> dict[str, Any]:
    """Verify the OTP and submit the frozen batch to Cortea."""
    ds = validate_dataset(dataset)
    logger.info("accuse.confirm dataset=%s request_id=%s", ds, body.request_id)
    return accuse.confirm(ds, body.request_id, body.code)


@app.get("/api/datasets/{dataset}/accusations", response_model=AccusationsResponse)
def get_accusations(dataset: str) -> dict[str, Any]:
    """Live standing claims from Cortea; 503 when Cortea cannot be read (never a fabricated list)."""
    ds = validate_dataset(dataset)
    claims, fetched_at = cortea.fetch_claims(ds)
    if claims is None or fetched_at is None:
        raise ApiError(503, "cortea_unavailable", "Standing claims are unavailable: Cortea is not configured or not reachable.")
    return {"claims": claims, "fetched_at": fetched_at}
