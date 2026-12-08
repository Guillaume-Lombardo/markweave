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
      const primary = page.getByRole("navigation", { name: "Primary" });
      const workspace = primary.getByRole("group", { name: "Workspace" });
      for (const colorScheme of ["light", "dark"]) {
        await page.emulateMedia({ colorScheme });
        for (const width of [320, 360, 375, 390]) {
          await page.setViewportSize({ width, height: 844 });
          await page.evaluate(() => document.fonts.ready);
          const layout = await segments.evaluate((element) => ({
            height: element.offsetHeight,
            width: element.clientWidth,
            contentWidth: element.scrollWidth,
            tops: [...element.children].map(
              (child) => child.getBoundingClientRect().top,
            ),
            labelHeights: [...element.children].map(
              (child) => child.getBoundingClientRect().height,
            ),
            pageWidth: document.documentElement.scrollWidth,
          }));
          const scenario = `${width}px, ${colorScheme}: ${JSON.stringify(layout)}`;
          assert.ok(layout.height <= 44, scenario);
          assert.ok(layout.contentWidth <= layout.width, scenario);
          assert.equal(new Set(layout.tops).size, 1, scenario);
          assert.ok(
            layout.labelHeights.every((height) => height >= 40),
            scenario,
          );
          assert.ok(layout.pageWidth <= width, scenario);

          const chips = await workspace.evaluate((element) =>
            [...element.children].map((chip) => {
              const range = document.createRange();
              range.selectNodeContents(chip);
              const text = range.getBoundingClientRect();
              const bounds = chip.getBoundingClientRect();
              return {
                inset: Math.min(
                  text.left - bounds.left,
                  bounds.right - text.right,
                ),
                height: bounds.height,
              };
            }),
          );
          const minimumInset = width === 320 || width === 390 ? 6 : 4;
          assert.ok(
            chips.every(
              ({ inset, height }) => inset >= minimumInset && height >= 36,
            ),
            `${width}px, ${colorScheme}: workspace chips ${JSON.stringify(chips)}`,
          );
          const version = primary.locator("sub");
          if (width >= 360) {
            const wordmark = await version.evaluate((element) => {
              const text = document.createRange();
              text.selectNode(element.parentElement.firstChild);
              const { top, bottom } = text.getBoundingClientRect();
              const subTop = element.getBoundingClientRect().top;
              return {
                inline: subTop >= top && subTop < bottom,
                headerHeight: element.closest("header").offsetHeight,
                rail: getComputedStyle(element.closest("nav")).paddingLeft,
                rowCenters: [...element.closest("nav").children]
                  .map((child) => child.getBoundingClientRect())
                  .filter(({ height }) => height > 0)
                  .map(({ top, height }) => top + height / 2),
              };
            });
            assert.ok(
              wordmark.inline &&
                wordmark.headerHeight <= 57 &&
                Math.max(...wordmark.rowCenters) -
                  Math.min(...wordmark.rowCenters) <=
                  2 &&
                wordmark.rail === (width === 390 ? "16px" : "8px"),
              JSON.stringify({ width, colorScheme, wordmark }),
            );
          }
        }
        for (const chip of [
          segments.locator("label:has(:checked)"),
          workspace.locator('[data-active="true"]'),
        ]) {
          const appearance = await chip.evaluate((element) => {
            const canvas = document.createElement("canvas");
            const pixels = canvas.getContext("2d");
            const luminance = (color) => {
              pixels.fillStyle = color;
              pixels.fillRect(0, 0, 1, 1);
              const rgb = [...pixels.getImageData(0, 0, 1, 1).data].slice(0, 3);
              return rgb.reduce((sum, channel, index) => {
                const value = channel / 255;
                const linear =
                  value <= 0.04045
                    ? value / 12.92
                    : ((value + 0.055) / 1.055) ** 2.4;
                return sum + linear * [0.2126, 0.7152, 0.0722][index];
              }, 0);
            };
            const selected = getComputedStyle(element);
            const track = getComputedStyle(element.parentElement);
            return {
              selected: luminance(selected.backgroundColor),
              track: luminance(track.backgroundColor),
              shadow: selected.boxShadow,
            };
          });
          assert.ok(
            appearance.selected > appearance.track,
            JSON.stringify(appearance),
          );
          assert.match(appearance.shadow, /inset/);
        }
      }

      await page.setViewportSize({ width: 1440, height: 900 });
      const desktopChips = await workspace.evaluate((element) => {
        const track = element.getBoundingClientRect();
        return [...element.children].map((chip) => {
          const box = chip.getBoundingClientRect();
          return {
            height: box.height,
            top: box.top - track.top,
            bottom: track.bottom - box.bottom,
          };
        });
      });
      assert.deepEqual(
        desktopChips,
        Array(2).fill({ height: 36, top: 2, bottom: 2 }),
      );

      await page.setViewportSize({ width: 390, height: 844 });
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
        const job = await accepted.json();
        assert.equal(job.output, format);
        const recentRow = page.locator(`button[data-job-id="${job.id}"]`);
        await recentRow.waitFor();
        assert.equal(await recentRow.getAttribute("title"), `${source}.md`);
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

      await page.locator('input[name="source"]').setInputFiles({
        name: `missing-image-${suffix}.md`,
        mimeType: "text/markdown",
        buffer: Buffer.from("![Missing local figure](absent.png)\n"),
      });
      await output.getByText("DOCX", { exact: true }).click();
      await page.getByRole("button", { name: "Convert", exact: true }).click();
      const message =
        "Markdown image is missing or unapproved at line 1, column 1. Reference: 'absent.png'.";
      const guidance = "Attach the folder or a ZIP containing the image.";
      const imageFailure = page.getByRole("alert").filter({ hasText: message });
      const reason = imageFailure.locator("p.font-medium.text-danger");
      const action = imageFailure.locator("p.text-ink");
      await reason.waitFor({ timeout: 90_000 });
      assert.equal(await reason.textContent(), message);
      assert.equal(await action.textContent(), guidance);
      assert.equal(await imageFailure.locator("p").count(), 2);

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
        assert.equal(
          await workspace.evaluate(
            (element) => getComputedStyle(element).backgroundColor,
          ),
          "rgba(0, 0, 0, 0)",
          `Inactive workspace track at ${width}px`,
        );
      }
    } finally {
      await browser.close();
    }
  },
);
