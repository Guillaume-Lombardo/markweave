import { formatBytes } from "../format";
import type {
  PresentationDialect,
  PresentationPlanResponse,
  ConversionOptionsResponse,
  ConversionResponse,
  ComposerDraftResponse,
  JobOutput,
  DocumentOptions,
  TemplateResponse,
} from "../api/generated/types.gen";
import {
  vPreviewPresentationApiV1PresentationPlanPostResponse,
  vCancelConversionApiV1ConversionsJobIdDeleteResponse,
  vCreateConversionApiV1ConversionsPostResponse,
  vGetConversionApiV1ConversionsJobIdGetResponse,
  vGetConversionOptionsApiV1ConversionOptionsGetResponse,
  vListConversionsApiV1ConversionsGetResponse,
  vListTemplatesApiV1TemplatesGetResponse,
  vCreateDraftApiV1ComposerDraftsPostResponse,
  vHandoffConversionApiV1ComposerDraftsFromConversionJobIdPostResponse,
} from "../api/generated/valibot.gen";
import { ApiError, ApiTransport, type JsonResult } from "../api/transport";
import { appendDocumentOptions } from "./document-options";
import type { SavedConversionInputs } from "./persistence";
import { PackageError, prepareSelection, type SelectedFile } from "./packaging";
import { formatDiagnostic } from "./warnings";

const TERMINAL_STATES = new Set([
  "succeeded",
  "failed",
  "cancelled",
  "expired",
]);
const POLL_START_MS = 1_000;
const POLL_MAX_MS = 10_000;
// An abandoned preview can hold the user's only server slot for a moment.
// The caps apply to each preview of each controller, so each open tab retries
// on its own.
const PREVIEW_RETRY_LIMIT = 2;
const PREVIEW_RETRY_DEFAULT_MS = 1_000;
// Total time one preview may spend waiting between its retries.
const PREVIEW_RETRY_BUDGET_MS = 5_000;
const RECENT_LIMIT = 8;
export const SOURCE_REQUIRED = "Choose a Markdown file, ZIP, or folder.";
const SAFE_FAILURE = "The request could not be completed. Try again.";

export const outputLabels = {
  docx: "DOCX",
  pdf: "PDF",
  html: "HTML",
  odt: "ODT",
  both: "DOCX + PDF",
  pptx: "PPTX",
  "pptx-bundle": "PPTX + source ZIP",
} satisfies Record<JobOutput, string>;

const documentProgress: Partial<Record<JobOutput, string>> = {
  docx: "Creating the DOCX file",
  pdf: "Creating the PDF file",
  html: "Creating the HTML file",
  odt: "Creating the ODT file",
  both: "Creating the DOCX and PDF files",
};

export function supportsPdfProfile(output: JobOutput): boolean {
  return output === "pdf" || output === "both";
}

export type TemplateSelection = {
  id: string;
  versionId: string;
  name: string;
  description: string;
  source: "preferred" | "selected" | "system_fallback";
};

export type ConversionState = {
  phase: "loading" | "ready" | "unavailable";
  dialect: PresentationDialect;
  slideLevel: number;
  documentOptions?: DocumentOptions;
  strict?: boolean;
  plan?: PresentationPlanResponse;
  planning: boolean;
  planConfirmation?: string;
  packaging: boolean;
  maximumBytes?: number;
  hardMaximumBytes?: number;
  archiveConfirmation?: string;
  source?: File;
  output: JobOutput;
  selection?: TemplateSelection;
  templates: TemplateResponse[];
  searching: boolean;
  templateSearchError?: string;
  recent: ConversionResponse[];
  active?: ConversionResponse;
  activeJobId?: string;
  selectedRecentJobId?: string;
  submitting: boolean;
  inputsChanged: boolean;
  cancelling: boolean;
  composerPending: boolean;
  error?: string;
  actionError?: {
    action: "cancel" | "download" | "recent-download";
    jobId: string;
    message: string;
  };
  notice?: string;
};

type Listener = (state: ConversionState) => void;
type ExpireSession = () => void;
type Scheduler = (
  callback: () => void,
  delay: number,
) => ReturnType<typeof setTimeout>;

export class ConversionController {
  private state: ConversionState;
  private planGeneration = 0;
  private planRequest?: AbortController;
  private readonly listeners = new Set<Listener>();
  private loadGeneration = 0;
  private searchGeneration = 0;
  private submissionGeneration = 0;
  private jobGeneration = 0;
  private loadRequest?: AbortController;
  private searchRequest?: AbortController;
  private submissionRequest?: AbortController;
  private jobRequest?: AbortController;
  private cancellationRequest?: AbortController;
  private pollTimer?: ReturnType<typeof setTimeout>;
  private pollDelay = POLL_START_MS;
  private idempotencyKey?: string;
  private archiveConfirmed = false;
  private inputGeneration = 0;
  private composerRequest?: AbortController;
  private composerGeneration = 0;
  private selectionGeneration = 0;

