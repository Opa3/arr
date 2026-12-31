from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from arrcli import gpu, systemd
from arrcli.config import Home
from arrcli.context import Context
from arrcli.docker import Docker
from arrcli.ui import Console


def docker_compose_available() -> bool:
    if shutil.which("docker") is None:
        return False
    result = subprocess.run(["docker", "compose", "version"], capture_output=True, check=False)
    return result.returncode == 0


needs_compose = pytest.mark.skipif(
    not docker_compose_available(), reason="docker compose is not installed"
)


@pytest.fixture(autouse=True)
def isolated_home_pointer(
    tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
):
    """Tests must never read or write the real /etc/arr/home or $ARR_HOME, nor the systemd of the
    computer they run on."""
    monkeypatch.setenv("ARR_SYSTEMD_DIR", str(tmp_path_factory.mktemp("systemd")))
    monkeypatch.setattr(systemd.Watch, "available", staticmethod(lambda: False))
    monkeypatch.setenv("ARR_HOME_FILE", str(tmp_path_factory.mktemp("pointer") / "home"))
    monkeypatch.delenv("ARR_HOME", raising=False)
    # Nor the graphics card of the computer the tests run on.
    nothing = tmp_path_factory.mktemp("no-gpu")
    monkeypatch.setattr(gpu, "DEV", nothing)
    monkeypatch.setattr(gpu, "DRM", nothing)
    # Nor what a pair of servers keeps in /run.
    monkeypatch.setenv("ARR_PAIR_RUN", str(tmp_path_factory.mktemp("run")))


@pytest.fixture
def home(tmp_path: Path) -> Home:
    return Home(tmp_path / "arr")


@pytest.fixture
def ctx(home: Home) -> Context:
    return Context(home, Console(assume_yes=True), Docker(home))


@pytest.fixture(autouse=True)
def no_registry(monkeypatch: pytest.MonkeyPatch) -> None:
    """Nor GitHub and ghcr.io: a test that wants releases brings its own stand-in."""
    monkeypatch.setenv("ARR_GITHUB_API", "http://127.0.0.1:9")
    monkeypatch.setattr(Docker, "image_absent", lambda self, image: False)
