"""Field, path, identity and lifecycle checks for ontology-markdown-v1."""

from __future__ import annotations

import re
from datetime import date
from pathlib import PurePosixPath
from typing import Any
from urllib.parse import urlsplit

from rocs_cli.unicode15 import normalize

_ID_RE = re.compile(r"^[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)+$")
_TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]+$")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_PHASE_ORDER = {
    "resource": 1,
    "envelope": 2,
    "yaml": 3,
    "schema": 4,
    "identity": 5,
    "reference": 6,
    "placeholder": 7,
}


class SourceContractError(ValueError):
    """A fail-closed admission error with the accepted precedence class."""

    def __init__(
        self, phase: str, message: str, *, path: str | None = None, kind: str = "invalid_ontology"
    ):
        super().__init__(message)
        self.phase = phase
        self.message = message
        self.path = path
        self.kind = kind
        self.precedence = _PHASE_ORDER[phase]


def _error(phase: str, message: str, path: str) -> SourceContractError:
    kind = "resource_exhausted" if phase == "resource" else "invalid_ontology"
    return SourceContractError(phase, message, path=path, kind=kind)


def _nonempty(value: Any) -> bool:
    return type(value) is str and bool(value.strip())


def _string_list(
    value: Any, field: str, path: str, *, required: bool = False, nonempty_items: bool = False
) -> None:
    valid = type(value) is list and (not required or bool(value))
    valid = valid and all(
        type(item) is str and (not nonempty_items or bool(item.strip())) for item in value
    )
    if not valid:
        qualifier = "non-empty " if required else ""
        raise _error("schema", f"ont.{field} must be a {qualifier}list of strings", path)


def _allowed_value_tree(value: Any) -> bool:
    if type(value) in (str, bool):
        return True
    if type(value) is list:
        return all(_allowed_value_tree(item) for item in value)
    if type(value) is dict:
        return all(type(key) is str and _allowed_value_tree(item) for key, item in value.items())
    return False


def _exact_keys(
    value: Any, keys: set[str], label: str, path: str, *, phase: str = "schema"
) -> dict[str, Any]:
    if type(value) is not dict or set(value) != keys:
        raise _error(phase, f"{label} fields must be exactly {sorted(keys)}", path)
    return value


def _decision_ref_ok(value: str) -> bool:
    if value.startswith("https://"):
        parsed = urlsplit(value)
        return (
            parsed.scheme == "https"
            and bool(parsed.netloc)
            and not any(ord(ch) < 32 for ch in value)
        )
    return _safe_logical_path(value)


def _safe_logical_path(value: str) -> bool:
    if (
        not value
        or "\\" in value
        or normalize("NFC", value) != value
        or any(ord(ch) < 32 for ch in value)
    ):
        return False
    pure = PurePosixPath(value)
    return (
        not pure.is_absolute()
        and pure.as_posix() == value
        and "//" not in value
        and all(part not in ("", ".", "..") for part in pure.parts)
    )


