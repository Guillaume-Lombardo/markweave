"""Unit tests for bounded document archive preparation."""

from __future__ import annotations

import io
import stat
import zipfile
from collections.abc import Iterable

import pytest
from PIL import Image

from markweave.conversion.archive import (
    ApprovedResource,
    ArchiveLimits,
    prepare_archive,
    scan_archive_members,
)
from markweave.conversion.errors import ConversionError, ConversionErrorCode
from markweave.conversion.images import ImageLimits
from markweave.conversion.service import DocxConversionService
from markweave.jobs.policy import ArchiveResourceBudget

LIMITS = ArchiveLimits(200_000, 20, 100_000, 150_000, 100.0, 50_000, 5)
IMAGE_LIMITS = ImageLimits(100_000, 1_000, 1_000, 1_000_000, 10_000, 64)


def archive_bytes(
    entries: Iterable[tuple[str | zipfile.ZipInfo, bytes]],
    *,
    compression: int = zipfile.ZIP_STORED,
) -> bytes:
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", compression=compression) as archive:
        for name, content in entries:
            archive.writestr(name, content)
    return output.getvalue()


def normalize_stub(path, content, _limits):
    return b"PNG:" + path.as_posix().encode() + b":" + content


def png_bytes() -> bytes:
    output = io.BytesIO()
    Image.new("RGB", (8, 6), "blue").save(output, format="PNG")
    return output.getvalue()


@pytest.mark.unit
def test_prepares_root_document_and_normalizes_supported_images() -> None:
    data = archive_bytes(
        [
            ("README.md", b"# Not selected"),
            ("index.md", b"# Also not selected"),
            ("assets/picture.jpg", b"jpeg"),
            ("document.md", b"# Selected \xe2\x9c\x93\n\n![Photo](assets/picture.jpg)"),
        ]
    )
    document = prepare_archive(
        data, LIMITS, IMAGE_LIMITS, image_normalizer=normalize_stub
    )
    assert document.markdown == "# Selected ✓\n\n![Photo](assets/picture.jpg)"
    assert document.entrypoint.as_posix() == "document.md"
    assert document.resources == (
        ApprovedResource(
            document.resources[0].path,
            b"PNG:assets/picture.jpg:jpeg",
        ),
    )
    assert document.resources[0].path.as_posix() == "assets/picture.jpg"


@pytest.mark.unit
def test_service_prepares_validates_and_delegates_real_png_archive(mocker) -> None:
    converter = mocker.Mock()
    converter.convert.return_value = b"docx"
    source = archive_bytes(
        [
            ("document.md", b"![safe](assets/image.png)"),
            ("assets/image.png", png_bytes()),
        ]
    )
    result = DocxConversionService(converter).convert_archive(
        source,
        b"reference",
        LIMITS,
        IMAGE_LIMITS,
    )
    assert result == b"docx"
    approved = converter.convert.call_args.args[0]
    assert approved.resources[0].content.startswith(b"\x89PNG\r\n\x1a\n")


@pytest.mark.unit
def test_service_applies_shared_archive_budget_before_extraction(mocker) -> None:
    converter = mocker.Mock()
    source = archive_bytes([("document.md", b"# Safe"), ("image.png", png_bytes())])
    service = DocxConversionService(
        converter,
        ArchiveResourceBudget(
            upload_bytes=len(source),
            decompressed_bytes=100_000,
            file_count=1,
            image_count=5,
        ),
    )

    with pytest.raises(ConversionError, match="configured limits"):
        service.convert_archive(source, b"reference", LIMITS, IMAGE_LIMITS)

    converter.convert.assert_not_called()


@pytest.mark.unit
@pytest.mark.parametrize("filename", ["README.md", "index.md"])
def test_selects_the_sole_root_fallback_entrypoint(filename: str) -> None:
    data = archive_bytes(
        [(f"./{filename}", b"# Selected"), ("other/readme.md", b"# Unselected")]
    )
    document = prepare_archive(
        data, LIMITS, IMAGE_LIMITS, image_normalizer=normalize_stub
    )
    assert document.entrypoint.as_posix() == filename


