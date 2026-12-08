import type {
  ConversionOptionsResponse,
  ConversionResponse,
  JobOutput,
  TemplateResponse,
} from "../src/api/generated/types.gen";
import { ApiError, type ApiTransport } from "../src/api/transport";
import {
  ConversionController,
  nextPollDelay,
  outputLabels,
  statusPresentation,
  validateSource,
} from "../src/conversion/controller";

const template = (
  overrides: Partial<TemplateResponse> = {},
): TemplateResponse => ({
  current_version_id: "00000000-0000-4000-8000-000000000102",
  description: "Quarterly report styles",
  id: "00000000-0000-4000-8000-000000000101",
  name: "Report",
  owner_id: "00000000-0000-4000-8000-000000000001",
  owner_username: "Alice",
  revision: 1,
  status: "active",
  ...overrides,
});

const options = (
  overrides: Partial<ConversionOptionsResponse> = {},
): ConversionOptionsResponse => ({
  conversion_upload_max_bytes: 1_000_000,
  resolved_template: null,
  selection_source: "pandoc_default",
  template_version_id: null,
  ...overrides,
});

const job = (
  overrides: Partial<ConversionResponse> = {},
): ConversionResponse => ({
  attempt: 0,
  cancel_requested: false,
  component_versions: [],
  correlation_id: "correlation",
  created_at: "2026-09-02T08:00:00Z",
  error_code: null,
  error_message: null,
  expires_at: null,
  id: "00000000-0000-4000-8000-000000000201",
  output: "docx",
  owner_id: "00000000-0000-4000-8000-000000000001",
  progress: 0,
  state: "queued",
  step: "queued",
  template_id: null,
  template_mode: "pandoc-default",
  template_version_id: null,
  updated_at: "2026-09-02T08:00:00Z",
  ...overrides,
});

const accepted = (data: ConversionResponse = job()) => ({
  data,
  location: `/api/v1/conversions/${data.id}`,
  retryAfterSeconds: 1,
  status: 202,
});

function api(overrides: Partial<ApiTransport> = {}): ApiTransport {
  return {
    json: vi.fn(),
    multipart: vi.fn(),
    multipartWithMetadata: vi.fn(),
    cancel: vi.fn(),
    download: vi.fn(),
    ...overrides,
  } as unknown as ApiTransport;
}

async function loadedController(
  transport: ApiTransport,
  extra: ConstructorParameters<typeof ConversionController> = [transport],
) {
  const controller = new ConversionController(...extra);
  await controller.load();
  return controller;
}

test("source validation and status presentation preserve all user-visible states", () => {
  expect(validateSource(undefined, 10)).toBe(
    "Choose a Markdown file, ZIP, or folder.",
  );
  expect(validateSource(new File(["x"], "source.txt"), 10)).toBe(
    "Choose a .md, .markdown, .mkd, or .zip file.",
  );
  expect(validateSource(new File([], "source.md"), 10)).toMatch(/empty/);
  expect(validateSource(new File(["long"], "source.zip"), 2)).toMatch(
    /upload limit/,
  );
  expect(validateSource(new File(["ok"], "SOURCE.MD"), 10)).toBeUndefined();
  expect(nextPollDelay(1_000)).toBe(1_600);
  expect(nextPollDelay(9_000)).toBe(10_000);
  expect(statusPresentation(job())).toBe("Your conversion is queued.");
  expect(
    statusPresentation(job({ state: "running", step: "docx", progress: 40 })),
  ).toBe("Creating the DOCX file (40%).");
  expect(
    statusPresentation(job({ state: "running", cancel_requested: true })),
  ).toMatch(/Cancellation requested/);
  expect(
    statusPresentation(
      job({ state: "failed", error_message: "Safe failure." }),
    ),
  ).toBe("Safe failure.");
  expect(statusPresentation(job({ state: "failed" }))).toBe(
    "The conversion failed.",
  );
  expect(
    statusPresentation(job({ state: "running", step: "unknown", progress: 3 })),
  ).toBe("Processing (3%).");
  expect(statusPresentation(job({ state: "cancelled" }))).toMatch(/cancelled/);
  expect(statusPresentation(job({ state: "expired" }))).toMatch(/expired/);
  expect(statusPresentation(job({ state: "succeeded" }))).toMatch(
    /ready to download/,
  );
});

test.each<{
  output: JobOutput;
  label: string;
  progress: string;
  profile: boolean;
}>([
  { output: "docx", label: "DOCX", progress: "the DOCX file", profile: false },
  { output: "pdf", label: "PDF", progress: "the PDF file", profile: true },
  { output: "html", label: "HTML", progress: "the HTML file", profile: false },
  { output: "odt", label: "ODT", progress: "the ODT file", profile: false },
  {
    output: "both",
    label: "DOCX + PDF",
    progress: "the DOCX and PDF files",
    profile: true,
  },
])(
  "document progress, format label and submitted profile for $output",
  async ({ output, label, progress, profile }) => {
    expect(outputLabels[output]).toBe(label);
    expect(
      statusPresentation(
        job({ output, state: "running", step: "docx", progress: 70 }),
      ),
    ).toBe(`Creating ${progress} (70%).`);
    const multipartWithMetadata = vi
      .fn()
      .mockResolvedValue(
        accepted(
          job({ output, state: "succeeded", step: "complete", progress: 100 }),
        ),
      );
    const controller = await loadedController(
      api({
        json: vi
          .fn()
          .mockResolvedValueOnce(options())
          .mockResolvedValueOnce({ items: [] }),
        multipartWithMetadata,
      }),
    );
    controller.setSource([new File(["# Report"], "report.md")]);
    controller.chooseTemplate(template());
    controller.setDocumentOptions({ pdf_profile: "tagged", toc: true });
    controller.setOutput(output);
    await controller.submit();

    const [, form] = multipartWithMetadata.mock.calls[0]!;
    expect(form.get("output")).toBe(output);
    expect(form.get("pdf_profile")).toBe(profile ? "tagged" : null);
    expect(form.get("toc")).toBe("true");
    expect(form.get("template_version_id")).toBe(template().current_version_id);
    controller.dispose();
  },
);

test("presentation format labels distinguish portable source bundles", () => {
  expect(outputLabels.pptx).toBe("PPTX");
  expect(outputLabels["pptx-bundle"]).toBe("PPTX + source ZIP");
});

test("a submitted conversion evicts the ninth Recent item", async () => {
  const previous = Array.from({ length: 8 }, (_, index) =>
    job({ id: `previous-${index}`, state: "succeeded" }),
  );
  const fresh = job({ state: "succeeded" });
  const controller = await loadedController(
    api({
      json: vi
        .fn()
        .mockResolvedValueOnce(options())
        .mockResolvedValueOnce({ items: previous }),
      multipartWithMetadata: vi.fn().mockResolvedValue(accepted(fresh)),
    }),
  );
  controller.setSource([new File(["# Report"], "report.md")]);
  await controller.submit();
  expect(controller.snapshot().recent).toEqual([
    fresh,
    ...previous.slice(0, 7),
  ]);
  controller.dispose();
});

