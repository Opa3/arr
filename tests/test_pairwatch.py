"""Two watchers and one NAS, in a world with its own time: who runs the services, and never both."""

from __future__ import annotations

import json
import random
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

import pytest

from arrcli import gate, pair, pairwatch
from arrcli.config import Home
from arrcli.pair import HELD, LEASE, WISH, BoxError, Local, Member, NoBox, Seal
from arrcli.pairwatch import ACTIVE, LIMIT, NO_DOCKER, OFF, PATIENCE, STANDBY, Done, Watch

KEY = pair.code_of(b"k" * 32)
SEAL = Seal(b"k" * 32)


class Nas:
    """The shared folder, with the same steps as ``pairbox.exchange``."""

    def __init__(self) -> None:
        self.files: Optional[Dict[str, bytes]] = {}
        self.copies: Dict[str, float] = {}
        """How new the settings in each copy are."""

    def lease(self) -> Dict[str, Any]:
        assert self.files is not None
        found = SEAL.read(LEASE, self.files[LEASE])
        assert found
        return found


class FakeBox:
    def __init__(self, world: World, nas: Nas) -> None:
        self.world, self.nas = world, nas
        self.reachable = True
        self.deaf = 0
        """So many answers get lost: the NAS did what it was asked, but this server never hears."""
        self.trap: Optional[Exception] = None

    def exchange(self, timeout: float = 10, **ask: Any) -> Dict[str, Any]:
        if self.trap:
            raise self.trap
        if not self.reachable:
            self.world.now += timeout  # it hangs until time is up
            raise BoxError("Das NAS antwortet nicht.")
        files = self.nas.files
        if files is None:
            raise NoBox("nicht da")
        answer: Dict[str, Any] = {}
        if "create" in ask:
            step = ask["create"]
            answer["created"] = step["name"] not in files
            if answer["created"]:
                files[step["name"]] = step["data"]
                files.update(step["then"])
        if "swap" in ask:
            step = ask["swap"]
            answer["found"] = files.get(step["name"])
            answer["swapped"] = answer["found"] == step["expect"]
            if answer["swapped"]:
                files[step["name"]] = step["data"]
        files.update(ask.get("write", {}))
        for name in ask.get("delete", []):
            files.pop(name, None)
        answer["read"] = {name: files.get(name) for name in ask.get("read", [])}
        answer["list"] = {name: len(data) for name, data in files.items()}
        if self.deaf:
            self.deaf -= 1
            self.world.now += timeout
            raise BoxError("Das NAS antwortet nicht.")
        return answer


class FakeWork:
    """Jobs that take their time. ``stop`` and ``start`` change what runs on that server."""

    def __init__(self, server: Server) -> None:
        self.server = server
        self.running = ""
        self.until = 0.0
        self.jobs: List[str] = []
        self.told: List[str] = []
        self.words: List[str] = []
        self.takes = {"stop": 20, "start": 15, "copy": 8, "bring": 10, "practice": 30, "final": 25,
                      "mount": 3}  # fmt: skip
        self.fails: Dict[str, str] = {}
        self.notes: Dict[str, str] = {}

    def start(self, name: str, *args: str) -> None:
        assert not self.running, f"{name} while {self.running} runs"
        self.running, self.until = name, self.server.world.now + self.takes[name]
        self.jobs.append(name)
        if name == "start":
            assert gate.is_open()
            assert not self.server.half, "the services start with half a copy"
            newest = max(self.server.world.nas.copies, default="")
            new = self.server.world.nas.copies.get(newest, 0)
            assert self.server.settings >= new, "the services start with old settings"
            if name not in self.fails:
                self.server.up = True  # the first container is there at once
        if name in ("practice", "bring"):
            assert not self.server.up, "the settings change under a running service"
            self.server.half = True
        if name in ("copy", "final"):
            self.server.settings = self.server.world.now

    def finished(self) -> Optional[Done]:
        if not self.running or self.server.world.now < self.until:
            return None
        name, self.running = self.running, ""
        if name in self.fails:
            return Done(name, False, self.fails[name])
        if name in ("stop", "final"):
            self.server.up = False
        nas = self.server.world.nas
        if name not in ("stop", "start", "mount") and not self.server.box.reachable:
            return Done(name, False, "Das NAS antwortet nicht.")
        if name in ("copy", "final"):
            term = self.server.watch.term
            self.server.copies += 1
            copy = f"index-{term:06d}-{self.server.copies:06d}"
            assert nas.files is not None
            nas.files[copy], nas.copies[copy] = b"x", self.server.settings
            self.server.local.save("copy.json", {"name": copy})
        if name in ("practice", "bring"):
            copy = max(nas.copies, default="")
            self.server.half, self.server.settings = False, nas.copies.get(copy, 0)
            self.server.local.save("copy.json", {"name": copy})
        return Done(name, True, self.notes.get(name, ""))

    def kill(self) -> None:
        self.running = ""

    def tell(self, title: str, text: str) -> None:
        self.told.append(title)
        self.words.append(text)


