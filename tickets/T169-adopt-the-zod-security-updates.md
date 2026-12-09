---
ticket: T169
linear_id: G1L-878
linear_url: https://linear.app/g1lom/issue/G1L-878/t169-adopt-the-zod-security-updates-in-both-npm-locks
status: Done
priority: High
project: Markdown to DOCX and PDF Converter
---

# T169 - Adopt the Zod security updates in both npm locks

## Objective

Fix the two high-severity Dependabot alerts for Zod (memory exhaustion while validating oversized constrained collections). Dependabot security PRs #380 (root pnpm lock) and #376 (isolated Mermaid toolchain lock, with Puppeteer 25.8.0 to 25.19.0) fail CI because both locks are pinned by audited hashes.

## Acceptance criteria

- Supersede PRs #376 and #380 with Zod 4.6.7 in `pnpm-lock.yaml` and `toolchain/document-engines/package-lock.json`, including the Puppeteer update that the toolchain lock requires.
- Verify every new lock entry against the npm registry integrity and license metadata, and update the pinned lock hashes in the tests and the CI workflow.
- Run the Mermaid CLI with the pinned Chrome 151 after the Puppeteer update.
- Pass the canonical checks and the hosted pull-request CI gate, including the document-engine suite.

## Dependencies

- T67 (pnpm workspace and release evidence), T159 (dependency update flow), and T168 (weekly npm update).
- [Dependabot PR #376](https://github.com/Guillaume-Lombardo/markweave/pull/376) and [Dependabot PR #380](https://github.com/Guillaume-Lombardo/markweave/pull/380).

## Progress

- 2026-12-01: Started from `origin/main` on `fix/t169-adopt-zod-security-updates` with the lock files proposed by #376 and #380.
- 2026-12-01: The root lock keeps 639 package identities; only Zod changes, as a development dependency of the React Hooks ESLint plugin. The toolchain lock keeps 203 entries and changes 15 package versions. Every changed entry matches the npm registry integrity and license; all licenses are MIT, Apache-2.0, or BSD-3-Clause.
- 2026-12-01: Puppeteer 25.19.0 targets Chrome 158 while the image and CI pin Chrome 151; Puppeteer 25.8.0 already targeted Chrome 152. The #376 hosted run built the image from the new lock and passed the container smoke and all four E2E shards, including Mermaid conversions. The document-engine suite on this pull request is the Mermaid CLI evidence on CI.
- 2026-12-01: Merged in PR #381 (`53a2bcbd`) and verified on `main`. Done in Linear.
