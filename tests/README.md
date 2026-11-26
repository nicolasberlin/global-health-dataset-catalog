# Python tests

Tests are grouped by the behavior they verify. Using PostgreSQL does not by
itself make a test a database test: worker recovery belongs in `workers/`, while
the atomic storage operation it relies on belongs in `db/`.

| Directory | Responsibility |
| --- | --- |
| `api/` | HTTP routes, public contracts, authentication, sessions, middleware and application lifecycle |
| `db/` | PostgreSQL schema, transactions, catalogue, queues, ownership, history and retention |
| `workers/` | Discovery orchestration, worker execution, cancellation, retries and persistence bridges |
| `collector/search/` | Repository discovery and provider metadata |
| `collector/classification/` | Repository relevance, page eligibility and classifier factories |
| `collector/llm/` | Provider HTTP contracts, controlled errors and shared voting |
| `collector/collection/` | Record workflows, connectors, fallbacks and collection budgets |
| `collector/extraction/` | HTML/JSON-LD parsing, graph extraction and parsing limits |
| `collector/validation/` | Resource probes, bounded samples and format/access evidence |
| `collector/network/` | HTTP transport, DNS, deadlines, cancellation and URL policy |
| `infrastructure/` | Container startup, browser proxy, firewall and Traefik |
| `packaging/` | Real wheel construction, isolated installation and HTTP startup without optional tools |
| `e2e/` | Complete HTTP search workflows using the real server, workers and PostgreSQL |
| `scripts/` | Python API client, local configuration and startup commands |
| `workflows/` | Scenarios that verify the combined behavior of API, workers, collection and storage |

Use `workflows/` when the assertion concerns a complete scenario, such as a
search surviving a process restart. A test importing several components can
still belong to one domain. Keep regression tests with that domain and name
them after the behavior they protect.

Shared pytest fixtures live in `fixtures.py`, registered by the repository's
root `conftest.py`. Reusable builders and transport simulations live in
`helpers/`; import them directly instead of importing another test module.
Static JSON and HTML samples live in `fixtures/`.

Use `helpers.paths.PROJECT_ROOT` and `helpers.paths.FIXTURES_ROOT` for paths that
must remain valid when a test module moves. The real-server harness lives in
`helpers/api_verification_harness.py` and is loaded only by workflow tests.
Domain directories are Python packages so repeated test basenames remain
independently collectible and do not shadow production modules.

## Run tests

From the repository root, after installing development dependencies:

```sh
.venv/bin/pytest --ignore=tests/packaging --ignore=tests/e2e
.venv/bin/pytest tests/api
.venv/bin/pytest tests/db
.venv/bin/pytest tests/collector/network
.venv/bin/pytest tests/workflows
```

