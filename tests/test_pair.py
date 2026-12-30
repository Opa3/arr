"""``arr pair`` with two servers in two folders and a third folder as the NAS. Docker and systemd
are played, everything between them is real: the files, the copies, the marker on the NAS."""

# ruff: noqa: F811  (the fixtures of test_cli.py are imported and asked for by name)

from __future__ import annotations

import errno
import json
import os
import shlex
import signal
import stat
import subprocess
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Set

import pytest

from arrcli import (
    backrest,
    envfile,
    gate,
    nas,
    notify,
    pair,
    paircli,
    paircopy,
    pairjobs,
    pairservice,
    pairwatch,
    safeupdate,
    systemd,
    updater,
)
from arrcli.cli import main
from arrcli.config import Home
from arrcli.context import Context
from arrcli.docker import Docker
from arrcli.pair import LEASE, WISH, Box, Local, Member, Seal
from arrcli.paircopy import Index, Shelf
from arrcli.pairwatch import (
    ACTIVE,
    BRINGING,
    HANDING,
    NO_DOCKER,
    OFF,
    RUNNING,
    STANDBY,
    Done,
    begin,
)
from arrcli.ui import Console, UserError
from test_cli import Calls, calls  # noqa: F401  (a fixture)

pytestmark = pytest.mark.skipif(not Seal.available(), reason="openssl is not installed")

RADARR = "lscr.io/linuxserver/radarr:latest"


class Server:
    """One of the two: its folder of arr, its ``/run``, its docker."""

    def __init__(self, lab: Lab, name: str) -> None:
        self.lab, self.name, self.host = lab, name, name
        self.path = lab.folder / name / "arr"
        self.states: Dict[str, str] = {}
        """Its containers: running or exited."""
        self.images = {RADARR: "radarr@sha256:1"}
        self.brought: List[str] = []
        self.dropped: List[str] = []
        self.held: Set[str] = set()
        """Images that a container still has."""
        self.devices: List[Any] = []
        self.networks: List[Any] = []
        """Those of others."""
        self.broken: Dict[str, str] = {}
        """Services that do not start, and what docker says."""
        self.docker = True
        """It answers."""
        self.systemd = lab.folder / name / "systemd"

    def here(self) -> Server:
        """From now on this is the server where everything happens."""
        patch = self.lab.patch
        patch.setenv("ARR_PAIR_RUN", str(self.lab.folder / self.name / "run"))
        patch.setenv("ARR_SYSTEMD_DIR", str(self.systemd))
        patch.setattr("arrcli.paircli.platform.node", lambda: self.host)
        self.lab.now = self
        return self

    def arr(self, *args: str) -> int:
        self.here()
        return main(["--home", str(self.path), "-y", *args])

    def job(self, name: str, *args: str) -> str:
        """What the watcher starts. Returns the notes."""
        self.here()
        if name == "start":
            gate.open_gate()
        elif name in ("stop", "final"):
            gate.close_gate()
        elif name in ("bring", "practice"):
            args = (self.lab.lease()["copy"],)
        home = Home(self.path)
        notes = pairjobs.run(Context(home, Console(True), Docker(home)), name, list(args))
        if name in ("copy", "final"):
            self.lab.sign(self)
        return " ".join(notes)

    @property
    def local(self) -> Local:
        return Local(Home(self.path))

    @property
    def member(self) -> Member:
        return self.local.member()

    @property
    def env(self) -> Dict[str, str]:
        return envfile.read(self.path / ".env")

    @property
    def running(self) -> Set[str]:
        return {name for name, state in self.states.items() if state == "running"}

    def config(self, name: str) -> Path:
        file = self.path / "config" / name
        file.parent.mkdir(parents=True, exist_ok=True)
        return file

    def status(self, **values: Any) -> None:
        """What its watcher says about it."""
        self.here()
        member = self.member
        copy = self.local.load("copy.json")
        pair.save_status({
            "at": pair.clock(), "up": 600, "name": member.name, "id": member.id, "term": 1,
            "role": STANDBY,
            "phase": "", "job": "", "why": "", "trouble": "", "problem": "", "newest": "",
            "quiet": 0, "holder": "", "copy": copy, "peer": {}, **values,
        })  # fmt: skip

    def seen(self, **values: Any) -> Dict[str, Any]:
        """This one as the other server sees it."""
        return {"id": self.member.id, "name": self.member.name, "role": STANDBY, "phase": "",
                "problem": "", "arr": paircli.__version__, "age": 3, "fresh": True,
                **values}  # fmt: skip


class Lab:
    def __init__(self, folder: Path, patch: pytest.MonkeyPatch, calls: Calls) -> None:
        self.folder, self.patch, self.calls = folder, patch, calls
        self.media = folder / "media"
        self.media.mkdir()
        self.one, self.two = Server(self, "nas1"), Server(self, "nas2")
        self.now = self.one
        self.met = True  # the first server sees the second one
        self.watchers: List[str] = []
        self.mounts("nfs4", "nas:/media")

    def mounts(self, kind: str = "", source: str = "") -> None:
        """What the servers have mounted: ``/run``, and the media if there is a ``kind``."""
        lines = ["1 0 8:1 / / rw - ext4 /dev/sda1 rw", f"2 1 0:2 / {self.folder} rw - tmpfs run rw"]
        if kind:
            lines.append(f"3 2 0:3 / {self.media} rw - {kind} {source} rw")
        (self.folder / "mountinfo").write_text("\n".join(lines) + "\n")

    @property
    def shared(self) -> Path:
        return self.media / gate.FOLDER

    def lease(self) -> Dict[str, Any]:
        found = self.one.member.seal.read(LEASE, (self.shared / LEASE).read_bytes())
        assert found
        return found

    def sign(self, server: Server) -> None:
        """What the watcher does after each copy: the marker names the newest one."""
        member, term = server.member, server.local.load("lead.json").get("term", 1)
        lease = {**self.lease(), "server": member.id, "name": member.name, "term": term,
                 "copy": server.local.load("copy.json")["name"]}  # fmt: skip
        (self.shared / LEASE).write_bytes(member.seal.sign(LEASE, lease))

    def change_over(self, old: Server, new: Server) -> str:
        """What the watchers do for ``arr pair switch``."""
        old.job("final")
        new.job("bring")
        term = new.local.load("lead.json").get("term", 1) + 1
        for server in (old, new):
            server.local.save("lead.json", {"term": term})
        return new.job("start", "taken")

    def fail_over(self, old: Server, new: Server) -> str:
        """The old one is gone without a word."""
        old.here()
        gate.close_gate()  # after a crash there is nothing left in /run
        old.states = dict.fromkeys(old.states, "exited")
        new.job("bring")
        new.local.save("lead.json", {"term": new.local.load("lead.json").get("term", 1) + 1})
        return new.job("start", "taken")


@pytest.fixture
def lab(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, calls: Calls) -> Lab:
    lab = Lab(tmp_path, monkeypatch, calls)
    for name, value in (
        ("ARR_MOUNTINFO", tmp_path / "mountinfo"), ("ARR_FSTAB", tmp_path / "fstab"),
        ("ARR_NAS_DIR", tmp_path / "etc"), ("TMPDIR", tmp_path),
    ):  # fmt: skip
        monkeypatch.setenv(name, str(value))
    monkeypatch.setattr("arrcli.paircli.os.geteuid", lambda: 0)
    # The folders of a test belong to whoever runs it, so that one has to be the user on the NAS.
    monkeypatch.setattr(
        Box, "of", classmethod(lambda cls, media, _, mount: cls(media / gate.FOLDER, None, mount))
    )
    monkeypatch.setattr("arrcli.paircli.time.sleep", lambda _s: None)
    monkeypatch.setattr("arrcli.backupcli._addresses", lambda docker: [f"{lab.now.name}.example"])
    monkeypatch.setattr("arrcli.commands._ports_in_use", lambda ports: [])

    def switch_on(home: Home) -> None:
        lab.watchers.append(f"{lab.now.name} on")
        pairservice.unit_file().parent.mkdir(exist_ok=True)
        pairservice.unit_file().write_text(pairservice.unit_text(home))
        if gate.is_open():
            lab.now.status(role=ACTIVE, phase=RUNNING)
        else:
            seen = lab.one.seen(role=ACTIVE, phase=RUNNING, sees=lab.now.member.id)
            lab.now.status(holder="nas1", peer=seen if lab.met else {})

    def switch_off() -> None:
        lab.watchers.append(f"{lab.now.name} off")
        pairservice.unit_file().unlink(missing_ok=True)

    monkeypatch.setattr(pairservice, "available", lambda: True)
    monkeypatch.setattr(pairservice, "switch_on", switch_on)
    monkeypatch.setattr(pairservice, "switch_off", switch_off)

    def compose(self: Docker, *args: str, capture: bool = False, check: bool = True) -> str:
        calls.compose.append(args)
        named = [a for a in args[1:] if not a.startswith("-")]
        if args[0] in Docker.STARTING:
            gate.require_open(self.home.path)
            if gate.paired(self.home.path):
                assert self._write_override(starting=True)
            named = named or self.home.load_state().services()
            for name in named:
                if name in lab.now.broken:
                    raise UserError(f"docker compose: Code 1.\n{lab.now.broken[name]}")
            lab.now.states.update(dict.fromkeys(named, "running"))
        elif args == ("config", "--services"):
            own = self.home.custom_services()
            return "\n".join([*self.home.load_state().services(), *own[:1]])
        elif args[0] == "stop":
            lab.now.states.update(dict.fromkeys(named or lab.now.states, "exited"))
        elif args[0] == "down":
            lab.now.states.clear()
        return ""

    def binds(self: Docker) -> Dict[str, Any]:
        names = [*self.home.load_state().services(), *self.home.custom_services()]
        return {name: [(str(lab.media), "/data")] if name == "radarr" else [] for name in names}

    def halt(self: Docker, seconds: int = 20) -> None:
        lab.now.states = dict.fromkeys(lab.now.states, "exited")

    def bring_image(self: Docker, name: str, address: str) -> None:
        lab.now.images[name] = address
        lab.now.brought.append(address)

    def drop_image(self: Docker, number: str) -> bool:
        if number not in lab.now.held:
            lab.now.dropped.append(number)
        return number not in lab.now.held

    def containers(self: Docker, running: bool = False) -> List[str]:
        if not lab.now.docker:
            raise UserError("Cannot connect to the Docker daemon")
        return []

    for name, fake in (
        ("compose", compose), ("halt", halt), ("bring_image", bring_image),
        ("drop_image", drop_image), ("project_containers", containers),
        ("ps_text", lambda _: "".join(f"{n}|{s}||{n}\n" for n, s in lab.now.states.items())),
        ("running", lambda _: sorted(lab.now.running)),
        ("running_services", lambda _: sorted(lab.now.running)),
        ("images", lambda _: dict(lab.now.images)),
        ("digest_of", lambda _, name: lab.now.images.get(name)),
        ("devices", lambda _: lab.now.devices),
        ("_binds", binds),
        ("other_networks", lambda _: lab.now.networks),
        ("container_state", lambda _, name: (lab.now.states.get(name, "missing"), "")),
    ):  # fmt: skip
        monkeypatch.setattr(Docker, name, fake)
    return lab


