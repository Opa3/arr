"""A backup of an installation: one ``.tar.gz`` that brings it back, on this server or a new one.

In the archive:

- ``arr-backup.json``: what it is (``Manifest``), first, so that a look at it is quick
- ``arr/``: the folder of arr (``.env``, ``arr.json``, secrets, own services, ``config/``)
- ``arr-config/``: the settings of the services, if ``CONFIG_ROOT`` is not below the folder of arr
- ``arr-system/nas.credentials``: the login of the NAS, if arr mounts one

A folder with the same content, as ``mirror.py`` makes it for other backup programs, can be brought
back in the same way (``find``, ``_Folder``).

Archives from before there was an ``arr-backup.json`` have ``arr/`` (0.4.0 also ``arr-config/``) and
can be read too.

Unpacking never touches what is there: it goes into a folder of its own next to it
(``.arr-restore``), and only a complete one is moved into place (``Exchange``), which can be undone.
Nothing here asks questions or talks to docker: that is ``backupcli``.
"""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import re
import shutil
import stat
import tarfile
import zlib
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import IO, Any, Callable, Dict, Iterator, List, Optional, Pattern, Tuple, Union

from arrcli import envfile, files, gate
from arrcli.config import DEFAULT_HOME, STATE_VERSION, Home, State, state_from
from arrcli.ui import UserError

FORMAT = 1
MANIFEST = "arr-backup.json"
HOME = "arr"
OUTSIDE_CONFIG = "arr-config"
SYSTEM = "arr-system"
LOGIN = f"{SYSTEM}/nas.credentials"

STAGE = ".arr-restore"
"""Where a backup is unpacked, inside the folder it is for (so moving it is only a rename)."""
KEPT = ".arr-before-"
"""What was there before a restore, with the time behind it."""

ARCHIVE = re.compile(r"^arr-backup-.*\.tar\.gz$")
_CACHES = re.compile(
    r"config/(jellyfin/(cache|transcodes|log)|backrest/cache|recyclarr/resources)(/|$)"
)
"""Not ``logging.json`` next to ``log``: that one is a setting."""
_COPY_FOR_BACKREST = f"{HOME}/backrest"
"""The settings once more, for Backrest (``backrest.py``)."""
_UPDATE_COPIES = re.compile(r"^arr/updater/[^/]+/backups$")
"""Copies of the settings of one app from before an update: large, and of no use elsewhere."""


@dataclass
class Manifest:
    """What a backup says about itself. No secrets: ``arr restore`` prints most of it."""

    format: int = FORMAT
    """0: an archive without a manifest."""
    arr: str = ""
    """The version of arr that wrote it."""
    created: str = ""
    moved: bool = False
    """Made with ``--move``: the services on that server stay stopped."""
    home: str = DEFAULT_HOME
    config: str = "config"
    """The settings of the services inside ``arr/``; empty if they are in ``arr-config/``."""
    size: int = 0
    """Bytes, unpacked."""
    addresses: List[str] = field(default_factory=list)
    """The addresses of that server, the main one first."""
    media: List[str] = field(default_factory=list)
    """The folders below the media folder that had something in them."""
    nas: Dict[str, Any] = field(default_factory=dict)
    """How the NAS was mounted, beyond what ``arr.json`` knows: ``options``, ``docker_wait`` and
    ``login`` (it has one, see ``LOGIN``)."""
    left_out: List[str] = field(default_factory=list)
    """Folders and volumes of the person's own services that are not in the archive."""
    owners: Dict[str, List[int]] = field(default_factory=dict)
    """Only for a folder (``mirror.py``), where everything belongs to one user: who really owns it,
    ``name: [user, group]``. A name that is not here belongs to whom the folder above it does, and
    the uppermost to the user the services run as."""


@dataclass
class Backup:
    """A backup as far as one has to look before unpacking it."""

    file: Path
    manifest: Manifest
    state: State
    env: Dict[str, str]
    login: str = field(default="", repr=False)
    """The content of ``nas.credentials``."""
    checksum: str = ""
    """What the file has to have, if the person knows it."""


