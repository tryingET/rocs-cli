from __future__ import annotations

import contextlib
import ctypes
import json
import os
import secrets
import shutil
import stat
from collections.abc import Iterator
from pathlib import Path
from typing import Any, Literal, TextIO

import yaml

from rocs_cli.errors import RocsCliError
from rocs_cli.managed_descriptors import (
    _cleanup_inventory,
    _external_output_fds,
    _listdir_at,
    _output_marker_payload,
    _read_marker_at,
    _stat_identity,
    _verify_external_binding,
)
from rocs_cli.managed_paths import KNOWN_COMPANIES as KNOWN_COMPANIES
from rocs_cli.managed_paths import MANAGED_OUTPUT_FILES as MANAGED_OUTPUT_FILES
from rocs_cli.managed_paths import MANAGED_OUTPUT_LOCK as MANAGED_OUTPUT_LOCK
from rocs_cli.managed_paths import ROCS_OUTPUT_MARKER as ROCS_OUTPUT_MARKER
from rocs_cli.managed_paths import ROCS_OUTPUT_MARKER_SCHEMA as ROCS_OUTPUT_MARKER_SCHEMA
from rocs_cli.managed_paths import ROCS_OUTPUT_ROOT_ENV as ROCS_OUTPUT_ROOT_ENV
from rocs_cli.managed_paths import (
    _is_within,
    _require_managed_output_file,
)
from rocs_cli.managed_paths import configured_output_root as configured_output_root
from rocs_cli.managed_paths import infer_company_from_parts as infer_company_from_parts
from rocs_cli.managed_paths import managed_path_blocker as managed_path_blocker
from rocs_cli.managed_paths import (
    workspace_company_inference_is_ambiguous as workspace_company_inference_is_ambiguous,
)


def _ensure_marker_at(root: Path, output: Path, descriptor: int) -> None:
    names = _listdir_at(descriptor)
    if ROCS_OUTPUT_MARKER in names:
        _read_marker_at(root, output, descriptor)
        return
    if names:
        raise RocsCliError(
            kind="config", message=f"external ROCS output root is nonempty and unmarked: {output}"
        )
    payload = (
        json.dumps(_output_marker_payload(root, output), indent=2, sort_keys=True) + "\n"
    ).encode()
    flags = (
        os.O_WRONLY
        | os.O_CREAT
        | os.O_EXCL
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_CLOEXEC", 0)
    )
    try:
        marker_fd = os.open(ROCS_OUTPUT_MARKER, flags, 0o644, dir_fd=descriptor)
    except FileExistsError:
        _read_marker_at(root, output, descriptor)
        return
    try:
        os.write(marker_fd, payload)
        os.fsync(marker_fd)
    finally:
        os.close(marker_fd)
    os.fsync(descriptor)


def ensure_external_output_root(root: Path, output: Path) -> Path:
    root = root.expanduser().resolve()
    configured = _configured_root(root)
    if configured is None or output.expanduser().absolute() != configured:
        raise RocsCliError(kind="config", message="external ROCS output root is not configured")
    with _external_output_fds(root, configured, create=True) as (descriptor, _parent, _name):
        _ensure_marker_at(root, configured, descriptor)
        before = os.fstat(descriptor)
        os.fsync(descriptor)
        _verify_external_binding(root, configured, before)
    return output


def _rename_noreplace(descriptor: int, source: str, target: str) -> None:
    renameat2 = getattr(ctypes.CDLL(None, use_errno=True), "renameat2", None)
    if renameat2 is None:
        raise RocsCliError(kind="config", message="atomic cleanup quarantine is unsupported")
    if renameat2(descriptor, os.fsencode(source), descriptor, os.fsencode(target), 1) != 0:
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error), target)


def _quarantine_unlink(
    descriptor: int, entry: str, file_fd: int, identity: tuple[int, ...]
) -> None:
    quarantine = (
        f".rocs-cleanup-quarantine-{identity[0]:x}-{identity[1]:x}-"
        f"{os.getpid()}-{secrets.token_hex(12)}"
    )
    _rename_noreplace(descriptor, entry, quarantine)
    moved = os.stat(quarantine, dir_fd=descriptor, follow_symlinks=False)
    pinned = os.fstat(file_fd)
    pinned_identity = (
        pinned.st_dev,
        pinned.st_ino,
        pinned.st_mode,
        pinned.st_nlink,
        pinned.st_size,
        pinned.st_mtime_ns,
    )
    if (moved.st_dev, moved.st_ino) != (
        pinned.st_dev,
        pinned.st_ino,
    ) or pinned_identity != identity[:-1]:
        raise RocsCliError(kind="config", message=f"external ROCS output changed: {entry}")
    os.unlink(quarantine, dir_fd=descriptor)


