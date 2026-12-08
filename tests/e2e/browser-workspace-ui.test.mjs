import assert from "node:assert/strict";
import test from "node:test";
import { chromium } from "playwright-core";

// Exercise actual served UI assets; synthetic API responses isolate presentation behavior.
const baseURL = process.env.MARKWEAVE_UI_E2E_URL || "http://localhost:3100";
const user = {
  active: true,
  effective_idle_minutes: 60,
  id: "00000000-0000-4000-8000-000000000001",
  password_change_required: false,
  role: "admin",
  username: "UI acceptance",
};
const common = {
  attempt: 0,
  cancel_requested: false,
  component_versions: [],
  correlation_id: "ui-test",
  created_at: "2026-09-20T10:00:00Z",
  updated_at: "2026-09-20T10:00:00Z",
  error_code: null,
  error_message: null,
  expires_at: null,
  owner_id: user.id,
  state: "succeeded",
  step: "complete",
};
const forward = {
  ...common,
  id: "00000000-0000-4000-8000-000000000201",
  output: "docx",
  progress: 100,
  source_filename: "Quarterly report.md",
  template_id: null,
  template_version_id: null,
  template_mode: "pandoc-default",
};
const presentation = {
  ...forward,
  id: "00000000-0000-4000-8000-000000000202",
  output: "pptx",
  source_filename: "Board presentation.md",
};
const reverse = {
  ...common,
  id: "00000000-0000-4000-8000-000000000203",
  detected_format: "docx",
  result_mode: "markdown",
  result_size: 10,
  options: {
    extraction: "anydoc",
    include_images: true,
    include_notes: true,
  },
  source_stem: "Meeting notes",
  source_extension: ".docx",
  source_family: "word",
};
const capabilities = {
  schema_version: 1,
  maximum_upload_bytes: 1000000,
  admission: {
    csv_policy: "bounded text",
    extension_is_hint: true,
    mismatch_policy: "reject",
    scanner_order: "scan first",
    undetected_policy: "reject",
  },
  execution: { hosted_fallback: false, local: true, ocr: false },
  format_families: [
    {
      content_detection: "signature",
      detected_formats: ["docx"],
      extensions: [".docx"],
      family: "word",
      selected_parser_format: null,
    },
    {
      content_detection: "signature",
      detected_formats: ["pptx"],
      extensions: [".pptx"],
      family: "powerpoint",
      selected_parser_format: null,
    },
  ],
  extraction: {
    default_mode: "anydoc",
    include_images_default: true,
    include_notes_default: true,
    modes: ["anydoc", "slides", "marp"],
    structured_extensions: [".pptx"],
  },
  pdf: {
    contract: "text extraction only",
    document_model_available: false,
    embedded_assets_available: false,
    image_preservation: false,
    mixed_or_image_only_pages: "reject as needs_ocr",
    warning: "Images are not preserved",
  },
  result_package_modes: ["markdown"],
};

async function waitForSavedSource(page, key, filename, selectedJobId) {
  await page.waitForFunction(async ({ key, filename, selectedJobId }) => {
    const database = await new Promise((resolve, reject) => {
      const request = indexedDB.open("markweave-conversion-inputs");
      request.onsuccess = () => resolve(request.result);
      request.onerror = () => reject(request.error);
    });
    try {
      const saved = await new Promise((resolve, reject) => {
        const request = database.transaction("owner-workspaces").objectStore("owner-workspaces").get(key);
        request.onsuccess = () => resolve(request.result);
        request.onerror = () => reject(request.error);
      });
      return saved?.sourceName === filename && saved.inputsChanged &&
        (!selectedJobId || (saved.activeJobId === selectedJobId && saved.selectedRecentJobId === selectedJobId));
    } finally {
      database.close();
    }
  }, { key, filename, selectedJobId });
}

