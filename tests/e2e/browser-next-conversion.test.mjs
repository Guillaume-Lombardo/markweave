import assert from "node:assert/strict";
import { writeFile } from "node:fs/promises";
import test from "node:test";
import { chromium } from "playwright-core";
import { execFileSync } from "node:child_process";

const expectedVersion = execFileSync(
  "python",
  ["-c", "from markweave import __version__; print(__version__)"],
  { encoding: "utf8" },
).trim();

const baseURL = "http://localhost:3100";

async function login(page, username, password) {
  await page.goto(`${baseURL}/login`, { waitUntil: "networkidle" });
  const retry = page.getByRole("button", { name: "Try again" });
  if (await retry.isVisible()) await retry.click();
  await page.getByRole("textbox", { name: "Username" }).fill(username);
  await page.getByLabel("Password").fill(password);
  await Promise.all([
    page.waitForURL("**/convert"),
    page.getByRole("button", { name: "Sign in" }).click(),
  ]);
  await page.getByRole("heading", { name: "Source" }).waitFor();
  const version = page
    .getByRole("navigation", { name: "Primary" })
    .locator("sub");
  assert.equal(await version.textContent(), `v${expectedVersion}`);
  assert.equal(
    await version.getAttribute("aria-label"),
    `Version ${expectedVersion}`,
  );
  assert.match(await version.locator("..").innerText(), /^Markweave/);
}

async function api(page, method, path, body) {
  return page.evaluate(
    async ({ method, path, body }) => {
      const csrf = document.cookie
        .split(";")
        .map((part) => part.trim())
        .find((part) => part.startsWith("__Host-md_converter_csrf="))
        ?.split("=", 2)[1];
      const response = await fetch(path, {
        method,
        cache: "no-store",
        credentials: "same-origin",
        headers: {
          ...(body === undefined ? {} : { "Content-Type": "application/json" }),
          ...(csrf ? { "X-CSRF-Token": decodeURIComponent(csrf) } : {}),
        },
        ...(body === undefined ? {} : { body: JSON.stringify(body) }),
      });
      return {
        status: response.status,
        body: await response.json().catch(() => null),
      };
    },
    { method, path, body },
  );
}

