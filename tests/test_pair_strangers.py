"""What somebody without the key can do who may write in the shared folder, or in the settings of
one service. And what a takeover that was cut off leaves behind."""

# ruff: noqa: F811
from __future__ import annotations

import contextlib
import os
import shutil
import sqlite3
import tempfile
from pathlib import Path
from typing import Any, Dict, Iterator, Tuple

import pytest

from arrcli import gate, notify, pair, snapshot
from arrcli.pair import LEASE, WISH, Box, BoxError
from arrcli.pairwatch import ACTIVE
from arrcli.ui import UserError
from test_paircopy import Server, database, nas, one, two  # noqa: F401
from test_pairwatch import SEAL, World, world  # noqa: F401

UID = 1000
root_only = pytest.mark.skipif(os.geteuid() != 0, reason="needs root")


@pytest.fixture
def share() -> Iterator[Tuple[Box, Path]]:
    """The folder on the NAS, and the home of the user the helper runs as."""
    base = Path(tempfile.mkdtemp(dir="/var/tmp"))
    base.chmod(0o755)
    media, home = base / "media", base / "home"
    for folder in (media, home):
        folder.mkdir()
    (home / ".bashrc").write_text("mine\n")
    if os.geteuid() == 0:
        for path in (media, home, home / ".bashrc"):
            os.chown(path, UID, UID)
    box = Box(media / gate.FOLDER, (UID, UID))
    box.make()
    yield box, home
    shutil.rmtree(base, ignore_errors=True)


# --- pairbox.py ----------------------------------------------------------------------------------


def test_the_temporary_file_is_no_link(share: Tuple[Box, Path]) -> None:
    box, home = share
    for number in range(os.getpid(), os.getpid() + 3000):
        os.symlink(home / ".bashrc", box.folder / f"new-lease-{number}")
    with contextlib.suppress(BoxError):
        box.exchange(write={"lease": b"x"})
    assert (home / ".bashrc").read_text() == "mine\n"


def test_the_shared_folder_is_no_link(share: Tuple[Box, Path]) -> None:
    box, home = share
    box.folder.rename(box.folder.with_name("aside"))
    os.symlink(home, box.folder)
    with contextlib.suppress(BoxError):
        box.exchange(write={"lease": b"x"})
    assert os.listdir(home) == [".bashrc"]


@pytest.mark.parametrize("what", ["huge", "link", "pipe"])
def test_a_record_is_a_small_file(share: Tuple[Box, Path], what: str) -> None:
    box, home = share
    file = box.folder / "lease"
    if what == "huge":
        file.write_bytes(b"")
        os.truncate(file, 200 * 1000**2)
    elif what == "link":
        os.symlink(home / ".bashrc", file)
    else:
        os.mkfifo(file)
    found: Any = None
    with contextlib.suppress(BoxError):
        found = box.exchange(read=["lease"], timeout=5)["read"]["lease"]
    assert not found


def test_a_pack_has_the_size_it_should_have(share: Tuple[Box, Path], tmp_path: Path) -> None:
    box, _home = share
    (box.folder / "pack-000001-aa").write_bytes(b"x" * 5_000_000)
    with open(tmp_path / "spool", "wb") as target, contextlib.suppress(BoxError):
        box.get("pack-000001-aa", target, 1000)
    assert (tmp_path / "spool").stat().st_size <= 1000


# --- paircopy.py and snapshot.py -----------------------------------------------------------------


@root_only
def test_a_database_that_became_a_link(monkeypatch: pytest.MonkeyPatch) -> None:
    """The service swaps it between the look at it and the start of SQLite."""
    base = Path(tempfile.mkdtemp(dir="/var/tmp"))
    base.chmod(0o755)
    try:
        (base / "nas").mkdir()
        Box(base / "nas" / gate.FOLDER).make()
        here, there = Server(base / "one", base / "nas"), Server(base / "two", base / "nas")
        database(base / "private" / "secret.db", 77).close()
        (base / "private").chmod(0o700)
        folder = here.config / "qbittorrent" / "d"
        database(folder / "foo.db").close()
        for path in (folder.parent, folder, folder / "foo.db"):
            os.chown(path, UID, UID)
        real, seen = snapshot._run_sqlite, []

        def slow(source: Path, *rest: Any) -> str:
            if not seen:
                seen.append(folder.rename(folder.with_name("old")))
                folder.mkdir()
                os.symlink(base / "private" / "secret.db", folder / "foo.db")
            return real(source, *rest)

        monkeypatch.setattr(snapshot, "_run_sqlite", slow)
        here.copy()
        there.bring_in()
        copied = there.config / "qbittorrent" / "d" / "foo.db"
        if copied.exists():
            with contextlib.closing(sqlite3.connect(copied)) as base_there:
                assert base_there.execute("select count(*) from films").fetchone()[0] != 77
    finally:
        shutil.rmtree(base, ignore_errors=True)


def test_a_database_with_the_changes_of_another_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """SQLite opens the file with the latest changes (``-wal``) a moment later, by its path."""
    own, old, other = (str(tmp_path / name) for name in ("own", "old", "other"))
    file = Path(own) / "films.db"
    database(file).close()
    info = file.stat()
    swap = f"os.rename({own!r}, {old!r}); os.symlink({other!r}, {own!r}); "
    script = snapshot._COPY.replace("    old.execute(", f"    {swap}old.execute(", 1)
    monkeypatch.setattr(snapshot, "_COPY", script)
    in_use = contextlib.closing(database(Path(other) / "films.db", 77))  # so it has a -wal
    refused = pytest.raises(UserError, match="liegt dort eine andere")
    with in_use, refused, snapshot._database(file, info):
        pass
    assert os.path.islink(own)


