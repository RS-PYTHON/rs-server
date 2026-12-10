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

"""Kubernetes probe endpoints (/health, /ping, ...)."""

import logging
import re
from urllib.parse import urlsplit

# The health and ping endpoints, called by the Kubernetes probes and handled by the HealthMiddleware
HEALTH_PATHS = ("/health", "/_mgmt/health", "/catalog/_mgmt/health")
PING_PATHS = ("/ping", "/_mgmt/ping", "/catalog/_mgmt/ping")
PROBE_PATHS = HEALTH_PATHS + PING_PATHS

# Regex of the probe URLs, for the OpenTelemetry instrumentation 'excluded_urls' parameter.
# It is searched in the URL 'scheme://host/path', without the query string.
PROBE_URLS_REGEX = "://[^/]+(" + "|".join(re.escape(path) for path in PROBE_PATHS) + ")$"


class ProbeAccessLogFilter(logging.Filter):
    """
    Log the uvicorn access logs of the probes with the DEBUG level instead of INFO,
    so they are hidden with the default uvicorn log level.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        """Lower the log level of the probe access logs."""
        try:
            # See uvicorn.protocols.http: args = (client_addr, method, path_with_query_string, http_version, status)
            path = urlsplit(str(record.args[2])).path  # type: ignore[index]
        except (IndexError, KeyError, TypeError):
            return True
        if path not in PROBE_PATHS:
            return True
        record.levelno = logging.DEBUG
        record.levelname = logging.getLevelName(logging.DEBUG)
        return logging.getLogger(record.name).isEnabledFor(logging.DEBUG)


def lower_probe_access_logs():
    """Log the uvicorn access logs of the probes with the DEBUG level instead of INFO."""
    access_logger = logging.getLogger("uvicorn.access")
    if not any(isinstance(log_filter, ProbeAccessLogFilter) for log_filter in access_logger.filters):
        access_logger.addFilter(ProbeAccessLogFilter())
