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
"""Small uni tests to check ODATA to CQL2 conversion"""

import pytest
from rs_server_catalog.odata_filter import (
    And,
    Compare,
    Func,
    Literal,
    Not,
    ODataFilterError,
    Or,
    Parser,
    Token,
    odata_filter_to_cql2,
    tokenize,
)


def parse(text):
    """Parse a filter into its AST, without translating it."""
    return Parser(tokenize(text)).parse()


def name_eq(value):
    """AST of `Name eq '<value>'`."""
    return Compare("Name", "eq", Literal("string", value))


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


def test_tokenize():
    """Strings (with escaped quotes), dates, GUIDs, numbers and punctuation get their own token kind."""
    assert tokenize("Name eq 'it''s'") == [Token("IDENT", "Name"), Token("IDENT", "eq"), Token("STRING", "'it''s'")]
    assert [t.kind for t in tokenize("ContentDate/Start gt 2000-01-01T00:00:00Z")] == ["IDENT", "IDENT", "DATETIME"]
    assert [t.kind for t in tokenize("Id eq 123e4567-e89b-12d3-a456-426614174000")][-1] == "GUID"
    assert [t.kind for t in tokenize("f(-1.5, 2)")] == ["IDENT", "LPAREN", "NUMBER", "COMMA", "NUMBER", "RPAREN"]


def test_parse_literals_and_function():
    """Literals are typed (quotes unescaped) and string functions give a Func node."""
    assert parse("Name eq 'it''s'") == name_eq("it's")
    assert parse("PublicationDate gt 2000-01-01T00:00:00Z") == Compare(
        "PublicationDate",
        "gt",
        Literal("datetime", "2000-01-01T00:00:00Z"),
    )
    assert parse("startswith(Name,'S1')") == Func("startswith", "Name", Literal("string", "S1"))


def test_parse_in_list():
    """`in` takes a parenthesized list of values."""
    assert parse("Name in ('a','b')") == Compare("Name", "in", [Literal("string", "a"), Literal("string", "b")])


def test_parse_precedence():
    """`not` binds tighter than `and`, which binds tighter than `or`; parentheses override."""
    a, b, c = name_eq("a"), name_eq("b"), name_eq("c")
    assert parse("Name eq 'a' or Name eq 'b' and Name eq 'c'") == Or(a, And(b, c))
    assert parse("not Name eq 'a' and Name eq 'b'") == And(Not(a), b)
    assert parse("(Name eq 'a' or Name eq 'b') and Name eq 'c'") == And(Or(a, b), c)


@pytest.mark.parametrize(
    "expression",
    [
        "Name = 'a'",
        "Name eq 'unterminated",
        "Name eq",
        "Name eq 'a' and",
        "(Name eq 'a'",
        "Name eq 'a' Name eq 'b'",
        "Name eq 'a' AND Name eq 'b'",
        "Name in 'a'",
        "contains(Name, 1)",
    ],
)
def test_parse_syntax_errors(expression):
    """Bad characters, unexpected end, trailing tokens, uppercase keywords and bad function values are rejected."""
    with pytest.raises(ODataFilterError):
        parse(expression)
