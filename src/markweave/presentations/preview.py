"""Plan presentation previews in short-lived processes, away from the API process.

Markdown parsing is CPU-bound Python. Running it on an API thread would hold the
interpreter lock that serves every other request, so each preview runs in its own
child process. The process exits after one preview and returns all its memory.
"""

from __future__ import annotations

import json
import os
import pickle
import subprocess
import sys
from contextlib import suppress
from dataclasses import asdict, dataclass
from typing import IO, Literal

from anyio import (
    BrokenResourceError,
    CancelScope,
    CapacityLimiter,
    ClosedResourceError,
    open_process,
)
from anyio.abc import ByteReceiveStream, Process
from anyio.lowlevel import RunVar

from markweave.conversion.archive import ArchiveLimits
from markweave.conversion.errors import ConversionError
from markweave.conversion.html_policy import HtmlPolicy
from markweave.conversion.images import ImageLimits
from markweave.conversion.markdown_blockquote import blockquote_limits
from markweave.presentations.models import PresentationDialect, PresentationOptions
from markweave.presentations.preparation import plan_presentation, prepare_source

_INTERNAL_ERROR = "internal_error"
_PREVIEW_PROCESS_MODULE = "markweave.presentations.preview_process"


class PreviewWorkerUnavailable(Exception):
    """A preview process stopped before it returned a plan."""


class PreviewWorkerFailed(RuntimeError):
    """A preview process reported an unexpected internal failure."""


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
        values = json.loads(payload)
        if values.get(_INTERNAL_ERROR):
            raise PreviewWorkerFailed
        return cls(
            PresentationDialect(values["dialect"]),
            tuple(values["titles"]),
            tuple(values["warnings"]),
            bool(values["explicit_breaks"]),
            values["error"],
            int(values["process_id"]),
        )


def plan_preview(request: PreviewRequest) -> PreviewOutcome:
    """Prepare and plan one source under the request's blockquote budget.

    Conversion errors cross the process boundary as their safe message only.
    """
    try:
        with blockquote_limits(
            request.blockquote_max_line_visits, request.blockquote_timeout_seconds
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


def serve_one(source: IO[bytes], sink: IO[bytes]) -> None:
    """Read one pickled request from the API process and write a JSON outcome.

    Only the parent writes ``source``; the parent never unpickles child output.
    Unexpected failures are reported without their message, which could quote
    document content.
    """
    request = pickle.load(source)  # noqa: S301 - written by the trusted parent
    try:
        outcome = plan_preview(request).to_json()
    except Exception:  # Reported without its message, which may quote content.
        outcome = json.dumps({_INTERNAL_ERROR: True}).encode("utf-8")
    sink.write(outcome)
    sink.flush()


async def _read_all(stream: ByteReceiveStream) -> bytes:
    chunks = [chunk async for chunk in stream]
    return b"".join(chunks)


def _kill(process: Process) -> None:
    with suppress(ProcessLookupError):
        process.kill()


class PreviewProcesses:
    """Run each preview in its own process, at most ``max_processes`` at once.

    Requests beyond the limit wait for a free process; the API's forward-upload
    slots bound how many can wait. A cancelled request kills its process, so an
    abandoned preview stops consuming CPU.
    """

    def __init__(self, max_processes: int) -> None:
        self._max_processes = max_processes
        # A limiter belongs to one event loop; tests run several in turn.
        self._limiter: RunVar[CapacityLimiter] = RunVar("presentation_preview")

    def _current_limiter(self) -> CapacityLimiter:
        try:
            return self._limiter.get()
        except LookupError:
            limiter = CapacityLimiter(self._max_processes)
            self._limiter.set(limiter)
            return limiter

    async def plan(self, request: PreviewRequest) -> PreviewOutcome:
        payload = pickle.dumps(request, protocol=pickle.HIGHEST_PROTOCOL)
        async with self._current_limiter():
            try:
                process = await open_process(
                    [sys.executable, "-I", "-m", _PREVIEW_PROCESS_MODULE],
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    # The child needs no settings or credentials from the API.
                    env={"PATH": os.environ.get("PATH", os.defpath)},
                )
            except OSError:
                # For example, the container's process limit is reached.
                raise PreviewWorkerUnavailable from None
            try:
                stdin, stdout = process.stdin, process.stdout
                if stdin is None or stdout is None:  # pragma: no cover - piped above
                    raise PreviewWorkerUnavailable
                await stdin.send(payload)
                await stdin.aclose()
                output = await _read_all(stdout)
                returncode = await process.wait()
            except BrokenResourceError, ClosedResourceError:
                _kill(process)
                raise PreviewWorkerUnavailable from None
            except BaseException:
                # Cancellation: stop the abandoned preview's CPU work now.
                _kill(process)
                raise
            finally:
                with CancelScope(shield=True):
                    await process.aclose()
        if returncode != 0 or not output:
            raise PreviewWorkerUnavailable
        return PreviewOutcome.from_json(output)
