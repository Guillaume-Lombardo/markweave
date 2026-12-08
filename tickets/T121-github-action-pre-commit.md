---
ticket: T121
linear_id: G1L-652
linear_url: https://linear.app/g1lom/issue/G1L-652/t121-provide-a-github-action-and-a-pre-commit-hook
status: In Progress
priority: Low
project: Markdown to DOCX and PDF Converter
---

# T121 - Provide a GitHub Action and a pre-commit hook

## Objective

Let repositories build DOCX/PDF/PPTX from Markdown in CI and validate Markdown before commit.

Created from the repository analysis accepted by the owner on 2026-10-09 (section: competitor features).

## Acceptance criteria

- A GitHub Action that runs the published image in local conversion mode and uploads outputs as artifacts; inputs pinned by digest.
- A pre-commit hook that validates Markdown against the approved dialect without converting.
- Example workflow, documentation and an integration test in CI.

## Dependencies

- T106 - Add local serverless CLI conversion
- T196 - Add local PPTX conversion for the CLI and the GitHub Action (blocks completion)

## Blocking points

- Requires a published image that includes T106.
- PPTX output requires local PPTX conversion (T196, decision D22). This ticket closes only after
  release adoption pins a published image that contains T196 and the Action smoke workflow builds
  PPTX with that digest.
- Sequencing: start only after the in-progress Composer iterations T89, T90 and T91 are Done (work-in-progress limit accepted on 2026-10-09). This is an ordering rule, not a Linear blocking relation.

## Progress

- 2026-10-09: Created in Linear and mirrored here from the owner-accepted repository analysis.
  Not started.
- 2026-12-07: Started implementation after the Composer prerequisites were completed.
- 2026-12-07: Added the rootless, offline DOCX/PDF Action, the validation-only pre-commit
  hook, a workflow example, and CI integration and final-image tests. Verified the Action
  produces DOCX, PDF, and traceability output with the published 0.9.1 backend digest from
  the GitHub release receipt and GHCR manifest. Batch selection requires a newer release
  containing T120 and activates when release adoption updates the Action's verified pin.
  Local conversion currently supports DOCX/PDF. The PPTX objective needs a local PPTX command.
- 2026-12-07: Applied the security review follow-up on PR #409. Added a path-filtered workflow
  that runs the composite Action and downloads its artifact. Enabled checkout-root conversion
  with Git metadata masked in the container. The hook reports errors for every input file.
- 2026-12-07: Extended masking to Git metadata at any depth, in-tree Git pointer and symlink
  targets, and credential files at the workspace root. The Action smoke workflow also runs when
  the conversion fixture, environment, or seccomp profile changes.
- 2026-12-07: Switched Git masks to CSV-encoded Podman mounts so unusual directory names
  preserve adjacent documents. Non-UTF-8 fallback warns and protects the selected source.
  Added coverage for Git symlinks pointing to pointer files.
- 2026-12-07: Applied the same fallback to metadata paths containing CRLF, which Podman's
  CSV parser normalizes. Tests cover masking an ancestor and preserving an overlapping selection.
- 2026-12-07: Merged in PR #409 (`15b06ae`). The Action builds DOCX and PDF offline with the
  digest-pinned published image; the pre-commit hook validates Markdown. The ticket stays In
  Progress in Linear (G1L-652): PPTX needs a local (serverless) PPTX mode, a new capability
  awaiting the owner decision tracked in T190. Batch selection in the Action activates once a
  published image containing T120 is adopted.
- 2026-12-07: The owner approved local PPTX conversion (D22, T190). T196 (G1L-968) implements it
  and blocks this ticket, which stays In Progress until the Action builds PPTX.
- 2026-12-08: T196 merged in PR #435 (`9eb63aad`) and is Done in Linear. This ticket stays In
  Progress. Closure waits on a published release that contains T196, the release adoption that pins
  its image digest in the Action, and an Action smoke run that builds PPTX with that digest.

## Synchronization

Keep status, scope, acceptance criteria, dependencies, and progress aligned with G1L-652.
