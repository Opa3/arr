"""The way from the button in AudioARR and Filmarr to an update: the request as a file, the unit
that sees it, and ``arr updater``."""

# ruff: noqa: F811  (the fixtures of test_cli.py are imported and asked for by name)

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import sys
import tarfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable, Dict, List

import pytest

from arrcli import catalog, compose, envfile, install, safeupdate, updater
from arrcli.catalog import SERVICES, updatable
from arrcli.config import Home, State
from arrcli.connect.apps import App
from arrcli.context import Context
from arrcli.docker import Docker
from arrcli.safeupdate import Job
from arrcli.ui import Console, UserError
from test_cli import Calls, calls, home, installed, run, state  # noqa: F401  (fixtures)

from conftest import needs_compose
from fakes import FakeApp

GOOD = {"protocol": 1, "id": "0123abcd-4567", "action": "update", "version": "0.17.0"}


# --- what the app may put there ------------------------------------------------------------------


@pytest.fixture
def box(tmp_path: Path) -> Path:
    path = updater.inbox(Home(tmp_path), "audioarr")
    path.mkdir(parents=True)
    return path


def take(tmp_path: Path) -> Any:
    return updater.take_request(Home(tmp_path), "audioarr")


def test_a_request(box: Path, tmp_path: Path) -> None:
    assert take(tmp_path) is None
    (box / "request.json").write_text(json.dumps(GOOD))
    assert take(tmp_path) == {"id": "0123abcd-4567", "version": "0.17.0"}
    assert list(box.iterdir()) == [] and take(tmp_path) is None  # once


@pytest.mark.parametrize(
    "change",
    [
        {"protocol": 2},
        {"protocol": None},
        {"action": "remove"},
        {"version": "latest"},
        {"version": "0.17.0 && reboot"},
        {"version": "0.17.0\n0.18.0"},
        {"version": ["0.17.0"]},
        {"version": None},
        {"id": "short"},
        {"id": "x" * 65},
        {"id": "../../etc/passwd"},
        {"id": 12345678},
    ],
    ids=str,
)
def test_what_is_no_request(box: Path, tmp_path: Path, change: Dict[str, Any]) -> None:
    (box / "request.json").write_text(json.dumps({**GOOD, **change}))
    assert take(tmp_path) == {}
    assert list(box.iterdir()) == []


@pytest.mark.parametrize(
    "data",
    [b"", b"\xff\xfe", b"[1]", b"null", b'{"protocol": 1', b"[" * 4000, b" " * 5000 + b"{}"],
    ids=lambda d: repr(d[:12]),
)
def test_garbage(box: Path, tmp_path: Path, data: bytes) -> None:
    (box / "request.json").write_bytes(data)
    assert take(tmp_path) == {} and list(box.iterdir()) == []


def _link(path: Path) -> None:
    secret = path.parent.parent / "secret.json"
    secret.write_text(json.dumps(GOOD))
    path.symlink_to(secret)


def _dangling(path: Path) -> None:
    path.symlink_to("/nowhere")


def _folder(path: Path) -> None:
    (path / "deep").mkdir(parents=True)
    (path / "deep" / "out").symlink_to(path.parent.parent)
    (path.parent.parent / "stays").write_text("x")


@pytest.mark.parametrize("make", [_link, _dangling, os.mkfifo, _folder], ids=lambda m: m.__name__)
def test_nothing_in_the_inbox_is_followed_or_waited_for(
    box: Path, tmp_path: Path, make: Callable[[Path], None]
) -> None:
    make(box / "request.json")
    others = {p.name for p in box.parent.iterdir()}
    assert take(tmp_path) == {}
    assert list(box.iterdir()) == []
    assert {p.name for p in box.parent.iterdir()} == others


def test_an_inbox_that_is_a_link_is_not_opened(box: Path, tmp_path: Path) -> None:
    box.rmdir()
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "request.json").write_text(json.dumps(GOOD))
    box.symlink_to(elsewhere)
    assert take(tmp_path) is None and (elsewhere / "request.json").exists()


# --- the folders and compose.yaml ----------------------------------------------------------------