  constructor(
    private readonly api: ApiTransport = new ApiTransport(),
    private readonly expireSession: ExpireSession = () => undefined,
    private readonly randomUUID: () => string = () => crypto.randomUUID(),
    private readonly schedule: Scheduler = (callback, delay) =>
      setTimeout(callback, delay),
    private readonly cancelSchedule: (
      timer: ReturnType<typeof setTimeout>,
    ) => void = clearTimeout,
    readonly presentation = false,
    private readonly random: () => number = Math.random,
  ) {
    this.state = initialState(presentation);
  }

  snapshot = (): ConversionState => this.state;

  subscribe = (listener: Listener): (() => void) => {
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  };

  async load(): Promise<void> {
    this.loadRequest?.abort();
    const request = new AbortController();
    this.loadRequest = request;
    const generation = ++this.loadGeneration;
    this.publish({ ...initialState(this.presentation), phase: "loading" });
    try {
      const [options, recent] = await Promise.all([
        this.api.json(
          this.presentation
            ? "/api/v1/conversion-options?template_kind=pptx"
            : "/api/v1/conversion-options",
          vGetConversionOptionsApiV1ConversionOptionsGetResponse,
          { signal: request.signal },
        ),
        this.loadRecent(request.signal),
      ]);
      if (!this.currentLoad(generation)) return;
      this.publish({
        ...initialState(this.presentation),
        phase: "ready",
        maximumBytes: options.conversion_upload_max_bytes,
        hardMaximumBytes: options.conversion_upload_hard_max_bytes ?? undefined,
        selection: selectionFromOptions(options),
        recent,
      });
    } catch (error) {
      if (!this.currentLoad(generation) || isAbort(error)) return;
      if (this.authoritativeExpiry(error)) return;
      this.publish({
        ...initialState(this.presentation),
        phase: "unavailable",
      });
    }
  }

  private async loadRecent(signal: AbortSignal): Promise<ConversionResponse[]> {
    const family = this.presentation ? "presentation" : "document";
    const page = await this.api.json(
      `/api/v1/conversions?offset=0&limit=${RECENT_LIMIT}&output_family=${family}&expired=false`,
      vListConversionsApiV1ConversionsGetResponse,
      { signal },
    );
    return page.items.slice(0, RECENT_LIMIT);
  }

  async refreshInactiveJobs(signal: AbortSignal): Promise<void> {
    const activeId = this.state.active?.id;
    const pending = new Map(
      this.state.recent
        .filter((job) => job.id !== activeId && isJobPending(job))
        .map((job) => [job.id, job]),
    );
    if (!pending.size || signal.aborted) return;
    try {
      const latest = new Map(
        (await this.loadRecent(signal)).map((job) => [job.id, job]),
      );
      if (signal.aborted) return;
      this.publish({
        ...this.state,
        recent: this.state.recent.flatMap((job) => {
          if (pending.get(job.id) !== job || job.id === this.state.active?.id)
            return [job];
          const update = latest.get(job.id);
          return update ? [update] : [];
        }),
      });
    } catch (error) {
      if (!signal.aborted) this.authoritativeExpiry(error);
    }
  }

  async selectFiles(entries: SelectedFile[]): Promise<void> {
    if (entries.length < 2) {
      this.setSource(entries.map((entry) => entry.file));
      return;
    }
    this.invalidateSubmission();
    const generation = ++this.selectionGeneration;
    this.publish({
      ...this.state,
      source: undefined,
      packaging: true,
      submitting: false,
      error: undefined,
      notice: "Packaging the selected files…",
    });
    try {
      const prepared = await prepareSelection(entries);
      if (generation !== this.selectionGeneration) return;
      this.publish({
        ...this.state,
        source: prepared.file,
        packaging: false,
        notice: prepared.markdownName
          ? `Packaged ${prepared.markdownName} with ${prepared.imageCount} local ${
              prepared.imageCount === 1 ? "image" : "images"
            } as ${prepared.file.name}.`
          : undefined,
      });
    } catch (error) {
      if (generation !== this.selectionGeneration) return;
      this.publish({
        ...this.state,
        packaging: false,
        notice: undefined,
        error:
          error instanceof PackageError
            ? error.message
            : "The selected files could not be read. Choose them again.",
      });
    }
  }

