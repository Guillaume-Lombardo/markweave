import type { MarkdownIt as Parser, StateBlock, Token } from "markdown-it";
import { interruptsParagraph, isType7Line } from "./markdown-html";

/**
 * Pandoc block boundaries for the browser's markdown-it parsers (T231).
 *
 * This is the browser port of the service's
 * `markweave.conversion.html_block_boundaries` and of the footnote block rule
 * of `markweave.conversion.markdown_footnotes` (T221). Pandoc and markdown-it
 * read some blocks differently: spaced bullets such as `- - -`, Roman and
 * parenthesized ordered markers, definition lists, footnote labels with
 * spaces, outdented HTML blocks, and lazy continuation lines. The service
 * projects Pandoc's reading to find image references, so the browser does too.
 * The service-generated fixture tests/fixtures/markdown-image-references.json
 * proves parity, including the definition-list port of mdit-py-plugins 0.7.0.
 * Single-letter list markers follow the runtime's Unicode tables, so a letter
 * added in a newer Unicode version than the service's Python may be a marker
 * on one side only.
 *
 * Every rule reads one line, or one marker and its padding, so parsing stays
 * linear in the size of the document.
 */

type BlockRule = (
  state: StateBlock,
  start: number,
  end: number,
  silent: boolean,
) => boolean;

/** Rule state that the definition-list rules share, like mdit-py-plugins. */
type BoundaryState = StateBlock & { ddIndent?: number };

/** Footnote data that markdown-it-footnote keeps in the environment. */
type FootnoteEnvironment = {
  footnotes?: { refs?: Record<string, number> };
  outdentedHtml?: Map<number, number>;
};

const SPACED_BULLET = /[-*][ \t]/y;
const MAX_LIST_PADDING = 4;
const INDENTED_CODE = 4;
// Python's [^\W\d_]: letters and the numeric characters that are not digits.
const ALPHA_OR_ROMAN = String.raw`(?:[\p{L}\p{Nl}\p{No}]|[IVXLCDMivxlcdm]{2,9})`;
const FANCY_MARKER = new RegExp(
  String.raw`(?:\((?<wrapped>[0-9]{1,9}|${ALPHA_OR_ROMAN})\)` +
    String.raw`|(?<bare>${ALPHA_OR_ROMAN})(?<delimiter>[.)]))(?=[ \t\n]|$)`,
  "uy",
);
const ROMAN = /^M{0,8}(?:CM|CD|D?C{0,3})(?:XC|XL|L?X{0,3})(?:IX|IV|V?I{0,3})$/;
const DECIMAL = /^[0-9]+$/;
const LOWERCASE = /^\p{Lowercase}+$/u;
const UPPERCASE = /^\p{Uppercase}+$/u;
// Pandoc bounds a footnote label only by its brackets and line.
const FOOTNOTE_DEFINITION = /\[\^((?:[^[\]\\\n]|\\[^\n])+)\]:/y;
const OUTER_TABS = /^[ \t]+|[ \t]+$/g;

function isCodeBlock(state: StateBlock, line: number): boolean {
  return state.sCount[line]! - state.blkIndent >= INDENTED_CODE;
}

/** Expand tabs to four-column stops from column zero, like Python's. */
function expandedWidth(whitespace: string): number {
  let column = 0;
  for (const character of whitespace)
    column += character === "\t" ? 4 - (column % 4) : 1;
  return column;
}

/**
 * Whether a line can only continue a paragraph lazily, as Pandoc reads it.
 *
 * An outer quote marks its lazy continuation lines with a negative indent.
 * It has already found that no block starts there; markdown-it's paragraph
 * rule skips such lines, but the rules of a nested quote test them again.
 *
 * CommonMark also tests block starts on a line left of a list item relative
 * to the last matched container. Indented code cannot interrupt a paragraph,
 * so Pandoc reads such a line as a lazy continuation. markdown-it measures
 * from the unmatched item instead and lets a quote, an HTML block, or another
 * block interrupt the paragraph.
 */
function lazyLine(state: StateBlock, line: number): boolean {
  const columns = state.sCount[line]!;
  return (
    columns < 0 ||
    (state.listIndent >= 0 &&
      columns < state.blkIndent &&
      columns - state.listIndent >= INDENTED_CODE)
  );
}

function guardLazyLine(rule: BlockRule): BlockRule {
  // Rules run silently only to test whether a block starts and ends the
  // current paragraph, quote line, or list.
  return (state, start, end, silent) =>
    !(silent && lazyLine(state, start)) && rule(state, start, end, silent);
}

function ruleNamed(parser: Parser, name: string): BlockRule {
  const ruler = parser.block.ruler;
  return ruler.__rules__[ruler.__find__(name)]!.fn;
}