test("request-defining input edge cases are explicit and subscribers can detach", async () => {
  const transport = api({
    json: vi
      .fn()
      .mockResolvedValueOnce(options())
      .mockResolvedValueOnce({ items: [], limit: 10, offset: 0, total: 0 }),
  });
  const controller = await loadedController(transport);
  const listener = vi.fn();
  const unsubscribe = controller.subscribe(listener);
  controller.setSource([
    new File(["one"], "one.md"),
    new File(["two"], "two.md"),
  ]);
  expect(controller.snapshot().error).toMatch(/exactly one/);
  controller.setSource(null);
  expect(controller.snapshot().source).toBeUndefined();
  controller.setOutput("docx");
  controller.chooseTemplate(template({ current_version_id: null }));
  expect(controller.snapshot().error).toMatch(/no active version/);
  unsubscribe();
  controller.choosePandocDefault();
  expect(listener).toHaveBeenCalledTimes(3);
  controller.dispose();
});

test("load applies authoritative Pandoc, preferred, and fallback snapshots with recent jobs", async () => {
  const json = vi
    .fn()
    .mockResolvedValueOnce(options())
    .mockResolvedValueOnce({ items: [job()], limit: 10, offset: 0, total: 1 })
    .mockResolvedValueOnce(
      options({
        resolved_template: template(),
        selection_source: "preferred",
        template_version_id: template().current_version_id,
      }),
    )
    .mockResolvedValueOnce({ items: [], limit: 10, offset: 0, total: 0 })
    .mockResolvedValueOnce(
      options({
        resolved_template: template({ name: "Fallback" }),
        selection_source: "system_fallback",
        template_version_id: template().current_version_id,
      }),
    )
    .mockResolvedValueOnce({ items: [], limit: 10, offset: 0, total: 0 });
  const controller = new ConversionController(api({ json }));
  await controller.load();
  expect(controller.snapshot()).toMatchObject({
    phase: "ready",
    maximumBytes: 1_000_000,
    selection: undefined,
    recent: [{ state: "queued" }],
  });
  expect(json).toHaveBeenCalledWith(
    "/api/v1/conversions?offset=0&limit=8&output_family=document&expired=false",
    expect.anything(),
    expect.objectContaining({ signal: expect.any(AbortSignal) }),
  );
  await controller.load();
  expect(controller.snapshot().selection).toMatchObject({
    name: "Report",
    source: "preferred",
  });
  await controller.load();
  expect(controller.snapshot().selection).toMatchObject({
    name: "Fallback",
    source: "system_fallback",
  });
});

test("load fails closed for inconsistent template snapshots, backend loss, and session expiry", async () => {
  const expire = vi.fn();
  const json = vi
    .fn()
    .mockResolvedValueOnce(options({ selection_source: "preferred" }))
    .mockResolvedValueOnce({ items: [], limit: 10, offset: 0, total: 0 })
    .mockRejectedValueOnce(new TypeError("private network detail"))
    .mockResolvedValueOnce({ items: [], limit: 10, offset: 0, total: 0 })
    .mockRejectedValueOnce(
      new ApiError(401, "AUTHENTICATION_REQUIRED", "ignored"),
    )
    .mockResolvedValueOnce({ items: [], limit: 10, offset: 0, total: 0 });
  const controller = new ConversionController(api({ json }), expire);
  await controller.load();
  expect(controller.snapshot().phase).toBe("unavailable");
  await controller.load();
  expect(controller.snapshot().phase).toBe("unavailable");
  await controller.load();
  expect(expire).toHaveBeenCalledOnce();
});

test("template search fences late requests and selection changes invalidate request identity", async () => {
  let resolveFirst!: (value: unknown) => void;
  const json = vi
    .fn()
    .mockResolvedValueOnce(options())
    .mockResolvedValueOnce({ items: [], limit: 10, offset: 0, total: 0 })
    .mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          resolveFirst = resolve;
        }),
    )
    .mockResolvedValueOnce({
      items: [template({ name: "Newest" })],
      limit: 20,
      offset: 0,
      total: 1,
    });
  const controller = await loadedController(api({ json }));
  const first = controller.searchTemplates("Old");
  await controller.searchTemplates("Newest");
  resolveFirst({
    items: [template({ name: "Stale" })],
    limit: 20,
    offset: 0,
    total: 1,
  });
  await first;
  expect(controller.snapshot().templates.map((item) => item.name)).toEqual([
    "Newest",
  ]);
  controller.chooseTemplate(template({ name: "Chosen" }));
  expect(controller.snapshot().selection).toMatchObject({
    name: "Chosen",
    source: "selected",
  });
  controller.choosePandocDefault();
  expect(controller.snapshot().selection).toBeUndefined();
});

test("template search maps backend loss safely and delegates authoritative expiry", async () => {
  const expire = vi.fn();
  const json = vi
    .fn()
    .mockResolvedValueOnce(options())
    .mockResolvedValueOnce({ items: [], limit: 10, offset: 0, total: 0 })
    .mockRejectedValueOnce(new TypeError("private endpoint"))
    .mockRejectedValueOnce(
      new ApiError(401, "AUTHENTICATION_REQUIRED", "ignored"),
    );
  const transport = api({ json });
  const controller = await loadedController(transport, [transport, expire]);
  await controller.searchTemplates("");
  expect(controller.snapshot().templateSearchError).toBe(
    "Templates could not be loaded. Try the search again.",
  );
  await controller.searchTemplates("again");
  expect(expire).toHaveBeenCalledOnce();
});

test("ambiguous and server-failed submissions reuse one key while client rejection resets it", async () => {
  const multipart = vi
    .fn()
    .mockRejectedValueOnce(new TypeError("offline"))
    .mockRejectedValueOnce(
      new ApiError(503, "CONVERSION_STORAGE_UNAVAILABLE", "Try later."),
    )
    .mockResolvedValueOnce({ data: job(), status: 200 })
    .mockResolvedValueOnce(
      accepted(job({ state: "succeeded", progress: 100, step: "complete" })),
    )
    .mockRejectedValueOnce(
      new ApiError(422, "JOB_REQUEST_INVALID", "Choose another file."),
    )
    .mockResolvedValueOnce(
      accepted(
        job({
          id: "00000000-0000-4000-8000-000000000202",
          state: "succeeded",
        }),
      ),
    );
  const transport = api({
    json: vi
      .fn()
      .mockResolvedValueOnce(options())
      .mockResolvedValueOnce({ items: [], limit: 10, offset: 0, total: 0 })
      .mockResolvedValueOnce({ items: [], limit: 20, offset: 0, total: 0 })
      .mockRejectedValueOnce(new TypeError("template search offline")),
    multipartWithMetadata:
      multipart as unknown as ApiTransport["multipartWithMetadata"],
  });
  let key = 0;
  const controller = await loadedController(transport, [
    transport,
    vi.fn(),
    () => `key-${++key}`,
  ]);
  controller.setSource([new File(["# source"], "source.md")]);
  await controller.submit();
  expect(controller.snapshot().error).toMatch(/same request key/);
  const search = controller.searchTemplates("");
  expect(controller.snapshot().error).toMatch(/same request key/);
  await search;
  expect(controller.snapshot().error).toMatch(/same request key/);
  await controller.searchTemplates("unavailable");
  expect(controller.snapshot().error).toMatch(/same request key/);
  expect(controller.snapshot().templateSearchError).toBe(
    "Templates could not be loaded. Try the search again.",
  );
  await controller.submit();
  expect(controller.snapshot().error).toBe(
    "Try later. Retrying will reuse the same request key.",
  );
  await controller.submit();
  await controller.submit();
  controller.setOutput("pdf");
  await controller.submit();
  await controller.submit();
  expect(multipart.mock.calls.map((call) => call[3].idempotencyKey)).toEqual([
    "key-1",
    "key-1",
    "key-1",
    "key-1",
    "key-2",
    "key-3",
  ]);
  expect(multipart.mock.calls[5]![1].get("output")).toBe("pdf");
});

