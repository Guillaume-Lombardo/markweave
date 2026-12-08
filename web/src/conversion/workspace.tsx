"use client";

import {
  type ChangeEvent,
  type DragEvent,
  type FormEvent,
  useEffect,
  useId,
  useMemo,
  useRef,
  useState,
  useSyncExternalStore,
} from "react";
import { DocumentOptionFields } from "./document-options";
import {
  PresentationControls,
  PresentationOutline,
  PresentationPreview,
} from "./presentation-controls";
import {
  Alert,
  AppShell,
  Chevron,
  Button,
  FilePick,
  ItemList,
} from "../../components/primitives";
import { withBasePath } from "../base-path";
import { formatBytes, formatRecent } from "../format";
import { JobCard, StatusPill, jobFilename } from "./job-card";
import { useAuth } from "../auth/context";
import {
  ConversionController,
  isJobPending,
  outputLabels,
  SOURCE_REQUIRED,
  supportsPdfProfile,
} from "./controller";
import { droppedFiles, selectedFiles } from "./packaging";
import {
  ownerStorageEpoch,
  readConversionInputs,
  writeConversionInputs,
} from "./persistence";

const SOURCE_ACCEPT = [
  ".md",
  ".markdown",
  ".mkd",
  ".zip",
  "text/markdown",
  "application/zip",
  ".png",
  ".jpg",
  ".jpeg",
  ".gif",
  ".webp",
  ".svg",
].join(",");

function scrollMobile(target: HTMLElement | null) {
  if (target && window.matchMedia("(max-width: 1023px)").matches)
    target.scrollIntoView({ block: "nearest" });
}