@pytest.fixture
def installed(lab: Lab) -> Lab:
    """nas1 has everything, alone."""
    lab.patch.setenv("ARR_NEWT_SECRET", "secret-of-nas1")
    assert lab.one.arr(
        "install", "--packages", "movies,newt", "--media-dir", str(lab.media), "--no-start",
        "--puid", "1000", "--pgid", "1000", "--tz", "Europe/Berlin", "--newt-id", "site-of-nas1",
        "--newt-endpoint", "https://pangolin.example.com",
    ) == 0  # fmt: skip
    lab.one.states = dict.fromkeys(Home(lab.one.path).load_state().services(), "running")
    lab.one.config("radarr/config.xml").write_text("<ApiKey>one</ApiKey>")
    return lab


@pytest.fixture
def first(installed: Lab) -> Lab:
    """nas1 is one of a pair since a moment ago."""
    assert installed.one.arr("pair", "setup") == 0
    installed.one.job("start")
    installed.one.job("copy")
    return installed


def join(lab: Lab, *args: str, code: str = "", puid: int = 1000) -> int:
    lab.patch.setenv("ARR_PAIR_CODE", code or lab.one.member.key)
    return lab.two.arr("pair", "join", "--puid", str(puid), "--pgid", "1000",
                       "--media-dir", str(lab.media), *args)  # fmt: skip


@pytest.fixture
def both(first: Lab) -> Lab:
    first.patch.setenv("ARR_NEWT_SECRET", "secret-of-nas2")
    assert join(first, "--newt-id", "site-of-nas2") == 0
    return first


Capture = pytest.CaptureFixture


# --- the first server ----------------------------------------------------------------------------


def test_setup(installed: Lab, capsys: Capture[str]) -> None:
    one = installed.one
    capsys.readouterr()
    assert one.arr("pair", "setup") == 0
    out = capsys.readouterr().out
    member = one.member
    assert member.name == "nas1" and member.owner == [1000, 1000]
    assert member.own["NEWT_ID"] == "site-of-nas1" and member.own["MEDIA_ROOT"]
    assert stat.S_IMODE(one.local.member_file.stat().st_mode) == 0o600
    assert stat.S_IMODE(one.local.folder.stat().st_mode) == 0o700
    lease = installed.lease()
    assert (lease["term"], lease["server"], lease["state"]) == (1, member.id, "held")
    assert gate.is_open() and installed.watchers == ["nas1 on"]
    assert member.key in out and "--puid 1000 --pgid 1000" in out
    assert "secret-of-nas1" not in out


def test_the_services_get_the_gate(first: Lab) -> None:
    text = (first.one.path / gate.OVERRIDE).read_text()
    assert text.count(f'target: "{gate.INSIDE}"') == len(first.one.states) > 2
    assert text.count("create_host_path: false") == text.count(f'source: "{gate.gate()}"')


@pytest.mark.skipif(os.geteuid() != 0, reason="only root looks")
def test_no_service_sees_the_folder_on_the_nas(first: Lab, capsys: Capture[str]) -> None:
    file = first.one.path / gate.OVERRIDE
    assert file.read_text().count('target: "/data/.arr-pair"') == 1
    os.rename(first.shared, first.media / "elsewhere")  # or Docker would make a new one there
    first.one.job("start")
    assert "/data/.arr-pair" not in file.read_text()


def test_setup_needs_the_media_on_a_third_device(installed: Lab, capsys: Capture[str]) -> None:
    installed.mounts()
    assert installed.one.arr("pair", "setup") == 1
    assert "arr nas setup" in capsys.readouterr().err
    assert not gate.paired(installed.one.path)
    installed.mounts("ceph", "10.0.0.1:/")  # arr does not know it as a network, the person does
    assert installed.one.arr("pair", "setup", "--shared") == 0


@pytest.mark.parametrize(
    ("what", "value", "says"),
    [
        ("arrcli.paircli.os.geteuid", lambda: 1000, "sudo arr pair"),
        ("arrcli.pairservice.available", lambda: False, "systemd"),
        ("arrcli.pair.Seal.available", staticmethod(lambda: False), "openssl"),
        ("arrcli.docker.Docker.problems", staticmethod(lambda: ["Docker fehlt."]), "Docker fehlt"),
    ],
    ids=["root", "systemd", "openssl", "docker"],
)
def test_setup_needs(
    installed: Lab, capsys: Capture[str], what: str, value: Any, says: str
) -> None:
    installed.patch.setattr(what, value)
    assert installed.one.arr("pair", "setup") == 1
    assert says in capsys.readouterr().err
    assert not gate.paired(installed.one.path) and not installed.shared.exists()


def test_setup_needs_a_run_that_forgets(installed: Lab, capsys: Capture[str]) -> None:
    """After a reboot nothing may be left of the gate."""
    text = (installed.folder / "mountinfo").read_text().replace("tmpfs run", "ext4 /dev/sda2")
    (installed.folder / "mountinfo").write_text(text)
    assert installed.one.arr("pair", "setup") == 1
    assert "tmpfs" in capsys.readouterr().err


def test_setup_leaves_nothing_behind_if_the_watcher_does_not_start(installed: Lab) -> None:
    def broken(home: Home) -> None:
        raise UserError("systemd nimmt den Wächter nicht an")

    installed.patch.setattr(pairservice, "switch_on", broken)
    assert installed.one.arr("pair", "setup") == 1
    assert not gate.paired(installed.one.path) and not gate.is_open()


def test_setup_only_once(first: Lab, capsys: Capture[str]) -> None:
    assert first.one.arr("pair", "setup") == 1
    assert "gehört schon zu einem Paar" in capsys.readouterr().err


def test_setup_asks_before_it_deletes_another_pair(installed: Lab, capsys: Capture[str]) -> None:
    installed.shared.mkdir()
    (installed.shared / "lease").write_text("of two other servers")
    one = installed.one.here()
    # Without -y and without a terminal the answer to a dangerous question is no.
    installed.patch.setattr(Console, "confirm", lambda self, text, default=True: default)
    assert main(["--home", str(one.path), "pair", "setup"]) == 1
    assert "es ist nichts geändert" in capsys.readouterr().err
    assert (installed.shared / "lease").read_text() == "of two other servers"


def test_what_the_person_had_stopped_stays_off(installed: Lab) -> None:
    installed.one.states["radarr"] = "exited"
    assert installed.one.arr("pair", "setup") == 0
    installed.one.job("start")
    assert installed.one.states["radarr"] == "exited" and "prowlarr" in installed.one.running


# --- the second one ------------------------------------------------------------------------------


