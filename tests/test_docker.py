"""What arr runs through ``docker``: the commands themselves, against a stand-in for
``subprocess.run`` that knows whether the network of arr exists."""

from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path
from typing import Any, List

import pytest

from arrcli import compose, gate, monitor
from arrcli.config import Home, State
from arrcli.docker import Docker, _binds_of
from arrcli.ui import UserError

OWN = """\
networks:
  default:
    external: true
    name: arr_network
services:
  whoami:
    image: "traefik/whoami"
"""


class Shell:
    def __init__(self) -> None:
        self.commands: List[List[str]] = []
        self.network = False
        self.refuse_network = ""
        self.answer = ""
        self.containers = ""
        """One line for each: service, how many networks, what ``network_mode`` it has."""

    def run(self, command: List[str], **kwargs: Any) -> Any:
        self.commands.append(command)
        code, out, err = 0, self.answer, ""
        if command[1] == "network":
            code = 0 if self.network else 1
        elif command[1:3] == ["ps", "--format"]:
            out = " ".join(line.split("|")[0] for line in self.containers.splitlines())
        elif command[1] == "inspect":
            out = self.containers
        elif "--no-start" in command:
            if self.refuse_network:
                code, err = 1, self.refuse_network
            else:
                self.network = True
        return type("Done", (), {"returncode": code, "stdout": out, "stderr": err})()

    def compose_calls(self) -> List[str]:
        """What came after ``docker compose --project-directory …``."""
        return [" ".join(c[4:]) for c in self.commands if c[1] == "compose"]


@pytest.fixture
def shell(monkeypatch: pytest.MonkeyPatch) -> Shell:
    seen = Shell()
    monkeypatch.setattr("arrcli.docker.subprocess.run", seen.run)
    return seen


def installed(tmp_path: Path, packages: List[str], own: str = OWN, **kw: Any) -> Docker:
    home = Home(tmp_path)
    state = State(packages=packages, **kw)
    home.save_state(state)
    home.save_env({"PUID": "1000", "PGID": "1000", "MEDIA_ROOT": str(tmp_path / "media")})
    home.compose_file.write_text(compose.render(state), encoding="utf-8")
    if own:
        home.custom_file.write_text(own, encoding="utf-8")
    return Docker(home)


# --- the network that own services join -----------------------------------------------------------


def test_the_network_is_there_before_own_services_look_for_it(tmp_path: Path, shell: Shell) -> None:
    """compose checks ``external`` networks before it makes its own: on a new server, or after
    ``arr destroy``, nothing at all would start."""
    docker = installed(tmp_path, ["movies"])
    docker.compose("up", "-d")
    mine, own = f"-f {tmp_path}/compose.yaml", f"-f {tmp_path}/compose.custom.yaml"
    assert shell.compose_calls() == [
        f"{mine} up --no-start --pull never --scale radarr=0 radarr",
        f"{mine} {own} up -d",
    ]
    shell.commands.clear()
    docker.compose("up", "-d")  # now it is there
    assert shell.compose_calls() == [f"{mine} {own} up -d"]


def test_without_own_services_compose_makes_the_network_as_ever(
    tmp_path: Path, shell: Shell
) -> None:
    docker = installed(tmp_path, ["movies"], own=compose.CUSTOM_TEMPLATE)
    docker.compose("up", "-d")
    assert len(shell.compose_calls()) == 1


@pytest.mark.parametrize("command", ["stop", "start", "restart", "ps", "down", "pull"])
def test_only_making_containers_needs_the_network(
    tmp_path: Path, shell: Shell, command: str
) -> None:
    installed(tmp_path, ["movies"]).compose(command)
    assert len(shell.commands) == 1


def test_the_network_is_made_for_a_service_that_is_in_it(tmp_path: Path, shell: Shell) -> None:
    """Not for one in the tunnel, on the network of the host, or on that of Newt."""
    docker = installed(tmp_path, ["movies", "vpn", "newt", "beszel"], vpn_all=True)
    docker.compose("up", "-d")
    assert "--scale gluetun=0 gluetun" in shell.compose_calls()[0]


def test_a_network_that_docker_refuses_is_reported(tmp_path: Path, shell: Shell) -> None:
    shell.refuse_network = "Pool overlaps with other one on this address space"
    with pytest.raises(UserError, match="Pool overlaps"):
        installed(tmp_path, ["movies"]).compose("up", "-d")


# --- the settings after another PUID --------------------------------------------------------------


