"use client";

import { useCallback } from "react";
import { AppShell } from "../../components/primitives";
import { Protected, useAuth } from "../../src/auth/context";
import { ApiTokensWorkspace } from "../../src/auth/api-tokens";

export default function TokensPage() {
  return (
    <Protected>
      <TokensPageContent />
    </Protected>
  );
}

function TokensPageContent() {
  const { controller, state } = useAuth();
  const expire = useCallback(() => controller.expire(), [controller]);
  if (state.phase !== "authenticated") return null;
  return (
    <AppShell
      current="API tokens"
      onLogout={() => void controller.logout()}
      pending={state.pending}
      user={state.user}
    >
      <ApiTokensWorkspace admin={state.user.role === "admin"} expire={expire} />
    </AppShell>
  );
}
