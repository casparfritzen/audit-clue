"""Register local evidence upload, source review, and Practice intake on the workbench."""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import re
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from contextlib import ExitStack, asynccontextmanager, contextmanager
from datetime import datetime, timezone
from functools import partial
from ipaddress import ip_address
from pathlib import Path
from threading import Lock
from typing import Protocol, TypeVar
from urllib.parse import urlsplit

import clickhouse_connect
import uvicorn
from dotenv import dotenv_values
from fastapi import APIRouter, Depends, FastAPI, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response
from fastapi.routing import APIRoute
from pydantic import ValidationError
from starlette.requests import ClientDisconnect

from evals.clickhouse_ingest import DEFAULT_DATABASE
from evals.generate_intake_fixtures import practice_pdfs
from evals.hydrogen_intake_store import DATABASE_NAME, ClickHouseEvidenceEvents, ClickHouseIntakeStore
from evals.hydrogen_intake_validation import (
    DIGEST,
    MAX_REVIEW_BYTES,
    MAX_SOURCE_BYTES,
    MIME_EXTENSIONS,
    STRUCTURED_MIME_TYPES,
    IntakeError,
    ReviewRequest,
    Upload,
    validate_upload,
    validate_upload_metadata,
    verify_extraction,
)
from evals.practice_case_neon import read_case_with_neon
from evals.practice_cases import (
    CASE_PATH,
    CaseCommand,
    CaseSnapshot,
    ClickHousePracticeCaseStore,
    ConfirmCase,
    PracticeCaseService,
    SignoffCase,
    case_id_or_404,
    initialize_practice_case_schema,
)
from evals.structured_intake import extract_structured
from evals.repo_vertex import (
    REPO_GOOGLE_PROJECT_ROOT_ENV,
    configured_project_root,
    repo_vertex_configured,
)

