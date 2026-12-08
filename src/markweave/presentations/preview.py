"""Plan presentation previews in short-lived processes, away from the API process.

Markdown parsing is CPU-bound Python. Running it on an API thread would hold the
interpreter lock that serves every other request, so each preview runs in its own
child process. The process exits after one preview and returns all its memory.
"""

from __future__ import annotations

import json
import logging
import os
import pickle
import resource
import signal
import subprocess
import sys
from collections.abc import Awaitable, Callable, Generator
from contextlib import contextmanager, suppress
from dataclasses import asdict, dataclass
from enum import StrEnum
from typing import IO, Literal
from uuid import UUID

from anyio import (
    BrokenResourceError,
    CancelScope,
    CapacityLimiter,
    ClosedResourceError,
    create_task_group,
    fail_after,
    open_process,
)
from anyio.abc import ByteReceiveStream, Process
from anyio.lowlevel import RunVar

from markweave.conversion.archive import ArchiveLimits
from markweave.conversion.errors import ConversionError
from markweave.conversion.html_policy import HtmlPolicy
from markweave.conversion.images import ImageLimits
from markweave.conversion.markdown_blockquote import blockquote_limits
from markweave.conversion.markdown_footnotes import footnote_expansion_limit
from markweave.observability import log_event
from markweave.presentations.models import PresentationDialect, PresentationOptions
from markweave.presentations.preparation import plan_presentation, prepare_source

_INTERNAL_ERROR = "internal_error"
_PREVIEW_PROCESS_MODULE = "markweave.presentations.preview_process"
# The kernel kills the process with the highest score first when memory runs out.
_OOM_SCORE_ADJ = b"1000"
_OUTPUT_BASE_BYTES = 1_048_576
# JSON escaping can grow a title up to six times; titles and warnings may also
# repeat source text.
_OUTPUT_BYTES_PER_SOURCE_BYTE = 8


class PreviewFailure(StrEnum):
    """Content-free reason a preview process did not return a plan."""

    START_FAILED = "start_failed"
    TIMED_OUT = "timed_out"
    BROKEN_PIPE = "broken_pipe"
    EXITED = "exited"
    OUTPUT_TOO_LARGE = "output_too_large"
    MALFORMED_OUTPUT = "malformed_output"
    DISCONNECTED = "disconnected"
    # SIGKILL that the API process did not send. The cause is unknown: the
    # kernel's out-of-memory killer and an operator look the same.
    KILLED = "killed"


class PreviewWorkerUnavailable(Exception):
    """A preview process stopped, timed out, or was abandoned before its plan."""

    def __init__(
        self,
        reason: PreviewFailure,
        *,
        exit_code: int | None = None,
        stderr_bytes: int = 0,
    ) -> None:
        super().__init__(reason.value)
        self.reason = reason
        self.exit_code = exit_code
        self.stderr_bytes = stderr_bytes


class PreviewWorkerFailed(RuntimeError):
    """A preview process reported an unexpected internal failure."""

    def __init__(self, exception_type: str) -> None:
        super().__init__(exception_type)
        self.exception_type = exception_type


class PreviewUserLimitExceeded(Exception):
    """The user already has the maximum number of previews in flight."""


class _OutputTooLarge(Exception):
    pass


@dataclass(frozen=True, slots=True)
class PreviewLimits:
    """Operator bounds for preview processes in one API process."""

    max_processes: int = 1
    max_per_user: int = 1
    timeout_seconds: float = 120.0
    memory_limit_bytes: int = 1_073_741_824


@dataclass(frozen=True, slots=True)
class PreviewRequest:
    """Everything one preview needs, in a form that can cross a process boundary."""

    content: bytes
    archive: bool
    archive_limits: ArchiveLimits
    image_limits: ImageLimits
    raster_policy: Literal["resize", "reject"]
    dialect: PresentationDialect
    slide_level: int
    html_policy: HtmlPolicy
    blockquote_max_line_visits: int
    blockquote_timeout_seconds: float
    footnote_expansion_max_bytes: int


