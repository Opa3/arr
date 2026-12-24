"""What belongs to a copy of the settings, and how to read it while the services write to it.

``walk`` goes through the folder of arr and ``CONFIG_ROOT`` and leaves out what the services make
again by themselves (``wanted``). ``opened`` gives the content of a file as it was at one moment: of
a database in use it is a copy that SQLite made.

The settings belong to the user the services run as, and this is root: no link is followed. No
questions and no docker in here.
"""

from __future__ import annotations

import contextlib
import os
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import IO, Any, Callable, Dict, Iterator, List, NamedTuple, Optional

from arrcli import backup, files, gate
from arrcli.ui import UserError

HOME, CONFIG = "arr", "config"
"""The two halves of a copy: the folder of arr and ``CONFIG_ROOT``. They are apart, also when one
lies in the other: on another server they may lie elsewhere."""

BESIDE = ("-wal", "-shm", "-journal")
"""What SQLite keeps next to a database. It is in the copy of the database already."""

_NOISE = {"log", "logs", "cache", ".cache", "transcodes", "sentry"}
"""Folders of a service (or one level further down) that it makes again by itself."""
_LOADED_AGAIN = {"recyclarr/resources"}
"""The same, for one service only: the guides, as large as the settings of all others."""

_SQLITE = b"SQLite format 3\0"
_COPY = """
import contextlib, sqlite3, sys, urllib.parse
source, target = sys.argv[1:]
address = f"file:{urllib.parse.quote(source)}?mode=ro"
with contextlib.closing(sqlite3.connect(address, uri=True, timeout=30)) as old:
    with contextlib.closing(sqlite3.connect(target)) as new:
        old.backup(new)
"""
"""SQLite's own way to copy a database while a service writes to it."""


# --- what belongs to it --------------------------------------------------------------------------


def tops(home: Path, config: Path) -> Dict[str, Path]:
    """The ``places`` of everything below."""
    return {HOME: home, CONFIG: config}


def wanted(path: str) -> bool:
    """``path`` as in a copy: ``arr/…`` or ``config/<service>/…``. What is not wanted belongs to
    this server alone, or is made again."""
    top, *parts = path.split("/")
    if not parts:
        return True
    name = parts[-1]
    if top == HOME:
        ours = (gate.FOLDER, gate.OVERRIDE, backup.STAGE, "updater", "backrest")
        if len(parts) == 1 and (name in ours or name.startswith(backup.KEPT)):
            return False
        return not backup.ARCHIVE.match(name)
    if (len(parts) in (2, 3) and name.lower() in _NOISE) or "/".join(parts) in _LOADED_AGAIN:
        return False
    return not (len(parts) == 2 and (name.startswith("logs.db") or name.endswith(".pid")))


class Found(NamedTuple):
    path: str
    info: os.stat_result
    folder: int
    """The folder it is in, opened. Only good until the next one comes."""
    name: str


def walk(places: Dict[str, Path], strange: Optional[List[str]] = None) -> Iterator[Found]:
    """Everything that is wanted, folders before what is in them. What no service makes by itself
    (``backup.check_depth``, ``check_hollow``) is an error, or with ``strange`` it is left out and
    named in there: one service must not keep the settings of all others out of a copy."""

    def fine(check: Callable[..., None], *args: Any) -> bool:
        try:
            check(*args)
        except UserError as error:
            if strange is None:
                raise
            strange.append(str(error))
            return False
        return True

    for top, root in places.items():
        others = {os.path.abspath(p) for p in places.values() if p != root}
        try:
            opened_root = files.open_folder(root)
        except FileNotFoundError:
            continue
        try:
            for where, folders, names, here in os.fwalk(".", dir_fd=opened_root):
                inner = "" if where == "." else where[2:] + "/"
                if not fine(backup.check_depth, inner.rstrip("/"), root):
                    folders[:] = []
                    continue
                yield Found(f"{top}/{inner}".rstrip("/"), os.fstat(here), here, ".")
                for name in sorted([*folders, *names]):
                    path = f"{top}/{inner}{name}"
                    if os.path.abspath(root / inner / name) in others:  # the other half
                        (folders if name in folders else names).remove(name)
                        continue
                    try:
                        info = os.stat(name, dir_fd=here, follow_symlinks=False)
                    except FileNotFoundError:
                        continue
                    if stat.S_ISDIR(info.st_mode):
                        if not wanted(path):
                            folders.remove(name)
                        continue
                    if name in folders:  # a link to a folder
                        folders.remove(name)
                    if wanted(path) and fine(backup.check_hollow, info, root / inner / name):
                        yield Found(path, info, here, name)
        finally:
            os.close(opened_root)


