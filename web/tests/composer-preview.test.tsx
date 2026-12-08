import {
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { ComposerPreview } from "../src/composer/preview/composer-preview";
import {
  assertRevisionUrl,
  readBoundedResponse,
  revisionArtifactPath,
  verifySha256,
} from "../src/composer/preview/bytes";
import { docxFit } from "../src/composer/preview/docx-fit";

const draftId = "11111111-1111-1111-1111-111111111111";
const firstRevision = "22222222-2222-2222-2222-222222222222";
const nextRevision = "33333333-3333-3333-3333-333333333333";
const nextDraft = "44444444-4444-4444-4444-444444444444";
const contentType =
  "application/vnd.openxmlformats-officedocument.wordprocessingml.document";

function officeResponse(bytes = new Uint8Array([1, 2, 3]), mime = contentType) {
  return new Response(new Uint8Array(bytes), {
    headers: { "Content-Type": mime },
  });
}

test("preview URLs must match the exact draft, revision, kind and origin", () => {
  const preview = revisionArtifactPath(draftId, firstRevision, "preview");
  expect(assertRevisionUrl(preview, preview)).toBe(preview);
  expect(() => assertRevisionUrl(preview + "?other=1", preview)).toThrow(
    "file URL does not match the selected revision.",
  );
  expect(() =>
    assertRevisionUrl(
      revisionArtifactPath(draftId, nextRevision, "preview"),
      preview,
    ),
  ).toThrow();
  expect(() =>
    assertRevisionUrl("https://elsewhere.invalid/preview", preview),
  ).toThrow();
});

test("DOCX fit uses the measured page width, the default width, and the 100% ceiling", () => {
  expect(docxFit(432, 800)).toBe(0.5);
  expect(docxFit(440, undefined)).toBe(0.5);
  expect(docxFit(440, Number.NaN)).toBe(0.5);
  expect(docxFit(1000, 800)).toBe(1);
});

test("download reader enforces streamed size and media type", async () => {
  await expect(
    readBoundedResponse(officeResponse(), 2, contentType),
  ).rejects.toThrow(/size limit/);
  await expect(
    readBoundedResponse(officeResponse(), 4, "application/pdf"),
  ).rejects.toThrow(/file type/);
  expect(
    Array.from(
      new Uint8Array(
        await readBoundedResponse(officeResponse(), 4, contentType),
      ),
    ),
  ).toEqual([1, 2, 3]);
});

test("artifact digest is checked before render", async () => {
  const bytes = new Uint8Array([1, 2, 3]).buffer;
  const digest = Array.from(
    new Uint8Array(await crypto.subtle.digest("SHA-256", bytes)),
    (byte) => byte.toString(16).padStart(2, "0"),
  ).join("");
  await expect(verifySha256(bytes, digest)).resolves.toBeUndefined();
  await expect(verifySha256(bytes, "0".repeat(64))).rejects.toThrow(
    /does not match/,
  );
});

test("old preview stays visible and stale, forged or cross-frame results cannot replace it", async () => {
  const fetchMock = vi
    .fn()
    .mockImplementation(() => Promise.resolve(officeResponse()));
  vi.stubGlobal("fetch", fetchMock);
  const { rerender } = render(
    <ComposerPreview
      draftId={draftId}
      revisionId={firstRevision}
      revisionNumber={3}
      format="docx"
    />,
  );
  const first = await screen.findByTestId(`preview-${firstRevision}`);
  expect(
    screen.getByRole("link", {
      name: "Download revision 3",
    }),
  ).toHaveAttribute(
    "href",
    revisionArtifactPath(draftId, firstRevision, "download"),
  );
  const firstWindow = (first as HTMLIFrameElement).contentWindow!;
  const firstPost = vi.spyOn(firstWindow, "postMessage");
  fireEvent(
    window,
    new MessageEvent("message", {
      origin: "null",
      source: firstWindow,
      data: { type: "composer-preview-ready" },
    }),
  );
  await waitFor(() =>
    expect(
      firstPost.mock.calls.some(
        ([message]) => message.type === "composer-preview-render",
      ),
    ).toBe(true),
  );
  const firstRender = firstPost.mock.calls.find(
    ([message]) => message.type === "composer-preview-render",
  )![0];
  fireEvent(
    window,
    new MessageEvent("message", {
      origin: "null",
      source: firstWindow,
      data: {
        ...firstRender,
        type: "composer-preview-result",
        status: "ready",
      },
    }),
  );
  await waitFor(() => expect(first).toHaveAttribute("aria-hidden", "false"));

  rerender(
    <ComposerPreview
      draftId={draftId}
      revisionId={nextRevision}
      revisionNumber={7}
      format="docx"
    />,
  );
  const second = await screen.findByTestId(`preview-${nextRevision}`);
  const secondWindow = (second as HTMLIFrameElement).contentWindow!;
  const secondPost = vi.spyOn(secondWindow, "postMessage");
  expect(first).toHaveAttribute("aria-hidden", "false");
  expect(second).toHaveAttribute("aria-hidden", "true");
  expect(
    screen.getByRole("link", { name: "Download revision 3" }),
  ).toHaveAttribute(
    "href",
    revisionArtifactPath(draftId, firstRevision, "download"),
  );
  fireEvent(
    window,
    new MessageEvent("message", {
      origin: "null",
      source: secondWindow,
      data: { type: "composer-preview-ready" },
    }),
  );
  await waitFor(() =>
    expect(
      secondPost.mock.calls.some(
        ([message]) => message.type === "composer-preview-render",
      ),
    ).toBe(true),
  );
  const secondRender = secondPost.mock.calls.find(
    ([message]) => message.type === "composer-preview-render",
  )![0];
  for (const [source, data] of [
    [
      firstWindow,
      { ...firstRender, type: "composer-preview-result", status: "ready" },
    ],
    [
      secondWindow,
      {
        ...secondRender,
        token: "forged",
        type: "composer-preview-result",
        status: "ready",
      },
    ],
    [
      secondWindow,
      {
        ...secondRender,
        revisionId: firstRevision,
        type: "composer-preview-result",
        status: "ready",
      },
    ],
  ] as const) {
    fireEvent(
      window,
      new MessageEvent("message", { origin: "null", source, data }),
    );
  }
  expect(first).toHaveAttribute("aria-hidden", "false");
  expect(second).toHaveAttribute("aria-hidden", "true");
  fireEvent(
    window,
    new MessageEvent("message", {
      origin: "null",
      source: secondWindow,
      data: {
        ...secondRender,
        type: "composer-preview-result",
        status: "ready",
      },
    }),
  );
  await waitFor(() => expect(second).toHaveAttribute("aria-hidden", "false"));
  expect(
    screen.getByRole("link", { name: "Download revision 7" }),
  ).toHaveAttribute(
    "href",
    revisionArtifactPath(draftId, nextRevision, "download"),
  );
  expect(screen.queryByTestId(`preview-${firstRevision}`)).toBeNull();
  expect(fetchMock.mock.calls.map(([url]) => url)).toEqual([
    revisionArtifactPath(draftId, firstRevision, "preview"),
    revisionArtifactPath(draftId, nextRevision, "preview"),
  ]);
  vi.unstubAllGlobals();
});

test("invalid artifact paths never fetch or offer a download", () => {
  const fetchMock = vi.fn();
  vi.stubGlobal("fetch", fetchMock);
  render(
    <ComposerPreview
      draftId={draftId}
      revisionId={firstRevision}
      revisionNumber={3}
      format="docx"
      previewUrl="https://attacker.invalid/preview"
    />,
  );
  expect(screen.getByRole("alert")).toHaveTextContent(
    "file URL does not match the selected revision.",
  );
  expect(
    screen.getByRole("button", { name: "Download revision 3" }),
  ).toBeDisabled();
  expect(screen.queryByTestId(`preview-${firstRevision}`)).toBeNull();
  expect(
    screen.queryByRole("link", { name: "Download revision 3" }),
  ).toBeNull();
  expect(screen.queryByRole("link")).toBeNull();
  expect(fetchMock).not.toHaveBeenCalled();
  vi.unstubAllGlobals();
});

test("only the current Office preview fetch reports HTTP 401", async () => {
  const onUnauthorized = vi.fn();
  const fetchMock = vi
    .fn()
    .mockResolvedValueOnce(new Response("expired", { status: 401 }))
    .mockResolvedValueOnce(new Response("forbidden", { status: 403 }));
  vi.stubGlobal("fetch", fetchMock);
  const { rerender } = render(
    <ComposerPreview
      draftId={draftId}
      revisionId={firstRevision}
      revisionNumber={3}
      format="docx"
      onUnauthorized={onUnauthorized}
    />,
  );
  const first = (await screen.findByTestId(
    `preview-${firstRevision}`,
  )) as HTMLIFrameElement;
  fireEvent(
    window,
    new MessageEvent("message", {
      origin: "null",
      source: first.contentWindow,
      data: { type: "composer-preview-ready" },
    }),
  );
  await waitFor(() => expect(onUnauthorized).toHaveBeenCalledTimes(1));
  expect(screen.getByRole("alert")).toHaveTextContent("unavailable");

  rerender(
    <ComposerPreview
      draftId={draftId}
      revisionId={nextRevision}
      revisionNumber={7}
      format="docx"
      onUnauthorized={onUnauthorized}
    />,
  );
  const second = (await screen.findByTestId(
    `preview-${nextRevision}`,
  )) as HTMLIFrameElement;
  fireEvent(
    window,
    new MessageEvent("message", {
      origin: "null",
      source: second.contentWindow,
      data: { type: "composer-preview-ready" },
    }),
  );
  await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(2));
  expect(onUnauthorized).toHaveBeenCalledTimes(1);
  vi.unstubAllGlobals();
});