def test_join(both: Lab, capsys: Capture[str]) -> None:
    one, two = both.one, both.two
    assert two.config("radarr/config.xml").read_text() == "<ApiKey>one</ApiKey>"
    assert Home(two.path).load_state().services() == Home(one.path).load_state().services()
    assert two.env["CONFIG_ROOT"] == str(two.path / "config")
    assert (two.env["NEWT_ID"], two.env["NEWT_SECRET"]) == ("site-of-nas2", "secret-of-nas2")
    assert (one.env["NEWT_ID"], one.env["NEWT_SECRET"]) == ("site-of-nas1", "secret-of-nas1")
    same = set(one.env) - {"CONFIG_ROOT", "NEWT_ID", "NEWT_SECRET"}
    assert {k: two.env.get(k) for k in same} == {k: one.env[k] for k in same}
    assert not two.states and not gate.is_open()  # nothing runs here
    assert both.watchers == ["nas1 on", "nas2 on"]
    assert two.member.id != one.member.id and two.member.key == one.member.key


def test_join_while_the_first_server_is_away(first: Lab, capsys: Capture[str]) -> None:
    first.met = False
    assert join(first) == 0
    assert "nas1 meldet sich gerade nicht. Bleibt es so, übernimmt nas2." in capsys.readouterr().out


def test_join_with_the_wrong_code(first: Lab, capsys: Capture[str]) -> None:
    code = first.one.member.key
    assert join(first, code=code[:-1] + ("A" if code[-1] != "A" else "B")) == 1
    assert "kein Kopplungscode" in capsys.readouterr().err
    assert join(first, code=pair.code_of(b"x" * 32)) == 1
    assert "gehört nicht zu dem Paar" in capsys.readouterr().err
    assert not gate.paired(first.two.path)


def test_join_without_a_pair_on_the_nas(first: Lab, capsys: Capture[str]) -> None:
    os.rename(first.shared, first.media / "elsewhere")
    assert join(first) == 1
    assert "liegt kein Paar" in capsys.readouterr().err


def test_join_with_other_ids(first: Lab, capsys: Capture[str]) -> None:
    assert join(first, puid=1001) == 1
    assert "--puid 1000 --pgid 1000" in capsys.readouterr().err


def test_join_only_where_nothing_is(first: Lab, capsys: Capture[str]) -> None:
    first.patch.setenv("ARR_PAIR_CODE", first.one.member.key)
    pairservice.unit_file().unlink()
    first.one.local.drop()
    assert first.one.arr("pair", "join") == 1
    assert "schon eingerichtet" in capsys.readouterr().err


def test_join_can_be_done_again(first: Lab) -> None:
    """The internet broke off while the images came."""

    def broken(self: Docker, name: str, address: str) -> None:
        raise KeyboardInterrupt

    fine = Docker.bring_image
    first.two.images = {}
    first.patch.setattr(Docker, "bring_image", broken)
    assert join(first) != 0
    assert gate.paired(first.two.path) and "nas2 on" not in first.watchers
    first.patch.setattr(Docker, "bring_image", fine)
    assert join(first) == 0
    assert first.two.images == first.one.images


def test_a_second_server_that_broke_is_replaced(first: Lab, capsys: Capture[str]) -> None:
    file = pair.server_file("0123abcd")
    old = first.shared / file
    old.write_bytes(first.one.member.seal.sign(file, {"name": "nas9"}))
    first.patch.setattr(Console, "confirm", lambda self, text, default=True: False)
    assert join(first) == 1
    assert "schon einen zweiten Server: nas9" in capsys.readouterr().out
    assert old.exists() and not first.two.path.exists()
    first.patch.setattr(Console, "confirm", lambda self, text, default=True: True)
    assert join(first) == 0
    assert not old.exists()


def test_a_file_like_that_of_a_server(first: Lab, capsys: Capture[str]) -> None:
    """Everybody can make one. Only what is signed is a server."""
    for number in range(20):
        (first.shared / pair.server_file(f"{number:08x}")).write_text("x")
    capsys.readouterr()
    assert join(first) == 0
    assert "schon einen zweiten Server" not in capsys.readouterr().out


def test_after_a_join_to_another_pair(first: Lab) -> None:
    """It broke off, and what is known there of the copies has nothing to do with this pair."""
    local = Local(Home(first.two.path))
    local.save_member(Member("0" * 8, "old", pair.code_of(b"x" * 32)))
    Shelf(local).save(Index(name="index-000009-000009"), {})
    assert join(first) == 0
    assert first.two.config("radarr/config.xml").read_text() == "<ApiKey>one</ApiKey>"


def test_two_servers_with_the_same_name(first: Lab, capsys: Capture[str]) -> None:
    assert join(first, "--name", "nas1") == 1
    assert "heißt schon der andere" in capsys.readouterr().err
    first.two.host = "nas1.example.com"  # that both are called so is nobody's fault
    assert join(first) == 0
    assert first.two.member.name == "nas1-2"


# --- newt, one site for each -------------------------------------------------------------------


def test_newt_without_a_login_of_its_own_stays_off(first: Lab, capsys: Capture[str]) -> None:
    first.patch.delenv("ARR_NEWT_SECRET")
    assert join(first) == 0
    assert "Ohne eigene Site startet Newt hier nicht" in capsys.readouterr().out
    two = first.two
    assert two.env["NEWT_ID"] == pairjobs.MISSING  # never the login of the other server
    said = first.fail_over(first.one, two)
    assert "eigene Site in Pangolin" in said
    assert "newt" not in two.running and "radarr" in two.running


def test_the_login_can_come_later(first: Lab) -> None:
    first.patch.delenv("ARR_NEWT_SECRET")
    assert join(first) == 0
    two = first.two
    assert two.arr("config", "set", "NEWT_ID", "site-of-nas2") == 0
    first.patch.setattr("arrcli.commands._secret_value", lambda *_: "secret-of-nas2")
    assert two.arr("config", "set", "NEWT_SECRET") == 0
    first.fail_over(first.one, two)
    assert two.env["NEWT_SECRET"] == "secret-of-nas2" and "newt" in two.running


# --- copies, there and back --------------------------------------------------------------------


def test_the_other_server_takes_over(both: Lab) -> None:
    one, two = both.one, both.two
    one.config("radarr/config.xml").write_text("<ApiKey>newer</ApiKey>")
    one.job("copy")
    assert both.fail_over(one, two) == ""
    assert two.running == set(Home(two.path).load_state().services())
    assert two.config("radarr/config.xml").read_text() == "<ApiKey>newer</ApiKey>"


def test_and_back_again(both: Lab) -> None:
    one, two = both.one, both.two
    both.change_over(one, two)
    assert not one.running
    two.config("radarr/config.xml").write_text("<ApiKey>changed on nas2</ApiKey>")
    both.change_over(two, one)
    assert one.config("radarr/config.xml").read_text() == "<ApiKey>changed on nas2</ApiKey>"
    assert one.env["NEWT_ID"] == "site-of-nas1" and not two.running
    assert not list(one.local.folder.glob("before-*"))  # everything was in a copy


def test_what_no_copy_had_is_kept(both: Lab) -> None:
    """nas1 fails right after a change, and comes back when nas2 has the lead."""
    one, two = both.one, both.two

    def fail_after(change: str) -> List[Path]:
        one.config("radarr/config.xml").write_text(f"<ApiKey>{change}</ApiKey>")
        both.fail_over(one, two)
        two.job("copy")
        one.job("stop")
        one.job("practice")
        assert one.config("radarr/config.xml").read_text() == "<ApiKey>one</ApiKey>"
        return list(one.local.folder.glob("before-*/config/radarr/config.xml"))

    kept = fail_after("not in a copy")
    assert [file.read_text() for file in kept] == ["<ApiKey>not in a copy</ApiKey>"]
    one.job("practice")  # nothing new to keep, and that stays
    assert kept[0].exists()
    kept[0].parents[2].rename(one.local.folder / "before-2026-01-01-000000")
    both.change_over(two, one)
    kept = fail_after("not in a copy either")  # only the newest: they may be big
    assert [file.read_text() for file in kept] == ["<ApiKey>not in a copy either</ApiKey>"]


def test_a_copy_never_goes_over_running_services(both: Lab) -> None:
    both.one.here()
    with pytest.raises(UserError, match="Hier laufen die Dienste"):
        both.one.job("bring")


def test_a_broken_copy(both: Lab) -> None:
    """Then the one before is better than none."""
    one, two = both.one, both.two
    one.config("radarr/config.xml").write_text("<ApiKey>newest</ApiKey>")
    one.job("copy")
    newest = sorted(both.shared.glob("index-*"))[-1]
    *data, last = newest.read_bytes()
    newest.write_bytes(bytes([*data, last ^ 1]))
    said = two.job("bring")
    assert "beschädigt" in said
    assert two.config("radarr/config.xml").read_text() == "<ApiKey>one</ApiKey>"


def test_no_copy_at_all(both: Lab) -> None:
    for file in both.shared.glob("index-*"):
        file.unlink()
    said = both.two.job("bring")  # what came the last time is here
    assert "Sie fehlt auf dem NAS. Hier bleibt es bei der von" in said
    both.two.local.save("bringing.json", {"name": "index-000001-000002"})  # half of the next one
    with pytest.raises(UserError, match="fehlt die neueste Kopie"):
        both.two.job("bring")
    (both.two.local.folder / "bringing.json").unlink()
    (both.two.local.folder / "index.z").unlink()
    with pytest.raises(UserError, match="fehlt die neueste Kopie"):
        both.two.job("bring")


