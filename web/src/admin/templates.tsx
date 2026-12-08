"use client";

import { withBasePath } from "../base-path";
import {
  type FormEvent,
  useCallback,
  useEffect,
  useId,
  useMemo,
  useRef,
  useState,
} from "react";
import { flushSync } from "react-dom";
import type {
  TemplateAdministrationContextResponse,
  DocumentOptions,
  TemplateKind,
  TemplateVersionResponse,
} from "../api/generated/types.gen";
import {
  DocumentOptionFields,
  readDocumentOptions,
} from "../conversion/document-options";
import type { EffectiveUser } from "../auth/controller";
import {
  Alert,
  Badge,
  Button,
  Dialog,
  FilePick,
  ItemList,
  ListRow,
  RowMenu,
  LoadingStatus,
  TextField,
} from "../../components/primitives";
import { formatBytes } from "../format";
import { AdministrationApi, type CatalogueTemplate } from "./api";
import { ApiError } from "../api/transport";
import { useStableVoidCallback } from "./hooks";
import {
  administrationError,
  readTemplateDownload,
  RequestFence,
  saveTemplateDownload,
} from "./operations";

interface ManagedTemplate {
  etag: string;
  template: CatalogueTemplate;
  versions: TemplateVersionResponse[];
}

type Confirmation = "archive" | "delete" | undefined;
const defaultAdministrationApi = new AdministrationApi();

function DefaultPresentationLink({ className }: { className: string }) {
  return (
    <a
      className={`ui-button ${className}`}
      data-size="sm"
      data-variant="ghost"
      href={withBasePath("/api/v1/presentation-reference")}
    >
      Default .pptx
    </a>
  );
}

function CslSelector({ children }: { children: string }) {
  return (
    <p className="font-mono text-[13px] break-all text-muted">
      CSL selector <code>{children}</code>
    </p>
  );
}

function canViewCslSelector(template: CatalogueTemplate): boolean {
  return (
    template.kind === "csl" &&
    template.status === "active" &&
    Boolean(template.current_version_id)
  );
}