test.each([
  { selection: "revision", draft: draftId, revision: nextRevision },
  { selection: "draft", draft: nextDraft, revision: firstRevision },
])(
  "an outdated Office 401 cannot expire a newer $selection",
  async ({ draft, revision }) => {
    const onUnauthorized = vi.fn();
    let finishFetch!: (response: Response) => void;
    vi.stubGlobal(
      "fetch",
      vi.fn(
        () =>
          new Promise<Response>((resolve) => {
            finishFetch = resolve;
          }),
      ),
    );
    const { rerender } = render(
      <ComposerPreview
        draftId={draftId}
        revisionId={firstRevision}
        revisionNumber={3}
        format="docx"
        onUnauthorized={onUnauthorized}
      />,
    );
    const first = (await screen.findByTestId(
      `preview-${firstRevision}`,
    )) as HTMLIFrameElement;
    fireEvent(
      window,
      new MessageEvent("message", {
        origin: "null",
        source: first.contentWindow,
        data: { type: "composer-preview-ready" },
      }),
    );
    await waitFor(() => expect(fetch).toHaveBeenCalledTimes(1));
    rerender(
      <ComposerPreview
        draftId={draft}
        revisionId={revision}
        revisionNumber={revision === firstRevision ? 3 : 7}
        format="docx"
        onUnauthorized={onUnauthorized}
      />,
    );
    await screen.findByTestId(`preview-${revision}`);
    finishFetch(new Response("expired", { status: 401 }));
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(onUnauthorized).not.toHaveBeenCalled();
    vi.unstubAllGlobals();
  },
);

