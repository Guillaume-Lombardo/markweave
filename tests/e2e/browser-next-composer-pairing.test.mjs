import assert from "node:assert/strict";
import test from "node:test";
import { setTimeout as delay } from "node:timers/promises";

import { chromium } from "playwright-core";

const baseURL = process.env.MARKWEAVE_E2E_BASE_URL || "http://localhost:3100";
const mediaType = {
  docx: "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
  pdf: "application/pdf",
  pptx: "application/vnd.openxmlformats-officedocument.presentationml.presentation",
};

async function login(page) {
  await page.goto(`${baseURL}/login`, { waitUntil: "networkidle" });
  await page.getByRole("textbox", { name: "Username" }).fill("e2e-admin");
  await page.getByLabel("Password").fill("e2e-admin-password");
  await Promise.all([
    page.waitForURL("**/convert"),
    page.getByRole("button", { name: "Sign in" }).click(),
  ]);
}

async function request(page, method, path, options = {}) {
  const response = await page.evaluate(
    async ({ method, path, options }) => {
      const csrf = document.cookie
        .split(";")
        .map((part) => part.trim())
        .find((part) => part.startsWith("__Host-md_converter_csrf="))
        ?.split("=", 2)[1];
      const headers = {};
      if (method !== "GET" && csrf)
        headers["X-CSRF-Token"] = decodeURIComponent(csrf);
      if (options.etag) headers["If-Match"] = options.etag;
      if (options.key) headers["Idempotency-Key"] = options.key;
      let body;
      if (options.source) {
        const form = new FormData();
        form.set(
          "source",
          new File([options.source], options.filename, {
            type: "text/markdown",
          }),
        );
        body = form;
      } else if (options.json) {
        headers["Content-Type"] = "application/json";
        body = JSON.stringify(options.json);
      }
      const result = await fetch(path, {
        method,
        body,
        headers,
        credentials: "same-origin",
        cache: "no-store",
      });
      const text = await result.text();
      let json;
      try {
        json = JSON.parse(text);
      } catch {
        json = null;
      }
      return { status: result.status, text, json };
    },
    { method, path, options },
  );
  assert.ok(
    response.status >= 200 && response.status < 300,
    `${method} ${path}: HTTP ${response.status} ${response.text}`,
  );
  return response.json;
}

async function createGeneratedRevisions(page) {
  const filename = `pairing-${crypto.randomUUID()}.md`;
  const draft = await request(page, "POST", "/api/v1/composer/drafts", {
    filename,
    source: "# Paired preview\n\nOne stable paragraph.\n",
  });
  const path = `/api/v1/composer/drafts/${draft.id}`;
  const generated = { docx: [], pdf: [], pptx: [] };
  for (const output of ["docx", "pdf", "pptx", "docx"]) {
    const current = await request(page, "GET", path);
    const source = await request(page, "POST", `${path}/revisions/from-draft`, {
      etag: current.etag,
      key: crypto.randomUUID(),
    });
    const updated = await request(page, "GET", path);
    const job = await request(
      page,
      "POST",
      `${path}/revisions/${source.id}/generations`,
      {
        etag: updated.etag,
        key: crypto.randomUUID(),
        json: {
          output,
          template_id: null,
          template_version_id: null,
          presentation_dialect: output === "pptx" ? "auto" : null,
          slide_level: output === "pptx" ? 2 : null,
        },
      },
    );
    let result;
    const deadline = Date.now() + 90_000;
    while (Date.now() < deadline) {
      const status = await request(
        page,
        "GET",
        `${path}/generations/${job.id}`,
      );
      if (status.result_revision_id) {
        result = await request(
          page,
          "GET",
          `${path}/revisions/${status.result_revision_id}`,
        );
        break;
      }
      if (status.status === "succeeded" && status.publishable) {
        const fresh = await request(page, "GET", path);
        result = await request(
          page,
          "POST",
          `${path}/generations/${job.id}/publish`,
          { etag: fresh.etag, key: crypto.randomUUID() },
        );
        break;
      }
      assert.ok(
        !["failed", "cancelled", "expired"].includes(status.status),
        `Generation ${job.id} ended as ${status.status}`,
      );
      await delay(200);
    }
    assert.ok(result, `${output} generation did not finish`);
    assert.ok(
      result.artifacts.some(
        (artifact) =>
          artifact.kind === "preview" &&
          artifact.media_type === mediaType[output],
      ),
      `${output} result has no exact preview artifact`,
    );
    generated[output].push(result.id);
  }
  // Each restore adds one revision, so the last two DOCX copies number 9 and 10.
  for (let copy = 0; copy < 2; copy += 1) {
    const current = await request(page, "GET", path);
    const restored = await request(
      page,
      "POST",
      `${path}/revisions/${generated.docx.at(-1)}/restore`,
      { etag: current.etag, key: crypto.randomUUID() },
    );
    assert.ok(
      restored.artifacts.some(
        (artifact) =>
          artifact.kind === "preview" && artifact.media_type === mediaType.docx,
      ),
      "restored DOCX has no exact preview artifact",
    );
    generated.docx.push(restored.id);
  }
  return { draftId: draft.id, generated };
}