def test_only_the_two_apps_and_only_when_switched_on() -> None:
    packages = ["audiobooks", "movies", "audioarr", "filmarr"]
    off = compose.render(State(packages=packages))
    assert "/arr/inbox" not in off and "/arr/status" not in off
    on = compose.render(State(packages=packages, updater=True))
    added = [line.strip() for line in on.splitlines() if line not in off.splitlines()]
    assert sorted(added) == [
        '- "./updater/audioarr/inbox:/arr/inbox"',
        '- "./updater/audioarr/status:/arr/status:ro"',
        '- "./updater/filmarr/inbox:/arr/inbox"',
        '- "./updater/filmarr/status:/arr/status:ro"',
    ]
    assert "docker.sock" not in on


def test_the_apps_can_be_updated_by_themselves() -> None:
    assert updatable(list(SERVICES)) == ["audioarr", "filmarr"]
    for name in ("audioarr", "filmarr"):
        svc = SERVICES[name]
        assert svc.version_env == f"{name.upper()}_VERSION"
        assert "${" + svc.version_env + "}" in svc.image
        assert svc.image_at("1.2.3").endswith(f"/{name}:1.2.3")
        assert svc.config_path == "/config"
    assert catalog.SERVICES["radarr"].releases == ""


@needs_compose
def test_docker_compose_accepts_the_two_folders(calls: Calls, installed: Path) -> None:
    here = Home(installed)
    mine = here.load_state()
    mine.updater = True
    (installed / "compose.yaml").write_text(compose.render(mine), encoding="utf-8")
    done = subprocess.run(
        ["docker", "compose", "--project-directory", str(installed), "config", "--format", "json"],
        capture_output=True, text=True, check=False,
    )  # fmt: skip
    assert done.returncode == 0, done.stderr
    volumes = json.loads(done.stdout)["services"]["filmarr"]["volumes"]
    found = {v["target"]: v for v in volumes}
    assert found["/arr/inbox"]["source"] == str(installed / "updater" / "filmarr" / "inbox")
    assert not found["/arr/inbox"].get("read_only") and found["/arr/status"]["read_only"]


# --- arr updater run -----------------------------------------------------------------------------


@pytest.fixture
def ready(tmp_path: Path) -> Context:
    here = Home(tmp_path / "arr")
    ctx = Context(here, Console(assume_yes=True), Docker(here))
    ids = {"PUID": str(os.geteuid()), "PGID": str(os.getegid())}
    env = {"AUDIOARR_VERSION": "0.16.0", "FILMARR_VERSION": "0.7.0", **ids}
    ctx.home.path.mkdir(parents=True)
    ctx.home.save_env({**env, "CONFIG_ROOT": str(ctx.home.path / "config")})
    mine = State(packages=["audioarr", "filmarr"], updater=True)
    ctx.home.save_state(mine)
    updater.ensure_folders(ctx.home, mine, ctx.home.env())
    return ctx


def told(ctx: Context, name: str = "audioarr") -> Dict[str, Any]:
    return json.loads(updater.status_file(ctx.home, name).read_text(encoding="utf-8"))


def ask(ctx: Context, name: str = "audioarr", **change: Any) -> None:
    file = updater.inbox(ctx.home, name) / "request.json"
    file.write_text(json.dumps({**GOOD, **change}))


def test_the_folders_and_who_may_do_what(ready: Context) -> None:
    top = ready.home.path / "updater"
    modes = {
        str(p.relative_to(top)): stat.S_IMODE(p.stat().st_mode)
        for p in [top, *top.rglob("*")]
        if "filmarr" not in str(p)
    }
    assert modes == {
        ".": 0o700,
        "audioarr": 0o700,
        "audioarr/inbox": 0o700,
        "audioarr/status": 0o755,
        "audioarr/status/status.json": 0o644,
    }
    assert told(ready) == {"protocol": 1, "arr": updater.__version__, "job": None}


