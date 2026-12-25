import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from typing import Any

from _cli_support import _parse_json, _run_capture, _write

from rocs_cli.workspace import _project_path_from_remote_url, git_rev_sha


class _Env:
    def __init__(self, **updates: str) -> None:
        self._updates = updates
        self._prev: dict[str, str | None] = {}

    def __enter__(self) -> None:
        for k, v in self._updates.items():
            self._prev[k] = os.environ.get(k)
            os.environ[k] = v

    def __exit__(self, exc_type, exc, tb) -> None:
        for k, prev in self._prev.items():
            if prev is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = prev


def _git(repo: Path, args: list[str]) -> None:
    subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def _init_workspace_repo(
    repo: Path,
    *,
    project_path: str,
    tag: str,
    make_mismatch: bool,
    origin_project_path: str | None = None,
    layout: str = "nested",
) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, ["init"])
    _git(repo, ["config", "user.email", "test@example.invalid"])
    _git(repo, ["config", "user.name", "test"])

    origin_pp = origin_project_path or project_path
    _git(repo, ["remote", "add", "origin", f"http://example.invalid/{origin_pp}.git"])

    ontology_root = repo if layout == "root" else repo / "ontology"
    _write(ontology_root / "manifest.yaml", "rocs:\n  layer: dep\n")
    _write(ontology_root / "src" / "system4d.yaml", "system4d: {}\n")
    _git(repo, ["add", "."])
    _git(repo, ["commit", "-m", "init"])
    _git(repo, ["tag", tag])

    if make_mismatch:
        _write(repo / "README.md", "mismatch\n")
        _git(repo, ["add", "README.md"])
        _git(repo, ["commit", "-m", "mismatch"])


def _git_out(repo: Path, args: list[str]) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True
    ).stdout.strip()


def _validate_receipt(repo: Path) -> dict[str, Any]:
    """The validate authority receipt, whether written standalone or aggregated by command."""
    payload = json.loads((repo / "ontology" / "dist" / "authority-receipt.json").read_text("utf-8"))
    if "commands" not in payload:
        return payload
    commands = payload["commands"]
    return commands["validate"] if "validate" in commands else commands["build"]


def _mk_rocs_repo(tmp: Path, *, locator: str) -> Path:
    repo = tmp / "repo"
    _write(
        repo / "ontology" / "manifest.yaml",
        "\n".join(
            [
                "rocs:",
                "  layers:",
                "    - name: dep",
                f"      ref: {locator!r}",
                "    - name: core",
                "      path: ontology/src",
                "",
            ]
        ),
    )
    _write(repo / "ontology" / "src" / "system4d.yaml", "system4d: {}\n")
    return repo


