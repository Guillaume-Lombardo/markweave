"use client";

import {
  type FormEvent,
  type ReactNode,
  useCallback,
  useEffect,
  useId,
  useMemo,
  useRef,
  useState,
} from "react";
import type { UserResponse } from "../api/generated/types.gen";
import type { EffectiveUser } from "../auth/controller";
import {
  AccessDenied,
  Alert,
  Badge,
  Button,
  Dialog,
  ItemList,
  ListRow,
  RowMenu,
  LoadingStatus,
  TextField,
} from "../../components/primitives";
import { AdministrationApi } from "./api";
import { useStableVoidCallback } from "./hooks";
import { administrationError, RequestFence } from "./operations";

const defaultAdministrationApi = new AdministrationApi();

export function UsersWorkspace({
  api = defaultAdministrationApi,
  expire,
  headingLevel = "h1",
  settingsLinks,
  user,
}: {
  api?: AdministrationApi;
  expire: () => void;
  headingLevel?: "h1" | "h2";
  settingsLinks?: ReactNode;
  user: EffectiveUser;
}) {
  const Heading = headingLevel;
  const fence = useRef(new RequestFence());
  const expireSession = useStableVoidCallback(expire);
  const createFormId = useId();
  const resetFormId = useId();
  const [users, setUsers] = useState<UserResponse[]>([]);
  const [query, setQuery] = useState("");
  const [loading, setLoading] = useState(user.role === "admin");
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<string>();
  const [notice, setNotice] = useState<string>();
  const [creating, setCreating] = useState(false);
  const [resetTarget, setResetTarget] = useState<UserResponse>();

  const load = useCallback(
    async (activeRequest?: {
      controller: AbortController;
      generation: number;
    }): Promise<boolean> => {
      if (user.role !== "admin") return false;
      const request = activeRequest ?? fence.current.startRead();
      setLoading(true);
      try {
        const accounts = await api.users(request.controller.signal);
        if (!fence.current.current(request.generation)) return false;
        setUsers(accounts);
        setError(undefined);
        return true;
      } catch (reason) {
        if (!fence.current.current(request.generation)) return false;
        setError(
          administrationError(
            reason,
            expireSession,
            "Accounts could not be loaded. Try again.",
          ),
        );
        return false;
      } finally {
        if (fence.current.current(request.generation)) setLoading(false);
      }
    },
    [api, expireSession, user.role],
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
    return users.filter((account) =>
      account.username.toLocaleLowerCase().includes(normalized),
    );
  }, [query, users]);

  async function mutation(
    action: (signal: AbortSignal) => Promise<unknown>,
    success: string,
    afterReload?: () => void,
  ): Promise<boolean> {
    const request = fence.current.startMutation();
    if (!request) return false;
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
      setResetTarget(undefined);
      setNotice(success);
      return true;
    } catch (reason) {
      if (!fence.current.finishMutation(request.generation)) return false;
      setPending(false);
      setError(
        administrationError(
          reason,
          expireSession,
          "The account change could not be completed. Try again.",
        ),
      );
      return false;
    }
  }

  async function create(event: FormEvent<HTMLFormElement>): Promise<void> {
    event.preventDefault();
    const formElement = event.currentTarget;
    const form = new FormData(formElement);
    await mutation(
      (signal) =>
        api.createUser(
          String(form.get("username") ?? ""),
          String(form.get("password") ?? ""),
          form.get("renewal") === "on",
          signal,
        ),
      "Account created.",
      () => {
        formElement.reset();
        setCreating(false);
      },
    );
  }

  if (user.role !== "admin") return <AccessDenied />;

  return (
    <section className="space-y-5" aria-labelledby="users-title">
      <div className="flex items-center justify-between gap-3">
        <Heading id="users-title">Users and sessions</Heading>
        <Button
          disabled={pending}
          onClick={() => {
            setError(undefined);
            setCreating(true);
          }}
          variant="primary"
        >
          New user
        </Button>
      </div>
      {settingsLinks}
      {error && !creating && !resetTarget && (
        <Alert tone="danger">{error}</Alert>
      )}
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
              {pending ? "Saving…" : "Create account"}
            </Button>
          </>
        }
        onClose={() => {
          if (!pending) setCreating(false);
        }}
        open={creating}
        title="New user"
      >
        {error && creating && <Alert tone="danger">{error}</Alert>}
        <form
          id={createFormId}
          className="grid gap-4"
          onSubmit={(event) => void create(event)}
        >
          <TextField
            autoComplete="off"
            disabled={pending}
            label="Username"
            name="username"
            required
          />
          <TextField
            autoComplete="new-password"
            disabled={pending}
            label="Temporary password"
            name="password"
            required
            type="password"
          />
          <label className="flex items-center gap-2 text-sm">
            <input disabled={pending} name="renewal" type="checkbox" /> Require
            password change at next sign-in
          </label>
        </form>
      </Dialog>
      <section className="space-y-4" aria-labelledby="account-list-title">
        <h2 id="account-list-title">Local accounts</h2>
        <div className="max-w-sm">
          <TextField
            hideLabel
            label="Search users"
            placeholder="Search users"
            type="search"
            name="user-search"
            value={query}
            onChange={(event) => setQuery(event.target.value)}
          />
        </div>
        <LoadingStatus loading={loading}>
          {visible.length === 0 ? (
            <p className="ui-card p-4 text-sm text-muted">
              No accounts match this search.
            </p>
          ) : (
            <ItemList label="Local accounts">
              {visible.map((account) => (
                <ListRow
                  compact
                  reserveMenuSlot
                  key={account.id}
                  title={<h3 className="font-semibold">{account.username}</h3>}
                  meta={
                    <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
                      <span>
                        {account.role === "admin" ? "Administrator" : "User"}
                      </span>
                      {account.password_change_required && (
                        <Badge
                          className="max-w-full whitespace-normal"
                          tone="warning"
                        >
                          Renewal required
                        </Badge>
                      )}
                      {!account.active && <Badge>Inactive</Badge>}
                    </div>
                  }
                  actions={
                    <Button
                      aria-label={`Reset password for ${account.username}`}
                      className="whitespace-nowrap"
                      size="sm"
                      variant="ghost"
                      disabled={pending}
                      onClick={() => {
                        setError(undefined);
                        setResetTarget(account);
                      }}
                      type="button"
                    >
                      Reset password
                    </Button>
                  }
                  menu={
                    <RowMenu label={`More actions for ${account.username}`}>
                      <Button
                        aria-label={`${account.password_change_required ? "Cancel password renewal" : "Require password renewal"} for ${account.username}`}
                        size="sm"
                        variant="ghost"
                        disabled={pending}
                        onClick={() =>
                          void mutation(
                            (signal) =>
                              api.setPasswordChangeRequired(
                                account.id,
                                !account.password_change_required,
                                signal,
                              ),
                            account.password_change_required
                              ? "Password renewal cancelled and sessions revoked."
                              : "Password renewal required and sessions revoked.",
                          )
                        }
                        type="button"
                      >
                        {account.password_change_required
                          ? "Cancel renewal"
                          : "Require renewal"}
                      </Button>
                      {account.role !== "admin" && (
                        <Button
                          aria-label={`${account.active ? "Deactivate" : "Reactivate"} ${account.username}`}
                          size="sm"
                          variant="ghost"
                          className={account.active ? "text-danger" : ""}
                          disabled={pending}
                          onClick={() =>
                            void mutation(
                              (signal) =>
                                api.setActive(
                                  account.id,
                                  !account.active,
                                  signal,
                                ),
                              account.active
                                ? "Account deactivated and sessions revoked."
                                : "Account reactivated.",
                            )
                          }
                          type="button"
                        >
                          {account.active ? "Deactivate" : "Reactivate"}
                        </Button>
                      )}
                    </RowMenu>
                  }
                />
              ))}
            </ItemList>
          )}
        </LoadingStatus>
      </section>
      <Dialog
        closeDisabled={pending}
        compact
        size="form"
        footer={
          <>
            <Button
              data-initial-focus
              disabled={pending}
              onClick={() => setResetTarget(undefined)}
            >
              Cancel
            </Button>
            <Button
              disabled={pending}
              form={resetFormId}
              type="submit"
              variant="danger"
            >
              Reset password
            </Button>
          </>
        }
        onClose={() => {
          if (!pending) setResetTarget(undefined);
        }}
        open={resetTarget !== undefined}
        title={
          resetTarget
            ? `Reset password for ${resetTarget.username}`
            : "Reset password"
        }
      >
        {error && resetTarget && <Alert tone="danger">{error}</Alert>}
        <form
          id={resetFormId}
          key={resetTarget?.id ?? "closed"}
          className="grid gap-4"
          onSubmit={(event) => {
            event.preventDefault();
            if (!resetTarget) return;
            const form = new FormData(event.currentTarget);
            void mutation(
              (signal) =>
                api.resetPassword(
                  resetTarget.id,
                  String(form.get("reset-password") ?? ""),
                  form.get("renewal") === "on",
                  signal,
                ),
              "Password reset and sessions revoked.",
            );
          }}
        >
          <TextField
            autoComplete="new-password"
            label="New temporary password"
            name="reset-password"
            required
            type="password"
          />
          <label className="flex items-center gap-2 text-sm">
            <input name="renewal" type="checkbox" /> Require password change at
            next sign-in
          </label>
        </form>
      </Dialog>
    </section>
  );
}