@dataclass(frozen=True, slots=True)
class PreviewOutcome:
    """A plan summary, or the content-free reason the source was refused."""

    dialect: PresentationDialect
    titles: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()
    explicit_breaks: bool = False
    error: str | None = None
    process_id: int = 0

    def to_json(self) -> bytes:
        return json.dumps(asdict(self)).encode("utf-8")

    @classmethod
    def from_json(cls, payload: bytes) -> PreviewOutcome:
        """Decode child output; any malformed shape raises ``ValueError``."""
        try:
            values = json.loads(payload)
            if not isinstance(values, dict):
                raise TypeError
            failure = values.get(_INTERNAL_ERROR)
            if failure is not None:
                raise PreviewWorkerFailed(
                    failure if isinstance(failure, str) else "unknown"
                )
            outcome = cls(
                PresentationDialect(values["dialect"]),
                tuple(values["titles"]),
                tuple(values["warnings"]),
                values["explicit_breaks"],
                values["error"],
                values["process_id"],
            )
        except (KeyError, TypeError, UnicodeDecodeError) as error:
            raise ValueError from error
        strings = (*outcome.titles, *outcome.warnings)
        if (
            not all(isinstance(value, str) for value in strings)
            or not isinstance(outcome.explicit_breaks, bool)
            or not isinstance(outcome.error, str | None)
            or not isinstance(outcome.process_id, int)
        ):
            raise ValueError
        return outcome


def plan_preview(request: PreviewRequest) -> PreviewOutcome:
    """Prepare and plan one source under the request's blockquote and footnote budgets.

    Conversion errors cross the process boundary as their safe message only.
    """
    try:
        with (
            blockquote_limits(
                request.blockquote_max_line_visits, request.blockquote_timeout_seconds
            ),
            footnote_expansion_limit(request.footnote_expansion_max_bytes),
        ):
            document = prepare_source(
                request.content,
                archive=request.archive,
                archive_limits=request.archive_limits,
                raster_policy=request.raster_policy,
                image_limits=request.image_limits,
                dialect=request.dialect,
            )
            plan = plan_presentation(
                document,
                PresentationOptions(request.dialect, request.slide_level),
                html_policy=request.html_policy,
            )
    except ConversionError as error:
        return PreviewOutcome(request.dialect, error=str(error), process_id=os.getpid())
    return PreviewOutcome(
        plan.options.dialect,
        plan.titles,
        plan.warnings,
        plan.explicit_breaks,
        process_id=os.getpid(),
    )


def limit_preview_process(memory_limit_bytes: int) -> None:
    """Cap this process's address space and prefer it as the OOM victim.

    An exhausted cap fails the preview with ``MemoryError``. The raised OOM
    score asks the kernel to kill this preview rather than the API if the
    container still runs out of memory. Both settings are best effort: the
    preview runs without the one the runtime refuses.
    """
    with suppress(OSError), open("/proc/self/oom_score_adj", "wb") as score:
        score.write(_OOM_SCORE_ADJ)
    with suppress(OSError, ValueError):
        _soft, hard = resource.getrlimit(resource.RLIMIT_AS)
        limit = (
            memory_limit_bytes
            if hard == resource.RLIM_INFINITY
            else min(memory_limit_bytes, hard)
        )
        resource.setrlimit(resource.RLIMIT_AS, (limit, hard))


def serve_one(source: IO[bytes], sink: IO[bytes]) -> None:
    """Read one pickled request from the API process and write a JSON outcome.

    Only the parent writes ``source``; the parent never unpickles child output.
    Unexpected failures report only their exception type, because a message
    could quote document content.
    """
    try:
        request = pickle.load(source)  # noqa: S301 - written by the trusted parent
        outcome = plan_preview(request).to_json()
    except Exception as error:
        outcome = json.dumps({_INTERNAL_ERROR: type(error).__qualname__}).encode()
    sink.write(outcome)
    sink.flush()


