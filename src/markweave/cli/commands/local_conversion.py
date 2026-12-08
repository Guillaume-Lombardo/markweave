"""Explicit serverless local mode of ``markweave convert`` (D1).

``markweave convert SOURCE --local`` converts the operator's own file through the
service's validation and document-engine adapters without the HTTP API, an
account, persistence, or malware scanning. Without ``--local`` the command keeps
its unchanged HTTP-only submission behavior.
"""

from __future__ import annotations

import argparse
import errno
import os
import stat
import threading
import time
import unicodedata
from collections.abc import Callable, Sequence
from contextlib import ExitStack, nullcontext
from dataclasses import dataclass, replace
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any

from markweave.cli import batch, watch
from markweave.cli.batch import Cancellation as _Cancellation
from markweave.cli.commands.conversions import _confirm_large_archive
from markweave.cli.commands.document_options import (
    DOCUMENT_OPTION_NAMES,
    selected_options,
)
from markweave.cli.errors import CliError
from markweave.cli.local_outputs import (
    OutputIdentities,
    check_destination,
    publish_outputs,
)
from markweave.cli.markdown_package import (
    PackageError,
    batch_asset_scope,
    package_markdown,
)
from markweave.cli.output import OutputWriter
from markweave.cli.types import CommandContext, ExitCode
from markweave.conversion.source_format import MARKDOWN_SUFFIXES

if TYPE_CHECKING:
    from markweave.conversion.local import LocalConversionResult
    from markweave.conversion.local_settings import LocalConversionSettings
    from markweave.presentations.models import PresentationOptions

_LOCAL_DESTS = (
    "local_mode",
    "local_to",
    "local_template",
    "local_output_dir",
    "local_require_pinned",
    "local_overwrite",
    "local_watch",
)
_FORMATS = ("docx", "pdf", "html", "odt", "pptx")
_PRESENTATION_OPTIONS = (
    ("presentation_dialect", "--presentation-dialect"),
    ("slide_level", "--slide-level"),
)
_TEMPLATE_SUFFIXES = frozenset({".docx", ".pptx"})
_READ_FLAGS = os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK


@dataclass(frozen=True)
class LocalInvocation:
    """Parser-local state passed through the stable root-handler seam."""

    namespace: argparse.Namespace


class _LocalOption(argparse.Action):
    """Record one local option and route the invocation to the local handler."""

    def __call__(
        self,
        parser: argparse.ArgumentParser,
        namespace: argparse.Namespace,
        values: str | Sequence[Any] | None,
        option_string: str | None = None,
    ) -> None:
        del parser, option_string
        setattr(namespace, self.dest, True if self.nargs == 0 else values)
        namespace.command_handler = _convert_locally
        namespace.command_name = LocalInvocation(namespace)


