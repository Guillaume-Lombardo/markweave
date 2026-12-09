import { createHash } from "node:crypto";
import { readFileSync, readdirSync } from "node:fs";
import { createRequire } from "node:module";
import { dirname, join, relative, resolve } from "node:path";
import MarkdownIt, {
  type MarkdownIt as Parser,
  type StateInline,
  type Token,
} from "markdown-it";
import footnote from "markdown-it-footnote";
import {
  footnoteLabelEnd,
  footnoteRefLinear,
  linearFootnoteRef,
} from "../src/conversion/markdown-footnote-ref";
import { imageReferences } from "../src/conversion/packaging";

// The markdown-it-footnote release whose reference rule this port replaces
// (T230). An update that changes the rule, or how the plugin registers it,
// fails the literal test below until the port is reviewed again.
const VERIFIED_VERSION = "4.0.0";
// SHA-256 of the plugin's `footnote_ref` function, from its declaration to the
// next function.
const VERIFIED_RULE =
  "d148e6dcb43dc98466ec7ea138c98d2adccfe040270718cffa21d25d8c8581a9";
const VERIFIED_REGISTRATION =
  "md.inline.ruler.after('footnote_inline', 'footnote_ref', footnote_ref)";

const REPOSITORY = resolve(__dirname, "../..");

// Space-free runs that made the plugin's rule rescan the rest of the run once
// a footnote is defined, as in the service's tests/footnote_corpus.py.
const REFERENCE_RUN_UNITS: Record<string, string> = {
  "caret-run": "[^",
  "label-run": "[^a",
  "inline-note-run": "^[",
  "escaped-bracket-run": "[^\\[",
  "escaped-start-run": "\\[^",
  "escaped-backslash-run": "[^\\\\",
  "closed-run": "[^a[^1]",
};

// Ordinary footnote documents, from the service's tests/footnote_corpus.py.
// The linear rule must read each one exactly as the plugin does.
const ORDINARY_FOOTNOTE_DOCUMENTS: Record<string, string> = {
  single: "Text[^1].\n\n[^1]: Note.\n",
  named:
    "A claim.[^source] Another.[^note-2]\n\n[^source]: S.\n[^note-2]: N.\n",
  repeated: "a[^n] b[^n] c[^n]\n\n[^n]: Shared.\n",
  undefined: "a[^missing] b[^1]\n\n[^1]: x\n",
  "multi-paragraph":
    "Body[^long].\n\n[^long]: First.\n\n    Second paragraph.\n\n" +
    "    ```\n    code\n    ```\n",
  "in-list": "- item[^1]\n- item two[^2]\n\n[^1]: one\n[^2]: two\n",
  "in-quote": "> quoted[^q]\n\n[^q]: note\n",
  "in-table": "| a | b |\n|---|---|\n| x[^t] | y |\n\n[^t]: cell\n",
  "with-emphasis": "*em[^1]* **strong[^1]**\n\n[^1]: x\n",
  "with-links":
    "[link](u)[^1] [ref][x] ![img](i.png)[^1]\n\n[^1]: n\n[x]: /y\n",
  "inline-note": "Inline^[an *inline* note] and ref[^1].\n\n[^1]: x\n",
  "nested-reference": "a[^1]\n\n[^1]: b[^2]\n[^2]: c\n",
  "code-span": "`[^1]` and [^1]\n\n[^1]: x\n",
  escaped: "\\[^1] and [^1\\] and [^a\\_b]\n\n[^1]: x\n[^a\\_b]: y\n",
  "escaped-close": "a[^x\\]\n\n[^x\\]: kept as the plugin reads it\n",
  "punctuation-labels":
    "a[^a.b] b[^a:b] c[^é] d[^1-2]\n\n[^a.b]: 1\n[^a:b]: 2\n[^é]: 3\n[^1-2]: 4\n",
  adjacent: "a[^1][^2][^1]\n\n[^1]: x\n[^2]: y\n",
  "bracket-after": "a[^1][x] b[^1](u) c[^1]]\n\n[^1]: n\n[x]: /u\n",
  "caret-before": "a^[^1] b[[^1]] c[^^1]\n\n[^1]: n\n[^^1]: m\n",
  "empty-and-space": "a[^] b[^ 1] c[^1 ]\n\n[^1]: n\n",
  html: "<span>a[^1]</span> <b>[^1]</b>\n\n[^1]: n\n",
  crlf: "a[^1]\r\nb[^1]\r\n\r\n[^1]: n\r\n",
  "no-definition": "a[^1] b[^x]\n",
  prototype: "a[^__proto__] b[^constructor]\n\n[^__proto__]: p\n",
};