/** Give Pandoc's fancy-list rule precedence over spaced bullet breaks. */
function thematicBreak(hr: BlockRule): BlockRule {
  return (state, start, end, silent) => {
    SPACED_BULLET.lastIndex = state.bMarks[start]! + state.tShift[start]!;
    return !SPACED_BULLET.test(state.src) && hr(state, start, end, silent);
  };
}

function listLabel(label: string): boolean {
  const cased = UPPERCASE.test(label) || LOWERCASE.test(label);
  return (
    DECIMAL.test(label) ||
    (cased && ([...label].length === 1 || ROMAN.test(label.toUpperCase())))
  );
}

/**
 * Whether text starts with a list marker that only Pandoc reads: a Roman,
 * alphabetic, or parenthesized ordered list marker. A single-letter marker
 * follows the runtime's Unicode tables; the image-reference parity fixture
 * records where they differ from the service's.
 */
export function fancyListMarker(text: string): boolean {
  FANCY_MARKER.lastIndex = 0;
  const marker = FANCY_MARKER.exec(text);
  return (
    marker !== null && listLabel(marker.groups!.wrapped ?? marker.groups!.bare!)
  );
}

/** Project one of Pandoc's non-CommonMark ordered list items. */
function fancyItem(
  state: StateBlock,
  start: number,
  end: number,
  silent: boolean,
): boolean {
  if (isCodeBlock(state, start)) return false;
  const offset = state.bMarks[start]! + state.tShift[start]!;
  const stop = state.eMarks[start]!;
  FANCY_MARKER.lastIndex = offset;
  const marker = FANCY_MARKER.exec(state.src);
  if (!marker || marker.index + marker[0].length > stop) return false;
  const label = marker.groups!.wrapped ?? marker.groups!.bare!;
  if (!listLabel(label)) return false;
  const decimal = DECIMAL.test(label);
  const upper = UPPERCASE.test(label);
  const afterMarker = marker.index + marker[0].length;
  const content = state.skipSpaces(afterMarker);
  if (marker.groups!.delimiter === "." && upper && content - afterMarker === 1)
    return false;
  if (silent)
    // An outdented marker can end the current item. Within a paragraph, only
    // a nonempty decimal item starting at one can interrupt it.
    return (
      state.sCount[start]! < state.blkIndent ||
      (decimal && Number(label) === 1 && content < stop)
    );

  const item = state.push("list_item_open", "li", 1);
  const map: [number, number] = [start, start + 1];
  item.map = map;
  const { parentType, blkIndent, listIndent } = state;
  const shift = state.tShift[start]!;
  const columns = state.sCount[start]!;
  // Count code points, like the service.
  const markerColumns =
    columns + [...state.src.slice(offset, afterMarker)].length;
  // Expand only the whitespace after the marker at its actual tab stop.
  const tabOffset = (state.bsCount[start]! + markerColumns) % 4;
  const width =
    expandedWidth(
      " ".repeat(tabOffset) + state.src.slice(afterMarker, content),
    ) - tabOffset;
  state.blkIndent =
    markerColumns + (content < stop && width <= MAX_LIST_PADDING ? width : 1);
  state.listIndent = blkIndent;
  state.tShift[start] = content - state.bMarks[start]!;
  state.sCount[start] = markerColumns + width;
  state.parentType = "list";
  try {
    if (content === stop && state.isEmpty(start + 1))
      state.line = Math.min(start + 2, end);
    else state.md.block.tokenize(state, start, end);
  } finally {
    state.tShift[start] = shift;
    state.sCount[start] = columns;
    state.parentType = parentType;
    state.blkIndent = blkIndent;
    state.listIndent = listIndent;
  }
  map[1] = state.line;
  state.push("list_item_close", "li", -1);
  return true;
}

/** Stop a lazy continuation at a standalone HTML block in a parent container. */
function outdentedHtml(
  state: StateBlock,
  start: number,
  _end: number,
  silent: boolean,
): boolean {
  if (!silent || isCodeBlock(state, start)) return false;
  if (
    state.parentType !== "blockquote" &&
    state.sCount[start]! >= state.blkIndent
  )
    return false;
  const offset = state.bMarks[start]! + state.tShift[start]!;
  if (state.src[offset] !== "<") return false;
  const startsBlock =
    interruptsParagraph(state, start) ||
    isType7Line(state.src.slice(offset, state.eMarks[start]));
  const boundaries = (state.env as FootnoteEnvironment).outdentedHtml;
  if (startsBlock && boundaries) boundaries.set(offset, start);
  return startsBlock;
}

