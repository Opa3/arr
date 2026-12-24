"""Backups by themselves: what Backrest is given, how it asks for a copy, and bringing one back."""

# ruff: noqa: F811  (the fixtures of the other test files are used here by their names)
from __future__ import annotations

import json
import os
import re
import shutil
import stat
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Tuple

import pytest

from arrcli import backrest, envfile, install, restic, systemd
from arrcli.commands import notes_extras
from arrcli.config import Home, State
from arrcli.ui import Console, UserError
from test_backup import NEW, at, change
from test_cli import Calls, calls, home, run, state  # noqa: F401  (fixtures)
from test_cli import install as arr_install


@pytest.fixture
def disk(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "disk"
    path.mkdir()
    monkeypatch.setenv("ARR_BACKUP_ROOT", str(path))
    return path


@pytest.fixture
def box(home: Path, tmp_path: Path, disk: Path, calls: Calls) -> Home:
    """An installation with Backrest, whose backups go to ``disk``."""
    assert arr_install(home, tmp_path, "movies,backup") == 0
    return Home(home)


def said(capsys: pytest.CaptureFixture[str]) -> str:
    captured = capsys.readouterr()
    return " ".join(f"{captured.out} {captured.err}".split())


def config(box: Home) -> Dict[str, Any]:
    return json.loads((box.path / "config" / "backrest" / "config.json").read_text())


# --- what is there before the first start --------------------------------------------------------


def test_it_starts_with_a_login_a_place_and_a_plan(box: Home, disk: Path) -> None:
    mine, seeded = box.secrets()["backrest"], config(box)
    assert seeded["repos"][0]["uri"] == "/backups/arr"
    assert seeded["repos"][0]["password"] == mine["key"] and len(mine["key"]) > 40
    assert seeded["plans"][0]["paths"] == ["/arr/settings"]
    assert seeded["plans"][0]["repo"] == seeded["repos"][0]["id"]
    user = seeded["auth"]["users"][0]
    assert user["name"] == "arr" and re.match(r"^\$2b\$06\$.{53}$", user["passwordBcrypt"])
    assert mine["password"] not in json.dumps(seeded)
    file = box.path / "config" / "backrest" / "config.json"
    assert stat.S_IMODE(file.stat().st_mode) == 0o600
    assert len([p for p in disk.iterdir() if p.name.startswith(".arr-disk-")]) == 1
    assert (disk / "arr").is_dir() and (disk / "restored").is_dir()


@pytest.mark.skipif(os.geteuid() != 0, reason="only root gives files away")
def test_backrest_may_write_where_it_has_to_and_nowhere_else(box: Home) -> None:
    def seen(path: Path) -> Tuple[int, int]:
        info = path.stat()
        return info.st_uid, stat.S_IMODE(info.st_mode)

    assert seen(backrest.folder(box)) == (0, 0o700)
    assert seen(backrest.inbox(box)) == seen(backrest.settings(box)) == (1000, 0o700)
    assert seen(backrest.status(box)) == (0, 0o755)
    for name in ("copy.sh", "check.sh", "disk"):
        assert seen(backrest.status(box) / name) == (0, 0o644)
    assert seen(box.path / "config" / "backrest" / "config.json") == (1000, 0o600)


def test_what_the_person_changed_in_backrest_stays(box: Home) -> None:
    file = box.path / "config" / "backrest" / "config.json"
    file.write_text("{}")
    before = box.secrets()
    assert run(box.path, "config", "apply") == 0
    assert file.read_text() == "{}" and box.secrets() == before


def repository(path: Path) -> None:
    for name in ("data", "keys", "snapshots"):
        (path / name).mkdir(parents=True)
    (path / "config").write_text("x")


def test_backups_of_another_installation_are_left_alone(
    home: Path, tmp_path: Path, disk: Path, calls: Calls, capsys: pytest.CaptureFixture[str]
) -> None:
    repository(disk / "arr")
    assert arr_install(home, tmp_path, "movies,backup") == 0
    assert f"arr restore {disk}/arr`" in said(capsys)
    assert config(Home(home))["repos"][0]["uri"] == "/backups/arr-2"
    # later it is its own repository, and stays that
    repository(disk / "arr-2")
    assert run(home, "config", "apply") == 0
    assert backrest.repo(Home(home)) == "arr-2" and not (disk / "arr-3").exists()


@pytest.mark.parametrize("where", ["", "/config", "/config/backups"])
def test_the_backups_do_not_go_into_what_is_backed_up(
    home: Path,
    tmp_path: Path,
    calls: Calls,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    where: str,
) -> None:
    monkeypatch.setenv("ARR_BACKUP_ROOT", f"{home}{where}")
    assert arr_install(home, tmp_path, "movies,backup") == 1
    assert "in dem Ordner, der gesichert wird" in said(capsys)


@pytest.mark.parametrize("value", ["backup", "/", "/a:b", "/a$b", ""])
def test_the_folder_has_to_be_a_whole_path(value: str) -> None:
    setting = next(iter(install.SERVICES["backrest"].settings))
    with pytest.raises(UserError, match="BACKUP_ROOT"):
        install.check_setting(setting, value)
    assert install.check_setting(setting, "/srv/backup/ ") == "/srv/backup"


def test_removing_it_keeps_the_backups_and_their_key(
    box: Home, disk: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    key = box.secrets()["backrest"]["key"]
    assert run(box.path, "-y", "remove", "backup") == 0
    assert (disk / "arr").is_dir() and box.secrets()["backrest"]["key"] == key
    capsys.readouterr()
    assert run(box.path, "credentials") == 0
    assert key in said(capsys)
    assert run(box.path, "-y", "add", "backup") == 0
    assert box.secrets()["backrest"]["key"] == key


def test_the_note_says_what_to_keep_elsewhere() -> None:
    text = " ".join(notes_extras(State(packages=["movies", "backup"]), "192.168.1.20"))
    assert "http://192.168.1.20:9898" in text and "woanders aufheben" in text


# --- the drive ------------------------------------------------------------------------------------


def test_another_drive_is_noticed(
    box: Home, disk: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    shutil.rmtree(disk)
    disk.mkdir()  # the empty folder below a drive that is not mounted
    assert run(box.path, "config", "apply") == 0
    assert "nicht die Platte" in said(capsys)
    assert list(disk.iterdir()) == []
    assert run(box.path, "backrest") == 1
    assert "nicht die Platte" in said(capsys)
    assert list(disk.iterdir()) == []


@pytest.mark.skipif(os.geteuid() != 0, reason="asks for root")
def test_a_new_drive_after_a_yes(
    box: Home, disk: Path, calls: Calls, monkeypatch: pytest.MonkeyPatch
) -> None:
    started(box, disk)
    shutil.rmtree(disk)
    disk.mkdir()
    assert run(box.path, "backrest", "accept") == 1  # nobody there to say yes
    assert list(disk.iterdir()) == []
    monkeypatch.setattr(Console, "confirm", lambda self, question, default=True: True)
    calls.compose.clear()
    assert run(box.path, "backrest", "accept") == 0
    assert (disk / "arr").is_dir() and not backrest.disk_missing(box, box.env())
    assert guids(box)[0] == ""
    assert calls.compose == [("up", "-d", "--force-recreate", "--no-deps", "backrest")]


def started(box: Home, where: Path) -> None:
    """As after the first start: Backrest made the repository, and noted which one it is."""
    repository(where / "arr")
    file = box.path / "config" / "backrest" / "config.json"
    settings = json.loads(file.read_text())
    settings["repos"][0]["guid"] = "0123"
    settings["repos"].append({"id": "mine", "uri": "s3:x", "guid": "4567"})
    file.write_text(json.dumps(settings))


def guids(box: Home) -> List[str]:
    return [entry.get("guid", "") for entry in config(box)["repos"]]


def test_another_folder_for_the_backups(
    box: Home, disk: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Backrest makes a new repository there only if it forgets the one it knows."""
    started(box, disk)
    assert run(box.path, "config", "apply") == 0
    assert guids(box) == ["0123", "4567"]
    change(box.path, BACKUP_ROOT=str(tmp_path / "other"))
    assert run(box.path, "config", "apply") == 0
    assert (tmp_path / "other" / "arr").is_dir() and not backrest.disk_missing(box, box.env())
    assert guids(box) == ["", "4567"]
    started(box, tmp_path / "third")
    change(box.path, BACKUP_ROOT=str(tmp_path / "third"))
    capsys.readouterr()
    assert run(box.path, "config", "apply") == 0
    assert "liegen schon Sicherungen, dort geht es weiter" in said(capsys)
    assert guids(box)[0] == "0123"


def test_the_backups_were_deleted(
    box: Home, disk: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    started(box, disk)
    shutil.rmtree(disk / "arr")
    assert run(box.path, "config", "apply") == 0
    assert "arr restart backrest" in said(capsys)
    assert guids(box) == ["", "4567"] and (disk / "arr").is_dir()


# --- the request, from the script to the copy -----------------------------------------------------


def hook(box: Home, disk: Path, name: str = "copy.sh", limit: int = 3600) -> subprocess.Popen[str]:
    """What Backrest runs, with the paths of this server in place of those in the container."""
    text = (backrest.status(box) / name).read_text()
    text = text.replace("/arr/", f"{backrest.folder(box)}/").replace("/backups/", f"{disk}/")
    text = text.replace("sleep 2", "sleep 0.05").replace("3600", str(limit))
    return subprocess.Popen(["sh", "-c", text], stdout=subprocess.PIPE, text=True)


def finished(started: subprocess.Popen[str]) -> Tuple[int, str]:
    out, _ = started.communicate(timeout=30)
    return started.returncode, out


def until(there: Callable[[], bool]) -> None:
    for _ in range(300):
        if there():
            return
        threading.Event().wait(0.02)  # the fixture ``calls`` makes ``time.sleep`` do nothing
    raise AssertionError("it did not happen")


def test_backrest_asks_and_gets_a_fresh_copy(box: Home, disk: Path) -> None:
    started = hook(box, disk)
    until((backrest.inbox(box) / "request").exists)
    assert started.poll() is None
    assert run(box.path, "backrest", "run") == 0
    assert finished(started) == (0, "")
    copied = backrest.settings(box) / "arr"
    assert (copied / "arr.json").is_file() and (copied / ".arr-secrets.json").is_file()
    assert (copied / "config" / "backrest" / "config.json").is_file()
    assert not (copied / "backrest").exists()
    assert list(backrest.inbox(box).iterdir()) == []


def test_backrest_hears_why_it_did_not_work(box: Home, disk: Path) -> None:
    shutil.move(str(box.path / "config"), str(box.path / "away"))
    started = hook(box, disk)
    until((backrest.inbox(box) / "request").exists)
    assert run(box.path, "backrest", "run") == 1
    code, out = finished(started)
    assert code == 1 and f"arr: In {box.path}/config fehlen die Einstellungen" in out


def test_no_backup_without_the_drive_or_without_arr(box: Home, disk: Path) -> None:
    code, out = finished(hook(box, disk, limit=300))
    assert code == 1 and "arr antwortet auf dem Server nicht" in out
    assert not (backrest.inbox(box) / "request").exists()
    shutil.rmtree(disk)
    disk.mkdir()
    code, out = finished(hook(box, disk))
    assert code == 1 and "Platte mit den Sicherungen fehlt" in out


def test_problems_show_up_next_to_the_backup(box: Home, disk: Path) -> None:
    assert finished(hook(box, disk, "check.sh")) == (0, "")
    backrest.tell_problems(box, ["config/radarr/radarr.db: broken"])
    assert finished(hook(box, disk, "check.sh")) == (1, "arr: config/radarr/radarr.db: broken\n")
    backrest.tell_problems(box, [])
    assert finished(hook(box, disk, "check.sh")) == (0, "")


@pytest.mark.parametrize("text", ["", "short", "../../etc/passwd", "1 2 3 4 5 6 7 8", "x" * 99])
def test_what_is_no_request(box: Home, text: str) -> None:
    (backrest.inbox(box) / "request").write_text(text)
    assert run(box.path, "backrest", "run") == 0
    assert not (backrest.status(box) / "answer").exists()
    assert list(backrest.inbox(box).iterdir()) == []


def test_an_answer_is_one_line(box: Home) -> None:
    backrest.answer(box, "12345678", "failed", "one\ntwo")
    assert (backrest.status(box) / "answer").read_text() == "12345678 failed one two\n"
    assert backrest.last_answer(box)[:2] == ("failed", "one two")


# --- arr backrest ---------------------------------------------------------------------------------


def snapshot(disk: Path, days: float = 0) -> None:
    file = disk / "arr" / "snapshots" / "abc"
    file.parent.mkdir(exist_ok=True)
    file.write_text("x")
    when = time.time() - days * 24 * 3600
    os.utime(file, (when, when))


def test_status(box: Home, disk: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert run(box.path, "backrest") == 0
    out = said(capsys)
    assert "noch keine Sicherung" in out and f"{disk}/arr" in out
    assert "jede Minute als root" in out and f"--home {box.path} backrest run" in out
    snapshot(disk)
    assert run(box.path, "backrest", "status") == 0
    assert "noch keine" not in said(capsys)
    snapshot(disk, days=5)
    assert run(box.path, "backrest") == 1
    assert "mehrere Tage alt" in said(capsys)


def test_status_says_what_went_wrong(box: Home, capsys: pytest.CaptureFixture[str]) -> None:
    backrest.answer(box, "12345678", "failed", "zu wenig Platz")
    assert run(box.path, "backrest") == 1
    assert "zu wenig Platz" in said(capsys)
    backrest.answer(box, "12345678", "done")
    backrest.tell_problems(box, ["radarr.db ist kaputt"])
    assert run(box.path, "backrest") == 1
    assert "radarr.db ist kaputt" in said(capsys)


def test_it_needs_the_package(
    home: Path, tmp_path: Path, calls: Calls, capsys: pytest.CaptureFixture[str]
) -> None:
    assert arr_install(home, tmp_path, "movies") == 0
    assert run(home, "backrest") == 1
    assert "arr add backup" in said(capsys)


def test_the_unit(box: Home, monkeypatch: pytest.MonkeyPatch) -> None:
    asked: List[Tuple[str, ...]] = []

    def systemctl(*args: str) -> subprocess.CompletedProcess[str]:
        asked.append(args)
        return subprocess.CompletedProcess(args, 0, "", "")

    monkeypatch.setattr(systemd.Watch, "available", staticmethod(lambda: True))
    monkeypatch.setattr(systemd.Watch, "_systemctl", staticmethod(systemctl))
    if os.geteuid() != 0:
        return
    assert run(box.path, "config", "apply") == 0
    path, service = backrest.Systemd().files
    assert f"PathExists={backrest.inbox(box)}/request" in path.read_text()
    assert "backrest run\n" in service.read_text()
    assert ("enable", "arr-backrest.path") in asked
    asked.clear()
    assert run(box.path, "config", "apply") == 0
    assert asked == [("is-active", "arr-backrest.path")]  # nothing new to do
    assert run(box.path, "-y", "remove", "backup") == 0
    assert not path.exists() and not service.exists()
    assert ("disable", "--now", "arr-backrest.path") in asked


# --- bringing it back -----------------------------------------------------------------------------


@pytest.fixture
def elsewhere(
    box: Home, tmp_path: Path, calls: Calls, monkeypatch: pytest.MonkeyPatch
) -> Callable[..., Tuple[int, Path]]:
    """``arr restore`` on another server, after ``box`` has made a copy."""
    monkeypatch.setattr("arrcli.commands._ports_in_use", lambda ports: [])
    (box.path / "config" / "radarr" / "radarr.db").write_text("database")
    if os.geteuid() == 0:
        assert run(box.path, "backrest", "copy") == 0
    else:
        backrest.inbox(box).joinpath("request").write_text("12345678")
        assert run(box.path, "backrest", "run") == 0
    at(monkeypatch, NEW)
    calls.compose.clear()

    def restore(source: Path, *more: str) -> Tuple[int, Path]:
        target = tmp_path / "new" / "arr"
        return run(target, "-y", "restore", str(source), "--no-start", *more), target

    return restore


def test_from_a_folder(
    box: Home, elsewhere: Callable[..., Tuple[int, Path]], tmp_path: Path
) -> None:
    """Backrest brings the copy back below the path it had in the container."""
    out = tmp_path / "restored" / "arr"
    out.mkdir(parents=True)
    shutil.copytree(backrest.settings(box), out / "settings", symlinks=True)
    code, home = elsewhere(tmp_path / "restored")
    assert code == 0
    assert (home / "config" / "radarr" / "radarr.db").read_text() == "database"
    assert Home(home).secrets() == box.secrets()
    assert stat.S_IMODE((home / ".env").stat().st_mode) == 0o600
    assert envfile.read(home / ".env")["CONFIG_ROOT"] == str(home / "config")
    if os.geteuid() == 0:
        assert (home / "arr.json").stat().st_uid == 0
        assert (home / "config" / "backrest" / "config.json").stat().st_uid == 1000


def test_a_folder_with_no_or_two_backups(
    box: Home,
    elsewhere: Callable[..., Tuple[int, Path]],
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    where = tmp_path / "several"
    where.mkdir()
    assert elsewhere(where)[0] == 1
    assert "keine Sicherung von arr" in said(capsys)
    for name in ("one", "two"):
        shutil.copytree(backrest.settings(box), where / name)
    assert elsewhere(where)[0] == 1
    assert "mehrere Sicherungen" in said(capsys)
    assert elsewhere(where / "two")[0] == 0


class Restic:
    """The image of Backrest with restic in it."""

    def __init__(self, source: Path, key: str) -> None:
        self.source, self.key, self.commands = source, key, []  # type: ignore[var-annotated]
        self.snapshots = [
            {"id": "aaaa1111", "time": "2026-01-01T03:30:00.0Z", "paths": ["/arr/settings"]},
            {"id": "bbbb2222", "time": "2026-01-02T03:30:00.0Z", "paths": ["/arr/settings"]},
        ]

    def __call__(self, command: List[str], **kw: Any) -> subprocess.CompletedProcess[str]:
        if command[:2] != ["docker", "run"]:
            return self.real(command, **kw)
        self.commands.append(command)
        assert (
            self.key not in " ".join(command) and command[command.index("--network") + 1] == "none"
        )
        if kw["env"]["RESTIC_PASSWORD"] != self.key:
            return subprocess.CompletedProcess(command, 12, "", "Fatal: wrong password")
        if "snapshots" in command:
            return subprocess.CompletedProcess(command, 0, json.dumps(self.snapshots), "")
        out = next(v.split(":")[0] for v in command if v.endswith(":/out"))
        shutil.copytree(self.source, Path(out) / "arr" / "settings", symlinks=True)
        return subprocess.CompletedProcess(command, 0, "", "")

    real = staticmethod(subprocess.run)


@pytest.fixture
def docker(box: Home, disk: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Restic:
    repository(disk / "arr")
    fake = Restic(backrest.settings(box), box.secrets()["backrest"]["key"])
    monkeypatch.setattr(restic.subprocess, "run", fake)
    monkeypatch.setenv("TMPDIR", str(tmp_path))
    return fake


def test_from_the_backups_themselves(
    disk: Path,
    docker: Restic,
    elsewhere: Callable[..., Tuple[int, Path]],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("ARR_BACKUP_KEY", docker.key)
    code, home = elsewhere(disk)
    assert code == 0 and (home / "config" / "radarr" / "radarr.db").read_text() == "database"
    assert f"Sicherung: {disk}/arr " in said(capsys)
    assert "bbbb2222" in docker.commands[-1]  # the newest
    assert f"{disk}/arr:/repo:ro" in docker.commands[-1]
    assert not list(tmp_path.glob("arr-restore-*"))


def test_an_older_one(
    disk: Path,
    docker: Restic,
    elsewhere: Callable[..., Tuple[int, Path]],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("ARR_BACKUP_KEY", docker.key)
    assert elsewhere(disk, "--snapshot", "cccc")[0] == 1
    assert "aaaa1111 (2026-01-01 03:30)" in said(capsys)
    assert elsewhere(disk, "--snapshot", "aaaa")[0] == 0
    assert "aaaa1111" in docker.commands[-1]


def test_without_the_right_key(
    disk: Path,
    docker: Restic,
    elsewhere: Callable[..., Tuple[int, Path]],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert elsewhere(disk)[0] == 1
    assert "ARR_BACKUP_KEY" in said(capsys) and docker.commands == []
    monkeypatch.setenv("ARR_BACKUP_KEY", "another")
    code, home = elsewhere(disk)
    assert code == 1 and not home.exists()
    assert "Schlüssel passt nicht" in said(capsys)


def test_on_the_same_server_the_key_is_known(box: Home, disk: Path, docker: Restic) -> None:
    backrest.inbox(box).joinpath("request").write_text("12345678")
    assert run(box.path, "backrest", "run") == 0
    (box.path / "config" / "radarr" / "extra").write_text("newer than the backup")
    assert run(box.path, "-y", "restore", str(disk)) == 0
    assert not (box.path / "config" / "radarr" / "extra").exists()


def test_backups_of_several_servers(
    disk: Path,
    docker: Restic,
    elsewhere: Callable[..., Tuple[int, Path]],
    capsys: pytest.CaptureFixture[str],
) -> None:
    repository(disk / "arr-2")
    assert elsewhere(disk)[0] == 1
    assert "mehrerer Server" in said(capsys)