async def _read_bounded(stream: ByteReceiveStream, limit: int) -> bytes:
    chunks: list[bytes] = []
    size = 0
    async for chunk in stream:
        size += len(chunk)
        if size > limit:
            raise _OutputTooLarge
        chunks.append(chunk)
    return b"".join(chunks)


def output_limit(request: PreviewRequest) -> int:
    """Bound the plan a preview process may return for ``request``.

    Titles and warnings come from the Markdown, so an archive is bounded by the
    largest Markdown entry it may hold, not by its compressed size.
    """
    source_bytes = len(request.content)
    if request.archive:
        source_bytes = max(source_bytes, request.archive_limits.max_markdown_bytes)
    return _OUTPUT_BASE_BYTES + _OUTPUT_BYTES_PER_SOURCE_BYTE * source_bytes


def _decode_exit(
    output: bytes, returncode: int | None, input_refused: bool, stderr_bytes: int
) -> PreviewOutcome:
    """Turn the output of a child that exited on its own into a plan or a failure."""
    if returncode == -signal.SIGKILL:
        # Every kill the API process sends ends its run with a failure or a
        # cancellation, so this one came from elsewhere.
        raise PreviewWorkerUnavailable(
            PreviewFailure.KILLED, exit_code=returncode, stderr_bytes=stderr_bytes
        )
    if returncode != 0:
        raise PreviewWorkerUnavailable(
            PreviewFailure.BROKEN_PIPE if input_refused else PreviewFailure.EXITED,
            exit_code=returncode,
            stderr_bytes=stderr_bytes,
        )
    try:
        return PreviewOutcome.from_json(output)
    except ValueError:
        raise PreviewWorkerUnavailable(
            PreviewFailure.BROKEN_PIPE
            if input_refused
            else PreviewFailure.MALFORMED_OUTPUT,
            stderr_bytes=stderr_bytes,
        ) from None


def _kill(process: Process) -> None:
    with suppress(ProcessLookupError):
        process.kill()


def log_preview_failure(
    error: PreviewWorkerUnavailable | PreviewWorkerFailed, owner_id: UUID
) -> None:
    """Record why a preview failed without any document content."""
    if isinstance(error, PreviewWorkerFailed):
        log_event(
            "presentation_preview_failed",
            level=logging.ERROR,
            owner_id=str(owner_id),
            exception_type=error.exception_type,
        )
        return
    fields: dict[str, object] = {
        "owner_id": str(owner_id),
        "preview_failure": error.reason.value,
        "stderr_bytes": error.stderr_bytes,
    }
    if error.exit_code is not None:
        fields["exit_code"] = error.exit_code
    level = (
        logging.INFO if error.reason is PreviewFailure.DISCONNECTED else logging.WARNING
    )
    log_event("presentation_preview_failed", level=level, **fields)


