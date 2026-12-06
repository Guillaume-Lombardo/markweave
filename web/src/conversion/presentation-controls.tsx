import { Button } from "../../components/primitives";
import type { PresentationDialect } from "../api/generated/types.gen";
import type { ConversionController, ConversionState } from "./controller";

export function PresentationControls({
  controller,
  state,
}: {
  controller: ConversionController;
  state: ConversionState;
}) {
  return (
    <div className="space-y-3">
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
      <Button
        type="button"
        disabled={state.planning}
        onClick={() => void controller.preview()}
      >
        {state.planning ? "Preparing outline…" : "Preview slide outline"}
      </Button>
      {state.planConfirmation && (
        <div role="status">
          <p>{state.planConfirmation}</p>
          <Button type="button" onClick={() => void controller.preview(true)}>
            Confirm large upload for preview
          </Button>
        </div>
      )}
      {state.plan && (
        <div aria-live="polite" className="space-y-2">
          <h3 className="font-semibold">Slide outline</h3>
          <ol className="list-inside list-decimal divide-y divide-line rounded-card border border-line [&>li]:p-2">
            {state.plan.titles.map((title, index) => (
              <li key={index}>{title}</li>
            ))}
          </ol>
          <p className="text-sm text-muted">
            Check slide overflow before presenting.
          </p>
          <ul aria-label="Presentation warnings">
            {state.plan.warnings.map((warning) => (
              <li key={warning}>{warning}</li>
            ))}
          </ul>
        </div>
      )}
    </div>
  );
}
