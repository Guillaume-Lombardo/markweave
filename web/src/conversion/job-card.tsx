import { Alert, Button, Card, Progress } from "../../components/primitives";
import type { ConversionResponse } from "../api/generated/types.gen";
import { ConversionWarnings } from "./warnings";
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

export function StatusPill({ state }: { state: string }) {
  const tone = tones[state as keyof typeof tones];
  return (
    <span
      className="inline-flex items-center gap-1.5 text-xs font-medium whitespace-nowrap text-muted"
      data-tone={tone}
    >
      <span className="size-1.5 rounded-full bg-current" aria-hidden="true" />
      <span className="capitalize">{state}</span>
    </span>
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
}: {
  job?: ConversionResponse;
  cancelling: boolean;
  onCancel: () => void;
  onDownload: () => void;
  composerAction?: React.ReactNode;
  submittingFilename?: string;
  actionError?: ConversionState["actionError"];
  hideSlideLayout?: boolean;
}) {
  if (submittingFilename !== undefined) {
    return (
      <Card className="grid gap-3 p-4">
        <h2>Conversion status</h2>
        <div aria-live="polite" className="grid gap-2">
          <span
            className="min-w-0 truncate font-mono text-sm"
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
    <Card className="grid gap-3 p-4">
      <h2>Conversion status</h2>
      <div aria-live="polite" className="grid gap-2">
        {job ? (
          <>
            <div className="flex items-start justify-between gap-2">
              <span
                className="min-w-0 truncate font-mono text-sm"
                title={jobFilename(job)}
              >
                {jobFilename(job)}
              </span>
              <StatusPill state={job.state} />
            </div>
            {failed ? (
              <Alert tone={job.state === "failed" ? "danger" : "info"}>
                {statusPresentation(job)}
              </Alert>
            ) : (
              <p className="text-[13px]/[18px] text-muted">
                {statusPresentation(job)}
              </p>
            )}
          </>
        ) : (
          <p className="text-muted">No active job</p>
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
        <div className="grid gap-1.5">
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
