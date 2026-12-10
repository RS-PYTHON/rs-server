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

"""Unit tests for the logs of the catalog authorization."""

from unittest.mock import MagicMock

import pytest
from rs_server_catalog import authentication_catalog
from rs_server_catalog.authentication_catalog import (
    get_all_accessible_collections,
    get_authorisation,
)
from rs_server_common import settings

NB_COLLECTIONS = 50
AUTH_ROLES = ["rs_catalog_owner:col_0_read", "rs_catalog_owner:col_1_read"]


@pytest.fixture(name="mock_logger")
def fixture_mock_logger(monkeypatch) -> MagicMock:
    """Run in cluster mode and replace the module logger by a mock to count its calls."""
    monkeypatch.setattr(settings, "LOCAL_MODE", False)
    mock_logger = MagicMock()
    monkeypatch.setattr(authentication_catalog, "logger", mock_logger)
    return mock_logger


def nb_logs(mock_logger: MagicMock) -> int:
    """Return the number of logs, all levels included."""
    return sum(getattr(mock_logger, level).call_count for level in ("debug", "info", "warning", "error"))


@pytest.mark.parametrize("user_login", ["owner", "other_user"])
def test_accessible_collections_log_once(mock_logger, user_login):
    """The filtering of the collections logs a single summary, not one or more logs per collection."""
    collections = [{"id": f"owner_col_{i}", "owner": "owner"} for i in range(NB_COLLECTIONS)]

    accessible = get_all_accessible_collections(collections, AUTH_ROLES, user_login)

    # The owner can access all its collections, the other user only the ones of its roles
    expected = NB_COLLECTIONS if user_login == "owner" else 2
    assert len(accessible) == expected
    assert nb_logs(mock_logger) == 1
    mock_logger.info.assert_called_once_with(
        "User %s can access %d/%d catalog collection(s)",
        user_login,
        expected,
        NB_COLLECTIONS,
    )


def test_single_authorization_still_logs(mock_logger):
    """A single authorization check keeps logging its decision."""
    assert not get_authorisation(["col_2"], AUTH_ROLES, "read", "owner", "other_user")
    mock_logger.warning.assert_called_once()
