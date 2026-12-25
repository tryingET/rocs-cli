from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from rocs_cli.errors import RocsCliError
from rocs_cli.layer_manifest import (
    _require_layer_locator,
    _require_mapping,
    _require_optional_list,
)
from rocs_cli.layer_manifest import (
    default_repo_src_path as default_repo_src_path,
)
from rocs_cli.layer_manifest import (
    dist_dir as dist_dir,
)
from rocs_cli.layer_manifest import (
    load_manifest as load_manifest,
)
from rocs_cli.layer_manifest import (
    manifest_candidates as manifest_candidates,
)
from rocs_cli.layer_manifest import (
    manifest_path as manifest_path,
)
from rocs_cli.layer_manifest import (
    ontology_root as ontology_root,
)
from rocs_cli.layer_manifest import (
    repo_root as repo_root,
)
from rocs_cli.managed_surface import configured_output_root as configured_output_root
from rocs_cli.source_contract import SourceContractSelectorError, source_contract_for_src_root
from rocs_cli.workspace import (
    git_head_sha,
    git_rev_sha,
    pick_workspace_repo_root,
    workspace_gitlink,
    workspace_ref_binding,
    workspace_ref_mode_from_env,
    workspace_ref_snapshot,
    workspace_repo_exists,
    workspace_root_from_env,
)

REF_LOCATOR_RE = re.compile(r"^<(repo|gitlab):([^@>]+)@([^>]+)>$")


@dataclass(frozen=True)
class LayerSpec:
    name: str
    src_root: Path
    origin: str  # path or ref locator
    kind: str  # path|ref
    source: str  # path|workspace|workspace_ref_snapshot
    source_contract: str | None = None
    # Strict workspace ref binding: requested_ref, resolved_commit, ontology_tree.
    binding: tuple[tuple[str, str], ...] | None = None


def parse_ref_locator(locator: str) -> tuple[str, str, str] | None:
    m = REF_LOCATOR_RE.match(locator.strip())
    if not m:
        return None
    return str(m[1]), str(m[2]), str(m[3])


def _unsupported_gitlab_locator(locator: str, *, project_path: str, ref: str) -> RocsCliError:
    return RocsCliError(
        kind="config",
        message=(
            f"legacy gitlab ref locators are no longer supported: {locator} "
            f"(migrate to <repo:{project_path}@{ref}> and resolve from a local workspace checkout)"
        ),
        details={
            "locator": locator,
            "project_path": project_path,
            "ref": ref,
            "replacement": f"<repo:{project_path}@{ref}>",
        },
    )


def _strict_workspace_binding(
    ws_repo_root: Path,
    want: str,
    *,
    locator: str,
    ref: str,
    notes: dict[str, Any],
    details: dict[str, Any],
) -> tuple[Path, str]:
    """Bind a strict ref layer to the exact ontology bytes of `ref` (the resolved commit `want`).

    That is a tree property, not a checkout property. The checkout is used in place when its
    ontology tree is that tree and the files read are exactly those bytes; otherwise the tree is
    read from the clone's object store into an immutable snapshot. A submodule at the ontology
    path pins its own commit, so the bytes are that commit's, read from the nested clone.
    """
    subpath = "" if ontology_root(ws_repo_root) == ws_repo_root else "ontology"
    bind_root, bind_commit, bind_subpath = ws_repo_root, want, subpath
    pinned = workspace_gitlink(ws_repo_root, want, subpath)
    if pinned is not None:
        bind_root, bind_commit = ws_repo_root / subpath, pinned
        bind_subpath = "" if ontology_root(bind_root) == bind_root else "ontology"
    has_clone = pinned is None or (bind_root / ".git").exists()
    binding = workspace_ref_binding(bind_root, bind_commit, bind_subpath) if has_clone else None
    if binding is None:
        # An ignored or unpinned nested-repository ontology is not part of `ref`: fail closed
        # rather than bind a tree that holds no layer (AK 6329).
        src = f"{bind_subpath}/src" if bind_subpath else "src"
        where = f"{ref!r} has no committed {src} in {bind_root}"
        if pinned is not None:
            where = (
                f"{ref!r} pins submodule {subpath!r} at {pinned}, "
                f"which has no {src} in a clone at {bind_root}"
            )
        raise RocsCliError(
            kind="not_found",
            message=(
                f"local ref not available in workspace: {locator} "
                f"(strict mode reads committed bytes only, and {where}; an ignored or "
                "unpinned nested-repository ontology is not part of the ref. "
                "Commit or check it out there, or use --workspace-ref-mode loose)"
            ),
            details={
                **details,
                "missing_tree": src,
                **({"submodule_commit": pinned} if pinned else {}),
            },
        )
    notes["workspace"]["binding"] = {"requested_ref": ref, "resolved_commit": want, **binding}
    if pinned is not None:
        notes["workspace"]["binding"]["submodule_commit"] = pinned
    notes["workspace"]["used"] = True
    if binding["in_place"]:
        return bind_root, "workspace"
    snapshot = workspace_ref_snapshot(bind_root, bind_commit, bind_subpath, binding["tree"])
    notes["workspace"]["binding"]["snapshot"] = str(snapshot)
    return snapshot, "workspace_ref_snapshot"