function artifact(draftId, revisionId, kind) {
  return `/api/v1/composer/drafts/${draftId}/revisions/${revisionId}/artifacts/${kind}`;
}

async function revisionNumber(page, revisionId) {
  const option = page
    .getByRole("combobox", { name: "Revision history" })
    .locator(`option[value="${revisionId}"]`);
  const match = /^Revision (\d+)(?: · |$)/.exec(await option.textContent());
  assert.ok(match, `Missing revision number for ${revisionId}`);
  return match[1];
}

async function assertDisplayed(page, draftId, selectedId, visibleId, format) {
  const history = page.getByRole("combobox", { name: "Revision history" });
  await history
    .locator(`option[value="${selectedId}"]:checked`)
    .waitFor({ state: "attached" });
  const selectedNumber = await revisionNumber(page, selectedId);
  const visibleNumber = await revisionNumber(page, visibleId);
  const toolbar = page.getByRole("group", { name: "Preview controls" });
  await toolbar
    .getByRole("button", {
      name: `Download revision ${visibleNumber}`,
      exact: true,
    })
    .waitFor();
  const sentence = page.getByText(/^Showing .* revision \d+\./);
  if (selectedId === visibleId) {
    await sentence.waitFor({ state: "detached" });
  } else {
    await page
      .getByText(
        `Showing ${format.toUpperCase()} revision ${visibleNumber}. Revision ${selectedNumber} is selected.`,
        { exact: true },
      )
      .waitFor();
  }
  await page
    .getByText(`${format.toUpperCase()} preview`, { exact: true })
    .waitFor();
  // A displayed preview always enables zoom and shows its percentage.
  await toolbar.getByText(/^\d+%$/).waitFor();
  assert.equal(await toolbar.getByText("—", { exact: true }).count(), 0);
  const restore =
    selectedId === visibleId
      ? "Restore as new revision"
      : `Restore revision ${selectedNumber} as new revision`;
  await page.getByRole("button", { name: restore, exact: true }).waitFor();
  if (format !== "pdf") {
    await page
      .getByTestId(`preview-${visibleId}`)
      .and(page.locator('iframe[aria-hidden="false"]'))
      .waitFor();
  }
  const visibleDownloads = page
    .locator("a:visible, button:visible")
    .filter({ hasText: /Download.*revision/i });
  assert.equal(await visibleDownloads.count(), 1);
  assert.equal(
    await visibleDownloads.first().evaluate((element) => element.tagName),
    "BUTTON",
  );
  assert.equal(
    (await visibleDownloads.first().textContent()).trim(),
    `Download revision ${visibleNumber}`,
  );
  assert.equal(await visibleDownloads.first().getAttribute("href"), null);
  assert.equal(
    await page
      .locator(`a[href="${artifact(draftId, visibleId, "download")}"]`)
      .count(),
    0,
  );
}