test.each([
  [
    "owner quota 429",
    new ApiError(
      429,
      "CONVERSION_USER_QUOTA_EXCEEDED",
      "Too many active conversions.",
    ),
    false,
  ],
  [
    "global capacity 503",
    new ApiError(
      503,
      "CONVERSION_QUEUE_CAPACITY_EXCEEDED",
      "The conversion queue is at capacity.",
    ),
    false,
  ],
  [
    "source storage 503",
    new ApiError(
      503,
      "CONVERSION_STORAGE_UNAVAILABLE",
      "Source storage is unavailable.",
    ),
    true,
  ],
  [
    "unexpected server 500",
    new ApiError(500, "INTERNAL_SERVER_ERROR", "The service failed."),
    true,
  ],
] as const)(
  "%s uses the correct submission request identity",
  async (_label, rejection, reusesKey) => {
    const multipart = vi
      .fn()
      .mockRejectedValueOnce(rejection)
      .mockResolvedValueOnce(accepted(job({ state: "succeeded" })));
    const transport = api({
      json: vi
        .fn()
        .mockResolvedValueOnce(options())
        .mockResolvedValueOnce({ items: [], limit: 10, offset: 0, total: 0 }),
      multipartWithMetadata: multipart,
    });
    let key = 0;
    const controller = await loadedController(transport, [
      transport,
      vi.fn(),
      () => `key-${++key}`,
    ]);
    controller.setSource([new File(["# source"], "source.md")]);

    await controller.submit();
    expect(controller.snapshot().error).toContain(rejection.message);
    expect(controller.snapshot().error?.includes("same request key")).toBe(
      reusesKey,
    );
    await controller.submit();

    expect(multipart.mock.calls.map((call) => call[3].idempotencyKey)).toEqual(
      reusesKey ? ["key-1", "key-1"] : ["key-1", "key-2"],
    );
  },
);

test("accepted Retry-After schedules the initial status poll", async () => {
  const scheduled: Array<number> = [];
  const transport = api({
    json: vi
      .fn()
      .mockResolvedValueOnce(options())
      .mockResolvedValueOnce({ items: [], limit: 10, offset: 0, total: 0 })
      .mockResolvedValueOnce(job({ state: "running", step: "validating" })),
    multipartWithMetadata: vi.fn().mockResolvedValue({
      data: job({ state: "queued" }),
      location: `/api/v1/conversions/${job().id}`,
      retryAfterSeconds: 5,
      status: 202,
    }),
  });
  const controller = await loadedController(transport, [
    transport,
    vi.fn(),
    () => "key",
    (_callback, delay) => {
      scheduled.push(delay);
      return 1 as unknown as ReturnType<typeof setTimeout>;
    },
  ]);
  controller.setSource([new File(["# source"], "source.md")]);
  await controller.submit();
  expect(scheduled).toEqual([5_000]);
  expect(transport.json).toHaveBeenCalledTimes(2);
});

test("the scheduled initial poll publishes a terminal conversion failure", async () => {
  vi.useFakeTimers();
  try {
    const failed = job({
      error_code: "PDF_LIMIT_EXCEEDED",
      error_message: "The PDF exceeds configured limits.",
      state: "failed",
      step: "validating",
    });
    const json = vi
      .fn()
      .mockResolvedValueOnce(options())
      .mockResolvedValueOnce({ items: [], limit: 10, offset: 0, total: 0 })
      .mockResolvedValueOnce(failed);
    const transport = api({
      json,
      multipartWithMetadata: vi
        .fn()
        .mockResolvedValue(accepted(job({ state: "queued" }))),
    });
    const controller = await loadedController(transport);
    controller.setSource([new File(["# source"], "source.md")]);
    await controller.submit();

    expect(controller.snapshot().active?.state).toBe("queued");
    await vi.advanceTimersByTimeAsync(1_000);

    expect(json).toHaveBeenLastCalledWith(
      `/api/v1/conversions/${job().id}`,
      expect.anything(),
      expect.objectContaining({ signal: expect.any(AbortSignal) }),
    );
    expect(controller.snapshot().active).toEqual(failed);
  } finally {
    vi.useRealTimers();
  }
});

test("a new submission schedules polling after reopening an earlier success", async () => {
  const earlier = job({ state: "succeeded", progress: 100, step: "complete" });
  const next = job({
    id: "00000000-0000-4000-8000-000000000302",
    state: "queued",
  });
  const scheduled: Array<{ callback: () => void; delay: number }> = [];
  const json = vi
    .fn()
    .mockResolvedValueOnce(options())
    .mockResolvedValueOnce({ items: [earlier], limit: 10, offset: 0, total: 1 })
    .mockResolvedValueOnce(earlier)
    .mockResolvedValueOnce(
      job({
        error_code: "PDF_LIMIT_EXCEEDED",
        error_message: "The PDF exceeds configured limits.",
        id: next.id,
        state: "failed",
        step: "validating",
      }),
    );
  const transport = api({
    json,
    multipartWithMetadata: vi.fn().mockResolvedValue(accepted(next)),
  });
  const controller = await loadedController(transport, [
    transport,
    vi.fn(),
    () => "next-key",
    (callback, delay) => {
      scheduled.push({ callback, delay });
      return scheduled.length as unknown as ReturnType<typeof setTimeout>;
    },
    vi.fn(),
  ]);
  await controller.openJob(earlier.id);
  controller.setSource([new File(["# next"], "next.md")]);
  controller.setOutput("pdf");
  await controller.submit();

  expect(controller.snapshot().active?.id).toBe(next.id);
  expect(scheduled.at(-1)?.delay).toBe(1_000);
  scheduled.at(-1)!.callback();
  await vi.waitFor(() =>
    expect(controller.snapshot().active).toMatchObject({
      error_code: "PDF_LIMIT_EXCEEDED",
      id: next.id,
      state: "failed",
    }),
  );
});

