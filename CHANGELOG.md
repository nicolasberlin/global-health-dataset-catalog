# Changelog

## [v0.2.0](https://github.com/nicolasberlin/global-health-dataset-catalog/releases/tag/v0.2.0) (2026-11-30)

Changes since the initial catalogue snapshot.
[Compare with `v0.1.0-no-collector`](https://github.com/nicolasberlin/global-health-dataset-catalog/compare/v0.1.0-no-collector...v0.2.0)

### Added

- Asynchronous dataset search through `POST /collector/searches`. Clients submit
  with an idempotency key and can retrieve saved progress, diagnostics and
  catalogue results. [API integration](docs/api-integration.md)
- Local-first discovery with DataCite and relevance and eligibility checks by
  three EPFL RCP models. Record collection uses repository APIs, HTML and an
  optional browser fallback, with bounded file access and format checks.
  [Collection](docs/reference/collection.md)
- A standalone Python client and separate local and public access modes.
  Public deployments use signed anonymous sessions and apply workload limits.
  [Quick start](README.md#quick-start) · [Public sessions](docs/reference/anonymous-visitor-sessions.md)
- Search Lab for inspecting saved search and collection evidence, and a simulated
  end-to-end test that exercises the API and PostgreSQL without provider keys.
  [Search Lab](search_lab/README.md) · [End-to-end tests](tests/README.md#end-to-end-tests)

### Changed

- The backend requires Python 3.11 or newer and PostgreSQL. The supplied local
  setup starts PostgreSQL 16 with Docker Compose. Startup uses the version 1
  PostgreSQL schema. Moving data from SQLite or an earlier prerelease schema
  requires separate migration work. [Existing installations](docs/ONBOARDING.md#existing-installations)
- Queued work, committed model votes and saved datasets survive restarts. The API
  records a running search interrupted by restart as `processing_interrupted`
  and keeps its saved progress available. [Restart behavior](docs/api-integration.md#restart-and-compatibility)

### Removed

- Retired the legacy `/sources` API and bundled catalogue frontend. Integrations
  use the `/collector` routes, and the main web interface is maintained separately.
- Retired whole-source collection. The current pipeline collects individual
  records from eligible search results.

## [v0.1.0-no-collector](https://github.com/nicolasberlin/global-health-dataset-catalog/tree/v0.1.0-no-collector) (2026-08-15)

Initial tagged snapshot. A React interface and FastAPI backed by SQLite managed
themed links to official dataset pages through `/sources`. The catalogue supported
manually adding links. Automated discovery and collection came later.
