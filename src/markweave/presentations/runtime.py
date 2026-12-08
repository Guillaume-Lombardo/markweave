"""Configuration mapping for presentation preparation and reference downloads."""

import os
import tempfile
from pathlib import Path

from markweave.config import Settings
from markweave.conversion.archive import ArchiveLimits
from markweave.conversion.images import ImageLimits
from markweave.conversion.pandoc_heap import (
    PANDOC_PROBE_HEAP_BYTES,
    pandoc_heap_arguments,
)
from markweave.templates.engines import (
    TemplateEngineConfig,
    _bounded_regular_file,
    _environment,
    _run,
)


def preparation_limits(settings: Settings) -> tuple[ArchiveLimits, ImageLimits]:
    return (
        ArchiveLimits(
            settings.conversion_upload_max_bytes,
            settings.conversion_max_files,
            settings.conversion_max_decompressed_bytes,
            settings.conversion_max_decompressed_bytes,
            settings.conversion_max_compression_ratio,
            settings.conversion_upload_max_bytes,
            settings.conversion_max_images,
            settings.conversion_max_files,
            hard_archive_bytes=settings.effective_conversion_upload_hard_max_bytes,
            hard_total_uncompressed_bytes=settings.effective_conversion_hard_max_decompressed_bytes,
        ),
        ImageLimits.from_conversion_settings(settings),
    )


def default_reference(settings: Settings) -> bytes:
    """Download the installed Pandoc default, without needing any catalog template."""
    config = TemplateEngineConfig(
        settings.template_pandoc_executable,
        settings.template_libreoffice_executable,
        settings.template_engine_timeout_seconds,
        settings.template_engine_termination_grace_seconds,
        settings.template_engine_workspace_root,
    )
    with tempfile.TemporaryDirectory(
        prefix="markweave-pptx-reference-", dir=config.workspace_root
    ) as directory:
        workspace = Path(directory)
        for name in ("home", "tmp", "cache", "config", "data"):
            (workspace / name).mkdir(mode=0o700)
        output = workspace / "reference.pptx"
        with output.open("xb") as destination:
            _run(
                (
                    config.pandoc_executable,
                    *pandoc_heap_arguments(PANDOC_PROBE_HEAP_BYTES),
                    "--print-default-data-file=reference.pptx",
                ),
                workspace,
                _environment(workspace, os.environ),
                config,
                stdout=destination.fileno(),
            )
        return _bounded_regular_file(output, settings.template_max_archive_bytes)