_LOCAL_AUTHORITY = r"(?:localhost|127\.0\.0\.1|\[::1\])(?::[0-9]{1,5})?"
_LOCAL_ORIGIN = rf"https?://{_LOCAL_AUTHORITY}"
_PROJECT_ROOT_ENV = REPO_GOOGLE_PROJECT_ROOT_ENV
_DATABASE_ENV = "AUDIT_CLUE_INTAKE_CLICKHOUSE_DATABASE"
_INTAKE_PREFIX = "/api/intake"
_DOCUMENTS_PATH = "/documents"
UPLOAD_PATH = f"{_INTAKE_PREFIX}{_DOCUMENTS_PATH}"
_SUMMARY_KEYS = (
    "document_id", "document_type", "filename", "media_type", "model_version", "created_at", "review",
)
_SOURCE_HEADERS = {
    "Cache-Control": "no-store",
    "Content-Disposition": "inline",
    "Content-Security-Policy": (
        "default-src 'none'; frame-ancestors 'self' http://localhost:* http://127.0.0.1:* http://[::1]:*; "
        "form-action 'none'; base-uri 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "SAMEORIGIN",
    "Referrer-Policy": "no-referrer",
}
logger = logging.getLogger(__name__)
CaseCommandType = TypeVar("CaseCommandType", bound=CaseCommand)


class IntakeStore(Protocol):
    """The storage operations used by the routes and offline tests."""

    def list_documents(self) -> list[dict]:
        """Return all document summaries."""

    def get_document(self, document_id: str) -> dict | None:
        """Return the document and latest review if present."""

    def get_source(self, document_id: str) -> tuple[bytes, str] | None:
        """Return the bytes and storage-verified MIME type if present."""

    def save_document(self, upload: Upload, document: dict) -> None:
        """Persist immutable extraction and source."""

    def append_review(self, document_id: str, review: dict) -> None:
        """Persist the next review event."""


class EvidenceEventStore(Protocol):
    """Append-only Evidence library history shared by the backend's evidence actions."""

    def ready(self) -> None:
        """Raise when the event table cannot be read."""

    def list_events(self, dataset: str) -> list[dict]:
        """Return one dataset's events in time order."""

    def append_event(self, event: dict) -> None:
        """Persist one event."""


def _store_call(action: Callable, *args):
    """Call storage with a safe, retryable error at the HTTP boundary."""
    try:
        return action(*args)
    except Exception as error:
        logger.warning("intake_storage_failed operation=%s kind=%s", action.__name__, type(error).__name__)
        raise IntakeError(503, "Intake storage is unavailable. Retry shortly.") from None


def _guard_intake_request(request: Request) -> None:
    """Require loopback locally and an explicit host in the IAM-protected Cloud Run app."""
    hosts = request.headers.getlist("host")
    shared_hosts = getattr(request.app.state, "intake_shared_hosts", ())
    if shared_hosts:
        if len(hosts) != 1 or hosts[0].lower() not in shared_hosts:
            raise IntakeError(403, "Use the configured workbench host to access intake documents.")
        if request.method == "POST":
            origins = request.headers.getlist("origin")
            allowed_origins = (
                f"https://{hosts[0].lower()}",
                "http://localhost:15142",
                "http://127.0.0.1:15142",
            )
            if origins or "sec-fetch-mode" in request.headers:
                if len(origins) != 1 or origins[0] not in allowed_origins:
                    raise IntakeError(403, "Use the workbench origin to change intake documents.")
        return

    client = request.client
    try:
        address = ip_address(client.host) if client else None
    except ValueError:
        address = None
    if (
        address is None
        or not address.is_loopback
        or len(hosts) != 1
        or re.fullmatch(_LOCAL_AUTHORITY, hosts[0], re.IGNORECASE) is None
    ):
        raise IntakeError(403, "Use the local workbench to access intake documents.")

    if request.method == "POST":
        origins = request.headers.getlist("origin")
        if not origins and "sec-fetch-mode" not in request.headers:
            return
        if len(origins) != 1 or re.fullmatch(_LOCAL_ORIGIN, origins[0]) is None:
            raise IntakeError(403, "Use the local workbench to change intake documents.")


class IntakeRoute(APIRoute):
    """Apply the intake guard and error response only to intake endpoints."""

    def get_route_handler(self) -> Callable[[Request], Awaitable[Response]]:
        """Wrap an intake endpoint before dependencies or request processing."""
        handle = super().get_route_handler()

        async def safe_handler(request: Request) -> Response:
            """Reject nonlocal access and send readable, safe intake errors."""
            try:
                _guard_intake_request(request)
                return await handle(request)
            except IntakeError as error:
                return JSONResponse(
                    {"detail": str(error)}, status_code=error.status, headers={"Cache-Control": "no-store"}
                )

        return safe_handler


def _digest_or_404(document_id: str) -> None:
    """Treat IDs outside the digest namespace as missing documents."""
    if DIGEST.fullmatch(document_id) is None:
        raise IntakeError(404, "Document not found.")


async def _read_body(request: Request, cap: int, limit_detail: str) -> bytes:
    """Read an ASGI body once, bounding buffered bytes even without Content-Length."""
    length_header = request.headers.get("content-length")
    if length_header is not None:
        if not length_header.isascii() or not length_header.isdecimal() or len(length_header) > 16:
            raise IntakeError(400, "Invalid Content-Length.")
        if int(length_header) > cap:
            raise IntakeError(413, limit_detail)
    buffer = bytearray()
    try:
        async for chunk in request.stream():
            if len(buffer) + len(chunk) > cap:
                raise IntakeError(413, limit_detail)
            buffer.extend(chunk)
    except ClientDisconnect:
        raise IntakeError(400, "The request was interrupted.") from None
    return bytes(buffer)


def _content_type(request: Request) -> str:
    """Read the base media type independent of optional header parameters."""
    return request.headers.get("content-type", "").split(";", 1)[0].strip().lower()


async def _case_command(request: Request, command_type: type[CaseCommandType]) -> CaseCommandType:
    """Parse the bounded command and return a client-safe validation error."""
    if _content_type(request) != "application/json":
        raise IntakeError(415, "Send the Practice case command as JSON.")
    body = await _read_body(request, MAX_REVIEW_BYTES, "The Practice case command exceeds the supported size.")
    try:
        return command_type.model_validate_json(body)
    except ValidationError:
        raise IntakeError(422, "Provide a valid revision and the required Practice case fields.") from None


def _case_json(snapshot: CaseSnapshot) -> JSONResponse:
    """Send a typed snapshot without allowing browser caches to hold a prior revision."""
    return JSONResponse(snapshot.model_dump(mode="json"), headers={"Cache-Control": "no-store"})


def _utc_now() -> str:
    """Produce the timestamp format shared by staging and ClickHouse."""
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


class IntakeService:
    """Validate, extract and durably store a document or the auditor's next review."""

    def __init__(
        self,
        store: IntakeStore,
        extractor: Callable[[Upload], dict],
        *,
        practice_store: ClickHousePracticeCaseStore | None = None,
        neon_reader: Callable[[list[dict], str], dict] = read_case_with_neon,
        events: EvidenceEventStore | None = None,
    ) -> None:
        """Keep the dependencies and locks shared across uploads and replays."""
        self.store = store
        self.extractor = extractor
        self.events = events
        self.upload_lock = Lock()
        self.review_lock = Lock()
        self.practice_cases = (
            PracticeCaseService(practice_store, self.ingest, neon_reader) if practice_store is not None else None
        )

    def read_document(self, document_id: str) -> dict:
        """Retrieve the requested document or return a consistent 404."""
        _digest_or_404(document_id)
        document = _store_call(self.store.get_document, document_id)
        if document is None:
            raise IntakeError(404, "Document not found.")
        return document

    def ingest(
        self, document_type: str, filename: str, media_type: str, source: bytes,
        validate_document: Callable[[dict], object] | None = None,
    ) -> tuple[int, dict]:
        """Serialize uploads across deduplication, inference, validation, and storage."""
        upload = validate_upload(document_type, filename, media_type, source)
        with self.upload_lock:
            existing = _store_call(self.store.get_document, upload.document_id)
            if existing is not None:
                if validate_document is not None:
                    validate_document(existing)
                return 200, existing

            extraction = (
                extract_structured(upload) if upload.media_type in STRUCTURED_MIME_TYPES
                else self._extract_visual(upload)
            )
            document = {
                "document_id": upload.document_id,
                "document_type": upload.document_type,
                "filename": upload.filename,
                "media_type": upload.media_type,
                "created_at": _utc_now(),
                "review": None,
                "page_count": len(upload.page_texts),
                **extraction,
            }
            if validate_document is not None:
                validate_document(document)
            _store_call(self.store.save_document, upload, document)
            persisted = _store_call(self.store.get_document, upload.document_id)
            if persisted is None:
                raise IntakeError(503, "The upload has not been confirmed in storage. Retry shortly.")
            return 201, persisted

    def _extract_visual(self, upload: Upload) -> dict:
        """Run Hydrogen and verify the returned PDF or image page citations."""
        try:
            candidate = self.extractor(upload)
        except IntakeError:
            raise
        except Exception as error:
            logger.warning("intake_extractor_failed kind=%s", type(error).__name__)
            raise IntakeError(503, "Hydrogen is unavailable. Retry the upload.") from None
        return verify_extraction(upload, candidate)

    def load_practice(self) -> list[dict]:
        """Ingest both generated sources and return summaries after confirmed writes."""
        documents = []
        for document_type, filename, source in practice_pdfs():
            _, document = self.ingest(document_type, filename, "application/pdf", source)
            documents.append({key: document[key] for key in _SUMMARY_KEYS})
        return documents

    def persist_review(self, document_id: str, review: ReviewRequest, review_id: str) -> dict:
        """Add a review only if the caller saw the current decision."""
        with self.review_lock:
            document = self.read_document(document_id)
            current = document["review"]
            current_id = current["review_id"] if current is not None else None
            if review_id == current_id:
                return document
            if review.expected_review_id != current_id:
                raise IntakeError(409, "The review changed. Reload the document before saving.")
            event = {
                "review_id": review_id,
                "decision": review.decision,
                "reviewer": review.reviewer,
                "note": review.note,
                "reviewed_at": _utc_now(),
            }
            _store_call(self.store.append_review, document_id, event)
            updated = _store_call(self.store.get_document, document_id)
            if updated is None or (updated["review"] or {}).get("review_id") != review_id:
                raise IntakeError(503, "The review has not been confirmed in storage. Retry shortly.")
            return updated


def install_workbench_intake(app: FastAPI, *, service: IntakeService | None = None) -> None:
    """Attach intake routes to the normal API, opening its ClickHouse store on first use."""
    active_service = service
    resources = ExitStack()
    init_lock = Lock()

    def get_service() -> IntakeService:
        """Initialize a single service per workbench lifespan and retry failed opens."""
        nonlocal active_service
        with init_lock:
            if active_service is None:
                active_service = _configured_intake(resources)
            return active_service

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        """Release intake resources on shutdown without altering the core API lifecycle."""
        nonlocal active_service
        try:
            yield
        finally:
            await run_in_threadpool(resources.close)
            active_service = service

    router = APIRouter(prefix=_INTAKE_PREFIX, route_class=IntakeRoute, lifespan=lifespan)
    # The Evidence library actions in backend/main.py reuse this one lazily opened service.
    app.state.intake_service = get_service
    use_service = Depends(get_service)

    def get_case_service(case_id: str, intake: IntakeService = use_service) -> PracticeCaseService:
        """Resolve Practice case storage while leaving regular intake available."""
        case_id_or_404(case_id)
        if intake.practice_cases is None:
            raise IntakeError(503, "Practice case storage is unavailable. Retry shortly.")
        return intake.practice_cases

    use_case_service = Depends(get_case_service)

    @router.get(_DOCUMENTS_PATH)
    def list_documents(intake: IntakeService = use_service) -> JSONResponse:
        """List persisted documents with their newest decisions."""
        return JSONResponse(
            {"documents": _store_call(intake.store.list_documents)}, headers={"Cache-Control": "no-store"}
        )

    @router.post(_DOCUMENTS_PATH)
    async def upload_document(request: Request, intake: IntakeService = use_service) -> JSONResponse:
        """Accept a bounded, validated byte upload and extract or reuse its result."""
        document_type = request.query_params.get("document_type", "")
        filename = request.query_params.get("filename", "")
        media_type = _content_type(request)
        validate_upload_metadata(document_type, filename, media_type)
        source = await _read_body(request, MAX_SOURCE_BYTES, "The file exceeds the 8 MiB upload limit.")
        status, document = await run_in_threadpool(intake.ingest, document_type, filename, media_type, source)
        return JSONResponse(document, status_code=status, headers={"Cache-Control": "no-store"})

    @router.post("/demo/practice")
    def load_practice(intake: IntakeService = use_service) -> JSONResponse:
        """Extract and store the paired synthetic Practice documents."""
        return JSONResponse({"documents": intake.load_practice()}, headers={"Cache-Control": "no-store"})

    @router.post(CASE_PATH, response_model=CaseSnapshot)
    def create_practice_case(case_id: str, cases: PracticeCaseService = use_case_service) -> JSONResponse:
        """Create or replay a proposed reconciliation for the client-generated ID."""
        return _case_json(cases.create(case_id))

    @router.get(CASE_PATH, response_model=CaseSnapshot)
    def get_practice_case(case_id: str, cases: PracticeCaseService = use_case_service) -> JSONResponse:
        """Read the current Practice case, including any signed receipt."""
        return _case_json(cases.get(case_id))

    @router.post(f"{CASE_PATH}/confirm", response_model=CaseSnapshot)
    async def confirm_practice_case(
        case_id: str, request: Request, cases: PracticeCaseService = use_case_service,
    ) -> JSONResponse:
        """Record confirmation of the exact matches at the supplied revision."""
        command = await _case_command(request, ConfirmCase)
        return _case_json(await run_in_threadpool(cases.confirm, case_id, command))

    @router.post(f"{CASE_PATH}/read", response_model=CaseSnapshot)
    async def read_practice_case(
        case_id: str, request: Request, cases: PracticeCaseService = use_case_service,
    ) -> JSONResponse:
        """Request a Neon reading of the confirmed revision."""
        command = await _case_command(request, CaseCommand)
        return _case_json(await run_in_threadpool(cases.read, case_id, command))

    @router.post(f"{CASE_PATH}/signoff", response_model=CaseSnapshot)
    async def signoff_practice_case(
        case_id: str, request: Request, cases: PracticeCaseService = use_case_service,
    ) -> JSONResponse:
        """Record the internal auditor receipt after a reconciled Neon result."""
        command = await _case_command(request, SignoffCase)
        return _case_json(await run_in_threadpool(cases.signoff, case_id, command))

    @router.get("/documents/{document_id}")
    def get_document(document_id: str, intake: IntakeService = use_service) -> JSONResponse:
        """Return the immutable extraction and latest review."""
        return JSONResponse(intake.read_document(document_id), headers={"Cache-Control": "no-store"})

    @router.get("/documents/{document_id}/source")
    def get_source(document_id: str, intake: IntakeService = use_service) -> Response:
        """Serve verified source bytes as a page preview or structured attachment."""
        _digest_or_404(document_id)
        source = _store_call(intake.store.get_source, document_id)
        if source is None:
            raise IntakeError(404, "Document not found.")
        data, media_type = source
        if media_type not in MIME_EXTENSIONS:
            raise IntakeError(503, "The source type could not be confirmed in storage.")
        headers = _SOURCE_HEADERS
        if media_type in STRUCTURED_MIME_TYPES:
            headers = {**_SOURCE_HEADERS, "Content-Disposition": "attachment"}
        return Response(data, media_type=media_type, headers=headers)

    @router.post("/documents/{document_id}/reviews")
    async def save_review(
        document_id: str, request: Request, intake: IntakeService = use_service,
    ) -> JSONResponse:
        """Record an idempotent review conditional on the expected review ID."""
        _digest_or_404(document_id)
        if _content_type(request) != "application/json":
            raise IntakeError(415, "Send the review as JSON.")
        body = await _read_body(request, MAX_REVIEW_BYTES, "The review exceeds the supported size.")
        try:
            review = ReviewRequest.model_validate_json(body)
        except ValidationError:
            raise IntakeError(422, "Provide a valid decision, reviewer, note, and expected review ID.") from None
        expected = review.expected_review_id
        if expected is not None and DIGEST.fullmatch(expected) is None:
            raise IntakeError(422, "Provide a valid expected review ID or null.")
        event_key = json.dumps([document_id, expected, review.decision, review.reviewer, review.note])
        review_id = hashlib.sha256(event_key.encode("ascii")).hexdigest()
        document = await run_in_threadpool(intake.persist_review, document_id, review, review_id)
        return JSONResponse(document, headers={"Cache-Control": "no-store"})

    app.include_router(router)


def create_app(
    store: IntakeStore,
    extractor: Callable[[Upload], dict],
    *,
    practice_store: ClickHousePracticeCaseStore | None = None,
    neon_reader: Callable[[list[dict], str], dict] = read_case_with_neon,
) -> FastAPI:
    """Build an injectable standalone app for offline tests."""
    app = FastAPI(title="Audit Clue hydrogen intake", docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(
        CORSMiddleware,
        allow_origin_regex=_LOCAL_ORIGIN,
        allow_methods=["GET", "POST"],
        allow_headers=["Content-Type"],
    )
    install_workbench_intake(app, service=IntakeService(
        store, extractor, practice_store=practice_store, neon_reader=neon_reader,
    ))
    return app


def _clickhouse_client(project_root: Path | None) -> clickhouse_connect.driver.Client:
    """Use existing ClickHouse keys from explicit repo files and the launch environment."""
    config_keys = (
        "CLICKHOUSE_HOST", "CLICKHOUSE_URL", "CLICKHOUSE_PORT", "CLICKHOUSE_USER",
        "CLICKHOUSE_PASSWORD", "CLICKHOUSE_SECURE",
    )
    values = {}
    if project_root is not None:
        for relative_path in (".env", "app/audit-clue/.env"):
            path = (project_root / relative_path).resolve()
            if path.is_relative_to(project_root) and path.is_file():
                file_values = dotenv_values(path, interpolate=False)
                values.update({key: file_values[key] for key in config_keys if key in file_values})
    values.update({key: os.environ[key] for key in config_keys if key in os.environ})
    url_value = values.get("CLICKHOUSE_URL") or ""
    if url_value and "://" not in url_value:
        url_value = f"//{url_value}"
    url = urlsplit(url_value)
    host = values.get("CLICKHOUSE_HOST") or url.hostname
    if not host:
        raise RuntimeError("The ClickHouse host is missing.")
    port = int(values.get("CLICKHOUSE_PORT") or url.port or 8443)
    secure_value = str(values.get("CLICKHOUSE_SECURE") or "").strip().lower()
    secure = secure_value in {"1", "true", "yes"} if secure_value else (url.scheme == "https" or port == 8443)
    return clickhouse_connect.get_client(
        host=host,
        port=port,
        username=values.get("CLICKHOUSE_USER") or "default",
        password=values.get("CLICKHOUSE_PASSWORD") or "",
        secure=secure,
        connect_timeout=10,
        send_receive_timeout=30,
        query_retries=0,
        autogenerate_session_id=False,
        dedicated_pool=True,
    )


@contextmanager
def _open_intake(project_root: Path | None, database: str) -> Iterator[IntakeService]:
    """Own one ClickHouse client, including failed schema initialization."""
    from evals.hydrogen_intake_extract import HydrogenExtractor

    client = _clickhouse_client(project_root)
    try:
        store = ClickHouseIntakeStore(client, database)
        events = ClickHouseEvidenceEvents(client, database)
        if project_root is None:
            store.check_schema()
        else:
            store.initialize()
            try:
                events.initialize()
            except Exception as error:
                logger.warning("evidence_events_startup_failed kind=%s", type(error).__name__)

        practice_store = None
        ledger_database = (os.environ.get("CLICKHOUSE_DATABASE") or DEFAULT_DATABASE).strip()
        try:
            practice_store = ClickHousePracticeCaseStore(client, database, ledger_database)
            if project_root is not None:
                initialize_practice_case_schema(client, database)
        except Exception as error:
            logger.warning("practice_case_startup_failed kind=%s", type(error).__name__)
        yield IntakeService(
            store,
            HydrogenExtractor(project_root),
            practice_store=practice_store,
            neon_reader=partial(read_case_with_neon, project_root=project_root),
            events=events,
        )
    finally:
        try:
            client.close()
        except Exception as error:
            logger.warning("intake_close_failed kind=%s", type(error).__name__)


def _configured_intake(resources: ExitStack) -> IntakeService:
    """Read the explicit intake opt-in and initialize only its named database."""
    project_root = configured_project_root()
    database = os.environ.get(_DATABASE_ENV)
    if not repo_vertex_configured() or not database:
        raise IntakeError(503, f"Intake is disabled. Configure repo Vertex and set {_DATABASE_ENV}.")
    if DATABASE_NAME.fullmatch(database) is None:
        raise IntakeError(503, "The intake ClickHouse database name is invalid.")

    try:
        if project_root is not None:
            project_root = project_root.resolve(strict=True)
            env_file = (project_root / ".env").resolve(strict=True)
            cloud_profile = (project_root / ".gcloud").resolve(strict=True)
            cloud_sdk = (project_root / ".gcloud-sdk").resolve(strict=True)
            if not (
                env_file.is_file()
                and cloud_profile.is_dir()
                and cloud_sdk.is_dir()
                and all(path.is_relative_to(project_root) for path in (env_file, cloud_profile, cloud_sdk))
            ):
                raise ValueError("The repo intake paths are invalid.")
        return resources.enter_context(_open_intake(project_root, database))
    except Exception as error:
        logger.warning("intake_startup_failed kind=%s", type(error).__name__)
        raise IntakeError(503, "Could not open intake. Check the repo project root and ClickHouse settings.") from None


def main() -> None:
    """Launch the normal workbench API with the existing explicit intake flags."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project-root", type=Path, required=True)
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--clickhouse-database", required=True)
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("--port must be between 1 and 65535")
    if DATABASE_NAME.fullmatch(args.clickhouse_database) is None:
        parser.error("--clickhouse-database is not a valid database identifier")

    os.environ[_PROJECT_ROOT_ENV] = str(args.project_root.resolve())
    os.environ[_DATABASE_ENV] = args.clickhouse_database
    uvicorn.run(
        "backend.main:app", host="127.0.0.1", port=args.port, workers=1,
        access_log=False, proxy_headers=False,
    )


if __name__ == "__main__":
    main()