def _repo_root_for_ref(
    locator: str,
    *,
    resolve_refs: bool,
    workspace_root: Path | None,
    workspace_ref_mode: str,
) -> tuple[Path, str, str, dict[str, Any]]:
    parsed = parse_ref_locator(locator)
    if not parsed:
        raise RocsCliError(
            kind="usage",
            message=f"invalid ref locator (expected <repo:...@...>): {locator!r}",
        )
    scheme, project_path, ref = parsed
    if scheme != "repo":
        raise _unsupported_gitlab_locator(locator, project_path=project_path, ref=ref)
    if not resolve_refs:
        raise RocsCliError(
            kind="offline-first",
            message=(
                f"ref layer requires resolution: {locator} (rerun with --resolve-refs; "
                "local-first default keeps ref resolution explicit)"
            ),
        )

    workspace: dict[str, object] = {"present": False, "used": False, "reason": None}
    notes: dict[str, Any] = {"scheme": scheme, "workspace": workspace}
    mismatch_details: dict[str, Any] | None = None

    details: dict[str, Any] = {
        "project_path": project_path,
        "requested_ref": ref,
    }
    if workspace_root is not None:
        details["workspace_root"] = str(workspace_root)
        if workspace_repo_exists(workspace_root, project_path):
            notes["workspace"]["present"] = True
        ws_repo_root = pick_workspace_repo_root(
            workspace_root,
            project_path,
            require_origin_match=False,
        )
        if ws_repo_root is not None:
            if workspace_ref_mode == "loose":
                notes["workspace"]["used"] = True
                return ws_repo_root, locator, "workspace", notes

            want = git_rev_sha(ws_repo_root, ref)
            # Only a clone can mismatch; with no clone the generic "check it out" message applies.
            mismatch_details = {
                "workspace_root": str(workspace_root),
                "workspace_ref_mode": workspace_ref_mode,
                "project_path": project_path,
                "requested_ref": ref,
                "require_origin_match": False,
                "workspace_repo_root": str(ws_repo_root),
                "head_sha": git_head_sha(ws_repo_root),
                "requested_sha": want,
            }
            if want is not None:
                bound, source = _strict_workspace_binding(
                    ws_repo_root,
                    want,
                    locator=locator,
                    ref=ref,
                    notes=notes,
                    details={**details, "workspace_ref_mismatch": mismatch_details},
                )
                return bound, locator, source, notes
            if workspace_ref_mode == "strict":
                notes["workspace"]["reason"] = "ref_mismatch"
        elif notes["workspace"]["present"]:
            notes["workspace"]["reason"] = "not_git_repo"

    message = (
        f"local ref not available in workspace: {locator} "
        "(set --workspace-root / ROCS_WORKSPACE_ROOT and checkout the dependency repo locally)"
    )
    if mismatch_details and workspace_ref_mode == "strict":
        details["workspace_ref_mismatch"] = mismatch_details
        message = (
            f"local ref not available in workspace: {locator} "
            f"(workspace ref mismatch in strict mode: {ref!r} is not in the local clone; "
            f"fetch it, e.g. `git -C <clone> fetch --tags`, or use --workspace-ref-mode loose)"
        )
    raise RocsCliError(kind="not_found", message=message, details=details)


