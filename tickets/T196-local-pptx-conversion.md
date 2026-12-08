---
ticket: T196
linear_id: G1L-968
linear_url: https://linear.app/g1lom/issue/G1L-968/t196-add-local-pptx-conversion-for-the-cli-and-the-github-action
status: Done
priority: Medium
project: Markdown to DOCX and PDF Converter
---

# T196 - Add local PPTX conversion for the CLI and the GitHub Action

## Objective

Decision D22 (owner, 2026-12-07, recorded under T190 in section 3.7 of the product specification)
adds PPTX output to the D1 local (serverless) conversion command. With it, the T121 GitHub Action
can build editable presentations offline with the published image.

Local PPTX must apply the same rules as the service's editable PPTX output (section 3.1.1):
validation, the documented Marp subset, D17 limits, Mermaid (D20), raw HTML (D3), links and images
(D18), and PowerPoint reference-template validation. It records the actual engine versions in the
traceability manifest and honors `--require-pinned`. Local mode stays a tool for the operator's own
files, not for untrusted input.

## Acceptance criteria

- `markweave convert --local --to pptx` (alone or combined with `docx`/`pdf`) produces an editable
  PPTX through the same presentation adapters as the service, without the HTTP API, an account,
  persistence, or ClamAV.
- Presentation options (slide breaks or slide heading level, notes) and an optional local
  PowerPoint reference template are supported and validated like the service's PPTX template type.
  A DOCX template is refused for PPTX output with a safe, actionable error.
- Warnings and validation errors use the D17/D20 categories and `line:column` locations, in human
  and JSON output. Batch mode (T120) supports PPTX.
- The traceability manifest records the PPTX output and the actual engine versions;
  `--require-pinned` fails on an engine version mismatch.
- The GitHub Action's `formats` input accepts `pptx`, and the Action uploads the PPTX artifact.
  The Action keeps its verified published-image pin: its PPTX path is tested against the candidate
  image here, and T121 closes only after release adoption pins a published image that contains
  this ticket and the Action smoke workflow builds PPTX with that digest.
  Documentation (`docs/conversion-cli.md`, `docs/github-action-pre-commit.md`,
  `docs/powerpoint.md`) is updated.
- Tests: unit tests for option parsing, template-type checks, and manifest content; integration
  tests with the real Pandoc and Mermaid engines (success and the relevant failures: invalid
  template, limit exceeded, rejected raw HTML); final-image E2E for local PPTX conversion and for
  the Action's PPTX path, including a failure case.
- Canonical checks pass, with coverage gates met.

## Dependencies

- T106 - Add local serverless CLI conversion
- T121 - Provide a GitHub Action and a pre-commit hook (blocked by this ticket)
- T190 - Decide on a local PPTX conversion mode for the GitHub Action (decision D22)

## Blocking points

- None. D22 authorizes the capability.

## Implementation notes

Relevant code: `src/markweave/conversion/local.py`,
`src/markweave/cli/commands/local_conversion.py`, and `action.yml` (its `formats` input accepts
`docx`, `pdf`, or `docx,pdf`). Reuse the T82 presentation services; do not add a second Pandoc
invocation path.

## Progress

- 2026-12-07: Created in Linear (G1L-968) from owner decision D22 (T190). Not started.
- 2026-12-07: Implemented on `feat/t196-local-pptx`. `convert --local --to pptx` (alone,
  combined, and in batch) reuses the service's `PresentationProcessor` planning and rendering
  through the shared document engines. `--presentation-dialect` and `--slide-level` are honored,
  and a single `--template` is dispatched by validated kind: a PowerPoint template applies to
  PPTX-only runs, and a Word template is refused for PPTX with an actionable error. The manifest
  records the template kind and the presentation settings. The Action's `formats` input accepts
  `pptx` and probes the pinned image's `convert --help` before converting; the published-image
  pin is unchanged, so T121 closes at release adoption. Unit, real-Pandoc integration, and
  final-image E2E coverage (local PPTX and the Action's PPTX path, with failure cases) added.
- 2026-12-07: Merged in PR #435 (`9eb63aad`) after required checks; Done in Linear. Security review
  notes are tracked in T215. T121 still waits for a release containing this ticket, its adoption,
  and an Action smoke run that builds PPTX with the adopted digest.

## Synchronization

Keep status, scope, acceptance criteria, dependencies, and progress aligned with G1L-968.
