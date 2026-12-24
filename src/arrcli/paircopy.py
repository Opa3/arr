"""The copies of the settings that the active server of a pair puts on the NAS every few minutes.

A copy is an ``Index``: every folder and file with its rights, and of which pieces it consists. A
piece is up to 1 MB of a file and goes by its SHA-256. A new copy brings only the pieces that no
copy has yet, together in a ``pack``. So the pictures of Jellyfin travel once, and of a database of
100 MB only what changed.

- Databases (SQLite) are copied with SQLite's own means while the services write to them.
- Packs and indexes are encrypted and signed (``pair.Seal``): they lie where others can write.
- ``known.json`` says which file (by size and times) had which content, so that nothing is read
  again that did not change.

``write`` makes a copy, ``bring_in`` turns the folders of this server into what a copy says. It
changes only what differs, can be cut off at any time and done again, and what it takes away can be
kept. No questions and no docker in here.
"""

from __future__ import annotations

import contextlib
import errno
import hashlib
import json
import os
import re
import secrets
import shutil
import stat
import subprocess
import time
import zlib
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import IO, Any, Callable, Dict, Iterable, Iterator, List, Optional, Set, Tuple

from arrcli import __version__, files
from arrcli.pair import LEASE, Box, BoxError, Local, Seal
from arrcli.snapshot import (
    BESIDE,
    CONFIG,
    HOME,
    Found,
    Notes,
    belongs_to_a_database,
    opened,
    signature,
    signs,
    walk,
)
from arrcli.ui import UserError

FORMAT = 1
PIECE = 1024 * 1024
PACK = 128 * 1024 * 1024
"""A pack is closed once it has this many bytes."""
SMALL = 16 * 1024 * 1024
MANY = 40
"""With more packs than this the small ones are put together."""

INDEX = re.compile(r"index-(\d{6,9})-(\d{6,9})")
STORED = re.compile(r"(?:new-)?(?:index|pack)-(\d{6,9})-[0-9a-f-]+")

# --- an index ------------------------------------------------------------------------------------


@dataclass
class Index:
    name: str = ""
    """``index-<term>-<number>``: the highest one is the newest."""
    format: int = FORMAT
    arr: str = __version__
    server: str = ""
    """The name of the server it comes from."""
    made: float = 0
    """When (seconds since 1970, by the clock of that server)."""
    settled: bool = False
    """The services were stopped: nothing can be missing."""
    about: Dict[str, Any] = field(default_factory=dict)
    """What the other server has to know besides the files (see ``pairjobs.about``)."""
    files: Dict[str, List[Any]] = field(default_factory=dict)
    """``["d", mode, uid, gid]``, ``["l", target, uid, gid]`` or
    ``["f", mode, uid, gid, mtime, size, [pieces]]``"""
    pieces: Dict[str, Tuple[str, int, int]] = field(default_factory=dict)
    """Where a piece is: the pack, from where, how long."""
    packs: Dict[str, Tuple[int, str]] = field(default_factory=dict)
    """Size and signature."""

    def text(self) -> bytes:
        return zlib.compress(json.dumps(asdict(self)).encode("ascii"), 1)

    @classmethod
    def from_text(cls, data: bytes) -> Index:
        raw = json.loads(zlib.decompress(data))
        if raw.get("format", 0) > FORMAT:
            raise UserError(
                f"Die Kopie ist von einem neueren arr ({raw.get('arr')}): hier `arr self-update`."
            )
        return cls(**{k: v for k, v in raw.items() if k in cls.__dataclass_fields__})


def number(name: str) -> Tuple[int, int]:
    found = INDEX.fullmatch(name)
    return (int(found.group(1)), int(found.group(2))) if found else (0, 0)


def newest(names: Iterable[str]) -> List[str]:
    """The indexes among these names, the newest one first."""
    return sorted((n for n in names if INDEX.fullmatch(n)), key=number, reverse=True)


