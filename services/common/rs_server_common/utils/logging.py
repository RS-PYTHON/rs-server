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

"""Logging utility."""

import logging
import os
from threading import Lock


def resolve_log_level(raw_level: str | None, default: int = logging.INFO) -> int:
    """Resolve a log level name (e.g. from ``RSPY_LOG_LEVEL``), falling back to ``default`` if unset or invalid."""
    if not raw_level:
        return default
    level = logging.getLevelNamesMapping().get(raw_level.strip().upper())
    return level if isinstance(level, int) else default


class Logging:  # pylint: disable=too-few-public-methods
    """
    Logging utility.

    Attributes:
        lock: For code synchronization
        level: Minimal log level to use for all new logging instances (configured via ``RSPY_LOG_LEVEL``, default INFO).
    """

    lock = Lock()
    level: int | str = resolve_log_level(os.getenv("RSPY_LOG_LEVEL"), default=logging.INFO)

    @classmethod
    def default(cls, name="rspy"):
        """
        Return a default Logger class instance.

        Args:
            name (str): Logger name. You can pass __name__ to use your current module name.
        """
        logger = logging.getLogger(name=name)

        with cls.lock:
            # Don't propagate to root logger
            logger.propagate = False

            # If we have already set the handlers for the logger with this name, do nothing more
            if logger.hasHandlers():
                return logger

            # Set the minimal log level to use for all new logging instances.
            logger.setLevel(cls.level)

            # Create console handler
            handler = logging.StreamHandler()
            handler.setFormatter(CustomFormatter())
            logger.addHandler(handler)

            return logger


class CustomFormatter(logging.Formatter):
    """
    Custom logging formatter with colored text.
    See: https://stackoverflow.com/a/56944256
    """

    _RED = "\x1b[31m"
    _BOLD_RED = "\x1b[31;1m"
    _GREEN = "\x1b[32m"
    _YELLOW = "\x1b[33m"
    _PURPLE = "\x1b[35m"
    _RESET = "\x1b[0m"

    # Indentation of the next lines of a multi-line log
    INDENT = "  "

    _FORMAT = (
        f"%(asctime)s.%(msecs)03d {{color}}%(levelname)s{_RESET} [trace_id=%(otelTraceID)s span_id=%(otelSpanID)s"
        " resource.service.name=%(otelServiceName)s trace_sampled=%(otelTraceSampled)s] (%(name)s) %(message)s"
    )
    _DATETIME = "%H:%M:%S"

    _FORMATS = {
        logging.NOTSET: _FORMAT.format(color=""),
        logging.DEBUG: _FORMAT.format(color=_PURPLE),
        logging.INFO: _FORMAT.format(color=_GREEN),
        logging.WARNING: _FORMAT.format(color=_YELLOW),
        logging.ERROR: _FORMAT.format(color=_BOLD_RED),
        logging.CRITICAL: _FORMAT.format(color=_RED),
    }
    _FORMATTERS = {
        logging.NOTSET: logging.Formatter(_FORMATS[logging.NOTSET], _DATETIME),
        logging.DEBUG: logging.Formatter(_FORMATS[logging.DEBUG], _DATETIME),
        logging.INFO: logging.Formatter(_FORMATS[logging.INFO], _DATETIME),
        logging.WARNING: logging.Formatter(_FORMATS[logging.WARNING], _DATETIME),
        logging.ERROR: logging.Formatter(_FORMATS[logging.ERROR], _DATETIME),
        logging.CRITICAL: logging.Formatter(_FORMATS[logging.CRITICAL], _DATETIME),
    }
    _DEFAULT_FORMATTER = logging.Formatter(None, _DATETIME)

    def format(self, record):

        # Set default OpenTelemetry values if missing
        for key in "otelTraceID", "otelSpanID", "otelServiceName", "otelTraceSampled":
            if key not in record.__dict__:
                record.__dict__[key] = None

        formatter = self._FORMATTERS.get(record.levelno, self._DEFAULT_FORMATTER)

        # Indent the next lines of a multi-line log (message on several lines, stack trace, ...).
        # The log collector (Alloy) starts a new log entry on each line that doesn't start with
        # a whitespace, so this keeps the whole multi-line log in the same entry as its first line,
        # that has the log level, the logger name and the OpenTelemetry trace and span IDs.
        return formatter.format(record).replace("\n", "\n" + self.INDENT)
