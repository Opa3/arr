"""The copy of the settings that Backrest reads."""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import sqlite3
import stat
from pathlib import Path
from typing import List, Tuple

import pytest

from arrcli import backup, mirror
from arrcli.backup import Manifest
from arrcli.config import Home
from arrcli.mirror import Result
from arrcli.ui import UserError

ME = (os.geteuid(), os.getegid())
STATE = json.dumps({"version": 2, "packages": ["movies"]})
root_only = pytest.mark.skipif(os.geteuid() != 0, reason="only root gives files away")


@pytest.fixture
def home(tmp_path: Path) -> Home:
    folder = tmp_path / "arr"
    (folder / "config" / "radarr").mkdir(parents=True)
    (folder / ".env").write_text(f"PUID={ME[0]}\nPGID={ME[1]}\nMEDIA_ROOT=/srv/media\n")
    (folder / "arr.json").write_text(STATE)
    (folder / "config" / "radarr" / "config.xml").write_text("<Config/>")
    return Home(folder)


def target(home: Home) -> Path:
    return home.path / "backrest" / "settings"


def refresh(home: Home, owner: Tuple[int, int] = ME, login: str = "", config: str = "") -> Result:
    manifest = Manifest(arr="0.5.0", home=str(home.path), config=config or "config")
    index = home.path / "backrest" / "copied.json"
    return mirror.refresh(home, target(home), index, manifest, login, owner)


def names(folder: Path) -> List[str]:
    return sorted(str(p.relative_to(folder)) for p in folder.rglob("*"))


def test_the_copy_looks_like_an_archive_and_can_be_read_as_one(home: Home) -> None:
    result = refresh(home, login="user=alex\n")
    assert names(target(home)) == [
        "arr", "arr-backup.json", "arr-system", "arr-system/nas.credentials", "arr/.env",
        "arr/arr.json", "arr/config", "arr/config/radarr", "arr/config/radarr/config.xml",
    ]  # fmt: skip
    assert result.copied == 3 and result.problems == []
    saved = backup.read(target(home))
    assert saved.manifest.config == "config" and saved.manifest.size == result.size
    assert saved.login == "user=alex\n"
    for name in ("arr-backup.json", "arr-system/nas.credentials"):
        assert stat.S_IMODE((target(home) / name).stat().st_mode) == 0o600


def test_only_what_changed_is_copied(home: Home) -> None:
    refresh(home)
    config = target(home) / "arr" / "config" / "radarr" / "config.xml"
    before = config.stat().st_ino
    assert refresh(home).copied == 0
    assert config.stat().st_ino == before
    (home.path / "config" / "radarr" / "config.xml").write_text("<Other/>")
    assert refresh(home).copied == 1
    assert config.read_text() == "<Other/>"


def test_what_is_gone_goes_in_the_copy_too(home: Home) -> None:
    service = home.path / "config" / "radarr"
    (service / "asp").mkdir()
    (service / "asp" / "key.xml").write_text("x")
    (service / "turned").mkdir()
    (service / "link").symlink_to("config.xml")
    refresh(home)
    shutil.rmtree(service / "asp")
    (service / "turned").rmdir()
    (service / "turned").write_text("now a file")
    (service / "link").unlink()
    (service / "link").mkdir()
    refresh(home)
    copy = target(home) / "arr" / "config" / "radarr"
    assert names(copy) == ["config.xml", "link", "turned"]
    assert (copy / "turned").read_text() == "now a file" and not (copy / "link").is_symlink()


def test_a_database_in_use(home: Home) -> None:
    """What only stands in the file beside it is in the copy, and that file is not."""
    file = home.path / "config" / "radarr" / "radarr.db"
    with contextlib.closing(sqlite3.connect(file)) as writer:
        writer.execute("PRAGMA journal_mode=WAL")
        writer.execute("CREATE TABLE films (title TEXT)")
        writer.execute("INSERT INTO films VALUES ('one')")
        writer.commit()
        assert refresh(home).problems == []
        writer.execute("INSERT INTO films VALUES ('two')")
        writer.commit()
        assert (file.parent / "radarr.db-wal").stat().st_size > 0
        assert refresh(home).copied == 1
        writer.execute("INSERT INTO films VALUES ('not yet')")
        copy = target(home) / "arr" / "config" / "radarr"
        assert names(copy) == ["config.xml", "radarr.db"]
        with contextlib.closing(sqlite3.connect(copy / "radarr.db")) as reader:
            assert reader.execute("SELECT title FROM films").fetchall() == [("one",), ("two",)]


