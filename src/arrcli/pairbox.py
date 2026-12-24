"""What arr does in the folder that the two servers of a pair share (``.arr-pair`` on the NAS).

This file is a program of its own and imports nothing of arr: ``pair.Box`` hands its text to a fresh
Python (``python -I -c``) for every call. There are two reasons. A NAS that is gone can hold up
whoever asks it for minutes, and the watcher must not wait. And root is usually nobody on a NAS, so
this runs as the user the services run as.

    pairbox.py FOLDER exchange            a JSON request on stdin, the answer on stdout
    pairbox.py FOLDER put NAME            stdin becomes the file NAME, as a whole or not at all
    pairbox.py FOLDER get NAME MOST       the file on stdout, not more than so many bytes of it
    pairbox.py FOLDER make                make the folder
    pairbox.py FOLDER drop                remove the folder with what arr put in it
    pairbox.py FOLDER recent SINCE SUB…   what came into these folders since then

Every service that sees the media folder can write there, too, and it lives in a container while
this runs on the server itself. So no link is followed, and nothing is read without an end.
"""

import base64
import contextlib
import errno
import itertools
import json
import os
import re
import secrets
import shutil
import stat
import sys
import time

NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}")
MISSING = 3
"""Exit code: the folder is not there. Nobody makes it but ``make``: an empty media folder means
that the NAS is not mounted."""
FULL = 4
"""Exit code: no room, or this user has used up what they may have."""
SMALL = 64 * 1024
"""Bytes of what ``exchange`` reads: a signed record is much smaller."""
PART = 1024 * 1024
MANY = 10_000
"""Files in the folder. arr has less than a hundred there."""
DAY = 86400


def main(args):
    folder, action, *rest = args
    os.umask(0o077)
    if action == "recent":
        return recent(folder, float(rest[0]), rest[1:])
    if action == "make":
        os.makedirs(folder, 0o700, exist_ok=True)
        return 0
    try:
        here = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except (FileNotFoundError, NotADirectoryError):
        return MISSING
    os.fchdir(here)
    if action == "drop":
        os.chdir("/")
        shutil.rmtree(folder)
    elif action == "put":
        replace(checked(rest[0]), sys.stdin.buffer)
    elif action == "get":
        with opened(rest[0], os.O_RDONLY, "rb") as source:
            for part in parts(source, int(rest[1])):
                sys.stdout.buffer.write(part)
    else:
        json.dump(exchange(json.load(sys.stdin)), sys.stdout)
    return 0


def checked(name):
    if not NAME.fullmatch(name):
        raise ValueError(f"not a name: {name!r}")
    return name


def opened(name, flags, mode):
    return os.fdopen(os.open(checked(name), flags | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600), mode)


def parts(source, most):
    while most > 0:
        part = source.read(min(most, PART))
        if not part:
            return
        most -= len(part)
        yield part


def exchange(ask):
    """Several small steps in one go, in this order: ``create`` a file that must not exist yet,
    ``swap`` one that must still have the content expected, ``write``, ``delete`` (as far as it
    goes), ``sweep`` (what was cut off long ago), ``read``, ``list`` (names and sizes). ``then`` in
    ``create``: files to write if it worked."""
    answer = {}
    if "create" in ask:
        step = ask["create"]
        answer["created"] = create(checked(step["name"]), decode(step["data"]))
        if answer["created"]:
            write_all(step.get("then", {}))
    if "swap" in ask:
        step = ask["swap"]
        answer["found"] = encode(read(checked(step["name"])))
        answer["swapped"] = answer["found"] == step["expect"]
        if answer["swapped"]:
            write_all({step["name"]: step["data"]})
    write_all(ask.get("write", {}))
    for name in ask.get("delete", []):
        remove(checked(name))
    if ask.get("sweep"):
        for name, info in everything():
            if name.startswith("new-") and info.st_mtime < time.time() - DAY:
                remove(name)
    if "read" in ask:
        answer["read"] = {name: encode(read(checked(name))) for name in ask["read"]}
    if ask.get("list"):
        answer["list"] = {name: info.st_size for name, info in everything()}
    return answer


