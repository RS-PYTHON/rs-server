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

"""Unit tests for tasks"""

import json
import re
from datetime import datetime
from pprint import pprint
from unittest.mock import MagicMock, patch

import pytest
from ovh.exceptions import BadParametersError

# pylint: disable = unused-argument,no-name-in-module
from rs_server_osam.tasks import (
    add_default_bucket_access,
    apply_user_access_policy,
    build_s3_rights,
    build_users_data_map,
    delete_obs_user_account_if_not_used_by_keycloak_account,
    get_user_s3_credentials,
    link_rspython_users_and_obs_users,
    remove_covered_paths,
    update_s3_rights_lists,
)
from rs_server_osam.utils.tools import DESCRIPTION_TEMPLATE


class TestLinkRspythonUsersAndObsUsers:
    """
    Unit tests for the function `link_rspython_users_and_obs_users`.

    This test suite validates the synchronization logic between Keycloak users
    and OBS (OVH Object Storage) users, focusing on creation, linking, and cleanup
    behavior.

    Specifically, it verifies that:
    - A new OBS user account is created when a Keycloak user has no `obs-user`
      attribute.
    - A new OBS user account is created when a Keycloak user has an `obs-user`
      attribute, but the referenced OBS user ID does not exist in OVH.
    - No OBS user account is created when a Keycloak user is already correctly
      linked to an existing OBS user in OVH.
    - OBS user accounts linked to existing Keycloak users are never deleted.
    - OBS user accounts that are not linked to any Keycloak user are deleted
      only if their description matches the expected description template
      (as defined by `LIST_CHECK_OVH_DESCRIPTION`).
    - OBS user accounts that are not linked to any Keycloak user but whose
      description does not match the expected template are preserved.

    External dependencies such as Keycloak and OVH handlers are mocked to ensure
    the tests focus exclusively on the internal decision logic of the function.
    """

    def test_no_creation_when_all_keycloak_users_are_linked(self, mock_keycloak_handler, mock_ovh_handler):
        """All Keycloak users already linked to existing OBS users"""
        # Create keycloak user alice with a obs-user attribute linked to obs1
        mock_keycloak_handler.return_value.get_keycloak_users.return_value = [
            {
                "username": "alice",
                "attributes": {"obs-user": ["obs1"]},
            },
        ]

        # Create OVH user obs1 linked to alice with a descripton containing the expected template
        mock_ovh_handler.return_value.get_all_users.return_value = [
            {"id": "obs1", "username": "alice-obs", "description": "## linked to keycloak user alice from platform X"},
        ]

        link_rspython_users_and_obs_users()

        # Test that no new OBS user is created and no existing OBS user is deleted
        mock_ovh_handler.return_value.create_user.assert_not_called()
        mock_ovh_handler.return_value.delete_user.assert_not_called()

    def test_creation_when_obs_attribute_missing(self, mock_keycloak_handler, mock_ovh_handler):
        """Keycloak user without obs-user attribute → create new OBS user and link it in Keycloak"""
        # Create keycloak user bob without obs-user attribute
        mock_keycloak_handler.return_value.get_keycloak_users.return_value = [
            {"username": "bob", "id": "00002", "enabled": True},
        ]
        # No OVH users
        mock_ovh_handler.return_value.get_all_users.return_value = []

        link_rspython_users_and_obs_users()

        # Check that a new OBS user is created and linked to the Keycloak user bopb
        mock_ovh_handler.return_value.create_user.assert_called_once_with(
            description="## linked to keycloak user bob",
            role="objectstore_operator",
        )
        mock_keycloak_handler.return_value.set_obs_user_in_keycloak_user.assert_called_once()

    def test_creation_when_obs_id_not_found_in_ovh(self, mock_keycloak_handler, mock_ovh_handler):
        """Keycloak user with obs-user attribute but the associated OBS user ID is not found in OVH
        → create new OBS user and link it in Keycloak"""
        mock_keycloak_handler.return_value.get_keycloak_users.return_value = [
            {
                "username": "toto",
                "id": "00003",
                "enabled": True,
                "attributes": {"obs-user": ["obs-missing"]},
            },
        ]
        # OVH contains a user that is not related to Toto
        mock_ovh_handler.return_value.get_all_users.return_value = [
            {
                "id": "obs-existing",
                "username": "NOT_TOTO",
                "description": "## linked to keycloak user NOT_TOTO from platform Y",
            },
        ]

        link_rspython_users_and_obs_users()
        # Check that new OBS is created with correct description
        mock_ovh_handler.return_value.create_user.assert_called_once_with(
            description="## linked to keycloak user toto",
            role="objectstore_operator",
        )

    def test_no_deletion_when_obs_user_is_linked(self, mock_keycloak_handler, mock_ovh_handler):
        """OBS user linked to an existing Keycloak user → no deletion"""
        mock_keycloak_handler.return_value.get_keycloak_users.return_value = [
            {
                "username": "toto",
                "id": "00001",
                "attributes": {"obs-user": ["obs1"]},
            },
        ]
        # OVH contains a user obs1 linked to toto with a description containing the expected template
        mock_ovh_handler.return_value.get_all_users.return_value = [
            {"id": "obs1", "username": "toto-obs", "description": "## linked to keycloak user toto from platform X"},
        ]

        link_rspython_users_and_obs_users()
        # Check that no OBS user is deleted
        mock_ovh_handler.return_value.delete_user.assert_not_called()

    def test_deletion_when_obs_user_not_linked_anymore(self, mock_keycloak_handler, mock_ovh_handler, monkeypatch):
        """OBS user not linked to any Keycloak user and description contains the expected template → deletion"""
        monkeypatch.setattr(
            "rs_server_osam.tasks.LIST_CHECK_OVH_DESCRIPTION",
            ["## linked to keycloak user ", ""],
        )
        # No Keycloak users
        mock_keycloak_handler.return_value.get_keycloak_users.return_value = []
        # OVH contains a user with a description containing the expected template
        mock_ovh_handler.return_value.get_all_users.return_value = [
            {"id": "00002", "username": "obs-toto", "description": "## linked to keycloak user toto"},
        ]

        link_rspython_users_and_obs_users()
        # Check that the OBS user is deleted
        mock_ovh_handler.return_value.delete_user.assert_called_once_with("00002")

    def test_link_rspython_users_and_obs_users_raises_on_exception(
        self,
        mock_keycloak_handler,
        mock_ovh_handler,
        caplog,
    ):
        """Test that link_rspython_users_and_obs_users raises RuntimeError if an exception occurs."""
        mock_keycloak_handler.return_value.get_keycloak_users.return_value = [
            {"username": "alice", "id": "00001", "attributes": {"obs-user": ["obs1"]}},
        ]

        with patch("rs_server_osam.tasks.get_ovh_handler") as mock_ovh:
            mock_ovh.return_value.get_all_users.side_effect = Exception("OVH API failure")
            with pytest.raises(Exception) as excinfo:
                link_rspython_users_and_obs_users()

            assert "OVH API failure" in str(excinfo.value)


