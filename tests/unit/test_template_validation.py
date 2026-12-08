"""Unit and security coverage for bounded Word template validation."""

from __future__ import annotations

import io
import stat
import zipfile
from collections.abc import Mapping
from dataclasses import replace
from pathlib import PurePosixPath
from typing import Any, cast
from xml.etree import ElementTree

import pytest

from markweave.templates import validation as template_validation
from markweave.templates.errors import (
    TemplateValidationError,
    TemplateValidationErrorCode,
)
from markweave.templates.validation import (
    PANDOC_REQUIRED_STYLES,
    FontPolicy,
    RequiredStyle,
    TemplateFontDeclaration,
    TemplateLimits,
    validate_template,
)

pytestmark = pytest.mark.unit
WORD_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
TYPE_NS = "http://schemas.openxmlformats.org/package/2006/content-types"
OFFICE_REL = (
    "http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument"
)
STYLE_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles"
STRICT_REL_NS = "http://purl.oclc.org/ooxml/officeDocument/relationships"


@pytest.fixture
def limits() -> TemplateLimits:
    return TemplateLimits(
        2_000_000, 100, 500_000, 1_000_000, 200.0, 5_000, 50, 20_000, 20, 80
    )


@pytest.fixture
def font_policy() -> FontPolicy:
    return FontPolicy(
        (
            "Liberation Sans",
            "Liberation Serif",
            "Liberation Mono",
            "Carlito",
            "Caladea",
            "DejaVu Sans",
            "DejaVu Serif",
            "DejaVu Sans Mono",
        ),
        (
            ("Arial", "Liberation Sans"),
            ("Times New Roman", "Liberation Serif"),
            ("Courier New", "Liberation Mono"),
            ("Calibri", "Carlito"),
            ("Cambria", "Caladea"),
        ),
    )


@pytest.fixture
def declaration() -> TemplateFontDeclaration:
    return TemplateFontDeclaration(("Calibri", "Cambria", "Courier New"))


def _styles(*, omit: str | None = None, wrong_type: str | None = None) -> bytes:
    entries = []
    for required in PANDOC_REQUIRED_STYLES:
        if required.style_id == omit:
            continue
        style_type = required.style_type
        if required.style_id == wrong_type:
            style_type = (
                "character" if required.style_type == "paragraph" else "paragraph"
            )
        entries.append(
            f'<w:style w:type="{style_type}" w:styleId="{required.style_id}">'
            f'<w:name w:val="{required.name}"/><w:rPr><w:rFonts '
            'w:ascii="Calibri" w:hAnsi="Cambria"/></w:rPr></w:style>'
        )
    return (
        f'<?xml version="1.0"?><w:styles xmlns:w="{WORD_NS}">'
        + "".join(entries)
        + "</w:styles>"
    ).encode()


def _base_entries() -> dict[str, bytes]:
    return {
        "[Content_Types].xml": (
            f'<?xml version="1.0"?><Types xmlns="{TYPE_NS}">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/word/document.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
            '<Override PartName="/word/styles.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>'
            "</Types>"
        ).encode(),
        "_rels/.rels": (
            f'<?xml version="1.0"?><Relationships xmlns="{REL_NS}">'
            f'<Relationship Id="rId1" Type="{OFFICE_REL}" Target="word/document.xml"/>'
            "</Relationships>"
        ).encode(),
        "word/document.xml": (
            f'<?xml version="1.0"?><w:document xmlns:w="{WORD_NS}"><w:body>'
            '<w:p><w:r><w:rPr><w:rFonts w:ascii="Courier New"/></w:rPr>'
            "<w:t>safe</w:t></w:r></w:p></w:body></w:document>"
        ).encode(),
        "word/styles.xml": _styles(),
        "word/_rels/document.xml.rels": (
            f'<?xml version="1.0"?><Relationships xmlns="{REL_NS}">'
            f'<Relationship Id="rId1" Type="{STYLE_REL}" Target="styles.xml"/>'
            "</Relationships>"
        ).encode(),
    }