class Server:
    def __init__(self, world: World, name: str, folder: Path) -> None:
        self.world, self.name = world, name
        self.run = folder / "run"
        self.local = Local(Home(folder / "arr"))
        self.local.make()
        self.member = Member(id=(name[-1] * 8), name=name, key=KEY)
        self.box = FakeBox(world, world.nas)
        self.up = False
        """The services run."""
        self.copies = 0
        self.settings = 0.0
        """When they changed the last time (as far as a copy knew it)."""
        self.half = False
        """A copy has been brought in only half."""
        self.on = False
        self.asleep_until = 0.0
        self.said: List[str] = []
        self.work = FakeWork(self)
        self.watch: Watch = None  # type: ignore[assignment]

    def boot(self) -> None:
        """Power on: nothing is in /run, Docker starts nothing by itself."""
        self.here()
        gate.close_gate()
        self.world.store.pop(str(self.run / pairwatch.RUN_FILE), None)
        self.up = False
        self.on = True
        self.restart_watcher()

    def restart_watcher(self) -> None:
        self.here()
        self.work = FakeWork(self)
        self.watch = Watch(
            self.member, self.local, self.box, self.work,  # type: ignore[arg-type]
            clock=lambda: self.world.now, say=self.said.append,
        )  # fmt: skip

    def crash(self) -> None:
        self.on = self.up = False

    def here(self) -> None:
        self.world.patch.setenv("ARR_PAIR_RUN", str(self.run))

    def tick(self) -> None:
        if self.on and self.world.now >= self.asleep_until:
            self.here()
            self.watch.tick()

    @property
    def role(self) -> str:
        return self.watch.role


class World:
    def __init__(self, folder: Path, patch: pytest.MonkeyPatch) -> None:
        self.now = 1000.0
        self.patch = patch
        self.nas = Nas()
        patch.setattr(pair, "clock", lambda: self.now)
        self.store: Dict[str, Dict[str, Any]] = {}
        """The small files of both servers. (In memory: hours pass here in a second.)"""
        patch.setattr(pair, "load_json", lambda file: self.store.get(str(file), {}))
        patch.setattr(pair, "save_json", self.save)
        patch.setattr(Local, "save", lambda local, name, data: self.save(local.folder / name, data))
        self.one = Server(self, "nas1", folder / "one")
        self.two = Server(self, "nas2", folder / "two")
        self.servers = [self.one, self.two]
        self.both: List[float] = []

    def save(self, file: Path, data: Dict[str, Any], age: float = 0) -> None:
        self.store[str(file)] = json.loads(json.dumps(data))

    def start(self) -> World:
        """As ``arr pair setup`` and ``join`` leave them: the first one has the lead."""
        assert self.nas.files is not None
        self.nas.files[pair.claim_file(1)] = b""
        self.nas.files[LEASE] = SEAL.sign(
            LEASE, {"term": 1, "server": self.one.member.id, "name": "nas1", "state": HELD,
                    "to": "", "beat": 0},
        )  # fmt: skip
        self.one.local.save("lead.json", {"term": 1, "behind": False})
        self.one.boot()
        self.two.boot()
        self.until(lambda: self.one.watch.phase == "running", 120)
        self.run(400)
        assert (self.one.role, self.two.role) == (ACTIVE, STANDBY)
        assert self.one.up and not self.two.up
        return self

    def run(self, seconds: float) -> None:
        end = self.now + seconds
        while self.now < end:
            self.now += 2
            for server in self.servers:
                server.tick()
            if self.one.up and self.two.up:
                self.both.append(self.now)

    def until(self, what: Callable[[], bool], most: float) -> float:
        start = self.now
        while not what():
            assert self.now - start < most, "that took too long"
            self.run(2)
        return self.now - start


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> World:
    return World(tmp_path, monkeypatch).start()


