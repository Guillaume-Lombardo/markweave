"""Unit coverage for client-side packaging of Markdown and local images."""

from __future__ import annotations

import contextlib
import errno
import io
import json
import os
import subprocess
import sys
import unicodedata
import zipfile
from collections.abc import Callable
from pathlib import Path, PurePosixPath

import pytest

from markweave import conversion as conversion_package
from markweave.cli import batch, markdown_package
from markweave.cli.commands import conversions
from markweave.cli.commands.conversion_http import ConversionHttpResponse
from markweave.cli.errors import CliError
from markweave.cli.main import main
from markweave.cli.markdown_package import (
    ENTRYPOINT,
    INVALID_ARCHIVE,
    PACKAGING_UNAVAILABLE,
    MarkdownPackage,
    PackageError,
    build_package,
    load_image_references,
    open_markdown_directory,
    package_markdown,
)
from markweave.conversion import (
    archive,
    image_references,
    markdown_blockquote,
    validation,
)
from markweave.conversion.archive import ArchiveLimits
from markweave.conversion.errors import ConversionError
from markweave.conversion.html_block_boundaries import fancy_list_marker
from markweave.conversion.image_references import (
    ESCAPING_IMAGE_PATH,
    INVALID_IMAGE_PATH,
    INVALID_METADATA,
    image_destinations,
    missing_image_message,
)
from markweave.conversion.images import SUPPORTED_IMAGE_SUFFIXES, ImageLimits
from markweave.conversion.markdown_html import open_tag_end
from tests import markdown_image_references
from tests.blockquote_corpus import NESTED_QUOTATION
from tests.markdown_image_references import FIXTURE, render

pytestmark = pytest.mark.unit

PNG = b"\x89PNG\r\n\x1a\nclient-side-bytes"
JOB_ID = "11111111-1111-4111-8111-111111111111"
CORRELATION_ID = "22222222-2222-4222-8222-222222222222"
REFERENCES = json.loads(FIXTURE.read_text(encoding="utf-8"))


def test_checked_in_parity_fixture_is_the_service_parser_output() -> None:
    """Regenerate with ``uv run python -m tests.markdown_image_references``."""
    assert FIXTURE.read_text(encoding="utf-8") == render()


@pytest.mark.parametrize("character", ["\x85", chr(0xFEFF)])
def test_parity_fixture_rejects_an_unrecorded_whitespace_divergence(
    monkeypatch: pytest.MonkeyPatch, character: str
) -> None:
    """T216: a divergence missing from the generator fails until it is recorded."""
    monkeypatch.delitem(markdown_image_references.WHITESPACE_DIVERGENCES, character)
    with pytest.raises(RuntimeError, match="record the divergences"):
        render()


@pytest.mark.parametrize(
    ("character", "side"), [("\u3000", "client"), ("a", "service")]
)
def test_parity_fixture_rejects_a_stale_whitespace_divergence(
    monkeypatch: pytest.MonkeyPatch, character: str, side: str
) -> None:
    """T216: a recorded divergence that no longer exists fails until it is removed."""
    monkeypatch.setitem(
        markdown_image_references.WHITESPACE_DIVERGENCES, character, side
    )
    with pytest.raises(RuntimeError, match="record the divergences"):
        render()