async function assertFidelityContrast(page, note) {
  try {
    for (const colorScheme of ["light", "dark"]) {
      await page.emulateMedia({ colorScheme });
      const contrast = await page.getByText(note).evaluate((element) => {
        const pixels = document.createElement("canvas").getContext("2d");
        const luminance = (color) => {
          pixels.fillStyle = color;
          pixels.fillRect(0, 0, 1, 1);
          const rgb = [...pixels.getImageData(0, 0, 1, 1).data].slice(0, 3);
          const weights = [0.2126, 0.7152, 0.0722];
          return rgb.reduce((sum, channel, index) => {
            const srgb = channel / 255;
            const linear =
              srgb <= 0.04045 ? srgb / 12.92 : ((srgb + 0.055) / 1.055) ** 2.4;
            return sum + weights[index] * linear;
          }, 0);
        };
        let parent = element;
        let background = getComputedStyle(parent).backgroundColor;
        while (parent.parentElement && background === "rgba(0, 0, 0, 0)") {
          parent = parent.parentElement;
          background = getComputedStyle(parent).backgroundColor;
        }
        const foreground = luminance(getComputedStyle(element).color);
        const backdrop = luminance(background);
        return (
          (Math.max(foreground, backdrop) + 0.05) /
          (Math.min(foreground, backdrop) + 0.05)
        );
      });
      assert.ok(contrast >= 4.5, `${note} in ${colorScheme}: ${contrast}:1`);
    }
  } finally {
    await page.emulateMedia({ colorScheme: null });
  }
}

async function assertPairedDownload(page, draftId, revisionId, format) {
  const path = artifact(draftId, revisionId, "download");
  const number = await revisionNumber(page, revisionId);
  const [response, browserDownload] = await Promise.all([
    page.waitForResponse(
      (candidate) =>
        new URL(candidate.url()).pathname === path &&
        candidate.request().method() === "GET",
    ),
    page.waitForEvent("download"),
    page.getByRole("button", { name: `Download revision ${number}` }).click(),
  ]);
  assert.equal(response.status(), 200);
  assert.equal(
    browserDownload.suggestedFilename(),
    `revision-${revisionId}.${format}`,
  );
}

async function holdArtifact(page, path, fail = false) {
  let startedResolve;
  let releaseResolve;
  const started = new Promise((resolve, reject) => {
    const timeout = setTimeout(
      () => reject(new Error(`The preview never requested ${path}`)),
      15_000,
    );
    startedResolve = () => {
      clearTimeout(timeout);
      resolve();
    };
  });
  const released = new Promise((resolve) => {
    releaseResolve = resolve;
  });
  const match = (url) => url.pathname === path;
  const handler = async (route) => {
    startedResolve();
    await released;
    if (fail)
      await route.fulfill({
        status: 200,
        contentType: "text/plain",
        body: "wrong artifact type",
      });
    else await route.continue();
  };
  await page.route(match, handler);
  return {
    started,
    release: () => releaseResolve(),
    remove: () => page.unroute(match, handler),
  };
}