@pytest.mark.unit
@pytest.mark.parametrize(
    "filename",
    ["slides.md", "docs/report.md", "docs/report.mkd", "docs/report.markdown"],
)
def test_selects_the_sole_markdown_file_when_root_candidates_are_absent(
    filename: str,
) -> None:
    data = archive_bytes(
        [
            (filename, b"# Selected"),
            ("__MACOSX/README.md", b"Desktop metadata"),
            ("._report.md", b"AppleDouble metadata"),
        ]
    )

    document = prepare_archive(data, LIMITS, IMAGE_LIMITS)

    assert document.entrypoint.as_posix() == filename
    assert document.markdown == "# Selected"
    assert document.warnings == ()


@pytest.mark.unit
def test_root_marker_does_not_collide_with_a_directory_name() -> None:
    data = archive_bytes(
        [
            ("./", b""),
            ("xx.xx/", b""),
            ("./README.md", b"![Chart](xx.xx/chart.png)"),
            ("xx.xx/chart.png", png_bytes()),
        ]
    )

    document = prepare_archive(data, LIMITS, IMAGE_LIMITS)

    assert document.entrypoint.as_posix() == "README.md"
    (chart,) = document.resources
    assert chart.path.as_posix() == "xx.xx/chart.png"
    assert chart.content.startswith(b"\x89PNG\r\n\x1a\n")


@pytest.mark.unit
@pytest.mark.parametrize(
    "entries",
    [
        [("image.png", b"image")],
        [("__MACOSX/README.md", b"ignored")],
        [("one.md", b"one"), ("docs/two.md", b"two")],
        [("README.md", b"one"), ("index.md", b"two")],
    ],
    ids=[
        "no-markdown",
        "ignored-markdown-only",
        "two-non-candidates",
        "both-root-candidates",
    ],
)
def test_rejects_missing_or_ambiguous_markdown(entries) -> None:
    data = archive_bytes(entries)
    with pytest.raises(ConversionError, match=r"Add document\.md") as captured:
        prepare_archive(data, LIMITS, IMAGE_LIMITS, image_normalizer=normalize_stub)
    assert captured.value.code is ConversionErrorCode.VALIDATION
    assert captured.value.reason.endswith("or include a single Markdown file.")


@pytest.mark.unit
def test_rejects_empty_zip() -> None:
    with pytest.raises(ConversionError, match="archive is invalid"):
        prepare_archive(archive_bytes([]), LIMITS, IMAGE_LIMITS)


@pytest.mark.unit
@pytest.mark.parametrize(
    "name",
    [
        "/absolute.md",
        "../escape.md",
        "folder/../escape.md",
        "C:/drive.md",
        "folder\\windows.md",
        "folder//double.md",
        "./../escape.md",
        ".//absolute.md",
    ],
)
def test_rejects_unsafe_or_noncanonical_paths(name: str) -> None:
    data = archive_bytes([(name, b"# Unsafe")])
    with pytest.raises(ConversionError, match="archive is invalid"):
        prepare_archive(data, LIMITS, IMAGE_LIMITS, image_normalizer=normalize_stub)


@pytest.mark.unit
@pytest.mark.parametrize(
    "entries",
    [
        [("document.md", b"one"), ("DOCUMENT.MD", b"two")],
        [("caf\xe9.md", b"one"), ("cafe\u0301.md", b"two")],
        [
            ("document.md", b"one"),
            ("asset.md", b"nested collision"),
            ("ASSET.MD/pic.png", b"x"),
        ],
        [
            ("document.md", b"one"),
            ("asset.md", b"empty directory collision"),
            ("ASSET.MD/empty/", b""),
        ],
    ],
)
def test_rejects_normalized_and_file_prefix_collisions(entries) -> None:
    data = archive_bytes(entries)
    with pytest.raises(ConversionError, match="archive is invalid"):
        prepare_archive(data, LIMITS, IMAGE_LIMITS, image_normalizer=normalize_stub)


@pytest.mark.unit
def test_allows_explicit_directories_without_treating_them_as_collisions() -> None:
    directory = zipfile.ZipInfo("assets/")
    directory.external_attr = (stat.S_IFDIR | 0o755) << 16
    data = archive_bytes(
        [
            (directory, b""),
            ("assets/pic.png", b"x"),
            ("document.md", b"![Photo](assets/pic.png)"),
        ]
    )
    document = prepare_archive(
        data, LIMITS, IMAGE_LIMITS, image_normalizer=normalize_stub
    )
    assert len(document.resources) == 1