export function TemplatesWorkspace({
  api = defaultAdministrationApi,
  expire,
  user,
}: {
  api?: AdministrationApi;
  expire: () => void;
  user: EffectiveUser;
}) {
  const fence = useRef(new RequestFence());
  const managementIntent = useRef(0);
  const activeOperationScope = useRef<"management" | "library" | null>(null);
  const managementTrigger = useRef<HTMLElement | null>(null);
  const searchField = useRef<HTMLInputElement>(null);
  const expireSession = useStableVoidCallback(expire);
  const createFormId = useId();
  const [templates, setTemplates] = useState<CatalogueTemplate[]>([]);
  const [context, setContext] =
    useState<TemplateAdministrationContextResponse>();
  const [managed, setManaged] = useState<ManagedTemplate>();
  const [viewedSelector, setViewedSelector] = useState<{
    templateName: string;
    value: string;
  }>();
  const [query, setQuery] = useState("");
  const [creating, setCreating] = useState(false);
  const [createKind, setCreateKind] = useState<TemplateKind | "csl">("docx");
  const [kindFilter, setKindFilter] = useState("all");
  const [mine, setMine] = useState(false);
  const [status, setStatus] = useState<"all" | "active" | "archived">("all");
  const [loading, setLoading] = useState(true);
  const [managing, setManaging] = useState(false);
  const [savingManagement, setSavingManagement] = useState(false);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<string>();
  const [notice, setNotice] = useState<string>();
  const [confirmation, setConfirmation] = useState<Confirmation>();

  useEffect(() => {
    if (managed || managing || !managementTrigger.current) return;
    const trigger = managementTrigger.current;
    managementTrigger.current = null;
    (trigger.isConnected ? trigger : searchField.current)?.focus();
  }, [managed, managing]);

  const load = useCallback(
    async (activeRequest?: {
      controller: AbortController;
      generation: number;
    }): Promise<boolean> => {
      const request = activeRequest ?? fence.current.startRead();
      setLoading(true);
      try {
        const [library, selection] = await Promise.all([
          api.allTemplates({}, request.controller.signal),
          api.templateContext(request.controller.signal),
        ]);
        if (!fence.current.current(request.generation)) return false;
        setTemplates(library);
        setContext(selection);
        setError(undefined);
        return true;
      } catch (reason) {
        if (!fence.current.current(request.generation)) return false;
        setError(
          administrationError(
            reason,
            expireSession,
            "Templates could not be loaded. Try again.",
          ),
        );
        return false;
      } finally {
        if (fence.current.current(request.generation)) setLoading(false);
      }
    },
    [api, expireSession],
  );

  useEffect(() => {
    const activeFence = fence.current;
    let disposed = false;
    void Promise.resolve().then(() => {
      if (!disposed) void load();
    });
    return () => {
      disposed = true;
      activeFence.dispose();
    };
  }, [load]);

  const visible = useMemo(() => {
    const normalized = query.trim().toLocaleLowerCase();
    return templates.filter((template) => {
      if (kindFilter !== "all" && (template.kind ?? "docx") !== kindFilter)
        return false;
      if (mine && template.owner_id !== user.id) return false;
      if (status !== "all" && template.status !== status) return false;
      if (!normalized) return true;
      return [
        template.name,
        template.description,
        template.owner_username,
      ].some((value) => value.toLocaleLowerCase().includes(normalized));
    });
  }, [kindFilter, mine, query, status, templates, user.id]);

  async function fetchManaged(
    templateId: string,
    signal: AbortSignal,
  ): Promise<ManagedTemplate | undefined> {
    const [snapshot, versions] = await Promise.all([
      api.template(templateId, signal),
      api.versions(templateId, signal),
    ]);
    if (!snapshot.etag) return undefined;
    return { etag: snapshot.etag, template: snapshot.data, versions };
  }

  async function manage(
    template: CatalogueTemplate,
    actionButton: HTMLButtonElement,
    action?: Confirmation,
  ): Promise<void> {
    const intent = ++managementIntent.current;
    const request = fence.current.startRead();
    activeOperationScope.current = "management";
    managementTrigger.current =
      actionButton.closest("details")?.querySelector("summary") ?? null;
    setManaging(true);
    setError(undefined);
    try {
      const snapshot = await fetchManaged(
        template.id,
        request.controller.signal,
      );
      if (
        !fence.current.current(request.generation) ||
        managementIntent.current !== intent
      )
        return;
      if (!snapshot) {
        setManaged(undefined);
        setError(
          "The server did not provide the template revision. Reload and try again.",
        );
        return;
      }
      setManaged(snapshot);
      setConfirmation(action);
    } catch (reason) {
      if (
        !fence.current.current(request.generation) ||
        managementIntent.current !== intent
      )
        return;
      setError(
        administrationError(
          reason,
          expireSession,
          "The template could not be loaded. Try again.",
        ),
      );
    } finally {
      if (managementIntent.current === intent) setManaging(false);
      if (fence.current.current(request.generation))
        activeOperationScope.current = null;
    }
  }

  async function mutation(
    action: (signal: AbortSignal) => Promise<unknown>,
    success: string,
    afterReload?: () => void,
    scope: "management" | "library" = "library",
  ): Promise<boolean> {
    const request = fence.current.startMutation();
    if (!request) return false;
    activeOperationScope.current = scope;
    const selectedIntent = managementIntent.current;
    setPending(true);
    if (scope === "management") setSavingManagement(true);
    setError(undefined);
    setNotice(undefined);
    try {
      await action(request.controller.signal);
      if (!fence.current.current(request.generation)) return false;
      const reloaded = await load(request);
      if (!reloaded) {
        if (fence.current.finishMutation(request.generation)) setPending(false);
        return false;
      }
      afterReload?.();
      if (!fence.current.finishMutation(request.generation)) return false;
      if (confirmation) flushSync(() => setConfirmation(undefined));
      setPending(false);
      setManaged(undefined);
      setNotice(success);
      return true;
    } catch (reason) {
      if (scope === "management") setSavingManagement(false);
      if (reason instanceof ApiError && reason.status === 412 && managed) {
        setConfirmation(undefined);
        try {
          const latest = await fetchManaged(
            managed.template.id,
            request.controller.signal,
          );
          if (!fence.current.finishMutation(request.generation)) return false;
          setPending(false);
          if (managementIntent.current !== selectedIntent) return false;
          if (!latest) {
            setManaged(undefined);
            setError(
              "The server did not provide the template revision. Reload and try again.",
            );
            return false;
          }
          setManaged(latest);
          setError(
            "This item changed on the server. Review the latest version and try again.",
          );
        } catch (refreshReason) {
          if (!fence.current.finishMutation(request.generation)) return false;
          setPending(false);
          if (managementIntent.current !== selectedIntent) return false;
          setManaged(undefined);
          setError(
            administrationError(
              refreshReason,
              expireSession,
              "The latest template could not be loaded. Reload and try again.",
            ),
          );
        }
        return false;
      }
      if (!fence.current.finishMutation(request.generation)) return false;
      setPending(false);
      setError(
        administrationError(
          reason,
          expireSession,
          "The template change could not be completed. Try again.",
        ),
      );
      return false;
    } finally {
      if (scope === "management" && fence.current.current(request.generation))
        setSavingManagement(false);
      if (fence.current.current(request.generation))
        activeOperationScope.current = null;
    }
  }

  async function downloadTemplate(
    templateId: string,
    versionId?: string,
  ): Promise<void> {
    const request = fence.current.startMutation();
    if (!request) return;
    activeOperationScope.current = versionId ? "management" : "library";
    setPending(true);
    setError(undefined);
    setNotice(undefined);
    try {
      const response = await api.templateContent(
        templateId,
        versionId,
        request.controller.signal,
      );
      const download = await readTemplateDownload(response);
      if (!fence.current.finishMutation(request.generation)) return;
      setPending(false);
      saveTemplateDownload(download);
    } catch (reason) {
      if (!fence.current.finishMutation(request.generation)) return;
      setPending(false);
      setError(
        administrationError(
          reason,
          expireSession,
          "The template could not be downloaded. Try again.",
        ),
      );
    } finally {
      if (fence.current.current(request.generation))
        activeOperationScope.current = null;
    }
  }

  function validateFile(
    file: File | undefined,
    kind = "docx",
  ): string | undefined {
    if (!file || file.size === 0)
      return `Choose one non-empty ${kind.toUpperCase()} file.`;
    if (!file.name.toLocaleLowerCase().endsWith(`.${kind}`))
      return `Choose a file with the .${kind} extension.`;
    if (context && file.size > context.template_max_archive_bytes)
      return `The selected file exceeds the configured ${formatBytes(context.template_max_archive_bytes)} limit.`;
    return undefined;
  }

  async function createTemplate(
    event: FormEvent<HTMLFormElement>,
  ): Promise<void> {
    event.preventDefault();
    const formElement = event.currentTarget;
    const form = new FormData(formElement);
    const content = formElement.elements.namedItem("content");
    const file =
      content instanceof HTMLInputElement ? content.files?.[0] : undefined;
    const validation = validateFile(file, createKind);
    if (validation || !file) {
      setError(validation);
      return;
    }
    await mutation(
      (signal) =>
        api.create(
          {
            content: file,
            kind: createKind,
            description: String(form.get("description") ?? ""),
            expectedFonts: String(form.get("expected-fonts") ?? ""),
            documentOptions:
              createKind === "docx" ? readDocumentOptions(form) : undefined,
            name: String(form.get("name") ?? ""),
          },
          signal,
        ),
      "Template created.",
      () => {
        formElement.reset();
        setCreating(false);
      },
    );
  }

  const canManageTemplate = (template: CatalogueTemplate) =>
    user.role === "admin" ||
    (template.kind !== "csl" && template.owner_id === user.id);
  const canManage = managed && canManageTemplate(managed.template);

  function closeManagement() {
    if (savingManagement) return;
    managementIntent.current += 1;
    if (activeOperationScope.current === "management") {
      fence.current.dispose();
      activeOperationScope.current = null;
      setPending(false);
      setLoading(false);
    }
    setConfirmation(undefined);
    setManaged(undefined);
  }

  return (
    <section className="space-y-6" aria-labelledby="templates-title">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h1 id="templates-title">Templates</h1>
        <div className="flex flex-wrap items-center gap-2">
          <DefaultPresentationLink className="hidden sm:inline-flex" />
          <Button
            disabled={pending || managing}
            onClick={() => {
              setError(undefined);
              setCreating(true);
            }}
            variant="primary"
          >
            New template
          </Button>
          <DefaultPresentationLink className="sm:hidden" />
        </div>
      </div>
      {error && !creating && !managed && <Alert tone="danger">{error}</Alert>}
      {notice && <Alert tone="success">{notice}</Alert>}
      <Dialog
        closeDisabled={pending}
        size="form"
        footer={
          <>
            <Button disabled={pending} onClick={() => setCreating(false)}>
              Cancel
            </Button>
            <Button
              disabled={pending}
              form={createFormId}
              type="submit"
              variant="primary"
            >
              {pending ? "Saving…" : "Create template"}
            </Button>
          </>
        }
        onClose={() => {
          if (!pending) setCreating(false);
        }}
        open={creating}
        title="New template"
      >
        {error && creating && <Alert tone="danger">{error}</Alert>}
        <form
          id={createFormId}
          className="grid gap-4"
          onSubmit={(event) => void createTemplate(event)}
        >
          <label className="grid gap-2">
            Template format
            <select
              value={createKind}
              disabled={pending}
              onChange={(event) =>
                setCreateKind(event.target.value as TemplateKind | "csl")
              }
            >
              <option value="docx">Word (DOCX)</option>
              <option value="pptx">PowerPoint (PPTX)</option>
              {user.role === "admin" && (
                <option value="csl">Citation style (CSL)</option>
              )}
            </select>
          </label>
          <TextField disabled={pending} label="Name" name="name" required />
          <label className="grid gap-2 font-medium">
            Description
            <textarea
              className="font-normal"
              disabled={pending}
              name="description"
              required
            />
          </label>
          {createKind !== "csl" && (
            <TextField
              disabled={pending}
              label="Expected fonts"
              placeholder="Comma separated"
              name="expected-fonts"
            />
          )}
          <div className="grid gap-1">
            <FilePick
              accept={`.${createKind}`}
              aria-label={`${createKind.toUpperCase()} file`}
              choose={`Choose ${createKind.toUpperCase()} file`}
              disabled={pending}
              name="content"
              required
              showFilename
            />
            {context && (
              <p className="text-[13px] text-muted">
                {createKind.toUpperCase()} · up to{" "}
                {formatBytes(context.template_max_archive_bytes)}
              </p>
            )}
          </div>
          {createKind === "docx" && (
            <details>
              <summary className="text-sm font-medium">
                Document structure
              </summary>
              <DocumentOptionFields
                disabled={pending}
                inheritLabel="Use built-in default"
                legendClassName="sr-only"
              />
            </details>
          )}
        </form>
      </Dialog>
      <section className="space-y-4" aria-labelledby="library-title">
        <h2 className="sr-only" id="library-title">
          Template library
        </h2>
        <div className="flex flex-wrap items-end gap-2">
          <div className="w-full sm:w-auto sm:flex-1">
            <TextField
              label="Search name, description, or owner"
              hideLabel
              placeholder="Search templates"
              type="search"
              name="template-search"
              ref={searchField}
              value={query}
              onChange={(event) => setQuery(event.target.value)}
            />
          </div>
          <label className="grid gap-1 text-sm font-medium">
            <span className="sr-only">Format</span>
            <select
              aria-label="Filter template format"
              value={kindFilter}
              onChange={(event) => setKindFilter(event.target.value)}
            >
              <option value="all">All formats</option>
              <option value="docx">Word</option>
              <option value="pptx">PowerPoint</option>
              <option value="csl">Citation style</option>
            </select>
          </label>
          <label className="grid gap-1 text-sm font-medium">
            <span className="sr-only">Status</span>
            <select
              value={status}
              onChange={(event) =>
                setStatus(event.target.value as typeof status)
              }
            >
              <option value="all">All statuses</option>
              <option value="active">Active</option>
              <option value="archived">Archived</option>
            </select>
          </label>
          <Button
            aria-pressed={mine}
            className={mine ? "bg-accent-wash text-accent" : ""}
            onClick={() => setMine((value) => !value)}
          >
            Mine
          </Button>
        </div>
        <LoadingStatus loading={loading && templates.length === 0}>
          {visible.length === 0 ? (
            <p>No templates match these filters.</p>
          ) : (
            <ItemList label="Visible templates">
              {visible.map((template) => (
                <ListRow
                  reserveMenuSlot
                  key={template.id}
                  title={<h3 className="font-semibold">{template.name}</h3>}
                  meta={
                    <>
                      <span>Owner: {template.owner_username}</span>
                      {template.description && (
                        <>
                          {" "}
                          · <span>{template.description}</span>
                        </>
                      )}
                    </>
                  }
                  tag={
                    <span className="flex flex-wrap gap-1">
                      <Badge className="font-mono dark:border dark:border-line">
                        {(template.kind ?? "docx").toUpperCase()}
                      </Badge>
                      {template.status !== "active" && (
                        <Badge>{template.status}</Badge>
                      )}
                    </span>
                  }
                  actions={
                    template.status === "active" && (
                      <Button
                        disabled={pending}
                        onClick={() => void downloadTemplate(template.id)}
                        size="sm"
                        aria-label={`Download current ${(template.kind ?? "docx").toUpperCase()} for ${template.name}`}
                      >
                        Download
                      </Button>
                    )
                  }
                  menu={
                    (canManageTemplate(template) ||
                      canViewCslSelector(template) ||
                      (template.status === "active" &&
                        (template.kind ?? "docx") === "docx")) && (
                      <RowMenu label={`More actions for ${template.name}`}>
                        {canManageTemplate(template) && (
                          <>
                            <Button
                              disabled={pending}
                              onClick={(event) =>
                                void manage(template, event.currentTarget)
                              }
                              size="sm"
                              variant="ghost"
                            >
                              Manage
                            </Button>
                            <Button
                              disabled={pending}
                              className="text-danger"
                              onClick={(event) =>
                                void manage(
                                  template,
                                  event.currentTarget,
                                  template.status === "active"
                                    ? "archive"
                                    : "delete",
                                )
                              }
                              size="sm"
                              variant="ghost"
                            >
                              {template.status === "active"
                                ? "Archive template"
                                : "Delete template permanently"}
                            </Button>
                          </>
                        )}
                        {!canManageTemplate(template) &&
                          canViewCslSelector(template) && (
                            <Button
                              onClick={() =>
                                setViewedSelector({
                                  templateName: template.name,
                                  value: `${template.id}/${template.current_version_id}`,
                                })
                              }
                              size="sm"
                              variant="ghost"
                            >
                              View CSL selector
                            </Button>
                          )}
                        {template.status === "active" &&
                          (template.kind ?? "docx") === "docx" && (
                            <>
                              <Button
                                disabled={pending}
                                onClick={() =>
                                  void mutation(
                                    (signal) =>
                                      api.setPreferred(template.id, signal),
                                    "Preferred template updated.",
                                  )
                                }
                                size="sm"
                                variant="ghost"
                              >
                                {context?.preferred_template_id === template.id
                                  ? "Preferred"
                                  : "Make preferred"}
                              </Button>
                              {user.role === "admin" && (
                                <Button
                                  disabled={pending}
                                  onClick={() =>
                                    void mutation(
                                      (signal) =>
                                        api.setFallback(template.id, signal),
                                      "System fallback updated.",
                                    )
                                  }
                                  size="sm"
                                  variant="ghost"
                                >
                                  {context?.system_fallback_template_id ===
                                  template.id
                                    ? "System fallback"
                                    : "Set system fallback"}
                                </Button>
                              )}
                            </>
                          )}
                      </RowMenu>
                    )
                  }
                />
              ))}
            </ItemList>
          )}
        </LoadingStatus>
        {context?.preferred_template_id && (
          <Button
            disabled={pending}
            onClick={() =>
              void mutation(
                (signal) => api.clearPreferred(signal),
                "Preferred template cleared.",
              )
            }
            type="button"
          >
            Clear preferred template
          </Button>
        )}
      </section>
      <Dialog
        closeDisabled={savingManagement}
        footer={
          managed &&
          canManage &&
          (managed.template.status === "active" ? (
            <Button
              className="mr-auto"
              disabled={pending}
              onClick={() => setConfirmation("archive")}
              variant="danger-outline"
              type="button"
            >
              Archive template
            </Button>
          ) : (
            <Button
              className="mr-auto"
              disabled={pending}
              onClick={() => setConfirmation("delete")}
              variant="danger-outline"
              type="button"
            >
              Delete template permanently
            </Button>
          ))
        }
        onClose={closeManagement}
        open={Boolean(canManage)}
        title={managed ? `Manage ${managed.template.name}` : "Manage template"}
        wide
      >
        {managed && canManage && (
          <div className="space-y-5">
            {error && !confirmation && <Alert tone="danger">{error}</Alert>}
            <h3 className="dialog-group">Details</h3>
            <MetadataForm
              disabled={pending}
              key={`metadata-${managed.etag}`}
              managed={managed}
              submit={(name, description, documentOptions) => {
                const options: [DocumentOptions?] = documentOptions
                  ? [documentOptions]
                  : [];
                return mutation(
                  (signal) =>
                    api.updateMetadata(
                      managed.template.id,
                      managed.etag,
                      name,
                      description,
                      signal,
                      ...options,
                    ),
                  "Template details updated.",
                  undefined,
                  "management",
                );
              }}
            />
            {managed.template.status === "active" && (
              <>
                <h3 className="dialog-group">Replace file</h3>
                <ReplacementForm
                  disabled={pending}
                  invalid={setError}
                  key={`replacement-${managed.etag}-${managed.template.current_version_id}`}
                  managed={managed}
                  validate={(file) =>
                    validateFile(file, managed.template.kind ?? "docx")
                  }
                  submit={(file, fonts) =>
                    mutation(
                      (signal) =>
                        api.replace(
                          managed.template.id,
                          managed.etag,
                          file,
                          fonts,
                          signal,
                        ),
                      "Template content replaced.",
                      undefined,
                      "management",
                    )
                  }
                />
              </>
            )}
            <h3 className="dialog-group">Versions</h3>
            <ItemList label="Template versions">
              {managed.versions.map((version) => (
                <ListRow
                  compact
                  key={version.id}
                  title={
                    <>
                      Version {version.number} · {formatBytes(version.size)}
                    </>
                  }
                  meta={
                    managed.template.kind === "csl" && (
                      <CslSelector>{`${managed.template.id}/${version.id}`}</CslSelector>
                    )
                  }
                  actions={
                    <div className="flex flex-wrap justify-end gap-2 max-sm:flex-col max-sm:items-end">
                      <Button
                        disabled={pending}
                        onClick={() =>
                          void downloadTemplate(managed.template.id, version.id)
                        }
                        size="sm"
                        type="button"
                      >
                        Download version {version.number}
                      </Button>
                      {managed.template.status === "active" &&
                        version.id !== managed.template.current_version_id && (
                          <Button
                            disabled={pending}
                            onClick={() =>
                              void mutation(
                                (signal) =>
                                  api.restore(
                                    managed.template.id,
                                    version.id,
                                    managed.etag,
                                    signal,
                                  ),
                                `Version ${version.number} restored as a new version.`,
                                undefined,
                                "management",
                              )
                            }
                            size="sm"
                            type="button"
                          >
                            Restore version {version.number}
                          </Button>
                        )}
                    </div>
                  }
                />
              ))}
            </ItemList>
          </div>
        )}
      </Dialog>
      <Dialog
        onClose={() => setViewedSelector(undefined)}
        open={viewedSelector !== undefined}
        title={
          viewedSelector
            ? `CSL selector for ${viewedSelector.templateName}`
            : "CSL selector"
        }
        wide
      >
        {viewedSelector && <CslSelector>{viewedSelector.value}</CslSelector>}
      </Dialog>
      <Dialog
        closeDisabled={pending}
        footer={
          <>
            <Button
              data-initial-focus
              disabled={pending}
              onClick={() => setConfirmation(undefined)}
            >
              Cancel
            </Button>
            <Button
              variant="danger"
              disabled={pending}
              onClick={() => {
                if (!managed || !confirmation) return;
                void mutation(
                  (signal) =>
                    confirmation === "delete"
                      ? api.delete(managed.template.id, managed.etag, signal)
                      : api.archive(managed.template.id, managed.etag, signal),
                  confirmation === "delete"
                    ? "Template deleted."
                    : "Template archived.",
                  undefined,
                  "management",
                );
              }}
              type="button"
            >
              {confirmation === "delete"
                ? "Delete permanently"
                : "Archive template"}
            </Button>
          </>
        }
        open={confirmation !== undefined}
        onClose={() => {
          if (!pending) setConfirmation(undefined);
        }}
        title={
          confirmation === "delete"
            ? "Delete template permanently?"
            : "Archive template?"
        }
      >
        <p>
          {confirmation === "delete"
            ? `Delete ${managed?.template.name} permanently? This can't be undone.`
            : `Archive ${managed?.template.name}? Archived templates cannot be selected for new conversions.`}
        </p>
        {error && confirmation && <Alert tone="danger">{error}</Alert>}
      </Dialog>
    </section>
  );
}