async function assertFailedReplacement(page, draftId, selected, retained) {
  const toolbar = page.getByRole("group", { name: "Preview controls" });
  const preview = toolbar.locator("..");
  const status = preview.getByRole("status");
  const alert = preview.getByRole("alert");
  const revision = await revisionNumber(page, selected);
  const held = await holdArtifact(
    page,
    artifact(draftId, selected, "preview"),
    true,
  );
  await page
    .getByRole("combobox", { name: "Revision history" })
    .selectOption(selected);
  await held.started;
  await status.waitFor();
  assert.equal(await status.textContent(), `Preparing revision ${revision}…`);
  await assertDisplayed(page, draftId, selected, retained, "docx");
  const paragraph = page
    .getByTestId(`preview-${retained}`)
    .and(page.locator('iframe[aria-hidden="false"]'))
    .contentFrame()
    .getByText("One stable paragraph.", { exact: true });
  await paragraph.waitFor();
  const preparingBox = await toolbar.boundingBox();
  assert.ok(preparingBox);
  const titleBox = await toolbar.getByText("DOCX preview").boundingBox();
  const downloadBox = await toolbar
    .getByRole("button", { name: /Download revision/ })
    .boundingBox();
  assert.ok(titleBox && downloadBox);
  const titleCenter = titleBox.y + titleBox.height / 2;
  const downloadCenter = downloadBox.y + downloadBox.height / 2;
  assert.ok(Math.abs(titleCenter - downloadCenter) <= 1);
  held.release();
  await alert.waitFor();
  assert.equal(await alert.count(), 1);
  assert.equal(
    await alert.textContent(),
    `Revision ${revision} can't be previewed: unexpected file type.`,
  );
  assert.equal(await status.count(), 0);
  assert.deepEqual(await toolbar.boundingBox(), preparingBox);
  await paragraph.waitFor();
  await assertDisplayed(page, draftId, selected, retained, "docx");
  await held.remove();
}

async function assertFirstToolbar(page, draftId, revisionId) {
  const held = await holdArtifact(
    page,
    artifact(draftId, revisionId, "preview"),
    true,
  );
  const toolbar = page.getByRole("group", { name: "Preview controls" });
  const preview = toolbar.locator("..");
  const download = toolbar.getByRole("button", { name: /Download revision/ });
  const zoomOut = toolbar.getByRole("button", { name: "Zoom out" });
  const zoomIn = toolbar.getByRole("button", { name: "Zoom in" });
  const assertZoomUnavailable = async () => {
    assert.equal(await zoomOut.isDisabled(), true);
    assert.equal(await zoomIn.isDisabled(), true);
    await toolbar.getByText("—", { exact: true }).waitFor();
    assert.equal(await toolbar.getByText(/^\d+%$/).count(), 0);
  };
  const boxes = async () => {
    await page.evaluate(() => scrollTo(0, 0));
    await page.evaluate(() => document.fonts.ready);
    const toolbarBox = await toolbar.boundingBox();
    const downloadBox = await download.boundingBox();
    assert.ok(toolbarBox && downloadBox);
    assert.equal(
      await preview.getByRole("button", { name: /Download revision/ }).count(),
      1,
    );
    return { toolbarBox, downloadBox };
  };
  const path = `${baseURL}/composer?draft=${draftId}`;
  await page.goto(path);
  await held.started;
  const number = await revisionNumber(page, revisionId);
  await preview
    .getByText(`Preparing revision ${number}…`, { exact: true })
    .waitFor();
  const loading = await boxes();
  await assertZoomUnavailable();
  await assertPairedDownload(page, draftId, revisionId, "docx");
  held.release();
  await preview
    .getByText(`Revision ${number} can't be previewed: unexpected file type.`, {
      exact: true,
    })
    .waitFor();
  await page.evaluate(() => scrollTo(0, 0));
  assert.deepEqual(await boxes(), loading);
  await assertZoomUnavailable();
  await assertPairedDownload(page, draftId, revisionId, "docx");
  await held.remove();
  await page.goto(path);
  await assertDisplayed(page, draftId, revisionId, revisionId, "docx");
  assert.deepEqual(await boxes(), loading);
  assert.equal(await zoomIn.isDisabled(), false);
}

