"""Shared opt-in admission for the ``ontology-markdown-v1`` source contract.

The semantic owner defines the grammar.  This module only evaluates exact
source-contract, schema, and reference conformance; it does not issue semantic,
publication, adoption, activation, or currentness facts.
"""

from __future__ import annotations

import hashlib
import os
import re
import stat
from collections.abc import Callable, Iterable
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

import yaml
from yaml.events import (
    AliasEvent,
    DocumentEndEvent,
    DocumentStartEvent,
    MappingEndEvent,
    MappingStartEvent,
    ScalarEvent,
    SequenceEndEvent,
    SequenceStartEvent,
)
from yaml.nodes import MappingNode

from rocs_cli.source_schema import (
    SourceContractError,
    _error,
    _safe_logical_path,
    _validate_identity_and_lifecycle,
    _validate_schema,
)

SOURCE_CONTRACT_V1 = "ontology-markdown-v1"
MAX_DOCUMENT_BYTES = 1_048_576
MAX_COLLECTION_DEPTH = 32
MAX_COLLECTION_ITEMS = 10_000
_PLACEHOLDER_RE = re.compile(r"<[^>]+>")
_MARKER_RE = re.compile(r"(?m)^(?:---|\.\.\.)[ \t]*(?:#.*)?$")
INTERPRETING_OPERATIONS = frozenset(
    {
        "validate",
        "build",
        "summary",
        "lint",
        "diff",
        "graph",
        "check-inverses",
        "normalize",
        "pack",
        "pack.bound",
        "discover",
        "route",
        "transaction.prepare",
        "transaction.simulate",
        "transaction.apply",
        "transaction.verify",
        "transaction.rollback",
    }
)


class SourceContractSelectorError(ValueError):
    pass


@dataclass(frozen=True)
class ParsedSourceDocument:
    raw: bytes
    text: str
    frontmatter: dict[str, Any]
    body: str
    logical_path: str
    kind: str
    collection_items: int
    source_contract: str = SOURCE_CONTRACT_V1

    @property
    def ont(self) -> dict[str, Any]:
        return self.frontmatter["ont"]

    @property
    def ont_id(self) -> str:
        return cast(str, self.ont["id"])

    @property
    def ont_type(self) -> str:
        return cast(str, self.ont["type"])


class _StrictLoader(yaml.SafeLoader):
    pass


# PyYAML's YAML-1.1 resolver treats yes/no/on/off as booleans.  V1 accepts only
# the exact lowercase YAML boolean spellings used by its field grammar.
_StrictLoader.yaml_implicit_resolvers = deepcopy(yaml.SafeLoader.yaml_implicit_resolvers)
for _first, _resolvers in list(_StrictLoader.yaml_implicit_resolvers.items()):
    _StrictLoader.yaml_implicit_resolvers[_first] = [
        item for item in _resolvers if item[0] != "tag:yaml.org,2002:bool"
    ]
_StrictLoader.add_implicit_resolver(
    "tag:yaml.org,2002:bool", re.compile(r"^(?:true|false)$"), list("tf")
)


def _construct_mapping(
    loader: _StrictLoader, node: MappingNode, deep: bool = False
) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key_node, value_node in node.value:
        if key_node.tag == "tag:yaml.org,2002:merge" or getattr(key_node, "value", None) == "<<":
            raise SourceContractError("yaml", "YAML merge keys are forbidden")
        key = loader.construct_object(key_node, deep=deep)
        if type(key) is not str:
            raise SourceContractError("yaml", "all YAML mapping keys must be strings")
        if key in result:
            raise SourceContractError("yaml", f"duplicate YAML mapping key: {key!r}")
        result[key] = loader.construct_object(value_node, deep=deep)
    return result


_StrictLoader.add_constructor("tag:yaml.org,2002:map", _construct_mapping)


