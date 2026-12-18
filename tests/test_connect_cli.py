"""`arr connect` as the person calls it: all services, some of them, X only into Y, and `--list`
with the addresses to type by hand."""

# ruff: noqa: F811  (the fixtures of test_cli.py are used here by their names)
from __future__ import annotations

import re
from pathlib import Path
from typing import List

import pytest

from arrcli.config import State
from test_cli import COMMON, Calls, calls, home, run  # noqa: F401  (fixtures)

# --- arr connect with names, --in and --list ---------------------------------------------------


@pytest.fixture
def stack(home: Path, tmp_path: Path, calls: Calls, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("ARR_WIREGUARD_KEY", "wg-secret-value-123")
    assert run(
        home, "-y", "install", "--packages", "audiobooks,movies,series,audioarr,vpn,flaresolverr",
        "--no-start", "--media-dir", str(tmp_path / "media"), *COMMON,
        "--vpn-provider", "protonvpn", "--vpn-services", "qbittorrent",
    ) == 0  # fmt: skip
    return home


def test_connect_list_shows_every_link_and_the_addresses_and_changes_nothing(
    stack: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    before = {p: p.read_bytes() for p in stack.rglob("*") if p.is_file()}
    run(stack, "connect", "--list")
    out = capsys.readouterr().out
    assert "Verbindungen" in out
    for link in ("qBittorrent → Radarr", "Radarr → Prowlarr", "FlareSolverr → Prowlarr"):
        assert link in out, link
    assert "Adressen, wenn du etwas von Hand eintragen willst" in out
    assert re.search(r"qBittorrent +gluetun:8081  \(im VPN\)", out)
    assert re.search(r"Sonarr +sonarr:8989", out)
    assert {p: p.read_bytes() for p in stack.rglob("*") if p.is_file()} == before


def test_connect_one_name_lists_every_link_it_is_part_of(
    stack: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    run(stack, "connect", "sonarr", "--list")
    out = capsys.readouterr().out
    assert "Sonarr → Prowlarr" in out and "qBittorrent → Sonarr" in out
    assert "Radarr → Prowlarr" not in out and "qBittorrent → Radarr" not in out


def test_connect_two_names_lists_only_the_links_between_them(
    stack: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    run(stack, "connect", "qbittorrent", "radarr", "--list")
    out = capsys.readouterr().out
    assert "qBittorrent → Radarr" in out
    assert "→ Sonarr" not in out and "→ Prowlarr" not in out


def test_connect_x_in_y_lists_only_what_goes_into_y(
    stack: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    run(stack, "connect", "qbittorrent", "--in", "sonarr", "--list")
    out = capsys.readouterr().out
    assert "qBittorrent → Sonarr" in out and "qBittorrent → Radarr" not in out


@pytest.mark.parametrize(
    "words, complaint",
    [
        (["gibtsnicht"], "gibt es nicht"),
        (["radarr", "--in", "gibtsnicht"], "--in"),
    ],
)
def test_connect_refuses_a_service_that_does_not_exist(
    stack: Path, capsys: pytest.CaptureFixture[str], words: List[str], complaint: str
) -> None:
    assert run(stack, "connect", *words) == 1
    assert complaint in capsys.readouterr().err


def test_connect_a_choice_without_a_link_says_so(
    stack: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run(stack, "connect", "audioarr", "flaresolverr") == 0
    assert "keine Verbindung" in capsys.readouterr().out


def test_connect_with_a_service_that_is_not_there_has_nothing_to_do(
    stack: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run(stack, "connect", "jellyfin", "--in", "seerr") == 0
    assert "keine Verbindung" in capsys.readouterr().out


def test_install_does_not_start_connecting_when_there_is_nothing_to_connect() -> None:
    from arrcli.commands import _connectable

    assert _connectable(State(packages=["audiobooks"])) is False
    assert _connectable(State(packages=["audiobooks", "movies"])) is True
    assert _connectable(State(packages=["homarr", "watchtower"])) is False


def test_connect_list_explains_how_a_service_in_the_vpn_reaches_the_others(
    home: Path, tmp_path: Path, calls: Calls, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:  # fmt: skip
    monkeypatch.setenv("ARR_WIREGUARD_KEY", "wg-secret-value-123")
    assert run(
        home, "-y", "install", "--packages", "audiobooks,movies,vpn", "--no-start",
        "--media-dir", str(tmp_path / "media"), *COMMON,
        "--vpn-provider", "protonvpn", "--vpn-services", "qbittorrent,prowlarr",
    ) == 0  # fmt: skip
    capsys.readouterr()
    run(home, "connect", "--list")
    out = capsys.readouterr().out
    assert re.search(r"Prowlarr +gluetun:9696  \(im VPN\)", out)
    assert "gluetun:<Port>" in out and "localhost:<Port>" in out
    assert "172.29.60.1" in out  # the server in arr's Docker network, from ARR_SUBNET


def test_the_server_in_the_docker_network_is_the_first_address_of_the_subnet() -> None:
    from arrcli.commands import _gateway

    assert _gateway("172.29.60.0/24") == "172.29.60.1"
    assert _gateway("10.9.0.0/16") == "10.9.0.1"
    assert _gateway("") == "" and _gateway("kein netz") == ""
