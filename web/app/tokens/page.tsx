"use client";

import { useCallback, useState } from "react";
import {
  Alert,
  AppShell,
  Button,
  ItemList,
  ListRow,
} from "../../components/primitives";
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
      <h1>Account</h1>
      {(oidc.failed || linkFailed) && (
        <Alert tone="danger">SSO linking failed.</Alert>
      )}
      <section className="space-y-2" aria-labelledby="sign-in-title">
        <h2 id="sign-in-title">Sign-in</h2>
        <ItemList label="Sign-in options">
          <ListRow
            title="Single sign-on"
            meta={
              oidc.can_link
                ? "Not linked"
                : oidc.enabled
                  ? "Linking unavailable"
                  : "Disabled"
            }
            actions={
              oidc.can_link && (
                <Button
                  aria-label="Link SSO"
                  disabled={linking}
                  onClick={() => void linkAccount()}
                  size="sm"
                >
                  Link
                </Button>
              )
            }
          />
        </ItemList>
      </section>
      <ApiTokensWorkspace admin={state.user.role === "admin"} expire={expire} />
    </AppShell>
  );
}
