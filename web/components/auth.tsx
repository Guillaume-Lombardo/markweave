"use client";

import { withBasePath } from "../src/base-path";
import { type FormEvent, type ReactNode, useEffect, useRef } from "react";
import { useRouter } from "next/navigation";
import { Alert, Button, TextField, Wordmark } from "./primitives";
import { useAuth } from "../src/auth/context";
import { useOidcAvailability } from "../src/auth/oidc";

function AuthCard({ children }: { children: ReactNode }) {
  return (
    <main className="mx-auto mt-16 grid max-w-[432px] gap-4 px-4 sm:mt-24">
      <Wordmark />
      <section className="auth-card">{children}</section>
    </main>
  );
}

export function LoginPage() {
  const { controller, state } = useAuth();
  const router = useRouter();
  const username = useRef<HTMLInputElement>(null);
  const oidc = useOidcAvailability();
  useEffect(() => {
    if (state.phase === "authenticated") router.replace("/convert");
    if (state.phase === "restricted") router.replace("/change-password");
    if (state.phase === "anonymous") username.current?.focus();
  }, [router, state.phase]);
  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const data = new FormData(event.currentTarget);
    void controller.login(
      String(data.get("username") ?? ""),
      String(data.get("password") ?? ""),
    );
  };
  if (state.phase === "loading")
    return (
      <AuthCard>
        <p aria-live="polite">Checking your session…</p>
      </AuthCard>
    );
  if (state.phase === "unavailable")
    return (
      <AuthCard>
        <h1>Sign in</h1>
        <Alert tone="danger">{controller.unavailableMessage()}</Alert>
        <Button type="button" onClick={() => void controller.load()}>
          Try again
        </Button>
      </AuthCard>
    );
  if (state.phase !== "anonymous")
    return (
      <AuthCard>
        <p aria-live="polite">Opening Markweave…</p>
      </AuthCard>
    );
  return (
    <AuthCard>
      <h1>Sign in</h1>
      {state.notice && <Alert tone="danger">{state.notice}</Alert>}
      {oidc.failed && <Alert tone="danger">Single sign-on failed.</Alert>}
      <form aria-busy={state.pending} className="space-y-5" onSubmit={submit}>
        <TextField
          autoComplete="username"
          label="Username"
          name="username"
          ref={username}
          required
        />
        <TextField
          autoComplete="current-password"
          label="Password"
          name="password"
          required
          type="password"
        />
        <Button
          aria-live="polite"
          className="w-full"
          variant="primary"
          disabled={state.pending}
          type="submit"
        >
          {state.pending ? "Signing in…" : "Sign in"}
        </Button>
      </form>
      {oidc.enabled && (
        <>
          <p className="flex items-center gap-3 text-sm text-muted before:h-px before:flex-1 before:bg-line after:h-px after:flex-1 after:bg-line">
            or
          </p>
          <a
            className="ui-button w-full"
            data-variant="secondary"
            href={withBasePath("/api/v1/auth/oidc/login")}
          >
            Continue with SSO
          </a>
        </>
      )}
    </AuthCard>
  );
}

export function PasswordRenewalPage() {
  const { controller, state } = useAuth();
  const router = useRouter();
  useEffect(() => {
    if (state.phase === "authenticated") router.replace("/convert");
    if (state.phase === "anonymous") router.replace("/login");
  }, [router, state.phase]);
  if (state.phase !== "restricted")
    return (
      <AuthCard>
        <p aria-live="polite">Checking your session…</p>
      </AuthCard>
    );
  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const data = new FormData(event.currentTarget);
    void controller.renew(
      String(data.get("password") ?? ""),
      String(data.get("confirmation") ?? ""),
    );
  };
  return (
    <AuthCard>
      <h1>Change your password</h1>
      <p className="text-muted">Set a new password to continue.</p>
      {state.error && <Alert tone="danger">{state.error}</Alert>}
      <form className="max-w-xl space-y-5" onSubmit={submit}>
        <TextField
          autoComplete="new-password"
          label="New password"
          name="password"
          required
          type="password"
        />
        <TextField
          autoComplete="new-password"
          label="Confirm new password"
          name="confirmation"
          required
          type="password"
        />
        <Button
          className="w-full"
          variant="primary"
          disabled={state.pending}
          type="submit"
        >
          {state.pending ? "Changing password…" : "Change password"}
        </Button>
      </form>
      <Button
        className="w-full"
        disabled={state.pending}
        onClick={() => void controller.logout()}
        variant="ghost"
      >
        Sign out
      </Button>
    </AuthCard>
  );
}
