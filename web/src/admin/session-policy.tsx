"use client";

import {
  type FormEvent,
  useCallback,
  useEffect,
  useId,
  useRef,
  useState,
} from "react";
import type { IdleSessionPolicyResponse } from "../api/generated/types.gen";
import { ApiError } from "../api/transport";
import type { EffectiveUser } from "../auth/controller";
import {
  Alert,
  Button,
  Card,
  LoadingStatus,
  TextField,
} from "../../components/primitives";
import { formatDuration } from "../format";
import { AdministrationApi } from "./api";
import { useStableVoidCallback } from "./hooks";
import {
  administrationError,
  effectiveIdleMaximum,
  idleMinutesError,
  RequestFence,
} from "./operations";

const defaultAdministrationApi = new AdministrationApi();

export function SessionPolicyWorkspace({
  api = defaultAdministrationApi,
  expire,
  headingLevel = "h1",
  user,
}: {
  api?: AdministrationApi;
  expire: () => void;
  headingLevel?: "h1" | "h2" | "h3";
  user: EffectiveUser;
}) {
  const Heading = headingLevel;
  const userRangeId = useId();
  const adminRangeId = useId();
  const fence = useRef(new RequestFence());
  const expireSession = useStableVoidCallback(expire);
  const [policy, setPolicy] = useState<IdleSessionPolicyResponse>();
  const [etag, setEtag] = useState<string>();
  const [userMinutes, setUserMinutes] = useState("");
  const [adminMinutes, setAdminMinutes] = useState("");
  const [loading, setLoading] = useState(user.role === "admin");
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<string>();
  const [notice, setNotice] = useState<string>();

  const accept = useCallback(
    (result: { data: IdleSessionPolicyResponse; etag?: string }): boolean => {
      if (!result.etag) {
        setPolicy(undefined);
        setEtag(undefined);
        setError(
          "The server did not provide the policy revision. Reload and try again.",
        );
        return false;
      }
      setPolicy(result.data);
      setEtag(result.etag);
      setUserMinutes(String(result.data.user_idle_minutes));
      setAdminMinutes(String(result.data.admin_idle_minutes));
      setError(undefined);
      return true;
    },
    [],
  );

  const load = useCallback(async (): Promise<boolean> => {
    if (user.role !== "admin") return false;
    const request = fence.current.startRead();
    setLoading(true);
    try {
      const result = await api.sessionPolicy(request.controller.signal);
      if (!fence.current.current(request.generation)) return false;
      return accept(result);
    } catch (reason) {
      if (!fence.current.current(request.generation)) return false;
      setPolicy(undefined);
      setEtag(undefined);
      setNotice(undefined);
      setError(
        administrationError(
          reason,
          expireSession,
          "The session policy could not be loaded. Try again.",
        ),
      );
      return false;
    } finally {
      if (fence.current.current(request.generation)) setLoading(false);
    }
  }, [accept, api, expireSession, user.role]);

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

  async function save(event: FormEvent<HTMLFormElement>): Promise<void> {
    event.preventDefault();
    if (!policy || !etag) return;
    const userError = idleMinutesError(
      "User inactivity duration",
      userMinutes,
      policy.user_idle_minutes_bounds,
      policy.idle_minutes_granularity,
      policy.absolute_lifetime_seconds,
    );
    const adminError = idleMinutesError(
      "Administrator inactivity duration",
      adminMinutes,
      policy.admin_idle_minutes_bounds,
      policy.idle_minutes_granularity,
      policy.absolute_lifetime_seconds,
    );
    if (userError || adminError) {
      setNotice(undefined);
      setError(userError ?? adminError);
      return;
    }
    const request = fence.current.startMutation();
    if (!request) return;
    setPending(true);
    setError(undefined);
    setNotice(undefined);
    try {
      await api.updateSessionPolicy(
        etag,
        Number(userMinutes),
        Number(adminMinutes),
        request.controller.signal,
      );
      if (!fence.current.current(request.generation)) return;
      const refreshed = await api.sessionPolicy(request.controller.signal);
      if (!fence.current.finishMutation(request.generation)) return;
      setPending(false);
      if (accept(refreshed)) setNotice("Session policy updated.");
    } catch (reason) {
      if (!fence.current.finishMutation(request.generation)) return;
      setPending(false);
      if (reason instanceof ApiError && reason.status === 412) {
        if (await load()) {
          setNotice(undefined);
          setError(
            "The policy changed on the server. Review the latest values and try again.",
          );
        }
        return;
      }
      setNotice(undefined);
      setError(
        administrationError(
          reason,
          expireSession,
          "The session policy could not be updated. Try again.",
        ),
      );
    }
  }

  if (user.role !== "admin")
    return (
      <section aria-labelledby="session-policy-title">
        <Heading className="text-3xl font-semibold" id="session-policy-title">
          Session policy
        </Heading>
        <Alert tone="danger">Administrator access is required.</Alert>
      </section>
    );

  return (
    <section
      className="space-y-4"
      aria-labelledby="session-policy-title"
      id="session-policy"
    >
      <Heading id="session-policy-title">Session policy</Heading>
      <Card className="grid gap-4 p-4">
        {error && <Alert tone="danger">{error}</Alert>}
        {notice && <Alert>{notice}</Alert>}
        <Alert>
          Tightening this policy can require currently signed-in users,
          including you, to sign in again immediately.
        </Alert>
        <LoadingStatus loading={loading}>
          {policy ? (
            <form
              className="space-y-6"
              noValidate
              onSubmit={(event) => void save(event)}
            >
              <dl className="grid grid-cols-[minmax(0,12rem)_1fr] gap-x-4 gap-y-2 [&>div]:contents">
                <div>
                  <dt className="font-medium">Absolute session lifetime</dt>
                  <dd>{formatDuration(policy.absolute_lifetime_seconds)}</dd>
                </div>
                <div>
                  <dt className="font-medium">Allowed increment</dt>
                  <dd>
                    {formatDuration(policy.idle_minutes_granularity * 60)}
                  </dd>
                </div>
              </dl>
              <fieldset className="space-y-4">
                <legend className="text-xl font-semibold">
                  Role durations
                </legend>
                <div>
                  <TextField
                    className="w-28 tabular-nums"
                    inputMode="numeric"
                    type="number"
                    aria-describedby={userRangeId}
                    label="User inactivity"
                    name="user-idle-minutes"
                    onChange={(event) => setUserMinutes(event.target.value)}
                    required
                    value={userMinutes}
                  />
                  <p className="text-sm text-muted" id={userRangeId}>
                    {policy.user_idle_minutes_bounds.minimum_minutes}–
                    {effectiveIdleMaximum(
                      policy.user_idle_minutes_bounds,
                      policy.absolute_lifetime_seconds,
                    )}{" "}
                    min · default{" "}
                    {policy.user_idle_minutes_bounds.default_minutes}
                  </p>
                </div>
                <div>
                  <TextField
                    className="w-28 tabular-nums"
                    inputMode="numeric"
                    type="number"
                    aria-describedby={adminRangeId}
                    label="Administrator inactivity"
                    name="admin-idle-minutes"
                    onChange={(event) => setAdminMinutes(event.target.value)}
                    required
                    value={adminMinutes}
                  />
                  <p className="text-sm text-muted" id={adminRangeId}>
                    {policy.admin_idle_minutes_bounds.minimum_minutes}–
                    {effectiveIdleMaximum(
                      policy.admin_idle_minutes_bounds,
                      policy.absolute_lifetime_seconds,
                    )}{" "}
                    min · default{" "}
                    {policy.admin_idle_minutes_bounds.default_minutes}
                  </p>
                </div>
              </fieldset>
              <Button disabled={pending} type="submit" variant="primary">
                {pending ? "Saving…" : "Save session policy"}
              </Button>
              <p className="text-sm text-muted">
                Current revision <span>{policy.revision}</span>
              </p>
            </form>
          ) : (
            <Button onClick={() => void load()} type="button">
              Reload policy
            </Button>
          )}
        </LoadingStatus>
      </Card>
    </section>
  );
}