def _docx(
    replacements: Mapping[str, bytes] | None = None,
    *,
    remove: frozenset[str] = frozenset(),
    duplicate: tuple[str, bytes] | None = None,
) -> bytes:
    entries = _base_entries()
    entries.update(replacements or {})
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as archive:
        for name, payload in entries.items():
            if name in remove:
                continue
            info = zipfile.ZipInfo(name)
            info.create_system = 3
            info.external_attr = (stat.S_IFREG | 0o644) << 16
            info.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(info, payload)
        if duplicate is not None:
            archive.writestr(duplicate[0], duplicate[1])
    return output.getvalue()


def _assert_code(
    data: bytes,
    expected: TemplateValidationErrorCode,
    limits: TemplateLimits,
    declaration: TemplateFontDeclaration,
    font_policy: FontPolicy,
) -> None:
    with pytest.raises(TemplateValidationError) as captured:
        validate_template(data, declaration, limits, font_policy)
    assert captured.value.code is expected
    assert "safe" not in str(captured.value)


def test_valid_template_returns_immutable_font_and_package_observations(
    limits: TemplateLimits,
    declaration: TemplateFontDeclaration,
    font_policy: FontPolicy,
) -> None:
    validated = validate_template(_docx(), declaration, limits, font_policy)
    assert len(validated.sha256) == 64
    assert validated.parts == tuple(sorted(_base_entries()))
    assert validated.declared_fonts == ("Calibri", "Cambria", "Courier New")
    assert validated.referenced_fonts == ("Calibri", "Cambria", "Courier New")
    assert validated.resolved_fonts == (
        ("Calibri", "Carlito"),
        ("Cambria", "Caladea"),
        ("Courier New", "Liberation Mono"),
    )


def test_empty_font_declaration_disables_only_declaration_enforcement(
    limits: TemplateLimits, font_policy: FontPolicy
) -> None:
    validated = validate_template(
        _docx(), TemplateFontDeclaration(()), limits, font_policy
    )

    assert validated.declared_fonts == ()
    assert validated.referenced_fonts == ("Calibri", "Cambria", "Courier New")
    assert validated.resolved_fonts == ()

    unknown_font = _base_entries()["word/document.xml"].replace(
        b' w:ascii="Courier New"', b' w:ascii="Unknown Font"'
    )
    _assert_code(
        _docx({"word/document.xml": unknown_font}),
        TemplateValidationErrorCode.FONT_CONTRACT,
        limits,
        TemplateFontDeclaration(()),
        font_policy,
    )


@pytest.mark.parametrize(
    "required", PANDOC_REQUIRED_STYLES, ids=lambda item: item.style_id
)
def test_every_required_pandoc_style_and_type_is_enforced(
    required: RequiredStyle,
    limits: TemplateLimits,
    declaration: TemplateFontDeclaration,
    font_policy: FontPolicy,
) -> None:
    style_id = required.style_id
    for styles in (_styles(omit=style_id), _styles(wrong_type=style_id)):
        with pytest.raises(TemplateValidationError) as caught:
            validate_template(
                _docx({"word/styles.xml": styles}), declaration, limits, font_policy
            )
        assert caught.value.code is TemplateValidationErrorCode.REQUIRED_STYLES
        assert caught.value.safe_for_job
        assert str(caught.value) == (
            f"Word template is missing required {required.style_type} style {required.name!r}."
        )


@pytest.mark.parametrize(
    "target",
    (
        "https://example.invalid/a",
        "file:///etc/passwd",
        r"\\host\share",
        "//169.254.169.254/a",
    ),
)
def test_every_external_relationship_is_rejected_before_resolution(
    target: str,
    limits: TemplateLimits,
    declaration: TemplateFontDeclaration,
    font_policy: FontPolicy,
) -> None:
    relationships = (
        f'<?xml version="1.0"?><Relationships xmlns="{REL_NS}">'
        f'<Relationship Id="rId1" Type="{STYLE_REL}" Target="{target}" TargetMode="External"/>'
        "</Relationships>"
    ).encode()
    _assert_code(
        _docx({"word/_rels/document.xml.rels": relationships}),
        TemplateValidationErrorCode.EXTERNAL_RELATIONSHIP,
        limits,
        declaration,
        font_policy,
    )


