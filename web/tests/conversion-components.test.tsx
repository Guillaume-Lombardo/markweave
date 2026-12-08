import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach } from "vitest";
import { AuthProvider } from "../src/auth/context";
import { AuthController } from "../src/auth/controller";
import { ApiError, type ApiTransport } from "../src/api/transport";
import { ConversionController } from "../src/conversion/controller";
import { ConversionWorkspace, saveDownload } from "../src/conversion/workspace";
import {
  readConversionInputs,
  writeConversionInputs,
  type SavedConversionInputs,
} from "../src/conversion/persistence";

const push = vi.fn();
vi.mock("next/navigation", () => ({ useRouter: () => ({ push }) }));

function observeDocumentNavigation(): string[] {
  const paths: string[] = [];
  vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(function (
    this: HTMLAnchorElement,
  ) {
    paths.push(this.getAttribute("href") ?? "");
  });
  return paths;
}
vi.mock("../src/conversion/persistence", () => ({
  ownerStorageEpoch: vi.fn().mockReturnValue(0),
  resumeOwnerStorage: vi.fn(),
  readConversionInputs: vi.fn().mockResolvedValue(undefined),
  writeConversionInputs: vi.fn().mockResolvedValue(undefined),
  clearConversionInputs: vi.fn().mockResolvedValue(undefined),
}));

afterEach(() => {
  vi.restoreAllMocks();
  vi.mocked(readConversionInputs).mockReset().mockResolvedValue(undefined);
  vi.mocked(writeConversionInputs).mockReset().mockResolvedValue(undefined);
});

const user = {
  active: true,
  effective_idle_minutes: 30,
  id: "00000000-0000-4000-8000-000000000001",
  password_change_required: false,
  role: "user" as const,
  username: "Alice",
};

const conversionJob = {
  attempt: 0,
  cancel_requested: false,
  component_versions: [],
  correlation_id: "correlation",
  created_at: "2026-09-02T08:00:00Z",
  error_code: null,
  error_message: null,
  expires_at: null,
  id: "00000000-0000-4000-8000-000000000201",
  output: "docx" as const,
  source_filename: "report.md",
  owner_id: user.id,
  progress: 100,
  state: "succeeded",
  step: "complete",
  template_id: null,
  template_mode: "pandoc-default" as const,
  template_version_id: null,
  updated_at: "2026-09-02T08:00:00Z",
};

const accepted = {
  data: conversionJob,
  location: `/api/v1/conversions/${conversionJob.id}`,
  retryAfterSeconds: 1,
  status: 202,
};

function renderWorkspace(
  conversionApi: Partial<ApiTransport>,
  presentation = false,
) {
  const auth = new AuthController({
    json: vi.fn().mockResolvedValue(user),
  } as unknown as ApiTransport);
  const conversion = new ConversionController(
    conversionApi as ApiTransport,
    () => auth.expire(),
    () => "key",
    undefined,
    undefined,
    presentation,
  );
  return {
    auth,
    conversion,
    ...render(
      <AuthProvider controller={auth}>
        <ConversionWorkspace
          controller={conversion}
          presentation={presentation}
        />
      </AuthProvider>,
    ),
  };
}

test("workspace loads authoritative defaults and exposes accessible conversion controls", async () => {
  const json = vi
    .fn()
    .mockResolvedValueOnce({
      conversion_upload_max_bytes: 1_000_000,
      resolved_template: null,
      selection_source: "pandoc_default",
      template_version_id: null,
    })
    .mockResolvedValueOnce({ items: [], limit: 10, offset: 0, total: 0 })
    .mockResolvedValue({ items: [], limit: 20, offset: 0, total: 0 });
  renderWorkspace({ json });
  expect(
    await screen.findByRole("heading", { name: "Convert Markdown" }),
  ).toBeVisible();
  expect(screen.getByLabelText(/Source file/)).toHaveAttribute(
    "accept",
    expect.stringContaining(".md"),
  );
  expect(screen.getByLabelText(/Source file/)).toHaveAttribute(
    "aria-required",
    "true",
  );
  expect(screen.getByLabelText(/Source file/)).not.toHaveAttribute("required");
  expect(screen.getByRole("radio", { name: "DOCX" })).toBeChecked();
  expect(screen.getByText("Pandoc default")).toBeVisible();
  expect(screen.getByText("No recent conversions.")).toHaveClass("ui-card");
  expect(screen.getByText("No active job.")).toBeVisible();
  expect(screen.getByText(/Up to 1 MB/)).toBeVisible();
});

test("mobile Recent scrolls after rendering the selected job details and stays put on polls", async () => {
  vi.spyOn(window, "matchMedia").mockReturnValue({
    matches: true,
  } as MediaQueryList);
  const updated = {
    ...conversionJob,
    warnings: ["The background poll finished."],
  };
  let releaseDetails!: (job: typeof updated) => void;
  const details = new Promise<typeof updated>((resolve) => {
    releaseDetails = resolve;
  });
  let jobReads = 0;
  const json = vi.fn(async (path: string) => {
    if (path === accepted.location) return ++jobReads === 1 ? details : updated;
    if (path.startsWith("/api/v1/conversion-options")) {
      return {
        conversion_upload_max_bytes: 1_000_000,
        resolved_template: null,
        selection_source: "pandoc_default",
        template_version_id: null,
      };
    }
    const items = path.startsWith("/api/v1/conversions?")
      ? [{ ...conversionJob, state: "queued", progress: 0 }]
      : [];
    return { items, total: items.length, offset: 0, limit: 10 };
  });
  renderWorkspace({ json });
  const row = await screen.findByRole("button", {
    name: /report\.md, (?:DOCX|PPTX), queued/,
  });
  const panel = document.getElementById(row.getAttribute("aria-controls")!)!;
  const scroll = vi.fn(() => {
    expect(
      within(panel).getByText("The selected job details arrived."),
    ).toBeVisible();
  });
  Object.defineProperty(panel, "scrollIntoView", { value: scroll });
  row.focus();
  fireEvent.click(row);
  expect(scroll).not.toHaveBeenCalled();
  releaseDetails({
    ...updated,
    state: "running",
    warnings: ["The selected job details arrived."],
  });
  await vi.waitFor(() =>
    expect(scroll).toHaveBeenCalledExactlyOnceWith({ block: "nearest" }),
  );
  await within(panel).findByText("The background poll finished.", undefined, {
    timeout: 4_000,
  });
  expect(scroll).toHaveBeenCalledTimes(1);
  expect(row).toHaveFocus();
});