The default command also collects `search_lab/tests/`. The laboratory tests,
`search_lab/frontend/src/lab.test.jsx` and `browser/tests/` stay beside their
respective components. See the [validation guide](../docs/ONBOARDING.md#validation)
for PostgreSQL setup and the browser/frontend commands.

Packaging and HTTP workflow tests run in the dedicated backend CI job. Run them
with Docker started and development dependencies installed:

```sh
.venv/bin/pytest --noconftest tests/packaging -ra
.venv/bin/pytest --confcutdir=tests/e2e tests/e2e -ra
```

The two packaging contracts build a real wheel without `interface_web`, frontend
or Search Lab sources, then install it and its declared dependencies in a fresh
container. Only the wheel is mounted there. These tests require access to the
Python image and package index:

- `test_backend_installation.py` verifies wheel construction, installation and import.
- `test_backend_startup.py` starts actual Uvicorn against disposable PostgreSQL 16,
  running real migrations, application ownership and workers. It requires `/health`
  and `/ready` to return 200 repeatedly over three seconds. Its model settings use
  synthetic credentials because startup/readiness makes no model requests.

The E2E suite runs directly from the checkout, using the current Python environment.
It does not build or install a wheel or assert that optional client components are
absent. Docker supplies a fresh PostgreSQL database for each scenario, exposed on
an automatically assigned loopback port. A fixture starts Uvicorn in a local Python
process with scenario-specific files and an automatically assigned API port. The
pytest `client` fixture uses a real HTTPX client to talk to that server and closes
each connection after its response. GET requests observe processing status;
the client never schedules classification or collection itself.
Neither an application database nor a persistent volume is reused; `TEST_DATABASE_URL`
is not needed.

`e2e/test_search_workflow.py` covers success, irrelevant candidates, a minority
relevance vote, ineligible pages, a missing CSV (404), and three candidates with
two saved datasets. FastAPI's
lifespan, the three workers, classification, extraction, validation and persistence
are real. Only external HTTP responses are controlled: DataCite discovery, model
votes, HTML/JSON-LD pages, and CSV HEAD and bounded GET responses. URL, method,
parameters, model identity and evidence are checked. An expected HTTP 404 is
simulated as an HTTP error and retains an `incomplete` outcome.

The test polls the returned progress URL until `polling_required` is false, then
asserts the candidate count and individual classification decisions before
checking the final outcome and retrieving datasets through the catalogue GET.
Its wait does not depend on expected candidates appearing: a completed search
with missing candidates fails directly with the actual and expected counts.
Read-only database checks verify persistence afterward, and diagnostics expose
saved votes and resource checks. Zero-result cases verify both the
empty database and the catalogue response for an absent ID. The external request
journal rejects unexpected, missing or duplicate calls per candidate and model,
including errors handled by workers, without imposing thread execution order.
A server-side Python audit hook rejects uncontrolled socket connections and DNS
lookups outside the test database/server addresses. DNS/TLS and real provider
availability are outside the controlled external-response contract.

| Search workflow case | Final outcome | Saved datasets | Expected external calls |
| --- | --- | --- | --- |
| `success` | `results` | 1 | 10 |
| `not_relevant` | `empty` | 0 | 4 |
| `minority_vote` | `empty` | 0 | 4 |
| `not_eligible` | `empty` | 0 | 8 |
| `csv_404` | `incomplete` | 0 | 9 |
| `multiple_candidates` | `results` | 2 | 22 |

In `minority_vote`, DeepSeek returns `relevant`, while Gemma and Apertus return
`not_relevant`. The candidate must be rejected with exactly one accepted vote,
no collection job and no saved dataset. Fixtures verify each model's individual
vote as well as the aggregate decision. Controlled downstream responses are
available to expose an erroneous acceptance; correct execution must not request
them, and the request journal verifies their absence.

For packaging, `--noconftest` avoids loading shared source-based application fixtures.
For E2E, `--confcutdir=tests/e2e` excludes the parent conftest while allowing the
local `conftest.py` to supply disposable PostgreSQL. Do not use `--noconftest`
for E2E: it would disable that fixture. Both suites fail rather than skip if their
required services, processes or HTTP assertions fail. Exclude `tests/packaging`
and `tests/e2e` when running the ordinary Python/PostgreSQL suites without these
Docker-dependent checks.

```text
e2e/
├── test_search_workflow.py  # Parametrized pytest entry point
├── scenarios.py             # Controlled inputs and expected outcomes
├── conftest.py              # Scenario, PostgreSQL, server and client fixtures
└── support/
    ├── server.py            # Real application with external response transports
    ├── client.py            # HTTP helpers, journal and detailed workflow assertions
    └── runner.py            # Process environment, logs and lifecycle
```

The packaging and E2E suites share `tests/helpers/postgres.py` for PostgreSQL
startup and cleanup. E2E has no dependency on packaging helpers.

The test itself submits a search, waits for real worker completion, retrieves the
catalogue, and asserts the exact scenario outcome and dataset titles. Detailed
candidate, voting, validation, diagnostic and persistence checks remain in
`support/client.py`. The `mock_external_services` fixture configures responses for
the server process and verifies its request journal, including after shutdown;
it does not replace any worker or application lifecycle operation.

PostgreSQL tests use a disposable database configured with `TEST_DATABASE_URL`
and isolated schemas. They skip when it is absent and fail if a configured
database cannot be reached. Container and proxy checks are opt-in locally:

```sh
EGRESS_TEST_IMAGE=global-health-ci:egress \
  .venv/bin/pytest tests/infrastructure/test_container_egress.py
TRAEFIK_TEST_IMAGE=traefik:v3.7.5 \
  .venv/bin/pytest tests/infrastructure/test_traefik_rate_limits.py
```

The [CI workflow](../.github/workflows/ci.yml) runs Python/PostgreSQL and the
separate packaging, browser, frontend, firewall and proxy checks. Report skipped checks
when describing validation; test collection alone does not establish that the
integration scenarios passed.