def test_quiet_days(world: World) -> None:
    one, two = world.one, world.two
    world.run(4 * 3600)
    assert one.up and not two.up
    assert one.work.jobs.count("copy") in range(46, 51)
    assert two.work.jobs.count("practice") in range(4, 7)  # every hour, not every copy
    assert not one.work.told and not two.work.told
    status = pair.load_status()
    assert status["role"] == STANDBY and status["holder"] == "nas1"
    assert status["peer"]["role"] == ACTIVE and status["peer"]["fresh"]


def test_the_active_server_dies(world: World) -> None:
    one, two = world.one, world.two
    one.crash()
    took = world.until(lambda: two.up, 400)
    assert PATIENCE - 40 <= took <= PATIENCE + 60
    world.run(60)
    assert two.work.jobs[-3:] == ["bring", "start", "copy"]
    assert two.work.told == ["nas2 hat übernommen"]
    assert world.nas.lease()["term"] == 3
    one.boot()  # and it comes back: it does not get in the way, and stays ready
    world.run(600)
    assert two.up and not one.up
    assert one.role == STANDBY and "practice" in one.work.jobs
    two.crash()
    world.until(lambda: one.up, 400)
    assert not world.both


def test_who_has_the_services_is_no_old_news(world: World) -> None:
    """The one that took over loses the NAS: it does not say that the other one has them."""
    one, two = world.one, world.two
    one.crash()
    world.until(lambda: two.up, 400)
    one.boot()
    world.run(60)
    assert pair.load_status()["holder"] == ""
    two.box.reachable = False
    world.run(110)
    two.here()
    status = pair.load_status()
    assert (status["role"], status["holder"]) == (OFF, "")


def test_what_a_takeover_tells(world: World) -> None:
    two = world.two
    two.work.notes = {"bring": "Es fehlt die neueste Kopie.", "start": "Es kam 1 Download dazu."}
    world.one.crash()
    world.until(lambda: bool(two.work.words), 400)
    assert two.work.words[0].endswith("nas2. Es fehlt die neueste Kopie. Es kam 1 Download dazu.")
    assert two.watch.brought == ""


def test_nobody_is_told_twice_that_the_other_is_away(world: World) -> None:
    world.two.crash()
    world.run(3600)
    assert world.one.up and world.one.work.told == ["nas2 meldet sich nicht"]
    world.two.boot()
    world.run(120)
    assert world.one.work.told[-1] == "nas2 ist wieder da"


def test_a_server_joins(world: World) -> None:
    """The first one was alone for a long time. Soon both know that the other one is there."""
    one, two = world.one, world.two
    two.crash()
    assert world.nas.files is not None
    del world.nas.files[pair.server_file(two.member.id)]
    world.run(1000)
    two.boot()
    world.run(40)
    assert one.watch.peer.fresh(world.now) and two.watch.peer.record["sees"] == two.member.id
    assert not one.work.told


def test_another_one_comes_for_a_server_that_broke(world: World) -> None:
    """Its disk is new, so it has another number. ``arr pair join`` cleared the old one away."""
    one, two = world.one, world.two
    two.crash()
    world.run(800)
    assert one.work.told == ["nas2 meldet sich nicht"] and world.nas.files is not None
    del world.nas.files[pair.server_file(two.member.id)]
    two.member = Member(id="abcdef12", name="nas3", key=KEY)
    two.boot()
    world.run(40)
    assert one.watch.peer.record["name"] == "nas3" and one.watch.peer.fresh(world.now)
    world.run(1000)
    assert one.work.told == ["nas2 meldet sich nicht"]
    one.crash()
    world.until(lambda: two.up, 400)


