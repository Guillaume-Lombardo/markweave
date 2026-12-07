"""Structural assertions for the archival and tagged PDF corpus."""

import io

from pypdf import PdfReader
from pypdf.generic import ArrayObject, BooleanObject, DictionaryObject, StreamObject

from markweave.conversion.document_options import PdfProfile

PDF_PROFILE_CORPUS = "tests/corpus/pdf/document.md"
PDF_CUSTOM_STYLE = '::: {custom-style="Sound"}\n\nStyled paragraph.\n\n:::\n'


def _structure_roles(node: object) -> set[str]:
    if isinstance(node, ArrayObject):
        return {role for child in node for role in _structure_roles(child.get_object())}
    if isinstance(node, DictionaryObject):
        own_role = {str(node["/S"])} if "/S" in node else set()
        return own_role | _structure_roles(node["/K"]) if "/K" in node else own_role
    return set()


def assert_exported_pdf_profile(content: bytes, profile: PdfProfile) -> None:
    reader = PdfReader(io.BytesIO(content), strict=True)
    if profile is PdfProfile.PDF_A_2B:
        xmp = reader.xmp_metadata
        assert xmp is not None
        assert (xmp.pdfaid_part, xmp.pdfaid_conformance) == ("2", "B")
        intents = reader.root_object["/OutputIntents"]
        assert isinstance(intents, ArrayObject)
        intent = intents[0].get_object()
        assert isinstance(intent, DictionaryObject)
        assert intent["/S"] == "/GTS_PDFA1"
        assert isinstance(intent["/DestOutputProfile"], StreamObject)
    else:
        root = reader.root_object
        mark = root["/MarkInfo"]
        assert isinstance(mark, DictionaryObject)
        marked = mark["/Marked"]
        assert isinstance(marked, BooleanObject) and marked.value is True
        structure = root["/StructTreeRoot"]
        assert isinstance(structure, DictionaryObject)
        role_map = structure.get("/RoleMap", {})
        assert isinstance(role_map, dict)
        roles = {role_map.get(role, role) for role in _structure_roles(structure)}
        assert {"/H1", "/P", "/Table", "/TR", "/TH", "/TD"} <= roles

    fonts = []
    for page in reader.pages:
        resources = page["/Resources"]
        assert isinstance(resources, DictionaryObject)
        page_fonts = resources["/Font"]
        assert isinstance(page_fonts, DictionaryObject)
        for font_reference in page_fonts.values():
            font = font_reference.get_object()
            assert isinstance(font, DictionaryObject)
            if font["/Subtype"] == "/Type0":
                descendants = font["/DescendantFonts"]
                assert isinstance(descendants, ArrayObject)
                fonts.extend(descendants)
            else:
                fonts.append(font)
    assert fonts
    for font_reference in fonts:
        font = font_reference.get_object()
        assert isinstance(font, DictionaryObject)
        descriptor = font["/FontDescriptor"]
        assert isinstance(descriptor, DictionaryObject)
        assert any(
            key in descriptor and isinstance(descriptor[key], StreamObject)
            for key in ("/FontFile", "/FontFile2", "/FontFile3")
        )