  setSource(files: FileList | File[] | null): void {
    this.selectionGeneration += 1;
    if (!files || files.length !== 1) {
      this.invalidateSubmission();
      this.publish({
        ...this.state,
        source: undefined,
        submitting: false,
        packaging: false,
        error:
          files && files.length > 1
            ? "Choose exactly one Markdown or ZIP file."
            : undefined,
      });
      return;
    }
    const file = files[0];
    if (!file) return;
    this.invalidateSubmission();
    this.publish({
      ...this.state,
      source: file,
      submitting: false,
      packaging: false,
      error: undefined,
      notice: undefined,
    });
  }

  inputVersion(): number {
    return this.inputGeneration;
  }

  restoreInputs(
    inputs: SavedConversionInputs,
    expectedVersion: number,
  ): boolean {
    if (
      this.state.phase !== "ready" ||
      this.inputGeneration !== expectedVersion
    )
      return false;
    this.publish({
      ...this.state,
      source: inputs.source,
      output: inputs.output,
      selection: inputs.selection,
      dialect: inputs.dialect,
      slideLevel: inputs.slideLevel,
      documentOptions: inputs.documentOptions,
      inputsChanged: inputs.inputsChanged ?? false,
    });
    if (inputs.activeJobId)
      void this.openJob(
        inputs.activeJobId,
        inputs.selectedRecentJobId === inputs.activeJobId,
      );
    return true;
  }

  async createComposerDraft(): Promise<string | undefined> {
    if (this.state.phase !== "ready" || this.state.composerPending) return;
    const invalid = validateSource(this.state.source, this.state.maximumBytes);
    if (invalid) {
      this.publish({ ...this.state, error: invalid });
      return;
    }
    const form = new FormData();
    form.append("source", this.state.source!);
    return this.submitComposerDraft(() =>
      this.api.multipartWithMetadata(
        "/api/v1/composer/drafts",
        form,
        vCreateDraftApiV1ComposerDraftsPostResponse,
        { csrf: true, signal: this.composerRequest?.signal },
      ),
    );
  }

  async handoffActiveResult(): Promise<string | undefined> {
    const active = this.state.active;
    if (!active || active.state !== "succeeded" || this.state.composerPending)
      return;
    if (!["docx", "pdf", "pptx"].includes(active.output)) {
      this.publish({
        ...this.state,
        error:
          "Composer needs a single DOCX, PDF, or PPTX result. Choose a single-file output.",
      });
      return;
    }
    return this.submitComposerDraft(() =>
      this.api.jsonWithMetadata(
        `/api/v1/composer/drafts/from-conversion/${active.id}`,
        vHandoffConversionApiV1ComposerDraftsFromConversionJobIdPostResponse,
        {
          body: JSON.stringify({ title: null }),
          csrf: true,
          method: "POST",
          signal: this.composerRequest?.signal,
        },
      ),
    );
  }

  private async submitComposerDraft(
    submit: () => Promise<JsonResult<ComposerDraftResponse>>,
  ): Promise<string | undefined> {
    this.composerRequest?.abort();
    const request = new AbortController();
    this.composerRequest = request;
    const generation = ++this.composerGeneration;
    this.publish({ ...this.state, composerPending: true, error: undefined });
    try {
      const result = await submit();
      if (generation !== this.composerGeneration) return;
      const draft = result.data;
      if (
        result.status !== 201 ||
        result.location !== `/api/v1/composer/drafts/${draft.id}`
      )
        throw new ApiError(
          result.status,
          "UNEXPECTED_RESPONSE",
          "The service returned an unexpected response.",
        );
      this.publish({ ...this.state, composerPending: false });
      return draft.id;
    } catch (error) {
      if (generation !== this.composerGeneration || isAbort(error)) return;
      if (this.authoritativeExpiry(error)) return;
      this.publish({
        ...this.state,
        composerPending: false,
        error: errorMessage(error, "The Composer draft could not be created."),
      });
    }
  }

  setOutput(output: JobOutput): void {
    if (this.state.output === output) return;
    this.invalidateSubmission();
    this.publish({
      ...this.state,
      output,
      submitting: false,
      error: undefined,
      notice: undefined,
    });
  }

  setDocumentOptions(documentOptions: DocumentOptions): void {
    this.invalidateSubmission();
    this.publish({
      ...this.state,
      documentOptions,
      submitting: false,
      error: undefined,
      notice: undefined,
    });
  }

  setStrict(strict: boolean): void {
    this.invalidateSubmission();
    this.publish({
      ...this.state,
      strict,
      submitting: false,
      error: undefined,
      notice: undefined,
    });
  }

