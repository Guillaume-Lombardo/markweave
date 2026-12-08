import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { readFile } from "node:fs/promises";
import https from "node:https";
import test from "node:test";
import { setTimeout as delay } from "node:timers/promises";

import { chromium } from "playwright-core";

const baseURL = process.env.MARKWEAVE_E2E_BASE_URL || "http://localhost:3100";

async function request(page, method, path, upload, payload, extraHeaders = {}) {
  return page.evaluate(
    async ({ method, path, upload, payload, extraHeaders }) => {
      const csrf = document.cookie
        .split(";")
        .map((part) => part.trim())
        .find((part) => part.startsWith("__Host-md_converter_csrf="))
        ?.split("=", 2)[1];
      const headers = { ...extraHeaders };
      let body;
      if (method !== "GET" && csrf)
        headers["X-CSRF-Token"] = decodeURIComponent(csrf);
      if (upload) {
        body = new FormData();
        body.set(
          "source",
          new File([upload], "scanner-unavailable.md", {
            type: "text/markdown",
          }),
        );
      } else if (payload !== undefined) {
        headers["Content-Type"] = "application/json";
        body = JSON.stringify(payload);
      }
      const response = await fetch(path, {
        method,
        headers,
        body,
        cache: "no-store",
        credentials: "same-origin",
      });
      const text = await response.text();
      let json;
      try {
        json = JSON.parse(text);
      } catch {
        json = null;
      }
      return {
        status: response.status,
        retryAfter: response.headers.get("Retry-After"),
        text,
        json,
      };
    },
    { method, path, upload, payload, extraHeaders },
  );
}

async function libraryUpload(page, content) {
  return page.evaluate(async (content) => {
    const csrf = document.cookie
      .split(";")
      .map((part) => part.trim())
      .find((part) => part.startsWith("__Host-md_converter_csrf="))
      ?.split("=", 2)[1];
    const body = new FormData();
    body.set(
      "file",
      new File([content], "scanner-unavailable.md", { type: "text/markdown" }),
    );
    const response = await fetch("/api/v1/composer/library", {
      method: "POST",
      headers: { "X-CSRF-Token": decodeURIComponent(csrf ?? "") },
      body,
      cache: "no-store",
      credentials: "same-origin",
    });
    return { status: response.status, json: await response.json() };
  }, content);
}

/** The typed phase left one exact library document; it must stay intact. */
async function assertLibraryIntact(page, profile) {
  const state = JSON.parse(
    await readFile(`/browser-session/composer-library-${profile}.json`, "utf8"),
  );
  const documentPath = `/api/v1/composer/library/${state.documentId}`;
  const document = await request(page, "GET", documentPath);
  assert.equal(document.status, 200);
  assert.equal(document.json.current_version_id, state.versionId);
  const content = await page.request.get(
    `${documentPath}/versions/${state.versionId}/content`,
  );
  assert.equal(content.status(), 200);
  const bytes = await content.body();
  assert.equal(bytes.toString("utf8"), state.content);
  assert.equal(createHash("sha256").update(bytes).digest("hex"), state.sha256);
  const excerpts = await request(
    page,
    "POST",
    "/api/v1/composer/library/excerpts",
    undefined,
    { references: [{ version_id: state.versionId, chunk: 0 }] },
  );
  assert.equal(excerpts.status, 200);
  assert.match(excerpts.json.excerpts[0].text, /keeps exact bytes/);
  const search = await request(
    page,
    "POST",
    "/api/v1/composer/library/search",
    undefined,
    { query: state.query },
  );
  assert.equal(search.status, 200);
  assert.deepEqual(
    search.json.results.map((hit) => hit.document_id),
    [state.documentId],
  );
}

async function slowCalls(ca) {
  return new Promise((resolve, reject) => {
    const call = https.get(
      {
        hostname: "e2e-llm",
        port: 8443,
        path: "/e2e/status",
        ca,
        timeout: 1_000,
      },
      (response) => {
        let body = "";
        response.setEncoding("utf8");
        response.on("data", (chunk) => {
          body += chunk;
        });
        response.on("end", () => {
          if (response.statusCode !== 200)
            reject(new Error("Provider control endpoint failed"));
          else resolve(JSON.parse(body).slow_calls);
        });
      },
    );
    call.on("timeout", () =>
      call.destroy(new Error("Provider control endpoint timed out")),
    );
    call.on("error", reject);
  });
}

