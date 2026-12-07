# Convert in GitHub Actions and validate with pre-commit

## GitHub Action

Copy [the example workflow](../examples/github-actions-convert.yml) to
`.github/workflows/convert-documents.yml`. Replace `REPLACE_WITH_REVIEWED_COMMIT_SHA` with the full
commit SHA of the Markweave revision you want to run. Use a Linux/AMD64 runner with Python 3.12
or later and rootless Podman, such as `ubuntu-24.04`. On a self-hosted runner, the kernel and runtime must also
allow the [document-engine sandbox](conversion-cli.md#run-it-with-the-bundled-engines).

| Input | Value |
| --- | --- |
| `source-directory` | A real repository subdirectory, such as `docs`. The Action mounts only this tree, read-only. |
| `source` | A relative Markdown or ZIP file, directory, or glob inside that tree. Use `.` for the whole tree or `'reports/**/*.md'` to select Markdown under `reports`. Quote globs in YAML. |
| `formats` | `docx` (default), `pdf`, or `docx,pdf`. |
| `artifact-name` | The upload name. Defaults to `markweave-documents`. |

For a single document with local images, give the Action a ZIP in the [approved archive
layout](archive-images.md). Directory and glob selections use `convert --local --batch`, which
can package referenced assets alongside the Markdown automatically. With the published 0.9.1
image, use a single file. An adoption change will enable batch selection when it updates the
Action to a verified published image containing T120. Update the Action commit SHA in your
workflow to pick up that change. Local conversion supports DOCX and PDF. For PPTX, use the
[authenticated conversion workflow](powerpoint.md).

Keep raw HTML out of sources converted with 0.9.1. The pre-commit hook uses the Markdown
validator from the hook's revision, which may accept HTML such as `<b>` that the 0.9.1 image
rejects. The Action follows the dialect supported by its pinned image.

Open the workflow run's **Artifacts** section to download the documents and their traceability
manifests. Batch discovery visits real directories only. An explicit source path through a
symbolic link is rejected. If conversion fails or the CLI reports a skipped file or directory,
the Action fails the step and publishes no artifact. The job log includes the CLI diagnostics.
Use filenames without `"`, `\`, `:`, `<`, `>`, `|`, `*`, `?`, carriage returns, or newlines so
GitHub can store the outputs.

The example runs on trusted pushes to `main` or by manual dispatch. Local mode accepts documents
you trust and omits the service's upload malware scan. Use `contents: read` for checkout and
`persist-credentials: false` to avoid leaving credentials in the checkout. The runner can pull
the public digest-pinned image and upload the artifact. The conversion container itself runs
with `--network=none`, a read-only root filesystem, and a separate output directory. It requires
no service or registry credentials.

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
opening image files. Malformed front matter and forbidden constructs fail the hook. The hook
reports parser warnings and leaves the source files untouched.

With `markweave[server]` installed, run the same check directly with
`markweave validate -- docs/report.md`. Add `--strict` before `--` to fail on warnings.
Validation handles Markdown sources up to 1,000,000 bytes each, the quickstart's per-source limit.
Asset contents, Mermaid rendering, and the final Pandoc document are checked during conversion.