@pytest.mark.unit
@pytest.mark.parametrize("file_type", [stat.S_IFLNK, stat.S_IFIFO, stat.S_IFCHR])
def test_rejects_symbolic_links_and_special_unix_members(file_type: int) -> None:
    special = zipfile.ZipInfo("asset.png")
    special.create_system = 3
    special.external_attr = (file_type | 0o644) << 16
    data = archive_bytes([(special, b"target"), ("document.md", b"# Safe")])
    with pytest.raises(ConversionError, match="archive is invalid"):
        prepare_archive(data, LIMITS, IMAGE_LIMITS, image_normalizer=normalize_stub)


@pytest.mark.unit
def test_rejects_special_unix_member_disguised_as_directory() -> None:
    disguised = zipfile.ZipInfo("assets/")
    disguised.create_system = 3
    disguised.external_attr = (stat.S_IFLNK | 0o755) << 16
    data = archive_bytes([(disguised, b""), ("document.md", b"# Safe")])
    with pytest.raises(ConversionError, match="archive is invalid"):
        prepare_archive(data, LIMITS, IMAGE_LIMITS, image_normalizer=normalize_stub)


@pytest.mark.unit
def test_composer_still_rejects_disallowed_member_type() -> None:
    data = archive_bytes([("document.md", b"# Safe"), ("secret.txt", b"secret")])
    with pytest.raises(ConversionError, match="archive is invalid"):
        prepare_archive(
            data, LIMITS, IMAGE_LIMITS, image_normalizer=normalize_stub, forward=False
        )


@pytest.mark.unit
def test_rejects_unsupported_compression() -> None:
    data = archive_bytes([("document.md", b"# Safe")], compression=zipfile.ZIP_BZIP2)
    with pytest.raises(ConversionError, match="archive is invalid"):
        prepare_archive(data, LIMITS, IMAGE_LIMITS, image_normalizer=normalize_stub)


@pytest.mark.unit
def test_rejects_encrypted_member_metadata(mocker) -> None:
    data = archive_bytes([("document.md", b"# Safe")])
    original = zipfile.ZipFile.infolist

    def encrypted_members(archive):
        members = original(archive)
        members[0].flag_bits |= 1
        return members

    mocker.patch.object(zipfile.ZipFile, "infolist", encrypted_members)
    with pytest.raises(ConversionError, match="archive is invalid"):
        prepare_archive(data, LIMITS, IMAGE_LIMITS, image_normalizer=normalize_stub)


@pytest.mark.unit
def test_rejects_abnormal_compression_ratio() -> None:
    data = archive_bytes(
        [("document.md", b"x" * 20_000)], compression=zipfile.ZIP_DEFLATED
    )
    strict = ArchiveLimits(200_000, 20, 100_000, 150_000, 2.0, 50_000, 5)
    with pytest.raises(ConversionError, match="exceeds configured limits"):
        prepare_archive(data, strict, IMAGE_LIMITS, image_normalizer=normalize_stub)


@pytest.mark.unit
@pytest.mark.parametrize(
    "limits",
    [
        ArchiveLimits(100, 1, 20, 20, 100.0, 20, 1),
        ArchiveLimits(10_000, 1, 20, 20, 100.0, 20, 1),
        ArchiveLimits(10_000, 2, 3, 20, 100.0, 20, 1),
        ArchiveLimits(10_000, 2, 20, 3, 100.0, 20, 1),
        ArchiveLimits(10_000, 2, 20, 20, 100.0, 3, 1),
    ],
)
def test_enforces_each_archive_size_limit(limits: ArchiveLimits) -> None:
    data = archive_bytes([("document.md", b"1234"), ("image.png", b"1")])
    with pytest.raises(ConversionError, match="exceeds configured limits"):
        prepare_archive(data, limits, IMAGE_LIMITS, image_normalizer=normalize_stub)


@pytest.mark.unit
def test_enforces_image_count_limit() -> None:
    data = archive_bytes(
        [("document.md", b"safe"), ("one.png", b"1"), ("two.png", b"2")]
    )
    strict = ArchiveLimits(10_000, 3, 100, 300, 100.0, 100, 1)
    with pytest.raises(ConversionError, match="exceeds configured limits"):
        prepare_archive(data, strict, IMAGE_LIMITS, image_normalizer=normalize_stub)


