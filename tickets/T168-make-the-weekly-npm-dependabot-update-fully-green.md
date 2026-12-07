---
ticket: T168
linear_id: G1L-877
linear_url: https://linear.app/g1lom/issue/G1L-877/t168-make-the-weekly-npm-dependabot-update-fully-green
status: Done
priority: Medium
project: Markdown to DOCX and PDF Converter
---

# T168 - Make the weekly npm Dependabot update fully green

## Objective

Adopt the compatible root workspace updates from Dependabot PR #374 and resolve the peer dependency failures that kept the weekly job red.

## Acceptance criteria

- Supersede PR #374 with the reviewed workspace updates, an audited lock inventory, current third-party notices, and passing web checks. Preserve integrity and license verification.
- Reproduce the five peer-resolution failures with pnpm on Node.js 24.19.0 and 24.22.3. Resolve them or document narrowly scoped Dependabot ignores. Verify web checks, the Vitest suite, and the production build for any included major upgrade.
- Verify the weekly root npm Dependabot job succeeds on 2026-12-07. Rehearse it with the Dependabot CLI when practical and otherwise record the available validation and limitations.
- Pass the canonical checks and the hosted pull-request CI gate.

## Dependencies

- T03 (required CI gate), T67 (pnpm workspace and release evidence), and T159 (restored root npm update flow).
- [Dependabot PR #374](https://github.com/Guillaume-Lombardo/markweave/pull/374) and [weekly npm run 46353918353](https://github.com/Guillaume-Lombardo/markweave/actions/runs/46353918353).

## Progress

- 2026-11-30: Started from `origin/main` on `chore/t168-npm-dependabot-green`.
- 2026-11-30: Reproduced five strict peer failures on Node.js 24.19.0 and 24.22.3. Adopted Vitest and its coverage provider together at 5.1.2 with Jest DOM 8.0.0. Keep future paired Vitest version updates manual and defer the incompatible ESLint and TypeScript updates. Keep Node type definitions on 24.x and pin all five WASI fallbacks to the versions inside Tailwind's verified WASI tarball.
- 2026-11-30: Reviewed the 639-entry dependency inventory against main and registry integrity and license metadata. The production audit returned zero advisories. The full workspace audit dropped from 20 to eight advisories, all eight already present on main. Regenerated the Composer preview notices from the verified packages and checked the full license files against their originals.
- 2026-11-30: Workspace, browser support, frontend checks, 905 Vitest tests, build, and five production tests passed on Node.js 24.19.0. The hosted CI gate and the 2026-12-07 scheduled run remain the acceptance evidence.
- 2026-11-30: Dependabot CLI 1.97.0 processed the root job with the hosted Node.js version and the same direct-dependency group, applying the new ignores with no update errors. The local CLI API does not serve the hosted blocked-versions feed, so the rehearsal omitted that hosted experiment.
- 2026-11-30: PR #375 exposed a shared field race in both shard-2 browser jobs. A template search cleared the conversion retry warning after the server accepted a request whose response was lost. Reproduced the race against the CI frontend image, gave template search its own alert, and added coverage for preserving the warning when search succeeds or fails.
- 2026-12-06: The reviewed root workspace updates landed in PR #375. The remaining T168
  acceptance check is the scheduled 2026-12-07 npm Dependabot job for `/`. Record its hosted
  run link and successful conclusion before closing the ticket.
- 2026-12-06: Adopted the isolated Mermaid lock update from Dependabot PR #384. The lock
  changes only DOMPurify from 3.4.17 to 3.5.1. Updated the reviewed SHA-256 in the
  document-engine job and both regression checks, along with the canonical CI workflow digest.
  Verified the registry tarball integrity and unchanged license file. The frozen production graph
  installs and its npm audit went from one high-severity finding to zero findings.
- 2026-12-07: Verified the weekly root npm Dependabot job: run 47749989011 concluded `success`
  with no `dependency_file_not_resolvable` or peer-dependency error, and applied the PR #375
  ignore rules. It opened grouped PR #404, superseded by PR #414. All acceptance criteria met;
  marked Done in Linear (G1L-877).
