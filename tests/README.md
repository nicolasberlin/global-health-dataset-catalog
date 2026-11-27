# Tests

The test suite verifies the API, dataset discovery, classification,
collection, persistence, worker recovery, packaging and infrastructure.
Tests are organized by the behavior they verify rather than
by their technical dependencies.

## Running tests

### Prerequisites

- Python 3.11, the version used in CI
- uv
- PostgreSQL for database integration tests
- Docker for end-to-end, packaging and opt-in infrastructure tests

Install development dependencies from the repository root.

```sh
uv sync --locked --extra dev
```

PostgreSQL integration tests use `TEST_DATABASE_URL` to connect to a disposable
test database. The database user needs permission to create isolated schemas.
Tests that require this variable are skipped when it is unset and fail if the
configured database is unreachable. Follow the [disposable PostgreSQL setup
guide](../docs/ONBOARDING.md#disposable-postgresql-for-integration-tests).

### Python tests

```sh
.venv/bin/pytest tests --ignore=tests/packaging --ignore=tests/e2e -ra
```

To run a specific test domain, use its directory.

```sh
.venv/bin/pytest tests/api -ra
.venv/bin/pytest tests/db -ra
.venv/bin/pytest tests/workers -ra
```

## Test organization

| Directory | Responsibility |
| --- | --- |
| `api/` | HTTP contracts, authentication, sessions, middleware and application lifecycle |
| `db/` | PostgreSQL schema, transactions, queues and catalogue persistence |
| `workers/` | Worker execution, cancellation, retries and recovery |
| `collector/search/` | Repository discovery and provider metadata |
| `collector/classification/` | Relevance and eligibility classification |
| `collector/llm/` | LLM provider contracts, errors and voting |
| `collector/collection/` | Collection workflows, connectors and fallbacks |
| `collector/extraction/` | HTML and JSON-LD parsing |
| `collector/validation/` | Resource accessibility and format validation |
| `collector/network/` | HTTP transport, DNS and URL policies |
| `workflows/` | Cross-component behavior and recovery scenarios |
| `e2e/` | End-to-end HTTP search workflows |
| `packaging/` | Backend installation and standalone startup |
| `infrastructure/` | Container startup, browser proxy, firewall and Traefik |
| `scripts/` | API client, configuration and startup commands |

## End-to-end tests

```sh
.venv/bin/pytest --confcutdir=tests/e2e tests/e2e -ra
```

Each scenario starts Uvicorn from the checkout and a disposable `postgres:16`
container on automatically assigned loopback ports. The E2E fixtures supply the
database URL, so you can leave `TEST_DATABASE_URL` unset. `--confcutdir=tests/e2e`
loads those fixtures while excluding the root `conftest.py`. Use
`-k minority_vote` to select a scenario and `-s` to show the external request
journal.

The tests submit a search through HTTP, poll for worker completion and retrieve
the results through the catalogue API. They exercise the real API, workers,
classification, extraction, resource validation and database persistence.
DataCite responses, model votes, dataset pages and resource responses are
simulated.

| Scenario | Expected behavior | Search outcome | Saved datasets |
| --- | --- | --- | ---: |
| `success` | A relevant, eligible dataset with an accessible CSV is saved | `results` | 1 |
| `not_relevant` | The candidate is rejected during relevance screening | `empty` | 0 |
| `minority_vote` | One positive vote out of three leaves the candidate rejected | `empty` | 0 |
| `not_eligible` | The candidate is relevant and its page is rejected during collection | `empty` | 0 |
| `csv_404` | The resource check encounters a CSV HTTP 404 | `incomplete` | 0 |
| `multiple_candidates` | Two datasets are saved from three discovered candidates | `results` | 2 |

Assertions cover progress, catalogue and diagnostics responses, classification
decisions, individual votes, resource validation and read-only checks of
database persistence. The request journal detects unexpected, missing and
duplicate calls regardless of worker execution order. A Python audit hook in
the Uvicorn process blocks socket connections and DNS lookups outside the
test's allowlists.
See the [test entry point](e2e/test_search_workflow.py) and
[scenario definitions](e2e/scenarios.py).

These tests verify workflow correctness under controlled external
responses. They do not evaluate model accuracy or external
provider availability.

## Packaging tests

```sh
.venv/bin/pytest --noconftest tests/packaging -ra
```

Run these checks from a Git checkout with Git and Docker available. Docker
needs access to the test temporary directories, the required container images
and the Python package index. `--noconftest` bypasses the shared source-based
application fixtures.

The tests build a backend wheel in one container and install it with its
declared dependencies in a fresh container. The checks verify API import,
startup against disposable PostgreSQL 16 and sustained HTTP 200 responses
from `/health` and `/ready`.

## Infrastructure tests

The Docker firewall test uses an IPv6-enabled bridge network and requires
outbound DNS and HTTPS. Build the test image before running it.

```sh
docker build -f backend/Dockerfile -t global-health-ci:egress .
EGRESS_TEST_IMAGE=global-health-ci:egress \
  .venv/bin/pytest tests/infrastructure/test_container_egress.py -ra
```

The Traefik tests also require Docker Compose. Set `TRAEFIK_LOAD_BENCHMARK=1`
to include the optional throughput benchmark.

```sh
TRAEFIK_TEST_IMAGE=traefik:v3.7.5 \
  .venv/bin/pytest tests/infrastructure/test_traefik_rate_limits.py -ra
```

## Adding tests

Place tests in the directory responsible for the behavior being verified.
For example, worker recovery belongs in `workers/`, while the atomic database
operation supporting that recovery belongs in `db/`. Use `workflows/` for
scenarios that verify combined behavior, such as a search surviving a process
restart.

The root `conftest.py` registers the shared pytest fixtures in `fixtures.py`.
Static JSON and HTML samples live in `fixtures/`. Import reusable builders and
transport simulations from `helpers/`. Use `helpers.paths.PROJECT_ROOT` and
`helpers.paths.FIXTURES_ROOT` for paths that need to work when test files move.

## Continuous integration

The [CI workflow](../.github/workflows/ci.yml) runs Python and PostgreSQL
tests, packaging, E2E, browser checks, and the Docker firewall and Traefik
tests. The browser commands are in the [validation
guide](../docs/ONBOARDING.md#validation).

Report skipped tests when presenting validation results.