@pytest.mark.parametrize(
    "case",
    (
        (
            "_rels/.rels",
            b'<Relationships xmlns="urn:not-opc"/>',
            TemplateValidationErrorCode.INVALID_PACKAGE,
        ),
        (
            "word/document.xml",
            f'<w:body xmlns:w="{WORD_NS}"/>'.encode(),
            TemplateValidationErrorCode.INVALID_PACKAGE,
        ),
        (
            "word/styles.xml",
            _styles()
            .replace(b"<w:styles", b"<w:document", 1)
            .replace(b"</w:styles>", b"</w:document>"),
            TemplateValidationErrorCode.REQUIRED_STYLES,
        ),
    ),
)
def test_required_opc_and_word_roots_are_enforced(
    case: tuple[str, bytes, TemplateValidationErrorCode],
    limits: TemplateLimits,
    declaration: TemplateFontDeclaration,
    font_policy: FontPolicy,
) -> None:
    part_name, payload, expected = case
    _assert_code(
        _docx({part_name: payload}), expected, limits, declaration, font_policy
    )


def test_unknown_relationship_target_mode_is_rejected(
    limits: TemplateLimits,
    declaration: TemplateFontDeclaration,
    font_policy: FontPolicy,
) -> None:
    relationships = (
        f'<Relationships xmlns="{REL_NS}"><Relationship Id="rId1" '
        f'Type="{STYLE_REL}" Target="styles.xml" TargetMode="Unexpected"/>'
        "</Relationships>"
    ).encode()
    _assert_code(
        _docx({"word/_rels/document.xml.rels": relationships}),
        TemplateValidationErrorCode.INVALID_PACKAGE,
        limits,
        declaration,
        font_policy,
    )


@pytest.mark.parametrize(
    "signal", ("content_type", "default_content_type", "relationship", "part")
)
def test_independent_macro_signals_are_rejected(
    signal: str,
    limits: TemplateLimits,
    declaration: TemplateFontDeclaration,
    font_policy: FontPolicy,
) -> None:
    replacements: dict[str, bytes] = {}
    if signal == "content_type":
        replacements["[Content_Types].xml"] = _base_entries()[
            "[Content_Types].xml"
        ].replace(
            b"wordprocessingml.document.main+xml",
            b"wordprocessingml.document.macroEnabled.main+xml",
        )
    elif signal == "default_content_type":
        replacements["[Content_Types].xml"] = _base_entries()[
            "[Content_Types].xml"
        ].replace(
            b"</Types>",
            b'<Default Extension="dat" ContentType="application/vnd.ms-office.vbaProject"/></Types>',
        )
        replacements["word/payload.dat"] = b"opaque"
    elif signal == "relationship":
        replacements["word/_rels/document.xml.rels"] = (
            f'<?xml version="1.0"?><Relationships xmlns="{REL_NS}">'
            '<Relationship Id="rId1" Type="http://schemas.microsoft.com/office/2006/relationships/vbaProject" '
            'Target="styles.xml"/></Relationships>'
        ).encode()
    else:
        replacements["word/vbaProject.bin"] = b"opaque"
    _assert_code(
        _docx(replacements),
        TemplateValidationErrorCode.ACTIVE_CONTENT,
        limits,
        declaration,
        font_policy,
    )


@pytest.mark.parametrize(
    "content_type",
    (
        "application/vnd.openxmlformats-officedocument.oleObject",
        "application/vnd.openxmlformats-officedocument.embeddedPackage",
        "application/vnd.openxmlformats-officedocument.controlProperties+xml",
    ),
)
def test_every_active_default_content_type_is_rejected(
    content_type: str,
    limits: TemplateLimits,
    declaration: TemplateFontDeclaration,
    font_policy: FontPolicy,
) -> None:
    content_types = _base_entries()["[Content_Types].xml"].replace(
        b"</Types>",
        (f'<Default Extension="dat" ContentType="{content_type}"/></Types>').encode(),
    )
    _assert_code(
        _docx(
            {
                "[Content_Types].xml": content_types,
                "word/payload.dat": b"opaque",
            }
        ),
        TemplateValidationErrorCode.ACTIVE_CONTENT,
        limits,
        declaration,
        font_policy,
    )


