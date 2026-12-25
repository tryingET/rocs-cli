"""Bounded filesystem helpers for disposable semantic-release CAS stores."""

from __future__ import annotations

import contextlib
import fcntl
import hashlib
import os
import stat
import time
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from rocs_cli.semantic_release_protocol import jcs_bytes, strict_json_loads

SANDBOX_PREFIX = "rocs-semantic-release-sandbox-"
MAX_FILE_BYTES = 16 * 1024 * 1024
MAX_ENTRIES = 4096
DEFAULT_DEADLINE_MS = 2_000
_ALLOWED_FAULTS = {
    None,
    "before_journal",
    "after_journal",
    "after_head",
    "after_history",
    "after_receipt",
    "process_exit_after_head",
    "process_exit_after_history",
}


class SandboxTransactionError(RuntimeError):
    pass


class CasMismatchError(SandboxTransactionError):
    pass


class ReplayError(SandboxTransactionError):
    pass


class BlockedRecordError(SandboxTransactionError):
    pass


class EffectIndeterminateError(SandboxTransactionError):
    pass


def _closed_digest_list(values: Iterable[str]) -> list[str]:
    result = sorted(set(values))
    if len(result) > MAX_ENTRIES or any(not _valid_digest(value) for value in result):
        raise SandboxTransactionError("blocked digest list is invalid")
    return result


def _deadline(milliseconds: int) -> int:
    if not 1 <= milliseconds <= 300_000:
        raise SandboxTransactionError("deadline is outside bounded range")
    return time.monotonic_ns() + milliseconds * 1_000_000


def _digest(domain: str, value: Any) -> str:
    return "sha256:" + hashlib.sha256(domain.encode("ascii") + b"\0" + jcs_bytes(value)).hexdigest()


def _valid_digest(value: Any) -> bool:
    return (
        type(value) is str
        and len(value) == 71
        and value.startswith("sha256:")
        and all(character in "0123456789abcdef" for character in value[7:])
    )


def _hex_digest(value: str) -> str:
    if not _valid_digest(value):
        raise SandboxTransactionError("invalid digest")
    return value[7:]


def _require_keys(value: Any, keys: set[str]) -> None:
    if type(value) is not dict or set(value) != keys:
        raise SandboxTransactionError("closed object shape mismatch")


def _read_bounded(path: Path) -> bytes:
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
    try:
        fd = os.open(path, flags)
    except OSError as exc:
        raise SandboxTransactionError(f"cannot open bounded file: {path.name}") from exc
    try:
        before = os.fstat(fd)
        if not stat.S_ISREG(before.st_mode) or not 0 <= before.st_size <= MAX_FILE_BYTES:
            raise SandboxTransactionError("bounded file is not regular or exceeds limit")
        chunks: list[bytes] = []
        remaining = before.st_size
        while remaining:
            chunk = os.read(fd, min(1024 * 1024, remaining))
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        raw = b"".join(chunks)
        after = os.fstat(fd)
        stable = ("st_dev", "st_ino", "st_mode", "st_size", "st_mtime_ns", "st_ctime_ns")
        if len(raw) != before.st_size or any(
            getattr(before, key) != getattr(after, key) for key in stable
        ):
            raise SandboxTransactionError("bounded file changed during read")
    finally:
        os.close(fd)
    return raw


def _read_json(path: Path) -> dict[str, Any]:
    value = strict_json_loads(_read_bounded(path))
    if type(value) is not dict:
        raise SandboxTransactionError("bounded JSON file is not an object")
    return value


def _write_exclusive(path: Path, raw: bytes) -> None:
    if len(raw) > MAX_FILE_BYTES:
        raise SandboxTransactionError("bounded write exceeds limit")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags, 0o600)
    try:
        offset = 0
        while offset < len(raw):
            written = os.write(fd, raw[offset:])
            if written <= 0:
                raise SandboxTransactionError("bounded write made no progress")
            offset += written
        os.fsync(fd)
    finally:
        os.close(fd)
    _fsync_dir(path.parent)


def _replace(path: Path, raw: bytes) -> None:
    temp = path.parent / f".{path.name}.tmp-{os.getpid()}-{time.monotonic_ns()}"
    try:
        _write_exclusive(temp, raw)
        os.replace(temp, path)
        _fsync_dir(path.parent)
    finally:
        temp.unlink(missing_ok=True)


def _fsync_dir(path: Path) -> None:
    if path.parent == Path("/proc/self/fd") and path.name.isdigit():
        fd = os.dup(int(path.name))
    else:
        fd = os.open(
            path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
        )
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _remove_tree(root: Path) -> None:
    if root.exists() and root.name.startswith(SANDBOX_PREFIX):
        for path in sorted(root.rglob("*"), key=lambda item: len(item.parts), reverse=True):
            if path.is_dir() and not path.is_symlink():
                path.rmdir()
            else:
                path.unlink()
        root.rmdir()


