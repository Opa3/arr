from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "install.sh"
pytestmark = pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")


def run_script(*args: str, bin_dir: Path) -> subprocess.CompletedProcess:
    env = {**os.environ, "ARR_BIN_DIR": str(bin_dir)}
    return subprocess.run(
        ["bash", str(SCRIPT), *args],
        capture_output=True,
        text=True,
        check=False,
        env=env,
        stdin=subprocess.DEVNULL,
    )


def test_help_is_german() -> None:
    result = subprocess.run(
        ["bash", str(SCRIPT), "--help"], capture_output=True, text=True, check=False
    )
    assert result.returncode == 0
    assert "Aufruf" in result.stdout and "--no-install" in result.stdout


def test_launcher_is_written_and_works(tmp_path: Path) -> None:
    bin_dir = tmp_path / "bin"
    result = run_script("--skip-docker", "--no-install", bin_dir=bin_dir)
    assert result.returncode == 0, result.stderr
    launcher = bin_dir / "arr"
    assert launcher.exists() and os.access(launcher, os.X_OK)
    version = subprocess.run(
        [str(launcher), "version"], capture_output=True, text=True, check=False
    )
    assert version.returncode == 0 and version.stdout.startswith("arr ")
    assert str(ROOT) in launcher.read_text()


def test_launcher_can_be_written_twice(tmp_path: Path) -> None:
    for _ in range(2):
        assert run_script("--skip-docker", "--no-install", bin_dir=tmp_path).returncode == 0


def test_missing_docker_without_a_terminal_stops_with_advice(tmp_path: Path) -> None:
    # No terminal and no --yes: the script must not install anything on its own.
    empty_path = tmp_path / "empty"
    empty_path.mkdir()
    for tool in ("bash", "python3", "dirname", "id", "cat", "mktemp", "rm", "install", "chmod"):
        found = shutil.which(tool)
        if found:
            (empty_path / tool).symlink_to(found)
    env = {"PATH": str(empty_path), "ARR_BIN_DIR": str(tmp_path / "bin")}
    result = subprocess.run(
        [str(empty_path / "bash"), str(SCRIPT), "--no-install"],
        capture_output=True,
        text=True,
        check=False,
        env=env,
        stdin=subprocess.DEVNULL,
    )
    assert result.returncode == 1
    assert "Docker" in result.stdout + result.stderr
    assert not (tmp_path / "bin" / "arr").exists()
