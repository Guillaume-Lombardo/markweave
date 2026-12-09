import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import JSZip from "jszip";
import {
  AMBIGUOUS_ENTRYPOINT,
  ENTRYPOINT,
  ESCAPING_IMAGE_PATH,
  INVALID_ARCHIVE,
  INVALID_UTF8,
  MISSING_IMAGE,
  MIXED_ARCHIVE_SELECTION,
  PackageError,
  buildPackage,
  droppedFiles,
  imageDestinations,
  imageReferences,
  prepareSelection,
  resolveImagePath,
  selectedFiles,
  type SelectedFile,
} from "../src/conversion/packaging";
import { openTagEnd } from "../src/conversion/markdown-html";
import { fancyListMarker } from "../src/conversion/markdown-block-boundaries";

type References = {
  markdown: {
    markdown: string;
    destinations?: string[];
    error?: string;
    body_destinations?: string[];
  }[];
  resolutions: {
    destination: string;
    path?: string;
    error?: string;
    remote?: boolean;
  }[];
  whitespace: {
    service: string[];
    client: string[];
    divergences: {
      character: string;
      tag_whitespace: { service: boolean; client: boolean };
      tag: {
        source: string;
        service_end: number | null;
        client_end: number | null;
      };
      cases: {
        markdown: string;
        service_destinations: string[];
        client_destinations: string[];
      }[];
    }[];
  };
  list_markers: {
    service_unicode: string;
    service: string[];
    divergences: {
      character: string;
      list_marker: { service: boolean; client: boolean };
      case: {
        markdown: string;
        service_destinations: string[];
        client_destinations: string[];
      };
    }[];
  };
};

// The service's own answers, shared with the Python client and service tests.
const references = JSON.parse(
  readFileSync(
    resolve(__dirname, "../../tests/fixtures/markdown-image-references.json"),
    "utf-8",
  ),
) as References;

describe.each(references.markdown)(
  "image destinations for %#",
  ({ markdown, destinations, body_destinations }) => {
    it("match the service Markdown parser", () => {
      const service = destinations ?? body_destinations ?? [];
      const { required, optional } = imageReferences(markdown);
      expect(imageDestinations(markdown)).toEqual(required);
      if (optional.length === 0) {
        // Exact parity, including order, whenever the browser parsed everything.
        expect(required).toEqual(service);
      } else {
        // Never stricter (required is a subset) and never omitting (the union
        // covers every reference the service validates).
        for (const value of required) expect(service).toContain(value);
        for (const value of service)
          expect([...required, ...optional]).toContain(value);
      }
    });
  },
);

describe.each(references.resolutions)(
  "resolution of $destination",
  ({ destination, path, error, remote }) => {
    it("matches the service path rules and stable messages", () => {
      if (remote) {
        expect(resolveImagePath(destination)).toBeUndefined();
      } else if (error || path === "") {
        // An empty path names no file; the service reports it as missing.
        expect(() => resolveImagePath(destination)).toThrow(
          new PackageError(error ?? MISSING_IMAGE),
        );
      } else {
        expect(resolveImagePath(destination)).toBe(path);
      }
    });
  },
);

// Every code point, outside the BMP included, that `accepts`, as U+XXXX.
function codePoints(accepts: (character: string) => boolean): string[] {
  const points: string[] = [];
  for (let code = 0; code <= 0x10ffff; code++)
    if ((code < 0xd800 || code > 0xdfff) && accepts(String.fromCodePoint(code)))
      points.push(`U+${code.toString(16).toUpperCase().padStart(4, "0")}`);
  return points;
}

