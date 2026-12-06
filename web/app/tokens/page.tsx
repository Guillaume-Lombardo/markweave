"use client";

import { useCallback, useState } from "react";
import { Alert, AppShell } from "../../components/primitives";
import { Protected, useAuth } from "../../src/auth/context";
import { ApiTokensWorkspace } from "../../src/auth/api-tokens";
import { linkSso, useOidcAvailability } from "../../src/auth/oidc";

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
  const oidc = useOidcAvailability();
  const [linking, setLinking] = useState(false);
  const [linkFailed, setLinkFailed] = useState(false);
  async function linkAccount() {
    setLinking(true);
    setLinkFailed(false);
    try {
      await linkSso();
    } catch {
      setLinkFailed(true);
      setLinking(false);
    }
  }
  if (state.phase !== "authenticated") return null;
  return (
    <AppShell
      current="API tokens"
      onLogout={() => void controller.logout()}
      pending={state.pending}
      user={state.user}
    >
      {(oidc.failed || linkFailed) && (
        <Alert tone="danger">SSO linking failed.</Alert>
      )}
      {oidc.can_link && (
        <button
          className="primary-button"
          type="button"
          disabled={linking}
          onClick={() => void linkAccount()}
        >
          Link SSO
        </button>
      )}
      <ApiTokensWorkspace admin={state.user.role === "admin"} expire={expire} />
    </AppShell>
  );
}
