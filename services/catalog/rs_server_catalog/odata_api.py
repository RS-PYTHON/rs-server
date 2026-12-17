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

"""OData product search backed by the catalog's STAC search pipeline."""

import json
from typing import Annotated, Any
from urllib.parse import urlencode

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import Response, StreamingResponse
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    RootModel,
    model_validator,
)
from rs_server_catalog.data_management.user_handler import CATALOG_SEARCH
from rs_server_catalog.middleware.catalog_middleware import UserCatalog
from rs_server_catalog.odata_filter import ODataFilterError, odata_filter_to_cql2
from rs_server_catalog.stac_api import api
from rs_server_catalog.utils import CATALOG_PREFIX
from rs_server_common.utils.utils import stac_to_odata

router = APIRouter(prefix=f"{CATALOG_PREFIX}/odata/v1", tags=["Catalog"])

ORDERBY_PROPERTIES = {
    "Name": "id",
    "ContentType": "properties.type",
    "OriginDate": "properties.eopf:origin_datetime",
    "PublicationDate": "properties.published",
    "EvictionDate": "properties.eviction_datetime",
    "ContentDate/Start": "properties.start_datetime",
    "ContentDate/End": "properties.end_datetime",
}

# Items fetched per search; without it stac-fastapi defaults to 10, silently truncating results.
# Bad workaround, will change when dealing with odata response pagination
ODATA_SEARCH_LIMIT = 1000


class ODataQuery(BaseModel):
    """OData query options, accepting both prefixed and unprefixed names."""

    model_config = ConfigDict(extra="forbid")

    filter: str | None = Field(
        default=None,
        alias="$filter",
        min_length=1,
        description=(
            "OData filter expression. Supports and/or/not, eq/ne/gt/ge/lt/le/in, "
            "contains/startswith/endswith on PublicationDate, OriginDate, EvictionDate, "
            "ContentDate/Start, ContentDate/End, Name and Id."
        ),
        examples=["PublicationDate gt 2026-01-01T00:00:00Z and PublicationDate lt 2026-02-01T00:00:00Z"],
    )
    orderby: str | None = Field(
        default=None,
        alias="$orderby",
        min_length=1,
        description=(
            "Comma-separated product properties with optional asc or desc direction. "
            "Supported: Name, ContentType, OriginDate, PublicationDate, EvictionDate, "
            "ContentDate/Start and ContentDate/End. Defaults to PublicationDate ascending."
        ),
        examples=["PublicationDate desc"],
    )

    @model_validator(mode="before")
    @classmethod
    def normalize_option_names(cls, data: Any) -> Any:
        """Normalize OData 4.01 aliases and reject conflicting values."""
        if not isinstance(data, dict):
            return data
        values = data.copy()
        for name, field in cls.model_fields.items():
            alias = field.alias
            if alias is None or name not in values:
                continue
            if alias in values and values[alias] != values[name]:
                raise ValueError(f"Conflicting values for {alias} and {name}.")
            values[alias] = values.pop(name)
        return values


class ODataProduct(BaseModel):
    """An asset exposed as a product by the current STAC-to-OData mapping."""

    model_config = ConfigDict(extra="allow")

    Name: str
    GeoFootprint: dict | None = None


class ODataProductList(RootModel[list[ODataProduct]]):
    """The existing JSON product list, without changing its wire format."""


class ODataError(BaseModel):
    """Error representation produced by the catalog exception middleware."""

    code: str
    description: str


def orderby_to_sortby(orderby: str | None) -> str:
    """Translate supported OData product ordering to STAC search ordering."""
    if orderby is None:
        orderby = "PublicationDate"
    fields = []
    for term in orderby.split(","):
        parts = term.split()
        if not 1 <= len(parts) <= 2 or parts[0] not in ORDERBY_PROPERTIES:
            raise HTTPException(status_code=400, detail=f"Unsupported $orderby term: {term!r}.")
        direction = parts[1] if len(parts) == 2 else "asc"
        if direction not in ("asc", "desc"):
            raise HTTPException(status_code=400, detail=f"Invalid $orderby direction: {direction!r}.")
        fields.append(("-" if direction == "desc" else "+") + ORDERBY_PROPERTIES[parts[0]])
    return ",".join(fields)


@router.get(
    "/Products",
    summary="Search OData products",
    response_model=ODataProductList,
    responses={
        400: {"model": ODataError, "description": "Unsupported filter or query option"},
        401: {"model": ODataError, "description": "Authentication or authorization failed"},
        422: {"model": ODataError, "description": "Invalid query parameter"},
        500: {"model": ODataError, "description": "Internal server error"},
        "default": {"model": ODataError, "description": "Catalog error"},
    },
)
async def search_products(
    request: Request,
    options: Annotated[ODataQuery, Query()],
) -> ODataProductList | Response:
    """Search catalog items and return their assets as OData products."""
    stac_params = {"sortby": orderby_to_sortby(options.orderby)}
    if options.filter is not None:
        try:
            cql2_filter = odata_filter_to_cql2(options.filter)
        except ODataFilterError as exc:
            raise HTTPException(status_code=400, detail=f"Invalid $filter: {exc}") from exc
        stac_params.update({"filter-lang": "cql2-json", "filter": json.dumps(cql2_filter)})

    # Use an independent STAC request context, retaining the authenticated state
    # without changing the public request or making another HTTP request.
    scope = {
        **request.scope,
        "path": CATALOG_SEARCH,
        "raw_path": CATALOG_SEARCH.encode(),
        "query_string": urlencode(stac_params).encode(),
    }
    search_request = Request(scope, request.receive)

    async def search(prepared_request: Request) -> Response:
        # stac-fastapi iterates over sortby fields despite annotating the parameter as str.
        sortby = prepared_request.query_params["sortby"].split(",")
        results = await api.client.get_search(
            request=prepared_request,
            filter_expr=prepared_request.query_params.get("filter"),
            filter_lang=prepared_request.query_params.get("filter-lang"),
            sortby=sortby,  # type: ignore[arg-type]
            limit=ODATA_SEARCH_LIMIT,
        )
        return StreamingResponse(iter([json.dumps(results)]), media_type="application/geo+json")

    response = await UserCatalog(api.client).dispatch(search_request, search)
    if response.status_code != 200:
        return response
    return ODataProductList.model_validate(stac_to_odata(json.loads(response.body)))
