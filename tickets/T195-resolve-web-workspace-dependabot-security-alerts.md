---
ticket: T195
linear_id: G1L-967
linear_url: https://linear.app/g1lom/issue/G1L-967/t195-resolve-web-workspace-dependabot-security-alerts
status: Done
priority: High
project: Markdown to DOCX and PDF Converter
---

# T195 - Resolve web workspace Dependabot security alerts

## Objective

Resolve all 11 open Dependabot alerts in the root pnpm workspace for cross-spawn, Vite, and minimatch.

## Acceptance criteria

- Use compatible patched resolutions and verify the changes against the npm registry and the audited workspace inventory.
- Identify the dependency paths and verify which dependencies are present in the shipped web image's production graph and build output.
- Pass the frozen workspace install, lint, type check, Vitest suite, and production build. Run existing final-image E2E checks in hosted CI.
- Confirm GitHub closes the targeted alerts after the change reaches the default branch.

## Dependencies

- T22 (CI and dependency maintenance) and T67 (pnpm workspace).

## Progress

- 2026-12-07: GitHub reported 11 open alerts for the root lock and no open Dependabot pull requests.
- 2026-12-07: Updated the development resolutions to cross-spawn 7.1.1, Vite 8.2.6, and minimatch 11.0.10. Using minimatch 11.0.8 would introduce GHSA-3924-r96c-gp9w. Vite 8.2.6 is the earliest available npm release in the 8.2 series that also addresses GHSA-p4f5-76q4-ffq7, which affects network-exposed Vite development servers. Updated the existing Rolldown and Oxc types overrides to match Vite's required Rolldown 1.2.18 and its Oxc types 0.156.0 dependency.
- 2026-12-07: Verified npm registry integrity and licenses for all 21 changed or added package identities, including the 15 platform-specific Rolldown bindings, and recorded the refreshed 651-package inventory. The full workspace audit went from 11 advisories to zero. The production audit also returned zero.
- 2026-12-07: The three updated workspace packages were absent from the production deployment graph and Next.js build traces. Next.js bundles a separate cross-spawn 7.0.3 copy for tooling, while the three targeted cross-spawn advisories require Windows and the shipped image uses Linux.
- 2026-12-07: The frozen workspace install, lint, type checks, production build, 1,040 Vitest tests with coverage, six production tests, and workspace inventory tests passed. Final-image E2E and default-branch alert closure remain pending.
- 2026-12-07: Merged in PR #430 (`fa0af705`) after required checks; open Dependabot alerts on the default branch dropped to zero. Done in Linear.

