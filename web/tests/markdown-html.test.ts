import { createHash } from "node:crypto";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import MarkdownIt, { type MarkdownIt as Parser, type Token } from "markdown-it";
import {
  HTML_BLOCK_NAMES,
  htmlBlockLinear,
  htmlInlineLinear,
  linearHtml,
  openTagEnd,
} from "../src/conversion/markdown-html";
import { imageReferences } from "../src/conversion/packaging";

// The markdown-it 15.0.3 patterns the automaton and the block rule were
// verified against (T197). A markdown-it update that changes any of them fails
// the literal test below, so the update is reviewed before the linear rules
// silently diverge.
const VERIFIED_VERSION = "15.0.3";
const VERIFIED_OPEN_TAG = String.raw`<[A-Za-z][A-Za-z0-9\-]*(?:\s+[a-zA-Z_:][a-zA-Z0-9:._-]*(?:\s*=\s*(?:[^"'=<>${"`"}\x00-\x20]+|'[^']*'|"[^"]*"))?)*\s*\/?>`;
const VERIFIED_CLOSE_TAG = String.raw`<\/[A-Za-z][A-Za-z0-9\-]*\s*>`;
// SHA-256 of the markdown-it source regions that define raw HTML matching.
const VERIFIED_REGIONS: Record<string, string> = {
  "src/common/html_re.ts":
    "fe5fd6e3b7d0dfce350b724e65667194e36d063d2b81dbf1edd240d61f2d7e85",
  "src/rules_block/html_block.ts":
    "4307661f1ec7ae1b592ec6a72e4e10cb19725fc29f55d8726acc520fa025badc",
  "src/rules_inline/html_inline.ts":
    "8bb1ff5fa26960144ef6f8b5a6241abb5c0be8e1e5b6a05ee762e2aafd42d46f",
};

const OPEN_TAG = new RegExp(VERIFIED_OPEN_TAG, "y");
// Spaces that JavaScript's \s accepts, some of which an unquoted value accepts too.
const SPACES = ["\u00a0", "\u3000", "\u2028", "\ufeff", "\v", " ", "\t"];
const TAG_ALPHABET = [
  ...SPACES,
  "'",
  '"',
  "=",
  "/",
  ">",
  "<",
  "-",
  "a",
  "b",
  "1",
  ":",
  "`",
  "\u0085",
  "\ud83d",
];
const DOCUMENT_FRAGMENTS = [
  ...TAG_ALPHABET,
  "\n",
  "\n\n",
  "    ",
  "- ",
  "> ",
  "1. ",
  "<b",
  "<div",
  "<pre",
  "</b",
  "<a href=",
  "</a>",
  "<!--",
  "-->",
  "<?",
  "?>",
  "<!X",
  "<![CDATA[",
  "]]>",
  "[",
  "](u)",
  "]: u",
  "*",
  "x=y",
  "![i](p.png)",
];
const UNIT = " a=x\u00a0y";

function stock(options: { html?: boolean; linkify?: boolean } = {}): Parser {
  return new MarkdownIt("commonmark", { html: true, ...options });
}

function linear(options: { html?: boolean; linkify?: boolean } = {}): Parser {
  return stock(options).use(linearHtml);
}

function tokens(parser: Parser, source: string): Token[] {
  return parser.parse(source, {});
}

// A small seeded generator, so every fuzz run checks the same inputs.
function generator(seed: number): (limit: number) => number {
  let state = seed >>> 0;
  return (limit) => {
    state = (state + 0x6d2b79f5) >>> 0;
    let value = state;
    value = Math.imul(value ^ (value >>> 15), value | 1);
    value ^= value + Math.imul(value ^ (value >>> 7), value | 61);
    return (((value ^ (value >>> 14)) >>> 0) % limit) as number;
  };
}

function choices(random: (limit: number) => number, from: string[], k: number) {
  return Array.from({ length: k }, () => from[random(from.length)]!).join("");
}

function regexEnd(source: string, start: number): number | undefined {
  OPEN_TAG.lastIndex = start;
  return OPEN_TAG.test(source) ? OPEN_TAG.lastIndex : undefined;
}

function elapsed(run: () => unknown): number {
  const started = performance.now();
  run();
  return performance.now() - started;
}

