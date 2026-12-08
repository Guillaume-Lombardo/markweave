"use client";

import {
  type ChangeEvent,
  type DragEvent,
  useCallback,
  useEffect,
  useRef,
  useState,
} from "react";
import { Button, AppShell, Alert, FilePick } from "../../components/primitives";
import { ApiError } from "../api/transport";
import { useAuth } from "../auth/context";
import { formatDiagnostic } from "../conversion/warnings";
import { type ComposerCapabilities, type ComposerConnection } from "./api";
import { AuthorDirectoryApi, type AuthorEntry } from "./author-directory-api";
import { ComposerFillPanel } from "./fill-panel";
import {
  type LibraryCitation,
  type LibrarySearchHit,
  MAXIMUM_CITATIONS,
} from "./library-api";
import { parseOfficeProposal } from "./office-edit-api";
import { ComposerOfficeEditPanel } from "./office-edit-panel";
import { ComposerOfficeStructurePanel } from "./office-structure-panel";
import {
  ComposerPreview,
  type ActivePreviewRevision,
} from "./preview/composer-preview";
import { readBoundedResponse, verifySha256 } from "./preview/bytes";
import {
  ComposerWorkspaceApi,
  type ComposerGeneration,
  type ComposerTemplate,
  type ComposerDiff,
  type ComposerDraft,
  type ComposerDraftSummary,
  type ComposerMessage,
  type ComposerProposal,
  type ComposerQuestion,
  type ComposerRevision,
  type ComposerRevisionSummary,
  type ComposerStep,
  type ComposerPromptPreview,
} from "./workspace-api";

const authorDirectoryApi = new AuthorDirectoryApi();

const revisionLabels = new Map([
  ["capture_source", "Source captured"],
  ["publish_draft", "Draft published"],
  ["publish_proposal", "Suggestion applied"],
  ["restore", "Restored"],
  ["fill_template", "Template filled"],
  ["fill_plan_publish", "Template filled"],
  ["regenerate_fill", "Template regenerated"],
  ["draft_create", "Draft created"],
  ["draft_update", "Draft edited"],
]);

export function revisionLabel(operation: string): string | undefined {
  return revisionLabels.get(operation.split(":", 1)[0]!);
}

const templateGuidance = [
  "Choose another template or ask its owner to update it.",
  "Retry later.",
  "Retry later or choose another template.",
];

function generationFailure(generation: ComposerGeneration) {
  const { text, code } = formatDiagnostic(generation.error_message ?? "");
  const templateAction =
    generation.error_code === "template_integrity"
      ? templateGuidance.find((action) => text.endsWith(` ${action}`))
      : undefined;
  const guidance =
    generation.error_code === "validation"
      ? generation.error_detail === "raw_html"
        ? "Remove the HTML or put literal angle-bracket text in a code span."
        : "Review the Markdown and generate again."
      : templateAction;
  return {
    text:
      (templateAction
        ? text.slice(0, -templateAction.length).trimEnd()
        : text) || "Generation failed.",
    code,
    guidance,
  };
}

const settled = new Set(["completed", "failed", "cancelled"]);
const generationSettled = new Set([
  "succeeded",
  "published",
  "failed",
  "cancelled",
  "expired",
]);
const pageSize = 100;
type PageKind = "drafts" | "messages" | "proposals" | "questions" | "revisions";
type PageState = Record<PageKind, { loaded: number; hasMore: boolean }>;

function pageState(length: number) {
  return { loaded: length, hasMore: length === pageSize };
}

function appendUnique<T extends { id: string }>(
  current: T[],
  incoming: T[],
): T[] {
  const ids = new Set(current.map((item) => item.id));
  return [...current, ...incoming.filter((item) => !ids.has(item.id))];
}

function prependUnique<T extends { id: string }>(
  current: T[],
  incoming: T[],
): T[] {
  const ids = new Set(current.map((item) => item.id));
  return [...incoming.filter((item) => !ids.has(item.id)), ...current];
}

const snapshotAttempts = 3;

// The server creates every proposal and question at the current draft version
// and advances that version in the same transaction. A listed item whose base
// version is not below the draft version therefore proves that the draft was
// read before the item existed; its ETag cannot authorize a review decision.
function draftPredatesReviewItems(
  draft: ComposerDraft,
  proposals: ComposerProposal[],
  questions: ComposerQuestion[],
): boolean {
  return [...proposals, ...questions].some(
    (item) => item.base_version >= draft.version,
  );
}

async function readDraftSnapshot(api: ComposerWorkspaceApi, id: string) {
  for (let attempt = 1; ; attempt += 1) {
    const [draft, messages, proposals, questions, revisions] =
      await Promise.all([
        api.draft(id),
        api.messages(id),
        api.proposals(id),
        api.questions(id),
        api.revisions(id),
      ]);
    // A torn read that persists keeps the older ETag, so the server still
    // rejects a stale decision and the workspace reloads instead.
    if (
      attempt >= snapshotAttempts ||
      !draftPredatesReviewItems(draft, proposals, questions)
    )
      return { draft, messages, proposals, questions, revisions };
  }
}

const availability: Record<string, string> = {
  unconfigured:
    "No Composer connection is configured. Existing drafts and exports remain available.",
  disabled:
    "Composer model use is disabled. Existing drafts and exports remain available.",
  unauthorized:
    "Model use has not been granted to this account. Existing drafts and exports remain available.",
  outage:
    "The model connection is temporarily unavailable. Existing drafts and exports remain available.",
};

function safeError(error: unknown): string {
  if (error instanceof ApiError) return error.message;
  return "The Composer request could not be completed. Try again.";
}

function fileFormat(mediaType: string): "docx" | "pptx" | "pdf" | null {
  if (
    mediaType ===
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
  )
    return "docx";
  if (
    mediaType ===
    "application/vnd.openxmlformats-officedocument.presentationml.presentation"
  )
    return "pptx";
  if (mediaType === "application/pdf") return "pdf";
  return null;
}

function artifactUrl(
  draftId: string,
  revisionId: string,
  kind: "preview" | "download",
) {
  return `/api/v1/composer/drafts/${draftId}/revisions/${revisionId}/artifacts/${kind}`;
}

function localKey(
  field:
    | "connection"
    | "content"
    | "intent"
    | "message"
    | "model"
    | "selected-model"
    | "output"
    | "template"
    | "dialect"
    | "slide-level"
    | "title"
    | "tokens",
  ownerId: string,
  draftId: string,
): string {
  return `composer:${field}:${ownerId}:${draftId}`;
}

function readLocal(key: string): string | null {
  try {
    return sessionStorage.getItem(key);
  } catch {
    return null;
  }
}

function writeLocal(key: string, value: string): boolean {
  try {
    sessionStorage.setItem(key, value);
    return true;
  } catch {
    return false;
  }
}

function removeLocal(key: string): void {
  try {
    sessionStorage.removeItem(key);
  } catch {
    /* The in-memory value remains usable. */
  }
}

type View = {
  drafts: ComposerDraftSummary[];
  draft: ComposerDraft | null;
  messages: ComposerMessage[];
  proposals: ComposerProposal[];
  questions: ComposerQuestion[];
  revisions: ComposerRevisionSummary[];
  revision: ComposerRevision | null;
};

const emptyView: View = {
  drafts: [],
  draft: null,
  messages: [],
  proposals: [],
  questions: [],
  revisions: [],
  revision: null,
};

export function ComposerWorkspace({ api }: { api?: ComposerWorkspaceApi }) {
  const { state } = useAuth();
  if (state.phase !== "authenticated") return null;
  return <ComposerWorkspaceInner key={state.user.id} api={api} />;
}