@pytest.mark.parametrize(
    ("data", "expected"),
    (
        (b"not-a-zip", TemplateValidationErrorCode.INVALID_PACKAGE),
        (
            _docx(remove=frozenset({"word/styles.xml"})),
            TemplateValidationErrorCode.INVALID_PACKAGE,
        ),
        (
            _docx(duplicate=("WORD/STYLES.XML", b"duplicate")),
            TemplateValidationErrorCode.INVALID_PACKAGE,
        ),
    ),
    ids=("not-a-zip", "missing-styles", "duplicate-styles"),
)
def test_invalid_packages_fail_with_stable_content_free_categories(
    data: bytes,
    expected: TemplateValidationErrorCode,
    limits: TemplateLimits,
    declaration: TemplateFontDeclaration,
    font_policy: FontPolicy,
) -> None:
    _assert_code(data, expected, limits, declaration, font_policy)


def test_doctype_and_entity_are_rejected(
    limits: TemplateLimits,
    declaration: TemplateFontDeclaration,
    font_policy: FontPolicy,
) -> None:
    hostile = _base_entries()["word/document.xml"].replace(
        b"<w:document",
        b'<!DOCTYPE x [<!ENTITY e SYSTEM "file:///etc/passwd">]><w:document',
    )
    _assert_code(
        _docx({"word/document.xml": hostile}),
        TemplateValidationErrorCode.INVALID_PACKAGE,
        limits,
        declaration,
        font_policy,
    )


def test_undeclared_and_unknown_fonts_fail_closed(
    limits: TemplateLimits, font_policy: FontPolicy
) -> None:
    for declaration in (
        TemplateFontDeclaration(("Calibri", "Courier New")),
        TemplateFontDeclaration(("Calibri", "Cambria", "Courier New", "Unknown Font")),
        TemplateFontDeclaration(("Calibri", "Cambria", "Courier New", "c\uff21libri")),
    ):
        _assert_code(
            _docx(),
            TemplateValidationErrorCode.FONT_CONTRACT,
            limits,
            declaration,
            font_policy,
        )


def test_explicit_archive_and_xml_limits_fail_closed(
    limits: TemplateLimits,
    declaration: TemplateFontDeclaration,
    font_policy: FontPolicy,
) -> None:
    constrained = TemplateLimits(
        len(_docx()) - 1,
        limits.max_entries,
        limits.max_member_uncompressed_bytes,
        limits.max_total_uncompressed_bytes,
        limits.max_compression_ratio,
        limits.max_xml_elements,
        limits.max_xml_depth,
        limits.max_xml_attributes,
        limits.max_declared_fonts,
        limits.max_font_name_characters,
    )
    _assert_code(
        _docx(),
        TemplateValidationErrorCode.LIMIT_EXCEEDED,
        constrained,
        declaration,
        font_policy,
    )
    shallow = TemplateLimits(
        2_000_000, 100, 500_000, 1_000_000, 200.0, 5_000, 2, 20_000, 20, 80
    )
    _assert_code(
        _docx(),
        TemplateValidationErrorCode.LIMIT_EXCEEDED,
        shallow,
        declaration,
        font_policy,
    )


@pytest.mark.parametrize(
    "arguments",
    (
        (("Carlito", "\uff23arlito"), ()),
        (("Carlito",), (("Calibri", "Missing"),)),
        ((), ()),
    ),
)
def test_font_policy_configuration_rejects_ambiguous_catalogs(
    arguments: tuple[tuple[str, ...], tuple[tuple[str, str], ...]],
) -> None:
    with pytest.raises(ValueError):
        FontPolicy(*arguments)


@pytest.mark.parametrize(
    ("field", "value"),
    (
        ("max_archive_bytes", 0),
        ("max_entries", True),
        ("max_compression_ratio", 0.5),
        ("max_compression_ratio", float("nan")),
        ("max_compression_ratio", "invalid"),
    ),
)
def test_template_limits_reject_every_invalid_value(
    limits: TemplateLimits, field: str, value: Any
) -> None:
    with pytest.raises(ValueError):
        replace(limits, **{field: value})