test("download callback receives the displayed artifact while another revision loads", async () => {
  const onDownload = vi.fn();
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => officeResponse()),
  );
  const { rerender } = render(
    <ComposerPreview
      draftId={draftId}
      revisionId={firstRevision}
      revisionNumber={3}
      format="docx"
      onDownload={onDownload}
    />,
  );
  const toolbar = screen.getByRole("group", { name: "Preview controls" });
  const download = within(toolbar).getByRole("button", {
    name: "Download revision 3",
  });
  fireEvent.click(download);
  expect(onDownload).toHaveBeenLastCalledWith(
    expect.objectContaining({
      draftId,
      revisionId: firstRevision,
      downloadUrl: revisionArtifactPath(draftId, firstRevision, "download"),
    }),
  );
  const zoomOut = within(toolbar).getByRole("button", { name: "Zoom out" });
  const zoomIn = within(toolbar).getByRole("button", { name: "Zoom in" });
  // Before a preview exists, zoom is natively disabled.
  expect(zoomOut).toBeDisabled();
  expect(zoomIn).toBeDisabled();
  expect(zoomOut).not.toHaveAttribute("aria-disabled");
  expect(zoomOut).toHaveClass("max-sm:min-h-10", "max-sm:min-w-10");
  expect(zoomIn).toHaveClass("max-sm:min-h-10", "max-sm:min-w-10");
  expect(download).toHaveClass(
    "tabular-nums",
    "max-sm:min-h-10",
    "sm:min-w-44",
  );
  // Below 360 px only "revision" is visually hidden; the name stays complete.
  expect(within(download).getByText("revision")).toHaveClass(
    "max-[359px]:sr-only",
  );
  expect(within(toolbar).getByText("—")).toHaveAttribute("aria-hidden", "true");
  expect(within(toolbar).getByText("—").parentElement).toHaveClass(
    "text-muted",
  );
  expect(within(toolbar).getByText("Zoom unavailable")).toHaveClass("sr-only");
  expect(within(toolbar).queryByText(/%$/)).toBeNull();
  const frame = (await screen.findByTestId(
    `preview-${firstRevision}`,
  )) as HTMLIFrameElement;
  Object.defineProperty(frame, "clientWidth", { value: 432 });
  const post = vi.spyOn(frame.contentWindow!, "postMessage");
  fireEvent(
    window,
    new MessageEvent("message", {
      origin: "null",
      source: frame.contentWindow,
      data: { type: "composer-preview-ready" },
    }),
  );
  await waitFor(() =>
    expect(
      post.mock.calls.some(
        ([message]) => message.type === "composer-preview-render",
      ),
    ).toBe(true),
  );
  const renderMessage = post.mock.calls.find(
    ([message]) => message.type === "composer-preview-render",
  )![0];
  fireEvent(
    window,
    new MessageEvent("message", {
      origin: "null",
      source: frame.contentWindow,
      data: {
        ...renderMessage,
        type: "composer-preview-result",
        status: "ready",
        pageWidthPx: 800,
      },
    }),
  );
  expect(await within(toolbar).findByText("50%")).toBeVisible();
  expect(within(toolbar).queryByText("—")).toBeNull();
  expect(
    within(toolbar).getByRole("button", { name: "Download revision 3" }),
  ).toBe(download);
  expect(screen.queryByText(/^Showing /)).toBeNull();
  expect(within(toolbar).getByText("50%")).not.toHaveClass("text-muted");
  // The fitted 50% is the lower bound; the button stays focusable there.
  expect(zoomOut).toBeEnabled();
  expect(zoomOut).toHaveAttribute("aria-disabled", "true");
  fireEvent.click(zoomOut);
  expect(within(toolbar).getByText("50%")).toBeVisible();
  expect(zoomIn).not.toHaveAttribute("aria-disabled");
  fireEvent.click(zoomIn);
  expect(within(toolbar).getByText("75%")).toBeVisible();
  expect(zoomOut).not.toHaveAttribute("aria-disabled");
  rerender(
    <ComposerPreview
      draftId={draftId}
      revisionId={nextRevision}
      revisionNumber={7}
      format="docx"
      onDownload={onDownload}
    />,
  );
  const identity = await screen.findByText(
    "Showing DOCX revision 3. Revision 7 is selected.",
  );
  // The messages sit in a reserved one-line slot right under the toolbar.
  expect(toolbar.nextElementSibling).toBe(identity.parentElement);
  expect(identity.parentElement).toHaveClass("min-h-7");
  expect(identity.parentElement!.firstElementChild).toBe(identity);
  expect(identity).toHaveClass("text-muted");
  expect(identity.nextElementSibling).toHaveTextContent(
    "Preparing revision 7…",
  );
  fireEvent.click(screen.getByRole("button", { name: "Download revision 3" }));
  expect(onDownload).toHaveBeenLastCalledWith(
    expect.objectContaining({
      draftId,
      revisionId: firstRevision,
      downloadUrl: revisionArtifactPath(draftId, firstRevision, "download"),
    }),
  );
  expect(
    screen.queryByRole("button", {
      name: "Download revision 7",
    }),
  ).toBeNull();
  const next = (await screen.findByTestId(
    `preview-${nextRevision}`,
  )) as HTMLIFrameElement;
  const nextPost = vi.spyOn(next.contentWindow!, "postMessage");
  fireEvent(
    window,
    new MessageEvent("message", {
      origin: "null",
      source: next.contentWindow,
      data: { type: "composer-preview-ready" },
    }),
  );
  await waitFor(() =>
    expect(nextPost).toHaveBeenCalledWith(
      expect.objectContaining({ type: "composer-preview-render", zoom: 0.75 }),
      "*",
      expect.any(Array),
    ),
  );
  vi.unstubAllGlobals();
});