# --- writing -------------------------------------------------------------------------------------


def _wanted(info: tarfile.TarInfo) -> Optional[tarfile.TarInfo]:
    """No caches, no older backups (nor the one being written), nothing an ``arr restore`` left in
    the folder of arr, and not who this server is in a pair: another one must not be the same."""
    name = info.name.rsplit("/", 1)[-1]
    if ARCHIVE.match(name) or name == STAGE or name.startswith(KEPT):
        return None
    if info.name in (_COPY_FOR_BACKREST, f"{HOME}/{gate.FOLDER}", f"{HOME}/{gate.OVERRIDE}"):
        return None
    skip = _UPDATE_COPIES.match(info.name) or _CACHES.search(info.name)
    return None if skip else info


def sources(home: Home) -> List[Tuple[Path, str]]:
    """What goes into a backup, with its name in the archive."""
    found = [(home.path, HOME)]
    config = home.config_root
    if not inside(config, home.path):
        if not config.is_dir():
            raise UserError(
                f"Den Ordner mit den Einstellungen der Dienste gibt es nicht: {config} "
                "(CONFIG_ROOT in .env)."
            )
        found.append((config, OUTSIDE_CONFIG))
    return found


def inside(path: Path, folder: Path) -> bool:
    path, folder = path.resolve(), folder.resolve()
    return folder in [path, *path.parents]


def measure(parts: List[Tuple[Path, str]]) -> int:
    """Bytes that go into the archive, before they are packed."""
    total = 0
    for root, top in parts:
        for where, folders, names in os.walk(root):
            relative = os.path.relpath(where, root)
            check_depth(relative, root)
            prefix = top if relative == "." else f"{top}/{relative}"
            folders[:] = [f for f in folders if _wanted(tarfile.TarInfo(f"{prefix}/{f}"))]
            for name in names:
                if _wanted(tarfile.TarInfo(f"{prefix}/{name}")):
                    with contextlib.suppress(OSError):
                        info = os.lstat(os.path.join(where, name))
                        check_hollow(info, Path(where) / name)
                        total += info.st_size
    return total


def check_depth(relative: str, root: Path) -> None:
    """Folders in one another without end: no backup could be made, and nobody would know why."""
    parts = relative.split("/")
    if len(parts) > files.DEEPEST:
        raise UserError(
            f"In {root.joinpath(*parts[:3])} stecken mehr als {files.DEEPEST} Ordner ineinander. "
            "So etwas legt kein Dienst von sich aus an: ansehen, woher das kommt, löschen und "
            "noch einmal sichern."
        )


def check_hollow(info: os.stat_result, path: Path) -> None:
    if stat.S_ISREG(info.st_mode) and files.is_hollow(info):
        raise UserError(
            f"{path} gibt sich als {info.st_size // 1000**3} GB groß aus und ist fast leer. So "
            "etwas legt kein Dienst von sich aus an: ansehen, woher das kommt, löschen und noch "
            "einmal sichern."
        )


class _Summed:
    """A file that is read or written from its beginning to its end, with a checksum of that."""

    def __init__(self, raw: IO[bytes], total: hashlib._Hash) -> None:
        self.raw, self.total = raw, total

    def write(self, data: bytes) -> int:
        self.total.update(data)
        return self.raw.write(data)

    def read(self, size: int = -1) -> bytes:
        data = self.raw.read(size)
        self.total.update(data)
        return data

    def __getattr__(self, name: str) -> Any:
        return getattr(self.raw, name)


def sum_of(file: Path) -> str:
    """The checksum of a file, as ``sha256sum`` says it."""
    total = hashlib.sha256()
    try:
        with open(file, "rb") as raw:
            for part in iter(lambda: raw.read(1024 * 1024), b""):
                total.update(part)
    except OSError as error:
        raise UserError(f"{file} ist nicht lesbar: {error}") from None
    return total.hexdigest()


