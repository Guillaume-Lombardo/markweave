import { fireEvent, render, screen } from "@testing-library/react";
import { ConversionController } from "../src/conversion/controller";
import {
  PresentationControls,
  PresentationOutline,
  PresentationPreview,
} from "../src/conversion/presentation-controls";

test("presentation controls expose slide settings, outline and warnings", () => {
  const controller = new ConversionController(
    undefined,
    undefined,
    undefined,
    undefined,
    undefined,
    true,
  );
  const setOptions = vi.spyOn(controller, "setPresentationOptions");
  const preview = vi.spyOn(controller, "preview").mockResolvedValue();
  const { rerender } = render(
    <>
      <PresentationControls
        controller={controller}
        state={controller.snapshot()}
      />
      <PresentationPreview
        controller={controller}
        outlineId="test-outline"
        state={controller.snapshot()}
      />
    </>,
  );
  fireEvent.change(screen.getByLabelText("Markdown format"), {
    target: { value: "marp" },
  });
  expect(setOptions).toHaveBeenLastCalledWith("marp", 2);
  fireEvent.change(screen.getByLabelText("Slide heading level"), {
    target: { value: "3" },
  });
  expect(setOptions).toHaveBeenLastCalledWith("auto", 3);
  const trigger = screen.getByRole("button", { name: "Preview slide outline" });
  expect(trigger).toHaveAttribute("aria-controls", "test-outline");
  fireEvent.click(trigger);
  expect(preview).toHaveBeenCalledOnce();
  rerender(
    <PresentationPreview
      controller={controller}
      outlineId="test-outline"
      state={{ ...controller.snapshot(), planning: true }}
    />,
  );
  expect(
    screen.getByRole("button", { name: "Preparing outline…" }),
  ).toBeDisabled();
  rerender(
    <PresentationPreview
      controller={controller}
      outlineId="test-outline"
      state={{ ...controller.snapshot(), planConfirmation: "Large source." }}
    />,
  );
  fireEvent.click(
    screen.getByRole("button", { name: "Confirm large upload for preview" }),
  );
  expect(preview).toHaveBeenLastCalledWith(true);
  render(
    <PresentationOutline
      plan={{
        dialect: "marp",
        slide_level: 2,
        explicit_breaks: true,
        titles: ["First", "Second"],
        warnings: [
          "[slide_layout] Review layout",
          "[slide_layout] Review again",
        ],
      }}
    />,
  );
  expect(screen.getByText("First")).toBeVisible();
  expect(
    screen.getByText("Check slide overflow before presenting."),
  ).toHaveAttribute("title", "slide_layout");
});
