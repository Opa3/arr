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

import json
import os
import re
from dataclasses import asdict
from pathlib import Path
from typing import Any, Dict, List, Optional

from arrcli import __version__, files, safeupdate, systemd
from arrcli.catalog import SERVICES, updatable
from arrcli.config import Home, State, owner_of
from arrcli.context import Context
from arrcli.safeupdate import Job, Stop

PROTOCOL = 1
"""Of the two files. The apps know the same number (``core/updates/installer.py`` there)."""
REQUEST = "request.json"
STATUS = "status.json"
REQUEST_ID = re.compile(r"^[0-9A-Za-z-]{8,64}$")

UNIT = "arr-updater"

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
    lies there that is none."""
    data = systemd.take(inbox(home, name), REQUEST)
    return None if data is None else _understand(data)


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
            try:
                request = take_request(home, name)
            except (OSError, ValueError, RecursionError) as error:
                # Whatever one app has put there: the other one gets its turn.
                ctx.console.warn(f"{SERVICES[name].title}: Auftrag nicht lesbar ({error})")
                continue
            if request is None:
                continue
            if not request:
                job = Job(app=name, new="", started_at=safeupdate.now())
                done.append(safeupdate.finish(job, "failed", report, Stop("bad_request")))
                continue
            job = safeupdate.update(ctx, name, request["version"], request["id"], report)
            if job.state == "done":  # an admin wanted the newer one: no longer held
                safeupdate.hold(home, name, False)
            done.append(job)
    return done


# --- systemd -------------------------------------------------------------------------------------

program = systemd.program
_NOTE = "arr updater on; `arr updater off` removes it"


class Systemd(systemd.Watch):
    """The two units: one that watches for a request, one that works on it."""

    unit = UNIT

    def path_unit(self, home: Home) -> str:
        return path_unit(home)

    def service_unit(self, home: Home) -> str:
        return service_unit(home)


def path_unit(home: Home) -> str:
    # Both apps, also the one that is not installed: `arr add filmarr` needs nothing more then.
    # journal.json is only there while an update runs. Is it still there after a restart of the
    # server, that update was cut off, and the service puts it right.
    watched = [inbox(home, name) / REQUEST for name in updatable(list(SERVICES))]
    about = "update requests of AudioARR and Filmarr"
    return systemd.path_text(about, _NOTE, [*watched, safeupdate.journal_file(home)])


def service_unit(home: Home) -> str:
    return systemd.service_text("update AudioARR or Filmarr on request", _NOTE, home, "updater run")
