import JSZip from "jszip";
import MarkdownIt, {
  type MarkdownIt as Parser,
  type StateBlock,
  type StateCore,
  type StateInline,
  type Token,
} from "markdown-it";
import footnote from "markdown-it-footnote";
import { isAlias, isMap, isScalar, isSeq, parseDocument } from "yaml";
import {
  pandocBlockBoundaries,
  pandocFootnoteBlocks,
} from "./markdown-block-boundaries";
import { linearFootnoteInline } from "./markdown-footnote-inline";
import { linearFootnoteRef } from "./markdown-footnote-ref";
import { htmlBlockLinear, linearHtml } from "./markdown-html";

/**
 * Client-side packaging of a Markdown file with its referenced local images
 * (T104, specification decision D2). The browser places the selected files into
 * the approved archive layout before upload. The service still applies every
 * archive, path, image, scanning, and limit rule; these checks only give early
 * feedback with the service's stable validation messages.
 *
 * Image references are found with markdown-it, the original of the service's
 * markdown-it-py parser, configured like the service: the CommonMark preset with
 * HTML tokens, every link destination tokenized, footnotes, and the service's
 * front-matter rule. Raw HTML tags are matched in linear time (T197), with the
 * same tokens as markdown-it. Footnote references are read in linear time and
 * end at an unescaped "[", like the service's rule (T230). Inline notes reserve
 * their id before their content and the footnote tail appends notes in linear
 * time, as in mdit-py-plugins (T232). Block boundaries
 * follow Pandoc where markdown-it reads them differently, like the service's
 * rules (T221, T231): spaced bullets, fancy list markers, definition lists,
 * spaced footnote labels, outdented HTML, and lazy continuation lines. YAML
 * metadata scalars are parsed as Markdown like the
 * service does. Intentional difference: the browser's YAML 1.2
 * parser is stricter than the service's PyYAML (for example an unquoted value
 * starting with "![" is an unseparated tag). When it reports errors, image
 * references in the scalars it still recovers, with full YAML semantics, are
 * optional: packaged when the file is selected, never an early error. The client is therefore never
 * stricter than the service and never omits a selected image the service may
 * need; the service stays authoritative. The shared fixture tests/fixtures/markdown-image-references.json
 * proves parity with the service parser.
 */

export const ENTRYPOINT = "document.md";
const MARKDOWN_SUFFIX = /\.(?:md|markdown|mkd)$/i;
export const SUPPORTED_IMAGE_SUFFIXES = new Set([
  ".gif",
  ".jpeg",
  ".jpg",
  ".png",
  ".svg",
  ".webp",
]);

// Stable messages shared with the service's archive and Markdown validation.
export const INVALID_IMAGE_PATH = "Markdown image path is invalid.";
export const ESCAPING_IMAGE_PATH = "Markdown image path escapes the archive.";
export const MISSING_IMAGE = "Markdown image is missing or unapproved.";
export const INVALID_ARCHIVE = "Document archive is invalid.";
export const AMBIGUOUS_ENTRYPOINT =
  "Document archive has no unambiguous Markdown entrypoint.";
export const INVALID_UTF8 =
  "Markdown input must be UTF-8 or UTF-16 with a byte-order mark.";
export const MIXED_ARCHIVE_SELECTION =
  "Choose one ZIP package, or one Markdown file with its images.";

const REMOTE_RESOURCE = /^(?:[a-z][a-z0-9+.-]*(?::|%3a)|\/\/|%2f%2f)/i;
const AMBIGUOUS_ESCAPE = /%(?:2e|2f|5c)/i;
const MAX_URL_DECODE_PASSES = 2;

const DOCUMENT = resourceParser().use(frontMatter);
const METADATA = resourceParser();
const DOCUMENT_SOURCE = htmlSourceParser().use(frontMatter);
const METADATA_SOURCE = htmlSourceParser();
const HTML_IMAGE_ATTRIBUTES = new Set([
  "src",
  "alt",
  "width",
  "height",
  "title",
]);
const HTML_IMAGE_DIMENSION = /^[0-9]+(?:\.[0-9]+)?(?:px|%|cm|mm|in|pt|pc|em)?$/;
const HTML_STRUCTURE_SPAN = "[]{.markweave-html-structure}";
const HTML_CONTAINERS = new Set([
  "p",
  "div",
  "span",
  "center",
  "small",
  "details",
  "summary",
  "figure",
  "figcaption",
  "section",
  "article",
  "aside",
  "header",
  "footer",
  "main",
  "nav",
  "address",
  "blockquote",
  "font",
  "h1",
  "h2",
  "h3",
  "h4",
  "h5",
  "h6",
]);
const ACTIVE_HTML = new Set([
  "script",
  "style",
  "iframe",
  "frame",
  "frameset",
  "object",
  "embed",
  "applet",
  "base",
  "link",
  "meta",
  "form",
  "input",
  "button",
  "select",
  "option",
  "optgroup",
  "textarea",
  "label",
  "fieldset",
  "legend",
  "datalist",
  "output",
  "template",
  "noscript",
  "svg",
  "math",
]);

type HtmlTag = {
  name: string;
  closing: boolean;
  selfClosing: boolean;
  end: number;
  attributes: Map<string, string>;
};

type HtmlSourceToken = {
  start: number;
  end: number;
  scope: number;
  tag?: HtmlTag;
  comment?: true;
};

type HtmlSourceEdit = {
  start: number;
  end: number;
  replacement: string;
  preserveLine: boolean;
};

type PartialTab = [offset: number, residual: number];
type TableRowProjection = { text: string; positions: number[] };
type QuotePrefix = { depth: number; ends: number[] };

type HtmlSourceState = {
  source: string;
  positions: Array<number | undefined>;
  offset: number;
  scope: number;
  nextScope: number;
  lines: number[];
  multilineScopes: Map<number, number>;
  linePrefixes: Map<number, number>;
  lineIndents: Map<number, number>;
  quotePrefixes: Map<number, QuotePrefix>;
  paragraphTabs: WeakMap<Token, Map<number, PartialTab>>;
  markup: HtmlSourceToken[];
  coveredUntil: number;
  commentsExhausted: boolean;
  terminators: Map<string, number>;
  htmlBlockStarts: Set<number>;
  // Standalone HTML block starts that end a lazy continuation, by line.
  outdentedHtml: Map<number, number>;
  rejected: boolean;
};

