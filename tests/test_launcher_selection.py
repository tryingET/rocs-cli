"""Exercise the generated shell entry points without a system Python or uv."""

import platform
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from rocs_cli.verified_runtime import render_ci_wrapper, render_cli_wrapper


def executable(path: Path, body: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"#!/bin/sh\n{body}\n")
    path.chmod(0o755)


class LauncherSelectionTests(unittest.TestCase):
    def test_interpreter_trust_boundary(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            tools = root / "bin"
            tools.mkdir()
            for utility in ("uname", "dirname", "realpath"):
                origin = shutil.which(utility)
                assert origin is not None
                (tools / utility).symlink_to(origin)
            account = root / "account home"
            executable(tools / "getent", 'echo "me:x:100:100::${ACCOUNT}:/bin/bash"')
            store = Path(".local/share/uv/python")
            platform_id = f"linux-{platform.machine()}-gnu"
            alias = store / f"cpython-3.14-{platform_id}"
            binary = Path("bin/python3.14")
            fake = root / "untrusted"
            for tool in (fake / alias / binary, fake / "python3", fake / "bash", fake / "uv"):
                executable(tool, "exit 91")
            poison = fake / "startup"
            poison.write_text("exit 92\n")
            env = {
                "ACCOUNT": str(account),
                "HOME": str(fake),
                "UV_PYTHON_INSTALL_DIR": str(fake / store),
                "XDG_DATA_HOME": str(fake),
                "PATH": str(fake),
                "BASH_ENV": str(poison),
            }
            test_launcher = root / "scripts/ci/full.sh"
            test_launcher.parent.mkdir(parents=True)
            release = account / store / f"cpython-3.14.9-{platform_id}"
            executable(release / binary, 'echo "$1 $2 $3"; exit 42')
            link = account / alias
            for render in (render_cli_wrapper, render_ci_wrapper):
                with self.subTest(render=render.__name__):
                    link.unlink(missing_ok=True)
                    (tools / "python3").unlink(missing_ok=True)
                    # Stand in for the trusted OS binaries; the caller's PATH stays hostile.
                    script = render("a" * 64).replace("/usr/local/bin:/usr/bin:/bin", str(tools))
                    test_launcher.write_text(script)
                    test_launcher.chmod(0o755)

                    def run() -> subprocess.CompletedProcess[str]:
                        return subprocess.run(
                            [test_launcher], env=env, text=True, capture_output=True, cwd=root
                        )

                    link.symlink_to(release)
                    selected = run()
                    self.assertEqual(selected.returncode, 42, selected.stderr)
                    self.assertEqual(selected.stdout, "-I -S -B\n")
                    executable(tools / "python3", "exit 43")
                    self.assertEqual(run().returncode, 42)
                    link.unlink()
                    link.symlink_to(fake / alias)
                    self.assertEqual(run().returncode, 43)
                    link.unlink()
                    damaged = account / store / f"cpython-3.14.8-{platform_id}"
                    (damaged / binary).mkdir(parents=True, exist_ok=True)
                    link.symlink_to(damaged)
                    self.assertEqual(run().returncode, 43)
                    executable(tools / "python3.14", "exit 44")
                    self.assertEqual(run().returncode, 44)
                    (tools / "python3.14").unlink()
                    (tools / "python3").unlink()
                    missing = run()
                    self.assertNotEqual(missing.returncode, 0)
                    self.assertIn("uv python install 3.14", missing.stderr)
