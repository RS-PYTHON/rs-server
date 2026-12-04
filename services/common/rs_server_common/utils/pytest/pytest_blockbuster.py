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

from typing import Any

# anyio functions used by the TestClient to wait for the portal thread
PORTAL_FUNCTIONS = ("call", "start_task_soon")


def allow_sync_test_client(checker: Any) -> None:
    """
    Only for unit tests: allow the synchronous TestClient to be called from async tests.

    How the TestClient works: the (synchronous) TestClient runs the application in a separate "portal" thread, with
    its own event loop. Each call, e.g. client.get(...), sends the request to that thread then waits for the
    response with a thread lock (lock.acquire).

    What happens without this function: in an async test, the test itself runs in an event loop. Calling
    client.get(...) there makes the test wait on that lock, so BlockBuster sees a blocking call in the test's event
    loop and raises "BlockingError: Blocking call to lock.acquire". This happens at every client call of an async
    test, even if the application code is fine.

    This is not an application problem: only the test is waiting. So we allow the lock wait when it comes from
    the anyio portal functions used by the TestClient. The blocking calls of the application itself are not
    allowed by this: they run in the portal thread, outside these functions, and are still detected by BlockBuster.

    Args:
        checker (BlockBuster): the BlockBuster instance of the test.
    """
    for function in ("threading.Lock.acquire", "threading.Lock.acquire_lock"):
        checker.functions[function].can_block_in("anyio/from_thread.py", PORTAL_FUNCTIONS)