function MetadataForm({
  disabled,
  managed,
  submit,
}: {
  disabled: boolean;
  managed: ManagedTemplate;
  submit: (
    name: string,
    description: string,
    documentOptions?: DocumentOptions,
  ) => Promise<unknown>;
}) {
  return (
    <form
      className="grid gap-4"
      onSubmit={(event) => {
        event.preventDefault();
        const form = new FormData(event.currentTarget);
        const options = readDocumentOptions(form);
        const hasOptions =
          managed.template.document_options ||
          Object.values(options).some((value) => value !== undefined);
        void submit(
          String(form.get("metadata-name") ?? ""),
          String(form.get("metadata-description") ?? ""),
          hasOptions ? options : undefined,
        );
      }}
    >
      <TextField
        defaultValue={managed.template.name}
        label="Name"
        name="metadata-name"
        required
      />
      <label className="grid gap-2 font-medium">
        Description
        <textarea
          defaultValue={managed.template.description}
          name="metadata-description"
          required
        />
      </label>
      {(managed.template.kind ?? "docx") === "docx" && (
        <DocumentOptionFields
          disabled={disabled}
          inheritLabel="Use built-in default"
          legendClassName="dialog-group mb-3"
          options={managed.template.document_options ?? undefined}
        />
      )}
      <Button
        className="justify-self-end"
        disabled={disabled}
        size="sm"
        type="submit"
        variant="secondary"
      >
        Save details
      </Button>
    </form>
  );
}

