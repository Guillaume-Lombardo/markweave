"use client";

import { withBasePath } from "../../base-path";
import { Button } from "../../../components/primitives";

import { useEffect, useLayoutEffect, useRef, useState } from "react";
import {
  assertRevisionUrl,
  DEFAULT_PREVIEW_MAX_BYTES,
  readBoundedResponse,
  revisionArtifactPath,
  verifySha256,
} from "./bytes";
import { PdfPreview } from "./pdf-preview";
import { docxFit } from "./docx-fit";

type PreviewFormat = "docx" | "pptx" | "pdf";
export type ActivePreviewRevision = {
  draftId: string;
  revisionId: string;
  revisionNumber: number;
  format: PreviewFormat;
  downloadUrl: string;
};
type PreviewArtifact = ActivePreviewRevision & {
  requestKey: string;
  previewUrl: string;
  previewSha256?: string;
  maxBytes: number;
};
type OfficeFrame = {
  token: string;
  draftId: string;
  revisionId: string;
  revisionNumber: number;
  format: "docx" | "pptx";
  previewUrl: string;
  downloadUrl: string;
  previewSha256?: string;
};

type PreviewFailure = {
  draftId: string;
  revisionNumber: number;
  reason: string;
};
const unsafePreview = "document cannot be shown safely in the native preview.";

export interface ComposerPreviewProps {
  draftId: string;
  revisionId: string;
  revisionNumber: number;
  format: PreviewFormat;
  previewUrl?: string;
  downloadUrl?: string;
  previewSha256?: string;
  maxBytes?: number;
  maxSerializedMarkupBytes?: number;
  className?: string;
  onActiveRevisionChange?: (active: ActivePreviewRevision | null) => void;
  onUnauthorized?: () => void;
  onDownload?: (artifact: ActivePreviewRevision) => void | Promise<void>;
}

const MIME: Record<"docx" | "pptx", string> = {
  docx: "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
  pptx: "application/vnd.openxmlformats-officedocument.presentationml.presentation",
};

