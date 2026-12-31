from __future__ import annotations

import argparse
import base64
import io
import json
import os
import re
import socket
import stat
import tarfile
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Tuple

import pytest

from arrcli import envfile, versions
from arrcli import install as install_module
from arrcli.cli import main
from arrcli.commands import _choose_folders, _ports_in_use
from arrcli.config import Home, State
from arrcli.connect import wire
from arrcli.context import Context
from arrcli.docker import Docker
from arrcli.ui import Console, UserError

from fakes import FakeApp, FakeJellyfin, unknown_services

COMMON = ["--puid", "1000", "--pgid", "1000", "--tz", "Europe/Berlin"]


class Calls:
    """What the fake Docker was asked to do."""

    def __init__(self) -> None:
        self.compose: List[Tuple[str, ...]] = []
        self.logs_text = ""
        self.running: Optional[List[str]] = None  # None: everything the installation has
        self.states: Dict[str, Tuple[str, str]] = {}  # container -> (state, health)
        self.envs: Dict[str, Dict[str, str]] = {}  # container -> its environment
        self.ips: Dict[str, str] = {}  # container -> the address it shows to the internet
        self.host_ip = "203.0.113.5"  # the address of the server itself
        self.set_up: Dict[str, bool] = {}  # Jellyfin, … : has it had its first setup?
        self.forwarded_port = ""
        self.own_in_tunnel: List[str] = []  # services of compose.custom.yaml in gluetun's network
        self.mounts: List[Tuple[str, str]] = []  # what the services of compose.custom.yaml mount
        # What compose says without compose.custom.yaml and with it.
        self.configs: Tuple[Dict[str, Any], Dict[str, Any]] = ({}, {})

    def running_now(self, home: Home) -> List[str]:
        return self.running if self.running is not None else home.load_state().services()


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch) -> Calls:
    seen = Calls()

    def compose(self: Docker, *args: str, capture: bool = False, check: bool = True) -> str:
        seen.compose.append(args)
        unknown = unknown_services(self.home, args)
        if unknown and check:
            raise UserError(f"no such service: {unknown[0]}")
        return ""

    monkeypatch.setattr(Docker, "problems", staticmethod(lambda: []))
    monkeypatch.setattr(Docker, "compose", compose)
    monkeypatch.setattr(Docker, "validate", lambda self: None)
    monkeypatch.setattr(Docker, "logs", lambda self, container, tail=400: seen.logs_text)
    monkeypatch.setattr(Docker, "running", lambda self: seen.running_now(self.home))
    monkeypatch.setattr(Docker, "running_services", lambda self: seen.running_now(self.home))
    monkeypatch.setattr(
        Docker,
        "sharing_network",
        lambda self, name: [*self.home.load_state().tunnelled(), *seen.own_in_tunnel],
    )
    monkeypatch.setattr(
        Docker,
        "ps_text",
        lambda self: "".join(f"{n}|{s}||arr-{n}-1\n" for n, (s, _) in seen.states.items()),
    )
    monkeypatch.setattr(Docker, "mounts", lambda self, names: seen.mounts)
    monkeypatch.setattr(Docker, "without_and_with_own", lambda self: seen.configs)
    monkeypatch.setattr(Docker, "pull_denied", lambda self, image: False)
    monkeypatch.setattr(Docker, "container_state", lambda self, name: seen.states.get(name))
    monkeypatch.setattr(Docker, "container_env", lambda self, name: seen.envs.get(name, {}))

    def exec_in(self: Docker, container: str, *command: str) -> str:
        if command[0] == "cat":
            return seen.forwarded_port
        return seen.ips.get(container, "")

    monkeypatch.setattr(Docker, "exec", exec_in)
    monkeypatch.setattr("arrcli.vpn.host_public_ip", lambda: seen.host_ip)
    monkeypatch.setattr("arrcli.firstrun.is_set_up", lambda name, url="": seen.set_up.get(name))
    monkeypatch.setattr("arrcli.connect.apps.time.sleep", lambda _s: None)
    monkeypatch.setattr("arrcli.commands.time.sleep", lambda _s: None)
    monkeypatch.setattr("arrcli.install.time.sleep", lambda _s: None)
    monkeypatch.delenv("ARR_HOME", raising=False)
    return seen


@pytest.fixture
def home(tmp_path: Path) -> Path:
    return tmp_path / "arr"


def run(home: Path, *args: str) -> int:
    return main(["--home", str(home), *args])


def install(
    home: Path, tmp_path: Path, packages: str = "audiobooks,movies,audioarr,filmarr", *more: str
) -> int:
    return run(
        home, "-y", "install", "--packages", packages, "--no-start",
        "--media-dir", str(tmp_path / "media"), *COMMON, *more,
    )  # fmt: skip


def state(home: Path) -> Dict[str, Any]:
    return json.loads((home / "arr.json").read_text(encoding="utf-8"))


def own_service(home: Path, *names: str) -> None:
    """Services of the person's own in ``compose.custom.yaml``."""
    text = "services:\n" + "".join(f"  {n}:\n    image: example\n" for n in names)
    (home / "compose.custom.yaml").write_text(text, encoding="utf-8")


# --- the plain commands ------------------------------------------------------------------------