def _validate_schema(front: Any, *, path: str) -> tuple[dict[str, Any], str]:
    if type(front) is not dict or type(front.get("ont")) is not dict:
        raise _error("schema", "frontmatter must be a mapping containing ont", path)
    ont = front["ont"]
    ont_type = ont.get("type")
    if ont_type not in ("concept", "relation") or type(ont_type) is not str:
        raise _error("schema", "ont.type must be exactly concept or relation", path)
    top_keys = {"ont", "system4d"} if ont_type == "concept" else {"ont"}
    if set(front) - top_keys or "ont" not in front:
        raise _error("schema", f"invalid top-level fields for {ont_type}", path)
    concept_keys = {
        "id",
        "type",
        "labels",
        "description",
        "status",
        "deprecated",
        "lint_ignore",
        "examples",
        "anti_examples",
        "synonyms",
        "relations",
    }
    relation_keys = {
        "id",
        "type",
        "labels",
        "description",
        "status",
        "deprecated",
        "lint_ignore",
        "examples",
        "anti_examples",
        "group",
        "characteristics",
        "axis_default",
        "inverse",
    }
    allowed = concept_keys if ont_type == "concept" else relation_keys
    required = (
        {"id", "type", "labels", "description", "relations"}
        if ont_type == "concept"
        else {"id", "type", "labels", "description", "group", "characteristics", "axis_default"}
    )
    if set(ont) - allowed or not required.issubset(ont):
        raise _error("schema", f"invalid ont fields for {ont_type}", path)
    if not _allowed_value_tree(front):
        raise _error(
            "schema", "frontmatter contains a value outside the v1 YAML value profile", path
        )
    if not _nonempty(ont.get("id")) or not _nonempty(ont.get("description")):
        raise _error("schema", "ont.id and ont.description must be non-empty strings", path)
    _string_list(ont.get("labels"), "labels", path, required=True, nonempty_items=True)
    for field in ("examples", "anti_examples"):
        if field in ont:
            _string_list(ont[field], field, path)
    if "lint_ignore" in ont and ont["lint_ignore"] != []:
        raise _error("schema", "ont.lint_ignore must be exactly []", path)
    status = ont.get("status", "active")
    if type(status) is not str or status not in ("active", "deprecated"):
        raise _error("schema", "ont.status must be exactly active or deprecated", path)
    if status == "active" and "deprecated" in ont:
        raise _error("schema", "ont.deprecated is forbidden when active", path)
    if status == "deprecated":
        dep = _exact_keys(
            ont.get("deprecated"), {"since", "replaced_by", "decision"}, "ont.deprecated", path
        )
        if not all(_nonempty(dep[key]) for key in dep):
            raise _error("schema", "ont.deprecated values must be non-empty strings", path)
    if ont_type == "concept":
        if "synonyms" in ont:
            _string_list(ont["synonyms"], "synonyms", path)
        if type(ont["relations"]) is not list:
            raise _error("schema", "ont.relations must be a list", path)
        for edge in ont["relations"]:
            edge = _exact_keys(edge, {"type", "target"}, "relation edge", path)
            if not _nonempty(edge["type"]) or not _nonempty(edge["target"]):
                raise _error("schema", "relation edge values must be non-empty strings", path)
        if "system4d" in front:
            system4d = _exact_keys(front["system4d"], {"fog"}, "system4d", path)
            fog = _exact_keys(
                system4d["fog"],
                {"risks", "assumptions", "exceptions", "debt"},
                "system4d.fog",
                path,
            )
            for key, value in fog.items():
                _string_list(value, f"system4d.fog.{key}", path)
    else:
        if not _nonempty(ont["group"]):
            raise _error("schema", "ont.group must be a non-empty string", path)
        chars = _exact_keys(
            ont["characteristics"], {"transitive", "symmetric"}, "ont.characteristics", path
        )
        if any(type(value) is not bool for value in chars.values()):
            raise _error("schema", "relation characteristics must be booleans", path)
        if type(ont["axis_default"]) is not str or ont["axis_default"] not in (
            "parents",
            "children",
            "left",
        ):
            raise _error("schema", "ont.axis_default is invalid", path)
        if "inverse" in ont and not _nonempty(ont["inverse"]):
            raise _error("schema", "ont.inverse must be a non-empty relation-label string", path)
    return ont, ont_type


def _validate_identity_and_lifecycle(ont: dict[str, Any], kind: str, logical_path: str) -> None:
    if not _safe_logical_path(logical_path):
        raise _error("identity", "logical path is not normalized safe POSIX", logical_path)
    pure = PurePosixPath(logical_path)
    expected_parent = ("reference", "concepts" if kind == "concept" else "relations")
    if tuple(pure.parts[:-1]) != expected_parent or pure.suffix != ".md":
        raise _error(
            "identity", "document is outside its direct-child kind directory", logical_path
        )
    if _ID_RE.fullmatch(ont["id"]) is None:
        raise _error("identity", "ont.id is invalid", logical_path)
    expected_name = f"{ont['id']}.md" if kind == "concept" else f"{ont['labels'][0]}.md"
    if kind == "relation" and _TOKEN_RE.fullmatch(ont["labels"][0]) is None:
        raise _error("identity", "primary relation label is not a path token", logical_path)
    if pure.name != expected_name or ont["type"] != kind:
        raise _error(
            "identity", "ont identity/type does not match the exact source path", logical_path
        )
    if ont.get("status", "active") == "deprecated":
        dep = ont["deprecated"]
        try:
            parsed = date.fromisoformat(dep["since"])
        except ValueError as exc:
            raise _error(
                "reference",
                "ont.deprecated.since is not a valid zero-padded Gregorian date",
                logical_path,
            ) from exc
        if _DATE_RE.fullmatch(dep["since"]) is None or parsed.isoformat() != dep["since"]:
            raise _error(
                "reference",
                "ont.deprecated.since is not a valid zero-padded Gregorian date",
                logical_path,
            )
        if not _decision_ref_ok(dep["decision"]):
            raise _error(
                "reference",
                "ont.deprecated.decision is not an https URL or safe repository path",
                logical_path,
            )
