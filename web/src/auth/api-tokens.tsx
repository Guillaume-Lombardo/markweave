"use client";

import { useEffect, useId, useState, type FormEvent } from "react";
import { undefined_ } from "valibot";
import {
  Alert,
  Badge,
  Button,
  Card,
  Dialog,
  ItemList,
  ListRow,
  TextField,
} from "../../components/primitives";
import type {
  ApiTokenListResponse,
  CreatedApiTokenResponse,
  TokenScope,
} from "../api/generated/types.gen";
import {
  vApiTokenListResponse,
  vCreatedApiTokenResponse,
  vTokenScope,
} from "../api/generated/valibot.gen";
import { formatDate } from "../format";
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
  const createFormId = useId();
  const [creating, setCreating] = useState(false);
  const [revocation, setRevocation] = useState<{
    id?: string;
    name?: string;
  }>();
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
      setCreating(false);
      setCopied(false);
      setCreated(result);
      setOffset(0);
      form.reset();
    });
  }

  function revoke() {
    if (!revocation) return;
    const { id } = revocation;
    void mutate(async () => {
      await transport.cancel(
        id ? `/api/v1/tokens/${id}` : "/api/v1/tokens",
        undefined_(),
      );
      setRevocation(undefined);
      if (!id || id === created?.id) setCreated(undefined);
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
    <section className="space-y-4" aria-labelledby="token-title">
      <div className="flex items-center justify-between gap-3">
        <h2 id="token-title">API tokens</h2>
        {catalog?.enabled && (
          <Button
            onClick={() => {
              setProblem(undefined);
              setCreating(true);
            }}
            variant={created ? "secondary" : "primary"}
          >
            New token
          </Button>
        )}
      </div>
      {problem && !creating && !revocation && (
        <Alert tone="danger">{problem}</Alert>
      )}
      {catalog?.enabled === false && <Alert>API tokens are disabled.</Alert>}
      {created && (
        <Card className="grid gap-3 p-4">
          <TextField
            className="font-mono"
            label="New token, shown once"
            readOnly
            autoComplete="off"
            spellCheck={false}
            value={created.token}
          />
          <div className="flex flex-wrap gap-2">
            <Button onClick={() => void copy()} variant="primary">
              {copied ? "Copied" : "Copy token"}
            </Button>
            <Button onClick={() => setCreated(undefined)}>Dismiss</Button>
          </div>
        </Card>
      )}
      {catalog && (
        <>
          {catalog.tokens.length ? (
            <Card>
              <ItemList
                className="border-0 shadow-none"
                label="Your API tokens"
              >
                {catalog.tokens.map((token) => (
                  <ListRow
                    key={token.id}
                    title={token.name}
                    meta={
                      <>
                        {token.revoked_at ? "Revoked" : "Expires"}{" "}
                        <time dateTime={token.revoked_at ?? token.expires_at}>
                          {formatDate(token.revoked_at ?? token.expires_at)}
                        </time>
                        <div className="mt-1 flex flex-wrap gap-1">
                          {token.scopes.map((scope) => (
                            <Badge key={scope}>
                              <span className="font-mono">{scope}</span>
                            </Badge>
                          ))}
                        </div>
                      </>
                    }
                    actions={
                      !token.revoked_at && (
                        <Button
                          disabled={pending}
                          aria-label={`Revoke ${token.name}`}
                          onClick={() => {
                            setProblem(undefined);
                            setRevocation({ id: token.id, name: token.name });
                          }}
                          size="sm"
                          variant="ghost"
                          className="text-muted"
                        >
                          Revoke
                        </Button>
                      )
                    }
                  />
                ))}
              </ItemList>
              {catalog.tokens.some((token) => !token.revoked_at) && (
                <div className="flex justify-end border-t border-line px-4 py-2">
                  <Button
                    disabled={pending}
                    onClick={() => {
                      setProblem(undefined);
                      setRevocation({});
                    }}
                    className="text-muted"
                    size="sm"
                    variant="ghost"
                  >
                    Revoke all
                  </Button>
                </div>
              )}
            </Card>
          ) : (
            <p className="ui-card p-4 text-sm text-muted">No API tokens.</p>
          )}
          {(offset > 0 || catalog.tokens.length === pageSize) && (
            <div className="flex flex-wrap items-center gap-2">
              <Button
                disabled={offset === 0}
                onClick={() => setOffset(offset - pageSize)}
                size="sm"
              >
                Previous
              </Button>
              <Button
                disabled={catalog.tokens.length < pageSize}
                onClick={() => setOffset(offset + pageSize)}
                size="sm"
              >
                Next
              </Button>
            </div>
          )}
        </>
      )}
      <Dialog
        closeDisabled={pending}
        size="form"
        footer={
          <>
            <Button disabled={pending} onClick={() => setCreating(false)}>
              Cancel
            </Button>
            <Button
              disabled={pending || scopes.length === 0}
              form={createFormId}
              type="submit"
              variant="primary"
            >
              Create token
            </Button>
          </>
        }
        onClose={() => {
          if (!pending) setCreating(false);
        }}
        open={creating}
        title="New token"
      >
        <form id={createFormId} className="space-y-4" onSubmit={create}>
          {problem && creating && <Alert tone="danger">{problem}</Alert>}
          <TextField name="name" label="Token name" required maxLength={100} />
          <TextField
            key={maxDays}
            className="w-28 tabular-nums"
            name="days"
            label="Expires in days"
            type="number"
            min={1}
            max={maxDays}
            defaultValue={Math.min(maxDays, 90)}
            required
          />
          <fieldset className="space-y-2">
            <legend className="text-sm font-semibold">Scopes</legend>
            <div className="flex flex-wrap gap-2">
              {presets
                .filter((preset) => admin || !preset.scopes.includes("admin"))
                .map((preset) => (
                  <Button
                    key={preset.label}
                    size="sm"
                    onClick={() => setScopes(preset.scopes)}
                  >
                    {preset.label}
                  </Button>
                ))}
            </div>
            <div className="flex flex-wrap gap-2">
              {vTokenScope.options
                .filter((scope) => admin || scope !== "admin")
                .map((scope) => (
                  <label
                    key={scope}
                    className="flex cursor-pointer items-center gap-2 rounded-full bg-subtle px-2 py-1 font-mono text-sm"
                  >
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
        </form>
      </Dialog>
      <Dialog
        closeDisabled={pending}
        footer={
          <>
            <Button
              data-initial-focus
              disabled={pending}
              onClick={() => setRevocation(undefined)}
            >
              Cancel
            </Button>
            <Button disabled={pending} onClick={revoke} variant="danger">
              {revocation?.id ? "Revoke token" : "Revoke all tokens"}
            </Button>
          </>
        }
        onClose={() => {
          if (!pending) setRevocation(undefined);
        }}
        open={revocation !== undefined}
        title={revocation?.id ? "Revoke token?" : "Revoke all tokens?"}
      >
        {problem && revocation && <Alert tone="danger">{problem}</Alert>}
        <p>
          {revocation?.name
            ? `Requests using ${revocation.name} will lose access immediately.`
            : "Requests using your tokens will lose access immediately."}
        </p>
      </Dialog>
    </section>
  );
}