@pytest.mark.unit
def test_rejects_invalid_utf8_markdown() -> None:
    data = archive_bytes([("document.md", b"\xff")])
    with pytest.raises(ConversionError, match="must be UTF-8 or UTF-16"):
        prepare_archive(data, LIMITS, IMAGE_LIMITS, image_normalizer=normalize_stub)


@pytest.mark.unit
@pytest.mark.parametrize(
    "invalid",
    [
        (0, 1, 1, 1, 1.0, 1, 1),
        (1, True, 1, 1, 1.0, 1, 1),
        (1, 1, 1, 1, float("nan"), 1, 1),
        (1, 1, 1, 1, float("inf"), 1, 1),
        (1, 1, 1, 1, 0.9, 1, 1),
        (1, 1, 1, 1, 1.0, 1, 1, 0),
    ],
)
def test_limits_fail_closed(invalid) -> None:
    with pytest.raises(ValueError):
        ArchiveLimits(*invalid)


@pytest.mark.unit
def test_file_limit_does_not_count_directory_entries() -> None:
    directory = zipfile.ZipInfo("docs/")
    directory.external_attr = stat.S_IFDIR << 16
    data = archive_bytes([(directory, b""), ("document.md", b"# Safe")])
    limits = ArchiveLimits(10_000, 2, 100, 100, 10.0, 100, 1, max_files=1)

    document = prepare_archive(
        data, limits, IMAGE_LIMITS, image_normalizer=normalize_stub
    )

    assert document.entrypoint.as_posix() == "document.md"


@pytest.mark.unit
def test_corrupt_or_truncated_archives_have_stable_content_free_errors() -> None:
    valid = archive_bytes([("document.md", b"sensitive")])
    for data in (b"not zip and sensitive", valid[:-8]):
        with pytest.raises(ConversionError) as captured:
            prepare_archive(data, LIMITS, IMAGE_LIMITS, image_normalizer=normalize_stub)
        assert captured.value.code is ConversionErrorCode.VALIDATION
        assert str(captured.value) == "Document archive is invalid."


@pytest.mark.unit
def test_member_read_failure_has_stable_content_free_error(mocker) -> None:
    data = archive_bytes([("document.md", b"sensitive Markdown")])
    mocker.patch.object(
        zipfile.ZipExtFile,
        "read",
        side_effect=OSError("sensitive local path"),
    )
    with pytest.raises(ConversionError) as captured:
        prepare_archive(data, LIMITS, IMAGE_LIMITS, image_normalizer=normalize_stub)
    assert captured.value.code is ConversionErrorCode.VALIDATION
    assert str(captured.value) == "Document archive is invalid."


@pytest.mark.unit
def test_declared_member_size_mismatch_is_rejected(mocker) -> None:
    data = archive_bytes([("document.md", b"safe")])
    original = zipfile.ZipFile.infolist

    def forged_members(archive):
        members = original(archive)
        members[0].file_size += 1
        return members

    mocker.patch.object(zipfile.ZipFile, "infolist", forged_members)
    with pytest.raises(ConversionError, match="archive is invalid"):
        prepare_archive(data, LIMITS, IMAGE_LIMITS, image_normalizer=normalize_stub)


@pytest.mark.unit
def test_desktop_entries_and_unused_images_are_skipped_after_preflight(mocker) -> None:
    bibliography = b'[{"id":"paper","type":"article"}]'
    data = archive_bytes(
        [
            ("./", b""),
            (
                "./README.md",
                "# Selected\n\n![Photo](assets/a.jpg?raw=1#image)".encode("utf-16"),
            ),
            ("__MACOSX/._README.md", b"desktop metadata"),
            ("__MACOSX/photo.jpg", b"desktop metadata"),
            ("assets/._a.jpg", b"desktop metadata"),
            (".DS_Store", b"desktop metadata"),
            ("Thumbs.db", b"desktop metadata"),
            ("desktop.ini", b"desktop metadata"),
            ("assets/a.jpg", b"used"),
            ("assets/.DS_Store", b"desktop metadata"),
            ("assets/unused.png", b"invalid image"),
            ("package.json", b'{"name":"demo"}'),
            ("invalid.json", b"invalid json"),
            ("citation.json", bibliography),
            ("references.bib", b"@article{paper, title={A paper}}"),
        ]
    )
    normalize = mocker.Mock(side_effect=normalize_stub)
    document = prepare_archive(data, LIMITS, IMAGE_LIMITS, image_normalizer=normalize)
    assert document.markdown.startswith("# Selected")
    normalize.assert_called_once_with(document.resources[0].path, b"used", IMAGE_LIMITS)
    assert document.resources[0].path.as_posix() == "assets/a.jpg"
    assert [
        (path.as_posix(), payload) for path, payload in document.bibliographies
    ] == [
        ("citation.json", bibliography),
        ("references.bib", b"@article{paper, title={A paper}}"),
    ]
    assert len(document.warnings) == 2