test.each(["fulfills", "rejects"] as const)(
  "mobile Recent does not scroll when an interrupted detail request later %s",
  async (outcome) => {
    vi.spyOn(window, "matchMedia").mockReturnValue({
      matches: true,
    } as MediaQueryList);
    let detailSignal: AbortSignal | undefined;
    const {
      promise: details,
      resolve: releaseDetails,
      reject: rejectDetails,
    } = Promise.withResolvers<typeof conversionJob>();
    const json = vi.fn(
      async (
        path: string,
        _schema: unknown,
        options?: { signal?: AbortSignal },
      ) => {
        if (path === accepted.location) {
          detailSignal = options?.signal;
          return details;
        }
        if (path.startsWith("/api/v1/conversion-options")) {
          return {
            conversion_upload_max_bytes: 1_000_000,
            resolved_template: null,
            selection_source: "pandoc_default",
            template_version_id: null,
          };
        }
        const items = path.startsWith("/api/v1/conversions?")
          ? [{ ...conversionJob, state: "queued", progress: 0 }]
          : [];
        return { items, total: items.length, offset: 0, limit: 10 };
      },
    );
    const { conversion } = renderWorkspace({
      json,
      cancel: vi
        .fn()
        .mockResolvedValue({ ...conversionJob, state: "cancelled" }),
    });
    const open = vi.spyOn(conversion, "openJob");
    const row = await screen.findByRole("button", {
      name: /report\.md, (?:DOCX|PPTX), queued/,
    });
    const panel = document.getElementById(row.getAttribute("aria-controls")!)!;
    const scroll = vi.fn();
    Object.defineProperty(panel, "scrollIntoView", { value: scroll });

    fireEvent.click(row);
    fireEvent.click(
      within(panel).getByRole("button", { name: "Cancel conversion" }),
    );
    expect(detailSignal?.aborted).toBe(true);
    await act(async () => {
      if (outcome === "fulfills") releaseDetails(conversionJob);
      else
        rejectDetails(
          new ApiError(
            200,
            "UNEXPECTED_RESPONSE",
            "The service returned an unexpected response.",
          ),
        );
      await open.mock.results[0]!.value;
    });
    expect(within(panel).getByText("cancelled", { exact: true })).toBeVisible();
    expect(conversion.snapshot().error).toBeUndefined();
    expect(scroll).not.toHaveBeenCalled();
  },
);

test("Recent keeps the selected result distinct if its first detail request fails", async () => {
  const details = vi
    .fn()
    .mockRejectedValueOnce(
      new ApiError(503, "UNAVAILABLE", "Details are temporarily unavailable."),
    )
    .mockResolvedValue({ ...conversionJob, warnings: ["Details recovered."] });
  const json = vi.fn(async (path: string) => {
    if (path === accepted.location) return details();
    if (path.startsWith("/api/v1/conversion-options")) {
      return {
        conversion_upload_max_bytes: 1_000_000,
        resolved_template: null,
        selection_source: "pandoc_default",
        template_version_id: null,
      };
    }
    const items = path.startsWith("/api/v1/conversions?")
      ? [conversionJob]
      : [];
    return { items, total: items.length, offset: 0, limit: 10 };
  });
  renderWorkspace({ json });
  fireEvent.click(
    await screen.findByRole("button", {
      name: /^report\.md, (?:DOCX|PPTX), succeeded/,
    }),
  );
  await screen.findByText(/Polling will continue/);
  expect(
    screen.getByRole("heading", { name: "Selected conversion" }),
  ).toBeVisible();
  expect(screen.getByRole("button", { name: "Convert" })).toHaveAttribute(
    "data-variant",
    "secondary",
  );
  expect(
    await screen.findByText("Details recovered.", undefined, {
      timeout: 4_000,
    }),
  ).toBeVisible();
  expect(
    screen.getByRole("heading", { name: "Selected conversion" }),
  ).toBeVisible();
});

