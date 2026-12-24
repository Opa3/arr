"""A copy of the settings that a backup program can read while the services run.

``snapshot.py`` knows what belongs to it and how to read a database in use. This module keeps a
folder in line with it: it copies what has changed since the last time and removes what is gone, so
that a run takes seconds. The names in the folder are those of the archive of ``arr backup``, and
``arr restore`` takes the folder too (``backup.py``).

The backup program runs as the user of the services and not as root, so everything in the copy
belongs to that user. Whose a file really was stands in the manifest.
"""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import stat
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import IO, Dict, List, Set

from arrcli import backup, files, snapshot
from arrcli.backup import Manifest
from arrcli.config import Home
from arrcli.ui import UserError

PICTURES = (".jpg", ".jpeg", ".png", ".webp", ".gif", ".svg")
"""Covers and posters are most of what the services keep, and a service only ever replaces one as
a whole. They are linked and not copied, where that works: they take no room twice."""
SPARE = 500 * 1000**2
"""Bytes that stay free on the drive."""


@dataclass
class Result:
    size: int = 0
    """Bytes in the copy."""
    copied: int = 0
    """Files that were new or had changed."""
    problems: List[str] = field(default_factory=list)
    """What is in the copy as it was before, or not as it should be."""


def refresh(
    home: Home, target: Path, index: Path, manifest: Manifest, login: str, owner: files.Owner
) -> Result:
    """Bring ``target`` up to date. ``index`` remembers what the files looked like that are in it.
    ``target`` has to be in a folder that only root can enter. While it is worked on there is no
    manifest in it, so a copy that was cut off is not taken for a good one."""
    places = snapshot.tops(home.path, home.config_root)
    if not places[snapshot.CONFIG].is_dir():
        raise UserError(f"Den Ordner mit den Einstellungen gibt es nicht: {home.config_root}")
    target.mkdir(mode=0o700, parents=True, exist_ok=True)
    (target / backup.MANIFEST).unlink(missing_ok=True)
    run = _Run(places, target, manifest.config, owner, _read_index(index, owner))
    try:
        run.everything()
        run.clear_up()
    except _Full:
        raise UserError(
            f"Für die Kopie der Einstellungen ist in {target.parent} zu wenig Platz frei."
        ) from None
    except OSError as error:
        raise UserError(f"Die Kopie der Einstellungen ging nicht: {error}") from None
    finally:
        text = json.dumps({"owner": list(owner), "files": run.index}, separators=(",", ":"))
        files.replace(index, text.encode("utf-8"), 0o600)
    if login:
        run.write_text(backup.LOGIN, login)
    manifest.size, manifest.owners = run.result.size, run.owners
    run.write_text(backup.MANIFEST, json.dumps(asdict(manifest), indent=2) + "\n")
    return run.result


def _read_index(index: Path, owner: files.Owner) -> Dict[str, List[int]]:
    try:
        known = json.loads(index.read_text(encoding="utf-8"))
        return dict(known["files"]) if known["owner"] == list(owner) else {}
    except (OSError, ValueError, KeyError, TypeError):
        return {}


