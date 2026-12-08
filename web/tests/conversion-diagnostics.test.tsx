import { render, screen, within } from "@testing-library/react";
import type { ConversionResponse } from "../src/api/generated/types.gen";
import { JobCard } from "../src/conversion/job-card";
import { formatDiagnostic } from "../src/conversion/warnings";

test.each([
  [
    "[markdown_image at 1:1] Missing local image 'missing.png'.",
    {
      text: "Missing local image 'missing.png' at line 1, column 1.",
      code: "markdown_image",
      line: 1,
      column: 1,
    },
  ],
  [
    "[markdown_image at 2] Missing local image.",
    {
      text: "Missing local image at line 2.",
      code: "markdown_image",
      line: 2,
    },
  ],
  [
    "Missing local image. [markdown_image at 3]",
    {
      text: "Missing local image at line 3.",
      code: "markdown_image",
      line: 3,
    },
  ],
  [
    "Markdown input contains raw HTML. [html_active_markup at 5:1]",
    {
      text: "Markdown input contains raw HTML at line 5, column 1.",
      code: "html_active_markup",
      line: 5,
      column: 1,
    },
  ],
  [
    "[limit_exceeded] Template exceeds configured limits.",
    { text: "Template exceeds configured limits.", code: "limit_exceeded" },
  ],
  [
    "Result rejected. [invalid_output]",
    { text: "Result rejected.", code: "invalid_output" },
  ],
  [
    "[validation] Input failed. [file_invalid at 2:19]",
    {
      text: "Input failed at line 2, column 19.",
      code: "file_invalid",
      line: 2,
      column: 19,
    },
  ],
  ["Review [the code] in context.", { text: "Review [the code] in context." }],
])("formats the diagnostic in %s", (message, result) => {
  expect(formatDiagnostic(message)).toEqual(result);
});

test.each(["docx", "pptx"] as const)(
  "%s conversion alerts omit raw codes",
  (output) => {
    const job = {
      output,
      state: "failed",
      error_message: "[invalid_package] The uploaded ZIP file is invalid.",
    } as ConversionResponse;
    render(
      <JobCard
        job={job}
        cancelling={false}
        onCancel={() => {}}
        onDownload={() => {}}
      />,
    );
    const alert = screen.getByRole("alert");
    expect(
      within(alert).getByText("The uploaded ZIP file is invalid."),
    ).toBeVisible();
    expect(alert).not.toHaveTextContent("invalid_package");
  },
);

test.each([
  {
    code: "template_integrity",
    error: "[limit_exceeded at 2] Template exceeds configured limits.",
    message: "Template exceeds configured limits at line 2.",
    guidance: "Choose another template or ask its owner to update it.",
  },
  {
    code: "validation",
    error: "Markdown image is missing or unapproved. Reference: 'absent.png'.",
    location: " [markdown_image at 1:1]",
    message:
      "Markdown image is missing or unapproved at line 1, column 1. Reference: 'absent.png'.",
    guidance: "Attach the folder or a ZIP containing the image.",
  },
])(
  "a $code failure separates its guidance from the located diagnostic",
  ({ code, error, location = "", message, guidance }) => {
    render(
      <JobCard
        job={
          {
            output: "docx",
            state: "failed",
            error_code: code,
            error_message: `${error} ${guidance}${location}`,
          } as ConversionResponse
        }
        cancelling={false}
        onCancel={() => {}}
        onDownload={() => {}}
      />,
    );
    const alert = within(screen.getByRole("alert"));
    expect(alert.getByText(message, { selector: "p" })).toHaveClass(
      "font-medium",
      "text-danger",
    );
    expect(alert.getByText(guidance, { selector: "p" })).toHaveClass(
      "text-ink",
    );
  },
);