function resourceParser(): Parser {
  const parser = new MarkdownIt("commonmark", { html: true })
    .use(footnote)
    .use(linearFootnoteRef)
    .use(linearFootnoteInline)
    .use(linearHtml)
    .use(pandocFootnoteBlocks)
    .use(pandocBlockBoundaries);
  // Tokenize every destination so validation, not the parser, decides policy.
  parser.validateLink = () => true;
  return parser;
}

/**
 * The service's front-matter block rule with Pandoc's blank-line exception,
 * recognized only at the first character of the document.
 */
function frontMatter(parser: Parser): void {
  parser.block.ruler.before("table", "front_matter", frontMatterRule, {
    alt: ["paragraph", "reference", "blockquote", "list"],
  });
}

function frontMatterRule(
  state: StateBlock,
  startLine: number,
  endLine: number,
  silent: boolean,
): boolean {
  const marker = "-";
  let start = state.bMarks[startLine]! + state.tShift[startLine]!;
  let maximum = state.eMarks[startLine]!;
  // Front matter opens only at the first character of the document. Inside a
  // first list item or block quote the rule also runs on line 0, but there it
  // would count the container's leading marker as a delimiter dash.
  if (startLine !== 0 || start !== 0 || state.src[0] !== marker) return false;
  if (endLine > 1 && state.isEmpty(1)) return false;
  let position = start + 1;
  while (position <= maximum && position < state.src.length) {
    if (state.src[position] !== marker) break;
    position += 1;
  }
  const markerCount = position - start;
  if (markerCount < 3) return false;
  if (silent) return true;
  let nextLine = startLine;
  let autoClosed = false;
  for (;;) {
    nextLine += 1;
    if (nextLine >= endLine) return false;
    if (state.src.slice(start, maximum) === "...") break;
    start = state.bMarks[nextLine]! + state.tShift[nextLine]!;
    maximum = state.eMarks[nextLine]!;
    if (start < maximum && state.sCount[nextLine]! < state.blkIndent) break;
    if (state.src[start] !== marker) continue;
    if (state.sCount[nextLine]! - state.blkIndent >= 4) continue;
    position = start + 1;
    while (position < maximum) {
      if (state.src[position] !== marker) break;
      position += 1;
    }
    if (position - start < markerCount) continue;
    position = state.skipSpaces(position);
    if (position < maximum) continue;
    autoClosed = true;
    break;
  }
  const oldParent = state.parentType;
  const oldLineMax = state.lineMax;
  state.parentType = "container" as typeof state.parentType;
  state.lineMax = nextLine;
  const token = state.push("front_matter", "", 0);
  token.hidden = true;
  token.markup = marker.repeat(3);
  token.content = state.src.slice(
    state.bMarks[startLine + 1],
    state.eMarks[nextLine - 1],
  );
  token.block = true;
  state.parentType = oldParent;
  state.lineMax = oldLineMax;
  state.line = nextLine + (autoClosed ? 1 : 0);
  token.map = [startLine, state.line];
  return true;
}

function walk(tokens: Token[], all: Token[] = []): Token[] {
  // Push one token at a time: spreading a line's inline tokens as arguments
  // overflows the stack once a line holds a few hundred thousand of them.
  for (const token of tokens) {
    all.push(token);
    if (token.children) walk(token.children, all);
  }
  return all;
}

function imageSources(tokens: Token[]): string[] {
  return tokens
    .filter((token) => token.type === "image")
    .map((token) => String(token.attrGet("src") ?? ""));
}

function htmlSourceParser(): Parser {
  const parser = resourceParser().disable("html_block").enable("table");
  const native = resourceParser();
  const nativeInline = native.inline.ruler;
  for (const name of ["image", "footnote_inline", "link"]) {
    nativeInline.enableOnly(name);
    const rule = nativeInline.getRules("")[0]!;
    parser.inline.ruler.at(name, (state, silent) => {
      if (silent) return rule(state, silent);
      const context = state.env as HtmlSourceState;
      const offset = context.offset;
      const scope = context.scope;
      context.scope = context.nextScope++;
      if (name !== "link") context.offset += state.pos + 2;
      try {
        return rule(state, silent);
      } finally {
        context.offset = offset;
        context.scope = scope;
      }
    });
  }
  for (const name of ["paragraph", "lheading"]) {
    native.block.ruler.enableOnly(name);
    const rule = native.block.ruler.getRules("")[0]!;
    parser.block.ruler.at(name, (state, first, last, silent) => {
      if (!rule(state, first, last, silent)) return false;
      const token = state.tokens.at(-2)!;
      if (token.content.includes("<")) {
        const context = state.env as HtmlSourceState;
        context.paragraphTabs.set(
          token,
          paragraphTabs(state, first, context.lineIndents),
        );
        for (let line = first; line < state.line; line++) {
          if (htmlBlockLinear(state, line, state.line, true))
            context.htmlBlockStarts.add(
              state.bMarks[line]! + state.tShift[line]!,
            );
        }
      }
      return true;
    });
  }
  parser.core.ruler.at("inline", collectHtmlSource);
  parser.inline.ruler.before(
    "html_inline",
    "conversion_html_source",
    readHtmlSource,
  );
  return parser;
}