def test_help_is_german_and_lists_the_commands(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as stop:
        main(["--help"])
    assert stop.value.code == 0
    out = capsys.readouterr().out
    for word in ("install", "start", "stop", "update", "pull", "connect", "backup", "Beispiele"):
        assert word in out


def test_no_command_prints_help(capsys: pytest.CaptureFixture[str]) -> None:
    assert main([]) == 0
    assert "Befehl" in capsys.readouterr().out


def test_packages_and_services_list(capsys: pytest.CaptureFixture[str], home: Path) -> None:
    assert run(home, "packages") == 0
    out = capsys.readouterr().out
    assert "audiobooks" in out and "movies" in out and "vpn" in out
    assert run(home, "services") == 0
    out = capsys.readouterr().out
    assert "radarr" in out and ":7878" in out and "audiobookshelf" in out


def test_version(capsys: pytest.CaptureFixture[str], home: Path) -> None:
    assert run(home, "version") == 0
    assert capsys.readouterr().out.startswith("arr ")


def test_commands_need_an_installation(
    capsys: pytest.CaptureFixture[str], home: Path, calls: Calls
) -> None:
    for command in ("start", "stop", "status", "pull", "update", "urls", "config"):
        assert run(home, command) == 1
    assert "nicht eingerichtet" in capsys.readouterr().err
    assert calls.compose == []


# --- install -----------------------------------------------------------------------------------


def test_install_writes_everything_without_starting(
    home: Path, tmp_path: Path, calls: Calls
) -> None:
    assert install(home, tmp_path) == 0

    assert state(home)["packages"] == ["audiobooks", "movies", "audioarr", "filmarr"]
    env = envfile.read(home / ".env")
    assert env["MEDIA_ROOT"] == str(tmp_path / "media")
    assert env["CONFIG_ROOT"] == str(home / "config")
    assert env["TZ"] == "Europe/Berlin" and env["PUID"] == "1000"
    assert (home / "compose.yaml").read_text().count("container_name") == 8
    assert (home / "compose.custom.yaml").exists()
    for sub in ("books", "movies", "tv", "downloads/torrents"):
        assert (tmp_path / "media" / sub).is_dir()
    for sub in ("radarr", "audioarr", "audiobookshelf/config", "audiobookshelf/metadata"):
        assert (home / "config" / sub).is_dir(), sub
    assert calls.compose == []  # nothing started, nothing pulled


def test_secret_files_are_private(home: Path, tmp_path: Path, calls: Calls) -> None:
    install(home, tmp_path)
    assert stat.S_IMODE((home / ".env").stat().st_mode) == 0o600


def test_install_twice_is_refused(
    home: Path, tmp_path: Path, calls: Calls, capsys: pytest.CaptureFixture[str]
) -> None:
    assert install(home, tmp_path) == 0
    before = (home / ".env").read_text()
    assert install(home, tmp_path) == 1
    assert "schon eingerichtet" in capsys.readouterr().err
    assert (home / ".env").read_text() == before


def test_install_rejects_nonsense(
    home: Path, tmp_path: Path, calls: Calls, capsys: pytest.CaptureFixture[str]
) -> None:
    assert install(home, tmp_path, "audiobooks,nonsense") == 1
    assert "nonsense" in capsys.readouterr().err
    assert not (home / "arr.json").exists()
    assert install(home, tmp_path, "requests") == 1  # needs movies or series
    assert "braucht" in capsys.readouterr().err
    assert install(home, tmp_path, "movies", "--without", "plex") == 1
    assert not (home / "arr.json").exists()


def test_install_without_a_choice_asks_for_one(
    home: Path, tmp_path: Path, calls: Calls, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run(home, "-y", "install", "--no-start", "--media-dir", str(tmp_path / "m")) == 1
    assert "Kein Paket" in capsys.readouterr().err


def test_install_without_docker_says_what_is_missing(
    home: Path, tmp_path: Path, calls: Calls, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:  # fmt: skip
    monkeypatch.setattr(Docker, "problems", staticmethod(lambda: ["Docker ist nicht installiert."]))
    assert install(home, tmp_path) == 1
    err = capsys.readouterr().err
    assert "Docker ist nicht installiert" in err and "nicht bereit" in err
    assert not home.exists()


def test_without_removes_a_service(home: Path, tmp_path: Path, calls: Calls) -> None:
    assert install(home, tmp_path, "movies", "--without", "bazarr") == 0
    assert "bazarr" not in (home / "compose.yaml").read_text()
    assert state(home)["services_off"] == ["bazarr"]


def test_vpn_install_needs_a_key_and_keeps_it_out_of_compose(
    home: Path, tmp_path: Path, calls: Calls, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:  # fmt: skip
    monkeypatch.delenv("ARR_WIREGUARD_KEY", raising=False)
    assert install(home, tmp_path, "audiobooks", "--vpn", "--vpn-provider", "protonvpn") == 1
    assert "ARR_WIREGUARD_KEY" in capsys.readouterr().err

    home_2 = home.parent / "arr2"
    monkeypatch.setenv("ARR_WIREGUARD_KEY", "wg-key-with $dollar and space")
    assert install(home_2, tmp_path, "audiobooks", "--vpn", "--vpn-provider", "protonvpn") == 0
    env = envfile.read(home_2 / ".env")
    assert env["WIREGUARD_PRIVATE_KEY"] == "wg-key-with $dollar and space"
    assert env["VPN_SERVICE_PROVIDER"] == "protonvpn"
    assert "wg-key-with" not in (home_2 / "compose.yaml").read_text()
    assert stat.S_IMODE((home_2 / ".env").stat().st_mode) == 0o600
    assert "gluetun" in state(home_2)["packages"] or "vpn" in state(home_2)["packages"]


def test_searxng_secret_is_generated(home: Path, tmp_path: Path, calls: Calls) -> None:
    assert install(home, tmp_path, "audiobooks,audioarr,websearch") == 0
    assert len(envfile.read(home / ".env")["SEARXNG_SECRET"]) == 64


def test_install_with_start_pulls_and_starts(
    home: Path, tmp_path: Path, calls: Calls, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("arrcli.commands._ports_in_use", lambda ports: [])
    calls.running = [
        "audiobookshelf",
        "prowlarr",
        "qbittorrent",
        "audioarr",  # everything running at once
    ]
    code = run(
        home, "-y", "install", "--packages", "audiobooks,audioarr", "--no-connect",
        "--media-dir", str(tmp_path / "media"), *COMMON,
    )  # fmt: skip
    assert code == 0
    assert calls.compose[0][0] == "pull" and calls.compose[1][:2] == ("up", "-d")


def test_install_refuses_busy_ports(
    home: Path, tmp_path: Path, calls: Calls, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:  # fmt: skip
    monkeypatch.setattr("arrcli.commands._ports_in_use", lambda ports: [8081])
    code = run(
        home, "-y", "install", "--packages", "audiobooks",
        "--media-dir", str(tmp_path / "media"), *COMMON,
    )  # fmt: skip
    assert code == 1
    assert "8081" in capsys.readouterr().err
    assert calls.compose == []


def test_a_port_is_free_as_soon_as_nobody_listens_any_more() -> None:
    with socket.create_server(("127.0.0.1", 0)) as server:
        port = server.getsockname()[1]
        assert _ports_in_use([port]) == [port]
        with socket.create_connection(("127.0.0.1", port)):
            accepted, _ = server.accept()
            accepted.close()  # the server hangs up first: its side winds down for a minute
    assert _ports_in_use([port]) == []


def test_ports_that_only_root_may_open_are_free_unless_somebody_answers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Refused(socket.socket):
        def bind(self, address: Any) -> None:
            raise PermissionError(13, "Permission denied")

    with socket.create_server(("127.0.0.1", 0)) as server:
        port = server.getsockname()[1]
        monkeypatch.setattr("arrcli.commands.socket.socket", Refused)
        assert _ports_in_use([port]) == [port]
    assert _ports_in_use([port]) == []


# --- start, stop, ... --------------------------------------------------------------------------


@pytest.fixture
def installed(home: Path, tmp_path: Path, calls: Calls) -> Path:
    assert install(home, tmp_path) == 0
    calls.compose.clear()
    return home


def test_start_stop_pull_logs_pass_through(installed: Path, calls: Calls) -> None:
    calls.running = [
        "audiobookshelf",
        "audioarr",
        "radarr",
        "jellyfin",
        "bazarr",
        "filmarr",
        "prowlarr",
        "qbittorrent",
    ]
    assert run(installed, "start") == 0
    assert run(installed, "stop", "radarr") == 0
    assert run(installed, "pull", "radarr", "sonarr") == 1  # sonarr is not installed
    assert run(installed, "logs", "--tail", "5", "radarr") == 0
    assert run(installed, "status") == 0
    assert calls.compose == [
        ("up", "-d"),
        ("stop", "radarr"),
        ("logs", "--tail", "5", "radarr"),
        ("ps", "--all"),
    ]


def test_start_reports_containers_that_do_not_come_up(
    installed: Path, calls: Calls, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:  # fmt: skip
    monkeypatch.setattr("arrcli.install.time.monotonic", iter(range(0, 10_000, 100)).__next__)
    calls.running = ["radarr"]
    assert run(installed, "start") == 1
    assert "Noch nicht gestartet" in capsys.readouterr().out


def test_destroy_asks_first(installed: Path, calls: Calls) -> None:
    assert run(installed, "destroy") == 1  # no terminal, no -y: the default is "no"
    assert calls.compose == []
    assert run(installed, "-y", "destroy") == 0
    assert calls.compose == [("down",)]


def test_urls(installed: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert run(installed, "urls", "--host", "10.0.0.5") == 0
    out = capsys.readouterr().out
    assert "http://10.0.0.5:7878" in out and "http://10.0.0.5:13378" in out


# --- update ------------------------------------------------------------------------------------


def test_update_sets_versions_and_restarts(installed: Path, calls: Calls) -> None:
    assert run(installed, "-y", "update", "--audioarr", "0.14.0", "--filmarr", "0.5.1") == 0
    env = envfile.read(installed / ".env")
    assert (env["AUDIOARR_VERSION"], env["FILMARR_VERSION"]) == ("0.14.0", "0.5.1")
    assert calls.compose[:2] == [("pull",), ("up", "-d")]


def test_update_rejects_odd_versions(
    installed: Path, calls: Calls, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run(installed, "-y", "update", "--audioarr", "latest; rm -rf /") == 1
    assert "keine Version" in capsys.readouterr().err
    assert "latest" not in (installed / ".env").read_text()


def test_update_needs_a_yes(installed: Path, calls: Calls) -> None:
    assert run(installed, "update") == 1
    assert calls.compose == []


# --- add, remove, config -----------------------------------------------------------------------


def test_add_a_package(installed: Path, calls: Calls) -> None:
    assert run(installed, "-y", "add", "series") == 0
    assert "sonarr" in (installed / "compose.yaml").read_text()
    assert (installed / "config" / "sonarr").is_dir()
    assert state(installed)["packages"] == [
        "audiobooks", "movies", "series", "audioarr", "filmarr",
    ]  # fmt: skip
    assert calls.compose[0] == ("pull", "sonarr")
    assert ("up", "-d") in calls.compose


def test_add_a_second_radarr_for_4k_and_say_what_is_left_to_do(
    installed: Path, calls: Calls, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run(installed, "-y", "add", "movies4k") == 0
    out = capsys.readouterr().out
    assert "Radarr 4K" in out and "/data/movies-4k" in out and "4K-Server" in out
    assert "Sonarr 4K" not in out
    assert 'container_name: "radarr4k"' in (installed / "compose.yaml").read_text()
    assert (installed / "config" / "radarr4k").is_dir()
    assert (tmp_media(installed) / "movies-4k").is_dir()
    assert calls.compose[0] == ("pull", "radarr4k")
    assert state(installed)["packages"].count("movies4k") == 1


def tmp_media(home: Path) -> Path:
    return home.parent / "media"


def test_a_4k_instance_without_its_media_package_is_refused(
    installed: Path, calls: Calls, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run(installed, "-y", "add", "series4k") == 1  # the fixture has movies, not series
    assert "braucht" in capsys.readouterr().err and calls.compose == []


def test_install_says_what_is_left_to_do_for_4k(
    home: Path, tmp_path: Path, calls: Calls, capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    monkeypatch.setattr("arrcli.commands._ports_in_use", lambda ports: [])
    code = run(
        home, "-y", "install", "--packages", "movies,series,movies4k,series4k", "--no-connect",
        "--media-dir", str(tmp_path / "media"), *COMMON,
    )  # fmt: skip
    assert code == 0
    out = capsys.readouterr().out
    assert "Radarr 4K (Port 7879)" in out and "Sonarr 4K (Port 8990)" in out


def test_add_something_that_is_there_does_nothing(installed: Path, calls: Calls) -> None:
    assert run(installed, "-y", "add", "movies") == 0
    assert calls.compose == []


def test_add_a_single_service(installed: Path, calls: Calls) -> None:
    assert run(installed, "-y", "add", "sabnzbd") == 0
    assert state(installed)["services_on"] == ["sabnzbd"]
    assert "sabnzbd" in (installed / "compose.yaml").read_text()


def test_add_vpn_asks_for_the_key(
    installed: Path, calls: Calls, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:  # fmt: skip
    monkeypatch.delenv("ARR_WIREGUARD_KEY", raising=False)
    monkeypatch.setenv("ARR_VPN_PROVIDER", "protonvpn")
    assert run(installed, "-y", "add", "vpn") == 1
    assert "ARR_WIREGUARD_KEY" in capsys.readouterr().err
    assert "vpn" not in state(installed)["packages"]  # nothing half-written


def test_add_vpn_without_a_terminal_needs_to_be_told_the_provider(
    installed: Path, calls: Calls, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:  # fmt: skip
    monkeypatch.delenv("ARR_VPN_PROVIDER", raising=False)
    assert run(installed, "-y", "add", "vpn") == 1
    err = capsys.readouterr().err
    assert "--vpn-provider" in err and "arr vpn providers" in err


def test_add_refuses_a_package_that_cannot_work(
    installed: Path, calls: Calls, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run(installed, "-y", "remove", "movies", "filmarr") == 0
    calls.compose.clear()
    assert run(installed, "-y", "add", "requests") == 1  # needs movies or series
    assert "braucht" in capsys.readouterr().err
    assert "requests" not in state(installed)["packages"]
    assert calls.compose == []


def test_remove_a_service_and_a_package(
    installed: Path, calls: Calls, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run(installed, "-y", "remove", "bazarr") == 0
    assert "bazarr" not in (installed / "compose.yaml").read_text()
    assert state(installed)["services_off"] == ["bazarr"]
    assert calls.compose[-1] == ("up", "-d", "--remove-orphans")
    assert (installed / "config" / "bazarr").is_dir()  # settings stay

    assert run(installed, "-y", "remove", "movies") == 1  # Filmarr would be left without films
    assert "arr remove movies filmarr" in capsys.readouterr().err
    assert run(installed, "-y", "remove", "movies", "filmarr") == 0
    text = (installed / "compose.yaml").read_text()
    assert "radarr" not in text and "filmarr" not in text
    assert "audioarr" in text and "qbittorrent" in text  # still needed by audiobooks


def test_the_last_service_cannot_be_removed(
    home: Path, tmp_path: Path, calls: Calls, capsys: pytest.CaptureFixture[str]
) -> None:
    """compose does not take a file without a service: after that no command worked any more."""
    assert install(home, tmp_path, "usenet") == 0
    for name in ("usenet", "sabnzbd"):
        assert run(home, "-y", "remove", name) == 1
        assert "arr destroy" in capsys.readouterr().err
    assert calls.compose == [] and "sabnzbd" in (home / "compose.yaml").read_text()
    other = tmp_path / "other"
    assert install(other, tmp_path, "usenet", "--without", "sabnzbd") == 1
    assert "kein Dienst" in capsys.readouterr().err and not (other / "arr.json").exists()


def test_remove_asks_first(installed: Path, calls: Calls) -> None:
    assert run(installed, "remove", "movies") == 1
    assert calls.compose == []
    assert "radarr" in (installed / "compose.yaml").read_text()


def test_remove_shared_services_does_nothing(installed: Path, calls: Calls) -> None:
    assert run(installed, "-y", "remove", "audiobooks") == 1  # AudioARR needs audiobooks
    assert run(installed, "-y", "remove", "audiobooks", "audioarr") == 0
    text = (installed / "compose.yaml").read_text()
    assert "audioarr" not in text and "prowlarr" in text  # movies still wants prowlarr


def test_custom_compose_is_never_touched(installed: Path, calls: Calls) -> None:
    custom = installed / "compose.custom.yaml"
    custom.write_text("# mine\nservices: {}\n", encoding="utf-8")
    run(installed, "-y", "add", "series")
    run(installed, "-y", "remove", "series")
    run(installed, "config", "regenerate")
    assert custom.read_text(encoding="utf-8") == "# mine\nservices: {}\n"


def test_regenerate_keeps_hand_edits_to_env(installed: Path, calls: Calls) -> None:
    text = (installed / ".env").read_text() + "MY_OWN_SETTING=keep\n"
    (installed / ".env").write_text(text, encoding="utf-8")
    (installed / "compose.yaml").write_text("garbage", encoding="utf-8")
    assert run(installed, "config", "regenerate") == 0
    assert "garbage" not in (installed / "compose.yaml").read_text()
    assert envfile.read(installed / ".env")["MY_OWN_SETTING"] == "keep"


@pytest.mark.parametrize("name", ["PUID", "PGID", "MEDIA_ROOT"])
def test_what_only_the_person_knows_stays_in_env(
    installed: Path, calls: Calls, name: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run(installed, "config", "unset", name) == 1
    assert f"arr config set {name}" in capsys.readouterr().err
    env = envfile.read(installed / ".env")
    del env[name]  # taken out by hand
    (installed / ".env").write_text("".join(f"{k}={v}\n" for k, v in env.items()), "utf-8")
    for args in (("config", "apply"), ("-y", "add", "series"), ("config", "regenerate")):
        assert run(installed, *args) == 1
        assert f"arr config set {name}" in capsys.readouterr().err
    assert calls.compose == []


def test_a_line_taken_out_of_env_comes_back_with_its_default(
    installed: Path, calls: Calls, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TZ", "Asia/Tokyo")
    for name in ("TZ", "CONFIG_ROOT", "ARR_SUBNET"):
        assert run(installed, "config", "unset", name) == 0
    assert run(installed, "config", "apply") == 0
    env = envfile.read(installed / ".env")
    assert env["TZ"] == "Asia/Tokyo" and env["CONFIG_ROOT"] == str(installed / "config")
    assert env["ARR_SUBNET"]


def test_another_user_says_what_stays_to_do(
    installed: Path, calls: Calls, capsys: pytest.CaptureFixture[str]
) -> None:
    media = envfile.read(installed / ".env")["MEDIA_ROOT"]
    group = envfile.read(installed / ".env")["PGID"]
    assert run(installed, "config", "set", "PUID", "1001") == 0
    assert f"sudo chown -R 1001:{group} {media}" in capsys.readouterr().out


def test_config_show(installed: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert run(installed, "config") == 0
    out = capsys.readouterr().out
    assert "audiobooks, movies" in out and "Europe/Berlin" in out


# --- backup ------------------------------------------------------------------------------------


def test_backup_is_private_and_skips_caches(installed: Path, tmp_path: Path, calls: Calls) -> None:
    cache = installed / "config" / "jellyfin" / "cache"
    cache.mkdir(parents=True)
    (cache / "big.bin").write_text("x")
    (cache.parent / "log").mkdir()
    (cache.parent / "logging.json").write_text("{}")
    target = tmp_path / "backups"
    target.mkdir()
    assert run(installed, "backup", str(target)) == 0
    archive = next(target.glob("arr-backup-*.tar.gz"))
    assert stat.S_IMODE(archive.stat().st_mode) == 0o600
    with tarfile.open(archive) as tar:
        names = tar.getnames()
    assert "arr/.env" in names and "arr/arr.json" in names
    assert [n for n in names if "jellyfin/" in n] == ["arr/config/jellyfin/logging.json"]
    # Stopped before, started after.
    assert calls.compose[0] == ("stop",) and calls.compose[-1][0] == "start"


def test_whatever_happens_to_gluetun_happens_to_its_tunnel(
    vpn_installed: Path, calls: Calls, capsys: pytest.CaptureFixture[str]
) -> None:
    """Alone, a restarted gluetun leaves the services in its network on the old one, which is dead
    (seen with real containers), and so do the services of the person's own."""
    own_service(vpn_installed, "whoami")
    calls.own_in_tunnel = ["whoami"]
    everything = ("qbittorrent", "prowlarr", "mousehole", "whoami", "gluetun")
    assert run(vpn_installed, "restart", "gluetun") == 0
    assert calls.compose == [("stop", *everything), ("up", "-d", *everything)]
    assert "qBittorrent, Prowlarr, Mousehole, whoami" in capsys.readouterr().out
    for command in (["stop"], ["start"], ["-y", "destroy"]):
        calls.compose.clear()
        assert run(vpn_installed, *command, "gluetun") == 0
        assert all(set(everything) <= set(call) for call in calls.compose), calls.compose
    for action in ("restart", "stop", "start"):
        calls.compose.clear()
        assert run(vpn_installed, "vpn", action) == 0
        assert all(set(everything) <= set(call) for call in calls.compose), calls.compose
    calls.compose.clear()
    assert run(vpn_installed, "restart", "audiobookshelf", "gluetun") == 0
    assert calls.compose[0] == ("stop", "audiobookshelf", *everything)
    calls.compose.clear()
    assert run(vpn_installed, "restart", "prowlarr") == 0  # one in the tunnel: only that one
    assert calls.compose[0] == ("stop", "prowlarr")


def test_an_own_service_in_the_tunnel_stops_when_the_tunnel_changes(
    vpn_installed: Path, calls: Calls
) -> None:
    own_service(vpn_installed, "whoami")
    calls.own_in_tunnel = ["whoami"]
    assert run(vpn_installed, "vpn", "remove", "mousehole") == 0
    assert calls.compose[0][0] == "stop" and "whoami" in calls.compose[0]


def test_a_service_that_the_own_ones_need_is_not_removed(
    vpn_installed: Path, calls: Calls, capsys: pytest.CaptureFixture[str]
) -> None:
    """compose would refuse the two files together, and nothing would start any more."""
    before = (vpn_installed / "arr.json").read_text()
    own_service(vpn_installed, "whoami")
    calls.own_in_tunnel = ["whoami"]
    assert run(vpn_installed, "-y", "remove", "vpn") == 1
    assert "whoami" in capsys.readouterr().err
    calls.own_in_tunnel = []
    own_service(vpn_installed, "mousehole")  # something added to a service of arr
    assert run(vpn_installed, "-y", "remove", "mam") == 1
    assert "mousehole" in capsys.readouterr().err
    assert calls.compose == [] and (vpn_installed / "arr.json").read_text() == before


def test_backup_starts_again_what_ran_and_nothing_else(
    installed: Path, tmp_path: Path, calls: Calls
) -> None:
    """The own services too; one that was stopped before stays stopped."""
    own_service(installed, "whoami")
    calls.running = ["audiobookshelf", "whoami"]
    assert run(installed, "backup", str(tmp_path)) == 0
    assert calls.compose == [("stop",), ("start", "audiobookshelf", "whoami")]
    calls.compose.clear()
    calls.running = []
    later(tmp_path)
    assert run(installed, "backup", str(tmp_path)) == 0
    assert calls.compose == []
    calls.running = ["audiobookshelf"]
    later(tmp_path)
    assert run(installed, "backup", "--hot", str(tmp_path)) == 0
    assert calls.compose == []


def later(folder: Path) -> None:
    """Backups are named by the second: move the ones that are there out of the way."""
    for file in folder.glob("arr-backup-*.tar.gz"):
        file.unlink()


def test_backup_takes_settings_that_are_kept_elsewhere(
    installed: Path, tmp_path: Path, calls: Calls, capsys: pytest.CaptureFixture[str]
) -> None:
    elsewhere = tmp_path / "ssd" / "settings"
    (elsewhere / "radarr").mkdir(parents=True)
    (elsewhere / "radarr" / "radarr.db").write_text("films")
    (elsewhere / "jellyfin" / "cache").mkdir(parents=True)
    (elsewhere / "jellyfin" / "cache" / "big.bin").write_text("x")
    env = envfile.read(installed / ".env")
    Home(installed).save_env({**env, "CONFIG_ROOT": str(elsewhere)})
    target = tmp_path / "backups"
    target.mkdir()
    assert run(installed, "backup", str(target)) == 0
    assert str(elsewhere) in capsys.readouterr().out
    with tarfile.open(next(target.glob("*.tar.gz"))) as tar:
        names = tar.getnames()
    assert "arr/.env" in names and "arr-config/radarr/radarr.db" in names
    assert not any("jellyfin/cache" in n for n in names)
    later(target)
    Home(installed).save_env({**env, "CONFIG_ROOT": str(tmp_path / "gone")})
    calls.compose.clear()
    assert run(installed, "backup", str(target)) == 1  # not "done" without a single database
    assert "CONFIG_ROOT" in capsys.readouterr().err
    assert calls.compose == [] and not list(target.iterdir())


def test_a_backup_in_the_folder_of_arr_does_not_pack_the_older_ones(
    installed: Path, calls: Calls
) -> None:
    folder = installed / "backups"
    folder.mkdir()
    (folder / "arr-backup-2026-01-01-000000.tar.gz").write_text("old")
    (folder / "notes.txt").write_text("keep")
    assert run(installed, "backup", str(folder)) == 0
    newest = max(folder.glob("arr-backup-*.tar.gz"))
    with tarfile.open(newest) as tar:
        names = [n for n in tar.getnames() if n.startswith("arr/backups")]
    assert sorted(names) == ["arr/backups", "arr/backups/notes.txt"]


def test_backup_says_when_others_can_read_it(
    installed: Path, tmp_path: Path, calls: Calls, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:  # fmt: skip
    """An SMB share gives every file the same rights, whatever is asked for."""
    assert run(installed, "backup", str(tmp_path)) == 0
    assert "Dateirechte" not in capsys.readouterr().out
    later(tmp_path)
    real_open = os.open

    def open_on_a_share(path: Any, flags: int, mode: int = 0o777, **kwargs: Any) -> int:
        fd = real_open(path, flags, mode, **kwargs)
        if str(path).endswith(".tar.gz"):
            os.fchmod(fd, 0o664)
        return fd

    monkeypatch.setattr("arrcli.commands.os.open", open_on_a_share)
    assert run(installed, "backup", str(tmp_path)) == 0
    assert "Dateirechte" in capsys.readouterr().out


def test_half_a_backup_is_thrown_away_and_the_services_start_again(
    installed: Path, tmp_path: Path, calls: Calls, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:  # fmt: skip
    def full(self: Any, *args: Any, **kwargs: Any) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(tarfile.TarFile, "add", full)
    assert run(installed, "backup", str(tmp_path)) == 1
    assert "No space left" in capsys.readouterr().err
    assert not list(tmp_path.glob("arr-backup-*"))
    assert calls.compose[-1][0] == "start"


def test_backup_into_a_missing_folder(
    installed: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run(installed, "backup", str(tmp_path / "nope")) == 1
    assert "kein Ordner" in capsys.readouterr().err


# --- credentials and connect -------------------------------------------------------------------


def test_credentials_show_passwords_but_keys_only_on_request(
    installed: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run(installed, "credentials") == 0
    assert "keine Zugänge" in capsys.readouterr().out
    (installed / ".arr-secrets.json").write_text(
        json.dumps({"filmarr": {"admin_user": "admin", "admin_password": "pw-1", "api_key": "k-1"}})
    )
    run(installed, "credentials")
    out = capsys.readouterr().out
    assert "pw-1" in out and "k-1" not in out
    run(installed, "credentials", "--show-keys")
    assert "k-1" in capsys.readouterr().out


def test_connect_needs_a_place_to_look(home: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert run(home, "connect") == 1
    assert "--config-root" in capsys.readouterr().err
    assert run(home, "connect", "--config-root", str(home / "nope")) == 1


@pytest.fixture
def yams(tmp_path: Path) -> Path:
    root = tmp_path / "yams" / "config"
    for name, port in (("radarr", 7878), ("prowlarr", 9696)):
        (root / name).mkdir(parents=True)
        (root / name / "config.xml").write_text(
            f"<Config><ApiKey>{name}-key</ApiKey><Port>{port}</Port></Config>", encoding="utf-8"
        )
    (root / "sabnzbd").mkdir()
    (root / "sabnzbd" / "sabnzbd.ini").write_text("[misc]\napi_key = sab-key\nport = 8080\n")
    return root


def test_connect_adopts_an_existing_setup(
    home: Path, yams: Path, calls: Calls, capsys: pytest.CaptureFixture[str]
) -> None:
    calls.logs_text = "setup code: SETUP-1234\n"
    with FakeApp("audioarr") as audioarr, FakeApp("filmarr") as filmarr:
        code = run(
            home, "connect", "--config-root", str(yams), "--host-ip", "192.168.1.20",
            "--audioarr-url", audioarr.url, "--filmarr-url", filmarr.url,
        )  # fmt: skip
        assert code == 0, capsys.readouterr()
        kinds = {c["kind"]: c["base_url"] for c in filmarr.connections}
        assert kinds == {
            "radarr": "http://192.168.1.20:7878",
            "prowlarr": "http://192.168.1.20:9696",
            "sabnzbd": "http://192.168.1.20:8080",
        }
        assert audioarr.settings["prowlarr"]["url"] == "http://192.168.1.20:9696"
        out = capsys.readouterr()
        for secret in ("radarr-key", "prowlarr-key", "sab-key", audioarr.api_key, filmarr.api_key):
            assert secret not in out.out + out.err
    # What arr made up is saved, private, and shown by `arr credentials`.
    secrets = json.loads((home / ".arr-secrets.json").read_text())
    assert secrets["audioarr"]["admin_user"] == "admin"
    assert stat.S_IMODE((home / ".arr-secrets.json").stat().st_mode) == 0o600


def test_connect_only_one_app(home: Path, yams: Path, calls: Calls) -> None:
    calls.logs_text = "setup code: SETUP-1234\n"
    with FakeApp("audioarr") as audioarr, FakeApp("filmarr") as filmarr:
        code = run(
            home, "connect", "--config-root", str(yams), "--only", "filmarr",
            "--audioarr-url", audioarr.url, "--filmarr-url", filmarr.url,
        )  # fmt: skip
        assert code == 0
        assert audioarr.admin is None and filmarr.admin is not None


def test_connect_url_and_dir_options_are_checked(
    home: Path, yams: Path, calls: Calls, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run(home, "connect", "--config-root", str(yams), "--url", "radarr") == 1
    assert "dienst=wert" in capsys.readouterr().err
    assert run(home, "connect", "--config-root", str(yams), "--url", "plex=http://x") == 1


def test_connect_dry_run_writes_nothing(home: Path, yams: Path, calls: Calls) -> None:
    calls.logs_text = "setup code: SETUP-1234\n"
    with FakeApp("audioarr") as audioarr, FakeApp("filmarr") as filmarr:
        code = run(
            home, "connect", "--config-root", str(yams), "--dry-run",
            "--audioarr-url", audioarr.url, "--filmarr-url", filmarr.url,
        )  # fmt: skip
        assert code == 0
        assert audioarr.admin is None and filmarr.admin is None
    assert not (home / ".arr-secrets.json").exists()


def test_connect_managed_install_uses_container_names(
    installed: Path, calls: Calls, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:  # fmt: skip
    # arr's own install: keys come from <home>/config/<service>/config.xml.
    monkeypatch.setenv("ARR_QBITTORRENT_PASSWORD", "pw")
    for name, port in (("radarr", 7878), ("prowlarr", 9696)):
        folder = installed / "config" / name
        (folder / "config.xml").write_text(
            f"<Config><ApiKey>{name}-key</ApiKey><Port>{port}</Port></Config>", encoding="utf-8"
        )
    calls.logs_text = "setup code: SETUP-1234\n"
    with FakeApp("audioarr") as audioarr, FakeApp("filmarr") as filmarr:
        code = run(
            installed, "connect", "--audioarr-url", audioarr.url, "--filmarr-url", filmarr.url,
            "--qbittorrent-user", "arr",
        )  # fmt: skip
        assert code == 0, capsys.readouterr()
        kinds = {c["kind"]: c["base_url"] for c in filmarr.connections}
        assert kinds["radarr"] == "http://radarr:7878"
        assert kinds["qbittorrent"] == "http://qbittorrent:8081"
        assert audioarr.settings["qbittorrent"]["url"] == "http://qbittorrent:8081"


def test_connect_with_everything_in_the_vpn_uses_gluetun_for_every_address(
    home: Path, tmp_path: Path, calls: Calls, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:  # fmt: skip
    monkeypatch.setenv("ARR_WIREGUARD_KEY", "wg-secret-value-123")
    monkeypatch.setenv("ARR_QBITTORRENT_PASSWORD", "pw")
    code = install(
        home, tmp_path, "audiobooks,movies,audioarr,filmarr", "--vpn-provider", "protonvpn",
        "--vpn-services", "all",
    )  # fmt: skip
    assert code == 0
    for name, port in (("radarr", 7878), ("prowlarr", 9696)):
        (home / "config" / name / "config.xml").write_text(
            f"<Config><ApiKey>{name}-key</ApiKey><Port>{port}</Port></Config>", encoding="utf-8"
        )
    calls.logs_text = "setup code: SETUP-1234\n"
    with FakeApp("audioarr") as audioarr, FakeApp("filmarr") as filmarr:
        code = run(
            home, "connect", "--audioarr-url", audioarr.url, "--filmarr-url", filmarr.url,
            "--qbittorrent-user", "arr",
        )  # fmt: skip
        assert code == 0, capsys.readouterr()
        kinds = {c["kind"]: c["base_url"] for c in filmarr.connections}
        assert kinds["radarr"] == "http://gluetun:7878"
        assert kinds["qbittorrent"] == "http://gluetun:8081"
        # The apps are in the tunnel too: they reach each other as gluetun:<port>.
        assert audioarr.settings["filmarr"]["url"] == "http://gluetun:8586"
        assert filmarr.settings["audioarr"]["url"] == "http://gluetun:8585"


def _names(items: Iterator[Any]) -> List[str]:  # keeps typing imports used
    return [str(i) for i in items]


# --- config: one place for settings and secrets ------------------------------------------------


class Asked:
    """The questions a person was asked at the terminal."""

    def __init__(self) -> None:
        self.prompts: List[str] = []
        self.secret_prompts: List[str] = []


@pytest.fixture
def interactive(monkeypatch: pytest.MonkeyPatch):
    """Make arr think it has a terminal and answer its questions from the given lists."""

    def start(answers: Optional[List[str]] = None, secrets: Optional[List[str]] = None) -> Asked:
        asked = Asked()
        typed, hidden = iter(answers or []), iter(secrets or [])

        def fake_input(prompt: str = "") -> str:
            asked.prompts.append(prompt)
            return next(typed)

        def fake_getpass(prompt: str = "") -> str:
            asked.secret_prompts.append(prompt)
            return next(hidden)

        monkeypatch.setattr(
            "arrcli.cli.Console",
            lambda assume_yes=False: Console(assume_yes=assume_yes, interactive=True),
        )
        monkeypatch.setattr("builtins.input", fake_input)
        monkeypatch.setattr("getpass.getpass", fake_getpass)
        monkeypatch.setattr("arrcli.commands._ports_in_use", lambda ports: [])
        return asked

    return start


@pytest.fixture
def stdin(monkeypatch: pytest.MonkeyPatch):
    def feed(text: str) -> None:
        monkeypatch.setattr("sys.stdin", io.StringIO(text))

    return feed


def test_config_list_hides_secrets_unless_asked(
    home: Path, tmp_path: Path, calls: Calls, capsys: pytest.CaptureFixture[str]
) -> None:
    install(home, tmp_path, "audiobooks,audioarr,websearch,mam")
    secret = envfile.read(home / ".env")["SEARXNG_SECRET"]
    password = envfile.read(home / ".env")["MOUSEHOLE_AUTH_PASSWORD"]
    capsys.readouterr()
    assert run(home, "config", "list") == 0
    out = capsys.readouterr().out
    assert "SEARXNG_SECRET=<gesetzt>" in out and "MOUSEHOLE_AUTH_PASSWORD=<gesetzt>" in out
    assert secret not in out and password not in out
    assert "PUID=1000" in out
    run(home, "config", "list", "--show-secrets")
    assert f"SEARXNG_SECRET={secret}" in capsys.readouterr().out


def test_config_get_and_unset(installed: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert run(installed, "config", "get", "PUID") == 0
    assert capsys.readouterr().out.strip() == "1000"
    assert run(installed, "config", "get", "NOPE") == 1
    assert "NOPE" in capsys.readouterr().err
    run(installed, "config", "set", "MY_OWN_SETTING", "keep")
    assert envfile.read(installed / ".env")["MY_OWN_SETTING"] == "keep"
    assert run(installed, "config", "unset", "MY_OWN_SETTING") == 0
    assert "MY_OWN_SETTING" not in envfile.read(installed / ".env")


def test_config_set_checks_values_before_they_break_something(
    installed: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    for key, value in (
        ("PUID", "abc"),
        ("VPN_PORT_FORWARDING", "maybe"),
        ("AUDIOARR_VERSION", "latest"),
        ("ARR_SUBNET", "not-a-net"),
        ("lowercase", "x"),
    ):
        assert run(installed, "config", "set", key, value) == 1, key
    assert envfile.read(installed / ".env")["PUID"] == "1000"
    assert run(installed, "config", "set", "PUID", "1001") == 0
    assert envfile.read(installed / ".env")["PUID"] == "1001"
    assert run(installed, "config", "set", "PUID") == 1  # a plain setting needs its value
    capsys.readouterr()


def test_config_set_refuses_secrets_on_the_command_line(
    installed: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run(installed, "config", "set", "MOUSEHOLE_AUTH_PASSWORD", "typed-on-the-line") == 1
    err = capsys.readouterr().err
    assert "Befehlszeile" in err and "typed-on-the-line" not in err
    assert "typed-on-the-line" not in (installed / ".env").read_text()


def test_config_set_takes_secrets_from_standard_input(
    home: Path, tmp_path: Path, calls: Calls, stdin
) -> None:
    install(home, tmp_path, "audiobooks,mam")
    stdin("from-stdin-secret\n")
    assert run(home, "-y", "config", "set", "MOUSEHOLE_AUTH_PASSWORD", "-") == 0
    env = envfile.read(home / ".env")
    assert env["MOUSEHOLE_AUTH_PASSWORD"] == "from-stdin-secret"
    assert stat.S_IMODE((home / ".env").stat().st_mode) == 0o600
    assert "from-stdin-secret" not in (home / "compose.yaml").read_text()
    stdin("\n")
    assert run(home, "-y", "config", "set", "MOUSEHOLE_AUTH_PASSWORD", "-") == 1  # not empty


def test_connect_refuses_secrets_on_the_command_line(
    installed: Path, calls: Calls, capsys: pytest.CaptureFixture[str]
) -> None:
    for option in ("--audioarr-key", "--filmarr-key", "--qbittorrent-password", "--abs-token"):
        for given in ([option, "typed-on-the-line"], [f"{option}=typed-on-the-line"]):
            assert run(installed, "connect", "sonarr", *given) == 1
            err = capsys.readouterr().err
            assert "Befehlszeile" in err and "typed-on-the-line" not in err
            assert f"ARR_{option[2:].replace('-', '_').upper()}" in err  # how else


def _chosen(home: Path, monkeypatch: pytest.MonkeyPatch, *args: str) -> Tuple[int, wire.Options]:
    """``arr connect`` up to the point where the services would be asked."""
    seen: List[wire.Options] = []

    def fake_run(options: wire.Options, *_rest: Any) -> wire.Report:
        seen.append(options)
        return wire.Report()

    monkeypatch.setattr(wire, "run", fake_run)
    code = run(home, "connect", *args)
    return code, (seen or [wire.Options(config_root=home, installed=[])])[0]


def test_connect_asks_for_secrets_without_echo(
    installed: Path, calls: Calls, interactive, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ARR_AUDIOARR_KEY", "from-the-environment")
    asked = interactive(secrets=["token-1", "password-1"][::-1])
    code, options = _chosen(
        installed, monkeypatch, "--abs-token", "--qbittorrent-password", "--dry-run"
    )
    assert code == 0 and len(asked.secret_prompts) == 2
    assert "Audiobookshelf" in asked.secret_prompts[1]
    assert (options.abs_token, options.qbittorrent_password) == ("token-1", "password-1")
    assert options.keys == {"audioarr": "from-the-environment", "filmarr": ""}

    interactive(secrets=[""])
    assert _chosen(installed, monkeypatch, "--abs-token", "--dry-run")[0] == 1  # nothing typed


def test_connect_takes_secrets_from_standard_input_line_by_line(
    installed: Path, calls: Calls, stdin, monkeypatch: pytest.MonkeyPatch
) -> None:
    stdin("key-1\nkey-2\n")
    code, options = _chosen(
        installed, monkeypatch, "--audioarr-key", "--filmarr-key", "-", "--dry-run"
    )
    assert code == 0 and options.keys == {"audioarr": "key-1", "filmarr": "key-2"}


def test_config_set_asks_for_secrets_without_echo(
    home: Path, tmp_path: Path, calls: Calls, interactive
) -> None:
    install(home, tmp_path, "audiobooks,mam")
    asked = interactive(secrets=["typed-in-the-prompt"])
    assert run(home, "config", "set", "MOUSEHOLE_AUTH_PASSWORD") == 0
    assert envfile.read(home / ".env")["MOUSEHOLE_AUTH_PASSWORD"] == "typed-in-the-prompt"
    assert any("nicht angezeigt" in prompt for prompt in asked.secret_prompts)


def test_config_apply_rewrites_the_files_and_restarts(installed: Path, calls: Calls) -> None:
    run(installed, "config", "set", "TZ", "Europe/London")
    (installed / "compose.yaml").write_text("garbage", encoding="utf-8")
    assert run(installed, "config", "apply") == 0
    assert "garbage" not in (installed / "compose.yaml").read_text()
    assert ("up", "-d") in calls.compose
    assert envfile.read(installed / ".env")["TZ"] == "Europe/London"


# --- arr vpn -----------------------------------------------------------------------------------


@pytest.fixture
def vpn_installed(
    home: Path, tmp_path: Path, calls: Calls, monkeypatch: pytest.MonkeyPatch
) -> Path:
    monkeypatch.setenv("ARR_WIREGUARD_KEY", "wg-secret-value-123")
    assert install(home, tmp_path, "audiobooks,mam", "--vpn", "--vpn-provider", "protonvpn") == 0
    calls.compose.clear()
    return home


def test_vpn_needs_the_vpn_package(
    installed: Path, calls: Calls, capsys: pytest.CaptureFixture[str]
) -> None:
    for action in ("status", "check", "start", "stop", "config", "set"):
        assert run(installed, "vpn", action) == 1
    assert "arr add vpn" in capsys.readouterr().err
    assert calls.compose == []


def test_vpn_status_shows_the_tunnel_and_the_address(
    vpn_installed: Path, calls: Calls, capsys: pytest.CaptureFixture[str]
) -> None:
    for name in ("gluetun", "qbittorrent", "prowlarr", "mousehole"):
        calls.states[name] = ("running", "healthy")
    calls.ips["gluetun"] = "198.51.100.7"
    assert run(vpn_installed, "vpn", "status") == 0
    out = capsys.readouterr().out
    assert "198.51.100.7" in out and "mousehole" in out and "healthy" in out


def test_the_proxy_of_the_vpn_has_a_password(
    vpn_installed: Path, calls: Calls, capsys: pytest.CaptureFixture[str]
) -> None:
    """Any container in the network could go through the tunnel otherwise."""
    password = envfile.read(vpn_installed / ".env")["VPN_PROXY_PASSWORD"]
    assert len(password) >= 20 and password not in (vpn_installed / "compose.yaml").read_text()
    capsys.readouterr()
    assert run(vpn_installed, "credentials") == 0
    assert f"http://arr:{password}@gluetun:8888" in capsys.readouterr().out
    assert run(vpn_installed, "vpn", "config") == 0
    out = capsys.readouterr().out
    assert "http://gluetun:8888" in out and "arr credentials" in out and password not in out

    # An installation from before gets one with the next command that writes the files.
    text = (vpn_installed / ".env").read_text()
    envfile.write(vpn_installed / ".env", text.replace(password, ""))
    assert run(vpn_installed, "config", "apply") == 0
    again = envfile.read(vpn_installed / ".env")["VPN_PROXY_PASSWORD"]
    assert len(again) >= 20 and again != password
    assert run(vpn_installed, "config", "apply") == 0
    assert envfile.read(vpn_installed / ".env")["VPN_PROXY_PASSWORD"] == again


def test_vpn_status_says_when_the_tunnel_is_down(
    vpn_installed: Path, calls: Calls, capsys: pytest.CaptureFixture[str]
) -> None:
    calls.states["gluetun"] = ("exited", "")
    assert run(vpn_installed, "vpn", "status") == 1
    assert "arr vpn start" in capsys.readouterr().out


def test_vpn_status_shows_the_forwarded_port(
    vpn_installed: Path, calls: Calls, capsys: pytest.CaptureFixture[str]
) -> None:
    run(vpn_installed, "vpn", "set", "--port-forwarding", "on", "--no-apply")
    calls.states["gluetun"] = ("running", "healthy")
    calls.ips["gluetun"] = "198.51.100.7"
    calls.forwarded_port = "51820"
    capsys.readouterr()
    assert run(vpn_installed, "vpn", "status") == 0
    assert "51820" in capsys.readouterr().out


def test_vpn_check_compares_every_service_with_the_server(
    vpn_installed: Path, calls: Calls, capsys: pytest.CaptureFixture[str]
) -> None:
    for name in ("gluetun", "qbittorrent", "prowlarr", "mousehole"):
        calls.states[name] = ("running", "")
        calls.ips[name] = "198.51.100.7"
    assert run(vpn_installed, "vpn", "check") == 0
    assert "203.0.113.5" in capsys.readouterr().out  # the server's own address

    calls.ips["qbittorrent"] = calls.host_ip  # a leak
    assert run(vpn_installed, "vpn", "check") == 1
    assert "echten Adresse" in capsys.readouterr().err

    calls.ips["qbittorrent"] = "198.51.100.7"
    calls.states["prowlarr"] = ("exited", "")
    assert run(vpn_installed, "vpn", "check") == 1
    assert "prowlarr läuft nicht" in capsys.readouterr().out


def test_vpn_check_says_nothing_good_without_the_address_of_the_server(
    vpn_installed: Path, calls: Calls, capsys: pytest.CaptureFixture[str]
) -> None:
    for name in ("gluetun", "qbittorrent", "prowlarr", "mousehole"):
        calls.states[name] = ("running", "")
        calls.ips[name] = "198.51.100.7"
    calls.host_ip = ""  # a DNS filter on the server blocks the pages that tell it
    assert run(vpn_installed, "vpn", "check") == 1
    out = capsys.readouterr().out
    assert "Nicht prüfbar" in out and "geht über das VPN" not in out


def test_check_vpn_is_the_same_check(
    vpn_installed: Path, calls: Calls, capsys: pytest.CaptureFixture[str]
) -> None:
    for name in ("qbittorrent", "prowlarr", "mousehole"):
        calls.states[name] = ("running", "")
        calls.ips[name] = "198.51.100.7"
    assert run(vpn_installed, "check-vpn") == 0
    assert "geht über das VPN" in capsys.readouterr().out


def test_vpn_start_stop_restart_logs(vpn_installed: Path, calls: Calls) -> None:
    members = ["qbittorrent", "prowlarr", "mousehole", "gluetun"]
    assert run(vpn_installed, "vpn", "start") == 0
    assert calls.compose[-1] == ("up", "-d", *members)
    assert run(vpn_installed, "vpn", "stop") == 0
    assert calls.compose[-1] == ("stop", *members)  # the services first, gluetun last
    calls.compose.clear()
    assert run(vpn_installed, "vpn", "restart") == 0
    assert [call[0] for call in calls.compose] == ["stop", "up"]
    calls.compose.clear()
    assert run(vpn_installed, "vpn", "logs", "--tail", "50", "-f") == 0
    assert calls.compose[-1] == ("logs", "--tail", "50", "--follow", "gluetun")


def test_vpn_config_shows_the_settings_but_no_secret(
    vpn_installed: Path, calls: Calls, capsys: pytest.CaptureFixture[str]
) -> None:
    capsys.readouterr()
    assert run(vpn_installed, "vpn", "config") == 0
    out = capsys.readouterr().out
    assert "protonvpn" in out and "WIREGUARD_PRIVATE_KEY" in out and "gesetzt" in out
    assert "wg-secret-value-123" not in out
    assert "gluetun ist nicht angelegt" in out


def test_vpn_config_warns_when_the_running_gluetun_differs(
    vpn_installed: Path, calls: Calls, capsys: pytest.CaptureFixture[str]
) -> None:
    calls.states["gluetun"] = ("running", "healthy")
    calls.envs["gluetun"] = {
        "VPN_SERVICE_PROVIDER": "mullvad",  # arr.json says protonvpn
        "VPN_TYPE": "wireguard",
        "SERVER_COUNTRIES": "",
        "VPN_PORT_FORWARDING": "off",
        "FIREWALL_OUTBOUND_SUBNETS": "172.29.60.0/24",
        "WIREGUARD_PRIVATE_KEY": "wg-secret-value-123",
    }
    capsys.readouterr()
    assert run(vpn_installed, "vpn", "config") == 0
    out = capsys.readouterr().out
    assert "weicht ab" in out and "mullvad" in out and "arr config apply" in out
    assert "wg-secret-value-123" not in out


def test_vpn_set_changes_the_env_and_applies(vpn_installed: Path, calls: Calls) -> None:
    code = run(
        vpn_installed, "vpn", "set", "--countries", "Germany,Netherlands", "--port-forwarding", "on"
    )
    assert code == 0
    env = envfile.read(vpn_installed / ".env")
    assert env["SERVER_COUNTRIES"] == "Germany,Netherlands" and env["VPN_PORT_FORWARDING"] == "on"
    assert env["WIREGUARD_PRIVATE_KEY"] == "wg-secret-value-123"  # kept
    assert calls.compose[-1] == ("up", "-d")


def test_vpn_set_without_apply_only_writes(
    vpn_installed: Path, calls: Calls, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ARR_WIREGUARD_ADDRESSES", "10.64.222.21/32")  # Mullvad needs one too
    assert run(vpn_installed, "vpn", "set", "--provider", "mullvad", "--no-apply") == 0
    env = envfile.read(vpn_installed / ".env")
    assert env["VPN_SERVICE_PROVIDER"] == "mullvad"
    assert env["WIREGUARD_ADDRESSES"] == "10.64.222.21/32"
    assert calls.compose == []


def test_vpn_providers_lists_them_without_an_installation(
    home: Path, calls: Calls, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run(home, "vpn", "providers") == 0
    out = capsys.readouterr().out
    for word in (
        "Proton VPN",
        "Mullvad",
        "NordVPN",
        "Private Internet Access",
        "Eigene Konfiguration",
    ):
        assert word in out
    assert "WireGuard, OpenVPN" in out and "Port-Weiterleitung" in out
    assert not home.exists()


def test_vpn_provider_flag_alone_turns_the_vpn_on_and_asks_for_that_providers_login(
    home: Path, tmp_path: Path, calls: Calls, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:  # fmt: skip
    monkeypatch.setenv("ARR_WIREGUARD_KEY", "mullvad-key-test-1")
    monkeypatch.delenv("ARR_WIREGUARD_ADDRESSES", raising=False)
    assert install(home, tmp_path, "audiobooks", "--vpn-provider", "mullvad") == 1
    assert "ARR_WIREGUARD_ADDRESSES" in capsys.readouterr().err

    monkeypatch.setenv("ARR_WIREGUARD_ADDRESSES", "10.64.222.21/32")
    assert install(home, tmp_path, "audiobooks", "--vpn-provider", "Mullvad") == 0
    assert "vpn" in state(home)["packages"] and state(home)["vpn_type"] == "wireguard"
    env = envfile.read(home / ".env")
    assert env["VPN_SERVICE_PROVIDER"] == "mullvad"
    assert env["WIREGUARD_ADDRESSES"] == "10.64.222.21/32"
    text = (home / "compose.yaml").read_text()
    assert "mullvad-key-test-1" not in text and "WIREGUARD_ADDRESSES" in text


def test_install_with_a_provider_that_only_has_openvpn(
    home: Path, tmp_path: Path, calls: Calls, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ARR_VPN_USER", "p1234567")
    monkeypatch.setenv("ARR_VPN_PASSWORD", "pia-password-test-1")
    assert install(home, tmp_path, "audiobooks", "--vpn-provider", "pia") == 0
    assert state(home)["vpn_type"] == "openvpn"
    env = envfile.read(home / ".env")
    assert env["VPN_SERVICE_PROVIDER"] == "private internet access"
    assert env["OPENVPN_USER"] == "p1234567" and "WIREGUARD_PRIVATE_KEY" not in env
    text = (home / "compose.yaml").read_text()
    assert "OPENVPN_USER" in text and "pia-password-test-1" not in text


def test_install_refuses_a_vpn_type_the_provider_does_not_have(
    home: Path, tmp_path: Path, calls: Calls, capsys: pytest.CaptureFixture[str]
) -> None:
    code = install(
        home, tmp_path, "audiobooks", "--vpn-provider", "mullvad", "--vpn-type", "openvpn"
    )
    assert code == 1 and "kennt kein openvpn" in capsys.readouterr().err
    assert not (home / "arr.json").exists()


def test_install_with_an_openvpn_file_of_your_own(
    home: Path, tmp_path: Path, calls: Calls, monkeypatch: pytest.MonkeyPatch
) -> None:
    ovpn = tmp_path / "home-vpn.ovpn"
    ovpn.write_text("client\nremote vpn.example.net 1194\n", encoding="utf-8")
    code = install(
        home, tmp_path, "audiobooks", "--vpn-provider", "custom", "--vpn-type", "openvpn",
        "--vpn-ovpn", str(ovpn),
    )  # fmt: skip
    assert code == 0
    env = envfile.read(home / ".env")
    assert env["OPENVPN_CUSTOM_CONFIG"] == "/gluetun/custom.ovpn"
    copied = Path(env["CONFIG_ROOT"]) / "gluetun" / "custom.ovpn"
    assert copied.read_text() == ovpn.read_text() and stat.S_IMODE(copied.stat().st_mode) == 0o600


def test_vpn_config_shows_what_this_provider_needs(
    vpn_installed: Path, calls: Calls, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:  # fmt: skip
    monkeypatch.setenv("ARR_WIREGUARD_ADDRESSES", "10.64.222.21/32")
    assert run(vpn_installed, "vpn", "set", "--provider", "mullvad", "--no-apply") == 0
    env = envfile.read(vpn_installed / ".env")
    del env["WIREGUARD_ADDRESSES"]
    (vpn_installed / ".env").write_text(
        "".join(f"{k}={v}\n" for k, v in env.items()), encoding="utf-8"
    )
    capsys.readouterr()
    assert run(vpn_installed, "vpn", "config") == 0
    out = capsys.readouterr().out
    assert "WIREGUARD_ADDRESSES" in out and "FEHLT" in out
    assert "Port-Weiterleitung möglich" in out and "nein" in out  # not at Mullvad
    assert "mullvad-key" not in out and "wg-secret-value-123" not in out


def test_start_stops_before_gluetun_when_the_provider_has_no_such_type(
    vpn_installed: Path, calls: Calls, capsys: pytest.CaptureFixture[str]
) -> None:
    raw = state(vpn_installed)
    raw["vpn_type"] = "openvpn"
    (vpn_installed / "arr.json").write_text(json.dumps(raw), encoding="utf-8")
    env = envfile.read(vpn_installed / ".env")
    env["VPN_SERVICE_PROVIDER"] = "mullvad"
    (vpn_installed / ".env").write_text(
        "".join(f"{k}={v}\n" for k, v in env.items()), encoding="utf-8"
    )
    for args in (("start",), ("vpn", "start"), ("config", "apply")):
        assert run(vpn_installed, *args) == 1
        err = capsys.readouterr().err
        assert "Mullvad kennt kein openvpn" in err, args
    assert calls.compose == []  # nothing was started


def test_config_set_switches_port_forwarding_as_a_whole(vpn_installed: Path, calls: Calls) -> None:
    assert run(vpn_installed, "config", "set", "VPN_PORT_FORWARDING", "on") == 0
    assert envfile.read(vpn_installed / ".env")["PORT_FORWARD_ONLY"] == "on"  # Proton VPN
    assert run(vpn_installed, "config", "set", "VPN_PORT_FORWARDING", "off") == 0
    env = envfile.read(vpn_installed / ".env")
    assert "PORT_FORWARD_ONLY" not in env
    env["VPN_PORT_FORWARDING"] = "on"  # by hand
    (vpn_installed / ".env").write_text("".join(f"{k}={v}\n" for k, v in env.items()), "utf-8")
    assert run(vpn_installed, "config", "apply") == 0
    assert envfile.read(vpn_installed / ".env")["PORT_FORWARD_ONLY"] == "on"


def test_vpn_set_port_forwarding_follows_the_provider(vpn_installed: Path, calls: Calls) -> None:
    code = run(vpn_installed, "vpn", "set", "--port-forwarding", "on", "--no-apply")
    assert code == 0
    env = envfile.read(vpn_installed / ".env")
    assert env["VPN_PORT_FORWARDING"] == "on" and env["PORT_FORWARD_ONLY"] == "on"  # Proton VPN
    assert run(vpn_installed, "vpn", "set", "--port-forwarding", "off", "--no-apply") == 0
    env = envfile.read(vpn_installed / ".env")
    assert env["VPN_PORT_FORWARDING"] == "off" and "PORT_FORWARD_ONLY" not in env


def test_vpn_set_changes_what_runs_in_the_tunnel(vpn_installed: Path, calls: Calls) -> None:
    assert run(vpn_installed, "vpn", "set", "--services", "qbittorrent", "--no-apply") == 0
    assert state(vpn_installed)["vpn_services"] == ["qbittorrent"]
    text = (vpn_installed / "compose.yaml").read_text()
    assert text.count('network_mode: "service:gluetun"') == 1


def test_vpn_set_refuses_what_cannot_work(
    vpn_installed: Path, calls: Calls, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run(vpn_installed, "vpn", "set") == 1  # nothing to change
    assert "Nichts zu ändern" in capsys.readouterr().err
    assert run(vpn_installed, "vpn", "set", "--services", "gluetun") == 1
    assert "kann nicht im Tunnel laufen" in capsys.readouterr().err
    assert run(vpn_installed, "vpn", "set", "--services", "qbittorrent,caddy") == 1
    assert "Ports 80 und 443" in capsys.readouterr().err
    assert run(vpn_installed, "vpn", "set", "--services", "nonsense") == 1
    assert "gibt es nicht" in capsys.readouterr().err
    assert run(vpn_installed, "vpn", "set", "--services", "all,qbittorrent") == 1
    assert "steht allein" in capsys.readouterr().err
    assert run(vpn_installed, "vpn", "set", "--services", "") == 1
    assert calls.compose == []


# --- what goes through the VPN ------------------------------------------------------------------


def composed(home: Path) -> str:
    return (home / "compose.yaml").read_text(encoding="utf-8")


def tunnelled_in(text: str) -> List[str]:
    """The services whose block in compose.yaml says network_mode service:gluetun."""
    found = []
    for block in text.split("\n\n"):
        if 'network_mode: "service:gluetun"' in block:
            found.append(re.search(r"^  ([a-z0-9]+):$", block, re.MULTILINE).group(1))  # type: ignore[union-attr]
    return found


def test_install_can_put_everything_through_the_vpn(
    home: Path, tmp_path: Path, calls: Calls, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ARR_WIREGUARD_KEY", "wg-secret-value-123")
    code = install(
        home, tmp_path, "audiobooks,movies,audioarr,filmarr", "--vpn-provider", "protonvpn",
        "--vpn-services", "all",
    )  # fmt: skip
    assert code == 0
    assert state(home)["vpn_all"] is True and "vpn" in state(home)["packages"]
    text = composed(home)
    assert {"radarr", "jellyfin", "audioarr", "filmarr", "qbittorrent"} <= set(tunnelled_in(text))
    assert "gluetun" not in tunnelled_in(text)


def test_install_takes_a_list_for_the_vpn_and_switches_the_vpn_on(
    home: Path, tmp_path: Path, calls: Calls, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ARR_WIREGUARD_KEY", "wg-secret-value-123")
    code = install(
        home, tmp_path, "audiobooks,movies", "--vpn-provider", "protonvpn",
        "--vpn-services", "radarr, qbittorrent",
    )  # fmt: skip
    assert code == 0
    assert state(home)["vpn_all"] is False
    assert state(home)["vpn_services"] == ["radarr", "qbittorrent"]
    assert sorted(tunnelled_in(composed(home))) == ["qbittorrent", "radarr"]


def test_vpn_services_alone_asks_for_the_vpn(
    home: Path, tmp_path: Path, calls: Calls, capsys: pytest.CaptureFixture[str]
) -> None:
    # No provider and no terminal: arr cannot finish, but it has understood that the VPN is on.
    assert install(home, tmp_path, "audiobooks", "--vpn-services", "qbittorrent") == 1
    assert "VPN-Anbieter" in capsys.readouterr().err


def test_install_refuses_a_vpn_list_that_cannot_work(
    home: Path, tmp_path: Path, calls: Calls, capsys: pytest.CaptureFixture[str]
) -> None:
    assert install(home, tmp_path, "audiobooks", "--vpn", "--vpn-services", "gluetun") == 1
    assert "kann nicht im Tunnel laufen" in capsys.readouterr().err
    assert not (home / "arr.json").exists()


def test_the_vpn_default_is_still_the_downloaders(vpn_installed: Path) -> None:
    assert state(vpn_installed)["vpn_all"] is False
    assert sorted(tunnelled_in(composed(vpn_installed))) == ["mousehole", "prowlarr", "qbittorrent"]


def test_install_asks_what_goes_through_the_vpn(
    home: Path, tmp_path: Path, calls: Calls, interactive, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ARR_WIREGUARD_KEY", "wg-secret-value-123")
    monkeypatch.setenv("ARR_VPN_WIREGUARD_ADDRESSES", "10.2.0.2/32")
    asked = interactive(
        # VPN? yes. What goes through it? 2 = everything. Domain? none. Confirm. Provider.
        ["j", "2", "", "j", "mullvad", "wireguard"]
    )  # fmt: skip
    code = run(
        home, "install", "--packages", "audiobooks,movies", "--no-start",
        "--media-dir", str(tmp_path / "media"), *COMMON,
    )  # fmt: skip
    assert code == 0
    assert any("Was soll durchs VPN" in p or p.startswith("Nummer") for p in asked.prompts)
    assert state(home)["vpn_all"] is True
    assert {"radarr", "audiobookshelf"} <= set(tunnelled_in(composed(home)))


def test_install_offers_the_downloaders_first_and_a_pick_of_your_own(
    home: Path, tmp_path: Path, calls: Calls, interactive, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:  # fmt: skip
    monkeypatch.setenv("ARR_WIREGUARD_KEY", "wg-secret-value-123")
    monkeypatch.setenv("ARR_VPN_WIREGUARD_ADDRESSES", "10.2.0.2/32")
    interactive(
        # VPN? yes. 3 = choose myself, Enter = keep the preselection. Domain? none. Confirm.
        ["j", "3", "", "", "j", "mullvad", "wireguard"]
    )  # fmt: skip
    code = run(
        home, "install", "--packages", "audiobooks", "--no-start",
        "--media-dir", str(tmp_path / "media"), *COMMON,
    )  # fmt: skip
    out = capsys.readouterr().out
    assert code == 0
    assert "Die Downloader: qBittorrent, Prowlarr" in out and "(Vorschlag)" in out
    assert "[x] qBittorrent" in out and "[ ] Audiobookshelf" in out
    assert state(home)["vpn_all"] is False
    assert sorted(tunnelled_in(composed(home))) == ["prowlarr", "qbittorrent"]  # the preselection


def test_vpn_set_everything_and_back(vpn_installed: Path, calls: Calls) -> None:
    assert run(vpn_installed, "vpn", "set", "--services", "all") == 0
    assert state(vpn_installed)["vpn_all"] is True
    assert {"audiobookshelf", "prowlarr", "qbittorrent", "mousehole"} <= set(
        tunnelled_in(composed(vpn_installed))
    )
    assert run(vpn_installed, "vpn", "set", "--services", "qbittorrent") == 0
    assert state(vpn_installed)["vpn_all"] is False
    assert tunnelled_in(composed(vpn_installed)) == ["qbittorrent"]


def test_moving_services_stops_them_and_gluetun_before_the_new_start(
    vpn_installed: Path, calls: Calls
) -> None:
    """A published port moves between the service and gluetun: the old holder must be gone."""
    assert run(vpn_installed, "vpn", "set", "--services", "all") == 0
    stop, up = calls.compose[-2], calls.compose[-1]
    # Audiobookshelf moves in: it, the ones already in, and gluetun let go of their ports first.
    assert stop[0] == "stop"
    assert set(stop[1:]) == {"audiobookshelf", "qbittorrent", "prowlarr", "mousehole", "gluetun"}
    assert up == ("up", "-d")
    calls.compose.clear()
    assert run(vpn_installed, "vpn", "set", "--countries", "Germany") == 0
    assert [c[0] for c in calls.compose] == ["up"]  # nobody moved: no stop


def test_vpn_add_and_remove_one_service(vpn_installed: Path, calls: Calls) -> None:
    run(vpn_installed, "-y", "add", "movies")
    calls.compose.clear()
    assert run(vpn_installed, "vpn", "add", "radarr") == 0
    assert "radarr" in state(vpn_installed)["vpn_services"]
    assert "radarr" in tunnelled_in(composed(vpn_installed))
    assert '"7878:7878"' in composed(vpn_installed).split("\n  gluetun:\n")[1]
    stops = [c for c in calls.compose if c[0] == "stop"]
    assert stops and "radarr" in stops[0] and "qbittorrent" in stops[0] and "gluetun" in stops[0]
    assert run(vpn_installed, "vpn", "remove", "radarr", "prowlarr") == 0
    assert state(vpn_installed)["vpn_services"] == ["qbittorrent", "mousehole", "flaresolverr"]
    assert "radarr" not in tunnelled_in(composed(vpn_installed))


def test_vpn_remove_from_everything_leaves_the_rest_in(vpn_installed: Path, calls: Calls) -> None:
    run(vpn_installed, "vpn", "set", "--services", "all")
    assert run(vpn_installed, "vpn", "remove", "audiobookshelf") == 0
    data = state(vpn_installed)
    assert data["vpn_all"] is False and "audiobookshelf" not in data["vpn_services"]
    assert "qbittorrent" in data["vpn_services"] and "prowlarr" in data["vpn_services"]
    assert "audiobookshelf" not in tunnelled_in(composed(vpn_installed))


def test_adding_one_service_when_everything_is_in_keeps_everything_in(
    vpn_installed: Path, calls: Calls
) -> None:
    run(vpn_installed, "vpn", "set", "--services", "all")
    assert run(vpn_installed, "vpn", "add", "audiobookshelf") == 0
    assert state(vpn_installed)["vpn_all"] is True


def test_who_moves_has_another_address_for_the_others(
    vpn_installed: Path, calls: Calls, capsys: pytest.CaptureFixture[str]
) -> None:
    capsys.readouterr()
    moves = (
        (("add", "audiobookshelf"), "Audiobookshelf läuft jetzt im VPN."),
        (("remove", "audiobookshelf", "prowlarr"), "Prowlarr, Audiobookshelf laufen nicht mehr"),
        (("set", "--services", "all"), "Dienste im Tunnel"),
    )
    for command, said in moves:
        assert run(vpn_installed, "vpn", *command) == 0
        out = capsys.readouterr().out
        assert said in out and "arr connect --force" in out
    for command in (("add", "prowlarr"), ("set", "--countries", "Germany")):
        assert run(vpn_installed, "vpn", *command) == 0
        assert "arr connect" not in capsys.readouterr().out  # nobody moved


def test_adding_or_removing_the_vpn_says_that_the_others_moved(
    vpn_installed: Path, calls: Calls, capsys: pytest.CaptureFixture[str]
) -> None:
    for words, moved in (
        (("remove", "mam"), False),  # who is gone needs no address
        (("remove", "vpn"), True),
        (("add", "mam"), False),
        (("add", "vpn"), True),
        (("add", "flaresolverr"), False),
    ):
        capsys.readouterr()
        assert run(vpn_installed, "-y", *words) == 0, words
        assert ("arr connect --force" in capsys.readouterr().out) is moved, words


def test_vpn_add_says_what_is_wrong(
    vpn_installed: Path, calls: Calls, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run(vpn_installed, "vpn", "add") == 1
    assert "Welche Dienste" in capsys.readouterr().err
    assert run(vpn_installed, "vpn", "add", "radarr") == 1  # not installed
    assert "arr add radarr" in capsys.readouterr().err
    assert run(vpn_installed, "vpn", "add", "gluetun") == 1
    assert "kann nicht im Tunnel laufen" in capsys.readouterr().err
    assert calls.compose == []


def test_vpn_add_without_apply_only_writes(vpn_installed: Path, calls: Calls) -> None:
    assert run(vpn_installed, "vpn", "add", "audiobookshelf", "--no-apply") == 0
    assert "audiobookshelf" in tunnelled_in(composed(vpn_installed))
    assert calls.compose == []


def test_vpn_add_before_the_login_is_complete_says_what_is_missing(
    vpn_installed: Path, calls: Calls, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run(vpn_installed, "config", "unset", "WIREGUARD_PRIVATE_KEY") == 0
    capsys.readouterr()
    assert run(vpn_installed, "vpn", "add", "audiobookshelf") == 1
    assert "WIREGUARD_PRIVATE_KEY" in capsys.readouterr().err
    assert calls.compose == []
    assert "audiobookshelf" not in state(vpn_installed)["vpn_services"]


def test_a_new_service_joins_the_tunnel_when_everything_is_in(
    vpn_installed: Path, calls: Calls
) -> None:
    run(vpn_installed, "vpn", "set", "--services", "all")
    calls.compose.clear()
    assert run(vpn_installed, "-y", "add", "movies") == 0
    assert {"radarr", "jellyfin", "bazarr"} <= set(tunnelled_in(composed(vpn_installed)))


def test_removing_the_vpn_takes_the_services_out_and_forgets_everything(
    vpn_installed: Path, calls: Calls
) -> None:
    run(vpn_installed, "vpn", "set", "--services", "all")
    calls.compose.clear()
    assert run(vpn_installed, "-y", "remove", "vpn", "mam") == 0
    assert state(vpn_installed)["vpn_all"] is False
    assert "network_mode" not in composed(vpn_installed)
    # What stays lets go of the tunnel first; then gluetun and the others go, while compose.yaml
    # still knows them (docker compose refuses names it does not have), then the rest starts.
    assert calls.compose[0] == ("stop", "audiobookshelf", "prowlarr", "qbittorrent")
    assert calls.compose[1] == ("rm", "--stop", "--force", "mousehole", "gluetun")
    assert calls.compose[-1] == ("up", "-d", "--remove-orphans")


def test_removing_a_service_in_the_tunnel_leaves_the_tunnel_running(
    vpn_installed: Path, calls: Calls
) -> None:
    assert run(vpn_installed, "-y", "remove", "mam") == 0
    assert calls.compose[0] == ("rm", "--stop", "--force", "mousehole")
    # gluetun loses a published port, so it and what is left in the tunnel start again
    assert calls.compose[1][0] == "stop" and "mousehole" not in calls.compose[1]
    assert {"gluetun", "qbittorrent", "prowlarr"} <= set(calls.compose[1])
    assert calls.compose[-1] == ("up", "-d", "--remove-orphans")
    assert tunnelled_in(composed(vpn_installed)) == ["prowlarr", "qbittorrent"]


@pytest.mark.parametrize(
    "words",
    [("remove", "vpn"), ("vpn", "remove", "qbittorrent"), ("vpn", "set", "--services", "prowlarr")],
    ids=["arr remove vpn", "arr vpn remove", "arr vpn set --services"],
)
def test_torrents_leave_the_vpn_only_after_a_yes(
    vpn_installed: Path, calls: Calls, interactive, words: Tuple[str, ...],
    capsys: pytest.CaptureFixture[str],
) -> None:  # fmt: skip
    """Outside of the tunnel qBittorrent goes on with the real address: say it and ask."""
    before = (state(vpn_installed), composed(vpn_installed))
    asked = interactive([""])  # Enter is no
    assert run(vpn_installed, *words) == 1
    text = "".join(capsys.readouterr())
    assert "deiner eigenen IP-Adresse" in text and "Abgebrochen" in text
    assert asked.prompts == ["Wirklich ohne VPN? [j/N]: "]
    assert (state(vpn_installed), composed(vpn_installed)) == before and calls.compose == []
    interactive(["j"])
    assert run(vpn_installed, *words) == 0
    assert "qbittorrent" not in tunnelled_in(composed(vpn_installed))


def test_a_service_without_torrents_leaves_the_vpn_without_a_question(
    vpn_installed: Path, calls: Calls, interactive
) -> None:
    asked = interactive([])
    assert run(vpn_installed, "vpn", "remove", "prowlarr") == 0
    assert asked.prompts == []


def test_adding_the_vpn_asks_what_goes_through_it(
    home: Path, tmp_path: Path, calls: Calls, interactive, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ARR_WIREGUARD_KEY", "wg-secret-value-123")
    monkeypatch.setenv("ARR_VPN_PROVIDER", "mullvad")
    monkeypatch.setenv("ARR_VPN_WIREGUARD_ADDRESSES", "10.2.0.2/32")
    install(home, tmp_path, "audiobooks")
    asked = interactive(["2", "wireguard"])
    assert run(home, "add", "vpn") == 0
    assert any(prompt.startswith("Nummer") for prompt in asked.prompts)
    assert state(home)["vpn_all"] is True
    assert "audiobookshelf" in tunnelled_in(composed(home))


def test_caddy_reaches_a_service_in_the_tunnel_on_the_tunnel_port(
    home: Path, tmp_path: Path, calls: Calls, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ARR_WIREGUARD_KEY", "wg-secret-value-123")
    monkeypatch.setenv("ARR_VPN_WIREGUARD_ADDRESSES", "10.2.0.2/32")
    calls.set_up["jellyfin"] = True
    install(
        home, tmp_path, "movies,movies4k,audiobooks", "--domain", "media.example.com",
        "--vpn-provider", "mullvad", "--vpn-services", "all",
    )  # fmt: skip
    assert run(home, "-y", "proxy", "add", "radarr4k") == 0
    text = (home / "config" / "caddy" / "etc" / "Caddyfile").read_text(encoding="utf-8")
    assert "reverse_proxy gluetun:7879" in text  # not gluetun:7878, that is Radarr
    assert "reverse_proxy gluetun:8096" in text  # Jellyfin


def test_vpn_config_names_everything_when_everything_is_in(
    vpn_installed: Path, calls: Calls, capsys: pytest.CaptureFixture[str]
) -> None:
    run(vpn_installed, "vpn", "set", "--services", "all")
    capsys.readouterr()
    assert run(vpn_installed, "config") == 0
    assert "alles, was es kann" in capsys.readouterr().out
    assert run(vpn_installed, "vpn", "config") == 0
    assert "alles, was es kann" in capsys.readouterr().out


def test_vpn_check_does_not_blame_an_image_without_curl_or_wget(
    vpn_installed: Path, calls: Calls, capsys: pytest.CaptureFixture[str]
) -> None:
    for name in ("gluetun", "qbittorrent", "prowlarr", "mousehole"):
        calls.states[name] = ("running", "")
    calls.ips.update({"gluetun": "198.51.100.7", "qbittorrent": "198.51.100.7"})
    assert run(vpn_installed, "vpn", "check") == 0  # Prowlarr and Mousehole cannot be asked
    assert "weder curl noch wget" in capsys.readouterr().out
    calls.ips["gluetun"] = ""  # but if gluetun itself has no way out, that is a problem
    assert run(vpn_installed, "vpn", "check") == 1


# --- mousehole ---------------------------------------------------------------------------------


def test_the_mam_package_installs_mousehole_with_a_password_and_hosts(
    home: Path, tmp_path: Path, calls: Calls, capsys: pytest.CaptureFixture[str]
) -> None:
    assert install(home, tmp_path, "audiobooks,mam") == 0
    env = envfile.read(home / ".env")
    assert len(env["MOUSEHOLE_AUTH_PASSWORD"]) >= 20
    assert "localhost" in env["MOUSEHOLE_ALLOWED_HOSTS"].split(",")
    assert env["MOUSEHOLE_AUTH_PASSWORD"] not in (home / "compose.yaml").read_text()
    assert (home / "config" / "mousehole").is_dir()
    capsys.readouterr()
    assert run(home, "credentials") == 0
    assert env["MOUSEHOLE_AUTH_PASSWORD"] in capsys.readouterr().out


def test_mam_without_audiobooks_is_refused(
    home: Path, tmp_path: Path, calls: Calls, capsys: pytest.CaptureFixture[str]
) -> None:
    assert install(home, tmp_path, "movies,mam") == 1
    assert "braucht" in capsys.readouterr().err


def test_adding_mam_puts_mousehole_into_an_existing_tunnel(
    vpn_installed: Path, calls: Calls
) -> None:
    run(vpn_installed, "-y", "remove", "mam")
    data = state(vpn_installed)
    data["vpn_services"] = ["qbittorrent", "prowlarr"]  # an older arr.json
    (vpn_installed / "arr.json").write_text(json.dumps(data), encoding="utf-8")
    assert run(vpn_installed, "-y", "add", "mam") == 0
    assert "mousehole" in state(vpn_installed)["vpn_services"]
    assert 'network_mode: "service:gluetun"' in (vpn_installed / "compose.yaml").read_text()


# --- own services ------------------------------------------------------------------------------


def test_custom_list_example_and_edit(
    installed: Path, calls: Calls, capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    capsys.readouterr()
    assert run(installed, "custom") == 0
    assert "Keine eigenen Dienste" in capsys.readouterr().out
    assert run(installed, "custom", "example") == 0
    assert "einfach" in capsys.readouterr().out
    assert run(installed, "custom", "example", "einfach") == 0
    assert "image:" in capsys.readouterr().out  # a snippet to paste
    assert run(installed, "custom", "example", "nope") == 1

    (installed / "compose.custom.yaml").write_text(
        'name: arr\nservices:\n  whoami:\n    image: "traefik/whoami"\n', encoding="utf-8"
    )
    monkeypatch.setenv("EDITOR", "true")  # an "editor" that changes nothing
    assert run(installed, "custom", "edit") == 0
    capsys.readouterr()
    assert run(installed, "custom") == 0
    assert re.search(r"whoami +nicht angelegt", capsys.readouterr().out)
    calls.states["whoami"] = ("running", "")  # its container is called arr-whoami-1
    assert run(installed, "custom") == 0
    assert re.search(r"whoami +läuft", capsys.readouterr().out)


def test_custom_edit_reports_what_docker_compose_refuses(
    installed: Path, calls: Calls, capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    monkeypatch.setenv("EDITOR", "true")
    monkeypatch.setattr(Docker, "validate", lambda self: "services.x must be a mapping")
    assert run(installed, "custom", "edit") == 1
    assert "must be a mapping" in capsys.readouterr().err


def test_arr_commands_work_on_own_services(installed: Path, calls: Calls) -> None:
    (installed / "compose.custom.yaml").write_text(
        'name: arr\nservices:\n  whoami:\n    image: "traefik/whoami"\n', encoding="utf-8"
    )
    assert run(installed, "start", "whoami") == 0
    assert any("whoami" in call for call in calls.compose)
    assert run(installed, "-y", "add", "whoami") == 1  # it is yours, arr does not manage it


# --- the questions of arr install --------------------------------------------------------------


def test_install_asks_for_the_folders_and_suggests_best_practice(
    tmp_path: Path, calls: Calls, interactive, capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    arr_dir, media = tmp_path / "chosen-arr", tmp_path / "chosen-media"
    asked = interactive(
        ["n", str(arr_dir), "n", str(media), "", "j"]
    )  # VPN? arr. NAS? Media. Domain? Confirm.
    code = main(["install", "--packages", "audiobooks,audioarr", "--no-start", *COMMON])
    assert code == 0
    out = capsys.readouterr().out
    assert "/opt/arr" in " ".join(asked.prompts) and "/srv/media" in " ".join(asked.prompts)
    assert "Hardlinks" in out and "Frei auf dem Laufwerk" in out
    assert "Das wird eingerichtet" in out
    assert envfile.read(arr_dir / ".env")["MEDIA_ROOT"] == str(media.resolve())
    assert (media / "books").is_dir() and (arr_dir / "config" / "audioarr").is_dir()
    # arr remembers the folder, so the next commands find it without --home.
    assert Home.locate("").path == arr_dir
    assert main(["config"]) == 0


def test_install_warns_about_little_room(
    tmp_path: Path, calls: Calls, interactive, capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    monkeypatch.setattr("arrcli.commands._free_space", lambda path: 2 * 1000**3)
    interactive(["n", str(tmp_path / "a"), "n", str(tmp_path / "m"), "", "j"])
    assert main(["install", "--packages", "audiobooks,audioarr", "--no-start", *COMMON]) == 0
    out = capsys.readouterr().out
    assert out.count("Das ist wenig") == 2 and "2.0 GB" in out


def test_install_can_be_cancelled_at_the_summary(tmp_path: Path, calls: Calls, interactive) -> None:
    interactive(["n", str(tmp_path / "a"), "n", str(tmp_path / "m"), "", "n"])
    assert main(["install", "--packages", "audiobooks,audioarr", "--no-start", *COMMON]) == 1
    assert not (tmp_path / "a" / "arr.json").exists()
    assert not Home.pointer_file().exists()


def test_install_rejects_a_relative_folder(
    tmp_path: Path, calls: Calls, interactive, capsys: pytest.CaptureFixture[str]
) -> None:
    interactive(["n", "relative/path"])
    assert main(["install", "--packages", "audiobooks,audioarr", "--no-start", *COMMON]) == 1
    assert "vollständigen Pfad" in capsys.readouterr().err


def test_install_with_a_given_home_does_not_ask_for_it(
    home: Path, tmp_path: Path, calls: Calls, interactive
) -> None:
    asked = interactive(["n", "n", str(tmp_path / "media"), "", "j"])  # VPN? NAS? Media. Domain?
    code = run(home, "install", "--packages", "audiobooks,audioarr", "--no-start", *COMMON)
    assert code == 0
    assert not any("Ordner für arr" in prompt for prompt in asked.prompts)
    assert (home / "arr.json").exists()


def test_install_without_a_media_dir_suggests_srv_media(tmp_path: Path) -> None:
    ctx = Context(Home(tmp_path / "arr"), Console(assume_yes=True), Docker(Home(tmp_path / "arr")))
    _, media = _choose_folders(ctx, argparse.Namespace(home=str(tmp_path), media_dir=None))
    assert media == Path("/srv/media")


# --- AudioARR and Filmarr come from ghcr.io, without a login --------------------------------------


@pytest.fixture
def refused(calls: Calls, monkeypatch: pytest.MonkeyPatch) -> List[str]:
    """ghcr.io refuses every image it is asked about; the list says which ones were asked."""
    asked: List[str] = []

    def pull_denied(self: Docker, image: str) -> bool:
        asked.append(image)
        return True

    monkeypatch.setattr(Docker, "pull_denied", pull_denied)
    monkeypatch.setattr("arrcli.commands._ports_in_use", lambda ports: [])
    return asked


def start_install(home: Path, tmp_path: Path) -> int:
    return run(
        home, "install", "--packages", "audiobooks,audioarr", "--no-connect",
        "--media-dir", str(tmp_path / "media"), *COMMON,
    )  # fmt: skip


def test_install_asks_for_no_login(
    home: Path, tmp_path: Path, calls: Calls, interactive, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("arrcli.commands._ports_in_use", lambda ports: [])
    asked = interactive(["n", "", "j"])  # VPN? Domain? Confirm.
    code = run(home, "install", "--packages", "audiobooks,audioarr", "--no-connect",
               "--media-dir", str(tmp_path / "media"), *COMMON)  # fmt: skip
    assert code == 0
    assert not any("GitHub" in prompt for prompt in asked.prompts + asked.secret_prompts)
    assert any(c[0] == "up" for c in calls.compose)


def test_a_refused_image_says_what_helps(
    home: Path, tmp_path: Path, calls: Calls, refused: List[str],
    capsys: pytest.CaptureFixture[str],
) -> None:  # fmt: skip
    assert start_install(home, tmp_path) == 1
    err = capsys.readouterr().err
    assert refused == [f"ghcr.io/opa3/audioarr:{versions.FALLBACK['audioarr']}"]
    assert "docker logout ghcr.io" in err and "docker login ghcr.io" in err
    assert not any(c[0] in ("pull", "up") for c in calls.compose)


def test_add_only_checks_the_images_it_fetches(
    home: Path, tmp_path: Path, calls: Calls, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:  # fmt: skip
    monkeypatch.setattr("arrcli.commands._ports_in_use", lambda ports: [])
    assert start_install(home, tmp_path) == 0
    monkeypatch.setattr(Docker, "pull_denied", lambda self, image: True)
    assert run(home, "add", "usenet") == 0, capsys.readouterr()
    assert run(home, "-y", "update") == 1  # update fetches everything
    assert "docker logout ghcr.io" in capsys.readouterr().err


# --- arr itself --------------------------------------------------------------------------------


def test_self_update_logs_in_to_github_through_the_environment(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    checkout = tmp_path / "checkout"  # a checkout of arr, wherever the tests run from
    (checkout / ".git").mkdir(parents=True)
    (checkout / "src" / "arrcli").mkdir(parents=True)
    monkeypatch.setattr(
        "arrcli.commands.__file__", str(checkout / "src" / "arrcli" / "commands.py")
    )
    seen: Dict[str, Any] = {}

    def fake_run(command: List[str], **kwargs: Any) -> Any:
        seen["command"], seen["env"] = command, kwargs.get("env", {})
        return type("Done", (), {"returncode": 0})()

    monkeypatch.setattr("arrcli.commands.subprocess.run", fake_run)
    for name in [n for n in os.environ if n.startswith("GIT_CONFIG_")]:
        monkeypatch.delenv(name)
    monkeypatch.setenv("GITHUB_TOKEN", "fake-token-4")
    assert run(home, "self-update") == 0
    assert all("fake-token-4" not in part for part in seen["command"])
    header = seen["env"]["GIT_CONFIG_VALUE_0"]
    assert base64.b64decode(header.rsplit(" ", 1)[1]).decode() == "x-access-token:fake-token-4"
    assert seen["env"]["GIT_CONFIG_KEY_0"] == "http.https://github.com/.extraheader"
    assert seen["env"]["GIT_CONFIG_COUNT"] == "1"

    # Settings git already gets through GIT_CONFIG_COUNT stay where they are.
    monkeypatch.setenv("GIT_CONFIG_COUNT", "2")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", "a.b")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_1", "c.d")
    monkeypatch.setenv("GIT_CONFIG_VALUE_1", "2")
    assert run(home, "self-update") == 0
    assert seen["env"]["GIT_CONFIG_COUNT"] == "3"
    assert seen["env"]["GIT_CONFIG_KEY_0"] == "a.b" and seen["env"]["GIT_CONFIG_VALUE_1"] == "2"
    assert seen["env"]["GIT_CONFIG_KEY_2"] == "http.https://github.com/.extraheader"

    monkeypatch.delenv("GITHUB_TOKEN")
    assert run(home, "self-update") == 0
    assert "GIT_CONFIG_KEY_2" not in seen["env"] and seen["env"]["GIT_CONFIG_COUNT"] == "2"


# --- without AudioARR and Filmarr ----------------------------------------------------------------


def test_packages_without_the_apps_do_not_touch_their_images(
    home: Path, tmp_path: Path, refused: List[str], capsys: pytest.CaptureFixture[str]
) -> None:
    code = run(
        home, "install", "--packages", "audiobooks,movies,series,requests,usenet", "--no-connect",
        "--media-dir", str(tmp_path / "media"), *COMMON,
    )  # fmt: skip
    assert code == 0, capsys.readouterr()
    assert refused == []
    text = (home / "compose.yaml").read_text()
    assert "ghcr.io/opa3" not in text and "audioarr" not in text and "filmarr" not in text
    assert "AUDIOARR_VERSION" not in text


def test_connect_with_nothing_that_belongs_together_says_there_is_nothing_to_do(
    home: Path, tmp_path: Path, calls: Calls, capsys: pytest.CaptureFixture[str]
) -> None:
    assert install(home, tmp_path, "watchtower") == 0
    capsys.readouterr()
    assert run(home, "connect") == 0
    assert "nichts zu verbinden" in capsys.readouterr().out


# --- domain and reverse proxy ---------------------------------------------------------------------

PROXY_PACKAGES = "audiobooks,movies,requests,audioarr,filmarr,mam"


def caddyfile(home: Path) -> str:
    return (home / "config" / "caddy" / "etc" / "Caddyfile").read_text(encoding="utf-8")


def reloaded(calls: Calls) -> bool:
    return any(c[:5] == ("exec", "-T", "caddy", "caddy", "reload") for c in calls.compose)


def test_install_without_a_domain_sets_up_no_proxy(
    home: Path, tmp_path: Path, calls: Calls
) -> None:
    assert install(home, tmp_path) == 0
    assert "proxy" not in state(home)["packages"] and state(home)["proxy_external"] is False
    assert "ARR_DOMAIN" not in envfile.read(home / ".env")
    assert "caddy" not in (home / "compose.yaml").read_text()
    assert not (home / "config" / "caddy").exists()


def test_install_with_a_domain_sets_up_caddy(
    home: Path, tmp_path: Path, calls: Calls, capsys: pytest.CaptureFixture[str]
) -> None:
    code = install(
        home, tmp_path, PROXY_PACKAGES, "--domain", "https://Media.Example.com/",
        "--proxy-email", "me@example.com",
    )  # fmt: skip
    assert code == 0
    assert "proxy" in state(home)["packages"]
    env = envfile.read(home / ".env")
    assert env["ARR_DOMAIN"] == "media.example.com" and env["ARR_PROXY_EMAIL"] == "me@example.com"
    text = caddyfile(home)
    assert "email me@example.com" in text
    for name in ("jellyfin", "seerr", "audiobookshelf", "audioarr", "filmarr"):
        assert f"{name}.media.example.com {{" in text
    assert "radarr" not in text and "mousehole" not in text
    assert "\n  caddy:\n" in (home / "compose.yaml").read_text()
    for folder in ("etc/custom", "data", "state"):
        assert (home / "config" / "caddy" / folder).is_dir()
    capsys.readouterr()
    assert run(home, "urls") == 0
    out = capsys.readouterr().out
    assert "https://jellyfin.media.example.com" in out and "http://" in out  # names and addresses
    assert run(home, "config") == 0
    assert "Domain:      media.example.com  (Proxy: Caddy von arr" in capsys.readouterr().out


def test_install_with_an_own_proxy_writes_no_caddy(
    home: Path, tmp_path: Path, calls: Calls, capsys: pytest.CaptureFixture[str]
) -> None:
    code = install(
        home, tmp_path, PROXY_PACKAGES, "--domain", "media.example.com", "--proxy", "external"
    )
    assert code == 0
    assert state(home)["proxy_external"] is True and "proxy" not in state(home)["packages"]
    assert "\n  caddy:\n" not in (home / "compose.yaml").read_text()
    assert not (home / "config" / "caddy").exists()
    capsys.readouterr()
    assert run(home, "proxy", "snippet", "nginx") == 0
    out = capsys.readouterr().out
    assert (
        "server_name jellyfin.media.example.com;" in out
        and "proxy_pass http://127.0.0.1:8096;" in out
    )


def test_install_with_proxy_none_only_remembers_the_domain(
    home: Path, tmp_path: Path, calls: Calls
) -> None:
    assert (
        install(home, tmp_path, "audiobooks", "--domain", "media.example.com", "--proxy", "none")
        == 0
    )
    assert envfile.read(home / ".env")["ARR_DOMAIN"] == "media.example.com"
    assert "proxy" not in state(home)["packages"] and state(home)["proxy_external"] is False


def test_a_domain_without_the_word_proxy_means_caddy(
    home: Path, tmp_path: Path, calls: Calls, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ARR_DOMAIN", "media.example.com")
    assert install(home, tmp_path, "audiobooks") == 0
    assert "proxy" in state(home)["packages"]


def test_the_proxy_can_come_from_the_environment(
    home: Path, tmp_path: Path, calls: Calls, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ARR_DOMAIN", "media.example.com")
    monkeypatch.setenv("ARR_PROXY", "external")
    monkeypatch.setenv("ARR_PROXY_TLS", "internal")
    assert install(home, tmp_path, "audiobooks") == 0
    assert state(home)["proxy_external"] is True


def test_install_proxy_without_a_domain_says_what_is_missing(
    home: Path, tmp_path: Path, calls: Calls, capsys: pytest.CaptureFixture[str]
) -> None:
    assert install(home, tmp_path, "audiobooks", "--proxy", "caddy") == 1
    assert "braucht eine Domain" in capsys.readouterr().err
    assert not (home / "arr.json").exists()


@pytest.mark.parametrize(
    ("domain", "word"),
    [("203.0.113.5", "IP-Adresse"), ("media.example.com:8443", "Port"), ("localhost", "gültiger")],
)
def test_install_refuses_a_domain_that_cannot_get_a_certificate(
    home: Path,
    tmp_path: Path,
    calls: Calls,
    capsys: pytest.CaptureFixture[str],
    domain: str,
    word: str,
) -> None:
    assert install(home, tmp_path, "audiobooks", "--domain", domain) == 1
    assert word in capsys.readouterr().err
    assert not (home / "arr.json").exists()


def test_install_with_caddy_stops_when_80_and_443_are_taken(
    home: Path, tmp_path: Path, calls: Calls, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:  # fmt: skip
    monkeypatch.setattr(
        "arrcli.commands._ports_in_use", lambda ports: [p for p in ports if p in (80, 443)]
    )
    code = run(
        home, "-y", "install", "--packages", "audiobooks", "--domain", "media.example.com",
        "--media-dir", str(tmp_path / "media"), *COMMON,
    )  # fmt: skip
    err = capsys.readouterr().err
    assert code == 1 and "80, 443" in err and "--mode external" in err
    assert calls.compose == []


def test_install_with_caddy_checks_the_ports_of_caddy(
    home: Path, tmp_path: Path, calls: Calls, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: List[List[int]] = []
    monkeypatch.setattr("arrcli.commands._ports_in_use", lambda ports: asked.append(ports) or [])
    code = run(
        home, "-y", "install", "--packages", "audiobooks", "--domain", "media.example.com",
        "--no-connect", "--media-dir", str(tmp_path / "media"), *COMMON,
    )  # fmt: skip
    assert code == 0 and {80, 443} <= set(asked[-1])


def test_install_asks_for_domain_proxy_certificates_and_services(
    home: Path, tmp_path: Path, calls: Calls, interactive, capsys: pytest.CaptureFixture[str]
) -> None:
    asked = interactive(["n", "https://Media.Example.com/start", "", "", "me@example.com", "", "j"])
    code = run(home, "install", "--packages", "audiobooks,movies,requests", "--no-start",
               "--media-dir", str(tmp_path / "media"), *COMMON)  # fmt: skip
    assert code == 0
    joined = " | ".join(asked.prompts)
    for question in (
        "Domain (Enter: keine)",
        "Nummer",
        "Zertifikate",
        "E-Mail-Adresse",
        "So anbieten?",
    ):
        assert question in joined
    env = envfile.read(home / ".env")
    assert env["ARR_DOMAIN"] == "media.example.com" and env["ARR_PROXY_EMAIL"] == "me@example.com"
    assert "ARR_PROXY_TLS" not in env or env["ARR_PROXY_TLS"] == "auto"
    assert set(state(home)["proxy_services"]) == {"jellyfin", "audiobookshelf", "seerr"}
    assert "Domain:      media.example.com  (Proxy: Caddy von arr)" in capsys.readouterr().out


def test_install_suggests_an_own_proxy_when_80_and_443_are_in_use(
    home: Path, tmp_path: Path, calls: Calls, interactive, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:  # fmt: skip
    # The mode and the address: Enter = the suggestion.
    asked = interactive(["n", "media.example.com", "", "", "", "j"])
    monkeypatch.setattr("arrcli.commands._ports_in_use", lambda ports: [80, 443])
    code = run(home, "install", "--packages", "audiobooks", "--no-start",
               "--media-dir", str(tmp_path / "media"), *COMMON)  # fmt: skip
    assert code == 0
    assert state(home)["proxy_external"] is True and "proxy" not in state(home)["packages"]
    assert "schon belegt" in capsys.readouterr().out
    assert envfile.read(home / ".env")["ARR_PROXY_IP"] == "127.0.0.1"  # it runs on this server
    assert not any("Zertifikate" in prompt for prompt in asked.prompts)  # Caddy's own question


def test_install_asks_again_after_a_domain_that_does_not_work(
    home: Path, tmp_path: Path, calls: Calls, interactive, capsys: pytest.CaptureFixture[str]
) -> None:
    interactive(["n", "203.0.113.5", "media.example.com", "3", "j"])  # mode 3: no proxy
    code = run(home, "install", "--packages", "audiobooks", "--no-start",
               "--media-dir", str(tmp_path / "media"), *COMMON)  # fmt: skip
    assert code == 0
    assert "IP-Adresse" in capsys.readouterr().out
    assert envfile.read(home / ".env")["ARR_DOMAIN"] == "media.example.com"
    assert "proxy" not in state(home)["packages"]


def test_install_lets_you_pick_the_offered_services(
    home: Path, tmp_path: Path, calls: Calls, interactive
) -> None:
    interactive(["n", "media.example.com", "1", "internal", "n", "jellyfin", "j"])
    code = run(home, "install", "--packages", "audiobooks,movies", "--no-start",
               "--media-dir", str(tmp_path / "media"), *COMMON)  # fmt: skip
    assert code == 0
    assert state(home)["proxy_services"] == ["jellyfin"]
    text = caddyfile(home)
    assert "jellyfin.media.example.com" in text and "audiobookshelf" not in text
    assert "local_certs" in text and envfile.read(home / ".env")["ARR_PROXY_TLS"] == "internal"


def believed(home: Path) -> Optional[str]:
    """The addresses AudioARR and Filmarr believe, as ``.env`` hands them over."""
    text = (home / "compose.yaml").read_text(encoding="utf-8")
    assert text.count('FORWARDED_ALLOW_IPS: "${ARR_PROXY_TRUSTED:-127.0.0.1}"') == 2
    return envfile.read(home / ".env").get("ARR_PROXY_TRUSTED")


def test_install_without_a_proxy_lets_the_apps_believe_nobody(
    home: Path, tmp_path: Path, calls: Calls
) -> None:
    assert install(home, tmp_path) == 0
    assert believed(home) is None


def test_install_with_a_proxy_at_an_address_needs_no_domain(
    home: Path, tmp_path: Path, calls: Calls, capsys: pytest.CaptureFixture[str]
) -> None:
    packages = "audiobooks,movies,audioarr,filmarr"
    assert install(home, tmp_path, packages, "--proxy-ip", "192.168.1.5") == 0
    assert state(home)["proxy_external"] is True and "ARR_DOMAIN" not in envfile.read(home / ".env")
    assert believed(home) == "192.168.1.5"
    assert "Proxy:       ein eigener Proxy, 192.168.1.5" in capsys.readouterr().out
    assert run(home, "proxy") == 0
    out = capsys.readouterr().out
    assert "glauben als Proxy nur: 192.168.1.5" in out and "Ohne Domain nennt arr keine" in out
    assert "„Bekannte Proxys“ 192.168.1.5 eintragen" in out


def test_the_address_of_the_proxy_can_come_from_the_environment(
    home: Path, tmp_path: Path, calls: Calls, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ARR_PROXY_IP", "192.168.1.5")
    assert install(home, tmp_path) == 0
    assert believed(home) == "192.168.1.5"


def test_install_refuses_an_address_for_a_proxy_that_has_none(
    home: Path, tmp_path: Path, calls: Calls, capsys: pytest.CaptureFixture[str]
) -> None:
    more = ["--domain", "media.example.com", "--proxy", "caddy", "--proxy-ip", "192.168.1.5"]
    assert install(home, tmp_path, "audiobooks", *more) == 1
    assert "nur ein eigener Proxy" in capsys.readouterr().err
    assert install(home, tmp_path, "audiobooks", "--proxy-ip", "proxy.example.com") == 1
    assert "keine IPv4-Adresse" in capsys.readouterr().err
    assert not (home / "arr.json").exists()


@pytest.fixture
def proxied(home: Path, tmp_path: Path, calls: Calls) -> Path:
    assert install(home, tmp_path, PROXY_PACKAGES, "--domain", "media.example.com") == 0
    calls.compose.clear()
    return home


def test_proxy_status_shows_the_names_and_what_is_left_out(
    proxied: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    capsys.readouterr()
    assert run(proxied, "proxy") == 0
    out = capsys.readouterr().out
    assert "https://jellyfin.media.example.com" in out and "Caddy von arr" in out
    assert "Nicht angeboten" in out and "radarr" in out and "DNS" in out


def test_proxy_status_without_a_proxy_says_how_to_start(
    home: Path, tmp_path: Path, calls: Calls, capsys: pytest.CaptureFixture[str]
) -> None:
    install(home, tmp_path)
    capsys.readouterr()
    assert run(home, "proxy") == 0
    assert "arr proxy set --domain" in capsys.readouterr().out


def test_proxy_add_refuses_an_admin_tool_without_a_yes(
    proxied: Path, calls: Calls, capsys: pytest.CaptureFixture[str]
) -> None:
    before = caddyfile(proxied)
    assert run(proxied, "proxy", "add", "radarr") == 1
    out = capsys.readouterr().out
    assert "Verwaltungswerkzeug" in out and "Abgebrochen" in out
    assert caddyfile(proxied) == before and calls.compose == []


def test_proxy_add_offers_an_admin_tool_on_request(
    proxied: Path, calls: Calls, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run(proxied, "-y", "proxy", "add", "radarr", "--host", "radarr=filme.example.org") == 0
    assert "reverse_proxy radarr:7878" in caddyfile(proxied)
    assert "filme.example.org {" in caddyfile(proxied)
    assert ("up", "-d") in calls.compose and reloaded(calls)
    assert state(proxied)["proxy_hosts"] == {"radarr": "filme.example.org"}
    capsys.readouterr()
    assert run(proxied, "proxy") == 0
    assert "Authentication Required" in capsys.readouterr().out


def test_proxy_add_mousehole_lets_it_answer_to_its_name(proxied: Path, calls: Calls) -> None:
    assert run(proxied, "-y", "proxy", "add", "mousehole") == 0
    hosts = envfile.read(proxied / ".env")["MOUSEHOLE_ALLOWED_HOSTS"].split(",")
    assert "mousehole.media.example.com" in hosts and "localhost" in hosts


def test_proxy_add_unknown_or_not_installed(proxied: Path, calls: Calls, capsys) -> None:
    assert run(proxied, "-y", "proxy", "add", "sonarr") == 1
    assert "nicht installiert" in capsys.readouterr().err
    assert run(proxied, "-y", "proxy", "add", "searxng") == 1
    assert run(proxied, "-y", "proxy", "add") == 1
    assert calls.compose == []


def test_proxy_remove_takes_a_service_off(proxied: Path, calls: Calls) -> None:
    assert run(proxied, "proxy", "remove", "jellyfin") == 0
    assert "jellyfin" not in caddyfile(proxied) and "seerr.media.example.com" in caddyfile(proxied)
    assert "jellyfin" not in state(proxied)["proxy_services"] and reloaded(calls)
    calls.compose.clear()
    assert run(proxied, "proxy", "remove", "jellyfin") == 0  # nothing to do the second time
    assert calls.compose == []


def test_proxy_set_changes_domain_certificates_and_email(proxied: Path, calls: Calls) -> None:
    code = run(
        proxied, "proxy", "set", "--domain", "https://Kino.Example.org/", "--tls", "internal",
        "--email", "me@example.org",
    )  # fmt: skip
    assert code == 0
    env = envfile.read(proxied / ".env")
    assert env["ARR_DOMAIN"] == "kino.example.org" and env["ARR_PROXY_TLS"] == "internal"
    text = caddyfile(proxied)
    assert "jellyfin.kino.example.org {" in text and "local_certs" in text
    assert "jellyfin.media.example.com" not in text
    assert ("up", "-d") in calls.compose and reloaded(calls)


def test_proxy_set_can_leave_the_applying_to_later(proxied: Path, calls: Calls, capsys) -> None:
    assert run(proxied, "proxy", "set", "--tls", "off", "--no-apply") == 0
    assert "http://jellyfin.media.example.com {" in caddyfile(proxied)
    assert calls.compose == [] and "arr config apply" in capsys.readouterr().out


def test_proxy_set_without_an_option_says_what_is_possible(
    proxied: Path, calls: Calls, capsys
) -> None:
    assert run(proxied, "proxy", "set") == 1
    assert "--domain" in capsys.readouterr().err


def test_proxy_set_refuses_a_bad_email_and_a_bad_host(proxied: Path, calls: Calls, capsys) -> None:
    assert run(proxied, "proxy", "set", "--email", "nope") == 1
    assert run(proxied, "proxy", "set", "--host", "jellyfin") == 1
    assert run(proxied, "proxy", "set", "--host", "sonarr=kino.example.org") == 1  # not installed
    assert calls.compose == []


def test_proxy_set_mode_none_removes_caddy_after_a_yes(proxied: Path, calls: Calls) -> None:
    assert run(proxied, "proxy", "set", "--mode", "none") == 1  # no yes, no change
    assert "proxy" in state(proxied)["packages"]
    assert run(proxied, "-y", "proxy", "set", "--mode", "none") == 0
    assert "proxy" not in state(proxied)["packages"]
    assert "\n  caddy:\n" not in (proxied / "compose.yaml").read_text()
    assert ("up", "-d", "--remove-orphans") in calls.compose
    assert not reloaded(calls)


def test_proxy_set_mode_external_after_caddy(proxied: Path, calls: Calls) -> None:
    assert run(proxied, "-y", "proxy", "set", "--mode", "external") == 0
    assert state(proxied)["proxy_external"] is True and "proxy" not in state(proxied)["packages"]
    assert "jellyfin" in state(proxied)["proxy_services"]


def test_the_apps_believe_exactly_the_chosen_proxy(proxied: Path, calls: Calls) -> None:
    assert believed(proxied) == "172.29.60.254"  # Caddy, whose address is fixed
    assert run(proxied, "-y", "proxy", "set", "--mode", "external", "--ip", "192.168.1.5") == 0
    assert believed(proxied) == "192.168.1.5"
    assert "ARR_CADDY_IP" not in envfile.read(proxied / ".env")
    assert run(proxied, "proxy", "set", "--ip", "127.0.0.1") == 0
    assert believed(proxied) == "172.29.60.1"  # the server, as the containers see it
    assert run(proxied, "proxy", "set", "--ip", "") == 0
    assert believed(proxied) is None
    assert run(proxied, "proxy", "set", "--mode", "none") == 0
    assert state(proxied)["proxy_external"] is False


def test_proxy_set_ip_alone_means_an_own_proxy(home: Path, tmp_path: Path, calls: Calls) -> None:
    install(home, tmp_path)
    assert run(home, "proxy", "set", "--ip", "192.168.1.5, 192.168.1.6") == 0
    assert state(home)["proxy_external"] is True
    assert believed(home) == "192.168.1.5,192.168.1.6"
    assert ("up", "-d") in calls.compose


def test_proxy_set_ip_does_not_replace_caddy_by_the_way(
    proxied: Path, calls: Calls, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run(proxied, "proxy", "set", "--ip", "192.168.1.5") == 1
    assert "--mode external --ip 192.168.1.5" in capsys.readouterr().err
    assert believed(proxied) == "172.29.60.254" and calls.compose == []


def test_an_own_proxy_needs_its_address_or_a_domain(
    home: Path, tmp_path: Path, calls: Calls, capsys: pytest.CaptureFixture[str]
) -> None:
    install(home, tmp_path)
    assert run(home, "proxy", "set", "--mode", "external") == 1
    assert "--ip 192.168.1.5" in capsys.readouterr().err
    assert state(home)["proxy_external"] is False and calls.compose == []


def test_proxy_setup_asks_who_the_proxy_is(
    home: Path, tmp_path: Path, calls: Calls, interactive, capsys: pytest.CaptureFixture[str]
) -> None:
    install(home, tmp_path)
    asked = interactive(["7", "2", "everyone", "192.168.1.5", ""])  # wrong, own, wrong, address, -
    assert run(home, "proxy", "setup") == 0
    assert [p.split(" ")[0] for p in asked.prompts] == [
        "Nummer", "Nummer", "IP-Adresse", "IP-Adresse", "Domain",
    ]  # fmt: skip
    assert believed(home) == "192.168.1.5"
    out = capsys.readouterr().out
    assert "Bisher: keiner" in out and "Newt" not in out  # it is not installed
    asked = interactive(["", "", "media.example.com"])
    assert run(home, "proxy", "setup") == 0
    assert "[2]" in asked.prompts[0] and "[192.168.1.5]" in asked.prompts[1]
    assert envfile.read(home / ".env")["ARR_DOMAIN"] == "media.example.com"
    assert "jellyfin" in state(home)["proxy_services"]


def test_proxy_modes_when_caddy_was_added_or_removed_on_its_own(
    proxied: Path, calls: Calls
) -> None:
    assert run(proxied, "-y", "remove", "caddy") == 0
    assert "caddy" in state(proxied)["services_off"]
    assert run(proxied, "proxy", "set", "--mode", "caddy") == 0
    assert "caddy" not in state(proxied)["services_off"]
    assert believed(proxied) == "172.29.60.254"
    assert run(proxied, "-y", "proxy", "set", "--mode", "none") == 0
    assert run(proxied, "-y", "add", "caddy") == 0
    assert state(proxied)["services_on"] == ["caddy"]
    assert run(proxied, "-y", "proxy", "set", "--mode", "none") == 0
    assert state(proxied)["services_on"] == [] and "proxy" not in state(proxied)["packages"]
    assert believed(proxied) is None


def test_proxy_setup_needs_a_terminal(
    proxied: Path, calls: Calls, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run(proxied, "proxy", "setup") == 1
    assert "arr proxy set" in capsys.readouterr().err and calls.compose == []


def test_proxy_set_mode_caddy_needs_a_domain(
    home: Path, tmp_path: Path, calls: Calls, capsys: pytest.CaptureFixture[str]
) -> None:
    install(home, tmp_path)
    assert run(home, "proxy", "set", "--mode", "caddy") == 1
    assert "braucht eine Domain" in capsys.readouterr().err
    assert run(home, "proxy", "set", "--mode", "caddy", "--domain", "media.example.com") == 0
    assert "proxy" in state(home)["packages"]
    assert "audiobookshelf.media.example.com {" in caddyfile(home)
    assert (home / "config" / "caddy" / "data").is_dir()
    assert not reloaded(calls)  # it is just starting


def test_proxy_snippet_kinds(proxied: Path, capsys: pytest.CaptureFixture[str]) -> None:
    capsys.readouterr()
    assert run(proxied, "proxy", "snippet") == 0
    assert "-> http://127.0.0.1:8096" in capsys.readouterr().out
    assert run(proxied, "proxy", "snippet", "caddy", "--target", "10.0.0.5") == 0
    assert "reverse_proxy 10.0.0.5:8096" in capsys.readouterr().out
    assert run(proxied, "proxy", "snippet", "haproxy") == 1


def test_proxy_check_looks_at_the_dns(
    proxied: Path, calls: Calls, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    answers = {"jellyfin.media.example.com": ["203.0.113.5"], "seerr.media.example.com": []}
    monkeypatch.setattr("arrcli.proxycli.resolve", lambda host: answers.get(host, ["198.51.100.7"]))
    capsys.readouterr()
    assert run(proxied, "proxy", "check") == 1
    captured = capsys.readouterr()
    assert "seerr.media.example.com: kein DNS-Eintrag" in captured.err
    assert "jellyfin.media.example.com: 203.0.113.5" in captured.out
    assert "audioarr.media.example.com: 198.51.100.7  (nicht diese Adresse)" in captured.out
    answers["seerr.media.example.com"] = ["203.0.113.5"]
    assert run(proxied, "proxy", "check") == 0


def test_proxy_commands_need_a_proxy(
    home: Path, tmp_path: Path, calls: Calls, capsys: pytest.CaptureFixture[str]
) -> None:
    install(home, tmp_path)
    for action in ("add", "remove", "snippet", "check"):
        assert run(home, "proxy", action, "jellyfin") == 1
    assert "Es gibt keinen Reverse Proxy" in capsys.readouterr().err


def test_adding_a_service_for_people_offers_it_too(
    home: Path, tmp_path: Path, calls: Calls, capsys: pytest.CaptureFixture[str]
) -> None:
    install(home, tmp_path, "audiobooks,audioarr", "--domain", "media.example.com")
    calls.compose.clear()
    assert run(home, "-y", "add", "movies", "requests") == 0
    text = caddyfile(home)
    assert "jellyfin.media.example.com {" in text and "seerr.media.example.com {" in text
    assert "radarr" not in text
    assert "Wird auch unter eigenem Namen angeboten" in capsys.readouterr().out
    assert reloaded(calls)


def test_adding_the_proxy_later_needs_a_domain(
    home: Path, tmp_path: Path, calls: Calls, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:  # fmt: skip
    monkeypatch.setattr("arrcli.commands._ports_in_use", lambda ports: [])
    install(home, tmp_path, "audiobooks,audioarr")
    calls.compose.clear()
    assert run(home, "-y", "add", "proxy") == 1
    assert "ARR_DOMAIN" in capsys.readouterr().err
    assert run(home, "config", "set", "ARR_DOMAIN", "media.example.com") == 0
    assert run(home, "-y", "add", "proxy") == 0
    assert "audiobookshelf.media.example.com {" in caddyfile(home)
    assert not reloaded(calls)  # the new Caddy starts with the file


def test_adding_the_proxy_stops_when_80_and_443_are_taken(
    home: Path, tmp_path: Path, calls: Calls, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:  # fmt: skip
    install(home, tmp_path, "audiobooks", "--domain", "media.example.com", "--proxy", "none")
    monkeypatch.setattr("arrcli.commands._ports_in_use", lambda ports: [443])
    calls.compose.clear()
    assert run(home, "-y", "add", "proxy") == 1
    assert "443" in capsys.readouterr().err and calls.compose == []


def test_config_set_domain_cleans_up_what_was_typed(proxied: Path, calls: Calls) -> None:
    assert run(proxied, "config", "set", "ARR_DOMAIN", "https://Neu.Example.org/x") == 0
    assert envfile.read(proxied / ".env")["ARR_DOMAIN"] == "neu.example.org"
    assert run(proxied, "config", "apply") == 0
    assert "jellyfin.neu.example.org {" in caddyfile(proxied) and reloaded(calls)


def test_config_refuses_bad_proxy_values(proxied: Path, calls: Calls) -> None:
    assert run(proxied, "config", "set", "ARR_DOMAIN", "203.0.113.5") == 1
    assert run(proxied, "config", "set", "ARR_PROXY_TLS", "sometimes") == 1
    assert run(proxied, "config", "set", "ARR_PROXY_EMAIL", "nobody") == 1
    assert run(proxied, "config", "set", "ARR_PROXY_IP", "everyone") == 1
    assert run(proxied, "config", "set", "ARR_PROXY_TRUSTED", "192.168.1.5") == 1
    assert run(proxied, "config", "set", "ARR_SUBNET", "fd00::/64") == 1
    assert envfile.read(proxied / ".env")["ARR_DOMAIN"] == "media.example.com"


def test_proxy_settings_are_written_under_their_own_heading(proxied: Path) -> None:
    text = (proxied / ".env").read_text(encoding="utf-8")
    assert "Domain and reverse proxy" in text and "ARR_DOMAIN=media.example.com" in text


def test_a_changed_tunnel_changes_the_address_caddy_uses(
    home: Path, tmp_path: Path, calls: Calls, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ARR_VPN_WIREGUARD_PRIVATE_KEY", "test-key-not-real")
    monkeypatch.setenv("ARR_VPN_WIREGUARD_ADDRESSES", "10.2.0.2/32")
    install(
        home, tmp_path, "audiobooks,audioarr", "--domain", "media.example.com",
        "--vpn-provider", "mullvad",
    )  # fmt: skip
    assert run(home, "-y", "proxy", "add", "qbittorrent") == 0
    assert "reverse_proxy gluetun:8081" in caddyfile(home)
    calls.compose.clear()
    code = run(home, "-y", "vpn", "set", "--services", "prowlarr")  # qBittorrent leaves the tunnel
    assert code == 0
    assert "reverse_proxy qbittorrent:8081" in caddyfile(home) and reloaded(calls)


# --- Newt (Pangolin) and the add-on services ---------------------------------------------------

NEWT_ARGS = ("--newt-endpoint", "https://pangolin.example.com", "--newt-id", "site-id-test")


@pytest.fixture
def newt_installed(
    home: Path, tmp_path: Path, calls: Calls, monkeypatch: pytest.MonkeyPatch
) -> Path:
    monkeypatch.setenv("ARR_NEWT_SECRET", "newt-secret-value-123")
    assert install(home, tmp_path, "audiobooks,movies,audioarr,filmarr,newt", *NEWT_ARGS) == 0
    calls.compose.clear()
    return home


def edge_members(text: str) -> List[str]:
    """The services whose block in compose.yaml joins ``arr_newt``."""
    found = []
    for block in text.split("\n\n"):
        match = re.search(r"^  ([a-z0-9-]+):$", block, re.MULTILINE)
        if match and re.search(r"^      (- arr_newt|arr_newt:)$", block, re.MULTILINE):
            found.append(match.group(1))
    return found


def test_newt_needs_id_and_secret_and_writes_nothing_without_them(
    home: Path, tmp_path: Path, calls: Calls, capsys: pytest.CaptureFixture[str]
) -> None:
    assert install(home, tmp_path, "audiobooks,newt") == 1
    err = capsys.readouterr().err
    assert "PANGOLIN_ENDPOINT" in err and "NEWT_ID" in err and "NEWT_SECRET" in err
    assert "ARR_NEWT_SECRET" in err and "--newt-id" in err
    assert not (home / "compose.yaml").exists() and not (home / ".env").exists()


def test_newt_install_keeps_the_secret_in_the_env_file_only(
    home: Path, tmp_path: Path, calls: Calls, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ARR_NEWT_SECRET", "newt-secret-value-123")
    assert install(home, tmp_path, "audiobooks,audioarr,newt", *NEWT_ARGS) == 0
    values = envfile.read(home / ".env")
    assert values["PANGOLIN_ENDPOINT"] == "https://pangolin.example.com"
    assert values["NEWT_ID"] == "site-id-test" and values["NEWT_SECRET"] == "newt-secret-value-123"
    assert stat.S_IMODE((home / ".env").stat().st_mode) == 0o600
    for name in ("compose.yaml", "arr.json"):
        assert "newt-secret-value-123" not in (home / name).read_text(encoding="utf-8")
    assert "Pangolin (Newt)" in (home / ".env").read_text(encoding="utf-8")


def test_newt_may_reach_the_services_for_people_by_default(newt_installed: Path) -> None:
    assert state(newt_installed)["newt_services"] == [
        "audioarr", "filmarr", "audiobookshelf", "jellyfin",
    ]  # fmt: skip
    assert edge_members(composed(newt_installed)) == [
        "audioarr", "filmarr", "audiobookshelf", "jellyfin", "newt",
    ]  # fmt: skip


def test_with_newt_the_apps_believe_only_its_container(
    newt_installed: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert state(newt_installed)["proxy_newt"] is True
    env = envfile.read(newt_installed / ".env")
    assert env["ARR_NEWT_SUBNET"] == "172.29.61.0/24" and env["ARR_NEWT_IP"] == "172.29.61.254"
    assert believed(newt_installed) == "172.29.61.254"
    capsys.readouterr()
    assert run(newt_installed, "proxy") == 0
    out = capsys.readouterr().out
    assert "nur Newt (Pangolin)" in out and "glauben als Proxy nur: 172.29.61.254" in out
    assert "http://jellyfin:8096" in out and "arr newt allow" in out
    assert "„Bekannte Proxys“ 172.29.61.254 eintragen" in out


def test_newt_beside_another_proxy_is_not_believed(newt_installed: Path, calls: Calls) -> None:
    assert run(newt_installed, "proxy", "set", "--mode", "external", "--ip", "192.168.1.5") == 0
    assert believed(newt_installed) == "192.168.1.5"
    assert state(newt_installed)["proxy_newt"] is False
    assert "newt" in edge_members(composed(newt_installed))  # it still runs
    assert run(newt_installed, "proxy", "set", "--mode", "newt") == 0
    assert believed(newt_installed) == "172.29.61.254"
    assert state(newt_installed)["proxy_external"] is False


def test_behind_newt_the_names_and_services_are_decided_with_newt(
    newt_installed: Path, calls: Calls, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:  # fmt: skip
    for action in ("add", "remove", "snippet"):
        assert run(newt_installed, "proxy", action, "jellyfin") == 1
        assert "arr newt" in capsys.readouterr().err
    assert run(newt_installed, "proxy", "set", "--domain", "media.example.com") == 0
    capsys.readouterr()
    assert run(newt_installed, "proxy") == 0
    assert "https://jellyfin.media.example.com" in capsys.readouterr().out
    assert run(newt_installed, "newt", "deny", "jellyfin") == 0
    capsys.readouterr()
    assert run(newt_installed, "urls") == 0
    assert "jellyfin.media.example.com" not in capsys.readouterr().out
    monkeypatch.setattr("arrcli.proxycli.resolve", lambda host: ["198.51.100.7"])
    assert run(newt_installed, "proxy", "check") == 0
    out = capsys.readouterr().out
    assert "auf dem Pangolin läuft" in out and "nicht diese Adresse" not in out


def test_proxy_newt_brings_newt_along_at_install_and_needs_it_later(
    home: Path, tmp_path: Path, calls: Calls, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:  # fmt: skip
    monkeypatch.setenv("ARR_NEWT_SECRET", "newt-secret-value-123")
    assert install(home, tmp_path, "audiobooks,audioarr", "--proxy", "newt", *NEWT_ARGS) == 0
    assert "newt" in state(home)["packages"] and state(home)["proxy_newt"] is True
    other = home.parent / "other"
    assert install(other, tmp_path, "audiobooks,audioarr") == 0
    assert run(other, "proxy", "set", "--mode", "newt") == 1
    assert "arr add newt" in capsys.readouterr().err


def test_install_with_newt_suggests_it_as_the_proxy(
    home: Path, tmp_path: Path, calls: Calls, interactive, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ARR_NEWT_SECRET", "newt-secret-value-123")
    asked = interactive(["n", "", "media.example.com", "", "j"])  # no NAS, Newt's services
    code = run(home, "install", "--packages", "audiobooks,audioarr,newt", *NEWT_ARGS, "--no-start",
               "--media-dir", str(tmp_path / "media"), *COMMON)  # fmt: skip
    assert code == 0, asked.prompts
    assert state(home)["proxy_newt"] is True and "proxy" not in state(home)["packages"]
    assert "Nummer [3]" in " | ".join(asked.prompts)


def test_newt_services_can_be_chosen_at_install(
    home: Path, tmp_path: Path, calls: Calls, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ARR_NEWT_SECRET", "newt-secret-value-123")
    code = install(
        home, tmp_path, "audiobooks,movies,newt", *NEWT_ARGS, "--newt-services", "jellyfin,radarr"
    )
    assert code == 0
    assert state(home)["newt_services"] == ["jellyfin", "radarr"]
    assert edge_members(composed(home)) == ["radarr", "jellyfin", "newt"]


def test_newt_services_must_exist_be_installed_and_have_a_web_interface(
    home: Path, tmp_path: Path, calls: Calls, capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    monkeypatch.setenv("ARR_NEWT_SECRET", "newt-secret-value-123")
    for wrong in ("sonarr", "nothing", "searxng"):
        assert install(home, tmp_path, "audiobooks,newt", *NEWT_ARGS, "--newt-services", wrong) == 1
    assert "nicht installiert" in capsys.readouterr().err
    assert install(home, tmp_path, "audiobooks", "--newt-services", "audiobookshelf") == 1
    assert "gehört zu Newt" in capsys.readouterr().err


def test_a_pangolin_address_must_be_a_web_address(
    home: Path, tmp_path: Path, calls: Calls, capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    monkeypatch.setenv("ARR_NEWT_SECRET", "newt-secret-value-123")
    code = install(
        home, tmp_path, "audiobooks,newt", "--newt-endpoint", "pangolin.example.com",
        "--newt-id", "x",
    )  # fmt: skip
    assert code == 1 and "keine Adresse" in capsys.readouterr().err


def test_a_slash_at_the_end_of_the_pangolin_address_goes(
    home: Path, tmp_path: Path, calls: Calls, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ARR_NEWT_SECRET", "newt-secret-value-123")
    install(
        home, tmp_path, "audiobooks,newt", "--newt-endpoint", "https://pangolin.example.com/",
        "--newt-id", "x",
    )  # fmt: skip
    assert envfile.read(home / ".env")["PANGOLIN_ENDPOINT"] == "https://pangolin.example.com"


def test_arr_newt_lists_the_targets_for_pangolin(
    newt_installed: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run(newt_installed, "newt") == 0
    out = capsys.readouterr().out
    assert "https://pangolin.example.com" in out and "site-id-test" in out
    assert "http://audioarr:8585" in out and "http://audiobookshelf:80" in out
    assert "http://jellyfin:8096" in out and "http://filmarr:8586" in out
    assert "newt-secret-value-123" not in out
    assert "radarr" in out and "arr newt allow" in out  # what Newt cannot reach


def test_arr_newt_needs_newt(home: Path, tmp_path: Path, calls: Calls) -> None:
    assert run(home, "newt") == 1  # no installation
    install(home, tmp_path, "audiobooks")
    assert run(home, "newt") == 1 and run(home, "newt", "allow", "radarr") == 1


def test_allow_lets_one_more_service_into_the_edge_after_a_warning(
    newt_installed: Path, calls: Calls, capsys: pytest.CaptureFixture[str]
) -> None:
    capsys.readouterr()
    assert run(newt_installed, "-y", "newt", "allow", "radarr") == 0
    out = capsys.readouterr().out
    assert "Verwaltungswerkzeug" in out and "Radarr" in out
    assert "radarr" in state(newt_installed)["newt_services"]
    assert "radarr" in edge_members(composed(newt_installed))
    assert ("up", "-d") in calls.compose
    assert not [c for c in calls.compose if c[0] == "stop"]  # nothing in the tunnel moved


def test_allow_asks_before_it_lets_an_admin_tool_in(
    newt_installed: Path, calls: Calls, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("arrcli.ui.Console.confirm", lambda self, question, default=True: False)
    assert run(newt_installed, "newt", "allow", "radarr") == 1
    assert "radarr" not in state(newt_installed)["newt_services"]
    assert calls.compose == []


def test_deny_takes_a_service_out_of_the_edge(newt_installed: Path, calls: Calls) -> None:
    assert run(newt_installed, "-y", "newt", "deny", "jellyfin") == 0
    assert "jellyfin" not in state(newt_installed)["newt_services"]
    assert "jellyfin" not in edge_members(composed(newt_installed))
    assert run(newt_installed, "-y", "newt", "deny", "jellyfin") == 0  # nothing left to do


def test_allow_and_deny_know_the_names_and_the_no_apply_flag(
    newt_installed: Path, calls: Calls, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run(newt_installed, "newt", "allow") == 1
    assert run(newt_installed, "-y", "newt", "allow", "nonsense") == 1
    assert run(newt_installed, "-y", "newt", "allow", "searxng") == 1
    assert run(newt_installed, "-y", "newt", "allow", "newt") == 1
    assert calls.compose == []
    assert run(newt_installed, "-y", "newt", "deny", "audioarr", "--no-apply") == 0
    assert calls.compose == [] and "audioarr" not in edge_members(composed(newt_installed))
    assert "Übernehmen: arr config apply" in capsys.readouterr().out


def test_a_tunnelled_service_takes_gluetun_into_the_edge_and_stops_the_tunnel_first(
    home: Path, tmp_path: Path, calls: Calls, monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    monkeypatch.setenv("ARR_NEWT_SECRET", "newt-secret-value-123")
    monkeypatch.setenv("ARR_WIREGUARD_KEY", "wg-secret-value-123")
    assert install(
        home, tmp_path, "audiobooks,audioarr,newt", *NEWT_ARGS, "--vpn-provider", "protonvpn",
        "--vpn-services", "qbittorrent,prowlarr",
    ) == 0  # fmt: skip
    assert "gluetun" not in edge_members(composed(home))
    calls.compose.clear()
    assert run(home, "-y", "newt", "allow", "qbittorrent") == 0
    assert "gluetun" in edge_members(composed(home))
    stops = [c for c in calls.compose if c[0] == "stop"]
    assert stops and {"gluetun", "qbittorrent", "prowlarr"} <= set(stops[0])
    calls.compose.clear()
    assert run(home, "-y", "newt", "deny", "qbittorrent") == 0
    assert "gluetun" not in edge_members(composed(home))
    assert [c for c in calls.compose if c[0] == "stop"]  # and back


def test_the_address_of_a_tunnelled_target_is_gluetuns(
    home: Path, tmp_path: Path, calls: Calls, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:  # fmt: skip
    monkeypatch.setenv("ARR_NEWT_SECRET", "newt-secret-value-123")
    monkeypatch.setenv("ARR_WIREGUARD_KEY", "wg-secret-value-123")
    install(
        home, tmp_path, "audiobooks,audioarr,newt", *NEWT_ARGS, "--vpn-provider", "protonvpn",
        "--vpn-services", "all", "--newt-services", "audioarr",
    )  # fmt: skip
    capsys.readouterr()
    assert run(home, "newt") == 0
    out = capsys.readouterr().out
    assert "http://gluetun:8585" in out and "teilen sich eine Adresse" in out


def test_a_service_for_people_that_comes_later_is_let_in_too(
    newt_installed: Path, calls: Calls
) -> None:
    assert run(newt_installed, "-y", "add", "requests") == 0
    assert "seerr" in state(newt_installed)["newt_services"]
    assert "seerr" in edge_members(composed(newt_installed))
    assert "sonarr" not in state(newt_installed)["newt_services"]


def test_removing_a_service_takes_it_off_the_list_of_newt(
    newt_installed: Path, calls: Calls
) -> None:
    assert run(newt_installed, "-y", "remove", "jellyfin") == 0
    assert "jellyfin" not in state(newt_installed)["newt_services"]
    assert run(newt_installed, "-y", "add", "jellyfin") == 0
    assert "jellyfin" in state(newt_installed)["newt_services"]  # for people: let in again


def test_removing_newt_forgets_the_list_and_the_network(newt_installed: Path, calls: Calls) -> None:
    assert run(newt_installed, "-y", "remove", "newt") == 0
    assert state(newt_installed)["newt_services"] == []
    assert "arr_newt" not in composed(newt_installed)


def test_adding_newt_later_asks_for_its_login(
    home: Path, tmp_path: Path, calls: Calls, capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    install(home, tmp_path, "audiobooks,audioarr")
    assert run(home, "-y", "add", "newt") == 1
    assert "NEWT_SECRET" in capsys.readouterr().err
    assert state(home)["packages"] == ["audiobooks", "audioarr"]  # nothing half done
    monkeypatch.setenv("ARR_NEWT_SECRET", "newt-secret-value-123")
    monkeypatch.setenv("ARR_NEWT_ID", "site-id-test")
    monkeypatch.setenv("ARR_PANGOLIN_ENDPOINT", "https://pangolin.example.com")
    assert run(home, "-y", "add", "newt") == 0
    assert state(home)["newt_services"] == ["audioarr", "audiobookshelf"]


def test_the_stack_does_not_start_while_the_newt_secret_is_missing(
    newt_installed: Path, calls: Calls, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run(newt_installed, "config", "unset", "NEWT_SECRET") == 0
    assert run(newt_installed, "start") == 1
    assert "NEWT_SECRET" in capsys.readouterr().err
    assert run(newt_installed, "config", "apply") == 1
    assert calls.compose == []


def test_config_checks_a_pangolin_address_and_keeps_the_secret_off_the_command_line(
    newt_installed: Path, calls: Calls
) -> None:
    assert run(newt_installed, "config", "set", "PANGOLIN_ENDPOINT", "nonsense") == 1
    assert run(newt_installed, "config", "set", "NEWT_SECRET", "on-the-command-line") == 1
    assert run(newt_installed, "config", "set", "PANGOLIN_ENDPOINT", "https://p.example.com/") == 0
    assert envfile.read(newt_installed / ".env")["PANGOLIN_ENDPOINT"] == "https://p.example.com"


def test_the_summary_names_the_services_with_docker_access(
    home: Path, tmp_path: Path, calls: Calls, capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    monkeypatch.setattr("arrcli.ui.Console.confirm", lambda self, question, default=True: True)
    assert install(home, tmp_path, "audiobooks,dockhand,autoheal,watchtower,homarr") == 0
    out = capsys.readouterr().out
    lines = out.split("Docker-Zugang (über den Socket-Proxy):\n")[1].splitlines()[:3]
    assert [line.split(":")[0].strip() for line in lines] == ["Dockhand", "Autoheal", "Watchtower"]
    assert [line for line in lines if "ganzen Server" in line] == [lines[2]]


def test_what_a_service_may_do_with_docker_can_be_widened_and_narrowed(
    home: Path, tmp_path: Path, calls: Calls, capsys: pytest.CaptureFixture[str]
) -> None:
    assert install(home, tmp_path, "audiobooks") == 0
    assert run(home, "docker") == 1
    assert "Keiner deiner Dienste arbeitet mit Docker" in capsys.readouterr().err
    assert run(home, "-y", "add", "autoheal") == 0
    capsys.readouterr()
    assert run(home, "docker") == 0
    out = capsys.readouterr().out
    assert "Autoheal" in out and "neu starten" in out and "ganzen Server" not in out
    assert run(home, "docker", "full", "radarr") == 1
    assert run(home, "docker", "full") == 1
    calls.compose.clear()
    assert run(home, "docker", "full", "autoheal") == 1  # without a terminal only with -y
    assert calls.compose == [] and '".*"' not in composed(home)
    assert run(home, "-y", "docker", "full", "autoheal") == 0
    assert '"socket-proxy.allow.delete.1": ".*"' in composed(home)
    assert calls.compose[-1][:2] == ("up", "-d")
    capsys.readouterr()
    assert run(home, "docker", "status") == 0
    assert "ganzen Server" in capsys.readouterr().out
    assert run(home, "docker", "limited", "autoheal", "--no-apply") == 0
    assert '".*"' not in composed(home)


def test_homarr_gets_a_key_of_64_hex_characters_and_watchtower_a_schedule(
    home: Path, tmp_path: Path, calls: Calls, capsys: pytest.CaptureFixture[str]
) -> None:
    assert install(home, tmp_path, "audiobooks,homarr,watchtower") == 0
    values = envfile.read(home / ".env")
    assert re.fullmatch(r"[0-9a-f]{64}", values["HOMARR_SECRET_KEY"])
    assert values["WATCHTOWER_SCHEDULE"] == "0 17 4 * * *"
    assert values["HOMARR_SECRET_KEY"] not in composed(home)
    capsys.readouterr()
    assert run(home, "config", "list") == 0
    out = capsys.readouterr().out
    assert values["HOMARR_SECRET_KEY"] not in out and "HOMARR_SECRET_KEY=<gesetzt>" in out


def test_the_beszel_agent_needs_the_key_of_the_hub(
    home: Path, tmp_path: Path, calls: Calls, capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    assert install(home, tmp_path, "audiobooks,beszel") == 1
    assert "BESZEL_KEY" in capsys.readouterr().err
    monkeypatch.setenv("ARR_BESZEL_TOKEN", "beszel-token-test")
    code = install(
        home, tmp_path, "audiobooks,beszel", "--beszel-key", "ssh-ed25519 AAAAtest",
        "--beszel-hub-url", "https://beszel.example.com",
    )  # fmt: skip
    assert code == 0
    values = envfile.read(home / ".env")
    assert values["BESZEL_KEY"] == "ssh-ed25519 AAAAtest"
    assert values["BESZEL_HUB_URL"] == "https://beszel.example.com"
    assert values["BESZEL_TOKEN"] == "beszel-token-test"
    capsys.readouterr()
    assert run(home, "config", "list") == 0
    out = capsys.readouterr().out
    assert "beszel-token-test" not in out  # a secret: hidden in the list
    assert "BESZEL_KEY=ssh-ed25519 AAAAtest" in out  # a public key: shown


def test_the_beszel_token_is_optional(home: Path, tmp_path: Path, calls: Calls) -> None:
    assert install(home, tmp_path, "audiobooks,beszel", "--beszel-key", "ssh-ed25519 AAAAtest") == 0
    assert "BESZEL_TOKEN" not in envfile.read(home / ".env")


def test_flaresolverr_follows_prowlarr_into_the_tunnel(vpn_installed: Path, calls: Calls) -> None:
    assert run(vpn_installed, "-y", "add", "flaresolverr") == 0
    assert "flaresolverr" in state(vpn_installed)["vpn_services"]
    assert "flaresolverr" in tunnelled_in(composed(vpn_installed))


def test_flaresolverr_stays_outside_if_prowlarr_is(vpn_installed: Path, calls: Calls) -> None:
    assert run(vpn_installed, "vpn", "remove", "prowlarr") == 0
    assert run(vpn_installed, "-y", "add", "flaresolverr") == 0
    assert "flaresolverr" not in tunnelled_in(composed(vpn_installed))


# --- the graphics card ---------------------------------------------------------------------------


def card(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, maker: str = "0x8086") -> None:
    """This server has a graphics card of ``maker`` from now on."""
    dev, drm = tmp_path / "dev", tmp_path / "drm"
    (dev / "dri").mkdir(parents=True)
    (dev / "dri" / "renderD128").touch()
    (drm / "renderD128" / "device").mkdir(parents=True)
    (drm / "renderD128" / "device" / "vendor").write_text(maker + "\n")
    monkeypatch.setattr("arrcli.gpu.DEV", dev)
    monkeypatch.setattr("arrcli.gpu.DRM", drm)


def test_install_leaves_the_card_alone_unless_asked(
    home: Path, tmp_path: Path, calls: Calls, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:  # fmt: skip
    card(tmp_path, monkeypatch)
    assert install(home, tmp_path, "movies") == 0
    assert state(home)["gpu"] == ""
    assert "/dev/dri" not in (home / "compose.yaml").read_text(encoding="utf-8")
    assert "arr gpu on" in capsys.readouterr().out


def test_install_with_gpu_auto_takes_the_card_of_the_server(
    home: Path, tmp_path: Path, calls: Calls, monkeypatch: pytest.MonkeyPatch
) -> None:
    card(tmp_path, monkeypatch)
    assert install(home, tmp_path, "movies,tdarr", "--gpu", "auto") == 0
    assert state(home)["gpu"] == "intel"
    assert "/dev/dri:/dev/dri" in (home / "compose.yaml").read_text(encoding="utf-8")


@pytest.mark.parametrize(
    "packages, wanted", [("movies", "amd"), ("audiobooks", "intel"), ("audiobooks", "auto")]
)
def test_install_refuses_a_card_that_would_do_nothing(
    home: Path, tmp_path: Path, calls: Calls, monkeypatch: pytest.MonkeyPatch, packages: str,
    wanted: str,
) -> None:  # fmt: skip
    """Not in this server, or nothing installed that converts video."""
    card(tmp_path, monkeypatch)
    assert install(home, tmp_path, packages, "--gpu", wanted) == 1
    assert not (home / "arr.json").exists()


def test_install_with_a_terminal_asks_about_the_card(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    card(tmp_path, monkeypatch)
    asked: List[str] = []
    monkeypatch.setattr("builtins.input", lambda prompt="": asked.append(prompt) or "")
    place = Home(tmp_path / "arr")
    ctx = Context(place, Console(interactive=True), Docker(place))
    chosen = State(packages=["movies"])
    install_module.pick_gpu(ctx, chosen, "")
    assert chosen.gpu == "intel" and "Intel" in asked[0]
    monkeypatch.setattr("builtins.input", lambda prompt="": "n")
    install_module.pick_gpu(ctx, chosen, "")
    assert chosen.gpu == ""


def test_gpu_on_and_off(
    home: Path, tmp_path: Path, calls: Calls, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert install(home, tmp_path, "movies,tdarr") == 0
    card(tmp_path, monkeypatch)
    calls.compose.clear()
    assert run(home, "gpu", "on", "--no-apply") == 0
    assert state(home)["gpu"] == "intel" and calls.compose == []
    compose_file = home / "compose.yaml"
    assert "/dev/dri:/dev/dri" in compose_file.read_text(encoding="utf-8")
    assert run(home, "gpu", "off", "--no-apply") == 0
    assert state(home)["gpu"] == ""
    assert "/dev/dri" not in compose_file.read_text(encoding="utf-8")


def test_gpu_on_switches_jellyfin_over_and_off_switches_it_back(
    home: Path, tmp_path: Path, calls: Calls, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert install(home, tmp_path, "movies") == 0
    card(tmp_path, monkeypatch)
    database = home / "config/jellyfin/data/data/jellyfin.db"
    with FakeJellyfin(database) as jellyfin:
        jellyfin.person("admin", "password")
        jellyfin.make_key("arr")
        monkeypatch.setattr("arrcli.gpucli.jellyfin_url", lambda: jellyfin.url)
        calls.compose.clear()
        assert run(home, "gpu", "on") == 0
        assert ("up", "-d", "jellyfin") in calls.compose  # nothing else starts again
        assert jellyfin.encoding["HardwareAccelerationType"] == "qsv"
        assert run(home, "gpu", "off") == 0
        assert jellyfin.encoding["HardwareAccelerationType"] == "none"


def test_gpu_on_says_where_to_click_when_jellyfin_is_not_arrs(
    home: Path, tmp_path: Path, calls: Calls, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:  # fmt: skip
    assert install(home, tmp_path, "movies") == 0
    card(tmp_path, monkeypatch)
    capsys.readouterr()
    assert run(home, "gpu", "on") == 0  # no key in Jellyfin's database
    assert "Hardwarebeschleunigung" in capsys.readouterr().out


def test_gpu_on_needs_a_card_and_something_that_converts(
    home: Path, tmp_path: Path, calls: Calls, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:  # fmt: skip
    assert install(home, tmp_path, "movies") == 0
    assert run(home, "gpu", "on") == 1
    assert "grafikkarte.md" in capsys.readouterr().err
    card(tmp_path, monkeypatch)
    assert run(home, "gpu", "on", "nvidia") == 1
    other = tmp_path / "books"
    assert install(other, tmp_path, "audiobooks") == 0
    assert run(other, "gpu", "on") == 1
    assert state(home)["gpu"] == ""


def test_gpu_status_says_what_the_server_has(
    home: Path, tmp_path: Path, calls: Calls, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:  # fmt: skip
    assert install(home, tmp_path, "movies") == 0
    card(tmp_path, monkeypatch, "0x1002")
    capsys.readouterr()
    assert run(home, "gpu") == 0
    said = capsys.readouterr().out
    assert "AMD" in said and "aus" in said and "arr gpu on" in said


def test_adding_tdarr_points_at_an_unused_card(
    home: Path, tmp_path: Path, calls: Calls, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:  # fmt: skip
    assert install(home, tmp_path, "movies") == 0
    card(tmp_path, monkeypatch)
    capsys.readouterr()
    assert run(home, "add", "tdarr") == 0
    said = capsys.readouterr().out
    assert "arr gpu on" in said and "http://" in said


def test_credentials_show_the_login_of_tdarr(
    home: Path, tmp_path: Path, calls: Calls, capsys: pytest.CaptureFixture[str]
) -> None:
    assert install(home, tmp_path, "movies,tdarr") == 0
    env = envfile.read(home / ".env")
    capsys.readouterr()
    assert run(home, "credentials") == 0
    said = capsys.readouterr().out
    assert f"tdarr: Benutzer admin  Passwort {env['TDARR_PASSWORD']}" in said
    assert env["TDARR_API_KEY"] not in said
    assert run(home, "credentials", "--show-keys") == 0
    assert env["TDARR_API_KEY"] in capsys.readouterr().out


def test_connect_enters_tdarr_into_filmarr(home: Path, tmp_path: Path, calls: Calls) -> None:
    assert install(home, tmp_path, "movies,filmarr,tdarr") == 0
    calls.logs_text = "setup code: SETUP-1234\n"
    with FakeApp("filmarr") as filmarr:
        assert run(home, "connect", "tdarr", "filmarr", "--filmarr-url", filmarr.url) == 0
        (row,) = filmarr.connections
    assert row["kind"] == "tdarr" and row["base_url"] == "http://tdarr:8266"
    assert row["api_key"] == envfile.read(home / ".env")["TDARR_API_KEY"]


def test_gpu_off_again_still_puts_jellyfin_right(
    home: Path, tmp_path: Path, calls: Calls, monkeypatch: pytest.MonkeyPatch
) -> None:
    """After a move to a server without a card, Jellyfin's own setting still names one."""
    assert install(home, tmp_path, "movies") == 0
    with FakeJellyfin(home / "config/jellyfin/data/data/jellyfin.db") as jellyfin:
        jellyfin.person("admin", "password")
        jellyfin.make_key("arr")
        jellyfin.encoding["HardwareAccelerationType"] = "qsv"
        monkeypatch.setattr("arrcli.gpucli.jellyfin_url", lambda: jellyfin.url)
        assert run(home, "gpu", "off") == 0
        assert jellyfin.encoding["HardwareAccelerationType"] == "none"
