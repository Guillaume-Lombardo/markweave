import { Button } from "../../components/primitives";
import { ConversionWarnings, slideLayoutHint } from "./warnings";
import type {
  PresentationDialect,
  PresentationPlanResponse,
} from "../api/generated/types.gen";
import type { ConversionController, ConversionState } from "./controller";

export function PresentationControls({
  controller,
  state,
}: {
  controller: ConversionController;
  state: ConversionState;
}) {
  return (
    <div className="grid gap-5">
      <label className="grid gap-2">
        Markdown format
        <select
          value={state.dialect}
          onChange={(event) =>
            controller.setPresentationOptions(
              event.target.value as PresentationDialect,
              state.slideLevel,
            )
          }
        >
          <option value="auto">Detect Markdown or Marp</option>
          <option value="markdown">Markdown</option>
          <option value="marp">Marp</option>
        </select>
      </label>
      <label className="grid gap-2">
        Slide heading level
        <select
          value={state.slideLevel}
          onChange={(event) =>
            controller.setPresentationOptions(
              state.dialect,
              Number(event.target.value),
            )
          }
        >
          {[1, 2, 3, 4, 5, 6].map((level) => (
            <option key={level} value={level}>
              {"#".repeat(level)}
            </option>
          ))}
        </select>
      </label>
    </div>
  );
}

export function PresentationPreview({
  controller,
  outlineId,
  state,
}: {
  controller: ConversionController;
  outlineId: string;
  state: ConversionState;
}) {
  return (
    <>
      <Button
        aria-controls={outlineId}
        type="button"
        className="mt-2 min-[375px]:absolute min-[375px]:top-0 min-[375px]:right-0 min-[375px]:mt-0"
        disabled={state.planning}
        onClick={() => void controller.preview()}
      >
        {state.planning ? "Preparing outline…" : "Preview slide outline"}
      </Button>
      {state.planConfirmation && (
        <div className="mt-2 grid justify-items-start gap-2" role="status">
          <p>{state.planConfirmation}</p>
          <Button
            aria-controls={outlineId}
            type="button"
            onClick={() => void controller.preview(true)}
          >
            Confirm large upload for preview
          </Button>
        </div>
      )}
    </>
  );
}

export function PresentationOutline({
  plan,
}: {
  plan: PresentationPlanResponse;
}) {
  return (
    <section aria-live="polite" className="ui-card grid gap-2 p-4">
      <h2>Slide outline</h2>
      <ol className="-mx-4 max-h-64 list-inside list-decimal divide-y divide-line overflow-auto border-y border-line tabular-nums marker:text-muted [&>li]:px-4 [&>li]:py-2">
        {plan.titles.map((title, index) => (
          <li className="wrap-anywhere" key={index}>
            {title}
          </li>
        ))}
      </ol>
      <p
        className="text-sm text-muted"
        title={
          plan.warnings.some((warning) => warning.startsWith("[slide_layout]"))
            ? "slide_layout"
            : undefined
        }
      >
        {slideLayoutHint}
      </p>
      <ConversionWarnings
        label="Presentation warnings"
        warnings={plan.warnings}
        hideSlideLayout
      />
    </section>
  );
}