// Control boxes relative to the toolbar, which content above it may move.
async function toolbarGeometry(page) {
  const toolbar = page.getByRole("group", { name: "Preview controls" });
  await page.evaluate(() => document.fonts.ready);
  const origin = await toolbar.boundingBox();
  assert.ok(origin);
  const box = async (locator) => {
    const value = await locator.boundingBox();
    assert.ok(value);
    return {
      x: value.x - origin.x,
      y: value.y - origin.y,
      width: value.width,
      height: value.height,
    };
  };
  return {
    toolbar: { width: origin.width, height: origin.height },
    title: await box(toolbar.getByText(/^[A-Z]+ preview$/)),
    zoomOut: await box(toolbar.getByRole("button", { name: "Zoom out" })),
    zoom: await box(toolbar.getByText(/^\d+%$/)),
    zoomIn: await box(toolbar.getByRole("button", { name: "Zoom in" })),
    download: await box(
      toolbar.getByRole("button", { name: /^Download revision \d+$/ }),
    ),
  };
}

async function assertStableToolbarAcrossDigits(page, draftId, nine, ten) {
  assert.equal(await revisionNumber(page, nine), "9");
  assert.equal(await revisionNumber(page, ten), "10");
  const history = page.getByRole("combobox", { name: "Revision history" });
  await history.selectOption(nine);
  await assertDisplayed(page, draftId, nine, nine, "docx");
  const single = await toolbarGeometry(page);
  await history.selectOption(ten);
  await assertDisplayed(page, draftId, ten, ten, "docx");
  assert.deepEqual(await toolbarGeometry(page), single);
}

// Keyboard users reach each zoom bound and keep focus there.
async function assertZoomBounds(page, fittedPercent) {
  const toolbar = page.getByRole("group", { name: "Preview controls" });
  const zoomOut = toolbar.getByRole("button", { name: "Zoom out" });
  const zoomIn = toolbar.getByRole("button", { name: "Zoom in" });
  const download = toolbar.getByRole("button", {
    name: /^Download revision \d+$/,
  });
  const focused = (locator) =>
    locator.evaluate((element) => element === document.activeElement);
  const pressToBound = async (button, percent) => {
    for (let step = 0; step < 12; step += 1) {
      if ((await button.getAttribute("aria-disabled")) === "true") break;
      await page.keyboard.press("Enter");
    }
    await toolbar.getByText(percent, { exact: true }).waitFor();
    assert.equal(await button.getAttribute("aria-disabled"), "true");
    assert.equal(await button.isDisabled(), true);
    await page.keyboard.press("Enter");
    await toolbar.getByText(percent, { exact: true }).waitFor();
    assert.equal(await focused(button), true);
  };
  await zoomOut.focus();
  await pressToBound(zoomOut, `${Math.min(50, fittedPercent)}%`);
  await page.keyboard.press("Tab");
  assert.equal(await focused(zoomIn), true);
  assert.equal(await zoomIn.isDisabled(), false);
  await pressToBound(zoomIn, "200%");
  await page.keyboard.press("Tab");
  assert.equal(await focused(download), true);
  assert.equal(await zoomOut.isDisabled(), false);
}

// At 320 px the label shortens to "Download N" and the controls keep one row.
async function assertNarrowToolbar(page, draftId, nine, ten) {
  await page.setViewportSize({ width: 320, height: 700 });
  const toolbar = page.getByRole("group", { name: "Preview controls" });
  const history = page.getByRole("combobox", { name: "Revision history" });
  for (const [number, revisionId] of [
    ["9", nine],
    ["10", ten],
  ]) {
    await history.selectOption(revisionId);
    await assertDisplayed(page, draftId, revisionId, revisionId, "docx");
    const download = toolbar.getByRole("button", {
      name: `Download revision ${number}`,
      exact: true,
    });
    const word = await download
      .getByText("revision", { exact: true })
      .boundingBox();
    assert.ok(word && word.width <= 1, `revision ${number} label is not short`);
    const rows = new Set();
    for (const control of [
      toolbar.getByRole("button", { name: "Zoom out" }),
      toolbar.getByRole("button", { name: "Zoom in" }),
      download,
    ]) {
      const box = await control.boundingBox();
      assert.ok(box && box.height >= 40, `${number}: ${JSON.stringify(box)}`);
      rows.add(Math.round(box.y));
    }
    assert.equal(rows.size, 1, `revision ${number} toolbar wraps`);
    assert.equal(
      await page.evaluate(
        () => document.documentElement.scrollWidth <= innerWidth,
      ),
      true,
    );
  }
}

