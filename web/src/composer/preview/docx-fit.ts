export function docxFit(frameWidth: number, pageWidthPx: unknown): number {
  const pageWidth =
    typeof pageWidthPx === "number" &&
    Number.isFinite(pageWidthPx) &&
    pageWidthPx > 0
      ? pageWidthPx
      : 816;
  return frameWidth > 32 ? Math.min(1, (frameWidth - 32) / pageWidth) : 1;
}
