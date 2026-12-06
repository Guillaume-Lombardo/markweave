import {
  Alert,
  Badge,
  Button,
  Card,
  Progress,
} from "../../components/primitives";
import type { ConversionResponse } from "../api/generated/types.gen";
import { isCancellable, statusPresentation } from "./controller";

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
    <Badge tone={tone}>
      <span className="size-1.5 rounded-full bg-current" aria-hidden="true" />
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
}: {
  job?: ConversionResponse;
  cancelling: boolean;
  onCancel: () => void;
  onDownload: () => void;
  composerAction?: React.ReactNode;
}) {
  const inProgress = job?.state === "queued" || job?.state === "running";
  const failed = job && ["failed", "cancelled", "expired"].includes(job.state);
  return (
    <Card className="grid gap-3 p-4">
      <h2>Conversion status</h2>
      <div aria-live="polite" className="grid gap-2">
        {job ? (
          <>
            <div className="flex items-start justify-between gap-2">
              <span className="min-w-0 font-mono text-sm wrap-anywhere">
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
      {!!job?.warnings?.length && (
        <Alert tone="warning">
          <ul
            aria-label="Conversion warnings"
            className="list-disc space-y-1 pl-4 text-sm"
          >
            {job.warnings.map((warning, index) => (
              <li key={index}>{warning}</li>
            ))}
          </ul>
        </Alert>
      )}
      {job?.state === "succeeded" && (
        <div className="grid gap-1.5">
          <Button onClick={onDownload} variant="primary">
            Download .
            {job.output === "both" || job.output === "pptx-bundle"
              ? "zip"
              : job.output}
          </Button>
          {composerAction}
        </div>
      )}
    </Card>
  );
}
