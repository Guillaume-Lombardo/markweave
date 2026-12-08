// @vitest-environment node
import {
  lstat,
  mkdir,
  mkdtemp,
  readFile,
  readdir,
  readlink,
  rm,
  symlink,
  writeFile,
} from "node:fs/promises";
import { createServer } from "node:net";
import { tmpdir } from "node:os";
import { join } from "node:path";
import {
  csrfCookieName,
  withBasePath,
  withoutBasePath,
} from "../src/base-path";
import {
  BASE_PATH_DIST_DIR,
  BASE_PATH_PLACEHOLDER,
  MATERIALIZED_DIRECTORY,
  RESERVED_BASE_PATH_SEGMENTS,
  materializeBasePathBuild,
  parsePublicBasePath,
  replaceBasePathPlaceholder,
  stripBasePath,
} from "../src/runtime/base-path.mjs";

const placeholderName = BASE_PATH_PLACEHOLDER.slice(1);

test("the public base path accepts the root and simple prefixes", () => {
  expect(parsePublicBasePath(undefined)).toBe("");
  expect(parsePublicBasePath("")).toBe("");
  expect(parsePublicBasePath("/markweave")).toBe("/markweave");
  expect(parsePublicBasePath("/tools/Mark_weave-2")).toBe(
    "/tools/Mark_weave-2",
  );
  expect(parsePublicBasePath(`/${"a".repeat(127)}`)).toHaveLength(128);
});

test.each([
  ["markweave", "must start with /"],
  ["/markweave/", "must not end with /"],
  ["/", "must not end with /"],
  ["/mark weave", "may contain only"],
  ["/a/../b", "may contain only"],
  ["/a/./b", "may contain only"],
  ["//markweave", "may contain only"],
  ["/markweave?x=1", "may contain only"],
  ["/markweave#top", "may contain only"],
  ["/mark%2fweave", "may contain only"],
  ["/marké", "may contain only"],
  ["/api", "must not start with the application path /api"],
  ["/Convert/tools", "must not start with the application path /convert"],
  ["/_next", "must not start with the application path /_next"],
  [BASE_PATH_PLACEHOLDER, "must not contain the build placeholder"],
  [`${BASE_PATH_PLACEHOLDER}/x`, "must not contain the build placeholder"],
  [
    `/x/a${placeholderName.toUpperCase()}b`,
    "must not contain the build placeholder",
  ],
  [`/${"a".repeat(128)}`, "must be at most 128 characters"],
])("the public base path rejects %j", (value, reason) => {
  expect(() => parsePublicBasePath(value)).toThrow(
    `MARKWEAVE_PUBLIC_BASE_PATH ${reason}`,
  );
});

test("reserved segments cover every root application and public path", async () => {
  const roots = [
    ...(await readdir("app", { withFileTypes: true }))
      .filter((entry) => entry.isDirectory())
      .map((entry) => entry.name),
    ...(await readdir("public")),
  ].filter((name) => /^[A-Za-z0-9_-]+$/u.test(name));
  expect(roots.length).toBeGreaterThan(10);
  for (const name of [...roots, "_frontend", "_next", "api", "health"])
    expect(RESERVED_BASE_PATH_SEGMENTS).toContain(name.toLowerCase());
  const python = await readFile("../src/markweave/public_base_path.py", "utf8");
  const block = /RESERVED_SEGMENTS = frozenset\(\s*\{([^}]*)\}\s*\)/u.exec(
    python,
  );
  expect(block).not.toBeNull();
  const pythonSegments = [...block![1]!.matchAll(/"([^"]+)"/gu)].map(
    (match) => match[1],
  );
  expect(pythonSegments).toEqual([...RESERVED_BASE_PATH_SEGMENTS]);
});

test("stripping a base path keeps only descendants", () => {
  expect(stripBasePath("/convert", "")).toBe("/convert");
  expect(stripBasePath("/markweave", "/markweave")).toBe("/");
  expect(stripBasePath("/markweave/convert", "/markweave")).toBe("/convert");
  expect(stripBasePath("/markweave2/convert", "/markweave")).toBeUndefined();
  expect(stripBasePath("/convert", "/markweave")).toBeUndefined();
  expect(withoutBasePath("/convert", "")).toBe("/convert");
  expect(withoutBasePath("/markweave", "/markweave")).toBe("/");
  expect(withoutBasePath("/markweave/convert", "/markweave")).toBe("/convert");
  expect(withoutBasePath("/markweave2", "/markweave")).toBeUndefined();
});

test("browser paths and the CSRF cookie follow the build prefix", () => {
  expect(withBasePath("/convert")).toBe("/convert");
  expect(withBasePath("/convert", "/markweave")).toBe("/markweave/convert");
  expect(csrfCookieName()).toBe("__Host-md_converter_csrf");
  expect(csrfCookieName("")).toBe("__Host-md_converter_csrf");
  expect(csrfCookieName("/markweave")).toBe("__Secure-md_converter_csrf");
});

test("placeholder replacement covers plain, escaped and JSON-escaped forms", () => {
  const source = [
    `"basePath":"/${placeholderName}"`,
    `"regex":"^\\/${placeholderName}(?:\\/)?$"`,
    `"json":"^\\\\/${placeholderName}(?:\\\\/)?$"`,
    `src="/${placeholderName}/_next/static/a.js"`,
  ].join("\n");
  expect(replaceBasePathPlaceholder(source, "/tools/markweave")).toBe(
    [
      `"basePath":"/tools/markweave"`,
      `"regex":"^\\/tools\\/markweave(?:\\/)?$"`,
      `"json":"^\\\\/tools\\\\/markweave(?:\\\\/)?$"`,
      `src="/tools/markweave/_next/static/a.js"`,
    ].join("\n"),
  );
});

