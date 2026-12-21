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


"""Unit tests for the logging utility."""

import logging
import re
import sys

import pytest
from rs_server_common.utils.logging import CustomFormatter, resolve_log_level


def format_record(msg: str, exc_info=None) -> str:
    """Format a log record with our custom formatter, without the colors."""
    record = logging.LogRecord("my.logger", logging.ERROR, __file__, 1, msg, None, exc_info)
    return re.sub(r"\x1b\[[0-9;]*m", "", CustomFormatter().format(record))


def raise_error():
    """Raise an error and return its information."""
    try:
        raise ValueError("my error")
    except ValueError:
        return sys.exc_info()


def test_single_line_log():
    """A single-line log stays on a single line, with the default OpenTelemetry values."""
    line = format_record("my message")
    assert "\n" not in line
    assert line.endswith(
        " ERROR [trace_id=None span_id=None resource.service.name=None trace_sampled=None] (my.logger) my message",
    )


def test_multi_line_log_is_indented():
    """
    The next lines of a multi-line log (message and stack trace) are indented, so the log collector (Alloy)
    groups them with the first line into a single log entry: only the first line starts with a non-whitespace.
    """
    lines = format_record('my json: {\n  "key": "value"\n}', raise_error()).split("\n")

    assert lines[0].endswith("(my.logger) my json: {")
    assert lines[1:3] == ['    "key": "value"', "  }"]
    assert lines[3] == "  Traceback (most recent call last):"
    assert lines[-1] == "  ValueError: my error"
    assert all(re.match(r"^\s", line) for line in lines[1:])


@pytest.mark.parametrize(
    "raw_level, expected",
    [
        (None, logging.INFO),
        ("", logging.INFO),
        ("debug", logging.DEBUG),
        (" WARNING ", logging.WARNING),
        ("ERROR", logging.ERROR),
        ("not_a_level", logging.INFO),
    ],
)
def test_resolve_log_level(raw_level, expected):
    """Test resolving RSPY_LOG_LEVEL values with INFO fallback."""
    assert resolve_log_level(raw_level) == expected
