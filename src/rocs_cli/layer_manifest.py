"""Read and validate the repository manifest before resolving any layer references."""

from __future__ import annotations

from pathlib import Path
from typing import Any, cast

import yaml

from rocs_cli.errors import RocsCliError
from rocs_cli.managed_surface import configured_output_root


def repo_root(repo: str) -> Path:
    return Path(repo).resolve()


def manifest_candidates(repo_root: Path) -> tuple[Path, ...]:
    root_manifest = repo_root / "manifest.yaml"
    nested_manifest = repo_root / "ontology" / "manifest.yaml"
    if repo_root.name == "ontology":
        return (root_manifest, nested_manifest)
    return (nested_manifest, root_manifest)


def ontology_root(repo_root: Path) -> Path:
    root_manifest = repo_root / "manifest.yaml"
    nested_manifest = repo_root / "ontology" / "manifest.yaml"
    root_exists = root_manifest.exists()
    nested_exists = nested_manifest.exists()

    if root_exists and nested_exists:
        raise RocsCliError(
            kind="config",
            message=(
                "ambiguous ontology root: both manifest.yaml and ontology/manifest.yaml exist"
            ),
            details={
                "repo_root": str(repo_root),
                "candidates": [str(root_manifest), str(nested_manifest)],
            },
        )
    if root_exists:
        return repo_root
    if nested_exists:
        return repo_root / "ontology"
    if (repo_root / "ontology").exists():
        return repo_root / "ontology"
    if repo_root.name == "ontology":
        return repo_root
    return repo_root / "ontology"


def manifest_path(repo_root: Path) -> Path:
    return ontology_root(repo_root) / "manifest.yaml"


def dist_dir(repo_root: Path) -> Path:
    root = repo_root.expanduser().resolve()
    ontology = ontology_root(root)
    return configured_output_root(root, ontology) or ontology / "dist"


def default_repo_src_path(repo_root: Path) -> str:
    return "src" if ontology_root(repo_root) == repo_root else "ontology/src"


def _require_mapping(value: object, *, where: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise RocsCliError(kind="config", message=f"{where} must be a mapping")
    return value


def _require_optional_list(value: object, *, where: str) -> list[object]:
    if value is None:
        return []
    if not isinstance(value, list):
        raise RocsCliError(kind="config", message=f"{where} must be a list")
    return cast(list[object], value)


def _require_layer_locator(cfg: dict[str, Any], *, layer_name: str) -> tuple[str, str]:
    has_path = "path" in cfg
    has_ref = "ref" in cfg
    if has_path == has_ref:
        raise RocsCliError(
            kind="config",
            message=f"layer {layer_name!r} must declare exactly one of path or ref",
            details={"layer": layer_name, "layer_keys": sorted(str(k) for k in cfg)},
        )
    key = "path" if has_path else "ref"
    return key, str(cfg[key])


def load_manifest(repo_root: Path) -> dict[str, Any]:
    p = manifest_path(repo_root)
    if not p.exists():
        raise RocsCliError(
            kind="config", message=f"missing ontology manifest: {p}", details={"path": str(p)}
        )
    try:
        raw = yaml.safe_load(p.read_text("utf-8")) or {}
    except yaml.YAMLError as e:
        raise RocsCliError(
            kind="config", message=f"invalid ontology manifest YAML: {e}", details={"path": str(p)}
        ) from e
    if not isinstance(raw, dict):
        raise RocsCliError(
            kind="config",
            message="ontology manifest root must be a mapping",
            details={"path": str(p)},
        )
    return raw