def test_names_that_look_newer(both: Lab) -> None:
    """The marker says which copy is the newest one."""
    one, two = both.one, both.two
    one.config("radarr/config.xml").write_text("<ApiKey>new</ApiKey>")
    one.job("copy")
    for number in (3, 4, 5, 999999):
        (both.shared / f"index-000001-{number:06d}").write_bytes(b"x" * 100)
        (both.shared / f"index-000009-{number:06d}").write_bytes(b"")
    assert two.job("bring") == ""
    assert two.config("radarr/config.xml").read_text() == "<ApiKey>new</ApiKey>"


def test_a_copy_that_the_marker_does_not_know_yet(both: Lab) -> None:
    """The active server failed in the seconds between the two."""
    one, two = both.one, both.two
    before = both.lease()
    one.config("radarr/config.xml").write_text("<ApiKey>new</ApiKey>")
    one.job("copy")
    (both.shared / LEASE).write_bytes(one.member.seal.sign(LEASE, before))
    assert two.job("bring") == ""
    assert two.config("radarr/config.xml").read_text() == "<ApiKey>new</ApiKey>"


def test_a_damaged_pack(both: Lab) -> None:
    """The other server can see that it is damaged, and only the active one can make it again."""
    one, two = both.one, both.two
    one.config("radarr/config.xml").write_text("<ApiKey>new</ApiKey>")
    one.job("copy")
    index = Shelf(one.local).index()
    pack = both.shared / index.pieces[index.files["config/radarr/config.xml"][6][0]][0]
    data = pack.read_bytes()
    pack.write_bytes(data[:-1] + bytes([data[-1] ^ 1]))
    said = two.job("bring")
    assert "Ein Teil der Kopie auf dem NAS ist beschädigt. Genommen ist die von" in said
    assert not (two.local.folder / "bringing.json").exists()  # nothing has changed here
    assert pack.exists()  # at a takeover there is nobody who could make it again
    two.job("practice")
    assert not pack.exists()
    one.job("copy")
    assert two.job("practice") == ""
    assert two.config("radarr/config.xml").read_text() == "<ApiKey>new</ApiKey>"


def test_the_services_went_on_here(both: Lab) -> None:
    """The other server took the lead, could do nothing with it and gave it back."""
    one = both.one
    file = one.config("radarr/config.xml")
    file.write_text("<ApiKey>after the copy</ApiKey>")
    one.job("stop")
    assert one.job("bring") == ""
    assert file.read_text() == "<ApiKey>after the copy</ApiKey>"
    assert not list(one.local.folder.glob("before-*"))
    lease = {**both.lease(), "copy": "index-000002-000002"}  # what it made is gone
    (both.shared / LEASE).write_bytes(one.member.seal.sign(LEASE, lease))
    assert "Hier bleibt es bei der von" in one.job("bring")
    assert file.read_text() == "<ApiKey>after the copy</ApiKey>"


def test_a_note_says_no_name_of_a_file(both: Lab, capsys: Capture[str]) -> None:
    """It goes to the phone, through somebody else's server."""
    one = both.one
    for name in ("Some.Film.db", "Another.Film.db"):
        one.config(f"sabnzbd/{name}").write_bytes(b"SQLite format 3\0" + b"x" * 5000)
    capsys.readouterr()
    said = one.job("copy")
    assert "sabnzbd (2 Dateien)" in said and "Film" not in said
    assert "sabnzbd/Some.Film.db" in capsys.readouterr().out  # for the journal


def test_an_old_copy_put_back(both: Lab) -> None:
    """Its signature is right, and whoever has kept it gets an old state on the other server."""
    one, two = both.one, both.two

    def copies() -> Dict[str, bytes]:
        names = [*both.shared.glob("index-*"), *both.shared.glob("pack-*")]
        return {file.name: file.read_bytes() for file in names}

    old = copies()
    one.config("radarr/config.xml").write_text("<ApiKey>new</ApiKey>")
    one.job("copy")
    assert two.job("bring") == ""
    new = copies()
    for name in new:
        (both.shared / name).unlink()
    for name, data in old.items():
        (both.shared / name).write_bytes(data)
    assert "Sie fehlt auf dem NAS. Hier bleibt es bei der von" in two.job("bring")
    assert two.config("radarr/config.xml").read_text() == "<ApiKey>new</ApiKey>"
    for name, data in new.items():
        (both.shared / name).write_bytes(data)
    assert two.job("bring") == ""


def test_a_command_waits_for_the_copy(both: Lab) -> None:
    home, held, late = Home(both.one.path), threading.Event(), threading.Event()

    def copy() -> None:
        with safeupdate.undisturbed(home):
            held.set()
            late.wait(20)

    thread = threading.Thread(target=copy)
    thread.start()
    assert held.wait(20)
    threading.Timer(0.3, late.set).start()
    with safeupdate.undisturbed(home):
        assert late.is_set()
    thread.join(20)


def test_no_copy_in_the_middle_of_an_update(both: Lab) -> None:
    both.patch.setattr(safeupdate, "PAIR_COPY", 0.1)
    one = both.one.here()
    copy = threading.Thread(target=one.job, args=("copy",))
    before = one.local.load("copy.json")["name"]
    with safeupdate.alone(Home(one.path), wait=False):
        with pytest.raises(UserError, match="läuft schon ein Update"):
            one.job("final")  # somebody waits for it
        copy.start()
        copy.join(0.3)
        assert copy.is_alive() and one.local.load("copy.json")["name"] == before
    copy.join(20)
    assert one.local.load("copy.json")["name"] > before
    file = safeupdate.journal_file(Home(one.path))
    file.write_text("{}")  # one that was cut off
    with pytest.raises(UserError, match="arr updater run"):
        one.job("copy")


def test_an_update_that_was_cut_off_is_void_with_the_next_copy(both: Lab) -> None:
    file = safeupdate.journal_file(Home(both.two.path))
    file.parent.mkdir(exist_ok=True)
    file.write_text("{}")
    both.two.job("bring")
    assert not file.exists()


def test_the_update_button_comes_along(both: Lab) -> None:
    one, two = both.one, both.two
    asked: List[str] = []
    both.patch.setattr(updater.Systemd, "available", staticmethod(lambda: True))
    both.patch.setattr(updater.Systemd, "serves", lambda self, home: False)
    both.patch.setattr(updater.Systemd, "switch_on", lambda self, home: asked.append("on") or "")
    both.patch.setattr(updater.Systemd, "switch_off", lambda self: asked.append("off"))
    home = Home(one.here().path)
    state = home.load_state()
    state.updater = True
    home.save_state(state)
    one.job("copy")
    two.job("practice")
    assert asked == ["on"]
    state.updater = False
    one.here()
    home.save_state(state)
    one.job("copy")
    two.job("practice")
    assert asked == ["on", "off"]


def test_the_backups_go_on_where_the_services_run(both: Lab, tmp_path: Path) -> None:
    one, two = both.one, both.two
    home = Home(one.here().path)
    state = home.load_state()
    state.packages.append("backup")
    home.save_state(state)
    assert one.arr("config", "set", "BACKUP_ROOT", str(both.media / "backup")) == 0
    assert one.arr("config", "apply") == 0
    one.job("copy")
    assert "Backrest" not in two.job("practice")
    config = "config/backrest/config.json"
    assert (two.path / config).read_bytes() == (one.path / config).read_bytes()
    assert (two.path / "backrest/status/copy.sh").exists()  # what is not in the copy
    marks = list((both.media / "backup").glob(".arr-disk-*"))
    assert len(marks) == 2
    for mark in marks:  # now as if the folder of one were on its own disk
        if mark.name.endswith(backrest.drive(home)):
            mark.rmdir()
    said = two.job("practice")
    assert "ein anderer Ordner als auf nas1" in said and "BACKUP_ROOT auf dem NAS" in said

    units = [two.systemd / f"arr-backrest.{kind}" for kind in ("path", "service")]
    for unit in units:
        unit.parent.mkdir(exist_ok=True)
        unit.write_text("")
    one.here()
    state.packages.remove("backup")
    home.save_state(state)
    one.job("copy")
    assert two.job("practice") == ""
    assert not any(unit.exists() for unit in units)


def test_a_backup_of_the_other_server_leaves_each_its_own(both: Lab, tmp_path: Path) -> None:
    one, two = both.one, both.two
    assert one.arr("backup", str(tmp_path)) == 0
    file = next(tmp_path.glob("arr-backup-*"))
    assert two.arr("restore", str(file)) == 1  # its turn is over with the next copy
    assert two.arr("restore", str(file), "--dry-run") == 0
    both.change_over(one, two)
    two.config("radarr/config.xml").write_text("<ApiKey>broken</ApiKey>")
    assert two.arr("restore", str(file)) == 0
    assert "one" in two.config("radarr/config.xml").read_text()
    assert two.env["NEWT_ID"] == "site-of-nas2" and two.env["NEWT_SECRET"] == "secret-of-nas2"
    assert gate.paired(two.path) and two.member.own["NEWT_ID"] == "site-of-nas2"