function ReplacementForm({
  disabled,
  invalid,
  managed,
  submit,
  validate,
}: {
  disabled: boolean;
  invalid: (message: string) => void;
  managed: ManagedTemplate;
  submit: (file: File, fonts: string) => Promise<unknown>;
  validate: (file: File | undefined) => string | undefined;
}) {
  const current = managed.versions.find(
    (version) => version.id === managed.template.current_version_id,
  );
  return (
    <form
      className="grid gap-4"
      onSubmit={(event) => {
        event.preventDefault();
        const formElement = event.currentTarget;
        const form = new FormData(formElement);
        const entry = formElement.elements.namedItem("replacement");
        const file =
          entry instanceof HTMLInputElement ? entry.files?.[0] : undefined;
        const message = validate(file);
        if (!file || message) {
          invalid(message ?? "Choose one non-empty DOCX file.");
          return;
        }
        void submit(file, String(form.get("replacement-fonts") ?? ""));
      }}
    >
      {managed.template.kind !== "csl" && (
        <TextField
          defaultValue={current?.declared_fonts.join(", ") ?? ""}
          label="Expected fonts"
          placeholder="Comma separated"
          name="replacement-fonts"
        />
      )}
      <div className="flex flex-wrap items-center justify-between gap-2">
        <FilePick
          accept={`.${managed.template.kind ?? "docx"}`}
          aria-label={`Replacement ${(managed.template.kind ?? "docx").toUpperCase()}`}
          choose="Choose replacement file"
          disabled={disabled}
          name="replacement"
          required
          showFilename
          size="sm"
        />
        <Button disabled={disabled} size="sm" type="submit" variant="secondary">
          Replace content
        </Button>
      </div>
    </form>
  );
}