describe("open-tag automaton", () => {
  it.each([
    "<b>",
    "<b-1 />",
    "<b a>",
    "<b a = 'x>y' c=\"<\" d=e/>",
    "<b a=x\u00a0/y>",
    "<b a=x\u00a0y=z>",
    "<b a=x\u00a0y\u00a0=z>",
    "<b a=x\u3000y\u3000=z>",
    "<b a=x\u00a0=z>",
    "<b a=>",
    "<b =a>",
    "<b a/ >",
    "<b a='x' c>",
    "<b a='x'c>",
    "<b\u00a0a>",
    "<b\u3000a=\u3000b>",
    "<b:c>",
    "<b a",
    "<b a=x\u00a0y\u00a0",
    "<b a=\ud83d\ude00>",
    "</b>",
    "<1>",
    "<",
  ])("matches markdown-it's grammar on %j", (source) => {
    expect(openTagEnd(source, 0)).toBe(regexEnd(source, 0));
  });

  it("matches markdown-it's open_tag pattern on seeded fuzz", () => {
    const random = generator(197);
    const prefixes = ["<b", "<b-", "<", "x<a", "<b a=x", "<b a=x\u3000"];
    for (let run = 0; run < 40_000; run++) {
      const source =
        prefixes[random(prefixes.length)]! +
        choices(random, TAG_ALPHABET, random(13));
      const start = random(2) ? source.indexOf("<") : 0;
      expect(openTagEnd(source, start), JSON.stringify(source)).toBe(
        regexEnd(source, start),
      );
    }
  });

  it("stays linear with Unicode spaces", () => {
    for (const space of ["\u00a0", "\u3000"]) {
      const source =
        "<b-" + UNIT.replace("\u00a0", space).repeat(20_000) + " zz=foo=bar>";
      const time = elapsed(() =>
        expect(openTagEnd(source + " + 1", 0)).toBeUndefined(),
      );
      expect(time).toBeLessThan(1_000);
    }
  });

  it("stops without reading the rest of the text", () => {
    const text = "<b+" + "x".repeat(5_000_000);
    const time = elapsed(() => {
      for (let run = 0; run < 20_000; run++)
        expect(openTagEnd(text, 0)).toBeUndefined();
    });
    expect(time).toBeLessThan(1_000);
  });
});

describe("linear raw HTML rules", () => {
  it("produce markdown-it's tokens on seeded fuzz", () => {
    const random = generator(969);
    const [expected, actual] = [stock(), linear()];
    for (let run = 0; run < 6_000; run++) {
      const source = choices(random, DOCUMENT_FRAGMENTS, 1 + random(14));
      expect(tokens(actual, source), JSON.stringify(source)).toEqual(
        tokens(expected, source),
      );
    }
  });

  it.each([
    "<b a=x>\ntext\n\nafter",
    "<b a=x>  \n- item",
    "<b a=x>\u00a0\u3000\ntext",
    "</b>\u00a0\ntext",
    "</b> text",
    "<b a=x> text\nmore",
    "para\n<b a=x>\nmore",
    "- <b a=x>\n  inside\nlazy\n\nout",
    "> <b>\n> quoted\nlazy",
    "- a\n\n  <b>\n  in\nout",
    "    <b>",
    "<div>\nblock\n\ntext",
    "<pre a=x\u00a0y>\ncode\n</pre>",
    "<!-- c -->\n<b>",
    "<?x?>\n<b>",
    "<b>\n",
    "<b>",
    "t <b a='x'> <a href=\"u\">link</a> </b>",
    '[<a href="u">x</a>](v)',
    "[x <b a=x>](u)",
    "[x <b a=x\u3000y>](u)",
    "t <",
    "t <b",
    "<a\u00a0b>",
    "<span\u00a0title=x>![a](nbsp.png)</span>",
    '<img\u3000src="ideographic.png">',
    "t <b" + UNIT.repeat(6) + " zz=foo=bar>",
    "<b" + UNIT.repeat(6) + "=",
    "<b" + UNIT.replaceAll("\u00a0", "\u3000").repeat(6) + "=",
  ])("produce markdown-it's tokens on %j", (source) => {
    expect(tokens(linear(), source)).toEqual(tokens(stock(), source));
  });

  it.each([
    "x <\n\n<b c=x>\nmore",
    "<\n\n<b c=x>\nmore",
    "<b a='\n\n<b c='x'>\nmore",
    "> <b a='\n>\n> <b c='x'>\n> more",
    "- <b a='\n\n  <b c='x'>\n  more\nlazy",
    "<b a=x\u00a0\n\n<b c=x\u00a0d>\nmore",
  ])("start an HTML block from the copied line only in %j", (source) => {
    const blocks = tokens(linear(), source).filter(
      (token) => token.type === "html_block",
    );
    expect(tokens(linear(), source)).toEqual(tokens(stock(), source));
    expect(blocks).toHaveLength(1);
    expect(blocks[0]!.content.trimStart()).toMatch(/^<b c=/);
  });

  it("leave parsers without raw HTML unchanged", () => {
    const source = "<b a=x>\n\nt <b> </b> <!-- c -->";
    const actual = tokens(linear({ html: false }), source);
    expect(actual).toEqual(tokens(stock({ html: false }), source));
    expect(actual.some((token) => token.type.startsWith("html"))).toBe(false);
  });

  it("keep link levels like markdown-it", () => {
    // Linkify skips text inside a raw HTML link, which the rule tracks.
    const source = "<a href='u'>https://example.com</a> https://example.org";
    const actual = tokens(linear({ linkify: true }).enable("linkify"), source);
    expect(actual).toEqual(
      tokens(stock({ linkify: true }).enable("linkify"), source),
    );
    const children = actual[1]!.children!;
    expect(children.filter((token) => token.type === "link_open")).toHaveLength(
      1,
    );
  });

  it("keep the block termination chains and the enabled state", () => {
    const [expected, actual] = [stock(), linear()];
    const stockBlock = (() => {
      const parser = stock();
      parser.block.ruler.enableOnly("html_block");
      return parser.block.ruler.getRules("")[0];
    })();
    for (const chain of ["", "paragraph", "reference", "blockquote"]) {
      const rules = expected.block.ruler
        .getRules(chain)
        .map((rule) => (rule === stockBlock ? htmlBlockLinear : rule));
      expect(actual.block.ruler.getRules(chain)).toEqual(rules);
    }
    expect(actual.inline.ruler.getRules("")).toContain(htmlInlineLinear);
    const disabled = stock().disable("html_block").use(linearHtml);
    expect(disabled.block.ruler.getRules("")).not.toContain(htmlBlockLinear);
  });
});