def test_stopped_services_stay_off_after_a_takeover(both: Lab) -> None:
    one, two = both.one, both.two
    one.states["prowlarr"] = "exited"
    one.job("copy")  # it may just be starting anew
    one.job("copy")
    both.fail_over(one, two)
    assert "prowlarr" not in two.running and "radarr" in two.running


def test_everything_off_is_no_wish(both: Lab) -> None:
    """``arr backup`` stops all services for a while."""
    one, two = both.one, both.two
    one.states = dict.fromkeys(one.states, "exited")
    one.job("copy")
    one.job("copy")
    both.fail_over(one, two)
    assert "radarr" in two.running


def test_one_service_that_does_not_start(both: Lab) -> None:
    """Compose gives up on all of them then. In the night that would be a takeover for nothing."""
    two = both.two
    two.broken["radarr"] = (
        "Error response from daemon: failed to set up container networking: driver failed "
        f"programming external connectivity on endpoint radarr ({'0a' * 32}): failed to bind host "
        "port 0.0.0.0:7878/tcp: address already in use"
    )
    with pytest.raises(UserError, match=r"nicht: radarr: failed to bind .*:7878/tcp: address"):
        both.fail_over(both.one, two)
    assert two.running == set(both.one.states) - {"radarr"}
    assert two.local.load("recent.json")["at"]
    assert "Läuft nicht: radarr" in two.job("copy")


def test_an_own_service_behind_a_profile_stays_off(both: Lab) -> None:
    text = "services:\n  always:\n    image: a\n  sometimes:\n    profiles: [x]\n"
    (both.one.path / "compose.custom.yaml").write_text(text)
    both.change_over(both.one, both.two)
    assert "always" in both.two.running and "sometimes" not in both.two.running


def test_a_server_whose_docker_is_gone(both: Lab, monkeypatch: pytest.MonkeyPatch) -> None:
    """It can still hand over what it has."""
    one = both.one
    monkeypatch.setattr(pairjobs, "_wake_docker", lambda: None)
    monkeypatch.setattr(pairjobs, "_shims", lambda: False)
    one.docker = False
    for job in ("copy", "start"):
        with pytest.raises(UserError, match=NO_DOCKER):
            one.job(job)
    both.two.docker = False
    with pytest.raises(UserError, match=NO_DOCKER):
        both.two.job("practice")
    both.two.docker = True
    one.config("radarr/config.xml").write_text("<ApiKey>new</ApiKey>")
    assert both.change_over(one, both.two) == ""
    assert both.two.config("radarr/config.xml").read_text() == "<ApiKey>new</ApiKey>"
    assert "radarr" in both.two.running


@pytest.mark.parametrize("state", ["active", "activating"])
def test_a_docker_that_hangs(both: Lab, monkeypatch: pytest.MonkeyPatch, state: str) -> None:
    """Its containers go on without it. Somebody has to end them before the other server starts."""
    one, real, asked = both.one, subprocess.run, []

    def run(command: List[str], **how: Any) -> Any:
        if command[0] != "systemctl":
            return real(command, **how)
        asked.append(command[1])
        if command[1] == "start":
            one.docker = True
        text = f"MainPID={dockerd.pid}\nActiveState={state}\n"
        return subprocess.CompletedProcess(command, 0, text, "")

    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr(systemd.Watch, "available", lambda: True)
    monkeypatch.setattr(pairjobs, "_shims", lambda: bool(one.running))
    one.docker = False
    with subprocess.Popen(["sleep", "60"]) as dockerd:
        one.job("stop")
        assert asked == ["show", "start"] and not one.running
        if state == "active":
            assert dockerd.wait(10) == -signal.SIGKILL
        else:  # it only takes its time
            assert dockerd.poll() is None
            dockerd.kill()
    one.docker = False
    one.job("stop")  # nothing of docker runs here, so nobody needs it
    assert asked == ["show", "start"]


def test_downloads_after_the_last_copy(both: Lab, capsys: Capture[str]) -> None:
    one, two = both.one, both.two
    folder = both.media / "downloads/torrents/movies"
    (folder / "Film.A").mkdir(parents=True)
    hour = 3600
    with both.patch.context() as later:
        later.setattr("arrcli.paircopy.time.time", lambda: datetime.now().timestamp() + hour)
        one.job("copy")
    assert both.fail_over(one, two) == ""  # what came before the copy is known
    with both.patch.context() as earlier:
        earlier.setattr("arrcli.paircopy.time.time", lambda: datetime.now().timestamp() - hour)
        two.job("copy")
    for name in ("Film.B", "Film.C", "Film.D"):
        (folder / name).mkdir()
    said = both.fail_over(two, one)
    assert "kamen 4 Downloads dazu" in said and "Manueller Import" in said
    assert "Film" not in said  # it may go to the phone, through somebody else's server
    one.status(role=ACTIVE, phase=RUNNING)
    capsys.readouterr()
    one.arr("pair", "status")
    assert "downloads/torrents/movies/Film.D" in capsys.readouterr().out


# --- what a takeover would need -----------------------------------------------------------------


def test_the_images_of_the_other_server(both: Lab) -> None:
    one, two = both.one, both.two
    assert two.brought == []  # the same already
    one.images[RADARR] = "radarr@sha256:2"
    one.job("copy")
    two.job("practice")
    assert two.brought == ["radarr@sha256:2"]
    two.job("practice")
    assert two.brought == ["radarr@sha256:2"]


def test_old_images_do_not_pile_up(both: Lab) -> None:
    one, two = both.one, both.two
    two.held = {"radarr@sha256:1"}  # by a container from when this one had the lead
    for number in (2, 3):
        one.images[RADARR] = f"radarr@sha256:{number}"
        one.job("copy")
        two.job("practice")
    assert two.dropped == ["radarr@sha256:2"]
    two.held.clear()
    two.job("practice")
    two.job("practice")
    assert two.dropped == ["radarr@sha256:2", "radarr@sha256:1"]


def test_old_versions_do_not_pile_up(both: Lab) -> None:
    one, two = both.one, both.two
    app, other = "ghcr.io/opa3/filmarr:0.7", "host:5000/tool:2"
    one.images.update({f"{app}.0": "filmarr@sha256:7", other: "tool@sha256:2"})
    one.job("copy")
    two.job("practice")
    del one.images[f"{app}.0"], one.images[other]
    one.images[f"{app}.1"] = "filmarr@sha256:8"
    one.job("copy")
    two.job("practice")
    assert two.dropped == [f"{app}.0"]  # not the other one: there is nothing newer
    del one.images[f"{app}.1"]
    one.images[f"{app}.0"] = "filmarr@sha256:7"  # back to the old version
    one.job("copy")
    two.job("practice")
    two.job("practice")
    assert two.dropped == [f"{app}.0", f"{app}.1"]


def test_what_was_updated_here_goes_when_the_other_one_works(both: Lab) -> None:
    one, two = both.one, both.two
    one.images[RADARR] = "radarr@sha256:2"  # by `arr update`
    one.job("copy")
    assert one.local.load("images.json")["old"] == ["radarr@sha256:1"] and not one.dropped
    both.change_over(one, two)
    two.job("copy")
    one.job("practice")
    assert one.dropped == ["radarr@sha256:1"]


def test_the_old_image_stays_while_the_new_one_does_not_come(both: Lab) -> None:
    one, two = both.one, both.two

    def broken(self: Docker, name: str, address: str) -> None:
        raise UserError("no internet")

    fine = Docker.bring_image
    both.patch.setattr(Docker, "bring_image", broken)
    one.images[RADARR] = "radarr@sha256:2"
    one.job("copy")
    assert "no internet" in two.job("practice") and not two.dropped
    both.patch.setattr(Docker, "bring_image", fine)
    two.job("practice")
    assert two.dropped == ["radarr@sha256:1"]


def test_an_update_right_before_the_takeover(both: Lab) -> None:
    both.one.images[RADARR] = "radarr@sha256:2"
    both.one.job("copy")
    both.fail_over(both.one, both.two)  # without a practice in between
    assert both.two.brought == ["radarr@sha256:2"]


def test_an_image_that_was_built_on_the_other_server(both: Lab) -> None:
    both.one.images["my-own:1"] = ""
    both.one.job("copy")
    assert "my-own:1 gibt es nur auf nas1" in both.two.job("practice")
    both.two.images["my-own:1"] = ""
    assert "my-own" not in both.two.job("practice")


def test_what_would_be_in_the_way(both: Lab) -> None:
    both.two.devices = [("jellyfin", "/dev/dri/not-here")]
    both.patch.setattr("arrcli.commands._ports_in_use", lambda ports: [7878])
    both.two.networks = [("books_default", "172.18.0.0/16"), ("fd", "fd00::/64")]
    said = both.two.job("practice")
    assert "Port 7878" in said and "jellyfin braucht /dev/dri/not-here" in said
    assert "Docker-Netz" not in said
    both.two.networks.append(("shop_default", "172.29.0.0/16"))
    said = both.two.job("practice")
    for net, key in ("172.29.60.0/24", "ARR_SUBNET"), ("172.29.61.0/24", "ARR_NEWT_SUBNET"):
        assert f"{net} hat auf diesem Server schon das Docker-Netz „shop_default“" in said
        assert f"arr config set {key} " in said
    assert "ARR_SOCKET_SUBNET" not in said  # nobody here works with Docker