class Shelf:
    """What this server remembers of the copies, in its folder ``.arr-pair``."""

    def __init__(self, local: Local) -> None:
        self.local = local

    def index(self) -> Index:
        """The last one that was written or brought in here; an empty one if there is none."""
        try:
            return Index.from_text((self.local.folder / "index.z").read_bytes())
        except (OSError, ValueError, zlib.error):
            return Index()

    def save(self, index: Index, known: Dict[str, List[Any]]) -> None:
        self._write("index.z", index.text())
        self._write("known.z", zlib.compress(json.dumps(known).encode("ascii"), 1))

    def known(self) -> Dict[str, List[Any]]:
        """``path: [signature, pieces, size]``"""
        try:
            return dict(json.loads(zlib.decompress((self.local.folder / "known.z").read_bytes())))
        except (OSError, ValueError, zlib.error):
            return {}

    def _write(self, name: str, data: bytes) -> None:
        temporary = self.local.folder / (name + ".new")
        temporary.unlink(missing_ok=True)
        with os.fdopen(
            os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb"
        ) as out:
            out.write(data)
        os.replace(temporary, self.local.folder / name)

    @contextlib.contextmanager
    def spool(self) -> Iterator[Path]:
        """A folder for what is on its way. What a run left behind that was cut off goes first."""
        folder = self.local.folder / "spool"
        shutil.rmtree(folder, ignore_errors=True)
        folder.mkdir(mode=0o700)
        try:
            yield folder
        finally:
            shutil.rmtree(folder, ignore_errors=True)


# --- packs ---------------------------------------------------------------------------------------


def _wrap(data: bytes) -> bytes:
    packed = zlib.compress(data, 1)
    return b"z" + packed if len(packed) < len(data) else b"r" + data


def _unwrap(blob: bytes) -> bytes:
    return zlib.decompress(blob[1:]) if blob[:1] == b"z" else blob[1:]


class Packer:
    """Puts new pieces into packs and the packs on the NAS."""

    def __init__(self, box: Box, seal: Seal, spool: Path, term: int) -> None:
        self.box, self.seal, self.spool, self.term = box, seal, spool, term
        self.pieces: Dict[str, Tuple[str, int, int]] = {}
        self.packs: Dict[str, Tuple[int, str]] = {}
        self._name = ""
        self._offset = 0
        self._process: Optional[subprocess.Popen] = None

    def add(self, sha: str, blob: bytes) -> None:
        if sha in self.pieces:
            return
        if self._process is None:
            self._name = f"pack-{self.term:06d}-{secrets.token_hex(8)}"
            self._offset = 0
            with open(self.spool / self._name, "wb") as target:
                self._process = self.seal.cipher("-e", subprocess.PIPE, target)
        assert self._process.stdin is not None
        self._process.stdin.write(blob)
        self.pieces[sha] = (self._name, self._offset, len(blob))
        self._offset += len(blob)
        if self._offset >= PACK:
            self.finish()

    def finish(self) -> None:
        """Send the pack that is open."""
        if self._process is None:
            return
        _done(self._process)
        self._process = None
        file = self.spool / self._name
        size = file.stat().st_size
        with open(file, "rb") as source:
            digest = _digest(self.seal, self._name, source)
            source.seek(0)
            self.box.put(self._name, source, size)
        self.packs[self._name] = (size, digest)
        file.unlink()

    def drop(self) -> None:
        """After an error: do not leave openssl waiting."""
        if self._process is not None:
            self._process.kill()
            self._process.communicate()


def _done(process: subprocess.Popen) -> None:
    _out, error = process.communicate()
    if process.returncode != 0:
        raise UserError(f"openssl: {error.decode('utf-8', 'replace').strip()}")


def _digest(seal: Seal, name: str, source: IO[bytes]) -> str:
    digest = seal.digest(name)
    for part in iter(lambda: source.read(PIECE), b""):
        digest.update(part)
    return digest.hexdigest()


class Damaged(UserError):
    """A pack on the NAS is not what was put there. Only the server that made it can do it again:
    it sees from the names what is missing, so the damaged one has to go (``drop_damaged``)."""

    def __init__(self, pack: str) -> None:
        super().__init__("Ein Teil der Kopie auf dem NAS ist beschädigt.")
        self.pack = pack


