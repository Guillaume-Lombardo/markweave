---
ticket: T234
linear_id: G1L-1010
linear_url: https://linear.app/g1lom/issue/G1L-1010/t234-update-apache-rpms-in-both-ubi-python-images
status: In Progress
priority: High
project: Markdown to DOCX and PDF Converter
---

# T234 - Update Apache RPMs in both UBI Python images

## Objective

Restore scheduled CI and release qualification tracked in [#410](https://github.com/Guillaume-Lombardo/markweave/issues/410).
Both Python images inherit Apache RPMs flagged for CVE-2026-137827.

## Acceptance criteria

- Upgrade the affected RPMs in the application and reverse-attempt images without adding an exception or changing the base digest.
- Check both build recipes and verify the installed package versions.
- Pass the supply-chain gate for both images and verify main CI.

## Dependencies

T20, T134.

## Progress

The targeted upgrade on the pinned base updated all nine affected RPMs to 2.4.62-18.el9_9.1.
Final image scans and main CI remain pending.
