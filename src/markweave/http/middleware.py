"""HTTP-only request bounding and public path prefix middleware."""

from contextlib import ExitStack

from anyio import create_task_group
from fastapi import status
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from markweave.public_base_path import public_location, strip_base_path

CONVERSION_UPLOAD_LIFETIME = "markweave_conversion_upload_lifetime"
# The unwrapped ASGI receive, for watching a client disconnect after the body.
CONVERSION_UPLOAD_RECEIVE = "markweave_conversion_upload_receive"


def route_path(scope: Scope) -> str:
    """Return the application path below the ASGI root path, as routing does."""
    path: str = scope["path"]
    return strip_base_path(path, scope.get("root_path", "")) or path


class ConversionUploadLifetime:
    """Hold the admission slot through FastAPI's multipart and response cleanup."""

    def __init__(self, app: ASGIApp) -> None:
        self._app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if (
            scope["type"] != "http"
            or scope["method"] != "POST"
            or route_path(scope)
            not in {"/api/v1/conversions", "/api/v1/presentation-plan"}
        ):
            await self._app(scope, receive, send)
            return

        # FastAPI retains the parsed form until its middleware stack has unwound,
        # even while sending an error response.
        with ExitStack() as lifetime:
            scope.setdefault("state", {})[CONVERSION_UPLOAD_LIFETIME] = lifetime
            error: Exception | None = None

            async def process_upload() -> None:
                nonlocal error
                try:
                    await self._app(scope, receive, send)
                except Exception as caught:
                    error = caught

            # A cancelled server task must wait for running spool I/O and scanner
            # threads before giving up its slot.
            async with create_task_group() as tasks:
                tasks.start_soon(process_upload)
            if error is not None:
                raise error


class BoundedRequestBody:
    """Bound upload request bytes before multipart parsing or spooling."""

    def __init__(
        self,
        app: ASGIApp,
        *,
        reversion_maximum_bytes: int | None,
        template_maximum_bytes: int,
        template_metadata_maximum_bytes: int,
        composer_maximum_bytes: int | None = None,
    ) -> None:
        self._app = app
        self._reversion_maximum_bytes = reversion_maximum_bytes
        self._template_maximum_bytes = template_maximum_bytes
        self._template_metadata_maximum_bytes = template_metadata_maximum_bytes
        self._composer_maximum_bytes = composer_maximum_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return
        # Match the application path, never the public prefix.
        method, path = scope["method"], route_path(scope)
        template_collection = ("/api/v1/templates", "/api/v1/citation-styles")
        template_member = ("/api/v1/templates/", "/api/v1/citation-styles/")
        template_upload = (method == "POST" and path in template_collection) or (
            method == "PUT"
            and path.startswith(template_member)
            and path.endswith("/content")
        )
        if method == "POST" and path == "/api/v1/reversions":
            if self._reversion_maximum_bytes is None:
                await self._reject_unavailable(send)
                return
            maximum_bytes = self._reversion_maximum_bytes
            error_code = "REVERSION_REQUEST_TOO_LARGE"
            error_message = "The reverse-conversion request is too large."
        elif template_upload:
            maximum_bytes = self._template_maximum_bytes
            error_code = "TEMPLATE_REQUEST_TOO_LARGE"
            error_message = "The template request is too large."
        elif method == "PATCH" and path.startswith(template_member):
            maximum_bytes = self._template_metadata_maximum_bytes
            error_code = "TEMPLATE_REQUEST_TOO_LARGE"
            error_message = "The template request is too large."
        elif method in {"POST", "PUT", "PATCH"} and (
            path.startswith("/api/v1/composer/")
            or path
            in {
                "/api/v1/admin/composer-policy",
                "/api/v1/admin/composer-policy/resolve",
            }
        ):
            if self._composer_maximum_bytes is None:
                await self._reject_composer_unavailable(send)
                return
            maximum_bytes = self._composer_maximum_bytes
            error_code = "COMPOSER_REQUEST_TOO_LARGE"
            error_message = "The Composer request is too large."
        else:
            await self._app(scope, receive, send)
            return
        body = bytearray()
        more_body = True
        while more_body:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            chunk = message.get("body", b"")
            if len(body) + len(chunk) > maximum_bytes:
                await self._reject(send, error_code, error_message)
                return
            body.extend(chunk)
            more_body = bool(message.get("more_body", False))
        replayed = False

        async def replay() -> Message:
            nonlocal replayed
            if replayed:
                return {"type": "http.disconnect"}
            replayed = True
            return {"type": "http.request", "body": bytes(body), "more_body": False}

        await self._app(scope, replay, send)

    @staticmethod
    async def _reject_unavailable(send: Send) -> None:
        content = (
            b'{"error":{"code":"REVERSION_SERVICE_UNAVAILABLE",'
            b'"message":"Reverse conversion is unavailable."}}'
        )
        await send(
            {
                "type": "http.response.start",
                "status": status.HTTP_503_SERVICE_UNAVAILABLE,
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"content-length", str(len(content)).encode("ascii")),
                    (b"cache-control", b"private, no-store"),
                    (b"x-content-type-options", b"nosniff"),
                ],
            }
        )
        await send({"type": "http.response.body", "body": content})

    @staticmethod
    async def _reject_composer_unavailable(send: Send) -> None:
        content = (
            b'{"error":{"code":"COMPOSER_SERVICE_UNAVAILABLE",'
            b'"message":"Composer is unavailable."}}'
        )
        await send(
            {
                "type": "http.response.start",
                "status": status.HTTP_503_SERVICE_UNAVAILABLE,
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"content-length", str(len(content)).encode("ascii")),
                    (b"cache-control", b"private, no-store"),
                    (b"x-content-type-options", b"nosniff"),
                ],
            }
        )
        await send({"type": "http.response.body", "body": content})

    @staticmethod
    async def _reject(send: Send, code: str, message: str) -> None:
        content = f'{{"error":{{"code":"{code}","message":"{message}"}}}}'.encode()
        await send(
            {
                "type": "http.response.start",
                "status": status.HTTP_413_CONTENT_TOO_LARGE,
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"content-length", str(len(content)).encode("ascii")),
                ],
            }
        )
        await send({"type": "http.response.body", "body": content})


class PublicBasePath:
    """Serve the application below its public path prefix.

    A reverse proxy may forward the prefix or strip it. Either way the inner
    application receives the Starlette root-path form: ``root_path`` is the
    prefix and ``path`` starts with it, so routing, OpenAPI and generated URLs
    all use the public path. Root-relative ``Location`` targets gain the prefix.
    """

    def __init__(self, app: ASGIApp, *, base_path: str) -> None:
        self._app = app
        self._base_path = base_path
        self._encoded_base_path = base_path.encode("ascii")

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in {"http", "websocket"}:
            await self._app(scope, receive, send)
            return
        base_path = self._base_path
        path: str = scope["path"]
        scope = dict(scope)
        scope["root_path"] = base_path
        if strip_base_path(path, base_path) is None:
            scope["path"] = base_path + path
            raw_path = scope.get("raw_path")
            if raw_path is not None:
                scope["raw_path"] = self._encoded_base_path + raw_path

        async def send_public(message: Message) -> None:
            if message["type"] == "http.response.start":
                message = dict(message)
                message["headers"] = [
                    (
                        name,
                        public_location(value.decode("latin-1"), base_path).encode(
                            "latin-1"
                        ),
                    )
                    if name.lower() == b"location"
                    else (name, value)
                    for name, value in message.get("headers", [])
                ]
            await send(message)

        await self._app(scope, receive, send_public)