async function writeBuild(appRoot: string) {
  const build = join(appRoot, BASE_PATH_DIST_DIR);
  await mkdir(join(build, "server/app"), { recursive: true });
  await mkdir(join(build, "server/chunks"), { recursive: true });
  await mkdir(join(build, "static/chunks"), { recursive: true });
  await writeFile(join(build, "BUILD_ID"), "build\n");
  await writeFile(
    join(build, "routes-manifest.json"),
    `{"basePath":"/${placeholderName}","regex":"^\\\\/${placeholderName}$"}`,
  );
  await writeFile(
    join(build, "server/app/page.js"),
    `module.exports = "/${placeholderName}/convert";`,
  );
  await writeFile(join(build, "server/chunks/plain.js"), "plain server");
  await writeFile(
    join(build, "static/chunks/linked.js"),
    "unchanged browser asset",
  );
  await writeFile(
    join(build, "static/chunks/prefixed.js"),
    `fetch("/${placeholderName}/api/v1/session")`,
  );
  await symlink(
    "/run/markweave/preview-props.json",
    join(build, "server/preview-props.json"),
  );
  for (const name of ["node_modules", "public"])
    await mkdir(join(appRoot, name));
  for (const name of ["next.config.ts", "package.json", "project-version.mjs"])
    await writeFile(join(appRoot, name), name);
  return build;
}

test("materialization rewrites prefixed files and links the rest", async () => {
  const root = await mkdtemp(join(tmpdir(), "markweave-base-path-"));
  try {
    const appRoot = join(root, "app");
    const temporaryRoot = join(root, "tmp");
    await mkdir(temporaryRoot);
    const build = await writeBuild(appRoot);
    // A previous container run can leave a copy in a persistent emptyDir.
    await mkdir(join(temporaryRoot, MATERIALIZED_DIRECTORY, "stale"), {
      recursive: true,
    });
    const destination = await materializeBasePathBuild(appRoot, "/markweave", {
      temporaryRoot,
    });
    expect(destination).toBe(join(temporaryRoot, MATERIALIZED_DIRECTORY));
    expect((await readdir(temporaryRoot)).sort()).toEqual([
      MATERIALIZED_DIRECTORY,
    ]);
    expect((await readdir(destination)).sort()).toEqual(
      [
        BASE_PATH_DIST_DIR,
        "next.config.ts",
        "node_modules",
        "package.json",
        "project-version.mjs",
        "public",
      ].sort(),
    );
    const output = join(destination, BASE_PATH_DIST_DIR);
    expect(await readFile(join(output, "routes-manifest.json"), "utf8")).toBe(
      '{"basePath":"/markweave","regex":"^\\\\/markweave$"}',
    );
    expect(await readFile(join(output, "server/app/page.js"), "utf8")).toBe(
      'module.exports = "/markweave/convert";',
    );
    expect(
      await readFile(join(output, "static/chunks/prefixed.js"), "utf8"),
    ).toBe('fetch("/markweave/api/v1/session")');
    // Server modules are real files so Node.js resolves their imports here.
    const plain = await lstat(join(output, "server/chunks/plain.js"));
    expect(plain.isFile()).toBe(true);
    expect(plain.mode & 0o777).toBe(0o400);
    expect(await readlink(join(output, "static/chunks/linked.js"))).toBe(
      join(build, "static/chunks/linked.js"),
    );
    expect(await readlink(join(output, "BUILD_ID"))).toBe(
      join(build, "BUILD_ID"),
    );
    expect(await readlink(join(output, "server/preview-props.json"))).toBe(
      "/run/markweave/preview-props.json",
    );
    expect(await readlink(join(destination, "node_modules"))).toBe(
      join(appRoot, "node_modules"),
    );
    expect((await lstat(join(output, "server"))).mode & 0o777).toBe(0o700);
  } finally {
    await rm(root, { recursive: true, force: true });
  }
});

test("materialization rejects unsafe build files and removes its staging copy", async () => {
  const root = await mkdtemp(join(tmpdir(), "markweave-base-path-"));
  const appRoot = join(root, "app");
  const temporaryRoot = join(root, "tmp");
  await mkdir(temporaryRoot);
  const build = await writeBuild(appRoot);
  const invalid = join(build, "server/app/invalid.js");
  const socket = createServer();
  try {
    await expect(
      materializeBasePathBuild(appRoot, "", { temporaryRoot }),
    ).rejects.toThrow("A non-empty base path is required");

    await writeFile(
      invalid,
      Buffer.concat([
        Buffer.from(`/${placeholderName}`),
        Buffer.from([0xff, 0xfe]),
      ]),
    );
    await expect(
      materializeBasePathBuild(appRoot, "/markweave", { temporaryRoot }),
    ).rejects.toThrow("is not UTF-8 text");
    expect(await readdir(temporaryRoot)).toEqual([]);

    await writeFile(invalid, `"${placeholderName}" and /${placeholderName}`);
    await expect(
      materializeBasePathBuild(appRoot, "/markweave", { temporaryRoot }),
    ).rejects.toThrow("keeps an unexpected placeholder");
    expect(await readdir(temporaryRoot)).toEqual([]);

    await rm(invalid);
    const socketPath = join(build, "server/app/socket");
    await new Promise<void>((resolve) => socket.listen(socketPath, resolve));
    await expect(
      materializeBasePathBuild(appRoot, "/markweave", { temporaryRoot }),
    ).rejects.toThrow("Unexpected build entry");
    expect(await readdir(temporaryRoot)).toEqual([]);
  } finally {
    await new Promise((resolve) => socket.close(resolve));
    await rm(root, { recursive: true, force: true });
  }
});
