import { Alert } from "../../components/primitives";

export const slideLayoutHint = "Check slide overflow before presenting.";

export function formatDiagnostic(message: string): {
  text: string;
  code?: string;
  line?: number;
  column?: number;
} {
  const leading = /^\[([a-z0-9_]+)(?: at (\d+)(?::(\d+))?)?\]\s*/.exec(message);
  const summary = message.slice(leading?.[0].length ?? 0);
  const trailing = /\[([a-z0-9_]+)(?: at (\d+)(?::(\d+))?)?\]$/.exec(summary);
  const code = trailing?.[1] ?? leading?.[1];
  const text = summary.slice(0, trailing?.index).trimEnd();
  const location = trailing?.[2] ? trailing : leading;
  if (!location?.[2]) return { text, code };

  const line = Number(location[2]);
  const summaryAtLine = `${text.replace(/[.!?]$/, "")} at line ${line}`;
  if (!location[3]) return { text: `${summaryAtLine}.`, code, line };

  const column = Number(location[3]);
  return { text: `${summaryAtLine}, column ${column}.`, code, line, column };
}

export function splitFailureGuidance(
  text: string,
  code: string | null | undefined,
) {
  const hints =
    code === "template_integrity"
      ? [
          "Choose another template or ask its owner to update it.",
          "Retry later.",
          "Retry later or choose another template.",
        ]
      : code === "source_integrity"
        ? ["Choose it again and retry."]
        : [];
  const guidance = hints.find((hint) => text.endsWith(` ${hint}`));
  return {
    message: guidance ? text.slice(0, -guidance.length).trimEnd() : text,
    guidance,
  };
}

export function FailureAlert({
  message,
  guidance,
  code,
}: {
  message: string;
  guidance?: string;
  code?: string;
}) {
  return (
    <Alert tone="danger">
      <div className="grid gap-1">
        <p className="font-medium text-danger" title={code}>
          {message}
        </p>
        {guidance && <p className="text-ink">{guidance}</p>}
      </div>
    </Alert>
  );
}

export function formatWarning(warning: string): {
  code?: string;
  text: string;
} {
  const match =
    /^\[([^\]]+)\]\s*([\s\S]*)$/.exec(warning) ??
    /^([a-z][a-z0-9]*(?:_[a-z0-9]+)+(?: at \d+(?::\d+)?)?):\s+([\s\S]*)$/.exec(
      warning,
    );
  const code = match?.[1];
  const text = match?.[2] ?? warning;
  if (code === "slide_layout") return { code, text: slideLayoutHint };
  const resized =
    /^Image (['"])(.*)\1 resized from (\d+)\s*×\s*(\d+) to (\d+)\s*×\s*(\d+)\.$/.exec(
      text,
    );
  if (!resized) return { code, text };
  const [, , name, width, height, newWidth, newHeight] = resized;
  return {
    code,
    text: `${name} was resized from ${width} × ${height} to ${newWidth} × ${newHeight} px.`,
  };
}

export function ConversionWarnings({
  label,
  warnings,
  hideSlideLayout = false,
}: {
  label: string;
  warnings: string[];
  hideSlideLayout?: boolean;
}) {
  const items = warnings
    .map(formatWarning)
    .filter(
      ({ code }, index, all) =>
        code !== "slide_layout" ||
        (!hideSlideLayout &&
          all.findIndex((warning) => warning.code === code) === index),
    );
  if (!items.length) return null;
  return (
    <div aria-label={label} className="min-w-0 wrap-anywhere" role="group">
      <Alert tone="warning">
        {items.length === 1 ? (
          <p title={items[0]!.code}>{items[0]!.text}</p>
        ) : (
          <ul className="list-disc space-y-1 pl-4 text-sm">
            {items.map(({ code, text }, index) => (
              <li key={index} title={code}>
                {text}
              </li>
            ))}
          </ul>
        )}
      </Alert>
    </div>
  );
}
