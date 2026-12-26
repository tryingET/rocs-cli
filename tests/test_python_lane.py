"""Exercise the source CI profile without recursively running the suite."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PINS = json.loads((ROOT / "scripts/tool_versions.json").read_bytes())


class PythonLaneTests(unittest.TestCase):
    def test_pins_match_the_self_contained_bootstrap(self) -> None:
        assets = ROOT / "src/rocs_cli/_bootstrap_assets"
        for name in ("pyproject.toml", "uv.lock"):
            self.assertEqual((ROOT / name).read_bytes(), (assets / name).read_bytes())
        manifest = tomllib.loads((ROOT / "pyproject.toml").read_text())
        self.assertEqual((ROOT / ".python-version").read_text().strip(), "3.14")
        self.assertEqual(manifest["project"]["requires-python"], ">=3.14")
        for tool in ("ruff", "ty"):
            self.assertIn(f"{tool}=={PINS[tool]}", manifest["dependency-groups"]["dev"])

    def test_help_remains_plain_text(self) -> None:
        from rocs_cli.cli import build_parser

        self.assertFalse(build_parser().color)

    def test_source_checks_fail_closed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "source checkout"
            scripts = repo / "scripts"
            scripts.mkdir(parents=True)
            for name in ("pyproject.toml", ".python-version", "scripts/tool_versions.json"):
                shutil.copyfile(ROOT / name, repo / name)
            node = scripts / "ensure-node.sh"
            node.write_text('#!/bin/sh\necho "$ROCS_REPO"\n')
            node.chmod(0o755)
            broken = repo / "python3"
            broken.write_text("#!/bin/sh\nexit 97\n")
            broken.chmod(0o755)
            uv = repo / "uv"
            uv.write_text("""#!/bin/sh
set -eu
if [ "$*" = "python find --offline --system --no-project 3.14" ]; then
  echo "$MANAGED_PYTHON"
  exit 0
fi
echo "$*" >> "$LOG"
if [ "$*" = "$FAIL" ]; then exit 7; fi
case "$*" in
  'run --locked python -m pytest') test -z "${PYTEST_ADDOPTS:-}" ;;
  --version) echo "uv $VERSION (revision)" ;;
  'lock --check') if [ "$FAIL" = warn ]; then echo 'warning: unknown key' >&2; fi ;;
  'run --locked python --version') echo "Python $PY" ;;
esac
""")
            uv.chmod(0o755)
            log = repo / "commands"
            sequence = [
                "--version",
                "lock --check",
                "run --locked python --version",
                "run --locked ruff check .",
                "run --locked ruff format --check .",
                "run --locked ty check",
                "run --locked python -m pytest",
            ]
            cases = [(step, index + 1) for index, step in enumerate(sequence)]
            cases.extend([("uv", 1), ("warn", 2), ("python", 3), ("", len(sequence))])
            for failure, count in cases:
                with self.subTest(failure=failure):
                    log.write_text("")
                    result = subprocess.run(
                        ["bash", str(ROOT / "scripts/ci/full.sh")],
                        cwd=tmp,
                        env={
                            **os.environ,
                            "PATH": f"{repo}:{os.environ['PATH']}",
                            "ROCS_REPO": str(repo),
                            "MANAGED_PYTHON": sys.executable,
                            "PYTEST_ADDOPTS": "-k only_one",
                            "LOG": str(log),
                            "FAIL": failure,
                            "VERSION": "0.12.170" if failure == "uv" else PINS["uv"],
                            "PY": "3.13.9" if failure == "python" else "3.14.10",
                        },
                        capture_output=True,
                        text=True,
                    )
                    self.assertEqual(result.returncode == 0, not failure, result.stderr)
                    self.assertEqual(log.read_text().splitlines(), sequence[:count])