test("polling calls a browser-like timer cancellation without a receiver", async () => {
  let scheduled!: () => void;
  const timer = 17 as unknown as ReturnType<typeof setTimeout>;
  const cancelSchedule = vi.fn(function browserCancel(
    this: unknown,
    received: ReturnType<typeof setTimeout>,
  ) {
    expect(this).toBeUndefined();
    expect(received).toBe(timer);
  });
  const transport = api({
    json: vi
      .fn()
      .mockResolvedValueOnce(options())
      .mockResolvedValueOnce({ items: [], limit: 10, offset: 0, total: 0 })
      .mockResolvedValueOnce(job({ state: "succeeded" })),
    multipartWithMetadata: vi
      .fn()
      .mockResolvedValue(accepted(job({ state: "queued" }))),
  });
  const controller = await loadedController(transport, [
    transport,
    vi.fn(),
    () => "key",
    (callback) => {
      scheduled = callback;
      return timer;
    },
    cancelSchedule,
  ]);
  controller.setSource([new File(["# source"], "source.md")]);
  await controller.submit();

  scheduled();
  await vi.waitFor(() =>
    expect(controller.snapshot().active?.state).toBe("succeeded"),
  );
  expect(cancelSchedule).toHaveBeenCalledOnce();
});

test.each([
  ["non-202 status", { status: 200 }],
  ["missing Location", { location: undefined }],
  ["empty Location", { location: " " }],
  ["foreign job Location", { location: "/api/v1/conversions/other" }],
  ["missing Retry-After", { retryAfterSeconds: undefined }],
] as const)(
  "accepted responses reject %s without activating a job",
  async (_label, override) => {
    const multipart = vi.fn().mockResolvedValue({ ...accepted(), ...override });
    const transport = api({
      json: vi
        .fn()
        .mockResolvedValueOnce(options())
        .mockResolvedValueOnce({ items: [], limit: 10, offset: 0, total: 0 }),
      multipartWithMetadata: multipart,
    });
    const controller = await loadedController(transport, [
      transport,
      vi.fn(),
      () => "stable-key",
    ]);
    controller.setSource([new File(["# source"], "source.md")]);
    await controller.submit();
    await controller.submit();
    expect(controller.snapshot().active).toBeUndefined();
    expect(controller.snapshot().error).toMatch(/same request key/);
    expect(multipart.mock.calls.map((call) => call[3].idempotencyKey)).toEqual([
      "stable-key",
      "stable-key",
    ]);
  },
);

test("changing request input aborts and clears a pending submission", async () => {
  let aborted = false;
  const multipart = vi.fn(
    (_path, _form, _schema, request: { signal: AbortSignal }) =>
      new Promise((_resolve, reject) => {
        request.signal.addEventListener("abort", () => {
          aborted = true;
          reject(new DOMException("aborted", "AbortError"));
        });
      }),
  );
  const transport = api({
    json: vi
      .fn()
      .mockResolvedValueOnce(options())
      .mockResolvedValueOnce({ items: [], limit: 10, offset: 0, total: 0 }),
    multipartWithMetadata:
      multipart as unknown as ApiTransport["multipartWithMetadata"],
  });
  const controller = await loadedController(transport);
  controller.setSource([new File(["# source"], "source.md")]);
  const pending = controller.submit();
  expect(controller.snapshot().submitting).toBe(true);
  controller.setOutput("pdf");
  await pending;
  expect(aborted).toBe(true);
  expect(controller.snapshot().submitting).toBe(false);
});

test("selected submissions poll after acceptance, suppress duplicates, and ignore superseded responses", async () => {
  let resolveSubmission!: (value: {
    data: ConversionResponse;
    location: string;
    retryAfterSeconds: number;
    status: number;
  }) => void;
  const multipart = vi.fn(
    () =>
      new Promise<ReturnType<typeof accepted>>((resolve) => {
        resolveSubmission = resolve;
      }),
  );
  const json = vi
    .fn()
    .mockResolvedValueOnce(options())
    .mockResolvedValueOnce({ items: [], limit: 10, offset: 0, total: 0 })
    .mockResolvedValueOnce(job({ state: "succeeded", progress: 100 }));
  const transport = api({ json, multipartWithMetadata: multipart });
  const controller = await loadedController(transport, [
    transport,
    vi.fn(),
    () => "key",
    (callback) => {
      queueMicrotask(callback);
      return 1 as unknown as ReturnType<typeof setTimeout>;
    },
  ]);
  controller.setSource([new File(["# source"], "source.md")]);
  controller.chooseTemplate(template());
  const first = controller.submit();
  await controller.submit();
  expect(multipart).toHaveBeenCalledOnce();
  const form = (
    multipart.mock.calls as unknown as Array<[string, FormData]>
  )[0]![1];
  expect(form.get("template_id")).toBe(template().id);
  expect(form.get("template_version_id")).toBe(template().current_version_id);
  resolveSubmission(accepted(job({ state: "running", step: "validating" })));
  await first;
  await vi.waitFor(() =>
    expect(controller.snapshot().active?.state).toBe("succeeded"),
  );
  expect(json).toHaveBeenCalledWith(
    `/api/v1/conversions/${job().id}`,
    expect.anything(),
    expect.anything(),
  );

  let resolveStale!: (value: ConversionResponse) => void;
  json.mockImplementationOnce(
    () =>
      new Promise<ConversionResponse>((resolve) => {
        resolveStale = resolve;
      }),
  );
  const stale = controller.openJob("00000000-0000-4000-8000-000000000301");
  controller.dispose();
  resolveStale(job({ id: "00000000-0000-4000-8000-000000000301" }));
  await stale;
  expect(controller.snapshot().active?.id).toBe(job().id);
});

test("polling backs off, recovers transient failures, cancels through terminal state, and fences jobs", async () => {
  const scheduled: Array<{ callback: () => void; delay: number }> = [];
  const json = vi
    .fn()
    .mockResolvedValueOnce(options())
    .mockResolvedValueOnce({ items: [job()], limit: 10, offset: 0, total: 1 })
    .mockResolvedValueOnce(
      job({ state: "running", step: "validating", progress: 20 }),
    )
    .mockRejectedValueOnce(new ApiError(503, "STORAGE", "Storage unavailable."))
    .mockResolvedValueOnce(
      job({ state: "running", cancel_requested: true, progress: 40 }),
    )
    .mockResolvedValueOnce(job({ state: "cancelled", progress: 40 }));
  const cancel = vi
    .fn()
    .mockResolvedValue(
      job({ state: "running", cancel_requested: true, progress: 40 }),
    );
  const transport = api({ json, cancel });
  const controller = await loadedController(transport, [
    transport,
    vi.fn(),
    () => "key",
    (callback, delay) => {
      scheduled.push({ callback, delay });
      return scheduled.length as unknown as ReturnType<typeof setTimeout>;
    },
    vi.fn(),
  ]);
  await controller.openJob(job().id);
  expect(scheduled.at(-1)?.delay).toBe(1_600);
  scheduled.pop()!.callback();
  await vi.waitFor(() =>
    expect(controller.snapshot().error).toBe(
      "Storage unavailable. Polling will continue.",
    ),
  );
  expect(scheduled.at(-1)?.delay).toBe(2_560);
  scheduled.pop()!.callback();
  await vi.waitFor(() =>
    expect(controller.snapshot().active?.cancel_requested).toBe(true),
  );
  await controller.openJob(job().id);
  await controller.cancel();
  expect(cancel).not.toHaveBeenCalled();
  expect(controller.snapshot().active?.state).toBe("cancelled");
});

