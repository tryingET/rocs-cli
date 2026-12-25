"""Descriptor-anchored file and repository handles for routing policy capture."""

from __future__ import annotations

import contextlib
import hashlib
import os
import stat
from collections.abc import Callable, Iterable
from dataclasses import dataclass

from rocs_cli.semantic_router_protocol import RouteProtocolError

type _RaceHook = Callable[[str], None]

_DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC | getattr(os, "O_NOFOLLOW", 0)
_FILE_FLAGS = os.O_RDONLY | os.O_CLOEXEC | getattr(os, "O_NOFOLLOW", 0)
_STAT_FIELDS = ("st_dev", "st_ino", "st_mode", "st_size", "st_mtime_ns")


def _same_stat(left: os.stat_result, right: os.stat_result) -> bool:
    return all(getattr(left, field) == getattr(right, field) for field in _STAT_FIELDS)


def _same_dir(left: os.stat_result, right: os.stat_result) -> bool:
    return (left.st_dev, left.st_ino, left.st_mode) == (right.st_dev, right.st_ino, right.st_mode)


def _identity(value: os.stat_result) -> tuple[int, int]:
    return value.st_dev, value.st_ino


def _close_nodes(nodes: list[_Node]) -> None:
    for node in reversed(nodes):
        with contextlib.suppress(OSError):
            os.close(node.fd)
    nodes.clear()


def _safe_text(value: os.PathLike[str] | str) -> str:
    raw = os.fspath(value)
    if type(raw) is not str or "\0" in raw:
        raise RouteProtocolError("invalid_policy")
    try:
        raw.encode("utf-8", "strict")
    except UnicodeError as exc:
        raise RouteProtocolError("invalid_policy") from exc
    return raw


def _relative_parts(value: os.PathLike[str] | str) -> tuple[str, ...]:
    raw = _safe_text(value)
    if not raw or raw.startswith("/") or raw.endswith("/") or "\\" in raw:
        raise RouteProtocolError("invalid_policy")
    parts = tuple(raw.split("/"))
    if any(part in ("", ".", "..") for part in parts):
        raise RouteProtocolError("invalid_policy")
    return parts


@dataclass
class _Node:
    fd: int
    parent_fd: int | None
    name: str | None
    captured: os.stat_result
    regular: bool = False

    def recheck(self) -> None:
        try:
            opened = os.fstat(self.fd)
            anchored = opened
            if self.parent_fd is not None:
                if self.name is None:
                    raise RouteProtocolError("internal")
                anchored = os.stat(self.name, dir_fd=self.parent_fd, follow_symlinks=False)
        except OSError as exc:
            raise RouteProtocolError("snapshot_changed") from exc
        same = _same_stat if self.regular else _same_dir
        if not same(self.captured, opened) or not same(self.captured, anchored):
            raise RouteProtocolError("snapshot_changed")
        if self.regular and (not stat.S_ISREG(opened.st_mode) or opened.st_nlink != 1):
            raise RouteProtocolError("snapshot_changed")
        if not self.regular and not stat.S_ISDIR(opened.st_mode):
            raise RouteProtocolError("snapshot_changed")


class _Root:
    def __init__(self, nodes: list[_Node]):
        self.nodes = nodes

    @property
    def fd(self) -> int:
        return self.nodes[-1].fd

    def recheck(self) -> None:
        for node in self.nodes:
            node.recheck()

    def close(self) -> None:
        _close_nodes(self.nodes)


def _open_root(path: os.PathLike[str] | str, race_hook: _RaceHook) -> _Root:
    raw = _safe_text(path)
    if not raw or "\\" in raw:
        raise RouteProtocolError("invalid_policy")
    supplied = raw.split("/")[1:] if raw.startswith("/") else raw.split("/")
    if any(part in ("", ".", "..") for part in supplied):
        raise RouteProtocolError("invalid_policy")
    absolute = raw if raw.startswith("/") else os.path.join(os.getcwd(), raw)
    parts = tuple(part for part in absolute.split("/") if part)
    nodes: list[_Node] = []
    try:
        fd = os.open("/", _DIR_FLAGS)
        nodes.append(_Node(fd, None, None, os.fstat(fd)))
        for part in parts:
            parent = nodes[-1].fd
            before = os.stat(part, dir_fd=parent, follow_symlinks=False)
            if not stat.S_ISDIR(before.st_mode):
                raise RouteProtocolError("invalid_policy")
            race_hook("before_root_component_open")
            child = os.open(part, _DIR_FLAGS, dir_fd=parent)
            opened = os.fstat(child)
            if not _same_dir(before, opened):
                os.close(child)
                raise RouteProtocolError("snapshot_changed")
            nodes.append(_Node(child, parent, part, before))
        if len(nodes) == 1:
            raise RouteProtocolError("invalid_policy")
        return _Root(nodes)
    except RouteProtocolError:
        _close_nodes(nodes)
        raise
    except (OSError, UnicodeError) as exc:
        _close_nodes(nodes)
        raise RouteProtocolError("invalid_policy") from exc


def _read_limited(fd: int, maximum: int) -> bytes:
    os.lseek(fd, 0, os.SEEK_SET)
    chunks: list[bytes] = []
    remaining = maximum + 1
    while remaining:
        chunk = os.read(fd, min(remaining, 65_536))
        if not chunk:
            break
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