async function waitForSlowCall(ca, previous) {
  const deadline = Date.now() + 2_000;
  while (Date.now() < deadline) {
    if ((await slowCalls(ca)) > previous) return;
    await delay(20);
  }
  assert.fail("The model step did not reach the HTTPS provider");
}

async function verifyHeldGenerationCancellation(page, profile) {
  const source = `# Held Composer generation ${profile}\n\nKeep this approved text.\n`;
  const created = await request(
    page,
    "POST",
    "/api/v1/composer/drafts",
    source,
  );
  assert.equal(created.status, 201, created.text);
  const path = `/api/v1/composer/drafts/${created.json.id}`;
  const captured = await request(
    page,
    "POST",
    `${path}/revisions/from-source`,
    undefined,
    undefined,
    {
      "If-Match": created.json.etag,
      "Idempotency-Key": `held-source-${profile}-${Date.now()}`,
    },
  );
  assert.equal(captured.status, 201, captured.text);
  await page.goto(`${baseURL}/composer?draft=${created.json.id}`, {
    waitUntil: "networkidle",
  });
  const generate = page.getByRole("button", {
    name: "Generate DOCX",
    exact: true,
  });
  await generate.waitFor();
  const accepted = page.waitForResponse(
    (response) =>
      /\/revisions\/[^/]+\/generations$/.test(
        new URL(response.url()).pathname,
      ) &&
      response.request().method() === "POST" &&
      response.status() === 202,
  );
  await generate.click();
  const generation = await (await accepted).json();
  assert.equal(generation.status, "queued");
  assert.equal(typeof generation.source_revision_id, "string");
  const approvedSource = await request(
    page,
    "GET",
    `${path}/revisions/${generation.source_revision_id}`,
  );
  assert.equal(approvedSource.status, 200);
  assert.equal(JSON.parse(approvedSource.json.approved_values).content, source);
  await page.reload({ waitUntil: "networkidle" });
  const recovered = await request(
    page,
    "GET",
    `${path}/generations?limit=20&offset=0`,
  );
  assert.equal(recovered.status, 200);
  assert.equal(
    recovered.json.generations.filter((item) => item.id === generation.id)
      .length,
    1,
  );
  assert.equal(
    recovered.json.generations.find((item) => item.id === generation.id)
      ?.job_id,
    generation.job_id,
  );
  await page.getByRole("button", { name: "Cancel generation" }).click();
  await page.getByText("Generation cancellation requested.").waitFor();
  const cancelled = await request(
    page,
    "GET",
    `${path}/generations/${generation.id}`,
  );
  assert.equal(cancelled.status, 200);
  assert.equal(cancelled.json.status, "cancelled");
  const unchanged = await request(page, "GET", path);
  assert.equal(unchanged.status, 200);
  assert.equal(
    unchanged.json.current_revision_id,
    generation.source_revision_id,
    "Cancellation must retain the exact approved source without publishing output",
  );
  const download = await request(
    page,
    "GET",
    `${path}/revisions/${captured.json.id}/artifacts/download`,
  );
  assert.equal(download.status, 200);
  assert.equal(download.text, source);
}