export function saveDownload(
  download: { blob: Blob; filename: string },
  defer: (callback: () => void) => void = (callback) => setTimeout(callback, 0),
): void {
  const url = URL.createObjectURL(download.blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = download.filename;
  link.click();
  defer(() => URL.revokeObjectURL(url));
}

export function ConversionWorkspace({
  controller: supplied,
  presentation = false,
}: {
  controller?: ConversionController;
  presentation?: boolean;
}) {
  const { controller: auth, state: authState } = useAuth();
  const ownerId =
    authState.phase === "authenticated" ? authState.user.id : null;
  const storageEpoch = useMemo(
    () => (ownerId ? ownerStorageEpoch(ownerId) : null),
    [ownerId],
  );
  const [controller] = useState(
    () =>
      supplied ??
      new ConversionController(
        undefined,
        () => auth.expire(),
        undefined,
        undefined,
        undefined,
        presentation,
      ),
  );
  const state = useSyncExternalStore(
    controller.subscribe,
    controller.snapshot,
    controller.snapshot,
  );
  const {
    source,
    output,
    selection,
    dialect,
    slideLevel,
    documentOptions,
    inputsChanged,
    active,
    activeJobId,
    selectedRecentJobId,
  } = state;
  const displayedJobId = active?.id;
  const sourceId = useId();
  const sourceErrorId = useId();
  const templateHintId = useId();
  const jobPanelId = useId();
  const outlineId = useId();
  const sourceRequired = state.error === SOURCE_REQUIRED;
  const templateName = selection?.name ?? "Pandoc default";
  const templateProvenance =
    selection?.source === "preferred"
      ? "Preferred"
      : selection?.source === "system_fallback"
        ? "System fallback"
        : undefined;
  const showTemplateHint = output === "html" && Boolean(selection);
  const [query, setQuery] = useState("");
  const [dragging, setDragging] = useState(false);
  const [restored, setRestored] = useState(false);
  const [loaded, setLoaded] = useState(false);
  const [readError, setReadError] = useState(false);
  const [reading, setReading] = useState(false);
  const [readAttempt, setReadAttempt] = useState(0);
  const [storageError, setStorageError] = useState(false);
  const [recentReveal, setRecentReveal] = useState<{ jobId: string }>();
  const selectedConversion =
    !state.submitting &&
    selectedRecentJobId !== undefined &&
    selectedRecentJobId === displayedJobId;
  const hasComposerResult =
    !state.submitting &&
    (selectedConversion || !inputsChanged || !source) &&
    active?.state === "succeeded" &&
    ["docx", "pdf", "pptx"].includes(active.output);
  const submitSecondary =
    active &&
    ((selectedConversion && active.state === "succeeded") ||
      (!inputsChanged &&
        ["queued", "running", "succeeded"].includes(active.state)));
  const submitLabel =
    selectedConversion && source
      ? presentation
        ? "Create slides from current source"
        : "Convert current source"
      : presentation
        ? "Create slides"
        : "Convert";
  const saveQueue = useRef<Promise<void>>(Promise.resolve());
  const recentRequest = useRef(0);
  const queryVersion = useRef(0);
  const initialInputVersion = useRef(0);
  const initialQueryVersion = useRef(0);
  const sourcePanel = useRef<HTMLElement>(null);
  const jobPanel = useRef<HTMLDivElement>(null);
  const outlinePanel = useRef<HTMLDivElement>(null);
  const templatePicker = useRef<HTMLDetailsElement>(null);
  const folderInput = useRef<HTMLInputElement>(null);

  useEffect(() => {
    if (sourceRequired) scrollMobile(sourcePanel.current);
  }, [sourceRequired]);

  useEffect(() => {
    if (state.plan) scrollMobile(outlinePanel.current);
  }, [state.plan]);

  useEffect(() => {
    if (recentReveal && controller.snapshot().active?.id === recentReveal.jobId)
      scrollMobile(jobPanel.current);
  }, [controller, recentReveal]);

  useEffect(() => {
    folderInput.current?.setAttribute("webkitdirectory", "");
  });

  useEffect(() => {
    if (!ownerId) return;
    let current = true;
    void (async () => {
      await controller.load();
      if (!current) return;
      initialInputVersion.current = controller.inputVersion();
      initialQueryVersion.current = queryVersion.current;
      setLoaded(true);
    })();
    return () => {
      current = false;
      controller.dispose();
    };
  }, [controller, ownerId]);

  useEffect(() => {
    if (!loaded || !ownerId) return;
    let current = true;
    void (async () => {
      try {
        const saved = await readConversionInputs(ownerId, presentation);
        if (!current) return;
        if (
          saved &&
          controller.restoreInputs(saved, initialInputVersion.current)
        ) {
          if (queryVersion.current === initialQueryVersion.current)
            setQuery(saved.query);
        }
        setReadError(false);
        setRestored(true);
      } catch {
        if (current) setReadError(true);
      } finally {
        if (current) setReading(false);
      }
    })();
    return () => {
      current = false;
    };
  }, [controller, loaded, ownerId, presentation, readAttempt]);

  useEffect(() => {
    if (!restored || !ownerId || storageEpoch === null) return;
    saveQueue.current = saveQueue.current
      .catch(() => undefined)
      .then(() =>
        writeConversionInputs(
          ownerId,
          presentation,
          {
            source,
            output,
            selection,
            dialect,
            slideLevel,
            documentOptions,
            inputsChanged,
            activeJobId,
            selectedRecentJobId,
          },
          query,
          storageEpoch,
        ),
      )
      .then(
        () => setStorageError(false),
        () => setStorageError(true),
      );
  }, [
    restored,
    ownerId,
    storageEpoch,
    presentation,
    source,
    output,
    selection,
    dialect,
    slideLevel,
    documentOptions,
    inputsChanged,
    activeJobId,
    selectedRecentJobId,
    query,
  ]);

  async function openComposer(create: () => Promise<string | undefined>) {
    if (!ownerId) return;
    if (!restored && state.source) return;
    try {
      await saveQueue.current;
      if (restored && storageEpoch !== null) {
        await writeConversionInputs(
          ownerId,
          presentation,
          {
            source,
            output,
            selection,
            dialect,
            slideLevel,
            documentOptions,
            inputsChanged,
            activeJobId,
            selectedRecentJobId,
          },
          query,
          storageEpoch,
        );
        setStorageError(false);
      }
    } catch {
      setStorageError(true);
      if (state.source) return;
    }
    const id = await create();
    if (id) {
      const link = document.createElement("a");
      link.href = withBasePath(`/composer?draft=${encodeURIComponent(id)}`);
      link.click();
    }
  }

  useEffect(() => {
    if (state.phase !== "ready") return;
    const timer = setTimeout(() => void controller.searchTemplates(query), 250);
    return () => clearTimeout(timer);
  }, [controller, query, state.phase]);

  const hasInactiveJobs = state.recent.some(
    (job) => job.id !== displayedJobId && isJobPending(job),
  );
  useEffect(() => {
    if (!hasInactiveJobs) return;
    const request = new AbortController();
    const refresh = async () => {
      await controller.refreshInactiveJobs(request.signal);
      if (!request.signal.aborted) timer = window.setTimeout(refresh, 3000);
    };
    let timer = window.setTimeout(refresh, 3000);
    return () => {
      request.abort();
      window.clearTimeout(timer);
    };
  }, [controller, hasInactiveJobs]);

  async function submit(confirm = false) {
    const before = controller.snapshot().active?.id;
    await controller.submit(confirm);
    const accepted = controller.snapshot().active;
    if (accepted && accepted.id !== before) scrollMobile(jobPanel.current);
    if (sourceRequired && controller.snapshot().error === SOURCE_REQUIRED)
      scrollMobile(sourcePanel.current);
  }

  async function download(id?: string) {
    const result = await controller.download(id);
    if (result) saveDownload(result);
  }

  async function openRecent(jobId: string) {
    const request = ++recentRequest.current;
    const job = await controller.openJob(jobId, true);
    if (job && request === recentRequest.current) setRecentReveal({ jobId });
  }

  const changed =
    (presentation
      ? Number(dialect !== "auto") + Number(slideLevel !== 2)
      : Object.entries(documentOptions ?? {}).filter(
          ([name, value]) =>
            value != null &&
            (name !== "pdf_profile" || supportsPdfProfile(output)),
        ).length) + Number(state.strict ?? false);
  const recent = state.recent;
  const actionError = state.actionError;
  const errorInJobCard =
    actionError &&
    actionError.action !== "recent-download" &&
    !state.submitting &&
    actionError.jobId === displayedJobId;
  const errorInRecent =
    actionError &&
    !errorInJobCard &&
    recent.some((job) => job.id === actionError.jobId);

  const pickFiles = (event: ChangeEvent<HTMLInputElement>) => {
    void controller.selectFiles(selectedFiles(event.target.files ?? []));
    event.target.value = "";
  };

  if (authState.phase !== "authenticated") return null;
  return (
    <AppShell
      current={presentation ? "Presentations" : "Convert"}
      user={authState.user}
      pending={authState.pending}
      onLogout={() => {
        void auth.logout();
      }}
    >
      <h1>{presentation ? "Create slides" : "Convert Markdown"}</h1>
      {readError && (
        <Alert tone="danger">
          Saved browser inputs could not be loaded. Your current selection is
          still available. Try loading them again before opening Composer.
          <Button
            disabled={reading}
            onClick={() => {
              setReading(true);
              setReadAttempt((value) => value + 1);
            }}
            type="button"
          >
            {reading ? "Loading saved inputs…" : "Try loading saved inputs"}
          </Button>
        </Alert>
      )}
      {storageError && state.source && (
        <Alert tone="danger">
          Your selected file could not be saved in this browser. Free browser
          storage and choose the file again before opening Composer.
        </Alert>
      )}
      {state.phase === "loading" && (
        <p aria-live="polite">Loading conversion options…</p>
      )}
      {state.phase === "unavailable" && (
        <section aria-labelledby="conversion-unavailable">
          <h2 id="conversion-unavailable">Conversion is unavailable</h2>
          <Alert tone="danger">
            Conversion options could not be loaded. Try again shortly.
          </Alert>
          <Button type="button" onClick={() => void controller.load()}>
            Try again
          </Button>
        </section>
      )}
      {state.phase === "ready" && (
        <div className="grid items-start gap-8 pb-[calc(4.5rem+env(safe-area-inset-bottom))] lg:grid-cols-[minmax(0,1fr)_22rem] lg:pb-0">
          <form
            aria-busy={state.submitting}
            className="grid min-w-0 gap-4"
            onSubmit={(event: FormEvent) => {
              event.preventDefault();
              void submit();
            }}
          >
            {state.error && !sourceRequired && (
              <Alert tone="danger">{state.error}</Alert>
            )}
            {actionError && !errorInJobCard && !errorInRecent && (
              <Alert tone="danger">{actionError.message}</Alert>
            )}
            <section
              aria-labelledby="source-heading"
              className="grid scroll-mb-[calc(4.5rem+env(safe-area-inset-bottom))] gap-2"
              id={sourceId}
              ref={sourcePanel}
            >
              <h2 id="source-heading">Source</h2>
              <div
                className={`grid gap-2 rounded-card border-[1.5px] border-dashed p-4 ${sourceRequired ? "border-danger bg-surface" : dragging ? "border-accent bg-accent-wash" : "border-control-line bg-surface"} ${source ? "" : "min-h-36 content-center"}`}
                data-source-dropzone
                onDragEnter={(event) => {
                  event.preventDefault();
                  setDragging(true);
                }}
                onDragLeave={(event) => {
                  if (
                    !event.currentTarget.contains(
                      event.relatedTarget as Node | null,
                    )
                  )
                    setDragging(false);
                }}
                onDragOver={(event) => event.preventDefault()}
                onDrop={(event: DragEvent<HTMLDivElement>) => {
                  event.preventDefault();
                  setDragging(false);
                  void droppedFiles(event.dataTransfer).then(
                    (files) => controller.selectFiles(files),
                    () =>
                      controller.selectFiles(
                        selectedFiles(event.dataTransfer.files),
                      ),
                  );
                }}
              >
                <div aria-live="polite">
                  {state.packaging ? (
                    <p>Packaging the selected files…</p>
                  ) : source ? (
                    <>
                      <p className="font-mono text-sm wrap-anywhere">
                        {source.name}
                      </p>
                      <p className="font-mono text-xs text-muted">
                        {formatBytes(source.size)}
                      </p>
                    </>
                  ) : (
                    <>
                      <p className="font-semibold">
                        Drop a Markdown file, ZIP, or folder
                      </p>
                      {state.maximumBytes !== undefined && (
                        <p className="text-[13px]/[18px] text-muted">
                          Up to {formatBytes(state.maximumBytes)}
                        </p>
                      )}
                    </>
                  )}
                </div>
                <div className="flex flex-wrap items-center gap-2 max-sm:gap-x-3">
                  <FilePick
                    accept={SOURCE_ACCEPT}
                    aria-describedby={
                      sourceRequired ? sourceErrorId : undefined
                    }
                    aria-invalid={sourceRequired || undefined}
                    aria-label="Source file"
                    aria-required="true"
                    choose={source ? "Change" : "Choose files"}
                    multiple
                    name="source"
                    onChange={pickFiles}
                  />
                  <FilePick
                    aria-describedby={
                      sourceRequired ? sourceErrorId : undefined
                    }
                    aria-invalid={sourceRequired || undefined}
                    aria-label="Markdown folder"
                    choose="Choose folder"
                    multiple
                    name="source-folder"
                    onChange={pickFiles}
                    ref={folderInput}
                  />
                  {source && (inputsChanged || !hasComposerResult) && (
                    <Button
                      className="max-sm:-ml-2.5"
                      disabled={
                        state.composerPending || storageError || !restored
                      }
                      onClick={() =>
                        void openComposer(() =>
                          controller.createComposerDraft(),
                        )
                      }
                      size="sm"
                      variant="ghost"
                    >
                      {state.composerPending
                        ? "Creating Composer draft…"
                        : "Open in Composer"}
                    </Button>
                  )}
                </div>
              </div>
              {sourceRequired && (
                <p
                  className="text-sm text-danger"
                  id={sourceErrorId}
                  role="alert"
                >
                  {SOURCE_REQUIRED}
                </p>
              )}
            </section>
            <fieldset className="grid gap-2">
              <legend className="mb-2 text-[18px]/[24px] font-semibold">
                Output
              </legend>
              <div className="segmented flex-wrap">
                {(presentation
                  ? (["pptx", "pptx-bundle"] as const)
                  : (["docx", "pdf", "html", "odt", "both"] as const)
                ).map((format) => (
                  <label
                    className={
                      presentation
                        ? "cursor-pointer"
                        : "inline-flex cursor-pointer items-center justify-center whitespace-nowrap max-[359px]:px-1.5 max-sm:min-h-10"
                    }
                    key={format}
                  >
                    <input
                      checked={output === format}
                      className="sr-only"
                      name="output"
                      onChange={() => controller.setOutput(format)}
                      type="radio"
                      value={format}
                    />
                    {outputLabels[format]}
                  </label>
                ))}
              </div>
              {output === "pptx-bundle" && (
                <p className="text-[13px]/[18px] text-muted">
                  The ZIP includes the original Markdown and its assets.
                </p>
              )}
              {output === "both" && (
                <p className="text-[13px]/[18px] text-muted">
                  Downloads as one ZIP containing both files.
                </p>
              )}
            </fieldset>
            <section aria-labelledby="template-heading" className="grid gap-2">
              <h2 id="template-heading">Template</h2>
              <details
                data-template-picker
                className="rounded-control border border-control-line bg-surface"
                onToggle={(event) => {
                  if (event.currentTarget.open)
                    event.currentTarget.querySelector("input")?.focus();
                }}
                ref={templatePicker}
              >
                <summary
                  aria-describedby={
                    showTemplateHint ? templateHintId : undefined
                  }
                  aria-label={
                    templateProvenance
                      ? `${templateName}, ${templateProvenance}`
                      : undefined
                  }
                  className="flex h-10 list-none items-center justify-between gap-2 px-3 text-sm/5 font-medium"
                >
                  <span className="min-w-0 flex-1 truncate">
                    {templateName}
                  </span>
                  {templateProvenance && (
                    <span className="shrink-0 text-xs font-normal text-muted">
                      {templateProvenance}
                    </span>
                  )}
                  <Chevron className="disclosure-chevron shrink-0" />
                </summary>
                <div
                  className="grid gap-2 border-t border-line p-3"
                  onKeyDown={(event) => {
                    if (event.key === "Escape" && templatePicker.current) {
                      templatePicker.current.open = false;
                      templatePicker.current.querySelector("summary")?.focus();
                    }
                  }}
                >
                  <label className="grid gap-1 text-sm font-medium">
                    Search active templates
                    <input
                      autoComplete="off"
                      onChange={(event) => {
                        queryVersion.current += 1;
                        setQuery(event.target.value);
                      }}
                      type="search"
                      value={query}
                    />
                  </label>
                  {state.templateSearchError && (
                    <Alert tone="danger">{state.templateSearchError}</Alert>
                  )}
                  <div
                    aria-live="polite"
                    aria-busy={state.searching}
                    className="text-sm text-muted"
                  >
                    {state.searching
                      ? "Searching templates…"
                      : !state.templates.length && query
                        ? "No active templates match your search."
                        : null}
                  </div>
                  <ul
                    aria-label="Template search results"
                    className="max-h-44 overflow-y-auto"
                  >
                    {selection && (
                      <li>
                        <Button
                          className="w-full justify-start"
                          onClick={() => {
                            controller.choosePandocDefault();
                            templatePicker.current
                              ?.querySelector("summary")
                              ?.focus();
                            if (templatePicker.current)
                              templatePicker.current.open = false;
                          }}
                          size="sm"
                          variant="ghost"
                        >
                          Use Pandoc default
                        </Button>
                      </li>
                    )}
                    {state.templates.map((template) => (
                      <li key={template.id}>
                        <Button
                          className="w-full justify-start text-left"
                          disabled={!template.current_version_id}
                          onClick={() => {
                            controller.chooseTemplate(template);
                            templatePicker.current
                              ?.querySelector("summary")
                              ?.focus();
                            if (templatePicker.current)
                              templatePicker.current.open = false;
                          }}
                          size="sm"
                          variant="ghost"
                        >
                          <span className="grid gap-0.5">
                            <span>{template.name}</span>
                            {template.description && (
                              <span className="text-xs font-normal text-muted">
                                {template.description}
                              </span>
                            )}
                          </span>
                        </Button>
                      </li>
                    ))}
                  </ul>
                </div>
              </details>
              {showTemplateHint && (
                <p
                  className="text-[13px]/[18px] text-muted"
                  id={templateHintId}
                >
                  Template styles don&apos;t apply to HTML.
                </p>
              )}
              <span className="sr-only" aria-live="polite">
                {templateProvenance
                  ? `${templateProvenance} template`
                  : selection
                    ? "Selected template"
                    : ""}
              </span>
            </section>
            <div className="relative">
              <details>
                <summary
                  className={
                    presentation && source
                      ? "min-[375px]:min-h-11 min-[375px]:w-fit min-[375px]:max-w-[calc(100%_-_10rem)]"
                      : undefined
                  }
                >
                  <span>Advanced</span>
                  {changed > 0 && (
                    <span className="text-muted">{changed} changed</span>
                  )}
                </summary>
                <div className="grid gap-5 border-t border-line py-3 [&_label]:text-sm [&_label]:font-medium">
                  {presentation ? (
                    <PresentationControls
                      controller={controller}
                      state={state}
                    />
                  ) : (
                    <DocumentOptionFields
                      disabled={state.submitting}
                      inheritLabel="Use template default"
                      onChange={(options) =>
                        controller.setDocumentOptions(options)
                      }
                      options={documentOptions}
                      showPdfProfile={supportsPdfProfile(output)}
                    />
                  )}
                  <label className="flex items-center gap-2 text-sm">
                    <input
                      checked={state.strict ?? false}
                      disabled={state.submitting}
                      onChange={(event) =>
                        controller.setStrict(event.target.checked)
                      }
                      type="checkbox"
                    />
                    Fail on input warnings
                  </label>
                </div>
              </details>
              {presentation && source && (
                <PresentationPreview
                  controller={controller}
                  outlineId={outlineId}
                  state={state}
                />
              )}
            </div>
            {state.archiveConfirmation && (
              <Alert tone="warning">{state.archiveConfirmation}</Alert>
            )}
            <div className="fixed inset-x-0 bottom-0 z-20 border-t border-line bg-canvas px-4 pt-2 pb-[max(0.5rem,env(safe-area-inset-bottom))] lg:sticky lg:bottom-4 lg:w-fit lg:rounded-control lg:border-0 lg:bg-transparent lg:p-0">
              {state.archiveConfirmation ? (
                <Button
                  aria-controls={`${sourceId} ${jobPanelId}`}
                  className="h-11 w-full lg:h-10 lg:w-auto"
                  onClick={() => void submit(true)}
                  variant="primary"
                >
                  Confirm and start conversion
                </Button>
              ) : (
                <Button
                  aria-controls={`${sourceId} ${jobPanelId}`}
                  className="h-11 w-full lg:h-10 lg:w-auto"
                  disabled={state.submitting || state.packaging}
                  type="submit"
                  variant={submitSecondary ? "secondary" : "primary"}
                >
                  {submitLabel}
                </Button>
              )}
            </div>
            {state.notice && <p aria-live="polite">{state.notice}</p>}
          </form>
          <aside
            aria-label="Conversion status and history"
            className="min-w-0 space-y-4"
          >
            <div
              className="scroll-mb-[calc(4.5rem+env(safe-area-inset-bottom))]"
              id={jobPanelId}
              ref={jobPanel}
            >
              <JobCard
                cancelling={state.cancelling}
                submittingFilename={state.submitting ? source?.name : undefined}
                actionError={errorInJobCard ? actionError : undefined}
                hideSlideLayout={Boolean(state.plan)}
                selected={selectedConversion}
                composerAction={
                  hasComposerResult && (
                    <Button
                      disabled={
                        state.composerPending ||
                        ((storageError || !restored) && Boolean(source))
                      }
                      onClick={() =>
                        void openComposer(() =>
                          controller.handoffActiveResult(),
                        )
                      }
                      variant="ghost"
                    >
                      {state.composerPending
                        ? "Creating Composer draft…"
                        : "Open result in Composer"}
                    </Button>
                  )
                }
                job={active}
                onCancel={() => void controller.cancel()}
                onDownload={() => void download()}
              />
            </div>
            <div
              className="scroll-mb-[calc(4.5rem+env(safe-area-inset-bottom))]"
              hidden={!state.plan}
              id={outlineId}
              ref={outlinePanel}
            >
              {state.plan && <PresentationOutline plan={state.plan} />}
            </div>
            <section aria-labelledby="recent-heading" className="space-y-2">
              <h2 id="recent-heading">Recent</h2>
              {recent.length ? (
                <ItemList
                  className="grid grid-cols-[minmax(0,1fr)_5rem_2rem] gap-x-2 px-4"
                  label="Recent conversions"
                >
                  {recent.map((job) => (
                    <li
                      className="col-span-full -mx-4 grid min-h-12 grid-cols-subgrid items-center px-4 not-data-selected:focus-within:bg-subtle not-data-selected:hover:bg-subtle data-selected:bg-accent-wash data-selected:first:rounded-t-card data-selected:last:rounded-b-card"
                      data-selected={job.id === displayedJobId ? "" : undefined}
                      key={job.id}
                    >
                      <Button
                        aria-controls={jobPanelId}
                        aria-label={`${jobFilename(job)}, ${outputLabels[job.output]}, ${job.state}, ${formatRecent(job.created_at)}`}
                        aria-pressed={job.id === displayedJobId}
                        className="col-span-2 grid min-w-0 grid-cols-subgrid items-center px-0 text-left hover:bg-transparent max-lg:h-auto max-lg:min-h-11 max-lg:self-stretch"
                        onClick={() => void openRecent(job.id)}
                        size="sm"
                        data-job-id={job.id}
                        title={jobFilename(job)}
                        variant="ghost"
                      >
                        <span className="grid min-w-0 font-mono font-normal">
                          <span className="truncate text-[13px]/[18px]">
                            {jobFilename(job)}
                          </span>
                          <span className="truncate text-xs/[16px] text-muted">
                            {outputLabels[job.output]}
                          </span>
                        </span>
                        <span className="grid justify-items-end gap-0.5">
                          <StatusPill compact state={job.state} />
                          <time
                            className="text-right text-xs whitespace-nowrap text-muted tabular-nums"
                            dateTime={job.created_at}
                          >
                            {formatRecent(job.created_at)}
                          </time>
                        </span>
                      </Button>
                      {job.state === "succeeded" ? (
                        <Button
                          aria-label={`Download ${jobFilename(job)} (${outputLabels[job.output]})`}
                          className="self-center px-0 hover:bg-transparent max-lg:h-auto max-lg:min-h-11 max-lg:self-stretch"
                          onClick={() => void download(job.id)}
                          size="sm"
                          variant="ghost"
                        >
                          <svg
                            aria-hidden="true"
                            className="size-4 shrink-0"
                            fill="none"
                            viewBox="0 0 16 16"
                            stroke="currentColor"
                            strokeWidth="1.5"
                          >
                            <path d="M8 2v8m-3-3 3 3 3-3M3 11v3h10v-3" />
                          </svg>
                        </Button>
                      ) : (
                        <span aria-hidden="true" />
                      )}
                      {errorInRecent && actionError?.jobId === job.id && (
                        <div className="col-span-full pb-2">
                          <Alert tone="danger">{actionError.message}</Alert>
                        </div>
                      )}
                    </li>
                  ))}
                </ItemList>
              ) : (
                <p className="ui-card p-4 text-sm text-muted">
                  No recent conversions.
                </p>
              )}
            </section>
          </aside>
        </div>
      )}
    </AppShell>
  );
}
