import type {
  MarkdownIt as Parser,
  StateCore,
  StateInline,
  Token,
} from "markdown-it";

/**
 * Inline footnote rule and footnote tail for the browser's markdown-it parsers
 * (T232), replacing markdown-it-footnote 4.0.0's `footnote_inline` and
 * `footnote_tail`.
 *
 * The plugin's tail appends each note to the document with
 * `state.tokens = state.tokens.concat(...)`, which copies every token once per
 * note. A space-free run such as `[x][^[x][^…` holds one inline note `^[x]`
 * per repetition, so a 64 KB line took seconds. This tail appends the same
 * tokens in place, in time linear in the token count, like mdit-py-plugins.
 *
 * The plugin's inline rule takes the note id `list.length` but stores the
 * note only after parsing its content, so a note nested in the content, such
 * as `^[a ^[![j](q.png)] b]`, takes the same id and is overwritten with its
 * image. This rule reserves the id before parsing the content, as
 * mdit-py-plugins 0.7.0 does, so the browser keeps every note the service
 * keeps. Every other case reads and emits the plugin's tokens.
 */

const CARET = 0x5e;
const OPEN_BRACKET = 0x5b;
const LABEL_START = 2;

type Note = {
  label?: string;
  count?: number;
  content?: string;
  tokens?: Token[];
};

type FootnoteEnv = { footnotes?: { list?: Note[] } };

/** Read a `^[content]` inline note, reserving its id before its content. */
export function footnoteInlineReserved(
  state: StateInline,
  silent: boolean,
): boolean {
  const maximum = state.posMax;
  const start = state.pos;
  if (start + LABEL_START >= maximum) return false;
  if (state.src.charCodeAt(start) !== CARET) return false;
  if (state.src.charCodeAt(start + 1) !== OPEN_BRACKET) return false;
  const labelStart = start + LABEL_START;
  const labelEnd = state.md.helpers.parseLinkLabel(state, start + 1);
  if (labelEnd < 0) return false;
  if (!silent) {
    const footnotes = ((state.env as FootnoteEnv).footnotes ??= {});
    const list = (footnotes.list ??= []);
    const id = list.length;
    const content = state.src.slice(labelStart, labelEnd);
    const tokens: Token[] = [];
    // Reserve the id before the content allocates nested notes.
    list[id] = { content, tokens };
    state.md.inline.parse(content, state.md, state.env, tokens);
    const token = state.push("footnote_ref", "", 0);
    token.meta = { id };
  }
  state.pos = labelEnd + 1;
  state.posMax = maximum;
  return true;
}

/** Move footnote definitions to a footnote block, appending in place. */
export function footnoteTailLinear(state: StateCore): void {
  const footnotes = (state.env as FootnoteEnv).footnotes;
  if (!footnotes) return;
  let insideRef = false;
  let current: Token[] = [];
  let currentLabel = "";
  const refTokens: Record<string, Token[]> = {};
  state.tokens = state.tokens.filter((token) => {
    if (token.type === "footnote_reference_open") {
      insideRef = true;
      current = [];
      currentLabel = (token.meta as { label: string }).label;
      return false;
    }
    if (token.type === "footnote_reference_close") {
      insideRef = false;
      // Prefix ":" to avoid Object.prototype members.
      refTokens[`:${currentLabel}`] = current;
      return false;
    }
    if (insideRef) current.push(token);
    return !insideRef;
  });
  const list = footnotes.list;
  if (!list) return;
  const output = state.tokens;
  output.push(new state.Token("footnote_block_open", "", 1));
  // Like the plugin, a note without its own tokens reuses the last ones.
  let tokens: Token[] | undefined;
  for (let id = 0; id < list.length; id++) {
    const note = list[id]!;
    const open = new state.Token("footnote_open", "", 1);
    open.meta = { id, label: note.label };
    output.push(open);
    if (note.tokens) {
      const paragraphOpen = new state.Token("paragraph_open", "p", 1);
      paragraphOpen.block = true;
      const inline = new state.Token("inline", "", 0);
      inline.children = note.tokens;
      inline.content = note.content!;
      const paragraphClose = new state.Token("paragraph_close", "p", -1);
      paragraphClose.block = true;
      tokens = [paragraphOpen, inline, paragraphClose];
    } else if (note.label) {
      tokens = refTokens[`:${note.label}`];
    }
    // One push per token: spreading a long note overflows the stack.
    if (tokens) for (const token of tokens) output.push(token);
    const lastParagraph =
      output.at(-1)!.type === "paragraph_close" ? output.pop()! : null;
    const anchors = (note.count ?? 0) > 0 ? note.count! : 1;
    for (let subId = 0; subId < anchors; subId++) {
      const anchor = new state.Token("footnote_anchor", "", 0);
      anchor.meta = { id, subId, label: note.label };
      output.push(anchor);
    }
    if (lastParagraph) output.push(lastParagraph);
    output.push(new state.Token("footnote_close", "", -1));
  }
  output.push(new state.Token("footnote_block_close", "", -1));
}

/** Replace markdown-it-footnote's inline note rule and footnote tail. */
export function linearFootnoteInline(parser: Parser): void {
  parser.inline.ruler.at("footnote_inline", footnoteInlineReserved);
  parser.core.ruler.at("footnote_tail", footnoteTailLinear);
}
