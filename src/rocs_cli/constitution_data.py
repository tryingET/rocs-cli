"""Resource bounds, input validation and expression semantics for constitutional proposals."""

from __future__ import annotations

import hashlib
import json
from copy import deepcopy
from typing import Any, cast

SCHEMA_VERSION = 1
DIGEST_PREFIX = "sha256:"
METRICS = (
    "mutation_radius",
    "owner_crossings",
    "rollback_cost",
    "verification_cost",
    "maintenance_burden",
)
OPS = {
    "literal",
    "get",
    "eq",
    "ne",
    "lt",
    "le",
    "gt",
    "ge",
    "in",
    "contains",
    "exists",
    "and",
    "or",
    "not",
}
MAX_BYTES = 262_144
MAX_DEPTH = 32
MAX_NODES = 10_000
MAX_COLLECTION = 1_000
MAX_STRING = 16_384
MAX_EVALUATION_STEPS = 10_000
INTEGRITY_NOTICE = "Hashing proves integrity, not truth; evidence records remain unverified claims."


class ConstitutionError(ValueError):
    pass


def _plain(value: Any, where: str = "input", *, max_bytes: int = MAX_BYTES) -> Any:
    """Require an exact, bounded plain JSON tree (not merely JSON-like Python objects)."""
    nodes = 0

    def visit(item: Any, depth: int) -> None:
        nonlocal nodes
        nodes += 1
        if nodes > MAX_NODES:
            raise ConstitutionError(f"{where} exceeds maximum node count")
        if depth > MAX_DEPTH:
            raise ConstitutionError(f"{where} exceeds maximum depth")
        if item is None or type(item) is bool or type(item) is int:
            return
        if type(item) is float:
            if item != item or item in (float("inf"), float("-inf")):
                raise ConstitutionError(f"{where} contains a non-finite number")
            return
        if type(item) is str:
            if len(item.encode("utf-8")) > MAX_STRING:
                raise ConstitutionError(f"{where} contains an oversized string")
            return
        if type(item) is list:
            if len(item) > MAX_COLLECTION:
                raise ConstitutionError(f"{where} contains an oversized collection")
            for child in item:
                visit(child, depth + 1)
            return
        if type(item) is dict:
            if len(item) > MAX_COLLECTION:
                raise ConstitutionError(f"{where} contains an oversized collection")
            for key, child in item.items():
                if type(key) is not str:
                    raise ConstitutionError(f"{where} object keys must be strings")
                visit(key, depth + 1)
                visit(child, depth + 1)
            return
        raise ConstitutionError(f"{where} must be a plain JSON tree")

    visit(value, 0)
    try:
        encoded = json.dumps(
            value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
        ).encode()
    except (TypeError, ValueError) as exc:
        raise ConstitutionError(f"{where} must be canonical JSON") from exc
    if len(encoded) > max_bytes:
        raise ConstitutionError(f"{where} exceeds maximum byte size")
    return value


def strict_json_load(handle: Any) -> Any:
    def pairs(items: list[tuple[str, Any]]) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for key, value in items:
            if key in out:
                raise ConstitutionError(f"duplicate JSON key: {key}")
            out[key] = value
        return out

    try:
        raw = handle.read(MAX_BYTES + 1)
        if type(raw) is not str or len(raw.encode("utf-8")) > MAX_BYTES:
            raise ConstitutionError("JSON input exceeds maximum byte size")
        value = json.loads(
            raw,
            object_pairs_hook=pairs,
            parse_constant=lambda x: (_ for _ in ()).throw(
                ConstitutionError(f"invalid JSON number: {x}")
            ),
        )
    except (json.JSONDecodeError, UnicodeError, RecursionError) as exc:
        raise ConstitutionError("invalid or excessively deep JSON input") from exc
    return _plain(value)


def canonical_json(value: Any) -> bytes:
    _plain(value)
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    ).encode()


def digest(value: Any, field: str | None = None) -> str:
    item = deepcopy(value)
    if field and type(item) is dict:
        item.pop(field, None)
    return DIGEST_PREFIX + hashlib.sha256(canonical_json(item)).hexdigest()


def _exact(obj: Any, keys: set[str], where: str) -> dict[str, Any]:
    _plain(obj, where)
    if type(obj) is not dict or set(obj) != keys:
        raise ConstitutionError(f"{where}: expected exactly {sorted(keys)}")
    return obj