def resolve_ref_repo_root(
    locator: str,
    *,
    resolve_refs: bool,
    workspace_root: str | Path | None = None,
    workspace_ref_mode: str | None = None,
) -> tuple[Path, str, dict[str, Any]]:
    if isinstance(workspace_root, str):
        ws_root = Path(workspace_root).expanduser().resolve()
    elif isinstance(workspace_root, Path):
        ws_root = workspace_root.expanduser().resolve()
    else:
        ws_root = workspace_root_from_env()

    ws_mode = (workspace_ref_mode or workspace_ref_mode_from_env() or "strict").strip().lower()
    if ws_mode not in ("strict", "loose"):
        raise RocsCliError(kind="usage", message="--workspace-ref-mode must be strict|loose")

    repo, _origin, source, notes = _repo_root_for_ref(
        locator,
        resolve_refs=resolve_refs,
        workspace_root=ws_root,
        workspace_ref_mode=ws_mode,
    )
    return repo, source, notes


def _strict_binding(notes: dict[str, Any]) -> tuple[tuple[str, str], ...] | None:
    binding = (notes.get("workspace") or {}).get("binding")
    if not isinstance(binding, dict):
        return None
    return (
        ("ontology_tree", str(binding["tree"])),
        ("requested_ref", str(binding["requested_ref"])),
        ("resolved_commit", str(binding["resolved_commit"])),
        *(
            (("submodule_commit", str(binding["submodule_commit"])),)
            if "submodule_commit" in binding
            else ()
        ),
    )


def _layer_source_contract(src_root: Path, *, layer_name: str) -> str | None:
    try:
        return source_contract_for_src_root(src_root)
    except (OSError, UnicodeError, SourceContractSelectorError) as exc:
        raise RocsCliError(
            kind="config",
            message=f"invalid source contract selector for layer {layer_name!r}: {exc}",
            details={"layer": layer_name, "manifest": str(src_root.parent / "manifest.yaml")},
        ) from exc


def _src_root_for_ref(
    locator: str,
    *,
    resolve_refs: bool,
    workspace_root: Path | None,
    workspace_ref_mode: str,
) -> tuple[Path, str, str, dict[str, Any]]:
    repo, origin, source, notes = _repo_root_for_ref(
        locator,
        resolve_refs=resolve_refs,
        workspace_root=workspace_root,
        workspace_ref_mode=workspace_ref_mode,
    )
    return (repo / default_repo_src_path(repo)), origin, source, notes