test("a restored selection outside Recent survives pending details and a transient failure", async () => {
  let saved: SavedConversionInputs = {
    source: new File(["# New source"], "new.md"),
    output: "docx",
    dialect: "auto",
    slideLevel: 2,
    query: "",
    activeJobId: conversionJob.id,
    selectedRecentJobId: conversionJob.id,
  };
  vi.mocked(readConversionInputs).mockImplementation(async () => saved);
  vi.mocked(writeConversionInputs).mockImplementation(
    async (_owner, _presentation, state, query) => {
      saved = { ...state, query };
    },
  );
  let rejectDetails!: (error: ApiError) => void;
  const pendingDetails = new Promise((_, reject) => {
    rejectDetails = reject;
  });
  const details = vi
    .fn()
    .mockReturnValueOnce(pendingDetails)
    .mockResolvedValue(conversionJob);
  const json = vi.fn(async (path: string) => {
    if (path === accepted.location) return details();
    if (path === "/api/v1/conversion-options")
      return {
        conversion_upload_max_bytes: 1_000_000,
        resolved_template: null,
        selection_source: "pandoc_default",
        template_version_id: null,
      };
    return { items: [], limit: 10, offset: 0, total: 0 };
  });
  const first = renderWorkspace({ json });
  await vi.waitFor(() => expect(writeConversionInputs).toHaveBeenCalled());
  const persistedSelection = {
    activeJobId: conversionJob.id,
    selectedRecentJobId: conversionJob.id,
  };
  expect(saved).toMatchObject(persistedSelection);
  rejectDetails(
    new ApiError(503, "UNAVAILABLE", "Details are temporarily unavailable."),
  );
  await screen.findByText(/Polling will continue/);
  expect(saved).toMatchObject(persistedSelection);
  first.unmount();

  renderWorkspace({ json });
  expect(
    await screen.findByRole("heading", { name: "Selected conversion" }),
  ).toBeVisible();
  expect(
    screen.getByRole("button", { name: "Convert current source" }),
  ).toHaveAttribute("data-variant", "secondary");
  expect(details).toHaveBeenCalledTimes(2);
});

test("HTML explains template styling and only PDF outputs show the PDF profile", async () => {
  const resolvedTemplate = {
    current_version_id: "00000000-0000-4000-8000-000000000102",
    description: "Report styles",
    id: "00000000-0000-4000-8000-000000000101",
    name: "Report styles",
    owner_id: user.id,
    owner_username: user.username,
    revision: 1,
    status: "active",
  };
  renderWorkspace({
    json: vi.fn().mockImplementation(async (path: string) =>
      path.startsWith("/api/v1/conversion-options")
        ? {
            conversion_upload_max_bytes: 1_000_000,
            resolved_template: resolvedTemplate,
            selection_source: "preferred",
            template_version_id: resolvedTemplate.current_version_id,
          }
        : { items: [], limit: 8, offset: 0, total: 0 },
    ),
  });
  const output = await screen.findByRole("group", { name: "Output" });
  const select = (name: string) =>
    fireEvent.click(within(output).getByRole("radio", { name }));
  const helper = "Template styles don't apply to HTML.";
  fireEvent.click(screen.getByText("Advanced", { exact: true }));
  select("PDF");
  const profile = screen.getByRole("combobox", { name: "PDF output" });
  fireEvent.change(profile, { target: { value: "tagged" } });
  select("HTML");
  expect(screen.getByText(helper)).toBeVisible();
  const picker = screen.getByText("Report styles").closest("summary");
  expect(picker).toBeVisible();
  expect(picker).toHaveAccessibleDescription(helper);
  expect(screen.queryByRole("combobox", { name: "PDF output" })).toBeNull();
  select("ODT");
  expect(picker).not.toHaveAttribute("aria-describedby");
  expect(screen.queryByText(helper)).toBeNull();
  expect(screen.queryByRole("combobox", { name: "PDF output" })).toBeNull();
  select("DOCX + PDF");
  expect(screen.getByRole("combobox", { name: "PDF output" })).toHaveValue(
    "tagged",
  );
  expect(
    screen.getByText("Downloads as one ZIP containing both files."),
  ).toBeVisible();
  select("HTML");
  fireEvent.click(screen.getByText("Report styles"));
  fireEvent.click(screen.getByRole("button", { name: "Use Pandoc default" }));
  expect(screen.queryByText(helper)).toBeNull();
});

test("template search displays text safely and supports selection and reset", async () => {
  const selected = {
    current_version_id: "00000000-0000-4000-8000-000000000102",
    description: "<img src=x onerror=alert(1)>",
    id: "00000000-0000-4000-8000-000000000101",
    name: "Preferred <script>",
    owner_id: user.id,
    owner_username: "Alice",
    revision: 1,
    status: "active",
  };
  const json = vi
    .fn()
    .mockResolvedValueOnce({
      conversion_upload_max_bytes: 1_000_000,
      resolved_template: selected,
      selection_source: "preferred",
      template_version_id: selected.current_version_id,
    })
    .mockResolvedValueOnce({ items: [], limit: 10, offset: 0, total: 0 })
    .mockResolvedValue({ items: [selected], limit: 20, offset: 0, total: 1 });
  const { container } = renderWorkspace({ json });
  const disclosure = await screen.findByLabelText(
    "Preferred <script>, Preferred",
  );
  expect(
    within(disclosure).getByText("Preferred", { exact: true }),
  ).toBeVisible();
  fireEvent.click(screen.getByText("Preferred <script>"));
  fireEvent.change(
    screen.getByRole("searchbox", { name: "Search active templates" }),
    {
      target: { value: "Preferred" },
    },
  );
  const result = await screen.findByRole("button", {
    name: /Preferred <script>/,
  });
  fireEvent.click(result);
  expect(screen.getByText("Selected template")).toBeVisible();
  expect(disclosure).not.toHaveAttribute("aria-label");
  expect(container.querySelector("script")).toBeNull();
  fireEvent.click(screen.getByText("Preferred <script>"));
  fireEvent.click(screen.getByRole("button", { name: "Use Pandoc default" }));
  expect(screen.getByText("Pandoc default")).toBeVisible();
});

