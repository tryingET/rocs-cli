"""Managed output names and path policy, independent of descriptor operations."""

from __future__ import annotations

import os
import stat
from pathlib import Path

import yaml

from rocs_cli.errors import RocsCliError

KNOWN_COMPANIES: tuple[str, ...] = ("holdingco", "softwareco", "healthco")

ROCS_OUTPUT_ROOT_ENV = "ROCS_OUTPUT_ROOT"
ROCS_OUTPUT_MARKER = ".rocs-output-root.json"
ROCS_OUTPUT_MARKER_SCHEMA = "rocs-managed-output-root/1"
MANAGED_OUTPUT_FILES = frozenset(
    {
        "authority-receipt.json",
        "authority-receipt.validate.json",
        "authority-receipt.build.json",
        "resolve.json",
        "summary.json",
        "id_index.json",
        "graph.json",
        "graph.dot",
        "graph.excalidraw-cli.json",
        "graph.excalidraw.json",
        "diff.json",
    }
)
MANAGED_OUTPUT_LOCK = ".authority-receipt.lock"


def _root_layout_source_surfaces(root: Path) -> tuple[Path, ...]:
    manifest = root / "manifest.yaml"
    if not manifest.exists():
        manifest = root / "manifest.yml"
    surfaces: list[Path] = [root / "manifest.yaml", root / "manifest.yml"]
    try:
        mode = os.lstat(manifest).st_mode
        if stat.S_ISLNK(mode) or not stat.S_ISREG(mode):
            raise RocsCliError(kind="config", message="root ontology manifest must be regular")
        payload = yaml.safe_load(manifest.read_text("utf-8")) or {}
    except FileNotFoundError:
        return (*surfaces, root / "src")
    except (OSError, UnicodeError, yaml.YAMLError) as exc:
        raise RocsCliError(
            kind="config", message="unable to inspect root ontology source paths"
        ) from exc
    rocs = payload.get("rocs") if isinstance(payload, dict) else None
    layers = rocs.get("layers") if isinstance(rocs, dict) else None
    found = False
    if isinstance(layers, list):
        for layer in layers:
            if isinstance(layer, dict) and "path" in layer:
                value = Path(str(layer["path"]))
                source = value if value.is_absolute() else root / value
                surfaces.append(source.resolve(strict=False))
                found = True
    if not found:
        surfaces.append(root / "src")
    return tuple(surfaces)


def configured_output_root(root: Path, ontology: Path) -> Path | None:
    """Resolve and preflight the explicit parent-owned managed output directory."""
    raw = (os.environ.get(ROCS_OUTPUT_ROOT_ENV) or "").strip()
    if not raw:
        return None
    lexical = Path(raw).expanduser()
    if ".." in lexical.parts:
        raise RocsCliError(kind="config", message="ROCS_OUTPUT_ROOT may not traverse with '..'")
    root = root.expanduser().resolve()
    ontology = ontology.expanduser().resolve()
    candidate = lexical if lexical.is_absolute() else root / lexical
    try:
        lexical_rel = candidate.absolute().relative_to(root)
    except ValueError as exc:
        raise RocsCliError(
            kind="config", message="ROCS_OUTPUT_ROOT must stay inside --repo"
        ) from exc
    current = root
    for part in lexical_rel.parts:
        current /= part
        try:
            mode = os.lstat(current).st_mode
        except FileNotFoundError:
            continue
        except OSError as exc:
            raise RocsCliError(
                kind="config", message=f"ROCS_OUTPUT_ROOT path is unreadable: {current}"
            ) from exc
        if stat.S_ISLNK(mode):
            raise RocsCliError(
                kind="config", message=f"ROCS_OUTPUT_ROOT path is a symlink: {current}"
            )
        if not stat.S_ISDIR(mode):
            raise RocsCliError(
                kind="config", message=f"ROCS_OUTPUT_ROOT path is not a directory: {current}"
            )
    resolved = candidate.resolve(strict=False)
    try:
        rel = resolved.relative_to(root)
    except ValueError as exc:
        raise RocsCliError(
            kind="config", message="ROCS_OUTPUT_ROOT must stay inside --repo"
        ) from exc
    if not rel.parts:
        raise RocsCliError(kind="config", message="ROCS_OUTPUT_ROOT may not be the repository root")
    if lexical_rel.parts[0] in {".git", "scripts"} or rel.parts[0] in {".git", "scripts"}:
        raise RocsCliError(
            kind="config", message=f"ROCS_OUTPUT_ROOT uses reserved path: {rel.parts[0]}"
        )
    protected = _root_layout_source_surfaces(root) if ontology == root else (ontology,)
    if any(
        resolved == item or _is_within(resolved, item) or _is_within(item, resolved)
        for item in protected
    ):
        raise RocsCliError(
            kind="config", message="ROCS_OUTPUT_ROOT must be disjoint from ontology source"
        )
    return resolved