class _SandboxLayout:
    """Own the verified sandbox directory descriptors and lock for a store."""

    def __init__(self, root: Path, *, deadline_ms: int = DEFAULT_DEADLINE_MS) -> None:
        self.root = root.resolve(strict=True)
        self.deadline_ms = deadline_ms
        self.active_root = self.root / "active"
        self.history_root = self.root / "history"
        self.receipt_root = self.root / "receipts"
        self.staging_root = self.root / "staging"
        self.marker_path = self.root / "SANDBOX.json"
        self.head_path = self.active_root / "head.json"
        self.journal_path = self.root / "pending.json"
        self.lock_path = self.root / "lock"
        self._verify_layout()
        self._dir_fds = self._open_directory_anchors()

    def topology(self) -> dict[str, Path]:
        return {
            "active": self.active_root,
            "history": self.history_root,
            "receipts": self.receipt_root,
            "staging": self.staging_root,
        }

    def _verify_layout(self) -> None:
        if not self.root.name.startswith(SANDBOX_PREFIX):
            raise SandboxTransactionError("not an explicitly named sandbox")
        paths = (
            self.root,
            self.active_root,
            self.history_root,
            self.receipt_root,
            self.staging_root,
        )
        for path in paths:
            info = os.lstat(path)
            if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
                raise SandboxTransactionError("sandbox layout contains non-directory or symlink")
        if len({path.resolve() for path in paths}) != len(paths):
            raise SandboxTransactionError("sandbox roots are not disjoint")
        marker = _read_json(self.marker_path)
        _require_keys(
            marker, {"schema", "production_authorized", "blocked_record_digests", "marker_digest"}
        )
        body = {key: value for key, value in marker.items() if key != "marker_digest"}
        if (
            marker["schema"] != "rocs-semantic-release-sandbox.v0"
            or marker["production_authorized"] is not False
            or marker["marker_digest"] != _digest("rocs.semantic-release-sandbox.v0", body)
        ):
            raise SandboxTransactionError("sandbox marker integrity mismatch")
        if (
            len(list(self.history_root.iterdir())) > MAX_ENTRIES
            or len(list(self.receipt_root.iterdir())) > MAX_ENTRIES
        ):
            raise SandboxTransactionError("sandbox entry limit exceeded")

    def _open_directory_anchors(self) -> dict[str, int]:
        if not Path("/proc/self/fd").is_dir():
            raise SandboxTransactionError("descriptor-anchored paths are unavailable")
        paths = {
            "root": self.root,
            "active": self.active_root,
            "history": self.history_root,
            "receipts": self.receipt_root,
            "staging": self.staging_root,
        }
        flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
        opened: dict[str, int] = {}
        try:
            for key, path in paths.items():
                opened[key] = os.open(path, flags)
        except BaseException:
            for fd in opened.values():
                os.close(fd)
            raise
        return opened

    def _anchor(self, key: str, leaf: str | None = None) -> Path:
        base = Path("/proc/self/fd") / str(self._dir_fds[key])
        return base if leaf is None else base / leaf

    def _verify_anchors(self) -> None:
        paths = {
            "root": self.root,
            "active": self.active_root,
            "history": self.history_root,
            "receipts": self.receipt_root,
            "staging": self.staging_root,
        }
        for key, path in paths.items():
            anchored = os.fstat(self._dir_fds[key])
            current = os.lstat(path)
            if (
                not stat.S_ISDIR(anchored.st_mode)
                or stat.S_ISLNK(current.st_mode)
                or not stat.S_ISDIR(current.st_mode)
                or (anchored.st_dev, anchored.st_ino) != (current.st_dev, current.st_ino)
            ):
                raise SandboxTransactionError("sandbox directory identity drift")
        if (
            len(list(self._anchor("history").iterdir())) > MAX_ENTRIES
            or len(list(self._anchor("receipts").iterdir())) > MAX_ENTRIES
        ):
            raise SandboxTransactionError("sandbox entry limit exceeded")

    def close(self) -> None:
        for fd in getattr(self, "_dir_fds", {}).values():
            with contextlib.suppress(OSError):
                os.close(fd)
        self._dir_fds = {}

    def __del__(self) -> None:
        self.close()

    class _Lock:
        def __init__(self, path: Path, deadline: int) -> None:
            self.deadline = deadline
            self.fd = os.open(path, os.O_RDWR | getattr(os, "O_NOFOLLOW", 0))

        def __enter__(self) -> None:
            while True:
                try:
                    fcntl.flock(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    return
                except BlockingIOError as exc:
                    if time.monotonic_ns() > self.deadline:
                        os.close(self.fd)
                        raise SandboxTransactionError(
                            "transaction deadline exceeded lock acquisition"
                        ) from exc
                    time.sleep(0.001)

        def __exit__(self, *_args: object) -> None:
            fcntl.flock(self.fd, fcntl.LOCK_UN)
            os.close(self.fd)

    def _lock(self, deadline: int) -> _SandboxLayout._Lock:
        return self._Lock(self._anchor("root", "lock"), deadline)