def _yaml_value(front: str, *, path: str, max_depth: int, max_items: int) -> tuple[Any, int]:
    if _MARKER_RE.search(front):
        raise _error("yaml", "additional YAML document markers are forbidden", path)
    stack: list[list[Any]] = []
    items = 0
    documents = 0
    try:
        for event in yaml.parse(front, Loader=_StrictLoader):
            if isinstance(event, AliasEvent):
                raise _error("yaml", "YAML aliases are forbidden", path)
            if isinstance(event, DocumentStartEvent):
                documents += 1
                if event.explicit or documents != 1:
                    raise _error("yaml", "multiple or explicit YAML documents are forbidden", path)
            if isinstance(event, DocumentEndEvent) and event.explicit:
                raise _error("yaml", "explicit YAML document endings are forbidden", path)
            is_node = isinstance(event, (ScalarEvent, MappingStartEvent, SequenceStartEvent))
            if is_node:
                if getattr(event, "anchor", None) is not None:
                    raise _error("yaml", "YAML anchors are forbidden", path)
                if getattr(event, "tag", None) is not None:
                    raise _error("yaml", "explicit YAML tags are forbidden", path)
                if stack:
                    parent = stack[-1]
                    if parent[0] == "sequence" or parent[1] % 2 == 0:
                        items += 1
                        if items > max_items:
                            raise _error("resource", "YAML collection item limit exceeded", path)
                    parent[1] += 1
            if isinstance(event, MappingStartEvent):
                stack.append(["mapping", 0])
            elif isinstance(event, SequenceStartEvent):
                stack.append(["sequence", 0])
            elif isinstance(event, (MappingEndEvent, SequenceEndEvent)):
                stack.pop()
            if len(stack) > max_depth:
                raise _error("resource", "YAML collection depth limit exceeded", path)
    except SourceContractError:
        raise
    except (yaml.YAMLError, RecursionError) as exc:
        raise _error("yaml", "frontmatter is not one valid YAML document", path) from exc
    if documents != 1:
        raise _error("yaml", "frontmatter must contain one YAML document", path)
    try:
        return yaml.load(front, Loader=_StrictLoader), items
    except SourceContractError as exc:
        if exc.path is None:
            exc.path = path
        raise
    except (yaml.YAMLError, RecursionError) as exc:
        raise _error("yaml", "frontmatter is not valid YAML", path) from exc


def parse_ontology_markdown_v1(
    raw: bytes,
    logical_path: str,
    *,
    operation_max_depth: int = MAX_COLLECTION_DEPTH,
    operation_max_items: int = MAX_COLLECTION_ITEMS,
    defer_placeholder: bool = False,
) -> ParsedSourceDocument:
    """Parse one exact v1 document through the sole v1 grammar implementation."""
    if len(raw) > MAX_DOCUMENT_BYTES:
        raise _error("resource", "ontology document exceeds 1 MiB", logical_path)
    if raw.startswith(b"\xef\xbb\xbf"):
        raise _error("envelope", "UTF-8 BOM is forbidden", logical_path)
    try:
        text = raw.decode("utf-8", "strict")
    except UnicodeDecodeError as exc:
        raise _error("envelope", "ontology document is not strict UTF-8", logical_path) from exc
    if not text.startswith("---\n"):
        raise _error("envelope", "document must begin with exact ---\\n", logical_path)
    end = text.find("\n---\n", 4)
    if end < 0:
        raise _error(
            "envelope", "document has no exact frontmatter closing delimiter", logical_path
        )
    front_text = text[4:end]
    front, items = _yaml_value(
        front_text,
        path=logical_path,
        max_depth=min(MAX_COLLECTION_DEPTH, max(0, operation_max_depth)),
        max_items=min(MAX_COLLECTION_ITEMS, max(0, operation_max_items)),
    )
    ont, kind = _validate_schema(front, path=logical_path)
    _validate_identity_and_lifecycle(ont, kind, logical_path)
    if not defer_placeholder and _PLACEHOLDER_RE.search(text):
        raise _error("placeholder", "placeholder token is forbidden in a v1 document", logical_path)
    return ParsedSourceDocument(raw, text, front, text[end + 5 :], logical_path, kind, items)


def dispatch_source_document(
    source_contract: str | None,
    raw: bytes,
    logical_path: str,
    *,
    legacy_parser: Callable[[bytes, str], Any],
    operation_max_depth: int = MAX_COLLECTION_DEPTH,
    operation_max_items: int = MAX_COLLECTION_ITEMS,
    defer_placeholder: bool = False,
) -> Any:
    """Dispatch one document without changing selector-off legacy behavior."""
    if source_contract is None:
        return legacy_parser(raw, logical_path)
    if source_contract != SOURCE_CONTRACT_V1:
        raise SourceContractSelectorError(f"unsupported source contract: {source_contract!r}")
    return parse_ontology_markdown_v1(
        raw,
        logical_path,
        operation_max_depth=operation_max_depth,
        operation_max_items=operation_max_items,
        defer_placeholder=defer_placeholder,
    )


