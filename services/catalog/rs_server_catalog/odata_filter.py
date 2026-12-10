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

"""
Translate an OData $filter expression into a CQL2-JSON filter.

Three steps: tokenize the text, parse the tokens into a small AST
(precedence: not > and > or), then translate the AST to CQL2-JSON.
Supported: and / or / not / parentheses, eq ne gt ge lt le in,
contains / startswith / endswith, on the properties of PROPERTIES.
"""

import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any
from uuid import UUID

EXTERNAL_ID_SCHEME = "rs-odata-prip"
ZARR_ZIP_EXTENSION = ".zarr.zip"


class ODataFilterError(ValueError):
    """Invalid or unsupported OData filter."""


# ----------------------------------------------------------------------------
# Tokenizer
# ----------------------------------------------------------------------------

# Order matters: GUID and DATETIME must be tried before NUMBER.
TOKEN_SPEC = [
    ("WS", r"\s+"),
    ("STRING", r"'(?:[^']|'')*'"),
    ("GUID", r"[0-9a-fA-F]{8}-(?:[0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}"),
    ("DATETIME", r"\d{4}-\d{2}-\d{2}T[\d:.]+(?:Z|[+-]\d{2}:\d{2})?"),
    ("NUMBER", r"-?\d+(?:\.\d+)?"),
    ("IDENT", r"[A-Za-z_][\w./]*"),
    ("LPAREN", r"\("),
    ("RPAREN", r"\)"),
    ("COMMA", r","),
]
TOKEN_RE = re.compile("|".join(f"(?P<{name}>{pattern})" for name, pattern in TOKEN_SPEC))


@dataclass
class Token:
    """A lexical token."""

    kind: str
    text: str


def tokenize(text: str) -> list[Token]:
    """Split the filter into tokens."""
    tokens = []
    pos = 0
    while pos < len(text):
        match = TOKEN_RE.match(text, pos)
        if not match:
            raise ODataFilterError(f"Unexpected character {text[pos]!r} at position {pos}.")
        pos = match.end()
        if match.lastgroup != "WS":
            tokens.append(Token(match.lastgroup, match.group()))  # type: ignore[arg-type]
    return tokens


# ----------------------------------------------------------------------------
# AST
# ----------------------------------------------------------------------------


@dataclass
class Literal:
    """A typed literal value."""

    kind: str  # string | guid | datetime | number | bool
    value: Any


@dataclass
class Compare:
    """prop <op> value, where op is eq, ne, gt, ge, lt, le or in (value is then a list)."""

    prop: str
    op: str
    value: Literal | list[Literal]


@dataclass
class Func:
    """contains / startswith / endswith (prop, string)."""

    name: str
    prop: str
    value: Literal


@dataclass
class And:
    """Logical and."""

    left: Any
    right: Any


@dataclass
class Or:
    """Logical or."""

    left: Any
    right: Any


@dataclass
class Not:
    """Logical not."""

    operand: Any


# ----------------------------------------------------------------------------
# Parser (recursive descent)
# ----------------------------------------------------------------------------

COMPARISON_OPS = {"eq", "ne", "gt", "ge", "lt", "le"}
STRING_FUNCTIONS = {"contains", "startswith", "endswith"}


class Parser:
    """Recursive descent parser for the supported subset of OData $filter."""

    def __init__(self, tokens: list[Token]):
        self.tokens = tokens
        self.pos = 0

    def peek(self) -> Token | None:
        """Return the current token without consuming it."""
        return self.tokens[self.pos] if self.pos < len(self.tokens) else None

    def next(self) -> Token:
        """Consume and return the current token."""
        token = self.peek()
        if token is None:
            raise ODataFilterError("Unexpected end of filter.")
        self.pos += 1
        return token

    def accept_keyword(self, keyword: str) -> bool:
        """Consume the current token if it is the given (case-sensitive) keyword."""
        token = self.peek()
        if token and token.kind == "IDENT" and token.text == keyword:
            self.pos += 1
            return True
        return False

    def expect(self, kind: str) -> Token:
        """Consume a token of the given kind."""
        token = self.next()
        if token.kind != kind:
            raise ODataFilterError(f"Expected {kind} but found {token.text!r}.")
        return token

    def parse(self) -> Any:
        """Parse the whole filter."""
        node = self.parse_or()
        if self.peek() is not None:
            raise ODataFilterError(f"Unexpected token {self.peek().text!r}.")  # type: ignore[union-attr]
        return node

    def parse_or(self) -> Any:
        """or_expr := and_expr ('or' and_expr)*."""
        node = self.parse_and()
        while self.accept_keyword("or"):
            node = Or(node, self.parse_and())
        return node

    def parse_and(self) -> Any:
        """and_expr := not_expr ('and' not_expr)*."""
        node = self.parse_not()
        while self.accept_keyword("and"):
            node = And(node, self.parse_not())
        return node

    def parse_not(self) -> Any:
        """not_expr := 'not' not_expr | primary."""
        if self.accept_keyword("not"):
            return Not(self.parse_not())
        return self.parse_primary()

    def parse_primary(self) -> Any:
        """primary := '(' or_expr ')' | function_call | comparison."""
        if self.peek() and self.peek().kind == "LPAREN":  # type: ignore[union-attr]
            self.next()
            node = self.parse_or()
            self.expect("RPAREN")
            return node

        ident = self.expect("IDENT").text
        if ident in STRING_FUNCTIONS:
            return self.parse_function(ident)

        op = self.expect("IDENT").text
        if op in COMPARISON_OPS:
            return Compare(ident, op, self.parse_value())
        if op == "in":
            return Compare(ident, "in", self.parse_value_list())
        raise ODataFilterError(f"Unsupported operator {op!r}.")

    def parse_function(self, name: str) -> Func:
        """function_call := name '(' property ',' string ')'."""
        self.expect("LPAREN")
        prop = self.expect("IDENT").text
        self.expect("COMMA")
        value = self.parse_value()
        self.expect("RPAREN")
        if value.kind != "string":
            raise ODataFilterError(f"{name}() expects a string value.")
        return Func(name, prop, value)

    def parse_value_list(self) -> list[Literal]:
        """value_list := '(' value (',' value)* ')'."""
        self.expect("LPAREN")
        values = [self.parse_value()]
        while self.peek() and self.peek().kind == "COMMA":  # type: ignore[union-attr]
            self.next()
            values.append(self.parse_value())
        self.expect("RPAREN")
        return values

    def parse_value(self) -> Literal:
        """Parse a literal."""
        token = self.next()
        if token.kind == "STRING":
            return Literal("string", token.text[1:-1].replace("''", "'"))
        if token.kind == "GUID":
            return Literal("guid", UUID(token.text))
        if token.kind == "DATETIME":
            return Literal("datetime", token.text)
        if token.kind == "NUMBER":
            return Literal("number", float(token.text) if "." in token.text else int(token.text))
        if token.kind == "IDENT" and token.text in ("true", "false"):
            return Literal("bool", token.text == "true")
        raise ODataFilterError(f"Expected a value but found {token.text!r}.")


