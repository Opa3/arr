"""The copies of a pair: what goes to the NAS, what comes back, and what happens on the way."""

from __future__ import annotations

import contextlib
import errno
import os
import shutil
import sqlite3
from pathlib import Path
from typing import Dict, List, Optional

import pytest

from arrcli import gate, pair, paircopy, snapshot
from arrcli.config import Home
from arrcli.pair import LEASE, Box, Local, Seal
from arrcli.paircopy import PIECE, Index, Report
from arrcli.ui import UserError

pytestmark = pytest.mark.skipif(not Seal.available(), reason="openssl is not installed")

SEAL = Seal(b"k" * 32)


class Server:
    """One server of the pair: its folders, and the NAS both see."""

    def __init__(self, root: Path, nas: Path) -> None:
        self.home = Home(root / "opt" / "arr")
        self.home.path.mkdir(parents=True)
        self.config = self.home.path / "config"
        self.local = Local(self.home)
        self.local.make()
        self.box = Box(nas / gate.FOLDER)
        self.places = snapshot.tops(self.home.path, self.config)

    def put(self, name: str, content: object, mode: int = 0o644) -> Path:
        file = self.home.path / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(content if isinstance(content, bytes) else str(content).encode())
        file.chmod(mode)
        return file

    def copy(self, term: int = 1, **about: object) -> Report:
        index = Index(server="one", **about)  # type: ignore[arg-type]
        return paircopy.write(self.places, self.local, self.box, SEAL, term, index)

    def names(self) -> List[str]:
        return paircopy.newest(self.box.exchange(list=True)["list"])

    def bring_in(self, name: str = "", aside: Optional[Path] = None) -> Report:
        index = paircopy.load(self.box, SEAL, name or self.names()[0])
        return paircopy.bring_in(index, self.places, self.local, self.box, SEAL, aside)

    def tree(self) -> Dict[str, object]:
        """Every file and folder with its content and rights."""
        found: Dict[str, object] = {}
        for path in sorted(self.home.path.rglob("*")):
            name = str(path.relative_to(self.home.path))
            if name.startswith(gate.FOLDER):
                continue
            if path.is_symlink():
                found[name] = os.readlink(path)
            else:
                mode = path.stat().st_mode & 0o777
                found[name] = (mode, path.read_bytes() if path.is_file() else None)
        return found


@pytest.fixture
def nas(tmp_path: Path) -> Path:
    folder = tmp_path / "nas"
    folder.mkdir()
    Box(folder / gate.FOLDER).make()
    return folder


@pytest.fixture
def one(tmp_path: Path, nas: Path) -> Server:
    return Server(tmp_path / "one", nas)


@pytest.fixture
def two(tmp_path: Path, nas: Path) -> Server:
    return Server(tmp_path / "two", nas)


def database(file: Path, rows: int = 3) -> sqlite3.Connection:
    file.parent.mkdir(parents=True, exist_ok=True)
    base = sqlite3.connect(file)
    base.execute("pragma journal_mode=wal")
    base.execute("create table if not exists films (id integer primary key, title text)")
    base.executemany("insert into films (title) values (?)", [("a film",)] * rows)
    base.commit()
    return base


def count(file: Path) -> int:
    with contextlib.closing(sqlite3.connect(file)) as base:
        assert base.execute("pragma integrity_check").fetchone()[0] == "ok"
        return base.execute("select count(*) from films").fetchone()[0]


def test_the_other_server_gets_everything_as_it_was(one: Server, two: Server) -> None:
    one.put(".env", "PUID=1000\nNEWT_SECRET=s", 0o600)
    one.put("config/radarr/config.xml", "<Config/>", 0o640)
    one.put("config/jellyfin/data/film ü\n.jpg", os.urandom(3 * PIECE + 17))
    one.put("config/empty.txt", "")
    (one.config / "radarr" / "Backups").mkdir()
    os.symlink("config.xml", one.config / "radarr" / "link")
    os.symlink("/etc", one.config / "radarr" / "folder-link")
    one.copy()
    report = two.bring_in()
    assert two.tree() == one.tree()
    assert report.changed == 4 and not report.notes
    before = (one.config / "radarr" / "config.xml").stat().st_mtime_ns
    assert (two.config / "radarr" / "config.xml").stat().st_mtime_ns == before


