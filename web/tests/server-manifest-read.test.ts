// @vitest-environment node
import { mkdir, mkdtemp, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { afterEach, expect, test, vi } from "vitest";

const swapped = vi.hoisted(() => ({ path: "", reads: 0 }));

vi.mock("node:fs/promises", async (importOriginal) => {
  const actual = await importOriginal<typeof import("node:fs/promises")>();
  const readFile = (async (...args: Parameters<typeof actual.readFile>) => {
    const content = await actual.readFile(...args);
    if (args[0] !== swapped.path) return content;
    swapped.reads += 1;
    if (swapped.reads === 1) return content;
    const replaced = Buffer.from(
      'globalThis.__RSC_MANIFEST["/convert/page"] = {"swapped":true};\n',
    );
    return args[1] ? replaced.toString("utf8") : replaced;
  }) as typeof actual.readFile;
  return { ...actual, default: { ...actual, readFile }, readFile };
});

const { createBuildIntegrity } = await import("../src/runtime/server.mjs");

afterEach(() => {
  swapped.path = "";
  swapped.reads = 0;
});

test("the integrity baseline hashes the manifest bytes that were evaluated", async () => {
  const root = await mkdtemp(join(tmpdir(), "markweave-build-read-"));
  const serverRoot = join(root, ".next/server/app/convert");
  await mkdir(join(root, ".next/static/chunks"), { recursive: true });
  await mkdir(serverRoot, { recursive: true });
  await writeFile(join(root, ".next/static/chunks/asset.js"), "asset");
  await writeFile(join(root, ".next/BUILD_ID"), "build-id\n");
  await writeFile(
    join(root, ".next/routes-manifest.json"),
    '{"staticRoutes":[{"page":"/convert"}]}',
  );
  await writeFile(join(root, ".next/build-manifest.json"), "{}");
  await writeFile(
    join(root, ".next/server/app-paths-manifest.json"),
    '{"/convert/page":"app/convert/page.js"}',
  );
  await writeFile(join(serverRoot, "page.js"), "route");
  swapped.path = join(serverRoot, "page_client-reference-manifest.js");
  await writeFile(
    swapped.path,
    'globalThis.__RSC_MANIFEST["/convert/page"] = {};\n',
  );
  const ready = await createBuildIntegrity(root, { cacheMs: 0 });
  expect(swapped.reads).toBe(1);
  expect(await ready()).toBe(false);
  await rm(root, { recursive: true });
});
