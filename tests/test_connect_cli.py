"""`arr connect` as the person calls it: all services, some of them, X only into Y, and `--list`
with the addresses to type by hand."""

# ruff: noqa: F811  (the fixtures of test_cli.py are used here by their names)
from __future__ import annotations

import json
import re
from contextlib import ExitStack
from pathlib import Path
from typing import Any, Dict, Iterator, List

import pytest

from arrcli import commands
from arrcli.config import State
from test_cli import COMMON, Calls, calls, home, run  # noqa: F401  (fixtures)

from fakes import FakeApp, FakeBazarr, FakeQbittorrent, FakeSabnzbd, FakeServarr, FakeServer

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

    assert _connectable(State(packages=["watchtower"])) is False
    assert _connectable(State(packages=["audiobooks"])) is True  # Prowlarr needs a login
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


# --- a new installation, from the first start to connected services -----------------------------

QBIT_LOG = "The WebUI administrator password was not set. A temporary password is provided for this session: Tmp-Pass-123"  # noqa: E501


class Fresh:
    """An installation by arr whose services have just started for the first time: their config
    files are there, nothing is set up, and every service answers like the real one."""

    def __init__(self, home: Path, stack: ExitStack) -> None:
        self.home = home
        self.servers: Dict[str, FakeServer] = {}
        self.audioarr = stack.enter_context(FakeApp("audioarr"))
        self.filmarr = stack.enter_context(FakeApp("filmarr"))
        for name, port in (("radarr", 7878), ("sonarr", 8989), ("prowlarr", 9696)):
            server = FakeServarr(name, f"{name}-key")
            self.start(stack, name, server)
            (home / "config" / name / "config.xml").write_text(
                f"<Config><ApiKey>{name}-key</ApiKey><Port>{port}</Port></Config>"
            )
        self.bazarr = FakeBazarr("bazarr-key")
        self.start(stack, "bazarr", self.bazarr)
        (home / "config" / "bazarr" / "config").mkdir(exist_ok=True)
        (home / "config" / "bazarr" / "config" / "config.yaml").write_text(
            "auth:\n  apikey: bazarr-key\ngeneral:\n  port: 6767\n"
        )
        self.sabnzbd = FakeSabnzbd("sab-key-123")
        self.start(stack, "sabnzbd", self.sabnzbd)
        (home / "config" / "sabnzbd" / "sabnzbd.ini").write_text("[misc]\napi_key = sab-key-123\n")
        self.qbittorrent = FakeQbittorrent()
        self.start(stack, "qbittorrent", self.qbittorrent)
        for name in ("radarr", "sonarr"):
            self.servarr(name).sabnzbd = self.sabnzbd

    def start(self, stack: ExitStack, name: str, server: FakeServer) -> None:
        stack.enter_context(server)
        self.servers[name] = server
        (self.home / "config" / name).mkdir(parents=True, exist_ok=True)

    def servarr(self, name: str) -> FakeServarr:
        server = self.servers[name]
        assert isinstance(server, FakeServarr)
        return server

    def clients(self, name: str) -> Dict[str, Dict[str, Any]]:
        """``{"Sabnzbd": {"host": …}, …}`` as entered in Radarr or Sonarr."""
        return {
            row["implementation"]: {f["name"]: f.get("value") for f in row["fields"]}
            for row in self.servarr(name).items["downloadclient"]
        }

    def secrets(self) -> Dict[str, Dict[str, Any]]:
        """What arr keeps for itself."""
        file = self.home / ".arr-secrets.json"
        return json.loads(file.read_text()) if file.exists() else {}

    def connect(self, *args: str) -> int:
        return run(
            self.home, "connect", "--audioarr-url", self.audioarr.url, "--filmarr-url",
            self.filmarr.url, *args,
        )  # fmt: skip


