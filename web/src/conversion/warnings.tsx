import { Alert } from "../../components/primitives";

export const slideLayoutHint = "Check slide overflow before presenting.";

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
