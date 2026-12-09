import MarkdownIt, {
  type MarkdownIt as Parser,
  type StateBlock,
  type StateInline,
} from "markdown-it";

/**
 * Linear-time raw HTML rules for the browser's markdown-it parsers (T197).
 *
 * markdown-it matches an opening tag with its `open_tag` regular expression,
 * whose matching time is not bounded by the length of the tag. This module
 * replaces the `html_inline` rule for tags that start with a letter, and the
 * type-7 start condition of the `html_block` rule, with an automaton that
 * follows every state of the same grammar at once. Every other HTML construct
 * keeps markdown-it's own matching. It is the browser port of the service's
 * `markweave.conversion.markdown_html` (T174).
 *
 * The automaton encodes markdown-it 15.0.3's `open_tag`, `close_tag`, and
 * `HTML_SEQUENCES` as they were verified. A test compares them with the
 * installed package, so an update that changes them fails until this module is
 * reviewed again.
 */

// States of the CommonMark open-tag automaton, as bit flags.
const AFTER_VALUE = 1;
const SPACE = 2;
const NAME = 4;
const NAME_SPACE = 8;
const EQUALS = 16;
const UNQUOTED = 32;
const SINGLE = 64;
const DOUBLE = 128;
const SLASH = 256;
const CLOSED = 512;
// Character kinds, as bit flags. A character can have several kinds.
const IS_SPACE = 1;
const IS_NAME_START = 2;
const IS_NAME = 4;
const IS_UNQUOTED = 8;
const IS_EQUALS = 16;
const IS_APOSTROPHE = 32;
const IS_QUOTE = 64;
const IS_SLASH = 128;
const IS_GREATER = 256;
const NOT_APOSTROPHE = 512;
const NOT_QUOTE = 1024;
const CAN_END = AFTER_VALUE | SPACE | NAME | NAME_SPACE | UNQUOTED;
// markdown-it's open_tag: name, then (\s+ name (\s* = \s* value)?)*, \s* /? >.
const OPEN_TAG_MOVES: readonly (readonly [number, number, number])[] = [
  [CAN_END, IS_SPACE, SPACE],
  [NAME | NAME_SPACE, IS_SPACE, NAME_SPACE],
  [SPACE | NAME_SPACE, IS_NAME_START, NAME],
  [NAME, IS_NAME, NAME],
  [NAME | NAME_SPACE, IS_EQUALS, EQUALS],
  [EQUALS, IS_SPACE, EQUALS],
  [EQUALS, IS_APOSTROPHE, SINGLE],
  [EQUALS, IS_QUOTE, DOUBLE],
  [EQUALS | UNQUOTED, IS_UNQUOTED, UNQUOTED],
  [SINGLE, IS_APOSTROPHE, AFTER_VALUE],
  [SINGLE, NOT_APOSTROPHE, SINGLE],
  [DOUBLE, IS_QUOTE, AFTER_VALUE],
  [DOUBLE, NOT_QUOTE, DOUBLE],
  [CAN_END, IS_SLASH, SLASH],
  [CAN_END | SLASH, IS_GREATER, CLOSED],
];
const TAG_NAME = /<[A-Za-z][A-Za-z0-9-]*/y;
// JavaScript's \s without the u flag, as markdown-it's patterns use it.
const WHITESPACE = /^\s$/;
const ATTRIBUTE_NAME_START = /^[A-Za-z_:]$/;
const ATTRIBUTE_NAME_CHARACTER = /^[A-Za-z0-9:._-]$/;
const NOT_UNQUOTED = "\"'=<>`";

/**
 * The CommonMark HTML block names of markdown-it 15.0.3, which its type-6
 * start condition matches before the type-7 condition this module replaces.
 */