test("file validation, drop cardinality, output changes, and duplicate submit are deterministic", async () => {
  let resolveSubmission!: (value: {
    data: typeof conversionJob;
    location: string;
    retryAfterSeconds: number;
    status: number;
  }) => void;
  const multipart = vi.fn(
    () =>
      new Promise<typeof accepted>((resolve) => {
        resolveSubmission = resolve;
      }),
  );
  renderWorkspace({
    json: vi
      .fn()
      .mockResolvedValueOnce({
        conversion_upload_max_bytes: 10,
        resolved_template: null,
        selection_source: "pandoc_default",
        template_version_id: null,
      })
      .mockResolvedValueOnce({ items: [], limit: 10, offset: 0, total: 0 })
      .mockResolvedValue({ items: [], limit: 20, offset: 0, total: 0 }),
    multipartWithMetadata: multipart,
  });
  const submit = await screen.findByRole("button", {
    name: "Convert",
  });
  const form = submit.closest("form")!;
  fireEvent.submit(form);
  expect(await screen.findByRole("alert")).toHaveTextContent(
    "Choose a Markdown file, ZIP, or folder",
  );
  const input = screen.getByLabelText(/Source file/);
  expect(input).toHaveAttribute("aria-invalid", "true");
  expect(input).toHaveAccessibleDescription(
    "Choose a Markdown file, ZIP, or folder.",
  );
  fireEvent.change(input, { target: { files: [new File(["x"], "bad.txt")] } });
  fireEvent.submit(form);
  expect(await screen.findByRole("alert")).toHaveTextContent(
    "Choose a .md, .markdown, .mkd, or .zip file.",
  );
  fireEvent.change(input, {
    target: { files: [new File(["# ok"], "source.md")] },
  });
  fireEvent.click(screen.getByRole("radio", { name: "PDF" }));
  fireEvent.submit(form);
  expect(submit).toBeDisabled();
  expect(screen.getByText("Submitting…").parentElement).toHaveAttribute(
    "aria-live",
    "polite",
  );
  fireEvent.click(submit);
  expect(multipart).toHaveBeenCalledOnce();
  resolveSubmission(accepted);
  expect(
    await screen.findByText("Your conversion is ready to download."),
  ).toBeVisible();
  expect(submit).toHaveAttribute("data-variant", "secondary");
});

test("recent jobs reopen, cancellation is perceivable, and expired jobs have no download", async () => {
  const running = {
    ...conversionJob,
    progress: 20,
    state: "running",
    step: "validating",
  };
  const json = vi
    .fn(async (path: string): Promise<unknown> =>
      path === `/api/v1/conversions/${running.id}`
        ? running
        : { items: [], limit: 20, offset: 0, total: 0 },
    )
    .mockResolvedValueOnce({
      conversion_upload_max_bytes: 1_000_000,
      resolved_template: null,
      selection_source: "pandoc_default",
      template_version_id: null,
    })
    .mockResolvedValueOnce({
      items: [running],
      limit: 10,
      offset: 0,
      total: 1,
    });
  const cancel = vi
    .fn()
    .mockResolvedValue({ ...running, cancel_requested: true });
  renderWorkspace({ json, cancel });
  const history = await screen.findByRole("button", {
    name: /report.md, (?:DOCX|PPTX), running/,
  });
  expect(history).toHaveAttribute("title", "report.md");
  expect(history).toHaveAttribute("data-job-id", conversionJob.id);
  fireEvent.click(history);
  expect(
    await screen.findByRole("progressbar", { name: "Conversion progress" }),
  ).toHaveValue(20);
  fireEvent.click(screen.getByRole("button", { name: "Cancel conversion" }));
  expect(await screen.findByText(/Cancellation requested/)).toBeVisible();
  expect(
    screen.queryByRole("button", { name: /Download \.(docx|pdf|zip|pptx)/ }),
  ).toBeNull();
});

