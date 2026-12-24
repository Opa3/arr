"""An update of one app: what happens, in which order, and that every bad end leads back."""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, Iterator, List, Optional, Tuple

import pytest

from arrcli import envfile, files, safeupdate
from arrcli.catalog import SERVICES
from arrcli.config import Home, State
from arrcli.context import Context
from arrcli.docker import Docker
from arrcli.safeupdate import Job
from arrcli.ui import UserError

from fakes import FakeServer, Reply


class GitHub(FakeServer):
    def __init__(self) -> None:
        super().__init__()
        self.published = ["0.16.0", "0.18.0", "0.17.0"]
        self.more: List[Any] = []
        self.answer: Any = None

    def handle(self, method: str, path: str, headers: Any, body: Any) -> Reply:
        if self.answer is not None:
            return 200, self.answer, {}
        if not path.startswith(("/repos/Opa3/AudioARR/releases", "/repos/Opa3/Filmarr/releases")):
            return 404, {"message": "Not Found"}, {}
        entries = [{"tag_name": f"v{v}", "draft": False} for v in self.published]
        return 200, [*entries, *self.more], {}


class World:
    """A Docker that runs an app in whatever version ``.env`` says. A version may be broken, and
    each one leaves its mark in the settings, as a migration of the database does."""

    def __init__(self, home: Home) -> None:
        self.home = home
        self.done: List[str] = []
        self.crashing: List[str] = []
        self.hanging: List[str] = []
        self.pull_says = ""
        self.fails: Dict[str, str] = {}  # "stop" or "up 0.17.0" -> what Docker says
        self.up_with: Optional[str] = None
        self.stopping = False
        """A "stop" whose caller is gone: Docker goes on with it."""
        self.fixed_image = ""
        self.past_restarts = 0
        self.looks = 0

    @property
    def version(self) -> str:
        return self.home.env()["AUDIOARR_VERSION"]

    @property
    def database(self) -> Path:
        return self.home.config_root / "audioarr" / "app.db"

    def compose(self, *args: str, capture: bool = False, check: bool = True) -> str:
        words = [a for a in args if not a.startswith("-") and a != "audioarr"]
        what = f"up {self.version}" if words == ["up"] else " ".join(words)
        self.done.append(what)
        if what in self.fails:
            raise UserError(self.fails[what])
        if words == ["stop"]:
            self.up_with, self.stopping = None, False
        elif words == ["up"] and self.stopping:
            pass  # it still runs, so there is nothing to do
        elif words == ["up"]:
            self.up_with, self.looks = self.version, 0
            with self.database.open("a", encoding="utf-8") as out:
                out.write(f"used by {self.version}\n")
        return ""

    def restarts(self, name: str) -> int:
        self.looks += 1
        return self.past_restarts + (self.looks if self.up_with in self.crashing else 0)

    def state(self, name: str) -> Optional[Tuple[str, str]]:
        if self.stopping:
            self.up_with, self.stopping = None, False
        if self.up_with is None:
            return None
        if self.up_with in self.crashing:
            return "restarting", "starting"
        return "running", "starting" if self.up_with in self.hanging else "healthy"


@pytest.fixture
def github(monkeypatch: pytest.MonkeyPatch) -> Iterator[GitHub]:
    with GitHub() as server:
        monkeypatch.setenv("ARR_GITHUB_API", server.url)
        yield server