/** Keep indented continuations at the definition's actual marker width. */
function definitionListIndent(state: BoundaryState, start: number): boolean {
  if (state.parentType !== "deflist" || state.tokens.at(-1)?.type !== "dd_open")
    return false;
  // The definition rule starts at two columns for ":" and one space. Pandoc
  // uses up to four spaces after the marker, then treats extra padding as code.
  const padding = state.sCount[start]! - state.blkIndent;
  if (padding > 0 && padding < MAX_LIST_PADDING)
    // Leave the body to the following rules. The definition rule restores both.
    state.ddIndent = state.blkIndent = state.sCount[start]!;
  return false;
}

/** Return the position after a `:` or `~` definition marker, or -1. */
function skipDefinitionMarker(state: StateBlock, line: number): number {
  let start = state.bMarks[line]! + state.tShift[line]!;
  const maximum = state.eMarks[line]!;
  if (start >= maximum) return -1;
  const marker = state.src[start++];
  if (marker !== "~" && marker !== ":") return -1;
  const position = state.skipSpaces(start);
  // Require a space after the marker and no empty definition.
  if (start === position || position >= maximum) return -1;
  return start;
}

function markTightParagraphs(state: StateBlock, index: number): void {
  const level = state.level + 2;
  for (let i = index + 2, last = state.tokens.length - 2; i < last; i++) {
    if (
      state.tokens[i]!.level === level &&
      state.tokens[i]!.type === "paragraph_open"
    ) {
      state.tokens[i + 2]!.hidden = true;
      state.tokens[i]!.hidden = true;
      i += 2;
    }
  }
}

/** The definition-list rule of mdit-py-plugins 0.7.0, the service's parser. */
function definitionList(
  state: BoundaryState,
  startLine: number,
  endLine: number,
  silent: boolean,
): boolean {
  if (isCodeBlock(state, startLine)) return false;
  if (silent) {
    // Quirk: validation mode validates a definition only, not a whole list.
    if ((state.ddIndent ?? -1) < 0) return false;
    return skipDefinitionMarker(state, startLine) >= 0;
  }
  let nextLine = startLine + 1;
  if (nextLine >= endLine) return false;
  if (state.isEmpty(nextLine) && ++nextLine >= endLine) return false;
  if (state.sCount[nextLine]! < state.blkIndent) return false;
  let contentStart = skipDefinitionMarker(state, nextLine);
  if (contentStart < 0) return false;

  const listIndex = state.tokens.length;
  let tight = true;
  const list = state.push("dl_open", "dl", 1);
  const listLines: [number, number] = [startLine, 0];
  list.map = listLines;
  let termLine = startLine;
  let definitionLine = nextLine;

  outer: for (;;) {
    let previousEmptyEnd = false;
    state.push("dt_open", "dt", 1).map = [termLine, termLine];
    const term = state.push("inline", "", 0);
    term.map = [termLine, termLine];
    term.content = state
      .getLines(termLine, termLine + 1, state.blkIndent, false)
      .trim();
    term.children = [];
    state.push("dt_close", "dt", -1);

    for (;;) {
      const definition = state.push("dd_open", "dd", 1);
      const itemLines: [number, number] = [nextLine, 0];
      definition.map = itemLines;
      let position = contentStart;
      const maximum = state.eMarks[definitionLine]!;
      let offset =
        state.sCount[definitionLine]! +
        contentStart -
        (state.bMarks[definitionLine]! + state.tShift[definitionLine]!);
      for (; position < maximum; position++) {
        const character = state.src[position];
        if (character === "\t") offset += 4 - (offset % 4);
        else if (character === " ") offset++;
        else break;
      }
      contentStart = position;

      const oldTight = state.tight;
      const oldDefinitionIndent = state.ddIndent;
      const oldIndent = state.blkIndent;
      const oldShift = state.tShift[definitionLine]!;
      const oldColumns = state.sCount[definitionLine]!;
      const oldParentType = state.parentType;
      state.blkIndent = state.ddIndent = state.sCount[definitionLine]! + 2;
      state.tShift[definitionLine] =
        contentStart - state.bMarks[definitionLine]!;
      state.sCount[definitionLine] = offset;
      state.tight = true;
      state.parentType = "deflist";

      state.md.block.tokenize(state, definitionLine, endLine);

      // The list is loose if any definition is loose, or ends with a blank
      // line before another definition.
      if (!state.tight || previousEmptyEnd) tight = false;
      previousEmptyEnd =
        state.line - definitionLine > 1 && state.isEmpty(state.line - 1);

      state.tShift[definitionLine] = oldShift;
      state.sCount[definitionLine] = oldColumns;
      state.tight = oldTight;
      state.parentType = oldParentType;
      state.blkIndent = oldIndent;
      state.ddIndent = oldDefinitionIndent;
      state.push("dd_close", "dd", -1);

      itemLines[1] = nextLine = state.line;
      if (nextLine >= endLine || state.sCount[nextLine]! < state.blkIndent)
        break outer;
      contentStart = skipDefinitionMarker(state, nextLine);
      if (contentStart < 0) break;
      definitionLine = nextLine;
    }

    if (nextLine >= endLine) break;
    termLine = nextLine;
    if (state.isEmpty(termLine)) break;
    if (state.sCount[termLine]! < state.blkIndent) break;
    definitionLine = termLine + 1;
    if (definitionLine >= endLine) break;
    if (state.isEmpty(definitionLine)) definitionLine++;
    if (definitionLine >= endLine) break;
    if (state.sCount[definitionLine]! < state.blkIndent) break;
    contentStart = skipDefinitionMarker(state, definitionLine);
    if (contentStart < 0) break;
  }

  state.push("dl_close", "dl", -1);
  listLines[1] = nextLine;
  state.line = nextLine;
  if (tight) markTightParagraphs(state, listIndex);
  return true;
}