def test_build_users_data_map(mocker):
    """
    Test that build_users_data_map correctly maps Keycloak users to their attributes
    and roles, including updates.
    """

    # --- Setup mock handler ---
    mock_handler = mocker.Mock()

    # Mock users returned from Keycloak
    mock_handler.get_keycloak_users.return_value = [
        {"id": "1", "username": "paul"},
        {"id": "2", "username": "emilie"},
    ]

    # Mock obs attribute for each user
    def mock_get_obs_user(user):
        mapping = {"paul": "obs1", "emilie": "obs2"}
        return mapping[user["username"]]

    mock_handler.get_obs_user_from_keycloak_user.side_effect = mock_get_obs_user

    # Mock roles (empty lists for simplicity)
    def mock_get_roles(user_id):
        return []

    mock_handler.get_keycloak_user_roles.side_effect = mock_get_roles

    # Patch get_keycloak_handler to return our mock
    mocker.patch("rs_server_osam.tasks.get_keycloak_handler", return_value=mock_handler)

    # --- Test initial mapping ---
    expected_initial_map = {
        "paul": {"keycloak_attribute": "obs1", "keycloak_roles": []},
        "emilie": {"keycloak_attribute": "obs2", "keycloak_roles": []},
    }

    assert build_users_data_map() == expected_initial_map

    # --- Test updated values ---
    def mock_get_obs_user_updated(user):
        mapping = {"paul": "updated_obs_value_0", "emilie": "updated_obs_value_1"}
        return mapping[user["username"]]

    mock_handler.get_obs_user_from_keycloak_user.side_effect = mock_get_obs_user_updated

    expected_updated_map = {
        "paul": {"keycloak_attribute": "updated_obs_value_0", "keycloak_roles": []},
        "emilie": {"keycloak_attribute": "updated_obs_value_1", "keycloak_roles": []},
    }

    assert build_users_data_map() == expected_updated_map


@pytest.mark.parametrize(
    "user, user_info, expected",
    [
        (
            "paul",
            {"keycloak_roles": ["rs_catalog_paul:s1-l1_read"]},
            {
                "read": sorted(
                    [
                        "rspython-ops-catalog-paul/paul/s1-l1/",
                        "rspython-ops-catalog-default-s1-l1/paul/s1-l1/",
                    ],
                ),
                "read_download": sorted(
                    [],
                ),
                "write_download": sorted(
                    [
                        "rspython-ops-catalog/paul/*/",
                    ],
                ),
            },
        ),
        (
            "copernicus",
            {"keycloak_roles": ["rs_catalog_copernicus:s1-aux_download"]},
            {
                "read": [],
                "read_download": sorted(
                    [
                        "rspython-ops-catalog-copernicus-s1-aux-infinite/copernicus/s1-aux/",
                        "rspython-ops-catalog-copernicus-s1-aux/copernicus/s1-aux/",
                    ],
                ),
                "write_download": sorted(
                    [
                        "rspython-ops-catalog/copernicus/*/",
                    ],
                ),
            },
        ),
        (
            "copernicus-s3",
            {"keycloak_roles": ["rs_catalog_copernicus:ax___fro_ax_download"]},
            {
                "read": [],
                "read_download": sorted(
                    [
                        "prip-rs-sentinel-3-s03-aux/copernicus/ax___fro_ax/",
                        "rspython-ops-catalog/copernicus/ax___fro_ax/",
                    ],
                ),
                "write_download": sorted(
                    [
                        "rspython-ops-catalog/copernicus-s3/*/",
                    ],
                ),
            },
        ),
        (
            "emilie",
            {"keycloak_roles": ["rs_catalog_emilie:s1-aux_download"]},
            {
                "read": [],
                "read_download": sorted(
                    [
                        "rspython-ops-catalog-emilie-s1-aux-infinite/emilie/s1-aux/",
                    ],
                ),
                "write_download": sorted(
                    [
                        "rspython-ops-catalog/emilie/*/",
                    ],
                ),
            },
        ),
        (
            "emilie",
            {"keycloak_roles": ["rs_catalog_emilie:*_download"]},
            {
                "read": [],
                "read_download": sorted(
                    [
                        "rspython-ops-catalog-default-s1-l1/emilie/*/",
                        "rspython-ops-catalog-emilie-s1-aux-infinite/emilie/*/",
                    ],
                ),
                "write_download": sorted(
                    [
                        "rspython-ops-catalog/emilie/*/",
                    ],
                ),
            },
        ),
        (
            "copernicus",
            {"keycloak_roles": ["rs_catalog_copernicus:s1-l1_write"]},
            {
                "read": [],
                "read_download": sorted(
                    [],
                ),
                "write_download": sorted(
                    [
                        "rspython-ops-catalog-copernicus-s1-l1/copernicus/s1-l1/",
                        "rspython-ops-catalog-default-s1-l1/copernicus/s1-l1/",
                        "rspython-ops-catalog/copernicus/*/",
                    ],
                ),
            },
        ),
        # Testcase compliant with rspy604 example, note that duplicates are not showed.
        # Also, as per priority list, if a user have permission to write_download in rspython-ops-catalog/paul/s1-l1/
        # it also have read, read_download permission, even if not mentioned in that list.
        (
            "paul",
            {"keycloak_roles": ["rs_catalog_paul:s1-l1_write"]},
            {
                "read": [],
                "read_download": sorted(
                    [],
                ),
                "write_download": sorted(
                    [
                        "rspython-ops-catalog-default-s1-l1/paul/s1-l1/",
                        "rspython-ops-catalog-paul/paul/s1-l1/",
                        "rspython-ops-catalog/paul/*/",
                    ],
                ),
            },
        ),
        (
            "paul",
            {
                "keycloak_roles": [
                    "rs_catalog_*:s1-l1_read",
                    "rs_catalog_paul:s1-l1_write",
                    "rs_catalog_paul:s1-l1_download",
                    "rs_catalog_emilie:*_download",
                ],
            },
            {
                "read": sorted(
                    [
                        "rspython-ops-catalog-copernicus-s1-l1/*/s1-l1/",
                        "rspython-ops-catalog-default-s1-l1/*/s1-l1/",
                        "rspython-ops-catalog-paul/*/s1-l1/",
                        "rspython-ops-catalog/*/s1-l1/",
                    ],
                ),
                "read_download": sorted(
                    [
                        "rspython-ops-catalog-default-s1-l1/emilie/*/",
                        "rspython-ops-catalog-emilie-s1-aux-infinite/emilie/*/",
                        "rspython-ops-catalog/emilie/*/",
                    ],
                ),
                "write_download": sorted(
                    [
                        "rspython-ops-catalog-default-s1-l1/paul/s1-l1/",
                        "rspython-ops-catalog-paul/paul/s1-l1/",
                        "rspython-ops-catalog/paul/*/",
                    ],
                ),
            },
        ),
        # Testcase when the roles from the keycloak are not compliant.
        # Note: the injected rs_catalog_testuser:*_read/write/download roles still produce paths.
        (
            "testuser",
            {"keycloak_roles": ["rsnotcompliant"]},
            {
                "read": [],
                "read_download": sorted(
                    [],
                ),
                "write_download": sorted(
                    [
                        "rspython-ops-catalog/testuser/*/",
                    ],
                ),
            },
        ),
    ],
)
def test_build_s3_rights(user, user_info, expected):
    """Test build s3 rights"""
    assert build_s3_rights(user, user_info) == expected