  chooseTemplate(template: TemplateResponse): void {
    if (!template.current_version_id) {
      this.publish({
        ...this.state,
        error: "This template has no active version.",
      });
      return;
    }
    this.invalidateSubmission();
    this.publish({
      ...this.state,
      selection: {
        id: template.id,
        versionId: template.current_version_id,
        name: template.name,
        description: template.description,
        source: "selected",
      },
      templates: [],
      submitting: false,
      error: undefined,
      notice: undefined,
    });
  }

  choosePandocDefault(): void {
    this.invalidateSubmission();
    this.publish({
      ...this.state,
      selection: undefined,
      templates: [],
      submitting: false,
      error: undefined,
      notice: undefined,
    });
  }

  async searchTemplates(query: string): Promise<void> {
    this.searchRequest?.abort();
    const request = new AbortController();
    this.searchRequest = request;
    const generation = ++this.searchGeneration;
    this.publish({
      ...this.state,
      searching: true,
      templateSearchError: undefined,
    });
    const parameters = new URLSearchParams({
      status: "active",
      kind: this.presentation ? "pptx" : "docx",
      offset: "0",
      limit: "20",
    });
    if (query.trim()) parameters.set("name", query.trim());
    try {
      const page = await this.api.json(
        `/api/v1/templates?${parameters}`,
        vListTemplatesApiV1TemplatesGetResponse,
        { signal: request.signal },
      );
      if (generation !== this.searchGeneration) return;
      this.publish({ ...this.state, searching: false, templates: page.items });
    } catch (error) {
      if (generation !== this.searchGeneration || isAbort(error)) return;
      if (this.authoritativeExpiry(error)) return;
      this.publish({
        ...this.state,
        searching: false,
        templateSearchError: errorMessage(
          error,
          "Templates could not be loaded. Try the search again.",
        ),
      });
    }
  }

  setPresentationOptions(
    dialect: PresentationDialect,
    slideLevel: number,
  ): void {
    this.invalidateSubmission();
    this.publish({
      ...this.state,
      dialect,
      slideLevel,
      submitting: false,
      error: undefined,
    });
  }

  async preview(confirmArchive = false): Promise<void> {
    const invalid = validateSource(
      this.state.source,
      this.state.hardMaximumBytes ?? this.state.maximumBytes,
    );
    if (invalid) {
      this.publish({ ...this.state, error: invalid });
      return;
    }
    this.planRequest?.abort();
    const request = new AbortController();
    this.planRequest = request;
    const generation = ++this.planGeneration;
    const form = new FormData();
    form.append("source", this.state.source!);
    form.append("dialect", this.state.dialect);
    form.append("slide_level", String(this.state.slideLevel));
    if (confirmArchive) form.append("allow_large_archive", "true");
    this.publish({
      ...this.state,
      planning: true,
      plan: undefined,
      planConfirmation: undefined,
      error: undefined,
    });
    let waited = 0;
    for (let retries = 0; ; retries += 1) {
      try {
        const plan = await this.api.multipart(
          "/api/v1/presentation-plan",
          form,
          vPreviewPresentationApiV1PresentationPlanPostResponse,
          { csrf: true, signal: request.signal },
        );
        if (generation !== this.planGeneration) return;
        this.publish({ ...this.state, planning: false, plan });
        return;
      } catch (error) {
        if (generation !== this.planGeneration || isAbort(error)) return;
        const delay =
          retries < PREVIEW_RETRY_LIMIT && isPreviewUserLimit(error)
            ? previewRetryDelay(error, this.random(), waited)
            : undefined;
        if (delay !== undefined) {
          waited += delay;
          if (!(await this.waitToRetry(delay, request.signal))) return;
          continue;
        }
        this.previewFailed(error);
        return;
      }
    }
  }

  private previewFailed(error: unknown): void {
    if (this.authoritativeExpiry(error)) return;
    if (
      error instanceof ApiError &&
      error.status === 413 &&
      error.code === "ARCHIVE_SIZE_CONFIRMATION_REQUIRED"
    ) {
      this.publish({
        ...this.state,
        planning: false,
        planConfirmation: error.message,
      });
      return;
    }
    this.publish({
      ...this.state,
      planning: false,
      error: errorMessage(
        error,
        "The presentation outline could not be prepared.",
      ),
    });
  }

  /** Resolve true after `delay`, or false as soon as `signal` aborts. */
  private waitToRetry(delay: number, signal: AbortSignal): Promise<boolean> {
    return new Promise((resolve) => {
      const abort = () => {
        const cancelSchedule = this.cancelSchedule;
        cancelSchedule(timer);
        resolve(false);
      };
      const timer = this.schedule(() => {
        signal.removeEventListener("abort", abort);
        resolve(true);
      }, delay);
      signal.addEventListener("abort", abort, { once: true });
    });
  }