describe("HTML whitespace divergences (T216)", () => {
  const { service, client, divergences } = references.whitespace;

  it("records the client's tag whitespace", () => {
    // Probe the client's own open-tag matcher, not only the engine's \s, so a
    // matching change on any code point, divergent or shared, fails.
    expect(
      codePoints((character) => {
        const tag = `<b${character}a=x>`;
        return openTagEnd(tag, 0) === tag.length;
      }),
    ).toEqual(client);
    // markdown-it's other HTML patterns use JavaScript's \s, which must agree.
    expect(codePoints((character) => /^\s$/.test(character))).toEqual(client);
  });

  it("records every code point where the two sides disagree", () => {
    const divergent = [
      ...service.filter((point) => !client.includes(point)),
      ...client.filter((point) => !service.includes(point)),
    ].sort();
    expect(divergences.map(({ character }) => character)).toEqual(divergent);
    for (const { character, tag_whitespace } of divergences) {
      expect(tag_whitespace.service).toBe(service.includes(character));
      expect(tag_whitespace.client).toBe(client.includes(character));
      // Exactly one side treats the character as tag whitespace.
      expect(tag_whitespace.service).not.toBe(tag_whitespace.client);
    }
  });

  describe.each(divergences)("$character", ({ tag, cases }) => {
    it("ends the tag where the recorded client behavior says", () => {
      expect(openTagEnd(tag.source, 0) ?? null).toBe(tag.client_end);
      expect(tag.client_end).not.toBe(tag.service_end);
    });

    it.each(cases)(
      "finds the recorded client destinations in case %#",
      ({ markdown, service_destinations, client_destinations }) => {
        expect(imageReferences(markdown)).toEqual({
          required: client_destinations,
          optional: [],
        });
        expect(client_destinations).not.toEqual(service_destinations);
      },
    );
  });
});

const codeOf = (point: string) => Number.parseInt(point.slice(2), 16);

function expandRanges(ranges: string[]): string[] {
  const label = (value: number) =>
    `U+${value.toString(16).toUpperCase().padStart(4, "0")}`;
  return ranges.flatMap((range) => {
    const [first, last = first] = range.split("..") as [string, string?];
    return Array.from(
      { length: codeOf(last) - codeOf(first) + 1 },
      (_, index) => label(codeOf(first) + index),
    );
  });
}

describe("List-marker divergences (T231)", () => {
  const { service, divergences } = references.list_markers;

  it("records every letter the client reads differently as a list marker", () => {
    // The client reads letter case from the JavaScript engine's Unicode
    // tables, which a browser or Node upgrade can change; this fails until
    // the generator records the new divergences.
    const client = codePoints((character) => fancyListMarker(`${character})`));
    const serviceMarkers = new Set(expandRanges(service));
    const clientMarkers = new Set(client);
    const divergent = [
      ...[...serviceMarkers].filter((point) => !clientMarkers.has(point)),
      ...client.filter((point) => !serviceMarkers.has(point)),
    ].sort((left, right) => codeOf(left) - codeOf(right));
    expect(divergences.map(({ character }) => character)).toEqual(divergent);
    for (const { character, list_marker } of divergences) {
      expect(list_marker.service).toBe(serviceMarkers.has(character));
      expect(list_marker.client).toBe(clientMarkers.has(character));
      expect(list_marker.service).not.toBe(list_marker.client);
    }
  });

  it.each(divergences)(
    "finds the recorded client destinations after $character",
    ({ case: { markdown, service_destinations, client_destinations } }) => {
      expect(imageReferences(markdown)).toEqual({
        required: client_destinations,
        optional: [],
      });
      expect(client_destinations).not.toEqual(service_destinations);
    },
  );
});

test.each([
  [
    "multiline definition",
    "![logo][ref]\n\n[ref]:\n  assets/logo.png\n",
    "assets/logo.png",
  ],
  [
    "container definition",
    "![logo][ref]\n\n> [ref]: assets/logo.png\n",
    "assets/logo.png",
  ],
  ["HTML entity", "![logo](assets/&copy;.png)", "assets/\u00a9.png"],
])(
  "review regression: a %s packages the referenced image",
  async (_name, markdown, image) => {
    const prepared = await prepareSelection([
      entry("doc.md", markdown),
      entry(image),
    ]);
    expect(Object.keys(await members(prepared.file))).toEqual([
      ENTRYPOINT,
      image,
    ]);
  },
);

test("review regression: list-indented code is not an image reference", async () => {
  const markdown = entry("doc.md", "- list\n\n      ![literal](missing.png)");
  expect(await prepareSelection([markdown, entry("other.png")])).toEqual({
    file: markdown.file,
    imageCount: 0,
  });
});

