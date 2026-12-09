import { createHash } from "node:crypto";
import { readFileSync, readdirSync } from "node:fs";
import { createRequire } from "node:module";
import { dirname, join, relative, resolve } from "node:path";
import MarkdownIt, {
  type MarkdownIt as Parser,
  type StateCore,
  type Token,
} from "markdown-it";
import footnote from "markdown-it-footnote";
import {
  footnoteInlineReserved,
  footnoteTailLinear,
  linearFootnoteInline,
} from "../src/conversion/markdown-footnote-inline";
import { linearFootnoteRef } from "../src/conversion/markdown-footnote-ref";
import { imageReferences } from "../src/conversion/packaging";

// The markdown-it-footnote release whose inline note rule and footnote tail
// this port replaces (T232). An update that changes either function, or how
// the plugin registers them, fails the literal test below until the port is
// reviewed again.
const VERIFIED_VERSION = "4.0.0";
// SHA-256 of each function, from its declaration to the next function, or to
// the plugin's registrations for the tail.
const VERIFIED_INLINE_RULE =
  "4a966db1c6d62cbd2930065c7e2492e4f87fca93c96119019de08e980ce54128";
const VERIFIED_TAIL =
  "07de16d73718216707b8d847e5552fba53f24284b5fb4b7d41594234effad700";
const VERIFIED_REGISTRATIONS = [
  "md.inline.ruler.after('image', 'footnote_inline', footnote_inline)",
  "md.core.ruler.after('inline', 'footnote_tail', footnote_tail)",
];

const REPOSITORY = resolve(__dirname, "../..");

// Space-free runs that held one inline note per repetition, so the plugin's
// tail copied the token list once per note.
const INLINE_NOTE_RUN_UNITS: Record<string, string> = {
  "link-run": "[x][^",
  "reference-run": "[^1][^",
  "reference-link-run": "[^1][x][^",
  "closed-note-run": "^[x]",
};

// Ordinary inline-note documents the port must read exactly as the plugin.
const ORDINARY_DOCUMENTS: Record<string, string> = {
  single: "Text^[an *inline* note].\n",
  several: "a^[one] b^[two] c^[three]\n",
  "with-reference": "a^[one] b[^1] c^[two] d[^1]\n\n[^1]: Shared.\n",
  "with-image": "a^[see ![i](inline.png)]\n",
  "with-link": "a^[[link](u)] b^[[ref][x]]\n\n[x]: /y\n",
  "in-list": "- item^[one]\n- item^[two]\n",
  "in-quote": "> quoted^[note]\n",
  "in-table": "| a | b |\n|---|---|\n| x^[t] | y |\n",
  "in-definition": "a[^1]\n\n[^1]: b^[inside]\n",
  unclosed: "a^[never closed\n",
  empty: "a^[] b^[ ]\n",
  escaped: "a\\^[x] b^\\[x] c^[x\\]]\n",
  "code-span": "`^[x]` and ^[`y`]\n",
  html: "<b>^[x]</b>\n",
  "unused-definition": "a\n\n[^1]: never referenced\n",
};

const FUZZ_FRAGMENTS = [
  "^[",
  "[^",
  "[",
  "]",
  "^",
  "\\",
  " ",
  "\n",
  "\n\n",
  "a",
  "[^1]",
  "[^2]",
  "[x]",
  "(u)",
  "![i](p.png)",
  "`",
  "*",
];
const FUZZ_DEFINITIONS = "[^1]: x\n[^2]: y ^[z]\n\n";

function stock(): Parser {
  return new MarkdownIt("commonmark", { html: true })
    .use(footnote)
    .use(linearFootnoteRef);
}

function linear(): Parser {
  return stock().use(linearFootnoteInline);
}

function tailOnly(): Parser {
  const parser = stock();
  parser.core.ruler.at("footnote_tail", footnoteTailLinear);
  return parser;
}

function parse(parser: Parser, source: string): [Token[], string] {
  const env = {};
  const tokens = parser.parse(source, env);
  return [tokens, JSON.stringify(env)];
}

type Note = { content?: string; label?: string; tokens?: Token[] };

function notes(parser: Parser, source: string): Note[] {
  const env: { footnotes?: { list?: Note[] } } = {};
  parser.parse(source, env);
  return env.footnotes?.list ?? [];
}

// True when the plugin gave a nested note the id of the note holding it: the
// holder's own tokens then reference its own id or a later one.
function reusedId(parser: Parser, source: string): boolean {
  return notes(parser, source).some(
    (note, id) =>
      note.tokens?.some(
        (token) =>
          token.type === "footnote_ref" &&
          (token.meta as { id: number }).id >= id,
      ) ?? false,
  );
}

function allTokens(tokens: Token[], all: Token[] = []): Token[] {
  for (const token of tokens) {
    all.push(token);
    if (token.children) allTokens(token.children, all);
  }
  return all;
}