def _doc_path(doc: Any) -> str:
    return str(getattr(doc, "logical_path", None) or getattr(doc, "path", ""))


def _doc_ontology(doc: Any) -> dict[str, Any]:
    ont = getattr(doc, "ont", {})
    ont = ont() if callable(ont) else ont
    return cast(dict[str, Any], ont) if type(ont) is dict else {}


def validate_resolved_corpus(documents: Iterable[Any]) -> None:
    """Apply v1 uniqueness, lifecycle, reference, inverse, and placeholder rules."""
    docs = list(documents)
    v1 = [doc for doc in docs if getattr(doc, "source_contract", None) == SOURCE_CONTRACT_V1]
    if not v1:
        return
    errors: list[SourceContractError] = []
    by_id: dict[str, list[Any]] = {}
    concepts: dict[str, Any] = {}
    relations: dict[str, Any] = {}
    labels: dict[str, list[Any]] = {}
    for doc in docs:
        ont = _doc_ontology(doc)
        ont_id = str(ont.get("id") or "")
        kind = str(ont.get("type") or "")
        if ont_id:
            by_id.setdefault(ont_id, []).append(doc)
            (concepts if kind == "concept" else relations if kind == "relation" else {}).setdefault(
                ont_id, doc
            )
        if kind == "relation" and type(ont.get("labels")) is list:
            for label in ont["labels"]:
                if type(label) is str:
                    labels.setdefault(label, []).append(doc)
    for ont_id, matches in by_id.items():
        if len(matches) != 1:
            errors.append(
                _error(
                    "identity",
                    f"ontology id is not unique across the resolved corpus: {ont_id!r}",
                    _doc_path(matches[0]),
                )
            )
    for label, matches in labels.items():
        if len(matches) != 1:
            errors.append(
                _error(
                    "identity",
                    f"relation label is not corpus-wide unique: {label!r}",
                    _doc_path(matches[0]),
                )
            )
    if errors:
        raise sorted(errors, key=lambda exc: (exc.precedence, exc.path or "", exc.message))[0]
    for doc in v1:
        ont = _doc_ontology(doc)
        path = _doc_path(doc)
        kind = ont["type"]
        if ont.get("status", "active") == "deprecated":
            replacement = ont["deprecated"]["replaced_by"]
            target = concepts.get(replacement) if kind == "concept" else relations.get(replacement)
            if replacement == ont["id"] or target is None:
                errors.append(
                    _error(
                        "reference",
                        "deprecated.replaced_by must resolve to a different same-kind id",
                        path,
                    )
                )
        if kind == "concept":
            for edge in ont["relations"]:
                if len(labels.get(edge["type"], ())) != 1:
                    errors.append(
                        _error(
                            "reference",
                            f"relation type label does not resolve uniquely: {edge['type']!r}",
                            path,
                        )
                    )
                if edge["target"] not in concepts:
                    errors.append(
                        _error(
                            "reference",
                            f"relation target concept is missing: {edge['target']!r}",
                            path,
                        )
                    )
        elif "inverse" in ont:
            matches = labels.get(ont["inverse"], [])
            if len(matches) != 1:
                errors.append(
                    _error(
                        "reference",
                        f"inverse label does not resolve uniquely: {ont['inverse']!r}",
                        path,
                    )
                )
            else:
                other_ont = _doc_ontology(matches[0])
                if other_ont.get("inverse") not in ont["labels"]:
                    errors.append(_error("reference", "inverse relation is not reciprocal", path))
    if errors:
        raise sorted(errors, key=lambda exc: (exc.precedence, exc.path or "", exc.message))[0]
    for doc in sorted(v1, key=_doc_path):
        raw = getattr(doc, "raw", b"")
        text = raw.decode("utf-8", "strict") if type(raw) is bytes else str(raw)
        if _PLACEHOLDER_RE.search(text):
            raise _error(
                "placeholder", "placeholder token is forbidden in a v1 document", _doc_path(doc)
            )


def classify_v1_reference_entry(kind: str, name: str, mode: int) -> bool:
    """Return whether a direct entry is a document; excluded README returns false."""
    logical = f"reference/{kind}/{name}"
    if stat.S_ISLNK(mode) or not stat.S_ISREG(mode):
        raise _error(
            "identity", "v1 reference directories admit regular direct-child files only", logical
        )
    if name == "README.md":
        return False
    if not name.endswith(".md"):
        raise _error(
            "identity", "unexpected non-Markdown file in a v1 reference directory", logical
        )
    if not _safe_logical_path(logical):
        raise _error("identity", "v1 reference path is not normalized safe POSIX", logical)
    return True