test("cancellation failures resume polling and successful downloads require safe server filenames", async () => {
  const schedule = vi.fn(() => 1 as unknown as ReturnType<typeof setTimeout>);
  const cancellation = vi.fn().mockRejectedValue(new TypeError("offline"));
  const response = new Response("bytes", {
    headers: {
      "Cache-Control": "private, no-store",
      "Content-Disposition": 'attachment; filename="source.docx"',
      "Content-Type": "application/octet-stream",
      "X-Content-Type-Options": "nosniff",
    },
  });
  const transport = api({
    json: vi
      .fn()
      .mockResolvedValueOnce(options())
      .mockResolvedValueOnce({
        items: [job({ state: "running" })],
        limit: 10,
        offset: 0,
        total: 1,
      })
      .mockResolvedValueOnce(job({ state: "running" })),
    cancel: cancellation,
    download: vi.fn().mockResolvedValue(response),
  });
  const controller = await loadedController(transport, [
    transport,
    vi.fn(),
    () => "key",
    schedule,
  ]);
  await controller.openJob(job().id);
  await controller.cancel();
  expect(controller.snapshot().actionError?.message).toMatch(/Cancellation/);
  expect(schedule).toHaveBeenCalled();

  const succeededTransport = api({
    json: vi
      .fn()
      .mockResolvedValueOnce(options())
      .mockResolvedValueOnce({
        items: [job({ state: "succeeded" })],
        limit: 10,
        offset: 0,
        total: 1,
      })
      .mockResolvedValueOnce(job({ state: "succeeded" })),
    download: vi.fn().mockResolvedValue(response),
  });
  const succeeded = await loadedController(succeededTransport);
  await succeeded.openJob(job().id);
  const result = await succeeded.download();
  expect(result?.filename).toBe("source.docx");
  expect(await result?.blob.text()).toBe("bytes");

  (
    succeededTransport.download as ReturnType<typeof vi.fn>
  ).mockResolvedValueOnce(
    new Response("private", { headers: { "Content-Type": "text/plain" } }),
  );
  expect(await succeeded.download()).toBeUndefined();
  expect(succeeded.snapshot().actionError?.message).toBe(
    "The service returned an unexpected response.",
  );
});

test("download honors encoded filenames, rejects unsafe names, and expires on 401", async () => {
  const expire = vi.fn();
  const download = vi
    .fn()
    .mockResolvedValueOnce(
      new Response("bytes", {
        headers: {
          "Cache-Control": "private, no-store",
          "Content-Disposition":
            "attachment; filename*=UTF-8''report%20one.pdf",
          "Content-Type": "application/octet-stream",
          "X-Content-Type-Options": "nosniff",
        },
      }),
    )
    .mockResolvedValueOnce(
      new Response("bytes", {
        headers: {
          "Cache-Control": "private, no-store",
          "Content-Disposition": 'attachment; filename="../private.pdf"',
          "Content-Type": "application/octet-stream",
          "X-Content-Type-Options": "nosniff",
        },
      }),
    )
    .mockRejectedValueOnce(
      new ApiError(401, "AUTHENTICATION_REQUIRED", "ignored"),
    );
  const json = vi
    .fn()
    .mockResolvedValueOnce(options())
    .mockResolvedValueOnce({
      items: [job({ state: "succeeded" })],
      limit: 10,
      offset: 0,
      total: 1,
    })
    .mockResolvedValue(job({ state: "succeeded" }));
  const transport = api({ json, download });
  const controller = await loadedController(transport, [transport, expire]);
  expect(await controller.download()).toBeUndefined();
  await controller.openJob(job().id);
  expect((await controller.download())?.filename).toBe("report one.pdf");
  expect(await controller.download()).toBeUndefined();
  expect(controller.snapshot().actionError?.message).toMatch(
    /unexpected response/,
  );
  expect(await controller.download()).toBeUndefined();
  expect(expire).toHaveBeenCalledOnce();
});

test("polling stops on missing jobs and delegates cancellation expiry", async () => {
  const expire = vi.fn();
  const schedule = vi.fn(() => 1 as unknown as ReturnType<typeof setTimeout>);
  const json = vi
    .fn()
    .mockResolvedValueOnce(options())
    .mockResolvedValueOnce({
      items: [job({ state: "running" })],
      limit: 10,
      offset: 0,
      total: 1,
    })
    .mockRejectedValueOnce(new ApiError(404, "JOB_NOT_FOUND", "Not found."));
  const cancel = vi
    .fn()
    .mockRejectedValue(new ApiError(401, "AUTHENTICATION_REQUIRED", "ignored"));
  const transport = api({ json, cancel });
  const controller = await loadedController(transport, [
    transport,
    expire,
    () => "key",
    schedule,
  ]);
  await controller.openJob(job().id);
  expect(controller.snapshot().error).toBe(
    "Not found. Polling has stopped. Reopen the conversion to try again.",
  );
  expect(schedule).not.toHaveBeenCalled();
  await controller.cancel();
  expect(expire).toHaveBeenCalledOnce();
});

test("refreshing an active job preserves a failed download from Recent", async () => {
  const active = job({ state: "running" });
  const completed = job({
    id: "00000000-0000-4000-8000-000000000209",
    state: "succeeded",
  });
  const download = vi.fn().mockRejectedValue(new TypeError("offline"));
  const json = vi
    .fn()
    .mockResolvedValueOnce(options())
    .mockResolvedValueOnce({
      items: [active, completed],
      limit: 10,
      offset: 0,
      total: 2,
    })
    .mockResolvedValue(active);
  const transport = api({ json, download });
  const controller = await loadedController(transport, [
    transport,
    vi.fn(),
    () => "key",
    vi.fn(),
  ]);
  await controller.openJob(active.id);
  await controller.download(completed.id);
  await controller.openJob(active.id);
  expect(controller.snapshot().actionError).toEqual({
    action: "recent-download",
    jobId: completed.id,
    message: "The result could not be downloaded.",
  });
});

test("activating another job clears cancellation while fencing the stale result", async () => {
  const first = job({ state: "running" });
  const second = job({
    id: "00000000-0000-4000-8000-000000000302",
    state: "running",
  });
  let resolveCancellation!: (value: ConversionResponse) => void;
  const cancellation = vi.fn(
    () =>
      new Promise<ConversionResponse>((resolve) => {
        resolveCancellation = resolve;
      }),
  );
  const transport = api({
    cancel: cancellation,
    json: vi
      .fn()
      .mockResolvedValueOnce(options())
      .mockResolvedValueOnce({
        items: [first, second],
        limit: 10,
        offset: 0,
        total: 2,
      })
      .mockResolvedValueOnce(first)
      .mockResolvedValueOnce(second),
  });
  const controller = await loadedController(transport, [
    transport,
    vi.fn(),
    () => "key",
    vi.fn(() => 1 as unknown as ReturnType<typeof setTimeout>),
  ]);
  await controller.openJob(first.id);
  const staleCancellation = controller.cancel();
  expect(controller.snapshot().cancelling).toBe(true);

  await controller.openJob(second.id);
  expect(controller.snapshot().active?.id).toBe(second.id);
  expect(controller.snapshot().cancelling).toBe(false);
  resolveCancellation(job({ state: "cancelled" }));
  await staleCancellation;
  expect(controller.snapshot().active?.id).toBe(second.id);
  expect(controller.snapshot().cancelling).toBe(false);
});