def register(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """Add the explicit local mode to the already registered ``convert`` command."""
    convert = subparsers.choices["convert"]
    remote_options: list[tuple[str, str]] = []
    for action in convert._actions:
        if action.option_strings and action.dest != "help":
            # Remote handlers read their own request values, never these attributes;
            # suppressing defaults lets local mode detect explicit remote options.
            action.default = argparse.SUPPRESS
            if action.dest not in (
                "allow_large_archive",
                "batch_mode",
                "concurrency",
                "strict",
                *DOCUMENT_OPTION_NAMES,
                *(dest for dest, _ in _PRESENTATION_OPTIONS),
            ):
                remote_options.append((action.dest, action.option_strings[-1]))
    convert.set_defaults(local_remote_options=tuple(remote_options))
    _keep_remote_abbreviations(convert)
    group = convert.add_argument_group(
        "local conversion (no server)",
        "Convert the operator's own file on this host with the same validation, "
        "limits, and document engines as the service. Requires the MARKWEAVE_* "
        "conversion settings; see docs/conversion-cli.md.",
    )
    group.add_argument(
        "--local",
        dest="local_mode",
        nargs=0,
        action=_LocalOption,
        help="Convert locally without the HTTP API, an account, or ClamAV.",
    )
    group.add_argument(
        "--to",
        dest="local_to",
        metavar="FORMATS",
        action=_LocalOption,
        help=(
            "Comma-separated local outputs: docx, pdf, html, odt, pptx (default: docx)."
        ),
    )
    group.add_argument(
        "--template",
        dest="local_template",
        metavar="FILE",
        action=_LocalOption,
        help=(
            "Local reference template (default: Pandoc's): a Word .docx for "
            "docx, pdf, html, and odt, or a PowerPoint .pptx for --to pptx alone."
        ),
    )
    group.add_argument(
        "-o",
        "--output-dir",
        dest="local_output_dir",
        metavar="DIRECTORY",
        action=_LocalOption,
        help="Existing directory for local outputs (default: current directory).",
    )
    group.add_argument(
        "--require-pinned",
        dest="local_require_pinned",
        nargs=0,
        action=_LocalOption,
        help="Fail instead of warning when an engine differs from its approved pin.",
    )
    group.add_argument(
        "--overwrite",
        dest="local_overwrite",
        nargs=0,
        action=_LocalOption,
        help="Atomically replace existing regular local output files.",
    )

    group.add_argument(
        "--watch",
        dest="local_watch",
        nargs=0,
        action=_LocalOption,
        help="Regenerate local outputs when selected sources or their assets change.",
    )


def _keep_remote_abbreviations(convert: argparse.ArgumentParser) -> None:
    """Resolve prefixes that only local options made ambiguous to the remote option.

    Before local mode, ``--out`` meant ``--output`` and ``--r`` meant ``--retries``.
    Local options still require an unambiguous spelling of their own.
    """
    resolve = convert._get_option_tuples

    def remote_first(option_string: str) -> list[Any]:
        matches = resolve(option_string)
        if len(matches) > 1:
            remote = [match for match in matches if match[0].dest not in _LOCAL_DESTS]
            if len(remote) == 1:
                return remote
        return matches

    setattr(convert, "_get_option_tuples", remote_first)  # noqa: B010


def _confirm_source_size(
    context: CommandContext,
    settings: LocalConversionSettings,
    source: bytes,
    *,
    archive: bool,
    confirmed: bool,
) -> bool:
    from markweave.conversion.archive import conversion_size_limits  # noqa: PLC0415
    from markweave.conversion.errors import ConversionError  # noqa: PLC0415
    from markweave.conversion.size_policy import (  # noqa: PLC0415
        ConversionSizeError,
        SizeLimit,
        require_size_confirmation,
    )

    upload = SizeLimit(
        "upload",
        len(source),
        settings.conversion_upload_max_bytes,
        settings.effective_conversion_upload_hard_max_bytes,
    )
    try:
        limits = conversion_size_limits(source, upload, settings, archive=archive)
        return require_size_confirmation(limits, confirmed=confirmed)
    except ConversionError as error:
        raise CliError(error.code.value, str(error)) from None
    except ConversionSizeError as error:
        if not error.confirmation_required:
            raise CliError("conversion_size_limit_exceeded", str(error)) from None
        _confirm_large_archive(context, str(error))
        return True


def _convert_locally(
    context: CommandContext, writer: OutputWriter, invocation: LocalInvocation
) -> ExitCode | None:
    namespace = invocation.namespace
    if getattr(namespace, "local_mode", False) is not True:
        raise CliError(
            "local_mode_required",
            "Local conversion options require --local.",
            exit_code=ExitCode.USAGE,
        )
    remote = [
        option
        for dest, option in getattr(namespace, "local_remote_options", ())
        if dest in namespace
    ]
    if remote:
        raise CliError(
            "local_option_unsupported",
            f"{remote[0]} is not supported with --local.",
            exit_code=ExitCode.USAGE,
        )
    _check_output_options(namespace, _formats(getattr(namespace, "local_to", None)))
    source = _required_string(namespace, "source")
    watching = getattr(namespace, "local_watch", False)
    batching = getattr(namespace, "batch_mode", False)
    concurrency = getattr(namespace, "concurrency", None)
    if concurrency is not None and not (batching or watching):
        raise _usage("--concurrency requires --batch or --watch.")
    if batching or watching:
        with _Cancellation() as cancelled:
            return _local_batch(
                replace(context, non_interactive=True),
                writer,
                namespace,
                batch.Selection.parse(source),
                cancelled,
            )
    payload = _convert_document(context, namespace, Path(source))
    for warning in payload["warnings"]:
        writer.warning(warning)
    names = ", ".join(item["file"] for item in payload["outputs"])
    writer.success(
        f"Converted locally to {names}; traceability: {payload['manifest_file']}.",
        payload,
    )
    return None


@dataclass(frozen=True)
class _BatchInput:
    root: int
    output: int
    mounts: batch.InputMounts
    observe_assets: watch.AssetObserver
    template: Path | None
    template_fd: int | None
    watched_outputs: OutputIdentities | None = None


def _local_batch(
    context: CommandContext,
    writer: OutputWriter,
    namespace: argparse.Namespace,
    selection: batch.Selection,
    cancelled: threading.Event,
) -> ExitCode:
    watching = getattr(namespace, "local_watch", False)
    workers = getattr(namespace, "concurrency", 1)
    output_value = getattr(namespace, "local_output_dir", None)
    output = batch.resolved_path(output_value or ".")
    template_value = getattr(namespace, "local_template", None)
    template = (
        batch.resolved_path(template_value) if template_value is not None else None
    )
    if template is not None and template.is_relative_to(selection.root):
        template = template.relative_to(selection.root)
    external_template = (
        template if template is not None and template.is_absolute() else None
    )
    replacing = watching or getattr(namespace, "local_overwrite", False)
    if replacing and output.is_relative_to(selection.root):
        raise _usage(
            "Local batch replacements require an output directory outside the input tree."
        )
    if watching and not output_value:
        raise _usage("--watch requires an explicit --output-dir.")

    def convert(root: int, output_fd: int, template_fd: int | None) -> ExitCode:
        input_mounts = batch.InputMounts(root, output=output_fd if replacing else None)
        if replacing and os.path.samestat(os.fstat(root), os.fstat(output_fd)):
            raise _usage(
                "Local batch replacements require a separate input and output directory."
            )

        def run(
            path: Path,
            observe: watch.AssetObserver,
            watched_outputs: OutputIdentities | None = None,
        ) -> dict[str, Any]:
            return _convert_document(
                context,
                namespace,
                path,
                cancelled,
                batch_input=_BatchInput(
                    root,
                    output_fd,
                    input_mounts,
                    observe,
                    template,
                    template_fd,
                    watched_outputs,
                ),
            )

        def template_fingerprint() -> tuple[int, ...] | None:
            if template is None:
                return None
            if template_fd is not None:
                return batch.fingerprint(template_fd, Path(template.name))
            return batch.fingerprint(root, template, input_mounts)

        if watching:
            for notice in selection.notices():
                input_mounts.warn(Path(notice["path"]), notice["message"])
            return watch.watch(
                selection,
                root,
                writer,
                cancelled,
                run,
                workers=workers,
                template=template_fingerprint,
                mounts=input_mounts,
            )
        try:
            sources = selection.sources(root, input_mounts)
        except CliError:
            notices = input_mounts.notices()
            if notices:
                batch.report(
                    writer,
                    [],
                    mode="local",
                    notices=notices,
                    mount_warnings=input_mounts.warnings(),
                )
            raise
        initial_warnings = input_mounts.warnings()
        initial_notices = input_mounts.notices()
        if not sources and not (initial_warnings or initial_notices):
            raise batch.no_sources(selection)
        initial_notices = [*selection.notices(), *initial_notices]
        conflicts = batch.output_conflicts(sources)

        def run_batch(path: Path) -> dict[str, Any]:
            if path in conflicts:
                raise batch.output_collision()
            return run(path, lambda _assets: None)

        results = batch.convert_batch(
            sources, run_batch, workers=workers, cancelled=cancelled
        )
        return batch.report(
            writer,
            results,
            mode="local",
            mount_warnings=[*initial_warnings, *input_mounts.warnings()],
            notices=[*initial_notices, *input_mounts.notices()],
        )

    return _run_local_batch(selection, output, external_template, convert)


def _run_local_batch(
    selection: batch.Selection,
    output: Path,
    external_template: Path | None,
    convert: Callable[[int, int, int | None], ExitCode],
) -> ExitCode:
    with ExitStack() as cleanup:
        try:
            output_fd = cleanup.enter_context(batch.OpenDirectory(output))
        except OSError:
            raise CliError(
                "output_directory_invalid",
                "The output directory must be an existing real directory.",
            ) from None
        try:
            template_fd = (
                cleanup.enter_context(batch.OpenDirectory(external_template.parent))
                if external_template is not None
                else None
            )
        except OSError:
            raise CliError(
                "template_unavailable", "The local template is unavailable."
            ) from None
        return batch.with_selection(
            selection, lambda root: convert(root, output_fd, template_fd)
        )


def _convert_document(  # noqa: PLR0915 - shared local pipeline and publication
    context: CommandContext,
    namespace: argparse.Namespace,
    source_path: Path,
    cancelled: threading.Event | None = None,
    *,
    batch_input: _BatchInput | None = None,
) -> dict[str, Any]:
    formats = _formats(getattr(namespace, "local_to", None))
    stem, source_kind = _source_identity(source_path)
    template_value = getattr(namespace, "local_template", None)
    template_path = Path(template_value) if template_value is not None else None
    if template_path is not None:
        _check_template_type(template_path, formats)
    output_directory = Path(getattr(namespace, "local_output_dir", None) or ".")
    explicit_overwrite = getattr(namespace, "local_overwrite", False)
    watched_outputs = batch_input.watched_outputs if batch_input is not None else None
    overwrite = explicit_overwrite or bool(watched_outputs)
    require_pinned = getattr(namespace, "local_require_pinned", False) is True

    from markweave.conversion.errors import ConversionError  # noqa: PLC0415
    from markweave.conversion.local import (  # noqa: PLC0415
        LocalConversionError,
        LocalConversionRequest,
        LocalConverter,
        LocalOutput,
    )
    from markweave.conversion.markdown_blockquote import (  # noqa: PLC0415
        blockquote_limits,
    )
    from markweave.presentations.models import (  # noqa: PLC0415
        PresentationDialect,
        PresentationOptions,
    )

    outputs = frozenset(LocalOutput(value) for value in formats)
    presentation_options = (
        PresentationOptions(
            PresentationDialect(getattr(namespace, "presentation_dialect", "auto")),
            getattr(namespace, "slide_level", 2),
        )
        if LocalOutput.PPTX in outputs
        else None
    )
    settings = _load_local_settings()
    with blockquote_limits(
        settings.conversion_blockquote_max_line_visits,
        settings.conversion_blockquote_timeout_seconds,
    ):
        batch.checkpoint(cancelled)
        source, packaged = _local_source(
            source_path,
            settings.effective_conversion_upload_hard_max_bytes,
            batch_input,
            cancelled,
            _image_discovery(presentation_options, outputs - {LocalOutput.PPTX}),
        )
        batch.checkpoint(cancelled)
        if packaged:
            from markweave.jobs.models import SourceKind  # noqa: PLC0415

            source_kind = SourceKind.ARCHIVE
        confirmed = _confirm_source_size(
            context,
            settings,
            source,
            archive=source_kind.value == "archive",
            confirmed=getattr(namespace, "allow_large_archive", False),
        )
        batch.checkpoint(cancelled)
        template, template_parent = _local_template(
            template_path, settings.template_max_archive_bytes, batch_input, cancelled
        )
        document_options = selected_options(vars(namespace))
        names = [f"{stem}.{value}" for value in formats]
        manifest_name = f"{stem}.traceability.json"
        directory = (
            _open_directory(output_directory)
            if batch_input is None
            else os.open(
                ".",
                os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC,
                dir_fd=batch_input.output,
            )
        )
        try:
            if template_path is not None and template_parent is not None:
                protected_template = (
                    batch_input.template if batch_input is not None else None
                )
                _protect_template(
                    directory,
                    names,
                    protected_template or template_path,
                    template_parent,
                )
            for name in (*names, manifest_name):
                check_destination(directory, name, overwrite=overwrite)
            deadline = (
                time.monotonic() + context.timeout_seconds
                if context.timeout_seconds is not None
                else None
            )
            cancellation = (
                _Cancellation() if cancelled is None else nullcontext(cancelled)
            )
            with cancellation as cancel_event:
                try:
                    result = LocalConverter(settings).convert(
                        LocalConversionRequest(
                            source=source,
                            source_kind=source_kind,
                            outputs=outputs,
                            template=template,
                            require_pinned=require_pinned,
                            document_options=document_options,
                            presentation_options=presentation_options,
                            strict=getattr(namespace, "strict", False),
                            **({"allow_large_archive": True} if confirmed else {}),
                        ),
                        deadline_monotonic=deadline,
                        cancellation_requested=cancel_event.is_set,
                    )
                except (LocalConversionError, ConversionError) as error:
                    raise _conversion_error(error, cancel_event, deadline) from None

                def checkpoint() -> None:
                    if cancel_event.is_set():
                        raise _cancelled_error()
                    if deadline is not None and time.monotonic() >= deadline:
                        raise _timeout_error()

                checkpoint()
                files = [
                    (name, result.outputs[LocalOutput(value)])
                    for name, value in zip(names, formats, strict=True)
                ]
                identities = publish_outputs(
                    directory,
                    [*files, (manifest_name, result.manifest)],
                    overwrite=overwrite,
                    checkpoint=checkpoint,
                    expected=watched_outputs
                    if watched_outputs and not explicit_overwrite
                    else None,
                    lock_timeout_seconds=(
                        max(0.0, deadline - time.monotonic())
                        if deadline is not None
                        else settings.template_engine_timeout_seconds
                    ),
                )
        finally:
            os.close(directory)
        if watched_outputs is not None:
            watched_outputs.update(identities)
        return _payload(result, names, formats, manifest_name)


def _image_discovery(
    presentation: PresentationOptions | None, documents: frozenset[object]
) -> Callable[[str], tuple[str, ...]] | None:
    """Discover the images a presentation reads, with the documents' images."""
    if presentation is None:
        return None
    from markweave.conversion.image_references import (  # noqa: PLC0415
        image_destinations,
    )
    from markweave.presentations.preparation import (  # noqa: PLC0415
        presentation_images,
    )

    def discover(markdown: str) -> tuple[str, ...]:
        found = presentation_images(markdown, presentation.dialect)
        return (*image_destinations(markdown), *found) if documents else found

    return discover


def _local_source(
    path: Path,
    limit: int,
    batch_input: _BatchInput | None,
    cancelled: threading.Event | None,
    discover: Callable[[str], tuple[str, ...]] | None = None,
) -> tuple[bytes, bool]:
    if batch_input is None:
        return _read_file(path, limit, "source"), False

    def check_asset(descriptor: int, asset: PurePosixPath) -> None:
        batch.checkpoint(cancelled)
        batch_input.mounts.check(descriptor, Path(asset))

    try:
        with batch.OpenDirectory(
            path.parent, root=batch_input.root, mounts=batch_input.mounts
        ) as directory:
            batch.checkpoint(cancelled)
            source = _read_file(
                path,
                limit,
                "source",
                directory=directory,
                check=lambda descriptor: batch_input.mounts.check_source(
                    descriptor, path
                ),
            )
            if path.suffix.casefold() not in MARKDOWN_SUFFIXES:
                return source, False
            batch.checkpoint(cancelled)
            package = package_markdown(
                directory,
                source,
                upload_limit=lambda: limit,
                observe_assets=batch_input.observe_assets,
                check_asset=check_asset,
                scope=batch_asset_scope(path, batch_input.root, batch_input.mounts),
                discover=discover,
            )
    except batch.SkippedInput:
        raise
    except OSError:
        raise CliError(
            "source_unavailable", "The local source is unavailable."
        ) from None
    except PackageError as error:
        raise CliError(error.code, error.message) from None
    return (package.content, True) if package is not None else (source, False)


def _local_template(
    path: Path | None,
    limit: int,
    batch_input: _BatchInput | None,
    cancelled: threading.Event | None,
) -> tuple[bytes | None, os.stat_result | None]:
    if path is None:
        return None, None
    if batch_input is None:
        template = _read_file(path, limit, "template")
        try:
            return template, os.stat(path.parent)
        except OSError:
            raise CliError(
                "template_unavailable", "The local template is unavailable."
            ) from None
    target = batch_input.template or path
    mounts = batch_input.mounts
    try:
        if batch_input.template_fd is not None:
            batch.checkpoint(cancelled)
            directory = batch_input.template_fd
            return _read_file(target, limit, "template", directory=directory), os.fstat(
                directory
            )
        with batch.OpenDirectory(
            target.parent, root=batch_input.root, mounts=mounts
        ) as directory:
            batch.checkpoint(cancelled)
            template = _read_file(
                target,
                limit,
                "template",
                directory=directory,
                check=lambda descriptor: mounts.check(descriptor, target),
            )
            return template, os.fstat(directory)
    except OSError:
        raise CliError(
            "template_unavailable", "The local template is unavailable."
        ) from None


def _protect_template(
    directory: int, names: list[str], template: Path, parent: os.stat_result
) -> None:
    if batch.output_name_key(template.name) in map(
        batch.output_name_key, names
    ) and os.path.samestat(os.fstat(directory), parent):
        raise CliError(
            "output_input_conflict", "A local output would overwrite the template."
        )


def _load_local_settings() -> LocalConversionSettings:
    from markweave.config import RemovedConfigurationAliasError  # noqa: PLC0415
    from markweave.conversion.local_settings import (  # noqa: PLC0415
        LocalConfigurationError,
        LocalConversionSettings,
    )

    try:
        return LocalConversionSettings.load()
    except RemovedConfigurationAliasError as error:
        raise CliError("local_configuration_invalid", str(error)) from None
    except LocalConfigurationError as error:
        raise CliError(
            "local_configuration_invalid",
            "Local conversion configuration is missing or invalid: "
            f"{', '.join(error.variables)}.",
        ) from None


def _payload(
    result: LocalConversionResult,
    names: list[str],
    formats: tuple[str, ...],
    manifest_name: str,
) -> dict[str, Any]:
    from markweave.conversion.local import LocalOutput  # noqa: PLC0415

    outputs: list[dict[str, Any]] = []
    for name, value in zip(names, formats, strict=True):
        content = result.outputs[LocalOutput(value)]
        outputs.append({"format": value, "file": name, "bytes": len(content)})
    return {
        "mode": "local",
        "status": "succeeded",
        "outputs": outputs,
        "manifest_file": manifest_name,
        "engines": [engine.as_manifest() for engine in result.engines],
        "engines_pinned": result.pinned,
        "warnings": list(result.warnings),
    }


def _check_output_options(
    namespace: argparse.Namespace, formats: tuple[str, ...]
) -> None:
    """Refuse options that no requested output would apply."""
    if "pptx" not in formats:
        for dest, option in _PRESENTATION_OPTIONS:
            if dest in namespace:
                raise _usage(f"{option} requires --to pptx.")
    if formats == ("pptx",):
        for dest in DOCUMENT_OPTION_NAMES:
            if dest in namespace:
                option = "--" + dest.replace("_", "-")
                raise _usage(
                    f"{option} applies to docx, pdf, html, and odt outputs, not pptx."
                )


def _check_template_type(path: Path, formats: tuple[str, ...]) -> None:
    from markweave.conversion.local import (  # noqa: PLC0415
        POWERPOINT_TEMPLATE_FOR_DOCUMENTS,
        WORD_TEMPLATE_FOR_PPTX,
    )

    suffix = path.suffix.casefold()
    if suffix not in _TEMPLATE_SUFFIXES:
        raise CliError(
            "template_type_invalid",
            "The local template must be a Word .docx or a PowerPoint .pptx file.",
        )
    if suffix == ".docx" and "pptx" in formats:
        raise CliError("template_type_invalid", WORD_TEMPLATE_FOR_PPTX)
    if suffix == ".pptx" and formats != ("pptx",):
        raise CliError("template_type_invalid", POWERPOINT_TEMPLATE_FOR_DOCUMENTS)


def _formats(value: Any) -> tuple[str, ...]:
    if value is None:
        return ("docx",)
    if not isinstance(value, str):
        raise _usage("The --to value is invalid.")
    selected: list[str] = []
    for item in (part.strip().casefold() for part in value.split(",")):
        if item not in _FORMATS:
            raise _usage(
                "--to accepts a comma-separated list of docx, pdf, html, odt, and pptx."
            )
        if item not in selected:
            selected.append(item)
    return tuple(value for value in _FORMATS if value in selected)


def _source_identity(path: Path) -> tuple[str, Any]:
    from markweave.jobs.models import SourceKind  # noqa: PLC0415

    suffix = path.suffix.casefold()
    if suffix not in MARKDOWN_SUFFIXES | {".zip"}:
        raise CliError(
            "source_type_invalid", "The conversion source must be Markdown or ZIP."
        )
    stem = path.stem
    if (
        not stem
        or stem.startswith(".")
        or any(unicodedata.category(character).startswith("C") for character in stem)
    ):
        raise CliError("source_name_invalid", "The conversion source name is invalid.")
    return stem, SourceKind.ARCHIVE if suffix == ".zip" else SourceKind.MARKDOWN


def _read_file(
    path: Path,
    limit: int,
    kind: str,
    *,
    directory: int | None = None,
    check: Callable[[int], None] | None = None,
) -> bytes:
    descriptor = -1
    try:
        descriptor = os.open(
            path if directory is None else path.name, _READ_FLAGS, dir_fd=directory
        )
        with os.fdopen(descriptor, "rb") as stream:
            descriptor = -1
            if check is not None:
                check(stream.fileno())
            metadata = os.fstat(stream.fileno())
            if not stat.S_ISREG(metadata.st_mode):
                raise CliError(f"{kind}_unsafe", f"The local {kind} is unsafe.")
            content = stream.read(limit + 1)
    except CliError, batch.SkippedInput:
        raise
    except OSError as error:
        if (
            (isinstance(error, PermissionError) or error.errno == errno.ELOOP)
            and directory is not None
            and check is not None
        ):
            try:
                batch.check_path_descriptor(directory, path.name, check)
            except batch.SkippedInput:
                raise
            except OSError:
                pass
        if error.errno in {errno.EISDIR, errno.ELOOP, errno.ENODEV, errno.ENXIO}:
            raise CliError(f"{kind}_unsafe", f"The local {kind} is unsafe.") from None
        raise CliError(
            f"{kind}_unavailable", f"The local {kind} is unavailable."
        ) from None
    finally:
        if descriptor >= 0:
            os.close(descriptor)
    if not content:
        raise CliError(f"{kind}_empty", f"The local {kind} is empty.")
    if len(content) > limit:
        raise CliError(
            f"{kind}_too_large", f"The local {kind} exceeds the configured limit."
        )
    return content


def _open_directory(path: Path) -> int:
    try:
        return os.open(
            path, os.O_RDONLY | os.O_CLOEXEC | os.O_DIRECTORY | os.O_NOFOLLOW
        )
    except OSError:
        raise CliError(
            "output_directory_invalid",
            "The output directory must be an existing real directory.",
        ) from None


def _conversion_error(
    error: Any, cancelled: threading.Event, deadline: float | None
) -> CliError:
    if cancelled.is_set():
        return _cancelled_error()
    if deadline is not None and time.monotonic() >= deadline:
        return _timeout_error()
    code = getattr(error, "code", "conversion_failed")
    message = str(error) or "The local conversion failed."
    return CliError(str(getattr(code, "value", code)), message)


def _timeout_error() -> CliError:
    return CliError("conversion_timeout", "The local conversion timed out.")


def _cancelled_error() -> CliError:
    return CliError("conversion_cancelled", "The local conversion was cancelled.")


def _required_string(namespace: argparse.Namespace, key: str) -> str:
    value = getattr(namespace, key, None)
    if not isinstance(value, str) or not value:
        raise _usage("The command arguments are invalid.")
    return value


def _usage(message: str) -> CliError:
    return CliError("invalid_request", message, exit_code=ExitCode.USAGE)
