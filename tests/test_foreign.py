"""What a backup brings along that arr did not write: own services and links, with the Docker
Compose of this computer where there is one."""

# ruff: noqa: F811  (the fixtures of the other test files are used here by their names)
from __future__ import annotations

import hashlib
import io
import json
import os
import shutil
import tarfile
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Tuple

import pytest

from arrcli import backup, compose, envfile, foreign
from arrcli.backup import Manifest
from arrcli.config import Home, State
from arrcli.docker import Docker
from arrcli.ui import Console, UserError
from test_backup import NEW, archive, at, new, old, pack, put  # noqa: F401
from test_cli import Calls, calls, home, installed, run  # noqa: F401
from test_compose import BASE_ENV, VPN_ENV

from conftest import needs_compose

CONFIG, MEDIA = Path("/opt/arr/config"), Path("/srv/media")


def strange(service: Dict[str, Any], mine: Dict[str, Any], **top: Any) -> List[str]:
    base: Dict[str, Any] = {"services": {"radarr": mine} if mine else {}}
    full = {"services": {"radarr" if mine else "own": {**mine, **service}}, **top}
    return foreign.strange(base, full, CONFIG, MEDIA)


@pytest.mark.parametrize(
    "service",
    [
        {"image": "x", "ports": [{"target": 80}], "environment": {"A": "b"}, "command": None},
        {"volumes": [{"type": "bind", "source": "/opt/arr/config/own", "target": "/config"}]},
        {"volumes": [{"type": "bind", "source": "/srv/media", "target": "/data"}]},
        {"volumes": [{"type": "volume", "source": "data", "target": "/data"}]},
        {"volumes": [{"type": "bind", "source": "/etc/localtime", "read_only": True}]},
        {"network_mode": "service:gluetun"},
        {"networks": {"arr_network": None}, "security_opt": ["no-new-privileges:true"]},
        {"privileged": False, "cap_drop": ["ALL"], "devices": []},
    ],
    ids=str,
)
def test_an_ordinary_service(service: Dict[str, Any]) -> None:
    assert strange(service, {}) == []


@pytest.mark.parametrize(
    "service, says",
    [
        ({"privileged": True}, "privileged"),
        ({"volumes": [{"type": "bind", "source": "/", "target": "/host"}]}, "bekommt /"),
        (
            {"volumes": [{"type": "bind", "source": "/var/run/docker.sock", "target": "/s"}]},
            "bekommt /var/run/docker.sock",
        ),
        ({"volumes": [{"type": "bind", "source": "/etc/localtime"}]}, "bekommt /etc/localtime"),
        ({"volumes": [{"type": "bind", "source": "/opt/arr"}]}, "bekommt /opt/arr"),
        ({"volumes": [{"type": "bind", "source": "/opt/arr/config/../.env"}]}, ".env"),
        ({"volumes_from": ["socket-proxy"]}, "volumes_from: socket-proxy"),
        ({"network_mode": "host"}, "network_mode: host"),
        ({"network_mode": "service:socket-proxy"}, "network_mode: service:socket-proxy"),
        ({"cap_add": ["SYS_ADMIN"]}, "cap_add: SYS_ADMIN"),
        ({"devices": [{"source": "/dev/sda"}]}, "devices"),
        ({"pid": "host"}, "pid: host"),
        ({"security_opt": ["apparmor=unconfined"]}, "security_opt"),
        ({"provider": {"type": "x"}}, "provider"),
        ({"something_new": "x"}, "something_new: x"),
    ],
    ids=lambda value: str(value)[:50],
)
def test_a_service_that_gets_more(service: Dict[str, Any], says: str) -> None:
    """Also what the check has never heard of. The same for a change to a service of arr."""
    (line,) = strange(service, {})
    assert line.startswith("own (eigenes Image): ") and says in line
    (line,) = strange(service, {"image": "radarr", "volumes": []})
    assert line.startswith("radarr: ") and says in line


def test_networks_and_volumes_are_looked_up() -> None:
    disk = {"disk": {"driver_opts": {"type": "none", "o": "bind", "device": "/etc"}}}
    mount = {"volumes": [{"type": "volume", "source": "disk", "target": "/x"}]}
    assert strange(mount, {}, volumes=disk) == ["own (eigenes Image): bekommt /etc"]
    for about in (
        {"name": "arr_socket", "external": True},
        {"name": "host"},
        {"driver": "macvlan"},
    ):
        (line,) = strange({"networks": {"mine": None}}, {}, networks={"mine": about})
        assert "kommt an das Netz" in line


