---
ticket: T193
linear_id: G1L-964
linear_url: https://linear.app/g1lom/issue/G1L-964/t193-disable-the-nextjs-image-optimizer-and-make-web-build-output-read
status: Done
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
- 2026-12-07: Started implementation for the frontend runtime and final-image tests.
- 2026-12-07: Disabled Next.js image optimization and added an empty, uncacheable 404 for
  optimizer requests before Next.js can initialize its disk cache. Removed Sharp and its native
  packages from the runtime image. The build, production dependencies, public assets,
  launchers, and version metadata are root-owned and read-only.
- 2026-12-07: Passed web checks, production HTTP tests, container asset tests, and the final-image
  rootless smoke. The smoke verifies application file modes without a read-only mount and
  confirms that the frontend starts and reports ready as an arbitrary UID in group 0.
- 2026-12-07: Passed final-image browser smoke and verified the optimizer response through the
  production router in both storage profiles. The full final-image E2E matrix runs in CI.
- 2026-12-07: Merged in PR #418 (`b5a41612`) after required checks; Done in Linear. Remaining
  review nits are in T203.

## Synchronization

Keep status, scope, acceptance criteria, dependencies, and progress aligned with G1L-964.
