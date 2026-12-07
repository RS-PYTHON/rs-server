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

#
# Target Docker image name:
# ghcr.io/rs-python/rs-server-staging
#

ARG PYTHON_VERSION=3.13.18
ARG DEBUG_MODE=false

# Build stage for multi stage build.
FROM ghcr.io/rs-python/python:${PYTHON_VERSION}-slim-bookworm AS builder

COPY ./layer-cleanup.sh ./restore-apt.sh /usr/local/bin/
RUN chmod 755 /usr/local/bin/layer-cleanup.sh /usr/local/bin/restore-apt.sh

# Install dependencies for compilation
RUN restore-apt.sh && apt update && apt upgrade -y && apt install -y libpq-dev gcc git && layer-cleanup.sh

# Update pip version
RUN pip install --no-cache-dir --upgrade pip && layer-cleanup.sh

# The CI builds the wheel packages, downloads them into ./whl/, then builds this Dockerfile from ./whl/,
# so the .whl files are under ./*.whl
# We copy them into a /tmp directory that we can clean at the end, with the exact dependency versions
# from the uv.lock file, exported by the CI into constraints.txt
COPY ./*.whl ./constraints.txt /tmp/whl/

# Install the wheel packages in the right order (dependencies first).
# This also installs all the sub-dependencies e.g. fastapi etc ...
# https://home.rs-python.eu/local-pypi is used for additional dependencies, see: https://github.com/RS-PYTHON/local-pypi
RUN pip install --no-cache-dir --only-binary=:all: --no-binary=psycopg2 -c /tmp/whl/constraints.txt \
    --extra-index-url=https://home.rs-python.eu/local-pypi/ \
    /tmp/whl/rs_server_common-*.whl /tmp/whl/rs_server_staging-*.whl && \
    layer-cleanup.sh

# Final stage. Don't use alpine, it's too different from the build stage.
FROM ghcr.io/rs-python/python:${PYTHON_VERSION}-slim-bookworm AS runtime

COPY ./layer-cleanup.sh ./restore-apt.sh /usr/local/bin/
RUN chmod 755 /usr/local/bin/layer-cleanup.sh /usr/local/bin/restore-apt.sh

# Install dependencies necessary for execution (e.g. libpq) not compilation (gcc)
RUN restore-apt.sh && \
    apt update && apt upgrade -y && \
    apt install -y libpq-dev libexpat1 && \
    layer-cleanup.sh

# Copy the whole /usr/local dir (that contains the python installation) from the build stage
COPY --from=builder /usr/local /usr/local

# Install opentelemetry instrumentation packages for dependencies
RUN opentelemetry-bootstrap -a install && layer-cleanup.sh

# Add a default user
ARG USER=user
RUN useradd -m $USER
USER $USER
WORKDIR /home/$USER

# Debug image: git clone the repository in the image and reload the service on code changes.
# This stage is only built if DEBUG_MODE=true, see the final stage.
FROM runtime AS debug-true
ARG BRANCH_NAME
USER root
COPY ./git_debug_image.sh /usr/local/bin/
RUN set -e; \
    chmod u+x /usr/local/bin/git_debug_image.sh; \
    git_debug_image.sh "$BRANCH_NAME"; \
    rm -f /usr/local/bin/git_debug_image.sh

# Detect blocking calls in the asyncio event loops, if RSPY_LOCAL_MODE is also true.
# The versions and hashes of blockbuster (and its dependency forbiddenfruit) are exported from uv.lock by the CI
# (debug dependency group). Only wheels are installed so that no setup script is executed.
COPY ./requirements-debug.txt /tmp/requirements-debug.txt
RUN pip install --no-cache-dir --only-binary=:all: --require-hashes -r /tmp/requirements-debug.txt && \
    rm -f /tmp/requirements-debug.txt
ENV INSTALLED_BLOCKBUSTER=true

WORKDIR /home/user/rs-server
ENV UVICORN_RELOAD=true

# Standard image: nothing to add
FROM runtime AS debug-false

# Final stage, selected by the DEBUG_MODE build argument. The other stage is not built.
FROM debug-${DEBUG_MODE}
ARG USER=user

# Remove custom scripts
USER root
RUN rm -f /usr/local/bin/layer-cleanup.sh /usr/local/bin/restore-apt.sh
USER $USER

ENTRYPOINT [ \
    "python", "-m", "uvicorn", "rs_server_staging.main:app", \
    "--host", "0.0.0.0", "--port", "8000" ]

# Set labels based on the Open Containers Initiative (OCI):
# https://github.com/opencontainers/image-spec/blob/main/annotations.md#pre-defined-annotation-keys
#
LABEL org.opencontainers.image.source="https://github.com/RS-PYTHON/rs-server"
LABEL dockerfile.url="https://github.com/RS-PYTHON/rs-server/blob/develop/services/staging/.github/Dockerfile"
