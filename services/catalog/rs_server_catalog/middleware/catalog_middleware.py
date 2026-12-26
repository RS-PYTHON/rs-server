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

"""A BaseHTTPMiddleware to handle the user multi catalog.

The stac-fastapi software doesn't handle multi catalog.
In the rs-server we need to handle user-based catalogs.

The rs-server uses only one catalog but the collections are prefixed by the user name.
The middleware is used to hide this mechanism.

The middleware:
* redirect the user-specific request to the common stac api endpoint
* modifies the request to add the user prefix in the collection name
* modifies the response to remove the user prefix in the collection name
* modifies the response to update the links.
"""

from typing import Any, cast

from fastapi import HTTPException
from rs_server_catalog.authentication_catalog import get_authorisation
from rs_server_catalog.data_management.user_handler import (
    CATALOG_COLLECTIONS,
    get_user,
    reroute_url,
)
from rs_server_catalog.middleware.request_manager import CatalogRequestManager
from rs_server_catalog.middleware.response_manager import CatalogResponseManager
from rs_server_catalog.stac_api import api
from rs_server_catalog.utils import CATALOG_PREFIX
from rs_server_common import settings as common_settings
from rs_server_common.utils.logging import Logging
from stac_fastapi.pgstac.core import CoreCrudClient
from stac_fastapi.types.errors import NotFoundError
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.requests import Request
from starlette.responses import Response, StreamingResponse
from starlette.status import (
    HTTP_204_NO_CONTENT,
    HTTP_400_BAD_REQUEST,
    HTTP_404_NOT_FOUND,
    HTTP_500_INTERNAL_SERVER_ERROR,
)

logger = Logging.default(__name__)


class CatalogMiddleware(BaseHTTPMiddleware):  # pylint: disable=too-few-public-methods
    """
    Middleware entry point for the user-aware catalog facade.

    A fresh UserCatalog handler is created for each request so mutable
    `request_ids` state is never shared across concurrent requests.
    """

    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        """Redirect the user catalog specific endpoint and adapt the response content."""
        if request.scope["path"].startswith(f"{CATALOG_PREFIX}/odata/v1/"):
            return await call_next(request)

        # NOTE: maybe we could move the UserCatalog.dispatch here but I'm not sure it's thread-safe.
        # Maybe this is the reason why we init a new UserCatalog instance everytime. To be confirmed.
        return await UserCatalog(api.client).dispatch(request, call_next)


