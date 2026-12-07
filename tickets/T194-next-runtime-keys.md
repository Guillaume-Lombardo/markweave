---
ticket: T194
linear_id: G1L-965
linear_url: https://linear.app/g1lom/issue/G1L-965/t194-keep-nextjs-deployment-keys-out-of-the-web-image
status: Done
priority: High
project: Markdown to DOCX and PDF Converter
---

# T194 - Keep Next.js deployment keys out of the web image

## Objective

Remove Next.js build cache and build-generated Server Actions and Draft Mode key material from the public web image. Isolate active keys by deployment while preserving the rootless frontend, the presentation-only boundary, and the public quickstart contract.

## Acceptance criteria

- The final web image contains no `.next/cache` or build-generated Server Actions and Draft Mode keys in its layers or runtime assets.
- Verify where pinned Next.js reads each value at build and runtime. Supply or generate deployment-specific runtime keys via the profile's secret handling, with no build-key fallback. Document the operator setting and replica requirements.
- Container asset checks cover absent build cache and keys. Integration and final-image E2E cover separate deployment keys and working Server Actions in both storage profiles within the presentation-only contract.
- Record any required owner decision before changing the public quickstart contract.

## Dependencies

None. T193 provides the read-only frontend build baseline.

## Blocking points

None.

## Implementation notes

- Next.js 16.5.0 writes Draft Mode values to the build cache, the prerender manifest, and
  `server/preview-props.json`. Its Node router and route modules read the separate preview manifest
  at runtime. The image links that path to a private file created on the frontend's existing tmpfs.
- Next.js also writes the Server Actions encryption key to the build cache and both forms of the
  server-reference manifest. Its Node runtime reads `NEXT_SERVER_ACTIONS_ENCRYPTION_KEY` before
  the JSON manifest fallback. The build removes both copies and the cache, preserving the action
  references. It checks the remaining build for the generated values before copying it into the
  runtime image.
- Both quickstart helpers generate and retain an independent seed per Compose project in their
  existing private state and pass it to Compose on startup. The shared Kubernetes frontend
  manifest requires an operator-managed Secret for replica consistency. The public quickstart
  commands require no additional input.

## Progress

- 2026-12-07: Started investigation of the pinned Next.js runtime before changing image or
  deployment behavior.
- 2026-12-07: Implemented the build and runtime changes. A production integration fixture submits
  a real Server Action with two deployment keys. The product has no Server Actions, so the fixture
  stays out of the shipped application.
- 2026-12-07: Added the same Server Action fixture to the final-image harness for both profiles.
  Restricted quickstart key loading to startup and required the Kubernetes Secret so that a
  missing deployment key cannot silently produce distinct keys on each replica.
- 2026-12-07: Documented key provisioning, upgrades, rotation, and recovery. Added quickstart
  override validation and an actionable startup error for a mismatched temporary directory.
  The existing Kubernetes Secret requirement stays in place pending the owner decision.
- 2026-12-07: Owner decision: the Kubernetes Secret `md-converter-frontend` stays required, and the
  deployment fails closed without it.
- 2026-12-07: Merged in PR #419 (`1342489a`) after required checks; Done in Linear.

## Synchronization

Keep status, scope, acceptance criteria, dependencies, and progress aligned with G1L-965.