@pytest.mark.unit
def test_ignored_desktop_members_still_count_and_require_valid_crc() -> None:
    data = archive_bytes([("document.md", b"# Safe"), ("__MACOSX/._entry", b"bad CRC")])
    count_limit = ArchiveLimits(200_000, 1, 100_000, 150_000, 100, 50_000, 5)
    with pytest.raises(ConversionError, match="exceeds configured limits"):
        prepare_archive(data, count_limit, IMAGE_LIMITS)
    corrupt = data.replace(b"bad CRC", b"bad CRX")
    with pytest.raises(ConversionError, match="archive is invalid"):
        prepare_archive(corrupt, LIMITS, IMAGE_LIMITS)


@pytest.mark.unit
def test_confirmed_total_scales_member_limit_without_exceeding_hard_ceiling() -> None:
    limits = ArchiveLimits(
        1000, 5, 80, 100, 100, 30, 2, hard_total_uncompressed_bytes=200
    )
    content = archive_bytes([("README.md", b"# Example"), ("notes.txt", b"a" * 100)])
    with pytest.raises(ConversionError, match="exceeds configured limits"):
        prepare_archive(content, limits.for_confirmed_archive(False), IMAGE_LIMITS)
    confirmed = limits.for_confirmed_archive(True)
    assert confirmed.max_member_uncompressed_bytes == 160
    assert (
        prepare_archive(content, confirmed, IMAGE_LIMITS).entrypoint.name == "README.md"
    )
    content = archive_bytes([("README.md", b"# Example"), ("notes.txt", b"a" * 161)])
    with pytest.raises(ConversionError, match="exceeds configured limits"):
        prepare_archive(content, confirmed, IMAGE_LIMITS)


@pytest.mark.unit
def test_scan_upload_receives_ignored_and_selected_members(mocker) -> None:
    data = archive_bytes(
        [
            ("README.md", b"# Clean document"),
            ("__MACOSX/._README.md", b"resource fork"),
            (".DS_Store", b"desktop metadata"),
            ("empty.txt", b""),
        ],
        compression=zipfile.ZIP_DEFLATED,
    )
    scan = mocker.Mock()
    scan_archive_members(data, LIMITS, scan)
    assert scan.call_args_list == [
        mocker.call(b"# Clean document"),
        mocker.call(b"resource fork"),
        mocker.call(b"desktop metadata"),
    ]


@pytest.mark.unit
def test_bad_structure_and_scanner_errors_are_independent(mocker) -> None:
    data = archive_bytes(
        [("README.md", b"# Hello"), ("../outside.txt", b"unsafe path")]
    )
    scan = mocker.Mock(side_effect=OSError("scanner unavailable"))
    scan_archive_members(data, LIMITS, scan)
    scan.assert_not_called()
    data = archive_bytes([("README.md", b"# Hello"), ("__MACOSX/.DS_Store", b"extras")])
    with pytest.raises(OSError, match="scanner unavailable"):
        scan_archive_members(data, LIMITS, scan)


@pytest.mark.unit
def test_member_nul_is_rejected_before_zipfile_truncates_filename() -> None:
    data = archive_bytes([("document.md", b"# Safe"), ("noteX.txt", b"sample")])
    data = data.replace(b"noteX.txt", b"note\0.txt")
    with pytest.raises(ConversionError, match="archive is invalid"):
        prepare_archive(data, LIMITS, IMAGE_LIMITS)