test("authoritative 401 during an authenticated operation expires once without replay", async () => {
  const expire = vi.fn();
  const multipart = vi
    .fn()
    .mockRejectedValue(new ApiError(401, "AUTHENTICATION_REQUIRED", "ignored"));
  const transport = api({
    json: vi
      .fn()
      .mockResolvedValueOnce(options())
      .mockResolvedValueOnce({ items: [], limit: 10, offset: 0, total: 0 }),
    multipartWithMetadata: multipart,
  });
  const controller = await loadedController(transport, [transport, expire]);
  controller.setSource([new File(["# source"], "source.md")]);
  await controller.submit();
  await controller.submit();
  expect(expire).toHaveBeenCalledOnce();
  expect(multipart).toHaveBeenCalledOnce();
});

test("recent conversions omit expired entries on load and after a job update", async () => {
  const current = job();
  const expired = job({
    id: "00000000-0000-4000-8000-000000000202",
    state: "expired",
  });
  const failed = job({
    id: "00000000-0000-4000-8000-000000000203",
    state: "failed",
  });
  const json = vi
    .fn()
    .mockResolvedValueOnce(options())
    .mockResolvedValueOnce({
      items: [current, failed],
      limit: 10,
      offset: 0,
      total: 2,
    })
    .mockResolvedValueOnce(job({ state: "expired" }))
    .mockResolvedValueOnce(expired);
  const controller = new ConversionController(api({ json }));
  await controller.load();
  expect(controller.snapshot().recent).toEqual([current, failed]);
  await controller.openJob(current.id);
  expect(controller.snapshot().recent).toEqual([failed]);
  expect(controller.snapshot().active?.state).toBe("expired");
  await controller.openJob(expired.id);
  expect(controller.snapshot().recent).toEqual([failed]);
  controller.dispose();
});

test("an all-expired history produces an empty recent list", async () => {
  const json = vi.fn().mockResolvedValueOnce(options()).mockResolvedValueOnce({
    items: [],
    limit: 10,
    offset: 0,
    total: 0,
  });
  const controller = new ConversionController(api({ json }));
  await controller.load();
  expect(controller.snapshot().recent).toEqual([]);
  controller.dispose();
});

test("PowerPoint workspace uses native defaults, typed templates and its own history", async () => {
  const pptx = job({ output: "pptx" });
  const json = vi
    .fn()
    .mockResolvedValueOnce(options())
    .mockResolvedValueOnce({
      items: [pptx],
      total: 1,
    })
    .mockResolvedValueOnce({ items: [] });
  const multipartWithMetadata = vi
    .fn()
    .mockResolvedValue(accepted(job({ output: "pptx", state: "succeeded" })));
  const controller = new ConversionController(
    api({ json, multipartWithMetadata }),
    undefined,
    undefined,
    undefined,
    undefined,
    true,
  );
  await controller.load();
  expect(controller.snapshot().output).toBe("pptx");
  expect(controller.snapshot().selection).toBeUndefined();
  expect(controller.snapshot().recent).toEqual([pptx]);
  expect(json.mock.calls[0]![0]).toBe(
    "/api/v1/conversion-options?template_kind=pptx",
  );
  await controller.searchTemplates("");
  expect(json.mock.calls[2]![0]).toContain("kind=pptx");
  controller.setSource([new File(["## Slide"], "slides.md")]);
  controller.setPresentationOptions("marp", 3);
  controller.setOutput("pptx-bundle");
  controller.setStrict(true);
  await controller.submit();
  const form = multipartWithMetadata.mock.calls[0]![1] as FormData;
  expect(form.get("template_id")).toBeNull();
  expect(form.get("presentation_dialect")).toBe("marp");
  expect(form.get("slide_level")).toBe("3");
  expect(form.get("output")).toBe("pptx-bundle");
  expect(form.get("strict")).toBe("true");
  controller.dispose();
});

test("presentation outline is invalidated by source changes and ignores stale responses", async () => {
  let finish!: (value: unknown) => void;
  const plan = {
    dialect: "marp",
    slide_level: 2,
    titles: ["First"],
    warnings: ["Review layout"],
    explicit_breaks: true,
  };
  const multipart = vi
    .fn()
    .mockResolvedValueOnce(plan)
    .mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          finish = resolve;
        }),
    );
  const controller = await loadedController(
    api({
      multipart,
      json: vi
        .fn()
        .mockResolvedValueOnce(options())
        .mockResolvedValueOnce({ items: [] }),
    }),
  );
  await controller.preview();
  expect(controller.snapshot().error).toMatch(/Choose/);
  controller.setSource([new File(["## First"], "slides.md")]);
  await controller.preview();
  expect(controller.snapshot().plan).toEqual(plan);
  const pending = controller.preview();
  controller.setSource([new File(["## Second"], "other.md")]);
  finish(plan);
  await pending;
  expect(controller.snapshot().plan).toBeUndefined();
  expect(controller.snapshot().planning).toBe(false);
  controller.dispose();
});

test("presentation outline failures are safe and session expiry remains authoritative", async () => {
  const expire = vi.fn();
  const multipart = vi
    .fn()
    .mockRejectedValueOnce(new TypeError("private detail"))
    .mockRejectedValueOnce(new DOMException("Aborted", "AbortError"))
    .mockRejectedValueOnce(
      new ApiError(401, "AUTHENTICATION_REQUIRED", "expired"),
    );
  const controller = new ConversionController(
    api({
      multipart,
      json: vi
        .fn()
        .mockResolvedValueOnce(options())
        .mockResolvedValueOnce({ items: [] }),
    }),
    expire,
  );
  await controller.load();
  controller.setSource([new File(["## Slide"], "slides.md")]);
  await controller.preview();
  expect(controller.snapshot().error).toBe(
    "The presentation outline could not be prepared.",
  );
  await controller.preview();
  await controller.preview();
  expect(expire).toHaveBeenCalledOnce();
  controller.dispose();
});

const previewLimit = (retryAfterSeconds?: number) =>
  new ApiError(
    429,
    "PRESENTATION_PREVIEW_USER_LIMIT_EXCEEDED",
    "Your previous presentation preview is still running.",
    retryAfterSeconds,
  );

async function previewController(
  multipart: ReturnType<typeof vi.fn>,
  random: () => number = () => 0,
) {
  const scheduled: { callback: () => void; delay: number }[] = [];
  const cancelSchedule = vi.fn();
  const transport = api({
    multipart: multipart as unknown as ApiTransport["multipart"],
    json: vi
      .fn()
      .mockResolvedValueOnce(options())
      .mockResolvedValueOnce({ items: [] }),
  });
  const controller = await loadedController(transport, [
    transport,
    vi.fn(),
    () => "key",
    (callback, delay) => {
      scheduled.push({ callback, delay });
      return scheduled.length as unknown as ReturnType<typeof setTimeout>;
    },
    cancelSchedule,
    false,
    random,
  ]);
  controller.setSource([new File(["## Slide"], "slides.md")]);
  return { cancelSchedule, controller, scheduled };
}

