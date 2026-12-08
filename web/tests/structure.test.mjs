import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { mkdtemp, readFile, readdir, rm, stat } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { test } from "node:test";

test("Next.js 16 uses only the reviewed proxy interception hook", async () => {
  const source = await readFile("proxy.ts", "utf8");
  assert.match(source, /export function proxy\s*\(/);
  assert.doesNotMatch(source, /export function middleware\s*\(/);
  await assert.rejects(stat("middleware.ts"), { code: "ENOENT" });
});

test("direct dependencies and package manager use exact reviewed versions", async () => {
  const manifest = JSON.parse(await readFile("package.json", "utf8"));
  const workspaceManifest = JSON.parse(
    await readFile("../package.json", "utf8"),
  );
  assert.equal(manifest.packageManager, undefined);
  assert.equal(
    workspaceManifest.packageManager,
    "pnpm@11.25.0+sha224.c69bc375107d8eef668fbe1ebab8b3a34253dc594dff6a0a36d8a16c",
  );
  assert.equal(manifest.engines.node, ">=24.19.0 <25");
  assert.equal(workspaceManifest.engines.node, manifest.engines.node);
  assert.equal(manifest.dependencies.next, "16.5.0");
  assert.equal(manifest.devDependencies.typescript, "6.0.3");
  assert.equal(manifest.devDependencies.tailwindcss, "4.3.5");
  for (const dependencies of [
    manifest.dependencies,
    manifest.devDependencies,
  ]) {
    for (const version of Object.values(dependencies))
      assert.match(version, /^\d+\.\d+\.\d+$/);
  }
});

test("generated production bindings and fixture are byte-identical", async () => {
  for (const file of ["index.ts", "types.gen.ts", "valibot.gen.ts"]) {
    assert.equal(
      await readFile(`src/api/generated/${file}`, "utf8"),
      await readFile(`tests/fixtures/generated/${file}`, "utf8"),
    );
  }
});

test("tooling and runtime preserve the reviewed production configuration", async () => {
  const manifest = JSON.parse(await readFile("package.json", "utf8"));
  assert.match(manifest.scripts.check, /pnpm run typegen.*pnpm run typecheck/);
  const eslint = await readFile("eslint.config.mjs", "utf8");
  for (const ignored of ["build/**", "next-env.d.ts", "out/**"])
    assert.ok(eslint.includes(JSON.stringify(ignored)));
  const container = await readFile("Containerfile", "utf8");
  assert.match(
    container,
    /COPY --from=build --chown=0:0[^\n]+next\.config\.ts/,
  );
  assert.match(
    container,
    /COPY --from=build --chown=0:0[^\n]+web\/\.next \.\/\.next/,
  );
  // One image serves both root and prefixed deployments: the placeholder
  // build is prepared like the root build and ships beside it.
  assert.match(container, /prepare-runtime-build\.mjs web\/\.next-base-path/);
  assert.match(
    container,
    /COPY --from=build --chown=0:0[^\n]+web\/\.next-base-path \.\/\.next-base-path/,
  );
  for (const ignored of [".next-base-path/**"])
    assert.ok(eslint.includes(JSON.stringify(ignored)), ignored);
  assert.match(container, /COPY --chown=0:0 web\/router\.mjs \.\/router\.mjs/);
  // Sharp's whole @img family, not only its native builds, leaves the image.
  for (const pruned of [
    "node_modules/.pnpm/sharp@*",
    "node_modules/.pnpm/@img+*",
    "node_modules/.pnpm/node_modules/@img",
    "node_modules/@img",
  ])
    assert.ok(container.includes(`/opt/markweave-web-production/${pruned} `));
  const generator = await readFile("scripts/generate-openapi.mjs", "utf8");
  assert.doesNotMatch(generator, /process\.exit\s*\(/);
  assert.match(generator, /result\.error/);
  assert.match(generator, /finally\s*\{[\s\S]*rmSync\(/);
});

test("the web configuration disables Next.js image optimization", async () => {
  const { default: config } = await import("../next.config.ts");
  assert.equal(config.images.unoptimized, true);
});

test("binding generation reports spawn failures and cleans its temporary tree", async () => {
  const temporary = await mkdtemp(join(tmpdir(), "markweave-generator-test-"));
  const result = spawnSync(
    process.execPath,
    ["scripts/generate-openapi.mjs", "--check"],
    {
      cwd: process.cwd(),
      encoding: "utf8",
      env: {
        ...process.env,
        MARKWEAVE_OPENAPI_TS_BIN: join(temporary, "missing-generator"),
        TMPDIR: temporary,
      },
    },
  );
  assert.equal(result.status, 1);
  assert.match(result.stderr, /ENOENT/);
  assert.deepEqual(await readdir(temporary), []);
  await rm(temporary, { recursive: true });
});

test("no application route duplicates the FastAPI API", async () => {
  await assert.rejects(stat("app/api"), { code: "ENOENT" });
  const nextConfig = await readFile("next.config.ts", "utf8");
  assert.doesNotMatch(nextConfig, /rewrites|redirects|headers\s*\(/);
});

test("application styles do not use Tailwind slate utilities", async () => {
  for (const root of ["src", "app", "components"]) {
    const files = await readdir(root, { recursive: true });
    for (const file of files.filter((name) =>
      /\.(?:tsx?|jsx?|css)$/.test(name),
    )) {
      const path = join(root, file);
      assert.doesNotMatch(
        await readFile(path, "utf8"),
        /\bslate-\d{2,3}\b/,
        path,
      );
    }
  }
});

test("shell links target only delivered application routes", async () => {
  const shell = await readFile("components/primitives.tsx", "utf8");
  const destinations = [
    ...[
      ...shell.matchAll(/<(?:NavigationLink|a|Link)\b[^>]*\bhref="(\/[^"]+)"/g),
    ].map((match) => match[1]),
    ...[...shell.matchAll(/\["[^"]+", "(\/[^"]+)", "[^"]+"\]/g)].map(
      (match) => match[1],
    ),
  ];
  assert.deepEqual([...new Set(destinations)].sort(), [
    "/admin",
    "/composer",
    "/composer/authors",
    "/composer/connections",
    "/composer/fill-templates",
    "/composer/library",
    "/convert",
    "/presentations",
    "/revert",
    "/templates",
    "/tokens",
  ]);
  for (const destination of destinations)
    assert.ok((await stat(`app${destination}`)).isDirectory());
  assert.ok((await stat("app/users")).isDirectory());
});

test("Revert remains a browser-only same-origin FastAPI client", async () => {
  const controller = await readFile("src/reversion/controller.ts", "utf8");
  const workspace = await readFile("src/reversion/workspace.tsx", "utf8");
  assert.match(controller, /"\/api\/v1\/reversions\/capabilities"/);
  assert.match(controller, /"\/api\/v1\/reversions"/);
  assert.doesNotMatch(controller, /https?:\/\//);
  for (const source of [controller, workspace])
    assert.doesNotMatch(source, /localStorage|sessionStorage|indexedDB/);
  await assert.rejects(stat("app/api"), { code: "ENOENT" });
});

test("authentication keeps authority and secrets outside browser persistence", async () => {
  const controller = await readFile("src/auth/controller.ts", "utf8");
  const context = await readFile("src/auth/context.tsx", "utf8");
  const cleanup = await readFile("src/auth/local-drafts.ts", "utf8");
  for (const source of [controller, context]) {
    assert.doesNotMatch(source, /localStorage|sessionStorage|indexedDB/);
    assert.doesNotMatch(source, /setInterval|setTimeout/);
  }
  assert.match(controller, /clearOwnerDraftInputs\(previous\.user\.id\)/);
  assert.match(
    controller,
    /ownerId\s*\?\s*Promise\.resolve\(\)\.then\(\(\) => clearOwnerDraftInputs\(ownerId\)\)/,
  );
  assert.match(cleanup, /key\?\.startsWith\("composer:"\)/);
  assert.match(cleanup, /key\.split\(":"\)\[2\] === ownerId/);
  assert.match(cleanup, /sessionStorage\.removeItem\(key\)/);
  assert.doesNotMatch(
    cleanup,
    /sessionStorage\.setItem|localStorage|indexedDB/,
  );
  assert.doesNotMatch(controller, /session_token|sessionToken/);
  assert.doesNotMatch(context, /session_token|sessionToken/);
  await assert.rejects(stat("app/api"), { code: "ENOENT" });
  assert.deepEqual(
    (await readdir("app", { recursive: true }))
      .filter((path) => /(?:route\.(?:js|ts)|actions?\.(?:js|ts))$/.test(path))
      .sort(),
    ["composer-preview/route.ts", "foundation-response/route.ts"],
  );
});

test("application sources use the shared type scale, border tokens and buttons", async () => {
  for (const root of ["app", "components", "src"]) {
    const files = await readdir(root, { recursive: true, withFileTypes: true });
    for (const file of files) {
      if (!file.isFile() || !/\.(?:css|[jt]sx?|mjs)$/.test(file.name)) continue;
      const path = join(file.parentPath, file.name);
      const source = await readFile(path, "utf8");
      assert.doesNotMatch(source, /\btext-(?:xl|3xl)\b/, path);
      assert.doesNotMatch(source, /border-muted/, path);
      if (path === join("app", "composer-preview", "route.ts")) {
        // The isolated preview serves its own static HTML and CSS.
        assert.doesNotMatch(
          source,
          /<button\b(?![^>]*\bdata-variant="secondary")/,
          path,
        );
      } else {
        assert.equal(
          [...source.matchAll(/<button\b/g)].length,
          path === join("components", "primitives.tsx") ? 1 : 0,
          path,
        );
      }
    }
  }
});
