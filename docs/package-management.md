# JavaScript package management

The root browser-test package and `web/` form one pnpm workspace with one
`pnpm-lock.yaml`. `toolchain/document-engines` is deliberately outside that workspace and continues to use
its reviewed npm lock and exact Mermaid production graph.

## Reviewed bootstrap

JavaScript application and test work uses Node.js `24.19.0`, Corepack `0.36.0`, and pnpm
`11.25.0`. The versions were selected from their official npm registry metadata on 2026-09-03.
The bootstrap downloads the immutable Corepack tarball URL
`https://registry.npmjs.org/corepack/-/corepack-0.36.0.tgz`, verifies its published integrity
`sha512-SiiJsBhZqdBiPHTEl6OT3sASrRrKIcYTQMsVGXx6EE/gM8WFMwYjeIX8Tt8RiU4Iv2J6LbT8KpGfCOsBpRWB/w==`,
and installs that local verified file. The root `packageManager` value binds pnpm's registry bytes
with SHA-224 `c69bc375107d8eef668fbe1ebab8b3a34253dc594dff6a0a36d8a16c`. Network access is disabled after
that explicit activation, so a missing package-manager artifact fails instead of being fetched
implicitly.

```bash
scripts/javascript/bootstrap-pnpm.sh "$PWD/.pnpm-tools"
export PATH="$PWD/.pnpm-tools/bin:$PATH"
export COREPACK_HOME="$PWD/.pnpm-tools/corepack-home" COREPACK_ENABLE_NETWORK=0
pnpm install --frozen-lockfile --ignore-scripts
pnpm run workspace:check
```

The root overrides and explicit WASM fallback development dependencies preserved the npm baseline
during the migration. When updating Tailwind, verify the integrity of the locked
`@tailwindcss/oxide-wasm32-wasi` tarball and read its bundled `node_modules` package manifests.
Keep the five direct WASM pins aligned to those versions so pnpm retains their identities in the
cross-platform lock. Install scripts remain disabled.

For dependency updates, review the lock delta against `main`, verify each new package's registry
integrity and license, and compare the vulnerability audit. Then refresh the package count and
sorted package/version digest in `tests/test_pnpm_workspace.py`. Keep preview notice assertions
aligned with the exact versions and verify the build copies the complete upstream license files.
Update Vitest and `@vitest/coverage-v8` together in a reviewed PR. Their peer versions must match
exactly, and even within a group Dependabot tries each package individually before combining updates.

CI caches only pnpm's content-addressable store. Keys contain the runner OS, exact Node and pnpm
versions, and the root lock digest. Pull requests and merge queues restore caches but cannot write
them; only a trusted push to this repository's `main` may save one. A cache miss always falls back
to a frozen install.

The frontend builder uses the repository root as its build context, installs from the frozen root
lock, and uses `pnpm deploy --prod --legacy` to copy a portable production graph. The runtime image
receives only that graph and the application build; Corepack, pnpm, and their caches remain in the
discarded builder.

## Isolated Mermaid toolchain

Do not migrate or update `toolchain/document-engines` as part of workspace maintenance. Continue to verify
its lock digest and execute:

```bash
npm ci --prefix toolchain/document-engines --omit=dev --ignore-scripts
```

## Rollback and benchmark evidence

The T67 npm-to-pnpm migration is complete. Its one-time rollback rehearsal, baseline lock digests,
benchmark requirements and measured image sizes are retained in the
[historical migration record](archive/evidence/release-migration-history.md#t67-package-manager-migration).
T80 removed the migration-specific CI steps, and T139 removed the retired rehearsal and benchmark
scripts; current installations use the reviewed bootstrap above.

Historical release-evidence recovery selects `pnpm-lock.yaml` when present at the release source
SHA and otherwise binds the old `web/package-lock.json`. Retained npm-era releases remain
recoverable without changing the current workspace or rebuilding their images.

## Browser Markdown packaging dependencies

T104 (owner decision B2, 2026-10-10) adds these exact production dependencies to `web/` so the
2docx and 2pptx workspaces find Markdown image references the way the service does:

| Package | Version | Licence | Reason |
| --- | --- | --- | --- |
| `markdown-it` | 15.0.3 | MIT | JavaScript original of the service's markdown-it-py parser. Since 15.0.2 its entity decoding matches the service (14.x decodes legacy entity prefixes such as `&not` inside `&notanentity;`). Ships its own types. |
| `markdown-it-footnote` | 4.0.0 | MIT | Original of the service's footnote plugin; images inside footnote definitions are validated by the service. Its `footnote_ref` rule is replaced by `web/src/conversion/markdown-footnote-ref.ts`, the port of the service's linear rule (T225, T230). Its `footnote_inline` rule and `footnote_tail` are replaced by `web/src/conversion/markdown-footnote-inline.ts`, which reserves each inline note's id before its content and appends notes in linear time, as mdit-py-plugins does (T232). |
| `yaml` | 2.9.1 | ISC | Reads front-matter metadata as a node graph without constructing tagged values, like PyYAML's `compose`, so images in metadata scalars are found. |

The service's front-matter rule (mdit-py-plugins) is ported in `web/src/conversion/packaging.ts`
instead of adding `markdown-it-front-matter`, whose unclosed-block handling differs from the
service. markdown-it's own transitive dependencies are `argparse` 3.0.4 (PSF-2.0, used only by its
command-line entry point), `entities` 8.1.0 (BSD-2-Clause), `linkify-it` 6.1.0, `mdurl` 2.1.0,
`punycode.js` 2.3.1, and `uc.micro` 3.0.0 (MIT). Every version was published at least two weeks
before adoption. Parity is enforced by `web/tests/conversion-packaging.test.ts` against
`tests/fixtures/markdown-image-references.json`, which `tests/markdown_image_references.py`
generates from the service parser.
