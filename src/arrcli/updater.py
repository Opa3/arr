"""The way from the update button in AudioARR and Filmarr to ``safeupdate.py``.

The apps can be open to the internet, and whoever controls Docker controls the server. So the apps
get no Docker access, and arr opens no port. Each app gets two small folders:

- ``/arr/inbox`` (may write): it puts ``request.json`` there, "please bring me to version X".
- ``/arr/status`` (may only read): there arr says that it listens, and how far the update is.

A systemd unit sees the request and runs ``arr updater run`` as root. That takes nothing from the
request on trust: it can only name the app's own next version, arr asks GitHub itself whether that
is a published release, and everything else (image, folders, commands) comes from arr. The most an
app in the wrong hands can do here is to update itself.

Only who is root on the server switches this on (``arr updater on``), nobody can from the web.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
from dataclasses import asdict
from pathlib import Path
from typing import Any, Dict, List, Optional

from arrcli import __version__, files, safeupdate
from arrcli.catalog import SERVICES, updatable
from arrcli.config import Home, State, owner_of
from arrcli.context import Context
from arrcli.safeupdate import Job, Stop

PROTOCOL = 1
"""Of the two files. The apps know the same number (``core/updates/installer.py`` there)."""
REQUEST = "request.json"
STATUS = "status.json"
MAX_REQUEST = 4096
REQUEST_ID = re.compile(r"^[0-9A-Za-z-]{8,64}$")

UNIT = "arr-updater"

PAUSE = 10
"""Seconds from the end of one run of the service to the next one."""

LAST_WITHOUT = {"audioarr": (0, 16, 0), "filmarr": (0, 7, 0)}
"""The last releases of the apps that do not know the button yet."""


# --- the folders ---------------------------------------------------------------------------------


def inbox(home: Home, name: str) -> Path:
    return safeupdate.folder(home) / name / "inbox"


def status_file(home: Home, name: str) -> Path:
    return safeupdate.folder(home) / name / "status" / STATUS


def ensure_folders(home: Home, state: State, env: Dict[str, str]) -> None:
    """The two folders of each app, before Docker mounts them. The app writes to its inbox as the
    user the services run as."""
    if not state.updater:
        return
    safeupdate.ensure_folder(safeupdate.folder(home), 0o700)
    for name in updatable(state.services()):
        box = inbox(home, name)
        safeupdate.ensure_folder(box.parent, 0o700)
        safeupdate.ensure_folder(box, 0o700)
        if os.geteuid() == 0:
            os.chown(box, *owner_of(env))
        safeupdate.ensure_folder(status_file(home, name).parent, 0o755)
        if not status_file(home, name).exists():
            write_status(home, name, None)


def write_status(home: Home, name: str, job: Optional[Dict[str, Any]]) -> None:
    """What the app reads. Written as a whole: the app never sees half of it."""
    data = {"protocol": PROTOCOL, "arr": __version__, "job": job}
    text = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
    files.replace(status_file(home, name), text.encode("utf-8"), 0o644)


def last_job(home: Home, name: str) -> Optional[Job]:
    try:
        raw = json.loads(status_file(home, name).read_text(encoding="utf-8"))["job"]
        return Job(**{k: v for k, v in raw.items() if k in Job.__dataclass_fields__})
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None


# --- the request ---------------------------------------------------------------------------------


def take_request(home: Home, name: str) -> Optional[Dict[str, str]]:
    """The request of an app, taken out of its inbox. ``None``: there is none. Empty: something
    lies there that is none. The app writes in this folder, so nothing in it is followed, waited
    for or read without a limit."""
    try:
        box = os.open(inbox(home, name), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError:
        return None
    try:
        try:
            os.stat(REQUEST, dir_fd=box, follow_symlinks=False)
        except FileNotFoundError:
            return None
        data = _read_small(box)
        try:
            os.unlink(REQUEST, dir_fd=box)
        except IsADirectoryError:
            shutil.rmtree(f"/proc/self/fd/{box}/{REQUEST}", ignore_errors=True)
    finally:
        os.close(box)
    return _understand(data)


def _read_small(box: int) -> bytes:
    try:
        handle = os.open(REQUEST, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=box)
    except OSError:
        return b""
    try:
        if not stat.S_ISREG(os.fstat(handle).st_mode):
            return b""
        data = os.read(handle, MAX_REQUEST + 1)
        return data if len(data) <= MAX_REQUEST else b""
    finally:
        os.close(handle)


def _understand(data: bytes) -> Dict[str, str]:
    try:
        raw = json.loads(data.decode("utf-8"))
    except (ValueError, RecursionError):
        return {}
    if not isinstance(raw, dict) or raw.get("protocol") != PROTOCOL:
        return {}
    version, request = raw.get("version"), raw.get("id")
    if safeupdate.parse(version) is None or not isinstance(request, str):
        return {}
    if raw.get("action") != "update" or not REQUEST_ID.match(request):
        return {}
    return {"id": request, "version": str(version).strip().lstrip("v")}


# --- the work ------------------------------------------------------------------------------------


def run(ctx: Context) -> List[Job]:
    """What the systemd unit calls: put right what was cut off, then do what the apps ask for."""
    home, state = ctx.home, ctx.home.load_state()

    def report(job: Job) -> None:
        if status_file(home, job.app).parent.is_dir():
            write_status(home, job.app, asdict(job))
        if job.state == "running":
            ctx.console.say(f"{job.title}: {job.step} ({job.old or '?'} → {job.new or '?'})")

    done: List[Job] = []
    with safeupdate.alone(home, wait=True):
        cut_off = safeupdate.recover(ctx, report)
        if cut_off:
            done.append(cut_off)
        for name in updatable(state.services()) if state.updater else []:
            request = take_request(home, name)
            if request is None:
                continue
            if not request:
                job = Job(app=name, new="", started_at=safeupdate.now())
                done.append(safeupdate.finish(job, "failed", report, Stop("bad_request")))
                continue
            done.append(safeupdate.update(ctx, name, request["version"], request["id"], report))
    return done


# --- systemd -------------------------------------------------------------------------------------


class Systemd:
    """The two units: one that watches for a request, one that works on it."""

    def __init__(self) -> None:
        self.folder = Path(os.environ.get("ARR_SYSTEMD_DIR") or "/etc/systemd/system")

    @property
    def files(self) -> List[Path]:
        return [self.folder / f"{UNIT}.path", self.folder / f"{UNIT}.service"]

    @staticmethod
    def available() -> bool:
        return Path("/run/systemd/system").is_dir() and shutil.which("systemctl") is not None

    @staticmethod
    def _systemctl(*args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(["systemctl", *args], capture_output=True, text=True, check=False)

    def switch_on(self, home: Home) -> str:
        """Write the units and start watching. Returns "" or what went wrong."""
        self.folder.mkdir(parents=True, exist_ok=True)
        for file, text in zip(self.files, (path_unit(home), service_unit(home))):
            file.write_text(text, encoding="utf-8")
            file.chmod(0o644)  # whatever the umask is: root runs what stands there
        for args in (
            ("daemon-reload",),
            ("reset-failed", f"{UNIT}.path", f"{UNIT}.service"),  # fails if there is nothing
            ("enable", f"{UNIT}.path"),
            ("restart", f"{UNIT}.path"),
        ):
            done = self._systemctl(*args)
            if done.returncode != 0 and args[0] != "reset-failed":
                return (done.stderr or "").strip() or f"systemctl {args[0]}: Code {done.returncode}"
        return ""

    def switch_off(self) -> None:
        if not any(file.exists() for file in self.files):
            return
        if self.available():
            self._systemctl("disable", "--now", f"{UNIT}.path")
        for file in self.files:
            file.unlink(missing_ok=True)
        if self.available():
            self._systemctl("daemon-reload")

    def serves(self, home: Home) -> bool:
        """Watching, and for this installation: a backup may be unpacked next to another one."""
        try:
            return self.files[0].read_text(encoding="utf-8") == path_unit(home) and self.watching()
        except OSError:
            return False

    def watching(self) -> bool:
        return self.available() and self._systemctl("is-active", f"{UNIT}.path").returncode == 0


def _plain(path: object) -> str:
    """A path in a unit file: ``%`` starts a placeholder there."""
    return str(path).replace("%", "%%")


def _quoted(path: object) -> str:
    text = _plain(path).replace("\\", "\\\\").replace('"', '\\"').replace("$", "$$")
    return f'"{text}"'


def program() -> Path:
    """``bin/arr`` next to this code."""
    return Path(__file__).resolve().parents[2] / "bin" / "arr"


def path_unit(home: Home) -> str:
    # Both apps, also the one that is not installed: `arr add filmarr` needs nothing more then.
    # journal.json is only there while an update runs. Is it still there after a restart of the
    # server, that update was cut off, and the service puts it right.
    watched = [inbox(home, name) / REQUEST for name in updatable(list(SERVICES))]
    lines = [f"PathExists={_plain(p)}" for p in [*watched, safeupdate.journal_file(home)]]
    return "\n".join([
        "# Written by arr (arr updater on), removed by `arr updater off`.",
        "[Unit]",
        "Description=arr: update requests of AudioARR and Filmarr",
        "",
        "[Path]",
        *lines,
        "",
        "[Install]",
        "WantedBy=multi-user.target",
        "",
    ])  # fmt: skip


def service_unit(home: Home) -> str:
    command = " ".join(
        [_quoted(sys.executable), _quoted(program()), "--home", _quoted(home.path), "updater run"]
    )
    return "\n".join([
        "# Written by arr (arr updater on), removed by `arr updater off`.",
        "[Unit]",
        "Description=arr: update AudioARR or Filmarr on request",
        "Wants=network-online.target",
        "After=network-online.target docker.service",
        "# With a limit, systemd would stop watching for good once it is reached. The pause below",
        "# does instead, for an app that asks without end and for a Docker that does not answer.",
        "StartLimitIntervalSec=0",
        "",
        "[Service]",
        "Type=oneshot",
        f"ExecStart={command}",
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
