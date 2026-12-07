"""Scope-gated conversion tools backed by the public Markweave HTTP API."""

from __future__ import annotations

import os
from email.message import Message
from functools import partial
from http.client import HTTPException
from importlib.metadata import version
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any, Literal
from urllib.parse import urlencode
from uuid import UUID, uuid4

import anyio
from anyio.to_thread import run_sync
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import Field, StrictBool

from markweave.api_token_format import API_TOKEN_RE
from markweave.cli.commands.conversion_http import ConversionHttpClient
from markweave.cli.commands.conversions import (
    _TERMINAL_STATES,
    _api_error,
    _job,
    _payload,
    _validated_conversion_options,
)
from markweave.cli.errors import CliError
from markweave.mcp.files import DEFAULT_DOWNLOAD_MAX_BYTES, ToolFiles, check_size

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from markweave.cli.commands.conversion_http import ConversionHttpResponse
    from markweave.cli.types import ConnectionProfile

_DEFAULT_HTTP_TIMEOUT = 30.0
_DEFAULT_WAIT = 120.0
_MAX_WAIT = 300.0
_MARKDOWN_SUFFIXES = {".md", ".markdown", ".mkd"}
_RESULT_SUFFIXES = {".docx", ".html", ".odt", ".pdf", ".pptx", ".zip"}


def serve(
    profile: ConnectionProfile,
    allow_dirs: Sequence[Path],
    timeout: float | None,
    *,
    protected_paths: Sequence[Path] = (),
    max_download_bytes: int = DEFAULT_DOWNLOAD_MAX_BYTES,
) -> None:
    """Discover the token's scopes and start a local stdio server."""
    with ToolFiles(allow_dirs, protected_paths=protected_paths) as files:
        client = ConversionHttpClient(profile, timeout=timeout or _DEFAULT_HTTP_TIMEOUT)
        identity = _payload(
            client.request("GET", "/api/v1/whoami"),
            expected_status=200,
            fallback="whoami_failed",
        )
        scopes = identity.get("scopes")
        if (
            identity.get("authentication") != "token"
            or not isinstance(scopes, list)
            or not all(isinstance(scope, str) for scope in scopes)
        ):
            raise CliError(
                "whoami_invalid", "The service did not return a token identity."
            )
        build_server(
            client, files, set(scopes), max_download_bytes=max_download_bytes
        ).run("stdio")


def build_server(
    client: ConversionHttpClient,
    files: ToolFiles,
    scopes: set[str],
    *,
    max_download_bytes: int = DEFAULT_DOWNLOAD_MAX_BYTES,
) -> MCPServer[None]:
    server: MCPServer[None] = MCPServer(
        "Markweave",
        version=version("mcp"),  # Match the version advertised by the v1 SDK.
        log_level="WARNING",
        subscriptions=False,
    )
    tools = ConversionTools(client, files, max_download_bytes=max_download_bytes)
    if "templates:read" in scopes:
        server.add_tool(tools.list_templates)
    if "conversions" in scopes:
        server.add_tool(tools.get_conversion_options)
        server.add_tool(tools.convert_markdown)
        server.add_tool(tools.get_job_status)
        server.add_tool(tools.download_job_result)
        server.add_tool(tools.cancel_job)
    return server