function paragraphTabs(
  state: StateBlock,
  first: number,
  indents: Map<number, number>,
): Map<number, PartialTab> {
  const tabs = new Map<number, PartialTab>();
  const item = state.tokens.at(-4);
  for (let line = first; line < state.line; line++) {
    const begin = state.bMarks[line]!;
    const end = state.eMarks[line]!;
    // The block state still has the active list and blockquote indentation.
    const logical = state.getLines(line, line + 1, state.blkIndent, false);
    let indent = leadingIndent(logical);
    if (item?.type === "list_item_open" && item.map?.[0] === line) {
      const itemPrefix = state.src.slice(begin, begin + state.tShift[line]!);
      indent += listMarkerIndent(itemPrefix);
    }
    indents.set(line, indent);
    if (!state.src.slice(begin, end).includes("\t")) continue;
    const spaces = Math.min(3, /^ */.exec(logical)![0].length);
    for (let residual = 1; residual <= spaces; residual++) {
      const tab = end - logical.length + residual - 1;
      if (
        tab >= begin &&
        state.src[tab] === "\t" &&
        state.src.slice(tab + 1, end) === logical.slice(residual)
      ) {
        tabs.set(line, [tab, residual]);
        break;
      }
    }
  }
  return tabs;
}

function listMarkerIndent(prefix: string): number {
  const markerEnd = prefix.trimEnd().length;
  if (markerEnd === prefix.length) return 0;
  let column = 0;
  let markerColumn = 0;
  for (let index = 0; index < prefix.length; index++) {
    if (index === markerEnd) markerColumn = column;
    column += prefix[index] === "\t" ? 4 - (column % 4) : 1;
  }
  return Math.max(0, column - markerColumn - 1);
}

function sourceColumns(
  line: string,
  fragment: string,
  minimum: number,
  partial: PartialTab | undefined,
): number[] {
  const column = line.indexOf(fragment, minimum);
  if (column >= 0)
    return Array.from(
      { length: fragment.length },
      (_, index) => column + index,
    );
  if (partial) {
    const [tab, residual] = partial;
    if (
      fragment.startsWith(" ".repeat(residual)) &&
      line.startsWith(fragment.slice(residual), tab + 1)
    )
      return Array.from({ length: fragment.length }, (_, index) =>
        index < residual ? tab : tab + 1 + index - residual,
      );
  }
  return [];
}

function tableRowProjection(line: string): TableRowProjection {
  // Markdown-it removes pipe escapes from each inline cell token. Share the
  // normalized source and column offsets across the row.
  const positions: number[] = [];
  for (let column = 0; column < line.length; column++)
    if (line[column] !== "\\" || line[column + 1] !== "|")
      positions.push(column);
  return { text: line.replace(/\\(?=\|)/g, ""), positions };
}

function tableColumns(
  projection: TableRowProjection,
  fragment: string,
  minimum: number,
): number[] {
  const { text, positions } = projection;
  const prior = sourceLine(positions, minimum);
  const column = text.indexOf(
    fragment,
    positions[prior]! < minimum ? prior + 1 : prior,
  );
  return column < 0 ? [] : positions.slice(column, column + fragment.length);
}

function quotePrefixes(
  tokens: Token[],
  lines: string[],
  offsets: number[],
): Map<number, QuotePrefix> {
  const depthChanges = new Map<number, number>();
  for (const token of tokens) {
    if (token.type !== "blockquote_open" || !token.map) continue;
    const [first, last] = token.map;
    depthChanges.set(first, (depthChanges.get(first) ?? 0) + 1);
    depthChanges.set(last, (depthChanges.get(last) ?? 0) - 1);
  }
  const prefixes = new Map<number, QuotePrefix>();
  if (!depthChanges.size) return prefixes;
  const quote = /[ \t]*>[ \t]?/y;
  let depth = 0;
  for (const [index, line] of lines.entries()) {
    depth += depthChanges.get(index) ?? 0;
    let column = 0;
    const ends = [];
    for (let level = 0; level < depth; level++) {
      quote.lastIndex = column;
      if (!quote.exec(line)) break;
      column = quote.lastIndex;
      ends.push(offsets[index]! + column);
    }
    if (depth) prefixes.set(offsets[index]!, { depth, ends });
  }
  return prefixes;
}

function collectHtmlSource(state: StateCore): void {
  const context = state.env as HtmlSourceState;
  context.source = state.src;
  const lines = state.src.split("\n");
  const offsets = [0];
  for (const line of lines) offsets.push(offsets.at(-1)! + line.length + 1);
  context.lines = offsets;
  context.quotePrefixes = quotePrefixes(state.tokens, lines, offsets);
  const columns = new Map<number, number>();
  context.nextScope = state.tokens.length;
  let tableRow: Token["map"] = null;
  let projection: TableRowProjection | undefined;
  for (const [scope, token] of state.tokens.entries()) {
    if (token.type === "tr_open") tableRow = token.map;
    if (token.type === "tr_close") {
      tableRow = null;
      projection = undefined;
    }
    const sourceMap = token.map ?? tableRow;
    if (
      token.type !== "inline" ||
      !sourceMap ||
      (!token.content.includes("<") && !token.content.includes("-->"))
    )
      continue;
    const first = sourceMap[0];
    // The definition-list rule maps the whole term to its start line.
    const last = Math.max(sourceMap[1], first + 1);
    const partialTabs = context.paragraphTabs.get(token);
    context.scope = scope;
    context.terminators.clear();
    context.offset = 0;
    context.positions = [];
    const fragments = token.content.split("\n");
    if (fragments.length > 1)
      context.multilineScopes.set(scope, offsets[last] ?? state.src.length);
    fragments.forEach((fragment, localLine) => {
      const index = first + localLine;
      if (localLine)
        context.positions.push(index < last ? offsets[index]! - 1 : undefined);
      const tab = partialTabs?.get(index);
      const partial: PartialTab | undefined =
        tab === undefined ? undefined : [tab[0] - offsets[index]!, tab[1]];
      const minimum = columns.get(index) ?? 0;
      let positions: number[] = [];
      if (tableRow && index < last) {
        projection ??= tableRowProjection(lines[index]!);
        positions = tableColumns(projection, fragment, minimum);
      } else if (index < last) {
        positions = sourceColumns(lines[index]!, fragment, minimum, partial);
      }
      if (positions.length) {
        for (const position of positions)
          context.positions.push(offsets[index]! + position);
        if (!context.linePrefixes.has(offsets[index]!))
          context.linePrefixes.set(
            offsets[index]!,
            offsets[index]! + positions[0]!,
          );
        columns.set(index, positions.at(-1)! + 1);
      } else {
        for (let column = 0; column < fragment.length; column++)
          context.positions.push(undefined);
      }
    });
    state.md.inline.parse(token.content, state.md, state.env, []);
  }
}