test("a child render failure removes only the pending frame", async () => {
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => officeResponse()),
  );
  render(
    <ComposerPreview
      draftId={draftId}
      revisionId={firstRevision}
      revisionNumber={3}
      format="docx"
    />,
  );
  const frame = (await screen.findByTestId(
    `preview-${firstRevision}`,
  )) as HTMLIFrameElement;
  const post = vi.spyOn(frame.contentWindow!, "postMessage");
  fireEvent(
    window,
    new MessageEvent("message", {
      origin: "null",
      source: frame.contentWindow,
      data: { type: "composer-preview-ready" },
    }),
  );
  await waitFor(() =>
    expect(
      post.mock.calls.some(
        ([message]) => message.type === "composer-preview-render",
      ),
    ).toBe(true),
  );
  const renderMessage = post.mock.calls.find(
    ([message]) => message.type === "composer-preview-render",
  )![0];
  fireEvent(
    window,
    new MessageEvent("message", {
      origin: "null",
      source: frame.contentWindow,
      data: {
        ...renderMessage,
        type: "composer-preview-result",
        status: "error",
      },
    }),
  );
  await waitFor(() =>
    expect(screen.getByRole("alert")).toHaveTextContent(
      "cannot be shown safely",
    ),
  );
  expect(screen.queryByTestId(`preview-${firstRevision}`)).toBeNull();
  expect(
    screen.getByRole("link", {
      name: "Download revision 3",
    }),
  ).toHaveAttribute(
    "href",
    revisionArtifactPath(draftId, firstRevision, "download"),
  );
  vi.unstubAllGlobals();
});