def test_who_works_with_docker_does_it_on_the_other_server(both: Lab, capsys: Capture[str]) -> None:
    one, two = both.one, both.two
    home = Home(one.here().path)
    state = home.load_state()
    state.packages.append("dockhand")
    home.save_state(state)
    assert one.arr("config", "apply") == 0
    assert one.arr("docker", "full", "dockhand") == 0
    one.job("copy")
    two.job("practice")
    capsys.readouterr()
    assert two.arr("docker", "limited", "dockhand") == 1  # not while it waits
    assert "gerade nicht dran" in capsys.readouterr().err
    assert Home(two.path).load_state().docker_full == ["dockhand"]
    assert two.arr("docker", "status") == 0
    two.broken = {"radarr": "port is already allocated"}  # then each one starts by itself
    calls = both.calls.compose
    calls.clear()
    with pytest.raises(UserError, match="radarr"):
        both.fail_over(one, two)
    order = [args[-1] for args in calls if args[:3] == ("up", "-d", "--no-deps")]
    assert order.index("socket-proxy") < order.index("dockhand")
    assert {"socket-proxy", "dockhand"} <= two.running
    assert "  socket-proxy:\n" in (two.path / gate.OVERRIDE).read_text()


# --- what arr refuses ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "command",
    [["start"], ["restart", "radarr"], ["update"], ["update", "audioarr"], ["add", "series"],
     ["config", "set", "TZ", "Europe/Paris"], ["updater", "on"], ["updater", "run"], ["connect"]],
    ids=" ".join,
)  # fmt: skip
def test_not_on_the_server_that_waits(both: Lab, capsys: Capture[str], command: List[str]) -> None:
    before = {f: f.read_bytes() for f in both.two.path.glob("*") if f.is_file()}
    assert both.two.arr(*command) == 1
    assert "gerade nicht dran" in capsys.readouterr().err
    assert not both.two.states
    assert {f: f.read_bytes() for f in both.two.path.glob("*") if f.is_file()} == before


@pytest.mark.parametrize(
    "command",
    [["destroy"], ["nas", "setup"], ["nas", "remove"], ["config", "set", "PUID", "1001"],
     ["config", "set", "MEDIA_ROOT", "/srv/other"]],
    ids=" ".join,
)  # fmt: skip
def test_not_on_either(both: Lab, capsys: Capture[str], command: List[str]) -> None:
    for server in (both.one, both.two):
        assert server.arr(*command) == 1
        assert "arr pair leave" in capsys.readouterr().err


def test_no_move_of_one_of_the_two(both: Lab, tmp_path: Path, capsys: Capture[str]) -> None:
    assert both.one.arr("backup", str(tmp_path), "--move") == 1
    assert "arr pair leave" in capsys.readouterr().err


def test_a_backup_is_none_of_a_pair(both: Lab, tmp_path: Path) -> None:
    """Unpacked elsewhere, it must not become a third server of this pair."""
    import tarfile

    folder = tmp_path / "backups"
    folder.mkdir()
    assert both.one.arr("backup", str(folder)) == 0
    with tarfile.open(next(folder.glob("*.tar.gz"))) as tar:
        names = tar.getnames()
    assert any(n.endswith("config.xml") for n in names)
    assert not [n for n in names if gate.FOLDER in n or n.endswith(gate.OVERRIDE)]


# --- how it is ------------------------------------------------------------------------------------


def test_status_of_a_good_pair(both: Lab, capsys: Capture[str]) -> None:
    one, two = both.one, both.two
    one.status(role=ACTIVE, phase=RUNNING, peer=two.seen(made=time.time()))
    capsys.readouterr()
    assert one.arr("pair") == 0  # without a word: the status
    out = capsys.readouterr().out
    assert "nas1 (dieser)" in out and "aktiv, hier laufen die Dienste" in out
    assert "bereit" in out and "Letzte Kopie vor" in out
    two.status(holder="nas1", peer=one.seen(role=ACTIVE, phase=RUNNING))
    assert two.arr("pair", "status") == 0
    assert "Hier liegt schon die Kopie von" in capsys.readouterr().out


def test_status_when_something_is_wrong(both: Lab, capsys: Capture[str]) -> None:
    one, two = both.one, both.two
    one.status(role=ACTIVE, phase=RUNNING, peer=two.seen(age=4000, fresh=False))
    assert one.arr("pair", "status") == 1
    assert "meldet sich nicht (zuletzt vor 67 min)" in capsys.readouterr().out
    for up, says in ((30, "der Wächter läuft hier erst kurz"), (300, "nas2 meldet sich nicht")):
        one.status(role=ACTIVE, phase=RUNNING, peer=two.seen(age=None, fresh=False), up=up)
        assert one.arr("pair", "status") == 1
        assert says in " ".join(capsys.readouterr().out.split())
    one.status(role=ACTIVE, phase=RUNNING, peer=two.seen(problem="Port 80 ist belegt."))
    assert one.arr("pair", "status") == 1
    assert "Port 80 ist belegt." in capsys.readouterr().out
    two.status(trouble="Das NAS antwortet nicht.", peer=one.seen(role=ACTIVE))
    assert two.arr("pair", "status") == 1
    assert "wartet auf das NAS" in capsys.readouterr().out
    pair.status_file().unlink()
    assert two.arr("pair", "status") == 1
    assert "Der Wächter läuft nicht" in capsys.readouterr().err


def test_status_shows_the_last_messages(both: Lab, capsys: Capture[str]) -> None:
    one = both.one.here()
    jobs = pairservice.Jobs(Home(one.path))
    for number in range(30):
        jobs.tell(f"Nachricht {number}", "Text.")
    one.status(role=ACTIVE, phase=RUNNING, peer=both.two.seen())
    one.arr("pair", "status")
    out = capsys.readouterr().out
    assert "Nachricht 29. Text." in out.split("Zuletzt:")[1] and "Nachricht 26" not in \
        out.split("Zuletzt:")[1]  # fmt: skip
    assert len(pairservice.events(one.local)) == 20


@pytest.mark.parametrize(
    ("status", "line", "kind"),
    [
        ({"peer": {}}, "der zweite fehlt noch", "wait"),
        ({}, "hier aktiv, nas2 bereit, noch keine Kopie", "dim"),
        ({"peer": {"name": "nas2", "age": 900, "fresh": False}}, "nas2 meldet sich nicht", "wait"),
        ({"phase": BRINGING}, "nas1 übernimmt", "wait"),
        ({"role": STANDBY, "holder": "nas2"}, "bereit, die Dienste laufen auf nas2", "dim"),
        ({"role": OFF, "trouble": "Das NAS ist weg."}, "Das NAS ist weg.", "bad"),
    ],
    ids=["alone", "good", "silent", "busy", "waits", "trouble"],
)  # fmt: skip
def test_one_line_for_the_screen(status: Dict[str, Any], line: str, kind: str) -> None:
    good = {"name": "nas1", "role": ACTIVE, "phase": RUNNING, "trouble": "", "copy": {},
            "holder": "", "peer": {"name": "nas2", "age": 3, "fresh": True}}  # fmt: skip
    text, style = paircli.one_line({**good, **status})
    assert line in text and style == kind
    assert paircli.one_line({}) == (paircli.one_line({})[0], "bad")  # no watcher


def test_alone_there_is_only_an_explanation(installed: Lab, capsys: Capture[str]) -> None:
    capsys.readouterr()
    assert installed.one.arr("pair") == 0
    assert "sudo arr pair setup" in capsys.readouterr().out


# --- changing over by command -------------------------------------------------------------------


@pytest.fixture
def ready(both: Lab) -> Lab:
    """Both watchers know each other."""
    both.two.status(holder="nas1", peer=both.one.seen(role=ACTIVE, phase=RUNNING))
    both.one.status(role=ACTIVE, phase=RUNNING, peer=both.two.seen())
    for server in (both.one, both.two):
        (both.shared / pair.server_file(server.member.id)).write_text("x")
    return both


@pytest.mark.parametrize("where", ["one", "two"])
def test_switch(ready: Lab, where: str) -> None:
    server: Server = getattr(ready, where)
    asked: List[Any] = []

    def follow(c: Console, done: Any) -> None:
        raw = (ready.shared / WISH).read_bytes()
        asked.append(server.member.seal.read(WISH, raw))
        here = {"role": ACTIVE, "phase": RUNNING, "term": 2, "peer": {}}
        gone = {"role": STANDBY, "phase": "", "term": 2, "peer": {"phase": RUNNING}}
        assert done(here if where == "two" else gone)
        assert not done(gone if where == "two" else here)

    ready.patch.setattr(paircli, "_follow", follow)
    assert server.arr("pair", "switch") == 0
    assert asked[0].pop("id")  # each wish counts once
    assert asked == [{"to": ready.two.member.id, "term": 1}]


def test_what_a_switch_shows(ready: Lab, capsys: Capture[str]) -> None:
    """Who takes over still knows the last words of the other one."""
    peer = ready.one.seen(role=ACTIVE, phase=HANDING)
    ready.two.status(role=ACTIVE, phase=BRINGING, peer=peer)
    capsys.readouterr()
    done = iter([False, True])
    paircli._follow(Console(True), lambda _status: next(done))
    lines = capsys.readouterr().out.splitlines()
    assert [line.split()[0] for line in lines[1:]] == ["nas1", "nas2"]