def test_what_is_kept_goes_through_no_link(
    one: Server,
    two: Server,
    tmp_path: Path,
) -> None:
    outside, aside = tmp_path / "outside", tmp_path / "aside"
    outside.mkdir()
    aside.mkdir()
    (two.config / "qbittorrent").mkdir(parents=True)
    os.symlink(outside, two.config / "qbittorrent" / "l")
    one.put("config/qbittorrent/l/job", "evil")
    one.copy()
    two.bring_in(aside=aside)  # what comes after this fails, or the job is ended
    one.put("config/qbittorrent/l/job", "other")
    one.copy()
    two.bring_in(aside=aside)  # so it is done again, with the same folder for what is kept
    assert not os.listdir(outside)


def test_an_old_copy_does_not_come_back(one: Server, two: Server, nas: Path) -> None:
    folder = nas / gate.FOLDER
    one.put("config/x/users", "old")
    one.copy()
    saved = {file.name: file.read_bytes() for file in folder.iterdir()}
    for number in range(3):
        one.put("config/x/users", f"new {number}")
        one.copy()
    two.bring_in()
    for file in folder.iterdir():
        file.unlink()
    for name, data in saved.items():
        (folder / name).write_bytes(data)
    with contextlib.suppress(UserError):
        two.bring_in()
    assert (two.config / "x" / "users").read_text() == "new 2"


@pytest.mark.parametrize("name", ["pack-000001-x y", "index-999999-000001"])
def test_a_strange_name_does_not_stop_the_copies(
    one: Server,
    nas: Path,
    name: str,
) -> None:
    one.put("config/x/y", "1")
    one.copy()
    (nas / gate.FOLDER / name).write_bytes(b"")
    one.copy()


def test_rights_as_in_a_backup(one: Server, two: Server) -> None:
    one.put("config/x/tool", "#!/bin/sh\n").chmod(0o4755)
    one.copy()
    two.bring_in()
    assert not (two.config / "x" / "tool").stat().st_mode & 0o7000


# --- pairwatch.py --------------------------------------------------------------------------------


def test_an_old_marker_gives_nobody_the_lead(world: World) -> None:
    first, second = world.one, world.two
    files: Dict[str, bytes] = world.nas.files or {}
    old = files[LEASE]
    first.crash()
    world.until(lambda: second.up, 400)
    first.boot()
    world.run(600)
    live, files[LEASE] = files[LEASE], old
    for name in [name for name in files if name.startswith("claim-")]:
        del files[name]
    for _ in range(20):
        world.now += 2
        first.tick()
    files[LEASE] = live
    world.run(4)
    assert first.role != ACTIVE and not world.both


def test_a_takeover_whose_answer_got_lost(world: World) -> None:
    first, second = world.one, world.two
    first.crash()
    real, lost = second.box.exchange, []

    def exchange(timeout: float = 10, **ask: Any) -> Dict[str, Any]:
        answer = real(timeout, **ask)
        if "create" in ask and not lost:
            lost.append(True)
            raise BoxError("Das NAS antwortet nicht.")
        return answer

    second.box.exchange = exchange  # type: ignore[method-assign]
    second.work.jobs.clear()
    world.until(lambda: bool(second.work.told), 600)
    assert "bring" in second.work.jobs and second.up
    assert second.work.words[-1].startswith("nas1 hat sich 3 Minuten nicht gemeldet.")


@pytest.mark.parametrize("how", ["restart_watcher", "boot"])
def test_a_takeover_that_was_cut_off(world: World, how: str) -> None:
    first, second = world.one, world.two
    first.crash()
    world.until(lambda: second.work.running == "bring", 600)
    if how == "restart_watcher":
        second.watch.leave()
    getattr(second, how)()
    second.work.jobs.clear()
    world.until(lambda: second.up, 600)
    assert "bring" in second.work.jobs


def test_a_wish_counts_once(world: World) -> None:
    first, second = world.one, world.two
    files: Dict[str, bytes] = world.nas.files or {}
    second.crash()
    world.run(700)
    wish = files[WISH] = SEAL.sign(WISH, {"to": second.member.id, "term": first.watch.term})
    world.run(200)
    assert WISH not in files and first.up
    second.boot()
    world.run(300)
    files[WISH] = wish
    world.run(300)
    assert first.role == ACTIVE


def test_old_signs_of_life(world: World) -> None:
    first, second = world.one, world.two
    files: Dict[str, bytes] = world.nas.files or {}
    name, old = pair.server_file(second.member.id), []
    for _ in range(30):
        world.run(20)
        old.append(files[name])
    second.crash()
    for number in range(60):
        files[name] = old[number % 30]
        world.run(30)
    assert first.work.told


def test_a_server_that_does_not_exist(world: World) -> None:
    files: Dict[str, bytes] = world.nas.files or {}
    before = dict(files)
    files.clear()
    files.update({"server-00000000": b"x", **before})
    world.one.here()
    world.one.restart_watcher()
    world.run(100)
    assert world.one.watch.peer.record.get("name") == "nas2"


# --- notify.py -----------------------------------------------------------------------------------


@pytest.mark.parametrize("url", ["https://ntfy.sh/a secret", "https://alex:secret@ntfy.sh/topic"])
def test_a_bad_address_stays_secret(url: str) -> None:
    with pytest.raises(UserError) as error:
        notify.send(url, "a", "b")
    assert "secret" not in str(error.value)
