import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";
import { chromium } from "playwright-core";
import { openAccountMenu } from "./browser-helpers.mjs";

// A reverse proxy publishes Markweave below /markweave on this origin and
// answers /other/* itself, like another application on the same host.
const origin = "http://localhost:3100";
const prefix = "/markweave";
const app = `${origin}${prefix}`;
const scenario = process.env.MARKWEAVE_E2E_BASE_PATH_SCENARIO;
const profile = process.env.MARKWEAVE_E2E_PROFILE;

function sameOriginPaths(context) {
  const paths = [];
  context.on("request", (request) => {
    const url = new URL(request.url());
    if (url.origin === origin) paths.push(url.pathname);
  });
  return paths;
}

function assertPrefixed(paths) {
  assert.ok(paths.length > 0, "the browser made no same-origin request");
  const outside = paths.filter(
    (path) => path !== prefix && !path.startsWith(`${prefix}/`),
  );
  assert.deepEqual(outside, [], "a request left the public base path");
}

async function assertCookieScope(context) {
  const cookies = await context.cookies();
  const names = cookies.map((cookie) => cookie.name).sort();
  assert.ok(names.includes("md_converter_session"), names.join(","));
  assert.ok(names.includes("__Secure-md_converter_csrf"), names.join(","));
  for (const cookie of cookies) {
    assert.equal(cookie.path, prefix, `${cookie.name} is not scoped to the prefix`);
    assert.ok(!cookie.name.startsWith("__Host-"), cookie.name);
  }
  // Another application on the same host receives none of these cookies.
  const page = await context.newPage();
  try {
    const other = await page.goto(`${origin}/other/cookies`);
    assert.equal(other.status(), 200);
    assert.equal(await page.locator("body").innerText(), "cookie=[]");
  } finally {
    await page.close();
  }
}

async function signIn(page, username, password) {
  await page.goto(app, { waitUntil: "networkidle" });
  await page.waitForURL(`${app}/login`);
  await page.locator('input[name="username"]').fill(username);
  await page.locator('input[name="password"]').fill(password);
  await Promise.all([
    page.waitForURL(`${app}/convert`),
    page.getByRole("button", { name: "Sign in" }).click(),
  ]);
  await page.getByRole("heading", { name: "Source" }).waitFor();
}

async function signOut(page) {
  await openAccountMenu(page);
  await Promise.all([
    page.waitForURL(`${app}/login`),
    page.getByRole("button", { name: "Sign out" }).click(),
  ]);
  const session = await page.request.get(`${app}/api/v1/session`);
  assert.equal(session.status(), 401);
}

async function convertAndDownload(page) {
  // Each proxy scenario reuses the account, so its history keeps the earlier
  // scenario's job; a per-scenario name keeps every locator unambiguous.
  const stem = `base-path-${scenario}`;
  const dropped = await page.evaluate((name) => {
    const input = document.querySelector('input[name="source"]');
    const dropZone = input?.closest("[data-source-dropzone]");
    if (!(dropZone instanceof HTMLDivElement))
      throw new Error("source drop zone missing");
    const transfer = new DataTransfer();
    transfer.items.add(
      new File(["# Prefixed final-image conversion\n"], `${name}.md`, {
        type: "text/markdown",
      }),
    );
    dropZone.dispatchEvent(
      new DragEvent("drop", {
        bubbles: true,
        cancelable: true,
        dataTransfer: transfer,
      }),
    );
    return true;
  }, stem);
  assert.equal(dropped, true);
  await page.getByText(`${stem}.md`, { exact: true }).waitFor();
  const accepted = page.waitForResponse(
    (response) =>
      response.url() === `${app}/api/v1/conversions` &&
      response.request().method() === "POST",
  );
  await page.getByRole("button", { name: "Convert" }).click();
  assert.equal((await accepted).status(), 202);
  const download = page.getByRole("button", { name: /^Download \.docx$/ });
  await download.waitFor({ timeout: 180_000 });
  const [saved] = await Promise.all([
    page.waitForEvent("download"),
    download.click(),
  ]);
  assert.equal(saved.suggestedFilename(), `${stem}.docx`);
  const bytes = await readFile(await saved.path());
  assert.deepEqual([...bytes.subarray(0, 4)], [0x50, 0x4b, 0x03, 0x04]);
}

