---
ticket: T193
linear_id: G1L-964
linear_url: https://linear.app/g1lom/issue/G1L-964/t193-disable-the-nextjs-image-optimizer-and-make-web-build-output-read
status: Backlog
priority: Medium
project: Markdown to DOCX and PDF Converter
---

# T193 - Disable the Next.js image optimizer and make web build output read-only

## Objective

Reduce the web image's attack surface.

- The Next.js `/_next/image` route is enabled and the native image optimizer ships in the image,
  although the interface does not need server-side image optimization.
- `web/Containerfile` copies `.next` and other application files with `--chown=1001:0`, so the
  runtime user owns, and can modify, its own build output.

Both predate PR #414.

## Acceptance criteria

- `next.config` sets `images.unoptimized: true`, and the image route no longer optimizes images.
  Pages that use images still render.
- Application files are owned by `0:0` with group read and execute (`g=rX`). The runtime user
  cannot modify them. Only paths that must be writable at runtime stay writable.
- The image still starts under rootless Podman and an arbitrary UID in group 0.
- Container asset tests and final-image E2E pass in both profiles.

## Dependencies

- None.

## Blocking points

- None.

## Implementation notes

Files: `web/next.config.ts`, `web/Containerfile` lines 42-51. Check whether `.next/cache` needs to
stay writable; if so, point it at a writable volume or disable it. Consider dropping the optional
`sharp` dependency from the production install once the optimizer is disabled.

## Progress

- 2026-12-07: Created in Linear (G1L-964) from the post-merge follow-up review of the
  2026-12-06/07 deliveries. Not started.

## Synchronization

Keep status, scope, acceptance criteria, dependencies, and progress aligned with G1L-964.
