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

# Copyright 2023-2026 Airbus, CS Group
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0

import pytest
from rs_server_catalog.odata_filter import ODataFilterError, odata_filter_to_cql2


def test_publication_date_is_normalized_to_catalog_string():
    """Check correct date translation."""
    assert odata_filter_to_cql2("PublicationDate gt 2000-01-01T00:00:00Z") == {
        "args": [{"property": "published"}, "2000-01-01T00:00:00.000000Z"],
        "op": ">",
    }


def test_publication_date_is_converted_to_utc_string():
    """Check correct date translation with a timezone."""
    assert odata_filter_to_cql2("PublicationDate lt 2000-01-01T02:00:00+02:00") == {
        "args": [{"property": "published"}, "2000-01-01T00:00:00.000000Z"],
        "op": "<",
    }


@pytest.mark.parametrize(
    ("expression", "expected"),
    [
        ("Name eq 'S1.zarr.zip'", "S1"),
        ("Id eq 123e4567-e89b-12d3-a456-426614174000", "rs-odata-prip:123e4567-e89b-12d3-a456-426614174000"),
    ],
)
def test_string_and_external_id_values(expression, expected):
    """Name drops the `.zarr.zip` suffix and Id gets the `rs-odata-prip` scheme prefix."""
    result = odata_filter_to_cql2(expression)
    assert result["args"][1] == expected


@pytest.mark.parametrize(
    "expression",
    [
        "Foo eq 'bar'",
        "PublicationDate gt 2000-01-01",
        "Name eq 123",
        "PublicationDate foo 2000-01-01T00:00:00Z",
    ],
)
def test_invalid_filter(expression):
    """
    Check if the correct error is raised in multiple cases:
        - unknown property
        - wrong datetime format
        - wrong value type
        - unknown operator
    """
    with pytest.raises(ODataFilterError):
        odata_filter_to_cql2(expression)