class _Run:
    def __init__(
        self,
        places: Dict[str, Path],
        target: Path,
        config: str,
        owner: files.Owner,
        before: Dict[str, List[int]],
    ) -> None:
        self.places, self.target, self.owner, self.before = places, target, owner, before
        self.config = f"{backup.HOME}/{config}" if config else backup.OUTSIDE_CONFIG
        self.device = target.stat().st_dev
        self.result = Result()
        self.index: Dict[str, List[int]] = {}
        self.owners: Dict[str, List[int]] = {}
        self._whose: Dict[str, List[int]] = {"": list(owner)}
        self._seen: Set[str] = set()
        self._times: Dict[Path, int] = {}

    def everything(self) -> None:
        for found in snapshot.walk(self.places):
            name, info = self._name(found.path), found.info
            if stat.S_ISDIR(info.st_mode):
                self._folder(name, info)
            elif stat.S_ISLNK(info.st_mode):
                self._link(name, found)
            elif stat.S_ISREG(info.st_mode):
                if snapshot.belongs_to_a_database(found.path, self.places):
                    continue
                self._file(name, found)
            else:
                continue  # a socket or a pipe: a service makes its own
            self._seen.add(name)
            self._note_owner(name, info)

    def _name(self, path: str) -> str:
        """The name in the copy, as in an archive of ``arr backup``."""
        top, _, rest = path.partition("/")
        return f"{self.config if top == snapshot.CONFIG else backup.HOME}/{rest}".rstrip("/")

    def _note_owner(self, name: str, info: os.stat_result) -> None:
        """Written down is only who differs from the folder above."""
        whose = [info.st_uid, info.st_gid]
        if whose != self._whose.get(name.rpartition("/")[0], self._whose[""]):
            self.owners[name] = whose
        if stat.S_ISDIR(info.st_mode):
            self._whose[name] = whose

    # --- one entry ---------------------------------------------------------------------------

    def _folder(self, name: str, info: os.stat_result) -> None:
        path = self.target / name
        if path.is_symlink() or not path.is_dir():
            _remove(path)
            path.mkdir(mode=0o700)
        self._dress(path, info.st_mode | 0o700)
        self._times[path] = info.st_mtime_ns

    def _link(self, name: str, found: snapshot.Found) -> None:
        path = self.target / name
        try:
            leads_to = os.readlink(found.name, dir_fd=found.folder)
        except OSError:
            return
        if path.is_symlink() and os.readlink(path) == leads_to:
            return
        _remove(path)
        path.symlink_to(leads_to)
        if os.geteuid() == 0:
            os.chown(path, *self.owner, follow_symlinks=False)

    def _file(self, name: str, found: snapshot.Found) -> None:
        path, now = self.target / name, snapshot.signature(found)
        self.result.size += found.info.st_size
        there = path.is_file() and not path.is_symlink()
        if there and self.before.get(name) == now:
            self.index[name] = now
            return
        if self._share(path, found):
            now = snapshot.signature(found._replace(info=path.lstat()))  # a link counts as a change
        else:
            try:
                with snapshot.opened(found, self.places) as source:
                    self._write(path, source, found.info)
            except FileNotFoundError:
                return  # gone since
            except UserError as error:
                more = "in der Sicherung bleibt der Stand von vorher" if there else ""
                if not there:
                    more = "in der Sicherung ist sie so, wie sie auf der Platte liegt"
                    self._as_it_is(path, found)
                self.result.problems.append(f"{found.path}: {error}; {more}")
                return  # not in the index: the next run tries again
        self.index[name] = now
        self.result.copied += 1

    def _as_it_is(self, path: Path, found: snapshot.Found) -> None:
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        with contextlib.suppress(FileNotFoundError):
            handle = os.open(found.name, flags, dir_fd=found.folder)
            with os.fdopen(handle, "rb") as source:
                self._write(path, source, found.info)

    def _share(self, path: Path, found: snapshot.Found) -> bool:
        """Make the picture a second name of the same file. Only if the user the backup runs as can
        read it as it is: a change of its rights would change the original."""
        info = found.info
        if not found.name.lower().endswith(PICTURES) or info.st_dev != self.device:
            return False
        if info.st_uid != self.owner[0] or not info.st_mode & 0o400:
            return False
        _remove(path)
        try:
            os.link(found.name, path, src_dir_fd=found.folder, follow_symlinks=False)
        except OSError:
            return False
        if path.lstat().st_ino == info.st_ino:
            return True
        path.unlink()  # another one has its name since
        return False

    def _write(self, path: Path, source: IO[bytes], info: os.stat_result) -> None:
        size = os.fstat(source.fileno()).st_size
        if size > 1000**2 and shutil.disk_usage(self.target).free < size + SPARE:
            raise _Full
        if path.is_dir() and not path.is_symlink():
            _remove(path)
        fresh = path.with_name(".arr-new")
        fresh.unlink(missing_ok=True)
        with open(os.open(fresh, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as out:
            shutil.copyfileobj(source, out, 1024 * 1024)
        self._dress(fresh, info.st_mode | 0o400)
        os.utime(fresh, ns=(info.st_mtime_ns, info.st_mtime_ns))
        os.replace(fresh, path)

    def _dress(self, path: Path, mode: int) -> None:
        if os.geteuid() == 0:
            os.chown(path, *self.owner)
        path.chmod(stat.S_IMODE(mode) & 0o777)

    # --- the rest ----------------------------------------------------------------------------

    def write_text(self, name: str, text: str) -> None:
        path = self.target / name
        if path.parent != self.target:
            path.parent.mkdir(mode=0o700, exist_ok=True)
            self._dress(path.parent, 0o700)
        files.replace(path, text.encode("utf-8"), 0o600)
        self._dress(path, 0o600)

    def clear_up(self) -> None:
        """Remove what is not there any more, and give the folders their times back."""
        for where, folders, names in os.walk(self.target):
            inner = os.path.relpath(where, self.target)
            prefix = "" if inner == "." else f"{inner}/"
            for name in [*folders, *names]:
                if prefix + name in self._seen:
                    continue
                _remove(Path(where) / name)
                if name in folders:
                    folders.remove(name)
        for path, time in self._times.items():
            os.utime(path, ns=(time, time))


class _Full(Exception):
    """No room: not the problem of one file."""


def _remove(path: Path) -> None:
    if path.is_dir() and not path.is_symlink():
        files.remove_folder(path)
    else:
        path.unlink(missing_ok=True)