def iter_v1_reference_paths(src_root: Path) -> list[Path]:
    paths: list[Path] = []
    for kind in ("concepts", "relations"):
        directory = src_root / "reference" / kind
        if not directory.exists() and not directory.is_symlink():
            continue
        try:
            directory_mode = os.lstat(directory).st_mode
        except OSError as exc:
            raise _error(
                "identity", "v1 reference directory is unavailable", f"reference/{kind}"
            ) from exc
        if stat.S_ISLNK(directory_mode) or not stat.S_ISDIR(directory_mode):
            raise _error(
                "identity", "v1 reference directory is not a regular directory", f"reference/{kind}"
            )
        for entry in sorted(os.scandir(directory), key=lambda item: os.fsencode(item.name)):
            if classify_v1_reference_entry(
                kind, entry.name, entry.stat(follow_symlinks=False).st_mode
            ):
                paths.append(Path(entry.path))
    return paths


def source_contract_from_manifest_bytes(raw: bytes) -> str | None:
    try:
        text = raw.decode("utf-8", "strict")
        manifest = yaml.load(text, Loader=_StrictLoader) or {}
    except (UnicodeError, yaml.YAMLError, SourceContractError) as exc:
        raise SourceContractSelectorError(f"invalid adjacent ontology manifest: {exc}") from exc
    if type(manifest) is not dict:
        raise SourceContractSelectorError("adjacent ontology manifest root must be a mapping")
    rocs = manifest.get("rocs")
    if rocs is None:
        return None
    if type(rocs) is not dict:
        raise SourceContractSelectorError("adjacent manifest rocs must be a mapping")
    selector = rocs.get("source_contract")
    if selector is None:
        return None
    if type(selector) is not str or selector != SOURCE_CONTRACT_V1:
        raise SourceContractSelectorError(f"unsupported source contract selector: {selector!r}")
    return selector


def source_contract_for_src_root(src_root: Path) -> str | None:
    manifest = src_root.parent / "manifest.yaml"
    if not manifest.exists() and not manifest.is_symlink():
        return None
    mode = os.lstat(manifest).st_mode
    if stat.S_ISLNK(mode) or not stat.S_ISREG(mode):
        raise SourceContractSelectorError(
            "adjacent ontology manifest must be a regular non-symlink file"
        )
    return source_contract_from_manifest_bytes(manifest.read_bytes())


def source_contract_conformance(
    documents: Iterable[Any],
    layers: Iterable[Any],
    *,
    operation: str,
    complete_success: bool,
    resource_exhausted: bool = False,
) -> dict[str, Any] | None:
    """Return an exact, operation-qualified claim only after complete success."""
    if operation == "context.create" or not complete_success or resource_exhausted:
        return None
    if operation not in INTERPRETING_OPERATIONS:
        raise ValueError(f"operation is not a declared interpreting source reader: {operation}")
    layer_rows = [
        {
            "name": str(layer.name),
            "kind": str(layer.kind),
            "origin": str(layer.origin),
            "source_contract": getattr(layer, "source_contract", None) or "legacy",
        }
        for layer in layers
    ]
    if not any(row["source_contract"] == SOURCE_CONTRACT_V1 for row in layer_rows):
        return None
    entries = []
    for doc in documents:
        raw = getattr(doc, "raw", None)
        if type(raw) is not bytes:
            continue
        entries.append(
            {
                "layer": str(getattr(doc, "layer_name", None) or getattr(doc, "layer", "")),
                "logical_path": _doc_path(doc),
                "kind": str(getattr(doc, "ont_type", None) or getattr(doc, "kind", "")),
                "document_digest": "sha256:" + hashlib.sha256(raw).hexdigest(),
            }
        )
    preimage = {
        "layers": sorted(layer_rows, key=lambda row: row["name"]),
        "documents": sorted(entries, key=lambda row: (row["layer"], row["logical_path"])),
    }
    from rocs_cli.semantic_protocol import jcs_bytes

    return {
        "schema": "rocs-source-contract-conformance.v1",
        "operation": operation,
        "scope": "source-contract/schema/reference",
        "source_contract": SOURCE_CONTRACT_V1,
        "corpus_digest": "sha256:" + hashlib.sha256(jcs_bytes(preimage)).hexdigest(),
        "document_count": len(entries),
        "complete": True,
    }
