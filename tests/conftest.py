from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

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


@pytest.fixture
def home(tmp_path: Path) -> Home:
    return Home(tmp_path / "arr")


@pytest.fixture
def ctx(home: Home) -> Context:
    return Context(home, Console(assume_yes=True), Docker(home))
