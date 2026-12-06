"use client";

import { useEffect, useState } from "react";
import {
  vOidcAuthorization,
  vOidcAvailability,
} from "../api/generated/valibot.gen";
import { ApiTransport } from "../api/transport";

const api = new ApiTransport();

export function useOidcAvailability() {
  const [availability, setAvailability] = useState({
    enabled: false,
    can_link: false,
  });
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    const abort = new AbortController();
    queueMicrotask(() => {
      if (abort.signal.aborted) return;
      const url = new URL(window.location.href);
      if (url.searchParams.get("sso") === "failed") {
        url.searchParams.delete("sso");
        window.history.replaceState(window.history.state, "", url);
        setFailed(true);
      }
    });
    void api
      .json("/api/v1/auth/oidc", vOidcAvailability, { signal: abort.signal })
      .then((data) => {
        if (!abort.signal.aborted) setAvailability(data);
      })
      .catch(() => undefined);
    return () => abort.abort();
  }, []);
  return { ...availability, failed };
}

export async function linkSso() {
  const data = await api.json("/api/v1/auth/oidc/link", vOidcAuthorization, {
    method: "POST",
    csrf: true,
  });
  window.location.assign(data.authorization_url);
}