@pytest.fixture
def books(tmp_path: Path, shell: Shell) -> Docker:
    """Settings of 1000:1000 for Audiobookshelf (its user comes from compose), Jellyfin (does not
    hand over everything itself) and qBittorrent (does)."""
    docker = installed(tmp_path, ["audiobooks", "movies"], own="")
    for name in (
        "audiobookshelf/config/db", "audiobookshelf/metadata", "jellyfin/data", "qbittorrent",
    ):  # fmt: skip
        (tmp_path / "config" / name).mkdir(parents=True)
    (tmp_path / "config/audiobookshelf/config/db/data.sqlite").write_text("x")
    for path in sorted((tmp_path / "config").rglob("*")):
        os.chown(path, 1000, 1000)
    numbers = {"PUID": "1001", "PGID": "1002"}
    services = {"audiobookshelf": {"user": "1001:1002"}, "jellyfin": {"environment": numbers}}
    shell.answer = json.dumps({"services": services})
    return docker


def owners(folder: Path) -> set:
    return {(p.lstat().st_uid, p.lstat().st_gid) for p in [folder, *folder.rglob("*")]}


@pytest.mark.skipif(os.geteuid() != 0, reason="only root can give files away")
def test_the_settings_follow_another_user(books: Docker, shell: Shell, tmp_path: Path) -> None:
    config = tmp_path / "config"
    books.compose("up", "-d")
    assert [c.split(" ", 2)[2] for c in shell.compose_calls()] == ["up -d"]  # all is well
    books.home.save_env(dict(books.home.env(), PUID="1001", PGID="1002"))
    foreign = config / "audiobookshelf" / "config" / "of-root"
    foreign.write_text("x")
    (config / "audiobookshelf" / "metadata" / "link").symlink_to(tmp_path / "arr.json")
    os.chown(config / "audiobookshelf" / "metadata" / "link", 1000, 1000, follow_symlinks=False)

    books.compose("up", "-d", "qbittorrent")  # that image does it itself, and nothing else starts
    books.compose("up", "-d", "my-own-service")
    assert owners(config / "audiobookshelf" / "metadata") == {(1000, 1000)}

    shell.commands.clear()
    books.compose("up", "-d")
    calls = [c.split(" ", 2)[2] for c in shell.compose_calls()]
    assert calls == ["config --format json", "stop audiobookshelf jellyfin", "up -d"]
    assert owners(config / "jellyfin") == {(1001, 1002)}
    assert owners(config / "audiobookshelf" / "metadata") == {(1001, 1002)}
    assert owners(config / "audiobookshelf" / "config" / "db") == {(1001, 1002)}
    assert owners(foreign) == {(0, 0)}  # not the old user's: whoever put it there knows why
    assert owners(tmp_path / "arr.json") == {(0, 0)}  # where the link leads
    assert owners(config / "qbittorrent") == {(1000, 1000)}

    shell.commands.clear()
    books.compose("up", "-d")
    assert len(shell.compose_calls()) == 1  # once


@pytest.mark.skipif(os.geteuid() != 0, reason="only root can give files away")
def test_a_user_of_the_persons_own_choice_keeps_the_settings(
    books: Docker, shell: Shell, tmp_path: Path
) -> None:
    books.home.save_env(dict(books.home.env(), PUID="1001", PGID="1002"))
    mine = {"PUID": "1000", "PGID": "1000"}
    services = {"audiobookshelf": {"user": "1000:1000"}, "jellyfin": {"environment": mine}}
    shell.answer = json.dumps({"services": services})
    books.compose("up", "-d")
    assert owners(tmp_path / "config" / "audiobookshelf" / "config") == {(1000, 1000)}
    assert owners(tmp_path / "config" / "jellyfin") == {(1000, 1000)}