  async submit(confirmArchive = false): Promise<void> {
    if (
      this.state.phase !== "ready" ||
      this.state.submitting ||
      this.state.packaging
    )
      return;
    const {
      source,
      maximumBytes,
      hardMaximumBytes = maximumBytes,
    } = this.state;
    const invalid = validateSource(source, hardMaximumBytes);
    if (invalid) {
      this.publish({ ...this.state, error: invalid, notice: undefined });
      return;
    }
    if (confirmArchive && this.state.archiveConfirmation)
      this.archiveConfirmed = true;
    if (!this.archiveConfirmed && maximumBytes && source!.size > maximumBytes) {
      this.publish({
        ...this.state,
        archiveConfirmation: `Upload is ${formatBytes(source!.size)}. The standard limit is ${formatBytes(maximumBytes)} and the hard limit is ${formatBytes(hardMaximumBytes!)}.`,
        error: undefined,
        notice: undefined,
      });
      return;
    }
    const request = new AbortController();
    this.submissionRequest?.abort();
    this.submissionRequest = request;
    const generation = ++this.submissionGeneration;
    const key = (this.idempotencyKey ??= this.randomUUID());
    const form = new FormData();
    form.append("source", this.state.source!);
    form.append("output", this.state.output);
    if (this.archiveConfirmed) form.append("allow_large_archive", "true");
    if (this.state.strict) form.append("strict", "true");
    if (this.presentation) {
      form.append("presentation_dialect", this.state.dialect);
      form.append("slide_level", String(this.state.slideLevel));
    } else {
      appendDocumentOptions(
        form,
        supportsPdfProfile(this.state.output)
          ? this.state.documentOptions
          : { ...this.state.documentOptions, pdf_profile: undefined },
      );
    }
    if (this.state.selection) {
      form.append("template_id", this.state.selection.id);
      form.append("template_version_id", this.state.selection.versionId);
    }
    this.publish({
      ...this.state,
      submitting: true,
      archiveConfirmation: undefined,
      error: undefined,
      notice: undefined,
    });
    try {
      const accepted = await this.api.multipartWithMetadata(
        "/api/v1/conversions",
        form,
        vCreateConversionApiV1ConversionsPostResponse,
        { csrf: true, idempotencyKey: key, signal: request.signal },
      );
      if (generation !== this.submissionGeneration) return;
      if (accepted.status !== 202)
        throw new ApiError(
          accepted.status,
          "UNEXPECTED_RESPONSE",
          "The service returned an unexpected response.",
        );
      const job = accepted.data;
      if (
        accepted.location !== `/api/v1/conversions/${job.id}` ||
        accepted.retryAfterSeconds === undefined
      )
        throw new ApiError(
          accepted.status,
          "UNEXPECTED_RESPONSE",
          "The service returned an unexpected response.",
        );
      this.idempotencyKey = undefined;
      this.archiveConfirmed = false;
      this.publish({
        ...this.state,
        submitting: false,
        active: job,
        activeJobId: job.id,
        selectedRecentJobId: undefined,
        inputsChanged: false,
        recent: upsertRecent(this.state.recent, job),
        notice: undefined,
      });
      this.activateJob(job.id, {
        initialPollDelay: accepted.retryAfterSeconds * 1_000,
      });
      if (!isTerminal(job)) {
        this.schedulePoll(job.id, this.jobGeneration);
      }
    } catch (error) {
      if (generation !== this.submissionGeneration || isAbort(error)) return;
      if (this.authoritativeExpiry(error)) return;
      if (
        !this.archiveConfirmed &&
        error instanceof ApiError &&
        error.status === 413 &&
        error.code === "ARCHIVE_SIZE_CONFIRMATION_REQUIRED"
      ) {
        this.publish({
          ...this.state,
          submitting: false,
          notice: undefined,
          archiveConfirmation: error.message,
        });
        return;
      }
      const definitiveRejection = isDefinitiveSubmissionRejection(error);
      if (definitiveRejection) this.idempotencyKey = undefined;
      this.publish({
        ...this.state,
        submitting: false,
        notice: undefined,
        error: definitiveRejection
          ? errorMessage(error)
          : `${errorMessage(error, "The conversion could not be submitted.")} Retrying will reuse the same request key.`,
      });
    }
  }