test("failed revision replacement retains the displayed revision's download", async () => {
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => officeResponse()),
  );
  const { rerender } = render(
    <ComposerPreview
      draftId={draftId}
      revisionId={firstRevision}
      revisionNumber={3}
      format="docx"
    />,
  );
  const first = (await screen.findByTestId(
    `preview-${firstRevision}`,
  )) as HTMLIFrameElement;
  const firstPost = vi.spyOn(first.contentWindow!, "postMessage");
  fireEvent(
    window,
    new MessageEvent("message", {
      origin: "null",
      source: first.contentWindow,
      data: { type: "composer-preview-ready" },
    }),
  );
  await waitFor(() =>
    expect(
      firstPost.mock.calls.some(
        ([message]) => message.type === "composer-preview-render",
      ),
    ).toBe(true),
  );
  const firstRender = firstPost.mock.calls.find(
    ([message]) => message.type === "composer-preview-render",
  )![0];
  fireEvent(
    window,
    new MessageEvent("message", {
      origin: "null",
      source: first.contentWindow,
      data: {
        ...firstRender,
        type: "composer-preview-result",
        status: "ready",
      },
    }),
  );
  await waitFor(() => expect(first).toHaveAttribute("aria-hidden", "false"));

  rerender(
    <ComposerPreview
      draftId={draftId}
      revisionId={nextRevision}
      revisionNumber={7}
      format="docx"
    />,
  );
  const second = (await screen.findByTestId(
    `preview-${nextRevision}`,
  )) as HTMLIFrameElement;
  const secondPost = vi.spyOn(second.contentWindow!, "postMessage");
  fireEvent(
    window,
    new MessageEvent("message", {
      origin: "null",
      source: second.contentWindow,
      data: { type: "composer-preview-ready" },
    }),
  );
  await waitFor(() =>
    expect(
      secondPost.mock.calls.some(
        ([message]) => message.type === "composer-preview-render",
      ),
    ).toBe(true),
  );
  const secondRender = secondPost.mock.calls.find(
    ([message]) => message.type === "composer-preview-render",
  )![0];
  fireEvent(
    window,
    new MessageEvent("message", {
      origin: "null",
      source: second.contentWindow,
      data: {
        ...secondRender,
        type: "composer-preview-result",
        status: "error",
      },
    }),
  );
  await waitFor(() =>
    expect(screen.queryByTestId(`preview-${nextRevision}`)).toBeNull(),
  );
  expect(first).toHaveAttribute("aria-hidden", "false");
  expect(
    screen.getByRole("link", { name: "Download revision 3" }),
  ).toHaveAttribute(
    "href",
    revisionArtifactPath(draftId, firstRevision, "download"),
  );
  expect(
    screen.queryByRole("link", {
      name: "Download revision 7",
    }),
  ).toBeNull();
  vi.unstubAllGlobals();
});