def test_a_service_with_docker_access_stays_as_arr_wrote_it() -> None:
    base = {"services": {"socket-proxy": {"image": "x", "environment": {"RULES": "few"}}}}
    full = {"services": {"socket-proxy": {"image": "x", "environment": {"RULES": "all"}}}}
    (line,) = foreign.strange(base, full, CONFIG, MEDIA)
    assert line.startswith("socket-proxy: environment ist geändert")


# --- with the real Docker Compose ----------------------------------------------------------------


@needs_compose
@pytest.mark.parametrize(
    "text, says",
    [
        ('services:\n  own:\n    image: x\n    "priv\\x69leged": true\n', "privileged"),
        ("x-a: &a {privileged: true}\nservices:\n  own:\n    <<: *a\n    image: x\n", "privileged"),
        ("services: {own: {image: x, volumes: ['${WHERE:-/}:/host']}}\n", "bekommt /"),
        ("services:\n  radarr:\n    volumes: ['/root:/x']\n", "radarr: bekommt /root"),
        ("services:\n  gluetun:\n    ports: ['8123:8123']\n", ""),
        ("services:\n  own:\n    image: x\n    volumes: ['${CONFIG_ROOT}/own:/config']\n", ""),
    ],
)
def test_compose_reads_the_file(tmp_path: Path, text: str, says: str) -> None:
    home = Home(tmp_path)
    state = State(packages=["movies", "vpn"], vpn_type="wireguard")
    home.compose_file.write_text(compose.render(state))
    home.env_file.write_text(envfile.render({**BASE_ENV, **VPN_ENV}, []))
    home.custom_file.write_text(text)
    found = foreign.strange(*Docker(home).without_and_with_own(), config=CONFIG, media=MEDIA)
    assert (says in found[0]) if says else found == []


# --- links ---------------------------------------------------------------------------------------


def test_links_out_of_the_backup(tmp_path: Path) -> None:
    config = tmp_path / "config"
    (config / "radarr" / "deep").mkdir(parents=True)
    (config / "radarr" / "current").symlink_to("deep")  # stays inside
    (config / "radarr" / "deep" / "log").symlink_to("/var/log")  # nothing of arr goes there
    assert foreign.strange_links(tmp_path, config) == []
    (config / "sonarr").symlink_to("/etc")
    (config / "radarr" / "out").symlink_to("../../../..")
    (tmp_path / "compose.yaml").symlink_to("/etc/cron.d/x")
    assert foreign.strange_links(tmp_path, config) == [
        "compose.yaml führt nach /etc/cron.d/x",
        "sonarr führt nach /etc",
        "radarr/out führt nach ../../../..",
    ]


# --- arr restore ---------------------------------------------------------------------------------

Moved = Callable[..., Tuple[int, Path]]
OWN = "services:\n  helper:\n    image: example\n    privileged: true\n"


def privileged(calls: Calls) -> None:
    calls.configs = ({}, {"services": {"helper": {"image": "example", "privileged": True}}})


def answers(monkeypatch: pytest.MonkeyPatch, given: bool) -> List[str]:
    """A person at the terminal who says yes to everything but (maybe) this."""
    asked: List[str] = []

    def confirm(self: Console, question: str, default: bool = True) -> bool:
        asked.append(question)
        return given if "Hast du" in question else True

    monkeypatch.setattr(Console, "confirm", confirm)
    return asked


def test_minus_y_is_no_yes_to_a_service_with_all_rights(
    old: Path, new: Moved, calls: Calls, capsys: pytest.CaptureFixture[str]
) -> None:
    (old / "compose.custom.yaml").write_text(OWN)
    privileged(calls)
    code, home = new()
    out = capsys.readouterr().out
    assert code == 0 and "helper (example): darf alles auf diesem Server (privileged)" in out
    assert (home / "compose.custom.yaml.aus-sicherung").read_text() == OWN
    assert (home / "compose.custom.yaml").read_text() == compose.CUSTOM_TEMPLATE
    assert ("up", "-d") in calls.compose  # everything else runs