def test_nothing_on_the_nas_can_be_read_without_the_key(one: Server, nas: Path) -> None:
    one.put(".env", "NEWT_SECRET=very-secret-value")
    one.put("config/radarr/config.xml", "<ApiKey>abcdef</ApiKey>" * 100)
    one.copy()
    everything = b"".join(file.read_bytes() for file in (nas / gate.FOLDER).iterdir())
    assert everything
    for word in (b"very-secret", b"ApiKey", b"config", b"radarr"):
        assert word not in everything
    with pytest.raises(UserError, match="nicht von diesem Paar"):
        paircopy.load(one.box, Seal(b"x" * 32), one.names()[0])


def test_what_was_changed_on_the_nas_is_refused(one: Server, two: Server, nas: Path) -> None:
    one.put("config/radarr/config.xml", os.urandom(1000))
    one.copy()
    pack = next(file for file in (nas / gate.FOLDER).iterdir() if file.name.startswith("pack-"))
    data = bytearray(pack.read_bytes())
    data[500] ^= 1
    pack.write_bytes(data)
    with pytest.raises(UserError, match="beschädigt"):
        two.bring_in()
    assert not (two.config / "radarr" / "config.xml").exists()


def test_a_second_copy_brings_only_what_changed(one: Server, two: Server) -> None:
    big = bytearray(os.urandom(20 * PIECE))
    one.put("config/radarr/covers.bin", bytes(big))
    one.put("config/radarr/config.xml", "one")
    first = one.copy()
    two.bring_in()
    big[7 * PIECE + 5] ^= 1
    one.put("config/radarr/covers.bin", bytes(big))
    second = one.copy()
    assert first.sent > 20 * PIECE and second.sent < 1.1 * PIECE
    assert second.changed == 1
    assert two.bring_in().sent < 1.1 * PIECE
    assert two.tree() == one.tree()
    assert one.copy().changed == 0


def test_a_database_in_use(one: Server, two: Server) -> None:
    file = one.config / "radarr" / "radarr.db"
    base = database(file)
    try:
        assert file.with_name("radarr.db-wal").stat().st_size  # not in the main file yet
        one.copy()
        two.bring_in()
        copied = two.config / "radarr" / "radarr.db"
        assert count(copied) == 3
        assert "config/radarr/radarr.db-wal" not in one.copy().index.files
        before = file.stat().st_mtime_ns
        base.execute("insert into films (title) values ('one more')")
        base.commit()
        assert file.stat().st_mtime_ns == before  # only the file beside it changed
        assert one.copy().changed == 1
        two.bring_in()
        assert count(copied) == 4
    finally:
        base.close()


def test_a_database_that_was_in_use_here_gives_way(one: Server, two: Server) -> None:
    """The server had the lead and crashed: next to its database lies what SQLite had not put in
    yet. With the database of the other server it would be a broken one."""
    database(one.config / "radarr" / "radarr.db", 5).close()
    one.copy()
    base = database(two.config / "radarr" / "radarr.db", 900)
    raw = {f.name: f.read_bytes() for f in (two.config / "radarr").iterdir()}
    base.close()
    for name, data in raw.items():
        (two.config / "radarr" / name).write_bytes(data)
    assert len(raw) == 3
    two.bring_in()
    assert count(two.config / "radarr" / "radarr.db") == 5


def test_a_broken_database_does_not_stop_the_rest(one: Server, two: Server) -> None:
    file = one.config / "radarr" / "radarr.db"
    database(file).close()
    one.put("config/sonarr/config.xml", "one")
    one.copy()
    file.write_bytes(file.read_bytes()[:3000])
    one.put("config/sonarr/config.xml", "two")
    report = one.copy()
    ((path, problem),) = report.notes
    assert path == "config/radarr/radarr.db" and "ließ sich nicht kopieren" in problem
    two.bring_in()
    assert count(two.config / "radarr" / "radarr.db") == 3  # the last good one
    assert (two.config / "sonarr" / "config.xml").read_text() == "two"