def test_font_policy_resolves_exact_family_and_rejects_duplicate_alias() -> None:
    policy = FontPolicy(("Carlito",), (("Calibri", "Carlito"),))
    assert policy.resolve("\uff23arlito") == "Carlito"
    assert policy.resolve("Calibri") == "Carlito"
    assert policy.resolve("Unknown") is None
    with pytest.raises(ValueError):
        FontPolicy(
            ("Carlito",),
            (("Calibri", "Carlito"), ("\uff23alibri", "Carlito")),
        )
    with pytest.raises(ValueError):
        FontPolicy(("Carlito",), (), ("Latn", "\uff2catn"))
    with pytest.raises(ValueError):
        FontPolicy(("Carlito",), (), ())


@pytest.mark.parametrize(
    "families",
    (
        ("Calibri",) * 21,
        cast("tuple[str, ...]", (123,)),
        (" ",),
        ("A" * 81,),
        ("Bad\nFont",),
        ("Calibri", "\uff23alibri"),
    ),
)
def test_font_declaration_bounds_and_normalized_duplicates_fail_closed(
    families: tuple[str, ...], limits: TemplateLimits, font_policy: FontPolicy
) -> None:
    with pytest.raises(TemplateValidationError) as captured:
        TemplateFontDeclaration(families).validate(limits, font_policy)
    assert captured.value.code is TemplateValidationErrorCode.FONT_CONTRACT


@pytest.mark.parametrize(
    "name",
    ("", "../escape.xml", "/absolute.xml", r"word\styles.xml", "C:part.xml", "."),
)
def test_unsafe_opc_part_names_are_rejected_directly(name: str) -> None:
    info = zipfile.ZipInfo("placeholder")
    info.filename = name
    with pytest.raises(TemplateValidationError):
        template_validation._safe_part_name(info)


@pytest.mark.parametrize(
    "target",
    (
        "",
        "https://example.invalid/a",
        "//host/share",
        r"..\escape",
        "../../escape.xml",
        "%2e%2e/%2e%2e/escape.xml",
        "styles.xml?query=1",
    ),
)
def test_invalid_internal_relationship_targets_fail_closed(target: str) -> None:
    with pytest.raises(TemplateValidationError):
        template_validation._internal_target(PurePosixPath("word/document.xml"), target)
    assert (
        template_validation._internal_target(
            PurePosixPath("word/document.xml"), "../word/styles.xml"
        )
        == "word/styles.xml"
    )


def test_invalid_relationship_part_location_and_dangling_id_are_rejected() -> None:
    with pytest.raises(TemplateValidationError):
        template_validation._relationship_source("word/not-a-relationship.rels")
    document = ElementTree.fromstring(  # noqa: S314 - fixed test literal
        f'<w:document xmlns:w="{WORD_NS}" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" r:id="absent"/>'
    )
    with pytest.raises(TemplateValidationError):
        template_validation._inspect_relationship_references(
            {"word/document.xml": document}, {}
        )


def test_relationship_part_requires_its_source_part(
    limits: TemplateLimits,
    declaration: TemplateFontDeclaration,
    font_policy: FontPolicy,
) -> None:
    orphan = (
        f'<Relationships xmlns="{REL_NS}"><Relationship Id="rId1" '
        f'Type="{STYLE_REL}" Target="styles.xml"/></Relationships>'
    ).encode()
    _assert_code(
        _docx({"word/_rels/ghost.xml.rels": orphan}),
        TemplateValidationErrorCode.INVALID_PACKAGE,
        limits,
        declaration,
        font_policy,
    )


@pytest.mark.parametrize(
    "limits_override",
    (
        {"max_xml_elements": 1},
        {"max_xml_depth": 1},
        {"max_xml_attributes": 1},
    ),
)
def test_each_xml_complexity_limit_is_enforced(
    limits: TemplateLimits, limits_override: dict[str, int]
) -> None:
    constrained = replace(limits, **limits_override)
    with pytest.raises(TemplateValidationError) as captured:
        template_validation._parse_xml(
            b'<root one="1" two="2"><child/></root>', constrained
        )
    assert captured.value.code is TemplateValidationErrorCode.LIMIT_EXCEEDED