test("validated downloads use the server filename and dropped files reach submission", async () => {
  const createObjectURL = vi
    .spyOn(URL, "createObjectURL")
    .mockReturnValue("blob:validated-result");
  const revokeObjectURL = vi
    .spyOn(URL, "revokeObjectURL")
    .mockImplementation(() => undefined);
  const anchorClick = vi
    .spyOn(HTMLAnchorElement.prototype, "click")
    .mockImplementation(() => undefined);
  const multipart = vi.fn().mockResolvedValue(accepted);
  const download = vi.fn().mockImplementation(
    async () =>
      new Response("document", {
        headers: {
          "Cache-Control": "private, no-store",
          "Content-Disposition": 'attachment; filename="dropped.docx"',
          "Content-Type": "application/octet-stream",
          "X-Content-Type-Options": "nosniff",
        },
      }),
  );
  const json = vi
    .fn()
    .mockResolvedValueOnce({
      conversion_upload_max_bytes: 1_000_000,
      resolved_template: null,
      selection_source: "pandoc_default",
      template_version_id: null,
    })
    .mockResolvedValueOnce({ items: [], limit: 10, offset: 0, total: 0 })
    .mockResolvedValue({ items: [], limit: 20, offset: 0, total: 0 });
  renderWorkspace({
    json,
    multipartWithMetadata: multipart,
    download,
  });
  const source = new File(["# dropped"], "dropped.md");
  const hint = await screen.findByText(/Drop a Markdown file, ZIP, or folder/);
  // Settle the debounced initial search before asserting later download errors.
  await vi.waitFor(() => expect(json).toHaveBeenCalledTimes(3));
  const dropZone = hint.closest("[data-source-dropzone]")!;
  fireEvent.dragEnter(dropZone);
  expect(dropZone).toHaveClass("bg-accent-wash");
  fireEvent.dragLeave(dropZone);
  expect(
    screen.getByText(/Drop a Markdown file, ZIP, or folder/),
  ).toBeVisible();
  fireEvent.dragEnter(dropZone);
  fireEvent.dragOver(dropZone);
  fireEvent.drop(dropZone, { dataTransfer: { files: [source] } });
  expect(await screen.findByText("Change")).toBeVisible();
  expect(dropZone.querySelector('input[type="file"]')).toHaveClass("sr-only");
  expect(screen.getByText("dropped.md")).toBeVisible();
  expect(
    (screen.getByLabelText(/Source file/) as HTMLInputElement).files,
  ).toHaveLength(0);
  fireEvent.click(screen.getByText("Advanced", { exact: true }));
  expect(screen.queryByLabelText("PDF output")).toBeNull();
  fireEvent.click(screen.getByRole("radio", { name: "PDF" }));
  fireEvent.change(screen.getByRole("combobox", { name: "PDF output" }), {
    target: { value: "tagged" },
  });
  expect(screen.getByText("1 changed")).toBeVisible();
  fireEvent.click(screen.getByRole("radio", { name: "DOCX" }));
  expect(screen.queryByLabelText("PDF output")).toBeNull();
  expect(screen.queryByText("1 changed")).toBeNull();
  fireEvent.click(screen.getByRole("radio", { name: "PDF" }));
  expect(screen.getByRole("combobox", { name: "PDF output" })).toHaveValue(
    "tagged",
  );
  fireEvent.change(
    screen.getByRole("combobox", { name: "Table of contents" }),
    {
      target: { value: "true" },
    },
  );
  fireEvent.change(
    screen.getByRole("combobox", { name: "Table of contents depth" }),
    {
      target: { value: "2" },
    },
  );
  fireEvent.change(screen.getByRole("combobox", { name: "Number sections" }), {
    target: { value: "false" },
  });
  fireEvent.click(screen.getByRole("button", { name: "Convert" }));
  await screen.findByText("Your conversion is ready to download.");
  expect((multipart.mock.calls[0]![1] as FormData).get("source")).toBe(source);
  expect((multipart.mock.calls[0]![1] as FormData).get("toc")).toBe("true");
  expect((multipart.mock.calls[0]![1] as FormData).get("toc_depth")).toBe("2");
  expect((multipart.mock.calls[0]![1] as FormData).get("number_sections")).toBe(
    "false",
  );
  expect((multipart.mock.calls[0]![1] as FormData).get("pdf_profile")).toBe(
    "tagged",
  );
  expect(screen.queryByRole("progressbar")).toBeNull();
  expect(
    screen.getByRole("button", { name: /Download \.(docx|pdf|zip|pptx)/ }),
  ).toHaveAttribute("data-variant", "primary");
  fireEvent.click(
    screen.getByRole("button", { name: /Download \.(docx|pdf|zip|pptx)/ }),
  );
  await vi.waitFor(() => expect(anchorClick).toHaveBeenCalledOnce());
  expect(createObjectURL).toHaveBeenCalledOnce();
  await vi.waitFor(() =>
    expect(revokeObjectURL).toHaveBeenCalledWith("blob:validated-result"),
  );

  const unreadable = new Response("unreadable", {
    headers: {
      "Cache-Control": "private, no-store",
      "Content-Disposition": 'attachment; filename="dropped.docx"',
      "Content-Type": "application/octet-stream",
      "X-Content-Type-Options": "nosniff",
    },
  });
  vi.spyOn(unreadable, "blob").mockRejectedValue(new TypeError("body failed"));
  download.mockResolvedValueOnce(unreadable);
  expect(screen.queryByRole("progressbar")).toBeNull();
  expect(
    screen.getByRole("button", { name: /Download \.(docx|pdf|zip|pptx)/ }),
  ).toHaveAttribute("data-variant", "primary");
  fireEvent.click(
    screen.getByRole("button", { name: /Download \.(docx|pdf|zip|pptx)/ }),
  );
  const message = "The result could not be downloaded.";
  const jobCard = screen.getByRole("heading", {
    name: "Conversion status",
  }).parentElement!;
  expect(await within(jobCard).findByText(message)).toBeVisible();
  expect(anchorClick).toHaveBeenCalledOnce();

  download.mockResolvedValueOnce(unreadable);
  const downloadFromHistory = screen.getByRole("button", {
    name: /^Download .+\.md \(DOCX\)$/,
  });
  fireEvent.click(downloadFromHistory);
  expect(
    await within(downloadFromHistory.closest("li")!).findByText(message),
  ).toBeVisible();
  expect(within(jobCard).queryByText(message)).toBeNull();
  fireEvent.click(within(jobCard).getByRole("button", { name: /Download \./ }));
  await vi.waitFor(() => expect(anchorClick).toHaveBeenCalledTimes(2));
  expect(screen.queryByText(message)).toBeNull();
});

test("download saving defers object URL revocation", () => {
  const createObjectURL = vi
    .spyOn(URL, "createObjectURL")
    .mockReturnValue("blob:deferred-result");
  const revokeObjectURL = vi
    .spyOn(URL, "revokeObjectURL")
    .mockImplementation(() => undefined);
  const anchorClick = vi
    .spyOn(HTMLAnchorElement.prototype, "click")
    .mockImplementation(() => undefined);
  const deferred: Array<() => void> = [];

  saveDownload(
    { blob: new Blob(["document"]), filename: "result.docx" },
    (callback) => deferred.push(callback),
  );

  expect(createObjectURL).toHaveBeenCalledOnce();
  expect(anchorClick).toHaveBeenCalledOnce();
  expect(revokeObjectURL).not.toHaveBeenCalled();
  expect(deferred).toHaveLength(1);
  deferred[0]!();
  expect(revokeObjectURL).toHaveBeenCalledWith("blob:deferred-result");
});

test("unavailable options expose a bounded retry without private failure details", async () => {
  const json = vi
    .fn()
    .mockRejectedValueOnce(new TypeError("private backend hostname"))
    .mockResolvedValueOnce({ items: [], limit: 10, offset: 0, total: 0 })
    .mockResolvedValueOnce({
      conversion_upload_max_bytes: 100,
      resolved_template: null,
      selection_source: "pandoc_default",
      template_version_id: null,
    })
    .mockResolvedValueOnce({ items: [], limit: 10, offset: 0, total: 0 })
    .mockResolvedValue({ items: [], limit: 20, offset: 0, total: 0 });
  renderWorkspace({ json });
  expect(
    await screen.findByRole("heading", { name: "Conversion is unavailable" }),
  ).toBeVisible();
  expect(document.body).not.toHaveTextContent("private backend hostname");
  fireEvent.click(screen.getByRole("button", { name: "Try again" }));
  expect(await screen.findByRole("heading", { name: "Source" })).toBeVisible();
});