def test_what_no_service_makes_by_itself(
    one: Server, two: Server, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One bad service keeps neither the others out of the copy nor the other server from taking
    over."""
    enormous: List[Path] = []

    def huge(server: Server, name: str) -> None:
        enormous.append(server.put(name, "x"))
        os.truncate(enormous[-1], 10 * 1000**4)

    def another_drive(*_args: object, **_how: object) -> None:
        raise OSError(errno.EXDEV, "Invalid cross-device link")

    monkeypatch.setattr(os, "rename", another_drive)  # then what is kept has to be copied
    for name in ("sonarr/config.xml", "radarr/config.xml", "radarr/db/file"):
        one.put(f"config/{name}", name)
    (one.config / "radarr" / "/".join(["a"] * 105)).mkdir(parents=True)
    try:
        huge(one, "config/radarr/huge")
        notes = " ".join(problem for _path, problem in one.copy().notes)
        assert "radarr/huge gibt sich als" in notes and "mehr als 100 Ordner" in notes
        for name in ("radarr/config.xml", "radarr/db"):
            huge(two, f"config/{name}")
        two.bring_in(aside=tmp_path / "aside")
        for name in ("sonarr/config.xml", "radarr/config.xml", "radarr/db/file"):
            assert (two.config / name).stat().st_size < 100
            assert (two.config / name).read_text() == name
    finally:
        for file in enormous:
            if file.is_file():
                file.unlink()  # `docker build --target check` would pack all of it into its layer


def test_what_is_gone_goes_and_logs_stay(one: Server, two: Server) -> None:
    for name in ("radarr/config.xml", "radarr/old/deep/file", "sonarr/config.xml"):
        one.put(f"config/{name}", name)
    one.copy()
    two.bring_in()
    two.put("config/radarr/logs/radarr.txt", "of this server")
    two.put("config/radarr/only-here", "x")
    shutil.rmtree(one.config / "radarr" / "old")
    shutil.rmtree(one.config / "sonarr")
    one.put("config/radarr/logs/radarr.txt", "of the other")
    one.put("config/radarr/logs.db", "x")
    one.put("config/radarr/radarr.pid", "1")
    one.copy()
    two.bring_in()
    left = sorted(str(p.relative_to(two.config)) for p in two.config.rglob("*") if p.is_file())
    assert left == ["radarr/config.xml", "radarr/logs/radarr.txt"]
    assert (two.config / "radarr" / "logs" / "radarr.txt").read_text() == "of this server"


def test_what_is_replaced_can_be_kept(one: Server, two: Server, tmp_path: Path) -> None:
    one.put("config/radarr/config.xml", "new")
    one.put("config/same", "same")
    one.copy()
    two.put("config/radarr/config.xml", "written after the last copy")
    two.put("config/radarr/more/file", "only here")
    two.put("config/same", "same")
    aside = tmp_path / "aside"
    two.bring_in(aside=aside)
    kept = {str(p.relative_to(aside)): p.read_text() for p in aside.rglob("*") if p.is_file()}
    assert kept["config/radarr/config.xml"] == "written after the last copy"
    assert kept["config/radarr/more/file"] == "only here"
    assert (two.config / "radarr" / "config.xml").read_text() == "new"
    assert not (two.config / "radarr" / "more").exists()


def test_a_folder_becomes_a_file_and_back(one: Server, two: Server) -> None:
    one.put("config/a/file", "x")
    one.put("config/b", "x")
    one.copy()
    two.bring_in()
    shutil.rmtree(one.config / "a")
    (one.config / "b").unlink()
    one.put("config/a", "now a file")
    one.put("config/b/file", "now a folder")
    one.copy()
    two.bring_in()
    assert two.tree() == one.tree()


def test_links_in_the_settings_lead_nowhere(one: Server, two: Server, tmp_path: Path) -> None:
    """Who runs a service may put a link into its folder. Root must not write through it."""
    one.put("config/radarr/data/file", "x")
    one.copy()
    outside = tmp_path / "outside"
    outside.mkdir()
    (two.config / "radarr").mkdir(parents=True)
    os.symlink(outside, two.config / "radarr" / "data")
    two.bring_in()
    assert list(outside.iterdir()) == []
    assert (two.config / "radarr" / "data" / "file").read_text() == "x"


def test_a_path_that_leaves_the_folders_is_refused(one: Server) -> None:
    for path in ("config/../../etc/passwd", "etc/passwd", "arr//x", "config/./x"):
        index = Index(name="index-000001-000001", files={path: ["f", 0o644, 0, 0, 0, 0, []]})
        with pytest.raises(UserError, match="nicht anlegt"):
            paircopy.bring_in(index, one.places, one.local, one.box, SEAL)


def test_settings_elsewhere_and_a_link_to_them(tmp_path: Path, nas: Path) -> None:
    one, two = Server(tmp_path / "one", nas), Server(tmp_path / "two", nas)
    drive = tmp_path / "drive"
    drive.mkdir()
    os.symlink(drive, one.config)
    one.put("config/radarr/config.xml", "x")
    two.config = tmp_path / "two" / "elsewhere"
    two.places = snapshot.tops(two.home.path, two.config)
    report = one.copy()
    assert "arr/config" not in report.index.files
    two.bring_in()
    assert (two.config / "radarr" / "config.xml").read_text() == "x"
    assert not (two.home.path / "config").exists()


def test_never_in_a_copy(one: Server) -> None:
    for name in (".arr-pair/pair.json", "compose.pair.yaml", "arr-backup-2026-01-01.tar.gz",
                 ".arr-before-2026/x", ".arr-restore/x", "updater/x"):  # fmt: skip
        one.put(name, "x")
    one.put("compose.yaml", "x")
    assert sorted(one.copy().index.files) == ["arr", "arr/compose.yaml"]


def test_old_copies_go(one: Server, two: Server, nas: Path) -> None:
    for number in range(6):
        one.put("config/radarr/config.xml", f"{number}" * 1000)
        one.put("config/steady", "always the same")
        one.copy()
    names = sorted(file.name for file in (nas / gate.FOLDER).iterdir())
    assert [n for n in names if n.startswith("index")] == [
        "index-000001-000005", "index-000001-000006"
    ]  # fmt: skip
    assert len([n for n in names if n.startswith("pack")]) == 3  # the first one is still needed
    two.bring_in()
    assert (two.config / "steady").read_text() == "always the same"


def test_packs_that_are_mostly_empty_are_put_together(
    one: Server, two: Server, nas: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(paircopy, "SMALL", 1000)
    one.put("config/steady", os.urandom(1000))
    one.put("config/changes", os.urandom(200_000))
    one.copy()
    first = {f.name for f in (nas / gate.FOLDER).iterdir() if f.name.startswith("pack")}
    for _ in range(2):
        one.put("config/changes", os.urandom(50_000))
        one.copy()
    left = {f.name for f in (nas / gate.FOLDER).iterdir() if f.name.startswith("pack")}
    assert not first & left
    two.bring_in()
    assert two.tree() == one.tree()


def test_many_small_packs_are_put_together(
    one: Server, two: Server, nas: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(paircopy, "MANY", 4)
    for number in range(12):
        one.put(f"config/file-{number}", os.urandom(100))
        one.copy()
    packs = [f for f in (nas / gate.FOLDER).iterdir() if f.name.startswith("pack")]
    assert len(packs) <= 11
    assert len(paircopy.Shelf(one.local).index().packs) <= 5
    two.bring_in()
    assert two.tree() == one.tree()


def test_a_pack_that_is_missing_is_made_again(one: Server, two: Server, nas: Path) -> None:
    one.put("config/radarr/config.xml", "x" * 100)
    one.copy()
    for file in (nas / gate.FOLDER).glob("pack-*"):
        file.unlink()
    one.copy()
    two.bring_in()
    assert (two.config / "radarr" / "config.xml").read_text() == "x" * 100


def test_a_pack_that_was_damaged_is_made_again(
    one: Server, two: Server, nas: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The server that made it only looks whether it is there. So who finds the damage takes it
    away: here the one that waits, and then the first one itself while it puts packs together."""

    def damage() -> None:
        pack = next(file for file in (nas / gate.FOLDER).iterdir() if file.name.startswith("pack-"))
        pack.write_bytes(bytes(len(pack.read_bytes())))

    one.put("config/covers", os.urandom(3000))
    one.copy()
    damage()
    with pytest.raises(paircopy.Damaged) as error:
        two.bring_in()
    paircopy.drop_damaged(two.box, error.value)
    one.copy()
    two.bring_in()
    assert two.tree() == one.tree()
    monkeypatch.setattr(paircopy, "MANY", 0)
    damage()
    with pytest.raises(paircopy.Damaged):
        one.copy()
    one.copy()
    two.bring_in()
    assert two.tree() == one.tree()


def test_a_name_on_the_nas_says_nothing(one: Server, two: Server, nas: Path) -> None:
    one.put("config/x", "1")
    one.copy()
    (nas / gate.FOLDER / "index-999999-000001").write_bytes(b"")
    (nas / gate.FOLDER / "index-000001-000007").write_bytes(b"")
    assert one.copy().index.name == "index-000001-000002"
    two.box.exchange(write={LEASE: SEAL.sign(LEASE, {"term": 1, "copy": "index-000001-000005"})})
    assert one.copy().index.name == "index-000001-000006"  # its own memory had been lost
    two.box.exchange(write={LEASE: SEAL.sign(LEASE, {"term": 2})})
    with pytest.raises(UserError, match="übernommen"):
        one.copy()


def test_after_a_takeover_only_the_changes_travel(one: Server, two: Server) -> None:
    one.put("config/covers", os.urandom(8 * PIECE))
    one.copy(term=1)
    two.bring_in()
    two.put("config/new", "x")
    assert two.copy(term=2).sent < PIECE
    one.bring_in()
    assert one.tree() == two.tree()
    with pytest.raises(UserError, match="übernommen"):
        one.copy(term=1)


def test_a_copy_that_was_cut_off_can_be_done_again(
    one: Server, two: Server, monkeypatch: pytest.MonkeyPatch
) -> None:
    for number in range(5):
        one.put(f"config/file-{number}", f"{number}")
    one.copy()
    put, done = paircopy.Tree.put, []

    def fail(tree, path, *args):
        if len(done) == 3:
            raise OSError("the power went")
        done.append(path)
        put(tree, path, *args)

    monkeypatch.setattr(paircopy.Tree, "put", fail)
    with pytest.raises(OSError, match="power"):
        two.bring_in()
    monkeypatch.setattr(paircopy.Tree, "put", put)
    two.bring_in()
    assert two.tree() == one.tree()


def test_a_copy_of_a_newer_arr(one: Server) -> None:
    index = Index(format=paircopy.FORMAT + 1, arr="9.9.9")
    with pytest.raises(UserError, match="self-update"):
        Index.from_text(index.text())


def test_not_enough_room(one: Server, two: Server, monkeypatch: pytest.MonkeyPatch) -> None:
    one.put("config/file", "x")
    one.copy()
    usage = shutil.disk_usage(".")
    monkeypatch.setattr(paircopy.shutil, "disk_usage", lambda _p: usage._replace(free=0))
    with pytest.raises(UserError, match="Zu wenig Platz"):
        two.bring_in()


@pytest.mark.skipif(os.geteuid() != 0, reason="only root can give files away")
def test_owners_travel_too(one: Server, two: Server) -> None:
    one.put("config/radarr/config.xml", "x")
    for path in (one.config / "radarr", one.config / "radarr" / "config.xml"):
        os.chown(path, 1234, 1235)
    database(one.config / "radarr" / "radarr.db").close()
    os.chown(one.config / "radarr" / "radarr.db", 1234, 1235)
    one.copy()
    two.bring_in()
    for name in ("radarr", "radarr/config.xml", "radarr/radarr.db"):
        info = (two.config / name).stat()
        assert (info.st_uid, info.st_gid) == (1234, 1235)


def test_the_code_of_a_pair() -> None:
    code = pair.code_of(b"\x00\x01" * 16)
    assert pair.key_of(code.lower().replace("-", " ")) == b"\x00\x01" * 16
    for wrong in ("", code[:-1], code.replace("A", "B", 3), "ARR1-" + "A" * 56):
        with pytest.raises(UserError, match="Kopplungscode"):
            pair.key_of(wrong)