function ComposerWorkspaceInner({
  api: supplied,
}: {
  api?: ComposerWorkspaceApi;
}) {
  const [api] = useState(() => supplied ?? new ComposerWorkspaceApi());
  const { controller: auth, state: authState } = useAuth();
  const [view, setView] = useState<View>(emptyView);
  const [capabilities, setCapabilities] = useState<ComposerCapabilities | null>(
    null,
  );
  const [connections, setConnections] = useState<ComposerConnection[]>([]);
  const [connectionId, setConnectionId] = useState("");
  const [model, setModel] = useState("");
  const [requestedTokens, setRequestedTokens] = useState("");
  const [message, setMessage] = useState("");
  const [draftContent, setDraftContent] = useState("");
  const [draftTitle, setDraftTitle] = useState("");
  const [modelContent, setModelContent] = useState("");
  const [availableAuthors, setAvailableAuthors] = useState<AuthorEntry[]>([]);
  const [authorOffset, setAuthorOffset] = useState(0);
  const [moreAuthors, setMoreAuthors] = useState(false);
  const [authorLoading, setAuthorLoading] = useState(false);
  const [modelAuthorIds, setModelAuthorIds] = useState<string[]>([]);
  const [modelCitations, setModelCitations] = useState<LibrarySearchHit[]>([]);
  const [citationQuery, setCitationQuery] = useState("");
  const [citationHits, setCitationHits] = useState<LibrarySearchHit[] | null>(
    null,
  );
  const [citationError, setCitationError] = useState("");
  const [citationReload, setCitationReload] = useState(0);
  const [promptPreview, setPromptPreview] = useState<{
    fingerprint: string;
    result: ComposerPromptPreview;
  } | null>(null);
  const [previewPending, setPreviewPending] = useState(false);
  const [previewError, setPreviewError] = useState("");
  const [stepIntent, setStepIntent] = useState<"proposal" | "question">(
    "proposal",
  );
  const [resumeQuestionId, setResumeQuestionId] = useState("");
  const [questionAnswers, setQuestionAnswers] = useState<
    Record<string, string>
  >({});
  const [editing, setEditing] = useState<Record<string, string>>({});
  const [step, setStep] = useState<ComposerStep | null>(null);
  const [generation, setGeneration] = useState<ComposerGeneration | null>(null);
  const [activePreview, setActivePreview] = useState<{
    draftId: string;
    revisionId: string;
    format: "docx" | "pptx" | "pdf";
    downloadUrl: string;
  } | null>(null);
  const [output, setOutput] = useState<"docx" | "pdf" | "pptx">("docx");
  const [templateId, setTemplateId] = useState("");
  const [templates, setTemplates] = useState<ComposerTemplate[]>([]);
  const [templateSettledRequest, setTemplateSettledRequest] = useState("");
  const [templateError, setTemplateError] = useState("");
  const [templateRefresh, setTemplateRefresh] = useState(0);
  const [dialect, setDialect] = useState<"auto" | "markdown" | "marp">("auto");
  const [slideLevel, setSlideLevel] = useState(2);
  const [diff, setDiff] = useState<{
    revisionId: string;
    value: ComposerDiff;
  } | null>(null);
  const [textPreview, setTextPreview] = useState<{
    revisionId: string;
    content: string;
  } | null>(null);
  const [busy, setBusy] = useState(false);
  const [loading, setLoading] = useState(true);
  const [loadingMore, setLoadingMore] = useState<PageKind | null>(null);
  const [pages, setPages] = useState<PageState>({
    drafts: pageState(0),
    messages: pageState(0),
    proposals: pageState(0),
    questions: pageState(0),
    revisions: pageState(0),
  });
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [connectionWarning, setConnectionWarning] = useState("");
  const [file, setFile] = useState<File | null>(null);
  const [dragging, setDragging] = useState(false);
  const requestCounter = useRef(0);
  const busyRef = useRef(false);
  const selectedId = useRef<string | null>(null);
  const authorDraftId = useRef<string | null>(null);
  const selectionCounter = useRef(0);
  const refreshCounter = useRef(0);
  const loadingMoreRef = useRef<PageKind | null>(null);
  const publishingGeneration = useRef<string | null>(null);
  const recoveringGeneration = useRef<string | null>(null);
  const reloadedForStep = useRef<string | null>(null);
  const reloadRef = useRef<
    ((draftId: string, preferredRevisionId?: string) => Promise<void>) | null
  >(null);
  const mounted = useRef(false);

  const ownerId =
    authState.phase === "authenticated" ? authState.user.id : null;
  // Style selection and generation wait until the catalog request for the
  // current owner, draft, output and retry has settled. Deriving this keeps
  // them disabled from the first render, before the catalog effect runs.
  const templateRequest =
    ownerId && view.draft?.id
      ? JSON.stringify([ownerId, view.draft.id, output, templateRefresh])
      : "";
  const templateLoading = templateSettledRequest !== templateRequest;
  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);
  const currentOwner = useCallback(() => {
    const session = auth.snapshot();
    return (
      mounted.current &&
      ownerId !== null &&
      session.phase === "authenticated" &&
      session.user.id === ownerId
    );
  }, [auth, ownerId]);
  const expireSession = useCallback(() => auth.expire(), [auth]);
  const expireIfUnauthorized = useCallback(
    (failure: unknown): boolean => {
      if (!(failure instanceof ApiError) || failure.status !== 401)
        return false;
      if (currentOwner()) auth.expire();
      return true;
    },
    [auth, currentOwner],
  );
  const chosen = connections.find((item) => item.id === connectionId);
  const readyConnections = connections.filter(
    (item) => item.authorized && item.enabled && item.status === "ready",
  );
  const modelChoices = chosen?.permitted_models ?? [];
  const modelReady = Boolean(
    capabilities?.status === "ready" &&
    chosen?.authorized &&
    chosen.enabled &&
    chosen.status === "ready" &&
    modelChoices.includes(model),
  );
  const promptFingerprint = JSON.stringify({
    draft: view.draft?.id,
    draftEtag: view.draft?.etag,
    connectionId,
    endpoint: chosen?.endpoint,
    model,
    content: modelContent.trim(),
    tokens: requestedTokens,
    authorIds: modelAuthorIds,
    citations: modelCitations.map((item) => [item.version_id, item.chunk]),
  });
  const libraryRefs = modelCitations.map((item) => ({
    version_id: item.version_id,
    chunk: item.chunk,
  }));
  const needsPromptPreview =
    modelAuthorIds.length > 0 ||
    modelCitations.length > 0 ||
    Boolean(resumeQuestionId);
  const currentPromptPreview =
    promptPreview?.fingerprint === promptFingerprint
      ? promptPreview.result
      : null;
  const resumeQuestion = view.questions.find(
    (item) => item.id === resumeQuestionId,
  );
  const resumeAuthorsAvailable =
    !resumeQuestionId ||
    (resumeQuestion !== undefined &&
      (resumeQuestion.source_author_ids ?? []).every(
        (id) =>
          modelAuthorIds.includes(id) &&
          availableAuthors.some((author) => author.id === id),
      ));
  const resumeCitationKey = JSON.stringify(
    resumeQuestion?.source_library_refs ?? [],
  );
  const resumeCitationsAvailable =
    !resumeQuestionId ||
    (resumeQuestion !== undefined &&
      (resumeQuestion.source_library_refs ?? []).every((ref) =>
        modelCitations.some(
          (item) =>
            item.version_id === ref.version_id && item.chunk === ref.chunk,
        ),
      ));
  useEffect(() => {
    // A resumed question must cite exactly what it cited before. Reload those
    // excerpts so access is checked again and they appear in the new preview.
    const refs = JSON.parse(resumeCitationKey) as LibraryCitation[];
    if (!api.library || refs.length === 0) return;
    const controller = new AbortController();
    api.library
      .excerpts(refs, controller.signal)
      .then((excerpts) => {
        const restored = excerpts.map((item) => ({
          document_id: item.document_id,
          title: item.title,
          version_id: item.version_id,
          version_number: item.version_number,
          chunk: item.chunk,
          score: 0,
          snippet: item.text.slice(0, 320),
        }));
        setModelCitations((previous) => [
          ...restored,
          ...previous.filter(
            (item) =>
              !restored.some(
                (match) =>
                  match.version_id === item.version_id &&
                  match.chunk === item.chunk,
              ),
          ),
        ]);
        setCitationError("");
      })
      .catch((failure: unknown) => {
        if (controller.signal.aborted || expireIfUnauthorized(failure)) return;
        setCitationError(
          "An excerpt cited by the original question is no longer available. Restore access before resuming.",
        );
      });
    return () => controller.abort();
    // citationReload rechecks access whenever an answer is prepared again.
  }, [api.library, citationReload, expireIfUnauthorized, resumeCitationKey]);
  useEffect(() => {
    const controller = new AbortController();
    if (view.draft?.id)
      void authorDirectoryApi
        .list(0, controller.signal)
        .then((items) => {
          if (!controller.signal.aborted) {
            setAvailableAuthors(items);
            setMoreAuthors(items.length === 100);
          }
        })
        .catch((failure: unknown) => {
          if (controller.signal.aborted) return;
          setAvailableAuthors([]);
          if (!expireIfUnauthorized(failure))
            setPreviewError("Authorized authors could not be loaded.");
        });
    return () => controller.abort();
  }, [view.draft?.id, expireIfUnauthorized]);

  async function loadMoreModelAuthors(): Promise<void> {
    const nextOffset = authorOffset + 100;
    setAuthorLoading(true);
    setPreviewError("");
    try {
      const page = await authorDirectoryApi.list(nextOffset);
      setAvailableAuthors((previous) => {
        const known = new Set(previous.map((item) => item.id));
        return [...previous, ...page.filter((item) => !known.has(item.id))];
      });
      setAuthorOffset(nextOffset);
      setMoreAuthors(page.length === 100);
    } catch (failure) {
      if (!expireIfUnauthorized(failure))
        setPreviewError("Authorized authors could not be loaded.");
    } finally {
      setAuthorLoading(false);
    }
  }
  const onActiveRevisionChange = useCallback(
    (
      active: {
        draftId: string;
        revisionId: string;
        format: "docx" | "pptx" | "pdf";
        downloadUrl: string;
      } | null,
    ) => setActivePreview(active),
    [],
  );

  const load = useCallback(
    async (draftId?: string | null, preferredRevisionId?: string) => {
      const request = ++refreshCounter.current;
      setLoading(true);
      try {
        const [capResult, availableResult, draftsResult] =
          await Promise.allSettled([
            api.connections.capabilities(),
            api.connections.connections(),
            api.drafts(),
          ]);
        for (const result of [capResult, availableResult, draftsResult]) {
          if (
            result.status === "rejected" &&
            expireIfUnauthorized(result.reason)
          )
            return;
        }
        if (draftsResult.status === "rejected") throw draftsResult.reason;
        const drafts = draftsResult.value;
        const cap: ComposerCapabilities =
          capResult.status === "fulfilled"
            ? capResult.value
            : {
                status: "outage",
                status_message: "Model settings are temporarily unavailable.",
                instance_connections_manageable: false,
                maximum_upload_bytes: null,
                maximum_output_tokens: null,
                personal_connections_allowed: false,
              };
        const available =
          availableResult.status === "fulfilled" ? availableResult.value : [];
        if (request !== refreshCounter.current || !currentOwner()) return;
        setCapabilities(cap);
        setConnections(available);
        setConnectionWarning(
          capResult.status === "rejected" ||
            availableResult.status === "rejected"
            ? "Model connection details could not be loaded. Saved drafts and exports remain available."
            : "",
        );
        const requested = draftId ?? selectedId.current;
        const id = requested || drafts[0]?.id;
        const preferredConnectionId =
          id && ownerId ? readLocal(localKey("connection", ownerId, id)) : null;
        const nextConnection =
          available.find(
            (item) =>
              item.id === preferredConnectionId &&
              item.authorized &&
              item.status === "ready",
          ) ??
          available.find((item) => item.authorized && item.status === "ready");
        setConnectionId(nextConnection?.id ?? "");
        const preferredModel =
          id && ownerId
            ? readLocal(localKey("selected-model", ownerId, id))
            : null;
        setModel(
          preferredModel &&
            nextConnection?.permitted_models.includes(preferredModel)
            ? preferredModel
            : (nextConnection?.selected_model ?? ""),
        );
        if (!id) {
          selectedId.current = null;
          authorDraftId.current = null;
          setAvailableAuthors([]);
          setAuthorOffset(0);
          setMoreAuthors(false);
          setView({ ...emptyView, drafts });
          setPages({
            drafts: pageState(drafts.length),
            messages: pageState(0),
            proposals: pageState(0),
            questions: pageState(0),
            revisions: pageState(0),
          });
          setGeneration(null);
          setActivePreview(null);
          setError("");
          return;
        }
        const { draft, messages, proposals, questions, revisions } =
          await readDraftSnapshot(api, id);
        const revisionId =
          preferredRevisionId ??
          (view.revision?.draft_id === id
            ? view.revision.id
            : draft.current_revision_id);
        const revision = revisionId ? await api.revision(id, revisionId) : null;
        if (request !== refreshCounter.current || !currentOwner()) return;
        selectedId.current = id;
        if (authorDraftId.current !== id) {
          authorDraftId.current = id;
          setAvailableAuthors([]);
          setAuthorOffset(0);
          setMoreAuthors(false);
        }
        const visibleRevisions =
          revision && !revisions.some((item) => item.id === revision.id)
            ? [revision, ...revisions]
            : revisions;
        const visibleDrafts = drafts.some((item) => item.id === id)
          ? drafts
          : [
              {
                id: draft.id,
                title: draft.title,
                version: draft.version,
                current_revision_id: draft.current_revision_id,
                source_kind: draft.source_kind,
                source_media_type: draft.source_media_type,
                updated_at: draft.updated_at,
                etag: draft.etag,
              },
              ...drafts,
            ];
        setView({
          drafts: visibleDrafts,
          draft,
          messages: messages.toReversed(),
          proposals,
          questions,
          revisions: visibleRevisions,
          revision,
        });
        setPages({
          drafts: pageState(drafts.length),
          messages: pageState(messages.length),
          proposals: pageState(proposals.length),
          questions: pageState(questions.length),
          revisions: pageState(revisions.length),
        });
        if (ownerId) {
          const savedStepId = readLocal(`composer:step:${ownerId}:${id}`);
          if (savedStepId)
            void api
              .step(id, savedStepId)
              .then(async (restored) => {
                if (request !== refreshCounter.current || !currentOwner())
                  return;
                setStep(restored);
                if (restored.status !== "completed") return;
                if (
                  reloadedForStep.current !== restored.id &&
                  ((restored.question_id &&
                    !questions.some(
                      (item) => item.id === restored.question_id,
                    )) ||
                    (restored.proposal_id &&
                      !proposals.some(
                        (item) => item.id === restored.proposal_id,
                      )))
                ) {
                  // The step finished after this snapshot was read. Reload the
                  // whole snapshot so the draft ETag covers its review item.
                  reloadedForStep.current = restored.id;
                  void reloadRef.current?.(id, preferredRevisionId);
                  return;
                }
                try {
                  if (
                    restored.question_id &&
                    !questions.some((item) => item.id === restored.question_id)
                  ) {
                    const latest = await api.questions(id);
                    if (
                      request !== refreshCounter.current ||
                      selectedId.current !== id ||
                      !currentOwner()
                    )
                      return;
                    setView((previous) =>
                      previous.draft?.id === id
                        ? {
                            ...previous,
                            questions: appendUnique(latest, previous.questions),
                          }
                        : previous,
                    );
                    setPages((previous) => ({
                      ...previous,
                      questions: pageState(latest.length),
                    }));
                  }
                  if (
                    restored.proposal_id &&
                    !proposals.some((item) => item.id === restored.proposal_id)
                  ) {
                    const latest = await api.proposals(id);
                    if (
                      request !== refreshCounter.current ||
                      selectedId.current !== id ||
                      !currentOwner()
                    )
                      return;
                    setView((previous) =>
                      previous.draft?.id === id
                        ? {
                            ...previous,
                            proposals: appendUnique(latest, previous.proposals),
                          }
                        : previous,
                    );
                    setPages((previous) => ({
                      ...previous,
                      proposals: pageState(latest.length),
                    }));
                  }
                } catch (failure) {
                  if (
                    request !== refreshCounter.current ||
                    selectedId.current !== id ||
                    !currentOwner()
                  )
                    return;
                  if (!expireIfUnauthorized(failure))
                    setError(safeError(failure));
                }
              })
              .catch((failure) => {
                if (expireIfUnauthorized(failure)) return;
                removeLocal(`composer:step:${ownerId}:${id}`);
              });
          const savedGenerationId = readLocal(
            `composer:generation:${ownerId}:${id}`,
          );
          const restoreRecent = async () => {
            const recent = await api.generations(id);
            const candidate = recent.find((item) => !item.result_revision_id);
            if (candidate?.status === "failed" && candidate !== recent[0])
              return null;
            return candidate ?? null;
          };
          void (
            savedGenerationId
              ? api.generation(id, savedGenerationId).then(
                  (restored) => {
                    if (restored.status !== "failed") return restored;
                    return restoreRecent().catch((failure) => {
                      if (
                        failure instanceof ApiError &&
                        [401, 403, 404].includes(failure.status)
                      )
                        throw failure;
                      return restored;
                    });
                  },
                  (failure) => {
                    if (expireIfUnauthorized(failure)) return null;
                    removeLocal(`composer:generation:${ownerId}:${id}`);
                    return restoreRecent();
                  },
                )
              : restoreRecent()
          )
            .then((restored) => {
              if (request !== refreshCounter.current || !currentOwner()) return;
              if (!restored || restored.result_revision_id === revision?.id) {
                removeLocal(`composer:generation:${ownerId}:${id}`);
                setGeneration(null);
                return;
              }
              setGeneration(restored);
              writeLocal(`composer:generation:${ownerId}:${id}`, restored.id);
            })
            .catch((failure) => {
              if (expireIfUnauthorized(failure)) return;
              if (request === refreshCounter.current) setGeneration(null);
            });
        }
        const savedOutput = ownerId
          ? readLocal(localKey("output", ownerId, id))
          : null;
        setOutput(
          savedOutput === "pdf" || savedOutput === "pptx"
            ? savedOutput
            : "docx",
        );
        setDialect(
          ownerId && readLocal(localKey("dialect", ownerId, id)) === "marp"
            ? "marp"
            : ownerId &&
                readLocal(localKey("dialect", ownerId, id)) === "markdown"
              ? "markdown"
              : "auto",
        );
        const savedSlideLevel = ownerId
          ? Number(readLocal(localKey("slide-level", ownerId, id)))
          : 2;
        setSlideLevel(
          Number.isInteger(savedSlideLevel) &&
            savedSlideLevel >= 1 &&
            savedSlideLevel <= 6
            ? savedSlideLevel
            : 2,
        );
        setDraftContent(
          ownerId
            ? (readLocal(localKey("content", ownerId, id)) ?? draft.content)
            : draft.content,
        );
        setDraftTitle(
          ownerId
            ? (readLocal(localKey("title", ownerId, id)) ?? draft.title)
            : draft.title,
        );
        setMessage(
          ownerId ? (readLocal(localKey("message", ownerId, id)) ?? "") : "",
        );
        setModelContent(
          ownerId ? (readLocal(localKey("model", ownerId, id)) ?? "") : "",
        );
        const savedResumeQuestionId = ownerId
          ? (readLocal(`composer:resume:${ownerId}:${id}`) ?? "")
          : "";
        setResumeQuestionId(savedResumeQuestionId);
        setModelAuthorIds(
          questions.find((item) => item.id === savedResumeQuestionId)
            ?.source_author_ids ?? [],
        );
        setPromptPreview(null);
        setStepIntent(
          ownerId && readLocal(localKey("intent", ownerId, id)) === "question"
            ? "question"
            : "proposal",
        );
        setRequestedTokens(
          ownerId ? (readLocal(localKey("tokens", ownerId, id)) ?? "") : "",
        );
        setError("");
        if (ownerId) writeLocal(`composer:selected:${ownerId}`, id);
      } catch (failure) {
        if (request !== refreshCounter.current || !currentOwner()) return;
        if (expireIfUnauthorized(failure)) return;
        setError(safeError(failure));
      } finally {
        if (request === refreshCounter.current) setLoading(false);
      }
    },
    [api, currentOwner, expireIfUnauthorized, ownerId, view.revision],
  );

  useEffect(() => {
    reloadRef.current = load;
  }, [load]);

  useEffect(() => {
    if (!ownerId) return;
    selectionCounter.current += 1;
    const fromUrl = new URLSearchParams(window.location.search).get("draft");
    const stored = readLocal(`composer:selected:${ownerId}`);
    selectedId.current = fromUrl || stored;
    void load(selectedId.current);
    return () => {
      refreshCounter.current += 1;
    };
    // Initial load is tied to identity. Later refreshes are explicit.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [ownerId]);

  useEffect(() => {
    const draftId = view.draft?.id;
    if (!draftId || !ownerId) return;
    const controller = new AbortController();
    void Promise.all([
      api.conversionOptions(output, controller.signal),
      api.templates(output, controller.signal),
    ])
      .then(([options, available]) => {
        if (
          controller.signal.aborted ||
          selectedId.current !== draftId ||
          !currentOwner()
        )
          return;
        setTemplates(available);
        setTemplateError("");
        const remembered = readLocal(localKey("template", ownerId, draftId));
        const preferred = available.find(
          (item) => item.id === remembered && item.current_version_id,
        );
        const resolved = available.find(
          (item) =>
            item.id === options.resolved_template?.id &&
            item.current_version_id === options.template_version_id,
        );
        setTemplateId(
          remembered === "pandoc" ? "" : (preferred?.id ?? resolved?.id ?? ""),
        );
      })
      .catch((failure) => {
        if (controller.signal.aborted) return;
        if (expireIfUnauthorized(failure)) return;
        setTemplates([]);
        setTemplateId("");
        setTemplateError(safeError(failure));
      })
      .finally(() => {
        if (!controller.signal.aborted)
          setTemplateSettledRequest(templateRequest);
      });
    return () => controller.abort();
  }, [
    api,
    currentOwner,
    expireIfUnauthorized,
    output,
    ownerId,
    templateRefresh,
    templateRequest,
    view.draft?.id,
  ]);

  useEffect(() => {
    if (!step || settled.has(step.status) || !view.draft) return;
    const draftId = view.draft.id;
    const stepId = step.id;
    const timer = window.setTimeout(async () => {
      try {
        const result = await api.step(draftId, stepId);
        if (selectedId.current !== draftId || !currentOwner()) return;
        setStep(result);
        if (settled.has(result.status)) void load(draftId);
      } catch (failure) {
        if (expireIfUnauthorized(failure)) return;
        if (selectedId.current !== draftId) return;
        setError(safeError(failure));
      }
    }, 2000);
    return () => window.clearTimeout(timer);
  }, [api, currentOwner, expireIfUnauthorized, load, step, view.draft]);

  useEffect(() => {
    const draftId = view.draft?.id;
    if (!generation || !draftId || generation.draft_id !== draftId) return;
    const selectedAtStart = selectionCounter.current;
    const stillSelected = () =>
      selectedId.current === draftId &&
      selectionCounter.current === selectedAtStart &&
      currentOwner();
    if (generation.result_revision_id) {
      if (view.revision?.id === generation.result_revision_id) {
        queueMicrotask(() => {
          if (!stillSelected()) return;
          if (ownerId) removeLocal(`composer:generation:${ownerId}:${draftId}`);
          setGeneration(null);
          setNotice("Generated revision is ready to preview and download.");
        });
        return;
      }
      if (recoveringGeneration.current === generation.id) return;
      recoveringGeneration.current = generation.id;
      void load(draftId, generation.result_revision_id).finally(() => {
        recoveringGeneration.current = null;
      });
      return;
    }
    if (generation.status === "succeeded" && generation.publishable) {
      if (
        draftContent !== view.draft?.content ||
        draftTitle !== view.draft?.title
      )
        return;
      if (publishingGeneration.current === generation.id) return;
      publishingGeneration.current = generation.id;
      const keyName = `composer:generation-publish:${ownerId}:${draftId}:${generation.id}`;
      const key = readLocal(keyName) ?? crypto.randomUUID();
      writeLocal(keyName, key);
      void api
        .draft(draftId)
        .then((freshDraft) =>
          api.publishGeneration(freshDraft, generation.id, key),
        )
        .then((published) => {
          if (!stillSelected()) return;
          removeLocal(keyName);
          if (ownerId) removeLocal(`composer:generation:${ownerId}:${draftId}`);
          setGeneration(null);
          setNotice("Generated revision is ready to preview and download.");
          void load(draftId, published.data.id);
        })
        .catch((failure) => {
          if (expireIfUnauthorized(failure)) return;
          if (!stillSelected()) return;
          setError(
            failure instanceof ApiError && failure.status === 412
              ? "The draft changed while generating. Review it before generating again; the previous preview remains available."
              : safeError(failure),
          );
        })
        .finally(() => {
          publishingGeneration.current = null;
        });
      return;
    }
    if (generationSettled.has(generation.status)) return;
    const timer = window.setTimeout(() => {
      void api
        .generation(draftId, generation.id)
        .then((result) => {
          if (stillSelected()) setGeneration(result);
        })
        .catch((failure) => {
          if (expireIfUnauthorized(failure)) return;
          if (stillSelected()) setError(safeError(failure));
        });
    }, 2000);
    return () => window.clearTimeout(timer);
  }, [
    api,
    currentOwner,
    draftContent,
    draftTitle,
    expireIfUnauthorized,
    generation,
    load,
    ownerId,
    view.draft?.content,
    view.draft?.id,
    view.draft?.title,
    view.revision?.id,
  ]);

  useEffect(() => {
    const draft = view.draft;
    const revision = view.revision;
    if (!draft || !revision) return;
    const controller = new AbortController();
    const previous = view.revisions.find(
      (item) => item.number === revision.number - 1,
    );
    if (previous)
      void api
        .diff(draft.id, revision.id, previous.id, controller.signal)
        .then((result) => {
          if (!controller.signal.aborted && currentOwner())
            setDiff({ revisionId: revision.id, value: result });
        })
        .catch((failure) => {
          if (expireIfUnauthorized(failure)) return;
          if (!controller.signal.aborted) setError(safeError(failure));
        });
    if (
      revision.artifacts.find((item) => item.kind === "preview")?.media_type ===
      "text/markdown"
    ) {
      void api
        .download(draft.id, revision.id, "preview", controller.signal)
        .then((response) => response.text())
        .then((content) => {
          if (!controller.signal.aborted && currentOwner())
            setTextPreview({ revisionId: revision.id, content });
        })
        .catch((failure) => {
          if (expireIfUnauthorized(failure)) return;
          if (!controller.signal.aborted) setError(safeError(failure));
        });
    }
    return () => controller.abort();
  }, [
    api,
    currentOwner,
    expireIfUnauthorized,
    view.draft,
    view.revision,
    view.revisions,
  ]);

  async function mutate(
    action: (stillSelected: () => boolean) => Promise<unknown>,
    success: string,
    id = view.draft?.id,
  ) {
    if (!id || busyRef.current) return;
    const selectedAtStart = selectionCounter.current;
    const stillSelected = () =>
      selectedId.current === id &&
      selectionCounter.current === selectedAtStart &&
      currentOwner();
    busyRef.current = true;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const result = await action(stillSelected);
      if (!stillSelected()) return;
      const publishedRevision =
        result &&
        typeof result === "object" &&
        "data" in result &&
        result.data &&
        typeof result.data === "object" &&
        "artifacts" in result.data &&
        "id" in result.data &&
        typeof result.data.id === "string"
          ? result.data.id
          : undefined;
      await load(id, publishedRevision);
      if (stillSelected()) setNotice(success);
    } catch (failure) {
      if (expireIfUnauthorized(failure)) return;
      if (!stillSelected()) return;
      if (failure instanceof ApiError && failure.status === 412) await load(id);
      if (stillSelected()) setError(safeError(failure));
    } finally {
      busyRef.current = false;
      setBusy(false);
    }
  }

  async function loadMore(kind: PageKind) {
    if (loadingMoreRef.current || !pages[kind].hasMore) return;
    const draftId = view.draft?.id ?? null;
    if (kind !== "drafts" && !draftId) return;
    const selectedAtStart = selectionCounter.current;
    const refreshAtStart = refreshCounter.current;
    const offset = pages[kind].loaded;
    loadingMoreRef.current = kind;
    setLoadingMore(kind);
    try {
      const page =
        kind === "drafts"
          ? await api.drafts(undefined, offset)
          : kind === "messages"
            ? await api.messages(draftId!, undefined, offset)
            : kind === "proposals"
              ? await api.proposals(draftId!, undefined, offset)
              : kind === "questions"
                ? await api.questions(draftId!, undefined, offset)
                : await api.revisions(draftId!, undefined, offset);
      if (
        selectedAtStart !== selectionCounter.current ||
        refreshAtStart !== refreshCounter.current ||
        selectedId.current !== draftId ||
        !currentOwner()
      )
        return;
      setView((previous) => {
        if (kind !== "drafts" && previous.draft?.id !== draftId)
          return previous;
        if (kind === "drafts")
          return {
            ...previous,
            drafts: appendUnique(
              previous.drafts,
              page as ComposerDraftSummary[],
            ),
          };
        if (kind === "messages")
          return {
            ...previous,
            messages: prependUnique(
              previous.messages,
              (page as ComposerMessage[]).toReversed(),
            ),
          };
        if (kind === "proposals")
          return {
            ...previous,
            proposals: appendUnique(
              previous.proposals,
              page as ComposerProposal[],
            ),
          };
        if (kind === "questions")
          return {
            ...previous,
            questions: appendUnique(
              previous.questions,
              page as ComposerQuestion[],
            ),
          };
        return {
          ...previous,
          revisions: appendUnique(
            previous.revisions,
            page as ComposerRevisionSummary[],
          ),
        };
      });
      setPages((previous) => ({
        ...previous,
        [kind]: {
          loaded: offset + page.length,
          hasMore: page.length === pageSize,
        },
      }));
    } catch (failure) {
      if (expireIfUnauthorized(failure)) return;
      if (
        selectedAtStart === selectionCounter.current &&
        refreshAtStart === refreshCounter.current
      )
        setError(safeError(failure));
    } finally {
      loadingMoreRef.current = null;
      setLoadingMore(null);
    }
  }

  function chooseFile(event: ChangeEvent<HTMLInputElement>) {
    setFile(event.target.files?.[0] ?? null);
  }

  async function dropConversation(event: DragEvent<HTMLTextAreaElement>) {
    event.preventDefault();
    const draftId = view.draft?.id;
    if (!draftId) return;
    const selectedAtStart = selectionCounter.current;
    const droppedFile = event.dataTransfer.files[0];
    let droppedText = event.dataTransfer.getData("text/plain");
    if (droppedFile) {
      if (!/\.(md|markdown)$/i.test(droppedFile.name)) {
        setError("Drop a Markdown file or plain text into the conversation.");
        return;
      }
      if (
        capabilities?.maximum_upload_bytes == null ||
        droppedFile.size > capabilities.maximum_upload_bytes
      ) {
        setError("The Markdown file exceeds the available upload limit.");
        return;
      }
      try {
        droppedText = await droppedFile.text();
      } catch {
        if (selectionCounter.current === selectedAtStart)
          setError(
            "The Markdown file could not be read. Your text is unchanged.",
          );
        return;
      }
    }
    if (
      !droppedText ||
      !currentOwner() ||
      selectedId.current !== draftId ||
      selectionCounter.current !== selectedAtStart
    )
      return;
    setMessage((current) => {
      const next = current ? `${current}\n\n${droppedText}` : droppedText;
      if (ownerId) remember(localKey("message", ownerId, draftId), next);
      return next;
    });
  }

  function remember(key: string, value: string): void {
    if (!currentOwner()) return;
    if (!writeLocal(key, value))
      setNotice(
        "Browser storage is unavailable. Your unsaved text remains on this page until you leave it.",
      );
  }

  function correctionFor(proposal: ComposerProposal): string {
    const saved =
      ownerId && view.draft
        ? readLocal(
            `composer:correction:${ownerId}:${view.draft.id}:${proposal.id}`,
          )
        : null;
    return editing[proposal.id] ?? saved ?? proposal.proposed_value;
  }

  function answerFor(question: ComposerQuestion): string {
    const saved =
      ownerId && view.draft
        ? readLocal(
            `composer:answer:${ownerId}:${view.draft.id}:${question.id}`,
          )
        : null;
    return questionAnswers[question.id] ?? saved ?? "";
  }

  function prepareAnsweredQuestion(question: ComposerQuestion, answer: string) {
    const content = `Question: ${question.text}\nAnswer: ${answer}`;
    setModelContent(content);
    setStepIntent("proposal");
    setResumeQuestionId(question.id);
    setModelAuthorIds(question.source_author_ids ?? []);
    setCitationReload((value) => value + 1);
    setPromptPreview(null);
    if (ownerId && view.draft) {
      remember(localKey("model", ownerId, view.draft.id), content);
      remember(localKey("intent", ownerId, view.draft.id), "proposal");
      remember(`composer:resume:${ownerId}:${view.draft.id}`, question.id);
    }
  }

  async function decideProposal(
    proposal: ComposerProposal,
    state: "accepted" | "edited" | "rejected",
  ) {
    const draft = view.draft;
    if (!draft) return;
    const value = state === "edited" ? correctionFor(proposal) : undefined;
    await mutate(
      async (stillSelected) => {
        const result = await api.decide(draft, proposal.id, state, value);
        if (ownerId)
          removeLocal(
            `composer:correction:${ownerId}:${draft.id}:${proposal.id}`,
          );
        if (stillSelected())
          setEditing((previous) => {
            const next = { ...previous };
            delete next[proposal.id];
            return next;
          });
        return result;
      },
      state === "rejected"
        ? "Suggestion rejected. No document changed."
        : "Your decision was saved; publish it to create a revision.",
    );
  }

  async function createDraft() {
    if (!file || busyRef.current) return;
    const selectedAtStart = selectionCounter.current;
    busyRef.current = true;
    setBusy(true);
    setError("");
    try {
      const result = await api.createDraft(file);
      if (selectionCounter.current !== selectedAtStart || !currentOwner())
        return;
      selectionCounter.current += 1;
      selectedId.current = result.data.id;
      window.history.replaceState(
        null,
        "",
        `/composer?draft=${result.data.id}`,
      );
      setFile(null);
      setNotice(
        "The source passed upload validation and was saved as a draft.",
      );
      await load(result.data.id);
    } catch (failure) {
      if (expireIfUnauthorized(failure)) return;
      if (selectionCounter.current === selectedAtStart)
        setError(safeError(failure));
    } finally {
      busyRef.current = false;
      setBusy(false);
    }
  }

  async function generateDocument() {
    const original = view.draft;
    if (!original || !publishableMarkdown || busyRef.current) return;
    const draftId = original.id;
    const selectedAtStart = selectionCounter.current;
    busyRef.current = true;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      let current = original;
      let source: ComposerRevision | null = null;
      const edited =
        draftTitle !== original.title || draftContent !== original.content;
      if (edited) {
        const saved = await api.saveDraft(current, draftTitle, draftContent);
        current = saved.data;
        if (ownerId) {
          removeLocal(localKey("title", ownerId, draftId));
          removeLocal(localKey("content", ownerId, draftId));
        }
      }
      const approvable = !edited
        ? view.proposals.find(
            (proposal) =>
              (proposal.state === "accepted" || proposal.state === "edited") &&
              current.version === proposal.base_version + 2,
          )
        : undefined;
      if (approvable && current.source_media_type === "text/markdown") {
        source = (
          await api.publishProposal(current, approvable.id, crypto.randomUUID())
        ).data;
        current = await api.draft(draftId);
      } else if (!edited && current.current_revision_id) {
        const active =
          view.revision?.id === current.current_revision_id
            ? view.revision
            : await api.revision(draftId, current.current_revision_id);
        let approvedContent: unknown;
        try {
          approvedContent = JSON.parse(active.approved_values).content;
        } catch {
          approvedContent = undefined;
        }
        if (
          (active.operation === "publish_draft" ||
            active.operation.startsWith("publish_proposal:")) &&
          approvedContent === current.content &&
          active.artifacts.some(
            (artifact) =>
              artifact.kind === "download" &&
              artifact.media_type === "text/markdown",
          )
        )
          source = active;
      }
      if (!source) {
        source = (await api.publishDraft(current, crypto.randomUUID())).data;
        current = await api.draft(draftId);
      }
      const template = templates.find((item) => item.id === templateId);
      if (templateId && !template?.current_version_id)
        throw new ApiError(
          0,
          "TEMPLATE_STALE",
          "The selected template is no longer active. Choose a current template before generating.",
        );
      const accepted = await api.startGeneration(
        current,
        source.id,
        {
          output,
          template_id: template?.id ?? null,
          template_version_id: template?.current_version_id ?? null,
          presentation_dialect: output === "pptx" ? dialect : null,
          slide_level: output === "pptx" ? slideLevel : null,
        },
        crypto.randomUUID(),
      );
      if (
        selectedId.current !== draftId ||
        selectionCounter.current !== selectedAtStart ||
        !currentOwner()
      )
        return;
      setGeneration(accepted.data);
      if (ownerId)
        remember(`composer:generation:${ownerId}:${draftId}`, accepted.data.id);
      await load(draftId, view.revision?.id);
    } catch (failure) {
      if (expireIfUnauthorized(failure)) return;
      if (
        selectedId.current !== draftId ||
        selectionCounter.current !== selectedAtStart
      )
        return;
      if (failure instanceof ApiError && failure.status === 412)
        await load(draftId);
      if (selectionCounter.current === selectedAtStart)
        setError(safeError(failure));
    } finally {
      busyRef.current = false;
      setBusy(false);
    }
  }

  async function chooseRevision(id: string) {
    if (!view.draft) return;
    const counter = ++requestCounter.current;
    const selectedAtStart = selectionCounter.current;
    try {
      const revision = await api.revision(view.draft.id, id);
      if (
        counter === requestCounter.current &&
        selectionCounter.current === selectedAtStart &&
        currentOwner()
      )
        setView((previous) => ({ ...previous, revision }));
    } catch (failure) {
      if (expireIfUnauthorized(failure)) return;
      if (selectionCounter.current === selectedAtStart)
        setError(safeError(failure));
    }
  }

  async function downloadRevision(
    draftId: string,
    revisionId: string,
    extension: "docx" | "pptx" | "pdf" | "md" | "zip" | "bin",
  ) {
    if (!currentOwner() || selectedId.current !== draftId) return;
    try {
      const revision =
        view.revision?.id === revisionId && view.revision.draft_id === draftId
          ? view.revision
          : await api.revision(draftId, revisionId);
      if (!currentOwner() || selectedId.current !== draftId) return;
      const artifact = revision.artifacts.find(
        (item) => item.kind === "download",
      );
      if (
        !artifact ||
        !Number.isSafeInteger(artifact.size) ||
        artifact.size < 0
      )
        throw new Error("The revision download is unavailable.");
      const response = await api.download(draftId, revisionId, "download");
      const bytes = await readBoundedResponse(
        response,
        artifact.size,
        artifact.media_type,
      );
      if (bytes.byteLength !== artifact.size)
        throw new Error("The downloaded revision has an unexpected size.");
      await verifySha256(bytes, artifact.sha256);
      if (!currentOwner() || selectedId.current !== draftId) return;
      const blob = new Blob([bytes], { type: artifact.media_type });
      const url = URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = url;
      link.download = `revision-${revisionId}.${extension}`;
      link.click();
      window.setTimeout(() => URL.revokeObjectURL(url), 0);
    } catch (failure) {
      if (expireIfUnauthorized(failure)) return;
      if (currentOwner()) setError(safeError(failure));
    }
  }

  function downloadActiveRevision(active: ActivePreviewRevision) {
    if (
      active.draftId !== view.draft?.id ||
      active.downloadUrl !==
        artifactUrl(active.draftId, active.revisionId, "download")
    )
      return;
    void downloadRevision(active.draftId, active.revisionId, active.format);
  }

  if (authState.phase !== "authenticated") return null;
  const draft = view.draft;
  const revision = view.revision;
  const failure =
    generation?.draft_id === draft?.id && generation?.status === "failed"
      ? generationFailure(generation)
      : undefined;
  const publishableMarkdown =
    draft?.source_media_type === "text/markdown" ||
    draft?.source_media_type === "application/zip";
  const activeDiff =
    diff && revision && diff.revisionId === revision.id ? diff.value : null;
  const activeTextPreview =
    textPreview && revision && textPreview.revisionId === revision.id
      ? textPreview.content
      : null;
  const previewArtifact = revision?.artifacts.find(
    (item) => item.kind === "preview",
  );
  const format = previewArtifact
    ? fileFormat(previewArtifact.media_type)
    : null;
  const officeTokens = Number(requestedTokens);
  const officeModel =
    modelReady &&
    chosen &&
    Number.isSafeInteger(officeTokens) &&
    officeTokens > 0
      ? {
          connectionId: chosen.id,
          endpoint: chosen.endpoint,
          model,
          maxOutputTokens: officeTokens,
        }
      : null;
  const officeChanges = (proposal: ComposerProposal) => {
    const value = parseOfficeProposal(
      proposal.decided_value ?? proposal.proposed_value,
    );
    return value ? value.operations : null;
  };

  return (
    <AppShell
      current="Composer"
      nativeNavigation
      user={authState.user}
      pending={authState.pending}
      onLogout={() => void auth.logout()}
    >
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1>Composer</h1>
          <p>
            Prepare a document with reviewed suggestions and exact revisions.
          </p>
        </div>
      </div>
      {loading && <p aria-live="polite">Loading Composer…</p>}
      {error && <Alert tone="danger">{error}</Alert>}
      {connectionWarning && <Alert>{connectionWarning}</Alert>}
      {notice && (
        <Alert role="status" tone="success">
          {notice}
        </Alert>
      )}
      {capabilities && capabilities.status !== "ready" && (
        <Alert>
          {availability[capabilities.status] ??
            capabilities.status_message ??
            "Composer model use is unavailable."}
        </Alert>
      )}
      <section
        aria-label="Choose a draft"
        className="flex flex-wrap items-end gap-2"
      >
        <label className="grid gap-1">
          Saved drafts
          <select
            aria-label="Saved drafts"
            value={draft?.id ?? ""}
            onChange={(event) => {
              selectionCounter.current += 1;
              selectedId.current = event.target.value || null;
              requestCounter.current += 1;
              setStep(null);
              setGeneration(null);
              setActivePreview(null);
              setView((previous) => ({
                ...emptyView,
                drafts: previous.drafts,
              }));
              window.history.replaceState(
                null,
                "",
                event.target.value
                  ? `/composer?draft=${event.target.value}`
                  : "/composer",
              );
              void load(event.target.value);
            }}
          >
            {!draft && <option value="">Select a draft</option>}
            {view.drafts.map((item) => (
              <option key={item.id} value={item.id}>
                {item.title}
              </option>
            ))}
          </select>
        </label>
        {pages.drafts.hasMore && (
          <Button
            type="button"
            disabled={loadingMore !== null}
            onClick={() => void loadMore("drafts")}
          >
            {loadingMore === "drafts" ? "Loading drafts…" : "Load older drafts"}
          </Button>
        )}
        <div
          className="grid min-w-0 gap-1 wrap-anywhere"
          onDragOver={(event) => event.preventDefault()}
          onDragEnter={(event) => {
            event.preventDefault();
            setDragging(true);
          }}
          onDragLeave={(event) => {
            event.preventDefault();
            setDragging(false);
          }}
          onDrop={(event: DragEvent<HTMLDivElement>) => {
            event.preventDefault();
            setDragging(false);
            setFile(event.dataTransfer.files[0] ?? null);
          }}
        >
          <p className="text-sm font-medium">Markdown or Office source</p>
          <div className="flex min-w-0 flex-wrap items-center gap-2">
            <FilePick
              accept=".md,.zip,.docx,.pptx,.pdf"
              aria-label="Markdown or Office source"
              onChange={chooseFile}
              choose="Choose source file"
            />
            {dragging ? (
              <span>Drop the file now.</span>
            ) : file ? (
              <span className="wrap-anywhere">{file.name}</span>
            ) : null}
          </div>
        </div>
        <Button
          type="button"
          disabled={
            !file ||
            busy ||
            capabilities?.status !== "ready" ||
            readyConnections.length === 0
          }
          onClick={() => void createDraft()}
        >
          Create draft
        </Button>
      </section>
      {draft && (
        <div className="grid gap-6 xl:grid-cols-[minmax(0,1fr)_minmax(0,1fr)]">
          <section
            aria-label="Composer conversation"
            className="min-w-0 space-y-5"
          >
            <div className="grid gap-4 rounded-card border border-line bg-surface p-4">
              <label className="grid gap-1">
                Draft title{" "}
                <input
                  value={draftTitle}
                  onChange={(event) => {
                    setDraftTitle(event.target.value);
                    if (ownerId)
                      remember(
                        localKey("title", ownerId, draft.id),
                        event.target.value,
                      );
                  }}
                />
              </label>
              <label className="grid gap-1">
                {publishableMarkdown ? "Editable Markdown" : "Draft notes"}{" "}
                <textarea
                  className="min-h-24"
                  value={draftContent}
                  onChange={(event) => {
                    setDraftContent(event.target.value);
                    if (ownerId)
                      remember(
                        localKey("content", ownerId, draft.id),
                        event.target.value,
                      );
                  }}
                />
              </label>
              {!publishableMarkdown && (
                <p className="text-[13px]/[18px] text-muted">
                  Office source files and their revisions remain available to
                  preview and download. These notes do not edit the Office file;
                  <a className="text-accent underline" href="/revert">
                    open 2md
                  </a>{" "}
                  to convert it to Markdown before publishing edited content.
                </p>
              )}
              <div className="flex flex-wrap items-end gap-2">
                <Button
                  size="sm"
                  type="button"
                  disabled={
                    busy ||
                    !draftTitle.trim() ||
                    (draftTitle === draft.title &&
                      draftContent === draft.content)
                  }
                  onClick={() =>
                    void mutate(async () => {
                      const result = await api.saveDraft(
                        draft,
                        draftTitle,
                        draftContent,
                      );
                      if (ownerId) {
                        removeLocal(localKey("title", ownerId, draft.id));
                        removeLocal(localKey("content", ownerId, draft.id));
                      }
                      return result;
                    }, "Draft saved.")
                  }
                >
                  Save draft
                </Button>
                {publishableMarkdown && (
                  <Button
                    size="sm"
                    type="button"
                    disabled={
                      busy ||
                      !draft.content.trim() ||
                      draftTitle !== draft.title ||
                      draftContent !== draft.content
                    }
                    onClick={() =>
                      void mutate(
                        () => api.publishDraft(draft, crypto.randomUUID()),
                        "Saved Markdown published as an immutable revision.",
                      )
                    }
                  >
                    Publish saved Markdown
                  </Button>
                )}
              </div>
            </div>
            <div className="grid gap-4 rounded-card border border-line bg-surface p-4">
              <h2>Conversation</h2>
              <ol
                className="max-h-80 space-y-3 overflow-y-auto empty:hidden"
                aria-label="Messages"
              >
                {view.messages.map((item) => (
                  <li key={item.id} className="rounded-control bg-surface p-2">
                    <strong>
                      {item.role === "user" ? "You" : "Assistant"}
                    </strong>
                    <p className="whitespace-pre-wrap">{item.content}</p>
                  </li>
                ))}
              </ol>
              {pages.messages.hasMore && (
                <Button
                  size="sm"
                  type="button"
                  disabled={loadingMore !== null}
                  onClick={() => void loadMore("messages")}
                >
                  {loadingMore === "messages"
                    ? "Loading messages…"
                    : "Load older messages"}
                </Button>
              )}
              <label className="grid gap-1">
                Message or answer
                <textarea
                  className="min-h-24"
                  value={message}
                  onDragOver={(event) => event.preventDefault()}
                  onDrop={(event) => void dropConversation(event)}
                  onChange={(event) => {
                    setMessage(event.target.value);
                    if (ownerId)
                      remember(
                        localKey("message", ownerId, draft.id),
                        event.target.value,
                      );
                  }}
                />
              </label>
              <div className="flex flex-wrap items-end gap-2">
                <Button
                  size="sm"
                  type="button"
                  disabled={busy || !message.trim()}
                  onClick={() =>
                    void mutate(async (stillSelected) => {
                      await api.addMessage(
                        draft,
                        message.trim(),
                        crypto.randomUUID(),
                      );
                      if (stillSelected()) {
                        setModelContent(message.trim());
                        setMessage("");
                      }
                      if (ownerId)
                        remember(
                          localKey("model", ownerId, draft.id),
                          message.trim(),
                        );
                      if (ownerId)
                        removeLocal(localKey("message", ownerId, draft.id));
                    }, "Message saved. Review the exact text below before asking a model.")
                  }
                >
                  Save message
                </Button>
              </div>
            </div>
            <div className="grid gap-4 rounded-card border border-line bg-surface p-4">
              <h2>Ask a model</h2>
              <p className="text-sm">
                Only the text below is sent. Review the destination and model
                first. Draft files are not attached.
              </p>
              <label className="grid gap-1">
                Model step purpose
                <select
                  value={stepIntent}
                  onChange={(event) => {
                    setStepIntent(
                      event.target.value as "proposal" | "question",
                    );
                    if (ownerId)
                      remember(
                        localKey("intent", ownerId, draft.id),
                        event.target.value,
                      );
                    if (event.target.value === "question") {
                      setResumeQuestionId("");
                      if (ownerId)
                        removeLocal(`composer:resume:${ownerId}:${draft.id}`);
                    }
                  }}
                >
                  <option value="proposal">Suggest a change</option>
                  <option value="question">Ask for missing information</option>
                </select>
              </label>
              <label className="grid gap-1">
                Connection
                <select
                  value={connectionId}
                  onChange={(event) => {
                    const next = connections.find(
                      (item) => item.id === event.target.value,
                    );
                    setConnectionId(event.target.value);
                    setModel(next?.selected_model ?? "");
                    if (ownerId) {
                      remember(
                        localKey("connection", ownerId, draft.id),
                        event.target.value,
                      );
                      remember(
                        localKey("selected-model", ownerId, draft.id),
                        next?.selected_model ?? "",
                      );
                    }
                  }}
                >
                  <option value="">Select an authorized connection</option>
                  {readyConnections.map((item) => (
                    <option key={item.id} value={item.id}>
                      {item.name}
                    </option>
                  ))}
                </select>
              </label>
              <label className="grid gap-1">
                Model
                <select
                  value={model}
                  onChange={(event) => {
                    setModel(event.target.value);
                    if (ownerId)
                      remember(
                        localKey("selected-model", ownerId, draft.id),
                        event.target.value,
                      );
                  }}
                >
                  <option value="">Select a model</option>
                  {modelChoices.map((item) => (
                    <option key={item} value={item}>
                      {item}
                    </option>
                  ))}
                </select>
              </label>
              {chosen && (
                <p>
                  Destination: <code>{chosen.endpoint}</code>
                </p>
              )}
              <label className="grid gap-1">
                Exact approved text for transmission
                <textarea
                  className="min-h-32"
                  value={modelContent}
                  onChange={(event) => {
                    setModelContent(event.target.value);
                    if (ownerId)
                      remember(
                        localKey("model", ownerId, draft.id),
                        event.target.value,
                      );
                  }}
                />
              </label>
              <label className="grid gap-1">
                Maximum output tokens (1–
                {capabilities?.maximum_output_tokens ?? "unavailable"})
                <input
                  type="number"
                  min={1}
                  max={capabilities?.maximum_output_tokens ?? undefined}
                  value={requestedTokens}
                  onChange={(event) => {
                    setRequestedTokens(event.target.value);
                    if (ownerId)
                      remember(
                        localKey("tokens", ownerId, draft.id),
                        event.target.value,
                      );
                  }}
                />
              </label>
              <fieldset className="space-y-2">
                <legend>Author entries for this model step</legend>
                <p className="text-sm">
                  Only selected, currently authorized author facts may be added
                  to the prompt. Preview their exact transmitted text before
                  sending.
                </p>
                {availableAuthors.length === 0 ? (
                  <p>No authorized author entries are available.</p>
                ) : (
                  availableAuthors.map((author) => (
                    <label key={author.id}>
                      <input
                        checked={modelAuthorIds.includes(author.id)}
                        onChange={(event) =>
                          setModelAuthorIds((previous) =>
                            event.target.checked
                              ? [...previous, author.id]
                              : previous.filter((id) => id !== author.id),
                          )
                        }
                        type="checkbox"
                      />{" "}
                      {author.name}
                    </label>
                  ))
                )}
                {moreAuthors && (
                  <Button
                    size="sm"
                    disabled={authorLoading || busy}
                    onClick={() => void loadMoreModelAuthors()}
                    type="button"
                  >
                    Load more model authors
                  </Button>
                )}
              </fieldset>
              {api.library && (
                <fieldset className="space-y-2">
                  <legend>Library excerpts to cite</legend>
                  <p className="text-sm">
                    Only selected excerpts you may read are added to the prompt
                    as reference data. Preview the exact text before sending.
                  </p>
                  <div className="mt-2 flex flex-wrap items-end gap-2">
                    <label className="grid gap-1">
                      Search the library
                      <input
                        maxLength={200}
                        onChange={(event) =>
                          setCitationQuery(event.target.value)
                        }
                        value={citationQuery}
                      />
                    </label>
                    <Button
                      disabled={busy || !citationQuery.trim()}
                      onClick={() => {
                        setCitationError("");
                        void api.library
                          .search(citationQuery.trim())
                          .then(setCitationHits)
                          .catch((failure: unknown) => {
                            if (expireIfUnauthorized(failure)) return;
                            setCitationHits(null);
                            setCitationError(safeError(failure));
                          });
                      }}
                      type="button"
                    >
                      Search excerpts
                    </Button>
                  </div>
                  {citationError && (
                    <Alert tone="danger">{citationError}</Alert>
                  )}
                  {citationHits?.length === 0 && <p>No matching excerpts.</p>}
                  {[
                    ...modelCitations,
                    ...(citationHits ?? []).filter(
                      (hit) =>
                        !modelCitations.some(
                          (item) =>
                            item.version_id === hit.version_id &&
                            item.chunk === hit.chunk,
                        ),
                    ),
                  ].map((hit) => {
                    const cited = modelCitations.some(
                      (item) =>
                        item.version_id === hit.version_id &&
                        item.chunk === hit.chunk,
                    );
                    return (
                      <label
                        className="block"
                        key={`${hit.version_id}#${hit.chunk}`}
                      >
                        <input
                          checked={cited}
                          disabled={
                            !cited && modelCitations.length >= MAXIMUM_CITATIONS
                          }
                          onChange={(event) =>
                            setModelCitations((previous) =>
                              event.target.checked
                                ? [...previous, hit]
                                : previous.filter(
                                    (item) =>
                                      item.version_id !== hit.version_id ||
                                      item.chunk !== hit.chunk,
                                  ),
                            )
                          }
                          type="checkbox"
                        />{" "}
                        Cite {hit.title}, version {hit.version_number}, excerpt{" "}
                        {hit.chunk + 1}: {hit.snippet}
                      </label>
                    );
                  })}
                </fieldset>
              )}
              {resumeQuestionId && !resumeAuthorsAvailable && (
                <Alert tone="danger">
                  An author from the original question is no longer available or
                  selected. Restore access and review a fresh prompt before
                  resuming.
                </Alert>
              )}
              {previewError && <Alert tone="danger">{previewError}</Alert>}
              {needsPromptPreview && (
                <div className="space-y-2">
                  <Button
                    size="sm"
                    disabled={
                      previewPending ||
                      !resumeAuthorsAvailable ||
                      !resumeCitationsAvailable ||
                      !modelReady ||
                      !modelContent.trim() ||
                      !Number.isSafeInteger(Number(requestedTokens)) ||
                      Number(requestedTokens) < 1 ||
                      Number(requestedTokens) >
                        (capabilities?.maximum_output_tokens ?? 0)
                    }
                    onClick={() => {
                      const fingerprint = promptFingerprint;
                      const selectedAtStart = selectionCounter.current;
                      setPreviewPending(true);
                      setPreviewError("");
                      void api
                        .previewStep(draft, {
                          connection_id: chosen!.id,
                          approved_endpoint: chosen!.endpoint,
                          approved_model: model,
                          content: modelContent.trim(),
                          author_ids: modelAuthorIds,
                          max_output_tokens: Number(requestedTokens),
                          ...(libraryRefs.length
                            ? { library_refs: libraryRefs }
                            : {}),
                        })
                        .then((result) => {
                          if (
                            selectedId.current === draft.id &&
                            selectionCounter.current === selectedAtStart
                          )
                            setPromptPreview({ fingerprint, result });
                        })
                        .catch((failure: unknown) => {
                          if (expireIfUnauthorized(failure)) return;
                          setPromptPreview(null);
                          setPreviewError(
                            failure instanceof ApiError &&
                              [403, 404, 409, 412].includes(failure.status)
                              ? "An author entry or cited excerpt changed or access was revoked. Refresh the preview and selection."
                              : safeError(failure),
                          );
                        })
                        .finally(() => setPreviewPending(false));
                    }}
                    type="button"
                  >
                    Preview exact prompt
                  </Button>
                  {currentPromptPreview ? (
                    <div className="space-y-2">
                      <p>Exact text selected for transmission:</p>
                      <pre className="max-h-64 overflow-auto rounded-card border border-line bg-surface p-3 whitespace-pre-wrap">
                        {currentPromptPreview.transmitted_content}
                      </pre>
                    </div>
                  ) : (
                    <p>
                      Preview the current prompt before sending author facts or
                      cited excerpts.
                    </p>
                  )}
                </div>
              )}
              <Button
                size="sm"
                type="button"
                disabled={
                  busy ||
                  !resumeAuthorsAvailable ||
                  !resumeCitationsAvailable ||
                  !modelReady ||
                  !modelContent.trim() ||
                  !Number.isSafeInteger(Number(requestedTokens)) ||
                  Number(requestedTokens) < 1 ||
                  Number(requestedTokens) >
                    (capabilities?.maximum_output_tokens ?? 0) ||
                  (needsPromptPreview && !currentPromptPreview)
                }
                onClick={() =>
                  void mutate(async (stillSelected) => {
                    const started = await api.startStep(
                      draft,
                      {
                        connection_id: chosen!.id,
                        approved_endpoint: chosen!.endpoint,
                        approved_model: model,
                        content: modelContent.trim(),
                        max_output_tokens: Number(requestedTokens),
                        intent: stepIntent,
                        ...(currentPromptPreview?.author_refs.length
                          ? { author_refs: currentPromptPreview.author_refs }
                          : {}),
                        ...(libraryRefs.length
                          ? { library_refs: libraryRefs }
                          : {}),
                        ...(currentPromptPreview &&
                        (currentPromptPreview.author_refs.length ||
                          libraryRefs.length)
                          ? {
                              author_preview_digest:
                                currentPromptPreview.preview_digest,
                            }
                          : {}),
                        ...(resumeQuestionId && stepIntent === "proposal"
                          ? { answered_question_id: resumeQuestionId }
                          : {}),
                      },
                      crypto.randomUUID(),
                    );
                    if (stillSelected()) setStep(started);
                    if (ownerId) {
                      remember(
                        `composer:step:${ownerId}:${draft.id}`,
                        started.id,
                      );
                      removeLocal(localKey("model", ownerId, draft.id));
                      removeLocal(`composer:resume:${ownerId}:${draft.id}`);
                    }
                    if (stillSelected()) setResumeQuestionId("");
                  }, "Model step queued for review.")
                }
              >
                Send reviewed text
              </Button>
              {step?.draft_id === draft.id && (
                <details
                  className="mt-3 rounded-card border border-line bg-surface p-3"
                  open={!settled.has(step.status)}
                >
                  <summary>
                    {step.intent === "question" ? "Question" : "Suggestion"}{" "}
                    step {step.status} · {step.model_identity}
                  </summary>
                  <p>Source: text explicitly reviewed for this model step.</p>
                  <p>
                    Result:{" "}
                    {step.question_id
                      ? "A question awaits your answer below."
                      : step.proposal_id
                        ? "A proposal is ready for human review below."
                        : "No published change."}
                  </p>
                  <p>Changes: none until you approve and publish a proposal.</p>
                  {step.error_code && <p>Safe error: {step.error_code}</p>}
                  {!settled.has(step.status) && (
                    <Button
                      size="sm"
                      type="button"
                      onClick={() =>
                        void mutate(async (stillSelected) => {
                          const cancelled = await api.cancelStep(
                            draft.id,
                            step.id,
                          );
                          if (stillSelected()) setStep(cancelled);
                        }, "Model step cancelled.")
                      }
                    >
                      Cancel step
                    </Button>
                  )}
                </details>
              )}
            </div>
            <section aria-label="Questions" className="space-y-3">
              <h2>Missing information</h2>
              {pages.questions.hasMore && (
                <Button
                  size="sm"
                  type="button"
                  disabled={loadingMore !== null}
                  onClick={() => void loadMore("questions")}
                >
                  {loadingMore === "questions"
                    ? "Loading questions…"
                    : "Load older questions"}
                </Button>
              )}
              {view.questions.length === 0 && (
                <p>No unanswered model questions for this draft.</p>
              )}
              {view.questions.map((question) => (
                <details
                  key={question.id}
                  className="rounded-card border border-line bg-surface p-4"
                  open={question.state === "pending"}
                >
                  <summary>
                    Question · {question.state} · version{" "}
                    {question.base_version}
                  </summary>
                  <p className="mt-3 whitespace-pre-wrap">{question.text}</p>
                  {question.state === "pending" ? (
                    <>
                      <label className="mt-3 grid gap-1">
                        Your answer
                        <textarea
                          className="min-h-24"
                          value={answerFor(question)}
                          onChange={(event) => {
                            setQuestionAnswers((previous) => ({
                              ...previous,
                              [question.id]: event.target.value,
                            }));
                            if (ownerId)
                              remember(
                                `composer:answer:${ownerId}:${draft.id}:${question.id}`,
                                event.target.value,
                              );
                          }}
                        />
                      </label>
                      <Button
                        size="sm"
                        type="button"
                        disabled={busy || !answerFor(question).trim()}
                        onClick={() =>
                          void mutate(async (stillSelected) => {
                            const answer = answerFor(question).trim();
                            const result = await api.answerQuestion(
                              draft,
                              question.id,
                              answer,
                              crypto.randomUUID(),
                            );
                            if (ownerId)
                              removeLocal(
                                `composer:answer:${ownerId}:${draft.id}:${question.id}`,
                              );
                            if (stillSelected()) {
                              setQuestionAnswers((previous) => {
                                const next = { ...previous };
                                delete next[question.id];
                                return next;
                              });
                              prepareAnsweredQuestion(question, answer);
                            }
                            return result;
                          }, "Your answer was saved. Review the exact text before resuming the model.")
                        }
                      >
                        Save answer
                      </Button>
                    </>
                  ) : (
                    <>
                      <p className="mt-2 whitespace-pre-wrap">
                        Your answer: {question.answer_content}
                      </p>
                      <Button
                        size="sm"
                        type="button"
                        disabled={busy || !question.answer_content}
                        onClick={() =>
                          prepareAnsweredQuestion(
                            question,
                            question.answer_content ?? "",
                          )
                        }
                      >
                        Prepare answer for model
                      </Button>
                    </>
                  )}
                </details>
              ))}
            </section>
            <section aria-label="Proposals" className="space-y-3">
              <h2>Proposals and questions</h2>
              {pages.proposals.hasMore && (
                <Button
                  size="sm"
                  type="button"
                  disabled={loadingMore !== null}
                  onClick={() => void loadMore("proposals")}
                >
                  {loadingMore === "proposals"
                    ? "Loading proposals…"
                    : "Load older proposals"}
                </Button>
              )}
              {view.proposals.length === 0 && (
                <p>
                  No suggestions yet. Missing or ambiguous facts need your
                  answer before publication.
                </p>
              )}
              {view.proposals.map((proposal) => (
                <details
                  key={proposal.id}
                  className="rounded-card border border-line bg-surface p-4"
                >
                  <summary>
                    Suggestion · {proposal.state} · version{" "}
                    {proposal.base_version}
                  </summary>
                  <div className="mt-3 space-y-2">
                    <p>
                      <strong>Result:</strong>{" "}
                      <span className="whitespace-pre-wrap">
                        {proposal.proposed_value}
                      </span>
                    </p>
                    <p>
                      <strong>Source and confidence:</strong>{" "}
                      {proposal.provenance}. Model assertions are unverified
                      until you approve them; no citation is implied.
                    </p>
                    <p>
                      <strong>Change:</strong> Approval records your chosen
                      text. Publication creates a new immutable revision only
                      for supported content.
                    </p>
                    <p>
                      <strong>Validation:</strong>{" "}
                      {proposal.state === "pending"
                        ? "Awaiting human decision"
                        : proposal.state}
                    </p>
                    {proposal.state === "pending" && (
                      <>
                        <label className="grid gap-1">
                          Corrected value
                          <textarea
                            className="min-h-24"
                            value={correctionFor(proposal)}
                            onChange={(event) => {
                              setEditing((previous) => ({
                                ...previous,
                                [proposal.id]: event.target.value,
                              }));
                              if (ownerId)
                                remember(
                                  `composer:correction:${ownerId}:${draft.id}:${proposal.id}`,
                                  event.target.value,
                                );
                            }}
                          />
                        </label>
                        <div className="mt-2 flex flex-wrap items-end gap-2">
                          <Button
                            size="sm"
                            type="button"
                            disabled={busy}
                            onClick={() =>
                              void decideProposal(proposal, "accepted")
                            }
                          >
                            Accept
                          </Button>
                          <Button
                            size="sm"
                            type="button"
                            disabled={
                              busy ||
                              !correctionFor(proposal).trim() ||
                              correctionFor(proposal) ===
                                proposal.proposed_value
                            }
                            onClick={() =>
                              void decideProposal(proposal, "edited")
                            }
                          >
                            Save correction
                          </Button>
                          <Button
                            size="sm"
                            type="button"
                            disabled={busy}
                            onClick={() =>
                              void decideProposal(proposal, "rejected")
                            }
                          >
                            Reject
                          </Button>
                        </div>
                      </>
                    )}
                    {officeChanges(proposal) && (
                      <ul aria-label="Proposed text changes">
                        {officeChanges(proposal)?.map((change) => (
                          <li key={change.target}>
                            {change.target}: “{change.expected_text}” → “
                            {change.text}”
                          </li>
                        ))}
                      </ul>
                    )}
                    {officeChanges(proposal) &&
                      (proposal.state === "accepted" ||
                        proposal.state === "edited") && (
                        <Button
                          size="sm"
                          type="button"
                          disabled={busy}
                          onClick={() =>
                            void mutate(
                              () =>
                                api.publishOfficeProposal(
                                  draft,
                                  proposal.id,
                                  crypto.randomUUID(),
                                ),
                              "Approved text edits published as an immutable revision.",
                            )
                          }
                        >
                          Publish approved text edits
                        </Button>
                      )}
                    {publishableMarkdown &&
                      !officeChanges(proposal) &&
                      (proposal.state === "accepted" ||
                        proposal.state === "edited") && (
                        <Button
                          size="sm"
                          type="button"
                          disabled={busy}
                          onClick={() =>
                            void mutate(
                              () =>
                                api.publishProposal(
                                  draft,
                                  proposal.id,
                                  crypto.randomUUID(),
                                ),
                              "Approved text published as an immutable revision.",
                            )
                          }
                        >
                          Publish approved text
                        </Button>
                      )}
                  </div>
                </details>
              ))}
            </section>
          </section>
          <section aria-label="Revision preview" className="min-w-0 space-y-4">
            {api.office &&
              revision &&
              revision.id === draft.current_revision_id &&
              (format === "docx" || format === "pptx") && (
                <ComposerOfficeEditPanel
                  api={api.office}
                  draftEtag={draft.etag}
                  draftId={draft.id}
                  expire={expireSession}
                  format={format}
                  key={revision.id}
                  model={officeModel}
                  onProposalReady={() => {
                    if (selectedId.current === draft.id) void load(draft.id);
                  }}
                  onPublished={(revisionId) => {
                    if (selectedId.current === draft.id)
                      void load(draft.id, revisionId);
                  }}
                  revisionId={revision.id}
                />
              )}
            {api.officeStructure &&
              revision &&
              revision.id === draft.current_revision_id &&
              (format === "docx" || format === "pptx") && (
                <ComposerOfficeStructurePanel
                  api={api.officeStructure}
                  draftEtag={draft.etag}
                  draftId={draft.id}
                  expire={expireSession}
                  format={format}
                  key={revision.id}
                  onPublished={(revisionId) => {
                    if (selectedId.current === draft.id)
                      void load(draft.id, revisionId);
                  }}
                  revisionId={revision.id}
                />
              )}
            {ownerId && (
              <ComposerFillPanel
                draft={draft}
                expire={expireSession}
                key={draft.id}
                onPublished={(revisionId) => {
                  if (selectedId.current === draft.id)
                    void load(draft.id, revisionId);
                }}
                ownerId={ownerId}
                revisions={view.revisions}
                sourceRevisionId={draft.current_revision_id}
              />
            )}
            <div className="flex flex-wrap items-center justify-between gap-3">
              <h2>Revision preview</h2>
              <Button
                size="sm"
                type="button"
                disabled={busy}
                onClick={() =>
                  void mutate(
                    () => api.captureSource(draft, crypto.randomUUID()),
                    "Original source captured as an immutable revision.",
                  )
                }
              >
                Capture source revision
              </Button>
            </div>
            {publishableMarkdown && (
              <div className="space-y-3 rounded-card border border-line bg-surface p-4">
                <h3 className="font-semibold">
                  Generate from approved content
                </h3>
                <p>
                  Your current edits or approved suggestion become a frozen
                  source. Generation runs in the background; the current
                  revision remains available until the new one is ready.
                </p>
                <div className="mt-2 flex flex-wrap items-end gap-2">
                  <label className="grid gap-1">
                    Output format
                    <select
                      aria-label="Output format"
                      value={output}
                      onChange={(event) => {
                        const next = event.target.value as
                          "docx" | "pdf" | "pptx";
                        setOutput(next);
                        setTemplateError("");
                        setTemplateId("");
                        setTemplates([]);
                        if (ownerId)
                          remember(localKey("output", ownerId, draft.id), next);
                      }}
                    >
                      <option value="docx">Word document (DOCX)</option>
                      <option value="pdf">PDF</option>
                      <option value="pptx">PowerPoint (PPTX)</option>
                    </select>
                  </label>
                  <label className="grid gap-1">
                    Style template
                    <select
                      aria-label="Style template"
                      disabled={templateLoading}
                      value={templateId}
                      onChange={(event) => {
                        setTemplateId(event.target.value);
                        if (ownerId)
                          remember(
                            localKey("template", ownerId, draft.id),
                            event.target.value || "pandoc",
                          );
                      }}
                    >
                      <option value="">Pandoc default</option>
                      {templates
                        .filter((item) => item.current_version_id)
                        .map((item) => (
                          <option key={item.id} value={item.id}>
                            {item.name}
                          </option>
                        ))}
                    </select>
                  </label>
                </div>
                {output === "pptx" && (
                  <div className="mt-2 flex flex-wrap items-end gap-2">
                    <label className="grid gap-1">
                      Markdown format
                      <select
                        value={dialect}
                        onChange={(event) => {
                          const next = event.target.value as
                            "auto" | "markdown" | "marp";
                          setDialect(next);
                          if (ownerId)
                            remember(
                              localKey("dialect", ownerId, draft.id),
                              next,
                            );
                        }}
                      >
                        <option value="auto">Detect Markdown or Marp</option>
                        <option value="markdown">Markdown</option>
                        <option value="marp">Marp</option>
                      </select>
                    </label>
                    <label className="grid gap-1">
                      Slide heading level
                      <select
                        value={slideLevel}
                        onChange={(event) => {
                          const next = Number(event.target.value);
                          setSlideLevel(next);
                          if (ownerId)
                            remember(
                              localKey("slide-level", ownerId, draft.id),
                              String(next),
                            );
                        }}
                      >
                        {[1, 2, 3, 4, 5, 6].map((level) => (
                          <option key={level} value={level}>
                            {"#".repeat(level)}
                          </option>
                        ))}
                      </select>
                    </label>
                  </div>
                )}
                {templateError && (
                  <div role="alert">
                    <p>
                      Templates could not be loaded. Generation is paused to
                      preserve your selected style.
                    </p>
                    <Button
                      size="sm"
                      type="button"
                      onClick={() => setTemplateRefresh((value) => value + 1)}
                    >
                      Retry templates
                    </Button>
                  </div>
                )}
                <Button
                  size="sm"
                  type="button"
                  disabled={
                    busy ||
                    templateLoading ||
                    Boolean(templateError) ||
                    !draftTitle.trim() ||
                    (generation !== null &&
                      !generationSettled.has(generation.status) &&
                      generation.result_revision_id === null)
                  }
                  onClick={() => void generateDocument()}
                >
                  {busy ? "Preparing…" : `Generate ${output.toUpperCase()}`}
                </Button>
                {generation?.draft_id === draft.id &&
                  !generationSettled.has(generation.status) && (
                    <Alert role="status">
                      Generating {generation.output.toUpperCase()}…
                    </Alert>
                  )}
                {failure && (
                  <Alert tone="danger">
                    <div className="grid gap-1">
                      <p className="font-medium" title={failure.code}>
                        {failure.text}
                      </p>
                      {failure.guidance && <p>{failure.guidance}</p>}
                    </div>
                  </Alert>
                )}
                {generation && generation.draft_id === draft.id && (
                  <details
                    className="rounded-card border border-line bg-surface p-3"
                    open={
                      !generationSettled.has(generation.status) ||
                      (generation.status === "succeeded" &&
                        generation.publishable &&
                        (draftContent !== draft.content ||
                          draftTitle !== draft.title))
                    }
                  >
                    <summary>
                      Generation · {generation.output.toUpperCase()} ·{" "}
                      {generation.status}
                    </summary>
                    {failure?.code && (
                      <p className="font-mono text-xs text-muted">
                        Code: {failure.code}
                      </p>
                    )}
                    {generation.result_revision_id &&
                      revision?.id !== generation.result_revision_id && (
                        <Button
                          size="sm"
                          type="button"
                          onClick={() =>
                            void load(draft.id, generation.result_revision_id!)
                          }
                        >
                          Open generated revision
                        </Button>
                      )}
                    {generation.status === "succeeded" &&
                      !generation.publishable &&
                      !generation.result_revision_id && (
                        <p>
                          The draft changed during generation. Review its
                          current content before generating again.
                        </p>
                      )}
                    {generation.status === "succeeded" &&
                      generation.publishable &&
                      (draftContent !== draft.content ||
                        draftTitle !== draft.title) && (
                        <p>
                          You have unsaved document edits. Save and generate
                          again after review; this result will not replace them.
                        </p>
                      )}
                    {!generationSettled.has(generation.status) && (
                      <Button
                        size="sm"
                        type="button"
                        disabled={busy}
                        onClick={() =>
                          void mutate(async (stillSelected) => {
                            const cancelled = await api.cancelGeneration(
                              draft.id,
                              generation.id,
                            );
                            if (stillSelected()) setGeneration(cancelled);
                          }, "Generation cancellation requested.")
                        }
                      >
                        Cancel generation
                      </Button>
                    )}
                    {generation.status === "succeeded" &&
                      generation.publishable &&
                      !generation.result_revision_id &&
                      draftContent === draft.content &&
                      draftTitle === draft.title && (
                        <Button
                          size="sm"
                          type="button"
                          onClick={() => {
                            const selectedAtStart = selectionCounter.current;
                            void api
                              .generation(draft.id, generation.id)
                              .then((result) => {
                                if (
                                  selectedId.current === draft.id &&
                                  selectionCounter.current === selectedAtStart
                                )
                                  setGeneration(result);
                              })
                              .catch((failure) => {
                                if (expireIfUnauthorized(failure)) return;
                                if (
                                  selectedId.current === draft.id &&
                                  selectionCounter.current === selectedAtStart
                                )
                                  setError(safeError(failure));
                              });
                          }}
                        >
                          Retry publication
                        </Button>
                      )}
                  </details>
                )}
              </div>
            )}
            <label className="grid gap-1">
              History
              <select
                aria-label="Revision history"
                value={revision?.id ?? ""}
                onChange={(event) => void chooseRevision(event.target.value)}
              >
                <option value="">No revision selected</option>
                {view.revisions.map((item) => {
                  const label = revisionLabel(item.operation);
                  return (
                    <option key={item.id} value={item.id}>
                      {label
                        ? `Revision ${item.number} · ${label}`
                        : `Revision ${item.number}`}
                    </option>
                  );
                })}
              </select>
            </label>
            {pages.revisions.hasMore && (
              <Button
                size="sm"
                type="button"
                disabled={loadingMore !== null}
                onClick={() => void loadMore("revisions")}
              >
                {loadingMore === "revisions"
                  ? "Loading revisions…"
                  : "Load older revisions"}
              </Button>
            )}
            {revision ? (
              <>
                {format &&
                  activePreview?.draftId === draft.id &&
                  (activePreview.revisionId === revision.id ? (
                    <p role="status">
                      Displaying {activePreview.format.toUpperCase()} revision{" "}
                      {revision.number}.
                    </p>
                  ) : (
                    <p role="status">
                      Displaying the previous{" "}
                      {activePreview.format.toUpperCase()} preview while
                      revision {revision.number} is selected.
                    </p>
                  ))}
                {format ? (
                  <ComposerPreview
                    draftId={draft.id}
                    revisionId={revision.id}
                    format={format}
                    previewSha256={previewArtifact?.sha256}
                    previewUrl={artifactUrl(draft.id, revision.id, "preview")}
                    downloadUrl={artifactUrl(draft.id, revision.id, "download")}
                    onActiveRevisionChange={onActiveRevisionChange}
                    onUnauthorized={() => {
                      if (currentOwner()) auth.expire();
                    }}
                    onDownload={downloadActiveRevision}
                  />
                ) : activeTextPreview !== null ? (
                  <pre className="max-h-[40rem] overflow-auto rounded-card border border-line bg-surface p-3 whitespace-pre-wrap">
                    {activeTextPreview}
                  </pre>
                ) : (
                  <p>
                    Native preview is unavailable for this source type. Download
                    the exact revision to inspect it.
                  </p>
                )}
                <div className="mt-2 flex flex-wrap items-end gap-2">
                  {!format && (
                    <Button
                      size="sm"
                      type="button"
                      variant="ghost"
                      onClick={() => {
                        const mediaType = revision.artifacts.find(
                          (item) => item.kind === "download",
                        )?.media_type;
                        void downloadRevision(
                          draft.id,
                          revision.id,
                          fileFormat(mediaType ?? "") ??
                            (mediaType === "application/zip"
                              ? "zip"
                              : mediaType === "text/markdown"
                                ? "md"
                                : "bin"),
                        );
                      }}
                    >
                      Download revision {revision.number}
                    </Button>
                  )}
                  <Button
                    size="sm"
                    type="button"
                    disabled={busy}
                    onClick={() =>
                      void mutate(
                        () =>
                          api.restore(draft, revision.id, crypto.randomUUID()),
                        "A copy-forward revision was created.",
                      )
                    }
                  >
                    Restore as new revision
                  </Button>
                </div>
                <details className="rounded-card border border-line bg-surface p-3">
                  <summary>Changes and source details</summary>
                  <div className="font-mono text-xs break-all text-muted">
                    <p>Revision ID: {revision.id}</p>
                    <p>Operation: {revision.operation}</p>
                    <p>Provenance: {revision.provenance}</p>
                    <p>Source SHA-256: {revision.source_sha256}</p>
                    <p>
                      Restored from:{" "}
                      {revision.restored_from_revision_id ?? "None"}
                    </p>
                  </div>
                  {activeDiff && (
                    <div
                      aria-label="Semantic changes"
                      className="mt-3 space-y-2"
                    >
                      <h3 className="font-semibold">
                        {activeDiff.scope === "approved_markdown"
                          ? "Approved Markdown changes from previous revision"
                          : "Artifact text changes from previous revision"}
                      </h3>
                      {activeDiff.status === "unavailable" && (
                        <p>
                          {activeDiff.reason ??
                            "A semantic comparison is unavailable for this file type."}
                        </p>
                      )}
                      {activeDiff.status === "unchanged" && (
                        <p>No semantic text change.</p>
                      )}
                      {activeDiff.metadata_changes.length > 0 && (
                        <div>
                          <p>Revision settings changed:</p>
                          <ul className="list-disc pl-5">
                            {activeDiff.metadata_changes.map((change) => (
                              <li key={change}>{change}</li>
                            ))}
                          </ul>
                        </div>
                      )}
                      {activeDiff.changes.map((change, index) => (
                        <div
                          key={`${change.before_start}-${change.after_start}-${index}`}
                          className="border-l-2 border-accent pl-2"
                        >
                          <p>
                            {change.kind}: lines {change.before_start}–
                            {change.before_end} to {change.after_start}–
                            {change.after_end}
                          </p>
                          <del className="block whitespace-pre-wrap">
                            {change.before_text}
                          </del>
                          <ins className="block whitespace-pre-wrap">
                            {change.after_text}
                          </ins>
                        </div>
                      ))}
                    </div>
                  )}
                </details>
              </>
            ) : (
              <p>
                No preview revision yet. Capture the source to establish an
                exact artifact pair.
              </p>
            )}
          </section>
        </div>
      )}
    </AppShell>
  );
}
