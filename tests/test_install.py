"""Exercise the real launchers in a private HOME. No network, GUI or real plugin install."""
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FAKE_UV = r"""#!/bin/bash
set -eu
printf '%s\0' "$@" >> "$HOME/uv.args"
if [[ "$1" == "$FAIL_ON" ]]; then
  echo "Dependencies unavailable offline" >&2
  exit 37
fi
case "$1" in
  venv)
    for dest do :; done
    mkdir -p "$dest/bin"
    touch "$dest/pyvenv.cfg"
    ln -s "$TEST_PYTHON" "$dest/bin/python"
    ;;
  pip) [[ "$2" == install ]] ;;
  run)
    while [[ "$1" != python ]]; do shift; done
    shift
    exec "$TEST_PYTHON" "$@"
    ;;
  *) exit 2 ;;
esac
"""
PROBE = """import json, os, sys
print(json.dumps([os.path.basename(__file__), sys.argv[1:], os.getcwd(), sys.stdin.read()]))
"""


class InstallTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve() / "模拟 HOME"
        self.repo = self.home / "插件 目录"
        self.target = self.home / ".gemini/config/plugins/computer-use"
        self.log = self.home / "uv.args"
        self.cwd = self.home / "外部 项目"
        self.cwd.mkdir(parents=True)
        self.repo.mkdir()
        for folder in ("scripts", "skills", "assets", "server"):
            shutil.copytree(ROOT / folder, self.repo / folder, ignore=shutil.ignore_patterns("__pycache__"))
        for name in ("LICENSE", "README.md", "pyproject.toml", "requirements.txt", "plugin.json"):
            shutil.copy2(ROOT / name, self.repo / name)
        for name in ("desktop.py", "cua_mcp.py"):
            (self.repo / "server" / name).write_text(PROBE)
        uv = self.home / ".local/bin/uv"
        uv.parent.mkdir(parents=True)
        uv.write_text(FAKE_UV)
        uv.chmod(0o755)
        self.env = {"HOME": str(self.home), "PATH": f"{uv.parent}:/usr/bin:/bin",
                        "TEST_PYTHON": sys.executable, "FAIL_ON": "", "UV_OFFLINE": "1"}

    def invoke(self, script, *args, status=0):
        result = subprocess.run([script, *args], env=self.env, cwd=self.cwd, timeout=10, check=False,
                                capture_output=True, input="request\n", text=True)
        self.assertEqual(result.returncode, status, result.stderr)
        return result

    def install(self, *args, status=0):
        return self.invoke(self.repo / "scripts/install.sh", *args, status=status)

    def test_setup_only_and_invalid_flags_never_touch_plugin_directory(self):
        self.install("--copy", "--setup-only", status=1)
        self.install("--invalid", status=1)
        self.assertFalse(self.log.exists())
        self.install("--setup-only")
        self.install("--setup-only")
        self.assertTrue((self.repo / ".venv/bin/python").exists())
        self.assertFalse(self.target.parent.exists())
        self.assertEqual(self.log.read_bytes().split(b"\0").count(b"venv"), 1)

    def test_link_can_be_repeated_but_not_replaced_by_copy(self):
        self.install()
        self.install()
        self.install("--copy", status=1)
        self.assertTrue(self.target.is_symlink())
        self.assertEqual(self.target.resolve(), self.repo)

    def test_unrecognized_venv_is_not_recreated(self):
        venv = self.repo / ".venv"
        venv.mkdir()
        marker = venv / "unrelated"
        marker.write_text("keep")
        self.install("--setup-only", status=1)
        self.assertEqual(marker.read_text(), "keep")
        self.assertFalse(self.log.exists())

    def test_conflicts_are_detected_before_dependencies_are_installed(self):
        self.target.parent.mkdir(parents=True)
        original = self.home / "original"
        original.mkdir()
        for dest in (original, self.home / "missing"):
            self.target.symlink_to(dest)
            self.install(status=1)
            self.install("--copy", status=1)
            self.assertEqual(self.target.readlink(), dest)
            self.target.unlink()
        self.target.write_text("keep this")
        self.install(status=1)
        self.assertEqual(self.target.read_text(), "keep this")
        self.target.unlink()
        self.target.mkdir()
        marker = self.target / "my files"
        marker.write_text("keep this too")
        self.install(status=1)
        self.install("--copy", status=1)
        self.assertEqual(marker.read_text(), "keep this too")
        self.assertFalse(self.log.exists())

    def test_copy_has_own_venv_only_runtime_files_and_preserves_edits(self):
        excluded = (".git/config", ".env", ".venv/local", "tests/test.py", "mcp_config.json",
                    "hooks.json", "server/__pycache__/cache.pyc", "scripts/desktop.tmp", "dev.log")
        for name in excluded:
            path = self.repo / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("local")
        self.install("--copy")
        self.install("--copy")
        self.assertFalse(self.target.is_symlink())
        for name in excluded:
            self.assertFalse((self.target / name).exists(), name)
        self.assertTrue((self.target / ".venv/bin/python").exists())
        self.assertFalse((self.repo / ".venv/bin").exists())
        self.assertTrue((self.target / "LICENSE").is_file())
        self.invoke(self.target / "skills/computer-use/scripts/desktop", "inspect")
        manifest = self.target / "plugin.json"
        manifest.write_text("user edits")
        self.install("--copy", status=1)
        self.install(status=1)
        self.assertEqual(manifest.read_text(), "user edits")

    def test_interrupted_copy_can_be_retried(self):
        self.env["FAIL_ON"] = "pip"
        self.install("--copy", status=37)
        self.assertFalse(self.target.exists())
        self.env["FAIL_ON"] = ""
        self.install("--copy")
        self.assertTrue((self.target / "plugin.json").exists())

    def test_launchers_keep_stdio_and_arguments_with_and_without_venv(self):
        args = ["--label", "文 件 $HOME", "", "--value=-1"]
        for installed in (False, True):
            if installed:
                self.install("--setup-only")
                self.log.unlink()
            for launcher, entry in (("desktop", "desktop.py"), ("start-mcp.sh", "cua_mcp.py")):
                result = self.invoke(self.repo / "scripts" / launcher, *args)
                self.assertEqual(json.loads(result.stdout), [entry, args, str(self.cwd), "request\n"])
            if installed:
                self.assertFalse(self.log.exists())
            else:
                calls = self.log.read_text().split("\0")
                for arg in ("--no-project", "--isolated", "--quiet", "--with-requirements",
                            str(self.repo / "requirements.txt"), ">=3.11", "-B"):
                    self.assertIn(arg, calls)
                self.assertFalse((self.repo / ".venv").exists())
                self.assertFalse((self.repo / "uv.lock").exists())

    def test_dependency_errors_do_not_pollute_stdout(self):
        self.env["FAIL_ON"] = "run"
        result = self.invoke(self.repo / "scripts/desktop", status=37)
        self.assertEqual(result.stdout, "")
        self.assertIn("offline", result.stderr)


if __name__ == "__main__":
    unittest.main()
