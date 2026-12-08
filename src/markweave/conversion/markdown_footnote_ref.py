"""Linear-time footnote reference rule for every markdown-it parser the service uses.

mdit-py-plugins 0.7.0 reads a footnote reference ``[^label]`` by scanning from
the ``[^`` to the next space, line feed, or ``]``. A ``[`` does not stop that
scan, so every ``[^`` of a space-free run such as ``[^[^[^…`` rescans the rest
of the run. Once a document defines one footnote, the inline parser then takes
quadratic time.

This module replaces the plugin's ``footnote_ref`` rule with a scan that also
stops at an unescaped ``[``. A label can therefore never hold the start of a
later reference, so the scans of a line are disjoint and the parser stays
linear. Pandoc never reads an unescaped ``[`` inside a footnote label either,
so no reference that Pandoc reads as live is lost. Every other case keeps the
plugin's behavior: a space, a line feed, or an empty label rejects the
reference, the first ``]`` ends the label even after a backslash, and the label
must name a definition unless ``always_match`` is set.

A backslash escapes the next character, as in markdown-it's own escape rule, so
``[^a\\[b]`` stays one label. The inline parser consumes ``\\[`` as one escape
token, so it never starts a reference at an escaped ``[`` and the disjoint-scan
argument holds for every start the parser reaches.
"""

from __future__ import annotations

from functools import partial
from typing import Any

from markdown_it import MarkdownIt
from markdown_it.rules_inline import StateInline
from mdit_py_plugins.footnote import footnote_plugin

# The shortest reference is "[^x]".
_SHORTEST_REFERENCE = 3
_LABEL_START = 2


def _label_end(src: str, start: int, maximum: int) -> int | None:
    """Return the offset of the ``]`` that ends the label opened at ``start``."""
    pos = start + _LABEL_START
    escaped = False
    while pos < maximum:
        char = src[pos]
        if char in " \n":
            return None
        if char == "]":
            return pos
        if char == "[" and not escaped:
            return None
        escaped = char == "\\" and not escaped
        pos += 1
    return None


def footnote_ref_linear(
    state: StateInline, silent: bool, *, always_match: bool = False
) -> bool:
    """Read a ``[^label]`` reference in time linear in the label length."""
    maximum = state.posMax
    start = state.pos
    if start + _SHORTEST_REFERENCE > maximum:
        return False
    footnotes = state.env.setdefault("footnotes", {})
    refs: dict[str, int] = footnotes.setdefault("refs", {})
    notes: dict[int, dict[str, Any]] = footnotes.setdefault("list", {})
    if not (always_match or refs):
        return False
    if state.src[start] != "[" or state.src[start + 1] != "^":
        return False
    end = _label_end(state.src, start, maximum)
    if end is None or end == start + _LABEL_START:
        return False
    label = state.src[start + _LABEL_START : end]
    key = ":" + label
    if key not in refs and not always_match:
        return False
    if not silent:
        note_id = refs.get(key, -1)
        if note_id < 0:
            note_id = len(notes)
            notes[note_id] = {"label": label, "count": 0}
            refs[key] = note_id
        sub_id = notes[note_id]["count"]
        notes[note_id]["count"] = sub_id + 1
        token = state.push("footnote_ref", "", 0)
        token.meta = {"id": note_id, "subId": sub_id, "label": label}
    state.pos = end + 1
    state.posMax = maximum
    return True


def linear_footnote_plugin(
    md: MarkdownIt,
    *,
    inline: bool = True,
    move_to_end: bool = True,
    always_match_refs: bool = False,
) -> None:
    """Install mdit-py-plugins' footnotes with the linear reference rule."""
    footnote_plugin(
        md,
        inline=inline,
        move_to_end=move_to_end,
        always_match_refs=always_match_refs,
    )
    md.inline.ruler.at(
        "footnote_ref", partial(footnote_ref_linear, always_match=always_match_refs)
    )