class UserCatalog:  # pylint: disable=too-few-public-methods
    """
    Per-request catalog middleware handler.

    It collects caller/owner/collection/item identifiers, rewrites the incoming
    request to the internal pgstac route shape, delegates to stac-fastapi, then
    rewrites the response back to the public RS Server catalog API.
    """

    def __init__(self, client: CoreCrudClient):
        """Constructor, called from the middleware"""
        self.request_ids: dict[Any, Any] = {}
        self.client = client

    async def dispatch(
        self,
        request: Request,
        call_next: RequestResponseEndpoint,
    ) -> Response:
        """
        Redirect the user catalog specific endpoint and adapt the response content.

        The dispatch flow has three phases:
        1. recover authentication and request identifiers,
        2. let CatalogRequestManager rewrite/authorize the request,
        3. let CatalogResponseManager adapt the backend response and side effects.

        Args:
            request (Request): Initial request
            call_next: next call to apply

        Returns:
            response (Response): Response to the current request
        """
        # Read mutable request bodies once at middleware level. The request
        # manager can later replace Starlette's cached body/json if it rewrites
        # owner, collection, timestamps or filters.
        request_body = None if request.method not in ["PATCH", "POST", "PUT"] else await request.json()
        auth_roles = user_login = owner_id = None
        logger.info("Catalog request received: %s %s", request.method, request.url.path)
        logger.debug("Catalog request query params: %s", dict(request.query_params))
        if request_body is not None:
            logger.debug("Catalog request body for %s %s: %s", request.method, request.url.path, request_body)

        # ---------- Management of  authentification (retrieve user_login + default owner_id)
        if common_settings.CLUSTER_MODE:  # Get the list of access and the user_login calling the endpoint.
            try:
                auth_roles = request.state.auth_roles
                user_login = request.state.user_login
            # Case of endpoints that do not call the authenticate function
            # Get the the user_login calling the endpoint. If this is not set (the authentication.authenticate function
            # is not called), the local user shall be used (later on, in rereoute_url)
            # The common_settings.CLUSTER_MODE may not be used because for some endpoints like /api
            # the authenticate is not called even if common_settings.CLUSTER_MODE is True. Thus, the presence of
            # user_login has to be checked instead
            except (NameError, AttributeError):
                auth_roles = []
                user_login = get_user(None, None)  # Get default local or cluster user
                logger.debug("Catalog request has no authenticated state; using fallback user %s", user_login)
        elif common_settings.LOCAL_MODE:
            user_login = get_user(None, None)
        owner_id = ""  # Default owner_id is empty
        logger.debug(
            f"Received {request.method} from '{user_login}' | {request.url.path}?{request.query_params}",
        )

        # ---------- Request rerouting
        # Dictionary to carry the identifiers recovered from auth/path/body
        # through request and response processing.
        self.request_ids = {
            "auth_roles": auth_roles,
            "user_login": user_login,
            "owner_id": owner_id,
            "collection_ids": [],
            "item_id": "",
        }
        reroute_url(request, self.request_ids)
        if not request.scope["path"]:  # Invalid endpoint
            logger.error("Invalid catalog endpoint for request %s %s", request.method, request.url.path)
            raise HTTPException(status_code=HTTP_400_BAD_REQUEST, detail="Invalid endpoint.")
        logger.debug(f"path = {request.scope['path']} | requests_ids = {self.request_ids}")
        logger.info(
            "Catalog request routed: %s %s -> %s; owner=%s, collections=%s, item=%s",
            request.method,
            request.url.path,
            request.scope["path"],
            self.request_ids["owner_id"],
            self.request_ids["collection_ids"],
            self.request_ids["item_id"],
        )

        # Ensure that user_login is not null after rerouting
        if not self.request_ids["user_login"]:
            logger.error("Catalog request has no user_login after rerouting: %s", self.request_ids)
            raise HTTPException(
                status_code=HTTP_500_INTERNAL_SERVER_ERROR,
                detail="user_login is not defined !",
            )

        # Authenticated OPTIONS checks bypass transaction and response processing.
        if request.method == "OPTIONS":
            response = await self.manage_options_request(request)
            if response is not None:
                return response

        # ---------- Body data recovery
        # Some endpoints carry owner/collection/item identifiers only in the body
        # (for example POST collection or POST item). Fill missing values before
        # authorization and route-specific rewriting.
        if request_body:
            # Edit owner_id with the corresponding body content if exist
            if not self.request_ids["owner_id"]:
                self.request_ids["owner_id"] = request_body.get("owner")
            # received a POST/PUT/PATCH for a STAC item or
            # a STAC collection is created
            if len(self.request_ids["collection_ids"]) == 0:
                collections = request_body.get("collections") or request_body.get("id")
                if collections:
                    self.request_ids["collection_ids"] = collections if isinstance(collections, list) else [collections]

            if not self.request_ids["item_id"] and request_body.get("type") == "Feature":
                self.request_ids["item_id"] = request_body.get("id")
            logger.debug("Catalog request ids after body recovery: %s", self.request_ids)

        # ---------- Apply specific changes for each endpoint
        request_manager = CatalogRequestManager(self.client, self.request_ids)
        request = await request_manager.manage_requests(request)
        # If the request manager returns a response, it usually means the user is not authorized
        # to do the operation received, so we directly return the response
        if isinstance(request, Response):
            logger.info(
                "Catalog request %s %s returned early with status %s",
                request_manager.request_ids,
                getattr(request, "media_type", None),
                request.status_code,
            )
            return request

        # Share the authorized request identifiers with the transaction client.
        request.state.catalog_request_ids = request_manager.request_ids
        response = await call_next(request)
        logger.info(
            "Catalog backend response for %s %s has status %s",
            request.method,
            request.scope["path"],
            response.status_code,
        )

        response_manager = CatalogResponseManager(
            request_manager.client,
            request_manager.request_ids,
            request_manager.s3_files_to_be_deleted,
        )
        managed_response = await response_manager.manage_responses(request, cast(StreamingResponse, response))
        logger.info(
            "Catalog response completed for %s %s with status %s",
            request.method,
            request.scope["path"],
            managed_response.status_code,
        )
        return managed_response

    async def manage_options_request(self, request: Request) -> Response | None:
        """Return the methods allowed on the catalog root and transaction resources."""
        path = request.scope["path"]
        if path in (CATALOG_PREFIX, f"{CATALOG_PREFIX}/"):
            # The root is read-only; collection creation uses /collections.
            return Response(status_code=HTTP_204_NO_CONTENT, headers={"Allow": "GET, OPTIONS"})
        if path == CATALOG_COLLECTIONS:
            # Any authenticated user can create a collection they own.
            return Response(status_code=HTTP_204_NO_CONTENT, headers={"Allow": "GET, POST, OPTIONS"})

        owner_id = self.request_ids["owner_id"]
        collection_ids = self.request_ids["collection_ids"]
        item_id = self.request_ids["item_id"]
        if len(collection_ids) != 1:
            return None
        collection_id = f"{owner_id}_{collection_ids[0]}"
        collection_path = f"{CATALOG_COLLECTIONS}/{collection_id}"
        if path not in (collection_path, f"{collection_path}/items", f"{collection_path}/items/{item_id}"):
            return None

        # Look up metadata directly: missing resources are 404, backend errors propagate.
        try:
            await self.client.get_collection(collection_id, request)
            if item_id:
                await self.client.get_item(item_id=item_id, collection_id=collection_id, request=request)
        except NotFoundError as exc:
            raise HTTPException(status_code=HTTP_404_NOT_FOUND, detail=str(exc)) from exc

        user_login = self.request_ids["user_login"]
        auth_roles = self.request_ids["auth_roles"] or []
        can_read = get_authorisation(collection_ids, auth_roles, "read", owner_id, user_login)
        can_write = get_authorisation(collection_ids, auth_roles, "write", owner_id, user_login)
        methods = ["GET"] if can_read else []
        if can_write:
            if path == f"{collection_path}/items":
                methods.append("POST")
            else:
                # Collection PUT/DELETE remain owner-only, as in the actual transactions.
                is_owner = common_settings.LOCAL_MODE or owner_id == user_login
                if item_id or is_owner:
                    methods.append("PUT")
                methods.append("PATCH")
                if item_id or is_owner:
                    methods.append("DELETE")
        return Response(status_code=HTTP_204_NO_CONTENT, headers={"Allow": ", ".join([*methods, "OPTIONS"])})