def clear_managed_output_root(
    root: Path, output: Path, *, remove_root: bool, dry_run: bool = False
) -> None:
    root = root.expanduser().resolve()
    configured = _configured_root(root)
    if configured is None or output.expanduser().absolute() != configured:
        if not dry_run and output.exists():
            shutil.rmtree(output) if output.is_dir() else output.unlink()
        return
    _ = remove_root  # External marker directories and the stable lock persist.
    with _external_output_fds(root, configured, create=False) as (descriptor, _parent, _name):
        _marker, marker_identity = _read_marker_at(root, configured, descriptor)
        before = os.fstat(descriptor)
        first, first_deletable = _cleanup_inventory(descriptor)
        if first.get(ROCS_OUTPUT_MARKER) != marker_identity:
            raise RocsCliError(
                kind="config", message="external ROCS output marker changed after validation"
            )
        second, deletable = _cleanup_inventory(descriptor)
        if first != second or first_deletable != deletable:
            raise RocsCliError(
                kind="config", message="external ROCS output changed during cleanup preflight"
            )
        _verify_external_binding(root, configured, before)
        if dry_run:
            return
        opened: dict[str, int] = {}
        try:
            for entry in sorted(deletable):
                fd = os.open(entry, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0), dir_fd=descriptor)
                current = os.fstat(fd)
                current_identity = (
                    current.st_dev,
                    current.st_ino,
                    current.st_mode,
                    current.st_nlink,
                    current.st_size,
                    current.st_mtime_ns,
                    current.st_ctime_ns,
                )
                if current_identity != second[entry] or current.st_nlink != 1:
                    os.close(fd)
                    raise RocsCliError(
                        kind="config", message=f"external ROCS output changed: {entry}"
                    )
                opened[entry] = fd
            current, current_deletable = _cleanup_inventory(descriptor)
            if current != second or current_deletable != deletable:
                raise RocsCliError(
                    kind="config", message="external ROCS output changed before cleanup"
                )
            for entry, fd in opened.items():
                _quarantine_unlink(descriptor, entry, fd, second[entry])
        finally:
            for fd in opened.values():
                os.close(fd)
        retained = {name: identity for name, identity in first.items() if name not in deletable}
        final, final_deletable = _cleanup_inventory(descriptor)
        if final != retained or final_deletable:
            raise RocsCliError(kind="config", message="external ROCS output changed during cleanup")
        os.fsync(descriptor)
        _verify_external_binding(root, configured, before)


@contextlib.contextmanager
def open_managed_output(root: Path, path: Path, mode: Literal["r", "a+"]) -> Iterator[TextIO]:
    root = root.expanduser().resolve()
    configured = _configured_root(root)
    if configured is None or not _is_within(path.expanduser().absolute(), configured):
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open(mode, encoding="utf-8") as stream:
            yield stream
        return
    name = _require_managed_output_file(path, configured)
    flags_by_mode = {"r": os.O_RDONLY, "a+": os.O_RDWR | os.O_CREAT | os.O_APPEND}
    if mode not in flags_by_mode:
        raise ValueError(f"unsupported managed output mode: {mode}")
    with _external_output_fds(root, configured, create=True) as (descriptor, _parent, _name):
        _ensure_marker_at(root, configured, descriptor)
        before = os.fstat(descriptor)
        flags = (
            flags_by_mode[mode]
            | getattr(os, "O_NOFOLLOW", 0)
            | getattr(os, "O_CLOEXEC", 0)
            | getattr(os, "O_NONBLOCK", 0)
        )
        try:
            file_fd = os.open(name, flags, 0o644, dir_fd=descriptor)
        except FileNotFoundError:
            raise
        except OSError as exc:
            raise RocsCliError(
                kind="config", message=f"managed output path is unsafe: {name}"
            ) from exc
        file_stat = os.fstat(file_fd)
        if not stat.S_ISREG(file_stat.st_mode) or file_stat.st_nlink != 1:
            os.close(file_fd)
            raise RocsCliError(
                kind="config", message=f"managed output is not a private regular file: {name}"
            )
        with os.fdopen(file_fd, mode, encoding="utf-8") as stream:
            yield stream
            if mode != "r":
                stream.flush()
                os.fsync(stream.fileno())
        _verify_external_binding(root, configured, before)


def read_managed_output_text(root: Path, path: Path) -> str | None:
    try:
        with open_managed_output(root, path, "r") as stream:
            return stream.read()
    except FileNotFoundError:
        return None


def write_managed_output_text(root: Path, path: Path, text: str) -> None:
    root = root.expanduser().resolve()
    configured = _configured_root(root)
    if configured is None or not _is_within(path.expanduser().absolute(), configured):
        path.write_text(text, "utf-8")
        return
    name = _require_managed_output_file(path, configured)
    with _external_output_fds(root, configured, create=True) as (descriptor, _parent, _name):
        _ensure_marker_at(root, configured, descriptor)
        before = os.fstat(descriptor)
        temporary = f".{name}.rocs-{os.getpid()}-{secrets.token_hex(6)}"
        flags = (
            os.O_WRONLY
            | os.O_CREAT
            | os.O_EXCL
            | getattr(os, "O_NOFOLLOW", 0)
            | getattr(os, "O_CLOEXEC", 0)
        )
        file_fd = os.open(temporary, flags, 0o644, dir_fd=descriptor)
        try:
            with os.fdopen(file_fd, "w", encoding="utf-8") as stream:
                stream.write(text)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, name, src_dir_fd=descriptor, dst_dir_fd=descriptor)
        except BaseException:
            with contextlib.suppress(FileNotFoundError):
                os.unlink(temporary, dir_fd=descriptor)
            raise
        os.fsync(descriptor)
        _verify_external_binding(root, configured, before)


