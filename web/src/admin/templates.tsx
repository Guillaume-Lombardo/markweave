"use client";

import {
  type FormEvent,
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";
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
  Dialog,
  ItemList,
  LoadingStatus,
  TextField,
} from "../../components/primitives";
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
  const expireSession = useStableVoidCallback(expire);
  const [templates, setTemplates] = useState<CatalogueTemplate[]>([]);
  const [context, setContext] =
    useState<TemplateAdministrationContextResponse>();
  const [managed, setManaged] = useState<ManagedTemplate>();
  const [query, setQuery] = useState("");
  const [createKind, setCreateKind] = useState<TemplateKind | "csl">("docx");
  const [kindFilter, setKindFilter] = useState("all");
  const [mine, setMine] = useState(false);
  const [status, setStatus] = useState<"all" | "active" | "archived">("all");
  const [loading, setLoading] = useState(true);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<string>();
  const [notice, setNotice] = useState<string>();
  const [confirmation, setConfirmation] = useState<Confirmation>();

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

  async function manage(template: CatalogueTemplate): Promise<void> {
    const intent = ++managementIntent.current;
    const request = fence.current.startRead();
    activeOperationScope.current = "management";
    setLoading(true);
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
      if (fence.current.current(request.generation)) {
        setLoading(false);
        activeOperationScope.current = null;
      }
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
      setPending(false);
      setManaged(undefined);
      setConfirmation(undefined);
      setNotice(success);
      return true;
    } catch (reason) {
      if (reason instanceof ApiError && reason.status === 412 && managed) {
        try {
          const latest = await fetchManaged(
            managed.template.id,
            request.controller.signal,
          );
          if (!fence.current.finishMutation(request.generation)) return false;
          setPending(false);
          setConfirmation(undefined);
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
      return `The selected file exceeds the configured ${context.template_max_archive_bytes} byte limit.`;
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
      () => formElement.reset(),
    );
  }

  const canManage =
    managed &&
    (user.role === "admin" ||
      (managed.template.kind !== "csl" &&
        managed.template.owner_id === user.id));

  return (
    <section className="space-y-6" aria-labelledby="templates-title">
      <div>
        <h1 className="text-3xl font-semibold" id="templates-title">
          Templates
        </h1>
        <p>Manage Word and PowerPoint templates.</p>
      </div>
      {error && <Alert tone="danger">{error}</Alert>}
      {notice && <Alert>{notice}</Alert>}
      <section className="space-y-4" aria-labelledby="create-template-title">
        <h2 className="text-xl font-semibold" id="create-template-title">
          Create a template
        </h2>
        <form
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
              className="rounded-control border border-muted bg-surface px-3 py-2 font-normal"
              disabled={pending}
              name="description"
              required
            />
          </label>
          {createKind !== "csl" && (
            <TextField
              disabled={pending}
              label="Expected fonts (comma separated)"
              name="expected-fonts"
            />
          )}
          <label className="grid gap-2 font-medium">
            {createKind.toUpperCase()} file
            <input
              accept={`.${createKind}`}
              disabled={pending}
              name="content"
              required
              type="file"
            />
          </label>
          {createKind === "docx" && (
            <DocumentOptionFields
              disabled={pending}
              inheritLabel="Use built-in default"
            />
          )}
          {context && (
            <p className="text-sm text-muted">
              Maximum upload: {context.template_max_archive_bytes} bytes.
            </p>
          )}
          <button disabled={pending} type="submit">
            {pending ? "Saving…" : "Create template"}
          </button>
        </form>
      </section>
      <section className="space-y-4" aria-labelledby="library-title">
        <h2 className="text-xl font-semibold" id="library-title">
          Template library
        </h2>
        <label className="grid gap-2">
          Filter template format
          <select
            value={kindFilter}
            onChange={(event) => setKindFilter(event.target.value)}
          >
            <option value="all">All formats</option>
            <option value="docx">Word</option>
            <option value="pptx">PowerPoint</option>
            <option value="csl">Citation style</option>
          </select>
        </label>
        <TextField
          label="Search name, description, or owner"
          name="template-search"
          value={query}
          onChange={(event) => setQuery(event.target.value)}
        />
        <label>
          <input
            checked={mine}
            onChange={(event) => setMine(event.target.checked)}
            type="checkbox"
          />{" "}
          My templates
        </label>
        <label className="grid gap-2 font-medium">
          Status
          <select
            value={status}
            onChange={(event) => setStatus(event.target.value as typeof status)}
          >
            <option value="all">All</option>
            <option value="active">Active</option>
            <option value="archived">Archived</option>
          </select>
        </label>
        <LoadingStatus loading={loading}>
          {visible.length === 0 ? (
            <p>No templates match these filters.</p>
          ) : (
            <ItemList label="Visible templates">
              {visible.map((template) => (
                <li className="space-y-2 py-4" key={template.id}>
                  <h3 className="font-semibold">{template.name}</h3>
                  <p>{template.description}</p>
                  <p>
                    Owner: {template.owner_username} · Status: {template.status}
                  </p>
                  {template.kind === "csl" &&
                    template.status === "active" &&
                    template.current_version_id && (
                      <p className="break-all">
                        CSL selector{" "}
                        <code>
                          {template.id}/{template.current_version_id}
                        </code>
                      </p>
                    )}
                  <div className="flex flex-wrap gap-3">
                    {template.status === "active" && (
                      <button
                        disabled={pending}
                        onClick={() => void downloadTemplate(template.id)}
                        type="button"
                      >
                        Download current{" "}
                        {(template.kind ?? "docx").toUpperCase()}
                      </button>
                    )}
                    {template.status === "active" &&
                      (template.kind ?? "docx") === "docx" && (
                        <button
                          disabled={pending}
                          onClick={() =>
                            void mutation(
                              (signal) => api.setPreferred(template.id, signal),
                              "Preferred template updated.",
                            )
                          }
                          type="button"
                        >
                          {context?.preferred_template_id === template.id
                            ? "Preferred"
                            : "Make preferred"}
                        </button>
                      )}
                    {(user.role === "admin" ||
                      (template.kind !== "csl" &&
                        template.owner_id === user.id)) && (
                      <button
                        disabled={pending}
                        onClick={() => void manage(template)}
                        type="button"
                      >
                        Manage
                      </button>
                    )}
                    {user.role === "admin" &&
                      template.status === "active" &&
                      (template.kind ?? "docx") === "docx" && (
                        <button
                          disabled={pending}
                          onClick={() =>
                            void mutation(
                              (signal) => api.setFallback(template.id, signal),
                              "System fallback updated.",
                            )
                          }
                          type="button"
                        >
                          {context?.system_fallback_template_id === template.id
                            ? "System fallback"
                            : "Set system fallback"}
                        </button>
                      )}
                  </div>
                </li>
              ))}
            </ItemList>
          )}
        </LoadingStatus>
        {context?.preferred_template_id && (
          <button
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
          </button>
        )}
      </section>
      {managed && canManage && (
        <section className="space-y-5" aria-labelledby="manage-template-title">
          <h2 className="text-xl font-semibold" id="manage-template-title">
            Manage {managed.template.name}
          </h2>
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
          )}
          <h3 className="font-semibold">Version history</h3>
          <ItemList label="Template versions">
            {managed.versions.map((version) => (
              <li className="flex flex-wrap gap-3 py-3" key={version.id}>
                <span>
                  Version {version.number} · {version.size} bytes
                </span>
                {managed.template.kind === "csl" && (
                  <code className="break-all">
                    {managed.template.id}/{version.id}
                  </code>
                )}
                <button
                  disabled={pending}
                  onClick={() =>
                    void downloadTemplate(managed.template.id, version.id)
                  }
                  type="button"
                >
                  Download version {version.number}
                </button>
                {managed.template.status === "active" &&
                  version.id !== managed.template.current_version_id && (
                    <button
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
                      type="button"
                    >
                      Restore version {version.number}
                    </button>
                  )}
              </li>
            ))}
          </ItemList>
          <div className="flex flex-wrap gap-3">
            {managed.template.status === "active" ? (
              <button
                disabled={pending}
                onClick={() => setConfirmation("archive")}
                type="button"
              >
                Archive template
              </button>
            ) : (
              <button
                disabled={pending}
                onClick={() => setConfirmation("delete")}
                type="button"
              >
                Delete template permanently
              </button>
            )}
            <button
              onClick={() => {
                managementIntent.current += 1;
                if (activeOperationScope.current === "management") {
                  fence.current.dispose();
                  activeOperationScope.current = null;
                  setPending(false);
                  setLoading(false);
                }
                setConfirmation(undefined);
                setManaged(undefined);
              }}
              type="button"
            >
              Close management
            </button>
          </div>
        </section>
      )}
      <Dialog
        open={confirmation !== undefined}
        onClose={() => setConfirmation(undefined)}
        title={
          confirmation === "delete"
            ? "Delete template permanently?"
            : "Archive template?"
        }
      >
        <p>
          {confirmation === "delete"
            ? "Deletion succeeds only when server reference and retention guards allow it."
            : "Archived templates cannot be selected for new conversions."}
        </p>
        <div className="mt-4 flex gap-3">
          <button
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
            Confirm
          </button>
          <button
            disabled={pending}
            onClick={() => setConfirmation(undefined)}
            type="button"
          >
            Cancel
          </button>
        </div>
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
        label="Template name"
        name="metadata-name"
        required
      />
      <label className="grid gap-2 font-medium">
        Template description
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
          options={managed.template.document_options ?? undefined}
        />
      )}
      <button disabled={disabled} type="submit">
        Save details
      </button>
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
          label="Replacement expected fonts (comma separated)"
          name="replacement-fonts"
        />
      )}
      <label className="grid gap-2 font-medium">
        Replacement {(managed.template.kind ?? "docx").toUpperCase()}
        <input
          accept={`.${managed.template.kind ?? "docx"}`}
          name="replacement"
          required
          type="file"
        />
      </label>
      <button disabled={disabled} type="submit">
        Replace content
      </button>
    </form>
  );
}
