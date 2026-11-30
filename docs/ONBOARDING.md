# Developer onboarding

Use this guide to change the Python API or collector. The optional
[Search Lab](../search_lab/README.md) has its own interface and setup.
To try the API without installing development tools, run the
[live quick-start example](../README.md#run-a-live-search-with-epfl-rcp).
HTTP contracts belong in the [API guide](api-integration.md).
Infrastructure settings belong in
[deployment](DEPLOYMENT.md).

## Start locally

### Requirements and dependencies

Use these versions to match the checked-in development and CI configuration:

- Python **3.11**, selected by `.python-version` and tested in CI. The package
  requires Python 3.11 or later; newer versions are not currently tested in CI.
- uv **0.12.17**, also used in CI and the backend image.
- Docker with a **current Compose plugin (minimum 2.3.0)**, invoked as `docker compose`.
  Legacy `docker-compose` 1.x is not supported; see the
  [quick-start version checks](../README.md#quick-start) and
  [Linux plugin installation](https://docs.docker.com/compose/install/linux/).
- Node.js **22.12 or later within 22.x**, recommended for the optional Search Lab
  interface or collection browser service. CI uses Node.js 22; the lab's
  `search_lab/frontend/package.json` also declares other accepted Node.js versions.

Compose starts PostgreSQL **16**; a separate database installation is not needed.
Actual classifications need EPFL laboratory access and credentials
for all three configured RCP models. Use the keys provided through your laboratory
access. Unit tests use simulated providers and need no model credentials.

If uv is not installed, use the [official installation guide](https://docs.astral.sh/uv/getting-started/installation/).
For the version used by this project, on macOS or Linux:

```sh
curl -LsSf https://astral.sh/uv/0.12.17/install.sh | sh
```

Open a new terminal if needed, then check `uv --version`. Use uv for Python
dependencies in both the main application and the optional Search Lab. The local quick start uses uv for the Python API and Docker for PostgreSQL.

From the repository root:

```sh
uv sync --locked --extra dev
```

`pyproject.toml` and `uv.lock` own Python dependencies; each Node.js component has
its own `package.json` and `package-lock.json`. These files record library
versions, so they are not duplicated in this guide. Normal Python installs use
`--locked`; Node.js installs use `npm ci`. When changing a Python dependency, update
`pyproject.toml`, refresh the lock with `uv lock`, then sync and validate. Use
`uv lock --upgrade-package PACKAGE` only when deliberately upgrading that package.

### Local environment and startup

Use the same setup as the [live quick-start example](../README.md#run-a-live-search-with-epfl-rcp).

```sh
uv run --locked python scripts/setup_api.py
uv run --locked python scripts/api_client.py --query "malaria"
```

The private `.env.api` is the canonical local server configuration. The launcher
loads it as literal settings, never as executable shell code. It constructs the
host-side `DATABASE_URL` from its PostgreSQL settings, starts the existing Compose
database and runs Uvicorn on loopback with one worker and proxy headers disabled.
On macOS and Linux, if the configured local API is stopped, the query prompts for
the three RCP keys in the terminal and starts the API for that invocation. The
typed keys are only supplied to the API process. If an API is already running,
the client uses that API's credentials. Use `--latest` to retrieve saved progress
without entering keys again.
The client loads `.env.api-client`, containing only a base URL and local mode.
`.env.local` is not loaded by these scripts; manually exported settings should be
migrated deliberately. The optional laboratory has its own configuration.

To keep an API running across client invocations, fill in the three
`RCP_*_API_KEY` settings in `.env.api` and run `scripts/start_api.py`. For manual
Python startup, load the required environment and run from the root:

```sh
uv run --locked uvicorn app.main:app --app-dir backend \
  --host 127.0.0.1 --port 8001 --workers 1 --no-proxy-headers
```

Local requests need no token or session. They must come from loopback, use a
local hostname and satisfy the existing origin/forwarding-header checks.
All local searches share the `local-user` owner and its quotas.

`/health` is a liveness check. `/ready` also checks database, runtime and model
configuration. Neither endpoint proves provider access. A real search uses
provider/model quotas and can persist catalogue records.

### Existing installations

The API accepts `API_AUTH_MODE=local` or `public`. The Python client uses
`API_CLIENT_MODE` in `.env.api-client`. For local use, select `local` and preserve
the generated API address and database password. Public deployment
uses signed anonymous sessions and the exact website origin described in
[deployment](DEPLOYMENT.md).

The single schema baseline is version 1. It creates the complete database with
local/public search access modes directly. Repeated startup validates the schema
without rewriting owners or deleting records. Earlier pre-release schemas are
unsupported; startup does not convert or erase them.

An existing Docker-only API database uses a different volume from the native
local PostgreSQL setup. Starting the launcher does not transfer that data. Keep
the old volume and password and back up/restore deliberately before changing
installations. No setup script moves or deletes database volumes.

## Choose the owning module

| Change | Start here |
| --- | --- |
| Search admission and command replay | `backend/app/db/search/admission.py`, `backend/app/db/execution/commands.py` |
| Worker queue acquisition and lifecycle | `backend/app/db/search/jobs.py`, `backend/app/db/classification/jobs.py`, `backend/app/db/collection/jobs.py` |
| Atomic search, classification and collection completion | The corresponding `backend/app/db/<domain>/completion.py` |
| Reusable model votes and their history | `backend/app/db/classification/voting/` |
| Collection job reads and row conversion | `backend/app/db/collection/job_queries.py` |
| Trace recording, history and evidence filtering | `backend/app/db/collection/traces/` |
| Shared persisted owner ID validation | `backend/app/db/owner_ids.py` |
| Repository candidate size/count limits shared by workers, API schemas and classification | `collector/search/limits.py` |
| External candidate search, provider filtering and metadata normalization | `collector/search/` |
| DataCite requests, result mapping and metadata extraction | `collector/search/providers/datacite/client.py`, `collector/search/providers/datacite/mapping.py`, `collector/search/providers/datacite/metadata.py` |
| Shared page candidates, resolution/attempt evidence and callback contracts | `collector/collection/contracts.py` |
| Connector-normalized records and mapping to collection contracts | `collector/collection/records.py`, `collector/collection/record_mapping.py` |
| Shared collector data contracts | `collector/models.py` |
| Metadata provenance, DOI normalization and repository enrichment | `collector/metadata/provenance.py` |
| Shared page preparation/classification and resource-validation policy | `collector/collection/page_analysis.py`, `collector/collection/resources.py` |
| Record-platform connectors and selection | `collector/collection/connectors/`, `collector/collection/connectors/registry.py` |
| Connector metadata HTTP transport, evidence and retries | `collector/collection/connectors/http.py` |
| Public collection entry points | `collector/collection/service.py` |
| Single-record API, HTML and browser collection | `collector/collection/workflows/record.py` |
| Public page extraction and snapshot assembly | `collector/collection/extraction/extractor.py` |
| HTML page structure and bounded HTML-to-text parsing | `collector/collection/extraction/html.py`, `collector/parsing/html_text.py` |
| Selected JSON-LD fields and dataset metadata normalization | `collector/collection/extraction/json_ld.py`, `collector/metadata/dataset.py` |
| Dataset identity selection, resource discovery and extraction bounds | `collector/collection/extraction/graph.py`, `collector/collection/extraction/distributions.py`, `collector/parsing/limits.py` |
| Source identity from extracted evidence | `collector/collection/extraction/source_identity.py` |
| External repository candidate relevance: contracts, prompts, parsing and aggregation | `collector/classification/relevance/` |
| Dataset page eligibility during collection: contracts, prompts, parsing and aggregation | `collector/collection/eligibility/` |
| Candidate-to-classifier evidence and relevance service | `collector/classification/relevance/service.py` |
| Default relevance classifier construction | `collector/classification/relevance/factory.py` |
| Default collection eligibility classifier construction | `collector/collection/eligibility/factory.py` |
| Shared voter construction, readiness checks and ensemble voting | `collector/llm/voter_factory.py`, `collector/llm/voting.py` |
| Shared LLM classifier invocation and error handling | `collector/llm/classifier.py` |
| Shared LLM client and durable response checkpoints | `collector/llm/client.py`, `collector/llm/checkpoints.py` |
| Distribution access checks | `collector/collection/validation/distributions.py` |
| HTTP fetching and request deadlines | `collector/network/fetch.py`, `collector/network/transport.py` |
| Bounded public JSON fetching and effective document URLs | `collector/network/json.py` |
| DNS and shared public-address policy | `collector/network/resolver.py`, `collector/network/policy.py` |
| Catalogue aggregates and distribution evidence | `backend/app/db/catalog/datasets.py`, `backend/app/db/catalog/distributions.py` |
| Catalogue observations and full-text search | `backend/app/db/catalog/observations.py`, `backend/app/db/catalog/search.py` |
| Accepted-candidate collection reservation | `backend/app/db/collection/reservations.py`, `backend/app/db/classification/completion.py` |
| Search, classification and collection worker classes | `backend/app/workers/search/worker.py`, `backend/app/workers/classification/worker.py`, `backend/app/workers/collection/worker.py` |
| Worker contract, lifecycle, state and persisted inputs | `backend/app/workers/contracts.py`, `backend/app/workers/runtime.py`, `backend/app/workers/state.py`, `backend/app/workers/jobs.py` |
| Shared model-failure recovery | `backend/app/workers/failures.py` |
| Worker SQL recovery and thread bridges | `backend/app/workers/sql_retries.py`, `backend/app/workers/stores.py` |
| Authentication and visitor sessions | `backend/app/auth/security.py`, `backend/app/auth/sessions.py` |
| Quotas and work admission | `backend/app/policies/quotas.py`, `backend/app/db/execution/quotas.py` |
| API response mapping and validation by domain | `backend/app/api/presenters/`, `backend/app/api/schemas/` |

The [architecture guide](technical-design-document.md) explains module boundaries.
The [collection guide](reference/collection.md) owns extraction, validation, timeouts and
recovery rules. Keep that policy out of UI state management.

Implement SQL changes in the owning `backend/app/db/` module. Catalogue storage
is under `db/catalog/`, search sessions under `db/search/`, candidate analysis
under `db/classification/`, collection jobs under `db/collection/`, and
ownership/quotas/idempotency under `db/execution/`.
`jobs.py` reserves or transitions persisted tasks; `completion.py` commits their
results atomically. In `classification/voting/`, separate run preparation,
individual votes, history and shared state helpers. In `collection/traces/`, keep
reading, writing and pure filtering separate. See the
[DB file and function map](reference/database-refactor.md) for the full layout.
Import directly from these modules; the former `app.database` re-export facade
has been removed. `tests/helpers/database.py` is only a fixture convenience and
is never imported by the application.

Catalogue writes compose through the caller's connection: dataset metadata,
observations and distributions remain one aggregate. Collection completion saves
that aggregate and the job outcome in one transaction. Similarly, the helper in
`db/collection/reservations.py` reserves follow-up on the classification
transaction, so an accepted decision cannot commit without its associated result
or job. Keep these transaction boundaries when changing a single storage module.

Internal collection callers use `collector.collection.service`. The compatibility
module `collector.main` retains the four public collection/analysis entry points
and their three callable type aliases; it contains no collection implementation.
The shared network policy and its package initializer use only the standard
library, allowing container firewall entrypoints to import the address rules
before application dependencies are loaded.

`backend/app/api/router.py` registers the collector routes from `api/routes/`:
`searches.py`, `catalog.py` and `diagnostics.py`. `app.main.create_app()` separately
registers `api/routes/sessions.py` at `/session`. HTTP handlers belong in these
topic-specific route modules. `api/search_progress.py` provides the shared
owner-scoped progress read used by search replies and diagnostics; handlers do
not call another HTTP route to obtain a snapshot.

### Follow a search through the code

1. `backend/app/api/routes/searches.py` delegates admission to
   `backend/app/db/search/admission.py`, which records the command in PostgreSQL.
   `SearchWorker` in `backend/app/workers/search/worker.py` checks the saved catalogue,
   then discovers external candidates when needed; `ClassificationWorker` in
   `backend/app/workers/classification/worker.py` evaluates those candidates.
2. For an accepted candidate, `CollectionWorker` in
   `backend/app/workers/collection/worker.py` calls
   `collect_repository_candidate_with_report` in `collector/collection/service.py`, which
   delegates to the record workflow in `collector/collection/workflows/record.py`.
   This resolves one record's metadata and checks its resource links.
3. `backend/app/db/collection/completion.py` stores the collection results and
   accepted datasets in PostgreSQL. Clients read the saved progress and results.
4. `backend/app/api/search_progress.py` loads the owner-scoped snapshot and calls
   `api/presenters/search.py` to build the response and calculate its overall
   processing status and conclusion. Presenters for classification, collection and
   catalogue data live alongside it; the matching request and response models live
   in `api/schemas/`. Import from the owning domain module in each package.

Name API schemas by their HTTP role: `Request` for a client payload, `Response`
for a complete endpoint response, and `View` for a public nested object. Do not
add a `Collector` prefix. For example, use `SearchCreateRequest`,
`SearchSubmissionResponse` and `RepositoryCandidateView`; see the
[architecture guide](technical-design-document.md#dependency-boundary-for-the-private-web-interface)
for the model boundary.

Use `get_*` for GET handlers in `api/routes/`, such as `get_latest_search()` and
`get_search_progress()`. Presenters use `build_*_view()` or `build_*_response()`
when constructing API models. Keep calculations and filtering explicit:
`summarize_search()` derives the conclusion, while `_sanitize_ensemble_failures()`
replaces internal model failure details with public diagnostics.

Collection resolves individual repository candidates through
`collect_repository_candidate_with_report()` and `workflows/record.py`. The retired
source-discovery/adapters path has no public creation entry point. Historical
`source` jobs remain readable but fail as unsupported if a worker claims them;
they never invoke models or record collection. PostgreSQL history is not deleted.

### Change a worker

`lifecycle.py` constructs the three worker instances and passes each to
`runtime.persisted_workers` with its concurrency setting. Their shared structural
`Worker` protocol requires `name`, `claim`, `execute` and `recover`; each class
keeps its domain execution steps and delegates claims and guarded writes to its
existing `app.db` functions. Keep configured dependencies on the instance and
job-specific state in `execute` locals so concurrent consumers remain independent.

Classification and collection delegate model retry and terminal failure handling
to `FailureHandler`. This includes retaining model diagnostics while a repairable
SQL failure delays retry scheduling. Search keeps its quota and discovery-origin
handling. Keep blocking work in the executor with its copied execution context;
vote and trace writes use the shared bridge in `workers/stores.py`.

Tests can inject worker dependencies through constructor arguments. Default
dependencies are resolved at construction, so construct the worker after applying
patches to those defaults. The runtime's acquisition, bounded shutdown and fencing
tests remain relevant when changing a worker's implementation.

## Validation

Shared pytest fixtures belong in `tests/fixtures.py`, registered by the root
`conftest.py`; reusable builders and
simulated provider responses belong in `tests/helpers/`. Import those helpers
directly instead of importing from another `test_*.py` module.

Tests are grouped by responsibility under `tests/api/`, `tests/db/`,
`tests/workers/`, `tests/collector/`, `tests/infrastructure/`, `tests/scripts/`
and `tests/workflows/`. The [test directory guide](../tests/README.md) describes
where new tests belong and how to run a selected domain. Use
`helpers.paths.PROJECT_ROOT` and `helpers.paths.FIXTURES_ROOT` for shared paths.

From the repository root, after installing development dependencies:

```sh
.venv/bin/ruff check .
.venv/bin/ruff format --check .
.venv/bin/pytest tests --ignore=tests/packaging --ignore=tests/e2e
.venv/bin/pytest search_lab/tests
git diff --check
```

Install the Git hooks once per checkout to run both Ruff checks on staged Python
files before each commit.

```sh
uv tool install 'pre-commit>=4.4.0'
pre-commit install
pre-commit run --all-files
```

The hooks use the Ruff version in `uv.lock` and report formatting changes needed.
Run `.venv/bin/ruff format path/to/file.py` to apply them before staging the file.

### Disposable PostgreSQL for integration tests

Use a separate test database, never the application database. One local option:

```sh
docker run --name global-health-test-db --rm -d \
  -e POSTGRES_DB=global_health_test -e POSTGRES_USER=global_health_test \
  -e POSTGRES_PASSWORD=local-test-only \
  -p 127.0.0.1:55432:5432 postgres:16
docker exec global-health-test-db pg_isready -U global_health_test -d global_health_test
export TEST_DATABASE_URL="postgresql://global_health_test:local-test-only@127.0.0.1:55432/global_health_test"
.venv/bin/pytest tests --ignore=tests/packaging --ignore=tests/e2e
.venv/bin/pytest search_lab/tests
```

Wait until `pg_isready` reports that it accepts connections before running tests.
Fixtures create and drop isolated schemas. Database tests skip without
`TEST_DATABASE_URL`; an unreachable configured database fails the suite.
When finished, run `docker stop global-health-test-db` and
`unset TEST_DATABASE_URL`. This disposable container and its anonymous data volume
are removed when it stops; no application volume is reused.

### Checks for the changed component

| Change | Validation |
| --- | --- |
| Public API contract | `tests/api/test_standalone_api_contract.py`, `tests/api/test_search_command_routes.py` |
| Backend packaging, standalone startup or runtime dependencies | `.venv/bin/pytest --noconftest tests/packaging -ra`, with Docker and package-index access |
| End-to-end HTTP search workflows | `.venv/bin/pytest --confcutdir=tests/e2e tests/e2e -ra`, with Docker for disposable PostgreSQL |
| Ownership, errors or recovery | `tests/workflows/test_standalone_api_failures.py`, relevant worker/database tests |
| Process startup/restart | `tests/workflows/test_standalone_api_runtime.py`, with the disposable test database |
| Connector | Its contract fixtures; see [connector development](reference/collection-connectors.md#adding-a-connector) |
| Browser session or CORS contract | `tests/api/test_visitor_sessions.py`, `tests/api/test_security.py`, `tests/api/test_api_cors.py`, `tests/api/test_cors_headers.py` |
| Browser collection service | `npm --prefix browser ci`, then `npm --prefix browser test` |
| Laboratory | [Its own test instructions](../search_lab/README.md#test-and-remove) |

The [CI workflow](../.github/workflows/ci.yml) defines Python/PostgreSQL,
Search Lab interface, collection browser, firewall and proxy checks. Some
infrastructure or throughput checks are opt-in locally. Report skipped checks
and the tested revision; simulated providers do not prove that real models or a
deployment work. Validate real browser integration separately when connecting a
client; the [visitor session contract](reference/anonymous-visitor-sessions.md)
defines cookie and origin requirements.

## Troubleshooting

| Symptom | Check |
| --- | --- |
| Port 8001 occupied | Stop your old API in its terminal before starting a replacement |
| `/ready` returns 503 | Database, single-instance ownership, worker state and all three model settings |
| Every classification fails | Each `RCP_*_API_KEY` and its model access; voters do not fall back to another key |
| Search submission returns 429 | Honor `Retry-After`; keep the key for the same intended command |
| Old results after identity changes | Session cancellation and request generations |
| Schema validation fails | Follow [schema operations](DEPLOYMENT.md#schema-validation-and-retired-source-administration); do not erase data to bypass it |

Use [API response rules](api-integration.md#response-handling-for-an-independent-interface)
and [pipeline diagnostics](reference/pipeline-outcomes.md) to locate a failure.
Never include credentials, raw pages or private cookies in a shared report.

## Before submitting a change

- Keep provider behavior in providers/connectors; preserve bounded reads,
  dataset identity, TLS and destination checks.
- Keep external calls outside transactions; preserve owner filters, atomic
  admission, idempotency, durable votes and stale-write guards.
- Validate the changed component and describe skipped/limited checks.
- Update the guide that owns the changed contract and link to it elsewhere.
- Review the selected diff for local configuration/generated evidence. The
  laboratory stays optional.

## Public and private components

The published repository includes the core API, collector, collection browser
service and [Search Lab](../search_lab/README.md). The main web interface and its
extra API handlers are maintained locally in the Git-ignored `interface_web/`
directory. Installation, tests and CI must work without that directory.

Shared database/provider fixtures are registered by the root `conftest.py` from
`tests/fixtures.py`. Run
`.venv/bin/pytest tests search_lab/tests --ignore=tests/packaging --ignore=tests/e2e` for the public
Python suites, and run the isolated installation/startup checks separately as shown above.
The private web interface keeps its own tests and instructions.
