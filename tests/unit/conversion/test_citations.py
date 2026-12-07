"""Citation input selection and bounded, content-free validation."""

import json
from dataclasses import replace
from pathlib import Path, PurePosixPath
from uuid import uuid4

import pytest
from pytest_mock import MockerFixture

from markweave.conversion.archive import ApprovedDocument, prepare_archive
from markweave.conversion.bibliography import (
    MAX_BIBLIOGRAPHY_BYTES,
    MAX_NORMALIZED_BIBLIOGRAPHY_BYTES,
    read_bibliography,
)
from markweave.conversion.citations import (
    bind_citation_clusters,
    mark_citation_clusters,
    sanitize_citeproc_links,
    select_citation_inputs,
    selected_catalogue_style,
)
from markweave.conversion.errors import ConversionError
from markweave.templates.csl import validate_csl_style
from markweave.templates.errors import TemplateUnavailableError, TemplateValidationError
from tests.golden.citations import STYLES, citation_archive
from tests.unit.conversion.test_archive import IMAGE_LIMITS, LIMITS

pytestmark = pytest.mark.unit
_STYLE = "harvard-cite-them-right@1"
_VALID_RECORD = {"id": "river", "type": "book", "title": "Field Notes on Flow"}
_CSL = b'<style xmlns="http://purl.org/net/xbiblio/csl" version="1.0" class="in-text">'
_LAYOUTS = (
    b'<citation><layout><text variable="title"/></layout></citation>'
    b'<bibliography><layout><text variable="title"/></layout></bibliography></style>'
)


def _document(metadata: str, *, enabled: bool = True) -> ApprovedDocument:
    return ApprovedDocument(
        f"---\n{metadata}\n---\n\nText [@river].",
        PurePosixPath("document.md"),
        (),
        bibliographies=((PurePosixPath("sources/study.json"), b"[]"),),
        citations_allowed=enabled,
    )


@pytest.mark.parametrize("enabled", [True, False])
def test_citation_inputs_only_selected_in_forward_archives(enabled: bool) -> None:
    document = _document(
        f'bibliography: "sources/study.json"\ncsl: {_STYLE}', enabled=enabled
    )
    inputs = select_citation_inputs(document, None)
    if enabled:
        assert inputs is not None
        assert inputs.bibliography == b"[]"
        assert not inputs.bibtex
        assert b"Cite Them Right" in inputs.style
    else:
        assert inputs is None


@pytest.mark.parametrize(
    ("metadata", "error"),
    [
        (f"csl: {_STYLE}", "Specify a bibliography"),
        (f"bibliography: [sources/study.json]\ncsl: {_STYLE}", "once as a text value"),
        (
            f"bibliography: sources/study.json\ncsl: {_STYLE}\ncsl: ieee@1",
            "once as a text value",
        ),
        (
            f"bibliography: 'https://example.test/refs.json'\ncsl: {_STYLE}",
            "inside the archive",
        ),
        (f"bibliography: sources/../study.json\ncsl: {_STYLE}", "inside the archive"),
        (f"bibliography: '%2e%2e/study.json'\ncsl: {_STYLE}", "inside the archive"),
        (f"bibliography: '/sources/study.json'\ncsl: {_STYLE}", "inside the archive"),
        (f"bibliography: sources/study.txt\ncsl: {_STYLE}", "inside the archive"),
        (f"bibliography: missing.json\ncsl: {_STYLE}", "Include the .bib or CSL-JSON"),
        (
            "bibliography: sources/study.json\ncsl: https://example.test/style.csl",
            "CSL style catalogue",
        ),
    ],
)
def test_invalid_selection_is_rejected_without_fetching(
    metadata: str, error: str, mocker: MockerFixture
) -> None:
    resolver = mocker.Mock()
    with pytest.raises(ConversionError, match=error):
        select_citation_inputs(_document(metadata), resolver)
    resolver.assert_not_called()


def test_only_explicit_local_style_versions_reach_the_resolver(
    mocker: MockerFixture,
) -> None:
    style_id, version_id = uuid4(), uuid4()
    source = _document(
        f"bibliography: sources/study.json\ncsl: {style_id}/{version_id}"
    )
    resolver = mocker.Mock(return_value=b"style")
    assert selected_catalogue_style(source.markdown) == (style_id, version_id)
    with pytest.raises(ConversionError, match="CSL style catalogue"):
        select_citation_inputs(source, resolver)
    resolver.assert_not_called()
    source = replace(source, citation_style_version_id=version_id)
    inputs = select_citation_inputs(source, resolver)
    assert inputs is not None
    assert inputs.style == b"style"
    resolver.assert_called_once_with(style_id, version_id)
    resolver.side_effect = TemplateUnavailableError
    with pytest.raises(ConversionError, match="CSL style catalogue") as error:
        select_citation_inputs(source, resolver)
    assert error.value.location == (3, 6)


def test_omitting_style_selects_bundled_harvard() -> None:
    inputs = select_citation_inputs(_document("bibliography: sources/study.json"), None)
    assert inputs is not None and inputs.default_style
    assert b"Cite Them Right" in inputs.style