test("metadata images are packaged and unloadable metadata adds nothing", async () => {
  const prepared = await prepareSelection([
    entry("doc.md", "---\nlogo: '![l](meta.png)'\n---\n# Title\n"),
    entry("meta.png"),
  ]);
  expect(Object.keys(await members(prepared.file))).toEqual([
    ENTRYPOINT,
    "meta.png",
  ]);
  expect(imageDestinations("---\na: [\n---\n# Title\n")).toEqual([]);
});

test("a first list item or block quote never opens front matter (T233)", () => {
  for (const markdown of [
    "- a--b ![x](item.png)\nnext line\n",
    "-\ta--b ![x](item.png)\nnext line\n",
    "- > a--b ![x](item.png)\nnext line\n",
    "> - a--b ![x](item.png)\nnext line\n",
    "- - a--b ![x](item.png)\nnext line\n",
    "- ---\n  logo: ![x](item.png)\n  ---\n",
  ])
    expect(imageDestinations(markdown)).toEqual(["item.png"]);
  // Front matter at the first character of the document is still metadata.
  expect(
    imageDestinations("---\nlogo: '![l](meta.png)'\n---\n- a--b item\n"),
  ).toEqual(["meta.png"]);
});

const png = new Uint8Array([0x89, 0x50, 0x4e, 0x47, 1, 2, 3]);

function entry(path: string, content: BlobPart = png): SelectedFile {
  return { file: new File([content], path.split("/").at(-1)!), path };
}

async function members(file: File): Promise<Record<string, Uint8Array>> {
  const archive = await JSZip.loadAsync(await file.arrayBuffer());
  const result: Record<string, Uint8Array> = {};
  for (const name of Object.keys(archive.files))
    result[name] = await archive.file(name)!.async("uint8array");
  return result;
}

test("a folder is rooted, referenced images are packaged and others ignored", async () => {
  const markdown =
    "# Report\n\n![a](assets/a.png)\n![b](./assets/a.png)\n![r](https://example.com/r.png)\n![c](assets/n/c.svg)\n";
  const prepared = await prepareSelection([
    entry("project/report.md", markdown),
    entry("project/assets/a.png"),
    entry("project/assets/n/c.svg", "<svg/>"),
    entry("project/assets/unused.png"),
    entry("project/notes.txt", "ignored"),
  ]);

  expect(prepared.file.name).toBe("report.zip");
  expect(prepared.file.type).toBe("application/zip");
  expect(prepared.imageCount).toBe(2);
  expect(prepared.markdownName).toBe("report.md");
  const packaged = await members(prepared.file);
  expect(Object.keys(packaged)).toEqual([
    ENTRYPOINT,
    "assets/a.png",
    "assets/n/c.svg",
  ]);
  expect(new TextDecoder().decode(packaged[ENTRYPOINT])).toBe(markdown);
  expect(packaged["assets/a.png"]).toEqual(png);
  const archive = await JSZip.loadAsync(await prepared.file.arrayBuffer());
  expect(archive.file("assets/a.png")!.unixPermissions).toBe(0o100644);
});

test("packaging is deterministic for idempotent submissions", async () => {
  const selection = [entry("doc.md", "![x](x.png)"), entry("x.png")];
  const first = await prepareSelection(selection);
  const second = await prepareSelection(selection);

  expect(new Uint8Array(await first.file.arrayBuffer())).toEqual(
    new Uint8Array(await second.file.arrayBuffer()),
  );
});

test("packaging attaches HTML images and keeps the original Markdown bytes", async () => {
  const markdown = '<p><img src="logo.png"></p>\n\n`<img src="example.png">`\n';
  const prepared = await prepareSelection([
    entry("readme.md", markdown),
    entry("logo.png"),
    entry("example.png"),
  ]);
  const packaged = await members(prepared.file);
  expect(Object.keys(packaged)).toEqual([ENTRYPOINT, "logo.png"]);
  expect(new TextDecoder().decode(packaged[ENTRYPOINT])).toBe(markdown);
});

