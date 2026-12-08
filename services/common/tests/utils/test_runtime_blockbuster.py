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

"""Unit tests for the runtime_blockbuster module."""

import pytest
from rs_server_common.utils.runtime_blockbuster import init_blockbuster


@pytest.mark.parametrize(
    "local_mode, installed, expected_calls",
    [
        ("1", "true", 1),
        ("0", "true", 0),
        ("1", "false", 0),
        ("1", None, 0),
    ],
)
def test_init_blockbuster(monkeypatch, mocker, local_mode, installed, expected_calls):
    """BlockBuster is activated only if RSPY_LOCAL_MODE and INSTALLED_BLOCKBUSTER are true."""
    blockbuster_class = mocker.patch("blockbuster.BlockBuster")
    monkeypatch.setenv("RSPY_LOCAL_MODE", local_mode)
    if installed is None:
        monkeypatch.delenv("INSTALLED_BLOCKBUSTER", raising=False)
    else:
        monkeypatch.setenv("INSTALLED_BLOCKBUSTER", installed)

    init_blockbuster.cache_clear()
    try:
        init_blockbuster()
        init_blockbuster()  # activated only once per process
    finally:
        init_blockbuster.cache_clear()

    assert blockbuster_class.return_value.activate.call_count == expected_calls