@pytest.fixture
def fresh(
    home: Path, tmp_path: Path, calls: Calls, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Fresh]:
    packages = "audiobooks,movies,series,usenet,audioarr,filmarr"
    assert run(
        home, "-y", "install", "--packages", packages, "--no-start",
        "--media-dir", str(tmp_path / "media"), *COMMON,
    ) == 0  # fmt: skip
    calls.logs_text = f"setup code: SETUP-1234\n{QBIT_LOG}\n"
    with ExitStack() as stack:
        found = Fresh(home, stack)
        setup = commands._managed_setup

        def managed_setup(*args: Any, **kwargs: Any) -> Any:  # arr reaches the stand-ins
            options, store = setup(*args, **kwargs)
            options.reach = {name: server.url for name, server in found.servers.items()}
            return options, store

        monkeypatch.setattr(commands, "_managed_setup", managed_setup)
        yield found


def test_connect_sets_up_the_download_clients_of_a_new_installation(
    fresh: Fresh, capsys: pytest.CaptureFixture[str]
) -> None:
    assert fresh.connect() == 0, capsys.readouterr()
    # qBittorrent: a login of its own and the folder, although it answers a login with nothing
    prefs = fresh.qbittorrent.preferences
    assert prefs["web_ui_username"] == "arr" and prefs["save_path"] == "/data/downloads/torrents"
    saved = fresh.secrets()["qbittorrent"]
    assert saved == {"user": "arr", "password": prefs["web_ui_password"]}
    # SABnzbd: into the media folder, with the categories Radarr and Sonarr ask for
    assert fresh.sabnzbd.misc["complete_dir"] == "/data/downloads/usenet/complete"
    assert fresh.sabnzbd.misc["download_dir"] == "/data/downloads/usenet/incomplete"
    assert {"radarr", "tv-sonarr"} <= set(fresh.sabnzbd.categories)
    # both are entered where they belong
    for arr, category in (("radarr", "movieCategory"), ("sonarr", "tvCategory")):
        clients = fresh.clients(arr)
        assert set(clients) == {"QBittorrent", "Sabnzbd"}
        assert clients["QBittorrent"]["password"] == prefs["web_ui_password"]
        assert clients["Sabnzbd"][category] in fresh.sabnzbd.categories
    assert fresh.audioarr.settings["qbittorrent"]["username"] == "arr"
    kinds = {c["kind"] for c in fresh.filmarr.connections}
    assert {"radarr", "sonarr", "prowlarr", "sabnzbd", "qbittorrent"} <= kinds
    text = "".join(capsys.readouterr())
    assert "Zugang „arr“ eingerichtet" in text and "/data/downloads/usenet/complete" in text
    for secret in (prefs["web_ui_password"], "sab-key-123", "radarr-key", "Tmp-Pass-123"):
        assert secret not in text


def test_connect_again_leaves_the_download_clients_alone(
    fresh: Fresh, capsys: pytest.CaptureFixture[str]
) -> None:
    assert fresh.connect() == 0
    password = fresh.qbittorrent.preferences["web_ui_password"]
    capsys.readouterr()
    for server in fresh.servers.values():
        server.requests.clear()
    assert fresh.connect() == 0
    assert fresh.qbittorrent.requests == []  # the login is known, nothing to set up
    assert fresh.qbittorrent.preferences["web_ui_password"] == password
    assert not [r for r in fresh.sabnzbd.requests if "set_config" in r[1]]
    assert len(fresh.clients("radarr")) == 2


def test_connect_list_sets_nothing_up(fresh: Fresh) -> None:
    assert fresh.connect("--list") == 0
    assert fresh.qbittorrent.requests == []
    assert not [r for r in fresh.sabnzbd.requests if "set_config" in r[1]]
    for name in ("radarr", "sonarr", "prowlarr", "bazarr"):
        assert {method for method, _path, _body in fresh.servers[name].requests} <= {"GET"}, name
    assert fresh.clients("radarr") == {}
    assert fresh.secrets() == {}
