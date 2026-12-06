"use client";

import { useEffect, useState, type FormEvent } from "react";
import { undefined_ } from "valibot";
import { Alert, ItemList, TextField } from "../../components/primitives";
import type {
  ApiTokenListResponse,
  CreatedApiTokenResponse,
  TokenScope,
} from "../api/generated/types.gen";
import {
  vApiTokenListResponse,
  vApiTokenPolicyResponse,
  vCreatedApiTokenResponse,
  vTokenScope,
} from "../api/generated/valibot.gen";
import { ApiError, ApiTransport } from "../api/transport";

const api = new ApiTransport();
const pageSize = 25;
const presets: { label: string; scopes: TokenScope[] }[] = [
  { label: "Conversion", scopes: ["conversions", "templates:read"] },
  { label: "Template editing", scopes: ["templates:write"] },
  { label: "Administration", scopes: ["admin"] },
];

export function ApiTokensWorkspace({
  admin,
  expire,
  transport = api,
}: {
  admin: boolean;
  expire: () => void;
  transport?: ApiTransport;
}) {
  const [offset, setOffset] = useState(0);
  const [revision, setRevision] = useState(0);
  const [catalog, setCatalog] = useState<ApiTokenListResponse>();
  const [scopes, setScopes] = useState<TokenScope[]>(presets[0]!.scopes);
  const [created, setCreated] = useState<CreatedApiTokenResponse>();
  const [copied, setCopied] = useState(false);
  const [pending, setPending] = useState(false);
  const [problem, setProblem] = useState<string>();

  useEffect(() => {
    const abort = new AbortController();
    void transport
      .json(
        `/api/v1/tokens?offset=${offset}&limit=${pageSize}`,
        vApiTokenListResponse,
        { signal: abort.signal },
      )
      .then(setCatalog)
      .catch((error: unknown) => {
        if (abort.signal.aborted) return;
        if (error instanceof ApiError && error.status === 401) expire();
        else setProblem("The token list could not be loaded.");
      });
    return () => abort.abort();
  }, [expire, offset, revision, transport]);

  const maxDays = Math.min(
    catalog?.maximum_lifetime_days ?? 365,
    scopes.includes("admin") ? 90 : 365,
  );

  async function mutate(action: () => Promise<unknown>) {
    setPending(true);
    setProblem(undefined);
    try {
      await action();
      setRevision((value) => value + 1);
    } catch (error) {
      if (error instanceof ApiError && error.status === 401) expire();
      else
        setProblem(
          error instanceof ApiError ? error.message : "The request failed.",
        );
    } finally {
      setPending(false);
    }
  }

  function create(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = event.currentTarget;
    const fields = new FormData(form);
    void mutate(async () => {
      const result = await transport.json(
        "/api/v1/tokens",
        vCreatedApiTokenResponse,
        {
          method: "POST",
          csrf: true,
          body: JSON.stringify({
            name: fields.get("name"),
            scopes,
            expires_in_days: Number(fields.get("days")),
          }),
        },
      );
      setCopied(false);
      setCreated(result);
      setOffset(0);
      form.reset();
    });
  }

  function revoke(id?: string) {
    if (!window.confirm(id ? "Revoke this token?" : "Revoke all your tokens?"))
      return;
    void mutate(async () => {
      await transport.cancel(
        id ? `/api/v1/tokens/${id}` : "/api/v1/tokens",
        undefined_(),
      );
      if (!id || id === created?.id) setCreated(undefined);
    });
  }

  function togglePolicy(enabled: boolean) {
    void mutate(async () => {
      await transport.json(
        "/api/v1/admin/api-token-policy",
        vApiTokenPolicyResponse,
        {
          method: "PUT",
          csrf: true,
          body: JSON.stringify({ enabled }),
        },
      );
    });
  }

  async function copy() {
    if (!created) return;
    try {
      await navigator.clipboard.writeText(created.token);
      setCopied(true);
    } catch {
      setProblem("Copy failed. Select and copy the token manually.");
    }
  }

  return (
    <section className="space-y-5" aria-labelledby="token-title">
      <h1 id="token-title" className="text-3xl font-semibold">
        API tokens
      </h1>
      {problem && <Alert tone="danger">{problem}</Alert>}
      {admin && catalog && (
        <button
          className="rounded-control border border-muted px-3 py-1 disabled:opacity-60"
          type="button"
          disabled={pending}
          onClick={() => togglePolicy(!catalog.enabled)}
        >
          {catalog.enabled ? "Disable API tokens" : "Enable API tokens"}
        </button>
      )}
      {catalog?.enabled === false && <Alert>API tokens are disabled.</Alert>}
      {catalog?.enabled && (
        <form className="max-w-xl space-y-3" onSubmit={create}>
          <div className="flex flex-wrap gap-3">
            <TextField
              name="name"
              label="Token name"
              required
              maxLength={100}
            />
            <TextField
              key={maxDays}
              name="days"
              label="Expires in days"
              type="number"
              min={1}
              max={maxDays}
              defaultValue={Math.min(maxDays, 90)}
              required
            />
          </div>
          <fieldset className="space-y-2">
            <legend>Scopes</legend>
            <div className="flex flex-wrap gap-2">
              {presets
                .filter((preset) => admin || !preset.scopes.includes("admin"))
                .map((preset) => (
                  <button
                    key={preset.label}
                    className="rounded-control border border-muted px-3 py-1 disabled:opacity-60"
                    type="button"

                    onClick={() => setScopes(preset.scopes)}
                  >
                    {preset.label}
                  </button>
                ))}
            </div>
            <div className="flex flex-wrap gap-3">
              {vTokenScope.options
                .filter((scope) => admin || scope !== "admin")
                .map((scope) => (
                  <label key={scope} className="flex items-center gap-2">
                    <input
                      type="checkbox"
                      checked={scopes.includes(scope)}
                      onChange={(event) =>
                        setScopes((current) =>
                          event.target.checked
                            ? [...current, scope]
                            : current.filter((value) => value !== scope),
                        )
                      }
                    />
                    {scope}
                  </label>
                ))}
            </div>
          </fieldset>
          <button
            className="primary-button"
            type="submit"
            disabled={pending || scopes.length === 0}
          >
            Create token
          </button>
        </form>
      )}
      {created && (
        <section className="max-w-xl space-y-2 rounded-control border border-muted p-3">
          <TextField
            label="New token, shown once"
            readOnly
            autoComplete="off"
            spellCheck={false}
            value={created.token}
          />
          <div className="flex gap-2">
            <button
              className="primary-button"
              type="button"
              onClick={() => void copy()}
            >
              {copied ? "Copied" : "Copy"}
            </button>
            <button
              className="rounded-control border border-muted px-3 py-1 disabled:opacity-60"
              type="button"
              onClick={() => setCreated(undefined)}
            >
              Dismiss
            </button>
          </div>
        </section>
      )}
      {catalog && (
        <>
          <ItemList label="Your API tokens">
            {catalog.tokens.map((token) => (
              <li
                key={token.id}
                className="flex flex-wrap items-center justify-between gap-2 p-3"
              >
                <div>
                  <strong>{token.name}</strong>
                  <p>{token.scopes.join(", ")}</p>
                  <p>
                    {token.revoked_at ? "Revoked" : "Expires"}{" "}
                    <time dateTime={token.revoked_at ?? token.expires_at}>
                      {new Date(
                        token.revoked_at ?? token.expires_at,
                      ).toLocaleDateString()}
                    </time>
                  </p>
                </div>
                {!token.revoked_at && (
                  <button
                    className="rounded-control border border-muted px-3 py-1 disabled:opacity-60"
                    type="button"
                    disabled={pending}
                    onClick={() => revoke(token.id)}
                  >
                    Revoke
                  </button>
                )}
              </li>
            ))}
          </ItemList>
          {catalog.tokens.some((token) => !token.revoked_at) && (
            <button
              className="rounded-control border border-muted px-3 py-1 disabled:opacity-60"
              type="button"
              disabled={pending}
              onClick={() => revoke()}
            >
              Revoke all
            </button>
          )}
          {(offset > 0 || catalog.tokens.length === pageSize) && (
            <div className="flex gap-2">
              <button
                className="rounded-control border border-muted px-3 py-1 disabled:opacity-60"
                type="button"
                disabled={offset === 0}
                onClick={() => setOffset(offset - pageSize)}
              >
                Previous
              </button>
              <button
                className="rounded-control border border-muted px-3 py-1 disabled:opacity-60"
                type="button"
                disabled={catalog.tokens.length < pageSize}
                onClick={() => setOffset(offset + pageSize)}
              >
                Next
              </button>
            </div>
          )}
        </>
      )}
    </section>
  );
}
