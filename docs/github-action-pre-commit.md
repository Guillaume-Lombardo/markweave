# Convert in GitHub Actions and validate with pre-commit

## GitHub Action

Copy [the example workflow](../examples/github-actions-convert.yml) to
`.github/workflows/convert-documents.yml`. Replace `REPLACE_WITH_REVIEWED_COMMIT_SHA` with the full
commit SHA of the Markweave revision you want to run. Use a Linux/AMD64 runner with Python 3.12
or later and rootless Podman, such as `ubuntu-24.04`. On a self-hosted runner, the kernel and runtime must also
allow the [document-engine sandbox](conversion-cli.md#run-it-with-the-bundled-engines).

| Input | Value |
| --- | --- |
| `source-directory` | A real directory relative to the checkout, such as `docs`, or `.` for the repository root. The Action mounts the selected tree read-only. |
| `source` | A relative Markdown or ZIP file, directory, or glob inside that tree. Use `.` for the whole tree or `'reports/**/*.md'` to select Markdown under `reports`. Quote globs in YAML. |
| `formats` | A comma-separated list of `docx` (default), `pdf`, and `pptx`, each at most once, such as `docx,pdf` or `pptx`. |
| `artifact-name` | The upload name. Defaults to `markweave-documents`. |

The Action sets one output, `artifact-id`, the numeric ID of the uploaded artifact. To use the
documents in a later step of the same job, give the Action an `id` and pass
`${{ steps.<id>.outputs.artifact-id }}` to the `artifact-ids` input of
`actions/download-artifact`. A download by ID always fetches this exact upload.

For a single document with local images, give the Action a ZIP in the [approved archive
layout](archive-images.md). Directory and glob selections use `convert --local --batch`, which
can package referenced assets alongside the Markdown automatically.

`pptx` builds an editable PowerPoint deck per document with local PPTX conversion (decision D22):
the same validation, Marp subset, limits, and default Pandoc reference as the service's
[PowerPoint output](powerpoint.md), with heading level 2 starting each slide unless the source has
explicit slide breaks. The artifact then contains `NAME.pptx` and its traceability manifest.
Local PPTX conversion requires a pinned image that includes it. Until the Action's pin is updated
to such a release, a `pptx` request fails before any conversion with "PPTX requires a newer
published image", and the job publishes no artifact. Use the
[authenticated conversion workflow](powerpoint.md) for presentation templates and options.

Pin the pre-commit hook and the Action to the same Markweave revision. The hook validates with
the Markdown dialect of its revision, and the Action converts with the dialect of its pinned image.

Open the workflow run's **Artifacts** section to download the documents and their traceability
manifests. Batch discovery visits real directories only. An explicit source path through a
symbolic link is rejected. A conversion failure or unexpected skipped input prevents artifact
publication. The job log includes the CLI diagnostics.
Use filenames without `"`, `\`, `:`, `<`, `>`, `|`, `*`, `?`, carriage returns, or newlines so
GitHub can store the outputs.

The example runs on trusted pushes to `main` or by manual dispatch. Local mode accepts documents
you trust and omits the service's upload malware scan. Use `contents: read` for checkout and
`persist-credentials: false` to avoid leaving credentials in the checkout. The runner can pull
the public digest-pinned image and upload the artifact. The conversion container itself runs
with `--network=none`, a read-only root filesystem, and a separate output directory. It requires
no service or registry credentials.

Inside the container, the Action masks `.git` metadata in real directories throughout the selected
tree. It covers Git directories with empty read-only mounts and Git pointer files with `/dev/null`.
It also masks targets of Git symlinks and pointer files that resolve below the mounted directory.
The job log identifies hidden Git targets outside `.git` directories. For metadata paths with
non-UTF-8 names or CRLF line breaks, the Action warns and masks the nearest mountable parent
outside the selected source. It warns and leaves the path visible when the fallback would
overlap the selection.

With `source-directory: .`, the mount includes untracked files at the workspace root. The Action
masks top-level `gha-creds-*.json` credential files with `/dev/null`. If your workflow uses Google
Cloud authentication, set `create_credentials_file: false` when you do not need a credential file,
or select a narrower source directory. See the [Google Cloud authentication inputs](https://github.com/google-github-actions/auth#inputs).

## pre-commit hook

On Linux or macOS, install [pre-commit](https://pre-commit.com/) and `uv`, then add this to
`.pre-commit-config.yaml` using the full SHA of a Markweave revision that includes this hook.

```yaml
repos:
  - repo: https://github.com/Guillaume-Lombardo/markweave
    rev: REPLACE_WITH_REVIEWED_COMMIT_SHA
    hooks:
      - id: markweave-validate
```

Run `pre-commit install` to check staged `.md`, `.markdown`, and `.mkd` files on every commit,
or `pre-commit run markweave-validate --all-files` to check the whole repository. On first run,
`uv` can download Python 3.14 and install the locked validation dependencies. The check itself
runs locally and uses Markweave's pre-engine Markdown validator. It checks encoding, front
matter, raw attributes, HTML, and link and image paths. Local image paths are checked without
opening image files. Each Markdown file is its own entrypoint, so an image path such as
`../assets/x.png` fails validation. The hook reports errors for all input files before returning a
failure and leaves the source files untouched.

With `markweave[server]` installed, run the same check directly with
`markweave validate -- docs/report.md`. Add `--strict` before `--` to fail on warnings.
With `--json`, multiple file failures are returned in a single `errors` array on stderr.
Validation handles Markdown sources up to 1,000,000 bytes each, the quickstart's per-source limit.
Asset contents, Mermaid rendering, and the final Pandoc document are checked during conversion.