class PreviewProcesses:
    """Run each preview in its own process within operator bounds.

    At most ``max_processes`` previews run at once and each user may have at
    most ``max_per_user`` in flight. One deadline covers the wait for a process
    and the preview itself. Timeout, cancellation, and client disconnect kill
    the preview process, so an abandoned preview stops consuming CPU.
    """

    def __init__(self, limits: PreviewLimits) -> None:
        self._limits = limits
        self._in_flight: dict[UUID, int] = {}
        # A limiter belongs to one event loop; tests run several in turn.
        self._limiter: RunVar[CapacityLimiter] = RunVar("presentation_preview")

    def _current_limiter(self) -> CapacityLimiter:
        try:
            return self._limiter.get()
        except LookupError:
            limiter = CapacityLimiter(self._limits.max_processes)
            self._limiter.set(limiter)
            return limiter

    @contextmanager
    def admit(self, owner_id: UUID) -> Generator[None]:
        """Reserve one of the user's preview slots or refuse immediately."""
        count = self._in_flight.get(owner_id, 0)
        if count >= self._limits.max_per_user:
            raise PreviewUserLimitExceeded
        self._in_flight[owner_id] = count + 1
        try:
            yield
        finally:
            remaining = self._in_flight[owner_id] - 1
            if remaining:
                self._in_flight[owner_id] = remaining
            else:
                del self._in_flight[owner_id]

    async def plan(
        self,
        request: PreviewRequest,
        *,
        disconnected: Callable[[], Awaitable[None]] | None = None,
    ) -> PreviewOutcome:
        """Plan in a child process; stop it when ``disconnected`` returns."""
        outcome: PreviewOutcome | None = None
        failure: Exception | None = None
        async with create_task_group() as group:
            if disconnected is not None:

                async def cancel_on_disconnect() -> None:
                    with suppress(Exception):
                        await disconnected()
                        group.cancel_scope.cancel()

                group.start_soon(cancel_on_disconnect)
            try:
                outcome = await self._plan_within_deadline(request)
            except Exception as error:
                failure = error
            group.cancel_scope.cancel()
        if failure is not None:
            raise failure
        if outcome is None:
            raise PreviewWorkerUnavailable(PreviewFailure.DISCONNECTED)
        return outcome

    async def _plan_within_deadline(self, request: PreviewRequest) -> PreviewOutcome:
        try:
            with fail_after(self._limits.timeout_seconds):
                async with self._current_limiter():
                    # Pickle only once a process is free, so waiting previews
                    # hold no second copy of their source.
                    payload = pickle.dumps(request, protocol=pickle.HIGHEST_PROTOCOL)
                    return await self._run_child(payload, output_limit(request))
        except TimeoutError:
            raise PreviewWorkerUnavailable(PreviewFailure.TIMED_OUT) from None

    async def _run_child(self, payload: bytes, max_output_bytes: int) -> PreviewOutcome:
        try:
            process = await open_process(
                [
                    sys.executable,
                    "-I",
                    "-m",
                    _PREVIEW_PROCESS_MODULE,
                    str(self._limits.memory_limit_bytes),
                ],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                # The child needs no settings or credentials from the API.
                env={"PATH": os.environ.get("PATH", os.defpath)},
            )
        except OSError:
            # For example, the container's process limit is reached.
            raise PreviewWorkerUnavailable(PreviewFailure.START_FAILED) from None
        stdin, stdout, stderr = process.stdin, process.stdout, process.stderr
        if stdin is None or stdout is None or stderr is None:  # pragma: no cover
            _kill(process)
            raise PreviewWorkerUnavailable(PreviewFailure.START_FAILED)
        output = b""
        returncode: int | None = None
        failure: Exception | None = None
        input_refused = False
        stderr_bytes = 0

        async def count_stderr() -> None:
            # Tracebacks can quote content: count the bytes, never keep them.
            nonlocal stderr_bytes
            with suppress(Exception):
                async for chunk in stderr:
                    stderr_bytes += len(chunk)

        try:
            async with create_task_group() as group:
                group.start_soon(count_stderr)
                try:
                    try:
                        await stdin.send(payload)
                        await stdin.aclose()
                    except BrokenResourceError, ClosedResourceError:
                        # The child stopped reading, for example at its memory
                        # cap. It may still have reported why.
                        input_refused = True
                    output = await _read_bounded(stdout, max_output_bytes)
                    returncode = await process.wait()
                except Exception as error:
                    failure = error
                    _kill(process)
                    group.cancel_scope.cancel()
        except BaseException:
            # Timeout, disconnect, or shutdown: stop the abandoned preview now.
            _kill(process)
            raise
        finally:
            with CancelScope(shield=True):
                await process.aclose()
        if isinstance(failure, _OutputTooLarge):
            raise PreviewWorkerUnavailable(
                PreviewFailure.OUTPUT_TOO_LARGE, stderr_bytes=stderr_bytes
            )
        if failure is not None:
            raise failure
        return _decode_exit(output, returncode, input_refused, stderr_bytes)
