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

"""Unit tests for request_manager helpers."""

import json
from urllib.parse import urlencode

import pytest
from fastapi import HTTPException
from rs_server_catalog.middleware import request_manager as rm
from stac_fastapi.types.errors import NotFoundError
from starlette.requests import Request


def test_parse_filter_to_json_cql2_json_string():
    """Parses JSON CQL2 string into a dict."""
    raw = json.dumps({"op": "=", "args": [{"property": "owner"}, "toto"]})
    result = rm.parse_filter_to_json(raw, "cql2-json")
    assert result == {"op": "=", "args": [{"property": "owner"}, "toto"]}


def test_parse_filter_to_json_cql2_text(monkeypatch):
    """Parses CQL2-text via cql2.parse_text()."""

    class ParsedFilter:  # pylint: disable=too-few-public-methods
        """Simple stub returned by parse_text() in tests."""

        def to_json(self):
            """Return a minimal CQL2-JSON structure."""
            return {"op": "=", "args": [{"property": "owner"}, "toto"]}

    monkeypatch.setattr(rm.cql2, "parse_text", lambda _: ParsedFilter())
    result = rm.parse_filter_to_json("owner='toto'", "cql2-text")
    assert result == {"op": "=", "args": [{"property": "owner"}, "toto"]}


def test_combine_filters_with_existing():
    """Combines two filters with AND."""
    existing = {"op": "=", "args": [{"property": "owner"}, "toto"]}
    extra = {"op": "=", "args": [{"property": "width"}, 2500]}
    combined = rm.combine_filters(existing, extra)
    assert combined == {"op": "and", "args": [existing, extra]}


def test_combine_filters_without_existing():
    """Returns extra filter when no existing filter is present."""
    extra = {"op": "=", "args": [{"property": "width"}, 2500]}
    assert rm.combine_filters(None, extra) == extra


def test_escape_like_literal():
    """Escapes SQL LIKE wildcards and backslashes."""
    assert rm.escape_like_literal(r"S03_2025%a\b") == r"S03\_2025\%a\\b"


@pytest.mark.parametrize(
    "raw_ids, expected",
    [
        ("a,b,a,", ["a", "b"]),
        (["a", "", "b", "a"], ["a", "b"]),
        ("", None),
        ([], None),
        (None, None),
        (123, None),
        (["a", 123], None),
    ],
)
def test_parse_search_ids(raw_ids, expected):
    """Parses GET strings and POST lists, deduplicating while ignoring empty or invalid values."""
    assert rm.parse_search_ids(raw_ids) == expected


def test_translate_ids_search_without_existing_filter():
    """Translates ids into exact-or-extension CQL2-JSON filter with escaped LIKE patterns."""
    result = rm.translate_ids_search(None, "cql2-json", ["S03_ITEM1", "ITEM2"])
    assert result == {
        "op": "or",
        "args": [
            {"op": "=", "args": [{"property": "id"}, "S03_ITEM1"]},
            {"op": "like", "args": [{"property": "id"}, r"S03\_ITEM1.%"]},
            {"op": "=", "args": [{"property": "id"}, "ITEM2"]},
            {"op": "like", "args": [{"property": "id"}, "ITEM2.%"]},
        ],
    }
    # Ensure stac-fastapi-pgstac's cql2 validator accepts the generated filter.
    rm.cql2.Expr(result).validate()  # pylint: disable=no-member


def test_translate_ids_search_combines_with_existing_filter():
    """Combines translated ids filter with an existing filter via AND."""
    existing = {"op": "=", "args": [{"property": "product:type"}, "S03OLCIL0"]}
    result = rm.translate_ids_search(existing, "cql2-json", "S03_ITEM1")
    assert result == {
        "op": "and",
        "args": [
            existing,
            {
                "op": "or",
                "args": [
                    {"op": "=", "args": [{"property": "id"}, "S03_ITEM1"]},
                    {"op": "like", "args": [{"property": "id"}, r"S03\_ITEM1.%"]},
                ],
            },
        ],
    }