/** Recognize Pandoc footnote definitions, including labels with spaces. */
function footnoteDefinition(stock: BlockRule): BlockRule {
  return (state, start, end, silent) => {
    // Unlike mdit-py-plugins, markdown-it-footnote does not test the indent.
    if (isCodeBlock(state, start)) return false;
    if (stock(state, start, end, silent)) return true;
    const offset = state.bMarks[start]! + state.tShift[start]!;
    FOOTNOTE_DEFINITION.lastIndex = offset;
    const marker = FOOTNOTE_DEFINITION.exec(state.src);
    if (!marker || !marker[1]!.replace(OUTER_TABS, "")) return false;
    if (silent) return true;

    const label = marker[1]!;
    const environment = state.env as FootnoteEnvironment;
    environment.footnotes ??= {};
    environment.footnotes.refs ??= {};
    environment.footnotes.refs[`:${label}`] = -1;
    const opening: Token = state.push("footnote_reference_open", "", 1);
    opening.meta = { label };
    // Keep the body at its original offsets. Pandoc requires four columns
    // on following lines, regardless of the label width.
    const begin = offset + marker[0].length;
    const content = state.skipSpaces(begin);
    const mark = state.bMarks[start]!;
    const shift = state.tShift[start]!;
    const columns = state.sCount[start]!;
    const { parentType, blkIndent } = state;
    state.bMarks[start] = begin;
    state.tShift[start] = content - begin;
    state.blkIndent = blkIndent + 4;
    state.sCount[start] =
      state.blkIndent + expandedWidth(state.src.slice(begin, content));
    state.parentType = "footnote";
    try {
      state.md.block.tokenize(state, start, end);
    } finally {
      state.bMarks[start] = mark;
      state.tShift[start] = shift;
      state.sCount[start] = columns;
      state.parentType = parentType;
      state.blkIndent = blkIndent;
    }
    opening.map = [start, state.line];
    state.push("footnote_reference_close", "", -1);
    return true;
  };
}

/** Let an unquoted definition interrupt a lazy blockquote paragraph. */
export function pandocFootnoteBlocks(parser: Parser): void {
  parser.block.ruler.at(
    "footnote_def",
    footnoteDefinition(ruleNamed(parser, "footnote_def")),
    { alt: ["paragraph", "reference", "blockquote"] },
  );
}

/** Apply Pandoc's block boundaries during image discovery. */
export function pandocBlockBoundaries(parser: Parser): void {
  const ruler = parser.block.ruler;
  ruler.at("hr", thematicBreak(ruleNamed(parser, "hr")), {
    alt: ["paragraph", "reference", "blockquote", "list"],
  });
  ruler.before("list", "pandoc_fancy_item", fancyItem, {
    alt: ["paragraph", "reference", "blockquote"],
  });
  ruler.before("html_block", "pandoc_outdented_html", outdentedHtml, {
    alt: ["paragraph", "blockquote"],
  });
  ruler.before("paragraph", "deflist", definitionList, {
    alt: ["paragraph", "reference", "blockquote"],
  });
  ruler.before("table", "pandoc_definition_indent", definitionListIndent);
  // Guard every rule that can end a paragraph, including those of earlier
  // plugins. Apply this plugin after any other plugin that adds such a rule.
  for (const rule of ruler.__rules__)
    if (rule.alt.length) rule.fn = guardLazyLine(rule.fn);
  ruler.__cache__ = null;
}
