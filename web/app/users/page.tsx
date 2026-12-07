"use client";

import Link from "next/link";
import { useCallback } from "react";
import { AppShell } from "../../components/primitives";
import { SessionPolicyWorkspace } from "../../src/admin/session-policy";
import { TokenPolicy } from "../../src/admin/token-policy";
import { UsersWorkspace } from "../../src/admin/users";
import { Protected, useAuth } from "../../src/auth/context";

export default function UsersPage() {
  return (
    <Protected>
      <AuthenticatedUsers />
    </Protected>
  );
}

function AuthenticatedUsers() {
  const { controller, state } = useAuth();
  const expire = useCallback(() => controller.expire(), [controller]);
  if (state.phase !== "authenticated") return null;
  return (
    <AppShell
      current="Users"
      onLogout={() => void controller.logout()}
      pending={state.pending}
      user={state.user}
    >
      {state.user.role === "admin" && (
        <nav aria-label="Breadcrumb" className="text-sm text-muted">
          <Link className="text-accent underline" href="/admin">
            Administration
          </Link>
          <span aria-hidden="true"> / </span>
          <span aria-current="page">Users and sessions</span>
        </nav>
      )}
      <UsersWorkspace
        expire={expire}
        settingsLinks={
          <nav
            aria-label="User settings"
            className="flex flex-wrap gap-4 text-sm"
          >
            <a className="text-accent underline" href="#session-policy">
              Session policy
            </a>
            <a className="text-accent underline" href="#api-token-policy">
              API token policy
            </a>
          </nav>
        }
        user={state.user}
      />
      {state.user.role === "admin" && (
        <>
          <SessionPolicyWorkspace
            expire={expire}
            headingLevel="h2"
            user={state.user}
          />
          <TokenPolicy expire={expire} />
        </>
      )}
    </AppShell>
  );
}