@dataclass
class _CapturedFile:
    nodes: list[_Node]
    raw: bytes
    maximum: int
    digest: str

    @property
    def identity(self) -> tuple[int, int]:
        return _identity(self.nodes[-1].captured)

    def recheck(self, race_hook: _RaceHook) -> None:
        for node in self.nodes:
            node.recheck()
        final = self.nodes[-1]
        try:
            before = os.fstat(final.fd)
            raw = _read_limited(final.fd, self.maximum)
            after = os.fstat(final.fd)
        except OSError as exc:
            raise RouteProtocolError("snapshot_changed") from exc
        race_hook("during_file_final_recheck")
        for node in self.nodes:
            node.recheck()
        if (
            not _same_stat(final.captured, before)
            or not _same_stat(before, after)
            or len(raw) > self.maximum
            or raw != self.raw
            or "sha256:" + hashlib.sha256(raw).hexdigest() != self.digest
        ):
            raise RouteProtocolError("snapshot_changed")

    def close(self) -> None:
        _close_nodes(self.nodes)


def _capture_file(
    root_fd: int, path: os.PathLike[str] | str, maximum: int, label: str, race_hook: _RaceHook
) -> _CapturedFile:
    parts = _relative_parts(path)
    nodes: list[_Node] = []
    parent = root_fd
    try:
        for part in parts[:-1]:
            before = os.stat(part, dir_fd=parent, follow_symlinks=False)
            if not stat.S_ISDIR(before.st_mode):
                raise RouteProtocolError("invalid_policy")
            child = os.open(part, _DIR_FLAGS, dir_fd=parent)
            opened = os.fstat(child)
            if not _same_dir(before, opened):
                os.close(child)
                raise RouteProtocolError("snapshot_changed")
            nodes.append(_Node(child, parent, part, before))
            parent = child
        name = parts[-1]
        before = os.stat(name, dir_fd=parent, follow_symlinks=False)
        if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1:
            raise RouteProtocolError("invalid_policy")
        if before.st_size > maximum:
            raise RouteProtocolError("resource_exhausted")
        race_hook(f"before_{label}_open")
        fd = os.open(name, _FILE_FLAGS, dir_fd=parent)
        opened = os.fstat(fd)
        if not _same_stat(before, opened):
            os.close(fd)
            raise RouteProtocolError("snapshot_changed")
        nodes.append(_Node(fd, parent, name, before, regular=True))
        raw = _read_limited(fd, maximum)
        after = os.fstat(fd)
        anchored = os.stat(name, dir_fd=parent, follow_symlinks=False)
        if (
            not _same_stat(before, after)
            or not _same_stat(before, anchored)
            or len(raw) != before.st_size
        ):
            raise RouteProtocolError("snapshot_changed")
        if len(raw) > maximum:
            raise RouteProtocolError("resource_exhausted")
        digest = "sha256:" + hashlib.sha256(raw).hexdigest()
        return _CapturedFile(nodes, raw, maximum, digest)
    except RouteProtocolError:
        _close_nodes(nodes)
        raise
    except (OSError, UnicodeError) as exc:
        _close_nodes(nodes)
        raise RouteProtocolError("invalid_policy") from exc


def _is_ancestor(ancestor_fd: int, child_fd: int) -> bool:
    wanted = _identity(os.fstat(ancestor_fd))
    current = os.dup(child_fd)
    try:
        for _ in range(1024):
            here = _identity(os.fstat(current))
            if here == wanted:
                return True
            parent = os.open("..", _DIR_FLAGS, dir_fd=current)
            parent_id = _identity(os.fstat(parent))
            os.close(current)
            current = parent
            if parent_id == here:
                return False
        raise RouteProtocolError("internal")
    finally:
        os.close(current)


def _reject_root_overlap(
    root: _Root, paths: Iterable[os.PathLike[str] | str], race_hook: _RaceHook
) -> None:
    for path in paths:
        other = _open_root(path, race_hook)
        try:
            if _is_ancestor(root.fd, other.fd) or _is_ancestor(other.fd, root.fd):
                raise RouteProtocolError("invalid_policy")
        finally:
            other.close()


def _open_repository(
    path: os.PathLike[str] | str, race_hook: _RaceHook
) -> tuple[_Root, _Node | None, _Node]:
    root = _open_root(path, race_hook)
    git_node: _Node | None = None
    objects_node: _Node | None = None
    try:
        try:
            info = os.stat(".git", dir_fd=root.fd, follow_symlinks=False)
        except FileNotFoundError:
            info = None
        if info is not None:
            if not stat.S_ISDIR(info.st_mode):
                raise RouteProtocolError("invalid_policy")
            git_fd = os.open(".git", _DIR_FLAGS, dir_fd=root.fd)
            git_node = _Node(git_fd, root.fd, ".git", info)
            if not _same_dir(info, os.fstat(git_fd)):
                raise RouteProtocolError("snapshot_changed")
        else:
            git_fd = root.fd
        try:
            os.stat("commondir", dir_fd=git_fd, follow_symlinks=False)
        except FileNotFoundError:
            pass
        else:
            raise RouteProtocolError("invalid_policy")
        obj = os.stat("objects", dir_fd=git_fd, follow_symlinks=False)
        if not stat.S_ISDIR(obj.st_mode):
            raise RouteProtocolError("invalid_policy")
        obj_fd = os.open("objects", _DIR_FLAGS, dir_fd=git_fd)
        objects_node = _Node(obj_fd, git_fd, "objects", obj)
        if not _same_dir(obj, os.fstat(obj_fd)):
            raise RouteProtocolError("snapshot_changed")
        return root, git_node, objects_node
    except (RouteProtocolError, OSError) as exc:
        if objects_node:
            os.close(objects_node.fd)
        if git_node:
            os.close(git_node.fd)
        root.close()
        if isinstance(exc, RouteProtocolError):
            raise
        raise RouteProtocolError("invalid_policy") from exc