def _is_within(path: Path, parent: Path) -> bool:
    return path.is_relative_to(parent)


def _is_managed_transient(name: str) -> bool:
    for base in MANAGED_OUTPUT_FILES:
        prefix = f".{base}.rocs-"
        if name.startswith(prefix):
            pid, separator, token = name[len(prefix) :].partition("-")
            return bool(
                separator
                and pid.isascii()
                and pid.isdigit()
                and not pid.startswith("0")
                and len(token) == 12
                and all(ch in "0123456789abcdef" for ch in token)
            )
    return False


def _cleanup_quarantine_identity(name: str) -> tuple[int, int] | None:
    prefix = ".rocs-cleanup-quarantine-"
    parts = name[len(prefix) :].split("-") if name.startswith(prefix) else []
    if len(parts) != 4:
        return None
    device, inode, pid, token = parts
    if not (
        device
        and inode
        and all(ch in "0123456789abcdef" for ch in device + inode)
        and pid.isascii()
        and pid.isdigit()
        and not pid.startswith("0")
        and len(token) == 24
        and all(ch in "0123456789abcdef" for ch in token)
    ):
        return None
    return int(device, 16), int(inode, 16)


def _require_managed_output_file(path: Path, configured: Path) -> str:
    try:
        relative = path.expanduser().absolute().relative_to(configured)
    except ValueError as exc:
        raise RocsCliError(
            kind="config", message="managed output file escapes configured root"
        ) from exc
    if len(relative.parts) != 1 or relative.name not in MANAGED_OUTPUT_FILES | {
        MANAGED_OUTPUT_LOCK
    }:
        raise RocsCliError(
            kind="config", message=f"unknown managed output filename: {relative.as_posix()}"
        )
    return relative.name


def managed_path_blocker(root: Path, path: Path) -> str | None:
    try:
        path.relative_to(root)
    except ValueError:
        return "path escapes target root"

    current = root
    try:
        rel = path.relative_to(root)
    except ValueError:
        return "path escapes target root"

    for part in rel.parts[:-1]:
        current = current / part
        try:
            st = os.lstat(current)
        except FileNotFoundError:
            continue
        except OSError as exc:
            detail = exc.strerror or exc.__class__.__name__
            return f"parent path is unreadable: {detail}"
        if stat.S_ISLNK(st.st_mode):
            return f"parent path is a symlink: {current.relative_to(root)}"
        if not stat.S_ISDIR(st.st_mode):
            return f"parent path is not a directory: {current.relative_to(root)}"

    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return None
    except OSError as exc:
        detail = exc.strerror or exc.__class__.__name__
        return f"path is unreadable: {detail}"

    if stat.S_ISLNK(st.st_mode):
        return "path is a symlink"
    if stat.S_ISDIR(st.st_mode):
        return "path is a directory"
    if not stat.S_ISREG(st.st_mode):
        return "path is not a regular file"
    return None


def infer_company_from_parts(path: Path) -> str | None:
    for company in KNOWN_COMPANIES:
        if company in path.parts:
            return company
    return None


def workspace_company_inference_is_ambiguous(path: Path) -> bool:
    return "ai-society" in path.parts and infer_company_from_parts(path) is None