def everything():
    """The files that arr could have made: nothing else has a name like that, or is no file."""
    for entry in list(itertools.islice(os.scandir("."), MANY)):
        with contextlib.suppress(FileNotFoundError):
            info = entry.stat(follow_symlinks=False)
            if stat.S_ISREG(info.st_mode) and NAME.fullmatch(entry.name):
                yield entry.name, info


def remove(name):
    """What cannot go must not keep the rest from being done."""
    with contextlib.suppress(OSError):
        os.unlink(name)


def encode(data):
    return None if data is None else base64.b64encode(data).decode("ascii")


def decode(text):
    return base64.b64decode(text)


def read(name):
    """``None`` if it is not there, and also if it is nothing arr could have written."""
    try:
        with opened(name, os.O_RDONLY, "rb") as source:
            info = os.fstat(source.fileno())
            if stat.S_ISREG(info.st_mode) and info.st_size <= SMALL:
                return b"".join(parts(source, SMALL))
    except OSError as error:
        if error.errno not in (errno.ENOENT, errno.ELOOP, errno.EISDIR, errno.ENXIO):
            raise
    return None


def write_all(files):
    for name, text in files.items():
        data = decode(text)
        try:
            replace(checked(name), data)
        except OSError as error:
            if not no_room(error) or not os.path.exists(name):
                raise
            overwrite(name, data)


def no_room(error):
    return isinstance(error, OSError) and error.errno in (errno.ENOSPC, errno.EDQUOT)


def create(name, data):
    """False if there is one already. The NAS decides who was first, and only one can be. What
    counts is that the file is there: on a full NAS nothing may fit into it."""
    try:
        handle = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        return False
    try:
        with os.fdopen(handle, "wb", 0) as out:
            out.write(data)
            os.fsync(out.fileno())
    except OSError as error:
        if not no_room(error):
            raise
    return True


def replace(name, source):
    """The file as a whole: who reads it sees the old or the new one."""
    temporary = f"new-{name}-{secrets.token_hex(6)}"
    try:
        with opened(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, "wb") as out:
            if isinstance(source, bytes):
                out.write(source)
            else:
                shutil.copyfileobj(source, out, PART)
            out.flush()
            os.fsync(out.fileno())
        for wait in (0.2, 0.5, 1, None):
            try:
                os.replace(temporary, name)
                return
            except PermissionError:  # SMB: the other server is just reading the old one
                if wait is None:
                    raise
                time.sleep(wait)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(temporary)
        raise


def overwrite(name, data):
    """On a full NAS there may be no room for a second file, but there is for the same one."""
    with opened(name, os.O_RDWR, "r+b") as out:
        out.write(data)
        out.truncate()
        out.flush()
        os.fsync(out.fileno())


def recent(folder, since, subs):
    """What lies in these folders below ``folder`` (and one level further down) and came or changed
    after ``since``: one JSON list of paths."""
    found = []
    for sub in subs:
        for entry in entries(os.path.join(folder, sub)):
            inner = entries(entry.path) if entry.is_dir(follow_symlinks=False) else []
            fresh = [one for one in inner if one.stat(follow_symlinks=False).st_ctime > since]
            if fresh and any(one.is_dir(follow_symlinks=False) for one in inner):
                found += [one.path for one in fresh]  # a category with downloads in it
            elif fresh or entry.stat(follow_symlinks=False).st_ctime > since:
                found.append(entry.path)
    json.dump([os.path.relpath(path, folder) for path in found[:200]], sys.stdout)
    return 0


def entries(folder):
    try:
        return sorted(
            (e for e in os.scandir(folder) if not e.name.startswith(".")), key=lambda e: e.name
        )
    except OSError:
        return []


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except (OSError, ValueError) as error:
        sys.stderr.write(f"{error}\n")
        sys.exit(FULL if no_room(error) else 1)
