import assert from "node:assert/strict";
import test from "node:test";
import { chromium } from "playwright-core";

const baseURL = process.env.MARKWEAVE_E2E_BASE_URL ?? "http://localhost:3100";

test(
  "the final-image browser offers and downloads HTML and ODT at phone widths",
  { timeout: 180_000 },
  async () => {
    const browser = await chromium.launch({
      executablePath:
        process.env.MARKWEAVE_E2E_CHROMIUM || "/usr/bin/google-chrome-stable",
      chromiumSandbox: true,
    });
    try {
      const page = await browser.newPage({ baseURL, reducedMotion: "reduce" });
      await page.goto("/login");
      await page.getByRole("textbox", { name: "Username" }).fill("e2e-admin");
      await page
        .getByLabel("Password")
        .fill(process.env.MARKWEAVE_E2E_ADMIN_PASSWORD ?? "e2e-admin-password");
      await page.getByRole("button", { name: "Sign in" }).click();
      await page.waitForURL("**/convert");

      const output = page.getByRole("group", { name: "Output", exact: true });
      const segments = output.locator(".segmented");
      const radios = output.getByRole("radio");
      await radios.first().waitFor();
      assert.deepEqual(await segments.locator("label").allTextContents(), [
        "DOCX",
        "PDF",
        "HTML",
        "ODT",
        "DOCX + PDF",
      ]);
      assert.equal(await radios.first().isChecked(), true);
      for (const colorScheme of ["light", "dark"]) {
        await page.emulateMedia({ colorScheme });
        for (const width of [320, 375, 390]) {
          await page.setViewportSize({ width, height: 844 });
          await page.evaluate(() => document.fonts.ready);
          const layout = await segments.evaluate((element) => ({
            height: element.offsetHeight,
            width: element.clientWidth,
            contentWidth: element.scrollWidth,
            tops: [...element.children].map(
              (child) => child.getBoundingClientRect().top,
            ),
            pageWidth: document.documentElement.scrollWidth,
          }));
          const scenario = `${width}px, ${colorScheme}: ${JSON.stringify(layout)}`;
          assert.ok(layout.height <= 44, scenario);
          assert.ok(layout.contentWidth <= layout.width, scenario);
          assert.equal(new Set(layout.tops).size, 1, scenario);
          assert.ok(layout.pageWidth <= width, scenario);

          const version = page
            .getByRole("navigation", { name: "Primary" })
            .locator("sub");
          if (width >= 375) {
            const wordmark = await version.evaluate((element) => {
              const text = document.createRange();
              text.selectNode(element.parentElement.firstChild);
              const { top, bottom } = text.getBoundingClientRect();
              const subTop = element.getBoundingClientRect().top;
              return {
                inline: subTop >= top && subTop < bottom,
                headerHeight: element.closest("header").offsetHeight,
              };
            });
            assert.ok(
              wordmark.inline && wordmark.headerHeight <= 57,
              JSON.stringify({ width, colorScheme, wordmark }),
            );
          }
        }
      }

      const suffix = Date.now();
      for (const [format, signature] of [
        ["html", "<!DOCTYPE html>"],
        ["odt", "application/vnd.oasis.opendocument.text"],
      ]) {
        const source = `browser-${format}-${suffix}`;
        await page.locator('input[name="source"]').setInputFiles({
          name: `${source}.md`,
          mimeType: "text/markdown",
          buffer: Buffer.from("# Browser output\n\nConverted from Markdown.\n"),
        });
        await output.getByText(format.toUpperCase(), { exact: true }).click();
        assert.equal(
          await output
            .getByRole("radio", { name: format.toUpperCase(), exact: true })
            .isChecked(),
          true,
        );
        assert.equal(await output.locator("input:checked").count(), 1);
        const [accepted] = await Promise.all([
          page.waitForResponse(
            (response) =>
              new URL(response.url()).pathname === "/api/v1/conversions" &&
              response.request().method() === "POST",
          ),
          page.getByRole("button", { name: "Convert", exact: true }).click(),
        ]);
        assert.equal(accepted.status(), 202);
        assert.equal((await accepted.json()).output, format);
        const downloadButton = page.getByRole("button", {
          name: `Download .${format}`,
          exact: true,
        });
        await downloadButton.waitFor({ timeout: 90_000 });
        const [download] = await Promise.all([
          page.waitForEvent("download"),
          downloadButton.click(),
        ]);
        assert.equal(download.suggestedFilename(), `${source}.${format}`);
        const stream = await download.createReadStream();
        assert.ok(
          Buffer.concat(await Array.fromAsync(stream)).includes(signature),
        );
        await page
          .getByRole("button", {
            name: `Download ${source}.md (${format.toUpperCase()})`,
            exact: true,
          })
          .waitFor();
        assert.equal(
          await page
            .getByRole("button", { name: "Open result in Composer" })
            .count(),
          0,
        );
      }

      await page.goto("/users");
      const reset = page.getByRole("button", {
        name: "Reset password for e2e-admin",
        exact: true,
      });
      await reset.waitFor();
      for (const width of [320, 390, 1440]) {
        await page.setViewportSize({
          width,
          height: width === 1440 ? 900 : 844,
        });
        const oneLine = await reset.evaluate((button) => {
          const text = document.createRange();
          text.selectNodeContents(button);
          return (
            text.getClientRects().length === 1 &&
            text.getBoundingClientRect().width <= button.clientWidth
          );
        });
        assert.ok(oneLine, `Reset password at ${width}px`);
      }
    } finally {
      await browser.close();
    }
  },
);