def test_switch_only_if_the_other_one_is_there(ready: Lab, capsys: Capture[str]) -> None:
    one, two = ready.one, ready.two
    one.status(role=ACTIVE, phase=RUNNING, peer=two.seen(age=500, fresh=False))
    assert one.arr("pair", "switch") == 1
    assert "nas2 meldet sich nicht" in capsys.readouterr().err
    one.status(role=ACTIVE, phase=RUNNING, trouble="Das NAS antwortet nicht.", peer=two.seen())
    assert one.arr("pair", "switch") == 1
    assert "Das NAS antwortet nicht" in capsys.readouterr().err
    one.status(role=ACTIVE, phase=BRINGING, peer=two.seen())
    assert one.arr("pair", "switch") == 1
    assert "schon etwas im Gang" in capsys.readouterr().err
    assert not (ready.shared / WISH).exists()


@pytest.mark.parametrize("command", ["switch", "leave"])
def test_a_watcher_that_has_only_just_started(
    ready: Lab, capsys: Capture[str], command: str
) -> None:
    """It has not seen the other server yet. That does not mean that there is none."""
    one, two = ready.one, ready.two
    later = [{"up": 3}, {"up": 9, "peer": two.seen(age=None, fresh=False)}, {"peer": two.seen()}]
    load = pair.load_status

    def status() -> Dict[str, Any]:
        one.status(role=ACTIVE, phase=RUNNING, **later.pop(0))
        return load()

    ready.patch.setattr(pair, "load_status", status)
    ready.patch.setattr(paircli, "_follow", lambda c, done: None)
    assert one.arr("pair", command) == (0 if command == "switch" else 1)
    assert not later
    assert command == "switch" or "Erst auf nas2" in capsys.readouterr().err


def test_switch_without_a_second_server(first: Lab, capsys: Capture[str]) -> None:
    first.one.status(role=ACTIVE, phase=RUNNING)
    assert first.one.arr("pair", "switch") == 1
    assert "noch keinen zweiten Server" in capsys.readouterr().err


def test_switch_does_not_wait_for_ever(ready: Lab, capsys: Capture[str]) -> None:
    hour = iter(range(0, 1_000_000, 30))
    ready.patch.setattr("arrcli.paircli.time.monotonic", lambda: float(next(hour)))
    ready.one.here()
    assert ready.one.arr("pair", "switch") == 1
    assert "kam nicht zustande" in capsys.readouterr().err
    assert not (ready.shared / WISH).exists()  # and it does not happen at some time later


# --- no pair any more ---------------------------------------------------------------------------


def test_leave_begins_on_the_server_that_waits(ready: Lab, capsys: Capture[str]) -> None:
    one, two = ready.one, ready.two
    assert one.arr("pair", "leave") == 1
    assert "Erst auf nas2" in capsys.readouterr().err

    assert two.arr("pair", "leave") == 0
    assert not gate.paired(two.path) and not (two.path / gate.OVERRIDE).exists()
    left = [file.name for file in ready.shared.glob("server-*")]
    assert not two.states and left == [pair.server_file(one.member.id)]
    assert ready.watchers[-1] == "nas2 off"

    capsys.readouterr()
    assert one.arr("pair", "leave") == 0  # at once: its watcher does not know yet that nas2 left
    assert "nas2" not in capsys.readouterr().err
    assert not gate.paired(one.path) and not (one.path / gate.OVERRIDE).exists()
    assert not ready.shared.exists() and "radarr" in one.running
    one.here()
    assert not gate.gate().exists()
    assert one.arr("start") == 0  # a server like any other


def test_leave_when_the_nas_is_gone_for_good(both: Lab) -> None:
    """And with it the marker: whoever is asked wants to go on alone."""
    one = both.one
    one.here()
    pair.status_file().unlink()
    os.rename(both.shared, both.media / "gone")
    one.states["prowlarr"] = "exited"
    assert one.arr("pair", "leave") == 0
    assert "radarr" in one.running


# --- the NAS -------------------------------------------------------------------------------------


@pytest.mark.parametrize("unit", ["known", "after a reload", "unknown"])
def test_systemd_mounts_the_nas(both: Lab, unit: str) -> None:
    """What the watcher starts itself ends with it, also the program behind a mount like sshfs."""
    asked: List[str] = []
    known = unit == "known"

    class Host(nas.System):
        def run(self, args: Any, **_how: Any) -> nas.Result:
            nonlocal known
            asked.append(" ".join(args))
            if args[0] == "systemd-escape":
                return nas.Result(0, "srv-media.mount\n")
            if args[1] == "daemon-reload":
                known = unit != "unknown"
            elif args[0] == "systemctl" and not known:
                return nas.Result(5, "", "Unit srv-media.mount not found.")
            else:
                both.mounts("nfs4", "nas:/media")
            return nas.Result(0)

    both.patch.setattr("arrcli.nascli.system_for", Host)
    (both.folder / "fstab").write_text(f"nas:/media {both.media} nfs4 _netdev 0 0\n")
    both.mounts()
    both.one.job("mount")
    start, reload = "systemctl start srv-media.mount", "systemctl daemon-reload"
    assert asked.pop(0) == f"systemd-escape --path --suffix=mount {both.media}"
    expected = {
        "known": [start],
        "after a reload": [start, reload, start],
        "unknown": [start, reload, start, f"mount {both.media}"],
    }
    assert asked == expected[unit]
    asked.clear()
    both.one.job("mount")
    assert asked == []  # it is there


# --- messages ------------------------------------------------------------------------------------


def test_a_message_to_ntfy() -> None:
    request = notify._request("https://ntfy.example.com/topic", "nas2 übernimmt", "Älles gut")
    assert request.full_url == "https://ntfy.example.com/topic?title=nas2+%C3%BCbernimmt"
    assert request.data == "Älles gut".encode() and request.get_method() == "POST"


def test_a_message_to_discord() -> None:
    url = "https://discord.com/api/webhooks/1/token"
    request = notify._request(url, "nas2 übernimmt", "@everyone " + "x" * 3000)
    body = json.loads(request.data)  # type: ignore[arg-type]
    assert request.full_url == url and len(body["content"]) < 2000
    assert body["allowed_mentions"] == {"parse": []}
    assert request.get_header("User-agent").startswith("DiscordBot (")
    assert notify._request("https://notdiscord.com/a", "", "").data == b""


def test_the_address_stays_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    url = "https://ntfy.example.com/secret-topic"

    def refuse(request: urllib.request.Request, timeout: float) -> None:
        raise urllib.error.HTTPError(request.full_url, 403, "no", None, None)  # type: ignore[arg-type]

    monkeypatch.setattr("urllib.request.urlopen", refuse)
    with pytest.raises(UserError) as error:
        notify.send(url, "a", "b")
    assert "403" in str(error.value) and "secret-topic" not in str(error.value)
    for wrong in ("ntfy.sh/topic", "https://ntfy.sh", "https://ntfy.sh/", "file:///etc/passwd"):
        with pytest.raises(UserError, match="ARR_NOTIFY_URL"):
            notify.check(wrong)


def test_the_message_is_a_job(both: Lab) -> None:
    sent: List[Any] = []
    both.patch.setattr(notify, "send", lambda *args: sent.append(args))
    both.one.job("tell", "Titel", "Text")
    assert sent == []  # nobody wants any
    both.patch.setattr("arrcli.commands._secret_value", lambda *_: "https://ntfy.example.com/topic")
    assert both.one.arr("config", "set", "ARR_NOTIFY_URL") == 0
    both.one.job("tell", "Titel", "Text")
    assert sent == [("https://ntfy.example.com/topic", "Titel", "Text")]


# --- the watcher as a service --------------------------------------------------------------------


def test_the_unit(tmp_path: Path) -> None:
    text = pairservice.unit_text(Home(tmp_path / 'ein "Ordner" 100%'))
    assert 'ein \\"Ordner\\" 100%%"' in text and text.count("[Service]") == 1
    for line in ("Type=notify", "Restart=always", "StartLimitIntervalSec=0", "WatchdogSec=60"):
        assert line in text.splitlines()
    assert "docker.service" in text


@pytest.mark.parametrize(
    ("age", "ids", "stopped"),
    [(20, "a1\nb2\n", ""), (100, "a1\nb2\n", "stop -t 20 a1 b2\n"), (100, "", "")],
    ids=["signed", "too-late", "nothing-runs"],
)
def test_when_the_watcher_cannot_start_any_more(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, age: float, ids: str, stopped: str
) -> None:
    """Without anything of arr: nobody signs, so the services may not go on for ever."""
    monkeypatch.setenv("ARR_PAIR_RUN", str(tmp_path / "ru n"))
    asked, programs = tmp_path / "asked", tmp_path / "bin"
    programs.mkdir()
    docker = programs / "docker"
    docker.write_text(f'#!/bin/sh\n[ "$1" = ps ] && printf "{ids}" || echo "$@" >> "{asked}"\n')
    docker.chmod(0o755)
    line = next(
        line.partition("=")[2]
        for line in pairservice.unit_text(Home(tmp_path)).splitlines()
        if line.startswith("ExecStopPost=")
    )
    command = [part.replace("$$", "$").replace("%%", "%") for part in shlex.split(line)]
    assert command[:2] == ["/bin/sh", "-c"]
    begin(3)
    pairwatch._save_run({"term": 3}, age)
    env = {"PATH": f"{programs}:{os.environ['PATH']}"}
    assert subprocess.run(command, env=env, check=False).returncode == 0
    assert (asked.read_text() if asked.exists() else "") == stopped
    assert gate.is_open() == (age < 90)


