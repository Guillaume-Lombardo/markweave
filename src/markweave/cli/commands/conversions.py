"""HTTP-only conversion submission and job lifecycle commands."""

from __future__ import annotations

import argparse
import errno
import hashlib
import math
import os
import stat
import sys
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from markweave.cli import batch
from markweave.cli.batch_http import ServerBackoff
from markweave.cli.commands import reversions
from markweave.cli.commands.conversion_http import (
    ConversionHttpClient,
    ConversionHttpResponse,
)
from markweave.cli.commands.document_options import (
    add_document_arguments,
    selected_options,
)
from markweave.cli.credentials import resolve_credentials
from markweave.cli.errors import CliError
from markweave.cli.markdown_package import (
    AssetCheck,
    AssetScope,
    MarkdownPackage,
    PackageError,
    batch_asset_scope,
    open_markdown_directory,
    package_markdown,
)
from markweave.cli.output import OutputWriter
from markweave.cli.profiles import ProfileStore, validate_profile_name
from markweave.cli.types import CommandContext, ExitCode
from markweave.conversion.source_format import MARKDOWN_SUFFIXES

_DEFAULT_PROFILE = "default"
_TERMINAL_STATES = frozenset({"succeeded", "failed", "cancelled", "expired"})
_SUCCESS = 200
_ACCEPTED = 202
_CONTENT_TOO_LARGE = 413
_CONFIRMATION_REQUIRED = "archive_size_confirmation_required"
_DEFAULT_POLL_INTERVAL = 1.0
_MAX_POLL_INTERVAL = 60.0
_MAX_RETRIES = 5
_MAX_IDEMPOTENCY_KEY_LENGTH = 255
_MAX_PROGRESS = 100
_ASCII_PRINTABLE_MIN = 33
_ASCII_DELETE = 127


@dataclass
class _Request:
    """Parser-local values passed through the stable root-handler seam."""

    command: str
    values: dict[str, Any] = field(default_factory=dict)


class _RequestOption(argparse.Action):
    def __call__(
        self,
        parser: argparse.ArgumentParser,
        namespace: argparse.Namespace,
        values: str | Sequence[Any] | None,
        option_string: str | None = None,
    ) -> None:
        del parser, option_string
        setattr(namespace, self.dest, values)
        _set_request_value(namespace, self.dest, values)


class _FlagOption(argparse.Action):
    def __init__(self, option_strings, dest, **kwargs) -> None:
        super().__init__(option_strings, dest, nargs=0, **kwargs)

    def __call__(
        self,
        parser: argparse.ArgumentParser,
        namespace: argparse.Namespace,
        values: str | Sequence[Any] | None,
        option_string: str | None = None,
    ) -> None:
        del parser, values, option_string
        setattr(namespace, self.dest, True)
        _set_request_value(namespace, self.dest, True)


def _set_request_value(namespace: argparse.Namespace, key: str, value: Any) -> None:
    """Copy parser defaults before recording one invocation-local value."""
    request = namespace.command_name
    if isinstance(request, _Request):
        namespace.command_name = _Request(
            request.command, {**request.values, key: value}
        )