@pytest.mark.parametrize(
    "s3_rights, expected",
    [
        (
            {
                "read": [
                    "rspython-ops-catalog-paul/paul/s1-l1/",
                    "rspython-ops-catalog-default-s1-l1/paul/s1-l1/",
                    "rspython-ops-catalog/paul/s1-l1/",
                ],
                "read_download": [],
                "write_download": [],
            },
            {
                "Version": "2025-01-01",
                "Statement": [
                    {
                        "Effect": "Allow",
                        "Action": [
                            "s3:ListMultipartUploadParts",
                        ],
                        "Resource": [
                            "arn:aws:s3:::rspython-ops-catalog-paul/paul/s1-l1/*",
                            "arn:aws:s3:::rspython-ops-catalog-default-s1-l1/paul/s1-l1/*",
                            "arn:aws:s3:::rspython-ops-catalog/paul/s1-l1/*",
                        ],
                    },
                    {
                        "Sid": "ListBucketSentinel",
                        "Effect": "Allow",
                        "Action": ["s3:ListBucket"],
                        "Resource": [
                            "arn:aws:s3:::rspython-ops-catalog-paul",
                            "arn:aws:s3:::rspython-ops-catalog-default-s1-l1",
                            "arn:aws:s3:::rspython-ops-catalog",
                        ],
                        "Condition": {"StringLike": {"s3:prefix": ["paul/s1-l1/*"]}},
                    },
                    {
                        "Sid": "BucketLevelActions",
                        "Effect": "Allow",
                        "Action": ["s3:GetBucketLocation", "s3:ListBucketMultipartUploads"],
                        "Resource": [
                            "arn:aws:s3:::rspython-ops-catalog-paul",
                            "arn:aws:s3:::rspython-ops-catalog-default-s1-l1",
                            "arn:aws:s3:::rspython-ops-catalog",
                        ],
                    },
                ],
            },
        ),
        (
            {
                "read": [],
                "read_download": [
                    "rspython-ops-catalog/copernicus/s1-aux/",
                    "rspython-ops-catalog-copernicus-s1-aux/copernicus/s1-aux/",
                    "rspython-ops-catalog-copernicus-s1-aux-infinite/copernicus/s1-aux/",
                ],
                "write_download": [],
            },
            {
                "Version": "2025-01-01",
                "Statement": [
                    {
                        "Effect": "Allow",
                        "Action": [
                            "s3:GetObject",
                            "s3:ListMultipartUploadParts",
                        ],
                        "Resource": [
                            "arn:aws:s3:::rspython-ops-catalog/copernicus/s1-aux/*",
                            "arn:aws:s3:::rspython-ops-catalog-copernicus-s1-aux/copernicus/s1-aux/*",
                            "arn:aws:s3:::rspython-ops-catalog-copernicus-s1-aux-infinite/copernicus/s1-aux/*",
                        ],
                    },
                    {
                        "Sid": "ListBucketSentinel",
                        "Effect": "Allow",
                        "Action": ["s3:ListBucket"],
                        "Resource": [
                            "arn:aws:s3:::rspython-ops-catalog",
                            "arn:aws:s3:::rspython-ops-catalog-copernicus-s1-aux",
                            "arn:aws:s3:::rspython-ops-catalog-copernicus-s1-aux-infinite",
                        ],
                        "Condition": {"StringLike": {"s3:prefix": ["copernicus/s1-aux/*"]}},
                    },
                    {
                        "Sid": "BucketLevelActions",
                        "Effect": "Allow",
                        "Action": ["s3:GetBucketLocation", "s3:ListBucketMultipartUploads"],
                        "Resource": [
                            "arn:aws:s3:::rspython-ops-catalog",
                            "arn:aws:s3:::rspython-ops-catalog-copernicus-s1-aux",
                            "arn:aws:s3:::rspython-ops-catalog-copernicus-s1-aux-infinite",
                        ],
                    },
                ],
            },
        ),
        (
            {
                "read": [],
                "read_download": [],
                "write_download": [
                    "rspython-ops-catalog/copernicus/s1-l1/",
                    "rspython-ops-catalog-copernicus-s1-l1/copernicus/s1-l1/",
                    "rspython-ops-catalog-default-s1-l1/copernicus/s1-l1/",
                ],
            },
            {
                "Version": "2025-01-01",
                "Statement": [
                    {
                        "Effect": "Allow",
                        "Action": [
                            "s3:GetObject",
                            "s3:PutObject",
                            "s3:DeleteObject",
                            "s3:ListMultipartUploadParts",
                            "s3:AbortMultipartUpload",
                        ],
                        "Resource": [
                            "arn:aws:s3:::rspython-ops-catalog/copernicus/s1-l1/*",
                            "arn:aws:s3:::rspython-ops-catalog-copernicus-s1-l1/copernicus/s1-l1/*",
                            "arn:aws:s3:::rspython-ops-catalog-default-s1-l1/copernicus/s1-l1/*",
                        ],
                    },
                    {
                        "Sid": "ListBucketSentinel",
                        "Effect": "Allow",
                        "Action": ["s3:ListBucket"],
                        "Resource": [
                            "arn:aws:s3:::rspython-ops-catalog",
                            "arn:aws:s3:::rspython-ops-catalog-copernicus-s1-l1",
                            "arn:aws:s3:::rspython-ops-catalog-default-s1-l1",
                        ],
                        "Condition": {"StringLike": {"s3:prefix": ["copernicus/s1-l1/*"]}},
                    },
                    {
                        "Sid": "BucketLevelActions",
                        "Effect": "Allow",
                        "Action": ["s3:GetBucketLocation", "s3:ListBucketMultipartUploads"],
                        "Resource": [
                            "arn:aws:s3:::rspython-ops-catalog",
                            "arn:aws:s3:::rspython-ops-catalog-copernicus-s1-l1",
                            "arn:aws:s3:::rspython-ops-catalog-default-s1-l1",
                        ],
                    },
                ],
            },
        ),
        (
            {
                "read": [
                    "rspython-ops-catalog/*/s1-l1/",
                    "rspython-ops-catalog-copernicus-s1-l1/*/s1-l1/",
                    "rspython-ops-catalog-default-s1-l1/*/s1-l1/",
                ],
                "read_download": [
                    "rspython-ops-catalog/paul/s1-l1/",
                    "rspython-ops-catalog-default-s1-l1/paul/s1-l1/",
                    "rspython-ops-catalog/emilie/*/",
                    "rspython-ops-catalog-emilie-s1-aux-infinite/emilie/*/",
                    "rspython-ops-catalog-default-s1-l1/emilie/*/",
                ],
                "write_download": [
                    "rspython-ops-catalog/paul/s1-l1/",
                    "rspython-ops-catalog-default-s1-l1/paul/s1-l1/",
                ],
            },
            {
                "Version": "2025-01-01",
                "Statement": [
                    {
                        "Effect": "Allow",
                        "Action": [
                            "s3:ListMultipartUploadParts",
                        ],
                        "Resource": [
                            "arn:aws:s3:::rspython-ops-catalog/*",
                            "arn:aws:s3:::rspython-ops-catalog-copernicus-s1-l1/*",
                            "arn:aws:s3:::rspython-ops-catalog-default-s1-l1/*",
                        ],
                    },
                    {
                        "Effect": "Allow",
                        "Action": [
                            "s3:GetObject",
                            "s3:ListMultipartUploadParts",
                        ],
                        "Resource": [
                            "arn:aws:s3:::rspython-ops-catalog/paul/s1-l1/*",
                            "arn:aws:s3:::rspython-ops-catalog-default-s1-l1/paul/s1-l1/*",
                            "arn:aws:s3:::rspython-ops-catalog/emilie/*",
                            "arn:aws:s3:::rspython-ops-catalog-emilie-s1-aux-infinite/emilie/*",
                            "arn:aws:s3:::rspython-ops-catalog-default-s1-l1/emilie/*",
                        ],
                    },
                    {
                        "Effect": "Allow",
                        "Action": [
                            "s3:GetObject",
                            "s3:PutObject",
                            "s3:DeleteObject",
                            "s3:ListMultipartUploadParts",
                            "s3:AbortMultipartUpload",
                        ],
                        "Resource": [
                            "arn:aws:s3:::rspython-ops-catalog/paul/s1-l1/*",
                            "arn:aws:s3:::rspython-ops-catalog-default-s1-l1/paul/s1-l1/*",
                        ],
                    },
                    {
                        "Sid": "ListBucketSentinel",
                        "Effect": "Allow",
                        "Action": ["s3:ListBucket"],
                        "Resource": [
                            "arn:aws:s3:::rspython-ops-catalog",
                            "arn:aws:s3:::rspython-ops-catalog-default-s1-l1",
                        ],
                        "Condition": {"StringLike": {"s3:prefix": ["*/s1-l1/*", "paul/s1-l1/*", "emilie/*"]}},
                    },
                    {
                        "Sid": "ListBucketSentinel",
                        "Effect": "Allow",
                        "Action": ["s3:ListBucket"],
                        "Resource": "arn:aws:s3:::rspython-ops-catalog-copernicus-s1-l1",
                        "Condition": {"StringLike": {"s3:prefix": ["*/s1-l1/*"]}},
                    },
                    {
                        "Sid": "ListBucketSentinel",
                        "Effect": "Allow",
                        "Action": ["s3:ListBucket"],
                        "Resource": "arn:aws:s3:::rspython-ops-catalog-emilie-s1-aux-infinite",
                        "Condition": {"StringLike": {"s3:prefix": ["emilie/*"]}},
                    },
                    {
                        "Sid": "BucketLevelActions",
                        "Effect": "Allow",
                        "Action": ["s3:GetBucketLocation", "s3:ListBucketMultipartUploads"],
                        "Resource": [
                            "arn:aws:s3:::rspython-ops-catalog",
                            "arn:aws:s3:::rspython-ops-catalog-copernicus-s1-l1",
                            "arn:aws:s3:::rspython-ops-catalog-default-s1-l1",
                            "arn:aws:s3:::rspython-ops-catalog-emilie-s1-aux-infinite",
                        ],
                    },
                ],
            },
        ),
        (
            {
                "read": [
                    "rspython-ops-catalog-paul/*/*/",
                ],
                "read_download": [],
                "write_download": [],
            },
            {
                "Version": "2025-01-01",
                "Statement": [
                    {
                        "Effect": "Allow",
                        "Action": [
                            "s3:ListMultipartUploadParts",
                        ],
                        "Resource": [
                            "arn:aws:s3:::rspython-ops-catalog-paul/*",
                        ],
                    },
                    {
                        "Sid": "ListBucketSentinel",
                        "Effect": "Allow",
                        "Action": ["s3:ListBucket"],
                        "Resource": "arn:aws:s3:::rspython-ops-catalog-paul",
                        "Condition": {"StringLike": {"s3:prefix": ["*/*"]}},
                    },
                    {
                        "Sid": "BucketLevelActions",
                        "Effect": "Allow",
                        "Action": ["s3:GetBucketLocation", "s3:ListBucketMultipartUploads"],
                        "Resource": [
                            "arn:aws:s3:::rspython-ops-catalog-paul",
                        ],
                    },
                ],
            },
        ),
        (
            {
                "read": [
                    "rspython-ops-catalog/no_collection",
                    "rspython-ops-catalog-paul/*/*/",
                ],
                "read_download": [],
                "write_download": [],
            },
            {
                "Version": "2025-01-01",
                "Statement": [
                    {
                        "Effect": "Allow",
                        "Action": [
                            "s3:ListMultipartUploadParts",
                        ],
                        "Resource": [
                            "arn:aws:s3:::rspython-ops-catalog-paul/*",
                        ],
                    },
                    {
                        "Sid": "ListBucketSentinel",
                        "Effect": "Allow",
                        "Action": ["s3:ListBucket"],
                        "Resource": "arn:aws:s3:::rspython-ops-catalog-paul",
                        "Condition": {"StringLike": {"s3:prefix": ["*/*"]}},
                    },
                    {
                        "Sid": "BucketLevelActions",
                        "Effect": "Allow",
                        "Action": ["s3:GetBucketLocation", "s3:ListBucketMultipartUploads"],
                        "Resource": ["arn:aws:s3:::rspython-ops-catalog-paul"],
                    },
                ],
            },
        ),
    ],
)
@patch("rs_server_osam.tasks.datetime")
def test_update_s3_rights_lists(mock_datetime, s3_rights, expected):
    """Test build s3 rights"""
    mock_datetime.now.return_value = datetime(2025, 1, 1)
    print("=== EXPECTED ===")
    pprint(expected)
    print("=== COMPUTED ===")
    pprint(update_s3_rights_lists(s3_rights))
    assert update_s3_rights_lists(s3_rights) == expected


