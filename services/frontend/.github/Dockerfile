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
# ghcr.io/rs-python/rs-server-frontend
#

ARG PYTHON_VERSION=3.13.18
ARG DEBUG_MODE=false

# Build stage for multi stage build.
FROM ghcr.io/rs-python/python:${PYTHON_VERSION}-slim-bookworm AS runtime

COPY ./layer-cleanup.sh ./restore-apt.sh /usr/local/bin/
RUN chmod 755 /usr/local/bin/layer-cleanup.sh /usr/local/bin/restore-apt.sh

# Update system
RUN restore-apt.sh && apt update && apt upgrade -y && layer-cleanup.sh

# Update pip version
RUN pip install --no-cache-dir --upgrade pip && layer-cleanup.sh

# The CI builds the wheel packages, downloads them into ./whl/, then builds this Dockerfile from ./whl/,
# so the .whl files are under ./*.whl
# We copy them into a /tmp directory that we can clean at the end, with the exact dependency versions
# from the uv.lock file, exported by the CI into constraints.txt
COPY ./*.whl ./constraints.txt /tmp/whl/

# Install the wheel packages in the right order (dependencies first).
# This also installs all the sub-dependencies e.g. fastapi etc ...
RUN pip install --no-cache-dir --only-binary=:all: -c /tmp/whl/constraints.txt \
    /tmp/whl/rs_server_frontend-*.whl && \
    layer-cleanup.sh

# Set env var to the aggregated openapi.json released in the .whl package
RUN ln -sf /usr/local/lib/python3.* /usr/local/lib/python3
ENV RSPY_OPENAPI_FILE=/usr/local/lib/python3/site-packages/resources/openapi.json

# Copy the script that will be run as this image entrypoint
RUN mkdir -p /scripts
ADD ./entrypoint_frontend.sh /scripts

# Allow the user to execute and modify these files.
RUN chmod ugo+x /scripts/entrypoint_frontend.sh
# Give write permissions to the parent directory so sed can work.
RUN chmod -R ugo+w $(dirname "${RSPY_OPENAPI_FILE}")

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

ENTRYPOINT [ "/bin/bash", "-c", "set -x; /scripts/entrypoint_frontend.sh" ]

# Set labels based on the Open Containers Initiative (OCI):
# https://github.com/opencontainers/image-spec/blob/main/annotations.md#pre-defined-annotation-keys
#
LABEL org.opencontainers.image.source="https://github.com/RS-PYTHON/rs-server"
LABEL dockerfile.url="https://github.com/RS-PYTHON/rs-server/blob/develop/services/frontend/.github/Dockerfile"
