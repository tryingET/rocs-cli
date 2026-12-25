"""Shared checks for transaction inputs, authority evidence, and journal images."""

from __future__ import annotations

import hashlib
from pathlib import Path, PurePosixPath
from typing import Any, Protocol, cast

from rocs_cli.intelligence import (
    TOOL_VERSION,
    MembraneError,
    _digest,
    _exact,
    _path,
    validate_capsule,
)


class TransactionError(MembraneError):
    pass


def _admit_interpreted_source(root: Path, operation: str) -> dict[str, Any] | None:
    """Re-admit source bytes only for opted-in layers; raw context capture never calls this."""
    try:
        from rocs_cli.repo_view import load_repo_view
        from rocs_cli.source_contract import SOURCE_CONTRACT_V1

        shallow = load_repo_view(root, profile=None, resolve_refs=True, load_docs=False)
        if not any(layer.source_contract == SOURCE_CONTRACT_V1 for layer in shallow.layers):
            return None
        view = load_repo_view(root, profile=None, resolve_refs=True)
        return view.source_conformance(operation, complete_success=True)
    except Exception as exc:
        raise TransactionError(f"{operation} source-contract admission failed: {exc}") from exc


def _sha(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def _digest_value(value: Any, label: str) -> str:
    if not isinstance(value, str) or len(value) != 71 or not value.startswith("sha256:"):
        raise TransactionError(f"{label} must be a sha256 digest")
    try:
        int(value[7:], 16)
    except ValueError as exc:
        raise TransactionError(f"{label} must be a sha256 digest") from exc
    if value[7:] != value[7:].lower():
        raise TransactionError(f"{label} must be canonical lowercase hex")
    return value


def _strings(value: Any, label: str) -> list[str]:
    if (
        not isinstance(value, list)
        or any(not isinstance(x, str) or not x for x in value)
        or value != sorted(set(value))
    ):
        raise TransactionError(f"{label} must be a unique canonically sorted non-empty string list")
    return cast(list[str], value)


def _tx_path(value: Any) -> str:
    try:
        return _path(value)
    except MembraneError as exc:
        raise TransactionError(str(exc)) from exc


def _paths(value: Any, label: str) -> list[str]:
    result = _strings(value, label)
    for item in result:
        _tx_path(item)
    return result


def _safe_root(path: Path, label: str) -> Path:
    lexical = path.expanduser().absolute()
    if lexical.is_symlink():
        raise TransactionError(f"{label} must not be a symlink")
    try:
        resolved = lexical.resolve(strict=True)
    except OSError as exc:
        raise TransactionError(f"{label} must already exist") from exc
    if lexical != resolved:
        raise TransactionError(f"{label} must not traverse symlink aliases")
    if not resolved.is_dir():
        raise TransactionError(f"{label} must be a directory")
    return resolved


def _contained_file(root: Path, rel: str) -> Path:
    _tx_path(rel)
    target = root / rel
    current = root
    for part in PurePosixPath(rel).parts:
        current /= part
        if current.is_symlink():
            raise TransactionError(f"path traverses a symlink: {rel}")
    if not target.is_file() or not target.resolve().is_relative_to(root):
        raise TransactionError(f"not a contained regular file: {rel}")
    return target


def validate_capsule_current(capsule: Any, root: Path) -> dict[str, Any]:
    cap = validate_capsule(capsule)
    root = _safe_root(root, "ontology root")
    for item in cap["inputs"]:
        data = _contained_file(root, item["path"]).read_bytes()
        if hashlib.sha256(data).hexdigest() != item["sha256"] or data != item["content"].encode(
            "utf-8"
        ):
            raise TransactionError(f"capsule input drift: {item['path']}")
    return cap


def validate_plan(plan: Any, capsule: Any) -> dict[str, Any]:
    keys = {
        "schema_version",
        "tool_version",
        "registry_version",
        "input_capsule_digests",
        "proposal_digest",
        "approval_digest",
        "allowed_capabilities",
        "read_paths",
        "write_paths",
        "authority_requirement",
        "verifier",
        "rollback",
        "operations",
        "plan_digest",
    }
    p = _exact(plan, keys, "plan")
    cap = validate_capsule(capsule)
    if (
        type(p["schema_version"]) is not int
        or p["schema_version"] != 1
        or type(p["registry_version"]) is not int
        or p["registry_version"] != 1
        or p["tool_version"] != TOOL_VERSION
    ):
        raise TransactionError("unsupported plan identity")
    for key in ("proposal_digest", "approval_digest", "plan_digest"):
        _digest_value(p[key], key)
    capabilities = _strings(p["allowed_capabilities"], "allowed_capabilities")
    reads = _paths(p["read_paths"], "read_paths")
    writes = _paths(p["write_paths"], "write_paths")
    if (
        not set(capabilities).issubset({"ontology.read", "ontology.propose.write"})
        or (reads and "ontology.read" not in capabilities)
        or (writes and "ontology.propose.write" not in capabilities)
    ):
        raise TransactionError("invalid plan capabilities")
    authority = _exact(
        p["authority_requirement"], {"kind", "approval_required"}, "authority requirement"
    )
    if (
        authority.get("kind") != "human"
        or type(authority.get("approval_required")) is not bool
        or authority["approval_required"] is not True
    ):
        raise TransactionError("human authority is mandatory")
    if p["verifier"] != {"kind": "rocs-cli", "id": "ontology.validate.v1"}:
        raise TransactionError("closed verifier required")
    if p["plan_digest"] != _digest({k: p[k] for k in p if k != "plan_digest"}) or p[
        "input_capsule_digests"
    ] != [cap["capsule_digest"]]:
        raise TransactionError("plan or capsule digest drift")
    if (
        p["rollback"] != {"kind": "restore", "paths": p["write_paths"]}
        or not isinstance(p["operations"], list)
        or [o.get("path") if isinstance(o, dict) else None for o in p["operations"]]
        != p["write_paths"]
    ):
        raise TransactionError("plan operation/rollback closure drift")
    for op in p["operations"]:
        if _exact(op, {"op", "path", "content"}, "operation")[
            "op"
        ] != "replace_text" or not isinstance(op["content"], str):
            raise TransactionError("invalid operation")
    return p


def validate_authority_artifact(
    value: Any, capsule: Any, owner: str, ontology_root: Path
) -> dict[str, Any]:
    a = _exact(
        value,
        {"schema_version", "owner", "manifest", "inputs", "authority_artifact_digest"},
        "authority artifact",
    )
    if type(a["schema_version"]) is not int or a["schema_version"] != 1 or a["owner"] != owner:
        raise TransactionError("authority identity mismatch")
    cap = validate_capsule(capsule)
    root = _safe_root(ontology_root, "ontology root")
    try:
        from rocs_cli.layers import manifest_path

        manifest = manifest_path(root)
    except Exception as exc:
        raise TransactionError(f"cannot resolve authority manifest: {exc}") from exc
    manifest_rel = manifest.relative_to(root).as_posix()
    manifest_bytes = _contained_file(root, manifest_rel).read_bytes()
    expected_manifest = {"path": manifest_rel, "sha256": _sha(manifest_bytes)}
    if _exact(a["manifest"], {"path", "sha256"}, "authority manifest") != expected_manifest:
        raise TransactionError("authority manifest digest drift")
    try:
        from rocs_cli.repo_view import load_repo_view

        view = load_repo_view(root, profile=None, resolve_refs=True, load_docs=False)
    except Exception as exc:
        raise TransactionError(f"cannot derive authority layers: {exc}") from exc
    for item in cap["inputs"]:
        target = _contained_file(root, item["path"]).resolve()
        matches = [
            layer
            for layer in view.layers
            if target == layer.src_root.resolve() or target.is_relative_to(layer.src_root.resolve())
        ]
        if len(matches) != 1 or matches[0].kind != item["layer"]:
            raise TransactionError(
                f"capsule layer claim disagrees with manifest authority: {item['path']}"
            )
    expected = [
        {"path": x["path"], "layer": x["layer"], "sha256": x["sha256"]} for x in cap["inputs"]
    ]
    if a["inputs"] != expected:
        raise TransactionError("authority inputs do not bind the capsule")
    _digest_value(a["authority_artifact_digest"], "authority_artifact_digest")
    if a["authority_artifact_digest"] != _digest(
        {k: a[k] for k in a if k != "authority_artifact_digest"}
    ):
        raise TransactionError("authority artifact digest drift")
    return a


def _receipt_root(root: Path, receipt_root: Path) -> Path:
    rr = _safe_root(receipt_root, "receipt root")
    if rr == root or rr.is_relative_to(root) or root.is_relative_to(rr):
        raise TransactionError("receipt root must be disjoint from ontology root")
    if rr.parent != root.parent:
        raise TransactionError("receipt root must be a direct sibling of the ontology root")
    if rr.stat().st_dev != root.parent.stat().st_dev:
        raise TransactionError("receipt and generations must share a filesystem")
    return rr


def _expected_receipt(t: dict[str, Any], approver: str) -> dict[str, Any]:
    modes = {item["path"]: item["mode"] for item in t["write_preimages"]}
    post = [
        {
            "path": op["path"],
            "sha256": _sha(op["content"].encode("utf-8")),
            "mode": modes[op["path"]],
        }
        for op in t["operations"]
    ]
    body = {
        "schema_version": 1,
        "transaction_digest": t["transaction_digest"],
        "approver": approver,
        "preimages": t["write_preimages"],
        "postimages": post,
        "status": "applied",
    }
    return {**body, "receipt_digest": _digest(body)}


def _validate_journal_images(value: Any, label: str, include_content: bool) -> list[dict[str, Any]]:
    if not isinstance(value, list) or not value:
        raise TransactionError(f"{label} must be a non-empty list")
    result: list[dict[str, Any]] = []
    paths: list[str] = []
    keys = {"path", "sha256", "mode"} | ({"content_hex"} if include_content else set())
    for raw in value:
        item = _exact(raw, keys, label)
        path = item["path"]
        if (
            not isinstance(path, str)
            or not path
            or Path(path).is_absolute()
            or ".." in Path(path).parts
        ):
            raise TransactionError(f"unsafe {label} path")
        if (
            not isinstance(item["sha256"], str)
            or not item["sha256"].startswith("sha256:")
            or type(item["mode"]) is not int
            or not 0 <= item["mode"] <= 0o7777
        ):
            raise TransactionError(f"invalid {label} authority")
        if include_content:
            try:
                data = bytes.fromhex(item["content_hex"])
            except (TypeError, ValueError) as exc:
                raise TransactionError("invalid journal preimage") from exc
            if data.hex() != item["content_hex"] or _sha(data) != item["sha256"]:
                raise TransactionError("journal preimage digest drift")
        paths.append(path)
        result.append(item)
    if paths != sorted(set(paths)):
        raise TransactionError(f"{label} paths are not canonical")
    return result


class TransactionStore(Protocol):
    """The lazy store boundary used by the transaction API."""

    def _exchange(self, a: Path, b: Path) -> None: ...
    def _fsync_dir(self, path: Path) -> None: ...
    def _full_validate(self, stage: Path) -> None: ...
    def _fsync_tree(self, root: Path) -> None: ...
    def _receipt_root(self, root: Path, receipt_root: Path) -> Path: ...
    def _expected_receipt(self, t: dict[str, Any], approver: str) -> dict[str, Any]: ...
    def _write_exclusive(self, path: Path, value: dict[str, Any]) -> None: ...
    def _matches_generation(self, root: Path, images: list[dict[str, Any]]) -> bool: ...
    def _tree_snapshot(self, root: Path, excluded: set[str]) -> dict[str, tuple[Any, ...]]: ...
    def _same_outside_writes(self, a: Path, b: Path, paths: list[str]) -> bool: ...
    def _apply_journal_path(self, rr: Path, transaction_digest: str) -> Path: ...
    def _recover_pending(
        self, root: Path, rr: Path, t: dict[str, Any], receipt: dict[str, Any]
    ) -> None: ...
    def _recover_rollback(self, root: Path, r: dict[str, Any]) -> bool: ...
    def apply_transaction(
        self,
        tx: Any,
        plan: Any,
        capsule: Any,
        approval: Any,
        root: Path,
        receipt_root: Path,
        authority_artifact: Any,
        inject_failure: str | None = None,
    ) -> dict[str, Any]: ...
    def rollback_transaction(
        self, receipt: Any, tx: Any, root: Path, inject_failure: str | None = None
    ) -> dict[str, Any]: ...