class ConversionTools:
    def __init__(
        self,
        client: ConversionHttpClient,
        files: ToolFiles,
        *,
        max_download_bytes: int = DEFAULT_DOWNLOAD_MAX_BYTES,
    ) -> None:
        self.client = client
        self.files = files
        self.max_download_bytes = max_download_bytes

    async def list_templates(
        self,
        offset: Annotated[int, Field(ge=0)] = 0,
        limit: Annotated[int, Field(ge=1, le=100)] = 50,
    ) -> dict[str, Any]:
        """List a page of templates visible to the API token."""
        query = urlencode({"offset": offset, "limit": limit})
        return await _run_tool(
            lambda: _payload(
                self.client.request("GET", f"/api/v1/templates?{query}"),
                expected_status=200,
                fallback="template_list_failed",
            )
        )

    async def get_conversion_options(
        self, template_kind: Literal["docx", "pptx"] = "docx"
    ) -> dict[str, Any]:
        """Read the service's upload limits and default template selection."""
        return await _run_tool(partial(self._options, template_kind))

    def _options(self, template_kind: Literal["docx", "pptx"]) -> dict[str, Any]:
        return _validated_conversion_options(
            _payload(
                self.client.request(
                    "GET",
                    f"/api/v1/conversion-options?{urlencode({'template_kind': template_kind})}",
                ),
                expected_status=200,
                fallback="conversion_options_failed",
            )
        )

    async def convert_markdown(  # noqa: PLR0913 - explicit tool schema
        self,
        *,
        markdown: str = "",
        input_path: str = "",
        output: Literal[
            "docx", "pdf", "both", "pptx", "pptx-bundle", "html", "odt"
        ] = "docx",
        template_id: UUID | None = None,
        template_version_id: UUID | None = None,
        allow_large_archive: StrictBool = False,
        wait: StrictBool = True,
        timeout_seconds: Annotated[float, Field(gt=0, le=_MAX_WAIT)] = _DEFAULT_WAIT,
    ) -> dict[str, Any]:
        """Convert inline Markdown or a local Markdown/ZIP file. Set allow_large_archive to confirm exceeding standard limits. Return the job, including warnings and its ID for follow-up if the wait expires."""
        # A plain str annotation prevents the SDK from decoding text such as
        # "null" or "{}" as a second layer of JSON.
        if bool(markdown) == bool(input_path):
            raise ToolError("Provide exactly one of markdown or input_path.")
        if (template_id is None) != (template_version_id is None):
            raise ToolError("Provide template_id and template_version_id together.")
        suffix = Path(input_path).suffix.casefold()
        if input_path and suffix not in _MARKDOWN_SUFFIXES | {".zip"}:
            raise ToolError("input_path must end in .md, .markdown, .mkd, or .zip.")

        def submit() -> ConversionHttpResponse:
            options = self._options(
                "pptx" if output in {"pptx", "pptx-bundle"} else "docx"
            )
            # The server may configure the confirmation band as automatic. It
            # enforces confirmation and uncompressed limits on the upload.
            limit = options.get(
                "conversion_upload_hard_max_bytes",
                options["conversion_upload_max_bytes"],
            )
            if markdown:
                check_size(len(markdown), limit)
                source = markdown.encode("utf-8")
                check_size(len(source), limit)
            else:
                source = self.files.read(input_path, limit)
            return self.client.submit(
                source,
                source_kind="zip" if suffix == ".zip" else "md",
                output=output,
                template_id=str(template_id) if template_id is not None else None,
                template_version_id=str(template_version_id)
                if template_version_id is not None
                else None,
                idempotency_key=str(uuid4()),
                allow_large_archive=allow_large_archive,
            )

        response = await _run_tool(submit)
        job = await _run_tool(
            lambda: _job(
                _payload(
                    response, expected_status=202, fallback="conversion_submit_failed"
                )
            )
        )
        if not wait or job["state"] in _TERMINAL_STATES:
            return job
        try:
            interval = _poll_interval(response)
            with anyio.move_on_after(timeout_seconds):
                while job["state"] not in _TERMINAL_STATES:
                    await anyio.sleep(interval)
                    # The abandoned read has its own network timeout.
                    job = await _run_tool(
                        partial(self._get_job, job["id"]), abandon_on_cancel=True
                    )
        except ToolError as error:
            raise ToolError(
                f"Job {job['id']} was submitted. Check get_job_status before retrying. {error}"
            ) from None
        if job["state"] not in _TERMINAL_STATES:
            return {**job, "wait_timed_out": True}
        return job

    def _get_job(self, job_id: str) -> dict[str, Any]:
        return _job(
            _payload(
                self.client.get_job(job_id),
                expected_status=200,
                fallback="job_status_failed",
            )
        )

    async def get_job_status(self, job_id: UUID) -> dict[str, Any]:
        """Get a conversion job's state, progress, and warnings."""
        return await _run_tool(partial(self._get_job, str(job_id)))

    async def download_job_result(
        self, job_id: UUID, output_path: str, overwrite: StrictBool = False
    ) -> dict[str, Any]:
        """Save a completed job to a local file and return its path, byte count, and SHA-256 digest."""

        def download() -> dict[str, Any]:
            path, parent_fd = self.files.open_parent(output_path)
            try:
                suffix = path.suffix.casefold()
                if suffix not in _RESULT_SUFFIXES:
                    raise ToolError(
                        "output_path must end in .docx, .html, .odt, .pdf, .pptx, or .zip."
                    )
                self.files.check_destination(path.name, parent_fd)
                response = self.client.download(
                    f"/api/v1/conversions/{job_id}/result",
                    path,
                    overwrite=overwrite,
                    parent_fd=parent_fd,
                    validate_headers=partial(_validate_result_suffix, suffix),
                    max_bytes=self.max_download_bytes,
                )
            finally:
                os.close(parent_fd)
            if response.status != 200:  # noqa: PLR2004 - HTTP status
                raise _api_error(response, fallback="download_failed")
            return {
                "path": str(path),
                "size": response.bytes_written,
                "sha256": response.sha256,
            }

        return await _run_tool(download)

    async def cancel_job(self, job_id: UUID) -> dict[str, Any]:
        """Request cancellation of a conversion job and return its updated state."""
        return await _run_tool(
            lambda: _job(
                _payload(
                    self.client.cancel_job(str(job_id)),
                    expected_status=200,
                    fallback="job_cancel_failed",
                )
            )
        )


def _validate_result_suffix(suffix: str, headers: dict[str, str]) -> None:
    # The result endpoint uses application/octet-stream for all output formats.
    # Its attachment name identifies the result without a separate status call.
    message = Message()
    message["Content-Disposition"] = headers.get("content-disposition", "")
    filename = message.get_filename()
    if (
        message.get_content_disposition() != "attachment"
        or filename is None
        or not filename.casefold().endswith(suffix)
    ):
        raise CliError(
            "result_type_mismatch",
            "The output path extension must match the service result.",
        )


async def _run_tool[T](
    operation: Callable[[], T], *, abandon_on_cancel: bool = False
) -> T:
    try:
        return await run_sync(operation, abandon_on_cancel=abandon_on_cancel)
    except CliError as error:
        raise ToolError(
            API_TOKEN_RE.sub("[redacted]", f"{error.code}: {error.message}")
        ) from None
    except HTTPException:
        raise ToolError("The service returned an invalid HTTP response.") from None


def _poll_interval(response: ConversionHttpResponse) -> int:
    try:
        # A long server interval can exceed the remaining wait. The cancel scope
        # ends the wait without polling ahead of the requested interval.
        return max(1, int(response.headers.get("retry-after", "1")))
    except ValueError:
        raise ToolError("The service returned an invalid Retry-After value.") from None
