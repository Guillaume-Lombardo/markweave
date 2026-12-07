"""Debounced local watch loop over a descriptor-anchored batch selection."""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from threading import Event
from typing import Any

from markweave.cli.batch import (
    InputMounts,
    Selection,
    convert_batch,
    fingerprint,
    output_collision,
    output_conflicts,
    report,
)
from markweave.cli.local_outputs import OutputIdentities
from markweave.cli.output import OutputWriter
from markweave.cli.types import ExitCode

_POLL_SECONDS = 0.25
_DEBOUNCE_SECONDS = 0.35

AssetObserver = Callable[[list[PurePosixPath]], None]
FileFingerprint = tuple[int, ...] | None


@dataclass
class _Document:
    source: FileFingerprint
    template: FileFingerprint
    collision: bool
    changed_at: float | None
    assets: dict[Path, FileFingerprint] = field(default_factory=dict)


def watch(  # noqa: PLR0913 - explicit watch inputs and shared cancellation
    selection: Selection,
    root: int,
    writer: OutputWriter,
    cancelled: Event,
    convert: Callable[[Path, AssetObserver, OutputIdentities], dict[str, Any]],
    *,
    workers: int,
    template: Path | None,
    mounts: InputMounts | None = None,
) -> ExitCode:
    """Convert new or changed sources after their source and assets settle."""
    documents: dict[Path, _Document] = {}
    rendered: dict[Path, OutputIdentities] = {}
    failed = False

    def run(path: Path) -> dict[str, Any]:
        document = documents[path]
        if document.collision:
            raise output_collision()

        def observe(paths: list[PurePosixPath]) -> None:
            document.assets = {
                asset: fingerprint(root, asset, mounts)
                for asset in (path.parent / item for item in paths)
            }

        return convert(path, observe, rendered.setdefault(path, {}))

    while not cancelled.is_set():
        paths = selection.sources(root, mounts)
        conflicts = output_conflicts(paths)
        template_version = (
            fingerprint(root, template, mounts) if template is not None else None
        )
        now = time.monotonic()
        ready: list[Path] = []
        current: dict[Path, _Document] = {}
        for path in paths:
            source = fingerprint(root, path, mounts)
            collision = path in conflicts
            previous = documents.get(path)
            if previous is None:
                current[path] = _Document(source, template_version, collision, now)
                continue
            assets = {
                asset: fingerprint(root, asset, mounts) for asset in previous.assets
            }
            if (source, template_version, collision, assets) != (
                previous.source,
                previous.template,
                previous.collision,
                previous.assets,
            ):
                previous = _Document(source, template_version, collision, now, assets)
            current[path] = previous
            if (
                previous.changed_at is not None
                and now - previous.changed_at >= _DEBOUNCE_SECONDS
            ):
                previous.changed_at = None
                ready.append(path)
        documents = current
        results = []
        if ready and not cancelled.is_set():
            results = convert_batch(ready, run, workers=workers, cancelled=cancelled)
        warnings = mounts.warnings() if mounts is not None else []
        if results or warnings:
            failed |= (
                report(writer, results, mode="watch", mount_warnings=warnings)
                == ExitCode.FAILURE
            )
            writer.flush()
        cancelled.wait(_POLL_SECONDS)
    return ExitCode.FAILURE if failed else ExitCode.SUCCESS
