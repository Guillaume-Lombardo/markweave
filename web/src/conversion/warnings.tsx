import { Alert } from "../../components/primitives";

export const slideLayoutHint = "Check slide overflow before presenting.";

export function formatDiagnostic(
  message: string,
  errorCode?: string | null,
): {
  text: string;
  code?: string;
  guidance?: string;
  line?: number;
  column?: number;
} {
  const leading = /^\[([a-z0-9_]+)(?: at (\d+)(?::(\d+))?)?\]\s*/.exec(message);
  const summary = message.slice(leading?.[0].length ?? 0);
  const trailing = /\[([a-z0-9_]+)(?: at (\d+)(?::(\d+))?)?\]$/.exec(summary);
  const code = trailing?.[1] ?? leading?.[1];
  const { message: reason, guidance } = splitFailureGuidance(
    summary.slice(0, trailing?.index).trimEnd(),
    errorCode,
    code,
  );
  const location = trailing?.[2] ? trailing : leading;
  if (!location?.[2]) return { text: reason, code, guidance };

  const line = Number(location[2]);
  const column = location[3] ? Number(location[3]) : undefined;
  const punctuation = /[.!?](?=\s|$)/.exec(reason);
  const end = punctuation?.index ?? reason.length;
  const details = reason.slice(end + 1);
  const position =
    column === undefined ? `line ${line}` : `line ${line}, column ${column}`;
  return {
    text: `${reason.slice(0, end)} at ${position}${punctuation?.[0] ?? "."}${details}`,
    code,
    guidance,
    line,
    column,
  };
}

const failureHints = new Map([
  [
    "template_integrity",
    [
      "Choose another template or ask its owner to update it.",
      "Retry later.",
      "Retry later or choose another template.",
    ],
  ],
  ["source_integrity", ["Choose it again and retry."]],
  ["markdown_image", ["Attach the folder or a ZIP containing the image."]],
]);

function splitFailureGuidance(
  text: string,
  errorCode: string | null | undefined,
  diagnosticCode: string | undefined,
) {
  const hints =
    failureHints.get(errorCode ?? "") ??
    failureHints.get(diagnosticCode ?? "") ??
    [];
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