  async openJob(
    jobId: string,
    selectedFromRecent = false,
  ): Promise<ConversionResponse | undefined> {
    this.inputGeneration += 1;
    this.activateJob(jobId, { selectedFromRecent });
    return this.poll(jobId, this.jobGeneration);
  }

  async cancel(): Promise<void> {
    const active = this.state.active;
    if (!active || this.state.cancelling || !isCancellable(active)) return;
    this.clearPoll();
    this.jobRequest?.abort();
    this.cancellationRequest?.abort();
    const request = new AbortController();
    this.cancellationRequest = request;
    const generation = this.jobGeneration;
    const previousError = this.state.actionError;
    this.publish({
      ...this.state,
      cancelling: true,
      error: undefined,
      actionError:
        previousError?.action === "cancel" && previousError.jobId === active.id
          ? undefined
          : previousError,
    });
    try {
      const job = await this.api.cancel(
        `/api/v1/conversions/${active.id}`,
        vCancelConversionApiV1ConversionsJobIdDeleteResponse,
        request.signal,
      );
      if (generation !== this.jobGeneration) return;
      this.publishJob(job, { cancelling: false });
      if (!isTerminal(job)) this.schedulePoll(job.id, generation);
    } catch (error) {
      if (generation !== this.jobGeneration || isAbort(error)) return;
      if (this.authoritativeExpiry(error)) return;
      const message = errorMessage(
        error,
        "Cancellation could not be requested. Try again.",
      );
      this.publish({
        ...this.state,
        cancelling: false,
        actionError: { action: "cancel", jobId: active.id, message },
      });
      this.schedulePoll(active.id, generation);
    }
  }

  async download(
    id?: string,
  ): Promise<{ blob: Blob; filename: string } | undefined> {
    const active = id
      ? this.state.recent.find((job) => job.id === id)
      : this.state.active;
    if (!active || active.state !== "succeeded") return undefined;
    const action = id ? "recent-download" : "download";
    try {
      const response = await this.api.download(
        `/api/v1/conversions/${active.id}/result`,
      );
      const filename = validatedDownloadFilename(response);
      const blob = await response.blob();
      if (
        this.state.actionError?.jobId === active.id &&
        this.state.actionError.action !== "cancel"
      )
        this.publish({ ...this.state, actionError: undefined });
      return { blob, filename };
    } catch (error) {
      if (this.authoritativeExpiry(error)) return undefined;
      const message = errorMessage(
        error,
        "The result could not be downloaded.",
      );
      this.publish({
        ...this.state,
        actionError: {
          action,
          jobId: active.id,
          message,
        },
      });
      return undefined;
    }
  }

  dispose(): void {
    this.selectionGeneration += 1;
    this.composerGeneration += 1;
    this.composerRequest?.abort();
    this.loadGeneration += 1;
    this.searchGeneration += 1;
    this.submissionGeneration += 1;
    this.jobGeneration += 1;
    this.loadRequest?.abort();
    this.planGeneration += 1;
    this.planRequest?.abort();
    this.searchRequest?.abort();
    this.submissionRequest?.abort();
    this.jobRequest?.abort();
    this.cancellationRequest?.abort();
    this.clearPoll();
  }

  private async poll(
    jobId: string,
    generation: number,
  ): Promise<ConversionResponse | undefined> {
    if (generation !== this.jobGeneration) return;
    this.clearPoll();
    this.jobRequest?.abort();
    const request = new AbortController();
    this.jobRequest = request;
    const isCurrent = () =>
      generation === this.jobGeneration && !request.signal.aborted;
    try {
      const job = await this.api.json(
        `/api/v1/conversions/${jobId}`,
        vGetConversionApiV1ConversionsJobIdGetResponse,
        { signal: request.signal },
      );
      if (!isCurrent()) return;
      this.publishJob(job, { error: undefined });
      if (!isTerminal(job)) {
        this.pollDelay = nextPollDelay(this.pollDelay);
        this.schedulePoll(jobId, generation);
      }
      return job;
    } catch (error) {
      if (!isCurrent() || isAbort(error)) return;
      if (this.authoritativeExpiry(error)) return;
      const willRetry =
        !(error instanceof ApiError) || ![401, 404].includes(error.status);
      const detail = errorMessage(error, "Status is temporarily unavailable.");
      this.publish({
        ...this.state,
        ...(!willRetry && this.state.active?.id !== jobId
          ? {
              activeJobId: this.state.active?.id,
              selectedRecentJobId: undefined,
            }
          : {}),
        error: willRetry
          ? `${detail} Polling will continue.`
          : `${detail} Polling has stopped. Reopen the conversion to try again.`,
      });
      if (willRetry) {
        this.pollDelay = nextPollDelay(this.pollDelay);
        this.schedulePoll(jobId, generation);
      }
    }
  }

