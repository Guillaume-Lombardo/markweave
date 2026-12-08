# Local development

Browser development now lives under `web/`; FastAPI serves only API, download, OpenAPI, health,
readiness, and metrics routes. Run the frontend quality gates from `web/` and the root Python gates
with `uv`. Production-bound testing must exercise the separate rootless frontend and backend images
through `web/router.mjs`; the development server is not production evidence.

## Bootstrap

Install `uv` using its supported installation method. From the repository root, synchronize every
dependency group:

```bash
uv sync --all-groups
```

The `.python-version` file requests Python 3.14. The `requires-python` constraint rejects a different
minor version, and `uv.lock` records the complete project and dependency-group resolution.

To reproduce the committed resolution without changing the lock file, run:

```bash
uv sync --locked --all-groups
```

## Run a complete local service

Use the root Compose evaluation profile for the maintained, complete local service. It supplies all
required application settings, the released rootless image, real ClamAV, persistent standalone
storage, bounded writable mounts, and loopback-only HTTP. Follow the password creation, health wait,
first conversion, and non-destructive shutdown steps in the [README quickstart](../README.md#try-it-locally).
That profile intentionally runs the released image rather than the current worktree.

To run worktree source instead, install every locked document engine and provide ClamAV plus every
required setting in the [configuration reference](configuration.md). There is intentionally no
partial development default set: `Settings.load()` validates the complete profile before serving
and reports invalid assembly without echoing field values. After supplying the full environment,
start the standalone API and embedded worker with:

```bash
export MARKWEAVE_HOST=127.0.0.1
export MARKWEAVE_PORT=8000
uv run markweave serve
```

The package runtime binds `MARKWEAVE_HOST` and `MARKWEAVE_PORT`, documented with the other
runtime variables. For authenticated browser use, terminate TLS locally and set
`MARKWEAVE_PUBLIC_ORIGIN` to the exact browser-visible HTTPS origin, including a non-default port.
That configured value, rather than proxy forwarding headers, is authoritative for login Origin
validation. Keep the application listener private to the terminator and do not enable broad proxy
header trust. Direct or end-to-end TLS may omit the setting only when the ASGI-visible scheme, host,
and port already equal the browser origin.

Do not commit bootstrap credentials or place production secrets in shell history. The request-body
limit must exceed the source limit, and the worker heartbeat must remain shorter than its lease;
all other cross-field rules are listed in the configuration reference.

For disposable local development, point `MARKWEAVE_STANDALONE_DATA_DIRECTORY` at a writable
directory rather than production `/data`. Distributed development requires a real PostgreSQL
database and an AWS S3-compatible bucket. See [storage-profiles.md](storage-profiles.md) for the
complete configuration and recovery contract.

## Development loop

Format and inspect the project before running tests:

```bash
uv run ruff format .
uv run ruff check .
uv run ty check
```

Verify the native final-image browser support module with the locked, dependency-free Node test
package. Its command blocks below 90% line, branch, or function coverage:

The [JavaScript package-management guide](package-management.md) records the reviewed bootstrap,
workspace boundary, isolated Mermaid exception, cache policy, and the historical T67 benchmark and
rollback record.

```bash
cd "$(git rev-parse --show-toplevel)"
scripts/javascript/bootstrap-pnpm.sh "$PWD/.pnpm-tools"
export PATH="$PWD/.pnpm-tools/bin:$PATH"
export COREPACK_HOME="$PWD/.pnpm-tools/corepack-home" COREPACK_ENABLE_NETWORK=0
pnpm install --frozen-lockfile --ignore-scripts
pnpm run workspace:check
pnpm run test:web
```

The default local selection excludes Pandoc, Mermaid/Chromium, LibreOffice, and Podman.

```bash
uv run pytest -m "not requires_pandoc and not requires_mermaid and not requires_libreoffice and not requires_podman"
```

Run the full suite on Linux with all required engines and services available.

```bash
uv run pytest
```

Pytest reports `requires_linux` tests as skipped on macOS and other non-Linux hosts. Use
`uv run pytest -rs` with the same selection to see skip reasons. Linux runs these tests
under the same selection as every other test.

Every external requirement must use its registered Pytest marker. PostgreSQL, S3, slow,
integration, and end-to-end tests remain included in the default command. When these tests first need distributed services and no service variables are set, Pytest
starts a disposable Docker Compose project from `compose.test.yaml`. It uses the same pinned
PostgreSQL and RustFS images as CI, random loopback ports, per-session generated credentials,
health checks, and isolated schemas/buckets. The session removes its own containers, network
and volumes even after a test failure. Unit-only runs never start containers.

Local service provisioning requires the Docker Engine socket `/var/run/docker.sock` and
`docker compose` to be available to the current user. Without them or externally managed
services, the PostgreSQL and S3 tests report setup errors. The helper selects that socket
regardless of the active Docker context. Setup needs no system package installation, external
credentials, persistent `.env`, manual exports, or `sudo`. The first run may pull the pinned images.

Every stack, its volumes and its network carry the labels `io.markweave.tests.stack=local-services`,
`io.markweave.tests.lock`, `io.markweave.tests.created` and `io.markweave.tests.host`. The owning
session holds an exclusive lock on the labelled file (under `$XDG_RUNTIME_DIR`, or the temporary
directory, in `markweave-test-services-<uid>/`) for the stack's whole life. Teardown runs after
test failures, `Ctrl-C`, `SIGTERM` and interpreter exit, and `SIGINT`/`SIGTERM` wait until
`docker compose down` has finished. Every Docker command is recorded from the moment it starts
until its whole process group, including the Compose plugin, is proven gone; a command that
exits, successfully or not, while a descendant with redirected streams still runs has that
descendant stopped. An interrupted or timed-out command is stopped with `SIGTERM`, then `SIGKILL`
after a bounded grace period, and further interrupts wait until that stop and its record are
complete. Teardown stops any recorded survivor again before removal.

One invariant governs the owner lock: the session releases its `flock` and unlinks the lock file
only when no Docker command group it started is alive and a fresh listing shows none of the
stack's containers, volumes or networks. A successful `docker compose down` is not proof, because
Compose reports success while a network or volume is still in use, and a failed listing counts as
not proven. Every removal (teardown, the exit fallback and the reaper) repeats `down` a bounded
number of times until the listing is empty. Otherwise the lock stays held until the
interpreter-exit fallback stops the groups, removes the stack and proves both conditions; the kernel releases it at process exit at the latest, and the
lock file then stays for the next session. The owner also writes every command group it starts
into the lock file, and the next session waits for any of those groups that is still alive, up to
the stale bound below. The reaper reports a stack as removed, and unlinks its lock file, only
after the same listing proof; otherwise the file stays for the next session. Residual limitation: after a hard kill of the owner (`SIGKILL`, a crashed
xdist worker or a host crash) nothing can stop its detached descendants, so a descendant that
outlives the owner, or one whose process group number is reused, delays removal until the stale
bound; a Compose plugin that keeps running past that bound can still recreate resources after
the stack is removed.
Interruptions that no process can handle, such as `SIGKILL`, a pytest-xdist worker crash or a
host crash, release the lock with the process. The next session
that acquires services then removes every labelled stack on the same host whose lock nobody
holds; the pytest-xdist controller does the same as soon as a worker crashes. A stack whose
owner still holds its lock is never touched, and unlabelled projects are never removed. When a
lock file has disappeared, so the owner cannot be proven gone, or a command group recorded in it
is still alive, a stack is removed only after `MARKWEAVE_TEST_SERVICES_STALE_AFTER_SECONDS`
(default 3600). Run the same removal on demand with
`uv run python -c "from scripts.testing.services import reap_stale_stacks; print(reap_stale_stacks())"`.
To clean up by hand, inspect
projects with `docker compose ls --all` and remove only the exact abandoned
`markweave-tests-<id>` project using `compose.test.yaml`.

To use externally managed services instead, configure **all six** variables:
`MARKWEAVE_TEST_POSTGRES_URL`, `MARKWEAVE_TEST_S3_ENDPOINT_URL`, `MARKWEAVE_TEST_S3_REGION`,
`MARKWEAVE_TEST_S3_ACCESS_KEY_ID`, `MARKWEAVE_TEST_S3_SECRET_ACCESS_KEY`, and
`MARKWEAVE_TEST_S3_BUCKET`. The bucket must already exist. Partial configuration fails explicitly;
it never silently starts replacements or skips tests. External services are never stopped by
Pytest. CI keeps its existing provisioned services and environment. RustFS is not replaced by MinIO.

Pytest always measures the installed `markweave` application package and enforces two separate
thresholds: at least 90% overall application coverage and at least 90% of application branches.
The branch-only Pytest hook validates Coverage.py JSON after every canonical run, so high line
coverage cannot hide low branch coverage. A complete, internally consistent report with zero
branches is defined as 100% branch coverage; missing, malformed, or contradictory branch totals
fail closed. Test doubles use the `mocker` fixture supplied by `pytest-mock`; importing
`unittest.mock` directly is rejected by Ruff and by the repository-local CI validator.

Ruff targets Python 3.14 and applies the committed correctness, security, modernization, import,
and maintainability rule families to source, CI helpers, and tests. Narrow per-file exceptions are
recorded only for reviewed subprocess argument vectors and for assertions and process probes in
tests. `ty` checks `src`, `scripts`, and `tests` against Python 3.14 on the Linux target,
including when invoked from macOS.

### Fast parallel test loop

The canonical commands above stay authoritative: run them before you ask for review and report
their results. While iterating, `pytest-xdist` (in the `dev` group) runs the same tests on several
worker processes. Run the unit tests that are not marked `slow`, without coverage gates:

```bash
uv run pytest -n auto -m "unit and not slow" --no-cov
```

Run the default local selection in parallel with its unchanged coverage gates:

```bash
uv run pytest -n auto --dist loadgroup -m "not requires_pandoc and not requires_mermaid and not requires_libreoffice and not requires_podman"
```

On the 4-vCPU reference developer host (measured 2026-10-12), `tests/unit` takes about 75 s
serially and 47 s with `-n auto`, and the canonical default command about 7 minutes serially and
under 3 minutes with `-n auto --dist loadgroup`.

pytest-cov combines every worker's coverage data on the controller process, which then writes
`coverage.json` and applies the 90% total and branch-only thresholds exactly once; a regression
test proves that serial and parallel runs report identical lines, branches and gate results.
`--dist loadgroup` keeps every `requires_postgres` or `requires_s3` test on one worker, which
starts a single disposable PostgreSQL/RustFS stack. Without it each worker that receives such a
test starts its own private stack, which stays isolated but costs more. The container runtime
guard runs in every worker. `slow` marks a test that alone takes several seconds; the default
local commands and CI still run it. A unit-only selection never reaches the 90% coverage
thresholds, so use `--no-cov` (or the full selection) rather than lowering a threshold.

The shared test configuration runs `gc.collect()` at the teardown of every test, so a resource
abandoned in a reference cycle fails the test that created it, and then freezes the surviving
objects (`gc.freeze()`). Each collection therefore traverses only the objects one test created.
Without the freeze, every collection traversed everything earlier tests retained (FastAPI's
module-level dependency caches alone keep test-built applications alive), and the suite time grew
quadratically with the number of tests. The same teardown clears those three FastAPI caches,
which lowers peak memory, and a guard test fails if a FastAPI upgrade renames them. Objects
frozen while alive that are abandoned later, such as module- or session-scoped fixture state, are
collected once more after the last fixture teardown; an unclosed resource found there fails the
session under the heading "resources abandoned outside a single test". Under pytest-xdist each
worker reports its findings to the controller.

pytest-xdist requires every worker to collect the same test identifiers, and `--lf` relies on the
same property. Give `pytest.mark.parametrize` explicit `ids` (or fixed constants) whenever a value
is derived from randomness or the clock, such as `uuid4()` or the timestamps in a generated ZIP
archive; `tests/test_parallel_execution.py` collects the suite in two processes and fails on any
difference. Tests that run in parallel must not share host-global state either: timing assertions
measure the CPU time of the measuring thread rather than wall time, tests take the broker
authority lock under a per-test name, and the shared configuration removes application log
handlers a test installed, so none outlives its capture stream.

## Continuous integration

`.github/workflows/ci.yml` exposes the single stable required result `CI / gate`. It runs on pull
requests, merge-group candidates, pushes to `main`, published releases, manual dispatches, and a
provisional weekly schedule. Pull requests always run formatting, linting, type checking, native
browser-module tests with independent coverage gates, unit tests with blocking overall application
coverage, an explicit branch-only JSON check, changed application line coverage, lock validation,
and cheap workflow security checks. Draft pull requests do not run activated heavy domains.

The `Main CI is failing` issue, labeled `ci-main-failure`, links to scheduled CI, push-to-main
CI, and the release qualification dry-run. A successful run clears the corresponding failure.
The issue closes when all tracked results are green and reopens when a tracked check fails.

T48 defines the reviewed, risk-ranked mutation manifest, runner, evidence format, and
mutation-driven tests. Its five bounded domains cover
observability, authentication/session, archive/SVG, job integrity, and retention/storage. The
observability domain preserves the original
`markweave.observability.x__normalize_method__mutmut_*` target and
`tests/unit/test_observability.py`. Its JSON evidence records the exact selected and killed counts;
the gate rejects every surviving, untested, suspicious, timed-out, interrupted, or crashing
mutant. Pull requests run the reviewed domains affected by the exact base/head diff.
Scheduled, release, merge-queue, and manual campaigns run every domain. Both retain
the JSON report as evidence. The existing required `CI / gate` consumes the pull-request mutation
job, including its successful `not-affected` result. This is a repository-owned workflow: a
contributor can modify it in a pull request, so it is not contributor-immutable enforcement.
Workflow and policy changes require independent review.

For pull requests and merge-group candidates, CI writes `coverage.json` from the unit suite and
compares the reviewed base and head commits with `scripts/ci/check_changed_coverage.py`. At least
90% of changed executable lines under `src/markweave` must be covered. The checker uses a
zero-context Git diff without shell interpretation, ignores tests and tooling, and validates every
Coverage.py file entry before measuring it. Executed, missing, and excluded line sets must contain
unique positive line numbers, be disjoint, and agree with statement summaries; branch arrays and
summaries must also be complete and internally consistent. A changed application file absent from
the report, an incomplete array, or an inconsistent count fails closed. A valid change containing
only excluded or non-executable lines remains 100% (`0/0`). Full history is checked out only where
commit comparison requires it.

Changed paths are mapped conservatively to CI infrastructure, document-engine, Compose,
container, frontend, supply-chain and E2E domains by `scripts/ci/select_domains.py`. Functional,
authentication, SQLite, PostgreSQL and S3 tests have no domain: the light shards and the distributed
coverage job run them on every pull request, whatever the changed paths, so path selection cannot
omit them. The category marker guard also requires every test under `tests/functional`,
`tests/integration/auth` and `tests/integration/sqlite` to carry `unit` or `light_coverage`. Domain lifecycle metadata lives in
`.github/ci/domains.json`. A planned domain is reported in the Actions summary but is never counted
as executed. Activate a domain only in the ticket that delivers its real suite by changing its
status to `active` and adding the reviewed command as an argument array; the matrix runner invokes
that array without a shell. Scheduled, release, merge-queue, and manual runs select every domain.
The four Compose sub-suites (`compose-secure`, `compose-simple-docker`,
`compose-simple-podman`, and `compose-podman-insecure`) are separate domains. Shared quickstart
inputs select all of them, and each self-contained `scripts/e2e/run-compose*.sh` runner selects
only the domains that execute it; every other `scripts/e2e/` change still selects every
final-image E2E shard of both profiles.

Domains that need the final images (`container`, `supply-chain`, `frontend`, and the final-image
E2E shards `e2e-standalone-<n>` and `e2e-distributed-<n>`) run in the `final-image` matrix. Every
other active domain runs in the `heavy` matrix. When a final-image domain is selected,
`CI / build images` builds each required backend, frontend, and reverse-attempt image exactly once
for the run, after acquiring the pinned base images with retries. Up to two role builds and
exports run concurrently on the same runner. The job exports each image as an
OCI archive with zstd layers (`podman push --compression-format zstd`), which load faster than
the default gzip layers, and verifies that every layer is zstd and that the archive configuration
digest is the built image ID. Release qualification keeps `podman save` and gzip layers.
The CI producer uploads one run-scoped archive per image for one day and publishes the image
and artifact IDs as job outputs. It writes no cache from an untrusted context and publishes
nothing to a registry. Each consumer downloads only the archives its domain needs, in one
parallel download by artifact ID. `scripts/container/ci_images.py load`
tags an image only after the archive configuration digest, the ID that `podman load` reports, and
the tagged image's ID all equal the build output; a missing, substituted, or partially loaded
archive fails closed.

`scripts/e2e/run.sh` groups its scenarios into phases and assigns every phase to one shard.
`MARKWEAVE_E2E_SHARD=<n>` runs one shard on a fresh deployment, re-seeding through `e2e_seed_*`
functions the state a phase of another shard would otherwise produce. Unset or `all` runs every
shard in order on one deployment. CI and releases run each shard as a separate job. The CI validator runs
`scripts/ci/e2e_shards.py`, which fails when a scenario is outside every phase, reachable from more
than one shard, or hidden in a seed; `uv run python -m scripts.ci.e2e_shards` prints the shard map.

The `ci-infrastructure` domain is active now. Changes to the detector, runner, registry, workflow,
or its integration tests must run the real subprocess and quality-policy success and failure cases
in `tests/test_ci_runner.py` and `tests/integration/ci`. `CI / gate` requires the `heavy` and
`final-image` partitions to cover exactly the runnable domains, and rejects a skipped or failed
matrix, or a skipped or failed image build, whenever one of its domains was selected. Each matrix
runs at most eight domains in parallel, and the heavy and final-image domains share one
`py314-heavy` `uv` cache entry. Caches are restore-only outside trusted pushes to `main`, including
pull requests, forks, merge groups, releases, schedules, and manual runs.

Active domains run their registered functional, document-engine, storage, container, and final-image
suites as selected. The stable gate fails when a selected active domain is skipped or fails.
Release publication, SBOM attachment, provenance, and OIDC permissions are isolated in the release
workflow described in [releasing.md](releasing.md).

## Dependency changes

Use `uv add` to add a runtime dependency and `uv add --dev` to add a development dependency. Review
and commit both `pyproject.toml` and `uv.lock`. Do not edit resolved versions in `uv.lock` manually.

The PEP 517 backend is pinned in `build-system`, recorded in the `build` dependency group, and
constrained with its transitive dependencies in `tool.uv`. After changing any build dependency,
refresh the lock and regenerate the hash-checked build constraints:

```bash
uv lock
uv export --locked --only-group build --no-emit-project \
  --format requirements.txt --no-annotate --output-file build-constraints.txt
```

Build the source and wheel distributions in isolated build environments constrained by that file:

```bash
uv build --build-constraint build-constraints.txt --require-hashes
```

## External engines

The default local suite excludes tests marked for Pandoc, Mermaid/Chromium, LibreOffice, and
Podman. Install the locked engines and rootless Podman to run their integration suites and the
complete final-image tests. Tests that execute Podman carry `requires_podman`; tests that execute
the Docker CLI carry `requires_docker` and stay in the default suite. The runtime guard
`tests/container_runtime_guard.py`, registered by `tests/conftest.py`, audits process launches
during each test's setup and call phases. It fails a test that launches either runtime without its
marker before the process starts; `requires_postgres` and `requires_s3` also allow Docker for the
disposable service stack. Detection is deliberately conservative: a `podman` or `docker` shell word in the
executable, in any argument or in a shell command string counts as a launch, even inside quotes
or launcher operands. The guard is a developer safety net, not a security boundary, and its error
names the marker to add. A test that only passes a runtime name to another program uses the
reviewed `container_runtime_guard_exempt(reason="...")` marker instead. That marker affects only the
guard and never deselects the test. An unavailable
engine test is skipped only through its registered marker and must never be reported as passed.
Every test under `tests/` also carries one category marker: `unit`, `functional`, `integration` or
`e2e`. CI selects Python tests only by marker expression, so `tests/category_marker_guard.py`,
registered through `addopts` in `pyproject.toml`, reports each uncategorized test as a collection
error before any marker or shard deselection and then drops every collected test, so no test body
runs. A serial session exits with status 2, and a `pytest-xdist` session exits with status 1.

### Parallel light CI

`CI / light` runs formatting, lint, types, OpenAPI, public release alignment,
frontend and policy checks. The Python suite keeps the exact `unit or light_coverage`
selection but runs in two separate jobs. A stable SHA-256 of each pytest function identity (excluding generated parameter IDs)
assigns all its cases to exactly one partition; neither job installs document engines.
The marker also selects local SQLite, filesystem, loopback HTTP/TLS, and functional
boundary tests. A separate, always-run coverage job uses the pinned PostgreSQL and
RustFS services to run every PostgreSQL and S3 test (`tests/integration/postgres`,
`tests/integration/s3` and `tests/integration/test_local_test_services_lifecycle.py`, selected
by `requires_postgres or requires_s3`). This job runs for every pull request and is the only CI
job that runs those tests. Each light shard runs its partition on every runner core with
`-n auto --dist loadgroup` and has a 15-minute job bound; pytest-cov combines the
worker data on the shard controller, so each shard still uploads one raw coverage file.
The distributed coverage job stays serial: its PostgreSQL and S3 tests share one
`xdist_group`, so workers would not shorten it, and other distribution modes would
share the single provisioned database and bucket between workers. The normal local
test commands remain unchanged.

To reproduce a partition, use index `0` or `1` and a distinct coverage data file:

```bash
COVERAGE_FILE=.coverage.shard0 uv run pytest -m 'unit or light_coverage' \
  -n auto --dist loadgroup -p no:scripts.ci.pytest_branch_coverage \
  -p scripts.ci.light_sharding --light-shard-count=2 --light-shard-index=0 \
  --cov-fail-under=0 --cov-report=
```

The zero threshold applies only to incomplete partition data. `CI / Python coverage`
requires both successful partitions and the distributed coverage job. It checks
that each raw report contains executed branch-coverage data, then combines the
three reports from the same workflow run. It verifies that the combined data
contains every input's measured lines and arcs before applying the 90% total,
branch-only, and changed-line thresholds.
`CI / gate` requires rapid checks, both partitions, combined coverage, and all
selected heavy domains. Each producer uploads its report under a stable name and
replaces it when rerun. A partial rerun uses the report from each producer's latest
successful execution in that run. Coverage artifacts expire after one day. If a
required report has expired, rerun its producer or rerun all jobs.


The partition, distributed, and aggregation jobs restore the existing lock-keyed `uv` cache but
never save it. The trusted main light job populates it. The frontend restores only
`web/.next/cache`, keyed by the pinned Node version, dependency lock hash and commit,
with reuse restricted to the same runtime/dependency prefix. Only trusted main pushes
save that compiler cache. Existing pnpm and verified engine caches remain active.
No test result, coverage report, installed virtual environment or built release image
is substituted by these compiler/dependency caches.