describe("markdown-it raw HTML patterns", () => {
  const directory = resolve(__dirname, "../node_modules/markdown-it");
  const source = readFileSync(
    resolve(directory, "dist/markdown-it.mjs"),
    "utf-8",
  );

  function region(name: string): string {
    const begin = source.indexOf(`//#region ${name}\n`);
    expect(begin, name).toBeGreaterThanOrEqual(0);
    const start = source.indexOf("\n", begin) + 1;
    return source.slice(start, source.indexOf("//#endregion", start));
  }

  it("match the verified literals", () => {
    const manifest = JSON.parse(
      readFileSync(resolve(directory, "package.json"), "utf-8"),
    ) as { version: string };
    expect(manifest.version).toBe(VERIFIED_VERSION);
    const patterns = region("src/common/html_re.ts");
    expect(patterns).toContain(
      `var open_tag = \`${VERIFIED_OPEN_TAG.replaceAll("\\", "\\\\").replace("`", "\\`")}\`;`,
    );
    expect(patterns).toContain(
      `var close_tag = "${VERIFIED_CLOSE_TAG.replaceAll("\\", "\\\\")}";`,
    );
    const names = [
      ...region("src/common/html_blocks.ts").matchAll(/"([^"]+)"/g),
    ];
    expect(names.map((match) => match[1])).toEqual([...HTML_BLOCK_NAMES]);
    for (const [name, digest] of Object.entries(VERIFIED_REGIONS))
      expect(
        createHash("sha256").update(region(name)).digest("hex"),
        name,
      ).toBe(digest);
  });
});

describe("packaging with open-tag backtracking payloads", () => {
  const sizes = 26;
  const payloads = (space: string) => {
    const unit = UNIT.replace("\u00a0", space).repeat(sizes);
    return {
      inline: "t <b" + unit + " zz=foo=bar>\n\n![a](inline.png)",
      block: "<b" + unit + "=\n\n![a](block.png)",
      link: "[<b" + unit + " zz=foo=bar>](u)\n\n![a](link.png)",
      metadata: `---\nlogo: "<b${unit} zz=foo=bar>"\n---\n\n![a](metadata.png)`,
    };
  };

  for (const space of ["\u00a0", "\u3000"])
    for (const [name, markdown] of Object.entries(payloads(space)))
      it(`finds images quickly after the ${name} payload with U+${space.charCodeAt(0).toString(16).toUpperCase().padStart(4, "0")}`, () => {
        let references: ReturnType<typeof imageReferences> | undefined;
        // markdown-it 15.0.3 takes seconds on these payloads.
        expect(
          elapsed(() => {
            references = imageReferences(markdown);
          }),
        ).toBeLessThan(1_000);
        expect(references!.required).toEqual([`${name}.png`]);
      });
});