def test_translate_ids_search_empty_returns_none():
    """Returns None when ids are absent or empty."""
    assert rm.translate_ids_search(None, "cql2-text", "") is None
    assert rm.translate_ids_search(None, "cql2-json", []) is None


@pytest.mark.asyncio
async def test_manage_delete_request_s3_cleanup_retries_exhausted(mocker):
    """Return HTTP 500 after the retry of an S3 cleanup failure is exhausted."""
    request_path = "/catalog/collections/owner_collection/items/item"
    request = mocker.Mock(scope={"path": request_path})
    manager = rm.CatalogRequestManager(
        mocker.Mock(),
        {"owner_id": "owner", "collection_ids": ["collection"], "item_id": "item"},
    )
    manager.build_filelist_to_be_deleted = mocker.AsyncMock()
    # Fail both attempts to cover the retry warning and final HTTP 500 response.
    cleanup_error = RuntimeError("cleanup failed")
    delete_s3_files = mocker.AsyncMock(side_effect=cleanup_error)
    manager.s3_manager = mocker.AsyncMock(return_value=mocker.Mock(delete_s3_files=delete_s3_files))
    mocker.patch.object(rm, "CATALOG_DELETE_MAX_RETRIES", 1)
    mocker.patch.object(rm.common_settings, "CLUSTER_MODE", False)
    mock_logger = mocker.patch.object(rm, "logger")

    with pytest.raises(HTTPException) as exc_info:
        await manager.manage_delete_request(request)

    assert exc_info.value.status_code == 500
    assert exc_info.value.detail == "Failed to delete S3 assets; catalog metadata was not deleted."
    # Cleanup targets are rebuilt before every complete retry.
    assert manager.build_filelist_to_be_deleted.await_count == 2
    assert delete_s3_files.await_count == 2
    mock_logger.warning.assert_called_once_with(
        "S3 cleanup attempt %d/%d failed for %s: %s. Rebuilding targets and retrying from scratch.",
        1,
        2,
        request_path,
        cleanup_error,
    )
    mock_logger.exception.assert_called_once_with(
        "S3 cleanup failed before catalog DELETE for %s after %d outer attempt(s)",
        request_path,
        2,
    )


@pytest.mark.parametrize("method", ["POST", "GET"])
@pytest.mark.parametrize(
    "collections, existing, expected, lookups",
    [
        (["owner:one"], {"owner_one"}, ["owner_one"], ["owner_one"]),
        (["one"], {"owner_one"}, ["owner_one"], ["one", "owner_one"]),
        (
            ["owner:one", "owner:two"],
            {"owner_one", "owner_two"},
            ["owner_one", "owner_two"],
            ["owner_one", "owner_two"],
        ),
    ],
)
async def test_search_reuses_validated_collections(mocker, method, collections, existing, expected, lookups):
    """Resolve and authorize each search without rechecking the resolved collections."""

    async def get_collection(collection_id, _request):
        if collection_id not in existing:
            raise NotFoundError("Collection not found")
        return {}

    client = mocker.Mock()
    client.get_collection = mocker.AsyncMock(side_effect=get_collection)
    request_ids = {
        "owner_id": "owner",
        "user_login": "reader",
        "auth_roles": ["role"],
        "collection_ids": [],
        "item_id": "",
    }
    manager = rm.CatalogRequestManager(client, request_ids)
    mocker.patch.object(rm.common_settings, "CLUSTER_MODE", True)
    authorize = mocker.patch.object(rm, "get_authorisation")
    scope = {
        "type": "http",
        "method": method,
        "path": "/catalog/search",
        "headers": [],
        "query_string": urlencode({"collections": ",".join(collections)}).encode() if method == "GET" else b"",
    }

    async def receive():
        return {"type": "http.request", "body": json.dumps({"collections": collections}).encode(), "more_body": False}

    await manager.manage_search_request(Request(scope, receive))

    assert request_ids["collection_ids"] == expected
    assert [call.args[0] for call in client.get_collection.await_args_list] == lookups
    authorize.assert_called_once_with(
        expected,
        ["role"],
        "read",
        "owner",
        "reader",
        owner_prefix=True,
        raise_if_unauthorized=True,
    )