async function assertFittedDocx(page, draftId, revisionId, width) {
  await page.setViewportSize({ width, height: width === 1440 ? 900 : 844 });
  await page.goto(`${baseURL}/composer?draft=${draftId}`);
  await assertDisplayed(page, draftId, revisionId, revisionId, "docx");
  const iframe = page.getByTestId(`preview-${revisionId}`);
  const bounds = await iframe
    .contentFrame()
    .locator("section.docx")
    .first()
    .evaluate((element) => {
      const { left, right } = element.getBoundingClientRect();
      return {
        left,
        right,
        frameWidth: innerWidth,
        fittedPercent: Math.round(
          100 * Math.min(1, (innerWidth - 32) / element.offsetWidth),
        ),
        shadow: getComputedStyle(element).boxShadow,
        spacing: getComputedStyle(element).marginBottom,
      };
    });
  assert.ok(
    bounds.left >= 0 && bounds.right <= bounds.frameWidth,
    `${width}px: ${JSON.stringify(bounds)}`,
  );
  assert.match(bounds.shadow, /rgba\(27, 33, 37, 0\.12\)/);
  assert.equal(bounds.spacing, "16px");
  const toolbar = page.getByRole("group", { name: "Preview controls" });
  await toolbar
    .getByText(`${bounds.fittedPercent}%`, { exact: true })
    .waitFor();
  if (width < 640) {
    for (const name of ["Zoom out", "Zoom in"]) {
      const target = await toolbar.getByRole("button", { name }).boundingBox();
      assert.ok(target && target.width >= 40 && target.height >= 40, name);
    }
    const download = await toolbar
      .getByRole("button", { name: /^Download revision \d+$/ })
      .boundingBox();
    assert.ok(download && download.height >= 40, "Download");
  }
  await assertZoomBounds(page, bounds.fittedPercent);
}