  private activateJob(
    jobId: string,
    { initialPollDelay = POLL_START_MS, selectedFromRecent = false } = {},
  ): void {
    this.invalidateComposer();
    this.jobGeneration += 1;
    this.jobRequest?.abort();
    this.cancellationRequest?.abort();
    this.clearPoll();
    this.pollDelay = initialPollDelay;
    const known = this.state.recent.find((job) => job.id === jobId);
    this.publish({
      ...this.state,
      ...(known ? { active: known, error: undefined } : {}),
      activeJobId: jobId,
      selectedRecentJobId: selectedFromRecent ? jobId : undefined,
      cancelling: false,
    });
  }

  private schedulePoll(jobId: string, generation: number): void {
    if (generation !== this.jobGeneration) return;
    this.clearPoll();
    this.pollTimer = this.schedule(
      () => void this.poll(jobId, generation),
      this.pollDelay,
    );
  }

  private clearPoll(): void {
    const cancelSchedule = this.cancelSchedule;
    if (this.pollTimer !== undefined) cancelSchedule(this.pollTimer);
    this.pollTimer = undefined;
  }

  private publishJob(
    job: ConversionResponse,
    extra: Partial<ConversionState>,
  ): void {
    const previousError = this.state.actionError;
    this.publish({
      ...this.state,
      actionError:
        previousError?.action === "cancel" &&
        previousError.jobId === job.id &&
        isTerminal(job)
          ? undefined
          : previousError,
      ...extra,
      active: job,
      recent: upsertRecent(this.state.recent, job),
    });
  }

  private invalidateSubmission(): void {
    this.inputGeneration += 1;
    this.invalidateComposer();
    this.planGeneration += 1;
    this.planRequest?.abort();
    this.archiveConfirmed = false;
    this.state = {
      ...this.state,
      archiveConfirmation: undefined,
      inputsChanged: true,
      plan: undefined,
      planConfirmation: undefined,
      planning: false,
    };
    this.submissionGeneration += 1;
    this.submissionRequest?.abort();
    this.idempotencyKey = undefined;
  }

  private invalidateComposer(): void {
    this.composerGeneration += 1;
    this.composerRequest?.abort();
    this.state = { ...this.state, composerPending: false };
  }

  private authoritativeExpiry(error: unknown): boolean {
    if (!(error instanceof ApiError) || error.status !== 401) return false;
    this.dispose();
    this.expireSession();
    return true;
  }

  private currentLoad(generation: number): boolean {
    return generation === this.loadGeneration;
  }

  private publish(state: ConversionState): void {
    this.state = state;
    for (const listener of this.listeners) listener(state);
  }
}

export function validateSource(
  file: File | undefined,
  maximumBytes: number | undefined,
): string | undefined {
  if (!file) return SOURCE_REQUIRED;
  if (!/\.(md|markdown|mkd|zip)$/i.test(file.name))
    return "Choose a .md, .markdown, .mkd, or .zip file.";
  if (file.size < 1) return "The selected file is empty.";
  if (!maximumBytes || file.size > maximumBytes)
    return "The selected file exceeds the configured upload limit.";
  return undefined;
}

export function nextPollDelay(currentMilliseconds: number): number {
  return Math.min(Math.ceil(currentMilliseconds * 1.6), POLL_MAX_MS);
}

export function conversionFailure(job: ConversionResponse) {
  const { text, guidance } = formatDiagnostic(
    job.error_code === "source_integrity"
      ? "Couldn't verify the uploaded file. Choose it again and retry."
      : (job.error_message ?? ""),
    job.error_code,
  );
  return { message: text || "The conversion failed.", guidance };
}

export function statusPresentation(job: ConversionResponse): string {
  if (job.state === "failed") {
    const { message, guidance } = conversionFailure(job);
    return guidance ? `${message} ${guidance}` : message;
  }
  if (job.state === "cancelled") return "The conversion was cancelled.";
  if (job.state === "expired")
    return "This conversion has expired and its files are no longer available.";
  if (job.state === "succeeded") return "Your conversion is ready to download.";
  if (job.cancel_requested)
    return "Cancellation requested. Waiting for the worker to stop.";
  if (job.state === "queued") return "Your conversion is queued.";
  const steps: Record<string, string> = {
    validating: "Validating the package",
    rendering: "Rendering diagrams and images",
    docx: documentProgress[job.output] ?? "Creating the DOCX file",
    pptx: "Creating the PowerPoint file",
    pdf: "Creating the PDF file",
    publishing: "Publishing the result",
  };
  return `${steps[job.step] ?? "Processing"} (${job.progress}%).`;
}

