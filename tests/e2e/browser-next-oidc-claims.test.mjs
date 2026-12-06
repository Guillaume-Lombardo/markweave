import assert from "node:assert/strict";
import test from "node:test";
import { chromium } from "playwright-core";
import { sessionRequest } from "./browser-helpers.mjs";

const origin = "http://localhost:3100";

test("the final backend accepts only ID tokens within the expected trust and skew boundaries", async () => {
  assert.ok(["standalone", "distributed"].includes(process.env.MARKWEAVE_E2E_PROFILE));
  const browser = await chromium.launch({
    executablePath: process.env.MARKWEAVE_E2E_CHROMIUM || "/usr/bin/google-chrome-stable",
    headless: true,
  });
  try {
    for (const scenario of ["near-expiry", "expired", "invalid-signature", "invalid-audience", "invalid-issuer"]) {
      const page = await browser.newPage({ baseURL: origin, serviceWorkers: "block" });
      try {
        await page.route("http://localhost:8181/authorize?*", async (route) => {
          const url = new URL(route.request().url());
          url.searchParams.set("case", scenario);
          await route.continue({ url: url.toString() });
        });
        await page.goto("/login");
        await page.getByRole("link", { name: "Sign in with SSO" }).click();
        if (scenario === "near-expiry") {
          await page.waitForURL(origin + "/convert");
          assert.equal((await sessionRequest(page, "/api/v1/session")).status, 200);
        } else {
          await page.getByText("Single sign-on failed.").waitFor();
          assert.equal((await sessionRequest(page, "/api/v1/session")).status, 401, scenario);
        }
      } finally {
        await page.context().close();
      }
    }
  } finally {
    await browser.close();
  }
});
