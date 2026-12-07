import { appendDocumentOptions } from "../conversion/document-options";
import type {
  CitationStylePageResponse,
  CitationStyleResponse,
  IdleSessionPolicyResponse,
  DocumentOptions,
  TemplateAdministrationContextResponse,
  TemplateKind,
  TemplatePageResponse,
  TemplateResponse,
  TemplateVersionResponse,
  UserResponse,
} from "../api/generated/types.gen";
import {
  vArchiveTemplateApiV1CitationStylesTemplateIdArchivePostResponse,
  vCreateTemplateApiV1CitationStylesPostResponse,
  vGetTemplateApiV1CitationStylesTemplateIdGetResponse,
  vListTemplatesApiV1CitationStylesGetResponse,
  vUpdateTemplateApiV1CitationStylesTemplateIdPatchResponse,
  vArchiveTemplateApiV1TemplatesTemplateIdArchivePostResponse,
  vClearPreferredTemplateApiV1TemplatePreferenceDeleteResponse,
  vCreateTemplateApiV1TemplatesPostResponse,
  vCreateUserApiV1AdminUsersPostResponse,
  vDeleteTemplateApiV1TemplatesTemplateIdDeleteResponse,
  vGetSessionPolicyApiV1AdminSessionPolicyGetResponse,
  vGetTemplateAdministrationContextApiV1TemplateContextGetResponse,
  vGetTemplateApiV1TemplatesTemplateIdGetResponse,
  vListTemplateVersionsApiV1TemplatesTemplateIdVersionsGetResponse,
  vListTemplatesApiV1TemplatesGetResponse,
  vListUsersApiV1AdminUsersGetResponse,
  vReplaceTemplateApiV1TemplatesTemplateIdContentPutResponse,
  vResetUserPasswordApiV1AdminUsersUserIdPasswordPostResponse,
  vRestoreTemplateVersionApiV1TemplatesTemplateIdVersionsVersionIdRestorePostResponse,
  vSetPreferredTemplateApiV1TemplatesTemplateIdPreferredPutResponse,
  vSetSystemFallbackTemplateApiV1TemplatesTemplateIdSystemFallbackPutResponse,
  vSetUserActiveApiV1AdminUsersUserIdActivePatchResponse,
  vSetUserPasswordChangeRequiredApiV1AdminUsersUserIdPasswordChangeRequiredPatchResponse,
  vUpdateTemplateApiV1TemplatesTemplateIdPatchResponse,
  vUpdateSessionPolicyApiV1AdminSessionPolicyPutResponse,
} from "../api/generated/valibot.gen";
import { ApiTransport, type ApiPath, type JsonResult } from "../api/transport";
import { appendExpectedFonts } from "./operations";

export interface TemplateFilters {
  description?: string;
  name?: string;
  ownerId?: string;
  status?: "active" | "archived";
}

export type CatalogueTemplate =
  TemplateResponse | (CitationStyleResponse & { document_options?: never });

export interface TemplateCreateInput {
  documentOptions?: DocumentOptions;
  kind?: TemplateKind | "csl";
  content: File;
  description: string;
  expectedFonts: string;
  name: string;
}

export class AdministrationApi {
  private readonly citationStyles = new Set<string>();

  private catalogue(id: string) {
    return this.citationStyles.has(id)
      ? "/api/v1/citation-styles"
      : "/api/v1/templates";
  }

  constructor(private readonly transport = new ApiTransport()) {}

  async templateContext(
    signal?: AbortSignal,
  ): Promise<TemplateAdministrationContextResponse> {
    return this.transport.json(
      "/api/v1/template-context",
      vGetTemplateAdministrationContextApiV1TemplateContextGetResponse,
      { signal },
    );
  }

  async allTemplates(
    filters: TemplateFilters,
    signal?: AbortSignal,
  ): Promise<CatalogueTemplate[]> {
    const templates = await this.listCatalogue(false, filters, signal);
    const styles = await this.listCatalogue(true, filters, signal);
    for (const style of styles) this.citationStyles.add(style.id);
    return [...templates, ...styles];
  }

