"use client";

import { useEffect, useState } from "react";
import { Alert, Button, Card } from "../../components/primitives";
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
  const [enabled, setEnabled] = useState<boolean>();
  const [pending, setPending] = useState(false);
  const [problem, setProblem] = useState<string>();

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

  async function toggle() {
    setPending(true);
    setProblem(undefined);
    try {
      const result = await transport.json(
        "/api/v1/admin/api-token-policy",
        vApiTokenPolicyResponse,
        {
          method: "PUT",
          csrf: true,
          body: JSON.stringify({ enabled: !enabled }),
        },
      );
      setEnabled(result.enabled);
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

  return (
    <Card className="space-y-3 p-4" id="api-token-policy">
      <h2>API token policy</h2>
      <p className="text-muted">Allow accounts to create and use API tokens.</p>
      {problem && <Alert tone="danger">{problem}</Alert>}
      {enabled !== undefined && (
        <Button
          disabled={pending}
          onClick={() => void toggle()}
          variant={enabled ? "danger-outline" : "secondary"}
        >
          {enabled ? "Disable API tokens" : "Enable API tokens"}
        </Button>
      )}
    </Card>
  );
}
