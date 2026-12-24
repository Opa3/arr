"""What belongs to a copy of the settings, and reading it while the services write."""

from __future__ import annotations

import os
import sqlite3
from pathlib import Path
from typing import Dict, List

import pytest

from arrcli import backup, gate, snapshot
from arrcli.ui import UserError


@pytest.fixture
def places(tmp_path: Path) -> Dict[str, Path]:
    home = tmp_path / "arr"
    (home / "config").mkdir(parents=True)
    return snapshot.tops(home, home / "config")


def put(places: Dict[str, Path], path: str, content: str = "x") -> Path:
    top, _, rest = path.partition("/")
    file = places[top] / rest
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(content)
    return file


def paths(places: Dict[str, Path]) -> List[str]:
    return [found.path for found in snapshot.walk(places)]


def read(places: Dict[str, Path], path: str) -> bytes:
    for found in snapshot.walk(places):
        if found.path == path:
            with snapshot.opened(found, places) as source:
                return source.read()
    raise AssertionError(f"{path} is not in the copy")


@pytest.mark.parametrize(
    "path",
    ["arr", "arr/.env", "arr/arr.json", "arr/.arr-secrets.json", "arr/compose.custom.yaml",
     "config/radarr/radarr.db", "config/radarr/Backups/manual/radarr.zip",
     "config/jellyfin/config/logging.default.json", "config/qbittorrent/qBittorrent/a.conf",
     "config/sonarr/asp/key.xml", "config/x/deep/down/logs"],
)  # fmt: skip
def test_wanted(path: str) -> None:
    assert snapshot.wanted(path)


@pytest.mark.parametrize(
    "path",
    [f"arr/{gate.FOLDER}", f"arr/{gate.OVERRIDE}", "arr/updater", f"arr/{backup.STAGE}",
     f"arr/{backup.KEPT}2026-01-01", "arr/arr-backup-2026-01-01.tar.gz", "config/radarr/logs",
     "config/radarr/logs.db", "config/radarr/logs.db-wal", "config/radarr/radarr.pid",
     "config/jellyfin/cache", "config/jellyfin/data/transcodes", "config/sonarr/Sentry",
     "config/recyclarr/resources"],
)  # fmt: skip
def test_not_wanted(path: str) -> None:
    assert not snapshot.wanted(path)


def test_the_two_halves_are_apart(places: Dict[str, Path]) -> None:
    put(places, "arr/.env")
    put(places, "config/radarr/config.xml")
    put(places, "config/radarr/logs/radarr.txt")
    assert paths(places) == ["arr", "arr/.env", "config", "config/radarr",
                             "config/radarr/config.xml"]  # fmt: skip


def test_no_link_is_followed(places: Dict[str, Path], tmp_path: Path) -> None:
    secret = tmp_path / "elsewhere" / "secret"
    secret.parent.mkdir()
    secret.write_text("not for the copy")
    put(places, "config/radarr/config.xml")
    os.symlink(secret.parent, places["config"] / "radarr" / "folder")
    os.symlink(secret, places["config"] / "radarr" / "file")
    found = paths(places)
    assert "config/radarr/folder" in found and "config/radarr/folder/secret" not in found
    with pytest.raises(OSError):
        read(places, "config/radarr/file")


def test_a_file_is_read_as_it_is(places: Dict[str, Path]) -> None:
    put(places, "config/radarr/config.xml", "<Config/>")
    put(places, "config/radarr/empty", "")
    assert read(places, "config/radarr/config.xml") == b"<Config/>"
    assert read(places, "config/radarr/empty") == b""


def test_a_database_in_use_is_read_as_a_whole(places: Dict[str, Path], tmp_path: Path) -> None:
    file = put(places, "config/radarr/radarr.db", "")
    base = sqlite3.connect(file)
    base.execute("pragma journal_mode=wal")
    base.execute("create table films (title text)")
    base.commit()
    before = {found.path: snapshot.signature(found) for found in snapshot.walk(places)}
    base.execute("insert into films values ('only in the -wal file so far')")
    base.commit()
    after = {found.path: snapshot.signature(found) for found in snapshot.walk(places)}
    name = "config/radarr/radarr.db"
    assert before[name] != after[name]
    copy = tmp_path / "copy.db"
    copy.write_bytes(read(places, name))
    with sqlite3.connect(copy) as other:
        assert other.execute("select count(*) from films").fetchone() == (1,)
    beside = [p for p in paths(places) if snapshot.belongs_to_a_database(p, places)]
    assert beside == ["config/radarr/radarr.db-shm", "config/radarr/radarr.db-wal"]
    assert not snapshot.belongs_to_a_database("config/radarr/gone.db-wal", places)
    base.close()


def test_a_broken_database(places: Dict[str, Path]) -> None:
    put(places, "config/radarr/radarr.db", "SQLite format 3\0" + "nonsense" * 100)
    with pytest.raises(UserError, match="ließ sich nicht kopieren"):
        read(places, "config/radarr/radarr.db")


def test_what_goes_away_meanwhile(places: Dict[str, Path]) -> None:
    put(places, "config/radarr/a")
    file = put(places, "config/radarr/b")
    for found in snapshot.walk(places):
        if found.path == "config/radarr/b":
            file.unlink()
            with pytest.raises(FileNotFoundError), snapshot.opened(found, places):
                pass