function readHtmlSource(state: StateInline, silent: boolean): boolean {
  if (
    silent ||
    state.src[state.pos] !== "<" ||
    !/[A-Za-z/!?]/.test(state.src[state.pos + 1] ?? "")
  )
    return false;
  const context = state.env as HtmlSourceState;
  const start = context.positions[context.offset + state.pos];
  if (start === undefined) return false;
  let end = context.coveredUntil;
  if (start >= end) {
    const source = context.source;
    if (source.startsWith("<!--", start)) {
      const close = context.commentsExhausted
        ? -1
        : source.indexOf("-->", start + 4);
      if (close < 0) context.commentsExhausted = true;
      end = close < 0 ? start + 4 : close + 3;
      context.markup.push({
        start,
        end,
        scope: context.scope,
        comment: close >= 0 || undefined,
      });
    } else {
      // Read the same inline block as the service, without quote markers
      // or a greater-than sign from a later Markdown block.
      const tag = parseHtmlTag(state.src, state.pos);
      const tagEnd = tag
        ? context.positions[context.offset + tag.end - 1]
        : undefined;
      end = tagEnd === undefined ? start + 1 : tagEnd + 1;
      if (tag && tagEnd !== undefined) {
        if (
          ACTIVE_HTML.has(tag.name) ||
          [...tag.attributes.keys()].some(
            (name) =>
              name.startsWith("on") ||
              name === "srcdoc" ||
              name === "formaction",
          )
        )
          context.rejected = true;
        context.markup.push({ start, end, tag, scope: context.scope });
      } else {
        const declaration = activeDeclaration(state);
        if (!declaration && brokenAngleDestination(state)) {
          const ending = /<\/?([A-Za-z][A-Za-z0-9:-]*)/y;
          ending.lastIndex = state.pos;
          const name = ending.exec(state.src)?.[1]?.toLowerCase();
          if (!name || !ACTIVE_HTML.has(name)) return false;
        }
        if (
          declaration &&
          ((source.startsWith("<?>", start) &&
            context.htmlBlockStarts.has(start)) ||
            hasActiveDeclarationEnd(state, context, declaration))
        )
          context.rejected = true;
        context.markup.push({ start, end, scope: context.scope });
      }
    }
    context.coveredUntil = end;
  }
  const position = state.pos;
  do {
    state.pos++;
  } while (
    state.pos < state.posMax &&
    (context.positions[context.offset + state.pos] ?? -1) < end
  );
  state.push("html_inline", "", 0).content = state.src.slice(
    position,
    state.pos,
  );
  return true;
}

function brokenAngleDestination(state: StateInline): boolean {
  let cursor = state.pos;
  while (cursor && /\s/.test(state.src[cursor - 1]!)) cursor--;
  const prefix = state.src.slice(Math.max(0, cursor - 2), cursor);
  return prefix === "](" || prefix === "]:";
}