test("a root document.md wins and nested Markdown keeps its own folder", async () => {
  const rooted = await prepareSelection([
    entry("document.md", "![x](x.png)"),
    entry("other.md", "# other"),
    entry("x.png"),
  ]);
  expect(rooted.markdownName).toBe("document.md");
  expect(rooted.file.name).toBe("document.zip");

  const nested = await prepareSelection([
    entry("docs/guide.md", "![x](img/x.png)"),
    entry("docs/img/x.png"),
    entry("img/x.png", "outside"),
  ]);
  expect(Object.keys(await members(nested.file))).toEqual([
    ENTRYPOINT,
    "img/x.png",
  ]);
});

test("a flat selection matches an image by its unique file name", async () => {
  const prepared = await prepareSelection([
    entry("doc.md", "![x](images/x.png)"),
    entry("x.png"),
  ]);
  expect(Object.keys(await members(prepared.file))).toEqual([
    ENTRYPOINT,
    "images/x.png",
  ]);

  await expect(
    prepareSelection([
      entry("doc.md", "![x](images/x.png)"),
      entry("x.png"),
      entry("other/x.png"),
    ]),
  ).rejects.toThrow('Reference: "images/x.png"');
});

test("a single file and Markdown without local images are uploaded unchanged", async () => {
  const single = entry("bundle.zip", "zip");
  expect(await prepareSelection([single])).toEqual({
    file: single.file,
    imageCount: 0,
  });
  const markdown = entry("doc.md", "# Text ![r](https://example.com/r.png)");
  expect(await prepareSelection([markdown, entry("x.png")])).toEqual({
    file: markdown.file,
    imageCount: 0,
  });
});

test.each([
  [[entry("doc.md", "![m](missing.png)"), entry("x.png")], MISSING_IMAGE],
  [[entry("doc.md", "![t](../x.png)"), entry("x.png")], ESCAPING_IMAGE_PATH],
  [
    [entry("docs/doc.md", "![t](../x.png)"), entry("x.png")],
    ESCAPING_IMAGE_PATH,
  ],
  [[entry("doc.md", "![u](notes.txt)"), entry("notes.txt")], MISSING_IMAGE],
  [
    [
      entry("doc.md", "![a](A.png) ![b](a.png)"),
      entry("A.png"),
      entry("a.png"),
    ],
    INVALID_ARCHIVE,
  ],
  [[entry("a.md", "# a"), entry("b.md", "# b")], AMBIGUOUS_ENTRYPOINT],
  [[entry("x.png"), entry("y.png")], AMBIGUOUS_ENTRYPOINT],
  [
    [entry("doc.md", "# d"), entry("bundle.zip", "zip")],
    MIXED_ARCHIVE_SELECTION,
  ],
  [
    [entry("doc.md", new Uint8Array([0xff, 0xfe, 1])), entry("x.png")],
    INVALID_UTF8,
  ],
])("selection %# fails with the stable message", async (selection, message) => {
  await expect(prepareSelection(selection)).rejects.toThrow(message);
});

test("the package builder uses stored entries in path order", async () => {
  const bytes = await buildPackage(
    new TextEncoder().encode("# T"),
    new Map([
      ["z.png", new File([png], "z.png")],
      ["a.png", new File([png], "a.png")],
    ]),
  );
  const archive = await JSZip.loadAsync(bytes);
  expect(Object.keys(archive.files)).toEqual([ENTRYPOINT, "a.png", "z.png"]);
  // Stored entries keep the compression ratio at one for the service limits.
  expect(bytes.length).toBeGreaterThan(png.length * 2);
});

test("input selections keep folder-relative paths", () => {
  const plain = new File(["a"], "a.md");
  const nested = new File(["b"], "b.png");
  Object.defineProperty(nested, "webkitRelativePath", {
    value: "folder/img/b.png",
  });
  expect(selectedFiles([plain, nested])).toEqual([
    { file: plain, path: "a.md" },
    { file: nested, path: "folder/img/b.png" },
  ]);
});

