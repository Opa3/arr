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

from arrcli import commands, firstrun
from arrcli.config import State
from arrcli.connect import links, setup, wire
from test_cli import COMMON, Calls, calls, home, run  # noqa: F401  (fixtures)

from fakes import (
    FakeApp,
    FakeAudiobookshelf,
    FakeBazarr,
    FakeJellyfin,
    FakeQbittorrent,
    FakeSabnzbd,
    FakeSeerr,
    FakeServarr,
    FakeServer,
)

real_is_set_up = firstrun.is_set_up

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
        database = home / "config" / "jellyfin" / "data" / "data" / "jellyfin.db"
        self.jellyfin = FakeJellyfin(database, ["/data/movies", "/data/tv"])
        self.start(stack, "jellyfin", self.jellyfin)
        self.audiobookshelf = FakeAudiobookshelf()
        self.start(stack, "audiobookshelf", self.audiobookshelf)
        self.seerr = FakeSeerr("seerr-key", self.jellyfin)
        self.seerr.initialized = False
        self.start(stack, "seerr", self.seerr)
        (home / "config" / "seerr" / "settings.json").write_text(
            json.dumps({"main": {"apiKey": "seerr-key"}, "public": {"initialized": False}})
        )

    def is_set_up(self, name: str, url: str = "") -> Any:
        return real_is_set_up(name, self.servers[name].url)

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
    packages = "audiobooks,movies,series,usenet,requests,audioarr,filmarr"
    assert run(
        home, "-y", "install", "--packages", packages, "--no-start",
        "--media-dir", str(tmp_path / "media"), *COMMON,
    ) == 0  # fmt: skip
    calls.logs_text = f"setup code: SETUP-1234\n{QBIT_LOG}\n"
    with ExitStack() as stack:
        found = Fresh(home, stack)
        real = commands._managed_setup

        def managed_setup(*args: Any, **kwargs: Any) -> Any:  # arr reaches the stand-ins
            options, store = real(*args, **kwargs)
            options.reach = {name: server.url for name, server in found.servers.items()}
            return options, store

        monkeypatch.setattr(commands, "_managed_setup", managed_setup)
        monkeypatch.setattr(firstrun, "is_set_up", found.is_set_up)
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


def test_connect_makes_the_accounts_that_the_first_visitor_would_get(
    fresh: Fresh, capsys: pytest.CaptureFixture[str]
) -> None:
    fresh.audioarr.libraries = [
        {"id": "lib-1", "name": "Hörbücher", "media_type": "book", "folders": ["/data/books"]},
        {"id": "lib-2", "name": "E-Books", "media_type": "book", "folders": ["/data/ebooks"]},
    ]
    assert fresh.connect() == 0, capsys.readouterr()
    text = "".join(capsys.readouterr())
    saved = fresh.secrets()
    assert fresh.jellyfin.password == saved["jellyfin"]["password"]
    assert fresh.audiobookshelf.password == saved["audiobookshelf"]["password"]
    assert fresh.jellyfin.set_up and fresh.seerr.initialized
    assert [lib["Name"] for lib in fresh.jellyfin.libraries] == ["Filme", "Serien"]
    # the two apps get the new keys in the same run
    assert fresh.audioarr.settings["audiobookshelf"]["token"] == "abs-key-1"
    assert fresh.audioarr.settings["audiobookshelf"]["library_id"] == "lib-1"
    assert fresh.audioarr.settings["ebooks"] == {"folder": "/data/ebooks"}  # and stays off
    keys = {c["kind"]: c.get("api_key") for c in fresh.filmarr.connections}
    assert keys["jellyfin"] == "jellyfin-key-1" and keys["seerr"] == "seerr-key"
    for secret in ("jellyfin-key-1", "abs-key-1", "seerr-key", fresh.jellyfin.password):
        assert secret not in text
    assert run(fresh.home, "credentials") == 0
    shown = capsys.readouterr().out
    for name in ("jellyfin", "audiobookshelf"):
        assert f"{name}: Benutzer admin  Passwort {saved[name]['password']}" in shown


def test_connect_again_keeps_the_key_and_the_folder_of_the_person(fresh: Fresh) -> None:
    assert fresh.connect() == 0
    fresh.audioarr.settings["ebooks"] = {"folder": "/data/books-digital", "enabled": True}
    settings = json.dumps({"main": {"apiKey": "seerr-key"}, "public": {"initialized": True}})
    (fresh.home / "config" / "seerr" / "settings.json").write_text(settings)
    for server in fresh.servers.values():
        server.requests.clear()
    assert fresh.connect() == 0
    for server in (fresh.jellyfin, fresh.audiobookshelf, fresh.seerr):
        changes = [r for r in server.requests if r[0] != "GET" and not r[1].endswith("/test")]
        assert changes == []
    assert fresh.audioarr.settings["ebooks"]["folder"] == "/data/books-digital"