test(
  "whole Composer workspace keeps selected and displayed revisions paired across formats and failures",
  { timeout: 600_000 },
  async () => {
    assert.ok(
      ["standalone", "distributed"].includes(process.env.MARKWEAVE_E2E_PROFILE),
    );
    const browser = await chromium.launch({
      executablePath:
        process.env.MARKWEAVE_E2E_CHROMIUM || "/usr/bin/google-chrome-stable",
      headless: true,
    });
    const context = await browser.newContext({
      baseURL,
      serviceWorkers: "block",
    });
    const page = await context.newPage();
    const externalRequests = new Set();
    await page.route("**/*", (route) => {
      const url = route.request().url();
      if (new URL(url).origin === new URL(baseURL).origin)
        return route.continue();
      externalRequests.add(url);
      return route.abort();
    });
    try {
      await login(page);
      await page.goto(`${baseURL}/composer`);
      const source = page.getByLabel("Markdown or Office source");
      await source.setInputFiles({
        name: "paired-source.md",
        mimeType: "text/markdown",
        buffer: Buffer.from("# Paired preview"),
      });
      const sourceRow = page
        .getByText("paired-source.md", { exact: true })
        .locator("..");
      await sourceRow
        .getByText("Choose source file", { exact: true, selector: "label" })
        .waitFor();
      await sourceRow.getByRole("button", { name: "Create draft" }).waitFor();
      const { draftId, generated } = await createGeneratedRevisions(page);
      const [docxA, , docxNine, docxB] = generated.docx;
      const [pdf] = generated.pdf;
      const [pptx] = generated.pptx;
      await page.setViewportSize({ width: 640, height: 900 });
      await assertFirstToolbar(page, draftId, docxB);
      await assertStableToolbarAcrossDigits(page, draftId, docxNine, docxB);
      await assertNarrowToolbar(page, draftId, docxNine, docxB);
      for (const width of [390, 1440]) {
        await assertFittedDocx(page, draftId, docxB, width);
      }
      await page.goto(`${baseURL}/composer?draft=${draftId}`);
      const history = page.getByRole("combobox", { name: "Revision history" });
      await history.selectOption(docxA);
      await assertDisplayed(page, draftId, docxA, docxA, "docx");

      await assertFidelityContrast(page, /^Native Word preview/);
      const wordFrame = page.getByTestId(`preview-${docxA}`).contentFrame();
      const wordLayout = await wordFrame
        .locator(".docx-wrapper")
        .evaluate((wrapper) => {
          const page = getComputedStyle(wrapper.querySelector("section.docx"));
          return {
            body: getComputedStyle(document.body).backgroundColor,
            wrapper: getComputedStyle(wrapper).backgroundColor,
            wrapperPadding: getComputedStyle(wrapper).padding,
            documentPadding: getComputedStyle(wrapper.parentElement).padding,
            page: page.backgroundColor,
            pagePaddingLeft: Number.parseFloat(page.paddingLeft),
          };
        });
      const { pagePaddingLeft, ...canvas } = wordLayout;
      assert.deepEqual(canvas, {
        body: "rgb(239, 237, 231)",
        wrapper: "rgba(0, 0, 0, 0)",
        wrapperPadding: "16px",
        documentPadding: "0px",
        page: "rgb(255, 255, 255)",
      });
      assert.ok(
        pagePaddingLeft > 0,
        `DOCX page padding-left is ${pagePaddingLeft}px`,
      );
      try {
        await page.emulateMedia({ colorScheme: "dark" });
        const darkMat = await wordFrame
          .locator(".docx-wrapper")
          .evaluate((wrapper) => ({
            body: getComputedStyle(document.body).backgroundColor,
            page: getComputedStyle(wrapper.querySelector("section.docx"))
              .backgroundColor,
            text: getComputedStyle(wrapper.querySelector("section.docx")).color,
          }));
        assert.deepEqual(darkMat, {
          body: "rgb(32, 37, 42)",
          page: "rgb(255, 255, 255)",
          text: "rgb(0, 0, 0)",
        });
      } finally {
        await page.emulateMedia({ colorScheme: null });
      }

      const desktop = page.viewportSize();
      assert.ok(desktop);
      await page.setViewportSize({ width: 640, height: desktop.height });
      await assertFailedReplacement(page, draftId, docxB, docxA);
      await history.selectOption(docxA);
      await assertDisplayed(page, draftId, docxA, docxA, "docx");
      await page.setViewportSize(desktop);
      await assertFailedReplacement(page, draftId, pdf, docxA);
      await history.selectOption(docxA);
      await assertDisplayed(page, draftId, docxA, docxA, "docx");

      const sameFormat = await holdArtifact(
        page,
        artifact(draftId, docxB, "preview"),
      );
      await history.selectOption(docxB);
      await sameFormat.started;
      await assertDisplayed(page, draftId, docxB, docxA, "docx");
      await assertPairedDownload(page, draftId, docxA, "docx");
      await page.getByText(/Preparing revision/).waitFor();
      sameFormat.release();
      await assertDisplayed(page, draftId, docxB, docxB, "docx");
      await assertPairedDownload(page, draftId, docxB, "docx");
      await sameFormat.remove();

      const toPdf = await holdArtifact(page, artifact(draftId, pdf, "preview"));
      await history.selectOption(pdf);
      await toPdf.started;
      await assertDisplayed(page, draftId, pdf, docxB, "docx");
      toPdf.release();
      await page.getByLabel("PDF page 1", { exact: true }).waitFor();
      await assertDisplayed(page, draftId, pdf, pdf, "pdf");
      await assertPairedDownload(page, draftId, pdf, "pdf");
      await toPdf.remove();

      const toDocx = await holdArtifact(
        page,
        artifact(draftId, docxA, "preview"),
      );
      await history.selectOption(docxA);
      await toDocx.started;
      await assertDisplayed(page, draftId, docxA, pdf, "pdf");
      toDocx.release();
      await assertDisplayed(page, draftId, docxA, docxA, "docx");
      await toDocx.remove();

      const brokenPptx = await holdArtifact(
        page,
        artifact(draftId, pptx, "preview"),
        true,
      );
      await history.selectOption(pptx);
      await brokenPptx.started;
      await assertDisplayed(page, draftId, pptx, docxA, "docx");
      await assertPairedDownload(page, draftId, docxA, "docx");
      brokenPptx.release();
      await page
        .getByRole("alert")
        .filter({
          hasText: `Revision ${await revisionNumber(page, pptx)} can't be previewed: unexpected file type.`,
        })
        .waitFor();
      await assertDisplayed(page, draftId, pptx, docxA, "docx");
      await assertPairedDownload(page, draftId, docxA, "docx");
      await brokenPptx.remove();

      await history.selectOption(docxA);
      await assertDisplayed(page, draftId, docxA, docxA, "docx");
      const toPptx = await holdArtifact(
        page,
        artifact(draftId, pptx, "preview"),
      );
      await history.selectOption(pptx);
      await toPptx.started;
      await assertDisplayed(page, draftId, pptx, docxA, "docx");
      toPptx.release();
      await assertDisplayed(page, draftId, pptx, pptx, "pptx");
      await assertFidelityContrast(page, /^Native PowerPoint preview/);
      await assertPairedDownload(page, draftId, pptx, "pptx");
      await toPptx.remove();

      await history.selectOption(pdf);
      await assertDisplayed(page, draftId, pdf, pdf, "pdf");
      await history.selectOption(docxB);
      await assertDisplayed(page, draftId, docxB, docxB, "docx");
      await request(page, "POST", "/api/v1/logout");
      const unauthorizedDownload = page.waitForResponse(
        (response) =>
          new URL(response.url()).pathname ===
            artifact(draftId, docxB, "download") && response.status() === 401,
      );
      await page
        .getByRole("button", {
          name: `Download revision ${await revisionNumber(page, docxB)}`,
        })
        .click();
      await unauthorizedDownload;
      await page.waitForURL("**/login");
      assert.equal(
        await page.getByRole("heading", { name: "Composer" }).count(),
        0,
      );
      await login(page);
      await page.goto(`${baseURL}/composer?draft=${draftId}`);
      const generate = page.getByRole("button", {
        name: "Generate DOCX",
        exact: true,
      });
      const publication = (url) =>
        url.pathname.startsWith(
          `/api/v1/composer/drafts/${draftId}/generations/`,
        ) && url.pathname.endsWith("/publish");
      await page.route(publication, (route) => route.fulfill({ status: 503 }));
      await generate.click();
      const unpublished = page.getByText(
        "Generation · DOCX · Succeeded · Not published",
        { exact: true },
      );
      await unpublished.waitFor({ timeout: 90_000 });
      const retryPublication = page.getByRole("button", {
        name: "Retry publication",
      });
      await retryPublication.waitFor();
      await page
        .getByRole("alert")
        .filter({
          hasText: "The service returned an unexpected response.",
        })
        .waitFor();
      await page.unroute(publication);
      await retryPublication.click();
      await page
        .getByText("Generated revision is ready to preview and download.")
        .waitFor();
      await unpublished.waitFor({ state: "hidden" });
      assert.deepEqual([...externalRequests], []);
    } finally {
      await context.close();
      await browser.close();
    }
  },
);