export const HTML_BLOCK_NAMES = [
  "address",
  "article",
  "aside",
  "base",
  "basefont",
  "blockquote",
  "body",
  "caption",
  "center",
  "col",
  "colgroup",
  "dd",
  "details",
  "dialog",
  "dir",
  "div",
  "dl",
  "dt",
  "fieldset",
  "figcaption",
  "figure",
  "footer",
  "form",
  "frame",
  "frameset",
  "h1",
  "h2",
  "h3",
  "h4",
  "h5",
  "h6",
  "head",
  "header",
  "hr",
  "html",
  "iframe",
  "legend",
  "li",
  "link",
  "main",
  "menu",
  "menuitem",
  "nav",
  "noframes",
  "ol",
  "optgroup",
  "option",
  "p",
  "param",
  "search",
  "section",
  "summary",
  "table",
  "tbody",
  "td",
  "tfoot",
  "th",
  "thead",
  "title",
  "tr",
  "track",
  "ul",
] as const;
// The earlier markdown-it HTML block start conditions that a line starting
// with "<" and a letter can meet. The others need "<!" or "<?".
const LETTER_BLOCK_STARTS = [
  /^<(script|pre|style|textarea)(?=(\s|>|$))/i,
  new RegExp(`^</?(${HTML_BLOCK_NAMES.join("|")})(?=(\\s|/?>|$))`, "i"),
];
const BLOCK_TERMINATORS = ["paragraph", "reference", "blockquote"];
const TRAILING_SPACE = /^\s*$/;
const LINK_OPEN = /^<a[>\s]/i;

const kinds = new Map<number, number>();
const steps = new Map<number, number>();

function openTagKind(code: number): number {
  let kind = kinds.get(code);
  if (kind !== undefined) return kind;
  const character = String.fromCharCode(code);
  kind =
    (WHITESPACE.test(character) ? IS_SPACE : 0) |
    (ATTRIBUTE_NAME_START.test(character) ? IS_NAME_START : 0) |
    (ATTRIBUTE_NAME_CHARACTER.test(character) ? IS_NAME : 0) |
    (code > 0x20 && !NOT_UNQUOTED.includes(character) ? IS_UNQUOTED : 0) |
    (character === "=" ? IS_EQUALS : 0) |
    (character === "/" ? IS_SLASH : 0) |
    (character === ">" ? IS_GREATER : 0) |
    (character === "'" ? IS_APOSTROPHE : NOT_APOSTROPHE) |
    (character === '"' ? IS_QUOTE : NOT_QUOTE);
  // Code units outside ASCII have few distinct kinds; keep the cache bounded.
  if (code < 0x80 || kinds.size < 4096) kinds.set(code, kind);
  return kind;
}

function openTagStep(states: number, kind: number): number {
  const key = states * 2048 + kind;
  let following = steps.get(key);
  if (following !== undefined) return following;
  following = 0;
  for (const [source, needed, target] of OPEN_TAG_MOVES)
    if (states & source && kind & needed) following |= target;
  steps.set(key, following);
  return following;
}

/**
 * Return where markdown-it's `open_tag` match at `start` ends, if any.
 *
 * Follow every state of the grammar at once, so the work is linear in the
 * length of the candidate. Every successful path agrees on which quotes open
 * and close values, so the first ">" outside a quoted value is the only
 * possible end, which is also the end of the regular expression's match. The
 * text is read as UTF-16 code units, like markdown-it's patterns without the
 * u flag.
 */
export function openTagEnd(text: string, start: number): number | undefined {
  TAG_NAME.lastIndex = start;
  if (!TAG_NAME.test(text)) return undefined;
  let states = AFTER_VALUE;
  for (let index = TAG_NAME.lastIndex; index < text.length; index++) {
    states = openTagStep(states, openTagKind(text.charCodeAt(index)));
    if (states & CLOSED) return index + 1;
    if (!states) return undefined;
  }
  return undefined;
}

function isAsciiLetter(code: number): boolean {
  const lower = code | 0x20;
  return lower >= 0x61 && lower <= 0x7a;
}

function stockRules(): {
  htmlInline: ReturnType<Parser["inline"]["ruler"]["getRules"]>[number];
  htmlBlock: ReturnType<Parser["block"]["ruler"]["getRules"]>[number];
} {
  const stock = new MarkdownIt("commonmark", { html: true });
  stock.inline.ruler.enableOnly("html_inline");
  stock.block.ruler.enableOnly("html_block");
  return {
    htmlInline: stock.inline.ruler.getRules("")[0]!,
    htmlBlock: stock.block.ruler.getRules("")[0]!,
  };
}

const STOCK = stockRules();