test(
  "all workspaces show selected files, named history, primary downloads and collapsed slide options",
  { timeout: 90000 },
  async () => {
    const browser = await chromium.launch({
      executablePath:
        process.env.MARKWEAVE_E2E_CHROMIUM || "/usr/bin/google-chrome-stable",
      chromiumSandbox: true,
    });
    try {
      for (const width of [1280, 390]) {
        for (const [route, job, name, filename] of [
          ["/convert", forward, forward.source_filename, "picked.md"],
          [
            "/presentations",
            presentation,
            presentation.source_filename,
            "picked.md",
          ],
          ["/revert", reverse, "Meeting notes.docx", "picked.docx"],
        ]) {
          let ready = route === "/revert";
          let templatesServed = () => {};
          let releaseSearch = () => {};
          const searchHeld = new Promise((resolve) => {
            releaseSearch = resolve;
          });
          const context = await browser.newContext({
            baseURL,
            viewport: { width, height: width === 390 ? 844 : 900 },
            colorScheme: width === 390 ? "dark" : "light",
          });
          const page = await context.newPage();
          await page.route("**/api/v1/**", async (request) => {
            assert.equal(request.request().method(), "GET");
            const url = new URL(request.request().url());
            const path = url.pathname;
            let body;
            if (path === "/api/v1/session") body = user;
            else if (path === "/api/v1/conversion-options")
              body = {
                conversion_upload_max_bytes: 1000000,
                resolved_template: null,
                selection_source: "pandoc_default",
                template_version_id: null,
              };
            else if (path === "/api/v1/reversions/capabilities")
              body = capabilities;
            else if (path === "/api/v1/conversions")
              body = {
                items: [forward, presentation],
                total: 2,
                offset: 0,
                limit: 8,
              };
            else if (path === "/api/v1/reversions")
              body = { items: [reverse], total: 1, offset: 0, limit: 10 };
            else if (path === "/api/v1/templates") {
              // Hold named searches so the indicator can be measured while visible.
              if (url.searchParams.has("name")) await searchHeld;
              else templatesServed();
              body = { items: [], total: 0, offset: 0, limit: 20 };
            } else if (path.endsWith(job.id))
              body = ready
                ? job
                : {
                    ...job,
                    state: "running",
                    step: "publishing",
                    progress: 100,
                  };
            else throw new Error(`Unexpected API route ${path}`);
            await request.fulfill({
              status: 200,
              contentType: "application/json",
              body: JSON.stringify(body),
            });
          });
          await page.goto(route);
          const icon = page.locator('link[rel="icon"]');
          assert.equal(await icon.getAttribute("href"), "/markweave-icon.svg");
          const iconResponse = await page.request.get("/markweave-icon.svg");
          assert.equal(iconResponse.status(), 200);
          assert.match(
            iconResponse.headers()["content-type"],
            /image\/svg\+xml/,
          );
          const navigation = page.getByRole("navigation", { name: "Primary" });
          await page.evaluate(() => document.fonts.ready);
          assert.equal(
            (await navigation.boundingBox()).height,
            56,
            `The primary navigation is one row on ${route} at ${width}px`,
          );
          if (width === 390) {
            const selector = navigation.getByRole("group", { name: "Workspace" });
            const workflow = {
              "/convert": "2docx",
              "/presentations": "2pptx",
              "/revert": "2md",
            }[route];
            const menu = navigation.getByRole("button", {
              name: `Open menu, ${workflow}`,
            });
            for (const mobileWidth of [320, 375, 390]) {
              await page.setViewportSize({ width: mobileWidth, height: 844 });
              assert.ok(
                await selector.evaluate(
                  (group) =>
                    document.documentElement.scrollWidth <= innerWidth &&
                    Array.from(group.children).every(
                      (item) =>
                        item.scrollWidth <= item.clientWidth &&
                        item.getBoundingClientRect().right <= innerWidth,
                    ),
                ),
                `Both workspace labels fit on ${route} at ${mobileWidth}px`,
              );
              const selectorBounds = await selector.boundingBox();
              const menuBounds = await menu.boundingBox();
              assert.ok(
                Math.abs(selectorBounds.y + selectorBounds.height / 2 -
                  (menuBounds.y + menuBounds.height / 2)) < 1,
                `Workspace and menu stay in one row on ${route} at ${mobileWidth}px`,
              );
            }
            assert.equal(await menu.innerText(), workflow);
            await menu.click();
            const close = navigation.getByRole("button", { name: "Close menu" });
            await close.press("Escape");
            assert.equal(
              await menu.evaluate((button) => button === document.activeElement),
              true,
            );
          }
          const input = page.locator('input[name="source"]');
          await input.waitFor({ state: "attached" });
          if (width === 390 && route === "/convert") {
            const submit = page.getByRole("button", {
              name: "Convert",
              exact: true,
            });
            const [sourceId] = (await submit.getAttribute("aria-controls")).split(" ");
            const source = page.locator(`[id="${sourceId}"]`);
            await page.evaluate(() => window.scrollTo(0, document.body.scrollHeight));
            await submit.click();
            await source.getByRole("alert").waitFor();
            await page.waitForFunction((id) => {
              const { top, bottom } = document.getElementById(id).getBoundingClientRect();
              return top >= 0 && bottom <= innerHeight - 60;
            }, sourceId);
          }
          await input.setInputFiles({
            name: filename,
            mimeType: "application/octet-stream",
            buffer: Buffer.from("Synthetic content"),
          });
          const reverseRoute = route === "/revert";
          const sourceName = (name, bytes) =>
            reverseRoute ? `Selected ${name} (${bytes} B).` : name;
          const downloadName = reverseRoute
            ? "Download result"
            : /^Download \.(docx|pdf|zip|pptx)$/;
          const message = page.getByText(sourceName(filename, 17), {
            exact: true,
          });
          await message.waitFor();
          if (reverseRoute) {
            assert.equal(
              await page
                .getByRole("group", { name: "PowerPoint extraction" })
                .count(),
              0,
            );
          }
          const action = page.getByText(
            reverseRoute ? "Change file" : "Change",
            { exact: true },
          );
          const messageBounds = await message.boundingBox();
          const actionBounds = await action.boundingBox();
          assert.ok(messageBounds.y + messageBounds.height <= actionBounds.y);
          if (!reverseRoute) {
            const submit = page.getByRole("button", {
              name: route === "/presentations" ? "Create slides" : "Convert",
              exact: true,
            });
            assert.ok(
              await submit.evaluate(
                (node) => node.getBoundingClientRect().bottom <= innerHeight,
              ),
            );
          }

          assert.equal(
            await input.evaluate((node) => getComputedStyle(node).width),
            "1px",
          );
          const drop = await page.evaluateHandle((filename) => {
            const dt = new DataTransfer();
            dt.items.add(new File(["Dropped"], filename));
            return dt;
          }, `dropped-${filename}`);
          const zone = reverseRoute
            ? input.locator("..")
            : page.locator("[data-source-dropzone]");
          await zone.dispatchEvent("drop", { dataTransfer: drop });
          await page
            .getByText(sourceName(`dropped-${filename}`, 7), { exact: true })
            .waitFor();
          await drop.dispose();
          if (route === "/presentations") {
            const summary = page
              .locator("summary")
              .filter({ hasText: /^Advanced/ });
            const details = summary.locator("..");
            assert.equal(await details.evaluate((node) => node.open), false);
            await page.getByRole("button", { name: "Preview slide outline" }).waitFor();
            await summary.click();
            await page
              .getByLabel("Markdown format")
              .waitFor({ state: "visible" });
            await summary.click();
            assert.equal(await details.evaluate((node) => node.open), false);
          }
          const initialSearch = new Promise((resolve) => {
            templatesServed = resolve;
          });
          const draftKey = `${user.id}:${route.slice(1)}`;
          if (!reverseRoute)
            await waitForSavedSource(page, draftKey, `dropped-${filename}`);
          await page.reload();
          if (!reverseRoute) {
            await page.getByText(`dropped-${filename}`, { exact: true }).waitFor();
          }
          const history = reverseRoute
            ? page.getByTitle(job.id, { exact: true })
            : page.locator(`button[data-job-id="${job.id}"]`);
          const statusName = reverseRoute
            ? `${name} · succeeded`
            : `${name}, ${job.output.toUpperCase()}, succeeded`;
          await history
            .and(
              page.getByRole("button", {
                name: statusName,
                exact: reverseRoute,
              }),
            )
            .waitFor();
          if (!reverseRoute) {
            assert.equal(await history.getAttribute("title"), name);
            assert.ok(
              (await history.getAttribute("aria-label"))?.startsWith(
                `${statusName}, `,
              ),
            );
          }
          await history.click();
          if (!reverseRoute && width === 390) {
            const controlled = await history.getAttribute("aria-controls");
            const jobCard = page.locator(`[id="${controlled}"]`);
            await jobCard.getByRole("heading", { name: "Selected conversion" }).waitFor();
            await page.waitForFunction((id) => {
              const { top, bottom } = document.getElementById(id).getBoundingClientRect();
              return top >= 0 && bottom <= innerHeight - 60;
            }, controlled);
            await history.locator("..").and(page.locator("[data-selected]")).waitFor();
          }
          if (!ready) {
            const progress = page.getByRole("progressbar");
            await progress.waitFor();
            assert.equal(await progress.getAttribute("value"), "100");
            assert.equal(
              await page.getByRole("button", { name: downloadName }).count(),
              0,
            );
            ready = true;
            await history.click();
            await page.getByRole("button", { name: downloadName }).waitFor();
          }
          const download = page.getByRole("button", {
            name: downloadName,
            exact: true,
          });
          await download.waitFor();
          const start = page.getByRole("button", {
            name: reverseRoute
              ? "Start conversion"
              : route === "/presentations"
                ? "Create slides from current source"
                : "Convert current source",
            exact: true,
          });
          assert.equal(await download.getAttribute("data-variant"), "primary");
          assert.equal(await page.getByRole("progressbar").count(), 0);
          assert.equal(await start.getAttribute("data-variant"), reverseRoute ? "primary" : "secondary");
          if (route !== "/revert") {
            await waitForSavedSource(page, draftKey, `dropped-${filename}`, job.id);
            await page.reload();
            await page.getByRole("heading", { name: "Selected conversion" }).waitFor();
            await page.getByText(`dropped-${filename}`, { exact: true }).waitFor();
            assert.equal(await download.getAttribute("data-variant"), "primary");
            assert.equal(await start.getAttribute("data-variant"), "secondary");
            const searching = page.getByText("Searching templates…", {
              exact: true,
            });
            await initialSearch;
            await searching.waitFor({ state: "detached" });
            await page
              .locator("summary")
              .filter({ hasText: /^Pandoc default$/ })
              .click();
            const idle = await page.locator("#recent-heading").boundingBox();
            await page
              .getByRole("searchbox", { name: "Search active templates" })
              .fill("Board");
            await searching.waitFor();
            const busy = await page.locator("#recent-heading").boundingBox();
            releaseSearch();
            if (width >= 1024)
              assert.equal(
                busy.y,
                idle.y,
                "Desktop search keeps the history rail in place",
              );
          }
          await context.close();
        }
      }
    } finally {
      await browser.close();
    }
  },
);

