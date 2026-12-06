import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { chmod, mkdtemp, rm, stat, writeFile } from "node:fs/promises";
import { request } from "node:http";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";
import { chromium } from "playwright-core";
import { login, openAccountMenu, sessionRequest } from "./browser-helpers.mjs";

const baseUrl = "http://localhost:3100";
const cliUrl = "http://127.0.0.1:3100";
const scanner = /^mwk_[a-f0-9]{32}_[A-Za-z0-9_-]{43}$/;

async function duplicateBearerStatus(cookie, bearer) {
  return new Promise((resolve, reject) => {
    const outbound = request(baseUrl + "/api/v1/whoami", {
      headers: { Cookie: cookie, Authorization: ["Basic test", bearer] },
      timeout: 10_000,
    }, (response) => {
      response.resume();
      resolve(response.statusCode);
    });
    outbound.on("timeout", () => outbound.destroy(new Error("Authorization probe timed out")));
    outbound.on("error", reject);
    outbound.end();
  });
}

test("create in the browser, convert through the API, use the installed CLI, and revoke", async () => {
  const profile = process.env.MARKWEAVE_E2E_PROFILE;
  assert.ok(profile === "standalone" || profile === "distributed");
  const browser = await chromium.launch({
    executablePath: process.env.MARKWEAVE_E2E_CHROMIUM || "/usr/bin/google-chrome-stable",
    headless: true,
  });
  const directory = await mkdtemp(join(tmpdir(), "api-token-e2e-"));
  try {
    const newContext = () => browser.newContext({ baseURL: baseUrl, serviceWorkers: "block" });
    const adminPage = await (await newContext()).newPage();
    await login(adminPage, baseUrl, "e2e-admin", "e2e-admin-password");
    const alice = "token-e2e-alice-" + profile;
    const bob = "token-e2e-bob-" + profile;
    const password = "Token-E2E-" + profile;
    for (const username of [alice, bob]) {
      const account = await sessionRequest(adminPage, "/api/v1/admin/users", {
        method: "POST",
        mutate: true,
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ username, password }),
      });
      assert.equal(account.status, 201);
    }
    const bobPage = await (await newContext()).newPage();
    await login(bobPage, baseUrl, bob, password);
    const context = await newContext();
    await context.grantPermissions(["clipboard-read", "clipboard-write"]);
    const page = await context.newPage();
    await login(page, baseUrl, alice, password);
    await openAccountMenu(page);
    await page.getByRole("link", { name: "Account / API tokens", exact: true }).click();
    await page.getByRole("button", { name: "New token" }).click();
    const name = "Final image conversion token";
    await page.getByLabel("Token name").fill(name);
    await page.getByRole("button", { name: "Create token" }).click();
    const secretField = page.getByLabel("New token, shown once");
    const secret = await secretField.inputValue();
    assert.ok(scanner.test(secret), "token format");
    await page.getByRole("button", { name: "Copy token", exact: true }).click();
    await page.getByRole("button", { name: "Copied", exact: true }).waitFor();
    assert.ok(await page.evaluate(async (value) => await navigator.clipboard.readText() === value, secret), "clipboard token");
    await page.evaluate(() => navigator.clipboard.writeText(""));
    await page.getByRole("button", { name: "Dismiss" }).click();
    await secretField.waitFor({ state: "detached" });
    await page.reload();
    await page.getByText(name, { exact: true }).waitFor();
    assert.equal(await secretField.count(), 0);

    const headers = { Authorization: "Bearer " + secret };
    const identify = () => fetch(baseUrl + "/api/v1/whoami", { headers });
    assert.equal((await identify()).status, 200);
    assert.equal((await fetch(baseUrl + "/api/v1/admin/users", { headers })).status, 403);
    assert.equal((await fetch(baseUrl + "/api/v1/tokens", { headers })).status, 401);
    const sessionCookie = (await context.cookies()).find(({ name }) => name === "md_converter_session");
    assert.ok(sessionCookie, "session cookie exists");
    assert.equal(await duplicateBearerStatus(sessionCookie.name + "=" + sessionCookie.value, headers.Authorization), 401);

    const form = new FormData();
    form.set("source", new Blob(["# Forward conversion under an API token"]), "token.md");
    form.set("output", "docx");
    const submitted = await fetch(baseUrl + "/api/v1/conversions", { method: "POST", headers, body: form });
    assert.equal(submitted.status, 202);
    const id = (await submitted.json()).id;

    const ambient = { ...process.env };
    delete ambient.MARKWEAVE_API_TOKEN;
    const run = (args, token, expected = 0) => {
      const result = spawnSync("/opt/md-converter/venv/bin/markweave", ["--json", ...args], {
        encoding: "utf8",
        timeout: 65_000,
        env: {
          ...ambient,
          XDG_STATE_HOME: directory,
          ...(token ? { MARKWEAVE_API_TOKEN: token } : {}),
        },
      });
      assert.equal(result.status, expected);
      assert.ok(!result.stdout.includes(secret) && !result.stderr.includes(secret), "CLI output is secret-free");
      return JSON.parse(expected === 0 ? result.stdout : result.stderr);
    };

    run(["profile", "set", "--url", cliUrl]);
    assert.equal(run(["whoami"], secret).username, alice);
    const tokenFile = join(directory, "credential");
    await writeFile(tokenFile, secret + "\n", { mode: 0o600 });
    await chmod(tokenFile, 0o640);
    assert.equal(run(["--token-file", tokenFile, "whoami"], undefined, 1).error.code, "api_token_file_unsafe");
    await chmod(tokenFile, 0o600);
    assert.equal(run(["--token-file", tokenFile, "whoami"]).username, alice);
    run(["--token-file", tokenFile, "profile", "set", "--url", cliUrl, "--save-token"]);
    assert.equal((await stat(join(directory, "markweave", "profiles", "default.json"))).mode & 0o777, 0o600);
    assert.equal(run(["whoami"]).username, alice);
    assert.equal(run(["--timeout", "60", "jobs", "wait", id]).state, "succeeded");
    const resultPath = "/api/v1/conversions/" + id + "/result";
    assert.equal((await sessionRequest(bobPage, resultPath)).status, 404);
    const document = await fetch(baseUrl + resultPath, { headers });
    assert.equal(document.status, 200);
    assert.ok(Buffer.from(await document.arrayBuffer()).subarray(0, 4)
      .equals(Buffer.from([0x50, 0x4b, 0x03, 0x04])), "DOCX is a ZIP package");

    const row = page.getByRole("listitem").filter({ hasText: name });
    await row.getByRole("button", { name: `Revoke ${name}`, exact: true }).click();
    const confirmation = page.getByRole("dialog", { name: "Revoke token?" });
    await confirmation.getByRole("button", { name: "Revoke token", exact: true }).click();
    await row.getByText(/^Revoked/).waitFor();
    assert.equal((await identify()).status, 401);
    assert.equal(run(["whoami"], undefined, 1).error.code, "invalid_api_token");
  } finally {
    await browser.close();
    await rm(directory, { recursive: true, force: true });
  }
});