def test_a_database_that_cannot_be_copied(home: Home) -> None:
    """The copy keeps the last good one, says so, and the next run tries again."""
    file = home.path / "config" / "radarr" / "radarr.db"
    with contextlib.closing(sqlite3.connect(file)) as writer:
        writer.execute("CREATE TABLE films (title TEXT)")
        writer.commit()
    good = file.read_bytes()
    refresh(home)
    broken = good[:16] + b"\0" * (len(good) - 16)
    file.write_bytes(broken)
    (file.parent / "new.db").write_bytes(broken)
    result = refresh(home)
    assert len(result.problems) == 2 and result.copied == 0
    assert "wie sie auf der Platte liegt" in result.problems[0]  # new.db
    assert "Stand von vorher" in result.problems[1]
    assert len(refresh(home).problems) == 2
    copy = target(home) / "arr" / "config" / "radarr"
    assert (copy / "radarr.db").read_bytes() == good
    assert (copy / "new.db").read_bytes() == broken
    file.write_bytes(good)
    (file.parent / "new.db").unlink()
    assert refresh(home).problems == []


def test_pictures_take_no_room_twice(home: Home) -> None:
    covers = home.path / "config" / "radarr" / "MediaCover"
    covers.mkdir()
    (covers / "poster.jpg").write_bytes(b"picture")
    refresh(home)
    copy = target(home) / "arr" / "config" / "radarr" / "MediaCover" / "poster.jpg"
    assert copy.samefile(covers / "poster.jpg")
    assert refresh(home).copied == 0
    fresh = covers / "new"
    fresh.write_bytes(b"another")
    fresh.replace(covers / "poster.jpg")  # as the services do it
    assert refresh(home).copied == 1
    assert copy.read_bytes() == b"another"


@root_only
def test_everything_belongs_to_the_one_who_reads_it_and_the_manifest_knows_better(
    home: Home,
) -> None:
    service = home.path / "config" / "radarr"
    for path in (service.parent, service, service / "config.xml"):
        os.chown(path, 1000, 1000)
    (service / "roots").write_text("x")
    (service / "roots").chmod(0o600)
    (service / "poster.jpg").write_text("x")  # not the user's own: no second name for it
    (service / "poster.jpg").chmod(0o600)
    refresh(home, owner=(1000, 1000))
    copy = target(home) / "arr"
    assert {(p.lstat().st_uid, p.lstat().st_gid) for p in copy.rglob("*")} == {(1000, 1000)}
    assert (service / "roots").stat().st_uid == 0
    assert (service / "poster.jpg").stat().st_uid == 0
    owners = backup.read(target(home)).manifest.owners
    assert owners == {
        "arr": [0, 0], "arr/config": [1000, 1000], "arr/config/radarr/roots": [0, 0],
        "arr/config/radarr/poster.jpg": [0, 0],
    }  # fmt: skip


def test_config_root_somewhere_else(home: Home, tmp_path: Path) -> None:
    (home.path / "config").rename(tmp_path / "elsewhere")
    with (home.path / ".env").open("a") as file:
        file.write(f"CONFIG_ROOT={tmp_path}/elsewhere\n")
    manifest = Manifest(home=str(home.path), config="")
    index = home.path / "backrest" / "copied.json"
    mirror.refresh(home, target(home), index, manifest, "", ME)
    assert (target(home) / "arr-config" / "radarr" / "config.xml").is_file()
    assert not (target(home) / "arr" / "config").exists()
    assert backup.read(target(home)).manifest.config == ""


def test_no_room(home: Home, monkeypatch: pytest.MonkeyPatch) -> None:
    refresh(home)
    (home.path / "config" / "radarr" / "big").write_bytes(b"x" * (1000**2 + 1))
    monkeypatch.setattr(mirror, "SPARE", shutil.disk_usage(home.path).total * 2)
    with pytest.raises(UserError, match="zu wenig Platz"):
        refresh(home)
    # half a copy is not taken for a good one
    assert not (target(home) / backup.MANIFEST).exists()


def test_no_settings_at_all_does_not_empty_the_copy(home: Home) -> None:
    """The drive with ``CONFIG_ROOT`` is not mounted: the copy stays."""
    refresh(home)
    shutil.rmtree(home.path / "config")
    with pytest.raises(UserError, match="gibt es nicht"):
        refresh(home)
    assert (target(home) / "arr" / "config" / "radarr" / "config.xml").is_file()


def test_caches_and_the_copy_itself_are_not_in_it(home: Home) -> None:
    for name in ("logs/a.txt", "cache/b"):
        file = home.path / "config" / "radarr" / name
        file.parent.mkdir()
        file.write_text("x")
    refresh(home)
    refresh(home)
    assert not any("logs" in n or "cache" in n or "backrest" in n for n in names(target(home)))