def test_parity_fixture_follows_the_service_tag_matcher(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """T216: a matching change on a shared whitespace character fails the fixture."""

    def without_ideographic_space(text: str, start: int) -> int | None:
        return None if "\u3000" in text else open_tag_end(text, start)

    monkeypatch.setattr(
        markdown_image_references, "open_tag_end", without_ideographic_space
    )
    with pytest.raises(RuntimeError, match="no longer matches"):
        render()


def test_parity_fixture_escapes_invisible_characters_as_valid_json() -> None:
    """Control, format, and unassigned characters, even outside the BMP, round-trip."""
    text = "a\x85\ufeff\U000e0001\u0378\u00e9\n"
    escaped = markdown_image_references.escape_invisible(json.dumps(text))
    assert escaped == '"a\\u0085\\ufeff\\udb40\\udc01\\u0378\\u00e9\\n"'
    assert json.loads(escaped) == text
    raw = markdown_image_references.escape_invisible(
        json.dumps(text, ensure_ascii=False)
    )
    assert raw == '"a\\u0085\\ufeff\\udb40\\udc01\\u0378\u00e9\\n"'
    assert json.loads(raw) == text


def test_parity_fixture_records_the_service_side_of_each_whitespace_divergence() -> (
    None
):
    """T216: the service treats a divergent character as tag whitespace or not."""
    whitespace = REFERENCES["whitespace"]
    assert len(whitespace["divergences"]) == 6
    for divergence in whitespace["divergences"]:
        character = chr(int(divergence["character"].removeprefix("U+"), 16))
        is_space = divergence["tag_whitespace"]["service"]
        assert character.isspace() is is_space
        assert (divergence["character"] in whitespace["service"]) is is_space
        tag = divergence["tag"]
        assert (open_tag_end(tag["source"], 0) is not None) is is_space
        assert tag["service_end"] == open_tag_end(tag["source"], 0)


def test_parity_fixture_pins_the_service_unicode_version(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """T231: another Unicode version fails until list markers are recorded again."""
    monkeypatch.setattr(markdown_image_references, "LIST_MARKER_UNICODE", "15.1.0")
    with pytest.raises(RuntimeError, match="record the list-marker divergences"):
        render()


@pytest.mark.parametrize(
    ("character", "side"), [("\u0295", "client"), ("a", "client"), ("1", "service")]
)
def test_parity_fixture_rejects_a_stale_list_marker_divergence(
    monkeypatch: pytest.MonkeyPatch, character: str, side: str
) -> None:
    """T231: a recorded divergence the service contradicts fails the generator."""
    monkeypatch.setitem(
        markdown_image_references.LIST_MARKER_DIVERGENCES, character, side
    )
    with pytest.raises(RuntimeError, match="no longer diverges as recorded"):
        render()


def test_parity_fixture_records_the_service_side_of_each_list_marker_divergence() -> (
    None
):
    """T231: the service reads a divergent letter as a list marker or not."""
    markers = REFERENCES["list_markers"]
    assert markers["service_unicode"] == unicodedata.unidata_version
    assert len(markers["divergences"]) == 56
    for divergence in markers["divergences"]:
        character = chr(int(divergence["character"].removeprefix("U+"), 16))
        is_marker = divergence["list_marker"]["service"]
        assert fancy_list_marker(f"{character})") is is_marker
        assert divergence["list_marker"]["client"] is not is_marker
        case = divergence["case"]
        destinations = list(image_destinations(case["markdown"]))
        assert case["service_destinations"] == destinations
        assert bool(destinations) is is_marker
        assert case["client_destinations"] != destinations


def test_service_validation_uses_the_shared_reference_module() -> None:
    assert validation._MARKDOWN is image_references.MARKDOWN
    assert validation._METADATA_MARKDOWN is image_references.METADATA_MARKDOWN
    assert validation._is_remote_destination is image_references.is_remote_destination
    assert load_image_references() is image_references


@pytest.mark.parametrize(
    "case", REFERENCES["resolutions"], ids=lambda case: repr(case["destination"])
)
def test_service_resolution_matches_the_fixture(case: dict) -> None:
    destination = case["destination"]
    entrypoint = PurePosixPath(ENTRYPOINT)
    if case.get("remote"):
        assert validation._is_remote_destination(destination)
        return
    if "error" in case:
        with pytest.raises(ConversionError) as raised:
            validation._resolve_local_image(destination, entrypoint, frozenset())
        assert str(raised.value) == case["error"]
        return
    validation._resolve_local_image(
        destination, entrypoint, frozenset({PurePosixPath(case["path"])})
    )


def test_client_suffixes_match_the_service_image_formats() -> None:
    assert markdown_package.SUPPORTED_IMAGE_SUFFIXES == SUPPORTED_IMAGE_SUFFIXES


def test_reference_module_does_not_import_image_engines() -> None:
    script = (
        "import sys\n"
        "import markweave.cli.markdown_package\n"
        "assert 'markdown_it' not in sys.modules\n"
        "import markweave.conversion.image_references\n"
        "loaded = [m for m in ('PIL', 'cairosvg', 'tinycss2', 'fastapi') "
        "if m in sys.modules]\n"
        "assert not loaded, loaded\n"
    )
    result = subprocess.run(
        (sys.executable, "-I", "-c", script),
        capture_output=True,
        check=False,
        text=True,
    )
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize(
    ("markdown", "packaged"),
    [
        ("![logo][ref]\n\n[ref]:\n  assets/logo.png\n", "assets/logo.png"),
        ("![logo][ref]\n\n> [ref]: assets/logo.png\n", "assets/logo.png"),
        ("![logo](assets/&copy;.png)", "assets/©.png"),
    ],
    ids=["multiline-definition", "container-definition", "html-entity"],
)
def test_review_regressions_package_what_the_service_requires(
    tmp_path: Path, markdown: str, packaged: str
) -> None:
    (tmp_path / "assets").mkdir()
    (tmp_path / packaged).write_bytes(PNG)

    package = _package(tmp_path / "doc.md", markdown.encode())

    assert package is not None
    assert list(_members(package.content)) == [ENTRYPOINT, packaged]


def test_review_regression_list_indented_code_is_not_an_image(
    tmp_path: Path,
) -> None:
    markdown = b"- list\n\n      ![literal](missing.png)"

    assert _package(tmp_path / "doc.md", markdown) is None


def test_invalid_metadata_reuses_the_service_message(tmp_path: Path) -> None:
    with pytest.raises(PackageError) as raised:
        _package(tmp_path / "doc.md", b"---\n: [\n---\n![x](x.png)")

    assert raised.value.message == f"[yaml_front_matter at 2:1] {INVALID_METADATA}"
    assert raised.value.code == "validation"


def test_missing_packaging_extra_needs_guidance_only_for_image_syntax(
    tmp_path: Path, mocker, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delattr(conversion_package, "image_references")
    mocker.patch.dict(
        sys.modules,
        {"markdown_it": None, "markweave.conversion.image_references": None},
    )
    assert load_image_references() is None
    for markdown in (
        b"# Plain text only\n",
        b"---\ntitle: Report\n---\n# Title\n",
        b"# A backslash \\ without front matter\n",
    ):
        assert _package(tmp_path / "doc.md", markdown) is None

    # Image syntax, or front matter with a backslash escape that may decode into
    # image syntax, needs the shared parser.
    for markdown in (
        b"![x](x.png)",
        b'---\nimage: "\\x21[x](x.png)"\n---\n',
        b'---\nimage: "!\\\n  [x](x.png)"\n---\n',
    ):
        with pytest.raises(PackageError) as raised:
            _package(tmp_path / "doc.md", markdown)
        assert raised.value.code == "packaging_unavailable"
        assert raised.value.message == PACKAGING_UNAVAILABLE
    assert "markweave[packaging]" in PACKAGING_UNAVAILABLE


def test_yaml_escapes_that_decode_into_image_syntax_are_packaged(
    tmp_path: Path,
) -> None:
    """Review round 2: no literal ``![`` fast path bypasses the shared parser."""
    (tmp_path / "logo.png").write_bytes(PNG)
    markdown = b'---\nimage: "\\x21[x](logo.png)"\n---\n# Title\n'
    assert b"![" not in markdown

    package = _package(tmp_path / "doc.md", markdown)

    assert package is not None
    assert list(_members(package.content)) == [ENTRYPOINT, "logo.png"]


def test_upload_limit_is_read_once_and_only_when_images_are_needed(
    tmp_path: Path, mocker
) -> None:
    (tmp_path / "x.png").write_bytes(PNG)
    markdown = b"![x](x.png)"
    package = _package(tmp_path / "doc.md", markdown)
    assert package is not None
    limit = mocker.Mock(return_value=len(package.content))

    assert _package(tmp_path / "doc.md", b"# None", upload_limit=limit) is None
    limit.assert_not_called()
    assert _package(tmp_path / "doc.md", markdown, upload_limit=limit)
    limit.assert_called_once_with()

    # File sizes are checked before reading, then the built archive itself.
    for maximum in (len(markdown) + len(PNG) - 1, len(package.content) - 1):
        limit.return_value = maximum
        with pytest.raises(PackageError) as raised:
            _package(tmp_path / "doc.md", markdown, upload_limit=limit)
        assert (raised.value.code, raised.value.message) == (
            "conversion_request_invalid",
            "The conversion request is invalid.",
        )


def _package(
    markdown_path: Path,
    markdown: bytes,
    *,
    upload_limit: Callable[[], int] | None = None,
) -> MarkdownPackage | None:
    """Package through the anchored directory descriptor, as the CLI does."""
    directory = open_markdown_directory(markdown_path)
    try:
        return package_markdown(directory, markdown, upload_limit=upload_limit)
    finally:
        os.close(directory)


def _members(content: bytes) -> dict[str, bytes]:
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        for info in archive.infolist():
            assert info.compress_type == zipfile.ZIP_STORED
            assert info.date_time == (1980, 1, 1, 0, 0, 0)
            assert info.external_attr >> 16 == 0o100644
        return {info.filename: archive.read(info) for info in archive.infolist()}


def test_package_collects_only_referenced_images_deterministically(
    tmp_path: Path,
) -> None:
    (tmp_path / "assets" / "nested").mkdir(parents=True)
    (tmp_path / "assets" / "a.png").write_bytes(PNG)
    (tmp_path / "assets" / "nested" / "b.svg").write_bytes(b"<svg/>")
    (tmp_path / "unreferenced.png").write_bytes(b"unused")
    markdown = (
        b"# Title\n\n![a](assets/a.png)\n![again](./assets/a.png)\n"
        b"![b](assets/nested/b.svg)\n![remote](https://example.com/r.png)\n"
    )
    source = tmp_path / "report.md"

    first = _package(source, markdown)
    second = _package(source, markdown)

    assert first is not None and second is not None
    assert first.content == second.content
    assert first.image_count == 2
    members = _members(first.content)
    assert list(members) == [ENTRYPOINT, "assets/a.png", "assets/nested/b.svg"]
    assert members[ENTRYPOINT] == markdown
    assert members["assets/a.png"] == PNG


def test_packaging_keeps_source_and_attaches_only_eligible_html_images(
    tmp_path: Path,
) -> None:
    (tmp_path / "logo.png").write_bytes(PNG)
    (tmp_path / "example.png").write_bytes(PNG)
    markdown = b'<p><img src="logo.png"></p>\n\n`<img src="example.png">`\n'
    package = _package(tmp_path / "readme.md", markdown)
    assert package is not None
    assert _members(package.content) == {ENTRYPOINT: markdown, "logo.png": PNG}


@pytest.mark.parametrize(
    "markdown",
    [b"# No images\n", b"![r](https://example.com/r.png)", b"\xff\xfe not utf-8"],
)
def test_markdown_without_local_images_is_uploaded_unchanged(
    tmp_path: Path, markdown: bytes
) -> None:
    assert _package(tmp_path / "doc.md", markdown) is None


@pytest.mark.parametrize(
    ("markdown", "message"),
    [
        (b"![m](assets/missing.png)", missing_image_message("assets/missing.png")),
        (b"![t](../outside.png)", ESCAPING_IMAGE_PATH),
        (b"![t](assets/../../outside.png)", ESCAPING_IMAGE_PATH),
        (b"![a](/etc/hostname.png)", INVALID_IMAGE_PATH),
        (b"![u](notes.txt)", missing_image_message("notes.txt")),
        (b"![d](folder.png)", missing_image_message("folder.png")),
        (b"![r](./)", missing_image_message("./")),
    ],
)
def test_package_rejects_missing_escaping_and_invalid_references(
    tmp_path: Path, markdown: bytes, message: str
) -> None:
    root = tmp_path / "root"
    (root / "folder.png").mkdir(parents=True)
    (root / "notes.txt").write_text("text", encoding="utf-8")
    (tmp_path / "outside.png").write_bytes(PNG)

    with pytest.raises(PackageError) as raised:
        _package(root / "doc.md", markdown)

    assert raised.value.message == message


@pytest.mark.parametrize(
    "mount", [PurePosixPath("assets"), PurePosixPath("assets/logo.png")]
)
def test_package_locates_an_asset_on_a_separate_filesystem(
    tmp_path: Path, mount: PurePosixPath
) -> None:
    (tmp_path / "assets").mkdir()
    (tmp_path / "assets/logo.png").write_bytes(PNG)

    def check_asset(_descriptor: int, relative: PurePosixPath) -> None:
        if relative == mount:
            raise batch.SeparateFilesystem

    with (
        batch.OpenDirectory(tmp_path) as directory,
        pytest.raises(PackageError) as raised,
    ):
        package_markdown(
            directory, b"![Logo](assets/logo.png)", check_asset=check_asset
        )

    assert raised.value.code == "validation"
    assert raised.value.message == (
        "Referenced asset 'assets/logo.png' is on a separate filesystem."
    )


@pytest.mark.requires_linux
@pytest.mark.parametrize(
    "denied", [PurePosixPath("assets"), PurePosixPath("assets/logo.png")]
)
@pytest.mark.parametrize("separate_mount", [False, True])
def test_package_checks_the_mount_of_an_unreadable_asset(
    tmp_path: Path, mocker, denied: PurePosixPath, separate_mount: bool
) -> None:
    (tmp_path / "assets").mkdir()
    (tmp_path / "assets/logo.png").write_bytes(PNG)
    real_open = os.open

    def opener(path: str, flags: int, *, dir_fd: int | None = None) -> int:
        if dir_fd is not None and path == denied.name and not flags & os.O_PATH:
            raise PermissionError(errno.EACCES, os.strerror(errno.EACCES))
        return real_open(path, flags, dir_fd=dir_fd)

    def check_asset(_descriptor: int, relative: PurePosixPath) -> None:
        if relative == denied and separate_mount:
            raise batch.SeparateFilesystem

    mocker.patch.object(markdown_package.os, "open", side_effect=opener)
    with (
        batch.OpenDirectory(tmp_path) as directory,
        pytest.raises(PackageError) as raised,
    ):
        package_markdown(
            directory, b"![Logo](assets/logo.png)", check_asset=check_asset
        )

    assert raised.value.code == "validation"
    assert raised.value.message == (
        "Referenced asset 'assets/logo.png' is on a separate filesystem."
        if separate_mount
        else missing_image_message("assets/logo.png")
    )


def test_package_rejects_symlinks_escaping_the_markdown_directory(
    tmp_path: Path,
) -> None:
    root = tmp_path / "root"
    root.mkdir()
    (tmp_path / "secret.png").write_bytes(PNG)
    (tmp_path / "shared").mkdir()
    (root / "link.png").symlink_to(tmp_path / "secret.png")
    (root / "shared").symlink_to(tmp_path / "shared", target_is_directory=True)
    (tmp_path / "shared" / "x.png").write_bytes(PNG)

    for markdown in (b"![l](link.png)", b"![s](shared/x.png)"):
        with pytest.raises(PackageError) as raised:
            _package(root / "doc.md", markdown)
        assert raised.value.message == ESCAPING_IMAGE_PATH


def test_package_refuses_every_symlink_even_inside_the_markdown_directory(
    tmp_path: Path,
) -> None:
    (tmp_path / "real").mkdir()
    (tmp_path / "real" / "x.png").write_bytes(PNG)
    (tmp_path / "alias").symlink_to(tmp_path / "real", target_is_directory=True)
    (tmp_path / "real" / "link.png").symlink_to(tmp_path / "real" / "x.png")

    for markdown in (b"![x](alias/x.png)", b"![x](real/link.png)"):
        with pytest.raises(PackageError) as raised:
            _package(tmp_path / "doc.md", markdown)
        assert raised.value.message == ESCAPING_IMAGE_PATH


def test_ancestor_swapped_for_a_symlink_after_resolution_is_refused(
    tmp_path: Path, mocker
) -> None:
    """Security regression: no realpath check followed by a pathname open."""
    root = tmp_path / "root"
    (root / "assets").mkdir(parents=True)
    (root / "assets" / "logo.png").write_bytes(PNG)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "logo.png").write_bytes(b"\x89PNG outside secret")
    resolve = markdown_package._referenced_paths

    def swap_after_resolution(*arguments: object) -> dict[PurePosixPath, PurePosixPath]:
        paths = resolve(*arguments)  # ty: ignore[invalid-argument-type]
        (root / "assets").rename(root / "moved")
        (root / "assets").symlink_to(outside, target_is_directory=True)
        return paths

    mocker.patch.object(
        markdown_package, "_referenced_paths", side_effect=swap_after_resolution
    )

    with pytest.raises(PackageError) as raised:
        _package(root / "doc.md", b"![l](assets/logo.png)")

    assert raised.value.message == ESCAPING_IMAGE_PATH


def test_image_reads_bound_size_and_detect_concurrent_growth(
    tmp_path: Path, mocker
) -> None:
    (tmp_path / "x.png").write_bytes(PNG)
    fstat = os.fstat

    def smaller(descriptor: int) -> os.stat_result:
        values = list(fstat(descriptor))
        values[6] = len(PNG) - 1
        return os.stat_result(values)

    mocker.patch.object(markdown_package.os, "fstat", side_effect=smaller)
    with pytest.raises(PackageError) as raised:
        _package(tmp_path / "doc.md", b"![x](x.png)")
    assert raised.value.message == missing_image_message("x.png")


def test_missing_markdown_directory_cannot_be_anchored(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        open_markdown_directory(tmp_path / "absent" / "doc.md")


def _swap_for_outward_symlink(directory: Path, outside: Path) -> None:
    directory.rename(directory.with_name(f"{directory.name}-moved"))
    directory.symlink_to(outside, target_is_directory=True)


@pytest.mark.parametrize("swapped", ["markdown-directory", "ancestor"])
def test_directory_swapped_during_the_upload_limit_lookup_stays_anchored(
    tmp_path: Path, swapped: str
) -> None:
    """Security regression: the base directory is never reopened by pathname.

    The Markdown directory, or an ancestor above it, is replaced by a symbolic
    link to an outside tree while the service upload limit is being read.
    Reads stay on the originally anchored tree, so outside bytes never enter
    the package.
    """
    ancestor = tmp_path / "workspace"
    selected = ancestor / "selected"
    selected.mkdir(parents=True)
    (selected / "secret.png").write_bytes(PNG)
    outside = tmp_path / "outside"
    (outside / "selected").mkdir(parents=True)
    (outside / "secret.png").write_bytes(b"\x89PNG outside secret")
    (outside / "selected" / "secret.png").write_bytes(b"\x89PNG outside secret")
    target = selected if swapped == "markdown-directory" else ancestor

    def swap_then_limit() -> int:
        _swap_for_outward_symlink(target, outside)
        return 1_000_000

    package = _package(
        selected / "report.md", b"![s](secret.png)", upload_limit=swap_then_limit
    )

    assert (selected / "secret.png").read_bytes() == b"\x89PNG outside secret"
    assert package is not None
    assert _members(package.content)["secret.png"] == PNG


@pytest.mark.parametrize("swapped", ["markdown-directory", "ancestor"])
def test_convert_reads_source_and_images_through_one_anchored_directory(
    tmp_path: Path, mocker, capsys: pytest.CaptureFixture[str], swapped: str
) -> None:
    """End to end through ``convert``: a swap during the options lookup changes
    neither the uploaded Markdown nor its images."""
    ancestor = tmp_path / "workspace"
    selected = ancestor / "selected"
    selected.mkdir(parents=True)
    (selected / "report.md").write_bytes(b"![s](secret.png)")
    (selected / "secret.png").write_bytes(PNG)
    outside = tmp_path / "outside"
    (outside / "selected").mkdir(parents=True)
    for directory in (outside, outside / "selected"):
        (directory / "report.md").write_bytes(b"![o](other.png)")
        (directory / "secret.png").write_bytes(b"\x89PNG outside secret")
    target = selected if swapped == "markdown-directory" else ancestor
    client = mocker.Mock()
    client.submit.return_value = _accepted()

    def swap_then_options() -> ConversionHttpResponse:
        _swap_for_outward_symlink(target, outside)
        return _options()

    client.options.side_effect = swap_then_options
    mocker.patch.object(conversions, "_client", return_value=client)

    assert main(("--json", "convert", str(selected / "report.md"))) == 0

    assert json.loads(capsys.readouterr().out)["packaged_images"] == 1
    assert _members(client.submit.call_args.args[0]) == {
        ENTRYPOINT: b"![s](secret.png)",
        "secret.png": PNG,
    }


def test_convert_reports_an_unopenable_markdown_directory(
    tmp_path: Path, mocker, capsys: pytest.CaptureFixture[str]
) -> None:
    client_factory = mocker.patch.object(conversions, "_client")

    assert main(("--json", "convert", str(tmp_path / "absent" / "doc.md"))) == 1

    error = json.loads(capsys.readouterr().err)["error"]
    assert error == {
        "code": "source_unavailable",
        "message": "The conversion source is unavailable.",
    }
    client_factory.assert_not_called()


def test_package_rejects_case_colliding_archive_paths(tmp_path: Path) -> None:
    (tmp_path / "A.png").write_bytes(PNG)
    (tmp_path / "a.png").write_bytes(PNG)

    with pytest.raises(PackageError) as raised:
        _package(tmp_path / "doc.md", b"![a](A.png) ![b](a.png)")

    assert raised.value.message == INVALID_ARCHIVE


def test_image_read_maps_loops_and_other_errors(tmp_path: Path, mocker) -> None:
    (tmp_path / "x.png").write_bytes(PNG)
    real_open = os.open
    failure: list[int] = []

    def opener(path: object, flags: int, *args: object, **kwargs: object) -> int:
        if kwargs.get("dir_fd") is not None:
            raise OSError(failure[0], os.strerror(failure[0]))
        return real_open(path, flags, *args, **kwargs)  # ty: ignore[invalid-argument-type]

    mocker.patch.object(markdown_package.os, "open", side_effect=opener)
    for code, message in (
        (errno.ELOOP, ESCAPING_IMAGE_PATH),
        (errno.EACCES, missing_image_message("x.png")),
    ):
        failure[:] = [code]
        with pytest.raises(PackageError) as raised:
            _package(tmp_path / "doc.md", b"![x](x.png)")
        assert raised.value.message == message


def test_build_package_places_markdown_at_the_approved_entrypoint() -> None:
    content = build_package(
        b"# T", {PurePosixPath("z.png"): b"z", PurePosixPath("a.png"): b"a"}
    )

    assert list(_members(content)) == [ENTRYPOINT, "a.png", "z.png"]


def _options() -> ConversionHttpResponse:
    return ConversionHttpResponse(
        200,
        {
            "conversion_upload_max_bytes": 1_000_000,
            "resolved_template": None,
            "template_version_id": None,
            "selection_source": "pandoc_default",
        },
    )


def _accepted() -> ConversionHttpResponse:
    job = {
        "id": JOB_ID,
        "owner_id": JOB_ID,
        "template_mode": "pandoc-default",
        "template_id": None,
        "template_version_id": None,
        "output": "docx",
        "component_versions": [["markweave", "0.7.3"]],
        "correlation_id": CORRELATION_ID,
        "state": "queued",
        "step": "queued",
        "progress": 0,
        "created_at": "2026-10-10T00:00:00Z",
        "updated_at": "2026-10-10T00:00:00Z",
        "attempt": 0,
        "cancel_requested": False,
        "error_code": None,
        "error_message": None,
        "expires_at": None,
    }
    return ConversionHttpResponse(
        202, job, headers={"retry-after": "1", "x-correlation-id": CORRELATION_ID}
    )


@pytest.mark.parametrize(("images", "noun"), [(1, "image"), (2, "images")])
def test_convert_uploads_a_package_for_markdown_with_local_images(
    tmp_path: Path, mocker, capsys: pytest.CaptureFixture[str], images: int, noun: str
) -> None:
    for index in range(images):
        (tmp_path / f"i{index}.png").write_bytes(PNG)
    source = tmp_path / "private-name.md"
    source.write_text(
        "".join(f"![i](i{index}.png)\n" for index in range(images)), encoding="utf-8"
    )
    client = mocker.Mock()
    client.submit.return_value = _accepted()
    client.options.return_value = _options()
    mocker.patch.object(conversions, "_client", return_value=client)

    assert main(("convert", str(source))) == 0
    human = capsys.readouterr()
    assert f"with {images} packaged local {noun};" in human.out
    assert main(("--json", "convert", str(source))) == 0

    result = json.loads(capsys.readouterr().out)
    assert result["packaged_images"] == images
    submitted = client.submit.call_args
    assert submitted.kwargs["source_kind"] == "zip"
    assert next(iter(_members(submitted.args[0]))) == ENTRYPOINT
    assert source.name not in json.dumps(result)


def test_convert_reports_stable_validation_errors_before_upload(
    tmp_path: Path, mocker, capsys: pytest.CaptureFixture[str]
) -> None:
    source = tmp_path / "doc.md"
    source.write_text("![x](../escape.png)", encoding="utf-8")
    client_factory = mocker.patch.object(conversions, "_client")

    assert main(("--json", "convert", str(source))) == 1

    error = json.loads(capsys.readouterr().err)["error"]
    assert error == {"code": "validation", "message": ESCAPING_IMAGE_PATH}
    client_factory.assert_not_called()


def test_remote_convert_uses_the_configured_packaging_limit(
    tmp_path: Path, mocker, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    source = tmp_path / "doc.md"
    source.write_text(NESTED_QUOTATION + "\n![Logo](logo.png)\n", encoding="utf-8")
    (tmp_path / "logo.png").write_bytes(PNG)
    client = mocker.Mock()
    client.submit.return_value = _accepted()
    client.options.return_value = _options()
    client_factory = mocker.patch.object(conversions, "_client", return_value=client)
    visits = "MARKWEAVE_CONVERSION_BLOCKQUOTE_MAX_LINE_VISITS"
    monkeypatch.setenv(visits, "1")

    assert main(("--json", "convert", str(source))) == 1
    error = json.loads(capsys.readouterr().err)["error"]
    assert error["code"] == "markdown_blockquote_complexity"
    assert error["message"].startswith("[markdown_blockquote_complexity at ")
    client_factory.assert_not_called()

    monkeypatch.setenv(visits, "512.0")
    assert main(("--json", "convert", str(source))) == 0
    assert json.loads(capsys.readouterr().out)["packaged_images"] == 1
    assert client.submit.call_args.kwargs["source_kind"] == "zip"


def test_convert_can_upload_markdown_unchanged_without_packaging(
    tmp_path: Path, mocker, capsys: pytest.CaptureFixture[str]
) -> None:
    source = tmp_path / "doc.md"
    source.write_text("![x](absent.png)", encoding="utf-8")
    client = mocker.Mock()
    client.submit.return_value = _accepted()
    mocker.patch.object(conversions, "_client", return_value=client)

    assert main(("--json", "convert", str(source), "--no-package")) == 0

    assert "packaged_images" not in json.loads(capsys.readouterr().out)
    assert client.submit.call_args.args[0] == b"![x](absent.png)"
    assert client.submit.call_args.kwargs["source_kind"] == "md"


def test_a_file_used_as_a_directory_is_a_missing_image(tmp_path: Path, mocker) -> None:
    (tmp_path / "file.png").write_bytes(PNG)
    for markdown in (b"![x](file.png/x.png)",):
        with pytest.raises(PackageError) as raised:
            _package(tmp_path / "doc.md", markdown)
        assert raised.value.message == missing_image_message("file.png/x.png")
    directory = os.open(tmp_path, os.O_RDONLY)
    try:
        assert markdown_package._is_symlink("absent", directory) is False
    finally:
        os.close(directory)
    mocker.patch.object(
        markdown_package.os, "stat", side_effect=OSError(errno.EIO, "io")
    )
    with pytest.raises(PackageError) as raised:
        _package(tmp_path / "doc.md", b"![x](file.png/x.png)")
    assert raised.value.message == missing_image_message("file.png/x.png")


@pytest.mark.parametrize("filename", ["readme.markdown", "readme.mkd"])
def test_utf16_markdown_packages_the_base_image_path(
    tmp_path: Path, filename: str
) -> None:
    (tmp_path / "logo.png").write_bytes(PNG)
    markdown = "![Logo](logo.png?raw=1#detail)".encode("utf-16")
    package = _package(tmp_path / filename, markdown)
    assert package is not None
    assert _members(package.content) == {ENTRYPOINT: markdown, "logo.png": PNG}


def _scoped_package(
    root: Path,
    source: str,
    markdown: bytes,
    *,
    check_asset: Callable[[int, PurePosixPath], None] | None = None,
    observe_assets: Callable[[list[PurePosixPath]], None] | None = None,
) -> MarkdownPackage | None:
    """Package one batch document as the local and HTTP batch modes do."""
    with batch.OpenDirectory(root) as root_fd:
        scope_mounts = batch.InputMounts(root_fd)
        with batch.OpenDirectory(
            Path(source).parent, root=root_fd, mounts=scope_mounts
        ) as directory:
            return package_markdown(
                directory,
                markdown,
                check_asset=check_asset,
                observe_assets=observe_assets,
                scope=markdown_package.batch_asset_scope(
                    Path(source), root_fd, scope_mounts
                ),
            )


def _shared_tree(root: Path) -> None:
    (root / "docs" / "a").mkdir(parents=True)
    (root / "docs" / "shared").mkdir()
    (root / "docs" / "shared" / "logo.png").write_bytes(PNG)
    (root / "docs" / "a" / "local.png").write_bytes(b"\x89PNG local")


def test_batch_scope_packages_a_shared_asset_inside_the_batch_root(
    tmp_path: Path,
) -> None:
    _shared_tree(tmp_path)
    markdown = b"![Logo](../shared/logo.png)\n\n![Local](./local.png)"
    checked: list[PurePosixPath] = []
    observed: list[list[PurePosixPath]] = []

    package = _scoped_package(
        tmp_path,
        "docs/a/report.md",
        markdown,
        check_asset=lambda _descriptor, path: checked.append(path),
        observe_assets=observed.append,
    )

    assert package is not None
    assert package.image_count == 2
    assert _members(package.content) == {
        "markweave-directory-1/document.md": markdown,
        "markweave-directory-1/local.png": b"\x89PNG local",
        "shared/logo.png": PNG,
    }
    assert observed == [
        [PurePosixPath("docs/shared/logo.png"), PurePosixPath("docs/a/local.png")]
    ]
    assert checked == [
        PurePosixPath("docs/shared"),
        PurePosixPath("docs/shared/logo.png"),
        PurePosixPath("docs/a"),
        PurePosixPath("docs/a/local.png"),
    ]
    approved = archive.prepare_archive(
        package.content,
        ArchiveLimits(200_000, 20, 100_000, 150_000, 100.0, 50_000, 5),
        ImageLimits(100_000, 1_000, 1_000, 1_000_000, 10_000, 64),
        image_normalizer=lambda path, content, _limits: content,
    )
    assert approved.entrypoint == PurePosixPath("markweave-directory-1/document.md")
    assert {resource.path for resource in approved.resources} == {
        PurePosixPath("markweave-directory-1/local.png"),
        PurePosixPath("shared/logo.png"),
    }


def test_batch_scope_keeps_the_root_layout_without_shared_assets(
    tmp_path: Path,
) -> None:
    _shared_tree(tmp_path)
    observed: list[list[PurePosixPath]] = []

    package = _scoped_package(
        tmp_path,
        "docs/a/report.md",
        b"![Local](local.png)",
        observe_assets=observed.append,
    )

    assert package is not None
    assert set(_members(package.content)) == {ENTRYPOINT, "local.png"}
    assert observed == [[PurePosixPath("docs/a/local.png")]]


def test_batch_scope_places_a_bibliography_beside_the_nested_markdown(
    tmp_path: Path,
) -> None:
    _shared_tree(tmp_path)
    (tmp_path / "docs" / "a" / "refs.bib").write_text("@book{x}", encoding="utf-8")
    markdown = b"---\nbibliography: refs.bib\n---\n\n![Logo](../shared/logo.png)"
    observed: list[list[PurePosixPath]] = []

    package = _scoped_package(
        tmp_path, "docs/a/report.md", markdown, observe_assets=observed.append
    )

    assert package is not None
    assert set(_members(package.content)) == {
        "markweave-directory-1/document.md",
        "markweave-directory-1/refs.bib",
        "shared/logo.png",
    }
    assert observed == [
        [PurePosixPath("docs/shared/logo.png"), PurePosixPath("docs/a/refs.bib")]
    ]


@pytest.mark.parametrize("reuse_budget", [False, True])
def test_package_shares_budget_between_image_and_bibliography_parses(
    tmp_path: Path, mocker, monkeypatch: pytest.MonkeyPatch, reuse_budget: bool
) -> None:
    monkeypatch.setenv(
        "markweave_conversion_blockquote_max_line_visits",
        "1" if reuse_budget else "512",
    )
    monkeypatch.setenv(
        "MARKWEAVE_CONVERSION_BLOCKQUOTE_TIMEOUT_SECONDS", "1" if reuse_budget else "5"
    )
    (tmp_path / "refs.bib").write_text("@book{x}", encoding="utf-8")
    markdown = b"---\nbibliography: refs.bib\n---\n\n> A quotation.\n"
    parse = image_references.MARKDOWN.parse
    allocate_counters = mocker.spy(markdown_blockquote._LineEnds, "__init__")
    budgets = []

    def observe_budget(*args, **kwargs):
        budget = markdown_blockquote._blockquote_time_budget.get()
        assert budget is not None
        assert budget.remaining == pytest.approx(5)
        assert markdown_blockquote.blockquote_max_line_visits.get() == 512
        budgets.append(budget)
        return parse(*args, **kwargs)

    mocker.patch.object(image_references.MARKDOWN, "parse", side_effect=observe_budget)
    context = (
        markdown_blockquote.blockquote_limits(512, 5)
        if reuse_budget
        else contextlib.nullcontext()
    )
    with context, batch.OpenDirectory(tmp_path) as directory:
        outer_budget = markdown_blockquote._blockquote_time_budget.get()
        package = package_markdown(directory, markdown, observe_assets=mocker.Mock())

    assert package is not None
    assert set(_members(package.content)) == {ENTRYPOINT, "refs.bib"}
    assert len(budgets) == 2
    assert budgets[0] is budgets[1]
    if reuse_budget:
        assert budgets[0] is outer_budget
    assert markdown_blockquote._blockquote_time_budget.get() is None
    first, second = (call.args[0] for call in allocate_counters.call_args_list)
    assert first.visits is not second.visits
    assert first.visits == second.visits
    assert sum(first.visits) > 0
    assert first.remaining == second.remaining
    assert first.remaining < 2 * markdown_blockquote._MIN_SCAN_BUDGET


def test_packaging_preserves_blockquote_error_code_from_bibliography_discovery(
    tmp_path: Path, mocker, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MARKWEAVE_CONVERSION_BLOCKQUOTE_MAX_LINE_VISITS", "1")
    markdown = ("---\nbibliography: refs.bib\n---\n\n" + NESTED_QUOTATION).encode()
    observed = mocker.Mock()
    with (
        batch.OpenDirectory(tmp_path) as directory,
        pytest.raises(PackageError) as raised,
    ):
        package_markdown(
            directory, markdown, discover=lambda _: (), observe_assets=observed
        )

    assert raised.value.code == "markdown_blockquote_complexity"
    observed.assert_not_called()


def test_convert_rejects_invalid_blockquote_configuration_before_upload(
    tmp_path: Path, mocker, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    source = tmp_path / "doc.md"
    source.write_text("> A quotation.\n", encoding="utf-8")
    setting = "MARKWEAVE_CONVERSION_BLOCKQUOTE_MAX_LINE_VISITS"
    monkeypatch.setenv(setting, "65537")
    client_factory = mocker.patch.object(conversions, "_client")

    assert main(("--json", "convert", str(source))) == 1

    error = json.loads(capsys.readouterr().err)["error"]
    assert error["code"] == "configuration_invalid"
    assert setting in error["message"]
    assert "65537" not in error["message"]
    client_factory.assert_not_called()


@pytest.mark.parametrize(
    ("source", "reference"),
    [
        ("docs/a/report.md", "../../../outside.png"),
        ("docs/a/report.md", "../../../root/docs/shared/logo.png"),
        ("report.md", "../outside.png"),
        ("docs/a/report.md", "../shared/../../../outside.png"),
    ],
)
def test_batch_scope_rejects_an_asset_outside_the_batch_root(
    tmp_path: Path, source: str, reference: str
) -> None:
    root = tmp_path / "root"
    _shared_tree(root)
    (tmp_path / "outside.png").write_bytes(PNG)

    with pytest.raises(PackageError) as raised:
        _scoped_package(root, source, f"![x]({reference})".encode())

    assert raised.value.code == "validation"
    assert raised.value.message == (
        f"Referenced asset {reference!r} is outside the batch root. Move it inside "
        "the batch root or select a batch root that contains it."
    )


def test_single_document_packaging_keeps_its_directory_boundary(
    tmp_path: Path,
) -> None:
    _shared_tree(tmp_path)

    with pytest.raises(PackageError) as raised:
        _package(tmp_path / "docs" / "a" / "report.md", b"![x](../shared/logo.png)")

    assert raised.value.message == ESCAPING_IMAGE_PATH


@pytest.mark.parametrize("link", ["file", "directory"])
def test_batch_scope_does_not_follow_symlinks_to_shared_assets(
    tmp_path: Path, link: str
) -> None:
    root = tmp_path / "root"
    _shared_tree(root)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "logo.png").write_bytes(b"\x89PNG outside secret")
    if link == "file":
        (root / "docs" / "shared" / "logo.png").unlink()
        (root / "docs" / "shared" / "logo.png").symlink_to(outside / "logo.png")
    else:
        (root / "docs" / "shared").rename(root / "docs" / "moved")
        (root / "docs" / "shared").symlink_to(outside, target_is_directory=True)

    with pytest.raises(PackageError) as raised:
        _scoped_package(root, "docs/a/report.md", b"![x](../shared/logo.png)")

    assert raised.value.message == (
        "Referenced asset '../shared/logo.png' reaches a symbolic link, which batch "
        "conversion does not follow."
    )


def test_batch_scope_names_missing_and_separately_mounted_shared_assets(
    tmp_path: Path,
) -> None:
    _shared_tree(tmp_path)

    with pytest.raises(PackageError) as raised:
        _scoped_package(tmp_path, "docs/a/report.md", b"![x](../shared/missing.png)")
    assert raised.value.message == missing_image_message("../shared/missing.png")

    def separate(_descriptor: int, path: PurePosixPath) -> None:
        if path == PurePosixPath("docs/shared"):
            raise batch.SeparateFilesystem

    with pytest.raises(PackageError) as raised:
        _scoped_package(
            tmp_path,
            "docs/a/report.md",
            b"![x](../shared/logo.png)",
            check_asset=separate,
        )
    assert raised.value.message == (
        "Referenced asset '../shared/logo.png' is on a separate filesystem."
    )


@pytest.mark.parametrize(
    ("error", "message"),
    [
        (
            batch.SeparateFilesystem(),
            "Referenced asset directory '..' is on a separate filesystem.",
        ),
        (
            OSError(errno.ENOENT, "gone"),
            "Referenced asset directory '..' is unavailable.",
        ),
    ],
)
def test_batch_scope_reports_an_unopenable_shared_directory(
    tmp_path: Path, error: OSError, message: str
) -> None:
    _shared_tree(tmp_path)

    def refuse(_directory: PurePosixPath) -> contextlib.AbstractContextManager[int]:
        raise error

    with (
        batch.OpenDirectory(tmp_path / "docs" / "a") as directory,
        pytest.raises(PackageError) as raised,
    ):
        package_markdown(
            directory,
            b"![x](../shared/logo.png)",
            scope=markdown_package.AssetScope(PurePosixPath("docs/a"), refuse),
        )

    assert raised.value.message == message


@pytest.mark.parametrize("reference", ["../%2e%2e/logo.png", "/etc/logo.png"])
def test_batch_scope_rejects_invalid_references_before_reading(
    tmp_path: Path, reference: str
) -> None:
    _shared_tree(tmp_path)

    with pytest.raises(PackageError) as raised:
        _scoped_package(tmp_path, "docs/a/report.md", f"![x]({reference})".encode())

    assert raised.value.message == (
        f"{INVALID_IMAGE_PATH.removesuffix('.')}: {reference!r}."
    )


@pytest.mark.parametrize(
    "directory", ["2026-12-07T10:30", "._draft", "__MACOSX", os.fsdecode(b"\xff")]
)
def test_batch_scope_never_puts_local_directory_names_in_the_package(
    tmp_path: Path, directory: str
) -> None:
    (tmp_path / directory).mkdir()
    (tmp_path / directory / "local.png").write_bytes(b"\x89PNG local")
    (tmp_path / "shared").mkdir()
    (tmp_path / "shared" / "logo.png").write_bytes(PNG)
    observed: list[list[PurePosixPath]] = []

    package = _scoped_package(
        tmp_path,
        f"{directory}/report.md",
        b"![Logo](../shared/logo.png)\n\n![Local](local.png)",
        observe_assets=observed.append,
    )

    assert package is not None
    assert observed == [
        [PurePosixPath("shared/logo.png"), PurePosixPath(directory, "local.png")]
    ]
    approved = archive.prepare_archive(
        package.content,
        ArchiveLimits(200_000, 20, 100_000, 150_000, 100.0, 50_000, 5),
        ImageLimits(100_000, 1_000, 1_000, 1_000_000, 10_000, 64),
        image_normalizer=lambda path, content, _limits: content,
    )
    assert approved.entrypoint == PurePosixPath("markweave-directory-1/document.md")
    assert {resource.path: resource.content for resource in approved.resources} == {
        PurePosixPath("markweave-directory-1/local.png"): b"\x89PNG local",
        PurePosixPath("shared/logo.png"): PNG,
    }


def test_batch_scope_reads_a_real_directory_and_its_placeholder_alike(
    tmp_path: Path,
) -> None:
    _shared_tree(tmp_path)

    package = _scoped_package(
        tmp_path,
        "docs/a/report.md",
        b"![x](local.png)\n\n![y](../a/local.png)\n\n![z](../shared/logo.png)",
    )

    assert package is not None
    members = _members(package.content)
    assert members["markweave-directory-1/local.png"] == b"\x89PNG local"
    assert members["a/local.png"] == b"\x89PNG local"


@pytest.mark.parametrize(
    "reference",
    [
        "../markweave-directory-1/local.png",
        "../Markweave-Directory-1/document.md/local.png",
    ],
)
def test_batch_scope_avoids_placeholder_names_that_references_use(
    tmp_path: Path, reference: str
) -> None:
    _shared_tree(tmp_path)
    used = tmp_path / "docs" / PurePosixPath(reference).parent.relative_to("..")
    used.mkdir(parents=True)
    (used / "local.png").write_bytes(PNG)

    package = _scoped_package(
        tmp_path, "docs/a/report.md", f"![x](local.png)\n\n![y]({reference})".encode()
    )

    assert package is not None
    approved = archive.prepare_archive(
        package.content,
        ArchiveLimits(200_000, 20, 100_000, 150_000, 100.0, 50_000, 5),
        ImageLimits(100_000, 1_000, 1_000, 1_000_000, 10_000, 64),
        image_normalizer=lambda path, content, _limits: content,
    )
    assert approved.entrypoint == PurePosixPath("markweave-directory-1-1/document.md")
    assert {resource.path: resource.content for resource in approved.resources} == {
        PurePosixPath("markweave-directory-1-1/local.png"): b"\x89PNG local",
        PurePosixPath(reference.removeprefix("../")): PNG,
    }


def test_batch_scope_detects_an_output_alias_on_the_shared_path(
    tmp_path: Path,
) -> None:
    _shared_tree(tmp_path)
    with (
        batch.OpenDirectory(tmp_path) as root_fd,
        batch.OpenDirectory(tmp_path / "docs" / "shared") as output_fd,
    ):
        mounts = batch.InputMounts(root_fd, output=output_fd)
        with (
            batch.OpenDirectory(
                Path("docs/a"), root=root_fd, mounts=mounts
            ) as directory,
            pytest.raises(CliError) as raised,
        ):
            package_markdown(
                directory,
                b"![x](../shared/logo.png)",
                check_asset=lambda descriptor, path: mounts.check(
                    descriptor, Path(path)
                ),
                scope=markdown_package.batch_asset_scope(
                    Path("docs/a/report.md"), root_fd, mounts
                ),
            )

    assert raised.value.code == "output_input_conflict"
