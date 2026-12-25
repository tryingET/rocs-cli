"""Descriptor-bound helpers for external output roots, markers and inventories."""

from __future__ import annotations

import contextlib
import json
import os
import stat
from pathlib import Path

from rocs_cli.errors import RocsCliError
from rocs_cli.managed_paths import (
    MANAGED_OUTPUT_FILES,
    MANAGED_OUTPUT_LOCK,
    ROCS_OUTPUT_MARKER,
    ROCS_OUTPUT_MARKER_SCHEMA,
    _cleanup_quarantine_identity,
    _is_managed_transient,
)


def _output_marker_payload(root: Path, output: Path) -> dict[str, object]:
    return {
        "schema": ROCS_OUTPUT_MARKER_SCHEMA,
        "purpose": "rocs-managed-output",
        "path": output.relative_to(root).as_posix(),
    }


_DIRECTORY_FLAGS = (
    os.O_RDONLY
    | getattr(os, "O_DIRECTORY", 0)
    | getattr(os, "O_NOFOLLOW", 0)
    | getattr(os, "O_CLOEXEC", 0)
)


def _listdir_at(descriptor: int) -> list[str]:
    scan = os.open(".", _DIRECTORY_FLAGS, dir_fd=descriptor)
    try:
        return sorted(os.listdir(scan))
    finally:
        os.close(scan)


def _stat_identity(value: os.stat_result) -> tuple[int, ...]:
    return (
        value.st_dev,
        value.st_ino,
        value.st_mode,
        value.st_nlink,
        value.st_size,
        value.st_mtime_ns,
        value.st_ctime_ns,
    )


@contextlib.contextmanager
def _external_output_fds(root: Path, output: Path, *, create: bool):
    root = root.expanduser().resolve()
    output = output.expanduser().absolute()
    parts = output.relative_to(root).parts
    descriptors = [os.open(root, _DIRECTORY_FLAGS)]
    try:
        for part in parts:
            try:
                descriptor = os.open(part, _DIRECTORY_FLAGS, dir_fd=descriptors[-1])
            except FileNotFoundError:
                if not create:
                    raise
                os.mkdir(part, 0o755, dir_fd=descriptors[-1])
                descriptor = os.open(part, _DIRECTORY_FLAGS, dir_fd=descriptors[-1])
            except OSError as exc:
                raise RocsCliError(
                    kind="config", message=f"external ROCS output path is unsafe: {output}"
                ) from exc
            descriptors.append(descriptor)
    except BaseException:
        for descriptor in reversed(descriptors):
            os.close(descriptor)
        raise
    try:
        yield descriptors[-1], descriptors[-2], parts[-1]
    finally:
        for descriptor in reversed(descriptors):
            os.close(descriptor)


def _read_marker_at(
    root: Path, output: Path, descriptor: int
) -> tuple[dict[str, object], tuple[int, ...]]:
    flags = (
        os.O_RDONLY
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_CLOEXEC", 0)
        | getattr(os, "O_NONBLOCK", 0)
    )
    try:
        marker_fd = os.open(ROCS_OUTPUT_MARKER, flags, dir_fd=descriptor)
    except FileNotFoundError as exc:
        raise RocsCliError(
            kind="config", message=f"external ROCS output root is unmarked: {output}"
        ) from exc
    except OSError as exc:
        raise RocsCliError(
            kind="config", message="external ROCS output marker path is unsafe"
        ) from exc
    try:
        marker_stat = os.fstat(marker_fd)
        if not stat.S_ISREG(marker_stat.st_mode) or marker_stat.st_nlink != 1:
            raise RocsCliError(
                kind="config", message="external ROCS output marker is not a private regular file"
            )
        data = os.read(marker_fd, 16385)
        if len(data) > 16384:
            raise RocsCliError(kind="config", message="external ROCS output marker is too large")
        payload = json.loads(data.decode("utf-8"))
        marker_after = os.fstat(marker_fd)
        if _stat_identity(marker_stat) != _stat_identity(marker_after):
            raise RocsCliError(
                kind="config", message="external ROCS output marker changed during read"
            )
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise RocsCliError(kind="config", message="external ROCS output marker is invalid") from exc
    finally:
        os.close(marker_fd)
    expected = _output_marker_payload(root, output)
    if payload != expected:
        raise RocsCliError(kind="config", message="external ROCS output marker identity mismatch")
    return expected, _stat_identity(marker_after)


def _verify_external_binding(root: Path, output: Path, before: os.stat_result) -> None:
    with _external_output_fds(root, output, create=False) as (current, _parent, _name):
        after = os.fstat(current)
        if (before.st_dev, before.st_ino) != (after.st_dev, after.st_ino):
            raise RocsCliError(
                kind="config", message="external ROCS output root changed during operation"
            )


def _cleanup_inventory(descriptor: int) -> tuple[dict[str, tuple[int, ...]], set[str]]:
    identities: dict[str, tuple[int, ...]] = {}
    deletable: set[str] = set()
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    for entry in _listdir_at(descriptor):
        quarantine_identity = _cleanup_quarantine_identity(entry)
        delete = (
            entry in MANAGED_OUTPUT_FILES
            or _is_managed_transient(entry)
            or quarantine_identity is not None
        )
        if not delete and entry not in {ROCS_OUTPUT_MARKER, MANAGED_OUTPUT_LOCK}:
            raise RocsCliError(
                kind="config", message=f"external ROCS output contains unknown file: {entry}"
            )
        try:
            file_fd = os.open(entry, flags, dir_fd=descriptor)
        except OSError as exc:
            raise RocsCliError(
                kind="config", message=f"external ROCS output entry is unsafe: {entry}"
            ) from exc
        try:
            opened = os.fstat(file_fd)
            if not stat.S_ISREG(opened.st_mode) or opened.st_nlink != 1:
                raise RocsCliError(
                    kind="config", message=f"external ROCS output entry is not private: {entry}"
                )
            identities[entry] = _stat_identity(opened)
            if (
                quarantine_identity is not None
                and (opened.st_dev, opened.st_ino) != quarantine_identity
            ):
                raise RocsCliError(
                    kind="config", message=f"cleanup quarantine identity mismatch: {entry}"
                )
            if delete:
                deletable.add(entry)
        finally:
            os.close(file_fd)
    return identities, deletable
