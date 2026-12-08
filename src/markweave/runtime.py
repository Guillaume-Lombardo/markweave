"""Executable package-native API and worker runtime assembly."""

from __future__ import annotations

import logging
import os
import signal
import sys
from collections.abc import Callable, Sequence
from threading import Event
from types import FrameType
from typing import Any

import uvicorn
from fastapi import FastAPI

from markweave.app import build_components, create_app
from markweave.auth.oidc_provider import CALLBACK_PATH
from markweave.config import ConfigurationError, Settings, StorageProfile
from markweave.conversion.processor import build_production_processor

UVICORN_ACCESS_LOG_FIELDS = 5


class OidcAccessLogFilter(logging.Filter):
    """Keep authorization codes and state out of Uvicorn access records."""

    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args
        if isinstance(args, tuple) and len(args) == UVICORN_ACCESS_LOG_FIELDS:
            peer, method, target, version, status_code = args
            # Below MARKWEAVE_PUBLIC_BASE_PATH the callback keeps its prefix.
            path = target.partition("?")[0] if isinstance(target, str) else ""
            if path.endswith(CALLBACK_PATH):
                record.args = (peer, method, path, version, status_code)
        return True


def build_embedded_app(settings: Settings | None = None) -> FastAPI:
    """Build the one-process standalone API and embedded worker lifecycle."""

    resolved = settings or Settings.load()
    if resolved.storage_profile is not StorageProfile.STANDALONE:
        raise ConfigurationError("Embedded worker requires standalone storage")
    components = build_components(resolved)
    try:
        processor = build_production_processor(
            resolved,
            components.object_store,
            resolve_csl_style=(
                components.templates.resolve_csl_style if components.templates else None
            ),
        )
        worker = components.build_embedded_worker(
            worker_id=f"embedded-{os.getpid()}",
            processor=processor,
            thread_name="md-converter-embedded-worker",
        )
        reverse_stop_seconds = (
            resolved.reversion_worker_max_duration_seconds
            + resolved.reversion_worker_heartbeat_seconds
            if resolved.reversion_execution_configured
            and resolved.reversion_worker_max_duration_seconds is not None
            and resolved.reversion_worker_heartbeat_seconds is not None
            else 0.0
        )
        return create_app(
            resolved,
            components=components,
            embedded_worker=worker,
            embedded_worker_stop_timeout_seconds=max(
                resolved.job_max_duration_seconds
                + resolved.template_engine_termination_grace_seconds
                + resolved.worker_heartbeat_seconds,
                reverse_stop_seconds,
            ),
            manage_components=True,
        )
    except Exception:
        components.close()
        raise


def run_external_worker(settings: Settings | None = None) -> None:
    """Run one distributed worker until SIGINT or SIGTERM requests shutdown."""

    resolved = settings or Settings.load()
    if resolved.storage_profile is not StorageProfile.DISTRIBUTED:
        raise ConfigurationError("External worker requires distributed storage")
    # Workers write webhook events to the outbox; only the API delivers them.
    components = build_components(resolved, webhook_delivery=False)
    stop = Event()
    previous_handlers: dict[
        signal.Signals, int | Callable[[int, FrameType | None], Any] | None
    ] = {}

    def request_stop(_signum: int, _frame: object) -> None:
        stop.set()

    try:
        previous_handlers = {
            current: signal.signal(current, request_stop)
            for current in (signal.SIGINT, signal.SIGTERM)
        }
        processor = build_production_processor(
            resolved,
            components.object_store,
            resolve_csl_style=(
                components.templates.resolve_csl_style if components.templates else None
            ),
        )
        runtime = components.build_external_worker_runtime(
            worker_id=f"external-{os.getpid()}", processor=processor
        )
        runtime.run(stop)
    finally:
        for current, previous in previous_handlers.items():
            signal.signal(current, previous)
        components.close()


def run_http_service(settings: Settings | None = None) -> StorageProfile:
    """Run the selected profile's API using the existing application assembly."""
    resolved = settings or Settings.load()
    app = (
        build_embedded_app(resolved)
        if resolved.storage_profile is StorageProfile.STANDALONE
        else create_app(resolved)
    )
    access_log = logging.getLogger("uvicorn.access")
    sanitizer = OidcAccessLogFilter()
    access_log.addFilter(sanitizer)
    try:
        uvicorn.run(
            app,
            host=resolved.host,
            port=resolved.port,
            proxy_headers=False,
            server_header=False,
        )
    finally:
        access_log.removeFilter(sanitizer)
    return resolved.storage_profile


def main(arguments: Sequence[str] | None = None) -> int:
    """Dispatch exactly one package runtime mode for the container entrypoint."""

    selected = tuple(sys.argv[1:] if arguments is None else arguments)
    if selected == ("embedded-worker",):
        settings = Settings.load()
        if settings.storage_profile is not StorageProfile.STANDALONE:
            raise ConfigurationError("Embedded worker requires standalone storage")
        run_http_service(settings)
        return 0
    if selected == ("external-worker",):
        run_external_worker()
        return 0
    raise SystemExit(
        "usage: python -m markweave.runtime <embedded-worker|external-worker>"
    )


if __name__ == "__main__":  # pragma: no cover - exercised by container entrypoints
    raise SystemExit(main())