@pytest.fixture
def world(home: Home, monkeypatch: pytest.MonkeyPatch, github: GitHub) -> World:
    seen = World(home)
    clock = [0.0]

    def sleep(seconds: float) -> None:
        clock[0] += seconds

    monkeypatch.setattr(
        safeupdate,
        "time",
        SimpleNamespace(sleep=sleep, monotonic=lambda: clock[0], time=lambda: 1e9 + clock[0]),
    )
    monkeypatch.setattr(safeupdate, "_answers", lambda address: False)

    def pull(self: Docker, image: str) -> str:
        seen.done.append(f"pull {image.rpartition(':')[2]}")
        return seen.pull_says

    def image(self: Docker, name: str) -> str:
        return seen.fixed_image or SERVICES[name].image_at(seen.version)

    monkeypatch.setattr(Docker, "compose", lambda self, *a, **more: seen.compose(*a, **more))
    monkeypatch.setattr(Docker, "pull", pull)
    monkeypatch.setattr(Docker, "service_image", image)
    monkeypatch.setattr(Docker, "restarts", lambda self, name: seen.restarts(name))
    monkeypatch.setattr(Docker, "container_state", lambda self, name: seen.state(name))
    monkeypatch.setattr(Docker, "logs", lambda self, name, tail=400: "line 1\nno such column\n")

    config = home.path / "config"
    seen_env = {
        "CONFIG_ROOT": str(config), "MEDIA_ROOT": str(home.path.parent / "media"),
        "AUDIOARR_VERSION": "0.16.0", "PUID": str(os.geteuid()), "PGID": str(os.getegid()),
    }  # fmt: skip
    (config / "audioarr" / "covers").mkdir(parents=True)
    home.save_env(seen_env)
    home.save_state(State(packages=["audioarr"]))
    seen.database.write_text("made by 0.16.0\n", encoding="utf-8")
    seen.database.chmod(0o640)
    (config / "audioarr" / "covers" / "link").symlink_to("../app.db")
    seen.up_with = "0.16.0"
    return seen


def update(ctx: Context, wanted: str = "", seen: Optional[List[Job]] = None) -> Job:
    def report(job: Job) -> None:
        if seen is not None:
            seen.append(Job(**vars(job)))

    with safeupdate.alone(ctx.home, wait=False):
        return safeupdate.update(ctx, "audioarr", wanted, "request-1", report)


def kept(home: Home) -> List[str]:
    return [p.name for p in safeupdate.backups(home, "audioarr")]


def nothing_left(home: Home) -> bool:
    beside = [p.name for p in home.config_root.iterdir()]
    folder = safeupdate.folder(home) / "audioarr" / "backups"
    partial = list(folder.glob("*.partial")) if folder.exists() else []
    return beside == ["audioarr"] and not partial and not safeupdate.journal_file(home).exists()


# --- the good way --------------------------------------------------------------------------------


def test_the_image_comes_first_then_the_copy_then_the_new_version(
    ctx: Context, world: World
) -> None:
    seen: List[Job] = []
    job = update(ctx, "0.17.0", seen)
    assert (job.state, job.old, job.new, job.id, job.code) == (
        "done", "0.16.0", "0.17.0", "request-1", "",
    )  # fmt: skip
    assert world.done == ["pull 0.17.0", "stop", "up 0.17.0"]
    assert world.up_with == world.version == "0.17.0"
    assert [j.step for j in seen] == ["check", "pull", "backup", "start", "verify", "verify"]
    assert [j.state for j in seen] == ["running"] * 5 + ["done"]
    assert job.started_at.endswith("Z") and job.finished_at >= job.started_at
    assert nothing_left(ctx.home)


def test_the_copy_holds_the_settings_from_before(ctx: Context, world: World) -> None:
    update(ctx, "0.17.0")
    (copy,) = safeupdate.backups(ctx.home, "audioarr")
    assert copy.name.endswith("-0.16.0")
    assert (copy / "app.db").read_text() == "made by 0.16.0\n"
    assert stat.S_IMODE((copy / "app.db").stat().st_mode) == 0o640
    assert (copy / "covers" / "link").is_symlink()
    assert stat.S_IMODE(copy.parent.stat().st_mode) == 0o700
    assert "used by 0.17.0" in world.database.read_text()


def test_without_a_version_it_takes_the_newest(ctx: Context, world: World) -> None:
    assert update(ctx).new == "0.18.0"
    assert world.version == "0.18.0"


def test_only_the_line_with_the_version_changes(ctx: Context, world: World) -> None:
    before = ctx.home.env()
    update(ctx, "0.17.0")
    assert ctx.home.env() == {**before, "AUDIOARR_VERSION": "0.17.0"}
    assert stat.S_IMODE(ctx.home.env_file.stat().st_mode) == 0o600


