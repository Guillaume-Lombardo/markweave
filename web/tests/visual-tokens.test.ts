/** @vitest-environment node */
import { readFileSync } from "node:fs";

const css = readFileSync(
  new URL("../app/globals.css", import.meta.url),
  "utf8",
);

function luminance(color: string) {
  const [red, green, blue] = [1, 3, 5].map((index) => {
    const channel = Number.parseInt(color.slice(index, index + 2), 16) / 255;
    return channel <= 0.04045
      ? channel / 12.92
      : ((channel + 0.055) / 1.055) ** 2.4;
  });
  return 0.2126 * red! + 0.7152 * green! + 0.0722 * blue!;
}

test.each(
  [...css.matchAll(/:root\s*\{([^}]+)\}/g)].map(
    (match, index) => [index, match[1]!] as const,
  ),
)("theme %s meets AA text contrast", (_theme, source) => {
  const tokens = Object.fromEntries(
    [...source.matchAll(/--([\w-]+):\s*(#[\da-f]{6});/g)].map((match) => [
      match[1],
      match[2],
    ]),
  );
  const placeholder = css.match(
    /input::placeholder,\s*textarea::placeholder\s*\{\s*color:\s*var\(--([\w-]+)\);\s*opacity:\s*1;\s*\}/,
  );
  expect(
    placeholder,
    "opaque placeholder text on the control surface",
  ).not.toBeNull();
  tokens.placeholder = tokens[placeholder![1]!]!;
  const pairs = [
    ...["canvas", "surface", "subtle", "accent-wash"].flatMap((background) =>
      ["ink", "muted", "accent"].map((foreground) => [foreground, background]),
    ),
    ["accent-text", "accent"],
    ["accent-text", "accent-hover"],
    ["danger-text", "danger"],
    ["success", "success-wash"],
    ["warning", "warning-wash"],
    ["danger", "danger-wash"],
    ["placeholder", "surface"],
  ];
  for (const [foreground, background] of pairs) {
    const values = [
      luminance(tokens[foreground!]!),
      luminance(tokens[background!]!),
    ];
    expect(
      (Math.max(...values) + 0.05) / (Math.min(...values) + 0.05),
      `${foreground} on ${background}`,
    ).toBeGreaterThanOrEqual(4.5);
  }
  const control = luminance(tokens["control-line"]!);
  const surface = luminance(tokens.surface!);
  expect(
    (Math.max(control, surface) + 0.05) / (Math.min(control, surface) + 0.05),
    "control border on surface",
  ).toBeGreaterThanOrEqual(3);
});
