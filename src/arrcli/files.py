"""Folders and files that root makes where others may write.

The media folder and the settings of the services belong to the user the services run as. Whoever
may write there could put a link in the place of a folder just while root works on it, and root
would then give away or overwrite something else. So root goes through folders it has opened, one
after the other, and follows a link only if that link belongs to root."""

from __future__ import annotations

import contextlib
import errno
import os
import secrets
import stat
import subprocess
from pathlib import Path
from typing import Iterator, List, Optional, Tuple

Owner = Tuple[int, int]
"""User and group."""

MAX_STEPS = 200
"""More than any real path takes: links that lead in a circle."""

DEEPEST = 100
"""Folders in one another. No service makes that many, and Python and other programs give up at
some point: what lies deeper is not looked at."""


def open_folder(path: Path) -> int:
    """The folder, opened, for the ``dir_fd`` of other calls; the caller closes it."""
    if os.geteuid() != 0:
        return os.open(path, os.O_PATH | os.O_DIRECTORY)
    opened = [os.open("/", os.O_PATH | os.O_DIRECTORY)]
    here = opened[0]
    todo = list(reversed(path.absolute().parts[1:]))
    try:
        while todo:
            name = todo.pop()
            step = os.open(name, os.O_PATH | os.O_NOFOLLOW, dir_fd=here)
            opened.append(step)
            info = os.fstat(step)
            if stat.S_ISDIR(info.st_mode):
                here = step
                continue
            if not stat.S_ISLNK(info.st_mode):
                raise NotADirectoryError(errno.ENOTDIR, os.strerror(errno.ENOTDIR), str(path))
            if info.st_uid != 0:
                raise PermissionError(
                    f"„{name}“ ist ein Link und gehört nicht root. Ist er so gewollt, ihn root "
                    "geben: `sudo chown -h root:root` mit seinem Pfad"
                )
            if len(opened) > MAX_STEPS:
                raise OSError(errno.ELOOP, os.strerror(errno.ELOOP), str(path))
            target = os.readlink("", dir_fd=step)
            todo += reversed([part for part in target.split("/") if part not in ("", ".")])
            if target.startswith("/"):
                here = opened[0]
        return os.dup(here)
    finally:
        for handle in opened:
            os.close(handle)


def make_folder(path: Path, owner: Optional[Owner] = None, above: bool = True) -> List[Path]:
    """``mkdir -p``; returns exactly the folders that did not exist before, parents first. They go
    to ``owner``. With ``above`` False only ``path`` itself does: what had to be made above it
    stays with whoever runs this."""
    if path.is_dir():
        return []
    missing: List[Path] = []
    node = path
    while not node.exists():
        missing.insert(0, node)
        node = node.parent
    here = open_folder(node)
    try:
        for folder in missing:
            os.mkdir(folder.name, 0o775, dir_fd=here)
            step = os.open(folder.name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=here)
            os.close(here)
            here = step
            if owner and (above or folder == path):
                _give(here, owner)
    finally:
        os.close(here)
    return missing


def _give(folder: int, owner: Owner) -> None:
    """Hand over a folder that was just made (so it is empty). A NAS may not let that happen: it
    stays as it is then, and the caller has to look."""
    if _owner(folder) != owner and not os.listdir(folder):
        with contextlib.suppress(OSError):
            os.fchown(folder, *owner)


def _open_itself(path: Path) -> int:
    """The folder with that name, not one that a link in its place leads to."""
    above = open_folder(path.parent)
    try:
        return os.open(path.name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=above)
    finally:
        os.close(above)


def _owner(folder: int) -> Owner:
    info = os.fstat(folder)
    return info.st_uid, info.st_gid


def _others_in(folder: int, owner: Owner) -> bool:
    """Is something right in the folder that belongs to another user?"""
    with os.scandir(folder) as entries:
        return any(e.stat(follow_symlinks=False).st_uid != owner[0] for e in entries)


def wrong_owner(path: Path, owner: Owner, was_root: bool = False) -> bool:
    """Does the folder belong to somebody else, and may root change that? (A NAS may not let it.
    Then there is nothing to do here.) With ``was_root`` something right in it counts too: a
    service that ran as root before left its files to root, in a folder that is not root's."""
    try:
        folder = _open_itself(path)
    except OSError:
        return False
    try:
        before = _owner(folder)
        if before == owner:
            return was_root and _others_in(folder, owner)
        os.fchown(folder, *owner)
        changed = _owner(folder) == owner
        os.fchown(folder, *before)
        return changed
    except OSError:
        return False
    finally:
        os.close(folder)


def hand_over(path: Path, owner: Owner, was_root: bool = False) -> None:
    """Give a folder and what is in it to ``owner``: everything that belongs to the user the
    folder belongs to; with ``was_root`` what belongs to root too, but no file that has a second
    name somewhere else. The folder itself comes last, so that a run that was cut off starts over
    the next time."""
    folder = _open_itself(path)
    try:
        old, _group = _owner(folder)
        for where, folders, names, here in os.fwalk(".", dir_fd=folder):
            if where.count("/") >= DEEPEST:
                folders[:] = []
            for name in folders + names:
                with contextlib.suppress(OSError):
                    info = os.stat(name, dir_fd=here, follow_symlinks=False)
                    roots = was_root and info.st_uid == 0
                    if roots and not stat.S_ISDIR(info.st_mode) and info.st_nlink > 1:
                        continue
                    if info.st_uid == old or roots:
                        os.chown(name, *owner, dir_fd=here, follow_symlinks=False)
        os.fchown(folder, *owner)
    finally:
        os.close(folder)