function activeDeclaration(state: StateInline): RegExpExecArray | null {
  const declaration = /<\?|<!\s*(?:(doctype)\b|(\[cdata\[))/iy;
  declaration.lastIndex = state.pos;
  return declaration.exec(state.src);
}

function hasActiveDeclarationEnd(
  state: StateInline,
  context: HtmlSourceState,
  match: RegExpExecArray,
): boolean {
  const terminator = match[1] ? ">" : match[2] ? "]]>" : "?>";
  const key = `${context.offset}:${terminator}`;
  let end = context.terminators.get(key) ?? 0;
  const start = match.index + match[0].length;
  if (end !== -1 && end < start) {
    end = state.src.indexOf(terminator, start);
    context.terminators.set(key, end);
  }
  return end !== -1;
}

function parseHtmlTag(source: string, offset: number): HtmlTag | undefined {
  // Read attributes as text. No document nodes are created and no URL is loaded.
  const beginning = /<\/?([A-Za-z][A-Za-z0-9:-]*)/y;
  const attribute =
    /\s+([^\s"'<>/=\x60]+)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'<>\x60=]+)))?/gy;
  const ending = /\s*(\/?)>/y;
  beginning.lastIndex = offset;
  const head = beginning.exec(source);
  if (!head) return undefined;
  attribute.lastIndex = beginning.lastIndex;
  const attributes = new Map<string, string>();
  let duplicate = false;
  while (true) {
    const start = attribute.lastIndex;
    const match = attribute.exec(source);
    if (!match) {
      ending.lastIndex = start;
      const tail = ending.exec(source);
      if (!tail || duplicate) return undefined;
      const closing = source[offset + 1] === "/";
      if (closing && (attributes.size || tail[1])) return undefined;
      return {
        name: head[1]!.toLowerCase(),
        closing,
        selfClosing: Boolean(tail[1]),
        end: ending.lastIndex,
        attributes,
      };
    }
    const name = match[1]!.toLowerCase();
    duplicate ||= attributes.has(name);
    attributes.set(name, match[2] ?? match[3] ?? match[4] ?? "");
  }
}

function htmlImageMarkdown(tag: HtmlTag): string | undefined {
  if (
    tag.closing ||
    [...tag.attributes.keys()].some((name) => !HTML_IMAGE_ATTRIBUTES.has(name))
  )
    return undefined;
  // Decode the entity spellings alone in HTML text context, which also handles
  // legacy names without a semicolon. Attribute markup never reaches the DOM.
  const decoder = document.createElement("textarea");
  const value = (name: string) =>
    tag.attributes
      .get(name)
      ?.replace(
        /&(?:#[xX][0-9a-fA-F]+|#[0-9]+|[a-zA-Z][a-zA-Z0-9]*);?/g,
        (entity) => {
          if (discardedNumericReference(entity)) return "";
          decoder.innerHTML = entity;
          return decoder.textContent ?? entity;
        },
      );
  for (const dimension of ["width", "height"]) {
    const size = value(dimension);
    if (size !== undefined && !HTML_IMAGE_DIMENSION.test(size))
      return undefined;
  }
  const src = value("src");
  if (!src) return undefined;
  for (const character of src) {
    const code = character.charCodeAt(0);
    if (code < 32 || code === 127) return undefined;
  }
  const destination = DOCUMENT.normalizeLink(
    src.replace(
      /[()|]/g,
      (character) => `%${character.charCodeAt(0).toString(16).toUpperCase()}`,
    ),
  ).replaceAll("&", "&amp;");
  return `![](${destination})`;
}

function discardedNumericReference(entity: string): boolean {
  const numeric = entity.match(/^&#(?:[xX]([0-9a-fA-F]+)|(\d+));?$/);
  if (!numeric) return false;
  const code = numeric[1]
    ? Number.parseInt(numeric[1], 16)
    : Number.parseInt(numeric[2]!, 10);
  // Python's html.unescape drops these controls and Unicode noncharacters.
  return (
    (code >= 1 && code <= 8) ||
    code === 11 ||
    (code >= 14 && code <= 31) ||
    code === 127 ||
    (code >= 0xfdd0 && code <= 0xfdef) ||
    (code <= 0x10ffff && (code & 0xffff) >= 0xfffe)
  );
}

function removeHtmlComment(
  token: HtmlSourceToken,
  context: HtmlSourceState,
): string {
  const { source } = context;
  const paragraphEnd = context.multilineScopes.get(token.scope) ?? 0;
  const comment = source.slice(token.start, token.end);
  if (!comment.includes("\n")) return "";
  if (token.end <= paragraphEnd) return HTML_STRUCTURE_SPAN;
  // Keep the closing line in its original list or quote when the comment
  // spans paragraphs and leaves a Markdown continuation on that line.
  const lineStarts = [...comment.matchAll(/\n/g)].map(
    (match) => token.start + match.index + 1,
  );
  const openingLine = context.lines[sourceLine(context.lines, token.start)]!;
  const openingPrefix = context.linePrefixes.get(openingLine) ?? openingLine;
  const leading =
    paragraphEnd || source.slice(openingLine, openingPrefix).trim()
      ? HTML_STRUCTURE_SPAN
      : "";
  const line = lineStarts.pop()!;
  const quoteDepth = context.quotePrefixes.get(openingLine)?.depth ?? 0;
  const quoteEnd = commentQuoteEnd(context, line, quoteDepth);
  const prefix = context.linePrefixes.get(line);
  let trailing = source.slice(line, quoteEnd);
  if (prefix !== undefined && prefix <= token.end - "-->".length)
    trailing +=
      /^[ \t]*/.exec(source.slice(quoteEnd, prefix))![0] + HTML_STRUCTURE_SPAN;
  const inside = lineStarts
    .map(
      (start) =>
        "\n" + source.slice(start, commentQuoteEnd(context, start, quoteDepth)),
    )
    .join("");
  return leading + inside + "\n" + trailing;
}

function sourceLine(lines: number[], offset: number): number {
  let low = 0;
  let high = lines.length;
  while (low + 1 < high) {
    const middle = Math.floor((low + high) / 2);
    if (lines[middle]! <= offset) low = middle;
    else high = middle;
  }
  return low;
}

function keepEmptiedLines(
  context: HtmlSourceState,
  edits: HtmlSourceEdit[],
): void {
  const byLine = new Map<number, { edits: HtmlSourceEdit[]; end: number }>();
  const { source, lines } = context;
  keepCodeBoundaries(source, edits);
  let joinedLine = -1;
  let physicalLine = -1;
  for (const edit of edits) {
    const line = sourceLine(lines, edit.start);
    if (line !== physicalLine) joinedLine = line;
    physicalLine = sourceLine(lines, edit.end - 1);
    if (edit.replacement.includes("\n")) {
      joinedLine = physicalLine;
      continue;
    }
    if (!byLine.has(joinedLine)) byLine.set(joinedLine, { edits: [], end: 0 });
    const bucket = byLine.get(joinedLine)!;
    bucket.edits.push(edit);
    bucket.end = lines[physicalLine + 1]!;
  }
  for (const [line, { edits: lineEdits, end }] of byLine) {
    const lineStart = lines[line]!;
    const prefix = context.linePrefixes.get(lineStart) ?? lineStart;
    const hasMargin = Boolean(source.slice(lineStart, prefix).trim());
    const anchor = lineEdits.find((edit) => !edit.replacement);
    if (!anchor) continue;
    let cursor = prefix;
    let indent = context.lineIndents.get(line) ?? 0;
    let removed = false;
    const hasContent = lineEdits.some((edit) => {
      const gap = source.slice(cursor, edit.start);
      indent += leadingIndent(gap);
      if (gap.trim() || edit.replacement.trim()) return true;
      cursor = edit.end;
      removed = true;
      return false;
    });
    const remaining = source.slice(cursor, end);
    const empty = !hasContent && !remaining.trim();
    if (!hasContent) indent += leadingIndent(remaining);
    if (
      (empty && (hasMargin || anchor.preserveLine)) ||
      (!empty && removed && indent >= 4)
    )
      anchor.replacement = HTML_STRUCTURE_SPAN;
  }
}

function leadingIndent(source: string): number {
  const margin = /^[ \t]*/.exec(source)![0];
  return margin.includes("\t") ? 4 : margin.length;
}

function keepCodeBoundaries(source: string, edits: HtmlSourceEdit[]): void {
  let anchor: HtmlSourceEdit | undefined;
  let boundary = -1;
  for (const edit of edits) {
    if (edit.replacement) {
      anchor = undefined;
      boundary = -1;
      continue;
    }
    if (edit.start !== boundary)
      anchor = source[edit.start - 1] === "`" ? edit : undefined;
    boundary = edit.end;
    if (anchor && source[edit.end] === "`") {
      anchor.replacement = HTML_STRUCTURE_SPAN;
      anchor = undefined;
    }
  }
}

function tagOrAutolinkAfterAngle(source: string, angle: number): boolean {
  if (
    parseHtmlTag(source, angle) ||
    source.startsWith("<!", angle) ||
    source.startsWith("<?", angle)
  )
    return true;
  const destination = /[^<>\s]+(?=>)/y;
  destination.lastIndex = angle + 1;
  const match = destination.exec(source);
  return Boolean(
    match &&
    /[@:]/.test(match[0]) &&
    DOCUMENT.parseInline(`<${match[0]}>`, {})[0]?.children?.some(
      (token) => token.type === "link_open" && token.markup === "autolink",
    ),
  );
}

function isEscaped(source: string, offset: number): boolean {
  let start = offset;
  while (source[start - 1] === "\\") start--;
  return (offset - start) % 2 === 1;
}

function commentQuoteEnd(
  context: HtmlSourceState,
  line: number,
  quoteDepth: number,
): number {
  const ends = context.quotePrefixes.get(line)?.ends ?? [];
  return ends[Math.min(ends.length, quoteDepth) - 1] ?? line;
}

function normalizeImageMarkup(markdown: string, parser: Parser): string {
  if (!markdown.includes("<")) return markdown;
  const source = markdown.replace(/\r\n?/g, "\n").replaceAll("\0", "\ufffd");
  const context: HtmlSourceState = {
    source,
    positions: [],
    offset: 0,
    scope: 0,
    nextScope: 0,
    lines: [],
    multilineScopes: new Map(),
    linePrefixes: new Map(),
    lineIndents: new Map(),
    quotePrefixes: new Map(),
    paragraphTabs: new WeakMap(),
    markup: [],
    coveredUntil: 0,
    commentsExhausted: false,
    terminators: new Map(),
    htmlBlockStarts: new Set(),
    outdentedHtml: new Map(),
    rejected: false,
  };
  parser.parse(source, context);
  if (
    context.rejected ||
    (!context.markup.length && !context.htmlBlockStarts.size)
  )
    return markdown;
  const codePairs = new Map<number, number>();
  const closings = new Map<string, number>();
  for (let index = context.markup.length - 1; index >= 0; index--) {
    const { scope, tag } = context.markup[index]!;
    if (!tag || (tag.name !== "code" && tag.name !== "kbd")) continue;
    const key = `${scope}:${tag.name}`;
    if (tag.closing) closings.set(key, index);
    else if (!tag.attributes.size && !tag.selfClosing && closings.has(key))
      codePairs.set(index, closings.get(key)!);
  }

  let skipUntil = -1;
  const edits: HtmlSourceEdit[] = [];
  for (const [index, token] of context.markup.entries()) {
    if (index <= skipUntil) continue;
    let end = token.end;
    let replacement = "";
    if (codePairs.has(index)) {
      skipUntil = codePairs.get(index)!;
      end = context.markup[skipUntil]!.end;
      replacement = HTML_STRUCTURE_SPAN;
    } else if (token.comment) {
      replacement = removeHtmlComment(token, context);
    } else if (token.tag?.name === "img") {
      replacement =
        htmlImageMarkdown(token.tag) ??
        source.slice(token.start, token.end).replaceAll("<", "&lt;");
    } else if (!token.tag || !HTML_CONTAINERS.has(token.tag.name)) {
      replacement = source
        .slice(token.start, token.end)
        .replaceAll("<", "&lt;");
    }
    edits.push({
      start: token.start,
      end,
      replacement,
      preserveLine: context.multilineScopes.has(token.scope),
    });
  }
  keepEmptiedLines(context, edits);
  return applyHtmlSourceEdits(
    source,
    escapeUnusedBlockStarts(context, separateOutdentedHtml(context, edits)),
  );
}

function separateOutdentedHtml(
  context: HtmlSourceState,
  edits: HtmlSourceEdit[],
): HtmlSourceEdit[] {
  // Removing a block start would let its line rejoin the prior paragraph
  // lazily. Preserve the separation with a blank in the same outer container.
  if (!context.outdentedHtml.size) return edits;
  const edited = new Set(edits.map((edit) => edit.start));
  const blanks: HtmlSourceEdit[] = [];
  for (const token of context.markup) {
    const line = context.outdentedHtml.get(token.start);
    if (
      line !== undefined &&
      edited.has(token.start) &&
      (token.tag !== undefined || token.comment)
    ) {
      const begin = context.lines[line]!;
      blanks.push({
        start: begin,
        end: begin,
        replacement: context.source.slice(begin, token.start) + "\n",
        preserveLine: true,
      });
    }
  }
  // Order like the service: by start, then an insertion before an edit.
  return [...edits, ...blanks].sort(
    (left, right) => left.start - right.start || left.end - right.end,
  );
}

function escapeUnusedBlockStarts(
  context: HtmlSourceState,
  edits: HtmlSourceEdit[],
): HtmlSourceEdit[] {
  // The image parser enables HTML blocks. Their start can be inside an
  // inline code span in the source parser, which leaves it unedited.
  const result: HtmlSourceEdit[] = [];
  let index = 0;
  for (const start of context.htmlBlockStarts) {
    while (index < edits.length && edits[index]!.end <= start)
      result.push(edits[index++]!);
    if (index === edits.length || start < edits[index]!.start)
      result.push({
        start,
        end: start + 1,
        replacement: "&lt;",
        preserveLine: true,
      });
  }
  return result.concat(edits.slice(index));
}

function applyHtmlSourceEdits(source: string, edits: HtmlSourceEdit[]): string {
  let cursor = 0;
  let length = 0;
  const chunks: string[] = [];
  const angles: number[] = [];
  for (const edit of edits) {
    const gap = source.slice(cursor, edit.start);
    const angle = gap.lastIndexOf("<");
    if (angle >= 0 && /^[^<>\s]*$/.test(gap.slice(angle + 1)))
      angles.push(length + angle);
    chunks.push(gap, edit.replacement);
    length += gap.length + edit.replacement.length;
    cursor = edit.end;
  }
  chunks.push(source.slice(cursor));
  const result = chunks.join("");
  cursor = 0;
  chunks.length = 0;
  for (const angle of angles) {
    if (tagOrAutolinkAfterAngle(result, angle) && !isEscaped(result, angle)) {
      chunks.push(result.slice(cursor, angle), "&lt;");
      cursor = angle + 1;
    }
  }
  chunks.push(result.slice(cursor));
  return chunks.join("");
}

/**
 * Yield YAML scalar values in the service's traversal order. Like PyYAML's
 * compose, this reads the node graph without constructing tagged values, keeps
 * duplicate keys, and visits an aliased node once. When the parser reports
 * errors, the recovered nodes still carry real YAML scalar semantics (block,
 * folded, quoted, escaped), but the result is marked incomplete.
 */
function metadataScalars(metadata: string): {
  scalars: string[];
  complete: boolean;
} {
  const document = parseDocument(metadata, { uniqueKeys: false });
  const scalars: string[] = [];
  const pending: unknown[] = [document.contents];
  const seen = new Set<unknown>();
  while (pending.length) {
    let node = pending.pop();
    if (isAlias(node)) node = node.resolve(document);
    if (!node || seen.has(node)) continue;
    seen.add(node);
    if (isScalar(node)) {
      if (typeof node.value === "string") scalars.push(node.value);
    } else if (isSeq(node)) {
      pending.push(...node.items);
    } else if (isMap(node)) {
      for (const pair of node.items) pending.push(pair.key, pair.value);
    }
  }
  return { scalars, complete: document.errors.length === 0 };
}

export class PackageError extends Error {
  readonly code = "validation";
}

export type SelectedFile = { file: File; path: string };

export type PreparedSource = {
  file: File;
  imageCount: number;
  markdownName?: string;
};

/**
 * Return every image src the service validates, in the service's order: body
 * images first, then images in YAML metadata scalars.
 */
export function imageDestinations(markdown: string): string[] {
  return imageReferences(markdown).required;
}

/**
 * Split references into those the service certainly validates (`required`)
 * and best-effort candidates (`optional`). Optional references come only from
 * metadata in which the browser's YAML parser reports errors although the
 * service may accept it: they are packaged when present, never block upload.
 */
export function imageReferences(markdown: string): {
  required: string[];
  optional: string[];
} {
  const tokens = walk(
    DOCUMENT.parse(normalizeImageMarkup(markdown, DOCUMENT_SOURCE), {}),
  );
  const required = imageSources(tokens);
  const optional: string[] = [];
  for (const token of tokens) {
    if (token.type !== "front_matter") continue;
    const { scalars, complete } = metadataScalars(token.content);
    for (const scalar of scalars)
      (complete ? required : optional).push(
        ...imageSources(
          walk(
            METADATA.parse(normalizeImageMarkup(scalar, METADATA_SOURCE), {}),
          ),
        ),
      );
  }
  return { required, optional };
}

/**
 * Resolve one destination from the archive-root entrypoint. Remote destinations
 * return undefined. The client never fetches these destinations.
 */
export function resolveImagePath(destination: string): string | undefined {
  if (isRemote(destination)) return undefined;
  const path = destination.split(/[?#]/, 1)[0]!;
  if (AMBIGUOUS_ESCAPE.test(path)) throw new PackageError(INVALID_IMAGE_PATH);
  const decoded = percentDecode(path, true);
  if (
    decoded === undefined ||
    percentDecode(decoded, false) !== decoded ||
    !decoded ||
    decoded.includes("\0") ||
    decoded.includes("\\") ||
    decoded.startsWith("/") ||
    decoded.includes("?") ||
    decoded.includes("#")
  )
    throw new PackageError(INVALID_IMAGE_PATH);
  const parts = decoded.split("/").filter((part) => part !== "");
  if (parts[0]?.includes(":")) throw new PackageError(INVALID_IMAGE_PATH);
  const resolved: string[] = [];
  for (const part of parts) {
    if (part === ".") continue;
    if (part === "..") {
      if (resolved.length === 0) throw new PackageError(ESCAPING_IMAGE_PATH);
      resolved.pop();
      continue;
    }
    resolved.push(part);
  }
  if (resolved.length === 0) throw new PackageError(MISSING_IMAGE);
  return resolved.join("/");
}

/**
 * Turn a browser selection into one upload. A single file is returned
 * unchanged. Several files, or a folder, are packaged when the selected
 * Markdown references local images.
 */
export async function prepareSelection(
  entries: SelectedFile[],
): Promise<PreparedSource> {
  if (entries.length === 1) return { file: entries[0]!.file, imageCount: 0 };
  const selection = rootedSelection(entries);
  if (selection.some((entry) => hasSuffix(entry.path, ".zip")))
    throw new PackageError(MIXED_ARCHIVE_SELECTION);
  const markdown =
    selection.find((entry) => entry.path === ENTRYPOINT) ??
    soleMarkdown(selection);
  const markdownBytes = new Uint8Array(await markdown.file.arrayBuffer());
  let text: string;
  try {
    text = decodeMarkdown(markdownBytes);
  } catch {
    throw new PackageError(INVALID_UTF8);
  }
  const markdownDirectory = markdown.path.split("/").slice(0, -1);
  const scoped = new Map<string, File>();
  for (const entry of selection) {
    const parts = entry.path.split("/");
    if (
      entry !== markdown &&
      markdownDirectory.every((part, index) => parts[index] === part)
    )
      scoped.set(parts.slice(markdownDirectory.length).join("/"), entry.file);
  }
  const flat = [...scoped.keys()].every((path) => !path.includes("/"));
  const images = new Map<string, File>();
  const keys = new Set<string>();
  const references = imageReferences(text);
  const add = (destination: string, required: boolean) => {
    let path: string | undefined;
    try {
      path = resolveImagePath(destination);
    } catch (error) {
      if (required) throw error;
      return;
    }
    if (path === undefined || images.has(path)) return;
    const file = hasImageSuffix(path)
      ? (scoped.get(path) ?? (flat ? byName(scoped, path) : undefined))
      : undefined;
    if (!file) {
      if (required) {
        throw new PackageError(
          `${MISSING_IMAGE} Reference: ${JSON.stringify(destination)}. Attach the folder or a ZIP containing the image.`,
        );
      }
      return;
    }
    const key = path.normalize("NFC").toLowerCase();
    if (keys.has(key)) {
      if (required) throw new PackageError(INVALID_ARCHIVE);
      return;
    }
    keys.add(key);
    images.set(path, file);
  };
  for (const destination of references.required) add(destination, true);
  for (const destination of references.optional) add(destination, false);
  if (images.size === 0) return { file: markdown.file, imageCount: 0 };
  const stem = markdown.file.name.replace(MARKDOWN_SUFFIX, "") || "document";
  const content = await buildPackage(markdownBytes, images);
  return {
    file: new File([content], `${stem}.zip`, { type: "application/zip" }),
    imageCount: images.size,
    markdownName: markdown.file.name,
  };
}

/** Build a deterministic stored ZIP with root document.md and images. */
export async function buildPackage(
  markdown: Uint8Array,
  images: Map<string, File>,
): Promise<Uint8Array<ArrayBuffer>> {
  const archive = new JSZip();
  const options = {
    createFolders: false,
    date: new Date(1980, 0, 1, 0, 0, 0),
    unixPermissions: 0o100644,
  };
  archive.file(ENTRYPOINT, markdown, options);
  for (const path of [...images.keys()].sort()) {
    const file = images.get(path)!;
    archive.file(path, new Uint8Array(await file.arrayBuffer()), options);
  }
  const bytes = await archive.generateAsync({
    compression: "STORE",
    platform: "UNIX",
    type: "uint8array",
  });
  return new Uint8Array(bytes);
}

/** Collect files with their relative paths from a drop, including folders. */
export async function droppedFiles(
  transfer: DataTransfer,
): Promise<SelectedFile[]> {
  const entries = [...(transfer.items ?? [])]
    .map((item) => item.webkitGetAsEntry?.())
    .filter((entry): entry is FileSystemEntry => Boolean(entry));
  if (entries.length === 0)
    return [...transfer.files].map((file) => ({ file, path: file.name }));
  const collected: SelectedFile[] = [];
  for (const entry of entries) await collectEntry(entry, "", collected);
  return collected;
}

/** Map an input selection, keeping folder-relative paths when present. */
export function selectedFiles(files: FileList | File[]): SelectedFile[] {
  return [...files].map((file) => ({
    file,
    path: file.webkitRelativePath || file.name,
  }));
}

async function collectEntry(
  entry: FileSystemEntry,
  parent: string,
  collected: SelectedFile[],
): Promise<void> {
  const path = parent ? `${parent}/${entry.name}` : entry.name;
  if (entry.isFile) {
    const file = await new Promise<File>((resolve, reject) =>
      (entry as FileSystemFileEntry).file(resolve, reject),
    );
    collected.push({ file, path });
    return;
  }
  if (!entry.isDirectory) return;
  const reader = (entry as FileSystemDirectoryEntry).createReader();
  for (;;) {
    const batch = await new Promise<FileSystemEntry[]>((resolve, reject) =>
      reader.readEntries(resolve, reject),
    );
    if (batch.length === 0) return;
    for (const child of batch) await collectEntry(child, path, collected);
  }
}

function rootedSelection(entries: SelectedFile[]): SelectedFile[] {
  const split = entries.map((entry) =>
    entry.path.split("/").filter((part) => part !== ""),
  );
  const first = split[0]?.[0];
  const sharedFolder =
    split.every((parts) => parts.length > 1 && parts[0] === first) &&
    first !== undefined;
  return entries.map((entry, index) => ({
    file: entry.file,
    path: (sharedFolder ? split[index]!.slice(1) : split[index]!).join("/"),
  }));
}

function decodeMarkdown(bytes: Uint8Array): string {
  const [first, second, third, fourth] = bytes;
  if (first === 0xff && second === 0xfe && third === 0 && fourth === 0)
    throw new PackageError(INVALID_UTF8);
  const encoding =
    first === 0xff && second === 0xfe
      ? "utf-16le"
      : first === 0xfe && second === 0xff
        ? "utf-16be"
        : "utf-8";
  const text = new TextDecoder(encoding, { fatal: true }).decode(bytes);
  if (text.includes("\0")) throw new PackageError(INVALID_UTF8);
  return text;
}

function soleMarkdown(selection: SelectedFile[]): SelectedFile {
  const candidates = selection.filter((entry) =>
    MARKDOWN_SUFFIX.test(entry.path),
  );
  if (candidates.length !== 1) throw new PackageError(AMBIGUOUS_ENTRYPOINT);
  return candidates[0]!;
}

function byName(scoped: Map<string, File>, path: string): File | undefined {
  const name = path.split("/").at(-1);
  const matches = [...scoped.entries()].filter(
    ([candidate]) => candidate === name,
  );
  return matches.length === 1 ? matches[0]![1] : undefined;
}

function hasSuffix(path: string, suffix: string): boolean {
  return path.toLowerCase().endsWith(suffix);
}

function hasImageSuffix(path: string): boolean {
  const name = path.split("/").at(-1)!;
  const dot = name.lastIndexOf(".");
  return dot > 0 && SUPPORTED_IMAGE_SUFFIXES.has(name.slice(dot).toLowerCase());
}

function isRemote(destination: string): boolean {
  let value = destination;
  for (let pass = 0; pass <= MAX_URL_DECODE_PASSES; pass += 1) {
    if (REMOTE_RESOURCE.test(value)) return true;
    const decoded = percentDecode(value, false)!;
    if (decoded === value) return false;
    value = decoded;
  }
  return false;
}

function percentDecode(value: string, fatal: boolean): string | undefined {
  const encoder = new TextEncoder();
  const bytes: number[] = [];
  for (let index = 0; index < value.length;) {
    const escape = /^%[0-9a-f]{2}/i.exec(value.slice(index, index + 3));
    if (escape) {
      bytes.push(Number.parseInt(value.slice(index + 1, index + 3), 16));
      index += 3;
      continue;
    }
    const codePoint = value.codePointAt(index)!;
    const character = String.fromCodePoint(codePoint);
    bytes.push(...encoder.encode(character));
    index += character.length;
  }
  try {
    return new TextDecoder("utf-8", { fatal }).decode(new Uint8Array(bytes));
  } catch {
    return undefined;
  }
}
