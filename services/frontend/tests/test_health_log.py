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


"""Unit tests for the /health access logs."""

import logging

import pytest
from rs_server_frontend.main import debug_health_access_log


@pytest.mark.parametrize(
    ("path", "access_level", "logged", "levelno"),
    [
        ("/health", logging.INFO, False, logging.DEBUG),
        ("/health", logging.DEBUG, True, logging.DEBUG),
        ("/docs", logging.INFO, True, logging.INFO),
    ],
)
def test_health_access_logs_are_debug(path, access_level, logged, levelno):
    """The /health access logs have the DEBUG level, so they are hidden with the INFO level."""
    access_logger = logging.getLogger("uvicorn.access")
    old_level = access_logger.level
    access_logger.setLevel(access_level)
    try:
        args = ("127.0.0.1:1234", "GET", path, "1.1", 200)
        record = logging.LogRecord("uvicorn.access", logging.INFO, __file__, 1, '%s - "%s %s HTTP/%s" %d', args, None)
        assert debug_health_access_log(record) is logged
        assert record.levelno == levelno
    finally:
        access_logger.setLevel(old_level)