Rights = Tuple[int, int, int]
"""User, group and mode."""


def take(path: Path) -> Optional[Rights]:
    """Root makes a folder its own: nobody else can put something into it or take something out
    until ``give_back``. Returns whose it was (``None`` without root)."""
    if os.geteuid() != 0:
        return None
    with _root_folder(path) as folder:
        info = os.fstat(folder)
        if info.st_uid != 0 or info.st_mode & 0o022:
            os.fchown(folder, 0, 0)
            os.fchmod(folder, 0o755)
        return info.st_uid, info.st_gid, stat.S_IMODE(info.st_mode)


def give_back(path: Path, rights: Rights) -> None:
    with _root_folder(path) as folder:
        os.fchown(folder, rights[0], rights[1])
        os.fchmod(folder, rights[2])


@contextlib.contextmanager
def _root_folder(path: Path) -> Iterator[int]:
    way = open_folder(path)
    try:
        folder = os.open(".", os.O_RDONLY | os.O_DIRECTORY, dir_fd=way)
    finally:
        os.close(way)
    try:
        yield folder
    finally:
        os.close(folder)


def replace(path: Path, data: bytes, mode: int = 0o644, owner: Optional[Owner] = None) -> None:
    """Write a file as a whole: a new one takes the place of what has that name now. A link there
    is replaced too, not followed. ``owner``: whose it is then (only root can say)."""
    folder = open_folder(path.parent)
    name = f".{path.name}.{secrets.token_hex(4)}"
    try:
        handle = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode, dir_fd=folder)
        try:
            with os.fdopen(handle, "wb") as out:
                os.fchmod(out.fileno(), mode)  # whatever the umask of who runs this
                if owner:
                    os.fchown(out.fileno(), *owner)
                out.write(data)
            os.replace(name, path.name, src_dir_fd=folder, dst_dir_fd=folder)
        except BaseException:
            os.unlink(name, dir_fd=folder)
            raise
    finally:
        os.close(folder)


def read(path: Path, limit: int) -> Optional[bytes]:
    """The content of a file that the services may change: a link in its place, a pipe or more than
    ``limit`` bytes are an ``OSError``. ``None``: there is no such file."""
    try:
        folder = open_folder(path.parent)
    except FileNotFoundError:
        return None
    try:
        handle = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder)
    except FileNotFoundError:
        return None
    finally:
        os.close(folder)
    with os.fdopen(handle, "rb") as source:
        if not stat.S_ISREG(os.fstat(handle).st_mode):
            raise OSError(errno.EINVAL, "keine gewöhnliche Datei", str(path))
        data = source.read(limit + 1)
    if len(data) > limit:
        raise OSError(errno.EFBIG, os.strerror(errno.EFBIG), str(path))
    return data


def _handle(folder: int) -> str:
    """A folder that is open, as a path for another program (which needs ``pass_fds``)."""
    return f"/proc/self/fd/{folder}"


def copy_folder(source: Path, target: Path) -> None:
    """Copy a folder with its owners, rights, times and links as they are. ``target`` is made here
    and must not exist. Raises ``OSError``; what was copied until then stays."""
    inside = _open_itself(source)
    try:
        above = open_folder(target.parent)
        try:
            os.mkdir(target.name, 0o700, dir_fd=above)
        finally:
            os.close(above)
        made = _open_itself(target)
        try:
            done = subprocess.run(
                ["cp", "-a", f"{_handle(inside)}/.", f"{_handle(made)}/."],
                pass_fds=(inside, made), capture_output=True, text=True, check=False,
            )  # fmt: skip
        finally:
            os.close(made)
    finally:
        os.close(inside)
    if done.returncode != 0:
        lines = (done.stderr or "").strip().splitlines()
        raise OSError(lines[-1] if lines else f"cp Code {done.returncode}")


def remove_folder(path: Path) -> None:
    """Delete a folder with all that is in it, if it is there. A link with that name goes too, not
    what it leads to."""
    above = open_folder(path.parent)
    try:
        remove_in(above, path.name)
    finally:
        os.close(above)


def remove_in(folder: int, name: str) -> None:
    """The same for something in a folder that is open. ``rm`` and not Python: older versions of
    that give up on many folders in one another."""
    done = subprocess.run(
        ["rm", "-rf", "--", f"{_handle(folder)}/{name}"],
        pass_fds=(folder,), capture_output=True, text=True, check=False,
    )  # fmt: skip
    if done.returncode != 0:
        lines = (done.stderr or "").strip().splitlines()
        raise OSError(lines[-1] if lines else f"rm Code {done.returncode}")


def move(old: Path, new: Path) -> None:
    """Rename a folder within the folder it is in. Links on the way are not followed."""
    above = open_folder(old.parent)
    try:
        os.rename(old.name, new.name, src_dir_fd=above, dst_dir_fd=above)
    finally:
        os.close(above)


def size_of(path: Path) -> int:
    """How much room a folder takes, in bytes."""
    total = 0
    for where, folders, names in os.walk(path):
        if len(Path(where).relative_to(path).parts) >= DEEPEST:
            folders[:] = []
        for name in names:
            with contextlib.suppress(OSError):
                total += os.lstat(os.path.join(where, name)).st_blocks * 512
    return total


def is_hollow(info: os.stat_result) -> bool:
    """A file that says it is huge and takes next to no room. To copy or pack it would take for
    ever, and fill the drive."""
    return info.st_size > 10 * 1000**3 and info.st_blocks * 512 < info.st_size // 100
