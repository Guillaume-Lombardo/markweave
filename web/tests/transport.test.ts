import { ApiError, ApiTransport, CSRF_COOKIE } from "../src/api/transport";
import { boolean, object } from "valibot";
import { vApiLogoutApiV1LogoutPostResponse } from "../src/api/generated/valibot.gen";

const okSchema = object({ ok: boolean() });

function response(body: BodyInit | null, init: ResponseInit = {}) {
  return new Response(body, init);
}

test("browser fetch is invoked without an ApiTransport receiver", async () => {
  const fetcher = function (this: unknown) {
    expect(this).toBeUndefined();
    return Promise.resolve(
      response('{"ok":true}', {
        status: 200,
        headers: { "content-type": "application/json" },
      }),
    );
  } as typeof fetch;
  await expect(
    new ApiTransport(fetcher).json("/api/v1/test", okSchema),
  ).resolves.toEqual({ ok: true });
});

test("JSON transport sends contract headers and parses a typed response", async () => {
  const fetcher = vi.fn<typeof fetch>().mockResolvedValue(
    response('{"ok":true}', {
      status: 200,
      headers: { "content-type": "application/json" },
    }),
  );
  const api = new ApiTransport(fetcher, () => `${CSRF_COOKIE}=safe%20token`);
  await expect(
    api.json("/api/v1/test", okSchema, {
      body: "{}",
      csrf: true,
      etag: '"v1"',
      idempotencyKey: "key",
      method: "PATCH",
    }),
  ).resolves.toEqual({ ok: true });
  const [, options] = fetcher.mock.calls[0]!;
  const headers = new Headers(options?.headers);
  expect(headers.get("X-CSRF-Token")).toBe("safe token");
  expect(headers.get("If-Match")).toBe('"v1"');
  expect(headers.get("Idempotency-Key")).toBe("key");
  expect(options).toMatchObject({
    cache: "no-store",
    credentials: "same-origin",
    redirect: "error",
  });
});

test("JSON metadata preserves the server ETag", async () => {
  const fetcher = vi.fn<typeof fetch>().mockResolvedValue(
    response('{"ok":true}', {
      status: 200,
      headers: { "content-type": "application/json", etag: '"v2"' },
    }),
  );
  await expect(
    new ApiTransport(fetcher).jsonWithMetadata("/api/v1/test", okSchema),
  ).resolves.toEqual({ data: { ok: true }, etag: '"v2"', status: 200 });
});

test("multipart leaves content type to the browser", async () => {
  const fetcher = vi.fn<typeof fetch>().mockResolvedValue(
    response('{"ok":true}', {
      status: 200,
      headers: { "content-type": "application/json" },
    }),
  );
  await new ApiTransport(fetcher).multipart(
    "/api/v1/conversions",
    new FormData(),
    okSchema,
  );
  expect(
    new Headers(fetcher.mock.calls[0]![1]?.headers).has("Content-Type"),
  ).toBe(false);
});

test("multipart metadata preserves accepted status, Location, and canonical Retry-After", async () => {
  const fetcher = vi.fn<typeof fetch>().mockResolvedValue(
    response('{"ok":true}', {
      status: 202,
      headers: {
        "content-type": "application/json",
        Location: "/api/v1/conversions/job-id",
        "Retry-After": "7",
      },
    }),
  );
  await expect(
    new ApiTransport(fetcher).multipartWithMetadata(
      "/api/v1/conversions",
      new FormData(),
      okSchema,
    ),
  ).resolves.toEqual({
    data: { ok: true },
    location: "/api/v1/conversions/job-id",
    retryAfterSeconds: 7,
    status: 202,
  });
});

test("multipart metadata permits an absent Retry-After", async () => {
  const fetcher = vi.fn<typeof fetch>().mockResolvedValue(
    response('{"ok":true}', {
      status: 202,
      headers: { "content-type": "application/json" },
    }),
  );
  await expect(
    new ApiTransport(fetcher).multipartWithMetadata(
      "/api/v1/conversions",
      new FormData(),
      okSchema,
    ),
  ).resolves.toEqual({ data: { ok: true }, status: 202 });
});

test.each(["0", "+1", "01", "1.5", "99999999999999999999"])(
  "invalid Retry-After metadata fails closed: %s",
  async (retryAfter) => {
    const fetcher = vi.fn<typeof fetch>().mockResolvedValue(
      response('{"ok":true}', {
        status: 202,
        headers: {
          "content-type": "application/json",
          "Retry-After": retryAfter,
        },
      }),
    );
    await expect(
      new ApiTransport(fetcher).multipartWithMetadata(
        "/api/v1/conversions",
        new FormData(),
        okSchema,
      ),
    ).rejects.toEqual(
      new ApiError(
        202,
        "UNEXPECTED_RESPONSE",
        "The service returned an unexpected response.",
      ),
    );
  },
);