@pytest.mark.usefixtures("mock_ovh_handler", "mock_keycloak_handler")
class TestCreateObsUser:  # pylint: disable =too-few-public-methods
    """Will be added soon"""

    def __init__(self):
        return


@pytest.mark.usefixtures("mock_ovh_handler", "mock_keycloak_handler")
class TestDeleteObsUser:
    """
    Unit tests for the function `delete_obs_user_account_if_not_used_by_keycloak_account`.

    This test suite verifies that:
    - The function skips deletion if the OBS user description does not contain the expected
      DESCRIPTION_TEMPLATE marker, without %keycloak-user% placehold.
    - No deletion occurs if the OBS user is linked to an existing Keycloak user.
    - The function deletes the OBS user when it is not linked to any Keycloak user and the
      description matches the expected template.
    - No deletion occurs if the OBS user is not linked but the description does not match the template.

    External dependencies like `get_keycloak_user_from_description`, `create_description_from_template`,
    and `get_ovh_handler` are mocked to isolate the function behavior.
    """

    @patch("rs_server_osam.tasks.get_keycloak_user_from_description")
    @patch("rs_server_osam.tasks.create_description_from_template")
    @patch("rs_server_osam.tasks.get_ovh_handler")
    def test_skip_if_not_osam_user(
        self,
        mock_get_ovh_handler,
        mock_create_description,
        mock_get_keycloak_user,
    ):
        """User description does NOT contain DESCRIPTION_TEMPLATE (without %keycloak-user%) → skip deletion"""
        obs_user = {
            "username": "not_osam_user",
            "description": "some unrelated description",
            "id": "obs999",
        }
        with patch("rs_server_osam.utils.tools.DESCRIPTION_TEMPLATE", "## linked to keycloak user %keycloak-user%"):
            delete_obs_user_account_if_not_used_by_keycloak_account(obs_user, [])

        mock_get_keycloak_user.assert_not_called()
        mock_create_description.assert_not_called()
        mock_get_ovh_handler.assert_not_called()

    @patch("rs_server_osam.tasks.get_keycloak_user_from_description")
    @patch("rs_server_osam.tasks.get_ovh_handler")
    def test_skip_if_user_created_from_another_platform(
        self,
        mock_get_ovh_handler,
        mock_get_keycloak_user,
    ):
        """User description contains DESCRIPTION_TEMPLATE but contains more info → skip deletion"""
        keycloak_users = [
            {"username": "emilie"},
        ]

        mock_get_keycloak_user.return_value = "paul"
        obs_user = {
            "username": "user_created_from_another_platform",
            "description": "## linked to keycloak user paul from platform XYZ",
            "id": "obs999",
        }
        with patch("rs_server_osam.utils.tools.DESCRIPTION_TEMPLATE", "## linked to keycloak user %keycloak-user%"):
            delete_obs_user_account_if_not_used_by_keycloak_account(obs_user, keycloak_users)

        mock_get_ovh_handler.assert_not_called()

        with patch(
            "rs_server_osam.utils.tools.DESCRIPTION_TEMPLATE",
            "## linked to keycloak user %keycloak-user% from platform ANOTHER",
        ):
            delete_obs_user_account_if_not_used_by_keycloak_account(obs_user, keycloak_users)

        mock_get_ovh_handler.assert_not_called()

    @patch("rs_server_osam.tasks.get_keycloak_user_from_description")
    @patch("rs_server_osam.tasks.create_description_from_template")
    @patch("rs_server_osam.tasks.get_ovh_handler")
    def test_user_linked_to_keycloak_user_no_deletion(
        self,
        mock_get_ovh_handler,
        mock_create_description,
        mock_get_keycloak_user,
    ):
        """User is correctly linked to keycloak, skip"""
        obs_user = {
            "username": "obs_user_for_existing_keycloak_user",
            "description": "## linked to keycloak user paul",
            "id": "obs1",
        }
        keycloak_users = [
            {"username": "paul"},
            {"username": "emilie"},
        ]

        mock_get_keycloak_user.return_value = "paul"

        with patch("rs_server_osam.utils.tools.DESCRIPTION_TEMPLATE", "## linked to keycloak user %keycloak-user%"):
            delete_obs_user_account_if_not_used_by_keycloak_account(obs_user, keycloak_users)

        mock_get_keycloak_user.assert_called_once_with(obs_user["description"], template=DESCRIPTION_TEMPLATE)
        mock_create_description.assert_not_called()
        mock_get_ovh_handler.assert_not_called()

    @patch("rs_server_osam.tasks.get_keycloak_user_from_description")
    @patch("rs_server_osam.tasks.create_description_from_template")
    @patch("rs_server_osam.tasks.get_ovh_handler")
    def test_user_not_linked_and_description_matches_deletes(
        self,
        mock_get_ovh_handler,
        mock_create_description,
        mock_get_keycloak_user,
    ):
        """Test user does not exist in keycloak and description match -> delete"""
        obs_user = {
            "username": "obs_user_for_unexisting_keycloak_user",
            "description": "## linked to keycloak user 99999",
            "id": "obs2",
        }
        keycloak_users = [
            {"username": "paul"},
            {"username": "emilie"},
        ]

        mock_get_keycloak_user.return_value = "99999"
        mock_create_description.return_value = obs_user["description"]
        mock_ovh_handler_instance = MagicMock()
        mock_get_ovh_handler.return_value = mock_ovh_handler_instance

        with patch("rs_server_osam.utils.tools.DESCRIPTION_TEMPLATE", "## linked to keycloak user %keycloak-user%"):
            delete_obs_user_account_if_not_used_by_keycloak_account(obs_user, keycloak_users)

        mock_get_keycloak_user.assert_called_once_with(obs_user["description"], template=DESCRIPTION_TEMPLATE)
        mock_create_description.assert_called_once_with("99999", template=DESCRIPTION_TEMPLATE)
        mock_ovh_handler_instance.delete_user.assert_called_once_with(obs_user["id"])

    @patch("rs_server_osam.tasks.get_keycloak_user_from_description")
    @patch("rs_server_osam.tasks.create_description_from_template")
    @patch("rs_server_osam.tasks.get_ovh_handler")
    def test_user_not_linked_but_description_differs_no_deletion(
        self,
        mock_get_ovh_handler,
        mock_create_description,
        mock_get_keycloak_user,
    ):
        """Test user doesn't exist in keycloak but description doesnt match -> skip"""
        obs_user = {
            "username": "obs_user_for_unexisting_keycloak_user",
            "description": "## linked to keycloak user 99999",
            "id": "obs2",
        }
        keycloak_users = [
            {"username": "paul"},
            {"username": "emilie"},
        ]

        mock_get_keycloak_user.return_value = "99999"
        mock_create_description.return_value = "different description"
        mock_ovh_handler_instance = MagicMock()
        mock_get_ovh_handler.return_value = mock_ovh_handler_instance

        with patch("rs_server_osam.utils.tools.DESCRIPTION_TEMPLATE", "## linked to keycloak user %keycloak-user%"):
            delete_obs_user_account_if_not_used_by_keycloak_account(obs_user, keycloak_users)

        mock_get_keycloak_user.assert_called_once_with(obs_user["description"], template=DESCRIPTION_TEMPLATE)
        mock_create_description.assert_called_once_with("99999", template=DESCRIPTION_TEMPLATE)
        mock_ovh_handler_instance.delete_user.assert_not_called()