  private async listCatalogue(
    styles: boolean,
    filters: TemplateFilters,
    signal?: AbortSignal,
  ): Promise<CatalogueTemplate[]> {
    const items: CatalogueTemplate[] = [];
    let offset = 0;
    do {
      const query = new URLSearchParams({
        limit: "100",
        offset: String(offset),
      });
      if (filters.name) query.set("name", filters.name);
      if (filters.description) query.set("description", filters.description);
      if (filters.ownerId) query.set("owner_id", filters.ownerId);
      if (filters.status) query.set("status", filters.status);
      const page: TemplatePageResponse | CitationStylePageResponse =
        await this.transport.json(
          styles
            ? `/api/v1/citation-styles?${query}`
            : `/api/v1/templates?${query}`,
          styles
            ? vListTemplatesApiV1CitationStylesGetResponse
            : vListTemplatesApiV1TemplatesGetResponse,
          { signal },
        );
      items.push(...page.items);
      offset += page.items.length;
      if (page.items.length === 0 || offset >= page.total) return items;
    } while (true);
  }

  template(
    id: string,
    signal?: AbortSignal,
  ): Promise<JsonResult<CatalogueTemplate>> {
    return this.transport.jsonWithMetadata(
      `${this.catalogue(id)}/${id}`,
      this.citationStyles.has(id)
        ? vGetTemplateApiV1CitationStylesTemplateIdGetResponse
        : vGetTemplateApiV1TemplatesTemplateIdGetResponse,
      { signal },
    );
  }

  versions(
    id: string,
    signal?: AbortSignal,
  ): Promise<TemplateVersionResponse[]> {
    return this.transport.json(
      `${this.catalogue(id)}/${id}/versions`,
      vListTemplateVersionsApiV1TemplatesTemplateIdVersionsGetResponse,
      { signal },
    );
  }

  templateContent(
    templateId: string,
    versionId?: string,
    signal?: AbortSignal,
  ): Promise<Response> {
    const path: ApiPath = versionId
      ? `${this.catalogue(templateId)}/${templateId}/versions/${versionId}/content`
      : `${this.catalogue(templateId)}/${templateId}/content`;
    return this.transport.download(path, { signal });
  }

  async create(
    input: TemplateCreateInput,
    signal?: AbortSignal,
  ): Promise<CatalogueTemplate> {
    const form = new FormData();
    form.append("name", input.name);
    const csl = input.kind === "csl";
    if (!csl) form.append("kind", input.kind ?? "docx");
    form.append("description", input.description);
    appendExpectedFonts(form, input.expectedFonts);
    appendDocumentOptions(form, input.documentOptions);
    form.append("content", input.content);
    const created = await this.transport.multipart(
      csl ? "/api/v1/citation-styles" : "/api/v1/templates",
      form,
      csl
        ? vCreateTemplateApiV1CitationStylesPostResponse
        : vCreateTemplateApiV1TemplatesPostResponse,
      { csrf: true, signal },
    );
    if (created.kind === "csl") this.citationStyles.add(created.id);
    return created;
  }

  updateMetadata(
    id: string,
    etag: string,
    name: string,
    description: string,
    signal?: AbortSignal,
    documentOptions?: DocumentOptions,
  ): Promise<JsonResult<CatalogueTemplate>> {
    return this.transport.jsonWithMetadata(
      `${this.catalogue(id)}/${id}`,
      this.citationStyles.has(id)
        ? vUpdateTemplateApiV1CitationStylesTemplateIdPatchResponse
        : vUpdateTemplateApiV1TemplatesTemplateIdPatchResponse,
      {
        body: JSON.stringify({
          description,
          name,
          document_options: documentOptions,
        }),
        csrf: true,
        etag,
        method: "PATCH",
        signal,
      },
    );
  }

  replace(
    id: string,
    etag: string,
    content: File,
    expectedFonts: string,
    signal?: AbortSignal,
  ): Promise<JsonResult<TemplateVersionResponse>> {
    const form = new FormData();
    form.append("content", content);
    appendExpectedFonts(form, expectedFonts);
    return this.transport.jsonWithMetadata(
      `${this.catalogue(id)}/${id}/content`,
      vReplaceTemplateApiV1TemplatesTemplateIdContentPutResponse,
      { body: form, csrf: true, etag, method: "PUT", signal },
    );
  }

  restore(
    templateId: string,
    versionId: string,
    etag: string,
    signal?: AbortSignal,
  ): Promise<JsonResult<TemplateVersionResponse>> {
    return this.transport.jsonWithMetadata(
      `${this.catalogue(templateId)}/${templateId}/versions/${versionId}/restore`,
      vRestoreTemplateVersionApiV1TemplatesTemplateIdVersionsVersionIdRestorePostResponse,
      { csrf: true, etag, method: "POST", signal },
    );
  }

  archive(
    id: string,
    etag: string,
    signal?: AbortSignal,
  ): Promise<JsonResult<CatalogueTemplate>> {
    return this.transport.jsonWithMetadata(
      `${this.catalogue(id)}/${id}/archive`,
      this.citationStyles.has(id)
        ? vArchiveTemplateApiV1CitationStylesTemplateIdArchivePostResponse
        : vArchiveTemplateApiV1TemplatesTemplateIdArchivePostResponse,
      { csrf: true, etag, method: "POST", signal },
    );
  }