def write(
    file: Path,
    parts: List[Tuple[Path, str]],
    manifest: Manifest,
    login: str = "",
    total: Optional[hashlib._Hash] = None,
) -> bool:
    """Write the archive. False if others can read it: a share may ignore the rights of a file.
    ``total`` gets the checksum of what arr has written, wherever the file goes."""
    fd = os.open(file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)  # holds secrets
    try:
        with os.fdopen(fd, "wb") as raw:
            private = not stat.S_IMODE(os.fstat(raw.fileno()).st_mode) & 0o077
            out: Any = _Summed(raw, total or hashlib.sha256())
            with tarfile.open(fileobj=out, mode="w:gz", compresslevel=6) as archive:
                _add_text(archive, MANIFEST, json.dumps(asdict(manifest), indent=2) + "\n")
                if login:
                    _add_text(archive, LOGIN, login)
                for path, name in parts:
                    archive.add(path, arcname=name, filter=_wanted)
    except BaseException as error:
        file.unlink(missing_ok=True)  # half a backup is none
        if isinstance(error, OSError):
            raise UserError(f"Die Sicherung ging nicht: {error}") from None
        raise
    return private


def _add_text(archive: tarfile.TarFile, name: str, text: str) -> None:
    data = text.encode("utf-8")
    info = tarfile.TarInfo(name)
    info.size, info.mode = len(data), 0o600
    archive.addfile(info, io.BytesIO(data))


# --- reading -------------------------------------------------------------------------------------

_DAMAGED = (tarfile.TarError, EOFError, zlib.error)
_SMALL = 4 * 1024 * 1024
"""More than any ``.env`` or ``arr.json``."""