test("a preview refused by the per-user limit waits for Retry-After and retries", async () => {
  const plan = {
    dialect: "markdown",
    slide_level: 2,
    titles: ["Slide"],
    warnings: [],
    explicit_breaks: false,
  };
  const multipart = vi
    .fn()
    .mockRejectedValueOnce(previewLimit(3))
    .mockResolvedValueOnce(plan);
  const { controller, scheduled } = await previewController(multipart);

  const pending = controller.preview();
  await vi.waitFor(() => expect(scheduled).toHaveLength(1));
  expect(scheduled[0]!.delay).toBe(3_000);
  expect(multipart).toHaveBeenCalledOnce();
  expect(controller.snapshot().planning).toBe(true);
  expect(controller.snapshot().error).toBeUndefined();

  scheduled[0]!.callback();
  await pending;
  expect(multipart).toHaveBeenCalledTimes(2);
  expect(multipart.mock.calls[1]![1]).toBe(multipart.mock.calls[0]![1]);
  expect(controller.snapshot().plan).toEqual(plan);
  expect(controller.snapshot().planning).toBe(false);
  controller.dispose();
});

test("preview retries stop after the documented number of retries", async () => {
  const multipart = vi
    .fn()
    .mockRejectedValueOnce(previewLimit(1))
    .mockRejectedValueOnce(previewLimit(1))
    .mockRejectedValueOnce(previewLimit(1));
  const { controller, scheduled } = await previewController(multipart);

  const pending = controller.preview();
  await vi.waitFor(() => expect(scheduled).toHaveLength(1));
  scheduled[0]!.callback();
  await vi.waitFor(() => expect(scheduled).toHaveLength(2));
  scheduled[1]!.callback();
  await pending;

  expect(scheduled.map(({ delay }) => delay)).toEqual([1_000, 1_000]);
  expect(multipart).toHaveBeenCalledTimes(3);
  expect(controller.snapshot().planning).toBe(false);
  expect(controller.snapshot().error).toBe(
    "Your previous presentation preview is still running.",
  );
  controller.dispose();
});

test("preview retries share one five-second budget and never resume early", async () => {
  const multipart = vi
    .fn()
    .mockRejectedValueOnce(previewLimit())
    .mockRejectedValueOnce(previewLimit(4));
  const { controller, scheduled } = await previewController(
    multipart,
    () => 0.5,
  );

  const pending = controller.preview();
  await vi.waitFor(() => expect(scheduled).toHaveLength(1));
  scheduled[0]!.callback();
  await pending;

  // A missing Retry-After waits one second plus jitter. The next Retry-After
  // of 4 s does not fit in the 3.5 s left, and resuming earlier would ignore
  // it, so the client stops and shows the refusal.
  expect(scheduled.map(({ delay }) => delay)).toEqual([1_500]);
  expect(multipart).toHaveBeenCalledTimes(2);
  expect(controller.snapshot().planning).toBe(false);
  expect(controller.snapshot().error).toBe(
    "Your previous presentation preview is still running.",
  );
  controller.dispose();
});

test("a second retry uses only what is left of the budget", async () => {
  const multipart = vi
    .fn()
    .mockRejectedValueOnce(previewLimit(2))
    .mockRejectedValueOnce(previewLimit(2))
    .mockRejectedValueOnce(previewLimit(2));
  const { controller, scheduled } = await previewController(
    multipart,
    () => 0.5,
  );

  const pending = controller.preview();
  await vi.waitFor(() => expect(scheduled).toHaveLength(1));
  scheduled[0]!.callback();
  await vi.waitFor(() => expect(scheduled).toHaveLength(2));
  scheduled[1]!.callback();
  await pending;

  const delays = scheduled.map(({ delay }) => delay);
  // Each wait honours Retry-After; the second has no room left for jitter.
  expect(delays).toEqual([3_000, 2_000]);
  expect(delays.every((delay) => delay >= 2_000)).toBe(true);
  expect(delays.reduce((total, delay) => total + delay, 0)).toBeLessThanOrEqual(
    5_000,
  );
  expect(multipart).toHaveBeenCalledTimes(3);
  controller.dispose();
});

test.each([6, 9_999_999_999, Number.MAX_SAFE_INTEGER])(
  "a Retry-After longer than the budget is not retried (%s)",
  async (retryAfterSeconds) => {
    const multipart = vi
      .fn()
      .mockRejectedValueOnce(previewLimit(retryAfterSeconds));
    const { controller, scheduled } = await previewController(multipart);

    await controller.preview();

    expect(scheduled).toEqual([]);
    expect(multipart).toHaveBeenCalledOnce();
    expect(controller.snapshot().planning).toBe(false);
    expect(controller.snapshot().error).toBe(
      "Your previous presentation preview is still running.",
    );
    controller.dispose();
  },
);

test("changing the presentation options cancels a pending preview retry", async () => {
  const multipart = vi.fn().mockRejectedValueOnce(previewLimit(1));
  const { cancelSchedule, controller, scheduled } =
    await previewController(multipart);

  const pending = controller.preview();
  await vi.waitFor(() => expect(scheduled).toHaveLength(1));
  controller.setPresentationOptions("marp", 3);
  await pending;

  expect(cancelSchedule).toHaveBeenCalledWith(1);
  expect(multipart).toHaveBeenCalledOnce();
  expect(controller.snapshot().planning).toBe(false);
  expect(controller.snapshot().error).toBeUndefined();
  controller.dispose();
});

test.each([
  [1, 0, 1_000],
  [1, 0.999, 1_999],
  [3, 0.5, 4_000],
  [3, 0.999, 4_998],
  [5, 0.999, 5_000],
])(
  "preview retry jitter stays within the five-second window (Retry-After %s, random %s)",
  async (retryAfter, random, delay) => {
    const multipart = vi.fn().mockRejectedValueOnce(previewLimit(retryAfter));
    const { controller, scheduled } = await previewController(
      multipart,
      () => random,
    );

    void controller.preview();
    await vi.waitFor(() => expect(scheduled).toHaveLength(1));

    expect(scheduled[0]!.delay).toBe(delay);
    controller.dispose();
  },
);

test("a new preview replaces a pending retry", async () => {
  const plan = {
    dialect: "markdown",
    slide_level: 2,
    titles: ["Replacement"],
    warnings: [],
    explicit_breaks: false,
  };
  const multipart = vi
    .fn()
    .mockRejectedValueOnce(previewLimit(1))
    .mockResolvedValueOnce(plan);
  const { cancelSchedule, controller, scheduled } =
    await previewController(multipart);

  const first = controller.preview();
  await vi.waitFor(() => expect(scheduled).toHaveLength(1));
  await controller.preview();
  await first;

  expect(cancelSchedule).toHaveBeenCalledWith(1);
  expect(multipart).toHaveBeenCalledTimes(2);
  expect(scheduled).toHaveLength(1);
  expect(controller.snapshot().plan).toEqual(plan);
  expect(controller.snapshot().planning).toBe(false);
  controller.dispose();
});

test("unmounting during a retry wait cancels it", async () => {
  const multipart = vi.fn().mockRejectedValueOnce(previewLimit(1));
  const { cancelSchedule, controller, scheduled } =
    await previewController(multipart);

  const pending = controller.preview();
  await vi.waitFor(() => expect(scheduled).toHaveLength(1));
  controller.dispose();
  await pending;

  expect(cancelSchedule).toHaveBeenCalledWith(1);
  expect(multipart).toHaveBeenCalledOnce();
});