def register(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """Register conversion submission and complete owner job lifecycle commands."""
    options = subparsers.add_parser(
        "conversion-options", help="Show authoritative conversion options."
    )
    _configure(options, "conversion-options", _conversion_options)
    _profile_argument(options)

    convert = subparsers.add_parser("convert", help="Submit a conversion.")
    convert.set_defaults(
        command_name=_Request(
            "convert",
            {"profile": _DEFAULT_PROFILE, "output": "docx", "retries": "0"},
        ),
        command_handler=_convert,
    )
    convert.add_argument(
        "source",
        action=_RequestOption,
        help=(
            "Markdown or ZIP input. Local images referenced by Markdown are "
            "packaged into a ZIP before upload."
        ),
    )
    convert.add_argument(
        "--output",
        choices=("docx", "pdf", "both", "pptx", "pptx-bundle", "html", "odt"),
        default="docx",
        action=_RequestOption,
        help="Requested result format (default: docx).",
    )
    convert.add_argument(
        "--presentation-dialect",
        choices=("auto", "markdown", "marp"),
        action=_RequestOption,
    )
    convert.add_argument(
        "--slide-level", type=int, choices=range(1, 7), action=_RequestOption
    )
    convert.add_argument(
        "--batch",
        dest="batch_mode",
        action=_FlagOption,
        help="Convert each Markdown or ZIP file in a directory or quoted glob.",
    )
    convert.add_argument(
        "--concurrency",
        type=int,
        choices=range(1, 9),
        action=_RequestOption,
        metavar="COUNT",
        help="Maximum concurrent batch conversions (1-8, default: 1).",
    )
    add_document_arguments(convert, _RequestOption)
    convert.add_argument(
        "--strict",
        action=_FlagOption,
        help="Treat input validation warnings as errors.",
    )
    convert.add_argument(
        "--no-package",
        action=_FlagOption,
        help="Upload a Markdown source unchanged instead of packaging local images.",
    )
    convert.add_argument(
        "--allow-large-archive",
        action=_FlagOption,
        help="Confirm upload and uncompressed archive sizes above the standard limits.",
    )
    convert.add_argument("--template-id", action=_RequestOption)
    convert.add_argument("--template-version-id", action=_RequestOption)
    convert.add_argument("--idempotency-key", action=_RequestOption)
    convert.add_argument(
        "--retries",
        default="0",
        action=_RequestOption,
        metavar="COUNT",
        help="Retry ambiguous network failures with the same idempotency key.",
    )
    _profile_argument(convert)

    jobs = subparsers.add_parser("jobs", help="Inspect and manage conversion jobs.")
    job_commands = jobs.add_subparsers(dest="jobs_command", metavar="COMMAND")
    listing = job_commands.add_parser("list", help="List conversion jobs.")
    _configure(
        listing,
        "jobs list",
        _list_jobs,
        defaults={"offset": "0", "limit": "50"},
    )
    listing.add_argument("--offset", default="0", action=_RequestOption)
    listing.add_argument("--limit", default="50", action=_RequestOption)
    _profile_argument(listing)

    show = job_commands.add_parser("show", help="Show one conversion job.")
    _job_command(show, "jobs show", _show_job)

    wait = job_commands.add_parser("wait", help="Wait for one conversion job.")
    _job_command(
        wait,
        "jobs wait",
        _wait_job,
        defaults={"poll_interval": str(_DEFAULT_POLL_INTERVAL)},
    )
    wait.add_argument(
        "--poll-interval",
        default=str(_DEFAULT_POLL_INTERVAL),
        action=_RequestOption,
        metavar="SECONDS",
    )

    cancel = job_commands.add_parser("cancel", help="Cancel one conversion job.")
    _job_command(cancel, "jobs cancel", _cancel_job)

    download = job_commands.add_parser("download", help="Download a conversion result.")
    _download_command(download, "jobs download", _download_result)

    manifest = job_commands.add_parser(
        "manifest", help="Download a conversion manifest."
    )
    _download_command(manifest, "jobs manifest", _download_manifest)

    reverse = job_commands.add_parser("reverse", help="Manage reverse-conversion jobs.")
    reversions.register(reverse)


def _configure(
    parser: argparse.ArgumentParser,
    command: str,
    handler,
    *,
    defaults: dict[str, Any] | None = None,
) -> None:
    values = {"profile": _DEFAULT_PROFILE, **(defaults or {})}
    parser.set_defaults(command_name=_Request(command, values), command_handler=handler)


def _profile_argument(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--profile",
        default=_DEFAULT_PROFILE,
        action=_RequestOption,
        metavar="NAME",
        help="Named local connection profile (default: default).",
    )


def _job_command(
    parser: argparse.ArgumentParser,
    command: str,
    handler,
    *,
    defaults: dict[str, Any] | None = None,
) -> None:
    _configure(parser, command, handler, defaults=defaults)
    parser.add_argument("job_id", action=_RequestOption, metavar="JOB_ID")
    _profile_argument(parser)


def _download_command(parser: argparse.ArgumentParser, command: str, handler) -> None:
    _configure(parser, command, handler, defaults={"overwrite": False})
    parser.add_argument("job_id", action=_RequestOption, metavar="JOB_ID")
    parser.add_argument("destination", action=_RequestOption, metavar="DESTINATION")
    parser.add_argument(
        "--overwrite",
        action=_FlagOption,
        help="Atomically replace an existing regular destination file.",
    )
    _profile_argument(parser)


def _convert(
    context: CommandContext, writer: OutputWriter, request: _Request
) -> ExitCode | None:
    source_path = Path(_string(request, "source"))
    if request.values.get("batch_mode"):
        return _remote_batch(context, writer, request, str(source_path))
    if "concurrency" in request.values:
        raise CliError(
            "invalid_request",
            "--concurrency requires --batch for HTTP conversion.",
            ExitCode.USAGE,
        )
    source_kind, source, packaged_images = _prepared_source(
        context, request, source_path
    )
    client = None

    def send(
        action: Callable[[ConversionHttpClient], ConversionHttpResponse],
    ) -> ConversionHttpResponse:
        nonlocal client
        if client is None:
            client = _client(context, request)
        return action(client)

    result = _submit_conversion(context, request, source_kind, source, send)
    packaged = ""
    if packaged_images is not None:
        result["packaged_images"] = packaged_images
        packaged = f" with {packaged_images} packaged local image" + (
            "" if packaged_images == 1 else "s"
        )
    writer.success(
        f"Submitted job {result['id']}{packaged}; poll after {result['poll_after_seconds']:g} seconds.",
        result,
    )
    return None


_Send = Callable[
    [Callable[[ConversionHttpClient], ConversionHttpResponse]], ConversionHttpResponse
]


def _remote_batch(
    context: CommandContext, writer: OutputWriter, request: _Request, source: str
) -> ExitCode:
    timeout = context.timeout_seconds
    if timeout is None:
        raise CliError(
            "wait_timeout_required",
            "HTTP batches require a bounded --timeout per document.",
            ExitCode.USAGE,
        )
    context = replace(context, non_interactive=True)
    selection = batch.Selection.parse(source)
    seed = _idempotency_key(request.values.get("idempotency_key")) or uuid4().hex

    with batch.Cancellation() as cancelled:
        backoff = ServerBackoff(cancelled)

        def run(root: int) -> ExitCode:
            mounts = batch.InputMounts(root)
            sources = selection.sources(root, mounts)
            mount_warnings = mounts.warnings()
            notices = mounts.notices()
            if not sources and not (mount_warnings or notices):
                raise batch.no_sources(selection)
            notices = [*selection.notices(), *notices]

            def convert(path: Path) -> dict[str, Any]:
                key = hashlib.sha256(
                    f"{seed}\0{path.as_posix()}".encode("utf-8", "surrogateescape")
                ).hexdigest()
                values = {**request.values, "idempotency_key": key}
                return _remote_document(
                    context,
                    _Request(request.command, values),
                    root,
                    path,
                    backoff,
                    mounts,
                )

            results = batch.convert_batch(
                sources,
                convert,
                workers=request.values.get("concurrency", 1),
                cancelled=cancelled,
            )
            return batch.report(
                writer,
                results,
                mode="http",
                mount_warnings=[*mount_warnings, *mounts.warnings()],
                notices=[*notices, *mounts.notices()],
            )

        return batch.with_selection(selection, run)


def _remote_document(  # noqa: PLR0913, PLR0917 - explicit batch and request boundaries
    context: CommandContext,
    request: _Request,
    root: int,
    path: Path,
    backoff: ServerBackoff,
    mounts: batch.InputMounts,
) -> dict[str, Any]:
    deadline = time.monotonic() + (context.timeout_seconds or 0)

    def send(
        action: Callable[[ConversionHttpClient], ConversionHttpResponse],
    ) -> ConversionHttpResponse:
        def request_action(remaining: float) -> ConversionHttpResponse:
            client = _client(
                context, request, timeout=remaining, before_send=lambda: backoff.wait(0)
            )
            backoff.wait(0)
            return action(client)

        return backoff.request(deadline, request_action)

    try:
        with batch.OpenDirectory(path.parent, root=root, mounts=mounts) as directory:
            limit = _upload_limit(
                context, request, response=send(lambda client: client.options())
            )
            backoff.wait(0)
            source_kind, source = _read_source(
                path, directory=directory, limit=limit, mounts=mounts
            )
            packaged = (
                _package_source(
                    directory,
                    source,
                    lambda: limit,
                    check_asset=lambda fd, asset: mounts.check(fd, Path(asset)),
                    scope=batch_asset_scope(path, root, mounts),
                )
                if source_kind == "md" and not request.values.get("no_package")
                else None
            )
    except batch.SkippedInput:
        raise
    except OSError:
        raise CliError(
            "source_unavailable", "The conversion source is unavailable."
        ) from None
    if packaged is not None:
        source_kind, source = "zip", packaged.content
    submitted = _submit_conversion(context, request, source_kind, source, send)
    job_id = submitted["id"]
    job = submitted
    try:
        interval = max(1.0, submitted["poll_after_seconds"])
        while job["state"] not in _TERMINAL_STATES:
            remaining = deadline - time.monotonic()
            if remaining <= interval:
                raise CliError(
                    "wait_timeout", "The job did not finish before the timeout."
                )
            backoff.wait(interval)
            response = send(lambda client: client.get_job(job_id))
            job = _job(
                _payload(response, expected_status=_SUCCESS, fallback="job_wait_failed")
            )
            if job["id"] != job_id:
                raise _invalid_response()
        _raise_terminal_failure(job)
    except CliError as error:
        raise replace(error, details={"job_id": job_id}) from None
    return job


def _submit_conversion(
    context: CommandContext,
    request: _Request,
    source_kind: str,
    source: bytes,
    send: _Send,
) -> dict[str, Any]:
    output = _string(request, "output")
    template_id = _optional_uuid(request, "template_id")
    template_version_id = _optional_uuid(request, "template_version_id")
    if (template_id is None) != (template_version_id is None):
        raise CliError(
            "template_pair_required",
            "Template and template-version identifiers must be provided together.",
        )
    idempotency_key = _idempotency_key(request.values.get("idempotency_key"))
    retries = _integer(request, "retries", minimum=0, maximum=_MAX_RETRIES)
    if retries and idempotency_key is None:
        raise CliError(
            "idempotency_key_required",
            "Retries require an explicit idempotency key.",
        )
    document_options = selected_options(request.values)

    def submit(*, confirmed: bool) -> ConversionHttpResponse:
        for attempt in range(retries + 1):
            try:
                return send(
                    lambda client: client.submit(
                        source,
                        source_kind=source_kind,
                        output=output,
                        template_id=template_id,
                        template_version_id=template_version_id,
                        idempotency_key=idempotency_key,
                        **{
                            name: request.values[name]
                            for name in ("presentation_dialect", "slide_level")
                            if request.values.get(name) is not None
                        },
                        **(
                            {"document_options": document_options}
                            if document_options is not None
                            else {}
                        ),
                        **({"allow_large_archive": True} if confirmed else {}),
                        **({"strict": True} if request.values.get("strict") else {}),
                    )
                )
            except CliError as error:
                if error.code != "network_error" or attempt == retries:
                    raise
        raise _invalid_response()

    confirmed = bool(request.values.get("allow_large_archive"))
    response = submit(confirmed=confirmed)
    if response.status == _CONTENT_TOO_LARGE and not confirmed:
        error = _api_error(response, fallback="submission_failed")
        if error.code == _CONFIRMATION_REQUIRED:
            _confirm_large_archive(context, error.message)
            response = submit(confirmed=True)
    payload = _payload(
        response, expected_status=_ACCEPTED, fallback="submission_failed"
    )
    job = _job(payload)
    try:
        poll_after = _retry_after(
            response,
            maximum=math.inf
            if request.values.get("batch_mode")
            else _MAX_POLL_INTERVAL,
        )
    except CliError as error:
        raise replace(error, details={"job_id": job["id"]}) from None
    result = {**job, "poll_after_seconds": poll_after}
    if idempotency_key is not None:
        result["idempotency_key"] = idempotency_key
    return result


def _confirm_large_archive(context: CommandContext, message: str) -> None:
    if context.non_interactive or not (sys.stdin.isatty() and sys.stderr.isatty()):
        raise CliError(
            _CONFIRMATION_REQUIRED,
            f"{message} Re-run with --allow-large-archive to confirm.",
        )
    sys.stderr.write(f"{message} Continue? [y/N] ")
    sys.stderr.flush()
    if sys.stdin.readline().strip().casefold() not in {"y", "yes"}:
        raise CliError(_CONFIRMATION_REQUIRED, "Large conversion upload was declined.")


def _prepared_source(
    context: CommandContext, request: _Request, source_path: Path
) -> tuple[str, bytes, int | None]:
    """Read the source and package Markdown with its referenced local images.

    For packaging, the Markdown directory is opened once, before the source is
    read, and that descriptor anchors the source read and every image read, so
    replacing the directory or an ancestor later cannot redirect reads outside
    the tree the Markdown came from.
    """
    if source_path.suffix.casefold() not in MARKDOWN_SUFFIXES or request.values.get(
        "no_package"
    ):
        source_kind, source = _read_source(source_path)
        return source_kind, source, None
    try:
        directory = open_markdown_directory(source_path)
    except OSError as error:
        raise CliError(
            "source_unavailable", "The conversion source is unavailable."
        ) from error
    try:
        source_kind, source = _read_source(source_path, directory=directory)
        package = _package_source(
            directory, source, lambda: _upload_limit(context, request)
        )
    finally:
        os.close(directory)
    if package is None:
        return source_kind, source, None
    return "zip", package.content, package.image_count


def _package_source(
    directory: int,
    source: bytes,
    limit: Callable[[], int],
    *,
    check_asset: AssetCheck | None = None,
    scope: AssetScope | None = None,
) -> MarkdownPackage | None:
    try:
        return package_markdown(
            directory,
            source,
            upload_limit=limit,
            check_asset=check_asset,
            scope=scope,
        )
    except PackageError as error:
        raise CliError(error.code, error.message) from None


def _conversion_options(
    context: CommandContext, writer: OutputWriter, request: _Request
) -> None:
    response = _client(context, request).options()
    payload = _payload(
        response, expected_status=_SUCCESS, fallback="conversion_options_read_failed"
    )
    options = _validated_conversion_options(payload)
    selection = options["selection_source"].replace("_", " ")
    writer.success(
        f"Upload limit: {options['conversion_upload_max_bytes']} bytes; "
        f"template selection: {selection}.",
        {"conversion_options": options},
    )


def _upload_limit(
    context: CommandContext,
    request: _Request,
    *,
    response: ConversionHttpResponse | None = None,
) -> int:
    """Read the authoritative upload limit before reading local images."""
    if response is None:
        response = _client(context, request).options()
    payload = _payload(
        response, expected_status=_SUCCESS, fallback="conversion_options_read_failed"
    )
    options = _validated_conversion_options(payload)
    return int(
        options.get("conversion_upload_hard_max_bytes")
        or options["conversion_upload_max_bytes"]
    )


def _list_jobs(
    context: CommandContext, writer: OutputWriter, request: _Request
) -> None:
    offset = _integer(request, "offset", minimum=0)
    limit = _integer(request, "limit", minimum=1, maximum=100)
    response = _client(context, request).list_jobs(offset=offset, limit=limit)
    payload = _payload(response, expected_status=_SUCCESS, fallback="jobs_list_failed")
    items = payload.get("items")
    total = payload.get("total")
    if not isinstance(items, list) or not isinstance(total, int):
        raise _invalid_response()
    normalized = [_job(item) for item in items]
    result = {**payload, "items": normalized}
    writer.success(f"Listed {len(normalized)} of {total} jobs.", result)


def _show_job(context: CommandContext, writer: OutputWriter, request: _Request) -> None:
    job_id = _uuid(request, "job_id")
    response = _client(context, request).get_job(job_id)
    job = _job(_payload(response, expected_status=_SUCCESS, fallback="job_show_failed"))
    _write_job(writer, job)


def _wait_job(context: CommandContext, writer: OutputWriter, request: _Request) -> None:
    if context.timeout_seconds is None:
        raise CliError(
            "wait_timeout_required",
            "A bounded --timeout is required when waiting for a job.",
        )
    job_id = _uuid(request, "job_id")
    interval = _number(
        request, "poll_interval", minimum=0.01, maximum=_MAX_POLL_INTERVAL
    )
    deadline = time.monotonic() + context.timeout_seconds
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise CliError("wait_timeout", "The job did not finish before the timeout.")
        response = _client(context, request, timeout=remaining).get_job(job_id)
        job = _job(
            _payload(response, expected_status=_SUCCESS, fallback="job_wait_failed")
        )
        if job["state"] in _TERMINAL_STATES:
            _raise_terminal_failure(job)
            _write_job(writer, job)
            return
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise CliError("wait_timeout", "The job did not finish before the timeout.")
        time.sleep(min(interval, remaining))


def _cancel_job(
    context: CommandContext, writer: OutputWriter, request: _Request
) -> None:
    job_id = _uuid(request, "job_id")
    response = _client(context, request).cancel_job(job_id)
    job = _job(
        _payload(response, expected_status=_SUCCESS, fallback="job_cancel_failed")
    )
    writer.success(_job_summary(job), job)


def _download_result(
    context: CommandContext, writer: OutputWriter, request: _Request
) -> None:
    _download(context, writer, request, manifest=False)


def _download_manifest(
    context: CommandContext, writer: OutputWriter, request: _Request
) -> None:
    _download(context, writer, request, manifest=True)


def _download(
    context: CommandContext,
    writer: OutputWriter,
    request: _Request,
    *,
    manifest: bool,
) -> None:
    job_id = _uuid(request, "job_id")
    destination = Path(_string(request, "destination"))
    overwrite = request.values.get("overwrite") is True
    client = _client(context, request)
    response = (
        client.download_manifest(job_id, destination, overwrite=overwrite)
        if manifest
        else client.download_result(job_id, destination, overwrite=overwrite)
    )
    if response.status != _SUCCESS:
        raise _api_error(
            response,
            fallback="manifest_download_failed"
            if manifest
            else "result_download_failed",
        )
    if response.bytes_written is None:
        raise _invalid_response()
    kind = "manifest" if manifest else "result"
    payload: dict[str, Any] = {
        "bytes": response.bytes_written,
        "job_id": job_id,
        "status": "downloaded",
        "type": kind,
    }
    if response.correlation_id is not None:
        payload["correlation_id"] = response.correlation_id
    writer.success(f"Downloaded the job {kind}.", payload)


def _client(
    context: CommandContext,
    request: _Request,
    *,
    timeout: float | None = None,
    before_send: Callable[[], None] | None = None,
) -> ConversionHttpClient:
    profile_name = validate_profile_name(_string(request, "profile"))
    profile = resolve_credentials(ProfileStore().load(profile_name), context.token_file)
    return ConversionHttpClient(
        profile,
        timeout=context.timeout_seconds if timeout is None else timeout,
        before_send=before_send,
    )


def _read_source(  # noqa: PLR0912 - shared source validation and mount handling
    path: Path,
    *,
    directory: int | None = None,
    limit: int | None = None,
    mounts: batch.InputMounts | None = None,
) -> tuple[str, bytes]:
    suffix = path.suffix.casefold()
    if suffix not in MARKDOWN_SUFFIXES | {".zip"}:
        raise CliError(
            "source_type_invalid", "The conversion source must be Markdown or ZIP."
        )
    descriptor = -1
    try:
        descriptor = os.open(
            path if directory is None else path.name,
            os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK,
            dir_fd=directory,
        )
        with os.fdopen(descriptor, "rb") as stream:
            descriptor = -1
            if mounts is not None:
                mounts.check_source(stream.fileno(), path)
            metadata = os.fstat(stream.fileno())
            if not stat.S_ISREG(metadata.st_mode):
                raise CliError("source_unsafe", "The conversion source is unsafe.")
            if metadata.st_size == 0:
                raise CliError("source_empty", "The conversion source is empty.")
            if limit is not None and metadata.st_size > limit:
                raise CliError(
                    "conversion_request_invalid",
                    "The conversion source exceeds the server's hard upload limit.",
                )
            content = stream.read() if limit is None else stream.read(limit + 1)
    except CliError, batch.SkippedInput:
        raise
    except OSError as error:
        if (
            mounts is not None
            and directory is not None
            and error.errno in {errno.ELOOP, errno.EACCES}
        ):
            batch.check_file_mount(directory, path.name, path, mounts)
        if error.errno in {errno.ELOOP, errno.ENODEV, errno.ENXIO}:
            raise CliError(
                "source_unsafe", "The conversion source is unsafe."
            ) from error
        raise CliError(
            "source_unavailable", "The conversion source is unavailable."
        ) from error
    finally:
        if descriptor >= 0:
            os.close(descriptor)
    if not content:
        raise CliError("source_empty", "The conversion source is empty.")
    if limit is not None and len(content) > limit:
        raise CliError(
            "conversion_request_invalid",
            "The conversion source exceeds the server's hard upload limit.",
        )
    return ("zip" if suffix == ".zip" else "md"), content


def _payload(
    response: ConversionHttpResponse, *, expected_status: int, fallback: str
) -> dict[str, Any]:
    if response.status != expected_status:
        raise _api_error(response, fallback=fallback)
    if response.payload is None:
        raise _invalid_response()
    return response.payload


def _api_error(response: ConversionHttpResponse, *, fallback: str) -> CliError:
    error = response.payload.get("error") if response.payload is not None else None
    code = fallback
    message = "The service rejected the request."
    if isinstance(error, dict):
        candidate_code = error.get("code")
        candidate_message = error.get("message")
        if isinstance(candidate_code, str) and isinstance(candidate_message, str):
            code = candidate_code.lower()
            message = candidate_message
    if response.correlation_id is not None:
        message = f"{message} Correlation ID: {response.correlation_id}."
    return CliError(code, message)


def _invalid_response() -> CliError:
    return CliError("response_invalid", "The service returned an invalid response.")


def _job(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise _invalid_response()
    job_id = value.get("id")
    state = value.get("state")
    progress = value.get("progress")
    warnings = value.get("warnings", [])
    correlation_id = value.get("correlation_id")
    try:
        canonical_id = str(UUID(job_id)) if isinstance(job_id, str) else None
        canonical_correlation = (
            str(UUID(correlation_id)) if isinstance(correlation_id, str) else None
        )
    except ValueError as error:
        raise _invalid_response() from error
    if (
        canonical_id is None
        or canonical_correlation is None
        or not isinstance(state, str)
        or not isinstance(progress, int)
        or isinstance(progress, bool)
        or not 0 <= progress <= _MAX_PROGRESS
        or not isinstance(warnings, list)
        or not all(isinstance(warning, str) for warning in warnings)
    ):
        raise _invalid_response()
    return {**value, "id": canonical_id, "correlation_id": canonical_correlation}


def _validated_conversion_options(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise _invalid_response()
    upload_limit = value.get("conversion_upload_max_bytes")
    hard_limit = value.get("conversion_upload_hard_max_bytes")
    source = value.get("selection_source")
    template = value.get("resolved_template")
    version_id = value.get("template_version_id")
    if (
        not isinstance(upload_limit, int)
        or isinstance(upload_limit, bool)
        or upload_limit <= 0
        or (
            hard_limit is not None
            and (type(hard_limit) is not int or hard_limit < upload_limit)
        )
        or source not in {"pandoc_default", "preferred", "system_fallback"}
    ):
        raise _invalid_response()
    if source == "pandoc_default":
        if template is not None or version_id is not None:
            raise _invalid_response()
    else:
        if not isinstance(template, dict) or not isinstance(version_id, str):
            raise _invalid_response()
        canonical_version = _canonical_response_uuid(version_id)
        template = _validated_template_identity(template)
        current_version = template["current_version_id"]
        if canonical_version != current_version:
            raise _invalid_response()
        version_id = canonical_version
    return {
        "conversion_upload_max_bytes": upload_limit,
        **(
            {"conversion_upload_hard_max_bytes": hard_limit}
            if hard_limit is not None
            else {}
        ),
        "resolved_template": template,
        "template_version_id": version_id,
        "selection_source": source,
    }


def _validated_template_identity(value: dict[str, Any]) -> dict[str, Any]:
    identity = dict(value)
    for key in ("id", "owner_id", "current_version_id"):
        identity[key] = _canonical_response_uuid(value.get(key))
    revision = value.get("revision")
    if (
        not isinstance(revision, int)
        or isinstance(revision, bool)
        or revision <= 0
        or value.get("status") not in {"active", "archived"}
        or any(
            not isinstance(value.get(key), str)
            for key in ("name", "description", "owner_username")
        )
    ):
        raise _invalid_response()
    identity["revision"] = revision
    return identity


def _canonical_response_uuid(value: Any) -> str:
    if not isinstance(value, str):
        raise _invalid_response()
    try:
        canonical = str(UUID(value))
    except ValueError as error:
        raise _invalid_response() from error
    if canonical != value:
        raise _invalid_response()
    return canonical


def _write_job(writer: OutputWriter, job: dict[str, Any]) -> None:
    for warning in job.get("warnings", ()):
        writer.warning(warning)
    writer.success(_job_summary(job), job)


def _job_summary(job: dict[str, Any]) -> str:
    return f"Job {job['id']} is {job['state']} ({job['progress']}%)."


def _raise_terminal_failure(job: dict[str, Any]) -> None:
    state = job["state"]
    if state == "succeeded":
        return
    message = job.get("error_message")
    code = job.get("error_code")
    correlation = job["correlation_id"]
    if state == "failed" and isinstance(message, str) and isinstance(code, str):
        raise CliError(code.lower(), f"{message} Correlation ID: {correlation}.")
    if state == "failed":
        raise CliError("job_failed", f"The job failed. Correlation ID: {correlation}.")
    messages = {
        "cancelled": "The job was cancelled.",
        "expired": "The job expired before it could be downloaded.",
    }
    raise CliError(f"job_{state}", f"{messages[state]} Correlation ID: {correlation}.")


def _retry_after(
    response: ConversionHttpResponse, *, maximum: float = _MAX_POLL_INTERVAL
) -> float:
    raw = response.headers.get("retry-after")
    try:
        value = float(raw) if raw is not None else math.nan
    except ValueError as error:
        raise _invalid_response() from error
    if not math.isfinite(value) or value <= 0 or value > maximum:
        raise _invalid_response()
    return value


def _string(request: _Request, key: str) -> str:
    value = request.values.get(key)
    if not isinstance(value, str) or not value:
        raise CliError("invalid_request", "The command arguments are invalid.")
    return value


def _uuid(request: _Request, key: str) -> str:
    try:
        return str(UUID(_string(request, key)))
    except ValueError as error:
        raise CliError(
            "identifier_invalid", "The job identifier is invalid."
        ) from error


def _optional_uuid(request: _Request, key: str) -> str | None:
    value = request.values.get(key)
    if value is None:
        return None
    if not isinstance(value, str):
        raise CliError("identifier_invalid", "The template identifier is invalid.")
    try:
        return str(UUID(value))
    except ValueError as error:
        raise CliError(
            "identifier_invalid", "The template identifier is invalid."
        ) from error


def _integer(
    request: _Request, key: str, *, minimum: int, maximum: int | None = None
) -> int:
    try:
        value = int(_string(request, key))
    except ValueError as error:
        raise CliError(
            "invalid_request", "The command arguments are invalid."
        ) from error
    if value < minimum or (maximum is not None and value > maximum):
        raise CliError("invalid_request", "The command arguments are invalid.")
    return value


def _number(request: _Request, key: str, *, minimum: float, maximum: float) -> float:
    try:
        value = float(_string(request, key))
    except ValueError as error:
        raise CliError(
            "invalid_request", "The command arguments are invalid."
        ) from error
    if not math.isfinite(value) or not minimum <= value <= maximum:
        raise CliError("invalid_request", "The command arguments are invalid.")
    return value


def _idempotency_key(value: Any) -> str | None:
    if value is None:
        return None
    if (
        not isinstance(value, str)
        or not value
        or len(value) > _MAX_IDEMPOTENCY_KEY_LENGTH
        or any(
            ord(character) < _ASCII_PRINTABLE_MIN or ord(character) == _ASCII_DELETE
            for character in value
        )
    ):
        raise CliError("idempotency_key_invalid", "The idempotency key is invalid.")
    return value