def test_no_ebook_folder_without_a_library_that_shows_it(
    fresh: Fresh, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The person's own Audiobookshelf: arr makes no library there, e-books would be lost."""
    fresh.audiobookshelf.person("alex", "mine")
    fresh.audiobookshelf.keys.append("abs-key-of-alex")
    books = {"id": "lib-1", "name": "Meine", "folders": [{"fullPath": "/data/books"}]}
    fresh.audiobookshelf.libraries.append(books)
    monkeypatch.setenv("ARR_ABS_TOKEN", "abs-key-of-alex")
    assert fresh.connect() == 0
    assert fresh.audioarr.settings["audiobookshelf"]["token"] == "abs-key-of-alex"
    assert "ebooks" not in fresh.audioarr.settings and len(fresh.audiobookshelf.libraries) == 1


def test_a_dry_run_names_what_follows_the_accounts(
    fresh: Fresh, capsys: pytest.CaptureFixture[str]
) -> None:
    """The apps are set up already, the new services come later: nothing there is in the way."""
    assert fresh.connect("radarr", "audioarr", "filmarr") == 0
    capsys.readouterr()
    assert fresh.connect("--dry-run") == 0
    text = capsys.readouterr().out
    for line in ("Filmarr ← Jellyfin", "Filmarr ← Seerr", "AudioARR ← Audiobookshelf"):
        assert f"{line}: kommt nach der Ersteinrichtung" in text, text
    assert not fresh.jellyfin.set_up and fresh.audiobookshelf.user == ""


def test_an_account_that_is_not_finished_is_not_shown(
    fresh: Fresh, capsys: pytest.CaptureFixture[str]
) -> None:
    file = fresh.home / ".arr-secrets.json"
    file.write_text(json.dumps({"jellyfin": {"user": "admin", "password": "x", "pending": True}}))
    capsys.readouterr()
    assert run(fresh.home, "credentials") == 0
    assert "arr hat keine Zugänge angelegt." in capsys.readouterr().out


def test_connect_opens_the_public_names_in_the_same_run(
    fresh: Fresh, calls: Calls, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run(fresh.home, "proxy", "set", "--mode", "caddy", "--domain", "example.com") == 0
    waiting = json.loads((fresh.home / "arr.json").read_text())["proxy_waiting"]
    assert waiting == ["audiobookshelf", "jellyfin", "seerr"]
    capsys.readouterr()
    assert fresh.connect() == 0, capsys.readouterr()
    assert "unter dem Namen offen: Audiobookshelf, Jellyfin, Seerr" in capsys.readouterr().out
    assert fresh.seerr.jellyfin["externalHostname"] == "https://jellyfin.example.com"
    assert json.loads((fresh.home / "arr.json").read_text())["proxy_waiting"] == []


def test_the_installer_only_names_accounts_that_are_missing(
    home: Path, tmp_path: Path, calls: Calls, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:  # fmt: skip
    monkeypatch.setattr(commands, "_ports_in_use", lambda ports: [])
    assert run(
        home, "-y", "install", "--packages", "audiobooks,movies,requests", "--no-connect",
        "--media-dir", str(tmp_path / "media"), *COMMON,
    ) == 0  # fmt: skip
    todo = capsys.readouterr().out.split("Was von Hand bleibt")[1]
    assert "Jellyfin, Audiobookshelf: `arr connect` legt dort Konto" in todo
    assert "`arr connect seerr` richtet es mit dem Konto von Jellyfin ein" in todo


def test_accounts_that_connect_made_are_no_longer_named() -> None:
    state = State(packages=["audiobooks", "movies", "requests"])
    report = wire.Report()
    report.add("ok", "…", ("", "jellyfin", links.ACCOUNT), "done")
    report.add("skip", "…", ("", "audiobookshelf", links.ACCOUNT), "blocked")
    report.add("ok", "…", ("jellyfin", "seerr", links.LOGIN), "done")
    names = list(setup.LIBRARIES)
    assert commands._without(state, report, links.ACCOUNT, names) == ["audiobookshelf"]
    assert commands._without(state, report, links.LOGIN, ["seerr"]) == []


def test_waiting_for_the_services_includes_those_with_a_setup(
    fresh: Fresh, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: List[str] = []

    def answers(name: str, url: str = "") -> bool:
        asked.append(name)
        return len(asked) > 3  # Jellyfin is not there at first

    monkeypatch.setattr(firstrun, "answers", answers)
    options = wire.Options(
        fresh.home / "config", ["radarr", "audioarr", *firstrun.PROBES],
        reach={name: server.url for name, server in fresh.servers.items()},
        audioarr_url=fresh.audioarr.url,
    )  # fmt: skip
    commands._wait_for_services(options, tries=6)
    assert asked == ["jellyfin", "jellyfin", "jellyfin", *firstrun.PROBES]