@pytest.mark.skipif(os.geteuid() != 0, reason="only root can give files away")
def test_files_keep_their_owners(ctx: Context, world: World) -> None:
    os.chown(ctx.home.env_file, 1000, 1000)
    os.chown(world.database, 1001, 1002)
    world.crashing = ["0.17.0"]
    assert update(ctx, "0.17.0").state == "rolled_back"
    assert ctx.home.env_file.stat().st_uid == 1000
    assert (world.database.stat().st_uid, world.database.stat().st_gid) == (1001, 1002)


def test_old_copies_go(ctx: Context, world: World, github: GitHub) -> None:
    folder = safeupdate.folder(ctx.home) / "audioarr" / "backups"
    for day in range(1, 5):
        (folder / f"2026-01-0{day}-120000-0.1.{day}").mkdir(parents=True)
    update(ctx, "0.17.0")
    names = kept(ctx.home)
    assert len(names) == safeupdate.KEEP
    assert names[:2] == ["2026-01-03-120000-0.1.3", "2026-01-04-120000-0.1.4"]


def test_a_container_without_a_healthcheck_is_asked_itself(
    ctx: Context, world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    world.hanging = ["0.17.0"]
    asked: List[str] = []
    monkeypatch.setattr(safeupdate, "_answers", lambda address: bool(asked.append(address)) or True)
    assert update(ctx, "0.17.0").state == "done"
    assert asked == [f"http://127.0.0.1:{SERVICES['audioarr'].published_port}"] * safeupdate.STEADY


# --- what stops it before anything happens -------------------------------------------------------


@pytest.mark.parametrize(
    ("wanted", "code"),
    [
        ("0.16.0", "not_newer"),
        ("0.15.0", "unknown_version"),
        ("0.19.0", "unknown_version"),
        ("0.17.0-rc1", "unknown_version"),
        ("latest", "unknown_version"),
        ("0.20.0", "unknown_version"),  # a draft
        ("0.21.0", "unknown_version"),  # a prerelease
    ],
)
def test_only_a_newer_published_version(
    ctx: Context, world: World, github: GitHub, wanted: str, code: str
) -> None:
    github.more = [
        {"tag_name": "v0.20.0", "draft": True},
        {"tag_name": "v0.21.0", "prerelease": True},
        {"tag_name": "nightly"},
        "nonsense",
    ]
    job = update(ctx, wanted)
    assert (job.state, job.code) == ("failed", code)
    assert world.done == [] and world.version == "0.16.0"
    assert "Geändert wurde nichts" in job.words()


def test_an_older_published_version_is_refused(ctx: Context, world: World, github: GitHub) -> None:
    github.published.append("0.9.0")
    assert update(ctx, "0.9.0").code == "not_newer"


def test_github_has_to_answer(
    ctx: Context, world: World, github: GitHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    github.answer = {"message": "rate limit"}
    assert update(ctx).code == "github_unreachable"
    monkeypatch.setenv("ARR_GITHUB_API", "http://127.0.0.1:9")
    assert update(ctx).code == "github_unreachable"
    assert world.done == []


def test_an_image_of_their_own_stays(ctx: Context, world: World) -> None:
    world.fixed_image = "example.com/my/audioarr:dev"
    job = update(ctx, "0.17.0")
    assert (job.code, job.detail) == ("custom_image", "example.com/my/audioarr:dev")
    ctx.home.save_env({**ctx.home.env(), "AUDIOARR_VERSION": "main"})
    assert update(ctx, "0.17.0").code == "custom_image"


def test_an_app_that_is_not_installed(ctx: Context, world: World) -> None:
    with safeupdate.alone(ctx.home, wait=False):
        assert safeupdate.update(ctx, "filmarr").code == "not_installed"
        assert safeupdate.update(ctx, "radarr").code == "not_installed"


@pytest.mark.parametrize(
    ("says", "code"),
    [
        ("Error response from daemon: manifest unknown", "image_missing"),
        ("no space left on device", "pull_failed"),
        ("denied", "pull_failed"),
    ],
)
def test_the_old_version_runs_on_without_the_new_image(
    ctx: Context, world: World, says: str, code: str
) -> None:
    world.pull_says = says
    job = update(ctx, "0.17.0")
    assert (job.state, job.code, job.detail) == ("failed", code, says)
    assert world.up_with == "0.16.0" and "stop" not in world.done


def test_a_full_disk_is_noticed_before_the_app_stops(
    ctx: Context, world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(files, "size_of", lambda path: 10**18)
    job = update(ctx, "0.17.0")
    assert (job.state, job.code) == ("failed", "no_space")
    assert "stop" not in world.done


# --- back to the old version ---------------------------------------------------------------------


@pytest.mark.parametrize("how", ["crashing", "hanging", "up"])
def test_a_version_that_does_not_run_is_undone(ctx: Context, world: World, how: str) -> None:
    if how == "up":
        world.fails["up 0.17.0"] = "port is already allocated"
    else:
        setattr(world, how, ["0.17.0"])
    seen: List[Job] = []
    job = update(ctx, "0.17.0", seen)
    codes = {"crashing": "crashed", "hanging": "not_healthy", "up": "start_failed"}
    assert (job.state, job.code) == ("rolled_back", codes[how])
    assert world.version == world.up_with == "0.16.0"
    assert world.database.read_text() == "made by 0.16.0\nused by 0.16.0\n"  # nothing of 0.17.0
    assert "no such column" in job.detail  # from the log of the version that failed
    log = safeupdate.folder(ctx.home) / "audioarr" / "0.17.0.log"
    assert "no such column" in log.read_text() and stat.S_IMODE(log.stat().st_mode) == 0o600
    assert seen[-2].step == "rollback"
    assert nothing_left(ctx.home) and kept(ctx.home) == []
    assert "0.16.0 läuft wieder" in job.words()


def test_the_settings_cannot_be_copied(
    ctx: Context, world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(source: Path, target: Path) -> None:
        target.mkdir()
        raise OSError("Input/output error")

    monkeypatch.setattr(files, "copy_folder", broken)
    job = update(ctx, "0.17.0")
    assert (job.state, job.code) == ("failed", "backup_failed")
    assert world.done == ["pull 0.17.0", "stop", "stop", "up 0.16.0"]
    assert world.up_with == world.version == "0.16.0"
    assert nothing_left(ctx.home) and kept(ctx.home) == []


def test_the_old_version_does_not_come_back(
    ctx: Context, world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Not the fault of the update, but nobody may read "the old version runs" then."""
    monkeypatch.setattr(files, "copy_folder", lambda *a: files.move(Path("/no"), Path("/no")))
    world.crashing = ["0.16.0"]
    job = update(ctx, "0.17.0")
    assert (job.state, job.code) == ("broken", "backup_failed") and "Neustarts" in job.detail


def test_neither_version_runs(ctx: Context, world: World) -> None:
    world.crashing = ["0.16.0", "0.17.0"]
    job = update(ctx, "0.17.0")
    assert (job.state, job.code) == ("broken", "crashed")
    assert world.version == "0.16.0"
    (copy,) = safeupdate.backups(ctx.home, "audioarr")  # stays: nobody knows what is wrong
    assert str(copy) in job.detail and "arr logs audioarr" in job.words()
    assert not safeupdate.journal_file(ctx.home).exists()


# --- cut off -------------------------------------------------------------------------------------


class Cut(BaseException):
    """The power is gone."""


def cut_at(ctx: Context, world: World, monkeypatch: pytest.MonkeyPatch, step: str) -> None:
    def report(job: Job) -> None:
        if job.step == step:
            raise Cut

    with pytest.raises(Cut), safeupdate.alone(ctx.home, wait=False):
        safeupdate.update(ctx, "audioarr", "0.17.0", "request-1", report)
    world.done.clear()


def recover(ctx: Context) -> Optional[Job]:
    with safeupdate.alone(ctx.home, wait=False):
        return safeupdate.recover(ctx)


def test_nothing_to_put_right(ctx: Context, world: World) -> None:
    assert recover(ctx) is None
    update(ctx, "0.17.0")
    assert recover(ctx) is None


@pytest.mark.parametrize("step", ["check", "pull"])
def test_cut_off_while_the_old_version_still_ran(
    ctx: Context, world: World, monkeypatch: pytest.MonkeyPatch, step: str
) -> None:
    """The app shows "running" until somebody says otherwise."""
    cut_at(ctx, world, monkeypatch, step)
    job = recover(ctx)
    assert job and (job.state, job.code) == ("failed", "interrupted")
    assert world.done == [] and world.up_with == "0.16.0" and nothing_left(ctx.home)


@pytest.mark.parametrize("step", ["backup", "start"])
def test_cut_off_before_the_new_version(
    ctx: Context, world: World, monkeypatch: pytest.MonkeyPatch, step: str
) -> None:
    cut_at(ctx, world, monkeypatch, step)
    job = recover(ctx)
    assert job and (job.code, job.id) == ("interrupted", "request-1")
    assert job.state == ("failed" if step == "backup" else "rolled_back")
    assert world.up_with == world.version == "0.16.0"
    assert "0.17.0" not in world.database.read_text()
    assert nothing_left(ctx.home)


def test_cut_off_while_docker_stops_the_app(
    ctx: Context, world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """arr is gone, Docker is not: it stops the app only after arr has come back."""
    cut_at(ctx, world, monkeypatch, "backup")
    world.stopping = True
    job = recover(ctx)
    assert job and (job.state, job.code) == ("failed", "interrupted")
    assert world.up_with == "0.16.0" and not world.stopping


def test_cut_off_while_the_new_version_started(
    ctx: Context, world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    cut_at(ctx, world, monkeypatch, "verify")
    world.past_restarts = 7  # of the container that Docker has started again since
    job = recover(ctx)
    assert job and job.state == "done" and world.up_with == "0.17.0"
    assert nothing_left(ctx.home) and len(kept(ctx.home)) == 1


def test_cut_off_and_the_new_version_does_not_run(
    ctx: Context, world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    cut_at(ctx, world, monkeypatch, "verify")
    world.crashing = ["0.17.0"]
    job = recover(ctx)
    assert job and (job.state, job.code) == ("rolled_back", "interrupted")
    assert world.up_with == "0.16.0" and "0.17.0" not in world.database.read_text()
    (copy,) = safeupdate.backups(ctx.home, "audioarr")  # what the new version had, just in case
    assert copy.name.endswith("-0.17.0") and "used by 0.17.0" in (copy / "app.db").read_text()


@pytest.mark.parametrize("moves", [0, 1])
def test_cut_off_on_the_way_back(
    ctx: Context, world: World, monkeypatch: pytest.MonkeyPatch, moves: int
) -> None:
    """Before the settings of the new version were put aside, and before the copy took their
    place."""
    world.crashing = ["0.17.0"]
    real, seen = files.move, []

    def move(old: Path, new: Path) -> None:
        if old.parent == ctx.home.config_root:
            seen.append(old)
            if len(seen) > moves:
                raise Cut
        real(old, new)

    with monkeypatch.context() as patch:
        patch.setattr(files, "move", move)
        with pytest.raises(Cut):
            update(ctx, "0.17.0")
    assert world.database.exists() == (moves == 0)
    job = recover(ctx)
    assert job and job.state == "rolled_back"
    assert world.database.read_text() == "made by 0.16.0\nused by 0.16.0\n"
    assert nothing_left(ctx.home)


def test_an_unreadable_journal_is_said(ctx: Context, world: World) -> None:
    safeupdate.ensure_folder(safeupdate.folder(ctx.home), 0o700)
    envfile.write(safeupdate.journal_file(ctx.home), json.dumps({"job": {"app": 1}}))
    with pytest.raises(UserError, match="unlesbar"):
        recover(ctx)


def test_one_at_a_time(ctx: Context, world: World) -> None:
    busy = pytest.raises(UserError, match="schon ein Update")
    with safeupdate.alone(ctx.home, wait=False), busy:
        update(ctx, "0.17.0")


# --- what the apps know --------------------------------------------------------------------------


def test_the_words_the_apps_know() -> None:
    """The apps translate these codes and steps. A new one has to be added there too."""
    assert list(safeupdate.STEP_WORDS) == [
        "check", "pull", "backup", "start", "verify", "rollback",
    ]  # fmt: skip
    assert set(safeupdate.WORDS) == {
        "bad_request", "not_installed", "github_unreachable", "unknown_version", "not_newer",
        "custom_image", "image_missing", "pull_failed", "no_space", "nas_missing",
        "backup_failed", "crashed", "not_healthy", "start_failed", "interrupted",
    }  # fmt: skip
