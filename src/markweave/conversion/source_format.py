"""Filename and encoding rules for forward Markdown conversion."""

from codecs import BOM_UTF16_BE, BOM_UTF16_LE, BOM_UTF32_BE, BOM_UTF32_LE

MARKDOWN_SUFFIXES = frozenset({".md", ".markdown", ".mkd"})
INVALID_ENCODING = "Markdown input must be UTF-8 or UTF-16 with a byte-order mark."


def decode_markdown(source: bytes) -> str:
    """Decode only supported encodings, removing any leading BOM."""

    encoding = "utf-8-sig"
    if source.startswith((BOM_UTF32_BE, BOM_UTF32_LE)):
        raise UnicodeError(INVALID_ENCODING)
    if source.startswith((BOM_UTF16_BE, BOM_UTF16_LE)):
        encoding = "utf-16"
    text = strip_byte_order_marks(source.decode(encoding))
    if "\0" in text:
        raise UnicodeError(INVALID_ENCODING)
    return text


def strip_byte_order_marks(text: str) -> str:
    """Remove every leading U+FEFF.

    Pandoc drops one leading byte-order mark and reads the text after it, while
    markdown-it and the footnote scanner keep it as text. Removing them all lets
    every parser see the same first line, front matter and footnote definition.
    """

    return text.lstrip("\ufeff")


def normalize_markdown_source(text: str) -> str:
    """Use CommonMark line endings and character offsets for source edits."""
    text = strip_byte_order_marks(text)
    return text.replace("\r\n", "\n").replace("\r", "\n").replace("\0", "\ufffd")