function images(parser: Parser, source: string): string[] {
  return allTokens(parser.parse(source, {}))
    .filter((token) => token.type === "image")
    .map((token) => String(token.attrGet("src")));
}

function noteRun(unit: string, size: number, definition = true): string {
  const prefix = definition ? "[^1]: x\n\n" : "";
  return prefix + unit.repeat(Math.floor(size / unit.length)) + "\n";
}

// A small seeded generator, so every fuzz run checks the same inputs.
function generator(seed: number): (limit: number) => number {
  let state = seed >>> 0;
  return (limit) => {
    state = (state + 0x6d2b79f5) >>> 0;
    let value = state;
    value = Math.imul(value ^ (value >>> 15), value | 1);
    value ^= value + Math.imul(value ^ (value >>> 7), value | 61);
    return ((value ^ (value >>> 14)) >>> 0) % limit;
  };
}

function fuzzSources(seed: number, count: number): string[] {
  const random = generator(seed);
  return Array.from({ length: count }, () => {
    const body = Array.from(
      { length: 1 + random(24) },
      () => FUZZ_FRAGMENTS[random(FUZZ_FRAGMENTS.length)]!,
    ).join("");
    return (random(10) < 7 ? FUZZ_DEFINITIONS : "") + body;
  });
}

function corpus(): Record<string, string> {
  const documents = { ...ORDINARY_DOCUMENTS };
  for (const root of ["docs", "tests/corpus", "examples"])
    for (const entry of readdirSync(join(REPOSITORY, root), {
      withFileTypes: true,
      recursive: true,
    })) {
      if (!entry.isFile() || !entry.name.endsWith(".md")) continue;
      const path = join(entry.parentPath, entry.name);
      const text = readFileSync(path, "utf-8");
      if (text.includes("^[") || text.includes("[^"))
        documents[relative(REPOSITORY, path)] = text;
    }
  return documents;
}

function bestMilliseconds(run: () => unknown, attempts = 3): number {
  let best = Infinity;
  for (let attempt = 0; attempt < attempts; attempt++) {
    const started = performance.now();
    run();
    best = Math.min(best, performance.now() - started);
  }
  return best;
}

const CORPUS = corpus();

describe("verified markdown-it-footnote inline note rule and tail", () => {
  it("are the release the port was made from", () => {
    const require = createRequire(import.meta.url);
    const root = dirname(require.resolve("markdown-it-footnote/package.json"));
    const manifest = JSON.parse(
      readFileSync(join(root, "package.json"), "utf-8"),
    ) as { version: string };
    expect(manifest.version).toBe(VERIFIED_VERSION);
    const source = readFileSync(join(root, "index.mjs"), "utf-8");
    const region = (start: string, end: string) => {
      const begin = source.indexOf(start);
      expect(begin).toBeGreaterThanOrEqual(0);
      const text = source.slice(begin, source.indexOf(end, begin + 1));
      return createHash("sha256").update(text).digest("hex");
    };
    expect(region("function footnote_inline (", "function ")).toBe(
      VERIFIED_INLINE_RULE,
    );
    expect(region("function footnote_tail (", "  md.block.ruler")).toBe(
      VERIFIED_TAIL,
    );
    for (const registration of VERIFIED_REGISTRATIONS)
      expect(source).toContain(registration);
  });

  it("are replaced in place", () => {
    const plugin = stock();
    const parser = linear();
    const inline = parser.inline.ruler.getRules("");
    expect(inline).toHaveLength(plugin.inline.ruler.getRules("").length);
    expect(inline.indexOf(footnoteInlineReserved)).toBe(
      plugin.inline.ruler
        .getRules("")
        .findIndex((rule) => rule.name === "footnote_inline"),
    );
    const core = parser.core.ruler.getRules("");
    expect(core).toHaveLength(plugin.core.ruler.getRules("").length);
    expect(core.indexOf(footnoteTailLinear)).toBe(
      plugin.core.ruler
        .getRules("")
        .findIndex((rule) => rule.name === "footnote_tail"),
    );
  });
});

describe("linear footnote tail", () => {
  it.each(Object.keys(CORPUS))("reads %s like the plugin", (name) => {
    const source = CORPUS[name]!;
    expect(parse(tailOnly(), source)).toEqual(parse(stock(), source));
  });

  it("matches the plugin's tail on seeded fuzz", () => {
    const [actual, expected] = [tailOnly(), stock()];
    for (const source of fuzzSources(232, 2_000))
      expect(parse(actual, source), JSON.stringify(source)).toEqual(
        parse(expected, source),
      );
  });

  it.each([
    ["no footnotes", {}],
    ["no notes", { footnotes: {} }],
    // A note with neither inline tokens nor a label reuses the previous
    // note's tokens in the plugin; the parsers never build one.
    [
      "a note without tokens or a label",
      { footnotes: { list: [{ content: "x", tokens: [] }, { count: 2 }] } },
    ],
    [
      "a label without a definition",
      { footnotes: { list: [{ label: "missing", count: 1 }] } },
    ],
  ])("appends %s like the plugin's tail", (_, environment) => {
    const plugin = stock()
      .core.ruler.getRules("")
      .find((rule) => rule.name === "footnote_tail")!;
    const run = (tail: (state: StateCore) => unknown) => {
      const parser = stock();
      const state = new parser.core.State(
        "",
        parser,
        structuredClone(environment),
      );
      state.tokens = [new state.Token("paragraph_open", "p", 1)];
      tail(state);
      return state.tokens;
    };
    expect(run(footnoteTailLinear)).toEqual(run(plugin));
  });
});