def test_the_other_server_left(world: World) -> None:
    """``arr pair leave`` there: nobody has to be told that it is silent."""
    world.two.crash()
    assert world.nas.files is not None
    del world.nas.files[pair.server_file(world.two.member.id)]
    world.run(1000)
    world.one.here()
    assert world.one.up and not world.one.work.told and pair.load_status()["peer"] == {}


def test_the_other_server_was_gone_before_this_watcher_came(world: World) -> None:
    world.two.crash()
    world.one.here()
    world.one.restart_watcher()
    world.run(pairwatch.SILENT - 30)
    assert not world.one.work.told
    world.run(60)
    assert world.one.work.told == ["nas2 meldet sich nicht"]


def test_a_quick_reboot_changes_nothing(world: World) -> None:
    world.one.crash()
    world.run(100)
    world.one.boot()
    world.run(120)
    assert world.one.up and not world.two.up and not world.both
    assert "bring" not in world.one.work.jobs  # its own settings are the newest


def test_the_watcher_starts_again_without_a_break(world: World) -> None:
    one = world.one
    one.here()
    one.restart_watcher()
    world.run(60)
    assert one.up and one.role == ACTIVE and "stop" not in one.work.jobs
    assert world.nas.lease()["term"] == 2


def test_a_watcher_that_was_away_too_long_stops_first(world: World) -> None:
    one = world.one
    one.on = False  # killed, and the containers go on
    world.run(LIMIT + 10)
    one.on = True
    one.restart_watcher()
    assert one.work.jobs == ["stop"]
    world.run(200)
    assert one.up and not world.both


def test_the_nas_is_gone_for_both(world: World) -> None:
    one, two = world.one, world.two
    one.box.reachable = two.box.reachable = False
    took = world.until(lambda: not one.up, 200)
    assert took <= LIMIT + 60
    world.run(3600)
    assert not one.up and not two.up
    assert one.role == OFF and "NAS" in one.watch.trouble
    one.box.reachable = two.box.reachable = True
    world.until(lambda: one.up, 60)  # the one that had them goes on
    world.run(600)
    assert one.up and not two.up and not world.both
    assert one.work.told == ["Dienste auf nas1 angehalten", "Dienste auf nas1 laufen wieder"]
    assert one.work.words[0].startswith("Das NAS antwortet nicht.")


def test_the_nas_is_full(world: World) -> None:
    """The marker can often be renewed all the same (``pairbox.overwrite``). If not, it is as if the
    NAS were gone, and the message says what is wrong."""
    for server in world.servers:
        server.box.trap = BoxError("Auf dem NAS ist kein Platz mehr.")
    world.run(LIMIT + 60)
    assert not world.one.up and "kein Platz" in world.one.work.words[0]
    for server in world.servers:
        server.box.trap = None
    world.until(lambda: world.one.up, 60)


def test_a_mistake_of_arr_is_like_a_nas_that_is_gone(world: World) -> None:
    one, two = world.one, world.two
    one.box.trap = KeyError("beat")
    world.until(lambda: not one.up, LIMIT + 60)
    assert one.role == OFF and "KeyError" in one.watch.trouble
    assert any("Traceback" in line for line in one.said)
    world.until(lambda: two.up, 400)
    one.box.trap = None
    world.run(600)
    assert one.role == STANDBY and not one.watch.trouble and not world.both


def test_only_the_active_server_loses_the_nas(world: World) -> None:
    one, two = world.one, world.two
    one.box.reachable = False
    world.until(lambda: two.up, 400)
    assert not one.up
    one.box.reachable = True
    world.run(600)
    assert two.up and not one.up and not world.both
    assert one.role == STANDBY


def test_the_nas_is_not_mounted_after_a_reboot(world: World) -> None:
    """An empty media folder is no reason to think that the other server is silent."""
    files, world.nas.files = world.nas.files, None
    world.run(1000)
    assert not world.one.up and not world.two.up
    world.nas.files = files
    world.until(lambda: world.one.up, 60)
    world.run(300)
    assert not world.both