# ----------------------------------------------------------------------------
# Translator
# ----------------------------------------------------------------------------


@dataclass
class Prop:
    """Mapping of an OData property to a STAC/CQL2 property."""

    name: str
    kind: str  # expected literal kind
    convert: Callable[[Any], Any] | None = None


def _strip_zarr_zip(value: str) -> str:
    return value.removesuffix(ZARR_ZIP_EXTENSION)


def _external_id(value: UUID) -> str:
    return f"{EXTERNAL_ID_SCHEME}:{value}"


PROPERTIES: dict[str, Prop] = {
    "PublicationDate": Prop("published", "datetime"),
    "OriginDate": Prop("eopf:origin_datetime", "datetime"),
    "EvictionDate": Prop("eviction_datetime", "datetime"),
    "ContentDate/Start": Prop("start_datetime", "datetime"),
    "ContentDate/End": Prop("end_datetime", "datetime"),
    "Name": Prop("id", "string", _strip_zarr_zip),
    "Id": Prop("externalIds", "guid", _external_id),
}

CQL2_OPS = {"eq": "=", "ne": "<>", "gt": ">", "ge": ">=", "lt": "<", "le": "<="}


def _literal_to_cql2(prop_name: str, prop: Prop, literal: Literal) -> Any:
    if literal.kind != prop.kind:
        raise ODataFilterError(f"{prop_name} expects a {prop.kind} value, got {literal.kind}.")
    value = literal.value
    if prop.kind == "datetime":
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError as exc:
            raise ODataFilterError(f"Invalid date {value!r}.") from exc
        if parsed.tzinfo is None:
            raise ODataFilterError(f"Date {value!r} must have a timezone.")
        utc_value = parsed.astimezone(timezone.utc)
        return utc_value.strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    if prop.convert:
        value = prop.convert(value)
    return value


def _get_prop(name: str) -> Prop:
    if name not in PROPERTIES:
        raise ODataFilterError(f"Unsupported property {name!r}.")
    return PROPERTIES[name]


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def translate(node: Any) -> dict:
    """Translate an AST node into CQL2-JSON."""
    if isinstance(node, And):
        return {"op": "and", "args": [translate(node.left), translate(node.right)]}
    if isinstance(node, Or):
        return {"op": "or", "args": [translate(node.left), translate(node.right)]}
    if isinstance(node, Not):
        return {"op": "not", "args": [translate(node.operand)]}

    if isinstance(node, Compare):
        prop = _get_prop(node.prop)
        if prop.name == "externalIds" and node.op not in ("eq", "in"):
            raise ODataFilterError(f"Operator {node.op!r} is not supported on {node.prop}.")
        left = {"property": prop.name}
        if node.op == "in":
            values = [_literal_to_cql2(node.prop, prop, v) for v in node.value]  # type: ignore[union-attr]
            return {"op": "in", "args": [left, values]}
        value = _literal_to_cql2(node.prop, prop, node.value)  # type: ignore[arg-type]
        return {"op": CQL2_OPS[node.op], "args": [left, value]}

    if isinstance(node, Func):
        prop = _get_prop(node.prop)
        if prop.kind != "string":
            raise ODataFilterError(f"{node.name}() is not supported on {node.prop}.")
        text = _escape_like(_literal_to_cql2(node.prop, prop, node.value))
        pattern = {"contains": f"%{text}%", "startswith": f"{text}%", "endswith": f"%{text}"}[node.name]
        return {"op": "like", "args": [{"property": prop.name}, pattern]}

    raise ODataFilterError("Unsupported expression.")  # pragma: no cover


def odata_filter_to_cql2(odata_filter: str) -> dict:
    """Parse an OData $filter and return the equivalent CQL2-JSON filter."""
    return translate(Parser(tokenize(odata_filter)).parse())
