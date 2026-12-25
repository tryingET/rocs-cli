from __future__ import annotations

import contextlib
import json
import os
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from rocs_cli import __version__
from rocs_cli.errors import RocsCliError
from rocs_cli.layers import dist_dir, manifest_path, parse_ref_locator
from rocs_cli.managed_surface import (
    ensure_managed_output_dir,
    ensure_managed_output_file,
    list_managed_output_names,
    open_managed_output,
    read_managed_output_text,
    unlink_managed_output,
    write_managed_output_text,
)
from rocs_cli.workspace import workspace_ref_mode_from_env

if TYPE_CHECKING:
    from rocs_cli.layers import LayerSpec


_AUTHORITY_RECEIPT = "authority-receipt.json"
_COMMAND_RECEIPT_FMT = "authority-receipt.{command}.json"


@contextlib.contextmanager
def _receipt_lock(f):
    f.seek(0)
    if f.read(1) == "":
        f.seek(0)
        f.write("\0")
        f.flush()
    f.seek(0)
    locked = False
    try:
        if os.name == "nt":
            import msvcrt

            win_lock = getattr(cast(Any, msvcrt), "locking", None)
            lock_flag = getattr(cast(Any, msvcrt), "LK_LOCK", None)
            if callable(win_lock) and lock_flag is not None:
                win_lock(f.fileno(), lock_flag, 1)
                locked = True
        else:
            import fcntl

            fcntl.flock(f.fileno(), fcntl.LOCK_EX)
            locked = True
    except Exception:
        locked = False
    try:
        yield
    finally:
        if locked:
            try:
                f.seek(0)
                if os.name == "nt":
                    import msvcrt

                    win_lock = getattr(cast(Any, msvcrt), "locking", None)
                    unlock_flag = getattr(cast(Any, msvcrt), "LK_UNLCK", None)
                    if callable(win_lock) and unlock_flag is not None:
                        win_lock(f.fileno(), unlock_flag, 1)
                else:
                    import fcntl

                    fcntl.flock(f.fileno(), fcntl.LOCK_UN)
            except Exception:
                pass


def effective_workspace_ref_mode(explicit_mode: str | None) -> str:
    mode = (explicit_mode or workspace_ref_mode_from_env() or "strict").strip().lower()
    if mode not in ("strict", "loose"):
        raise RocsCliError(kind="usage", message="--workspace-ref-mode must be strict|loose")
    return mode


def can_write_authority_receipt(repo_root: Path) -> bool:
    if not repo_root.exists():
        return False
    try:
        return manifest_path(repo_root).exists()
    except RocsCliError:
        return False


def authority_receipt_path(repo_root: Path) -> Path:
    return dist_dir(repo_root) / _AUTHORITY_RECEIPT


def command_authority_receipt_path(repo_root: Path, command: str) -> Path:
    safe = command.strip().lower()
    if not safe:
        raise RocsCliError(kind="usage", message="authority receipt command must not be empty")
    return dist_dir(repo_root) / _COMMAND_RECEIPT_FMT.format(command=safe)


def _ci_profile() -> str | None:
    raw = (os.environ.get("ROCS_CI_PROFILE") or "").strip()
    return raw or None


def _locator_kind(layer_spec: LayerSpec) -> str:
    if layer_spec.kind != "ref":
        return "path"
    parsed = parse_ref_locator(layer_spec.origin)
    if parsed is None:
        return "ref"
    return parsed[0]


def _error_payload(error: RocsCliError | None) -> dict[str, object] | None:
    if error is None:
        return None
    payload: dict[str, object] = {"kind": error.kind, "message": error.message}
    if error.details:
        payload["details"] = error.details
    return payload


def _authority_mode(
    *,
    ok: bool,
    resolve_refs_requested: bool,
    workspace_ref_mode: str,
    layers: list[LayerSpec],
    error: RocsCliError | None,
) -> str:
    ref_layers = [layer for layer in layers if layer.kind == "ref"]
    if error is not None and not ok:
        return "error"
    if not resolve_refs_requested:
        return "local_only"
    if not ref_layers:
        return "no_ref_layers"
    if workspace_ref_mode == "loose" and any(layer.source == "workspace" for layer in ref_layers):
        return "best_effort_workspace_loose"
    return "strict_ref_resolution"


