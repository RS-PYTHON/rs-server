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


"""Unit tests for the Kubernetes probe utilities."""

import logging

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from rs_server_common.middlewares import HealthMiddleware
from rs_server_common.utils.probes import (
    PROBE_PATHS,
    PROBE_URLS_REGEX,
    ProbeAccessLogFilter,
    lower_probe_access_logs,
)


def access_record(path) -> logging.LogRecord:
    """Return an uvicorn access log record."""
    args = ("127.0.0.1:1234", "GET", path, "1.1", 200)
    return logging.LogRecord("uvicorn.access", logging.INFO, __file__, 1, '%s - "%s %s HTTP/%s" %d', args, None)


@pytest.mark.parametrize("path", [*PROBE_PATHS, "/_mgmt/ping?param=value"])
@pytest.mark.parametrize("access_level", [logging.INFO, logging.DEBUG])
def test_probe_access_logs_are_debug(path, access_level):
    """The probe access logs have the DEBUG level, so they are hidden with the INFO level."""
    access_logger = logging.getLogger("uvicorn.access")
    old_level = access_logger.level
    access_logger.setLevel(access_level)
    try:
        record = access_record(path)
        assert ProbeAccessLogFilter().filter(record) is (access_level == logging.DEBUG)
    finally:
        access_logger.setLevel(old_level)
    assert (record.levelno, record.levelname) == (logging.DEBUG, "DEBUG")


@pytest.mark.parametrize("args", [("127.0.0.1:1234", "GET", "/hello", "1.1", 200), (), None])
def test_other_access_logs_are_unchanged(args):
    """The other access logs, or the logs with other arguments, are unchanged."""
    record = access_record("/hello")
    record.args = args
    assert ProbeAccessLogFilter().filter(record) is True
    assert (record.levelno, record.levelname) == (logging.INFO, "INFO")


def test_lower_probe_access_logs_adds_a_single_filter():
    """The filter is added only once to the uvicorn access logger."""
    access_logger = logging.getLogger("uvicorn.access")
    lower_probe_access_logs()
    lower_probe_access_logs()
    assert sum(isinstance(f, ProbeAccessLogFilter) for f in access_logger.filters) == 1


def test_probes_are_not_traced():
    """The OpenTelemetry FastAPI instrumentation with the probe URLs excluded doesn't trace the probes."""
    app = FastAPI()

    @app.get("/hello")
    def hello():
        return "hello"

    app.add_middleware(HealthMiddleware)
    exporter = InMemorySpanExporter()
    tracer_provider = TracerProvider()
    tracer_provider.add_span_processor(SimpleSpanProcessor(exporter))
    FastAPIInstrumentor.instrument_app(app, tracer_provider=tracer_provider, excluded_urls=PROBE_URLS_REGEX)
    try:
        client = TestClient(app)
        for path in PROBE_PATHS:
            assert client.get(path).status_code == 200
        assert not exporter.get_finished_spans()

        # The other endpoints are still traced
        assert client.get("/hello").status_code == 200
        assert "GET /hello" in [span.name for span in exporter.get_finished_spans()]
    finally:
        FastAPIInstrumentor.uninstrument_app(app)