@pytest.mark.parametrize(
    "obs_user_present, access_key_present, raise_exception, expected_result",
    [
        # 1. Success: credentials returned
        (
            True,
            True,
            False,
            {"access_key": "ak123", "secret_key": "sk123", "endpoint": "endpoint123", "region": "region123"},
        ),
        # 2. OBS user found but no access key
        (True, False, False, "Error reading user obs_test from OVH."),
        # 3. OBS user not found
        (False, False, False, "No s3 credentials associated with obs_test"),
        # 4. Exception raised during processing
        (True, True, True, "Simulated failure"),
    ],
    ids=["ok", "ko1", "ko2", "ko3"],
)
@patch("rs_server_osam.tasks.get_ovh_handler")
@patch("rs_server_osam.tasks.get_keycloak_handler")
def test_get_user_s3_credentials(
    mock_get_keycloak_handler,
    mock_get_ovh_handler,
    obs_user_present,
    access_key_present,
    raise_exception,
    expected_result,
    monkeypatch,
):
    """Test cases for get_s3_credentials"""
    monkeypatch.setenv("S3_ENDPOINT", "endpoint123")
    monkeypatch.setenv("S3_REGION", "region123")
    user = "obs_test"

    # Setup mock Keycloak handler
    mock_keycloak_instance = MagicMock()
    mock_keycloak_instance.get_obs_user_from_keycloak_username.return_value = (
        {"id": "obs-user-id", "username": user} if obs_user_present else None
    )
    mock_get_keycloak_handler.return_value = mock_keycloak_instance

    # Setup mock OVH handler
    mock_ovh_instance = MagicMock()
    if obs_user_present and not raise_exception:
        mock_ovh_instance.get_user_s3_access_key.return_value = "ak123" if access_key_present else None
        if access_key_present:
            mock_ovh_instance.get_user_s3_secret_key.return_value = "sk123"
    elif raise_exception:
        mock_ovh_instance.get_user_s3_access_key.side_effect = Exception(expected_result)

    mock_get_ovh_handler.return_value = mock_ovh_instance

    nominal_case = obs_user_present and access_key_present and (not raise_exception)

    # Error cases
    if not nominal_case:
        with pytest.raises(RuntimeError) as e_info:
            get_user_s3_credentials(user)
        assert expected_result == str(e_info.value.__cause__)
        return

    # Nominal case
    result = get_user_s3_credentials(user)
    assert result == expected_result

    # This function called internally by get_user_s3_credentials has been called once
    assert mock_keycloak_instance.get_obs_user_from_keycloak_username.call_count == 1

    # If we call the function a second time, the call count is still one, because of the cache
    result = get_user_s3_credentials(user)
    assert result == expected_result
    assert mock_keycloak_instance.get_obs_user_from_keycloak_username.call_count == 1