def authority_receipt_payload(
    repo_root: Path,
    *,
    command: str,
    ok: bool,
    profile: str | None,
    resolve_refs_requested: bool,
    workspace_ref_mode: str,
    layers: list[LayerSpec],
    result: Mapping[str, object] | None = None,
    error: RocsCliError | None = None,
    source_contract_conformance: dict[str, object] | None = None,
) -> dict[str, object]:
    ci_profile = _ci_profile()
    layer_sources: list[dict[str, object]] = []
    locator_kinds: set[str] = set()
    ref_layers_present = False
    ref_layer_count = 0
    loose_workspace_ref_layers_used = 0

    for layer_spec in sorted(layers, key=lambda x: x.name):
        locator_kind = _locator_kind(layer_spec)
        if layer_spec.kind == "ref":
            ref_layers_present = True
            ref_layer_count += 1
            if layer_spec.source == "workspace" and workspace_ref_mode == "loose":
                loose_workspace_ref_layers_used += 1
        locator_kinds.add(locator_kind)
        entry: dict[str, object] = {
            "name": layer_spec.name,
            "kind": layer_spec.kind,
            "locator_kind": locator_kind,
            "origin": layer_spec.origin,
            "source": layer_spec.source,
            "src_root": str(layer_spec.src_root),
            "source_contract": layer_spec.source_contract or "legacy",
        }
        if layer_spec.binding:
            entry["binding"] = dict(layer_spec.binding)
        layer_sources.append(entry)

    authority_mode = _authority_mode(
        ok=ok,
        resolve_refs_requested=resolve_refs_requested,
        workspace_ref_mode=workspace_ref_mode,
        layers=layers,
        error=error,
    )

    payload: dict[str, object] = {
        "schema_version": 3,
        "version": __version__,
        "command": command,
        "ok": ok,
        "repo": str(repo_root),
        "profile": profile,
        "ci_profile": ci_profile,
        "authority_mode": authority_mode,
        "authoritative": authority_mode == "strict_ref_resolution",
        "resolve_refs_requested": resolve_refs_requested,
        "workspace_ref_mode": workspace_ref_mode,
        "ref_layers_present": ref_layers_present,
        "ref_layer_count": ref_layer_count,
        "loose_workspace_ref_layers_used": loose_workspace_ref_layers_used,
        "layer_sources": layer_sources,
        "locator_kinds_present": sorted(locator_kinds),
    }
    if (os.environ.get("ROCS_OUTPUT_ROOT") or "").strip():
        payload["output_root"] = dist_dir(repo_root).relative_to(repo_root).as_posix()
    if source_contract_conformance is not None:
        if not ok or error is not None:
            raise ValueError("source-contract conformance requires complete successful operation")
        payload["source_contract_conformance"] = source_contract_conformance
    if result:
        payload["result"] = result
    err = _error_payload(error)
    if err is not None:
        payload["error"] = err
    return payload


def write_authority_receipt(repo_root: Path, payload: dict[str, object]) -> dict[str, Path]:
    command = str(payload.get("command") or "").strip().lower()
    if not command:
        raise RocsCliError(kind="usage", message="authority receipt payload missing command")

    dist = ensure_managed_output_dir(repo_root, dist_dir(repo_root), label="authority receipt dir")

    command_out = ensure_managed_output_file(
        repo_root,
        command_authority_receipt_path(repo_root, command),
        label="authority receipt command artifact",
    )
    aggregate_out = ensure_managed_output_file(
        repo_root,
        authority_receipt_path(repo_root),
        label="authority receipt aggregate artifact",
    )
    lock_path = ensure_managed_output_file(
        repo_root, dist / ".authority-receipt.lock", label="authority receipt lock"
    )

    with open_managed_output(repo_root, lock_path, "a+") as lock_file, _receipt_lock(lock_file):
        write_managed_output_text(
            repo_root, command_out, json.dumps(payload, indent=2, sort_keys=True) + "\n"
        )
        aggregate_across_commands = (
            os.environ.get("ROCS_AUTHORITY_AGGREGATE") or ""
        ).strip() == "1"
        existing_commands: dict[str, object] = {}
        existing_files: dict[str, str] = {}
        if aggregate_across_commands:
            try:
                existing_text = read_managed_output_text(repo_root, aggregate_out)
                existing = json.loads(existing_text) if existing_text is not None else None
            except UnicodeError, json.JSONDecodeError:
                existing = None
            if isinstance(existing, dict) and existing.get("schema_version") == 3:
                cmds = existing.get("commands")
                if isinstance(cmds, dict):
                    existing_commands = {str(k): v for k, v in cmds.items()}
                files = existing.get("command_files")
                if isinstance(files, dict):
                    existing_files = {str(k): str(v) for k, v in files.items()}
        else:
            for name in list_managed_output_names(repo_root, dist):
                if (
                    name.startswith("authority-receipt.")
                    and name.endswith(".json")
                    and name != command_out.name
                ):
                    unlink_managed_output(repo_root, dist / name)

        existing_commands[command] = payload
        existing_files[command] = command_out.name
        aggregate_payload = {
            "schema_version": 3,
            "version": __version__,
            "repo": str(repo_root),
            "last_command": command,
            "command_files": {k: existing_files[k] for k in sorted(existing_files)},
            "commands": {k: existing_commands[k] for k in sorted(existing_commands)},
        }
        if (os.environ.get("ROCS_OUTPUT_ROOT") or "").strip():
            aggregate_payload["output_root"] = dist.relative_to(repo_root).as_posix()
        write_managed_output_text(
            repo_root,
            aggregate_out,
            json.dumps(aggregate_payload, indent=2, sort_keys=True) + "\n",
        )
    return {"aggregate": aggregate_out, "command": command_out}
