"""Shared Markdown inputs for the footnote expansion and Pandoc heap tests (T210)."""

# The final-image E2E deployment admits sources up to this many bytes: four
# times its 2,000,000-byte standard decompressed limit.
E2E_FOOTNOTE_EXPANSION_MAX_BYTES = 8_000_000


def repeated_long_note() -> str:
    """Return about 71 KB whose 100 references to one 70 KB note fit the E2E budget.

    The copies add about 6.9 MB, so validation accepts the document, but Pandoc
    3.10.2 needs about 1.15 GB of heap to write it as DOCX.
    """

    words = " ".join(f"word{index % 97}" for index in range(10_000))
    references = "".join(f"Paragraph {index}[^long].\n\n" for index in range(100))
    return f"# Repeated notes\n\n{references}[^long]: {words}\n"
