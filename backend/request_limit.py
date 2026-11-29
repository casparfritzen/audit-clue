"""Bound JSON request buffering before handing requests to FastAPI."""

import re

from starlette.datastructures import Headers
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send


class RequestBodyLimit:
    """Accept write requests up to a fixed byte limit, including streamed bodies."""

    def __init__(
        self,
        app: ASGIApp,
        max_bytes: int,
        streamed_post_paths: frozenset[str] = frozenset(),
        streamed_post_pattern: re.Pattern[str] | None = None,
    ) -> None:
        """Install a write limit, with POST paths (exact or one full-match pattern) that bound their own streams."""
        self.app = app
        self.max_bytes = max_bytes
        self.streamed_post_paths = streamed_post_paths
        self.streamed_post_pattern = streamed_post_pattern

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Reject invalid lengths and bound memory before routing a request."""
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        if scope["method"] == "POST" and (
            scope["path"] in self.streamed_post_paths
            or (self.streamed_post_pattern is not None and self.streamed_post_pattern.fullmatch(scope["path"]))
        ):
            await self.app(scope, receive, send)
            return

        too_large = JSONResponse({"detail": "Request payload exceeds 1 MiB size limit."}, status_code=413)
        declared = Headers(scope=scope).get("content-length")
        if declared is not None:
            try:
                size = int(declared)
                if size < 0:
                    raise ValueError
            except ValueError:
                await JSONResponse({"detail": "Invalid Content-Length header."}, status_code=400)(scope, receive, send)
                return
            if size > self.max_bytes:
                await too_large(scope, receive, send)
                return

        if scope["method"] not in {"POST", "PUT", "PATCH"}:
            await self.app(scope, receive, send)
            return

        body = bytearray()
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            chunk = message.get("body", b"")
            if len(body) + len(chunk) > self.max_bytes:
                await too_large(scope, receive, send)
                return
            body.extend(chunk)
            if not message.get("more_body", False):
                break

        buffered: Message | None = {"type": "http.request", "body": bytes(body)}

        async def replay_body() -> Message:
            """Pass the validated body downstream once, then resume the stream."""
            nonlocal buffered
            if buffered is not None:
                message, buffered = buffered, None
                return message
            return await receive()

        await self.app(scope, replay_body, send)
