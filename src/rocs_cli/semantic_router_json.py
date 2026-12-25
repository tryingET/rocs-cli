"""Bounded JSON parsing and safe failures for semantic-router-v0."""

from __future__ import annotations

from typing import Any

from rocs_cli.semantic_protocol import ProtocolError, strict_json_loads

MAX_REQUEST_BYTES = 262_144
MAX_POLICY_BYTES = 1_048_576
MAX_PROVENANCE_BYTES = 8_388_608
MAX_DEPTH = 32
MAX_COLLECTION_ITEMS = 20_000
SAFE_ERROR_MESSAGES = {
    "incompatible": "runtime is incompatible with semantic-router-v0",
    "invalid_request": "route request is invalid",
    "invalid_policy": "routing policy or provenance is invalid",
    "invalid_ontology": "ontology corpus is invalid",
    "resource_exhausted": "semantic router resource limit exceeded",
    "snapshot_changed": "captured semantic router input changed",
    "unsupported_identity": "semantic router identity is unsupported",
    "internal": "semantic router internal failure",
}


class RouteProtocolError(ProtocolError):
    """A route protocol failure with a closed safe error mapping."""

    def __init__(self, kind: str):
        if kind not in SAFE_ERROR_MESSAGES:
            kind = "internal"
        self.kind = kind
        super().__init__(SAFE_ERROR_MESSAGES[kind])


def _scan_limits(raw: bytes, max_depth: int, max_items: int) -> None:
    """Bound JSON container depth and members without interpreting values."""
    try:
        text = raw.decode("utf-8", "strict")
    except UnicodeDecodeError as exc:
        raise ProtocolError("invalid UTF-8") from exc
    stack: list[dict[str, Any]] = []
    in_string = escaped = False
    items = 0
    for character in text:
        if in_string:
            if escaped:
                escaped = False
            elif character == "\\":
                escaped = True
            elif character == '"':
                in_string = False
            continue
        if character == '"':
            if stack and stack[-1]["kind"] == "array" and stack[-1]["expect"]:
                items += 1
                stack[-1]["expect"] = False
            in_string = True
        elif character in "[{":
            if stack and stack[-1]["kind"] == "array" and stack[-1]["expect"]:
                items += 1
                stack[-1]["expect"] = False
            stack.append(
                {"kind": "array" if character == "[" else "object", "expect": character == "["}
            )
            if len(stack) > max_depth:
                raise RouteProtocolError("resource_exhausted")
        elif character == ":":
            if stack and stack[-1]["kind"] == "object":
                items += 1
        elif character == ",":
            if stack and stack[-1]["kind"] == "array":
                stack[-1]["expect"] = True
        elif character in "]}":
            if stack:
                stack.pop()
        elif (
            not character.isspace()
            and stack
            and stack[-1]["kind"] == "array"
            and stack[-1]["expect"]
        ):
            items += 1
            stack[-1]["expect"] = False
        if items > max_items:
            raise RouteProtocolError("resource_exhausted")


def parse_bounded_json(
    raw: bytes,
    *,
    byte_limit: int,
    malformed_kind: str,
    oversize_kind: str,
    max_depth: int = MAX_DEPTH,
    max_collection_items: int = MAX_COLLECTION_ITEMS,
) -> Any:
    if len(raw) > byte_limit:
        raise RouteProtocolError(oversize_kind)
    try:
        _scan_limits(raw, max_depth, max_collection_items)
        return strict_json_loads(raw)
    except RouteProtocolError:
        raise
    except (ProtocolError, ValueError, MemoryError, RecursionError) as exc:
        raise RouteProtocolError(malformed_kind) from exc


def shape_usage(value: Any) -> tuple[int, int]:
    """Return container depth and object-member/array-item count."""
    maximum_depth = items = 0
    stack = [(value, 1)]
    while stack:
        current, depth = stack.pop()
        if type(current) in (dict, list):
            maximum_depth = max(maximum_depth, depth)
            items += len(current)
            children = current.values() if type(current) is dict else current
            stack.extend((child, depth + 1) for child in children)
    return maximum_depth, items