function initialState(presentation = false): ConversionState {
  return {
    phase: "loading",
    output: presentation ? "pptx" : "docx",
    dialect: "auto",
    slideLevel: 2,
    planning: false,
    packaging: false,
    templates: [],
    searching: false,
    recent: [],
    submitting: false,
    inputsChanged: false,
    cancelling: false,
    composerPending: false,
  };
}

function selectionFromOptions(
  options: ConversionOptionsResponse,
): TemplateSelection | undefined {
  if (options.selection_source === "pandoc_default") {
    if (
      options.resolved_template !== null ||
      options.template_version_id !== null
    )
      throw new TypeError("Invalid conversion options response");
    return undefined;
  }
  const template = options.resolved_template;
  if (
    !template ||
    !template.current_version_id ||
    template.current_version_id !== options.template_version_id
  )
    throw new TypeError("Invalid conversion options response");
  return {
    id: template.id,
    versionId: template.current_version_id,
    name: template.name,
    description: template.description,
    source: options.selection_source,
  };
}

function isTerminal(job: ConversionResponse): boolean {
  return TERMINAL_STATES.has(job.state);
}

export function isJobPending(job: ConversionResponse): boolean {
  return job.state === "queued" || job.state === "running";
}

export function isCancellable(job: ConversionResponse): boolean {
  return !isTerminal(job) && !job.cancel_requested;
}

function upsertRecent(
  recent: ConversionResponse[],
  job: ConversionResponse,
): ConversionResponse[] {
  return [job, ...recent.filter((candidate) => candidate.id !== job.id)]
    .filter((candidate) => candidate.state !== "expired")
    .slice(0, RECENT_LIMIT);
}

function errorMessage(error: unknown, fallback = SAFE_FAILURE): string {
  return error instanceof ApiError ? error.message : fallback;
}

function isAbort(error: unknown): boolean {
  return error instanceof DOMException && error.name === "AbortError";
}

function isPreviewUserLimit(error: unknown): error is ApiError {
  return (
    error instanceof ApiError &&
    error.status === 429 &&
    error.code === "PRESENTATION_PREVIEW_USER_LIMIT_EXCEEDED"
  );
}

/**
 * Wait at least `Retry-After`, plus up to as long again at random, so tabs
 * refused together do not resend their uploads together. Return undefined when
 * `Retry-After` does not fit in what is left of the preview's retry budget.
 */
function previewRetryDelay(
  error: ApiError,
  random: number,
  waited: number,
): number | undefined {
  const requested =
    error.retryAfterSeconds === undefined
      ? PREVIEW_RETRY_DEFAULT_MS
      : error.retryAfterSeconds * 1_000;
  const remaining = PREVIEW_RETRY_BUDGET_MS - waited;
  if (requested > remaining) return undefined;
  return (
    requested + Math.floor(random * Math.min(requested, remaining - requested))
  );
}

function isDefinitiveSubmissionRejection(error: unknown): boolean {
  if (!(error instanceof ApiError)) return false;
  return (
    (error.status >= 400 && error.status < 500) ||
    (error.status === 503 &&
      error.code === "CONVERSION_QUEUE_CAPACITY_EXCEEDED")
  );
}

function validatedDownloadFilename(response: Response): string {
  if (
    response.headers
      .get("content-type")
      ?.split(";", 1)[0]
      ?.trim()
      .toLowerCase() !== "application/octet-stream" ||
    response.headers.get("cache-control")?.toLowerCase() !==
      "private, no-store" ||
    response.headers.get("x-content-type-options")?.toLowerCase() !== "nosniff"
  )
    throw new ApiError(
      response.status,
      "UNEXPECTED_RESPONSE",
      "The service returned an unexpected response.",
    );
  const disposition = response.headers.get("content-disposition") ?? "";
  const encoded = /(?:^|;)\s*filename\*=UTF-8''([^;]+)(?:;|$)/i.exec(
    disposition,
  )?.[1];
  const quoted = /(?:^|;)\s*filename="([^"\\\r\n]+)"(?:;|$)/i.exec(
    disposition,
  )?.[1];
  let filename: string | undefined;
  try {
    filename = encoded ? decodeURIComponent(encoded) : quoted;
  } catch {
    filename = undefined;
  }
  if (
    !filename ||
    filename.includes("/") ||
    filename.includes("\\") ||
    /[\r\n]/.test(filename)
  )
    throw new ApiError(
      response.status,
      "UNEXPECTED_RESPONSE",
      "The service returned an unexpected response.",
    );
  return filename;
}