test("selected Markdown opens an explicit scanned Composer draft without starting a conversion", async () => {
  push.mockReset();
  const navigations = observeDocumentNavigation();
  const draftId = "00000000-0000-4000-8000-000000000301";
  const draft = {
    content: "# Draft",
    created_at: "2026-09-23T08:00:00Z",
    current_revision_id: null,
    etag: '"1"',
    id: draftId,
    source_kind: "upload",
    source_media_type: "text/markdown",
    title: "source",
    updated_at: "2026-09-23T08:00:00Z",
    version: 1,
  };
  const multipartWithMetadata = vi.fn().mockResolvedValue({
    data: draft,
    location: `/api/v1/composer/drafts/${draftId}`,
    status: 201,
  });
  renderWorkspace({
    json: vi
      .fn()
      .mockResolvedValueOnce({
        conversion_upload_max_bytes: 1_000_000,
        resolved_template: null,
        selection_source: "pandoc_default",
        template_version_id: null,
      })
      .mockResolvedValueOnce({ items: [], limit: 10, offset: 0, total: 0 })
      .mockResolvedValue({ items: [], limit: 20, offset: 0, total: 0 }),
    multipartWithMetadata,
  });
  const input = await screen.findByLabelText(/Source file/);
  fireEvent.change(input, {
    target: { files: [new File(["# Draft"], "source.md")] },
  });
  await vi.waitFor(() =>
    expect(
      screen.getByRole("button", {
        name: "Open in Composer",
      }),
    ).toBeEnabled(),
  );
  let releaseSave!: () => void;
  vi.mocked(writeConversionInputs).mockImplementationOnce(
    () =>
      new Promise<void>((resolve) => {
        releaseSave = resolve;
      }),
  );
  fireEvent.click(screen.getByRole("button", { name: "Open in Composer" }));
  await vi.waitFor(() => expect(releaseSave).toBeTypeOf("function"));
  expect(multipartWithMetadata).not.toHaveBeenCalled();
  expect(navigations).toEqual([]);
  releaseSave();
  await vi.waitFor(() =>
    expect(navigations).toContain(`/composer?draft=${draftId}`),
  );
  expect(push).not.toHaveBeenCalled();
  expect(multipartWithMetadata).toHaveBeenCalledWith(
    "/api/v1/composer/drafts",
    expect.any(FormData),
    expect.anything(),
    expect.objectContaining({ csrf: true }),
  );
  expect(
    screen.queryByText("Your conversion is ready to download."),
  ).toBeNull();
});

test.each([false, true])(
  "selected result and edited inputs survive a remount (slides %s)",
  async (presentation) => {
    const job = {
      ...conversionJob,
      output: presentation ? ("pptx" as const) : ("docx" as const),
    };
    const submitName = presentation ? "Create slides" : "Convert";
    const currentSourceName = presentation
      ? "Create slides from current source"
      : "Convert current source";
    const changedOutput = presentation ? "pptx-bundle" : "pdf";
    const changedOutputName = presentation ? "PPTX + source ZIP" : "PDF";
    let saved: SavedConversionInputs | undefined;
    vi.mocked(readConversionInputs).mockImplementation(async () => saved);
    vi.mocked(writeConversionInputs).mockImplementation(
      async (_owner, _presentation, state, query) => {
        saved = { ...state, query };
      },
    );
    const json = () =>
      vi
        .fn()
        .mockResolvedValueOnce({
          conversion_upload_max_bytes: 1_000_000,
          resolved_template: null,
          selection_source: "pandoc_default",
          template_version_id: null,
        })
        .mockResolvedValueOnce({
          items: [job],
          limit: 10,
          offset: 0,
          total: 1,
        })
        .mockImplementation(async (path: string) =>
          path === `/api/v1/conversions/${job.id}`
            ? job
            : { items: [], limit: 20, offset: 0, total: 0 },
        );
    const first = renderWorkspace({ json: json() }, presentation);
    const input = await screen.findByLabelText(/Source file/);
    const recent = await screen.findByRole("button", {
      name: /^report.md, (?:DOCX|PPTX), succeeded/,
    });
    const primary = screen.getByRole("button", { name: submitName });
    fireEvent.click(recent);
    const selectedCard = () =>
      within(
        screen
          .getByRole("heading", { name: "Selected conversion" })
          .closest(".ui-card")!,
      );
    expect(
      await screen.findByRole("heading", { name: "Selected conversion" }),
    ).toBeVisible();
    expect(primary).toHaveAccessibleName(submitName);
    expect(primary).toHaveAttribute("data-variant", "secondary");
    expect(
      screen.getByRole("button", { name: "Open result in Composer" }),
    ).toBeVisible();

    const source = new File(["PK assets"], "package.zip", {
      type: "application/zip",
    });
    fireEvent.change(input, { target: { files: [source] } });
    if (!presentation) {
      fireEvent.click(screen.getByRole("radio", { name: "DOCX + PDF" }));
      expect(
        screen.getByText("Downloads as one ZIP containing both files."),
      ).toBeVisible();
    }
    fireEvent.click(screen.getByRole("radio", { name: changedOutputName }));
    expect(
      screen.queryByText("Downloads as one ZIP containing both files."),
    ).toBeNull();
    fireEvent.click(recent);
    expect(primary).toHaveAttribute("data-variant", "secondary");
    expect(
      screen.getByRole("button", { name: /^Download \./ }),
    ).toHaveAttribute("data-variant", "primary");
    expect(
      within(input.closest("[data-source-dropzone]")!).getByRole("button", {
        name: "Open in Composer",
      }),
    ).toBeVisible();
    expect(
      selectedCard().getByRole("button", { name: "Open result in Composer" }),
    ).toHaveAttribute("data-variant", "ghost");
    await vi.waitFor(() =>
      expect(saved).toMatchObject({
        source,
        output: changedOutput,
        activeJobId: job.id,
        selectedRecentJobId: job.id,
        inputsChanged: true,
      }),
    );
    first.unmount();

    const newJob = {
      ...job,
      id: "00000000-0000-4000-8000-000000000202",
      output: changedOutput,
      source_filename: source.name,
    };
    renderWorkspace(
      {
        json: json(),
        multipartWithMetadata: vi.fn().mockResolvedValue({
          ...accepted,
          location: `/api/v1/conversions/${newJob.id}`,
          data: newJob,
        }),
      },
      presentation,
    );
    expect(await screen.findByText("package.zip")).toBeVisible();
    expect(
      screen.getByRole("radio", { name: changedOutputName }),
    ).toBeChecked();
    expect(
      screen.getByRole("button", {
        name: /^report.md, (?:DOCX|PPTX), succeeded/,
      }),
    ).toHaveAttribute("aria-pressed", "true");
    expect(
      screen.getByRole("heading", { name: "Selected conversion" }),
    ).toBeVisible();
    const currentSource = screen.getByRole("button", {
      name: currentSourceName,
    });
    expect(currentSource).toHaveAttribute("data-variant", "secondary");
    expect(
      screen.getByRole("button", { name: /^Download \./ }),
    ).toHaveAttribute("data-variant", "primary");
    expect(
      within(
        screen.getByLabelText(/Source file/).closest("[data-source-dropzone]")!,
      ).getByRole("button", { name: "Open in Composer" }),
    ).toHaveAttribute("data-variant", "ghost");
    expect(
      selectedCard().getByRole("button", { name: "Open result in Composer" }),
    ).toHaveAttribute("data-variant", "ghost");
    fireEvent.click(currentSource);
    expect(
      await screen.findByRole("heading", { name: "Conversion status" }),
    ).toBeVisible();
    await vi.waitFor(() =>
      expect(saved).toMatchObject({ activeJobId: newJob.id }),
    );
    expect(saved?.selectedRecentJobId).toBeUndefined();
  },
);

