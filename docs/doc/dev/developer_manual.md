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

[BlockBuster](https://github.com/cbornet/blockbuster) is enabled automatically during each test to detect blocking
calls on asyncio event loops, see [Detect blocking calls with BlockBuster](#detect-blocking-calls-with-blockbuster).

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

## Detect blocking calls with BlockBuster

The services are asynchronous (FastAPI, `async def` endpoints and middlewares, one event loop per process). A
blocking call made from the event loop (file or network I/O, `time.sleep`, a synchronous database or HTTP client,
waiting for a thread lock...) freezes **all** the requests of the service until it returns, which can make the health
probes fail and the pods restart. [BlockBuster](https://github.com/cbornet/blockbuster) detects these calls: it patches
the blocking functions of the Python standard library (`time.sleep`, `os.*`, `open` and `io` reads and writes,
`socket`, `ssl`, `sqlite3`, `threading.Lock.acquire`...) and raises a `BlockingError` when one of them is called from
a thread that runs an event loop. The same calls are allowed from the other threads: in a function run with
`asyncio.to_thread`, in a synchronous (`def`) endpoint, in a thread pool...

### Where it is enabled

| Where | How | Code |
|---|---|---|
| Unit tests | Always: the autouse `blockbuster` fixture (`blockbuster_ctx`) of the `conftest.py` files activates it during each test. | `tests/conftest.py` and `services/*/tests/conftest.py` |
| Local mode ([rs-demo](https://github.com/RS-PYTHON/rs-demo)) and debug Docker images | `init_blockbuster()` is called from the lifespan of each service (adgs, cadip, prip, catalog, staging, osam). It activates BlockBuster only if **`RSPY_LOCAL_MODE` and `INSTALLED_BLOCKBUSTER` are both true**. | [`runtime_blockbuster.py`](https://github.com/RS-PYTHON/rs-server/blob/develop/services/common/rs_server_common/utils/runtime_blockbuster.py) |
| Demo tests of the CI | `test-rs-demo.sh` of rs-demo greps the logs of every service and fails if it finds a `BlockingError: Blocking call to ...`, even if all the notebooks succeeded. | [test-rs-demo.sh](https://github.com/RS-PYTHON/rs-demo/blob/develop/test-rs-demo.sh) |

**It is disabled in production.** BlockBuster is a `debug` dependency group of the root `pyproject.toml` (also part of
`dev`), not a dependency of the services:

- The Dockerfiles install it (and its dependency `forbiddenfruit`) only in the `debug-true` stage, built when
  `DEBUG_MODE=true`, from the `requirements-debug.txt` file that the CI exports from `uv.lock`
  (`uv export --only-group debug`, pinned versions and hashes, wheels only). This stage also sets
  `INSTALLED_BLOCKBUSTER=true`.
- The CI builds debug images for the branches, but not for the git tags: the release images that are deployed on the
  clusters don't contain BlockBuster.
- Even in a debug image, `init_blockbuster()` does nothing if `RSPY_LOCAL_MODE` is false (which is the case on the
  clusters), and BlockBuster is only imported when it is activated: there is no overhead and no behaviour change.

### The errors

| Error | Meaning | What to do |
|---|---|---|
| `blockbuster.BlockingError: Blocking call to <function>`, e.g. `io.TextIOWrapper.read`, `os.stat`, `socket.socket.connect`, `time.sleep`, `threading.Lock.acquire` | The most common error. The traceback shows which of our functions called the blocking function from the event loop. | Fix the code (see below). |
| `--- Logging error ---` followed by a `BlockingError` traceback and a `Call stack:` section, in the service logs | A `BlockingError` raised inside a logging handler: Python `logging` doesn't raise exceptions from the handlers, it prints them. The service keeps running, but it is still a blocking call. The `Call stack:` shows where the log was emitted. | Fix the log handler or the code that blocks (see the traceback). Flushing stdout and stderr is already allowed. |
| An unexpected `500` response, a failed job or a failed assertion, without any `BlockingError` in the test output | The `BlockingError` was raised, then caught by an `except Exception` (or by the framework), and replaced by another error. | Look for `BlockingError` in the captured logs and in the `__context__` / `__cause__` of the exception, or temporarily narrow the `except`. |
| `BlockingError: Blocking call to threading.Lock.acquire` in an `async def` **test** that calls the `TestClient` | The synchronous `TestClient` waits for the response of the application with a thread lock. It is a problem of the test, not of the service. | Use `allow_sync_test_client(checker)` from `rs_server_common.utils.pytest.pytest_blockbuster` in the `blockbuster` fixture (already done in `tests/conftest.py`). |
| `BlockingError` raised from a background thread that runs its own event loop (Dask `LocalCluster`, `dask-gateway`, `distributed.Client`, `asyncpg`...) | The blocking call is in a dependency, in an event loop that is not the one of the service. | Run the call in a thread if it is ours, otherwise allow it (see below) or call `blockbuster.deactivate()` in the test. |
| `KeyError: 'xxx'` from `checker.functions["xxx"]` | The name of the function given to BlockBuster doesn't exist. See the `checker.functions` keys. | Use the exact name, e.g. `io.TextIOWrapper.read`. |

### How to fix a blocking call

The usual fix is to run the blocking function in a thread, to keep the event loop free:

```python
import asyncio

async def authenticate(...):
    # Before: BlockingError: Blocking call to socket.socket.connect (synchronous HTTP requests to keycloak)
    # kc_info = oauth2.KCUTIL.get_user_info(userinfo.get("sub"))

    # After
    kc_info = await asyncio.to_thread(oauth2.KCUTIL.get_user_info, userinfo.get("sub"))
```

The other solutions are:

- use an asynchronous library (`httpx.AsyncClient`, `aiofiles`...) instead of a synchronous one,
- declare the endpoint with `def` instead of `async def` if it doesn't need `await`: FastAPI runs it in a thread pool,
- for a result computed once and cached (e.g. a configuration file read at the first request with `lru_cache`), read it
  in a thread, or at startup.

If the call cannot be fixed and is harmless (called once per process, in a dependency...), allow it explicitly for the
function that does it, with a comment that explains why. It is done in `allow_runtime_blocking_calls` (services and
tests) or `allow_lazy_conf_reads` (also used by the tests, because the caches are cleared after each test) of
[`runtime_blockbuster.py`](https://github.com/RS-PYTHON/rs-server/blob/develop/services/common/rs_server_common/utils/runtime_blockbuster.py):

```python
# asyncpg checks synchronously if the SSL files exist when it builds the connection parameters.
checker.functions["os.stat"].can_block_in("asyncpg/connect_utils.py", "_parse_connect_arguments")
```

To find which blocking calls a change introduces, run the unit tests (`uv run pytest -m unit`), then the demo tests in
[local mode](https://github.com/RS-PYTHON/rs-demo/blob/develop/docs/local-mode.md) and search the logs of the services
for `BlockingError`.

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