test("every application shell holds one row at phone widths with the menu open or closed", { timeout: 90000 }, async () => {
  const routes = [
    "/",
    "/convert",
    "/presentations",
    "/revert",
    "/templates",
    "/composer",
    "/composer/library",
    "/composer/authors",
    "/composer/fill-templates",
    "/composer/connections",
    "/admin",
    "/admin/llm",
    "/users",
    "/session-policy",
    "/tokens",
  ];
  const browser = await chromium.launch({
    executablePath: process.env.MARKWEAVE_E2E_CHROMIUM || "/usr/bin/google-chrome-stable",
    chromiumSandbox: true,
  });
  try {
    const page = await browser.newPage({ baseURL, reducedMotion: "reduce" });
    await page.route("**/api/v1/**", async (route) => {
      if (new URL(route.request().url()).pathname === "/api/v1/session") {
        await route.fulfill({ json: user });
      } else {
        await route.fulfill({
          status: 503,
          json: { error: { code: "SERVICE_UNAVAILABLE", message: "Unavailable for this test." } },
        });
      }
    });
    for (const path of routes) {
      await page.goto(path);
      const nav = page.getByRole("navigation", { name: "Primary" });
      const open = nav.getByRole("button", { name: /^Open menu,/ });
      const close = nav.getByRole("button", { name: "Close menu", exact: true });
      const header = nav.locator("..");
      const backdrop = page.locator("[data-mobile-menu-backdrop]");
      for (const width of [360, 375, 390]) {
        await page.setViewportSize({ width, height: 844 });
        await open.waitFor();
        await page.evaluate(() => document.fonts.ready);
        assert.ok(await header.evaluate((element) => element.offsetHeight <= 57), `${path} at ${width}px, closed`);
        const { width: menuWidth } = await open.boundingBox();
        assert.ok(menuWidth >= 44 && menuWidth <= 56, `${path} menu width at ${width}px`);
        assert.ok(await nav.evaluate((element) => element.scrollWidth <= element.clientWidth), `${path} header overflow at ${width}px`);
        if (width >= 375) {
          const label = open.locator("span");
          const labelWidth = await label.evaluate(async (element) => {
            await document.fonts.ready;
            const text = document.createRange();
            text.selectNodeContents(element);
            return {
              text: text.getBoundingClientRect().width,
              box: element.getBoundingClientRect().width,
              scroll: element.scrollWidth,
              client: element.clientWidth,
            };
          });
          assert.ok(labelWidth.scroll <= labelWidth.client && labelWidth.text <= labelWidth.box, `${path} menu label at ${width}px ${JSON.stringify(labelWidth)}`);
        }
        if (path === "/templates") {
          const workspace = nav.getByRole("group", { name: "Workspace" });
          const convert = workspace.getByRole("link", { name: "Convert", exact: true });
          assert.equal(await convert.getAttribute("data-active"), "true");
          assert.equal(await convert.getAttribute("aria-current"), null);
        }
        await open.click();
        await close.waitFor();
        assert.ok(await header.evaluate((element) => element.offsetHeight <= 57), `${path} at ${width}px, open`);
        assert.equal((await close.boundingBox()).width, menuWidth);
        if (width === 390) {
          const point = { x: 8, y: 836 };
          assert.ok(await backdrop.evaluate((element, { x, y }) => document.elementFromPoint(x, y) === element, point));
          await page.mouse.click(point.x, point.y);
        } else if (width === 375) {
          await nav.getByRole("button", { name: "Sign out", exact: true }).press("Tab");
          assert.ok(await nav.evaluate((element) => !element.contains(document.activeElement)));
        } else {
          await close.press("Escape");
        }
        assert.equal(await backdrop.count(), 0);
        if (width !== 375)
          assert.ok(await open.evaluate((element) => document.activeElement === element));
      }
    }
  } finally {
    await browser.close();
  }
});