// Labels holding a bracket, with the number of notes Pandoc 3.10.2 reads, as
// the service's BRACKET_LABEL_NOTES records and its integration tests check.
const BRACKET_LABEL_NOTES: Record<string, [string, number]> = {
  "escaped-open": ["a[^x\\[y]\n\n[^x\\[y]: n\n", 1],
  "unescaped-open": ["a[^x[y]\n\n[^x[y]: n\n", 0],
  "escaped-backslash-open": ["a[^x\\\\[y]\n\n[^x\\\\[y]: n\n", 0],
  "escaped-backslash-escaped-open": ["a[^x\\\\\\[y]\n\n[^x\\\\\\[y]: n\n", 1],
  nested: ["a[^x[^y]]\n\n[^y]: n\n", 1],
  run: ["a[^[^[^y]\n\n[^y]: n\n", 1],
  "escaped-run": ["a[^\\[^\\[^y]\n\n[^\\[^\\[^y]: n\n", 1],
  "trailing-open": ["a[^y][\n\n[^y]: n\n", 1],
  "caret-bracket": ["a^[^y]\n\n[^y]: n\n", 1],
};

const FUZZ_FRAGMENTS = [
  "[",
  "]",
  "^",
  "\\",
  " ",
  "\n",
  "\n\n",
  "a",
  "1",
  "[^",
  "^[",
  "[^1]",
  "[^a]",
  "\\[",
  "\\]",
  "\\\\",
  "[^1]: ",
  "[^a[b]: ",
  "`",
  "*",
  "(u)",
  ":",
  "<b>",
];
const FUZZ_DEFINITIONS =
  "[^1]: x\n[^a]: y\n[^a[b]: z\n[^a\\[b]: w\n[^\\]: v\n\n";

function stock(): Parser {
  return new MarkdownIt("commonmark", { html: true }).use(footnote);
}

function linear(): Parser {
  return stock().use(linearFootnoteRef);
}

function hasUnescapedBracket(label: string): boolean {
  let escaped = false;
  for (const character of label) {
    if (character === "[" && !escaped) return true;
    escaped = character === "\\" && !escaped;
  }
  return false;
}

// The plugin's rule, restricted to labels without an unescaped "[": the
// reading the linear rule must match exactly.
function oracle(): Parser {
  const parser = stock();
  const rule = parser.inline.ruler
    .getRules("")
    .find((candidate) => candidate.name === "footnote_ref")!;
  parser.inline.ruler.at("footnote_ref", (state: StateInline, silent) => {
    const start = state.pos;
    if (!rule(state, true)) return false;
    const label = state.src.slice(start + 2, state.pos - 1);
    state.pos = start;
    if (hasUnescapedBracket(label)) return false;
    return rule(state, silent);
  });
  return parser;
}

function parse(parser: Parser, source: string): [Token[], string] {
  const env = {};
  const tokens = parser.parse(source, env);
  return [tokens, JSON.stringify(env)];
}

// The label of each reference, or "^[]" for an inline note.
function references(parser: Parser, source: string): string[] {
  return parser
    .parse(source, {})
    .flatMap((token) => token.children ?? [])
    .filter((token) => token.type === "footnote_ref")
    .map((token) => (token.meta as { label?: string }).label ?? "^[]");
}