@pytest.mark.parametrize(
    "obs_user_present, access_policy, raise_exception, expected_result",
    [
        # 1. Success: access policy applied
        (
            True,
            {"access_policy": "value"},
            False,
            (
                True,
                {"detail": "S3 access policy applied for the OVH account associated with the Keycloak user obs_test"},
            ),
        ),
        # 2. OBS user not found
        (
            False,
            {},
            False,
            (
                False,
                {
                    "detail": "Failed to apply the access policy to the OVH account "
                    "associated with the Keycloak account obs_test. No OVH account is associated with this "
                    "Keycloak account (missing 'obs-user' attribute).",
                },
            ),
        ),
        # 3. Exception raised during processing
        (
            True,
            None,
            True,
            (
                False,
                {
                    "detail": "Failed to apply the access policy to the OVH account "
                    "associated with the Keycloak account obs_test. Exception raised",
                },
            ),
        ),
    ],
)
@patch("rs_server_osam.tasks.get_ovh_handler")
@patch("rs_server_osam.tasks.get_keycloak_handler")
def test_apply_user_access_policy(
    mock_get_keycloak_handler,
    mock_get_ovh_handler,
    obs_user_present,
    access_policy,
    raise_exception,
    expected_result,
):
    """Test cases for get_s3_credentials"""
    user = "obs_test"

    # Setup mock Keycloak handler
    mock_keycloak_instance = MagicMock()
    mock_keycloak_instance.get_obs_user_from_keycloak_username.return_value = (
        {"id": "obs-user-id", "username": user} if obs_user_present else None
    )
    mock_get_keycloak_handler.return_value = mock_keycloak_instance

    # Setup mock OVH handler
    mock_ovh_instance = MagicMock()
    if not raise_exception:
        mock_ovh_instance.apply_user_access_policy.return_value = None
    else:
        mock_ovh_instance.apply_user_access_policy.side_effect = BadParametersError("Exception raised")

    mock_get_ovh_handler.return_value = mock_ovh_instance

    result = apply_user_access_policy(user, access_policy)
    assert result == expected_result