test("other refusals of a preview are not retried", async () => {
  const multipart = vi
    .fn()
    .mockRejectedValueOnce(
      new ApiError(
        413,
        "ARCHIVE_SIZE_CONFIRMATION_REQUIRED",
        "Confirm the large archive.",
      ),
    )
    .mockRejectedValueOnce(
      new ApiError(429, "RATE_LIMITED", "Too many requests.", 1),
    )
    .mockRejectedValueOnce(
      new ApiError(503, "PRESENTATION_PREVIEW_UNAVAILABLE", "Retry later.", 1),
    );
  const { controller, scheduled } = await previewController(multipart);

  await controller.preview();
  expect(controller.snapshot().planConfirmation).toBe(
    "Confirm the large archive.",
  );
  expect(controller.snapshot().planning).toBe(false);
  await controller.preview();
  expect(controller.snapshot().error).toBe("Too many requests.");
  await controller.preview();
  expect(controller.snapshot().error).toBe("Retry later.");
  expect(scheduled).toEqual([]);
  expect(multipart).toHaveBeenCalledTimes(3);
  controller.dispose();
});

test.each([false, true])(
  "history requests one bounded server-filtered page (presentation=%s)",
  async (presentation) => {
    const matching = Array.from({ length: 10 }, (_, index) =>
      job({
        id: `match-${index}`,
        output: presentation ? "pptx-bundle" : "pdf",
      }),
    );
    const json = vi
      .fn()
      .mockResolvedValueOnce(options())
      .mockResolvedValueOnce({
        items: matching,
        total: 10,
      });
    const controller = new ConversionController(
      api({ json }),
      undefined,
      undefined,
      undefined,
      undefined,
      presentation,
    );
    await controller.load();
    expect(controller.snapshot().recent).toEqual(matching.slice(0, 8));
    expect(json.mock.calls.map(([url]) => url).slice(1)).toEqual([
      `/api/v1/conversions?offset=0&limit=8&output_family=${presentation ? "presentation" : "document"}&expired=false`,
    ]);
    controller.dispose();
  },
);

test("an empty server-filtered history stays empty", async () => {
  const json = vi
    .fn()
    .mockResolvedValueOnce(options())
    .mockResolvedValueOnce({ items: [], total: 0 });
  const controller = await loadedController(api({ json }));
  expect(controller.snapshot().recent).toEqual([]);
  expect(json).toHaveBeenCalledTimes(2);
  controller.dispose();
});

test("disposing during history loading prevents subsequent pages", async () => {
  let complete!: (value: unknown) => void;
  const json = vi
    .fn()
    .mockResolvedValueOnce(options())
    .mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          complete = resolve;
        }),
    );
  const controller = new ConversionController(api({ json }));
  const loading = controller.load();
  controller.dispose();
  complete({ items: [job({ output: "pptx" })], total: 20 });
  await loading;
  expect(json).toHaveBeenCalledTimes(2);
  expect(controller.snapshot().recent).toEqual([]);
});

test("ZIP source is sent unchanged to Composer's scanned draft upload", async () => {
  const draftId = "00000000-0000-4000-8000-000000000301";
  const multipartWithMetadata = vi.fn().mockResolvedValue({
    data: { id: draftId },
    location: `/api/v1/composer/drafts/${draftId}`,
    status: 201,
  });
  const controller = await loadedController(
    api({
      json: vi
        .fn()
        .mockResolvedValueOnce(options())
        .mockResolvedValueOnce({ items: [] }),
      multipartWithMetadata:
        multipartWithMetadata as unknown as ApiTransport["multipartWithMetadata"],
    }),
  );
  const source = new File(["archive"], "assets.zip", {
    type: "application/zip",
  });
  controller.setSource([source]);
  expect(await controller.createComposerDraft()).toBe(draftId);
  expect(controller.snapshot().source).toBe(source);
  expect(
    (multipartWithMetadata.mock.calls[0]![1] as FormData).get("source"),
  ).toBe(source);
  controller.dispose();
});

test("late browser restoration cannot replace a new human file selection", async () => {
  const controller = await loadedController(
    api({
      json: vi
        .fn()
        .mockResolvedValueOnce(options())
        .mockResolvedValueOnce({ items: [] }),
    }),
  );
  const beforeRead = controller.inputVersion();
  const chosen = new File(["# Human"], "human.md");
  controller.setSource([chosen]);
  expect(
    controller.restoreInputs(
      {
        source: new File(["# Old"], "old.md"),
        output: "pdf",
        dialect: "auto",
        slideLevel: 2,
        query: "",
      },
      beforeRead,
    ),
  ).toBe(false);
  expect(controller.snapshot().source).toBe(chosen);
  expect(controller.snapshot().output).toBe("docx");
  controller.dispose();
});

test("changing the source fences an obsolete Composer draft response", async () => {
  let complete!: (value: unknown) => void;
  let signal: AbortSignal | undefined;
  const multipartWithMetadata = vi.fn(
    (
      _path: string,
      _form: FormData,
      _schema: unknown,
      options: { signal?: AbortSignal },
    ) => {
      signal = options.signal;
      return new Promise((resolve) => {
        complete = resolve;
      });
    },
  );
  const controller = await loadedController(
    api({
      json: vi
        .fn()
        .mockResolvedValueOnce(options())
        .mockResolvedValueOnce({ items: [] }),
      multipartWithMetadata:
        multipartWithMetadata as unknown as ApiTransport["multipartWithMetadata"],
    }),
  );
  controller.setSource([new File(["# Old"], "old.md")]);
  const pending = controller.createComposerDraft();
  controller.setSource([new File(["# New"], "new.md")]);
  complete({
    data: { id: "obsolete" },
    location: "/api/v1/composer/drafts/obsolete",
    status: 201,
  });
  expect(await pending).toBeUndefined();
  expect(signal?.aborted).toBe(true);
  expect(controller.snapshot().source?.name).toBe("new.md");
  expect(controller.snapshot().composerPending).toBe(false);
  controller.dispose();
});

test("a completed single-file result hands off through the conversion reference", async () => {
  const draftId = "00000000-0000-4000-8000-000000000301";
  const jsonWithMetadata = vi.fn().mockResolvedValue({
    data: { id: draftId },
    location: `/api/v1/composer/drafts/${draftId}`,
    status: 201,
  });
  const controller = await loadedController(
    api({
      json: vi
        .fn()
        .mockResolvedValueOnce(options())
        .mockResolvedValueOnce({
          items: [job({ state: "succeeded", output: "pptx" })],
        })
        .mockResolvedValueOnce(job({ state: "succeeded", output: "pptx" })),
      jsonWithMetadata,
    }),
  );
  await controller.openJob(job().id);
  expect(await controller.handoffActiveResult()).toBe(draftId);
  expect(jsonWithMetadata).toHaveBeenCalledWith(
    `/api/v1/composer/drafts/from-conversion/${job().id}`,
    expect.anything(),
    expect.objectContaining({
      body: JSON.stringify({ title: null }),
      csrf: true,
      method: "POST",
    }),
  );
  controller.dispose();
});
