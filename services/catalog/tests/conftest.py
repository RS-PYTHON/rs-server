# Copyright 2023-2026 Airbus, CS Group
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Common fixture for catalog service."""

import os
from contextlib import contextmanager
from types import ModuleType

import pytest_responses  # pylint: disable=unused-import # noqa: F401 # used to avoid adding @responses.activate
import responses
from moto import mock_aws
from rs_server_common.s3_storage_handler.s3_storage_handler import S3StorageHandler
from rs_server_common.utils.pytest.pytest_authentication_utils import (
    init_app_cluster_mode,
)
from rs_server_common.utils.pytest.pytest_blockbuster import allow_sync_test_client
from rs_server_common.utils.utils2 import S3Credentials
from starlette import status

from tests.helpers import export_aws_credentials

# Init the FastAPI application with all the cluster mode features (local mode=0)
# Do this before any other imports.
# We'll restore the local mode by default a few lines below.
# pylint: disable=wrong-import-order,wrong-import-position,ungrouped-imports
os.environ["FROM_PYTEST"] = "1"
init_app_cluster_mode()

# flake8: noqa: E402

import subprocess  # nosec ignore security issue
from collections.abc import Iterator
from importlib import reload

import pytest
from blockbuster import BlockBuster, blockbuster_ctx
from dotenv import load_dotenv
from fastapi.testclient import TestClient
from rs_server_catalog.data_management.s3_manager import S3Manager
from rs_server_common import settings as common_settings

from .helpers import (
    CATALOG_BUCKET,
    RESOURCES_FOLDER,
    Collection,
    Feature,
    a_collection,
    a_feature,
    add_collection,
    add_feature,
    add_features_from_file,
    delete_collection,
    delete_collections,
    is_db_up,
)

# Load the .env file before instantiating stac-fastapi-pgstac
load_dotenv(RESOURCES_FOLDER / "db/.env")

from rs_server_catalog.app import app
from rs_server_catalog.data_management.external_ids import (
    SQL_CREATE_EXTERNAL_IDS_INDEXES,
    SQL_CREATE_EXTERNAL_IDS_OPERATOR,
)

TEST_STORAGE_CONFIG_DATA = [
    ["*", "*", "*", "30", "rspython-ops-catalog-all-production"],
    ["copernicus", "s1-l1", "*", "10", "rspython-ops-catalog-copernicus-s1-l1"],
    ["copernicus", "s1-aux", "*", "40", "rspython-ops-catalog-copernicus-s1-aux"],
    ["copernicus", "s1-aux", "orbsct", "7300", "rspython-ops-catalog-copernicus-s1-aux-infinite"],
]

app.openapi()

# Restore the local mode by default
os.environ["RSPY_LOCAL_MODE"] = "1"
reload(common_settings)

# Clean docker compose before running.
# No security risks since this file is not released into production.
subprocess.run(
    [RESOURCES_FOLDER / "db/clean.sh"],
    check=False,
    shell=False,
)  # nosec ignore security issue


@pytest.fixture(autouse=True)
def blockbuster() -> Iterator[BlockBuster]:
    """Detect blocking calls in asyncio event loops."""
    with blockbuster_ctx() as checker:
        allow_sync_test_client(checker)
        yield checker


@pytest.fixture(scope="session", name="docker_compose_file")
def docker_compose_file_():
    """Return the path to the docker-compose.yml file to run before tests."""
    return RESOURCES_FOLDER / "db/docker-compose.yml"


@pytest.fixture(scope="session", name="db_url")
def db_url_fixture(docker_ip, docker_services) -> str:  # pylint: disable=missing-function-docstring
    port = docker_services.port_for("stac-db", 5432)
    return f"postgresql+psycopg2://postgres:password@{docker_ip}:{port}/{os.getenv('POSTGRES_DB')}"


@pytest.fixture(scope="session", autouse=True, name="start_database")
def start_database_fixture(docker_services, db_url):
    """Ensure pgstac database in available."""
    docker_services.wait_until_responsive(timeout=30.0, pause=0.1, check=lambda: is_db_up(db_url))


@pytest.fixture(scope="session", name="client")
def client_fixture(start_database):  # pylint: disable=missing-function-docstring, unused-argument
    # A .env file is read automatically
    # to setup the env to start the app.
    with TestClient(app, follow_redirects=False) as client:
        yield client


@pytest.fixture(scope="session", name="external_ids_database")
def external_ids_database_fixture(client):
    """Create the CQL2 operator and the indexes used to search by externalIds, as done when deploying the database."""

    async def create_operator_and_indexes():
        async with app.state.writepool.acquire() as conn:
            for sql in [SQL_CREATE_EXTERNAL_IDS_OPERATOR, *SQL_CREATE_EXTERNAL_IDS_INDEXES]:
                await conn.execute(sql)

    client.portal.call(create_operator_and_indexes)


@pytest.fixture(scope="session", name="client_with_empty_catalog")
def client_empty_catalog_fixture(start_database):  # pylint: disable=missing-function-docstring, unused-argument
    """Client with an empty catalog (no collections added)."""
    with TestClient(app, follow_redirects=False) as client:
        # Ensure the catalog is empty by deleting all collections
        response = client.get("/catalog/collections")
        if response.status_code == 200:
            with _init_buckets():
                with _with_mock_osam_credentials():
                    for collection in response.json().get("collections", []):
                        client.delete(f"/catalog/collections/{collection['owner']}:{collection['id']}")
        yield client  # Does NOT trigger setup_database!


@contextmanager
def _init_buckets():
    """Initialize s3 moto server and create buckets"""
    export_aws_credentials()

    # Create moto server and temp / catalog bucket
    with mock_aws():
        s3_handler = S3StorageHandler(
            S3Credentials(
                os.environ["S3_ACCESSKEY"],
                os.environ["S3_SECRETKEY"],
                os.environ["S3_ENDPOINT"],
                os.environ["S3_REGION"],
            ),
        )
        s3_handler.s3_client.create_bucket(Bucket=CATALOG_BUCKET)
        assert not s3_handler.list_s3_files_obj(CATALOG_BUCKET, "")
        yield s3_handler


@pytest.fixture(scope="function", name="init_buckets")
def _init_buckets_function():
    """Fixture to call _init_buckets with scope=function"""
    with _init_buckets() as result:
        yield result


@pytest.fixture(scope="function", name="s3_manager")
def _s3_manager():
    """Return a S3Manager instance from the AWS credentials"""
    export_aws_credentials()
    yield S3Manager(
        S3Credentials(
            os.environ["S3_ACCESSKEY"],
            os.environ["S3_SECRETKEY"],
            os.environ["S3_ENDPOINT"],
            os.environ["S3_REGION"],
        ),
    )


@pytest.fixture(scope="session", name="toto_s1_l1")
def toto_s1_l1_fixture() -> Collection:  # pylint: disable=missing-function-docstring
    return a_collection("toto", "S1_L1")


@pytest.fixture(scope="session", name="toto_s2_l3")
def toto_s2_l3_fixture() -> Collection:  # pylint: disable=missing-function-docstring
    return a_collection("toto", "S2_L3")


@pytest.fixture(scope="session", name="titi_s1_l1")
def titi_s1_l1_fixture() -> Collection:  # pylint: disable=missing-function-docstring
    return a_collection("titi", "S1_L1")


@pytest.fixture(scope="session", name="titi_s2_l1")
def titi_s2_l1_fixture() -> Collection:  # pylint: disable=missing-function-docstring
    return a_collection("titi", "S2_L1")


@pytest.fixture(scope="session", name="pyteam_s1_l1")
def pyteam_s1_l1_fixture() -> Collection:  # pylint: disable=missing-function-docstring
    return a_collection("pyteam", "S1_L1")


@pytest.fixture(scope="session", name="unset_user_s2_l2")
def unset_user_s2_l2_fixture() -> Collection:  # pylint: disable=missing-function-docstring
    return a_collection(None, "S2_L2")


@pytest.fixture(scope="session", name="feature_toto_s1_l1_0")
def feature_toto_s1_l1_0_fixture() -> Feature:  # pylint: disable=missing-function-docstring
    return a_feature("toto", "fe916452-ba6f-4631-9154-c249924a122d", "S1_L1")


@pytest.fixture(scope="session", name="feature_toto_s2_l3_0")
def feature_toto_s2_l3_0_fixture() -> Feature:  # pylint: disable=missing-function-docstring
    return a_feature("toto", "fe916452-ba6f-4631-9154-c249924a122d", "S2_L3")


@pytest.fixture(scope="session", name="feature_toto_s1_l1_1")
def feature_toto_s1_l1_1_fixture() -> Feature:  # pylint: disable=missing-function-docstring
    return a_feature("toto", "f7f164c9-cfdf-436d-a3f0-69864c38ba2a", "S1_L1")


@pytest.fixture(scope="session", name="feature_titi_s2_l1_0")
def feature_titi_s2_l1_0_fixture() -> Feature:  # pylint: disable=missing-function-docstring
    return a_feature("titi", "fe916452-ba6f-4631-9154-c249924a122d", "S2_L1")


@pytest.fixture(scope="session", name="darius_s1_l2")
def darius_s1_l2_fixture() -> Collection:  # pylint: disable=missing-function-docstring
    return a_collection("darius", "S1_L2")


@pytest.fixture(scope="session", name="feature_pyteam_s1_l1_0")
def feature_pyteam_s1_l1_0_fixture() -> Feature:  # pylint: disable=missing-function-docstring
    return a_feature("pyteam", "hi916451-ca6f-4631-9154-4249924a133d", "S1_L1")


@pytest.fixture(scope="function", name="a_minimal_collection")
def a_minimal_collection_fixture(client) -> Iterator[None]:
    """
    This fixture is used to return the minimal form of accepted collection
    """

    client.post(
        "/catalog/collections",
        json={
            "id": "fixture_collection",
            "type": "Collection",
            "description": "test_description",
            "stac_version": "1.1.0",
            "owner": "fixture_owner",
            "links": [{"href": "./.zattrs.json", "rel": "self", "type": "application/json"}],
            "license": "public-domain",
            "extent": {
                "spatial": {"bbox": [[-94.6911621, 37.0332547, -94.402771, 37.1077651]]},
                "temporal": {"interval": [["2000-02-01T00:00:00Z", "2000-02-12T00:00:00Z"]]},
            },
        },
    )

    yield
    # teardown cleanup, delete collection (doesn't matter if it exists or not, so no assertion here)
    delete_collection(client, "fixture_owner", "fixture_collection")


@pytest.fixture(scope="session", name="a_correct_feature")
def a_correct_feature_fixture() -> dict:
    """This fixture returns a correct feature."""
    bucket = "s3://rspython-ops-catalog-all-production"
    return {
        "collection": "S1_L2",
        "assets": {
            "S1SIWOCN_20220412T054447_0024_S139_T717.zarr.zip": {
                "href": f"{bucket}/S1SIWOCN_20220412T054447_0024_S139_T717.zarr.zip",
                "roles": ["data"],
            },
            "S1SIWOCN_20220412T054447_0024_S139_T420.cog.zip": {
                "href": f"{bucket}/S1SIWOCN_20220412T054447_0024_S139_T420.cog.zip",
                "roles": ["data"],
            },
            "S1SIWOCN_20220412T054447_0024_S139_T902.nc": {
                "href": f"{bucket}/S1SIWOCN_20220412T054447_0024_S139_T902.nc",
                "roles": ["data"],
            },
        },
        "bbox": [-94.6334839, 37.0332547, -94.6005249, 37.0595608],
        "geometry": {
            "type": "Polygon",
            "coordinates": [
                [
                    [-94.6334839, 37.0595608],
                    [-94.6334839, 37.0332547],
                    [-94.6005249, 37.0332547],
                    [-94.6005249, 37.0595608],
                    [-94.6334839, 37.0595608],
                ],
            ],
        },
        "id": "S1SIWOCN_20220412T054447_0024_S139",
        "links": [{"href": "./.zattrs.json", "rel": "self", "type": "application/json"}],
        "other_metadata": {},
        "properties": {
            "product:type": "S1SIWOCN",
            "gsd": 0.5971642834779395,
            "width": 2500,
            "height": 2500,
            "datetime": "2000-02-02T00:00:00Z",
            "proj:epsg": 3857,
            "orientation": "nadir",
        },
        "stac_extensions": [
            "https://cs-si.github.io/eopf-stac-extension/v1.2.0/schema.json",
            "https://stac-extensions.github.io/eo/v1.1.0/schema.json",
            "https://stac-extensions.github.io/sat/v1.2.0/schema.json",
            "https://stac-extensions.github.io/view/v1.1.0/schema.json",
            "https://stac-extensions.github.io/scientific/v1.0.0/schema.json",
            "https://stac-extensions.github.io/processing/v1.1.0/schema.json",
        ],
        "stac_version": "1.1.0",
        "type": "Feature",
    }


@pytest.fixture(scope="session", name="a_incorrect_feature")
def a_incorrect_feature_fixture() -> dict:
    """This fixture return a feature without geometry and properties."""
    bucket = "s3://rspython-ops-catalog-all-production"
    return {
        "collection": "S1_L2",
        "assets": {
            "S1SIWOCN_20220412T054447_0024_S139_INCORRECT_T717.zarr.zip": {
                "href": f"{bucket}/S1SIWOCN_20220412T054447_0024_S139_INCORRECT_T717.zarr.zip",
                "roles": ["data"],
            },
            "S1SIWOCN_20220412T054447_0024_S139_INCORRECT_T420.cog.zip": {
                "href": f"{bucket}/S1SIWOCN_20220412T054447_0024_S139_INCORRECT_T420.cog.zip",
                "roles": ["data"],
            },
            "S1SIWOCN_20220412T054447_0024_S139_INCORRECT_T902.nc": {
                "href": f"{bucket}/S1SIWOCN_20220412T054447_0024_S139_INCORRECT_T902.nc",
                "roles": ["data"],
            },
        },
        "bbox": [0],
        "geometry": {},
        "id": "S1SIWOCN_20220412T054447_0024_S139_INCORRECT",
        "links": [{"href": "./.zattrs.json", "rel": "self", "type": "application/json"}],
        "other_metadata": {},
        "properties": {},
        "stac_extensions": [
            "https://cs-si.github.io/eopf-stac-extension/v1.2.0/schema.json",
            "https://stac-extensions.github.io/eo/v1.1.0/schema.json",
            "https://stac-extensions.github.io/sat/v1.2.0/schema.json",
            "https://stac-extensions.github.io/view/v1.1.0/schema.json",
            "https://stac-extensions.github.io/scientific/v1.0.0/schema.json",
            "https://stac-extensions.github.io/processing/v1.1.0/schema.json",
        ],
        "stac_version": "1.1.0",
        "type": "Feature",
    }


@pytest.fixture(scope="session", name="temporal_filters_test_data")
def temporal_filters_test_data_fixture(client):
    """Fixture to load test data for advanced temporal filters tests from file into catalog,
    and to delete it afterwards.
    """
    # We need to mock the osam credentials before and after the yield, else it's not working,
    # I don't know why, maybe because it interferes with the mock_osam_credentials fixture.
    with _with_mock_osam_credentials():
        test_data_file = "temporal_filters_test_data.json"
        owners_collections_list = add_features_from_file(client, test_data_file)
    yield
    with _with_mock_osam_credentials():
        delete_collections(client, owners_collections_list)


@pytest.fixture(scope="session", name="expiration_delays_test_data")
def expiration_delays_test_data_fixture(client):
    """Fixture to load test data for checking if retention times are correctly retrieved from
    configuration.
    """
    # Here also we need to mock the osam credentials before and after the yield
    with _with_mock_osam_credentials():
        test_data_file = "expiration_delays_test_data.json"
        owners_collections_list = add_features_from_file(client, test_data_file)
    yield
    with _with_mock_osam_credentials():
        delete_collections(client, owners_collections_list)


@pytest.fixture(scope="session", autouse=True)
def _apply_global_osam_mock():
    """
    Mocks the osam endpoint call to fetch the S3 storage configuration used in
    s3_storage_config module.
    Apply the monkeypatch directly at import time, so no fixture dependency at all.
    This runs once when the module is imported, before any test or fixture starts.
    """
    os.environ["RSPY_HOST_OSAM"] = "https://dummy-osam"
    import rs_server_common.s3_storage_handler.s3_storage_config as config_mod  # pylint: disable=import-outside-toplevel

    def fake_fetch(endpoint: str):  # pylint: disable=unused-argument
        return TEST_STORAGE_CONFIG_DATA

    # Replace the real function directly on the module object
    config_mod.fetch_csv_from_endpoint = fake_fetch


def _mock_osam_credentials(rsps: ModuleType | responses.RequestsMock):
    """
    OSAM should return these obs credentials for the pytest user.

    This mock is complex to configure: to work everywhere, depending on the cases,
    this code should be run with the 'rsps' parameter being either:

      * The "responses" module. But for this to work from fixtures, we also need the "import pytest_responses"
      * Or a context manager initialized with: with "responses.RequestsMock() as rsps". Note that this one
        does not always work when used from fixtures.
    """
    export_aws_credentials()
    return rsps.get(
        url=os.environ["RSPY_HOST_OSAM"] + "/storage/account/credentials",
        status=status.HTTP_200_OK,
        json={
            "access_key": os.environ["S3_ACCESSKEY"],
            "secret_key": os.environ["S3_SECRETKEY"],
            "endpoint": os.environ["S3_ENDPOINT"],
            "region": os.environ["S3_REGION"],
        },
    )


@contextmanager
def _with_mock_osam_credentials():
    """Call _mock_osam_credentials from a context manager"""
    with responses.RequestsMock(assert_all_requests_are_fired=False) as rsps:
        yield _mock_osam_credentials(rsps)


# NOTE: I don't know why but it's not working with scope="session". It will work in some tests but not others.
@pytest.fixture(scope="function", name="mock_osam_credentials", autouse=True)
def _fixture_mock_osam_credentials(_apply_global_osam_mock):
    """Call _mock_osam_credentials from a fixture, run automatically before each pytest."""
    yield _mock_osam_credentials(responses)


@pytest.fixture(scope="session", autouse=True)
def setup_database(
    client,
    toto_s1_l1,
    toto_s2_l3,
    titi_s1_l1,
    titi_s2_l1,
    darius_s1_l2,
    pyteam_s1_l1,
    unset_user_s2_l2,
    feature_toto_s1_l1_0,
    feature_toto_s1_l1_1,
    feature_toto_s2_l3_0,
    feature_titi_s2_l1_0,
    feature_pyteam_s1_l1_0,
):  # pylint: disable=missing-function-docstring, too-many-arguments
    """Add collections and feature in the STAC catalog for tests.

    Args:
        client (_type_): The catalog client.
        toto_s1_l1 (_type_): a collection named S1_L1 with the user id toto.
        toto_s2_l3 (_type_): a collection named S2_L3 with the user id toto.
        titi_s1_l1 (_type_): a collection named S1_L1 with the user id titi.
        titi_s2_l1 (_type_): a collection named S2_L1 with the user id titi.
        darius_s1_l2 (Collection): a collection named S1_L2 with the user id darius.
        pyteam_s1_l1 (Collection): a collection named S1_L1 with the user id pyteam.
        unset_user_s2_l2 (Collection): a collection named S2_L2 with no owner.
        feature_toto_s1_l1_0 (Feature): first feature in the toto/S1_L1 collection.
        feature_toto_s1_l1_1 (Feature): second feature in the toto/S1_L1 collection.
        feature_toto_s2_l3_0 (Feature): first feature in the toto/S2_L3 collection.
        feature_titi_s2_l1_0 (Feature): first feature in the titi/S2_L1 collection.
        feature_pyteam_s1_l1_0 (Feature): first feature in the pyteam/S1_L1 collection.
    """
    with _with_mock_osam_credentials():

        add_collection(client, toto_s1_l1)
        add_collection(client, toto_s2_l3)
        add_collection(client, titi_s1_l1)
        add_collection(client, titi_s2_l1)
        add_collection(client, darius_s1_l2)
        add_collection(client, pyteam_s1_l1)
        add_collection(client, unset_user_s2_l2)
        add_feature(client, feature_toto_s1_l1_0)
        add_feature(client, feature_toto_s1_l1_1)
        add_feature(client, feature_toto_s2_l3_0)
        add_feature(client, feature_titi_s2_l1_0)
        add_feature(client, feature_pyteam_s1_l1_0)
