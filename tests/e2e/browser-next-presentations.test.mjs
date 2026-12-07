import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import test from "node:test";
import { chromium } from "playwright-core";

const baseURL = process.env.MARKWEAVE_PPTX_E2E_URL || "http://localhost:3100";

test(
  "2pptx generates native slides with default and selected PowerPoint templates",
  { timeout: 180000 },
  async () => {
    const browser = await chromium.launch({
      executablePath:
        process.env.MARKWEAVE_E2E_CHROMIUM || "/usr/bin/google-chrome-stable",
      chromiumSandbox: true,
      headless: true,
    });
    try {
      const context = await browser.newContext({
        baseURL,
        serviceWorkers: "block",
      });
      const page = await context.newPage();
      await page.goto("/login");
      await page
        .getByLabel("Username")
        .fill(process.env.MARKWEAVE_PPTX_E2E_USER || "e2e-admin");
      await page
        .getByLabel("Password", { exact: true })
        .fill(process.env.MARKWEAVE_PPTX_E2E_PASSWORD || "e2e-admin-password");
      await page.getByRole("button", { name: "Sign in" }).click();
      await page.waitForURL("**/convert");
      const presentationHistory = page.waitForRequest((request) => {
        const url = new URL(request.url());
        return (
          url.pathname === "/api/v1/conversions" &&
          url.searchParams.get("limit") === "10" &&
          url.searchParams.get("output_family") === "presentation" &&
          url.searchParams.get("expired") === "false"
        );
      });
      await page.getByRole("link", { name: "2pptx", exact: true }).click();
      await presentationHistory;
      await page.waitForURL("**/presentations");
      const version = page.getByLabel(/^Version \d+\.\d+\.\d+$/, {
        exact: true,
      });
      assert.equal(await version.evaluate((node) => node.tagName), "SUB");
      assert.match(await version.locator("..").innerText(), /^Markweave/);
      assert.equal(
        await page
          .getByRole("link", { name: "2pptx" })
          .getAttribute("aria-current"),
        "page",
      );

      await page
        .getByRole("heading", { name: "Create slides" })
        .waitFor();
      assert.equal(await page.locator('input[name="source"]').inputValue(), "");
      await page.getByLabel("Source file").setInputFiles({
        name: "slides.md",
        mimeType: "text/markdown",
        buffer: Buffer.from(
          "---\nmarp: true\n---\n# First\n\n::: {.unsupported}\nEditable content\n:::\n\n<!-- Presenter note -->\n\n::: {.page-break}\n:::\n\n# Second\n\n- Editable bullet\n",
        ),
      });
      const desktop = page.viewportSize();
      await page.setViewportSize({ width: 390, height: 844 });
      const advanced = page
        .locator("summary")
        .filter({ hasText: /^Advanced/ });
      assert.equal(await advanced.evaluate((item) => item.parentElement.open), false);
      const preview = page.getByRole("button", {
        name: "Preview slide outline",
      });
      const outlineId = await preview.getAttribute("aria-controls");
      await page.setViewportSize({ width: 320, height: 844 });
      const [narrowSummary, narrowPreview] = await Promise.all([advanced.boundingBox(), preview.boundingBox()]);
      assert.ok(narrowPreview.y >= narrowSummary.y + narrowSummary.height, "Outline clears Advanced at 320px");
      assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
      await page.setViewportSize({ width: 390, height: 844 });
      const [summaryBox, previewBox] = await Promise.all([advanced.boundingBox(), preview.boundingBox()]);
      assert.ok(Math.abs(summaryBox.y - previewBox.y) < 3, "Outline and Advanced start on the same row at 390px");
      await preview.click();
      const outline = page.locator(`[id="${outlineId}"]`);
      await outline.getByRole("heading", { name: "Slide outline" }).waitFor();
      await page.waitForFunction((id) => {
        const { top, bottom } = document.getElementById(id).getBoundingClientRect();
        return top >= 0 && bottom <= innerHeight - 60;
      }, outlineId);
      if (desktop) await page.setViewportSize(desktop);
      assert.equal(await page.getByText("First", { exact: true }).count(), 1);
      const planWarning = page
        .getByRole("group", { name: "Presentation warnings" })
        .getByText(
          "Unsupported fenced div was unwrapped. Its content was kept.",
        );
      await planWarning.waitFor();
      assert.equal(
        await planWarning.getAttribute("title"),
        "presentation_div at 6:1",
      );
      const submitted = page.waitForResponse(
        (response) =>
          response.url().endsWith("/api/v1/conversions") &&
          response.request().method() === "POST",
      );
      await page.getByRole("button", { name: "Create slides" }).click();
      const accepted = await submitted;
      assert.equal(accepted.status(), 202);
      const job = await accepted.json();
      assert.equal(job.template_mode, "pandoc-default");
      assert.equal(job.output, "pptx");
      await page
        .getByRole("button", { name: /^Download \.(docx|pdf|zip|pptx)$/ })
        .waitFor({ timeout: 60000 });
      const resultWarning = page
        .getByRole("group", { name: "Conversion warnings" })
        .getByText(
          "Unsupported fenced div was unwrapped. Its content was kept.",
        );
      await resultWarning.waitFor();
      assert.equal(
        await resultWarning.getAttribute("title"),
        "presentation_div at 6:1",
      );
      const downloadEvent = page.waitForEvent("download");
      await page
        .getByRole("button", { name: /^Download \.(docx|pdf|zip|pptx)$/ })
        .click();
      const download = await downloadEvent;
      assert.equal(download.suggestedFilename(), "slides.pptx");
      execFileSync("python", [
        "-c",
        "import sys,zipfile; z=zipfile.ZipFile(sys.argv[1]); assert b'Editable content' in z.read('ppt/slides/slide1.xml'); assert b'Editable bullet' in z.read('ppt/slides/slide2.xml'); assert b'Presenter note' in z.read('ppt/notesSlides/notesSlide1.xml')",
        await download.path(),
      ]);
      const reference = await context.request.get(
        "/api/v1/presentation-reference",
      );
      assert.equal(reference.status(), 200);
      await page.getByRole("link", { name: "Templates", exact: true }).click();
      await page.getByRole("button", { name: "New template" }).click();
      await page
        .getByRole("combobox", { name: /^Template format/ })
        .selectOption("pptx");
      const name = `Presentation ${Date.now()}`;
      await page.getByLabel("Name", { exact: true }).fill(name);
      await page
        .getByLabel("Description", { exact: true })
        .fill("Native PowerPoint reference");
      await page.getByLabel("PPTX file").setInputFiles({
        name: "reference.pptx",
        mimeType:
          "application/vnd.openxmlformats-officedocument.presentationml.presentation",
        buffer: await reference.body(),
      });
      await page
        .getByRole("button", { name: "Create template", exact: true })
        .click();
      await page
        .getByText("Template created.", { exact: true })
        .waitFor({ timeout: 60000 });
      await page.getByRole("link", { name: "2pptx", exact: true }).click();
      await page
        .locator("summary")
        .filter({ hasText: /^Pandoc default$/ })
        .click();
      await page.getByLabel("Search active templates").fill(name);
      await page.getByRole("button", { name: new RegExp(name) }).click();
      await page.getByLabel("Source file").setInputFiles({
        name: "selected.md",
        mimeType: "text/markdown",
        buffer: Buffer.from("## Selected template\n\nNative slide\n"),
      });
      const selectedResponse = page.waitForResponse(
        (response) =>
          response.url().endsWith("/api/v1/conversions") &&
          response.request().method() === "POST",
      );
      await page.getByRole("button", { name: "Create slides" }).click();
      const selected = await (await selectedResponse).json();
      assert.ok(selected.template_id);
      assert.ok(selected.template_version_id);
      await page
        .getByRole("button", { name: /^Download \.(docx|pdf|zip|pptx)$/ })
        .waitFor({ timeout: 60000 });
      const documentHistory = page.waitForRequest((request) => {
        const url = new URL(request.url());
        return (
          url.pathname === "/api/v1/conversions" &&
          url.searchParams.get("limit") === "10" &&
          url.searchParams.get("output_family") === "document" &&
          url.searchParams.get("expired") === "false"
        );
      });
      await page.getByRole("link", { name: "2docx", exact: true }).click();
      await documentHistory;
      await page
        .getByRole("heading", { name: "Convert Markdown", exact: true })
        .waitFor();
      assert.equal(
        await page
          .getByRole("button", {
            name: /selected.md/,
          })
          .count(),
        0,
      );
      await context.close();
    } finally {
      await browser.close();
    }
  },
);
