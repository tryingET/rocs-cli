"""Repository maintenance, release and diagnostic operations exposed by Wave 1."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

from rocs_cli import __version__
from rocs_cli.layers import dist_dir, ontology_root
from rocs_cli.managed_paths import _is_managed_transient
from rocs_cli.managed_surface import (
    MANAGED_OUTPUT_FILES,
    MANAGED_OUTPUT_LOCK,
    clear_managed_output_root,
    configured_output_root,
)
from rocs_cli.vendored import validate_vendor_source_layout


def _distribution_root() -> Path:
    """Return the self-contained project root containing this package."""
    root = Path(__file__).resolve().parents[2]
    validate_vendor_source_layout(root)
    return root


def release_plan(version: str, *, project: Path | None = None) -> dict[str, Any]:
    import re

    if re.fullmatch(r"\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.-]+)?", version) is None:
        raise ValueError(f"invalid release version: {version}")
    return {
        "schema_version": 1,
        "operation": "plan",
        "current_version": __version__,
        "target_version": version,
        "project": str((project or _distribution_root()).resolve()),
    }


def release_apply(version: str, *, project: Path | None = None) -> dict[str, Any]:
    import re

    root = (project or _distribution_root()).resolve()
    payload = release_plan(version, project=root)
    pyproject = root / "pyproject.toml"
    init_py = root / "src/rocs_cli/__init__.py"
    originals = {pyproject: pyproject.read_bytes(), init_py: init_py.read_bytes()}
    py_text, py_count = re.subn(
        r'(?m)^version = "[^"]+"$', f'version = "{version}"', originals[pyproject].decode(), count=1
    )
    init_text, init_count = re.subn(
        r'(?m)^__version__ = "[^"]+"$',
        f'__version__ = "{version}"',
        originals[init_py].decode(),
        count=1,
    )
    if py_count != 1 or init_count != 1:
        raise ValueError("project version declarations are missing or inconsistent")
    try:
        for path, text in ((pyproject, py_text), (init_py, init_text)):
            temp = path.with_name(f".{path.name}.release-{os.getpid()}")
            temp.write_text(text, "utf-8")
            os.replace(temp, path)
    except BaseException:
        for path, data in originals.items():
            path.write_bytes(data)
        raise
    payload["operation"] = "apply"
    return payload


def cleanup(repo: Path, *, dry_run: bool = False) -> dict[str, Any]:
    root = repo.expanduser().resolve(strict=True)
    if root == Path(root.anchor) or not root.is_dir():
        raise ValueError("unsafe repository root")
    manifests = tuple(
        root / path
        for path in (
            "ontology/manifest.yaml",
            "ontology/manifest.yml",
            "manifest.yaml",
            "manifest.yml",
        )
    )
    pyproject = root / "pyproject.toml"
    is_source = (
        pyproject.is_file()
        and not pyproject.is_symlink()
        and 'name = "rocs-cli"' in pyproject.read_text("utf-8")
    )
    if not any(path.is_file() and not path.is_symlink() for path in manifests) and not is_source:
        raise ValueError("repository identity is not verifiable")
    override = configured_output_root(root, ontology_root(root))
    if override is not None:
        present = override.exists()
        removed = [str(override.relative_to(root))] if present else []
        if present:
            clear_managed_output_root(root, dist_dir(root), remove_root=True, dry_run=dry_run)
        return {"schema_version": 1, "repo": str(root), "dry_run": dry_run, "removed": removed}
    # Only the layout's own output directory, and only names ROCS writes there: a nested
    # `ontology/` consumer's root `dist/` belongs to the project's own build, never to ROCS.
    has_manifest = any(path.is_file() and not path.is_symlink() for path in manifests)
    target = (ontology_root(root) if has_manifest else root) / "dist"
    target.resolve(strict=False).relative_to(root)
    if target.is_symlink():
        raise ValueError(f"refusing symlink cleanup target: {target}")
    removed: list[str] = []
    retained: list[str] = []
    if target.is_dir():
        for entry in sorted(target.iterdir(), key=lambda item: item.name):
            name = entry.name
            managed = (
                name in MANAGED_OUTPUT_FILES
                or name == MANAGED_OUTPUT_LOCK
                or _is_managed_transient(name)
            )
            if not managed or entry.is_symlink() or not entry.is_file():
                retained.append(str(entry.relative_to(root)))
                continue
            removed.append(str(entry.relative_to(root)))
            if not dry_run:
                entry.unlink()
        if not dry_run and not retained:
            target.rmdir()
    elif target.exists():
        raise ValueError(f"refusing non-directory cleanup target: {target}")
    return {
        "schema_version": 1,
        "repo": str(root),
        "dry_run": dry_run,
        "removed": removed,
        "retained": retained,
    }


def doctor(repo: Path) -> tuple[dict[str, Any], int]:
    root = repo.expanduser().resolve()
    identity = {"name": "rocs-cli", "version": __version__, "executable": sys.executable}
    checks = {
        "repo": root.is_dir(),
        "manifest": any(
            (root / p).is_file()
            for p in (
                "ontology/manifest.yaml",
                "ontology/manifest.yml",
                "manifest.yaml",
                "manifest.yml",
            )
        ),
    }
    ok = all(checks.values())
    return {"schema_version": 1, "ok": ok, "tool": identity, "checks": checks}, 0 if ok else 1


def generate(out: Path, count: int) -> dict[str, Any]:
    from rocs_cli.generator import generate_repo

    repo = generate_repo(out, count=count)
    return {"schema_version": 1, "repo": str(repo), "concepts": count}


def benchmark(command: str, count: int, runs: int) -> dict[str, Any]:
    from rocs_cli.generator import generate_repo

    with tempfile.TemporaryDirectory() as td:
        repo = generate_repo(Path(td) / "repo", count=count)
        samples = []
        env = {**os.environ, "ROCS_CACHE_DIR": str(Path(td) / "cache")}
        for _ in range(runs + 1):
            start = time.perf_counter()
            subprocess.run(
                [sys.executable, "-m", "rocs_cli", command, "--repo", str(repo), "--json"],
                env=env,
                check=True,
                stdout=subprocess.DEVNULL,
            )
            samples.append((time.perf_counter() - start) * 1000)
    warm = sorted(samples[1:])
    return {
        "schema_version": 1,
        "command": command,
        "concepts": count,
        "cold_ms": samples[0],
        "warm_ms": samples[1:],
        "warm_median_ms": warm[len(warm) // 2] if warm else 0,
    }
