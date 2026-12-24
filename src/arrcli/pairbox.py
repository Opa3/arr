"""What arr does in the folder that the two servers of a pair share (``.arr-pair`` on the NAS).

This file is a program of its own and imports nothing of arr: ``pair.Box`` hands its text to a fresh
Python (``python -I -c``) for every call. There are two reasons. A NAS that is gone can hold up
whoever asks it for minutes, and the watcher must not wait. And root is usually nobody on a NAS, so
this runs as the user the services run as.

    pairbox.py FOLDER exchange            a JSON request on stdin, the answer on stdout
    pairbox.py FOLDER put NAME            stdin becomes the file NAME, as a whole or not at all
    pairbox.py FOLDER get NAME            the file on stdout
    pairbox.py FOLDER make                make the folder
    pairbox.py FOLDER drop                remove the folder with what arr put in it
    pairbox.py FOLDER recent SINCE SUB…   what came into these folders since then
"""

import base64
import contextlib
import errno
import json
import os
import re
import shutil
import sys
import time

NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
MISSING = 3
"""Exit code: the folder is not there. Nobody makes it but ``make``: an empty media folder means
that the NAS is not mounted."""
FULL = 4
"""Exit code: no room, or this user has used up what they may have."""


def main(args):
    folder, action, *rest = args
    os.umask(0o077)
    if action == "recent":
        return recent(folder, float(rest[0]), rest[1:])
    if action == "make":
        os.makedirs(folder, 0o700, exist_ok=True)
        return 0
    if not os.path.isdir(folder):
        return MISSING
    os.chdir(folder)
    if action == "drop":
        os.chdir("/")
        shutil.rmtree(folder)
    elif action == "put":
        replace(checked(rest[0]), sys.stdin.buffer)
    elif action == "get":
        with open(checked(rest[0]), "rb") as source:
            shutil.copyfileobj(source, sys.stdout.buffer, 1024 * 1024)
    else:
        json.dump(exchange(json.load(sys.stdin)), sys.stdout)
    return 0


def checked(name):
    if not NAME.match(name):
        raise ValueError(f"not a name: {name!r}")
    return name


def exchange(ask):
    """Several small steps in one go, in this order: ``create`` a file that must not exist yet,
    ``swap`` one that must still have the content expected, ``write``, ``delete``, ``read``,
    ``list`` (names and sizes). ``then`` in ``create``: files to write if it worked."""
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
        with contextlib.suppress(FileNotFoundError):
            os.unlink(checked(name))
    if "read" in ask:
        answer["read"] = {name: encode(read(checked(name))) for name in ask["read"]}
    if ask.get("list"):
        answer["list"] = {
            entry.name: entry.stat(follow_symlinks=False).st_size for entry in os.scandir(".")
        }
    return answer


def encode(data):
    return None if data is None else base64.b64encode(data).decode("ascii")


def decode(text):
    return base64.b64decode(text)


def read(name):
    try:
        with open(name, "rb") as source:
            return source.read()
    except FileNotFoundError:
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
    temporary = f"new-{name}-{os.getpid()}"
    try:
        with open(temporary, "wb") as out:
            if isinstance(source, bytes):
                out.write(source)
            else:
                shutil.copyfileobj(source, out, 1024 * 1024)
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
    with open(name, "r+b") as out:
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
