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
        try:
            os.unlink(name, dir_fd=box)
        except IsADirectoryError:
            shutil.rmtree(f"/proc/self/fd/{box}/{name}", ignore_errors=True)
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
    """Folders with code or settings of arr that somebody other than root may change: root would
    then run what they put there."""
    found = []
    for path in (program().parent.parent, home.path):
        with contextlib.suppress(OSError):
            info = path.stat()
            if info.st_uid != 0 or info.st_mode & 0o022:
                found.append(path)
    return found


def others_may_write(home: Home) -> List[str]:
    """The same in words, for who switches a service on."""
    return [
        f"In {path} darf nicht nur root schreiben. Der Dienst läuft als root: wer dort etwas "
        "ändert, bestimmt mit, was root tut."
        for path in writable_by_others(home)
    ]
