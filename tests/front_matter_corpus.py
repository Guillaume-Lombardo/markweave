"""Documents whose first container line looks like a front matter opener (T233).

Pandoc reads YAML front matter only at the first character of the document.
Each document below starts with a list item or block quote, and Pandoc reads it
as that container, with no metadata. The second element is the type of
Pandoc's first top-level block and the third a text the DOCX output contains.
"""

CONTAINER_LEAD_DOCUMENTS = {
    "dash-item": ("- a--b item\nnext line\n", "BulletList", "a\u2013b item"),
    "star-item": ("* a--b item\nnext line\n", "BulletList", "a\u2013b item"),
    "plus-item": ("+ a--b item\nnext line\n", "BulletList", "a\u2013b item"),
    "tab-item": ("-\ta--b item\nnext line\n", "BulletList", "a\u2013b item"),
    "ordered-item": ("1. a--b item\nnext line\n", "OrderedList", "a\u2013b item"),
    "blockquote": ("> a--b item\nnext line\n", "BlockQuote", "a\u2013b item"),
    "item-in-quote": ("> - a--b item\nnext line\n", "BlockQuote", "a\u2013b item"),
    "quote-in-item": ("- > a--b item\nnext line\n", "BulletList", "a\u2013b item"),
    "nested-items": ("- - a--b item\nnext line\n", "BulletList", "a\u2013b item"),
    "item-dashes": ("- ---- item\nnext line\n", "BulletList", "\u2013\u2013 item"),
    "item-thematic-break": ("- ---\n  title: x\n  ---\n", "BulletList", "title: x"),
    "item-thematic-break-unindented": (
        "- ---\ntitle: x\n---\n",
        "BulletList",
        "title: x",
    ),
    "quote-thematic-break": ("> ---\n> title: x\n> ---\n", "BlockQuote", "title: x"),
}