test("browser quota failure keeps the selected source visible and blocks navigation", async () => {
  vi.mocked(writeConversionInputs).mockRejectedValue(
    new DOMException("quota", "QuotaExceededError"),
  );
  renderWorkspace({
    json: vi
      .fn()
      .mockResolvedValueOnce({
        conversion_upload_max_bytes: 1_000_000,
        resolved_template: null,
        selection_source: "pandoc_default",
        template_version_id: null,
      })
      .mockResolvedValueOnce({ items: [], limit: 10, offset: 0, total: 0 })
      .mockResolvedValue({ items: [], limit: 20, offset: 0, total: 0 }),
  });
  const input = await screen.findByLabelText(/Source file/);
  fireEvent.change(input, {
    target: { files: [new File(["# retained"], "retained.md")] },
  });
  expect(await screen.findByText("retained.md")).toBeVisible();
  expect(
    await screen.findByText(/could not be saved in this browser/),
  ).toBeVisible();
  expect(
    screen.getByRole("button", { name: "Open in Composer" }),
  ).toBeDisabled();
});

test("failed saved-input read never autosaves defaults and retries without replacing a new file", async () => {
  let rejectRead!: (error: Error) => void;
  let resolveRetry!: (value: SavedConversionInputs) => void;
  vi.mocked(readConversionInputs)
    .mockImplementationOnce(
      () =>
        new Promise((_resolve, reject) => {
          rejectRead = reject;
        }),
    )
    .mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          resolveRetry = resolve;
        }),
    );
  const json = vi
    .fn()
    .mockResolvedValueOnce({
      conversion_upload_max_bytes: 1_000_000,
      resolved_template: null,
      selection_source: "pandoc_default",
      template_version_id: null,
    })
    .mockResolvedValueOnce({ items: [], limit: 10, offset: 0, total: 0 })
    .mockResolvedValue({ items: [], limit: 20, offset: 0, total: 0 });
  renderWorkspace({ json });
  const input = await screen.findByLabelText(/Source file/);
  await vi.waitFor(() => expect(readConversionInputs).toHaveBeenCalledOnce());
  const chosen = new File(["# Current"], "current.md");
  fireEvent.change(input, { target: { files: [chosen] } });
  rejectRead(new Error("transient IndexedDB failure"));
  expect(
    await screen.findByText(/Saved browser inputs could not be loaded/),
  ).toBeVisible();
  expect(writeConversionInputs).not.toHaveBeenCalled();
  expect(screen.getByText("current.md")).toBeVisible();
  expect(
    screen.getByRole("button", { name: "Open in Composer" }),
  ).toBeDisabled();
  fireEvent.click(
    screen.getByRole("button", { name: "Try loading saved inputs" }),
  );
  expect(
    screen.getByText(/Saved browser inputs could not be loaded/),
  ).toBeVisible();
  resolveRetry({
    source: new File(["# Old"], "old.md"),
    output: "pdf",
    dialect: "auto",
    slideLevel: 2,
    query: "old query",
  });
  await vi.waitFor(() => expect(writeConversionInputs).toHaveBeenCalled());
  expect(
    screen.queryByText(/Saved browser inputs could not be loaded/),
  ).toBeNull();
  expect(screen.getByText("current.md")).toBeVisible();
  expect(screen.getByRole("radio", { name: "DOCX" })).toBeChecked();
  expect(vi.mocked(writeConversionInputs).mock.lastCall?.[2].source).toBe(
    chosen,
  );
});