async function visitWorkspaces(page) {
  const primary = page.getByRole("navigation", { name: "Primary" });
  for (const [name, path] of [
    ["2pptx", "/presentations"],
    ["2md, Experimental", "/revert"],
    ["Templates", "/templates"],
  ]) {
    await Promise.all([
      page.waitForURL(`${app}${path}`),
      primary.getByRole("link", { name }).click(),
    ]);
  }
  await openAccountMenu(page);
  await Promise.all([
    page.waitForURL(`${app}/admin`),
    page.getByRole("link", { name: "Administration" }).click(),
  ]);

  // Composer is a native document navigation with its own CSP.
  const composer = page.waitForResponse(
    (response) => response.url() === `${app}/composer`,
  );
  await Promise.all([
    page.waitForURL(`${app}/composer`),
    primary.getByRole("link", { name: "Composer", exact: true }).click(),
  ]);
  const csp = (await composer).headers()["content-security-policy"];
  assert.match(csp, /frame-src 'self'/);
  await page.getByRole("heading", { level: 1 }).first().waitFor();
  await Promise.all([
    page.waitForURL(`${app}/composer/library`),
    primary.getByRole("link", { name: "Library" }).click(),
  ]);

  const frame = await page.request.get(`${app}/composer-preview`);
  assert.equal(frame.status(), 200);
  const frameHtml = await frame.text();
  assert.match(frameHtml, /src="\/markweave\/composer-preview\/jszip\.js"/);
  const frameScript = await page.request.get(
    `${app}/composer-preview/jszip.js`,
  );
  assert.equal(frameScript.status(), 200);
}

async function assertOperationalPaths(page) {
  const schema = await page.request.get(`${app}/openapi.json`);
  assert.equal(schema.status(), 200);
  assert.deepEqual((await schema.json()).servers, [{ url: prefix }]);
  const docs = await page.request.get(`${app}/docs`);
  assert.equal(docs.status(), 200);
  assert.match(await docs.text(), /'\/markweave\/openapi\.json'/);
  for (const path of ["/health/live", "/health/ready"])
    assert.equal((await page.request.get(`${app}${path}`)).status(), 200);
  assert.equal(
    (await page.request.get(`${app}/_frontend/health/ready`)).status(),
    404,
  );
  const foreign = await fetch(`${app}/api/v1/login`, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      Origin: "http://attacker.example",
    },
    body: JSON.stringify({ username: "e2e-admin", password: "e2e-admin-password" }),
  });
  assert.equal(foreign.status, 403);
  assert.equal(foreign.headers.get("set-cookie"), null);
}

async function passwordJourney(browser) {
  const context = await browser.newContext({ serviceWorkers: "block" });
  const paths = sameOriginPaths(context);
  const page = await context.newPage();
  await signIn(page, "e2e-admin", "e2e-admin-password");
  await assertCookieScope(context);
  await convertAndDownload(page);
  await visitWorkspaces(page);
  await assertOperationalPaths(page);
  await signOut(page);
  assertPrefixed(paths.filter((path) => path !== "/other/cookies"));
  await context.close();
}

async function oidcJourney(browser) {
  const context = await browser.newContext({ serviceWorkers: "block" });
  const paths = sameOriginPaths(context);
  const page = await context.newPage();
  await page.goto(`${app}/login`, { waitUntil: "networkidle" });
  const sso = page.getByRole("link", { name: "Continue with SSO" });
  assert.equal(await sso.getAttribute("href"), `${prefix}/api/v1/auth/oidc/login`);
  const start = await page.request.get(`${app}/api/v1/auth/oidc/login`, {
    maxRedirects: 0,
  });
  assert.equal(start.status(), 303);
  const flowCookie = start
    .headersArray()
    .filter(({ name }) => name.toLowerCase() === "set-cookie")
    .map(({ value }) => value)
    .join("\n");
  assert.match(flowCookie, /^__Secure-markweave_oidc=/);
  assert.match(flowCookie, /Path=\/markweave/);
  const authorization = new URL(start.headers().location);
  assert.equal(
    authorization.searchParams.get("redirect_uri"),
    `${app}/api/v1/auth/oidc/callback`,
  );
  authorization.searchParams.set("case", "near-expiry");
  await page.goto(authorization.toString());
  await page.waitForURL(`${app}/convert`);
  await page.getByRole("heading", { name: "Source" }).waitFor();
  assert.equal((await page.request.get(`${app}/api/v1/session`)).status(), 200);
  await assertCookieScope(context);
  await signOut(page);
  // A rejected identity returns to the prefixed sign-in page.
  const failed = await page.request.get(`${app}/api/v1/auth/oidc/login`, {
    maxRedirects: 0,
  });
  const invalid = new URL(failed.headers().location);
  invalid.searchParams.set("case", "invalid-signature");
  await page.goto(invalid.toString());
  await page.getByText("Single sign-on failed.").waitFor();
  assert.equal(new URL(page.url()).pathname, `${prefix}/login`);
  assertPrefixed(paths.filter((path) => path !== "/other/cookies"));
  await context.close();
}

test(
  "the final images serve every browser workflow below a reverse-proxy prefix",
  { timeout: 600_000 },
  async () => {
    assert.ok(["standalone", "distributed"].includes(profile));
    assert.ok(["forward", "strip", "oidc"].includes(scenario));
    const browser = await chromium.launch({
      executablePath:
        process.env.MARKWEAVE_E2E_CHROMIUM || "/usr/bin/google-chrome-stable",
      headless: true,
    });
    try {
      if (scenario === "oidc") await oidcJourney(browser);
      else await passwordJourney(browser);
    } finally {
      await browser.close();
    }
  },
);