test("download preserves response metadata and accepts abort signals", async () => {
  const result = response("file", {
    status: 200,
    headers: { etag: '"result"' },
  });
  const fetcher = vi.fn<typeof fetch>().mockResolvedValue(result);
  const controller = new AbortController();
  await expect(
    new ApiTransport(fetcher).download("/api/v1/file", {
      signal: controller.signal,
    }),
  ).resolves.toBe(result);
  expect(fetcher.mock.calls[0]![1]?.signal).toBe(controller.signal);
});

test("cancellation is a CSRF-protected abortable DELETE", async () => {
  const fetcher = vi.fn<typeof fetch>().mockResolvedValue(
    response('{"ok":true}', {
      status: 200,
      headers: { "content-type": "application/json" },
    }),
  );
  const signal = new AbortController().signal;
  await new ApiTransport(fetcher, () => `${CSRF_COOKIE}=token`).cancel(
    "/api/v1/conversions/job",
    okSchema,
    signal,
  );
  expect(fetcher.mock.calls[0]![1]).toMatchObject({ method: "DELETE", signal });
});

test("stable error envelopes become typed errors", async () => {
  const fetcher = vi.fn<typeof fetch>().mockResolvedValue(
    response('{"error":{"code":"DENIED","message":"Not allowed"}}', {
      status: 403,
      headers: { "content-type": "application/json" },
    }),
  );
  await expect(
    new ApiTransport(fetcher).json("/api/v1/test", okSchema),
  ).rejects.toMatchObject({
    status: 403,
    code: "DENIED",
    message: "Not allowed",
  });
});

test.each([
  ["3", 3],
  [null, undefined],
  ["0", undefined],
  ["1.5", undefined],
  ["Wed, 21 Oct 2026 07:28:00 GMT", undefined],
  ["03", undefined],
  ["9999999999", 9_999_999_999],
  ["9007199254740993", Number.MAX_SAFE_INTEGER],
  ["1" + "0".repeat(400), Number.MAX_SAFE_INTEGER],
])(
  "error envelopes keep only a canonical Retry-After (%s)",
  async (retryAfter, expected) => {
    const headers: Record<string, string> = {
      "content-type": "application/json",
    };
    if (retryAfter !== null) headers["retry-after"] = retryAfter;
    const fetcher = vi.fn<typeof fetch>().mockResolvedValue(
      response('{"error":{"code":"BUSY","message":"Busy"}}', {
        status: 429,
        headers,
      }),
    );
    const error = await new ApiTransport(fetcher)
      .json("/api/v1/test", okSchema)
      .catch((reason: unknown) => reason);
    expect(error).toBeInstanceOf(ApiError);
    expect((error as ApiError).retryAfterSeconds).toBe(expected);
    expect((error as ApiError).code).toBe("BUSY");
  },
);

test("malformed JSON envelopes are never reflected", async () => {
  const fetcher = vi.fn<typeof fetch>().mockResolvedValue(
    response('{"error":{"code":4,"message":"unsafe"}}', {
      status: 400,
      headers: { "content-type": "application/json" },
    }),
  );
  await expect(
    new ApiTransport(fetcher).json("/api/v1/test", okSchema),
  ).rejects.toMatchObject({
    code: "UNEXPECTED_RESPONSE",
    message: "The service returned an unexpected response.",
  });
});

test.each([
  [
    response("oops", {
      status: 502,
      headers: { "content-type": "text/plain" },
    }),
    502,
  ],
  [
    response("not-json", {
      status: 200,
      headers: { "content-type": "text/plain" },
    }),
    200,
  ],
])("unexpected responses fail with a fixed message", async (result, status) => {
  const api = new ApiTransport(vi.fn<typeof fetch>().mockResolvedValue(result));
  await expect(api.json("/api/v1/test", okSchema)).rejects.toEqual(
    new ApiError(
      status,
      "UNEXPECTED_RESPONSE",
      "The service returned an unexpected response.",
    ),
  );
});

test.each(["", "flag", `${CSRF_COOKIE}=%GG`])(
  "missing or malformed CSRF cookies fail before fetch",
  async (cookie) => {
    const fetcher = vi.fn<typeof fetch>();
    await expect(
      new ApiTransport(fetcher, () => cookie).json("/api/v1/test", okSchema, {
        csrf: true,
        method: "DELETE",
      }),
    ).rejects.toMatchObject({ code: "CSRF_MISSING" });
    expect(fetcher).not.toHaveBeenCalled();
  },
);

