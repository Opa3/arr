"""Work that root does when a container asks for it.

A container that gets no Docker access and no way to root can still ask for something: it puts a
file into a folder that it shares with the server (its inbox), and a systemd unit sees the file and
starts ``arr``. ``updater.py`` (new versions of the apps) and ``backrest.py`` (a copy of the
settings before each backup) do it this way.
"""

from __future__ import annotations

import contextlib
import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path
from typing import List, Optional

from arrcli import files
from arrcli.config import Home

PAUSE = 10
"""Seconds from the end of one run of a service to the next one."""


# --- the request ---------------------------------------------------------------------------------


def take(inbox: Path, name: str, limit: int = 4096) -> Optional[bytes]:
    """The content of the file ``name``, taken out of the inbox. ``None``: there is none. Empty:
    something lies there that cannot be a request. A container writes in this folder, so nothing
    in it is followed, waited for or read without a limit."""
    try:
        box = os.open(inbox, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError:
        return None
    try:
        try:
            os.stat(name, dir_fd=box, follow_symlinks=False)
        except FileNotFoundError:
            return None
        data = _read_small(box, name, limit)
        with contextlib.suppress(OSError):  # then it is still there, and the next run tries again
            files.remove_in(box, name)
    finally:
        os.close(box)
    return data


def _read_small(box: int, name: str, limit: int) -> bytes:
    try:
        handle = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=box)
    except OSError:
        return b""
    try:
        if not stat.S_ISREG(os.fstat(handle).st_mode):
            return b""
        data = os.read(handle, limit + 1)
        return data if len(data) <= limit else b""
    finally:
        os.close(handle)


# --- the units -----------------------------------------------------------------------------------


class Watch:
    """Two units: one that watches for a file, one that works on it."""

    unit = ""
    """Their name, without the ending."""

    def __init__(self) -> None:
        self.folder = Path(os.environ.get("ARR_SYSTEMD_DIR") or "/etc/systemd/system")

    def path_unit(self, home: Home) -> str:
        raise NotImplementedError

    def service_unit(self, home: Home) -> str:
        raise NotImplementedError

    @property
    def files(self) -> List[Path]:
        return [self.folder / f"{self.unit}.path", self.folder / f"{self.unit}.service"]

    @staticmethod
    def available() -> bool:
        return Path("/run/systemd/system").is_dir() and shutil.which("systemctl") is not None

    @staticmethod
    def _systemctl(*args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(["systemctl", *args], capture_output=True, text=True, check=False)

    def switch_on(self, home: Home) -> str:
        """Write the units and start watching. Returns "" or what went wrong."""
        self.folder.mkdir(parents=True, exist_ok=True)
        for file, text in zip(self.files, (self.path_unit(home), self.service_unit(home))):
            file.write_text(text, encoding="utf-8")
            file.chmod(0o644)  # whatever the umask is: root runs what stands there
        for args in (
            ("daemon-reload",),
            ("reset-failed", f"{self.unit}.path", f"{self.unit}.service"),  # fails if none did
            ("enable", f"{self.unit}.path"),
            ("restart", f"{self.unit}.path"),
        ):
            done = self._systemctl(*args)
            if done.returncode != 0 and args[0] != "reset-failed":
                return (done.stderr or "").strip() or f"systemctl {args[0]}: Code {done.returncode}"
        return ""

    def switch_off(self) -> None:
        if not any(file.exists() for file in self.files):
            return
        if self.available():
            self._systemctl("disable", "--now", f"{self.unit}.path")
        for file in self.files:
            file.unlink(missing_ok=True)
        if self.available():
            self._systemctl("daemon-reload")

    def serves(self, home: Home) -> bool:
        """Watching, and for this installation: a backup may be unpacked next to another one."""
        try:
            wanted = self.files[0].read_text(encoding="utf-8") == self.path_unit(home)
            return wanted and self.watching()
        except OSError:
            return False

    def watching(self) -> bool:
        return (
            self.available() and self._systemctl("is-active", f"{self.unit}.path").returncode == 0
        )


def plain(path: object) -> str:
    """A path in a unit file: ``%`` starts a placeholder there."""
    return str(path).replace("%", "%%")


def quoted(path: object) -> str:
    text = plain(path).replace("\\", "\\\\").replace('"', '\\"').replace("$", "$$")
    return f'"{text}"'


def program() -> Path:
    """``bin/arr`` next to this code."""
    return Path(__file__).resolve().parents[2] / "bin" / "arr"


def path_text(about: str, note: str, watched: List[Path]) -> str:
    """The unit that watches for files: ``about`` says what they are, ``note`` who wrote it."""
    return "\n".join([
        f"# Written by arr ({note}).",
        "[Unit]",
        f"Description=arr: {about}",
        "",
        "[Path]",
        *(f"PathExists={plain(path)}" for path in watched),
        "",
        "[Install]",
        "WantedBy=multi-user.target",
        "",
    ])  # fmt: skip


def service_text(about: str, note: str, home: Home, command: str) -> str:
    """The unit that runs ``arr <command>`` for this installation."""
    start = " ".join(
        [quoted(sys.executable), quoted(program()), "--home", quoted(home.path), command]
    )
    return "\n".join([
        f"# Written by arr ({note}).",
        "[Unit]",
        f"Description=arr: {about}",
        "Wants=network-online.target",
        "After=network-online.target docker.service",
        "# With a limit, systemd would stop watching for good once it is reached. The pause below",
        "# does instead, for a container that asks without end and a Docker that does not answer.",
        "StartLimitIntervalSec=0",
        "",
        "[Service]",
        "Type=oneshot",
        f"ExecStart={start}",
        f"ExecStopPost=/bin/sleep {PAUSE}",
        "Environment=HOME=/root",
        "TimeoutStartSec=1h",
        "",
    ])  # fmt: skip


def writable_by_others(home: Home) -> List[Path]:
    """Where somebody other than root may change code or settings of arr: root would then run what
    they put there. That is the folder of the program with all that is in it, the files of this
    installation that say what is started, and every folder on the way to them."""
    code = program().parent.parent
    settings = [home.env_file, home.state_file, home.compose_file, home.custom_file]
    found: List[Path] = []
    for path in (code, home.path):
        way = [*reversed(path.resolve().parents), path]
        found += [step for step in way if _others_may_change(step) and step not in found]
    found += [path for path in settings if _others_may_change(path)]
    if code not in found:
        for where, folders, names in os.walk(code):
            inside = [Path(where) / name for name in [*folders, *names]]
            found += [path for path in inside if _others_may_change(path)]
    return found


def _others_may_change(path: Path) -> bool:
    try:
        info = path.lstat()
    except OSError:
        return False
    if stat.S_ISLNK(info.st_mode):
        return info.st_uid != 0
    shared = info.st_mode & 0o002 or (info.st_mode & 0o020 and info.st_gid != 0)
    if stat.S_ISDIR(info.st_mode) and info.st_mode & stat.S_ISVTX:
        shared = 0  # /tmp: there everybody may only touch what is their own
    return info.st_uid != 0 or bool(shared)


def others_may_write(home: Home) -> List[str]:
    """The same in words, for who switches a service on."""
    found = writable_by_others(home)
    if not found:
        return []
    names = ", ".join(str(path) for path in found[:5])
    more = f" und {len(found) - 5} weitere" if len(found) > 5 else ""
    return [
        f"Hier darf nicht nur root schreiben: {names}{more}. Der Dienst läuft als root: wer dort "
        "etwas ändert, bestimmt mit, was root tut. So gehört es root allein: "
        "sudo chown root:root … und sudo chmod go-w …"
    ]