def belongs_to_a_database(path: str, places: Dict[str, Path]) -> bool:
    """Is this one of the files that SQLite keeps next to a database? With that one copied, it
    would only do harm."""
    if not path.endswith(BESIDE):
        return False
    top, _, rest = path.rsplit("-", 1)[0].partition("/")
    return os.path.lexists(places[top] / rest)


# --- has it changed? -----------------------------------------------------------------------------


def signs(info: os.stat_result) -> List[int]:
    return [info.st_size, info.st_mtime_ns, info.st_ctime_ns, info.st_ino]


def signature(found: Found) -> List[int]:
    """Changes whenever the file does. For a database also what SQLite keeps beside it."""
    both = signs(found.info)
    with contextlib.suppress(OSError):
        beside = os.stat(found.name + "-wal", dir_fd=found.folder, follow_symlinks=False)
        both += signs(beside)
    return both


# --- its content ---------------------------------------------------------------------------------


@contextlib.contextmanager
def opened(found: Found, places: Dict[str, Path]) -> Iterator[IO[bytes]]:
    """The content of a file. ``FileNotFoundError``: it is gone by now. ``UserError``: it is a
    database, and SQLite could not copy it."""
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    with os.fdopen(os.open(found.name, flags, dir_fd=found.folder), "rb") as source:
        if source.read(len(_SQLITE)) != _SQLITE:
            source.seek(0)
            yield source
            return
    top, _, rest = found.path.partition("/")
    with _database(places[top] / rest, found.info) as copy:
        yield copy


@contextlib.contextmanager
def _database(source: Path, info: os.stat_result) -> Iterator[IO[bytes]]:
    """A copy of a database in use. It is made as the user the database belongs to: SQLite may
    leave files next to it, and what root makes there the service could not write any more."""
    owner: Dict[str, Any] = {}
    if os.geteuid() == 0:
        owner = {"user": info.st_uid, "group": info.st_gid, "extra_groups": []}
    where = "/var/tmp" if os.access("/var/tmp", os.W_OK) else None
    folder = Path(tempfile.mkdtemp(prefix="arr-copy-", dir=where))
    try:
        if owner:
            os.chown(folder, info.st_uid, info.st_gid)
        problem = _run_sqlite(source, folder / "db", owner)
        if owner and "unable to open" in problem:  # a folder above lets only root through
            problem = _run_sqlite(source, folder / "db", {})
        if problem:
            raise UserError(f"die Datenbank ließ sich nicht kopieren ({problem})")
        handle = os.open(folder / "db", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(handle, "rb") as copy:
            yield copy
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def _run_sqlite(source: Path, target: Path, owner: Dict[str, Any]) -> str:
    """Empty, or what went wrong."""
    command = [sys.executable, "-I", "-c", _COPY, str(source), str(target)]
    try:
        done = subprocess.run(
            command, stdin=subprocess.DEVNULL, capture_output=True, text=True, check=False,
            cwd="/", timeout=600, **owner,
        )  # fmt: skip
    except subprocess.TimeoutExpired:
        return "das dauerte zu lange"
    if done.returncode == 0:
        return ""
    lines = (done.stderr or "").strip().splitlines()
    return lines[-1] if lines else f"Code {done.returncode}"