  async delete(id: string, etag: string, signal?: AbortSignal): Promise<void> {
    await this.transport.json(
      `${this.catalogue(id)}/${id}`,
      vDeleteTemplateApiV1TemplatesTemplateIdDeleteResponse,
      { csrf: true, etag, method: "DELETE", signal },
    );
    this.citationStyles.delete(id);
  }

  async setPreferred(id: string, signal?: AbortSignal): Promise<void> {
    await this.transport.json(
      `/api/v1/templates/${id}/preferred`,
      vSetPreferredTemplateApiV1TemplatesTemplateIdPreferredPutResponse,
      { csrf: true, method: "PUT", signal },
    );
  }

  async clearPreferred(signal?: AbortSignal): Promise<void> {
    await this.transport.json(
      "/api/v1/template-preference",
      vClearPreferredTemplateApiV1TemplatePreferenceDeleteResponse,
      { csrf: true, method: "DELETE", signal },
    );
  }

  async setFallback(id: string, signal?: AbortSignal): Promise<void> {
    await this.transport.json(
      `/api/v1/templates/${id}/system-fallback`,
      vSetSystemFallbackTemplateApiV1TemplatesTemplateIdSystemFallbackPutResponse,
      { csrf: true, method: "PUT", signal },
    );
  }

  users(signal?: AbortSignal): Promise<UserResponse[]> {
    return this.transport.json(
      "/api/v1/admin/users",
      vListUsersApiV1AdminUsersGetResponse,
      { signal },
    );
  }

  sessionPolicy(
    signal?: AbortSignal,
  ): Promise<JsonResult<IdleSessionPolicyResponse>> {
    return this.transport.jsonWithMetadata(
      "/api/v1/admin/session-policy",
      vGetSessionPolicyApiV1AdminSessionPolicyGetResponse,
      { signal },
    );
  }

  updateSessionPolicy(
    etag: string,
    userIdleMinutes: number,
    adminIdleMinutes: number,
    signal?: AbortSignal,
  ): Promise<JsonResult<IdleSessionPolicyResponse>> {
    return this.transport.jsonWithMetadata(
      "/api/v1/admin/session-policy",
      vUpdateSessionPolicyApiV1AdminSessionPolicyPutResponse,
      {
        body: JSON.stringify({
          admin_idle_minutes: adminIdleMinutes,
          user_idle_minutes: userIdleMinutes,
        }),
        csrf: true,
        etag,
        method: "PUT",
        signal,
      },
    );
  }

  createUser(
    username: string,
    password: string,
    passwordChangeRequired: boolean,
    signal?: AbortSignal,
  ): Promise<UserResponse> {
    return this.transport.json(
      "/api/v1/admin/users",
      vCreateUserApiV1AdminUsersPostResponse,
      {
        body: JSON.stringify({
          password,
          password_change_required: passwordChangeRequired,
          username,
        }),
        csrf: true,
        method: "POST",
        signal,
      },
    );
  }

  setActive(
    id: string,
    active: boolean,
    signal?: AbortSignal,
  ): Promise<UserResponse> {
    return this.transport.json(
      `/api/v1/admin/users/${id}/active`,
      vSetUserActiveApiV1AdminUsersUserIdActivePatchResponse,
      {
        body: JSON.stringify({ active }),
        csrf: true,
        method: "PATCH",
        signal,
      },
    );
  }

  async resetPassword(
    id: string,
    password: string,
    passwordChangeRequired: boolean,
    signal?: AbortSignal,
  ): Promise<void> {
    await this.transport.json(
      `/api/v1/admin/users/${id}/password`,
      vResetUserPasswordApiV1AdminUsersUserIdPasswordPostResponse,
      {
        body: JSON.stringify({
          password,
          password_change_required: passwordChangeRequired,
        }),
        csrf: true,
        method: "POST",
        signal,
      },
    );
  }

  setPasswordChangeRequired(
    id: string,
    required: boolean,
    signal?: AbortSignal,
  ): Promise<UserResponse> {
    return this.transport.json(
      `/api/v1/admin/users/${id}/password-change-required`,
      vSetUserPasswordChangeRequiredApiV1AdminUsersUserIdPasswordChangeRequiredPatchResponse,
      {
        body: JSON.stringify({ required }),
        csrf: true,
        method: "PATCH",
        signal,
      },
    );
  }
}