@pytest.mark.skipif(os.geteuid() != 0, reason="only root can give folders away")
def test_only_the_inbox_belongs_to_the_app(ready: Context) -> None:
    env = {**ready.home.env(), "PUID": "1000", "PGID": "1001"}
    updater.ensure_folders(ready.home, ready.home.load_state(), env)
    top = ready.home.path / "updater" / "filmarr"
    assert ((top / "inbox").stat().st_uid, (top / "inbox").stat().st_gid) == (1000, 1001)
    assert (top / "status").stat().st_uid == 0 and top.stat().st_uid == 0


def test_a_request_becomes_an_update(ready: Context, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: List[Any] = []

    def update(ctx: Context, name: str, wanted: str, request: str, report: Any) -> Job:
        job = Job(name, wanted, "0.16.0", request, started_at="2026-01-01T10:00:00Z")
        report(job)
        seen.append((name, wanted, told(ctx)["job"]["state"]))
        return safeupdate.finish(job, "done", report)

    monkeypatch.setattr(safeupdate, "update", update)
    assert updater.run(ready) == []
    ask(ready)
    (job,) = updater.run(ready)
    assert seen == [("audioarr", "0.17.0", "running")] and job.state == "done"
    answer = told(ready)["job"]
    assert (answer["id"], answer["state"], answer["old"], answer["new"]) == (
        "0123abcd-4567", "done", "0.16.0", "0.17.0",
    )  # fmt: skip
    assert told(ready, "filmarr")["job"] is None
    last = updater.last_job(ready.home, "audioarr")
    assert last and last.state == "done"
    assert updater.run(ready) == []


def test_a_bad_request_gets_an_answer(ready: Context) -> None:
    ask(ready, version="latest")
    (job,) = updater.run(ready)
    assert (job.state, job.code) == ("failed", "bad_request")
    assert told(ready)["job"]["code"] == "bad_request"


def test_switched_off_nothing_is_taken(ready: Context) -> None:
    ready.home.save_state(State(packages=["audioarr"], updater=False))
    ask(ready)
    assert updater.run(ready) == []


def test_what_was_cut_off_comes_first(ready: Context, monkeypatch: pytest.MonkeyPatch) -> None:
    cut_off = Job("audioarr", "0.17.0", "0.16.0", "0123abcd-4567")

    def recover(ctx: Context, report: Any) -> Job:
        return safeupdate.finish(cut_off, "rolled_back", report, safeupdate.Stop("interrupted"))

    monkeypatch.setattr(safeupdate, "recover", recover)
    assert [j.state for j in updater.run(ready)] == ["rolled_back"]
    assert told(ready)["job"]["code"] == "interrupted"


# --- systemd -------------------------------------------------------------------------------------


def test_the_units() -> None:
    here = Home(Path("/opt/arr"))
    watch, work = updater.path_unit(here), updater.service_unit(here)
    assert [line for line in watch.splitlines() if line.startswith("PathExists")] == [
        "PathExists=/opt/arr/updater/audioarr/inbox/request.json",
        "PathExists=/opt/arr/updater/filmarr/inbox/request.json",
        "PathExists=/opt/arr/updater/journal.json",
    ]
    start = f'ExecStart="{sys.executable}" "{updater.program()}" --home "/opt/arr" updater run'
    assert start in work.splitlines()
    assert updater.program().is_file()
    # a limit would end the watching for good, no pause would let an app keep the server busy
    assert "StartLimitIntervalSec=0" in work and "ExecStopPost=/bin/sleep 10" in work
    odd = updater.service_unit(Home(Path('/srv/a b/100%/"x"/$HOME')))
    assert '--home "/srv/a b/100%%/\\"x\\"/$$HOME"' in odd


@pytest.mark.skipif(shutil.which("systemd-analyze") is None, reason="no systemd here")
def test_systemd_understands_the_units(tmp_path: Path) -> None:
    here = Home(tmp_path / "with space")
    (tmp_path / "arr-updater.path").write_text(updater.path_unit(here))
    (tmp_path / "arr-updater.service").write_text(updater.service_unit(here))
    done = subprocess.run(
        ["systemd-analyze", "verify", str(tmp_path / "arr-updater.path")],
        capture_output=True, text=True, check=False,
    )  # fmt: skip
    assert "arr-updater" not in done.stderr, done.stderr


# --- arr updater ---------------------------------------------------------------------------------


@pytest.fixture
def systemd(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    seen = SimpleNamespace(folder=tmp_path / "systemd", calls=[], problem="")

    def systemctl(*args: str) -> Any:
        seen.calls.append(args)
        bad = seen.problem and args[0] == "restart"
        return SimpleNamespace(returncode=1 if bad else 0, stderr=seen.problem, stdout="")

    monkeypatch.setenv("ARR_SYSTEMD_DIR", str(seen.folder))
    monkeypatch.setattr(updater.Systemd, "available", staticmethod(lambda: True))
    monkeypatch.setattr(updater.Systemd, "_systemctl", staticmethod(systemctl))
    monkeypatch.setattr("arrcli.updatercli.os.geteuid", lambda: 0)
    return seen


@pytest.fixture
def as_root(monkeypatch: pytest.MonkeyPatch) -> None:
    if os.geteuid() != 0:
        monkeypatch.setattr(os, "chown", lambda *a, **k: None)
        monkeypatch.setattr(os, "fchown", lambda *a, **k: None)


def test_on_and_off(
    installed: Path, calls: Calls, systemd: SimpleNamespace, as_root: None,
    capsys: pytest.CaptureFixture[str],
) -> None:  # fmt: skip
    before = os.umask(0)  # root runs what the units say, so nobody else may write there
    try:
        assert run(installed, "-y", "updater", "on") == 0
    finally:
        os.umask(before)
    assert {p.stat().st_mode & 0o777 for p in systemd.folder.iterdir()} == {0o644}
    assert state(installed)["updater"] is True
    assert "/arr/inbox" in (installed / "compose.yaml").read_text()
    assert (installed / "updater" / "filmarr" / "status" / "status.json").exists()
    assert {p.name for p in systemd.folder.iterdir()} == {
        "arr-updater.path", "arr-updater.service",
    }  # fmt: skip
    assert ("enable", "arr-updater.path") in systemd.calls
    assert calls.compose == [("up", "-d", "--no-deps", "audioarr", "filmarr")]
    out = capsys.readouterr().out
    assert "Eingeschaltet" in out and "Update-Hinweis" in out  # no key yet: by hand

    calls.compose.clear()
    assert run(installed, "updater") == 0
    assert "arr wartet auf Aufträge" in capsys.readouterr().out

    assert run(installed, "updater", "off") == 0
    assert state(installed)["updater"] is False
    assert "/arr/inbox" not in (installed / "compose.yaml").read_text()
    assert list(systemd.folder.iterdir()) == []
    assert ("disable", "--now", "arr-updater.path") in systemd.calls
    assert calls.compose == [("up", "-d", "--no-deps", "audioarr", "filmarr")]
    assert run(installed, "updater", "off") == 0  # twice does no harm
    assert run(installed, "updater") == 0
    assert "Aus." in capsys.readouterr().out


def test_a_stopped_app_stays_stopped(
    installed: Path,
    calls: Calls,
    systemd: SimpleNamespace,
    as_root: None,
) -> None:
    calls.running = ["filmarr", "radarr"]
    assert run(installed, "-y", "updater", "on") == 0
    assert calls.compose == [("up", "-d", "--no-deps", "filmarr")]


def test_on_needs_a_yes_an_app_and_root(
    installed: Path, calls: Calls, systemd: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:  # fmt: skip
    assert run(installed, "updater", "on") == 1  # nobody there to ask
    monkeypatch.setattr("arrcli.updatercli.updatable", lambda names: [])
    assert run(installed, "-y", "updater", "on") == 1
    assert "arr add audioarr" in capsys.readouterr().err
    monkeypatch.setattr("arrcli.updatercli.os.geteuid", lambda: 1000)
    assert run(installed, "-y", "updater", "on") == 1
    assert "sudo arr updater on" in capsys.readouterr().err
    assert run(installed, "-y", "updater", "off") == 1
    assert "updater" not in state(installed) or not state(installed)["updater"]
    assert not systemd.folder.exists() and calls.compose == []


def test_systemd_says_no(
    installed: Path, calls: Calls, systemd: SimpleNamespace, as_root: None,
    capsys: pytest.CaptureFixture[str],
) -> None:  # fmt: skip
    systemd.problem = "Unit is masked."
    assert run(installed, "-y", "updater", "on") == 1
    assert "Unit is masked." in capsys.readouterr().err


def test_without_systemd_it_says_what_to_run(
    installed: Path, calls: Calls, systemd: SimpleNamespace, as_root: None,
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:  # fmt: skip
    monkeypatch.setattr(updater.Systemd, "available", staticmethod(lambda: False))
    assert run(installed, "-y", "updater", "on") == 0
    assert "updater run" in "".join(capsys.readouterr())
    assert run(installed, "updater") == 0
    assert "Aufträge bleiben liegen" in "".join(capsys.readouterr())


def test_on_switches_the_hint_on_in_the_apps(
    installed: Path, calls: Calls, systemd: SimpleNamespace, as_root: None,
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:  # fmt: skip
    with FakeApp("audioarr") as app:
        app.api_key = "key-of-audioarr"
        Home(installed).save_secrets({"audioarr": {"api_key": "key-of-audioarr"}})
        monkeypatch.setattr("arrcli.updatercli.App", lambda name, url: App(name, app.url))
        assert run(installed, "-y", "updater", "on") == 0
        assert app.settings["updates"] == {"enabled": True}
    out = capsys.readouterr().out
    assert "In Filmarr noch den Update-Hinweis" in out and "In AudioARR" not in out
    assert "key-of-audioarr" not in out


def test_status_tells_the_last_update(
    installed: Path, calls: Calls, systemd: SimpleNamespace, as_root: None,
    capsys: pytest.CaptureFixture[str],
) -> None:  # fmt: skip
    assert run(installed, "-y", "updater", "on") == 0
    here = Home(installed)
    raw = {"app": "filmarr", "old": "0.7.0", "new": "0.8.0", "id": "0123abcd-4567"}
    more = {"state": "rolled_back", "code": "crashed", "finished_at": "2026-01-01T10:00:00Z"}
    updater.write_status(here, "filmarr", {**raw, **more, "added_later": 1})
    (installed / "updater" / "filmarr" / "backups" / "2026-01-01-100000-0.6.0").mkdir(parents=True)
    capsys.readouterr()
    assert run(installed, "updater", "status") == 0
    out = capsys.readouterr().out
    assert "0.7.0 → 0.8.0" in out and "stürzte beim Start ab" in out
    assert "0.7.0 läuft wieder" in out and "2026-01-01-100000-0.6.0" in out


def test_run_says_how_it_went(
    installed: Path, calls: Calls, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:  # fmt: skip
    jobs = [
        Job("audioarr", "0.17.0", "0.16.0", state="done"),
        Job("filmarr", "0.8.0", "0.7.0", state="broken", code="crashed", detail="Traceback"),
    ]
    monkeypatch.setattr(updater, "run", lambda ctx: jobs)
    assert run(installed, "updater", "run") == 0
    text = "".join(capsys.readouterr())
    assert "AudioARR 0.17.0 läuft" in text and "Traceback" in text


# --- arr update audioarr -------------------------------------------------------------------------


@pytest.fixture
def engine(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    seen = SimpleNamespace(asked=[], ends={}, cut_off=None)

    def update(ctx: Context, name: str, wanted: str = "", request: str = "", report: Any = None):
        seen.asked.append((name, wanted))
        job = Job(name, wanted or "9.0.0", "0.1.0")
        report(job)
        report(job)
        end = seen.ends.get(name, ("done", ""))
        if end == "break":
            raise KeyboardInterrupt
        why = safeupdate.Stop(end[1], "the detail") if end[1] else None
        return safeupdate.finish(job, end[0], report, why)

    monkeypatch.setattr(safeupdate, "update", update)
    monkeypatch.setattr(safeupdate, "recover", lambda ctx, report=None: seen.cut_off)
    return seen


def test_update_one_app(
    installed: Path, calls: Calls, engine: SimpleNamespace,
    capsys: pytest.CaptureFixture[str],
) -> None:  # fmt: skip
    assert run(installed, "-y", "update", "audioarr") == 0
    assert engine.asked == [("audioarr", "")]
    out = capsys.readouterr().out
    assert out.count("auf GitHub nachsehen") == 1 and "AudioARR 9.0.0 läuft" in out
    assert calls.compose == []  # no pull and restart of everything
    args = ["update", "filmarr", "audioarr", "filmarr", "--filmarr", "v0.8.0"]
    assert run(installed, "-y", *args) == 0
    assert engine.asked[1:] == [("filmarr", "0.8.0"), ("audioarr", "")]


def test_update_one_app_that_fails(
    installed: Path, calls: Calls, engine: SimpleNamespace,
    capsys: pytest.CaptureFixture[str],
) -> None:  # fmt: skip
    engine.ends = {"audioarr": ("rolled_back", "crashed"), "filmarr": ("failed", "not_newer")}
    assert run(installed, "-y", "update", "audioarr", "filmarr") == 1
    text = "".join(capsys.readouterr())
    assert "0.1.0 läuft wieder" in text and "the detail" in text
    assert "Filmarr 0.1.0 ist schon die neueste Version" in text
    assert run(installed, "-y", "update", "filmarr") == 0
    assert run(installed, "-y", "update", "filmarr", "--filmarr", "0.0.1") == 1  # not the newest


def test_update_one_app_broken_off_goes_back(
    installed: Path, calls: Calls, engine: SimpleNamespace,
    capsys: pytest.CaptureFixture[str],
) -> None:  # fmt: skip
    engine.ends = {"audioarr": "break"}
    engine.cut_off = Job("audioarr", "9.0.0", "0.1.0", state="rolled_back", code="interrupted")
    assert run(installed, "-y", "update", "audioarr") == 130
    assert "0.1.0 läuft wieder" in "".join(capsys.readouterr())


def test_update_by_name_is_for_the_two_apps(
    installed: Path, calls: Calls, engine: SimpleNamespace,
    capsys: pytest.CaptureFixture[str],
) -> None:  # fmt: skip
    assert run(installed, "-y", "update", "radarr") == 1
    assert "arr pull radarr" in capsys.readouterr().err
    assert run(installed, "update", "audioarr") == 1  # nobody there to say yes
    assert engine.asked == []


def test_update_of_everything_waits_its_turn(
    installed: Path,
    calls: Calls,
    capsys: pytest.CaptureFixture[str],
) -> None:
    with safeupdate.alone(Home(installed), wait=False):
        assert run(installed, "-y", "update") == 1
    assert "schon ein Update" in capsys.readouterr().err
    envfile.write(safeupdate.journal_file(Home(installed)), "{}")
    assert run(installed, "-y", "update") == 1
    assert "arr updater run" in capsys.readouterr().err
    assert calls.compose == []


def test_a_folder_of_root_asks_for_sudo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(path: Path, mode: int) -> None:
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(safeupdate, "ensure_folder", refuse)
    with pytest.raises(UserError, match="sudo"), safeupdate.alone(Home(tmp_path), wait=False):
        pass


# --- arr backup ----------------------------------------------------------------------------------


def test_a_backup_leaves_the_copies_out(
    installed: Path,
    tmp_path: Path,
    calls: Calls,
) -> None:
    copies = installed / "updater" / "audioarr" / "backups" / "2026-01-01-100000-0.6.0"
    copies.mkdir(parents=True)
    (copies / "app.db").write_text("x")
    (installed / "config" / "audioarr" / "backups").mkdir()
    assert run(installed, "backup", str(tmp_path)) == 0
    with tarfile.open(next(tmp_path.glob("arr-backup-*.tar.gz"))) as tar:
        names = tar.getnames()
    assert not any("updater/audioarr/backups" in n for n in names)
    assert "arr/config/audioarr/backups" in names


def test_the_folders_are_made_with_the_others(installed: Path, calls: Calls) -> None:
    here = Context(Home(installed), Console(), Docker(Home(installed)))
    mine = here.home.load_state()
    mine.updater = True
    install.ensure_folders(here, mine, here.home.env())
    assert updater.status_file(here.home, "audioarr").exists()
