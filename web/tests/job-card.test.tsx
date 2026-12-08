import { fireEvent, render, screen } from "@testing-library/react";
import type { ConversionResponse } from "../src/api/generated/types.gen";
import { JobCard } from "../src/conversion/job-card";

const job = {
  source_filename: "report.md",
  output: "pdf",
  progress: 27,
  step: "pdf",
  error_message: "This ZIP archive is malformed.",
} as ConversionResponse;

test.each([
  ["queued", true, false],
  ["running", true, false],
  ["succeeded", false, true],
  ["failed", false, false],
  ["cancelled", false, false],
  ["expired", false, false],
] as const)(
  "shows the correct controls for %s",
  (state, progress, download) => {
    const onCancel = vi.fn();
    const onDownload = vi.fn();
    render(
      <JobCard
        cancelling={false}
        job={{ ...job, state }}
        onCancel={onCancel}
        onDownload={onDownload}
      />,
    );
    expect(screen.getByText(state)).toBeVisible();
    expect(Boolean(screen.queryByRole("progressbar"))).toBe(progress);
    if (state === "queued")
      expect(screen.getByRole("progressbar")).not.toHaveAttribute("value");
    if (state === "running")
      expect(screen.getByRole("progressbar")).toHaveValue(27);
    const cancel = screen.queryByRole("button", { name: "Cancel conversion" });
    expect(Boolean(cancel)).toBe(progress);
    if (cancel) {
      fireEvent.click(cancel);
      expect(onCancel).toHaveBeenCalledOnce();
    }
    const button = screen.queryByRole("button", { name: "Download .pdf" });
    expect(Boolean(button)).toBe(download);
    if (button) {
      fireEvent.click(button);
      expect(onDownload).toHaveBeenCalledOnce();
    }
    if (state === "failed")
      expect(screen.getByRole("alert")).toHaveTextContent(job.error_message!);
  },
);

test("preserves image warnings and displays a ZIP download for a combined result", () => {
  const warning =
    "[image_resize] Image 'diagram.png' resized from 2600×1000 to 2000×769.";
  render(
    <JobCard
      cancelling={false}
      job={{ ...job, output: "both", state: "succeeded", warnings: [warning] }}
      onCancel={vi.fn()}
      onDownload={vi.fn()}
    />,
  );
  expect(
    screen.getByText(
      "diagram.png was resized from 2600 × 1000 to 2000 × 769 px.",
    ),
  ).toHaveAttribute("title", "image_resize");
  expect(screen.queryByRole("list")).toBeNull();
  expect(screen.getByRole("button", { name: "Download .zip" })).toBeVisible();
});

test("submitting has one live status and hides the previous result", () => {
  render(
    <JobCard
      cancelling={false}
      job={{ ...job, state: "succeeded" }}
      submittingFilename="next.md"
      onCancel={vi.fn()}
      onDownload={vi.fn()}
    />,
  );
  expect(screen.getByText("Submitting…").parentElement).toHaveAttribute(
    "aria-live",
    "polite",
  );
  expect(screen.getByText("next.md")).toHaveAttribute("title", "next.md");
  expect(screen.queryByText("report.md")).toBeNull();
  expect(screen.queryByRole("button", { name: /Download/ })).toBeNull();
  expect(screen.queryByRole("progressbar")).toBeNull();
});

test("combines multiple warnings in a list and suppresses slide hints shown in the outline", () => {
  render(
    <JobCard
      cancelling={false}
      job={{
        ...job,
        state: "succeeded",
        warnings: [
          "[slide_layout] Long slide",
          "[slide_layout] Another long slide",
          "archive_unused_images: Unreferenced images were skipped.",
          "Check the document headings.",
        ],
      }}
      hideSlideLayout
      onCancel={vi.fn()}
      onDownload={vi.fn()}
    />,
  );
  expect(screen.getAllByRole("listitem")).toHaveLength(2);
  expect(screen.getByText("Unreferenced images were skipped.")).toHaveAttribute(
    "title",
    "archive_unused_images",
  );
  expect(screen.queryByText(/slide overflow/)).toBeNull();
});

test("constrains a long filename and preserves its full value and download", () => {
  const filename =
    "quarterly-report-for-all-offices-and-international-partners.md";
  render(
    <JobCard
      cancelling={false}
      job={{ ...job, source_filename: filename, state: "succeeded" }}
      onCancel={vi.fn()}
      onDownload={vi.fn()}
    />,
  );
  const source = screen.getByText(filename);
  expect(source).toHaveClass("min-w-0", "max-lg:wrap-anywhere", "lg:truncate");
  expect(source).toHaveAttribute("title", filename);
  expect(source.closest("[aria-live]")).toHaveClass(
    "grid-cols-[minmax(0,1fr)]",
  );
  expect(screen.getByRole("button", { name: "Download .pdf" })).toBeVisible();
});

test("uses recovery instructions for a source integrity failure", () => {
  render(
    <JobCard
      cancelling={false}
      job={{ ...job, error_code: "source_integrity", state: "failed" }}
      onCancel={vi.fn()}
      onDownload={vi.fn()}
    />,
  );
  expect(screen.getByText("Couldn't verify the uploaded file.")).toHaveClass(
    "font-medium",
    "text-danger",
  );
  expect(screen.getByText("Choose it again and retry.")).toHaveClass(
    "text-ink",
  );
  expect(screen.queryByRole("progressbar")).toBeNull();
});