def drop_damaged(box: Box, error: UserError) -> None:
    if isinstance(error, Damaged):
        with contextlib.suppress(BoxError):
            box.exchange(delete=[error.pack])


def fetch(box: Box, seal: Seal, index: Index, name: str, spool: Path) -> Path:
    """A pack from the NAS, checked and readable, in ``spool``."""
    size, signature = index.packs[name]
    hidden, plain = spool / (name + ".hidden"), spool / name
    try:
        with open(hidden, "w+b") as file:
            box.get(name, file, size)
            file.seek(0)
            if _digest(seal, name, file) != signature:
                raise Damaged(name)
            file.seek(0)
            with open(plain, "wb") as target:
                _done(seal.cipher("-d", file, target))
    finally:
        hidden.unlink(missing_ok=True)
    return plain


# --- making a copy -------------------------------------------------------------------------------


@dataclass
class Report:
    index: Index
    changed: int = 0
    """Files that were copied (or brought in)."""
    sent: int = 0
    """Bytes that went to (or came from) the NAS."""
    seconds: float = 0
    notes: Notes = field(default_factory=list)
    """What did not go as it should, without stopping the rest."""


def write(
    places: Dict[str, Path], local: Local, box: Box, seal: Seal, term: int, index: Index
) -> Report:
    """Make a copy on the NAS. ``index`` comes with what the caller knows (``server``, ``about``,
    ``settled``) and gets its name and its files here."""
    started = time.monotonic()
    shelf = Shelf(local)
    before, known = shelf.index(), shelf.known()
    answer = box.exchange(read=[LEASE], list=True)
    listing: Dict[str, int] = answer["list"]
    lease = seal.read(LEASE, answer["read"][LEASE]) or {}
    # Not by the names on the NAS: anybody can make up a high one.
    last = max(number(before.name), number(lease.get("copy", "")))
    if max(last[0], lease.get("term", 0)) > term:
        raise UserError("Der andere Server hat inzwischen übernommen.")
    index.name = f"index-{term:06d}-{last[1] + 1:06d}"
    index.made = time.time()
    packs = {n: v for n, v in before.packs.items() if listing.get(n) == v[0]}
    pieces = {sha: at for sha, at in before.pieces.items() if at[0] in packs}
    report = Report(index)
    now_known: Dict[str, List[Any]] = {}
    with shelf.spool() as spool:
        packer = Packer(box, seal, spool, term)
        try:
            for found in walk(places, report.notes):
                _take_in(found, places, index, before, known, now_known, pieces, packer, report)
            _put_together(index, packs, pieces, packer, before)
            packer.finish()
        except Damaged as error:
            drop_damaged(box, error)
            raise
        finally:
            packer.drop()
    index.pieces = {
        sha: packer.pieces.get(sha) or pieces[sha]
        for entry in index.files.values() if entry[0] == "f" for sha in entry[6]
    }  # fmt: skip
    packs.update(packer.packs)
    index.packs = {name: packs[name] for name in {at[0] for at in index.pieces.values()}}
    data = seal.close(index.name, index.text())
    box.exchange(timeout=120, write={index.name: data})
    shelf.save(index, now_known)
    _tidy(box, listing, term, [index, before])
    report.sent = len(data) + sum(size for size, _ in packer.packs.values())
    report.seconds = time.monotonic() - started
    return report


