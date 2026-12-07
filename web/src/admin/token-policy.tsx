"use client";

import { useEffect, useId, useState } from "react";
import { Alert, Button, Card, Dialog } from "../../components/primitives";
import {
  vApiTokenListResponse,
  vApiTokenPolicyResponse,
} from "../api/generated/valibot.gen";
import { ApiError, ApiTransport } from "../api/transport";

const api = new ApiTransport();

export function TokenPolicy({
  expire,
  transport = api,
}: {
  expire: () => void;
  transport?: ApiTransport;
}) {
  const headingId = useId();
  const [enabled, setEnabled] = useState<boolean>();
  const [pending, setPending] = useState(false);
  const [problem, setProblem] = useState<string>();
  const [confirmDisable, setConfirmDisable] = useState(false);

  useEffect(() => {
    const abort = new AbortController();
    void transport
      .json("/api/v1/tokens?offset=0&limit=1", vApiTokenListResponse, {
        signal: abort.signal,
      })
      .then((policy) => {
        if (!abort.signal.aborted) setEnabled(policy.enabled);
      })
      .catch((error: unknown) => {
        if (abort.signal.aborted) return;
        if (error instanceof ApiError && error.status === 401) expire();
        else setProblem("The API token policy could not be loaded.");
      });
    return () => abort.abort();
  }, [expire, transport]);

  async function setPolicy(nextEnabled: boolean) {
    setPending(true);
    setProblem(undefined);
    try {
      const result = await transport.json(
        "/api/v1/admin/api-token-policy",
        vApiTokenPolicyResponse,
        {
          method: "PUT",
          csrf: true,
          body: JSON.stringify({ enabled: nextEnabled }),
        },
      );
      setEnabled(result.enabled);
      setConfirmDisable(false);
    } catch (error) {
      if (error instanceof ApiError && error.status === 401) expire();
      else
        setProblem(
          error instanceof ApiError
            ? error.message
            : "The API token policy could not be updated.",
        );
    } finally {
      setPending(false);
    }
  }

  function closeConfirmation() {
    setConfirmDisable(false);
    setProblem(undefined);
  }

  return (
    <section
      aria-labelledby={headingId}
      className="space-y-4"
      id="api-token-policy"
    >
      <h2 id={headingId}>API token policy</h2>
      <Card className="grid gap-4 p-4">
        <p className="text-muted">
          Allow accounts to create and use API tokens.
        </p>
        {problem && !confirmDisable && <Alert tone="danger">{problem}</Alert>}
        {enabled !== undefined && (
          <Button
            aria-haspopup={enabled ? "dialog" : undefined}
            className="justify-self-start"
            disabled={pending}
            onClick={() => {
              if (enabled) {
                setProblem(undefined);
                setConfirmDisable(true);
              } else {
                void setPolicy(true);
              }
            }}
          >
            {enabled ? "Disable API tokens" : "Enable API tokens"}
          </Button>
        )}
      </Card>
      <Dialog
        closeDisabled={pending}
        footer={
          <>
            <Button
              data-initial-focus
              disabled={pending}
              onClick={closeConfirmation}
            >
              Cancel
            </Button>
            <Button
              disabled={pending}
              onClick={() => void setPolicy(false)}
              variant="danger"
            >
              Disable API tokens
            </Button>
          </>
        }
        onClose={closeConfirmation}
        open={confirmDisable}
        title="Disable API tokens?"
      >
        {problem && confirmDisable && <Alert tone="danger">{problem}</Alert>}
        <p>
          Accounts cannot create or use API tokens while the policy is disabled.
        </p>
      </Dialog>
    </section>
  );
}