@pytest.mark.parametrize(
    "bucket, user, initial_read, initial_write, initial_download, expected_read, expected_write, expected_download",
    [
        # Standard case: empty initial sets
        (
            "my-bucket",
            "alice",
            set(),
            set(),
            set(),
            {"my-bucket/alice/*/"},
            {"my-bucket/alice/*/"},
            {"my-bucket/alice/*/"},
        ),
        # Case with existing paths: only add missing ones
        (
            "my-bucket",
            "bob",
            {"other-path/"},
            {"my-bucket/bob/*/"},  # Already exists in write
            set(),
            {"other-path/", "my-bucket/bob/*/"},
            {"my-bucket/bob/*/"},
            {"my-bucket/bob/*/"},
        ),
        # Case with spaces in bucket name: verify strip()
        (
            "  spaced-bucket  ",
            "charlie",
            set(),
            set(),
            set(),
            {"spaced-bucket/charlie/*/"},
            {"spaced-bucket/charlie/*/"},
            {"spaced-bucket/charlie/*/"},
        ),
    ],
)
def test_add_default_bucket_access(
    bucket,
    user,
    initial_read,
    initial_write,
    initial_download,
    expected_read,
    expected_write,
    expected_download,
):
    """Unit tests for add_default_bucket_access"""
    read_set = initial_read.copy()
    write_set = initial_write.copy()
    download_set = initial_download.copy()

    add_default_bucket_access(bucket, user, read_set, write_set, download_set)

    assert read_set == expected_read
    assert write_set == expected_write
    assert download_set == expected_download


@pytest.mark.parametrize(
    "paths, covering_paths, expected",
    [
        # No wildcard: nothing to remove
        ({"b/o/c1/", "b/o/c2/"}, None, {"b/o/c1/", "b/o/c2/"}),
        # The collection paths are covered by the owner wildcard path of the same bucket
        ({"b/o/*/", "b/o/c1/", "b/o/c2/", "b2/o/c1/"}, None, {"b/o/*/", "b2/o/c1/"}),
        # Another owner or another bucket is not covered
        ({"b/o/*/", "b/o2/c1/", "b2/o/c1/"}, None, {"b/o/*/", "b/o2/c1/", "b2/o/c1/"}),
        # A wildcard owner covers the same collection of every owner, and a narrower wildcard path
        ({"b/*/c1/", "b/o/c1/", "b/o/*/", "b/*/*/"}, None, {"b/*/*/"}),
        # The paths of a higher access level are removed, and their wildcards cover the other paths
        ({"b/o/c1/", "b/o/c2/", "b2/o/c1/"}, {"b/o/c1/", "b2/o/*/"}, {"b/o/c2/"}),
        # Partial collection wildcard
        ({"b/o/s1_*/", "b/o/s1_l0/", "b/o/s2_l0/"}, None, {"b/o/s1_*/", "b/o/s2_l0/"}),
    ],
)
def test_remove_covered_paths(paths, covering_paths, expected):
    """Unit tests for remove_covered_paths"""
    assert remove_covered_paths(paths, covering_paths) == expected


def test_user_policy_size_with_one_role_per_collection(mocker):
    """
    A user with one role per collection must not get one access path per collection in the
    buckets that accept all collections (e.g. the playground): its default <bucket>/<user>/*/
    access path already grants them. The OVH user policy must stay under its size limit.
    """
    nb_collections = 300
    configmap = [
        ["*", "*", "*", "120", "prip-rs-playground"],
        ["validator", "benchmark_s1_input", "*", "7300", "benchmark-rs-input"],
        ["validator", "benchmark_s1_output", "*", "60", "benchmark-rs-output"],
    ]
    mocker.patch("rs_server_osam.tasks.load_configmap_data", return_value=configmap)
    mocker.patch("rs_server_osam.utils.tools.load_configmap_data", return_value=configmap)
    collections = ["benchmark_s1_input", "benchmark_s1_output"] + [f"collection_{i}" for i in range(nb_collections)]
    roles = [
        f"rs_catalog_validator:{collection}_{op}" for collection in collections for op in ("read", "write", "download")
    ]

    s3_rights = build_s3_rights("validator", {"keycloak_roles": roles})

    assert s3_rights == {
        "read": [],
        "read_download": [],
        "write_download": [
            "benchmark-rs-input/validator/benchmark_s1_input/",
            "benchmark-rs-output/validator/benchmark_s1_output/",
            "prip-rs-playground/validator/*/",
        ],
    }
    policy = update_s3_rights_lists(s3_rights)
    list_bucket_prefixes = {
        prefix
        for statement in policy["Statement"]
        if statement.get("Sid") == "ListBucketSentinel"
        for prefix in statement["Condition"]["StringLike"]["s3:prefix"]
    }
    assert list_bucket_prefixes == {"validator/*", "validator/benchmark_s1_input/*", "validator/benchmark_s1_output/*"}
    # OVH limit: 20,480 characters, excluding <CR>, <TAB> and <SPACE>
    assert len(re.sub(r"[ \t\r\n]", "", json.dumps(policy, indent=4))) < 20480