def test_an_ordinary_own_service_just_comes_along(
    old: Path, new: Moved, calls: Calls, capsys: pytest.CaptureFixture[str]
) -> None:
    (old / "compose.custom.yaml").write_text(OWN)
    calls.configs = ({}, {"services": {"helper": {"image": "example"}}})
    code, home = new()
    assert code == 0 and (home / "compose.custom.yaml").read_text() == OWN
    assert "Eigene Dienste in der Sicherung: helper." in capsys.readouterr().out


@pytest.mark.parametrize("yes", [True, False])
def test_a_person_decides(
    old: Path, tmp_path: Path, calls: Calls, monkeypatch: pytest.MonkeyPatch, yes: bool
) -> None:
    file = pack(old, tmp_path).rename(tmp_path / "before.tar.gz")
    (old / "compose.custom.yaml").write_text(OWN)
    changed = pack(old, tmp_path)
    privileged(calls)
    assert run(old, "-y", "restore", str(file)) == 0  # there is none in it
    _later(old)
    asked = answers(monkeypatch, yes)
    monkeypatch.setattr(Console, "interactive", True, raising=False)
    monkeypatch.setattr(Console, "__init__", lambda self, **kw: setattr(self, "assume_yes", False))
    assert run(old, "restore", str(changed)) == 0
    assert [q for q in asked if q.startswith("Hast du das so eingerichtet")]
    assert ((old / "compose.custom.yaml").read_text() == OWN) is yes
    asked.clear()
    if yes:  # the same file as before: nothing to ask
        _later(old)
        assert run(old, "restore", str(changed)) == 0
        assert not [q for q in asked if q.startswith("Hast du")]


def _later(home: Path) -> None:
    """What a restore put aside is named after the second it happened in."""
    for kept in home.glob(".arr-before-*"):
        kept.rename(home.parent / f"earlier-{time.monotonic_ns()}")