test("a recent conversion opened during a deferred read wins over saved history", async () => {
  let resolveRead!: (value: SavedConversionInputs) => void;
  vi.mocked(readConversionInputs).mockImplementationOnce(
    () =>
      new Promise((resolve) => {
        resolveRead = resolve;
      }),
  );
  const opened = { ...conversionJob, state: "succeeded" as const };
  const json = vi.fn(async (path: string): Promise<unknown> => {
    if (path === "/api/v1/conversion-options")
      return {
        conversion_upload_max_bytes: 1_000_000,
        resolved_template: null,
        selection_source: "pandoc_default",
        template_version_id: null,
      };
    if (path === `/api/v1/conversions/${opened.id}`) return opened;
    if (path.startsWith("/api/v1/conversions?"))
      return { items: [opened], limit: 10, offset: 0, total: 1 };
    return { items: [], limit: 20, offset: 0, total: 0 };
  });
  const { conversion } = renderWorkspace({ json });
  const recent = await screen.findByRole("button", {
    name: /report.md, (?:DOCX|PPTX), succeeded/,
  });
  await vi.waitFor(() => expect(readConversionInputs).toHaveBeenCalledOnce());
  fireEvent.click(recent);
  await vi.waitFor(() =>
    expect(conversion.snapshot().active?.id).toBe(opened.id),
  );
  resolveRead({
    source: new File(["# Old"], "old.md"),
    output: "pdf",
    dialect: "auto",
    slideLevel: 2,
    query: "",
    activeJobId: "00000000-0000-4000-8000-000000000999",
  });
  await vi.waitFor(() => expect(writeConversionInputs).toHaveBeenCalled());
  expect(conversion.snapshot().active?.id).toBe(opened.id);
  expect(conversion.snapshot().source).toBeUndefined();
  expect(json).not.toHaveBeenCalledWith(
    "/api/v1/conversions/00000000-0000-4000-8000-000000000999",
    expect.anything(),
    expect.anything(),
  );
});

test.each(["upload", "decompressed"] as const)(
  "the workspace confirms the %s limit before creating the job",
  async (dimension) => {
    const warning = "Remote image replaced with its description.";
    const sizeMessage =
      dimension === "upload"
        ? "Upload is 11 B. The standard limit is 10 B and the hard limit is 40 B."
        : "Uncompressed archive is 70 bytes. The standard limit is 50 bytes and the hard limit is 100 bytes.";
    const multipart = vi.fn().mockResolvedValue({
      ...accepted,
      data: {
        ...conversionJob,
        warnings: [`remote_image_omitted at 2:1: ${warning}`],
      },
    });
    if (dimension === "decompressed") {
      multipart.mockRejectedValueOnce(
        new ApiError(413, "ARCHIVE_SIZE_CONFIRMATION_REQUIRED", sizeMessage),
      );
    }
    renderWorkspace({
      json: vi
        .fn()
        .mockResolvedValueOnce({
          conversion_upload_max_bytes: 10,
          conversion_upload_hard_max_bytes: 40,
          resolved_template: null,
          selection_source: "pandoc_default",
          template_version_id: null,
        })
        .mockResolvedValue({ items: [], limit: 10, offset: 0, total: 0 }),
      multipartWithMetadata: multipart,
    });
    const submit = await screen.findByRole("button", {
      name: "Convert",
    });
    const input = screen.getByLabelText(/Source file/);
    fireEvent.change(input, {
      target: { files: [new File(["x".repeat(41)], "above-hard.zip")] },
    });
    fireEvent.click(submit);
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "exceeds the configured upload limit",
    );
    expect(multipart).not.toHaveBeenCalled();
    fireEvent.change(input, {
      target: {
        files: [
          new File(
            ["x".repeat(dimension === "upload" ? 11 : 10)],
            "source.zip",
          ),
        ],
      },
    });
    fireEvent.click(submit);
    expect(await screen.findByText(sizeMessage)).toBeVisible();
    expect(multipart).toHaveBeenCalledTimes(dimension === "upload" ? 0 : 1);
    if (dimension === "decompressed") {
      expect(multipart.mock.calls[0]?.[1].has("allow_large_archive")).toBe(
        false,
      );
    }
    fireEvent.click(
      await screen.findByRole("button", {
        name: "Confirm and start conversion",
      }),
    );
    expect(await screen.findByText(warning)).toHaveAttribute(
      "title",
      "remote_image_omitted at 2:1",
    );
    expect(multipart.mock.lastCall?.[1].get("allow_large_archive")).toBe(
      "true",
    );
  },
);

test.each(["markdown", "mkd"])(
  "submits a standalone .%s source",
  async (extension) => {
    const multipart = vi.fn().mockResolvedValue(accepted);
    renderWorkspace({
      json: vi
        .fn()
        .mockResolvedValueOnce({
          conversion_upload_max_bytes: 100,
          resolved_template: null,
          selection_source: "pandoc_default",
          template_version_id: null,
        })
        .mockResolvedValue({ items: [], limit: 10, offset: 0, total: 0 }),
      multipartWithMetadata: multipart,
    });
    const button = await screen.findByRole("button", {
      name: "Convert",
    });
    const file = new File(["# README"], `readme.${extension}`);
    fireEvent.change(screen.getByLabelText(/Source file/), {
      target: { files: [file] },
    });
    fireEvent.submit(button.closest("form")!);
    await vi.waitFor(() => expect(multipart).toHaveBeenCalledOnce());
  },
);