class TestWorkspaceResolution(unittest.TestCase):
    def test_workspace_git_rev_sha_rejects_dash_ref(self) -> None:
        project_path = "ai-society/core/dep"
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            repo = td_path / "dep"
            _init_workspace_repo(repo, project_path=project_path, tag="v1", make_mismatch=False)

            good = git_rev_sha(repo, "v1")
            self.assertIsNotNone(good)
            self.assertIsNone(git_rev_sha(repo, "--help"))

    def test_workspace_resolution_ignores_inherited_git_hook_environment(self) -> None:
        project_path = "core/dep"
        locator = f"<repo:{project_path}@v1>"
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            ws = td_path / "ws"
            dep = ws / "core" / "dep"
            _init_workspace_repo(dep, project_path=project_path, tag="v1", make_mismatch=False)
            repo = _mk_rocs_repo(td_path, locator=locator)

            hook_repo = td_path / "hook-repo"
            _init_workspace_repo(
                hook_repo,
                project_path="softwareco/hook-repo",
                tag="v1",
                make_mismatch=True,
            )
            with _Env(GIT_DIR=str(hook_repo / ".git"), GIT_WORK_TREE=str(hook_repo)):
                code, out = _run_capture(
                    [
                        "resolve",
                        "--repo",
                        str(repo),
                        "--resolve-refs",
                        "--workspace-root",
                        str(ws),
                        "--workspace-ref-mode",
                        "strict",
                        "--json",
                    ]
                )

            self.assertEqual(code, 0)
            payload = _parse_json(out)
            dep_layer = next(x for x in payload["layers"] if x["name"] == "dep")
            self.assertEqual(dep_layer["source"], "workspace")

    def test_remote_url_parser_handles_urls_with_port(self) -> None:
        cases = {
            "ssh://git@192.168.161.10:2224/ai-society/core/ontology-kernel.git": (
                "ai-society/core/ontology-kernel"
            ),
            "https://token@192.168.161.10:8929/ai-society/softwareco/ontology.git": (
                "ai-society/softwareco/ontology"
            ),
            "git@192.168.161.10:ai-society/core/rocs-cli.git": "ai-society/core/rocs-cli",
        }
        for remote_url, want in cases.items():
            with self.subTest(remote_url=remote_url):
                self.assertEqual(_project_path_from_remote_url(remote_url), want)

    def test_workspace_repo_locator_resolves_from_workspace(self) -> None:
        project_path = "core/dep"
        locator = f"<repo:{project_path}@v1>"
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            ws = td_path / "ws"
            _init_workspace_repo(
                ws / "core" / "dep", project_path=project_path, tag="v1", make_mismatch=False
            )
            repo = _mk_rocs_repo(td_path, locator=locator)

            code, out = _run_capture(
                [
                    "resolve",
                    "--repo",
                    str(repo),
                    "--resolve-refs",
                    "--workspace-root",
                    str(ws),
                    "--workspace-ref-mode",
                    "strict",
                    "--json",
                ]
            )
            self.assertEqual(code, 0)
            payload = _parse_json(out)
            dep = next(x for x in payload["layers"] if x["name"] == "dep")
            self.assertEqual(dep["source"], "workspace")

    def test_workspace_repo_locator_resolves_root_layout_ontology_repo_src(self) -> None:
        project_path = "holdingco/ontology"
        locator = f"<repo:{project_path}@v1>"
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            ws = td_path / "ws"
            _init_workspace_repo(
                ws / "holdingco" / "ontology",
                project_path=project_path,
                tag="v1",
                make_mismatch=False,
                layout="root",
            )
            repo = _mk_rocs_repo(td_path, locator=locator)

            code, out = _run_capture(
                [
                    "resolve",
                    "--repo",
                    str(repo),
                    "--resolve-refs",
                    "--workspace-root",
                    str(ws),
                    "--workspace-ref-mode",
                    "strict",
                    "--json",
                ]
            )
            self.assertEqual(code, 0)
            payload = _parse_json(out)
            dep = next(x for x in payload["layers"] if x["name"] == "dep")
            self.assertEqual(dep["source"], "workspace")
            self.assertEqual(
                dep["src_root"], str((ws / "holdingco" / "ontology" / "src").resolve())
            )

    def test_repo_locator_uses_workspace_layout_without_origin_match(self) -> None:
        project_path = "core/dep"
        locator = f"<repo:{project_path}@v1>"
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            ws = td_path / "ws"
            _init_workspace_repo(
                ws / "core" / "dep",
                project_path=project_path,
                origin_project_path="github/example/dep",
                tag="v1",
                make_mismatch=False,
            )
            repo = _mk_rocs_repo(td_path, locator=locator)

            code, out = _run_capture(
                [
                    "resolve",
                    "--repo",
                    str(repo),
                    "--resolve-refs",
                    "--workspace-root",
                    str(ws),
                    "--workspace-ref-mode",
                    "strict",
                    "--json",
                ]
            )
            self.assertEqual(code, 0)
            payload = _parse_json(out)
            dep = next(x for x in payload["layers"] if x["name"] == "dep")
            self.assertEqual(dep["source"], "workspace")

    def test_repo_locator_does_not_strip_arbitrary_prefix_segments(self) -> None:
        locator = "<repo:foo/bar/repo@v1>"
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            ws = td_path / "ws"
            _init_workspace_repo(
                ws / "bar" / "repo", project_path="bar/repo", tag="v1", make_mismatch=False
            )
            repo = _mk_rocs_repo(td_path, locator=locator)

            code, out = _run_capture(
                [
                    "resolve",
                    "--repo",
                    str(repo),
                    "--resolve-refs",
                    "--workspace-root",
                    str(ws),
                    "--workspace-ref-mode",
                    "strict",
                    "--json",
                ]
            )
            self.assertEqual(code, 1)
            payload = _parse_json(out)
            self.assertEqual(payload.get("ok"), False)
            self.assertIn("local ref not available", payload.get("error", {}).get("message", ""))

    def test_strict_mismatch_resolves_the_exact_ref_from_a_snapshot(self) -> None:
        project_path = "core/dep"
        locator = f"<repo:{project_path}@v1>"
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            ws = td_path / "ws"
            dep = ws / "core" / "dep"
            _init_workspace_repo(dep, project_path=project_path, tag="v1", make_mismatch=True)
            # The checkout moves past the pinned tag and changes ontology content there.
            _write(dep / "ontology" / "src" / "system4d.yaml", "system4d: {moved: true}\n")
            _git(dep, ["commit", "-qam", "moved past v1"])
            repo = _mk_rocs_repo(td_path, locator=locator)

            with _Env(ROCS_CACHE_DIR=str(td_path / "cache")):
                code, out = _run_capture(
                    [
                        "resolve",
                        "--repo",
                        str(repo),
                        "--resolve-refs",
                        "--workspace-root",
                        str(ws),
                        "--workspace-ref-mode",
                        "strict",
                        "--json",
                    ]
                )
            self.assertEqual(code, 0, out)
            payload = _parse_json(out)
            dep_layer = next(layer for layer in payload["layers"] if layer["name"] == "dep")
            self.assertEqual(dep_layer["source"], "workspace_ref_snapshot")
            src = Path(dep_layer["src_root"])
            self.assertTrue(src.is_relative_to(td_path / "cache" / "workspace-ref-snapshots"))
            # Strict binds the tag's bytes, not the moved checkout's.
            self.assertEqual((src / "system4d.yaml").read_text("utf-8"), "system4d: {}\n")
            self.assertEqual(_git_out(dep, ["status", "--porcelain"]), "")

    def _strict_resolve(self, td_path: Path, ws: Path, locator: str) -> dict[str, Any]:
        repo = _mk_rocs_repo(td_path, locator=locator)
        with _Env(ROCS_CACHE_DIR=str(td_path / "cache")):
            code, out = _run_capture(
                [
                    "resolve",
                    "--repo",
                    str(repo),
                    "--resolve-refs",
                    "--workspace-root",
                    str(ws),
                    "--workspace-ref-mode",
                    "strict",
                    "--json",
                ]
            )
        self.assertEqual(code, 0, out)
        return next(layer for layer in _parse_json(out)["layers"] if layer["name"] == "dep")

    def test_strict_uses_checkout_in_place_when_only_non_ontology_files_moved(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            ws = td_path / "ws"
            # make_mismatch moves HEAD with a README edit; the ontology tree is unchanged.
            _init_workspace_repo(
                ws / "core" / "dep", project_path="core/dep", tag="v1", make_mismatch=True
            )
            dep_layer = self._strict_resolve(td_path, ws, "<repo:core/dep@v1>")
            self.assertEqual(dep_layer["source"], "workspace")
            self.assertEqual(
                Path(dep_layer["src_root"]), (ws / "core" / "dep" / "ontology" / "src").resolve()
            )
            self.assertFalse((td_path / "cache" / "workspace-ref-snapshots").exists())

    def test_strict_ignores_uncommitted_ontology_edits_at_the_pinned_commit(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            ws = td_path / "ws"
            dep = ws / "core" / "dep"
            _init_workspace_repo(dep, project_path="core/dep", tag="v1", make_mismatch=False)
            _write(dep / "ontology" / "src" / "system4d.yaml", "system4d: {uncommitted: true}\n")
            dep_layer = self._strict_resolve(td_path, ws, "<repo:core/dep@v1>")
            self.assertEqual(dep_layer["source"], "workspace_ref_snapshot")
            self.assertEqual(
                (Path(dep_layer["src_root"]) / "system4d.yaml").read_text("utf-8"), "system4d: {}\n"
            )

    def _resolve(
        self, td_path: Path, ws: Path, locator: str, mode: str, *extra: str
    ) -> tuple[int, dict[str, Any]]:
        repo = _mk_rocs_repo(td_path, locator=locator)
        with _Env(ROCS_CACHE_DIR=str(td_path / "cache")):
            code, out = _run_capture(
                [
                    "resolve",
                    "--repo",
                    str(repo),
                    "--resolve-refs",
                    "--workspace-root",
                    str(ws),
                    "--workspace-ref-mode",
                    mode,
                    "--json",
                    *extra,
                ]
            )
        return code, _parse_json(out)

    def test_strict_fails_closed_on_an_ignored_nested_ontology_repo(self) -> None:
        # holdingco's shape (AK 6329): the company repo tracks only ontology/.gitkeep, ignores
        # ontology/, and a separate nested repo holds the content. `git status` shows nothing.
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            ws = td_path / "ws"
            outer = ws / "holdingco"
            outer.mkdir(parents=True)
            _git(outer, ["init", "-q"])
            _git(outer, ["config", "user.email", "test@example.invalid"])
            _git(outer, ["config", "user.name", "test"])
            _write(outer / ".gitignore", "ontology/\n")
            _write(outer / "ontology" / ".gitkeep", "")
            _git(outer, ["add", ".gitignore"])
            _git(outer, ["add", "-f", "ontology/.gitkeep"])
            _git(outer, ["commit", "-qm", "init"])
            _git(outer, ["tag", "v1"])
            _init_workspace_repo(
                outer / "ontology",
                project_path="holdingco/ontology",
                tag="v1",
                make_mismatch=False,
                layout="root",
            )
            _write(outer / "ontology" / "src" / "system4d.yaml", "system4d: {uncommitted: true}\n")
            self.assertEqual(
                _git_out(
                    outer, ["status", "--porcelain", "--untracked-files=all", "--", "ontology"]
                ),
                "",
            )

            code, payload = self._resolve(td_path, ws, "<repo:holdingco@v1>", "strict")
            self.assertEqual(code, 1)
            error = payload["error"]
            self.assertEqual(error["kind"], "not_found")
            self.assertIn("has no committed ontology/src", error["message"])
            self.assertNotIn("fetch --tags", error["message"])
            self.assertEqual(error["details"]["missing_tree"], "ontology/src")
            self.assertFalse((td_path / "cache" / "workspace-ref-snapshots").exists())
            # Loose mode stays explicitly best-effort and reads the working tree.
            code, payload = self._resolve(td_path, ws, "<repo:holdingco@v1>", "loose")
            self.assertEqual(code, 0)
            dep_layer = next(layer for layer in payload["layers"] if layer["name"] == "dep")
            self.assertEqual(dep_layer["source"], "workspace")

    def test_strict_reads_a_snapshot_when_ignored_files_sit_in_the_layer(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            ws = td_path / "ws"
            dep = ws / "core" / "dep"
            _init_workspace_repo(dep, project_path="core/dep", tag="v1", make_mismatch=False)
            _write(dep / ".git" / "info" / "exclude", "ontology/src/reference/\n")
            _write(
                dep / "ontology" / "src" / "reference" / "concepts" / "core.Ghost.md",
                "---\nont: {}\n---\n",
            )
            self.assertEqual(_git_out(dep, ["status", "--porcelain", "--untracked-files=all"]), "")
            dep_layer = self._strict_resolve(td_path, ws, "<repo:core/dep@v1>")
            self.assertEqual(dep_layer["source"], "workspace_ref_snapshot")
            self.assertFalse((Path(dep_layer["src_root"]) / "reference").exists())

    def test_strict_reads_a_snapshot_when_a_nested_repo_sits_in_the_layer(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            ws = td_path / "ws"
            dep = ws / "core" / "dep"
            _init_workspace_repo(dep, project_path="core/dep", tag="v0", make_mismatch=False)
            sub = dep / "ontology" / "src" / "sub"
            sub.mkdir()
            _git(sub, ["init", "-q"])
            _git(sub, ["config", "user.email", "test@example.invalid"])
            _git(sub, ["config", "user.name", "test"])
            _write(sub / "core.Sub.md", "nested bytes\n")
            _git(sub, ["add", "."])
            _git(sub, ["commit", "-qm", "sub"])
            # A clean gitlink: `git status` of the outer repo cannot see the nested files.
            gitlink = f"160000,{_git_out(sub, ['rev-parse', 'HEAD'])},ontology/src/sub"
            _git(dep, ["update-index", "--add", "--cacheinfo", gitlink])
            _git(dep, ["commit", "-qm", "gitlink"])
            _git(dep, ["tag", "v1"])
            self.assertEqual(_git_out(dep, ["status", "--porcelain", "--untracked-files=all"]), "")
            dep_layer = self._strict_resolve(td_path, ws, "<repo:core/dep@v1>")
            self.assertEqual(dep_layer["source"], "workspace_ref_snapshot")
            self.assertFalse((Path(dep_layer["src_root"]) / "sub" / "core.Sub.md").exists())

    def test_strict_stays_in_place_when_ignored_files_sit_outside_the_layer(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            ws = td_path / "ws"
            dep = ws / "core" / "dep"
            _init_workspace_repo(
                dep, project_path="core/dep", tag="v1", make_mismatch=False, layout="root"
            )
            _write(dep / ".git" / "info" / "exclude", "dist/\n.venv/\n")
            _write(dep / "dist" / "summary.json", "{}\n")
            _write(dep / ".venv" / "pyvenv.cfg", "home = /usr\n")
            dep_layer = self._strict_resolve(td_path, ws, "<repo:core/dep@v1>")
            self.assertEqual(dep_layer["source"], "workspace")

    def _submodule_workspace(self, ws: Path) -> tuple[Path, str]:
        # softwareco's shape: the company repo pins its ontology as a submodule (a gitlink).
        outer = ws / "softwareco"
        outer.mkdir(parents=True)
        _git(outer, ["init", "-q"])
        _git(outer, ["config", "user.email", "test@example.invalid"])
        _git(outer, ["config", "user.name", "test"])
        _init_workspace_repo(
            outer / "ontology",
            project_path="softwareco/ontology",
            tag="v0",
            make_mismatch=False,
            layout="root",
        )
        pinned = _git_out(outer / "ontology", ["rev-parse", "HEAD"])
        _git(outer, ["update-index", "--add", "--cacheinfo", f"160000,{pinned},ontology"])
        _git(outer, ["commit", "-qm", "pin ontology"])
        _git(outer, ["tag", "v1"])
        return outer, pinned

    def test_strict_follows_a_submodule_pin_in_place(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            ws = td_path / "ws"
            outer, pinned = self._submodule_workspace(ws)
            code, payload = self._resolve(
                td_path, ws, "<repo:softwareco@v1>", "strict", "--show-resolve-details"
            )
            self.assertEqual(code, 0, payload)
            dep_layer = next(layer for layer in payload["layers"] if layer["name"] == "dep")
            self.assertEqual(dep_layer["source"], "workspace")
            self.assertEqual(Path(dep_layer["src_root"]), (outer / "ontology" / "src").resolve())
            binding = dep_layer["details"]["workspace"]["binding"]
            self.assertEqual(binding["submodule_commit"], pinned)
            # The bound tree is the pinned commit's tree, never the gitlink's commit id.
            self.assertEqual(
                binding["tree"], _git_out(outer / "ontology", ["rev-parse", f"{pinned}^{{tree}}"])
            )

    def test_strict_reads_the_submodule_pin_when_the_nested_clone_moved(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            ws = td_path / "ws"
            outer, _pinned = self._submodule_workspace(ws)
            _write(outer / "ontology" / "src" / "system4d.yaml", "system4d: {moved: true}\n")
            _git(outer / "ontology", ["commit", "-qam", "moved past the pin"])
            dep_layer = self._strict_resolve(td_path, ws, "<repo:softwareco@v1>")
            self.assertEqual(dep_layer["source"], "workspace_ref_snapshot")
            self.assertEqual(
                (Path(dep_layer["src_root"]) / "system4d.yaml").read_text("utf-8"), "system4d: {}\n"
            )

    def test_strict_fails_closed_when_the_submodule_clone_is_missing(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            ws = td_path / "ws"
            outer, pinned = self._submodule_workspace(ws)
            shutil.rmtree(outer / "ontology" / ".git")
            code, payload = self._resolve(td_path, ws, "<repo:softwareco@v1>", "strict")
            self.assertEqual(code, 1)
            self.assertIn(f"pins submodule 'ontology' at {pinned}", payload["error"]["message"])
            self.assertEqual(payload["error"]["details"]["submodule_commit"], pinned)

    def test_strict_without_a_clone_says_so(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            ws = td_path / "ws"
            _write(ws / "holdingco" / "ontology" / "manifest.yaml", "rocs:\n  layer: dep\n")
            code, payload = self._resolve(td_path, ws, "<repo:holdingco/ontology@main>", "strict")
            self.assertEqual(code, 1)
            message = payload["error"]["message"]
            self.assertIn("checkout the dependency repo locally", message)
            self.assertNotIn("mismatch", message)
            self.assertNotIn("fetch", message)
            self.assertNotIn("workspace_ref_mismatch", payload["error"].get("details", {}))

    def test_strict_missing_ref_fails_cleanly(self) -> None:
        project_path = "core/dep"
        locator = f"<repo:{project_path}@v2>"
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            ws = td_path / "ws"
            _init_workspace_repo(
                ws / "core" / "dep", project_path=project_path, tag="v1", make_mismatch=True
            )
            repo = _mk_rocs_repo(td_path, locator=locator)

            code, out = _run_capture(
                [
                    "resolve",
                    "--repo",
                    str(repo),
                    "--resolve-refs",
                    "--workspace-root",
                    str(ws),
                    "--workspace-ref-mode",
                    "strict",
                    "--json",
                ]
            )
            self.assertEqual(code, 1)
            payload = _parse_json(out)
            self.assertEqual(payload.get("ok"), False)
            self.assertIn("workspace ref mismatch", payload.get("error", {}).get("message", ""))
            self.assertIn("fetch --tags", payload.get("error", {}).get("message", ""))

    def test_missing_workspace_never_mentions_gitlab_config(self) -> None:
        locator = "<repo:core/dep@v1>"
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            ws = td_path / "ws"
            repo = _mk_rocs_repo(td_path, locator=locator)

            code, out = _run_capture(
                [
                    "resolve",
                    "--repo",
                    str(repo),
                    "--resolve-refs",
                    "--workspace-root",
                    str(ws),
                    "--json",
                ]
            )
            self.assertEqual(code, 1)
            payload = _parse_json(out)
            self.assertEqual(payload.get("ok"), False)
            self.assertIn("local ref not available", payload.get("error", {}).get("message", ""))
            self.assertNotIn("GitLab", payload.get("error", {}).get("message", ""))

    def test_legacy_gitlab_locator_is_rejected(self) -> None:
        locator = "<gitlab:ai-society/core/dep@v1>"
        with tempfile.TemporaryDirectory() as td:
            repo = _mk_rocs_repo(Path(td), locator=locator)
            code, out = _run_capture(["resolve", "--repo", str(repo), "--resolve-refs", "--json"])
            self.assertEqual(code, 1)
            payload = _parse_json(out)
            self.assertEqual(payload.get("ok"), False)
            self.assertIn("no longer supported", payload.get("error", {}).get("message", ""))
            self.assertIn(
                "<repo:ai-society/core/dep@v1>", payload.get("error", {}).get("message", "")
            )

    def test_build_fails_closed_on_invalid_dependency_layer(self) -> None:
        project_path = "core/dep"
        locator = f"<repo:{project_path}@v1>"
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            ws = td_path / "ws"
            dep = ws / "core" / "dep"
            dep.mkdir(parents=True, exist_ok=True)
            _git(dep, ["init"])
            _git(dep, ["config", "user.email", "test@example.invalid"])
            _git(dep, ["config", "user.name", "test"])
            _git(dep, ["remote", "add", "origin", f"http://example.invalid/{project_path}.git"])
            _write(dep / "ontology" / "src" / "system4d.yaml", "system4d: {}\n")
            _write(
                dep / "ontology" / "src" / "reference" / "relations" / "is_a.md",
                "\n".join(
                    [
                        "---",
                        "ont:",
                        '  id: "core.rel.is_a"',
                        "  type: relation",
                        '  labels: ["is_a"]',
                        '  description: "taxonomy"',
                        "---",
                        "",
                        "# is_a",
                        "",
                        "## Definition",
                        "taxonomy",
                        "",
                    ]
                ),
            )
            _write(
                dep / "ontology" / "src" / "reference" / "concepts" / "core.Bad.md",
                "\n".join(
                    [
                        "---",
                        "ont:",
                        '  id: "core.Bad"',
                        "  type: concept",
                        "  relations: []",
                        "---",
                        "",
                        "# Bad",
                        "",
                        "## Definition",
                        "bad",
                        "",
                    ]
                ),
            )
            _git(dep, ["add", "."])
            _git(dep, ["commit", "-m", "init"])
            _git(dep, ["tag", "v1"])

            repo = _mk_rocs_repo(td_path, locator=locator)
            _write(
                repo / "ontology" / "src" / "reference" / "concepts" / "core.Local.md",
                "\n".join(
                    [
                        "---",
                        "ont:",
                        '  id: "core.Local"',
                        "  type: concept",
                        '  labels: ["Local"]',
                        '  description: "local"',
                        "  relations: []",
                        "  examples:",
                        '    - "example"',
                        "  anti_examples:",
                        '    - "anti-example"',
                        "---",
                        "",
                        "# Local",
                        "",
                        "## Definition",
                        "local",
                        "",
                    ]
                ),
            )

            code, out = _run_capture(
                [
                    "build",
                    "--repo",
                    str(repo),
                    "--resolve-refs",
                    "--workspace-root",
                    str(ws),
                    "--json",
                ]
            )
            self.assertEqual(code, 1)
            payload = _parse_json(out)
            self.assertEqual(payload.get("ok"), False)
            self.assertIn(
                "ONT003", {finding.get("rule_id") for finding in payload.get("findings") or []}
            )
            self.assertIn(
                "ONT004", {finding.get("rule_id") for finding in payload.get("findings") or []}
            )

    def test_build_authority_receipt_captures_workspace_repo_resolution(self) -> None:
        project_path = "core/dep"
        locator = f"<repo:{project_path}@v1>"
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            ws = td_path / "ws"
            _init_workspace_repo(
                ws / "core" / "dep", project_path=project_path, tag="v1", make_mismatch=False
            )
            repo = _mk_rocs_repo(td_path, locator=locator)

            with _Env(ROCS_CI_PROFILE="branch-ci"):
                code, _out = _run_capture(
                    [
                        "build",
                        "--repo",
                        str(repo),
                        "--resolve-refs",
                        "--workspace-root",
                        str(ws),
                    ]
                )
            self.assertEqual(code, 0)
            aggregate = json.loads(
                (repo / "ontology" / "dist" / "authority-receipt.json").read_text("utf-8")
            )
            receipt = json.loads(
                (repo / "ontology" / "dist" / "authority-receipt.build.json").read_text("utf-8")
            )
            self.assertEqual(aggregate.get("last_command"), "build")
            self.assertIn("build", aggregate.get("commands", {}))
            self.assertEqual(receipt.get("command"), "build")
            self.assertEqual(receipt.get("ok"), True)
            self.assertEqual(receipt.get("ci_profile"), "branch-ci")
            self.assertEqual(receipt.get("authority_mode"), "strict_ref_resolution")
            self.assertEqual(receipt.get("authoritative"), True)
            self.assertEqual(receipt.get("resolve_refs_requested"), True)
            self.assertEqual(sorted(receipt.get("locator_kinds_present") or []), ["path", "repo"])
            dep = next(x for x in receipt.get("layer_sources") or [] if x.get("name") == "dep")
            self.assertEqual(dep.get("source"), "workspace")
            self.assertEqual(dep.get("locator_kind"), "repo")

    def test_loose_workspace_ref_resolution_is_marked_best_effort(self) -> None:
        project_path = "core/dep"
        locator = f"<repo:{project_path}@v1>"
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            ws = td_path / "ws"
            _init_workspace_repo(
                ws / "core" / "dep", project_path=project_path, tag="v1", make_mismatch=True
            )
            repo = _mk_rocs_repo(td_path, locator=locator)

            code, _out = _run_capture(
                [
                    "build",
                    "--repo",
                    str(repo),
                    "--resolve-refs",
                    "--workspace-root",
                    str(ws),
                    "--workspace-ref-mode",
                    "loose",
                ]
            )
            self.assertEqual(code, 0)
            receipt = json.loads(
                (repo / "ontology" / "dist" / "authority-receipt.build.json").read_text("utf-8")
            )
            self.assertEqual(receipt.get("authority_mode"), "best_effort_workspace_loose")
            self.assertEqual(receipt.get("authoritative"), False)
            self.assertEqual(receipt.get("loose_workspace_ref_layers_used"), 1)

    def test_ci_wrapper_preserves_validate_and_build_receipts_in_aggregate(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            repo = _mk_rocs_repo(td_path, locator="<repo:core/dep@v1>")
            ws = td_path / "ws"
            _init_workspace_repo(
                ws / "core" / "dep", project_path="core/dep", tag="v1", make_mismatch=False
            )

            with _Env(
                ROCS_CI_PROFILE="branch-ci",
                ROCS_REPO=str(repo),
                ROCS_WORKSPACE_ROOT=str(ws),
                ROCS_CMD="uv run --frozen python -m rocs_cli",
            ):
                proc = subprocess.run(
                    ["bash", "scripts/ci/full.sh"],
                    check=False,
                    capture_output=True,
                    text=True,
                )
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            aggregate = json.loads(
                (repo / "ontology" / "dist" / "authority-receipt.json").read_text("utf-8")
            )
            self.assertEqual(aggregate.get("last_command"), "build")
            self.assertEqual(sorted(aggregate.get("commands", {}).keys()), ["build", "validate"])
            self.assertEqual(
                aggregate.get("command_files", {}).get("validate"),
                "authority-receipt.validate.json",
            )
            self.assertEqual(
                aggregate.get("command_files", {}).get("build"), "authority-receipt.build.json"
            )

    def test_ci_wrapper_defaults_workspace_root_from_home_ai_society(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            home = td_path / "home"
            ws = home / "ai-society"
            repo = _mk_rocs_repo(td_path, locator="<repo:core/dep@v1>")
            _init_workspace_repo(
                ws / "core" / "dep", project_path="core/dep", tag="v1", make_mismatch=False
            )

            with _Env(
                HOME=str(home),
                ROCS_CI_PROFILE="branch-ci",
                ROCS_REPO=str(repo),
                ROCS_CMD="uv run --frozen python -m rocs_cli",
            ):
                proc = subprocess.run(
                    ["bash", "scripts/ci/full.sh"],
                    check=False,
                    capture_output=True,
                    text=True,
                )
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            aggregate = json.loads(
                (repo / "ontology" / "dist" / "authority-receipt.json").read_text("utf-8")
            )
            self.assertEqual(sorted(aggregate.get("commands", {}).keys()), ["build", "validate"])

    def test_ci_wrapper_branch_ci_defaults_workspace_matching_to_strict(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            repo = _mk_rocs_repo(td_path, locator="<repo:core/dep@v1>")
            ws = td_path / "ws"
            _init_workspace_repo(
                ws / "core" / "dep", project_path="core/dep", tag="v1", make_mismatch=True
            )
            # Strict is observable: once ontology content moved past v1, the tag's bytes resolve
            # from a snapshot, not the checkout.
            _write(
                ws / "core" / "dep" / "ontology" / "src" / "system4d.yaml",
                "system4d: {moved: true}\n",
            )
            _git(ws / "core" / "dep", ["commit", "-qam", "moved past v1"])

            with _Env(
                ROCS_CI_PROFILE="branch-ci",
                ROCS_REPO=str(repo),
                ROCS_WORKSPACE_ROOT=str(ws),
                ROCS_CMD="uv run --frozen python -m rocs_cli",
                ROCS_CACHE_DIR=str(td_path / "cache"),
            ):
                proc = subprocess.run(
                    ["bash", "scripts/ci/full.sh"],
                    check=False,
                    capture_output=True,
                    text=True,
                )
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            receipt = _validate_receipt(repo)
            self.assertEqual(receipt["workspace_ref_mode"], "strict")
            dep = [layer for layer in receipt["layer_sources"] if layer["name"] == "dep"]
            self.assertEqual([layer["source"] for layer in dep], ["workspace_ref_snapshot"])
            tagged = _git_out(ws / "core" / "dep", ["rev-parse", "v1^{commit}"])
            tree = _git_out(ws / "core" / "dep", ["rev-parse", "v1:ontology"])
            self.assertEqual(
                dep[0]["binding"],
                {"ontology_tree": tree, "requested_ref": "v1", "resolved_commit": tagged},
            )

    def test_ci_wrapper_local_dev_defaults_to_path_layers_only(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            repo = _mk_rocs_repo(td_path, locator="<repo:core/dep@v1>")

            with _Env(
                ROCS_CI_PROFILE="local-dev",
                ROCS_REPO=str(repo),
                ROCS_CMD="uv run --frozen python -m rocs_cli",
            ):
                proc = subprocess.run(
                    ["bash", "scripts/ci/full.sh"],
                    check=False,
                    capture_output=True,
                    text=True,
                )
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            aggregate = json.loads(
                (repo / "ontology" / "dist" / "authority-receipt.json").read_text("utf-8")
            )
            self.assertEqual(sorted(aggregate.get("commands", {}).keys()), ["build", "validate"])
            build_receipt = aggregate["commands"]["build"]
            self.assertEqual(build_receipt.get("resolve_refs_requested"), False)
            self.assertEqual(build_receipt.get("authority_mode"), "local_only")
            self.assertEqual(
                [layer.get("kind") for layer in build_receipt.get("layer_sources") or []], ["path"]
            )

    def test_ci_wrapper_local_dev_opt_in_defaults_workspace_matching_to_strict(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            repo = _mk_rocs_repo(td_path, locator="<repo:core/dep@v1>")
            ws = td_path / "ws"
            _init_workspace_repo(
                ws / "core" / "dep", project_path="core/dep", tag="v1", make_mismatch=True
            )
            # Strict is observable: once ontology content moved past v1, the tag's bytes resolve
            # from a snapshot, not the checkout.
            _write(
                ws / "core" / "dep" / "ontology" / "src" / "system4d.yaml",
                "system4d: {moved: true}\n",
            )
            _git(ws / "core" / "dep", ["commit", "-qam", "moved past v1"])

            with _Env(
                ROCS_CI_PROFILE="local-dev",
                ROCS_LOCAL_RESOLVE_REFS="1",
                ROCS_REPO=str(repo),
                ROCS_WORKSPACE_ROOT=str(ws),
                ROCS_CMD="uv run --frozen python -m rocs_cli",
                ROCS_CACHE_DIR=str(td_path / "cache"),
            ):
                proc = subprocess.run(
                    ["bash", "scripts/ci/full.sh"],
                    check=False,
                    capture_output=True,
                    text=True,
                )
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            receipt = _validate_receipt(repo)
            self.assertEqual(receipt["workspace_ref_mode"], "strict")
            dep = [layer for layer in receipt["layer_sources"] if layer["name"] == "dep"]
            self.assertEqual([layer["source"] for layer in dep], ["workspace_ref_snapshot"])
            tagged = _git_out(ws / "core" / "dep", ["rev-parse", "v1^{commit}"])
            tree = _git_out(ws / "core" / "dep", ["rev-parse", "v1:ontology"])
            self.assertEqual(
                dep[0]["binding"],
                {"ontology_tree": tree, "requested_ref": "v1", "resolved_commit": tagged},
            )


if __name__ == "__main__":
    unittest.main()
