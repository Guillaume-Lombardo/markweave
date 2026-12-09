---
ticket: T102
linear_id: G1L-621
linear_url: https://linear.app/g1lom/issue/G1L-621/t102-rename-the-github-repository-to-markweave
status: Done
priority: Low
project: Markdown to DOCX and PDF Converter
---

# T102 - Rename the GitHub repository to markweave

## Objective

Align the repository name with the product name Markweave.

Created from the repository analysis accepted by the owner on 2026-10-09 (section: what to change, item 7).

## Acceptance criteria

- Owner renames the GitHub repository; GitHub redirects remain in place.
- Update project URLs in `pyproject.toml`, README, docs, SECURITY/SUPPORT policies, OCI image labels, CLI help, quickstart clone commands and tests that assert URLs.
- Verify published releases against their original signing identity and bind future releases to the renamed repository.
- The owner adds `markweave` (`release.yml`, `pypi`) as a second PyPI Trusted Publisher. Remove the old publisher only after the first successful release from the renamed repository.
- Keep the PyPI project `markweave`, the GHCR images `md-converter` and `md-converter-web`, and the Linear project name. Do not change `project.version` in this ticket.

## Dependencies

- None.

## Blocking points

- Do not schedule during a release-adoption window.

## Progress

- 2026-10-09: Created in Linear and mirrored here from the owner-accepted repository analysis.
  Not started.
- 2026-11-26: Started on the renamed GitHub repository. The owner retains responsibility for PyPI
  Trusted Publishing.
- 2026-11-26: Updated the live repository references and verified public release alignment through
  the canonical GitHub endpoints. All three 0.8.0 GHCR receipts and attestations verified against
  the published digests and their original signing identity.
- 2026-11-26: The owner added the second PyPI Trusted Publisher for
  `Guillaume-Lombardo/markweave`, workflow `release.yml`, and environment `pypi`. Remove the original
  publisher only after the first successful release from the renamed repository.

- 2026-11-26: The repository was renamed on 2026-11-26. #362 merged as fac2dda and the main CI on fac2dda (run 45728741404) passed. The second PyPI Trusted Publisher was added by the owner. Remaining before Done: the first successful release from Guillaume-Lombardo/markweave, then removal of the old PyPI publisher.
- 2026-11-27: 0.9.0 is the first release prepared from the renamed repository. Publication
  and verification are pending.
- 2026-11-30: Done in Linear (G1L-621). The rename changes merged in PR #362 (`fac2ddaf`),
  and 0.9.0 was the first release published from the renamed repository.

## Synchronization

Keep status, scope, acceptance criteria, dependencies, and progress aligned with G1L-621.
