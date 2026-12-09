import MarkdownIt, { type MarkdownIt as Parser, type Token } from "markdown-it";
import footnote from "markdown-it-footnote";
import {
  pandocBlockBoundaries,
  pandocFootnoteBlocks,
} from "../src/conversion/markdown-block-boundaries";
import { linearHtml } from "../src/conversion/markdown-html";
import { imageReferences } from "../src/conversion/packaging";

// The parity fixture in conversion-packaging.test.ts compares image
// references with the service. These tests pin the block readings behind
// them and the linear-time guarantee of the ported rules (T231).

function parser(): Parser {
  return new MarkdownIt("commonmark", { html: true })
    .use(footnote)
    .use(linearHtml)
    .use(pandocFootnoteBlocks)
    .use(pandocBlockBoundaries);
}

// Block tokens only: the footnote core rule drops unreferenced definitions.
function blockTokens(source: string): Token[] {
  const markdown = parser();
  const tokens: Token[] = [];
  markdown.block.parse(source, markdown, {}, tokens);
  return tokens;
}

function blocks(source: string): string[] {
  return blockTokens(source)
    .filter((token) => token.type !== "inline")
    .map((token) => token.type);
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

describe("Pandoc block boundaries", () => {
  it.each([
    ["- - -\n\n    continuation\n", "list_item_open"],
    ["IV) Roman\n\n    continuation\n", "list_item_open"],
    ["(a) Letter\n\n    continuation\n", "list_item_open"],
    ["Term\n:   Definition\n\n      continuation\n", "dd_open"],
    ["[^a b]:\n\n    continuation\n", "footnote_reference_open"],
  ])("reads %j as Pandoc's container", (source, container) => {
    const types = blocks(source);
    expect(types).toContain(container);
    expect(types).not.toContain("code_block");
  });

  it.each([
    "A. Ordinary text\n\n    code\n",
    "Iv) Ordinary text\n\n    code\n",
    "甲) Ordinary text\n\n    code\n",
    "Title\n---\n\n    code\n",
    "Term\n:     Wide padding\n\n      code\n",
  ])("keeps %j as indented code", (source) => {
    expect(blocks(source)).toContain("code_block");
  });

  it.each([
    "   ii. x\n\t> <b>y</b>\n",
    "   1. x\n\t> <b>y</b>\n",
    "   - x\n\t> - <div>\n",
    "\t1. code\n  2. item\n\t<item-sample>\n",
    "> > a\n    - <b>y</b>\n",
  ])("continues %j lazily like Pandoc", (source) => {
    const tokens = parser().parse(source, {});
    const html = source.slice(
      source.lastIndexOf("<"),
      source.lastIndexOf(">") + 1,
    );
    // The tag stays inline in the paragraph instead of in code or a new quote.
    expect(
      tokens.some(
        (token) => token.type === "code_block" && token.content.includes(html),
      ),
    ).toBe(false);
    expect(
      tokens.filter((token) => token.type === "blockquote_open"),
    ).toHaveLength(source.startsWith(">") ? 2 : 0);
    expect(
      tokens
        .flatMap((token) => token.children ?? [])
        .some(
          (child) => child.type === "html_inline" && child.content === html,
        ),
    ).toBe(true);
  });

  it("still lets an outdented quote or HTML block start", () => {
    expect(blocks("   1. x\n  > <b>y</b>\n")).toContain("blockquote_open");
    expect(blocks("> Quotation\n<div>\ncontent\n</div>\n")).toContain(
      "html_block",
    );
  });

  it("guards the rules of earlier plugins", () => {
    const rules = parser().block.ruler.__rules__;
    expect(rules.find((rule) => rule.name === "footnote_def")!.alt).toContain(
      "blockquote",
    );
    // At column zero, a definition ends the quote, like in Pandoc.
    expect(blocks("> > a\n[^n]: b\n")).toContain("footnote_reference_open");
    // An outer quote's lazy line never ends the nested paragraph, although
    // markdown-it-footnote's own rule ignores indentation.
    expect(blocks("> > a\n    [^n]: b\n")).not.toContain(
      "footnote_reference_open",
    );
  });

  it("bounds nested markers on one line", () => {
    const source = `${"IV) ".repeat(500)}x\n\n    ![a](deep.png)\n`;
    expect(() => parser().parse(source, {})).not.toThrow();
  });
});

const LINEAR_UNITS: Record<string, string> = {
  "spaced bullets": '- - -\n\n    <img src="a.png">\n\n',
  "fancy markers": "IV) a\n   ii. b\n(c) ![a](a.png)\n",
  "lazy quote lines": "   ii. x\n\t> <b>y</b> ![a](a.png)\n\n",
  "nested lazy quotes": "> > a\n    - <b>y</b>\n     IV) ![a](a.png)\n\n",
  definitions: "Term <b>t</b>\n:   Definition\n\n      ![a](a.png)\n\n",
  "spaced footnote labels": "[^a b]: x\n\n    ![a](a.png)\n\n",
  "outdented HTML": '> Quotation `\n<img src="a.png">\nend`\n\n',
};

describe("block boundary scaling", () => {
  it.each(Object.entries(LINEAR_UNITS))(
    "packages %s in linear time",
    (_, unit) => {
      const packaged = (count: number) => {
        const source = unit.repeat(count) + "![b](after.png)\n";
        let found: ReturnType<typeof imageReferences> | undefined;
        const time = bestMilliseconds(() => {
          found = imageReferences(source);
        });
        expect(found!.required.at(-1)).toBe("after.png");
        return time;
      };
      // A growth ratio, not an absolute bound, so a slow or instrumented
      // runner does not fail it. Four times the input.
      const small = packaged(400);
      const large = packaged(1_600);
      expect(large).toBeLessThan(Math.max(small, 10) * 8);
    },
  );
});
