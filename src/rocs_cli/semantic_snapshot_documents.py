"""Bounded parsing and cross-document validation of captured semantic sources."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, cast

import yaml
from yaml.events import MappingEndEvent, MappingStartEvent, SequenceEndEvent, SequenceStartEvent
from yaml.nodes import MappingNode, Node, SequenceNode

from rocs_cli.source_contract import (
    SOURCE_CONTRACT_V1,
    ParsedSourceDocument,
    SourceContractError,
    dispatch_source_document,
    validate_resolved_corpus,
)


class SnapshotError(ValueError):
    def __init__(self, kind: str, message: str):
        super().__init__(message)
        self.kind = kind
        self.message = message


@dataclass(frozen=True)
class DiscoveryDocument:
    ont_id: str
    kind: str
    layer: str
    layer_order: int
    logical_path: str
    raw: bytes
    document_digest: str
    labels: tuple[str, ...]
    synonyms: tuple[str, ...]
    description: str
    relations: tuple[str, ...]
    examples: tuple[str, ...]
    anti_examples: tuple[str, ...]
    ont: dict[str, Any] | None = None
    source_contract: str | None = None


@dataclass(frozen=True)
class _CapturedFile:
    layer: str
    layer_order: int
    logical_path: str
    kind: str
    raw: bytes
    document_digest: str
    source_contract: str | None = None


_ONT_ID_RE = re.compile(r"^[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)+$")
_CONCEPT_KEYS = {
    "id",
    "type",
    "labels",
    "synonyms",
    "description",
    "status",
    "deprecated",
    "lint_ignore",
    "relations",
    "examples",
    "anti_examples",
}
_RELATION_KEYS = {
    "id",
    "type",
    "labels",
    "description",
    "status",
    "deprecated",
    "group",
    "characteristics",
    "axis_default",
    "inverse",
    "lint_ignore",
}


def _yaml_value(raw: bytes, *, max_depth: int, item_budget: list[int]) -> Any:
    try:
        text = raw.decode("utf-8", "strict")
    except UnicodeDecodeError as exc:
        raise SnapshotError("invalid_ontology", "corpus content is not valid UTF-8 YAML") from exc

    # Stream events first so hostile nesting is bounded before node composition recurses.
    depth = 0
    try:
        for event in yaml.parse(text, Loader=yaml.SafeLoader):
            if isinstance(event, (MappingStartEvent, SequenceStartEvent)):
                depth += 1
                if depth > max_depth:
                    raise SnapshotError("resource_exhausted", "parser depth limit exceeded")
            elif isinstance(event, (MappingEndEvent, SequenceEndEvent)):
                depth -= 1
    except SnapshotError:
        raise
    except (yaml.YAMLError, RecursionError) as exc:
        raise SnapshotError("resource_exhausted", "parser depth limit exceeded") from exc

    try:
        node = yaml.compose(text, Loader=yaml.SafeLoader)
    except RecursionError as exc:
        raise SnapshotError("resource_exhausted", "parser depth limit exceeded") from exc
    except yaml.YAMLError as exc:
        raise SnapshotError("invalid_ontology", "corpus content is not valid YAML") from exc
    stack: set[int] = set()

    def visit(current: Node | None, collection_depth: int) -> None:
        if current is None or not isinstance(current, (MappingNode, SequenceNode)):
            return
        if collection_depth > max_depth:
            raise SnapshotError("resource_exhausted", "parser depth limit exceeded")
        identity = id(current)
        if identity in stack:
            raise SnapshotError("invalid_ontology", "recursive YAML aliases are forbidden")
        stack.add(identity)
        try:
            children: list[Node] = []
            if isinstance(current, MappingNode):
                item_budget[0] -= len(current.value)
                for key, value in current.value:
                    children.extend((key, value))
            else:
                item_budget[0] -= len(current.value)
                children.extend(current.value)
            if item_budget[0] < 0:
                raise SnapshotError("resource_exhausted", "parser collection limit exceeded")
            for child in children:
                if isinstance(child, (MappingNode, SequenceNode)):
                    visit(child, collection_depth + 1)
        finally:
            stack.remove(identity)

    visit(node, 1)
    try:
        return yaml.safe_load(text)
    except RecursionError as exc:
        raise SnapshotError("resource_exhausted", "parser depth limit exceeded") from exc
    except yaml.YAMLError as exc:
        raise SnapshotError("invalid_ontology", "corpus content is not valid YAML") from exc


def _string_list(value: Any, field: str, *, required: bool = False) -> tuple[str, ...]:
    if value is None and not required:
        return ()
    if (
        type(value) is not list
        or (required and not value)
        or any(type(item) is not str or not item.strip() for item in value)
    ):
        raise SnapshotError(
            "invalid_ontology",
            f"ontology {field} must be a non-empty string list"
            if required
            else f"ontology {field} must be a string list",
        )
    return tuple(cast(list[str], value))


def _parse_legacy_document(
    captured: _CapturedFile, *, max_depth: int, item_budget: list[int]
) -> DiscoveryDocument:
    try:
        text = captured.raw.decode("utf-8", "strict")
    except UnicodeDecodeError as exc:
        raise SnapshotError("invalid_ontology", "ontology document is not valid UTF-8") from exc
    if not text.startswith("---\n"):
        raise SnapshotError("invalid_ontology", "ontology document is missing front matter")
    end = text.find("\n---\n", 4)
    if end < 0:
        raise SnapshotError("invalid_ontology", "ontology document has invalid front matter")
    front = _yaml_value(text[4:end].encode("utf-8"), max_depth=max_depth, item_budget=item_budget)
    if type(front) is not dict or set(front) != {"ont"} or type(front.get("ont")) is not dict:
        raise SnapshotError("invalid_ontology", "ontology front matter is invalid")
    ont = front["ont"]
    ont_id, ont_type, description = ont.get("id"), ont.get("type"), ont.get("description")
    if type(ont_id) is not str or _ONT_ID_RE.fullmatch(ont_id) is None:
        raise SnapshotError("invalid_ontology", "ontology identity is invalid")
    if type(ont_type) is not str or type(description) is not str or not description.strip():
        raise SnapshotError(
            "invalid_ontology", "ontology type and description must be non-empty strings"
        )
    if ont_type != captured.kind:
        raise SnapshotError("invalid_ontology", "ontology type does not match document location")
    if set(ont) - (_CONCEPT_KEYS if ont_type == "concept" else _RELATION_KEYS):
        raise SnapshotError("invalid_ontology", "ontology contains unknown fields")
    status = ont.get("status", "active")
    if status not in ("active", "deprecated"):
        raise SnapshotError("invalid_ontology", "ontology status is invalid")
    if status == "deprecated":
        deprecated = ont.get("deprecated")
        if type(deprecated) is not dict or any(
            type(deprecated.get(key)) is not str or not deprecated[key].strip()
            for key in ("since", "replaced_by", "decision")
        ):
            raise SnapshotError("invalid_ontology", "deprecated ontology metadata is incomplete")
    relations_raw = ont.get("relations", [])
    if type(relations_raw) is not list:
        raise SnapshotError("invalid_ontology", "ontology relations must be a list")
    relations: list[str] = []
    for relation in relations_raw:
        if (
            type(relation) is not dict
            or set(relation) != {"type", "target"}
            or type(relation.get("type")) is not str
            or not relation["type"].strip()
            or type(relation.get("target")) is not str
            or not relation["target"].strip()
        ):
            raise SnapshotError(
                "invalid_ontology",
                "ontology relation edges must contain only non-empty string type and target",
            )
        relations.extend((relation["type"], relation["target"]))
    return DiscoveryDocument(
        ont_id=ont_id,
        kind=ont_type,
        layer=captured.layer,
        layer_order=captured.layer_order,
        logical_path=captured.logical_path,
        raw=captured.raw,
        document_digest=captured.document_digest,
        labels=_string_list(ont.get("labels"), "labels", required=True),
        synonyms=_string_list(ont.get("synonyms"), "synonyms"),
        description=description,
        relations=tuple(relations),
        examples=_string_list(ont.get("examples"), "examples"),
        anti_examples=_string_list(ont.get("anti_examples"), "anti_examples"),
        ont=ont,
    )


def _parse_document(
    captured: _CapturedFile, *, max_depth: int, item_budget: list[int]
) -> DiscoveryDocument:
    try:
        parsed = dispatch_source_document(
            captured.source_contract,
            captured.raw,
            captured.logical_path,
            legacy_parser=lambda _raw, _path: _parse_legacy_document(
                captured, max_depth=max_depth, item_budget=item_budget
            ),
            operation_max_depth=max_depth,
            operation_max_items=max(0, item_budget[0]),
            defer_placeholder=True,
        )
    except SourceContractError as exc:
        raise SnapshotError(
            exc.kind, "ontology document violates its selected source contract"
        ) from exc
    if isinstance(parsed, DiscoveryDocument):
        return parsed
    assert isinstance(parsed, ParsedSourceDocument)
    item_budget[0] -= parsed.collection_items
    ont = parsed.ont
    relations = tuple(
        value for edge in ont.get("relations", []) for value in (edge["type"], edge["target"])
    )
    return DiscoveryDocument(
        ont_id=parsed.ont_id,
        kind=parsed.kind,
        layer=captured.layer,
        layer_order=captured.layer_order,
        logical_path=captured.logical_path,
        raw=captured.raw,
        document_digest=captured.document_digest,
        labels=tuple(ont["labels"]),
        synonyms=tuple(ont.get("synonyms", [])),
        description=ont["description"],
        relations=relations,
        examples=tuple(ont.get("examples", [])),
        anti_examples=tuple(ont.get("anti_examples", [])),
        ont=ont,
        source_contract=SOURCE_CONTRACT_V1,
    )


def _parse_documents(
    files: list[_CapturedFile], *, max_depth: int, item_budget: list[int]
) -> tuple[DiscoveryDocument, ...]:
    documents = tuple(
        _parse_document(item, max_depth=max_depth, item_budget=item_budget)
        for item in files
        if item.kind in ("concept", "relation")
    )
    try:
        validate_resolved_corpus(documents)
    except SourceContractError as exc:
        raise SnapshotError(
            exc.kind, "resolved corpus violates its selected source contract"
        ) from exc
    identities = [(document.ont_id, document.kind) for document in documents]
    if len(identities) != len(set(identities)):
        raise SnapshotError("invalid_ontology", "duplicate ontology semantic identity")
    concept_ids = {document.ont_id for document in documents if document.kind == "concept"}
    relation_labels: dict[str, str] = {}
    for document in documents:
        if document.kind == "relation":
            for label in document.labels:
                if label in relation_labels:
                    raise SnapshotError("invalid_ontology", "relation label collision")
                relation_labels[label] = document.ont_id
    for document in documents:
        if document.kind == "concept":
            for index in range(0, len(document.relations), 2):
                relation_type, target = document.relations[index : index + 2]
                if relation_type not in relation_labels or target not in concept_ids:
                    raise SnapshotError("invalid_ontology", "ontology relation edge is unresolved")
    return documents