def _take_in(
    found: Found, places: Dict[str, Path], index: Index, before: Index,
    known: Dict[str, List[Any]], now_known: Dict[str, List[Any]],
    pieces: Dict[str, Tuple[str, int, int]], packer: Packer, report: Report,
) -> None:  # fmt: skip
    """One entry of the index, and its content if no copy has it yet."""
    info, path = found.info, found.path
    rights = [stat.S_IMODE(info.st_mode), info.st_uid, info.st_gid]
    if stat.S_ISDIR(info.st_mode):
        index.files[path] = ["d", *rights]
        return
    if stat.S_ISLNK(info.st_mode):
        with contextlib.suppress(FileNotFoundError):
            target = os.readlink(found.name, dir_fd=found.folder)
            index.files[path] = ["l", target, *rights[1:]]
        return
    if not stat.S_ISREG(info.st_mode):
        return  # a pipe or a socket: a service makes its own
    if belongs_to_a_database(path, places):
        return
    now = signature(found)
    old = known.get(path)
    if old and old[0] == now and all(sha in pieces or sha in packer.pieces for sha in old[1]):
        parts, size = old[1], old[2]
    else:
        try:
            parts, size = _read_in(found, places, pieces, packer)
            report.changed += 1
        except FileNotFoundError:
            return
        except UserError as error:
            report.notes.append((path, str(error)))
            entry = before.files.get(path)
            if entry and entry[0] == "f" and all(sha in pieces for sha in entry[6]):
                index.files[path] = entry  # better the one from before than one half written
            return
    index.files[path] = ["f", *rights, info.st_mtime_ns, size, parts]
    now_known[path] = [now, parts, size]


def _read_in(
    found: Found, places: Dict[str, Path], pieces: Dict[str, Tuple[str, int, int]], packer: Packer
) -> Tuple[List[str], int]:
    """The pieces of a file, new ones into the packer."""
    with opened(found, places) as source:
        for _ in range(3):  # until nobody writes to it meanwhile
            source.seek(0)
            before = signs(os.fstat(source.fileno()))
            result = _cut(source, pieces, packer)
            if signs(os.fstat(source.fileno())) == before:
                break
        return result


def _cut(
    source: IO[bytes], pieces: Dict[str, Tuple[str, int, int]], packer: Packer
) -> Tuple[List[str], int]:
    parts, size = [], 0
    for data in iter(lambda: source.read(PIECE), b""):
        sha = hashlib.sha256(data).hexdigest()
        if sha not in pieces:
            packer.add(sha, _wrap(data))
        parts.append(sha)
        size += len(data)
    return parts, size


def _put_together(
    index: Index, packs: Dict[str, Tuple[int, str]], pieces: Dict[str, Tuple[str, int, int]],
    packer: Packer, before: Index,
) -> None:  # fmt: skip
    """Packs in which most is no longer needed: move the rest of them into the new pack, so that
    the old one can go. Also, when there are very many, the small ones."""
    used = {sha for entry in index.files.values() if entry[0] == "f" for sha in entry[6]}
    live: Dict[str, List[str]] = {name: [] for name in packs}
    for sha in used:
        if sha in pieces and sha not in packer.pieces:
            live[pieces[sha][0]].append(sha)
    alive = {name: sum(pieces[sha][2] for sha in shas) for name, shas in live.items()}
    still = [name for name, shas in live.items() if shas]
    thin = [name for name in still if alive[name] < packs[name][0] / 2]
    dead = sum(packs[name][0] - alive[name] for name in still)
    if len(still) > MANY:
        chosen = [n for n in still if n in thin or packs[n][0] < SMALL]
    elif dead > max(4 * SMALL, sum(alive.values()) / 2):
        chosen = thin
    else:
        return
    for name in chosen:
        plain = fetch(packer.box, packer.seal, before, name, packer.spool)
        with open(plain, "rb") as source:
            for sha in live[name]:
                _pack, offset, length = pieces.pop(sha)
                source.seek(offset)
                packer.add(sha, source.read(length))
        plain.unlink()


def _tidy(box: Box, listing: Dict[str, int], term: int, indexes: List[Index]) -> None:
    """Delete what neither this copy nor the one before needs. (The other server may just be
    reading that one.) Nothing from a later term: that would be the other server's."""
    keep: Set[str] = {index.name for index in indexes}
    for index in indexes:
        keep |= set(index.packs)
    gone = []
    for name in listing:
        found = STORED.fullmatch(name)
        if found and int(found.group(1)) <= term and name not in keep:
            gone.append(name)
    if gone or any(name.startswith("new-") for name in listing):
        box.exchange(timeout=120, delete=gone, sweep=True)