class _Folder:
    """A folder with an installation in it, read like an archive: the same few calls."""

    fileobj = io.BytesIO()
    """There is nothing behind the last member."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self._texts: Dict[str, bytes] = {}
        self._here = -1
        self._whose: Dict[str, List[int]] = {}
        self._owners: Dict[str, List[int]] = {}

    def __iter__(self) -> Iterator[tarfile.TarInfo]:
        for name in (MANIFEST, LOGIN):
            if (self.root / name).is_file():
                self._texts[name] = (self.root / name).read_bytes()
                info = tarfile.TarInfo(name)
                info.size, info.mode = len(self._texts[name]), 0o600
                yield info
        self._know_owners()
        for top in (HOME, OUTSIDE_CONFIG):
            if (self.root / top).is_dir():
                yield from self._tree(top)

    def _know_owners(self) -> None:
        env = envfile.parse((self.root / HOME / ".env").read_text("utf-8", "replace"))
        with contextlib.suppress(ValueError):
            self._whose[""] = [int(env.get("PUID", "")), int(env.get("PGID", ""))]
        with contextlib.suppress(ValueError, AttributeError):
            self._owners = dict(json.loads(self._texts.get(MANIFEST, b"")).get("owners") or {})

    def _tree(self, top: str) -> Iterator[tarfile.TarInfo]:
        """Who made the folder may still write there: names are looked up in the folder that is
        open, and links are not followed."""
        root = files.open_folder(self.root / top)
        try:
            for where, folders, names, here in os.fwalk(".", dir_fd=root):
                inner = top if where == "." else f"{top}/{where[2:]}"
                yield self._member(inner, os.fstat(here))
                for name in sorted([*folders, *names]):
                    info = os.stat(name, dir_fd=here, follow_symlinks=False)
                    if stat.S_ISDIR(info.st_mode):
                        continue  # its turn comes
                    member = self._member(f"{inner}/{name}", info)
                    if member.issym():
                        member.linkname = os.readlink(name, dir_fd=here)
                    self._here = here
                    yield member
        finally:
            os.close(root)

    def _member(self, name: str, info: os.stat_result) -> tarfile.TarInfo:
        member = tarfile.TarInfo(name)
        member.mode, member.mtime = stat.S_IMODE(info.st_mode), int(info.st_mtime)
        whose = self._owners.get(name) or self._whose.get(name.rpartition("/")[0])
        member.uid, member.gid = whose or (info.st_uid, info.st_gid)
        if stat.S_ISDIR(info.st_mode):
            member.type = tarfile.DIRTYPE
            self._whose[name] = [member.uid, member.gid]
        elif stat.S_ISLNK(info.st_mode):
            member.type = tarfile.SYMTYPE
        elif stat.S_ISREG(info.st_mode):
            member.size = info.st_size
        else:
            member.type = tarfile.FIFOTYPE  # not taken along
        return member

    def extractfile(self, member: tarfile.TarInfo) -> IO[bytes]:
        if member.name in self._texts:
            return io.BytesIO(self._texts[member.name])
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        return os.fdopen(os.open(member.name.rpartition("/")[2], flags, dir_fd=self._here), "rb")


def find(folder: Path, depth: int = 4) -> Path:
    """The folder with an installation in it, at most ``depth`` further down: a backup program
    brings it back together with the folders it was in."""
    found = []
    for where, folders, names in os.walk(folder):
        here = Path(where)
        if MANIFEST in names:
            found.append(here)
            folders[:] = []
        elif len(here.relative_to(folder).parts) >= depth:
            folders[:] = []
    if not found:
        raise UserError(f"In {folder} ist keine Sicherung von arr ({MANIFEST} fehlt).")
    if len(found) > 1:
        names = ", ".join(sorted(str(path) for path in found))
        raise UserError(f"In {folder} sind mehrere Sicherungen, eine davon nennen: {names}")
    return found[0]


@contextlib.contextmanager
def _reading(
    file: Path, what: str, total: Optional[hashlib._Hash] = None
) -> Iterator[Union[tarfile.TarFile, _Folder]]:
    try:
        if file.is_dir():
            yield _Folder(file)
            return
        with open(file, "rb") as raw:
            source: Any = _Summed(raw, total) if total else raw
            with tarfile.open(fileobj=source, mode="r:gz") as archive:
                yield archive
    except _DAMAGED as error:
        raise _damaged(file, str(error)) from None
    except OSError as error:
        if error.errno is None:  # gzip: a wrong checksum, or no gzip file at all
            raise _damaged(file, str(error)) from None
        raise UserError(f"{what}: {error}") from None


def _damaged(file: Path, why: str) -> UserError:
    return UserError(
        f"{file} ist keine vollständige Sicherung von arr ({why}). Beim Kopieren abgebrochen? "
        "Noch einmal kopieren; die Größe muss auf beiden Servern gleich sein."
    )


def read(file: Path) -> Backup:
    """What the backup says about itself and the installation in it. With a manifest that is at the
    front; an archive without one is read to its end, to see where the settings are."""
    texts: Dict[str, str] = {}
    folders = set()
    wanted = (MANIFEST, LOGIN, f"{HOME}/.env", f"{HOME}/arr.json")
    with _reading(file, f"{file} ist nicht lesbar") as archive:
        for member in archive:
            parts = member.name.split("/")
            folders.add("/".join(parts[:2]))
            if member.name in wanted and member.isfile() and member.size <= _SMALL:
                source = archive.extractfile(member)
                assert source is not None
                texts[member.name] = source.read().decode("utf-8", "replace")
            if MANIFEST in texts and all(name in texts for name in wanted[2:]):
                break  # the login comes before these two
    missing = [name for name in wanted[2:] if name not in texts]
    if missing:
        raise UserError(f"{file} ist keine Sicherung von arr ({', '.join(missing)} fehlt).")
    try:
        state = state_from(json.loads(texts[f"{HOME}/arr.json"]))
        known = json.loads(texts[MANIFEST]) if MANIFEST in texts else None
    except (ValueError, TypeError, AttributeError) as error:
        raise _damaged(file, str(error)) from None
    env = envfile.parse(texts[f"{HOME}/.env"])
    if known is None:
        manifest = _older(env, folders)
    else:
        fields = Manifest.__dataclass_fields__
        manifest = Manifest(**{k: v for k, v in known.items() if k in fields})
    try:
        inner = manifest.config.split("/") if manifest.config else []
        newer = manifest.format > FORMAT
    except (TypeError, AttributeError) as error:
        raise _damaged(file, str(error)) from None
    if any(part in ("", ".", "..") for part in inner):
        raise UserError(f"In der Sicherung steht ein Pfad, den arr nicht nimmt: {manifest.config}")
    if newer or state.version > STATE_VERSION:
        raise UserError(
            f"Diese Sicherung ist von einem neueren arr ({manifest.arr or 'unbekannt'}). Erst "
            "`arr self-update`, dann noch einmal."
        )
    return Backup(file, manifest, state, env, texts.get(LOGIN, ""))


def _older(env: Dict[str, str], folders: set) -> Manifest:
    """The manifest of an archive that has none, as far as ``.env`` tells."""
    manifest = Manifest(format=0)
    config = Path(env.get("CONFIG_ROOT") or f"{DEFAULT_HOME}/config")
    if OUTSIDE_CONFIG in {name.split("/")[0] for name in folders}:
        manifest.config = ""
        return manifest
    if not config.is_relative_to(DEFAULT_HOME):
        manifest.home = str(config.parent)
    manifest.config = str(config.relative_to(manifest.home))
    if f"{HOME}/{manifest.config.split('/')[0]}" not in folders:
        raise UserError(
            "In dieser Sicherung fehlen die Einstellungen der Dienste: arr bis 0.3.0 nahm sie nur "
            f"mit, wenn sie in seinem Ordner lagen, und hier war es {config}. Auf dem alten Server "
            "`arr self-update` und noch einmal `arr backup`."
        )
    return manifest


# --- unpacking -----------------------------------------------------------------------------------


def placer(manifest: Manifest, home: Path, config: Optional[Path]) -> Callable[[str], Path]:
    """Where a name in the archive goes. ``config``: the settings of the services go there, not into
    the folder of arr. Anything else than what arr packs is refused."""

    def place(name: str) -> Path:
        top, *rest = name.split("/")
        if any(part in ("", ".", "..") for part in [top, *rest]) or "\0" in name:
            raise UserError(f"In der Sicherung steht ein Pfad, den arr nicht auspackt: {name!r}")
        if top == OUTSIDE_CONFIG and config:
            return config.joinpath(*rest)
        if top != HOME:
            raise UserError(f"In der Sicherung ist etwas, das nicht von arr ist: {name!r}")
        inner = manifest.config.split("/") if manifest.config else []
        if config and inner and rest[: len(inner)] == inner:
            return config.joinpath(*rest[len(inner) :])
        return home.joinpath(*rest)

    return place


Change = Dict[int, int]
"""User (or group) numbers on the old server, and what they are here."""


def unpack(
    file: Path,
    manifest: Manifest,
    home: Path,
    config: Optional[Path],
    users: Optional[Change] = None,
    groups: Optional[Change] = None,
    checksum: str = "",
) -> Tuple[int, Dict[Path, files.Rights]]:
    """Unpack into ``home`` and ``config``: empty folders that only this user can enter. Returns
    how many owners could not be set, and whose these two folders were.

    The archive may have come a long way, and this usually runs as root. So everything is made
    anew (an existing name is an error), only in folders this function made itself, never through a
    link; a link is only written down, not followed. With ``checksum`` the file has to have it."""
    place = placer(manifest, home, config)
    users, groups = users or {}, groups or {}
    folders: Dict[Path, Optional[tarfile.TarInfo]] = {home: None}
    if config:
        folders[config] = None
    tops: Dict[Path, files.Rights] = {}
    failed = 0
    total = hashlib.sha256() if checksum else None
    with _reading(file, "Auspacken ging nicht", total) as archive:
        for member in archive:
            if member.name == MANIFEST or member.name.split("/")[0] == SYSTEM:
                continue
            if f"{member.name}/".startswith(f"{HOME}/updater/"):
                continue  # what is under way, and copies: only good on the server they are from
            target = place(member.name)
            member.uid = users.get(member.uid, member.uid)
            member.gid = groups.get(member.gid, member.gid)
            if target in folders and member.isdir():
                if folders[target] is None:
                    tops[target] = (member.uid, member.gid, member.mode & 0o3777)
                continue
            if target.parent not in folders:
                raise UserError(f"Die Sicherung ist nicht in Ordnung: {member.name!r}")
            if member.isdir():
                os.mkdir(target, 0o700)
                folders[target] = member
                continue  # owner and rights at the end, when nothing more goes in
            if member.issym():
                os.symlink(member.linkname, target)
            elif member.islnk():
                first = place(member.linkname)
                if first.parent not in folders:
                    raise UserError(f"Die Sicherung ist nicht in Ordnung: {member.name!r}")
                os.link(first, target, follow_symlinks=False)
                continue
            elif member.isfile():
                source = archive.extractfile(member)
                assert source is not None
                handle = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(handle, "wb") as out:
                    shutil.copyfileobj(source, out, 1024 * 1024)
            else:
                continue  # a pipe or a device: a service makes its own
            failed += not _dress(target, member)
        while archive.fileobj.read(1024 * 1024):  # type: ignore[union-attr]
            pass  # to the very end: only there does gzip compare the checksum
        for folder, info in reversed(list(folders.items())):
            if info is not None:
                failed += not _dress(folder, info)
    if total and total.hexdigest() != checksum:
        raise other_file(file)
    return failed, tops


def other_file(file: Path) -> UserError:
    return UserError(
        f"{file} ist nicht die Datei, die `arr backup` geschrieben hat: die Prüfsumme stimmt "
        "nicht. Beim Kopieren beschädigt, oder jemand hat sie verändert. Noch einmal vom alten "
        "Server holen."
    )


def _dress(path: Path, info: tarfile.TarInfo) -> bool:
    """Owner, rights and time, as they were. False if the owner could not be set."""
    good = True
    if os.geteuid() == 0:
        try:
            os.chown(path, info.uid, info.gid, follow_symlinks=False)
        except OSError:
            good = False
    if not info.issym():
        os.chmod(path, info.mode & (0o3777 if info.isdir() else 0o777))
        os.utime(path, (info.mtime, info.mtime))
    return good


def is_ours(name: str) -> bool:
    """In a folder that gets a new content: what does not count as something that was there."""
    mine = (STAGE, gate.FOLDER, "lost+found")
    return name in mine or name.startswith(KEPT) or bool(ARCHIVE.match(name))


class Exchange:
    """A folder gets a new content: made ready in ``stage``, then moved into place at once.

    ``replace``: what is there now goes into ``kept`` (else a name that is taken is an error).
    ``apart``: a name in the folder that is none of its business (``config/`` on a drive of its
    own)."""

    def __init__(self, folder: Path, stamp: str, replace: bool, apart: str = "") -> None:
        self.folder = folder
        self.stage = folder / STAGE
        self.kept = folder / (KEPT + stamp)
        self.replace = replace
        self.apart = apart
        self.rights: Optional[files.Rights] = None
        """What the folder has in the end: what it had before, or if it is new what the caller
        says."""
        self._made: List[Path] = []
        self._moved: List[Tuple[Path, Path]] = []

    def open(self) -> None:
        """Make the folder, if there is none, and an empty stage in it."""
        try:
            self._made = files.make_folder(self.folder)
            before = files.take(self.folder)
            self.rights = None if self.new else before
            files.remove_folder(self.stage)  # from a run that was cut off
            os.mkdir(self.stage, 0o700)
        except OSError as error:
            raise UserError(f"In {self.folder} lässt sich nichts anlegen: {error}") from None

    @property
    def new(self) -> bool:
        """There was no such folder before."""
        return bool(self._made)

    @property
    def moved(self) -> bool:
        """Something of the new content is in place."""
        return bool(self._moved)

    def _stays(self, name: str) -> bool:
        return name == self.apart or is_ours(name)

    def swap(self) -> None:
        """Move the new content into place. If something is in the way, everything is as before."""
        try:
            here = [name for name in os.listdir(self.folder) if not self._stays(name)]
            if self.replace and here:
                os.mkdir(self.kept, 0o700)
                for name in here:
                    self._move(self.folder / name, self.kept / name)
            for name in os.listdir(self.stage):
                if name == self.apart:
                    continue
                if name in here and not self.replace:
                    self._clear(self.folder / name)
                self._move(self.stage / name, self.folder / name)
        except OSError as error:
            self.undo()
            raise UserError(
                f"{self.folder} ließ sich nicht austauschen: {error}. Ist ein Ordner darin ein "
                "eigenes Laufwerk?"
            ) from None
        except UserError:
            self.undo()
            raise

    @staticmethod
    def _clear(path: Path) -> None:
        """An empty folder may give way, nothing else."""
        try:
            path.rmdir()
        except OSError:
            raise UserError(
                f"{path} gibt es schon, und eingerichtet ist arr dort nicht. Umbenennen oder mit "
                "--home einen anderen Ordner nennen."
            ) from None

    def _move(self, old: Path, new: Path) -> None:
        os.rename(old, new)
        self._moved.append((old, new))

    def undo(self) -> None:
        """Everything back to where it was before ``swap``."""
        while self._moved:
            old, new = self._moved[-1]
            os.rename(new, old)
            self._moved.pop()
        with contextlib.suppress(OSError):
            self.kept.rmdir()

    def keep_archives(self, services: str) -> None:
        """Backups lay in the folder that was put aside, maybe the one just unpacked: they go back
        to their place, so that nobody deletes them with the rest. Not looked at is ``services``,
        the folder with the settings of the services."""
        for where, folders, names in os.walk(self.kept):
            relative = Path(where).relative_to(self.kept)
            if relative == Path("."):
                folders[:] = [f for f in folders if f != services]
            for name in names:
                target = self.folder / relative / name
                if ARCHIVE.match(name) and not target.exists():
                    with contextlib.suppress(OSError):
                        files.make_folder(target.parent)
                        os.rename(Path(where) / name, target)

    def close(self) -> None:
        """Clear up: the stage, and a folder that was made for nothing."""
        with contextlib.suppress(OSError):
            files.remove_folder(self.stage)
        if self._made and not self._moved:
            for folder in reversed(self._made):
                with contextlib.suppress(OSError):
                    folder.rmdir()
        elif self.rights and os.geteuid() == 0:
            with contextlib.suppress(OSError):
                files.give_back(self.folder, self.rights)


# --- the new server is another one ---------------------------------------------------------------

_TEXTS = (".xml", ".json", ".yaml", ".yml", ".ini", ".conf", ".cfg", ".toml", ".env")
_NOT_SETTINGS = ("log", "logs", "cache", "metadata", "backup", "backups")


def address_pattern(addresses: List[str]) -> Pattern[bytes]:
    """Finds these addresses, and not 192.168.1.2 in 192.168.1.20."""
    parts = []
    for address in addresses:
        before, after = (
            (r"(?<![0-9a-fA-F:])", r"(?![0-9a-fA-F:])")
            if ":" in address
            else (r"(?<![0-9.])", r"(?![0-9]|\.[0-9])")
        )
        parts.append(before + re.escape(address) + after)
    return re.compile("|".join(parts).encode())


def mentions(root: Path, addresses: List[str]) -> List[str]:
    """The settings below ``root`` (as ``service/file``) in which an address of the old server
    stands. Only small text files: a database keeps old addresses in its history too."""
    if not addresses:
        return []
    pattern = address_pattern(addresses)
    found = []
    for where, folders, names in os.walk(root):
        folders[:] = sorted(f for f in folders if f.lower() not in _NOT_SETTINGS)
        if len(Path(where).relative_to(root).parts) >= files.DEEPEST:
            folders[:] = []
        for name in sorted(names):
            path = Path(where) / name
            if not name.lower().endswith(_TEXTS) or path.is_symlink():
                continue
            with contextlib.suppress(OSError):
                if path.stat().st_size <= 2 * 1024 * 1024 and pattern.search(path.read_bytes()):
                    found.append(str(path.relative_to(root)))
    return found


def exchange_addresses(value: str, old: List[str], new: str) -> str:
    """A list with commas (``MOUSEHOLE_ALLOWED_HOSTS``) with the address of the new server where
    one of the old server stood."""
    parts = [new if part.strip() in old else part.strip() for part in value.split(",")]
    return ",".join(dict.fromkeys(part for part in parts if part))
