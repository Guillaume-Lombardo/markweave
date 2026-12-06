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
  const warning = "Image diagram.png resized from 2600 × 1000 to 2000 × 769.";
  render(
    <JobCard
      cancelling={false}
      job={{ ...job, output: "both", state: "succeeded", warnings: [warning] }}
      onCancel={vi.fn()}
      onDownload={vi.fn()}
    />,
  );
  expect(screen.getByRole("alert")).toHaveTextContent(warning);
  expect(screen.getByRole("button", { name: "Download .zip" })).toBeVisible();
});