# --- bringing a copy in --------------------------------------------------------------------------


def load(box: Box, seal: Seal, name: str) -> Index:
    return Index.from_text(seal.open(name, box.read(name)))


def bring_in(
    index: Index, places: Dict[str, Path], local: Local, box: Box, seal: Seal,
    aside: Optional[Path] = None, begin: Callable[[], None] = lambda: None,
) -> Report:  # fmt: skip
    """Make the folders of this server what ``index`` says. The services must not run. ``aside``:
    what is replaced or removed goes there instead of being lost. ``begin`` is called when all is
    at hand, right before the first change."""
    started = time.monotonic()
    shelf = Shelf(local)
    if number(index.name) < number(shelf.index().name):
        raise UserError("Auf diesem Server ist schon eine neuere Kopie.")
    for path in index.files:
        _check(path)
    for place in places.values():
        files.make_folder(place)
    if aside:
        aside.mkdir(mode=0o700, exist_ok=True)
    known = shelf.known()
    here = {found.path: (found.info, signature(found)) for found in walk(places, [])}
    tree = Tree(places, aside)
    report = Report(index)
    todo = [
        path for path, entry in index.files.items()
        if entry[0] == "f" and not _same(entry, here.get(path), known.get(path))
    ]  # fmt: skip
    with shelf.spool() as spool:
        at_hand = {path: _pieces_here(tree, path, index, here) for path in todo}
        missing = {sha for path in todo for sha in index.files[path][6] if sha not in at_hand[path]}
        packs = sorted({index.pieces[sha][0] for sha in missing})
        report.sent = sum(index.packs[name][0] for name in packs)
        _room(places, 2 * report.sent + sum(index.files[path][5] for path in todo))
        plain = {name: fetch(box, seal, index, name, spool) for name in packs}
        begin()
        _clear(index, tree, here, set(todo))
        _folders_and_links(index, tree, here)
        for path in todo:
            tree.put(path, index.files[path], _content(index, path, plain, at_hand[path], tree))
        report.changed = len(todo)
    tree.dress(index)
    os.sync()
    everything = walk(places, [])
    now = {f.path: signature(f) for f in everything if index.files.get(f.path, "?")[0] == "f"}
    shelf.save(index, {p: [now[p], index.files[p][6], index.files[p][5]] for p in now})
    report.seconds = time.monotonic() - started
    return report


def owner_of(path: str) -> str:
    """The service that a file of a copy belongs to. (Its name may tell too much.)"""
    top, *parts = path.split("/")
    return parts[0] if top == CONFIG and parts else "arr"


def _check(path: str) -> None:
    top, *rest = path.split("/")
    if top not in (HOME, CONFIG) or any(part in ("", ".", "..") for part in rest) or "\0" in path:
        raise UserError("In der Kopie steht ein Pfad, den arr nicht anlegt.")


def _same(entry: List[Any], here: Any, known: Optional[List[Any]]) -> bool:
    return bool(here and known and known[0] == here[1] and known[1] == entry[6])


def _room(places: Dict[str, Path], size: int) -> None:
    free = min(shutil.disk_usage(place).free for place in places.values())
    if size > free:
        raise UserError(
            f"Zu wenig Platz für die Kopie: nötig sind {size // 1000**2} MB, frei sind "
            f"{free // 1000**2} MB."
        )


def _pieces_here(tree: Tree, path: str, index: Index, here: Dict[str, Any]) -> Dict[str, int]:
    """Pieces that the file has already, and where."""
    if path not in here or not stat.S_ISREG(here[path][0].st_mode):
        return {}
    wanted_pieces, found = set(index.files[path][6]), {}
    with contextlib.suppress(OSError), tree.read(path) as source:
        for place, data in enumerate(iter(lambda: source.read(PIECE), b"")):
            sha = hashlib.sha256(data).hexdigest()
            if sha in wanted_pieces:
                found[sha] = place * PIECE
    return found


