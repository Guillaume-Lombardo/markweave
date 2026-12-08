import {
  Alert,
  Badge,
  Button,
  Card,
  Progress,
} from "../../components/primitives";
import type { ConversionResponse } from "../api/generated/types.gen";
import {
  ConversionWarnings,
  FailureAlert,
  splitFailureGuidance,
} from "./warnings";
import {
  isCancellable,
  statusPresentation,
  type ConversionState,
} from "./controller";

const tones = {
  succeeded: "success",
  failed: "danger",
  queued: "info",
  running: "info",
  cancelled: "info",
  expired: "info",
} as const;

export function StatusPill({
  state,
  compact = false,
}: {
  state: ConversionResponse["state"];
  compact?: boolean;
}) {
  const tone = tones[state as keyof typeof tones];
  return compact ? (
    <span
      className="inline-flex items-center gap-1.5 text-xs font-medium whitespace-nowrap text-muted"
      data-tone={tone}
    >
      <span className="size-1.5 rounded-full bg-current" aria-hidden="true" />
      <span className="capitalize">{state}</span>
    </span>
  ) : (
    <Badge tone={tone}>
      <span className="capitalize">{state}</span>
    </Badge>
  );
}

export function jobFilename(job: ConversionResponse): string {
  return job.source_filename || "Untitled document";
}

export function JobCard({
  job,
  cancelling,
  onCancel,
  onDownload,
  composerAction,
  submittingFilename,
  actionError,
  hideSlideLayout,
  selected = false,
}: {
  job?: ConversionResponse;
  cancelling: boolean;
  onCancel: () => void;
  onDownload: () => void;
  composerAction?: React.ReactNode;
  submittingFilename?: string;
  actionError?: ConversionState["actionError"];
  hideSlideLayout?: boolean;
  selected?: boolean;
}) {
  if (submittingFilename !== undefined) {
    return (
      <Card className="grid min-w-0 grid-cols-[minmax(0,1fr)] gap-3 p-4">
        <h2>Conversion status</h2>
        <div
          aria-live="polite"
          className="grid min-w-0 grid-cols-[minmax(0,1fr)] gap-2"
        >
          <span
            className="min-w-0 font-mono text-sm max-lg:wrap-anywhere lg:truncate"
            title={submittingFilename}
          >
            {submittingFilename}
          </span>
          <p className="text-sm text-muted">Submitting…</p>
        </div>
      </Card>
    );
  }
  const inProgress = job?.state === "queued" || job?.state === "running";
  const failed = job && ["failed", "cancelled", "expired"].includes(job.state);
  return (
    <Card className="grid min-w-0 grid-cols-[minmax(0,1fr)] gap-3 p-4">
      <h2>{selected && job ? "Selected conversion" : "Conversion status"}</h2>
      <div
        aria-live="polite"
        className="grid min-w-0 grid-cols-[minmax(0,1fr)] gap-2"
      >
        {job ? (
          <>
            <div className="grid grid-cols-[minmax(0,1fr)_auto] items-center gap-2">
              <span
                className="min-w-0 font-mono text-sm max-lg:wrap-anywhere lg:truncate"
                title={jobFilename(job)}
              >
                {jobFilename(job)}
              </span>
              <StatusPill state={job.state} />
            </div>
            {failed &&
              (job.state === "failed" ? (
                <FailureAlert
                  {...splitFailureGuidance(
                    statusPresentation(job),
                    job.error_code,
                  )}
                />
              ) : (
                <Alert>{statusPresentation(job)}</Alert>
              ))}
            {job.state === "succeeded" && (
              <p className="sr-only">{statusPresentation(job)}</p>
            )}
            {(job.state === "running" ||
              (job.state === "queued" && job.cancel_requested)) && (
              <p className="text-[13px]/[18px] text-muted">
                {statusPresentation(job)}
              </p>
            )}
          </>
        ) : (
          <p className="text-muted">No active job.</p>
        )}
      </div>
      {inProgress && (
        <Progress
          label="Conversion progress"
          value={job.state === "queued" ? undefined : job.progress}
        />
      )}
      {job && isCancellable(job) && (
        <Button
          className="justify-self-start"
          disabled={cancelling}
          onClick={onCancel}
          size="sm"
        >
          {cancelling ? "Requesting cancellation…" : "Cancel conversion"}
        </Button>
      )}
      {actionError?.action === "cancel" && (
        <Alert tone="danger">{actionError.message}</Alert>
      )}
      <ConversionWarnings
        label="Conversion warnings"
        warnings={job?.warnings ?? []}
        hideSlideLayout={hideSlideLayout}
      />
      {job?.state === "succeeded" && (
        <div className="grid min-w-0 gap-1.5">
          <Button onClick={onDownload} variant="primary">
            Download .
            {job.output === "both" || job.output === "pptx-bundle"
              ? "zip"
              : job.output}
          </Button>
          {actionError?.action === "download" && (
            <Alert tone="danger">{actionError.message}</Alert>
          )}
          {composerAction}
        </div>
      )}
    </Card>
  );
}