def _identity(value: Any, where: str) -> str:
    if type(value) is not str or not value or value != value.strip():
        raise ConstitutionError(f"{where} must be a non-empty canonical string")
    return value


def _sorted_strings(value: Any, where: str, *, nonempty: bool = True) -> list[str]:
    if (
        type(value) is not list
        or (nonempty and not value)
        or any(type(x) is not str or not x or x != x.strip() for x in value)
    ):
        raise ConstitutionError(f"{where} must be a canonical string list")
    strings = cast(list[str], value)  # Exact str check on every item above.
    if strings != sorted(set(strings)):
        raise ConstitutionError(f"{where} must be sorted and unique")
    return strings


def _evidence_manifest(value: Any, where: str) -> set[str]:
    if type(value) is not list or not value:
        raise ConstitutionError(f"{where} must be non-empty")
    ids: set[str] = set()
    digests: set[str] = set()
    for i, raw in enumerate(value):
        r = _exact(
            raw,
            {"evidence_id", "status", "provenance_locator", "payload", "evidence_digest"},
            f"{where}[{i}]",
        )
        eid = _identity(r["evidence_id"], "evidence_id")
        _identity(r["provenance_locator"], "provenance_locator")
        if r["status"] != "unverified_claim":
            raise ConstitutionError("evidence status must be unverified_claim")
        if eid in ids or r["evidence_digest"] in digests:
            raise ConstitutionError("duplicate global evidence identity")
        if r["evidence_digest"] != digest(r, "evidence_digest"):
            raise ConstitutionError("evidence digest mismatch")
        ids.add(eid)
        digests.add(r["evidence_digest"])
    if [r["evidence_digest"] for r in value] != sorted(digests):
        raise ConstitutionError(f"{where} must be digest-sorted")
    return digests


def _path(value: Any, path: Any) -> Any:
    if (
        type(path) is not str
        or not path
        or any(p in {"", "__class__", "__dict__"} for p in path.split("."))
    ):
        raise ConstitutionError("invalid closed data path")
    current = value
    for part in path.split("."):
        if type(current) is not dict or part not in current:
            raise KeyError(path)
        current = current[part]
    return current


def evaluate(expr: Any, subject: Any) -> Any:
    _plain(expr, "predicate")
    _plain(subject, "subject")
    steps = 0

    def run(node: Any) -> Any:
        nonlocal steps
        steps += 1
        if steps > MAX_EVALUATION_STEPS:
            raise ConstitutionError("predicate exceeds maximum evaluation steps")
        if type(node) is not dict or set(node) - {"op", "args", "path", "value"}:
            raise ConstitutionError("predicate must be a closed AST object")
        op = node.get("op")
        if op not in OPS:
            raise ConstitutionError(f"predicate operator is not allowed: {op!r}")
        if op == "literal":
            _exact(node, {"op", "value"}, "literal")
            return node["value"]
        if op in {"get", "exists"}:
            _exact(node, {"op", "path"}, op)
            try:
                value = _path(subject, node["path"])
            except KeyError:
                return False if op == "exists" else None
            return True if op == "exists" else value
        _exact(node, {"op", "args"}, op)
        args = node["args"]
        if type(args) is not list:
            raise ConstitutionError(f"{op}.args must be a list")
        values = [run(x) for x in args]
        if op == "not":
            if len(values) != 1 or type(values[0]) is not bool:
                raise ConstitutionError("not requires one boolean")
            return not values[0]
        if op in {"and", "or"}:
            if not values or any(type(x) is not bool for x in values):
                raise ConstitutionError(f"{op} requires booleans")
            return all(values) if op == "and" else any(values)
        if len(values) != 2:
            raise ConstitutionError(f"{op} requires two arguments")
        a, b = values
        if op in {"eq", "ne"}:
            same = type(a) is type(b) and a == b
            return same if op == "eq" else not same
        if type(a) is bool or type(b) is bool or type(a) is not type(b):
            raise ConstitutionError(f"invalid operands for {op}")
        try:
            return {
                "lt": lambda: a < b,
                "le": lambda: a <= b,
                "gt": lambda: a > b,
                "ge": lambda: a >= b,
                "in": lambda: a in b,
                "contains": lambda: b in a,
            }[op]()
        except (TypeError, KeyError) as exc:
            raise ConstitutionError(f"invalid operands for {op}") from exc

    return run(expr)