/** Run markdown-it's `html_inline` rule with a linear open-tag match. */
export function htmlInlineLinear(state: StateInline, silent: boolean): boolean {
  const { src, pos } = state;
  if (
    !state.md.options.html ||
    src.charCodeAt(pos) !== 0x3c ||
    pos + 2 >= state.posMax ||
    !isAsciiLetter(src.charCodeAt(pos + 1))
  )
    // Closing tags, comments, processing instructions, declarations, and
    // CDATA keep markdown-it's own linear matching.
    return STOCK.htmlInline(state, silent);
  // Like markdown-it, the tag may continue past posMax.
  const end = openTagEnd(src, pos);
  if (end === undefined) return false;
  if (!silent) {
    const token = state.push("html_inline", "", 0);
    token.content = src.slice(pos, end);
    // An opening tag never closes a link; "</a>" stays with markdown-it.
    if (LINK_OPEN.test(token.content)) state.linkLevel++;
  }
  state.pos = end;
  return true;
}

function isType7Start(line: string): boolean {
  // The line starts with "<" and a letter, so only an opening tag can match.
  const end = openTagEnd(line, 0);
  // The line holds no newline, so \s*$ means only spaces remain.
  return end !== undefined && TRAILING_SPACE.test(line.slice(end));
}

// markdown-it's close_tag, which matches in linear time.
const CLOSE_TAG = /^<\/[A-Za-z][A-Za-z0-9-]*\s*>/;

/** Whether a line at a block start is a standalone opening or closing tag. */
export function isType7Line(line: string): boolean {
  if (line.charCodeAt(0) !== 0x3c) return false;
  if (isAsciiLetter(line.charCodeAt(1))) return isType7Start(line);
  const closing = CLOSE_TAG.exec(line);
  return closing !== null && TRAILING_SPACE.test(line.slice(closing[0].length));
}

/**
 * Whether `line` starts an HTML block that can interrupt a paragraph. Only
 * the start conditions before type 7 can interrupt one.
 */
export function interruptsParagraph(state: StateBlock, line: number): boolean {
  if (state.sCount[line]! - state.blkIndent >= 4) return false;
  const pos = state.bMarks[line]! + state.tShift[line]!;
  const text = state.src.slice(pos, state.eMarks[line]);
  if (text.charCodeAt(0) !== 0x3c) return false;
  if (isAsciiLetter(text.charCodeAt(1)))
    return LETTER_BLOCK_STARTS.some((start) => start.test(text));
  // Without a letter after "<", markdown-it's type-7 pattern fails at once and
  // its silent mode answers whether an earlier condition interrupts.
  return STOCK.htmlBlock(state, line, line + 1, true);
}

/** Run markdown-it's `html_block` rule with a linear type-7 start test. */
export function htmlBlockLinear(
  state: StateBlock,
  startLine: number,
  endLine: number,
  silent: boolean,
): boolean {
  const pos = state.bMarks[startLine]! + state.tShift[startLine]!;
  const line = state.src.slice(pos, state.eMarks[startLine]);
  if (
    state.sCount[startLine]! - state.blkIndent >= 4 ||
    !state.md.options.html ||
    line.charCodeAt(0) !== 0x3c ||
    !isAsciiLetter(line.charCodeAt(1)) ||
    LETTER_BLOCK_STARTS.some((start) => start.test(line))
  )
    // markdown-it stops at the first matching condition, before type 7, and
    // its type-7 pattern fails at once without a letter after "<".
    return STOCK.htmlBlock(state, startLine, endLine, silent);
  // A type-7 block cannot interrupt a paragraph.
  if (silent || !isType7Start(line)) return false;
  // A type-7 block ends before the first blank line or outdented line.
  let nextLine = startLine + 1;
  while (nextLine < endLine && state.sCount[nextLine]! >= state.blkIndent) {
    const begin = state.bMarks[nextLine]! + state.tShift[nextLine]!;
    if (begin === state.eMarks[nextLine]) break;
    nextLine++;
  }
  state.line = nextLine;
  const token = state.push("html_block", "", 0);
  token.map = [startLine, nextLine];
  token.content = state.getLines(startLine, nextLine, state.blkIndent, true);
  return true;
}

/** Replace the raw HTML rules of `parser` in place, keeping their enabled state. */
export function linearHtml(parser: Parser): void {
  parser.inline.ruler.at("html_inline", htmlInlineLinear);
  parser.block.ruler.at("html_block", htmlBlockLinear, {
    alt: [...BLOCK_TERMINATORS],
  });
}