export function ComposerPreview({
  draftId,
  revisionId,
  revisionNumber,
  format,
  previewUrl,
  downloadUrl,
  previewSha256,
  maxBytes = DEFAULT_PREVIEW_MAX_BYTES,
  maxSerializedMarkupBytes,
  className,
  onActiveRevisionChange,
  onUnauthorized,
  onDownload,
}: ComposerPreviewProps) {
  const [frames, setFrames] = useState<OfficeFrame[]>([]);
  const [activeToken, setActiveToken] = useState<string | null>(null);
  const [error, setError] = useState<PreviewFailure | null>(null);
  const [loading, setLoading] = useState(false);
  const [manualZoom, setManualZoom] = useState<number>();
  const [fittedZoom, setFittedZoom] = useState(1);
  const [activeArtifact, setActiveArtifact] = useState<PreviewArtifact | null>(
    null,
  );
  const activeForDraft =
    activeArtifact?.draftId === draftId ? activeArtifact : null;
  const activeRef = useRef<string | null>(null);
  const pendingRef = useRef<OfficeFrame | null>(null);
  const controllers = useRef(new Map<string, AbortController>());
  const started = useRef(new Set<string>());
  const frameElements = useRef(new Map<string, HTMLIFrameElement>());
  const activeChangeRef = useRef(onActiveRevisionChange);
  const unauthorizedRef = useRef(onUnauthorized);
  const reportedActiveRef = useRef<ActivePreviewRevision | null>(null);
  const position = useRef(0);
  const manualZoomRef = useRef<number | undefined>(undefined);
  useEffect(() => {
    activeChangeRef.current = onActiveRevisionChange;
  }, [onActiveRevisionChange]);
  useEffect(() => {
    if (activeForDraft) {
      const active = {
        draftId: activeForDraft.draftId,
        revisionId: activeForDraft.revisionId,
        revisionNumber: activeForDraft.revisionNumber,
        format: activeForDraft.format,
        downloadUrl: activeForDraft.downloadUrl,
      };
      reportedActiveRef.current = active;
      activeChangeRef.current?.(active);
    } else if (reportedActiveRef.current) {
      reportedActiveRef.current = null;
      activeChangeRef.current?.(null);
    }
  }, [activeForDraft]);
  useEffect(
    () => () => {
      if (reportedActiveRef.current) {
        reportedActiveRef.current = null;
        activeChangeRef.current?.(null);
      }
    },
    [],
  );

  let expectedPreview = "";
  let expectedDownload = "";
  let pathError: string | null = null;
  try {
    expectedPreview = assertRevisionUrl(
      previewUrl ?? revisionArtifactPath(draftId, revisionId, "preview"),
      revisionArtifactPath(draftId, revisionId, "preview"),
    );
    expectedDownload = assertRevisionUrl(
      downloadUrl ?? revisionArtifactPath(draftId, revisionId, "download"),
      revisionArtifactPath(draftId, revisionId, "download"),
    );
  } catch (caught) {
    pathError = caught instanceof Error ? caught.message : "invalid revision.";
  }

  const requestKey = `${draftId}:${revisionId}:${format}:${expectedPreview}:${expectedDownload}:${previewSha256 ?? ""}:${maxSerializedMarkupBytes ?? "default"}`;
  const requestKeyRef = useRef(requestKey);
  useLayoutEffect(() => {
    requestKeyRef.current = requestKey;
    unauthorizedRef.current = onUnauthorized;
  }, [requestKey, onUnauthorized]);
  const requested: PreviewArtifact = {
    draftId,
    revisionId,
    revisionNumber,
    format,
    requestKey,
    previewUrl: expectedPreview,
    downloadUrl: expectedDownload,
    previewSha256,
    maxBytes,
  };
  useEffect(() => {
    if (pathError) return;
    if (format === "pdf") {
      let cancelled = false;
      queueMicrotask(() => {
        if (!cancelled) {
          setLoading(true);
          setError(null);
        }
      });
      return () => {
        cancelled = true;
      };
    }
    const frame: OfficeFrame = {
      token: crypto.randomUUID(),
      draftId,
      revisionId,
      revisionNumber,
      format,
      previewUrl: expectedPreview,
      downloadUrl: expectedDownload,
      previewSha256,
    };
    pendingRef.current = frame;
    setFrames((current) => [
      ...current.filter(
        (item) => item.token === activeRef.current && item.draftId === draftId,
      ),
      frame,
    ]);
    setLoading(true);
    setError(null);
    const activeControllers = controllers.current;
    const activeStarted = started.current;
    return () => {
      activeControllers.get(frame.token)?.abort();
      activeControllers.delete(frame.token);
      activeStarted.delete(frame.token);
      if (pendingRef.current?.token === frame.token) pendingRef.current = null;
    };
    // Each request key represents one immutable revision artifact.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [requestKey]);

  useEffect(() => {
    const onMessage = (event: MessageEvent) => {
      if (event.origin !== "null") return;
      const data = event.data as Record<string, unknown> | null;
      if (!data || typeof data !== "object") return;
      const pending = pendingRef.current;
      const frame = pending && frameElements.current.get(pending.token);
      if (
        data.type === "composer-preview-ready" &&
        pending &&
        frame?.contentWindow === event.source &&
        !started.current.has(pending.token)
      ) {
        started.current.add(pending.token);
        const controller = new AbortController();
        controllers.current.set(pending.token, controller);
        void (async () => {
          try {
            const response = await fetch(pending.previewUrl, {
              cache: "no-store",
              credentials: "same-origin",
              signal: controller.signal,
            });
            if (
              response.status === 401 &&
              !controller.signal.aborted &&
              pendingRef.current?.token === pending.token &&
              requestKeyRef.current === requestKey
            )
              unauthorizedRef.current?.();
            const bytes = await readBoundedResponse(
              response,
              maxBytes,
              MIME[pending.format],
            );
            await verifySha256(bytes, pending.previewSha256);
            if (
              pendingRef.current?.token !== pending.token ||
              controller.signal.aborted
            )
              return;
            frame.contentWindow?.postMessage(
              {
                type: "composer-preview-render",
                token: pending.token,
                draftId: pending.draftId,
                revisionId: pending.revisionId,
                format: pending.format,
                bytes,
                maxSerializedMarkupBytes,
                zoom: manualZoomRef.current,
                position: position.current,
              },
              "*",
              [bytes],
            );
          } catch (caught) {
            if (
              controller.signal.aborted ||
              pendingRef.current?.token !== pending.token
            )
              return;
            setLoading(false);
            setError({
              draftId: pending.draftId,
              revisionNumber: pending.revisionNumber,
              reason:
                caught instanceof Error ? caught.message : "preview failed.",
            });
            setFrames((current) =>
              current.filter((item) => item.token !== pending.token),
            );
            pendingRef.current = null;
          }
        })();
        return;
      }
      const matching = [...frames].find(
        (item) =>
          frameElements.current.get(item.token)?.contentWindow === event.source,
      );
      if (
        !matching ||
        data.token !== matching.token ||
        data.draftId !== matching.draftId ||
        data.revisionId !== matching.revisionId
      )
        return;
      if (
        data.type === "composer-preview-position" &&
        matching.token === activeRef.current
      ) {
        if (typeof data.position === "number" && Number.isFinite(data.position))
          position.current = Math.max(0, data.position);
        return;
      }
      if (
        data.type === "composer-preview-runtime-error" &&
        matching.token === activeRef.current
      ) {
        setError({
          draftId: matching.draftId,
          revisionNumber: matching.revisionNumber,
          reason: unsafePreview,
        });
        return;
      }
      if (
        data.type !== "composer-preview-result" ||
        pendingRef.current?.token !== matching.token
      )
        return;
      setLoading(false);
      pendingRef.current = null;
      controllers.current.delete(matching.token);
      if (data.status === "ready") {
        if (matching.format === "docx") {
          setFittedZoom(
            docxFit(
              frameElements.current.get(matching.token)?.clientWidth ?? 0,
              data.pageWidthPx,
            ),
          );
        }
        activeRef.current = matching.token;
        setActiveToken(matching.token);
        setActiveArtifact({
          draftId: matching.draftId,
          revisionId: matching.revisionId,
          revisionNumber: matching.revisionNumber,
          format: matching.format,
          requestKey,
          previewUrl: matching.previewUrl,
          downloadUrl: matching.downloadUrl,
          previewSha256: matching.previewSha256,
          maxBytes,
        });
        setFrames([matching]);
        setError(null);
      } else {
        setFrames((current) =>
          current.filter((item) => item.token !== matching.token),
        );
        setError({
          draftId: matching.draftId,
          revisionNumber: matching.revisionNumber,
          reason: unsafePreview,
        });
      }
    };
    window.addEventListener("message", onMessage);
    return () => window.removeEventListener("message", onMessage);
  }, [frames, maxBytes, maxSerializedMarkupBytes, requestKey]);

  const automaticZoom = activeForDraft?.format === "docx" ? fittedZoom : 1;
  const zoom = manualZoom ?? automaticZoom;
  const minimumZoom = Math.min(0.5, automaticZoom);
  const zoomShown = activeForDraft !== null;
  // At a bound the button stays focusable (aria-disabled) so keyboard focus is not lost.
  const atMinimumZoom = zoomShown && zoom <= minimumZoom;
  const atMaximumZoom = zoomShown && zoom >= 2;
  const boundButton =
    "max-sm:min-h-10 max-sm:min-w-10 aria-disabled:cursor-default aria-disabled:opacity-60 aria-disabled:hover:bg-surface";
  const changeZoom = (next: number) => {
    const bounded = Math.min(2, Math.max(Math.min(minimumZoom, zoom), next));
    if (bounded === zoom) return;
    manualZoomRef.current = bounded;
    setManualZoom(bounded);
    for (const frame of frames) {
      frameElements.current.get(frame.token)?.contentWindow?.postMessage(
        {
          type: "composer-preview-zoom",
          token: frame.token,
          draftId: frame.draftId,
          revisionId: frame.revisionId,
          zoom: bounded,
        },
        "*",
      );
    }
  };

  const pdfSource =
    format === "pdf" && !pathError
      ? requested
      : activeForDraft?.format === "pdf"
        ? activeForDraft
        : null;
  const pdfVisible =
    activeForDraft?.format === "pdf" || (!activeForDraft && format === "pdf");
  const officeVisible =
    (activeForDraft !== null && activeForDraft.format !== "pdf") ||
    (!activeForDraft && format !== "pdf");
  const displayFormat = activeForDraft?.format ?? format;

  const onPdfReady = (key: string) => {
    if (format !== "pdf" || pathError || key !== requestKey) return;
    activeRef.current = null;
    setActiveToken(null);
    setFrames([]);
    setActiveArtifact(requested);
    setLoading(false);
    setError(null);
  };

  const onPdfError = (key: string, reason: string) => {
    if (format !== "pdf" || pathError || key !== requestKeyRef.current) return;
    setLoading(false);
    setError({ draftId, revisionNumber, reason });
  };

  const onPdfUnauthorized = (key: string) => {
    if (format !== "pdf" || pathError || key !== requestKey) return;
    if (requestKeyRef.current !== key) return;
    unauthorizedRef.current?.();
  };

  const failure = pathError
    ? { revisionNumber, reason: pathError }
    : error?.draftId === draftId
      ? error
      : null;
  const downloadable = activeForDraft ?? (pathError ? null : requested);

  return (
    <section
      className={`relative ${className ?? ""}`}
      aria-label="Revision preview"
    >
      <div
        role="group"
        aria-label="Preview controls"
        className="flex flex-wrap items-center justify-between gap-2 pb-3 sm:flex-nowrap"
      >
        <strong className="shrink-0 text-sm">
          {displayFormat.toUpperCase()} preview
        </strong>
        <div className="flex min-w-0 flex-wrap items-center gap-2 sm:flex-nowrap">
          <Button
            size="sm"
            type="button"
            className={boundButton}
            disabled={!zoomShown}
            aria-disabled={atMinimumZoom || undefined}
            onClick={() => !atMinimumZoom && changeZoom(zoom - 0.25)}
            aria-label="Zoom out"
          >
            −
          </Button>
          <span
            aria-live="polite"
            className={`w-12 shrink-0 self-center text-center tabular-nums ${zoomShown ? "" : "text-muted"}`}
          >
            {zoomShown ? (
              `${Math.round(zoom * 100)}%`
            ) : (
              <>
                <span aria-hidden="true">—</span>
                <span className="sr-only">Zoom unavailable</span>
              </>
            )}
          </span>
          <Button
            size="sm"
            type="button"
            className={boundButton}
            disabled={!zoomShown}
            aria-disabled={atMaximumZoom || undefined}
            onClick={() => !atMaximumZoom && changeZoom(zoom + 0.25)}
            aria-label="Zoom in"
          >
            +
          </Button>
          {/* A reserved width keeps the toolbar still as revision numbers grow. */}
          {onDownload || !downloadable ? (
            <Button
              size="sm"
              type="button"
              className="tabular-nums max-sm:min-h-10 sm:min-w-44"
              disabled={!downloadable}
              onClick={() => downloadable && void onDownload?.(downloadable)}
            >
              <span>
                Download <span className="max-[359px]:sr-only">revision</span>{" "}
                {downloadable?.revisionNumber ?? revisionNumber}
              </span>
            </Button>
          ) : (
            <a
              href={downloadable.downloadUrl}
              download
              className="inline-flex items-center tabular-nums underline max-sm:min-h-10"
            >
              <span>
                Download <span className="max-[359px]:sr-only">revision</span>{" "}
                {downloadable.revisionNumber}
              </span>
            </a>
          )}
        </div>
      </div>
      {/* Reserve one message line under a displayed preview to limit layout shift. */}
      <div className={activeForDraft ? "min-h-7" : undefined}>
        {/* Name the revisions only while the displayed one differs from the selection. */}
        <p aria-live="polite" className="mb-2 text-sm text-muted empty:mb-0">
          {activeForDraft && activeForDraft.revisionId !== revisionId
            ? `Showing ${activeForDraft.format.toUpperCase()} revision ${activeForDraft.revisionNumber}. Revision ${revisionNumber} is selected.`
            : null}
        </p>
        {failure ? (
          <p role="alert" className="mb-2 text-sm text-danger">
            Revision {failure.revisionNumber} can&apos;t be previewed:{" "}
            {failure.reason}
          </p>
        ) : loading ? (
          <p role="status" className="mb-2 text-sm text-muted">
            Preparing revision {revisionNumber}…
          </p>
        ) : null}
      </div>
      {pdfSource && (
        <div aria-hidden={!pdfVisible} className={pdfVisible ? "" : "hidden"}>
          <PdfPreview
            artifactUrl={pdfSource.previewUrl}
            downloadUrl={pdfSource.downloadUrl}
            maxBytes={pdfSource.maxBytes}
            revisionKey={pdfSource.requestKey}
            sha256={pdfSource.previewSha256}
            zoom={manualZoom ?? 1}
            onReady={onPdfReady}
            onError={onPdfError}
            onUnauthorized={onPdfUnauthorized}
          />
        </div>
      )}
      {/* Keep the pending Office frame at the preview width behind a displayed PDF. */}
      <div
        aria-hidden={!officeVisible}
        className={
          officeVisible
            ? "relative min-h-[34rem] overflow-hidden rounded-card border border-line bg-subtle"
            : "pointer-events-none invisible absolute inset-x-0 top-0 border border-transparent"
        }
      >
        {frames
          .filter((frame) => frame.draftId === draftId)
          .map((frame) => (
            <iframe
              key={frame.token}
              ref={(element) => {
                if (element) frameElements.current.set(frame.token, element);
                else frameElements.current.delete(frame.token);
              }}
              data-testid={`preview-${frame.revisionId}`}
              title={`${frame.format.toUpperCase()} revision preview`}
              src={withBasePath("/composer-preview")}
              sandbox="allow-scripts"
              aria-hidden={frame.token !== activeToken || !officeVisible}
              className={
                frame.token === activeToken
                  ? "relative h-[34rem] w-full border-0"
                  : "pointer-events-none invisible absolute inset-0 h-[34rem] w-full border-0"
              }
              onLoad={(event) =>
                event.currentTarget.contentWindow?.postMessage(
                  { type: "composer-preview-ping" },
                  "*",
                )
              }
            />
          ))}
      </div>
      {displayFormat === "docx" && (
        <p className="pt-2 text-xs/[16px] text-muted">
          Native Word preview shows explicit page breaks. Natural Word
          pagination, some lists, footnotes, and fonts may differ. Download the
          revision for final review.
        </p>
      )}
      {displayFormat === "pptx" && (
        <p className="pt-2 text-xs/[16px] text-muted">
          Native PowerPoint preview may differ for grouped shapes, unsupported
          effects, and fonts. Download the revision for final review.
        </p>
      )}
    </section>
  );
}
