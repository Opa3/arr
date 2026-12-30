"""The graphics card: which one the server has, and which containers get it."""

from __future__ import annotations

from pathlib import Path
from typing import Dict

import pytest

from arrcli import compose, gpu
from arrcli.config import State
from test_compose import _compose_config

from conftest import needs_compose

INTEL, AMD, NVIDIA = "0x8086", "0x1002", "0x10de"


def _machine(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cards: Dict[str, str], nvidia: bool = False
) -> None:
    """A server with these render devices (``renderD128`` -> maker), as ``/dev`` and ``/sys``
    show them. ``nvidia``: the driver of NVIDIA is loaded."""
    dev, drm = tmp_path / "dev", tmp_path / "drm"
    (dev / "dri").mkdir(parents=True)
    for node, maker in cards.items():
        (dev / "dri" / node).touch()
        (drm / node / "device").mkdir(parents=True)
        (drm / node / "device" / "vendor").write_text(f"{maker}\n")
    if nvidia:
        (dev / "nvidia0").touch()
    monkeypatch.setattr(gpu, "DEV", dev)
    monkeypatch.setattr(gpu, "DRM", drm)


def _block(state: State, name: str) -> str:
    return compose.render(state).split(f"\n  {name}:\n", 1)[1].split("\n\n", 1)[0]


def test_the_maker_of_each_render_device_is_read(tmp_path, monkeypatch) -> None:
    _machine(tmp_path, monkeypatch, {"renderD128": INTEL, "renderD129": AMD})
    assert gpu.detect() == ["intel", "amd"]
    assert gpu.device("amd").endswith("/renderD129")


def test_a_server_without_a_card_has_none(tmp_path, monkeypatch) -> None:
    _machine(tmp_path, monkeypatch, {})
    assert gpu.detect() == []
    assert gpu.best(gpu.detect()) == ""


def test_an_nvidia_card_counts_only_with_its_driver(tmp_path, monkeypatch) -> None:
    _machine(tmp_path, monkeypatch, {"renderD128": NVIDIA})
    assert gpu.detect() == []


def test_a_card_of_its_own_is_preferred_to_the_one_in_the_processor(tmp_path, monkeypatch) -> None:
    _machine(tmp_path, monkeypatch, {"renderD128": INTEL, "renderD129": NVIDIA}, nvidia=True)
    assert gpu.detect() == ["nvidia", "intel"]
    assert gpu.best(gpu.detect()) == "nvidia"


def test_a_missing_card_says_how_to_pass_it_through(tmp_path, monkeypatch) -> None:
    _machine(tmp_path, monkeypatch, {})
    said = gpu.problem("intel")
    assert "Intel" in said and "grafikkarte.md" in said
    _machine(tmp_path / "other", monkeypatch, {"renderD128": INTEL})
    assert gpu.problem("intel") == ""
    assert gpu.problem("amd") != ""


def test_nvidia_needs_the_container_toolkit(tmp_path, monkeypatch) -> None:
    _machine(tmp_path, monkeypatch, {}, nvidia=True)
    monkeypatch.setattr(gpu.shutil, "which", lambda name: None)
    assert "Container Toolkit" in gpu.problem("nvidia")
    monkeypatch.setattr(gpu.shutil, "which", lambda name: f"/usr/bin/{name}")
    assert gpu.problem("nvidia") == ""


# --- what the containers get -----------------------------------------------------------------


def test_without_a_card_no_container_gets_a_device() -> None:
    text = compose.render(State(packages=["movies", "tdarr"]))
    assert "/dev/dri" not in text and "nvidia" not in text


@pytest.mark.parametrize("kind", ["intel", "amd"])
def test_intel_and_amd_hand_their_devices_to_jellyfin_and_tdarr(kind: str) -> None:
    state = State(packages=["movies", "tdarr"], gpu=kind)
    for name in ("jellyfin", "tdarr"):
        assert '    devices:\n      - "/dev/dri:/dev/dri"' in _block(state, name)
    assert "/dev/dri" not in _block(state, "radarr")


def test_nvidia_reserves_the_card_for_jellyfin_and_tdarr() -> None:
    state = State(packages=["movies", "tdarr"], gpu="nvidia")
    for name in ("jellyfin", "tdarr"):
        block = _block(state, name)
        assert "driver: nvidia" in block and "capabilities: [gpu]" in block
        assert 'NVIDIA_VISIBLE_DEVICES: "all"' in block
        assert 'NVIDIA_DRIVER_CAPABILITIES: "all"' in block
        assert "/dev/dri" not in block
    assert "nvidia" not in _block(state, "radarr")


def test_tdarr_works_on_the_card_when_there_is_one() -> None:
    block = _block(State(packages=["movies", "tdarr"], gpu="intel"), "tdarr")
    assert 'transcodegpuWorkers: "1"' in block and 'transcodecpuWorkers: "1"' in block


@needs_compose
@pytest.mark.parametrize("kind", ["intel", "amd", "nvidia"])
def test_docker_compose_accepts_every_card(tmp_path: Path, kind: str) -> None:
    state = State(packages=["movies", "tdarr", "vpn"], gpu=kind, vpn_all=True)
    result = _compose_config(tmp_path, state, quiet=False)
    assert result.returncode == 0, result.stderr
    wanted = "driver: nvidia" if kind == "nvidia" else "/dev/dri"
    assert wanted in result.stdout