function referenceRun(unit: string, size: number, definition = true): string {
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

function markdownFiles(directory: string): string[] {
  return readdirSync(directory, { withFileTypes: true, recursive: true })
    .filter((entry) => entry.isFile() && entry.name.endsWith(".md"))
    .map((entry) => join(entry.parentPath, entry.name))
    .sort();
}

function corpus(): Record<string, string> {
  const documents = { ...ORDINARY_FOOTNOTE_DOCUMENTS };
  for (const root of ["docs", "tests/corpus", "examples"])
    for (const path of markdownFiles(join(REPOSITORY, root))) {
      const text = readFileSync(path, "utf-8");
      if (text.includes("[^")) documents[relative(REPOSITORY, path)] = text;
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

describe("verified markdown-it-footnote rule", () => {
  it("is the release the linear rule was ported from", () => {
    const require = createRequire(import.meta.url);
    const root = dirname(require.resolve("markdown-it-footnote/package.json"));
    const manifest = JSON.parse(
      readFileSync(join(root, "package.json"), "utf-8"),
    ) as { version: string };
    expect(manifest.version).toBe(VERIFIED_VERSION);
    const source = readFileSync(join(root, "index.mjs"), "utf-8");
    const begin = source.indexOf("function footnote_ref (");
    const end = source.indexOf("function ", begin + 1);
    expect(begin).toBeGreaterThanOrEqual(0);
    const region = source.slice(begin, end);
    expect(createHash("sha256").update(region).digest("hex")).toBe(
      VERIFIED_RULE,
    );
    expect(source).toContain(VERIFIED_REGISTRATION);
  });

  it("replaces the plugin's rule in place", () => {
    const plugin = stock().inline.ruler.getRules("");
    const rules = linear().inline.ruler.getRules("");
    expect(rules).toHaveLength(plugin.length);
    expect(rules.indexOf(footnoteRefLinear)).toBe(
      plugin.findIndex((rule) => rule.name === "footnote_ref"),
    );
    expect(rules.filter((rule) => rule.name === "footnote_ref")).toEqual([]);
  });
});

describe("linear footnote reference rule", () => {
  it("holds the repository's footnote documents", () => {
    expect(CORPUS).toHaveProperty(
      join("tests", "corpus", "markdown-structures", "document.md"),
    );
    expect(CORPUS).toHaveProperty(join("docs", "api-guide.md"));
  });

  it.each(Object.keys(CORPUS))("reads %s like the plugin", (name) => {
    const source = CORPUS[name]!;
    expect(parse(linear(), source)).toEqual(parse(stock(), source));
  });

  it("matches the bracket-free oracle on seeded fuzz", () => {
    const random = generator(230);
    const [expected, actual, plugin] = [oracle(), linear(), stock()];
    let differences = 0;
    for (let run = 0; run < 4_000; run++) {
      const body = Array.from(
        { length: 1 + random(24) },
        () => FUZZ_FRAGMENTS[random(FUZZ_FRAGMENTS.length)]!,
      ).join("");
      const source = (random(10) < 7 ? FUZZ_DEFINITIONS : "") + body;
      const answer = parse(expected, source);
      expect(parse(actual, source), JSON.stringify(source)).toEqual(answer);
      if (JSON.stringify(parse(plugin, source)) !== JSON.stringify(answer))
        differences += 1;
    }
    // The fuzz reaches the labels where the rule deliberately differs.
    expect(differences).toBeGreaterThan(0);
  });

  it.each([
    ["a[^1]\n\n[^1]: x\n", ["1"]],
    ["a[^x\\[y]\n\n[^x\\[y]: n\n", ["x\\[y"]],
    ["a[^x\\\\\\[y]\n\n[^x\\\\\\[y]: n\n", ["x\\\\\\[y"]],
    ["a[^x\\]\n\n[^x\\]: n\n", ["x\\"]],
    ["a[^x[^y]]\n\n[^y]: n\n", ["y"]],
    // The last "^[^y]" is an inline note, as in the plugin and Pandoc.
    ["a[^[^[^y]\n\n[^y]: n\n", ["^[]"]],
    ["a[^\\[^\\[^y]\n\n[^\\[^\\[^y]: n\n", ["\\[^\\[^y"]],
    // Pandoc and the service read no reference here; the plugin read one.
    ["a[^x[y]\n\n[^x[y]: n\n", []],
    ["a[^x\\\\[y]\n\n[^x\\\\[y]: n\n", []],
    ["a[^x[y z]\n\n[^x[y]: n\n", []],
    ["a[^]\n\n[^1]: n\n", []],
    ["a[^1\n\n[^1]: n\n", []],
  ])("stops only at an unescaped bracket in %j", (source, labels) => {
    expect(references(linear(), source)).toEqual(labels);
  });

  it.each(Object.entries(BRACKET_LABEL_NOTES))(
    "reads as many notes as Pandoc for %s",
    (_, [source, notes]) => {
      expect(references(linear(), source)).toHaveLength(notes);
    },
  );

  it("reports a silent match without tokens", () => {
    const parser = linear();
    const env = { footnotes: { refs: { ":1": -1 } } };
    const state = new parser.inline.State("[^1] tail", parser, env, []);
    expect(footnoteRefLinear(state, true)).toBe(true);
    expect(state.pos).toBe("[^1]".length);
    expect(state.tokens).toEqual([]);
    expect(env).toEqual({ footnotes: { refs: { ":1": -1 } } });
    state.pos = 1;
    expect(footnoteRefLinear(state, true)).toBe(false);
  });

  it("reads no reference without a definition", () => {
    const parser = linear();
    for (const env of [{}, { footnotes: {} }]) {
      const state = new parser.inline.State("[^1]", parser, env, []);
      expect(footnoteRefLinear(state, false)).toBe(false);
    }
  });

  it("ends a label at its first closing bracket or a stop", () => {
    expect(footnoteLabelEnd("[^ab]", 0, 5)).toBe(4);
    expect(footnoteLabelEnd("[^ab]", 0, 4)).toBeUndefined();
    expect(footnoteLabelEnd("[^a[b]", 0, 6)).toBeUndefined();
    expect(footnoteLabelEnd("[^a\\[b]", 0, 7)).toBe(6);
    expect(footnoteLabelEnd("[^a\\\\[b]", 0, 8)).toBeUndefined();
    expect(footnoteLabelEnd("[^a b]", 0, 6)).toBeUndefined();
    expect(footnoteLabelEnd("[^a\nb]", 0, 6)).toBeUndefined();
  });
});

describe("footnote reference runs", () => {
  for (const definition of [true, false])
    it.each(Object.entries(REFERENCE_RUN_UNITS))(
      `parse %s ${definition ? "with" : "without"} a definition in linear time`,
      (_, unit) => {
        const parser = linear();
        // Small sizes keep a reintroduced quadratic rule to seconds.
        const small = bestMilliseconds(() =>
          parser.parse(referenceRun(unit, 8_000, definition), {}),
        );
        const large = bestMilliseconds(() =>
          parser.parse(referenceRun(unit, 32_000, definition), {}),
        );
        // Four times the input; the plugin's rule took about fifteen times
        // longer.
        expect(large).toBeLessThan(Math.max(small, 5) * 8);
      },
    );

  it.each(Object.entries(REFERENCE_RUN_UNITS))(
    "package %s in linear time",
    (_, unit) => {
      const packaged = (size: number) => {
        const source = referenceRun(unit, size) + "\n![a](after-run.png)\n";
        let found: ReturnType<typeof imageReferences> | undefined;
        const time = bestMilliseconds(() => {
          found = imageReferences(source);
        });
        expect(found!.required).toEqual(["after-run.png"]);
        return time;
      };
      // A growth ratio, not an absolute bound, so a slow or instrumented
      // runner does not fail it. Four times the input; the plugin's rule took
      // about fifteen times longer.
      const small = packaged(16_000);
      const large = packaged(64_000);
      expect(large).toBeLessThan(Math.max(small, 10) * 8);
    },
  );

  it("packages a 1 MB run without overflowing the stack", () => {
    // About 286,000 inline tokens on one line. The plugin's rule reads this
    // shape in linear time too, so a regression of the rule cannot hang here.
    const source =
      referenceRun(REFERENCE_RUN_UNITS["closed-run"]!, 1_000_000) +
      "\n![a](after-run.png)\n";
    expect(imageReferences(source).required).toEqual(["after-run.png"]);
  });
});