async def test_search_checks_preexisting_request_ids(mocker):
    """Validate request IDs even when the search does not specify collections."""
    client = mocker.Mock()
    client.get_collection = mocker.AsyncMock(side_effect=NotFoundError("Collection not found"))
    manager = rm.CatalogRequestManager(
        client,
        {"owner_id": "owner", "user_login": "reader", "auth_roles": [], "collection_ids": ["owner_missing"]},
    )
    request = Request({"type": "http", "method": "GET", "path": "/catalog/search", "query_string": b"", "headers": []})

    with pytest.raises(HTTPException) as exc_info:
        await manager.manage_search_request(request)

    assert exc_info.value.status_code == 404
    client.get_collection.assert_awaited_once_with("owner_missing", request)


@pytest.mark.parametrize("method", ["POST", "GET"])
async def test_search_missing_collection_still_returns_404(mocker, method):
    """Keep the original 404 when neither collection name exists."""
    client = mocker.Mock()
    client.get_collection = mocker.AsyncMock(side_effect=NotFoundError("Collection not found"))
    manager = rm.CatalogRequestManager(
        client,
        {"owner_id": "owner", "user_login": "reader", "auth_roles": [], "collection_ids": []},
    )
    mocker.patch.object(rm.common_settings, "CLUSTER_MODE", True)
    authorize = mocker.patch.object(rm, "get_authorisation")
    scope = {
        "type": "http",
        "method": method,
        "path": "/catalog/search",
        "headers": [],
        "query_string": b"collections=missing" if method == "GET" else b"",
    }

    async def receive():
        return {"type": "http.request", "body": b'{"collections":["missing"]}', "more_body": False}

    with pytest.raises(HTTPException) as exc_info:
        await manager.manage_search_request(Request(scope, receive))

    assert exc_info.value.status_code == 404
    assert [call.args[0] for call in client.get_collection.await_args_list] == ["missing", "owner_missing"]
    authorize.assert_not_called()


async def test_search_still_rejects_unauthorized_access(mocker):
    """A previously checked collection still requires read authorization."""
    client = mocker.Mock()
    client.get_collection = mocker.AsyncMock(return_value={})
    manager = rm.CatalogRequestManager(
        client,
        {"owner_id": "owner", "user_login": "reader", "auth_roles": [], "collection_ids": []},
    )
    mocker.patch.object(rm.common_settings, "CLUSTER_MODE", True)
    mocker.patch.object(rm, "get_authorisation", side_effect=HTTPException(status_code=403))
    request = Request(
        {
            "type": "http",
            "method": "GET",
            "path": "/catalog/search",
            "query_string": b"collections=owner%3Aone",
            "headers": [],
        },
    )

    with pytest.raises(HTTPException) as exc_info:
        await manager.manage_search_request(request)

    assert exc_info.value.status_code == 403
    client.get_collection.assert_awaited_once_with("owner_one", request)


async def test_search_rechecks_collection_on_next_request(mocker):
    """A successful lookup must not be cached across requests."""
    client = mocker.Mock()
    client.get_collection = mocker.AsyncMock(
        side_effect=[{}, NotFoundError("Collection not found"), NotFoundError("Collection not found")],
    )
    manager = rm.CatalogRequestManager(
        client,
        {"owner_id": "owner", "user_login": "reader", "auth_roles": [], "collection_ids": []},
    )
    mocker.patch.object(rm.common_settings, "CLUSTER_MODE", False)

    def request():
        return Request(
            {
                "type": "http",
                "method": "GET",
                "path": "/catalog/search",
                "query_string": b"collections=owner%3Aone",
                "headers": [],
            },
        )

    await manager.manage_search_request(request())
    with pytest.raises(HTTPException) as exc_info:
        await manager.manage_search_request(request())

    assert exc_info.value.status_code == 404
