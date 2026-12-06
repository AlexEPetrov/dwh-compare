"""The shell entry point loads dotenv without executing its content."""
import json
import os
from pathlib import Path
import shutil
import shlex
import subprocess
import sys

import pytest


ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def launcher(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    shutil.copy2(ROOT / "dwh-compare.sh", root / "dwh-compare.sh")
    (root / ".venv/bin").mkdir(parents=True)
    # Keep the real interpreter's site-packages (including virtualenv installs).
    python = root / ".venv/bin/python"
    python.write_text(f'#!/bin/sh\nexec {shlex.quote(sys.executable)} "$@"\n', encoding="utf-8")
    python.chmod(0o755)
    package = root / "src/dwh_compare"
    package.mkdir(parents=True)
    (package / "__init__.py").touch()
    (package / "__main__.py").write_text(
        'import json, os, sys\n'
        'print(json.dumps({"argv": sys.argv[1:], "cwd": os.getcwd(), '
        '"env": {k: v for k, v in os.environ.items() if k.startswith("DWH_")}}))\n'
        'sys.exit(7)\n', encoding="utf-8",
    )
    env = {k: v for k, v in os.environ.items() if not k.startswith("DWH_")
           and k not in {"PYTHONPATH", "PYTHON_DOTENV_DISABLED"}}
    def run(**overrides):
        proc = subprocess.run(
            [str(root / "dwh-compare.sh"), "run", "-p", "all"],
            cwd=tmp_path, env={**env, **overrides}, capture_output=True,
            text=True, encoding="utf-8", check=False,
        )
        assert proc.returncode == 7, proc.stderr
        result = json.loads(proc.stdout)
        assert result["argv"] == ["run", "-p", "all"]
        assert result["cwd"] == str(root)
        return result["env"]
    return root, run


def test_load_project_env_from_other_directory(launcher):
    root, run = launcher
    shutil.copyfile(ROOT / ".env.example", root / ".env")
    env = run()
    assert env == {"DWH_HOST": "localhost", "DWH_PORT": "5432",
                   "DWH_USER": "postgres", "DWH_PASSWORD": "postgres",
                   "DWH_SOURCE_DB": "dwh_prod", "DWH_TARGET_DB": "dwh_test"}


def test_explicit_environment_wins_even_if_empty(launcher):
    root, run = launcher
    (root / ".env").write_text("DWH_USER=postgres\nDWH_PASSWORD=postgres\n", encoding="utf-8")
    assert run(DWH_USER="readonly", DWH_PASSWORD="") == {
        "DWH_USER": "readonly", "DWH_PASSWORD": ""}


def test_no_env_is_required(launcher):
    _, run = launcher
    assert run(DWH_USER="readonly") == {"DWH_USER": "readonly"}


def test_dotenv_values_are_not_shell_code_or_interpolated(launcher):
    root, run = launcher
    value = "$(touch executed) ${DWH_USER} # literal"
    (root / ".env").write_text(f"# comment\nDWH_USER=postgres\nDWH_PASSWORD='{value}'\n", encoding="utf-8")
    assert run()["DWH_PASSWORD"] == value
    assert not (root / "executed").exists()
