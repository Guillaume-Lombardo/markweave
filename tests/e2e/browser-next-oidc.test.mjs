import { openAccountMenu } from "./browser-helpers.mjs";
import assert from "node:assert/strict";
import test from "node:test";
import { chromium } from "playwright-core";
import { login, sessionRequest } from "./browser-helpers.mjs";

const origin = "http://localhost:3100";
const idp = "http://localhost:8180";
const callback = "/api/v1/auth/oidc/callback";
const userId = "92000000-0000-4000-8000-000000000002";
const adminGroup = "92000000-0000-4000-8000-000000000001";
const employeeGroup = "92000000-0000-4000-8000-000000000003";

async function openKeycloak(page) {
  await page.goto(origin + "/login");
  await page.getByRole("link", { name: "Continue with SSO" }).click();
}

async function submitKeycloak(page) {
  await page.locator("#username").fill("sso-employee");
  await page.locator("#password").fill("oidc-e2e-employee-password");
  await page.locator("#kc-login").click();
}

async function changeGroup(groupId, method) {
  const credential = await fetch(idp + "/realms/master/protocol/openid-connect/token", {
    method: "POST",
    body: new URLSearchParams({
      grant_type: "password",
      client_id: "admin-cli",
      username: "test-operator",
      password: "oidc-e2e-operator-password",
    }),
  });
  assert.equal(credential.status, 200);
  const { access_token } = await credential.json();
  const response = await fetch(
    idp + "/admin/realms/markweave-e2e/users/" + userId + "/groups/" + groupId,
    { method, headers: { Authorization: "Bearer " + access_token } },
  );
  assert.equal(response.status, 204);
}

test("Keycloak login, Link SSO, replay, group removal and local deactivation", async () => {
  assert.ok(["standalone", "distributed"].includes(process.env.MARKWEAVE_E2E_PROFILE));
  const browser = await chromium.launch({
    executablePath: process.env.MARKWEAVE_E2E_CHROMIUM || "/usr/bin/google-chrome-stable",
    headless: true,
    chromiumSandbox: true,
  });
  try {
    const newPage = () => browser.newPage({ baseURL: origin, serviceWorkers: "block" });
    const admin = await newPage();
    await login(admin, origin, "e2e-admin", "e2e-admin-password");
    const localAccount = await sessionRequest(admin, "/api/v1/admin/users", {
      method: "POST",
      mutate: true,
      json: true,
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ username: "sso-e2e-local", password: "oidc-e2e-local-password" }),
    });
    assert.equal(localAccount.status, 201);
    const localId = localAccount.body.id;

    const first = await newPage();
    await login(first, origin, "sso-e2e-local", "oidc-e2e-local-password");
    await openAccountMenu(first);
    await first.getByRole("link", { name: "Account / API tokens", exact: true }).click();
    await first.getByRole("button", { name: "Link SSO" }).click();
    await first.locator("#kc-login").waitFor();
    const browserBinding = (await first.context().cookies(origin))
      .find(({ name }) => name === "__Host-markweave_oidc");
    assert.ok(browserBinding);
    const completed = first.waitForRequest((request) => new URL(request.url()).pathname === callback);
    await submitKeycloak(first);
    const callbackUrl = (await completed).url();
    await first.waitForURL(origin + "/tokens");
    const before = (await sessionRequest(first, "/api/v1/session", { json: true })).body;
    assert.equal(before.id, localId);
    assert.equal(before.role, "admin");
    await first.context().addCookies([browserBinding]);
    assert.equal((await first.request.get(callbackUrl, { maxRedirects: 0 }))
      .headers().location, "/login?sso=failed");

    const invalid = await newPage();
    const invalidStart = await invalid.request.get("/api/v1/auth/oidc/login", { maxRedirects: 0 });
    assert.equal(invalidStart.status(), 303);
    const authorization = new URL(invalidStart.headers().location);
    authorization.searchParams.set("nonce", "incorrect-test-nonce");
    await invalid.goto(authorization.toString());
    const refused = invalid.waitForResponse((response) => new URL(response.url()).pathname === callback);
    await submitKeycloak(invalid);
    assert.equal((await refused).headers().location, "/login?sso=failed");
    await invalid.getByText("Single sign-on failed.").waitFor();
    assert.equal((await sessionRequest(invalid, "/api/v1/session")).status, 401);
    await invalid.context().close();

    await changeGroup(adminGroup, "DELETE");
    const member = await newPage();
    await openKeycloak(member);
    await submitKeycloak(member);
    await member.waitForURL(origin + "/convert");
    const after = (await sessionRequest(member, "/api/v1/session", { json: true })).body;
    assert.equal(after.id, localId);
    assert.equal(after.role, "user");
    assert.equal((await sessionRequest(first, "/api/v1/session")).status, 401);
    await first.context().close();
    const issued = await sessionRequest(member, "/api/v1/tokens", {
      method: "POST",
      mutate: true,
      json: true,
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name: "SSO CLI", scopes: ["conversions"] }),
    });
    assert.equal(issued.status, 201);
    const whoami = () => fetch(origin + "/api/v1/whoami", {
      headers: { Authorization: "Bearer " + issued.body.token },
    });
    assert.equal((await whoami()).status, 200);
    await changeGroup(employeeGroup, "DELETE");
    const denied = await newPage();
    await openKeycloak(denied);
    await submitKeycloak(denied);
    await denied.getByText("Single sign-on failed.").waitFor();
    assert.equal((await sessionRequest(member, "/api/v1/session")).status, 401);
    assert.equal((await whoami()).status, 401);
    await denied.context().close();
    await member.context().close();
    await changeGroup(employeeGroup, "PUT");
    // Keycloak's signed iat has second precision. The new admission must postdate the refusal.
    await new Promise((resolve) => setTimeout(resolve, 1000));
    const restored = await newPage();
    await openKeycloak(restored);
    await submitKeycloak(restored);
    await restored.waitForURL(origin + "/convert");
    assert.equal((await sessionRequest(restored, "/api/v1/session")).status, 200);
    assert.equal((await whoami()).status, 401);
    const deactivated = await sessionRequest(admin, "/api/v1/admin/users/" + localId + "/active", {
      method: "PATCH",
      mutate: true,
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ active: false }),
    });
    assert.equal(deactivated.status, 200);
    assert.equal((await sessionRequest(restored, "/api/v1/session")).status, 401);
    await restored.context().close();
    await admin.context().close();

    const inactive = await newPage();
    await openKeycloak(inactive);
    await submitKeycloak(inactive);
    await inactive.getByText("Single sign-on failed.").waitFor();
    assert.equal((await sessionRequest(inactive, "/api/v1/session")).status, 401);
  } finally {
    await browser.close();
  }
});