def test_theme_and_font_table_references_ignore_unused_script_mappings() -> None:
    root = ElementTree.fromstring(  # noqa: S314 - fixed test literal
        f'<a:theme xmlns:w="{WORD_NS}" '
        'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
        '<w:font w:name="Carlito"/><a:latin typeface="Caladea"/>'
        '<a:ea typeface="Unused"/><a:font script="Jpan" typeface="Yu Mincho"/>'
        '<w:rFonts w:eastAsia="DejaVu Serif"/></a:theme>'
    )
    assert template_validation._referenced_fonts({"theme.xml": root}) == (
        "Caladea",
        "Carlito",
        "DejaVu Serif",
    )


def test_explicit_drawingml_script_fonts_outside_the_theme_still_count() -> None:
    root = ElementTree.fromstring(  # noqa: S314 - fixed test literal
        '<a:rPr xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
        '<a:ea typeface="Carlito"/><a:cs typeface="Caladea"/></a:rPr>'
    )
    assert template_validation._referenced_fonts({"word/document.xml": root}) == (
        "Caladea",
        "Carlito",
    )


def test_duplicate_style_name_and_missing_name_are_rejected() -> None:
    duplicate = ElementTree.fromstring(  # noqa: S314 - fixed test literal
        f'<w:styles xmlns:w="{WORD_NS}">'
        '<w:style w:type="paragraph" w:styleId="One"><w:name w:val="Same"/></w:style>'
        '<w:style w:type="paragraph" w:styleId="Two"><w:name w:val="same"/></w:style>'
        "</w:styles>"
    )
    missing = ElementTree.fromstring(  # noqa: S314 - fixed test literal
        f'<w:styles xmlns:w="{WORD_NS}"><w:style w:type="paragraph" w:styleId="One"/></w:styles>'
    )
    for root in (duplicate, missing):
        with pytest.raises(TemplateValidationError) as captured:
            template_validation._inspect_styles(root)
        assert captured.value.code is TemplateValidationErrorCode.REQUIRED_STYLES


def _relationship(
    target: str, kind: str, *, external: bool = True, strict: bool = False
) -> bytes:
    namespace = STRICT_REL_NS if strict else OFFICE_REL.rsplit("/", 1)[0]
    mode = ' TargetMode="External"' if external else ""
    return (
        f'<Relationships xmlns="{REL_NS}">'
        f'<Relationship Id="linked" Type="{namespace}/{kind}" Target="{target}"{mode}/>'
        "</Relationships>"
    ).encode()


@pytest.mark.parametrize("kind", ["docx", "pptx"])
def test_external_relationship_message_is_template_neutral(
    kind: str, limits: TemplateLimits, font_policy: FontPolicy
) -> None:
    relationships = _relationship("https://example.test/image.png", "image")
    if kind == "docx":
        package = _docx({"word/_rels/document.xml.rels": relationships})
    else:
        output = io.BytesIO()
        with zipfile.ZipFile(output, "w") as archive:
            archive.writestr(
                "[Content_Types].xml",
                f'<Types xmlns="{TYPE_NS}">'
                '<Override PartName="/ppt/presentation.xml" '
                'ContentType="application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml"/>'
                "</Types>",
            )
            archive.writestr(
                "_rels/.rels",
                f'<Relationships xmlns="{REL_NS}">'
                f'<Relationship Id="rId1" Type="{OFFICE_REL}" Target="ppt/presentation.xml"/>'
                "</Relationships>",
            )
            archive.writestr(
                "ppt/presentation.xml",
                '<p:presentation xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main"/>',
            )
            archive.writestr("ppt/_rels/presentation.xml.rels", relationships)
        package = output.getvalue()

    with pytest.raises(TemplateValidationError) as captured:
        validate_template(package, TemplateFontDeclaration(()), limits, font_policy)

    assert captured.value.code is TemplateValidationErrorCode.EXTERNAL_RELATIONSHIP
    assert str(captured.value) == "Template contains an external relationship."


