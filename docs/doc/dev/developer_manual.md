# rs-server developer manual

This page describes how to develop on rs-server. The general guidelines of the project (coding environment, code
style, git workflow, CI/CD) are described in the
[Developers and contributors](https://github.com/RS-PYTHON/rs-documentation/blob/develop/docs/developers/index.md)
section of the documentation.

## Repository structure

```text
rs-server
├── docs/                  # This documentation: Markdown pages (doc/), PlantUML sources (uml/) and images (images/)
├── resources/             # Development scripts (configuration files synchronisation, framework versions...)
├── services/
│   ├── adgs/              # rs-server-adgs (AUXIP instances)
│   ├── cadip/             # rs-server-cadip (CADIP stations)
│   ├── catalog/           # rs-server-catalog
│   ├── common/            # rs_server_common, shared by all the services
│   ├── frontend/          # rs-server-frontend (aggregated Swagger page)
│   ├── osam/              # rs-server-osam
│   ├── prip/              # rs-server-prip (PRIP instances)
│   └── staging/           # rs-server-staging
├── tests/                 # Tests of the station services and of the common package
├── pyproject.toml         # uv workspace that includes all the services, with the dev dependencies
├── uv.lock                # Locked versions of all the dependencies of the workspace
└── CHANGELOG.md
```

Each service folder contains:

- `rs_server_<service>/`: the Python package of the service,
- `config/`: its configuration files, e.g. the [STAC mapping](../users/stac-mapping.md) and the
  [virtual collections](../users/external-data-sources.md#collections) of the stations,
- `tests/`: its tests (for some of them),
- `pyproject.toml`: its own project (a member of the [uv workspace](https://docs.astral.sh/uv/concepts/projects/workspaces/)),
  with its dependencies, used to build its wheel package,
- `.github/Dockerfile`: its Docker image, built by the CI (see [Repositories and CI/CD](https://github.com/RS-PYTHON/rs-documentation/blob/develop/docs/developers/ci-cd.md)).

The `rs_server_common` package contains the code shared by the services:

| Module | Content |
|---|---|
| `authentication` | Authentication with API keys (checked by the API Key Manager) and OAuth2 (Keycloak), authorisation checks, authentication to the external stations. |
| `stac_api_common`, `stac_cql2`, `stac_sortables` | Common implementation of the STAC API for the station services: collections from the configuration, conversion of the STAC search parameters and CQL2 filters into OData requests, pagination. |
| `data_retrieval` | Access to the stations with [EODAG](https://eodag.readthedocs.io/). |
| `s3_storage_handler` | Access to the S3 object storage, bucket configuration. |
| `utils` | Logging, [OpenTelemetry](https://opentelemetry.io/) instrumentation, utilities. |

## Set up and test

Install [uv](https://docs.astral.sh/uv/getting-started/installation/), then:

```shell
# Install all the services and the dev dependencies in .venv/, from uv.lock
uv sync --all-packages
uv pip install $(uv run opentelemetry-bootstrap -a requirements)
uv run pre-commit install

# Run the tests (the catalog tests start a pgstac database with Docker)
uv run pytest -m unit
```

[BlockBuster](https://github.com/cbornet/blockbuster) is enabled automatically during each test to detect supported
blocking calls on asyncio event loops.

The dependencies of each service are declared in its own `services/<service>/pyproject.toml` file, and the dev
dependencies in the root `pyproject.toml` file. A single `uv.lock` file contains the versions of all the
dependencies, used by the CI/CD and by the Docker images. To add or update a dependency, modify the `pyproject.toml`
file, then run `uv lock` (or e.g. `uv add --package rs-server-common <dependency>`) and commit both files.
Dependabot updates the dependencies automatically, with a pull request for each update.

The tests of the catalog use [pytest-docker](https://github.com/avast/pytest-docker) to run a
[pgstac](https://github.com/stac-utils/pgstac) database: Docker must be installed.

To run the services with their dependencies (databases, station mockups, Dask, Prefect, Jupyter...), and to test
your local source code without rebuilding the Docker images, use the
[local mode](https://github.com/RS-PYTHON/rs-demo/blob/develop/docs/local-mode.md).

## Configuration files

The configuration files of the station services (`*_ws_config.yaml`, `*_search_config.yaml`, `rs-server.yaml`...)
are generated from templates by the [`resources/sync_config_files.py`](https://github.com/RS-PYTHON/rs-server/blob/develop/resources/sync_config_files.py)
script, which also copies them to the [rs-demo](https://github.com/RS-PYTHON/rs-demo) (local mode),
[rs-helm](https://github.com/RS-PYTHON/rs-helm) and [rs-server-deployment](https://github.com/RS-PYTHON/rs-server-deployment)
repositories. Don't modify the generated files directly: modify the templates and run the script again.

## Document the endpoints

The endpoints are documented in their OpenAPI description, displayed in the
[Swagger page](../users/frontend.md): describe each endpoint, its parameters and its responses in the docstring and
the FastAPI decorators of its Python function. After a modification, the aggregated OpenAPI specification of the
frontend is regenerated by the CI.

## Add a service

1. Create the `services/<service>` folder, with the same structure as the other services.
2. Add its package to the root `pyproject.toml` and to the CI (`publish-binaries.yml` workflow).
3. Add it to the frontend [`services.yml`](https://github.com/RS-PYTHON/rs-server/blob/develop/services/frontend/resources/services.yml)
   and to the [`build_aggregated_openapi.sh`](https://github.com/RS-PYTHON/rs-server/blob/develop/services/frontend/resources/build_aggregated_openapi.sh)
   script.
4. Add its Helm chart to [rs-helm](https://github.com/RS-PYTHON/rs-helm), its deployment to
   [rs-server-deployment](https://github.com/RS-PYTHON/rs-server-deployment), and its container to the
   [local mode](https://github.com/RS-PYTHON/rs-demo/blob/develop/docs/local-mode.md).
5. Add it to the Python API documentation of [rs-documentation](https://github.com/RS-PYTHON/rs-documentation)
   (`.github/scripts/build_pydoc.sh`).

## Add a station

1. Add the station URL and credentials in the station secrets (`rs-server.yaml` file in local mode,
   `rs-server-station-secrets` in cluster mode).
2. Add the station to the configuration of its service and its virtual collections to the `*_search_config.yaml`
   file.
3. Create the `rs_<service>_<station>_read` and `rs_processes_staging_download_<station>` Keycloak roles.
