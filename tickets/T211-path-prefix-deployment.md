---
ticket: T211
linear_id: G1L-984
linear_url: https://linear.app/g1lom/issue/G1L-984/t211-serve-the-application-under-a-configurable-path-prefix
status: In Progress
priority: Medium
project: Markdown to DOCX and PDF Converter
---

# T211 - Serve the application under a configurable path prefix

## Objective

Operators can publish Markweave under a path prefix on a shared host, for example
`https://tools.example.com/markweave/`, behind a reverse proxy, instead of only at the root of a
dedicated host. Owner request, 2026-12-08.

## Acceptance criteria

- One documented setting defines the public path prefix, for example
  `MARKWEAVE_PUBLIC_BASE_PATH=/markweave`. It defaults to empty, which keeps today's root
  deployment, and is validated at startup: it must start with `/`, must not end with `/`, and may
  contain no `..`, query, or fragment.
- With a prefix, every user-visible URL works under it:
  - the web pages, static assets, and client-side navigation;
  - the API base used by the web client;
  - redirects, the OIDC login, callback, and logout URLs;
  - download links, webhook links, and any absolute URL the service builds;
  - the OpenAPI document and its server URL;
  - health endpoints, where the reverse proxy exposes them.
- Cookies use the prefix as their `Path`. CSRF, same-origin, and CSP checks keep working, and no
  cookie leaks to other applications on the same host.
- The same published image serves both a root deployment and a prefixed one. If the web framework
  needs the prefix at build time, the design must still meet this, for example through a runtime
  rewrite or a documented build argument with prebuilt variants. Record the choice in the PR.
- Both reverse-proxy modes work: one that strips the prefix and one that forwards it. Either both
  are supported or exactly one is documented, and the other fails with a clear startup or health
  error.
- The deployment docs and Compose and Kubernetes examples include a prefixed setup with a reverse
  proxy configuration.
- Unit and integration tests cover URL building and cookie paths. A final-image E2E test runs the
  full workflow (sign-in, conversion, download, Composer, and the web UI) behind a reverse proxy
  under a prefix, in both the standalone and distributed profiles.
- Canonical checks pass.

## Dependencies

- None.

## Blocking points

- None.

## Implementation notes

Owner wording: "ajouter la possibilité que l'application soit ajoutée sur un handle (comme un
subsite)", interpreted as a path-prefix (subpath) deployment. This new capability is
owner-approved by the request. Composer URLs follow the prefix as a compatibility change only,
which the D15/D16 freeze allows; no Composer feature is added.

Code: `src/markweave/public_base_path.py`, `web/src/runtime/base-path.mjs`, `web/src/base-path.ts`,
`web/scripts/build-base-path.mjs`, `web/server.mjs`, `web/src/runtime/router.mjs`.

## Progress

- 2026-12-08: Created in Linear (G1L-984) from the owner request. Started.
- 2026-12-08: Implemented on `feat/t211-path-prefix-deployment`.
  - `MARKWEAVE_PUBLIC_BASE_PATH` is validated identically by the API, the frontend server, and the
    router: `/`-separated segments of letters, digits, `-`, and `_`, at most 128 characters, and
    no first segment that the application serves itself (`/api`, `/login`, ...).
  - Backend: an outermost ASGI middleware sets `root_path`, accepts paths with or without the
    prefix, and rewrites root-relative `Location` headers. OpenAPI lists the prefix as its server.
    Cookies carry `Path=<prefix>`; the CSRF and SSO flow cookies switch from `__Host-` to
    `__Secure-`, and a `__Host-` session cookie name is rejected with a prefix. The OIDC redirect
    URI includes the prefix, and the access-log filter still redacts the prefixed callback query.
  - Frontend: the image ships a root build and a second build made with a placeholder `basePath`.
    At startup with a prefix, the server writes a copy of the placeholder build with the real
    prefix to its memory-backed `/tmp` (about 6 MB; unchanged files are symlinks) and serves it.
    The same image serves root and prefixed deployments. Raw anchors, document navigations,
    images, icons, the Composer preview frame, and the API transport add the prefix.
  - Router: accepts a forwarded or a stripped prefix and forwards the prefixed path to both
    upstreams, so both reverse-proxy modes work.
  - Docs: configuration, authentication, the product specification, and a deployment section with
    Compose, Kubernetes ingress, Caddy, and nginx examples for both proxy modes. The nginx examples
    are not exercised by tests.
  - Tests: Python unit and integration tests for validation, URL building, cookie names and paths,
    bearer-token route scopes, OIDC flow and log redaction; web tests for parsing, placeholder
    replacement, build materialization, readiness, router prefix handling, the transport, and
    protected redirects. The final-image E2E shard 1 adds a `browser-base-path` phase behind Caddy
    under `/markweave`, with forward and strip modes and an OIDC journey, in both profiles.