@pytest.mark.parametrize(
    ("target", "kind", "accepted"),
    [
        ("https://example.test/a", "hyperlink", True),
        ("http://example.test/a", "hyperlink", True),
        ("mailto:person+tag@example.test", "hyperlink", True),
        ("mailto:person@example.test%0aBcc:private", "hyperlink", False),
        ("mailto:missing-domain", "hyperlink", False),
        ("https://user@example.test/a", "hyperlink", False),
        ("https://example.test/a%0d", "hyperlink", False),
        ("https://example.test/a b", "hyperlink", False),
        ("file:///private", "hyperlink", False),
        ("https://example.test/a", "image", False),
        ("https://example.test/a", "oleObject", False),
        ("https://example.test/a", "frame", False),
        ("https://example.test/a", "subDocument", False),
    ],
)
def test_forward_template_approved_external_hyperlinks_only(  # noqa: PLR0913, PLR0917 - parameterized policy cases
    limits, declaration, font_policy, target, kind, accepted
):
    template = _docx({"word/_rels/document.xml.rels": _relationship(target, kind)})
    if accepted:
        validated = validate_template(template, declaration, limits, font_policy)
        assert not validated.warnings
    else:
        _assert_code(
            template,
            TemplateValidationErrorCode.EXTERNAL_RELATIONSHIP,
            limits,
            declaration,
            font_policy,
        )


@pytest.mark.parametrize(
    ("markup", "accepted"),
    [
        ('<w:hyperlink r:id="linked"/>', True),
        ('<w:hyperlink sr:id="linked"/>', True),
        ('<w:drawing r:id="linked"/>', False),
        ('<w:drawing sr:id="linked"/>', False),
        ('<v:imagedata o:relid="linked"/>', False),
        ('<v:imagedata o:relid="&#x9; LiNkEd &#xD;"/>', False),
        ('<w:drawing resource="linked"/>', False),
        ('<a:hlinkClick r:id="linked"/>', True),
        ('<a:hlinkClick r:id="linked" action="ppaction://hlinksldjump"/>', True),
        ('<a:hlinkHover sr:id="linked" action="ppaction://hlinkshowjump"/>', True),
        ('<a:hlinkMouseOver r:id="linked"/>', True),
    ],
)
@pytest.mark.parametrize(
    "relationship_part",
    ["word/_rels/document.xml.rels", "word/_RELS/DOCUMENT.XML.RELS"],
)
def test_hyperlink_relationship_cannot_be_used_as_another_resource(  # noqa: PLR0913, PLR0917 - parameterized policy cases
    limits, declaration, font_policy, markup, accepted, relationship_part
):
    namespace = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    payload = (
        f'<w:document xmlns:w="{WORD_NS}" xmlns:r="{namespace}" '
        f'xmlns:sr="{STRICT_REL_NS}" '
        'xmlns:v="urn:schemas-microsoft-com:vml" '
        'xmlns:o="urn:schemas-microsoft-com:office:office" '
        'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
        f"<w:body>{markup}</w:body></w:document>"
    ).encode()
    template = _docx(
        {
            "word/document.xml": payload,
            relationship_part: _relationship(
                "https://example.test",
                "hyperlink",
                strict=accepted and "sr:id=" in markup,
            ),
        },
        remove=frozenset({"word/_rels/document.xml.rels"} - {relationship_part}),
    )
    if accepted:
        validate_template(template, declaration, limits, font_policy)
    else:
        _assert_code(
            template,
            TemplateValidationErrorCode.EXTERNAL_RELATIONSHIP,
            limits,
            declaration,
            font_policy,
        )