def _content(
    index: Index, path: str, plain: Dict[str, Path], at_hand: Dict[str, int], tree: Tree
) -> Iterator[bytes]:
    opened: Dict[str, IO[bytes]] = {}
    with contextlib.ExitStack() as stack:
        old = stack.enter_context(tree.read(path)) if at_hand else None
        for sha in index.files[path][6]:
            if old and sha in at_hand:
                old.seek(at_hand[sha])
                data = old.read(PIECE)
            else:
                pack, offset, length = index.pieces[sha]
                if pack not in opened:
                    opened[pack] = stack.enter_context(open(plain[pack], "rb"))
                opened[pack].seek(offset)
                data = _unwrap(opened[pack].read(length))
            if hashlib.sha256(data).hexdigest() != sha:
                who = owner_of(path)
                raise UserError(f"Eine Datei von {who} stimmt nicht mit der Kopie überein.")
            yield data


def _folders_and_links(index: Index, tree: Tree, here: Dict[str, Any]) -> None:
    for path in sorted(index.files):
        entry = index.files[path]
        mode = here[path][0].st_mode if path in here else 0
        if entry[0] == "d" and not stat.S_ISDIR(mode) and "/" in path:
            tree.folder(path)
        elif entry[0] == "l":
            tree.link(path, entry)
        elif entry[0] == "f" and stat.S_ISDIR(mode):
            tree.remove(path)


def _clear(index: Index, tree: Tree, here: Dict[str, Any], replaced: Set[str]) -> None:
    """Remove what the copy does not have."""
    for path in sorted(set(here) - set(index.files), reverse=True):
        base = path.rsplit("-", 1)[0] if path.endswith(BESIDE) else ""
        if base in index.files and base not in replaced:
            continue  # belongs to a database that is as it should be
        if stat.S_ISDIR(here[path][0].st_mode):
            tree.remove_empty(path)
        else:
            tree.remove(path)