def test_selected_invalid_json_is_reported_as_invalid_bibliography() -> None:
    archive = citation_archive(bibliography=b'{"id":"river","type":"book"}')
    document = prepare_archive(archive, LIMITS, IMAGE_LIMITS)
    assert not document.bibliographies
    with pytest.raises(ConversionError, match="UTF-8 BibTeX or CSL-JSON") as captured:
        select_citation_inputs(document, None)
    assert captured.value.category == "bibliography"


@pytest.mark.parametrize(
    "bibliography",
    [
        b"{" * 2000,
        b"[[]]",
        b'[{"id":"one","id":"two","type":"book"}]',
        b'[{"id":true,"type":"book"}]',
        b'[{"id":"foo", "type": "wrong value"}]',
        b'[{"id":"foo", "type": "book", "title": "\\ud800"}]',
        b'[{"id":"foo", "type": "book", "volume": NaN}]',
        b'[{"id":"foo", "type": "book", "volume": 1.5}]',
        b'[{"id":"foo", "type": "book", "volume": 9007199254740992}]',
        b'[{"id":"foo", "type": "book"}, {"id":"foo", "type": "book"}]',
        b" " * (MAX_BIBLIOGRAPHY_BYTES + 1),
        json.dumps([{**_VALID_RECORD, "title": "a" * 8193}]).encode(),
        json.dumps([{**_VALID_RECORD, "x" * 129: "field"}]).encode(),
        json.dumps([{**_VALID_RECORD, "author": [[[[[[[[[[[0]]]]]]]]]]]}]).encode(),
        json.dumps([{**_VALID_RECORD, "author": [False] * 50001}]).encode(),
        json.dumps(
            [{**_VALID_RECORD, "id": str(index)} for index in range(2001)]
        ).encode(),
    ],
)
def test_bibliography_shape_and_resource_limits(bibliography: bytes) -> None:
    with pytest.raises(ConversionError, match="UTF-8 BibTeX or CSL-JSON"):
        read_bibliography(bibliography)


def test_reference_typography_and_links_are_preserved() -> None:
    raw = json.dumps(
        [
            {
                **_VALID_RECORD,
                "id": 13,
                "title": "<i>T & T</i>",
                "URL": "https://example.org/article?a=1&b=2",
                "author": [{"literal": "River"}],
            },
        ]
    ).encode()
    bibliography = read_bibliography(raw)
    assert not bibliography.removed_links
    safe = json.loads(bibliography.csl_json())[0]
    assert safe["id"] == "13"
    assert safe["title"] == "<i>T & T</i>"
    assert safe["URL"] == "https://example.org/article?a=1&b=2"


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("url", "ftp://example.test"),
        ("URL", "mailto:author@example.test"),
        ("URL", "tel:+123456789"),
        ("Url", "https://example.test/with spaces"),
        ("URL", "https://example.test/" + "a" * 8192),
        ("URL", {"value": "URL"}),
        ("dOi", "file:///example/document"),
        ("PmcId", "javascript://example.test"),
        ("pmid", "ftp://example.test/ref"),
        ("isbn", "file:///example/document"),
    ],
)
def test_unsafe_reference_links_are_removed(field: str, value: object) -> None:
    raw = json.dumps([{**_VALID_RECORD, field: value}]).encode()
    bibliography = read_bibliography(raw)
    assert bibliography.removed_links
    assert json.loads(bibliography.csl_json()) == [_VALID_RECORD]


def test_plain_reference_identifiers_and_short_abstracts_are_preserved() -> None:
    item = {
        **_VALID_RECORD,
        "DOI": "10.1234/river",
        "ISBN": "978 1234 56789",
        "PMID": "123456",
        "PMCID": "PMC9876",
        "URL": "www.example.test/river",
        "abstract": "A short abstract.",
    }
    bibliography = read_bibliography(json.dumps([item]).encode())
    assert not bibliography.removed_links
    assert bibliography.records == [item]


def test_long_abstract_is_dropped_before_serializing() -> None:
    raw = json.dumps([{**_VALID_RECORD, "Abstract": "a" * 8193}]).encode()
    assert read_bibliography(raw).records == [_VALID_RECORD]


def test_bibtex_normalization_has_its_own_bound_and_fallback_type() -> None:
    item = {**_VALID_RECORD, "type": ""}
    encoded = json.dumps([item]).encode()
    with pytest.raises(ConversionError, match="UTF-8 BibTeX or CSL-JSON"):
        read_bibliography(encoded)
    assert read_bibliography(
        encoded.ljust(MAX_BIBLIOGRAPHY_BYTES + 1), from_bibtex=True
    ).records == [{**item, "type": "document"}]
    with pytest.raises(ConversionError, match="normalized BibTeX bibliography"):
        read_bibliography(
            encoded.ljust(MAX_NORMALIZED_BIBLIOGRAPHY_BYTES + 1), from_bibtex=True
        )


