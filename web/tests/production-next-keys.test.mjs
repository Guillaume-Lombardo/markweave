import assert from "node:assert/strict";
import { execFile, spawn } from "node:child_process";
import { createHash, randomBytes } from "node:crypto";
import {
  cp,
  mkdir,
  mkdtemp,
  readFile,
  rm,
  stat,
  symlink,
  writeFile,
} from "node:fs/promises";
import { join, resolve } from "node:path";
import { test } from "node:test";
import { setTimeout as delay } from "node:timers/promises";
import { promisify } from "node:util";
import htmlParser from "next/dist/compiled/node-html-parser/index.js";

const execute = promisify(execFile);
const webRoot = resolve(import.meta.dirname, "..");
const repository = resolve(webRoot, "..");
const containerScratch = process.env.MARKWEAVE_NEXT_KEYS_TEST_DIR;
const page = "http://127.0.0.1:31962";
const probe = "http://127.0.0.1:31963/_frontend/health/ready";

async function buildFixture(project, env) {
  const app = join(project, "app");
  await mkdir(app);
  await symlink(join(webRoot, "node_modules"), join(project, "node_modules"));
  await mkdir(join(project, "src"));
  await symlink(join(webRoot, "src/runtime"), join(project, "src/runtime"));
  await cp(join(webRoot, "server.mjs"), join(project, "server.mjs"));
  await writeFile(
    join(project, "package.json"),
    '{"private":true,"type":"module"}',
  );
  await writeFile(
    join(project, "next.config.mjs"),
    `export default { turbopack: { root: ${JSON.stringify(containerScratch ? "/" : repository)} } };`,
  );
  await writeFile(
    join(app, "layout.js"),
    "export default function Layout({ children }) { return <html><body>{children}</body></html>; }",
  );
  await writeFile(
    join(app, "page.js"),
    `import { redirect } from "next/navigation";
export default async function Page({ searchParams }) {
  const { value = "empty" } = await searchParams;
  async function submit() {
    "use server";
    redirect("/?saved=" + encodeURIComponent(value));
  }
  return <form action={submit}><button>Save</button></form>;
}
`,
  );
  await execute(
    process.execPath,
    [join(webRoot, "node_modules/next/dist/bin/next"), "build", project],
    { env },
  );
  await execute(
    process.execPath,
    [
      join(webRoot, "scripts/prepare-runtime-build.mjs"),
      join(project, ".next"),
    ],
    { env },
  );
}

async function submitForm(project, env, previousFields) {
  const server = spawn(process.execPath, ["server.mjs"], {
    cwd: project,
    env,
    stdio: ["ignore", "inherit", "inherit"],
  });
  const exited = new Promise((resolveExit) => server.once("exit", resolveExit));
  try {
    for (let attempt = 0; attempt < 50; attempt += 1) {
      if (server.exitCode !== null) break;
      const readiness = await fetch(probe, {
        signal: AbortSignal.timeout(1000),
      }).catch(() => undefined);
      if (readiness?.ok) {
        const previewPath = join(project, ".next/server/preview-props.json");
        const preview = await readFile(previewPath);
        assert.equal((await stat(previewPath)).mode & 0o777, 0o600);
        const rendered = await fetch(
          `${page}/?value=deployment-specific-closure`,
        );
        assert.equal(rendered.status, 200);
        const document = htmlParser.parse(await rendered.text());
        const fields = new FormData();
        for (const input of document.querySelectorAll("form input[name]"))
          fields.append(
            input.getAttribute("name"),
            input.getAttribute("value"),
          );
        const response = await fetch(page, {
          method: "POST",
          headers: { Origin: page },
          body: previousFields ?? fields,
          redirect: "manual",
        });
        assert.equal(response.status, 303);
        assert.equal(
          response.headers.get("location"),
          "/?saved=deployment-specific-closure",
        );
        return {
          fields,
          previewFingerprint: createHash("sha256")
            .update(preview)
            .digest("hex"),
        };
      }
      await delay(100);
    }
    throw new Error("Server Action production fixture did not become ready");
  } finally {
    server.kill("SIGTERM");
    await exited;
  }
}

test("the secret-free production build runs a Server Action with each deployment's keys", async () => {
  const scratch = containerScratch ?? join(repository, ".agent-tmp");
  await mkdir(scratch, { recursive: true });
  const project = await mkdtemp(join(scratch, "next-keys-"));
  try {
    const env = {
      ...process.env,
      HOSTNAME: "127.0.0.1",
      NEXT_TELEMETRY_DISABLED: "1",
      NODE_ENV: "production",
      PORT: "31962",
      PROBE_PORT: "31963",
      TMPDIR: project,
    };
    delete env.NEXT_SERVER_ACTIONS_ENCRYPTION_KEY;
    await buildFixture(project, env);
    await assert.rejects(
      execute(process.execPath, ["server.mjs"], {
        cwd: project,
        env: { ...env, TMPDIR: join(project, "unexpected-tmpdir") },
        timeout: 5000,
      }),
      /Set TMPDIR=\/tmp and use the preview manifest symlink shipped in the frontend image/,
    );
    await assert.rejects(
      execute(process.execPath, ["server.mjs"], {
        cwd: project,
        env: { ...env, MARKWEAVE_FRONTEND_KEY: "invalid" },
        timeout: 5000,
      }),
      /MARKWEAVE_FRONTEND_KEY must be 32 bytes encoded as standard Base64/,
    );
    const key = randomBytes(32).toString("base64");
    const first = await submitForm(project, {
      ...env,
      MARKWEAVE_FRONTEND_KEY: key,
    });
    const second = await submitForm(project, {
      ...env,
      MARKWEAVE_FRONTEND_KEY: randomBytes(32).toString("base64"),
    });
    const restarted = await submitForm(
      project,
      { ...env, MARKWEAVE_FRONTEND_KEY: key },
      first.fields,
    );
    assert.ok(
      first.previewFingerprint !== second.previewFingerprint,
      "separate deployments share preview keys",
    );
    assert.ok(
      first.previewFingerprint === restarted.previewFingerprint,
      "configured preview keys changed on restart",
    );
  } finally {
    await rm(project, { recursive: true, force: true });
  }
});