test("zoom and position messages apply only to the active Office frame", async () => {
  vi.stubGlobal(
    "fetch",
    vi.fn(async () =>
      officeResponse(
        undefined,
        "application/vnd.openxmlformats-officedocument.presentationml.presentation",
      ),
    ),
  );
  render(
    <ComposerPreview
      draftId={draftId}
      revisionId={firstRevision}
      revisionNumber={3}
      format="pptx"
    />,
  );
  const frame = (await screen.findByTestId(
    `preview-${firstRevision}`,
  )) as HTMLIFrameElement;
  const post = vi.spyOn(frame.contentWindow!, "postMessage");
  fireEvent(
    window,
    new MessageEvent("message", {
      origin: "null",
      source: frame.contentWindow,
      data: { type: "composer-preview-ready" },
    }),
  );
  await waitFor(() =>
    expect(
      post.mock.calls.some(
        ([message]) => message.type === "composer-preview-render",
      ),
    ).toBe(true),
  );
  const renderMessage = post.mock.calls.find(
    ([message]) => message.type === "composer-preview-render",
  )![0];
  fireEvent(
    window,
    new MessageEvent("message", {
      origin: "null",
      source: frame.contentWindow,
      data: {
        ...renderMessage,
        type: "composer-preview-result",
        status: "ready",
      },
    }),
  );
  await waitFor(() => expect(frame).toHaveAttribute("aria-hidden", "false"));
  fireEvent.click(screen.getByRole("button", { name: "Zoom in" }));
  expect(screen.getByText("125%")).toBeInTheDocument();
  expect(
    post.mock.calls.some(
      ([message]) =>
        message.type === "composer-preview-zoom" && message.zoom === 1.25,
    ),
  ).toBe(true);
  const zoomIn = screen.getByRole("button", { name: "Zoom in" });
  const zoomOut = screen.getByRole("button", { name: "Zoom out" });
  const user = userEvent.setup();
  // Keyboard users keep focus on each button when it reaches its bound.
  zoomIn.focus();
  for (const expected of ["150%", "175%", "200%"]) {
    expect(zoomIn).not.toHaveAttribute("aria-disabled");
    await user.keyboard("{Enter}");
    expect(screen.getByText(expected)).toBeInTheDocument();
  }
  expect(zoomIn).toHaveAttribute("aria-disabled", "true");
  expect(zoomIn).toHaveFocus();
  await user.keyboard("{Enter}");
  expect(screen.getByText("200%")).toBeInTheDocument();
  expect(zoomIn).toHaveFocus();
  const download = screen.getByRole("link", { name: "Download revision 3" });
  await user.tab();
  expect(download).toHaveFocus();
  await user.tab({ shift: true });
  await user.tab({ shift: true });
  expect(zoomOut).toHaveFocus();
  for (const expected of ["175%", "150%", "125%", "100%", "75%", "50%"]) {
    expect(zoomOut).not.toHaveAttribute("aria-disabled");
    await user.keyboard("{Enter}");
    expect(screen.getByText(expected)).toBeInTheDocument();
  }
  expect(zoomOut).toHaveAttribute("aria-disabled", "true");
  expect(zoomOut).toHaveFocus();
  await user.keyboard("{Enter}");
  expect(screen.getByText("50%")).toBeInTheDocument();
  expect(zoomOut).toHaveFocus();
  await user.tab();
  expect(zoomIn).toHaveFocus();
  expect(zoomIn).not.toHaveAttribute("aria-disabled");
  fireEvent.click(zoomIn);
  fireEvent.click(zoomIn);
  fireEvent.click(zoomIn);
  expect(screen.getByText("125%")).toBeInTheDocument();
  fireEvent(
    window,
    new MessageEvent("message", {
      origin: "null",
      source: frame.contentWindow,
      data: {
        ...renderMessage,
        token: "forged",
        type: "composer-preview-runtime-error",
      },
    }),
  );
  expect(screen.queryByRole("alert")).toBeNull();
  fireEvent(
    window,
    new MessageEvent("message", {
      origin: "null",
      source: frame.contentWindow,
      data: { ...renderMessage, type: "composer-preview-runtime-error" },
    }),
  );
  expect(screen.getByRole("alert")).toHaveTextContent("cannot be shown safely");
  vi.unstubAllGlobals();
});