function fileEntry(name: string, file: File): FileSystemFileEntry {
  return {
    file: (resolve: (file: File) => void) => resolve(file),
    isDirectory: false,
    isFile: true,
    name,
  } as unknown as FileSystemFileEntry;
}

function directoryEntry(
  name: string,
  children: FileSystemEntry[],
): FileSystemDirectoryEntry {
  return {
    createReader: () => {
      let read = false;
      return {
        readEntries: (resolve: (entries: FileSystemEntry[]) => void) => {
          resolve(read ? [] : children);
          read = true;
        },
      };
    },
    isDirectory: true,
    isFile: false,
    name,
  } as unknown as FileSystemDirectoryEntry;
}

test("dropped folders are traversed recursively", async () => {
  const markdown = new File(["![x](img/x.png)"], "doc.md");
  const image = new File([png], "x.png");
  const other = { isDirectory: false, isFile: false, name: "special" };
  const transfer = {
    files: [],
    items: [
      {
        webkitGetAsEntry: () =>
          directoryEntry("project", [
            fileEntry("doc.md", markdown),
            directoryEntry("img", [fileEntry("x.png", image)]),
            other as unknown as FileSystemEntry,
          ]),
      },
      { webkitGetAsEntry: () => null },
    ],
  } as unknown as DataTransfer;

  expect(await droppedFiles(transfer)).toEqual([
    { file: markdown, path: "project/doc.md" },
    { file: image, path: "project/img/x.png" },
  ]);
});

test("drops without entry support fall back to the file list", async () => {
  const file = new File(["# d"], "doc.md");
  expect(
    await droppedFiles({ files: [file] } as unknown as DataTransfer),
  ).toEqual([{ file, path: "doc.md" }]);
});

test("optional metadata references are packaged when present and never block", async () => {
  const markdown = [
    "---",
    "list:",
    "  - ![t](tagged.png)",
    "  - '![y](item.png)'",
    "  - '![z](../escape.png)'",
    "  - '![w](absent.png)'",
    "  - '![v](ITEM.png)'",
    "  - '![u](notes.txt)'",
    "---",
    "# Title",
  ].join("\n");
  const references = imageReferences(markdown);
  expect(references.required).toEqual([]);
  expect(references.optional).toContain("item.png");
  const prepared = await prepareSelection([
    entry("doc.md", markdown),
    entry("item.png"),
    entry("ITEM.png"),
    entry("notes.txt", "text"),
  ]);
  // Case-colliding optional images are packaged once, never as an error.
  const packaged = Object.keys(await members(prepared.file));
  expect(packaged).toHaveLength(2);
  expect(packaged[0]).toBe(ENTRYPOINT);
  expect(packaged[1]!.toLowerCase()).toBe("item.png");
});

test("multiline metadata references survive YAML errors and are packaged", async () => {
  // Review round 2 reproduction: the service finds logo.png although the
  // browser's YAML 1.2 parser reports an error for the unquoted tag.
  const markdown = [
    "---",
    "trigger: ![x](extra.png)",
    "logo: |",
    "  ![l][ref]",
    "",
    "  [ref]: logo.png",
    "---",
    "",
  ].join("\n");
  expect(imageReferences(markdown).optional).toContain("logo.png");
  const prepared = await prepareSelection([
    entry("doc.md", markdown),
    entry("logo.png"),
  ]);
  expect(prepared.imageCount).toBe(1);
  expect(Object.keys(await members(prepared.file))).toEqual([
    ENTRYPOINT,
    "logo.png",
  ]);
});

test("packages a BOM-marked Markdown variant and ignores image query and fragment", async () => {
  const markdown = "# Readme\n\n![Logo](logo.png?raw=1#detail)";
  const bytes = Uint8Array.from([
    0xff,
    0xfe,
    ...Array.from(markdown).flatMap((character) => [
      character.charCodeAt(0),
      0,
    ]),
  ]);
  const result = await prepareSelection([
    entry("readme.markdown", bytes),
    entry("logo.png"),
  ]);
  expect(result.file.name).toBe("readme.zip");
  expect(result.imageCount).toBe(1);
});