def test_a_marker_that_was_deleted(world: World) -> None:
    assert world.nas.files is not None
    del world.nas.files[LEASE]
    world.run(600)
    assert world.one.up and not world.two.up
    assert world.nas.lease()["server"] == world.one.member.id
    world.nas.files[LEASE] = b"rubbish"
    world.run(600)
    assert world.one.up and not world.two.up


def test_an_old_marker_put_back(world: World) -> None:
    """Its signature is right. Whoever has kept it from the last change could send the services over
    to the other server while they run on this one. The active one cannot know what the other one
    gets to see, so in the end they run nowhere."""
    one, two = world.one, world.two
    seen: Dict[str, bytes] = {}

    def given() -> bool:
        assert world.nas.files is not None
        if world.nas.lease()["state"] == "released":
            seen[LEASE] = world.nas.files[LEASE]
        return two.up

    wish = {"term": world.nas.lease()["term"], "to": two.member.id}
    assert world.nas.files is not None
    world.nas.files[WISH] = SEAL.sign(WISH, wish)
    world.until(given, 200)
    world.nas.files[WISH] = SEAL.sign(WISH, {"term": two.watch.term, "to": one.member.id})
    world.until(lambda: one.up, 200)
    assert SEAL.read(LEASE, seen[LEASE])["to"] == two.member.id  # type: ignore[index]
    world.run(600)
    jobs = len(two.work.jobs)
    for _ in range(300):
        for name in [name for name in world.nas.files if name.startswith("claim-")]:
            del world.nas.files[name]
        world.nas.files[LEASE] = seen[LEASE]
        world.run(2)
    assert two.role == STANDBY and "Marker" in two.watch.trouble
    assert not {"bring", "start"} & set(two.work.jobs[jobs:]) and not world.both
    assert not one.up and one.work.told[-1] == "Dienste auf nas1 angehalten"
    assert one.work.words[-1].startswith("Auf dem NAS setzt etwas den Marker immer wieder zurück.")


def test_a_nas_that_went_back_once(world: World) -> None:
    """Its owner took a snapshot back. The active one puts that right, and nobody notices."""
    assert world.nas.files is not None
    before = dict(world.nas.files)
    world.run(1000)
    world.nas.files = before
    world.run(600)
    assert world.one.up and not world.two.up and not world.one.work.told
    assert "stop" not in world.one.work.jobs[-3:] and not world.one.watch.trouble


def test_somebody_without_the_key_cannot_take_over(world: World) -> None:
    assert world.nas.files is not None
    other = Seal(b"x" * 32)
    record = {"term": 99, "server": "f" * 8, "name": "x", "state": HELD, "to": "", "beat": 1}
    world.nas.files[LEASE] = other.sign(LEASE, record)
    world.nas.files[WISH] = other.sign(WISH, {"to": world.two.member.id, "term": 2})
    world.run(300)
    assert world.one.up and world.nas.lease()["term"] == 2


def wish(world: World, to: Server, term: int = 0) -> None:
    assert world.nas.files is not None
    term = term or world.nas.lease()["term"]
    record = {"to": to.member.id, "term": term, "id": str(world.now)}
    world.nas.files[WISH] = SEAL.sign(WISH, record)


def test_changing_over_by_command(world: World) -> None:
    one, two = world.one, world.two
    wish(world, two)
    took = world.until(lambda: two.up, 200)
    assert took < 120
    assert one.work.jobs[-1] == "final" and not world.both
    world.run(400)
    assert two.work.jobs.count("bring") == 1
    assert one.role == STANDBY and "practice" in one.work.jobs
    assert world.nas.files is not None and WISH not in world.nas.files
    wish(world, one)
    world.until(lambda: one.up, 200)
    assert not world.both


def test_an_old_wish_counts_for_nothing(world: World) -> None:
    wish(world, world.two, 7)
    world.run(100)
    assert world.one.up and world.nas.files is not None and WISH not in world.nas.files


