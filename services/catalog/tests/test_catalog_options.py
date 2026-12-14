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

"""Transaction permission checks without a database or authentication service."""

from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from rs_server_catalog.app import app
from rs_server_catalog.middleware.catalog_middleware import UserCatalog
from rs_server_catalog.stac_api import api
from rs_server_common import settings
from stac_fastapi.types.errors import NotFoundError
from starlette.requests import Request


@pytest.mark.parametrize(
    "roles,user,local,expected",
    [
        ([], "reader", False, ("OPTIONS", "OPTIONS", "OPTIONS")),
        (["rs_catalog_owner:collection_read"], "reader", False, ("GET, OPTIONS", "GET, OPTIONS", "GET, OPTIONS")),
        (
            ["rs_catalog_owner:collection_write"],
            "writer",
            False,
            ("PATCH, OPTIONS", "POST, OPTIONS", "PUT, PATCH, DELETE, OPTIONS"),
        ),
        (
            ["rs_catalog_owner:collection_read", "rs_catalog_owner:collection_write"],
            "writer",
            False,
            ("GET, PATCH, OPTIONS", "GET, POST, OPTIONS", "GET, PUT, PATCH, DELETE, OPTIONS"),
        ),
        (["rs_catalog_*:*_write"], "writer", False, ("PATCH, OPTIONS", "POST, OPTIONS", "PUT, PATCH, DELETE, OPTIONS")),
        (["rs_catalog_owner:collection_download"], "reader", False, ("OPTIONS", "OPTIONS", "OPTIONS")),
        (
            [],
            "owner",
            False,
            ("GET, PUT, PATCH, DELETE, OPTIONS", "GET, POST, OPTIONS", "GET, PUT, PATCH, DELETE, OPTIONS"),
        ),
        (
            [],
            "local",
            True,
            ("GET, PUT, PATCH, DELETE, OPTIONS", "GET, POST, OPTIONS", "GET, PUT, PATCH, DELETE, OPTIONS"),
        ),
    ],
)
@pytest.mark.parametrize("suffix,index", [("", 0), ("/items", 1), ("/items/item", 2)])
async def test_options_permissions(monkeypatch, roles, user, local, expected, suffix, index):
    """Keep delegated writes distinct from collection ownership and read access."""
    monkeypatch.setattr(settings, "LOCAL_MODE", local)
    monkeypatch.setattr(settings, "CLUSTER_MODE", not local)
    client = AsyncMock()
    handler = UserCatalog(client)
    handler.request_ids = {
        "auth_roles": roles,
        "user_login": user,
        "owner_id": "owner",
        "collection_ids": ["collection"],
        "item_id": "item" if index == 2 else "",
    }
    request = Request({"type": "http", "method": "OPTIONS", "path": "/catalog/collections/owner_collection" + suffix})
    response = await handler.manage_options_request(request)
    assert response.status_code == 204
    assert response.body == b""
    assert response.headers["allow"] == expected[index]
    client.get_collection.assert_awaited_once_with("owner_collection", request)
    assert client.get_item.await_count == (1 if index == 2 else 0)


@pytest.mark.parametrize("resource", ["collection", "item"])
async def test_options_missing_resource(resource):
    """Convert only missing metadata to 404; preserve backend failures."""
    client = AsyncMock()
    lookup = client.get_collection if resource == "collection" else client.get_item
    handler = UserCatalog(client)
    handler.request_ids = {
        "auth_roles": [],
        "user_login": "owner",
        "owner_id": "owner",
        "collection_ids": ["collection"],
        "item_id": "item",
    }
    request = Request({"type": "http", "method": "OPTIONS", "path": "/catalog/collections/owner_collection/items/item"})
    lookup.side_effect = NotFoundError("Missing metadata")
    with pytest.raises(HTTPException) as exc:
        await handler.manage_options_request(request)
    assert exc.value.status_code == 404
    lookup.side_effect = RuntimeError("Database unavailable")
    with pytest.raises(RuntimeError, match="Database unavailable"):
        await handler.manage_options_request(request)


@pytest.mark.parametrize("root_path", ["/catalog", "/catalog/"])
def test_options_root(monkeypatch, root_path):
    """The root permission check must not redirect or reach the backend router."""
    monkeypatch.setattr(settings, "LOCAL_MODE", True)
    monkeypatch.setattr(settings, "CLUSTER_MODE", False)
    backend = AsyncMock()
    monkeypatch.setattr(api, "client", backend)
    client = TestClient(app)
    response = client.options(root_path, headers={"Origin": "http://localhost:8103"}, follow_redirects=False)
    assert response.status_code == 204
    assert response.content == b""
    assert response.headers["allow"] == "GET, OPTIONS"
    assert "Allow" in response.headers["access-control-expose-headers"]
    backend.get_collection.assert_not_awaited()
    backend.get_item.assert_not_awaited()


def test_options_cors_and_dispatch(monkeypatch):
    """Exercise the installed middleware stack without reaching pgSTAC."""
    monkeypatch.setattr(settings, "LOCAL_MODE", True)
    monkeypatch.setattr(settings, "CLUSTER_MODE", False)
    backend = AsyncMock()
    monkeypatch.setattr(api, "client", backend)
    client = TestClient(app)
    origin = {"Origin": "http://localhost:8103"}
    response = client.options("/catalog/collections", headers=origin)
    assert response.status_code == 204
    assert response.headers["allow"] == "GET, POST, OPTIONS"
    assert "Allow" in response.headers["access-control-expose-headers"]
    backend.get_collection.assert_not_awaited()
    for method in ("PUT", "PATCH", "DELETE"):
        response = client.options(
            "/catalog/collections",
            headers={**origin, "Access-Control-Request-Method": method},
        )
        assert response.status_code == 200
        assert method in response.headers["access-control-allow-methods"]
    response = client.options("/catalog/collections/owner:collection", headers=origin)
    assert response.status_code == 204
    assert response.headers["allow"] == "GET, PUT, PATCH, DELETE, OPTIONS"
    backend.get_collection.assert_awaited_once()
    assert client.options("/catalog/collections/owner:collection/queryables").status_code != 204