test("generated void endpoints accept an empty 204 response", async () => {
  const fetcher = vi
    .fn<typeof fetch>()
    .mockResolvedValue(response(null, { status: 204 }));
  await expect(
    new ApiTransport(fetcher).json(
      "/api/v1/logout",
      vApiLogoutApiV1LogoutPostResponse,
      { method: "POST" },
    ),
  ).resolves.toBeUndefined();
});

test("JSON media types require an exact parsed essence", async () => {
  const fetcher = vi.fn<typeof fetch>().mockResolvedValue(
    response('{"ok":true}', {
      status: 200,
      headers: { "content-type": "application/json-malicious" },
    }),
  );
  await expect(
    new ApiTransport(fetcher).json("/api/v1/test", okSchema),
  ).rejects.toMatchObject({ code: "UNEXPECTED_RESPONSE" });
});

test("runtime API path validation rejects lookalike prefixes before fetch", async () => {
  const fetcher = vi.fn<typeof fetch>();
  await expect(
    new ApiTransport(fetcher).json("/api/v12/test" as "/api/v1/test", okSchema),
  ).rejects.toMatchObject({ code: "INVALID_API_PATH", status: 0 });
  expect(fetcher).not.toHaveBeenCalled();
});

test.each([
  "/api/v1/../admin",
  "/api/v1/%2e%2e/admin",
  "/api/v1/%252e%252e/admin",
  "/api/v1/%5c..%5cadmin",
  "/api/v1/a/./b",
  "/api/v1/../../outside",
  "//attacker.invalid/api/v1/test",
  "https://attacker.invalid/api/v1/test",
])(
  "API paths reject traversal and origin changes before fetch: %s",
  async (path) => {
    const fetcher = vi.fn<typeof fetch>();
    await expect(
      new ApiTransport(fetcher).json(path as "/api/v1/test", okSchema),
    ).rejects.toMatchObject({ code: "INVALID_API_PATH" });
    expect(fetcher).not.toHaveBeenCalled();
  },
);

test("API paths are normalized before fetch without changing their origin", async () => {
  const fetcher = vi.fn<typeof fetch>().mockResolvedValue(
    response('{"ok":true}', {
      status: 200,
      headers: { "content-type": "application/json" },
    }),
  );
  await new ApiTransport(fetcher).json("/api/v1/test?name=a%20b", okSchema);
  expect(fetcher.mock.calls[0]![0]).toBe("/api/v1/test?name=a%20b");
});

test.each([
  ["not-json", 200],
  ['{"ok":"yes"}', 200],
  ["not-json", 400],
])(
  "malformed JSON or schema output is fixed and non-reflective",
  async (body, status) => {
    const fetcher = vi.fn<typeof fetch>().mockResolvedValue(
      response(body, {
        status,
        headers: { "content-type": "application/json" },
      }),
    );
    await expect(
      new ApiTransport(fetcher).json("/api/v1/test", okSchema),
    ).rejects.toEqual(
      new ApiError(
        status,
        "UNEXPECTED_RESPONSE",
        "The service returned an unexpected response.",
      ),
    );
  },
);

test("a prefixed transport sends public paths and returns application locations", async () => {
  const fetcher = vi.fn<typeof fetch>().mockImplementation(async (input) =>
    response('{"ok":true}', {
      status: 201,
      headers: {
        "content-type": "application/json",
        location:
          input === "/markweave/api/v1/outside"
            ? "/elsewhere/api/v1/jobs/1"
            : "/markweave/api/v1/jobs/1",
      },
    }),
  );
  // The browser lists the cookie with the longest path first; a same-name
  // cookie from a shorter path must not shadow it.
  const api = new ApiTransport(
    fetcher,
    () =>
      "__Host-md_converter_csrf=root; __Secure-md_converter_csrf=prefixed%20token; __Secure-md_converter_csrf=shadow",
    "/markweave",
  );
  const created = await api.jsonWithMetadata("/api/v1/jobs?x=1", okSchema, {
    csrf: true,
    method: "POST",
  });
  const [input, options] = fetcher.mock.calls[0]!;
  expect(input).toBe("/markweave/api/v1/jobs?x=1");
  expect(new Headers(options?.headers).get("X-CSRF-Token")).toBe(
    "prefixed token",
  );
  expect(created.location).toBe("/api/v1/jobs/1");
  // A location outside the prefix is returned unchanged and never trusted as
  // an application path.
  expect(
    (await api.jsonWithMetadata("/api/v1/outside", okSchema)).location,
  ).toBe("/elsewhere/api/v1/jobs/1");
  await api.download("/api/v1/jobs/1/result");
  expect(fetcher.mock.calls[2]![0]).toBe("/markweave/api/v1/jobs/1/result");
});