def resolve_layers(
    repo_root: Path,
    *,
    profile: str | None,
    resolve_refs: bool,
    workspace_root: str | None = None,
    workspace_ref_mode: str | None = None,
    only: str | None = None,
    layer: str | None = None,
) -> tuple[list[LayerSpec], dict[str, Any]]:
    manifest = load_manifest(repo_root)
    rocs_raw = manifest.get("rocs")
    rocs = _require_mapping(rocs_raw, where="manifest.rocs") if rocs_raw is not None else {}
    profiles_raw = rocs.get("profiles")
    profiles = (
        _require_mapping(profiles_raw, where="manifest.rocs.profiles")
        if profiles_raw is not None
        else {}
    )

    default_profile = profiles.get("default")
    if profile is None and isinstance(default_profile, str) and default_profile:
        profile = default_profile

    layer_cfgs: list[dict[str, Any]] = []
    layers_raw = rocs.get("layers")
    if layers_raw is not None:
        for x in _require_optional_list(layers_raw, where="manifest.rocs.layers"):
            if not isinstance(x, dict):
                raise RocsCliError(
                    kind="config", message=f"manifest.rocs.layers entries must be mappings: {x!r}"
                )
            layer_cfgs.append(x)
    else:
        # Back-compat: rocs.layer + depends_on list.
        deps = _require_optional_list(rocs.get("depends_on"), where="manifest.rocs.depends_on")
        for d in deps:
            if not isinstance(d, dict):
                raise RocsCliError(
                    kind="config",
                    message=f"manifest.rocs.depends_on entries must be mappings: {d!r}",
                )
            if d.get("ref"):
                layer_cfgs.append(
                    {"name": str(d.get("layer") or ""), "ref": str(d.get("ref") or "")}
                )
        self_name = str(rocs.get("layer") or "repo")
        layer_cfgs.append({"name": self_name, "path": default_repo_src_path(repo_root)})

    include: set[str] | None = None
    exclude: set[str] = set()
    profile_def: dict[str, Any] | None = None
    if profile:
        profile_def = profiles.get(profile)
        if not isinstance(profile_def, dict):
            raise RocsCliError(
                kind="config",
                message=f"unknown profile {profile!r} (missing rocs.profiles.{profile})",
                details={"profile": profile},
            )
        inc = profile_def.get("include_layers")
        exc = profile_def.get("exclude_layers")
        if inc is not None:
            include = {
                str(x)
                for x in _require_optional_list(
                    inc, where=f"manifest.rocs.profiles.{profile}.include_layers"
                )
            }
        if exc is not None:
            exclude = {
                str(x)
                for x in _require_optional_list(
                    exc, where=f"manifest.rocs.profiles.{profile}.exclude_layers"
                )
            }

    if only is not None and only not in ("path", "ref"):
        raise RocsCliError(kind="usage", message="--only must be path|ref")

    declared_layer_names = {
        str(cfg.get("name") or "") for cfg in layer_cfgs if str(cfg.get("name") or "")
    }

    layers: list[LayerSpec] = []
    resolution_notes: dict[str, dict[str, Any]] = {}
    ws_root = (
        Path(workspace_root).expanduser().resolve() if workspace_root else workspace_root_from_env()
    )
    ws_mode = (workspace_ref_mode or workspace_ref_mode_from_env() or "strict").strip().lower()
    if ws_mode not in ("strict", "loose"):
        raise RocsCliError(kind="usage", message="--workspace-ref-mode must be strict|loose")
    for cfg in layer_cfgs:
        name = str(cfg.get("name") or "")
        if not name:
            raise RocsCliError(kind="config", message=f"layer missing name: {cfg!r}")
        locator_kind, locator_value = _require_layer_locator(cfg, layer_name=name)
        if layer and name != layer:
            continue
        if include is not None and name not in include:
            continue
        if name in exclude:
            continue

        if locator_kind == "path":
            if only == "ref":
                continue
            src_root = (repo_root / locator_value).resolve()
            layers.append(
                LayerSpec(
                    name=name,
                    src_root=src_root,
                    origin=locator_value,
                    kind="path",
                    source="path",
                    source_contract=_layer_source_contract(src_root, layer_name=name),
                )
            )
        else:
            if only == "path":
                continue
            src_root, origin, source, notes = _src_root_for_ref(
                locator_value,
                resolve_refs=resolve_refs,
                workspace_root=ws_root,
                workspace_ref_mode=ws_mode,
            )
            layers.append(
                LayerSpec(
                    name=name,
                    src_root=src_root,
                    origin=origin,
                    kind="ref",
                    source=source,
                    source_contract=_layer_source_contract(src_root, layer_name=name),
                    binding=_strict_binding(notes),
                )
            )
            resolution_notes[name] = notes

    if layer and layer not in declared_layer_names:
        raise RocsCliError(
            kind="usage",
            message=f"unknown layer {layer!r} (declared layers: {sorted(declared_layer_names)})",
            details={"layer": layer, "declared_layers": sorted(declared_layer_names)},
        )

    if (profile is not None or only is not None or layer is not None) and not layers:
        details: dict[str, object] = {"profile": profile}
        if only is not None:
            details["only"] = only
        if layer is not None:
            details["layer"] = layer
        if include is not None:
            details["profile_include_layers"] = sorted(include)
        if exclude:
            details["profile_exclude_layers"] = sorted(exclude)
        raise RocsCliError(
            kind="not_found",
            message="layer selection matched no layers",
            details=details,
        )

    meta = {
        "manifest": manifest,
        "profile": profile,
        "profile_def": profile_def,
        "resolution_notes": resolution_notes,
    }
    return layers, meta