describe("reserved inline note rule", () => {
  it.each(Object.keys(CORPUS))("reads %s like the plugin", (name) => {
    const source = CORPUS[name]!;
    expect(reusedId(stock(), source)).toBe(false);
    expect(parse(linear(), source)).toEqual(parse(stock(), source));
  });

  it("matches the plugin on seeded fuzz without a reused id", () => {
    const [actual, expected] = [linear(), stock()];
    let reused = 0;
    for (const source of fuzzSources(1008, 4_000)) {
      if (reusedId(expected, source)) {
        reused += 1;
        continue;
      }
      expect(parse(actual, source), JSON.stringify(source)).toEqual(
        parse(expected, source),
      );
    }
    // The fuzz reaches the nested notes where the rule deliberately differs.
    expect(reused).toBeGreaterThan(0);
  });

  it.each([
    ["^[a ^[b] c]\n", ["a ^[b] c", "b"]],
    ["^[a ^[b ^[c]] d]\n", ["a ^[b ^[c]] d", "b ^[c]", "c"]],
    ["^[a ^[b] ^[c]]\n", ["a ^[b] ^[c]", "b", "c"]],
    ["^[a [^1]] ^[b]\n\n[^1]: d\n", ["a [^1]", "1", "b"]],
  ])("keeps every nested note of %j", (source, expected) => {
    const read = notes(linear(), source).map(
      (note) => note.content ?? note.label,
    );
    expect(read).toEqual(expected);
  });

  it.each([
    ["^[a ^[![j](q.png)] b]\n", ["q.png"]],
    ["^[a ^[b ^[![j](deep.png)]] ^[![k](k.png)]]\n", ["deep.png", "k.png"]],
  ])("finds the images of nested notes in %j", (source, expected) => {
    expect(images(linear(), source)).toEqual(expected);
    // The plugin overwrote the nested note and lost its image.
    expect(images(stock(), source)).not.toEqual(expected);
    expect(imageReferences(source).required).toEqual(expected);
  });

  it("reports a silent match without tokens or notes", () => {
    const parser = linear();
    const env = {};
    const state = new parser.inline.State("^[a ^[b]] tail", parser, env, []);
    expect(footnoteInlineReserved(state, true)).toBe(true);
    expect(state.pos).toBe("^[a ^[b]]".length);
    expect(state.tokens).toEqual([]);
    expect(env).toEqual({});
    for (const [source, start] of [
      ["^[", 0],
      ["a^[b", 1],
      ["[^b]", 0],
      ["^b]", 0],
    ] as const) {
      const other = new parser.inline.State(source, parser, {}, []);
      other.pos = start;
      expect(footnoteInlineReserved(other, true)).toBe(false);
      expect(other.pos).toBe(start);
    }
  });
});

describe("inline note runs", () => {
  for (const definition of [true, false])
    it.each(Object.entries(INLINE_NOTE_RUN_UNITS))(
      `parse %s ${definition ? "with" : "without"} a definition in linear time`,
      (_, unit) => {
        const parser = linear();
        const small = bestMilliseconds(() =>
          parser.parse(noteRun(unit, 16_000, definition), {}),
        );
        const large = bestMilliseconds(() =>
          parser.parse(noteRun(unit, 64_000, definition), {}),
        );
        // A growth ratio, not an absolute bound, so a slow or instrumented
        // runner does not fail it. Four times the input; the plugin's tail
        // took about twenty times longer.
        expect(large).toBeLessThan(Math.max(small, 5) * 8);
      },
    );

  it.each(Object.entries(INLINE_NOTE_RUN_UNITS))(
    "package %s in linear time",
    (_, unit) => {
      const packaged = (size: number) => {
        const source = noteRun(unit, size) + "\n![a](after-run.png)\n";
        let found: ReturnType<typeof imageReferences> | undefined;
        const time = bestMilliseconds(() => {
          found = imageReferences(source);
        });
        expect(found!.required).toEqual(["after-run.png"]);
        return time;
      };
      const small = packaged(16_000);
      const large = packaged(64_000);
      expect(large).toBeLessThan(Math.max(small, 10) * 8);
    },
  );
});