test("Composer retains exact owner artifacts through scanner outage and restore", async () => {
  const profile = process.env.MARKWEAVE_E2E_PROFILE;
  const phase = process.env.MARKWEAVE_E2E_COMPOSER_PHASE;
  assert.ok(profile === "standalone" || profile === "distributed");
  assert.ok(
    [
      "scanner-unavailable",
      "restart",
      "restored-backup",
      "key-unavailable",
      "key-restored",
    ].includes(phase),
  );
  const statePath = process.env.MARKWEAVE_E2E_COMPOSER_STATE;
  assert.ok(statePath?.startsWith("/browser-session/composer-"));
  const {
    draftId,
    revisionId,
    restoredId,
    generatedRevisions,
    connectionId,
    backupConnectionId,
    source,
  } = JSON.parse(await readFile(statePath, "utf8"));
  const browser = await chromium.launch({
    executablePath:
      process.env.MARKWEAVE_E2E_CHROMIUM || "/usr/bin/google-chrome-stable",
    headless: true,
  });
  try {
    const context = await browser.newContext({
      baseURL,
      serviceWorkers: "block",
    });
    const page = await context.newPage();
    await page.goto(`${baseURL}/login`, { waitUntil: "networkidle" });
    await page.getByRole("textbox", { name: "Username" }).fill("e2e-admin");
    await page.getByLabel("Password").fill("e2e-admin-password");
    await Promise.all([
      page.waitForURL("**/convert"),
      page.getByRole("button", { name: "Sign in" }).click(),
    ]);
    const draftPath = `/api/v1/composer/drafts/${draftId}`;
    const draft = await request(page, "GET", draftPath);
    assert.equal(draft.status, 200);
    assert.deepEqual(
      generatedRevisions?.map((item) => item.format),
      ["docx", "pdf", "pptx"],
    );
    assert.equal(draft.json.current_revision_id, generatedRevisions.at(-1).id);
    for (const id of [revisionId, restoredId]) {
      const revision = await request(
        page,
        "GET",
        `${draftPath}/revisions/${id}`,
      );
      assert.equal(revision.status, 200);
      const download = await request(
        page,
        "GET",
        `${draftPath}/revisions/${id}/artifacts/download`,
      );
      assert.equal(download.status, 200);
      assert.equal(download.text, source);
    }
    for (const { id, format } of generatedRevisions) {
      const published = await request(
        page,
        "GET",
        `${draftPath}/revisions/${id}`,
      );
      assert.equal(published.status, 200);
      assert.equal(published.json.operation.startsWith("generate:"), true);
      assert.equal(
        published.json.artifacts.some(
          (artifact) =>
            artifact.kind === "download" &&
            artifact.media_type ===
              {
                docx: "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                pdf: "application/pdf",
                pptx: "application/vnd.openxmlformats-officedocument.presentationml.presentation",
              }[format],
        ),
        true,
      );
      assert.equal(
        (
          await request(
            page,
            "GET",
            `${draftPath}/revisions/${id}/artifacts/download`,
          )
        ).status,
        200,
      );
    }
    if (phase === "key-unavailable") {
      const policy = await request(
        page,
        "GET",
        "/api/v1/admin/composer-policy",
      );
      assert.equal(policy.status, 503);
      const connection = await request(
        page,
        "GET",
        `/api/v1/composer/connections/${backupConnectionId}`,
      );
      assert.equal(connection.status, 503);
      const modelStep = await request(
        page,
        "POST",
        `${draftPath}/model-steps`,
        undefined,
        {
          connection_id: backupConnectionId,
          approved_endpoint: "https://e2e-llm:8443/v1",
          approved_model: "composer-e2e-model",
          content: "Do not send this request.",
          max_output_tokens: 16,
        },
        {
          "If-Match": draft.json.etag,
          "Idempotency-Key": `key-unavailable-${profile}-${Date.now()}`,
        },
      );
      assert.equal(modelStep.status, 503);
      assert.equal((await request(page, "GET", draftPath)).status, 200);
    } else if (phase === "scanner-unavailable") {
      const rejected = await request(
        page,
        "POST",
        "/api/v1/composer/drafts",
        source,
      );
      assert.equal(rejected.status, 503);
      assert.equal(rejected.json.error.code, "UPLOAD_SCANNER_UNAVAILABLE");
      assert.equal((await request(page, "GET", draftPath)).status, 200);
      const library = await libraryUpload(page, source);
      assert.equal(library.status, 503);
      assert.equal(library.json.error.code, "UPLOAD_SCANNER_UNAVAILABLE");
      await assertLibraryIntact(page, profile);
    } else {
      const connection = await request(
        page,
        "GET",
        `/api/v1/composer/connections/${connectionId}`,
      );
      assert.equal(connection.status, 200);
      assert.equal(connection.json.credential_present, false);
      assert.equal(connection.json.selected_model, "composer-e2e-model");
      if (phase === "key-restored") {
        const recovered = await request(
          page,
          "POST",
          `/api/v1/composer/connections/${backupConnectionId}/test`,
          undefined,
          {},
        );
        assert.equal(recovered.status, 200);
        assert.equal(recovered.json.status, "ready");
      }
      if (phase === "restored-backup") {
        await assertLibraryIntact(page, profile);
        const backupPath = `/api/v1/composer/connections/${backupConnectionId}`;
        const backup = await request(page, "GET", backupPath);
        assert.equal(backup.status, 200);
        assert.equal(backup.json.credential_present, true);
        assert.equal(backup.json.internal_ca_present, true);
        assert.equal(backup.json.selected_model, "composer-e2e-model");
        const tested = await request(
          page,
          "POST",
          `${backupPath}/test`,
          undefined,
          {},
        );
        assert.equal(tested.status, 200);
        assert.equal(tested.json.status, "ready");
        const priorProposals = await request(
          page,
          "GET",
          `${draftPath}/proposals`,
        );
        const priorRevisions = await request(
          page,
          "GET",
          `${draftPath}/revisions`,
        );
        assert.equal(priorProposals.status, 200);
        assert.equal(priorRevisions.status, 200);
        const ca = await readFile("/run/composer-e2e-ca.crt", "utf8");
        const previousSlowCalls = await slowCalls(ca);
        const started = await request(
          page,
          "POST",
          `${draftPath}/model-steps`,
          undefined,
          {
            connection_id: backupConnectionId,
            approved_endpoint: backup.json.endpoint,
            approved_model: "composer-e2e-model",
            content: "E2E hold this model step until cancellation.",
            max_output_tokens: 16,
          },
          {
            "If-Match": draft.json.etag,
            "Idempotency-Key": `cancel-${profile}-${Date.now()}`,
          },
        );
        assert.equal(started.status, 202);
        assert.equal(started.json.status, "running");
        assert.equal(started.json.proposal_id, null);
        const stepPath = `${draftPath}/model-steps/${started.json.id}`;
        await waitForSlowCall(ca, previousSlowCalls);
        const saturated = await request(
          page,
          "POST",
          `${draftPath}/model-steps`,
          undefined,
          {
            connection_id: backupConnectionId,
            approved_endpoint: backup.json.endpoint,
            approved_model: "composer-e2e-model",
            content: "This request must wait for the occupied model slot.",
            max_output_tokens: 16,
          },
          {
            "If-Match": draft.json.etag,
            "Idempotency-Key": `saturated-${profile}-${Date.now()}`,
          },
        );
        assert.equal(saturated.status, 503);
        assert.equal(saturated.json.error.code, "COMPOSER_CAPACITY_EXHAUSTED");
        assert.equal(saturated.retryAfter, "2");
        const stillReady = await request(page, "GET", backupPath);
        assert.equal(stillReady.status, 200);
        assert.equal(stillReady.json.status, "ready");
        const cancelled = await request(page, "DELETE", stepPath);
        assert.equal(cancelled.status, 200);
        assert.equal(cancelled.json.status, "cancelled");
        assert.equal(cancelled.json.proposal_id, null);
        const replacement = await request(
          page,
          "POST",
          `${draftPath}/model-steps`,
          undefined,
          {
            connection_id: backupConnectionId,
            approved_endpoint: backup.json.endpoint,
            approved_model: "composer-e2e-model",
            content: "Propose one replacement change to this draft.",
            max_output_tokens: 16,
          },
          {
            "If-Match": draft.json.etag,
            "Idempotency-Key": `replacement-${profile}-${Date.now()}`,
          },
        );
        assert.equal(replacement.status, 202);
        assert.equal(replacement.json.status, "running");
        const replacementPath = `${draftPath}/model-steps/${replacement.json.id}`;
        let completed;
        const completionDeadline = Date.now() + 5_000;
        while (Date.now() < completionDeadline) {
          completed = await request(page, "GET", replacementPath);
          assert.equal(completed.status, 200);
          if (completed.json.status !== "running") break;
          await delay(50);
        }
        assert.equal(completed?.json.status, "completed");
        assert.ok(completed.json.proposal_id);
        const terminal = await request(page, "GET", stepPath);
        assert.equal(terminal.status, 200);
        assert.equal(terminal.json.status, "cancelled");
        assert.equal(terminal.json.proposal_id, null);
        const replacementProposal = await request(
          page,
          "GET",
          `${draftPath}/proposals/${completed.json.proposal_id}`,
        );
        assert.equal(replacementProposal.status, 200);
        assert.equal(replacementProposal.json.state, "pending");
        const revisionsWithProposal = await request(
          page,
          "GET",
          `${draftPath}/revisions`,
        );
        assert.equal(revisionsWithProposal.status, 200);
        assert.deepEqual(
          revisionsWithProposal.json.revisions,
          priorRevisions.json.revisions,
        );
        const proposalsWithReplacement = await request(
          page,
          "GET",
          `${draftPath}/proposals`,
        );
        const latestDraft = await request(page, "GET", draftPath);
        assert.equal(proposalsWithReplacement.status, 200);
        assert.equal(latestDraft.status, 200);
        assert.equal(
          proposalsWithReplacement.json.proposals.length,
          priorProposals.json.proposals.length + 1,
        );
        assert.deepEqual(
          proposalsWithReplacement.json.proposals.filter(
            (proposal) => proposal.id !== completed.json.proposal_id,
          ),
          priorProposals.json.proposals,
        );
        const beforeOccupiedCall = await slowCalls(ca);
        const occupyingTest = request(
          page,
          "POST",
          `${backupPath}/test`,
          undefined,
          { model: "composer-e2e-slow-model" },
        );
        await waitForSlowCall(ca, beforeOccupiedCall);
        const admittedWithoutEgress = await request(
          page,
          "POST",
          `${draftPath}/model-steps`,
          undefined,
          {
            connection_id: backupConnectionId,
            approved_endpoint: backup.json.endpoint,
            approved_model: "composer-e2e-model",
            content: "This admitted step must report transport capacity.",
            max_output_tokens: 16,
          },
          {
            "If-Match": latestDraft.json.etag,
            "Idempotency-Key": `egress-capacity-${profile}-${Date.now()}`,
          },
        );
        assert.equal(admittedWithoutEgress.status, 202);
        const failedPath = `${draftPath}/model-steps/${admittedWithoutEgress.json.id}`;
        let failed;
        const failureDeadline = Date.now() + 3_000;
        while (Date.now() < failureDeadline) {
          failed = await request(page, "GET", failedPath);
          assert.equal(failed.status, 200);
          if (failed.json.status !== "running") break;
          await delay(50);
        }
        assert.equal(failed?.json.status, "failed");
        assert.equal(failed.json.error_code, "capacity_exhausted");
        assert.equal(failed.json.proposal_id, null);
        const occupiedResult = await occupyingTest;
        assert.equal(occupiedResult.status, 200);
        assert.equal(occupiedResult.json.status, "ready");
        const afterEgressCapacity = await request(page, "GET", backupPath);
        assert.equal(afterEgressCapacity.status, 200);
        assert.equal(afterEgressCapacity.json.status, "ready");
        const afterFailedProposals = await request(
          page,
          "GET",
          `${draftPath}/proposals`,
        );
        const afterFailedRevisions = await request(
          page,
          "GET",
          `${draftPath}/revisions`,
        );
        assert.equal(afterFailedProposals.status, 200);
        assert.equal(afterFailedRevisions.status, 200);
        assert.deepEqual(
          afterFailedProposals.json.proposals,
          proposalsWithReplacement.json.proposals,
        );
        assert.deepEqual(
          afterFailedRevisions.json.revisions,
          revisionsWithProposal.json.revisions,
        );
      }
    }
    if (phase === "restart") {
      await verifyHeldGenerationCancellation(page, profile);
      await assertLibraryIntact(page, profile);
    }
    await context.close();
  } finally {
    await browser.close();
  }
});
