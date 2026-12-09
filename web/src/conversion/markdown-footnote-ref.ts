import type { MarkdownIt as Parser, StateInline } from "markdown-it";

/**
 * Linear-time footnote reference rule for the browser's markdown-it parsers
 * (T230). It is the browser port of the service's
 * `markweave.conversion.markdown_footnote_ref` (T225).
 *
 * markdown-it-footnote 4.0.0 reads a footnote reference `[^label]` by scanning
 * from the `[^` to the next space, line feed, or `]`. A `[` does not stop that
 * scan, so every `[^` of a space-free run such as `[^[^[^…` rescans the rest of
 * the run. Once a document defines one footnote, the inline parser then takes
 * quadratic time and the tab freezes.
 *
 * This rule replaces the plugin's `footnote_ref` rule with a scan that also
 * stops at an unescaped `[`, as the service does. A label can therefore never
 * hold the start of a later reference, so the scans of a line are disjoint and
 * the parser stays linear. Pandoc never reads an unescaped `[` inside a
 * footnote label either. Every other case keeps the plugin's behavior: a
 * space, a line feed, or an empty label rejects the reference, the first `]`
 * ends the label even after a backslash, and the label must name a definition.
 *
 * A backslash escapes the next character, as in markdown-it's own escape rule,
 * so `[^a\[b]` stays one label. The inline parser consumes `\[` as one escape
 * token, so it never starts a reference at an escaped `[`, and the
 * disjoint-scan argument holds for every start the parser reaches.
 */

const OPEN_BRACKET = 0x5b;
const CARET = 0x5e;
const CLOSE_BRACKET = 0x5d;
const BACKSLASH = 0x5c;
const SPACE = 0x20;
const LINE_FEED = 0x0a;
// The shortest reference is "[^x]".
const SHORTEST_REFERENCE = 3;
const LABEL_START = 2;

type FootnoteEnv = {
  footnotes?: {
    refs?: Record<string, number>;
    list?: { label?: string; count: number }[];
  };
};

/** Return the offset of the `]` that ends the label opened at `start`. */
export function footnoteLabelEnd(
  source: string,
  start: number,
  maximum: number,
): number | undefined {
  let escaped = false;
  for (let position = start + LABEL_START; position < maximum; position++) {
    const code = source.charCodeAt(position);
    if (code === SPACE || code === LINE_FEED) return undefined;
    if (code === CLOSE_BRACKET) return position;
    if (code === OPEN_BRACKET && !escaped) return undefined;
    escaped = code === BACKSLASH && !escaped;
  }
  return undefined;
}

/** Read a `[^label]` reference in time linear in the label length. */
export function footnoteRefLinear(
  state: StateInline,
  silent: boolean,
): boolean {
  const maximum = state.posMax;
  const start = state.pos;
  if (start + SHORTEST_REFERENCE > maximum) return false;
  const footnotes = (state.env as FootnoteEnv).footnotes;
  const refs = footnotes?.refs;
  if (!footnotes || !refs) return false;
  if (state.src.charCodeAt(start) !== OPEN_BRACKET) return false;
  if (state.src.charCodeAt(start + 1) !== CARET) return false;
  const end = footnoteLabelEnd(state.src, start, maximum);
  if (end === undefined || end === start + LABEL_START) return false;
  const label = state.src.slice(start + LABEL_START, end);
  const key = `:${label}`;
  if (typeof refs[key] === "undefined") return false;
  if (!silent) {
    const list = (footnotes.list ??= []);
    let id = refs[key]!;
    if (id < 0) {
      id = list.length;
      list[id] = { label, count: 0 };
      refs[key] = id;
    }
    const subId = list[id]!.count;
    list[id]!.count += 1;
    const token = state.push("footnote_ref", "", 0);
    token.meta = { id, subId, label };
  }
  state.pos = end + 1;
  state.posMax = maximum;
  return true;
}

/** Replace markdown-it-footnote's reference rule with the linear one. */
export function linearFootnoteRef(parser: Parser): void {
  parser.inline.ruler.at("footnote_ref", footnoteRefLinear);
}