def test_a_link_in_the_place_of_a_folder(
    old: Path, new: Moved, tmp_path: Path, calls: Calls, capsys: pytest.CaptureFixture[str]
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    shutil.rmtree(old / "config" / "radarr", ignore_errors=True)
    (old / "config" / "radarr").symlink_to(outside)
    code, home = new()
    seen = capsys.readouterr()
    assert code == 1 and f"  radarr führt nach {outside}" in seen.out
    assert "Mit diesen Links stelle ich nichts wieder her" in seen.err
    assert not home.exists() and list(outside.iterdir()) == []


def repack(file: Path, target: Path, **changes: str) -> Path:
    """The same backup with other values in ``.env`` or in the manifest (``manifest_…``)."""
    with tarfile.open(file) as before, tarfile.open(target, "w:gz") as after:
        for member in before:
            source = before.extractfile(member) if member.isfile() else None
            if member.name == backup.MANIFEST and source:
                values = json.loads(source.read())
                more = {k[9:]: v for k, v in changes.items() if k.startswith("manifest_")}
                source = _content(member, json.dumps({**values, **more}))
            elif member.name == "arr/.env" and source:
                env = envfile.parse(source.read().decode())
                env.update({k: v for k, v in changes.items() if k.isupper()})
                source = _content(member, envfile.render(env, []))
            after.addfile(member, source)
    return target


def _content(member: tarfile.TarInfo, text: str) -> Any:
    member.size = len(text.encode())
    return io.BytesIO(text.encode())


@pytest.mark.parametrize(
    "changes, says",
    [
        ({"manifest_config": "../../etc/cron.d"}, "den arr nicht nimmt"),
        ({"manifest_config": "/etc/cron.d"}, "den arr nicht nimmt"),
        ({"manifest_config": "", "CONFIG_ROOT": "/etc/cron.d"}, "/etc/cron.d nehme ich nicht"),
        ({"manifest_config": "", "CONFIG_ROOT": "/root/.ssh"}, "/root/.ssh nehme ich nicht"),
        ({"manifest_config": "", "CONFIG_ROOT": "/var/run/x"}, "/var/run/x nehme ich nicht"),
        ({"manifest_config": "", "CONFIG_ROOT": "x/y"}, "x/y nehme ich nicht"),
        ({"MEDIA_ROOT": "/"}, "/ nehme ich nicht als Ordner für die Medien"),
        ({"manifest_config": "", "CONFIG_ROOT": "{full}"}, "ist schon etwas (mine)"),
    ],
    ids=str,
)
def test_where_it_goes_is_not_up_to_the_backup(
    old: Path,
    tmp_path: Path,
    calls: Calls,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    changes: Dict[str, str],
    says: str,
) -> None:
    full = tmp_path / "full"
    full.mkdir()
    (full / "mine").write_text("x")
    changes = {k: v.format(full=full) for k, v in changes.items()}
    file = repack(pack(old, tmp_path), tmp_path / "changed.tar.gz", **changes)
    shutil.move(str(old), str(tmp_path / "old-server"))
    at(monkeypatch, NEW)
    assert run(tmp_path / "new" / "arr", "-y", "restore", str(file), "--no-start") == 1
    assert says in capsys.readouterr().err
    assert not (tmp_path / "new").exists() and os.listdir(full) == ["mine"]


# --- the checksum --------------------------------------------------------------------------------


def test_the_checksum(
    old: Path, tmp_path: Path, calls: Calls, capsys: pytest.CaptureFixture[str]
) -> None:
    file = pack(old, tmp_path, "--move")
    total = hashlib.sha256(file.read_bytes()).hexdigest()
    out = capsys.readouterr().out
    assert f"Prüfsumme (SHA-256): {total}" in out
    assert f"--restore {file.name} --sha256 {total}" in out
    assert run(old, "-y", "restore", str(file), "--sha256", total.upper()) == 0
    _later(old)
    changed = repack(file, tmp_path / "changed.tar.gz", TZ="Europe/Paris")
    assert run(old, "-y", "restore", str(changed), "--sha256", total) == 1
    assert "die Prüfsumme stimmt nicht" in capsys.readouterr().err
    assert run(old, "-y", "restore", str(old), "--sha256", total) == 1


def test_a_file_that_is_exchanged_after_the_first_look(tmp_path: Path) -> None:
    file = archive(tmp_path / "a.tar.gz", ("arr",), ("arr/x", "y"))
    good = backup.sum_of(file)
    for number, (checksum, fine) in enumerate([(good, True), ("0" * 64, False)]):
        stage = tmp_path / f"stage-{number}"
        stage.mkdir()
        if fine:
            backup.unpack(file, Manifest(), stage, None, checksum=checksum)
            assert (stage / "x").read_text() == "y"
        else:
            with pytest.raises(UserError, match="Prüfsumme"):
                backup.unpack(file, Manifest(), stage, None, checksum=checksum)


def test_a_backup_where_the_services_write(
    old: Path, tmp_path: Path, calls: Calls, capsys: pytest.CaptureFixture[str]
) -> None:
    pack(old, tmp_path)
    assert "schreiben auch die Dienste" not in capsys.readouterr().out
    media = Path(envfile.read(old / ".env")["MEDIA_ROOT"])
    for folder in (media, old / "config"):
        assert run(old, "backup", str(folder)) == 0
        assert "schreiben auch die Dienste" in capsys.readouterr().out


def test_an_update_under_way_does_not_come_along(tmp_path: Path) -> None:
    """It would name a folder that root copies from."""
    file = archive(
        tmp_path / "a.tar.gz",
        ("arr",), ("arr/updater",), ("arr/updater/journal.json", "{}"), ("arr/updaters", "x"),
    )  # fmt: skip
    assert [p.name for p in put(file, tmp_path).iterdir()] == ["updaters"]


# --- what stops a backup -------------------------------------------------------------------------


def test_folders_without_end_are_named(tmp_path: Path) -> None:
    here = tmp_path / "arr" / "config" / "radarr" / "a"
    deep = here
    for _ in range(105):
        deep = deep / "a"
    deep.mkdir(parents=True)
    with pytest.raises(UserError, match="config/radarr/a stecken mehr als 100 Ordner"):
        backup.measure([(tmp_path / "arr", "arr")])


def test_a_file_that_only_says_it_is_huge(tmp_path: Path) -> None:
    file = tmp_path / "x.db"
    file.write_bytes(b"x")
    os.truncate(file, 10 * 1000**4)
    try:
        with pytest.raises(UserError, match="gibt sich als 10000 GB groß aus"):
            backup.measure([(tmp_path, "arr")])
    finally:
        file.unlink()  # `docker build --target check` would pack all of it into its layer