test(
  "Next conversion workspace preserves real final-image workflow and authority",
  { timeout: 600_000 },
  async () => {
    const profile = process.env.MARKWEAVE_E2E_PROFILE;
    assert.ok(profile === "standalone" || profile === "distributed");
    const suffix = `${profile}-${Date.now()}`;
    const alice = {
      username: `conversion-alice-${suffix}`,
      password: `Alice-${suffix}-password`,
    };
    const bob = {
      username: `conversion-bob-${suffix}`,
      password: `Bob-${suffix}-password`,
    };
    const browser = await chromium.launch({
      executablePath:
        process.env.MARKWEAVE_E2E_CHROMIUM || "/usr/bin/google-chrome-stable",
      headless: true,
    });
    try {
      const adminContext = await browser.newContext({
        baseURL,
        serviceWorkers: "block",
      });
      const aliceContext = await browser.newContext({
        baseURL,
        reducedMotion: "reduce",
        serviceWorkers: "block",
      });
      const bobContext = await browser.newContext({
        baseURL,
        serviceWorkers: "block",
      });
      const adminPage = await adminContext.newPage();
      const alicePage = await aliceContext.newPage();
      const bobPage = await bobContext.newPage();
      await login(adminPage, "e2e-admin", "e2e-admin-password");
      for (const identity of [alice, bob]) {
        const created = await api(adminPage, "POST", "/api/v1/admin/users", {
          username: identity.username,
          password: identity.password,
          password_change_required: false,
        });
        assert.equal(created.status, 201);
      }

      await login(alicePage, alice.username, alice.password);
      const templatePicker = alicePage
        .locator('section[aria-labelledby="template-heading"] summary')
        .and(alicePage.getByLabel(/, System fallback$/));
      await templatePicker.getByText("System fallback", { exact: true }).waitFor();
      await templatePicker.click();
      const search = alicePage.getByRole("searchbox", {
        name: "Search active templates",
      });
      await search.and(alicePage.locator(":focus")).waitFor();
      const focus = await search.evaluate((input) => {
        const styles = getComputedStyle(input);
        const sample = document.createElement("span");
        sample.className = "text-accent";
        input.parentElement.append(sample);
        const accent = getComputedStyle(sample).color;
        sample.remove();
        return {
          accent,
          border: styles.borderTopColor,
          outline: styles.outlineColor,
          offset: styles.outlineOffset,
          ring: styles.boxShadow,
        };
      });
      assert.equal(focus.border, focus.accent);
      assert.equal(focus.outline, "rgba(0, 0, 0, 0)");
      assert.equal(focus.offset, "0px");
      assert.match(focus.ring, /0px 0px 0px 3px/);
      await alicePage
        .getByRole("button", { name: "Use Pandoc default" })
        .click();
      assert.equal(
        await alicePage.getByText("Pandoc default", { exact: true }).count(),
        1,
      );

      await alicePage.getByRole("button", { name: "Convert" }).click();
      await alicePage
        .getByRole("alert")
        .filter({ hasText: "Choose a Markdown file, ZIP, or folder." })
        .waitFor();
      const dropped = await alicePage.evaluate(() => {
        const input = document.querySelector('input[name="source"]');
        const dropZone = input?.closest("[data-source-dropzone]");
        if (!(input instanceof HTMLInputElement))
          throw new Error("source input missing");
        if (!(dropZone instanceof HTMLDivElement))
          throw new Error("source drop zone missing");
        const transfer = new DataTransfer();
        transfer.items.add(
          new File(["# Next final-image conversion\n"], "browser-source.md", {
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
        return input.files?.length ?? -1;
      });
      assert.equal(dropped, 0);
      await alicePage.getByText("browser-source.md").waitFor();
      await alicePage.getByText("PDF", { exact: true }).click();
      await alicePage.getByText("Advanced", { exact: true }).click();
      await alicePage.getByLabel("PDF output").selectOption("tagged");

      let failFirstAccepted = true;
      let failedAcceptedResponses = 0;
      const interceptAccepted = async (route) => {
        if (failFirstAccepted && route.request().method() === "POST") {
          failFirstAccepted = false;
          const upstream = await route.fetch();
          assert.equal(upstream.status(), 202);
          failedAcceptedResponses += 1;
          await route.abort("failed");
          return;
        }
        await route.continue();
      };
      await alicePage.route("**/api/v1/conversions", interceptAccepted);

      await alicePage.getByRole("button", { name: "Convert" }).click();
      const retryWarning = alicePage
        .getByRole("alert")
        .getByText(/same request key/);
      await retryWarning.waitFor();
      assert.equal(failedAcceptedResponses, 1);
      const query = "no matching retry template";
      const templateSearch = alicePage.waitForResponse((response) => {
        const url = new URL(response.url());
        return (
          url.pathname === "/api/v1/templates" &&
          url.searchParams.get("name") === query &&
          response.request().method() === "GET"
        );
      });
      await alicePage
        .locator("section")
        .filter({
          has: alicePage.getByRole("heading", {
            name: "Template",
            exact: true,
          }),
        })
        .locator("summary")
        .click();
      await alicePage.getByLabel("Search active templates").fill(query);
      assert.equal((await templateSearch).status(), 200);
      await alicePage
        .getByText("No active templates match your search.")
        .waitFor();
      assert.ok(
        await retryWarning.isVisible(),
        "template search hid the retry warning",
      );
      await alicePage.unroute("**/api/v1/conversions", interceptAccepted);
      const submissionAccepted = alicePage.waitForResponse(
        (response) =>
          response.url().endsWith("/api/v1/conversions") &&
          response.request().method() === "POST" &&
          response.status() === 202,
      );
      await alicePage.getByRole("button", { name: "Convert" }).click();
      const submittedJob = await (await submissionAccepted).json();
      assert.equal(submittedJob.document_options.pdf_profile, "tagged");
      await alicePage
        .getByRole("button", { name: /^Download \.(docx|pdf|zip|pptx)$/ })
        .waitFor({
          timeout: 180_000,
        });
      const listing = await api(
        alicePage,
        "GET",
        "/api/v1/conversions?limit=10&output_family=document&expired=false",
      );
      assert.equal(listing.status, 200);
      assert.equal(listing.body.items.length >= 1, true);
      assert.equal(
        listing.body.items.every(
          (item) =>
            item.state !== "expired" &&
            !["pptx", "pptx-bundle"].includes(item.output),
        ),
        true,
      );
      const completed = listing.body.items.find(
        (item) => item.id === submittedJob.id,
      );
      assert.ok(completed);
      assert.equal(completed.state, "succeeded");
      assert.equal(completed.template_mode, "pandoc-default");
      assert.equal(completed.warnings?.length ?? 0, 0);
      assert.equal(typeof completed.expires_at, "string");

      const downloadResponse = await alicePage.evaluate(async (jobId) => {
        const response = await fetch(`/api/v1/conversions/${jobId}/result`, {
          cache: "no-store",
          credentials: "same-origin",
        });
        return {
          status: response.status,
          disposition: response.headers.get("Content-Disposition"),
          cache: response.headers.get("Cache-Control"),
          nosniff: response.headers.get("X-Content-Type-Options"),
          size: (await response.arrayBuffer()).byteLength,
        };
      }, completed.id);
      assert.equal(downloadResponse.status, 200);
      assert.equal(
        downloadResponse.disposition,
        'attachment; filename="browser-source.pdf"',
      );
      assert.equal(downloadResponse.cache, "private, no-store");
      assert.equal(downloadResponse.nosniff, "nosniff");
      assert.ok(downloadResponse.size > 0);
      const [browserDownload] = await Promise.all([
        alicePage.waitForEvent("download"),
        alicePage
          .getByRole("button", { name: /^Download \.(docx|pdf|zip|pptx)$/ })
          .click(),
      ]);
      assert.equal(browserDownload.suggestedFilename(), "browser-source.pdf");

      await alicePage.reload({ waitUntil: "networkidle" });
      const desktop = alicePage.viewportSize();
      await alicePage.setViewportSize({ width: 390, height: 844 });
      const filename = "quarterly-report-for-all-offices-and-international-partners.md";
      const imagePath = `assets/${"harbor-map".repeat(18)}.png`;
      const reference = `${imagePath.slice(0, 80)}…`;
      const warning = `[image_resize] Image '${reference}' resized from 2600×1000 to 2000×769.`;
      await alicePage.route(
        `**/api/v1/conversions/${completed.id}`,
        async (route) => {
          const response = await route.fetch();
          const conversion = await response.json();
          await route.fulfill({
            response,
            json: { ...conversion, source_filename: filename, warnings: [warning] },
          });
        },
        { times: 1 },
      );
      await alicePage.locator(`button[title="${completed.id}"]`).click();
      await alicePage
        .getByRole("button", { name: /^Download \.(docx|pdf|zip|pptx)$/ })
        .waitFor();
      const resized = alicePage.getByText(
        `${reference} was resized from 2600 × 1000 to 2000 × 769 px.`,
      );
      await resized.waitFor();
      assert.equal(await resized.getAttribute("title"), "image_resize");
      const card = alicePage.locator(".ui-card").filter({
        has: alicePage.getByRole("heading", { name: "Selected conversion", exact: true }),
      });
      const jobTitle = card.getByTitle(filename, { exact: true });
      assert.ok(
        await jobTitle.evaluate((node) => {
          const lineHeight = parseFloat(getComputedStyle(node).lineHeight);
          return node.scrollWidth <= node.clientWidth && node.clientHeight > lineHeight;
        }),
        "The complete filename wraps inside the mobile job card",
      );
      const fits = await card.getByRole("button", { name: "Download .pdf" }).evaluate((button) => {
        const card = button.closest(".ui-card");
        const bounds = card.getBoundingClientRect();
        const padding = parseFloat(getComputedStyle(card).paddingRight);
        return button.getBoundingClientRect().right <= bounds.right - padding;
      });
      assert.equal(fits, true, "The download button fits inside the card padding");
      await card.getByRole("button", { name: "Open result in Composer" }).waitFor();
      assert.equal(await alicePage.getByRole("button", { name: "Open source in Composer" }).count(), 0);
      const convert = alicePage.getByRole("button", { name: "Convert current source", exact: true });
      await convert.waitFor();
      await alicePage.mouse.move(-1, -1);
      for (const width of [390, 1280]) {
        await alicePage.setViewportSize({ width, height: 844 });
        assert.equal(await convert.getAttribute("data-variant"), "secondary");
        assert.notEqual(
          await convert.evaluate((node) => getComputedStyle(node).backgroundColor),
          await card.getByRole("button", { name: "Download .pdf" })
            .evaluate((node) => getComputedStyle(node).backgroundColor),
        );
      }
      await alicePage.setViewportSize({ width: 390, height: 844 });
      const recentJob = alicePage.locator(`button[title="${completed.id}"]`).locator("..");
      for (const control of await recentJob.getByRole("button").all()) {
        const { height, width } = await control.boundingBox();
        assert.ok(height >= 44 && width >= 24);
      }
      await alicePage.getByText("DOCX", { exact: true }).click();
      assert.equal(await convert.getAttribute("data-variant"), "secondary");
      await alicePage.locator("[data-source-dropzone]").getByRole("button", {
        name: "Open source in Composer",
      }).waitFor();
      assert.equal(await card.getByRole("button", { name: "Open result in Composer" }).count(), 0);
      await alicePage.locator(`button[title="${completed.id}"]`).click();
      assert.equal(await convert.getAttribute("data-variant"), "secondary");
      assert.equal(
        await alicePage.evaluate(
          () => document.documentElement.scrollWidth <= window.innerWidth,
        ),
        true,
        "A warning with a long image path fits at 390px",
      );
      if (desktop) await alicePage.setViewportSize(desktop);

      await login(bobPage, bob.username, bob.password);
      assert.equal(
        (await api(bobPage, "GET", `/api/v1/conversions/${completed.id}`))
          .status,
        404,
      );
      await Promise.all([adminContext.close(), bobContext.close()]);

      const untilExpiration = Math.max(
        0,
        Date.parse(completed.expires_at) - Date.now() + 1_500,
      );
      assert.ok(Number.isFinite(untilExpiration));
      await new Promise((resolve) => setTimeout(resolve, untilExpiration));
      await alicePage.waitForFunction(
        async (id) => {
          const response = await fetch(`/api/v1/conversions/${id}`, {
            cache: "no-store",
            credentials: "same-origin",
          });
          return response.ok && (await response.json()).state === "expired";
        },
        completed.id,
        { timeout: 15_000 },
      );
      await alicePage.reload({ waitUntil: "networkidle" });
      await alicePage
        .getByRole("heading", { name: "Recent" })
        .waitFor({ timeout: 15_000 });
      assert.equal(
        await alicePage.locator(`button[title="${completed.id}"]`).count(),
        0,
      );
      assert.equal(
        await alicePage
          .getByRole("button", { name: /^Download \.(docx|pdf|zip|pptx)$/ })
          .count(),
        0,
      );

      const statePath = process.env.MARKWEAVE_E2E_CONVERSION_STATE;
      assert.ok(statePath);
      await writeFile(statePath, `${JSON.stringify(alice)}\n`, {
        encoding: "utf8",
        mode: 0o600,
      });

      await aliceContext.close();
    } finally {
      await browser.close();
    }
  },
);
