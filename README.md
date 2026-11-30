# Global Health Dataset Catalog

Global Health Dataset Catalog helps researchers find datasets for global health
studies and gives developers an API for integrating dataset discovery into other
tools. The FastAPI service checks its PostgreSQL catalogue first, then searches
external repositories when needed. It classifies candidates in the background and
records their **metadata, source links and resource checks**.

## Quick start

On macOS or Linux, install Python 3.11+, [uv](https://docs.astral.sh/uv/getting-started/installation/)
and Docker. Start Docker and clone the repository.

```sh
git clone https://github.com/nicolasberlin/global-health-dataset-catalog.git
cd global-health-dataset-catalog
```

### Run the simulated end-to-end test

Run the `success` scenario from the repository root. It starts the local API and
a disposable PostgreSQL 16 container, then submits `malaria` over HTTP. The
scenario simulates responses from DataCite, the model service and a data
repository with a sample CSV. It requires no credentials or application configuration.

```sh
uv run --locked --python 3.11 --extra dev pytest --confcutdir=tests/e2e \
  'tests/e2e/test_search_workflow.py::test_search_end_to_end[success]'
```

Expect `1 passed`. The test verifies that the search finishes with outcome
`results`, the catalogue contains exactly one record titled **Malaria surveillance
dataset**, and its CSV is available. The test removes the container and its
database when it finishes.
See the [end-to-end test guide](tests/README.md#end-to-end-tests) for more scenarios.

### Run a live search with EPFL RCP

The Python API runs locally with PostgreSQL in Docker. This example requires
Docker Compose 2.3.0+ and credentials for all three configured EPFL RCP models.
The local API accepts requests without an API access token.

```sh
uv sync --locked --python 3.11
uv run --locked python scripts/setup_api.py
```

The helper generates a PostgreSQL password and a local client configuration.
Rerunning it preserves existing files and secrets.

Run the search in your terminal.

```sh
uv run --locked python scripts/api_client.py --query "pneumonia"
```

When the configured local API address is free, the client prompts for the three
RCP model keys with input hidden. It starts PostgreSQL and one local API process,
passes the keys to that process in memory, then submits and tracks the search.
The client writes the report to `research/api/outputs/search-report.json`. Real
searches consume model/provider quotas.

All local searches belong to `local-user`. If submission acceptance is unknown
after a connection failure, repeat the same `--query`: the client reuses its
saved idempotency key automatically. After acceptance, retrieve the most recent
search without submitting another query:

```sh
uv run --locked python scripts/api_client.py --latest
```

Only `--query`, `--latest` and optional `--timeout SECONDS` are exposed. The client
waits up to 15 minutes by default, checks progress every 3 seconds and uses a
30-second deadline per HTTP request. A client-started API shuts down when the
command exits, including after a timeout or Ctrl+C. PostgreSQL and saved progress
remain available. `--latest` reads that progress without asking for keys. It
always refers to the most recent search and does not restart failures.
If an API is already running at the configured address, the client connects to it
and uses its existing model configuration. Work on that separately started API
can continue after the client exits.
The default setup uses port `8001` without writing `API_PORT` or `API_BASE_URL`
into the local configuration files. These overrides are only needed for a
custom address. Connection settings live in `.env.api-client`: `API_BASE_URL`, `API_CLIENT_MODE`
(default `local`) and, for public sessions, `API_PUBLIC_ORIGIN`. The file and
session/report paths are loaded automatically. See the
[client guide](docs/api-integration.md#python-client-without-the-interface).

## Data and external services

- **Discovery.** When the API searches outside the catalogue, it sends the search
  terms to the public DataCite API, which requires no key. DataCite publishes its
  DOI metadata under CC0. The data linked by a record follow the original
  repository's access conditions and license. Check the source record before
  using or redistributing its data. [DataCite metadata policy](https://support.datacite.org/docs/harvesting-datacite-doi-metadata)
- **Collection.** The collector reads repository metadata and can sample resources
  to check access and file format. It saves descriptions, links and validation
  results in PostgreSQL. Dataset files stay with their source repositories.
  [Supported repository platforms](docs/reference/collection-connectors.md)
- **Classification.** EPFL RCP hosts the models. It receives search terms and
  candidate metadata for relevance checks and bounded excerpts of repository pages,
  metadata and resource links for eligibility checks. For live searches, request
  credentials for all three configured models through the RCP Portal, which is
  accessible from the EPFL network or VPN. The simulated test uses included
  fixtures. [EPFL RCP access](https://www.epfl.ch/research/facilities/rcp/ai-inference-as-a-service/)

| Default hosted model | API key setting | Published weights license |
| --- | --- | --- |
| `deepseek-ai/DeepSeek-V4-Flash-0731` | `RCP_DEEPSEEK_API_KEY` | [MIT](https://huggingface.co/deepseek-ai/DeepSeek-V4-Flash-0731#license) |
| `EPFLiGHT/Gemma-3-27B-MeditronFO` | `RCP_GEMMA_MEDITRON_API_KEY` | [Gemma terms](https://huggingface.co/EPFLiGHT/Gemma-3-27B-MeditronFO) |
| `EPFLiGHT/Apertus-70B-MeditronFO` | `RCP_APERTUS_MEDITRON_API_KEY` | [Apache 2.0](https://huggingface.co/EPFLiGHT/Apertus-70B-MeditronFO) |

The weights licenses listed above apply to the published models. Use of the
hosted inference service is governed by EPFL RCP access and usage terms.

Search terms are saved in PostgreSQL. Keep patient information, personal
identifiers and confidential material out of queries. Keep credentials, clinical
or restricted data, and private search reports out of Git. The client reports and
session files are ignored by default. [Research reports](research/README.md)

## Access and deployment

| Configuration | Purpose |
| --- | --- |
| `local` (default) | Personal instance on loopback; no credentials sent to the API |
| `public` | Anonymous visitors identified by signed cookies, with IP and workload limits |

Public visitors use anonymous sessions and do not need accounts.
Use [anonymous sessions](docs/reference/anonymous-visitor-sessions.md) and review
[deployment](docs/DEPLOYMENT.md) before exposing an instance.

| Compose file | Purpose |
| --- | --- |
| `docker-compose.local.yml` | Local PostgreSQL, used by `scripts/start_api.py` |
| `docker-compose.api.yml` | Public-session API and PostgreSQL; requires public-session configuration |
| `docker-compose.yml` | Public-session API behind the existing internal Traefik deployment |

The public container templates are not the local quick start. Container traffic
may reach the API through a bridge address rather than loopback; do not weaken
local address checks to accommodate it. Internet deployment requires HTTPS,
a stable signing secret, trusted proxy configuration and traffic limits.
`.env.public.example` lists public configuration and quota settings.

## Stop, resume and troubleshoot

Ctrl+C stops the Python API. PostgreSQL remains running. To stop it without
removing data:

```sh
docker compose --env-file .env.api -f docker-compose.local.yml stop postgres
```

Run `scripts/api_client.py --latest` to inspect saved progress. To run the API
independently of the client, configure the three `RCP_*_API_KEY` settings in
`.env.api` and run `scripts/start_api.py`. Do not remove database volumes unless
you explicitly intend to delete their contents.

| Problem | Action |
| --- | --- |
| Docker unavailable | Start Docker; inspect `docker compose --env-file .env.api -f docker-compose.local.yml logs postgres` |
| Port occupied | For a new setup, use `scripts/setup_api.py --port 8002`; preserve the existing PostgreSQL port and volume |
| Model/readiness failure | Check all three provider keys; readiness validates configuration, not provider availability |
| Existing database authentication failure | Preserve the password used to initialize its volume; generating another password does not change PostgreSQL |

The native local process keeps the application destination checks, but does not
use the container's kernel egress firewall. The public container runtime retains
that firewall and privilege drop.

## Next steps

You only need the quick start above to try the API. Choose another guide when
you need to integrate, change or deploy it:

| Guide | Use it to |
| --- | --- |
| [API integration](docs/api-integration.md) | Build your own client: commands, progress, authentication, results and retries |
| [Developer onboarding](docs/ONBOARDING.md) | Run Python outside Docker, change code and run tests |
| [Architecture](docs/technical-design-document.md) | Understand modules, persistence, collection and safety constraints |
| [Python function index](docs/reference/python-function-index.md) | Find function and method signatures, with links to their source code |
| [Deployment](docs/DEPLOYMENT.md) | Configure a server, proxy, database operations and maintenance |
| [Changelog](CHANGELOG.md) | Review version history and compatibility changes |

The optional [Search Lab](search_lab/README.md) has its own interface and private
observations; it is independent of the API quick start. [Research files](research/README.md)
explain generated reports and how to interpret diagnostic evidence.

## Separately maintained web interface

The main frontend and its additional API routes, storage helpers and tests live
locally in `interface_web/`. That whole directory is excluded from Git and the
backend image; it is not part of this public repository. The core API and Python
client do not depend on it. Search Lab remains versioned in `search_lab/`.

## Project layout

```text
backend/app/       FastAPI application, SQL storage and background workers
  api/             HTTP routes, request/response models and presentation
  auth/            Local access and anonymous public sessions
  policies/        Shared quota and retry rules
  workers/         Background execution and persistence bridges
  db/              Catalogue, search, classification, collection and execution storage
    catalog/       Dataset aggregates, distributions, observations and full-text search
collector/         Repository discovery, classification and bounded validation
  models.py        Shared immutable collector data contracts
  metadata/        Dataset normalization, provenance and repository enrichment
  parsing/         Shared HTML text parsing, evidence limits and controlled errors
  collection/      Individual-record collection workflows and connectors
    page_analysis.py  Page preparation, resource filtering and eligibility classification
    extraction/    HTML/JSON-LD dataset evidence, resource discovery and source identity
    validation/    Bounded HTTP probes, access checks and sampled format validation
  network/         HTTP fetching, transport, DNS and public-address policy
  main.py          Compatibility imports for public collection entry points
browser/           Isolated browser service for collection fallback
deploy/            Example Traefik proxy configuration
scripts/           Local API configuration helper and HTTP client
tests/             Python unit and integration tests grouped by responsibility
docs/              Integration, development, architecture and deployment guides
research/          Private generated API reports and diagnostic-reading guide
search_lab/        Optional laboratory with its own small interface and local data
```

## Intended use and limitations

Use the catalogue to shortlist datasets and inspect their source records before
using them in research. Verify provenance, scientific suitability and permissions
at the source. Keep the catalogue out of patient-specific diagnosis, triage and
treatment decisions.

- Coverage depends on DataCite indexing and repository metadata. Relevant datasets
  can be missed, and automated classifications can be wrong.
- Resource checks sample files and record availability at the time of the check.
  They cannot establish data quality, the absence of sensitive data or permission
  to reuse the resource.
- Run one API process and one instance per application database schema.
- This is an actively developed project. Automated tests simulate external
  providers. Live provider availability and production capacity require separate
  validation.

The [validation guide](docs/ONBOARDING.md#validation) explains local checks and
the [GitHub workflow](.github/workflows/ci.yml) defines automated checks.

## Citation

To cite this software, use [CITATION.cff](CITATION.cff) and include the release
tag or commit SHA you ran. Cite any datasets you use through their source records.

## Maintainer and support

The repository is maintained by [Nicolas Andreas Berlin](https://github.com/nicolasberlin).
Use [GitHub Issues](https://github.com/nicolasberlin/global-health-dataset-catalog/issues)
for questions, bug reports and feature requests. For bugs, include the commit SHA
and steps to reproduce the problem. Keep credentials and private search reports
out of public issues.

## License

The project code and documentation are released under the [Apache License 2.0](LICENSE).