class Tree:
    """Changes the folders of a copy on this server. The settings belong to the user the services
    run as, and this is root: so it goes from folder to folder and follows no link."""

    def __init__(self, places: Dict[str, Path], aside: Optional[Path]) -> None:
        self.places, self.aside = places, aside

    @contextlib.contextmanager
    def above(self, path: str) -> Iterator[Tuple[int, str]]:
        """The folder that ``path`` is in, opened, and its name in there."""
        top, *parts = path.split("/")
        here = files.open_folder(self.places[top])
        try:
            for part in parts[:-1]:
                step = os.open(part, os.O_PATH | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=here)
                os.close(here)
                here = step
            yield here, parts[-1] if parts else "."
        finally:
            os.close(here)

    def read(self, path: str) -> IO[bytes]:
        with self.above(path) as (folder, name):
            flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
            return os.fdopen(os.open(name, flags, dir_fd=folder), "rb")

    def folder(self, path: str) -> None:
        """A new folder. It gets its owner and rights when everything is in it (``dress``)."""
        with self.above(path) as (folder, name):
            with contextlib.suppress(FileNotFoundError):
                if stat.S_ISDIR(os.stat(name, dir_fd=folder, follow_symlinks=False).st_mode):
                    return
            self._remove(folder, name, path)
            os.mkdir(name, 0o700, dir_fd=folder)

    def link(self, path: str, entry: List[Any]) -> None:
        with self.above(path) as (folder, name):
            with contextlib.suppress(OSError):
                if os.readlink(name, dir_fd=folder) == entry[1]:
                    return
            self._remove(folder, name, path)
            os.symlink(entry[1], name, dir_fd=folder)
            _own(name, entry[2], entry[3], folder)

    def put(self, path: str, entry: List[Any], content: Iterator[bytes]) -> None:
        """A file: written next to the old one, then in its place at once."""
        _kind, _mode, uid, gid, mtime, _size, _parts = entry
        with self.above(path) as (folder, name):
            temporary = f".arr-new-{secrets.token_hex(6)}"
            handle = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=folder)
            try:
                with os.fdopen(handle, "wb") as out:
                    for data in content:
                        out.write(data)
                    out.flush()
                    if os.geteuid() == 0:
                        os.fchown(out.fileno(), uid, gid)
                    os.fchmod(out.fileno(), _rights(entry))
                    os.utime(out.fileno(), ns=(mtime, mtime))
                for beside in BESIDE:  # of the old database: it would spoil the new one
                    self._remove(folder, name + beside, path + beside)
                if self.aside:
                    self._remove(folder, name, path)
                os.replace(temporary, name, src_dir_fd=folder, dst_dir_fd=folder)
            except BaseException:
                with contextlib.suppress(OSError):
                    os.unlink(temporary, dir_fd=folder)
                raise

    def remove(self, path: str) -> None:
        with self.above(path) as (folder, name):
            self._remove(folder, name, path)

    def remove_empty(self, path: str) -> None:
        """A folder may still have something in it that is not in a copy (its logs)."""
        with contextlib.suppress(OSError), self.above(path) as (folder, name):
            os.rmdir(name, dir_fd=folder)

    def _remove(self, folder: int, name: str, path: str) -> None:
        try:
            info = os.stat(name, dir_fd=folder, follow_symlinks=False)
        except FileNotFoundError:
            return
        if self.aside and self._keep(folder, name, self.aside, path, info):
            return
        if stat.S_ISDIR(info.st_mode):
            files.remove_in(folder, name)
        else:
            os.unlink(name, dir_fd=folder)

    @staticmethod
    def _keep(folder: int, name: str, aside: Path, path: str, info: os.stat_result) -> bool:
        """Put it to what is kept. False if it is still in its place (on another drive it is there
        twice then). What is kept may hold links of the services, and none is followed."""
        *parts, last = path.split("/")
        there = files.open_folder(aside)
        try:
            for part in parts:
                with contextlib.suppress(FileExistsError):
                    os.mkdir(part, 0o700, dir_fd=there)
                step = os.open(part, os.O_PATH | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=there)
                os.close(there)
                there = step
            with contextlib.suppress(FileNotFoundError):
                os.stat(last, dir_fd=there, follow_symlinks=False)
                # From a run that was cut off. That one took what was here before, and now there
                # is a file of the copy in its place.
                return False
            try:
                os.rename(name, last, src_dir_fd=folder, dst_dir_fd=there)
                return True
            except OSError as error:
                if error.errno != errno.EXDEV:
                    raise
            if stat.S_ISREG(info.st_mode) and not files.is_hollow(info):
                old = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder)
                with os.fdopen(old, "rb") as source:
                    new = os.open(last, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=there)
                    with os.fdopen(new, "wb") as out:
                        shutil.copyfileobj(source, out, PIECE)
        except NotADirectoryError:  # one run found a file here, one a folder
            pass
        finally:
            os.close(there)
        return False

    def dress(self, index: Index) -> None:
        """Owner and rights that differ, the innermost folders first."""
        for path in sorted(index.files, reverse=True):
            entry = index.files[path]
            if entry[0] == "l":
                continue
            with self.above(path) as (folder, name), contextlib.suppress(FileNotFoundError):
                handle = os.open(name, os.O_PATH | os.O_NOFOLLOW, dir_fd=folder)
                try:
                    _dress(handle, entry)
                finally:
                    os.close(handle)


def _rights(entry: List[Any]) -> int:
    """Without what lets a program run as somebody else: only a service could have set that."""
    return int(entry[1]) & (0o3777 if entry[0] == "d" else 0o777)


def _dress(handle: int, entry: List[Any]) -> None:
    info = os.fstat(handle)
    now = [stat.S_IMODE(info.st_mode), info.st_uid, info.st_gid]
    if now == [_rights(entry), *entry[2:4]] or stat.S_ISLNK(info.st_mode):
        return
    itself = f"/proc/self/fd/{handle}"  # not by its name: something else may have that by now
    if os.geteuid() == 0:
        os.chown(itself, entry[2], entry[3])
    os.chmod(itself, _rights(entry))


def _own(name: str, uid: int, gid: int, folder: int) -> None:
    if os.geteuid() == 0:
        os.chown(name, uid, gid, dir_fd=folder, follow_symlinks=False)