def test_a_watcher_that_runs_is_better_than_a_newer_one(
    both: Lab, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    both.one.here()
    asked: List[Any] = []
    monkeypatch.setattr(pairservice, "_systemctl", lambda *args: asked.append(args) or "")
    pairservice.new_code()
    assert asked == [("reload-or-restart", pairservice.UNIT)]
    package = tmp_path / "src/arrcli"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("")
    (package / "paircli.py").write_text("from arrcli import something\n")
    monkeypatch.setattr(pairservice, "__file__", str(package / "pairservice.py"))
    with pytest.raises(UserError, match=r"Das neue arr startet nicht \(ImportError"):
        pairservice.new_code()
    assert len(asked) == 1


@pytest.fixture
def hands(both: Lab, tmp_path: Path) -> pairservice.Jobs:
    """``Jobs`` that starts a small program instead of arr."""
    program = tmp_path / "program.py"
    program.write_text(
        "import json, os, sys, time\n"
        "name = sys.argv[sys.argv.index('job') + 1]\n"
        "run = os.environ['ARR_PAIR_RUN']\n"
        "assert 'NOTIFY_SOCKET' not in os.environ\n"
        "print('says', name, flush=True)\n"
        "if name == 'bring': time.sleep(60)\n"
        "if name == 'copy': sys.exit('so geht das nicht')\n"
        "json.dump({'ok': name != 'final', 'text': 'fertig'}, open(run + '/job.json', 'w'))\n"
        "sys.exit(name == 'final')\n"
    )
    both.patch.setattr(systemd, "program", lambda: program)
    both.one.here()
    return pairservice.Jobs(Home(both.one.path))


def ended(jobs: pairservice.Jobs) -> Done:
    assert jobs._process
    jobs._process.wait(30)
    done = jobs.finished()
    assert done
    return done


def test_a_job_is_a_process(
    hands: pairservice.Jobs, capsys: Capture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NOTIFY_SOCKET", "/run/systemd/notify")  # for the watcher alone
    hands.start("stop")
    assert hands.running == "stop"
    assert ended(hands) == Done("stop", True, "fertig") and hands.running == ""
    assert "  stop: says stop" in capsys.readouterr().out
    hands.start("final")
    assert ended(hands) == Done("final", False, "fertig")
    hands.start("copy")  # it breaks off without an answer: then its last line says why
    assert ended(hands) == Done("copy", False, "so geht das nicht")


def test_a_job_can_be_ended(hands: pairservice.Jobs, monkeypatch: pytest.MonkeyPatch) -> None:
    hands.start("bring")
    hands.kill()
    assert hands.running == "" and hands.finished() is None
    monkeypatch.setitem(pairservice.LIMITS, "bring", 0)
    hands.start("bring")
    done = hands.finished()
    assert done and not done.ok and "zu lange" in done.text and hands.running == ""


class Stub:
    """A ``Watch`` that breaks."""

    role, trouble = ACTIVE, ""

    def __init__(self, late: bool) -> None:
        self.late, self.left = late, 0

    def tick(self) -> None:
        raise RuntimeError("a mistake")

    def too_late(self) -> bool:
        return self.late

    def leave(self) -> None:
        self.left += 1


@pytest.mark.parametrize("late", [True, False])
def test_a_mistake_in_the_watcher(late: bool, capsys: Capture[str]) -> None:
    """It goes on, and it does not let the services run on for longer than it may."""
    loop = object.__new__(pairservice.Loop)
    loop.watch = Stub(late)  # type: ignore[assignment]
    loop.round()
    assert loop.watch.left == late  # type: ignore[attr-defined]
    assert "a mistake" in capsys.readouterr().err


def test_the_end_of_the_watcher(hands: pairservice.Jobs, monkeypatch: pytest.MonkeyPatch) -> None:
    """The services are stopped before it goes, and that is tried again."""
    loop = object.__new__(pairservice.Loop)
    loop.jobs = hands
    results = iter([Done("stop", False, "Docker antwortet nicht"), None, Done("stop", True, "")])
    started: List[str] = []
    monkeypatch.setattr(hands, "finished", lambda: next(results))
    monkeypatch.setattr(hands, "start", started.append)
    loop.watch = Stub(False)  # type: ignore[assignment]
    monkeypatch.setattr("arrcli.pairservice.time.sleep", lambda _s: None)
    pair.save_status({"at": pair.clock()})
    loop.leave()
    assert started == ["stop"] and loop.watch.left == 1  # type: ignore[attr-defined]
    assert pair.load_status() == {}


def test_a_job_answers_the_watcher(both: Lab) -> None:
    one = both.one.here()
    assert one.arr("pair", "job", "copy") == 0
    assert pair.load_json(gate.run_folder() / "job.json") == {"ok": True, "text": ""}
    assert one.arr("pair", "job", "bring") == 1  # the services run here
    answer = pair.load_json(gate.run_folder() / "job.json")
    assert not answer["ok"] and "Hier laufen die Dienste" in answer["text"]
    assert one.arr("pair", "job", "dance") == 1


def test_a_job_answers_without_the_name_of_a_file(both: Lab, capsys: Capture[str]) -> None:
    def broken(*args: Any) -> None:
        raise PermissionError(errno.EACCES, "Permission denied", "/srv/Some.Film.epub")

    both.patch.setattr(paircopy, "write", broken)
    assert both.one.arr("pair", "job", "copy") == 1
    assert "Some.Film" in capsys.readouterr().err
    answer = pair.load_json(gate.run_folder() / "job.json")
    assert answer["text"].startswith("Permission denied") and "Film" not in answer["text"]


# --- the graphics card ---------------------------------------------------------------------------


def cards(lab: Lab, one: str, two: str) -> None:
    """What each of the two has in it."""
    lab.patch.setattr(
        "arrcli.gpu.detect", lambda: [kind] if (kind := one if lab.now is lab.one else two) else []
    )


def test_each_server_of_a_pair_keeps_its_own_card(both: Lab, capsys: Capture[str]) -> None:
    one, two = both.one, both.two
    cards(both, "intel", "")
    assert one.arr("gpu", "on", "--no-apply") == 0
    one.job("copy")
    capsys.readouterr()
    both.change_over(one, two)
    assert "Intel-Grafik" in capsys.readouterr().out
    assert Home(two.path).load_state().gpu == ""  # or Jellyfin could not start here
    assert "/dev/dri" not in (two.path / "compose.yaml").read_text()
    both.change_over(two, one)
    assert Home(one.path).load_state().gpu == "intel"
    assert "/dev/dri" in (one.path / "compose.yaml").read_text()


def test_a_second_server_with_another_card_uses_its_own(both: Lab) -> None:
    one, two = both.one, both.two
    cards(both, "intel", "amd")
    assert one.arr("gpu", "on", "--no-apply") == 0
    one.job("copy")
    both.change_over(one, two)
    assert Home(two.path).load_state().gpu == "amd"
    both.change_over(two, one)
    assert Home(one.path).load_state().gpu == "intel"


def test_the_card_that_was_on_before_the_pair_is_remembered(installed: Lab) -> None:
    cards(installed, "intel", "")
    assert installed.one.arr("gpu", "on", "--no-apply") == 0
    assert installed.one.arr("pair", "setup") == 0
    assert installed.one.member.gpu == "intel"


def test_the_waiting_server_does_not_change_its_card(both: Lab, capsys: Capture[str]) -> None:
    two = both.two
    cards(both, "intel", "intel")
    for action in ("on", "off"):
        capsys.readouterr()
        assert two.arr("gpu", action) == 1
        assert "gerade nicht dran" in capsys.readouterr().err
    assert two.member.gpu is None  # nothing was chosen here


def test_a_takeover_says_when_jellyfin_still_has_the_others_setting(
    both: Lab, capsys: Capture[str]
) -> None:
    """Each server keeps its own choice, but Jellyfin's settings come over with the copy."""
    one, two = both.one, both.two
    cards(both, "intel", "intel")
    assert one.arr("gpu", "on", "--no-apply") == 0
    both.change_over(one, two)
    assert two.arr("gpu", "off", "--no-apply") == 0
    capsys.readouterr()
    both.change_over(two, one)
    assert "sudo arr gpu on intel" in capsys.readouterr().out
    assert Home(one.path).load_state().gpu == "intel"
    both.change_over(one, two)
    assert "sudo arr gpu off" in capsys.readouterr().out
    assert Home(two.path).load_state().gpu == ""