def test_only_plain_citation_clusters_bind() -> None:
    text = (
        "Text [see @river; -@book, p. 12]. `[@code]` \\[@escaped] "
        "[@link](https://example.org) [@fig:label] [@attr]{.literal} $[@math]$ "
        "[@two @keys].\n"
        "\n> [@quote]\n\n"
        "- [@list]\n\n"
        "| First | Second |\n| --- | --- |\n| [@table] | [@cell] |\n\n"
        "```\n[@fence]\n```\n"
    )
    marked, clusters = mark_citation_clusters(text)
    assert len(clusters) == 5
    assert "[see @river" not in marked
    assert all(
        f"@{key}" in marked
        for key in (
            "code",
            "escaped",
            "link",
            "attr",
            "math",
            "fence",
            "fig:label",
            "two @keys",
        )
    )
    key = next(iter(clusters))
    original = {"t": "Span", "c": [[key, [], []], [{"t": "Space"}]]}
    cited: set[str] = set()
    normalized = bind_citation_clusters(
        [original, {"t": "Str", "c": "@plain"}], clusters, cited, {}
    )
    assert normalized[0]["t"] == "Cite"
    assert normalized[0]["c"][0][1]["citationMode"] == {"t": "SuppressAuthor"}
    assert cited == {"river", "book"}


@pytest.mark.parametrize(("candidate", "count"), [("[@river]", 130), ("[ordinary]", 0)])
def test_cluster_marking_checks_progress_during_parsing(
    mocker: MockerFixture, candidate: str, count: int
) -> None:
    check_progress = mocker.Mock()
    _, clusters = mark_citation_clusters(" ".join([candidate] * 130), check_progress)
    assert len(clusters) == count
    assert check_progress.call_count == 4


def test_only_citeproc_links_are_unlinked() -> None:
    def link(url: str) -> dict:
        return {
            "t": "Link",
            "c": [["", [], []], [{"t": "Str", "c": "label"}], [url, ""]],
        }

    url = "file://example.test/ref"
    original = link(url)
    blocks = [{"t": "Para", "c": [original]}]
    placeholder_classes = ["custom", "references", "csl-bib-body"]
    placeholder = {
        "t": "Div",
        "c": [["refs", placeholder_classes, []], blocks],
    }
    placeholders: dict[str, int] = {}
    bind_citation_clusters([placeholder], {}, set(), placeholders)
    safe = link("https://example.test/reference")
    bibliography_link = link(url)
    blocks.append({"t": "Para", "c": [bibliography_link, safe]})
    citation_link = link(url)
    citation = {"t": "Cite", "c": [[], [citation_link]]}
    outside = link(url)

    assert sanitize_citeproc_links([outside, citation, placeholder], placeholders)
    plain = {"t": "Span", "c": [["", [], []], [{"t": "Str", "c": "label"}]]}
    assert bibliography_link == citation_link == plain
    assert original == outside == link(url)
    assert safe == link("https://example.test/reference")
    assert placeholder_classes == ["custom", "references", "csl-bib-body"]


def test_long_source_key_is_never_reinterpreted_as_a_shorter_key_plus_locator() -> None:
    key = "a" * 128 + "suffix"
    _, clusters = mark_citation_clusters(f"Text [@{key}].")
    assert next(iter(clusters.values())).citations[0].key == key


@pytest.mark.parametrize("style", list(STYLES.glob("*.csl")))
def test_bundled_styles_are_independent_and_attributed(style: Path) -> None:
    content = style.read_bytes()
    assert validate_csl_style(content).kind == "csl"
    assert b"creativecommons.org/licenses/by-sa/3.0/" in content


@pytest.mark.parametrize(
    "extra",
    [
        b'<info><link rel="independent-parent" href="https://example.org/parent.csl"/></info>',
        b'<text href="file:///etc/hosts"/>',
        b'<macro name="loop"><text macro="loop"/></macro>',
        b'<macro name="missing"><text macro="external"/></macro>',
        b'<macro name="a"/><macro name="a"/>',
        b"<macro/>",
        b'<locale xml:base="https://example.org/"/>',
        b'<include xmlns="http://www.w3.org/2001/XInclude" href="https://example.org/csl"/>',
        b"<?local instruction?>",
        b"<choose>" * 35 + b"</choose>" * 35,
        b"<text/>" * 4100,
    ],
)
def test_style_rejects_external_xml_and_unbounded_macro_graphs(extra: bytes) -> None:
    content = _CSL + extra + _LAYOUTS
    with pytest.raises(TemplateValidationError, match="independent CSL"):
        validate_csl_style(content)


@pytest.mark.parametrize(
    "content",
    [
        b"<style",
        b"<!DOCTYPE style [<!ENTITY x SYSTEM 'file:///etc/hosts'>]><style>&x;</style>",
        b"<?xml-stylesheet href='https://example.org/style'?>\n<style/>",
        b"\xff",
        b" " * (256 * 1024 + 1),
    ],
)
def test_style_parser_rejects_invalid_external_or_oversized_xml(content: bytes) -> None:
    with pytest.raises(TemplateValidationError):
        validate_csl_style(content)