def test_a_change_without_the_other_server(world: World) -> None:
    world.two.crash()
    world.run(200)
    wish(world, world.two)
    world.run(150)
    assert world.one.up and "meldet sich nicht" in world.one.said[-1]


def test_a_change_right_after_joining(world: World) -> None:
    """The active server has not seen a sign of life of the new one yet. The wish waits for it."""
    world.two.crash()
    world.run(400)
    world.one.here()
    world.one.restart_watcher()
    world.two.boot()
    wish(world, world.two)
    world.until(lambda: world.two.up, 200)
    assert not world.both


def test_a_change_whose_last_copy_fails(world: World) -> None:
    world.one.work.fails["final"] = "Platz"
    wish(world, world.two)
    world.run(300)
    assert world.one.up and not world.two.up and not world.both


def test_the_other_server_dies_right_after_the_change(world: World) -> None:
    one, two = world.one, world.two
    wish(world, two)
    world.until(lambda: one.role == STANDBY, 200)
    two.crash()
    world.until(lambda: one.up, PATIENCE + 60)
    assert not world.both


def test_a_takeover_that_does_not_work_gives_back(world: World) -> None:
    one, two = world.one, world.two
    two.work.fails["bring"] = "keine Kopie"
    one.crash()
    world.run(PATIENCE + 200)
    assert not two.up and two.role == STANDBY
    assert two.work.told == ["nas2 kann nicht übernehmen"]
    one.boot()
    world.until(lambda: one.up, 120)
    assert not world.both


def test_services_that_do_not_start_are_tried_again(world: World) -> None:
    one, two = world.one, world.two
    two.work.fails["start"] = "Port 80 ist belegt"
    one.crash()
    world.until(lambda: two.watch.problem == "Port 80 ist belegt", PATIENCE + 100)
    del two.work.fails["start"]
    world.until(lambda: two.watch.phase == "running", 60)
    assert two.watch.problem == "" and two.work.told == ["nas2 hat übernommen"]


def test_one_service_does_not_start_at_all(world: World) -> None:
    """The others run: they are copied, and nobody else takes over."""
    one, two = world.one, world.two
    two.work.fails["start"] = "Port 80 ist belegt"
    one.crash()
    world.run(PATIENCE + 200)
    assert two.role == ACTIVE and two.watch.phase == "running"
    assert two.work.jobs.count("start") == 3 and two.work.jobs[-1] == "copy"
    assert two.work.told == ["Auf nas2 läuft nicht alles"]


def no_docker(server: Server) -> None:
    """Its docker is gone, and with it the services."""
    server.up = False
    server.work.fails.update(copy=NO_DOCKER, start=NO_DOCKER)


def test_a_server_without_docker_hands_over(world: World) -> None:
    one, two = world.one, world.two
    no_docker(one)
    world.until(lambda: two.up, pairwatch.COPY + pairwatch.GIVE_UP + 200)
    world.run(60)
    assert one.work.jobs.count("final") == 1 and one.role == STANDBY
    assert two.work.told == ["nas2 hat übernommen"]
    assert "Docker auf nas1 antwortet nicht" in two.work.words[-1]
    world.run(1000)
    assert two.up and not world.both


def test_a_server_without_docker_keeps_the_lead_if_there_is_nobody_else(world: World) -> None:
    one, two = world.one, world.two
    two.crash()
    no_docker(one)
    world.run(2000)
    assert one.role == ACTIVE and "final" not in one.work.jobs
    assert one.work.told[0] == "Docker auf nas1 antwortet nicht"
    one.work.fails.clear()
    one.up = True
    world.run(100)
    assert one.watch.problem == "" and one.work.told[-1] == "Docker auf nas1 antwortet wieder"


def test_docker_is_back_in_time(world: World) -> None:
    one = world.one
    no_docker(one)
    world.until(lambda: one.watch.docker_gone is not None, pairwatch.COPY + 50)
    world.run(pairwatch.GIVE_UP / 2)
    one.work.fails.clear()
    world.run(pairwatch.GIVE_UP * 2)
    assert one.role == ACTIVE and one.watch.docker_gone is None and "final" not in one.work.jobs