def test_build_s3_rights_logs_roles_matches_and_reduction(mocker):
    """
    The Keycloak roles, the configmap line matched by each role, and the S3 rights before and after
    the reduction must be logged.
    """
    configmap = [
        ["*", "*", "*", "120", "prip-rs-playground"],
        ["paul", "s1-l1", "*", "100", "bucket-paul"],
    ]
    mocker.patch("rs_server_osam.tasks.load_configmap_data", return_value=configmap)
    mock_logger = mocker.patch("rs_server_osam.tasks.logger")
    mock_tools_logger = mocker.patch("rs_server_osam.utils.tools.logger")
    roles = ["rs_osam_update", "rs_catalog_paul:s1-l1_read", "rs_catalog_paul:s1-l1_write"]

    s3_rights = build_s3_rights("paul", {"keycloak_roles": roles})

    assert s3_rights == {
        "read": [],
        "read_download": [],
        "write_download": ["bucket-paul/paul/s1-l1/", "prip-rs-playground/paul/*/"],
    }
    infos = [call.args[0] for call in mock_logger.info.call_args_list]
    assert f"Keycloak roles of user paul: {sorted(roles)}" in infos
    assert any("from the configmap line 1: *,*,*,120,prip-rs-playground" in msg for msg in infos)
    tools_infos = [call.args[0] for call in mock_tools_logger.info.call_args_list]
    for op in ("read", "write"):
        assert (
            f"Role 'rs_catalog_paul:s1-l1_{op}' matches the configmap line 1: *,*,*,120,prip-rs-playground "
            "=> prip-rs-playground/paul/s1-l1/"
        ) in tools_infos
        assert (
            f"Role 'rs_catalog_paul:s1-l1_{op}' matches the configmap line 2: paul,s1-l1,*,100,bucket-paul "
            "=> bucket-paul/paul/s1-l1/"
        ) in tools_infos
    before = next(msg for msg in infos if "before reduction" in msg)
    after = next(msg for msg in infos if "after reduction" in msg)
    removed = next(msg for msg in infos if "removed by the reduction" in msg)
    # Single-line messages, else Loki splits them into one entry per line
    assert not any("\n" in msg for msg in (before, after, removed))
    assert json.loads(before.split(": ", 1)[1]) == {
        "read": ["bucket-paul/paul/s1-l1/", "prip-rs-playground/paul/*/", "prip-rs-playground/paul/s1-l1/"],
        "read_download": ["prip-rs-playground/paul/*/"],
        "write_download": ["bucket-paul/paul/s1-l1/", "prip-rs-playground/paul/*/", "prip-rs-playground/paul/s1-l1/"],
    }
    assert json.loads(after.split(": ", 1)[1]) == s3_rights
    assert json.loads(removed.split(": ", 1)[1]) == {
        "read": ["bucket-paul/paul/s1-l1/", "prip-rs-playground/paul/*/", "prip-rs-playground/paul/s1-l1/"],
        "read_download": ["prip-rs-playground/paul/*/"],
        "write_download": ["prip-rs-playground/paul/s1-l1/"],
    }
    mock_logger.error.assert_not_called()
    mock_tools_logger.error.assert_not_called()


def test_build_s3_rights_logs_unknown_operation(mocker):
    """A role with an unknown operation gives no S3 access right: this must be logged as an error."""
    mocker.patch("rs_server_osam.tasks.load_configmap_data", return_value=[["*", "*", "*", "120", "bucket"]])
    mock_logger = mocker.patch("rs_server_osam.tasks.logger")

    s3_rights = build_s3_rights("paul", {"keycloak_roles": ["rs_catalog_paul:s1-l1_delete"]})

    assert s3_rights["read"] == [] and s3_rights["read_download"] == []
    mock_logger.error.assert_called_once()
    assert "unknown operation 'delete'" in mock_logger.error.call_args.args[0]


def test_build_s3_rights_raises_when_configmap_is_missing(mocker):
    """The S3 rights can't be built without the configmap."""
    mocker.patch("rs_server_osam.tasks.load_configmap_data", return_value=None)
    with pytest.raises(RuntimeError, match="the configmap could not be loaded"):
        build_s3_rights("paul", {"keycloak_roles": ["rs_catalog_paul:s1-l1_read"]})


@pytest.mark.parametrize("raise_exception", [False, True])
@patch("rs_server_osam.tasks.get_ovh_handler")
@patch("rs_server_osam.tasks.get_keycloak_handler")
def test_apply_user_access_policy_logs_errors(mock_get_keycloak_handler, mock_get_ovh_handler, raise_exception):
    """Each failure to apply the access policy must be logged as an error."""
    if raise_exception:
        mock_get_keycloak_handler.return_value.get_obs_user_from_keycloak_username.side_effect = RuntimeError("KO")
    else:
        mock_get_keycloak_handler.return_value.get_obs_user_from_keycloak_username.return_value = None

    with patch("rs_server_osam.tasks.logger") as mock_logger:
        result, content = apply_user_access_policy("obs_test", "{}")

    assert not result
    if raise_exception:
        mock_logger.exception.assert_called_once()
        assert content["detail"].endswith("KO")
    else:
        mock_logger.error.assert_called_once()
        assert "missing 'obs-user' attribute" in content["detail"]
    mock_get_ovh_handler.return_value.apply_user_access_policy.assert_not_called()


def test_update_s3_rights_lists_logs_wrong_access():
    """A wrong access path is logged as an error, and gives no statement with an empty resource list."""
    with patch("rs_server_osam.tasks.logger") as mock_logger:
        policy = update_s3_rights_lists({"read": ["bucket/paul/s1-l1/"], "read_download": ["wrong"]})

    mock_logger.error.assert_called_once_with("Wrong obs policy access found, ignored: wrong")
    assert all(statement["Resource"] for statement in policy["Statement"])
    assert not any(
        statement["Action"] == ["s3:GetObject", "s3:ListMultipartUploadParts"] for statement in policy["Statement"]
    )