def unlink_managed_output(root: Path, path: Path) -> None:
    configured = _configured_root(root.expanduser().resolve())
    if configured is None or not _is_within(path.expanduser().absolute(), configured):
        path.unlink(missing_ok=True)
        return
    name = _require_managed_output_file(path, configured)
    with _external_output_fds(root.expanduser().resolve(), configured, create=True) as (
        descriptor,
        _p,
        _n,
    ):
        _ensure_marker_at(root.expanduser().resolve(), configured, descriptor)
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        try:
            file_fd = os.open(name, flags, dir_fd=descriptor)
        except FileNotFoundError:
            return
        try:
            opened = os.fstat(file_fd)
            if not stat.S_ISREG(opened.st_mode) or opened.st_nlink != 1:
                raise RocsCliError(
                    kind="config", message=f"managed output is not private regular: {name}"
                )
            _quarantine_unlink(descriptor, name, file_fd, _stat_identity(opened))
        finally:
            os.close(file_fd)
        os.fsync(descriptor)


def list_managed_output_names(root: Path, output: Path) -> list[str]:
    configured = _configured_root(root.expanduser().resolve())
    if configured is None or output.expanduser().absolute() != configured:
        return sorted(path.name for path in output.iterdir()) if output.exists() else []
    with _external_output_fds(root.expanduser().resolve(), configured, create=True) as (
        descriptor,
        _p,
        _n,
    ):
        _ensure_marker_at(root.expanduser().resolve(), configured, descriptor)
        return _listdir_at(descriptor)


def _configured_root(root: Path) -> Path | None:
    # Lazy import avoids a module cycle: layers owns ontology layout selection.
    from rocs_cli.layers import ontology_root

    canonical = root.expanduser().resolve()
    return configured_output_root(canonical, ontology_root(canonical))


def _hash_comment_index(line: str) -> int | None:
    in_single = False
    in_double = False
    escaped = False
    prev = ""

    for idx, ch in enumerate(line):
        if escaped:
            escaped = False
            prev = ch
            continue
        if ch == "\\" and in_double:
            escaped = True
            prev = ch
            continue
        if ch == "'" and not in_double:
            in_single = not in_single
            prev = ch
            continue
        if ch == '"' and not in_single:
            in_double = not in_double
            prev = ch
            continue
        if ch == "#" and not in_single and not in_double and (idx == 0 or prev.isspace()):
            return idx
        prev = ch

    return None


def strip_inline_hash_comment(line: str) -> str:
    idx = _hash_comment_index(line)
    if idx is None:
        return line
    return line[:idx].rstrip()


def strip_hash_comments(text: str) -> str:
    out: list[str] = []
    for raw in text.splitlines():
        out.append(strip_inline_hash_comment(raw))
    return "\n".join(out)


def normalize_shell_lines(text: str) -> list[str]:
    lines: list[str] = []
    for raw in strip_hash_comments(text).splitlines():
        line = raw.strip()
        if line:
            lines.append(line)
    return lines


def _iter_scalar_strings(value: Any):
    if isinstance(value, str):
        yield value
        return
    if isinstance(value, dict):
        for key, nested in value.items():
            yield from _iter_scalar_strings(key)
            yield from _iter_scalar_strings(nested)
        return
    if isinstance(value, list):
        for nested in value:
            yield from _iter_scalar_strings(nested)


def yaml_scalar_strings(text: str) -> list[str] | None:
    try:
        loaded = yaml.safe_load(text)
    except yaml.YAMLError:
        return None
    if loaded is None:
        return []
    return list(_iter_scalar_strings(loaded))


def ensure_managed_output_dir(root: Path, path: Path, *, label: str) -> Path:
    root = root.expanduser().resolve()
    path = path.expanduser()
    configured = _configured_root(root)
    if configured is not None and path.absolute() == configured:
        return ensure_external_output_root(root, configured)
    blocker = managed_path_blocker(root, path / ".rocs-write-probe")
    if blocker is not None:
        raise RocsCliError(
            kind="config",
            message=f"{label} is not writable: {path} ({blocker})",
            details={"path": str(path), "blocker": blocker},
        )
    path.mkdir(parents=True, exist_ok=True)
    return path


def ensure_managed_output_file(root: Path, path: Path, *, label: str) -> Path:
    root = root.expanduser().resolve()
    path = path.expanduser()
    configured = _configured_root(root)
    if configured is not None and _is_within(path.absolute(), configured):
        _require_managed_output_file(path, configured)
        ensure_external_output_root(root, configured)
    blocker = managed_path_blocker(root, path)
    if blocker is not None:
        raise RocsCliError(
            kind="config",
            message=f"{label} is not writable: {path} ({blocker})",
            details={"path": str(path), "blocker": blocker},
        )
    path.parent.mkdir(parents=True, exist_ok=True)
    return path