def test_docker_is_known_to_be_gone_on_the_other_one(world: World) -> None:
    one, two = world.one, world.two
    two.work.fails["practice"] = NO_DOCKER
    two.watch.next_practice = 0
    world.run(400)
    no_docker(one)
    world.run(2000)
    assert one.role == ACTIVE and "final" not in one.work.jobs


def test_docker_is_gone_on_both(world: World) -> None:
    """Each tries in turn, and nobody gets a message every time."""
    for server in world.servers:
        no_docker(server)
    world.run(2 * 3600)
    assert world.two.work.jobs.count("bring") > 3
    assert world.two.work.told == ["Docker auf nas2 antwortet nicht"]
    world.one.work.fails.clear()
    world.until(lambda: world.one.up, 1000)
    world.run(1000)
    assert world.one.up and not world.both


def test_the_server_is_shut_down(world: World) -> None:
    one = world.one
    one.here()
    one.watch.leave()
    assert not gate.is_open() and one.work.running == "stop" and one.role == OFF


def test_stopping_is_tried_until_it_works(world: World) -> None:
    one = world.one
    one.work.fails["stop"] = "Docker antwortet nicht"
    one.box.reachable = False
    world.until(lambda: one.watch.problem == "Docker antwortet nicht", 200)
    one.box.reachable = True
    world.run(20)
    assert one.up and one.role == OFF  # back in time, but first everything has to be off
    assert not gate.is_open()
    del one.work.fails["stop"]
    world.until(lambda: one.work.running == "start", 60)
    assert one.work.jobs[-2:] == ["stop", "start"]


def test_a_server_that_was_frozen(world: World) -> None:
    """The host of a virtual machine stops it for ten minutes. Its containers go on where they
    were, there is no way around that. The watcher must see at once that it is too late."""
    one, two = world.one, world.two
    one.asleep_until = world.now + 600
    one.up = False  # frozen: nothing of it runs
    world.until(lambda: two.up, 400)
    world.run(one.asleep_until - world.now)
    one.up = True
    world.until(lambda: not one.up, 60)
    assert one.role == STANDBY and two.up


def test_a_frozen_server_nobody_noticed(world: World) -> None:
    """Too long without a signature: it stops before it signs again. The other server could be
    taking over in this very moment."""
    world.two.crash()
    world.one.asleep_until = world.now + LIMIT + 60
    world.run(LIMIT + 62)
    assert world.one.work.running == "stop" and world.one.role == OFF
    assert "stand eine Weile still" in world.one.work.words[-1]
    world.run(60)
    assert world.one.up


def test_nothing_starts_without_the_gate(world: World) -> None:
    for server in world.servers:
        server.here()
        assert gate.is_open() == server.up


@pytest.mark.parametrize("seed", range(25))
def test_whatever_happens_never_both(world: World, seed: int) -> None:
    """Hours of bad luck: power cuts, a NAS that comes and goes, wishes. Then quiet, and exactly one
    server has to run the services."""
    chance = random.Random(seed)
    for _ in range(40):
        server = chance.choice(world.servers)
        what = chance.random()
        if what < 0.3 and server.on:
            server.crash()
        elif what < 0.6 and not server.on:
            server.boot()
        elif what < 0.75:
            server.box.reachable = not server.box.reachable
        elif what < 0.82:
            server.box.deaf = chance.choice([1, 2, 5])
        elif what < 0.9:
            wish(world, server)
        elif server.on:
            server.restart_watcher()
        world.run(chance.choice([4, 6, 10, 20, 60, 100, 200, 400]))
    assert not world.both
    for server in world.servers:
        server.box.reachable, server.box.deaf = True, 0
        if not server.on:
            server.boot()
    world.run(3 * pairwatch.SILENT)
    assert [server.up for server in world.servers].count(True) == 1
    assert sorted(server.role for server in world.servers) == [ACTIVE, STANDBY]
    assert not world.both


def test_the_status_is_only_believed_while_it_is_new(world: World) -> None:
    world.two.here()
    assert pair.load_status()["name"] == "nas2"
    world.now += 100
    assert pair.load_status() == {}
