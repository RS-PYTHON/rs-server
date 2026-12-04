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

"""BlockBuster helpers used by the pytest unit tests."""

"""Detect blocking calls in the asyncio event loops of the running services (not in the unit tests)."""

import functools
import logging
from typing import Any

from rs_server_common.settings import env_bool

logger = logging.getLogger(__name__)


def allow_lazy_conf_reads(checker: Any) -> None:
    """
    Allow the configuration files that are lazily read once then cached.

    Args:
        checker (BlockBuster): the BlockBuster instance.
    """
    for filename, function in (
        ("rs_server_adgs/adgs_utils.py", "read_conf"),
        ("rs_server_cadip/cadip_utils.py", "read_conf"),
        ("rs_server_prip/prip_utils.py", "read_conf"),
        ("rs_server_common/stac_api_common.py", "get_adgs_queryables"),
        ("rs_server_common/stac_api_common.py", "get_cadip_queryables"),
        ("rs_server_common/stac_api_common.py", "get_prip_queryables"),
        ("rs_server_common/utils/utils.py", "map_stac_platform"),
    ):
        checker.functions["io.TextIOWrapper.read"].can_block_in(filename, function)


@functools.cache
def init_blockbuster() -> None:
    """
    Activate BlockBuster if the service runs in local mode and if BlockBuster is installed in the docker image.

    BlockBuster is installed (INSTALLED_BLOCKBUSTER=true) only in the debug docker images. It raises a
    BlockingError in the code that calls a blocking function from an asyncio event loop. It is used by the
    rs-demo local mode tests, which grep the services logs for this error.
    This function is called once per process, from the application lifespan.
    """
    if not (env_bool("RSPY_LOCAL_MODE", default=False) and env_bool("INSTALLED_BLOCKBUSTER", default=False)):
        return

    from blockbuster import BlockBuster  # pylint: disable=import-outside-toplevel

    checker = BlockBuster()
    allow_lazy_conf_reads(checker)
    checker.activate()
    logger.warning("BlockBuster is activated: blocking calls in the event loops will raise a BlockingError")