@pytest.mark.parametrize(
    ("markup", "expected"),
    [
        (
            '<a:hlinkClick r:id="" action="ppaction://hlinkshowjump?jump=nextslide"/>',
            None,
        ),
        ('<a:hlinkHover r:id="" action="ppaction://hlinkshowjump?jump=3"/>', None),
        (
            '<a:hlinkClick r:id="" action="ppaction://hlinksldjump"/>',
            TemplateValidationErrorCode.INVALID_PACKAGE,
        ),
        (
            '<a:hlinkClick action="ppaction://hlinkshowjump?jump=unknown"/>',
            TemplateValidationErrorCode.ACTIVE_CONTENT,
        ),
        (
            '<a:hlinkMouseOver action="ppaction://program"/>',
            TemplateValidationErrorCode.ACTIVE_CONTENT,
        ),
    ],
)
def test_forward_template_validates_drawing_hyperlink_actions(
    limits, declaration, font_policy, markup, expected
):
    namespace = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    payload = (
        f'<w:document xmlns:w="{WORD_NS}" xmlns:r="{namespace}" '
        'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
        f"<w:body>{markup}</w:body></w:document>"
    ).encode()
    template = _docx({"word/document.xml": payload})
    if expected is None:
        validate_template(template, declaration, limits, font_policy)
    else:
        _assert_code(template, expected, limits, declaration, font_policy)


@pytest.mark.parametrize("identifier", ["1linked", " linked", "a:b", "a\u00e9"])
def test_forward_template_rejects_noncanonical_relationship_ids(
    limits, declaration, font_policy, identifier
):
    relationships = _relationship("https://example.test", "hyperlink").replace(
        b'Id="linked"', f'Id="{identifier}"'.encode()
    )
    _assert_code(
        _docx({"word/_rels/document.xml.rels": relationships}),
        TemplateValidationErrorCode.INVALID_PACKAGE,
        limits,
        declaration,
        font_policy,
    )


def test_forward_template_rejects_relationship_ids_that_differ_only_in_case(
    limits, declaration, font_policy
):
    relationships = _relationship("https://example.test", "hyperlink").replace(
        b"</Relationships>",
        f'<Relationship Id="LINKED" Type="{STYLE_REL}" Target="styles.xml"/>'
        "</Relationships>".encode(),
    )
    _assert_code(
        _docx({"word/_rels/document.xml.rels": relationships}),
        TemplateValidationErrorCode.INVALID_PACKAGE,
        limits,
        declaration,
        font_policy,
    )


@pytest.mark.parametrize(
    "relationship_part", ["word/_rels/drawing.vml.rels", "word/_RELS/DRAWING.VML.RELS"]
)
def test_forward_template_rejects_external_hyperlinks_from_uninspected_parts(
    limits, declaration, font_policy, relationship_part
):
    payload = (
        b'<v:imagedata xmlns:v="urn:schemas-microsoft-com:vml" '
        b'xmlns:o="urn:schemas-microsoft-com:office:office" o:relid="linked"/>'
    )
    template = _docx(
        {
            "word/drawing.vml": payload,
            relationship_part: _relationship("https://example.test", "hyperlink"),
        }
    )
    _assert_code(
        template,
        TemplateValidationErrorCode.EXTERNAL_RELATIONSHIP,
        limits,
        declaration,
        font_policy,
    )


@pytest.mark.parametrize("external", [False, True])
def test_attached_template_removes_relationship_and_reference(
    limits, declaration, font_policy, external
):
    namespace = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    template = _docx(
        {
            "word/settings.xml": (
                f'<w:settings xmlns:w="{WORD_NS}" xmlns:r="{namespace}">'
                '<w:attachedTemplate r:id="linked"/><w:zoom w:percent="100"/></w:settings>'
            ).encode(),
            "word/_rels/settings.xml.rels": _relationship(
                "https://example.test/private-name" if external else "unused.dotx",
                "attachedTemplate",
                external=external,
            ),
        }
    )
    validated = validate_template(template, declaration, limits, font_policy)
    assert validated.warnings == (
        "[template_attached_template] Removed attached template relationships before conversion.",
    )
    assert validated.engine_content is not None
    with zipfile.ZipFile(io.BytesIO(validated.engine_content)) as archive:
        assert b"attachedTemplate" not in archive.read("word/settings.xml")
        assert b"attachedTemplate" not in archive.read("word/_rels/settings.xml.rels")
        assert b'w:zoom w:percent="100"' in archive.read("word/settings.xml")
    sanitized = validate_template(
        validated.engine_content, declaration, limits, font_policy
    )
    assert sanitized.engine_content is None