@pytest.mark.skipif(os.geteuid() != 0, reason="only root can give files away")
def test_a_nas_that_keeps_its_owners_is_left_alone(
    books: Docker, shell: Shell, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(folder: int, uid: int, gid: int) -> None:
        raise PermissionError("squashed")

    books.home.save_env(dict(books.home.env(), PUID="1001", PGID="1002"))
    monkeypatch.setattr(os, "fchown", refuse)
    books.compose("up", "-d")
    assert len(shell.compose_calls()) == 1  # nothing stopped


# --- a container that lost its network ------------------------------------------------------------


def test_a_container_that_lost_its_network_is_made_anew(tmp_path: Path, shell: Shell) -> None:
    """Its port was in use when it was to start. Docker starts it without a network ever after, and
    the port may be free or not, it says that all is well."""
    docker = installed(tmp_path, ["movies"], own="")
    shell.containers = "\n".join([
        "radarr|0|arr_network", "prowlarr|1|arr_network", "qbittorrent|0|container:0a1b",
        "sonarr|0|arr_network",  # not one of arr any more
    ])  # fmt: skip
    docker.compose("up", "-d")
    assert [c.split(" ", 2)[2] for c in shell.compose_calls()] == [
        "up --no-start --no-deps --force-recreate radarr", "up -d",
    ]  # fmt: skip
    shell.commands.clear()
    docker.compose("up", "-d", "prowlarr")  # nothing happens to the others
    assert [c.split(" ", 2)[2] for c in shell.compose_calls()] == ["up -d prowlarr"]


# --- who shares the network of gluetun ------------------------------------------------------------


def test_who_shares_the_network_of_gluetun(tmp_path: Path, shell: Shell) -> None:
    docker = installed(tmp_path, ["movies", "vpn"])
    services = {
        "gluetun": {"image": "x"},
        "prowlarr": {"network_mode": "service:gluetun"},
        "whoami": {"network_mode": "container:gluetun"},
        "agent": {"network_mode": "host"},
    }
    shell.answer = json.dumps({"services": services})
    assert docker.sharing_network("gluetun") == ["prowlarr", "whoami"]
    for nonsense in ("", "not json", json.dumps({"services": None})):
        shell.answer = nonsense
        assert docker.sharing_network("gluetun") == []


# --- docker ps by service -------------------------------------------------------------------------


def test_containers_are_known_by_their_service(tmp_path: Path, shell: Shell) -> None:
    """An own service without a ``container_name`` runs as ``arr-whoami-1``."""
    shell.answer = "radarr|running|Up 3 hours|radarr\nwhoami|running|Up 2 hours|arr-whoami-1\n"
    live = monitor.parse_ps(installed(tmp_path, ["movies"]).ps_text())
    assert live["whoami"].state == "running" and live["whoami"].container == "arr-whoami-1"
    assert live["radarr"].container == ""
    assert '{{.Label "com.docker.compose.service"}}|' in shell.commands[0][-1]


# --- backup and restore ---------------------------------------------------------------------------


def test_what_own_services_mount(tmp_path: Path, shell: Shell) -> None:
    shell.answer = json.dumps({
        "services": {
            "whoami": {"volumes": [
                {"type": "bind", "source": "/srv/whoami", "target": "/data"},
                {"type": "volume", "source": "data", "target": "/more"},
                {"type": "volume", "target": "/unnamed"},
                {"type": "tmpfs", "target": "/tmp"},
            ]},
            "radarr": {"volumes": [{"type": "bind", "source": "/x", "target": "/config"}]},
        },
        "volumes": {"data": {"name": "arr_data"}},
    })  # fmt: skip
    docker = installed(tmp_path, ["movies"])
    assert docker.mounts(["whoami", "nobody"]) == [("bind", "/srv/whoami"), ("volume", "arr_data")]
    shell.answer = "broken"
    assert docker.mounts(["whoami"]) == []


def test_down_works_with_broken_files_too(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Restoring a backup is what one does with them: compose then goes by the project name."""
    commands: List[List[str]] = []
    codes = {"-f": 1, "--project-name": 0}

    def run(command: List[str], **kwargs: Any) -> Any:
        commands.append(command)
        code = codes["--project-name" if "--project-name" in command else "-f"]
        return type("Done", (), {"returncode": code, "stdout": "", "stderr": "yaml: line 1"})()

    docker = installed(tmp_path, ["movies"])
    monkeypatch.setattr("arrcli.docker.subprocess.run", run)
    docker.down()
    assert commands[-1] == ["docker", "compose", "--project-name", "arr", "down"]
    codes["--project-name"] = 1
    with pytest.raises(UserError):
        docker.down()


def test_what_does_not_stop_is_killed_and_then_named(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A service that waits for a NAS that is gone may survive both."""
    docker, asked = installed(tmp_path, ["movies"]), []
    ends = {"stop": {"radarr", "jellyfin"}, "kill": {"jellyfin"}}
    running = {"radarr", "jellyfin", "qbittorrent"}

    def run(command: List[str], **kwargs: Any) -> Any:
        asked.append(command[1])
        if command[1] == "ps":
            assert "--all" not in command
            return subprocess.CompletedProcess(command, 0, "\n".join(running), "")
        assert set(command[-len(running) :]) == running
        running.intersection_update(set(running) - ends.get(command[1], set()))
        return subprocess.CompletedProcess(command, 1, "", "")

    monkeypatch.setattr("arrcli.docker.subprocess.run", run)
    with pytest.raises(UserError, match=r"^Lässt sich nicht anhalten: qbittorrent\.$"):
        docker.halt()
    assert asked == ["ps", "stop", "ps", "kill", "ps"]
    running.clear()
    docker.halt()
    assert asked[5:] == ["ps"]


def test_every_service_of_a_pair_is_behind_the_gate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Also one that only compose finds (``name: *anchor``)."""
    docker, asked = installed(tmp_path, ["movies"]), []
    code = [0]

    def run(command: List[str], **kwargs: Any) -> Any:
        asked.append(command)
        known = [*docker.home.load_state().services(), "plain", "other"]
        text = json.dumps({"services": {name: {} for name in known}})
        return subprocess.CompletedProcess(command, code[0], text, "yaml: line 1")

    monkeypatch.setattr("arrcli.docker.subprocess.run", run)
    monkeypatch.setenv("ARR_PAIR_RUN", str(tmp_path / "run"))
    own, override = docker.home.custom_file, tmp_path / gate.OVERRIDE
    assert str(override) not in docker.base() and not asked  # no pair
    (tmp_path / gate.FOLDER).mkdir()
    for _ in range(3):
        assert docker.base()[-1] == str(override)
    text = override.read_text()
    assert all(f"\n  {name}:\n" in text for name in ("radarr", "plain", "other"))
    assert len(asked) == 1 and gate.OVERRIDE not in " ".join(asked[0])
    own.write_text("services:\n")
    docker.base()
    assert len(asked) == 2

    code[0] = 1
    own.write_text("services:\nnothing:")
    assert docker.base()[-1] == str(override) and override.read_text() == text  # to look
    gate.open_gate()
    with pytest.raises(UserError, match="yaml: line 1"):  # one without the gate must not start
        docker.compose("up", "-d")
    override.unlink()
    assert str(override) not in docker.base()


def test_what_a_service_mounts_of_this_server() -> None:
    config = {
        "services": {
            "own": {"volumes": [
                {"type": "bind", "source": "/mnt/a$$b", "target": "/x"},
                {"type": "volume", "source": "disk", "target": "/y"},
                {"type": "volume", "source": "share", "target": "/z"},
                {"type": "volume", "source": "plain", "target": "/p"},
                {"type": "tmpfs", "target": "/t"},
            ]},
            "none": {},
        },
        "volumes": {
            "disk": {"driver_opts": {"type": "none", "o": "rw,bind", "device": "/mnt/disk"}},
            "share": {"driver_opts": {"type": "cifs", "o": "ro", "device": "//nas/media"}},
            "plain": {"name": "arr_plain"},
        },
    }  # fmt: skip
    assert _binds_of(config) == {"own": [("/mnt/a$b", "/x"), ("/mnt/disk", "/y")], "none": []}


def test_the_folder_of_the_pair_is_hidden(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ARR_PAIR_RUN", str(tmp_path / "run"))
    nas, link = tmp_path / "mnt/nas", tmp_path / "media"
    nas.mkdir(parents=True)
    link.symlink_to(nas)
    sources = [str(link), str(nas), str(tmp_path / "mnt"), str(nas / "movies"), "/", "/etc"]
    services = {
        "radarr": [(str(link), "/data")],
        "own": [(str(tmp_path / "mnt"), "/m$nt"), (str(nas), "/m$nt/nas"), ("/etc", "/etc")],
        "all": [("/", "/host/")],
        "part": [(str(nas / "movies"), "/movies")],
    }
    gate.hide(str(link), sources)
    assert gate.hidden() == {}  # it is not there: Docker would make one on the NAS
    (nas / gate.FOLDER).mkdir()
    gate.hide(str(link), sources)
    text = gate.override(services)
    whole = str(nas / gate.FOLDER).lstrip("/")
    found = re.findall(r'^  (\w+):$|target: "(.*)"$', text, re.MULTILINE)
    assert [name or at for name, at in found if at != gate.INSIDE] == [
        "radarr", "/data/.arr-pair", "own", "/m$$nt/nas/.arr-pair", "all", f"/host/{whole}", "part",
    ]  # fmt: skip
    assert text.count("create_host_path: false") == text.count("read_only: true") == 7
    assert gate.may_look(str(link)) and gate.may_look(str(tmp_path / "gone"))


def test_an_old_image_goes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    tags = {
        "r@sha256:1": "[]",  # pulled by its address, or Docker keeps its images the old way
        "sha256:2": '["r@sha256:2"]',  # pulled by its name, and Docker keeps them the new way
        "r@sha256:3": '["r:mine", "r@sha256:3"]',
        "r@sha256:4": "null",
        "app:1": '["app:1"]',
    }
    removed: List[str] = []

    def run(command: List[str], **kwargs: Any) -> Any:
        number, code, out = command[-1], 0, ""
        if command[2] == "rm":
            removed.append(number)
            code = 1 if number == "r@sha256:4" else 0  # a container has it
        elif number in tags:
            out = tags[number]
        else:
            code = 1
        return type("Done", (), {"returncode": code, "stdout": f"{out}\n", "stderr": ""})()

    docker = installed(tmp_path, ["movies"])
    monkeypatch.setattr("arrcli.docker.subprocess.run", run)
    gone = [docker.drop_image(f"r@sha256:{n}") for n in (1, 2, 3, 4, 5)]
    assert gone == [True, True, True, False, True]
    assert removed == ["r@sha256:1", "sha256:2", "r@sha256:4"]
    assert docker.drop_image("app:1") and docker.drop_image("app:2") and removed[-1] == "app:1"


def test_the_addresses_in_docker_networks(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    docker = installed(tmp_path, ["movies"])
    answers = {"ls": "aaa\nbbb\n", "inspect": "172.17.0.1 \n172.29.60.1 fd00::1 \n"}
    monkeypatch.setattr(Docker, "_read", staticmethod(lambda command: answers[command[2]]))
    assert docker.gateways() == ["172.17.0.1", "172.29.60.1", "fd00::1"]

    def silent(command: List[str]) -> str:
        raise UserError("Docker antwortet nicht")

    monkeypatch.setattr(Docker, "_read", staticmethod(silent))
    assert docker.gateways() == []


def test_the_networks_of_others(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    docker = installed(tmp_path, ["movies"])
    lines = ["bridge||172.17.0.0/16 ", "arr_network|arr|172.29.60.0/24 ", "host||",
             "books_default|books|172.18.0.0/16 fd00::/64 "]  # fmt: skip
    answers = {"ls": "aaa\nbbb\n", "inspect": "\n".join(lines) + "\n"}
    monkeypatch.setattr(Docker, "_read", staticmethod(lambda command: answers[command[2]]))
    assert docker.other_networks() == [
        ("bridge", "172.17.0.0/16"), ("books_default", "172.18.0.0/16"),
        ("books_default", "fd00::/64"),
    ]  # fmt: skip

    def silent(command: List[str]) -> str:
        raise UserError("Docker antwortet nicht")

    monkeypatch.setattr(Docker, "_read", staticmethod(silent))
    assert docker.other_networks() == []


@pytest.mark.skipif(os.geteuid() != 0, reason="only root can give files away")
def test_what_caddy_wrote_as_root_follows_it_to_its_new_user(shell: Shell, tmp_path: Path) -> None:
    """Up to 0.4 Caddy ran as root: its folders belong to the user, its certificates to root."""
    docker = installed(tmp_path, ["audiobooks", "proxy"], own="")
    caddy = tmp_path / "config" / "caddy"
    for name in ("etc/custom", "data/caddy/certificates", "state"):
        (caddy / name).mkdir(parents=True)
    key = caddy / "data" / "caddy" / "certificates" / "site.key"
    key.write_text("x")
    key.chmod(0o600)
    (caddy / "etc" / "Caddyfile").write_text("x")
    elsewhere = tmp_path / "of-root"
    elsewhere.write_text("x")
    os.link(elsewhere, caddy / "data" / "second-name")
    for name in ("data", "state"):
        os.chown(caddy / name, 1000, 1000)
    shell.answer = json.dumps({"services": {"caddy": {"user": "1000:1000"}}})
    docker.compose("up", "-d")
    calls = [c.split(" ", 2)[2] for c in shell.compose_calls()]
    assert calls == ["config --format json", "stop caddy", "up -d"]
    assert owners(caddy / "data" / "caddy") == {(1000, 1000)}
    assert owners(elsewhere) == {(0, 0)}  # a file of root somewhere else is not given away
    assert owners(caddy / "etc") == {(0, 0)}  # arr writes the Caddyfile


def test_the_network_of_arr_is_not_made_by_a_service_that_is_not_in_it(
    shell: Shell, tmp_path: Path
) -> None:
    installed(tmp_path, ["autoheal", "flaresolverr"]).compose("up", "-d")
    first = next(c for c in shell.commands if "--no-start" in c)
    assert first[-1] == "flaresolverr"
