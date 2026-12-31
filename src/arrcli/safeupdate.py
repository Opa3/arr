"""Updating AudioARR or Filmarr so that a bad version costs nothing.

``docker pull`` first, while the old version still runs. Then the app stops, its settings are
copied, and the new version starts. If it does not get well, the copy goes back into its place and
the old version runs again. Only the one app stops; everything else keeps running.

What is under way is written down in ``updater/journal.json``, so an update that was cut off (a
power cut, ``docker`` gone) is put right by the next run (``recover``).

The same way is taken by ``arr update audioarr`` on the server and by the button in the app
(``updater.py``).
"""

from __future__ import annotations

import contextlib
import errno
import fcntl
import json
import os
import re
import shutil
import time
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Dict, Iterator, List, Optional, Tuple

from arrcli import envfile, files, gate, nas
from arrcli.catalog import SERVICES, updatable
from arrcli.config import Home, config_folders
from arrcli.context import Context
from arrcli.http import Http, HttpError
from arrcli.ui import UserError

GITHUB = "https://api.github.com"
VERSION = re.compile(r"^v?(\d{1,6})\.(\d{1,6})\.(\d{1,6})$")

HEALTHY_WITHIN = 300
"""Seconds the new version gets. The first start may rebuild a large database."""
STEP = 3
"""Seconds between two looks at the container."""
STEADY = 3
"""So many good looks in a row count as running."""
KEEP = 3
"""Copies of the settings kept per app."""
SPARE = 200 * 1000**2
"""Bytes that have to stay free besides the copy."""
PAIR_COPY = 20
"""Seconds a command waits for the copy that goes to the other server of a pair."""

STEP_WORDS = {
    "check": "auf GitHub nachsehen",
    "pull": "Image laden",
    "backup": "stoppen und Einstellungen sichern",
    "start": "neue Version starten",
    "verify": "warten, bis sie läuft",
    "rollback": "zurück zur alten Version",
}
"""The steps of an update, in their order (``rollback`` only if it has to). The apps know them."""

WORDS = {
    # nothing was changed
    "bad_request": "Der Auftrag war unlesbar.",
    "not_installed": "Die App ist hier nicht installiert.",
    "github_unreachable": "GitHub ist vom Server aus nicht erreichbar.",
    "unknown_version": "Diese Version ist auf GitHub nicht veröffentlicht.",
    "not_newer": "Diese Version ist nicht neuer als die installierte.",
    "custom_image": "Das Image steht in compose.custom.yaml oder .env fest.",
    "image_missing": "Das Image gibt es noch nicht (nach einem Release dauert es eine Weile).",
    "pull_failed": "Das Image ließ sich nicht laden.",
    "no_space": "Für die Sicherung ist zu wenig Platz frei.",
    "nas_missing": "Der Medienordner auf dem NAS ist nicht eingebunden.",
    "backup_failed": "Die Einstellungen ließen sich nicht sichern.",
    # the new version was started
    "crashed": "Die neue Version stürzte beim Start ab.",
    "not_healthy": "Die neue Version antwortete nicht rechtzeitig.",
    "start_failed": "Docker konnte die neue Version nicht starten.",
    "interrupted": "Das Update wurde unterbrochen.",
}
"""Why an update did not happen. The apps know these codes and say them in their language."""


class Stop(Exception):
    """The update cannot go on. ``code`` is one of ``WORDS``, ``detail`` what the cause said."""

    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass
class Job:
    """One update, as the app sees it in ``status.json``."""

    app: str
    new: str
    """The version that was asked for; empty: the newest."""
    old: str = ""
    id: str = ""
    """Given by the app, so it knows its own request again."""
    state: str = "running"
    """``running``; ``done``; ``failed``: the old version runs, it was never replaced;
    ``rolled_back``: the new one did not run, the old one does again; ``broken``: neither."""
    step: str = "check"
    code: str = ""
    detail: str = ""
    started_at: str = ""
    finished_at: str = ""

    @property
    def title(self) -> str:
        return SERVICES[self.app].title if self.app in SERVICES else self.app

    def words(self) -> str:
        """The result in a sentence or two, without the detail."""
        why = WORDS.get(self.code, "")
        if self.state == "done":
            return f"{self.title} {self.new} läuft."
        if self.state == "rolled_back":
            return f"{why} {self.title} {self.old} läuft wieder, mit den Einstellungen von vorher."
        if self.state == "broken":
            return f"{why} Auch {self.old} ließ sich nicht wieder starten: arr logs {self.app}"
        return f"{why} Geändert wurde nichts."


Report = Callable[[Job], None]


def _quiet(job: Job) -> None:
    """For who does not want to know."""


def now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# --- versions ----------------------------------------------------------------------------------


def parse(text: object) -> Optional[Tuple[int, int, int]]:
    """``0.17.0`` or ``v0.17.0`` as numbers. Anything else is no version of a release."""
    found = VERSION.match(text.strip()) if isinstance(text, str) else None
    return (int(found[1]), int(found[2]), int(found[3])) if found else None


def releases(name: str) -> List[str]:
    """The published versions of an app, the newest first, straight from GitHub: what the app
    itself says about them does not count here."""
    base = os.environ.get("ARR_GITHUB_API") or GITHUB
    try:
        answer = Http(base).get(f"/repos/{SERVICES[name].releases}/releases?per_page=100")
    except HttpError as error:
        raise Stop("github_unreachable", error.message) from None
    if not isinstance(answer, list):
        raise Stop("github_unreachable", "Die Antwort war keine Liste von Releases.")
    found = {
        parse(entry.get("tag_name"))
        for entry in answer
        if isinstance(entry, dict) and not entry.get("draft") and not entry.get("prerelease")
    }
    return [
        ".".join(map(str, numbers)) for numbers in sorted((n for n in found if n), reverse=True)
    ]


ASKED_PER_HOUR = 10
"""GitHub answers a server without a login 60 times an hour, and both apps share that. So an app
that asks for an update again and again gets the answer from before."""


def known_releases(home: Home, name: str, wanted: str) -> List[str]:
    """``releases`` for a request that came from the app. GitHub is asked if the version is not
    known yet, and not without end."""
    file = folder(home) / name / "releases.json"
    known: List[str] = []
    asked: List[float] = []
    with contextlib.suppress(OSError, ValueError, KeyError, TypeError):
        before = json.loads(file.read_text(encoding="utf-8"))
        known = [str(version) for version in before["versions"]]
        asked = [float(when) for when in before["asked"] if 0 <= time.time() - when < 3600]
    if wanted in known:
        return known
    if len(asked) >= ASKED_PER_HOUR:
        if known:
            return known
        raise Stop("github_unreachable", "In der letzten Stunde schon zu oft gefragt.")
    asked.append(time.time())
    try:
        known = releases(name)
    finally:
        ensure_folder(file.parent, 0o700)
        envfile.write(file, json.dumps({"versions": known, "asked": asked}) + "\n")
    return known


# --- the folder of the updater -------------------------------------------------------------------


def folder(home: Home) -> Path:
    return home.path / "updater"


def ensure_folder(path: Path, mode: int) -> None:
    """A folder of arr itself, below its own: only whoever runs arr gets there."""
    path.mkdir(parents=True, exist_ok=True)
    if path.stat().st_mode & 0o777 != mode:
        path.chmod(mode)


def backups(home: Home, name: str) -> List[Path]:
    """The copies of the settings of an app, the oldest first."""
    try:
        found = [p for p in (folder(home) / name / "backups").iterdir() if p.is_dir()]
    except OSError:
        return []
    return sorted((p for p in found if not p.name.endswith(".partial")), key=lambda p: p.name)


@contextlib.contextmanager
def alone(home: Home, wait: bool) -> Iterator[None]:
    """One update at a time. ``wait`` False: a ``UserError`` if another one runs. On a pair of
    servers it may also be the copy for the other one, and that is done soon."""
    try:
        ensure_folder(folder(home), 0o700)
        handle = open(folder(home) / "lock", "a", encoding="utf-8")  # noqa: SIM115
    except PermissionError:
        raise UserError(f"{folder(home)} gehört root: denselben Befehl mit sudo.") from None
    pair = gate.paired(home.path)
    deadline = time.monotonic() + (PAIR_COPY if pair else 0)
    with handle:
        while True:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
                break
            except BlockingIOError:
                if time.monotonic() < deadline:
                    time.sleep(0.2)
                    continue
                other = " oder die Kopie für den zweiten Server" if pair else ""
                more = " und arr pair status" if pair else ""
                raise UserError(
                    f"Gerade läuft schon ein Update{other}. Stand: arr updater{more}"
                ) from None
        yield


@contextlib.contextmanager
def undisturbed(home: Home, wait: bool = False) -> Iterator[None]:
    """For everything else that stops, starts or copies the apps: no update starts meanwhile, and
    none is half done."""
    with alone(home, wait=wait):
        if journal_file(home).exists():
            raise UserError(
                "Ein Update von AudioARR oder Filmarr wurde unterbrochen. Erst das in Ordnung "
                "bringen: arr updater run"
            )
        yield


# --- the journal ---------------------------------------------------------------------------------


def journal_file(home: Home) -> Path:
    return folder(home) / "journal.json"


def _write_journal(home: Home, job: Job, backup: Optional[str]) -> None:
    """``backup``: ``None`` while the app still runs, empty once it is to stop, then the copy of
    its settings."""
    text = json.dumps({"job": asdict(job), "backup": backup}, indent=2)
    envfile.write(journal_file(home), text + "\n")


def _read_journal(home: Home) -> Optional[Tuple[Job, Optional[str]]]:
    try:
        raw = json.loads(journal_file(home).read_text(encoding="utf-8"))
        known = {k: v for k, v in raw["job"].items() if k in Job.__dataclass_fields__}
        return Job(**known), None if raw["backup"] is None else str(raw["backup"])
    except FileNotFoundError:
        return None
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        raise UserError(
            f"{journal_file(home)} ist unlesbar ({error}). Ein Update wurde unterbrochen: "
            "`arr status` zeigt, was läuft. Läuft alles, die Datei löschen."
        ) from None


# --- the update ----------------------------------------------------------------------------------


def update(
    ctx: Context, name: str, wanted: str = "", request: str = "", report: Report = _quiet
) -> Job:
    """Bring one app to ``wanted`` (empty: the newest release). Never raises for what can go wrong
    on the way: the result says it. The caller holds ``alone`` and has called ``recover``."""
    job = Job(app=name, new=wanted, id=request, started_at=now())
    why = None
    try:
        _write_journal(ctx.home, job, None)
        report(job)
        image = _check(ctx, job)
        _next(job, "pull", report)
        _pull(ctx, job, image)
    except Stop as stop:
        why = stop
    except (OSError, UserError) as error:
        full = isinstance(error, OSError) and error.errno == errno.ENOSPC
        why = Stop("no_space" if full else "pull_failed", str(error))
    if why:
        journal_file(ctx.home).unlink(missing_ok=True)
        return finish(job, "failed", report, why)
    return _switch(ctx, job, report)


def _next(job: Job, step: str, report: Report) -> None:
    job.step = step
    report(job)


def finish(job: Job, state: str, report: Report, why: Optional[Stop] = None) -> Job:
    """The end of a job, with the reason if it did not go well."""
    job.state, job.finished_at = state, now()
    if why:
        job.code, job.detail = why.code, why.detail[-2000:]
    report(job)
    return job


def _check(ctx: Context, job: Job) -> str:
    """Everything that can be said before anything happens. Returns the image to load."""
    home = ctx.home
    state, env = home.load_state(), home.env()
    if job.app not in updatable(state.services()):
        raise Stop("not_installed")
    svc = SERVICES[job.app]
    job.old = env.get(svc.version_env, "")
    current = parse(job.old)
    if current is None:
        raise Stop("custom_image", f"{svc.version_env}={job.old}")
    published = known_releases(home, job.app, job.new) if job.id else releases(job.app)
    if not job.new and published:
        job.new = published[0]
    numbers = parse(job.new)
    if numbers is None or job.new not in published:
        raise Stop("unknown_version", job.new)
    if numbers <= current:
        raise Stop("not_newer", f"{job.old} → {job.new}")
    used = ctx.docker.service_image(job.app)
    if used != svc.image_at(job.old):
        raise Stop("custom_image", used)
    try:
        nas.require_mounted(nas.System(), state.nas)
    except UserError as error:
        raise Stop("nas_missing", str(error)) from None
    return svc.image_at(job.new)


def _pull(ctx: Context, job: Job, image: str) -> None:
    problem = ctx.docker.pull(image)
    if problem:
        lower = problem.lower()
        missing = "manifest unknown" in lower or "not found" in lower
        raise Stop("image_missing" if missing else "pull_failed", problem)
    needed = files.size_of(_settings(ctx.home, job.app)) + SPARE
    free = shutil.disk_usage(ctx.home.path).free
    if free < needed:
        raise Stop("no_space", f"{free // 10**6} MB frei, {needed // 10**6} MB nötig")


def _settings(home: Home, name: str) -> Path:
    return config_folders(name, home.config_root)[0]


def _set_version(home: Home, name: str, version: str) -> None:
    """Only this line of ``.env`` changes; the file stays with whom it belongs to."""
    env = home.env()
    env[SERVICES[name].version_env] = version
    before = home.env_file.stat()
    home.save_env(env)
    if os.geteuid() == 0:
        os.chown(home.env_file, before.st_uid, before.st_gid)


def _up(ctx: Context, name: str) -> None:
    ctx.docker.compose("up", "-d", "--no-deps", name, capture=True)


def _switch(ctx: Context, job: Job, report: Report) -> Job:
    home, name = ctx.home, job.app
    _write_journal(home, job, "")
    _next(job, "backup", report)
    try:
        ctx.docker.compose("stop", name, capture=True)
        backup = _copy_settings(home, job, job.old)
    except (OSError, UserError) as error:
        return _undo_backup(ctx, job, report, Stop("backup_failed", str(error)))
    _write_journal(home, job, str(backup))
    try:
        _next(job, "start", report)
        _set_version(home, name, job.new)
        try:
            _up(ctx, name)
        except UserError as error:
            raise Stop("start_failed", str(error)) from None
        _next(job, "verify", report)
        _wait_until_well(ctx, name)
    except Stop as why:
        return _roll_back(ctx, job, backup, report, why)
    except OSError as error:
        return _roll_back(ctx, job, backup, report, Stop("start_failed", str(error)))
    journal_file(home).unlink()
    for old in backups(home, name)[:-KEEP]:
        with contextlib.suppress(OSError):
            files.remove_folder(old)
    return finish(job, "done", report)


def _copy_settings(home: Home, job: Job, version: str) -> Path:
    """Copy the settings of the (stopped) app, as ``version`` left them. The copy gets its name
    when it is complete."""
    place = folder(home) / job.app / "backups"
    ensure_folder(place.parent, 0o700)
    ensure_folder(place, 0o700)  # it holds keys and passwords
    target = place / f"{datetime.now():%Y-%m-%d-%H%M%S}-{version}"
    partial = target.with_name(target.name + ".partial")
    files.copy_folder(_settings(home, job.app), partial)
    files.move(partial, target)
    return target


def _drop_partial(home: Home, name: str) -> None:
    for left in (folder(home) / name / "backups").glob("*.partial"):
        with contextlib.suppress(OSError):
            files.remove_folder(left)


def _undo_backup(ctx: Context, job: Job, report: Report, why: Stop) -> Job:
    """The settings could not be copied. Nothing was replaced: start the old version again."""
    _drop_partial(ctx.home, job.app)
    # Was arr cut off, Docker may still be busy stopping the app: "up" would find it running and
    # leave it alone. This one waits until it has stopped.
    with contextlib.suppress(UserError):
        ctx.docker.compose("stop", job.app, capture=True)
    try:
        _up(ctx, job.app)
        _wait_until_well(ctx, job.app)
        state = "failed"
    except (UserError, Stop) as error:
        said = f"{WORDS[error.code]} {error.detail}" if isinstance(error, Stop) else error
        why.detail, state = f"{why.detail}\n{said}", "broken"
    journal_file(ctx.home).unlink(missing_ok=True)
    return finish(job, state, report, why)


def _roll_back(ctx: Context, job: Job, backup: Path, report: Report, why: Stop) -> Job:
    """Put the settings back and start the old version. The copy stays until that has worked, so
    this can be done again from the start if it is cut off."""
    home, name = ctx.home, job.app
    _next(job, "rollback", report)
    if why.code != "interrupted":
        why.detail = _keep_log(ctx, job, why.detail)
    try:
        ctx.docker.compose("stop", name, capture=True)
        _set_version(home, name, job.old)
        _put_back(home, name, backup)
        _up(ctx, name)
        _wait_until_well(ctx, name)
    except (OSError, UserError, Stop) as error:
        reason = f"{WORDS.get(error.code, '')} {error.detail}" if isinstance(error, Stop) else error
        why.detail = f"{why.detail}\nZurück zu {job.old}: {reason}\nSicherung: {backup}"
        journal_file(home).unlink(missing_ok=True)
        return finish(job, "broken", report, why)
    journal_file(home).unlink(missing_ok=True)
    with contextlib.suppress(OSError):  # the same as what is in its place now
        files.remove_folder(backup)
    return finish(job, "rolled_back", report, why)


def _put_back(home: Home, name: str, backup: Path) -> None:
    """The copy takes the place of the settings that the new version may have changed."""
    current = _settings(home, name)
    fresh = current.with_name(f".{current.name}.arr-new")
    aside = current.with_name(f".{current.name}.arr-old")
    files.remove_folder(fresh)
    files.copy_folder(backup, fresh)
    files.remove_folder(aside)
    if current.exists():  # not there: cut off between the two moves
        files.move(current, aside)
    files.move(fresh, current)
    files.remove_folder(aside)


def _keep_log(ctx: Context, job: Job, detail: str) -> str:
    """The log of the version that failed goes with its container: keep it in a file, and the end
    of it for the app to show."""
    text = ctx.docker.logs(job.app, 400)
    if not text.strip():
        return detail
    file = folder(ctx.home) / job.app / f"{job.new}.log"
    with contextlib.suppress(OSError):
        envfile.write(file, text)
    end = "\n".join(text.strip().splitlines()[-12:])
    return f"{detail}\n{end}".strip()


def _wait_until_well(ctx: Context, name: str) -> None:
    """Until the container answers and keeps running. It counts as crashed when Docker had to start
    it again three times, and as not healthy when its time is up. A container that says "unhealthy"
    gets the rest of its time: it may still be busy with its database."""
    address = f"http://127.0.0.1:{SERVICES[name].published_port}"
    deadline = time.monotonic() + HEALTHY_WITHIN
    good, state, health = 0, "", ""
    first: Optional[int] = None  # a container that was there before may have a past
    before = 0
    while time.monotonic() < deadline:
        time.sleep(STEP)
        state, health = ctx.docker.container_state(name) or ("missing", "")
        restarts = ctx.docker.restarts(name)
        if first is None:
            first = restarts
        restarts -= first
        if restarts >= 3 or state in ("exited", "dead", "missing"):
            raise Stop("crashed", f"Container: {state}, Neustarts: {restarts}")
        well = state == "running" and restarts == before
        before = restarts
        good = good + 1 if well and (health == "healthy" or _answers(address)) else 0
        if good >= STEADY:
            return
    raise Stop("not_healthy", f"Container: {state}, {health or 'ohne Healthcheck'}")


def _answers(address: str) -> bool:
    try:
        Http(address, timeout=3).get("/healthz")
    except HttpError:
        return False
    return True


# --- after a break -------------------------------------------------------------------------------


def recover(ctx: Context, report: Report = _quiet) -> Optional[Job]:
    """Put right an update that was cut off. Does the new version run by now, the update is done;
    else it goes back to the version and the settings from before. ``None`` if there is nothing to
    do. The caller holds ``alone``."""
    home = ctx.home
    found = _read_journal(home)
    if found is None:
        return None
    job, backup = found
    why = Stop("interrupted")
    if backup is None:  # nothing had stopped yet
        journal_file(home).unlink()
        return finish(job, "failed", report, why)
    if not backup:
        return _undo_backup(ctx, job, report, why)
    if summary(home).get(job.app) == job.new:
        try:
            _next(job, "start", report)
            _up(ctx, job.app)
            _next(job, "verify", report)
            _wait_until_well(ctx, job.app)
            journal_file(home).unlink()
            return finish(job, "done", report)
        except (OSError, UserError, Stop) as error:
            why.detail = error.detail if isinstance(error, Stop) else str(error)
        try:
            # Nobody knows how long ago that was: what the app has now is kept as well.
            ctx.docker.compose("stop", job.app, capture=True)
            _copy_settings(home, job, job.new)
        except (OSError, UserError) as error:
            why.detail = f"{why.detail}\n{error}"
    return _roll_back(ctx, job, Path(backup), report, why)


def hold(home: Home, name: str, fixed: bool) -> None:
    """``fixed``: ``arr update`` leaves the app on its version. Else it follows the newest."""
    state = home.load_state()
    if (name in state.fixed) == fixed:
        return
    state.fixed = [n for n in state.fixed if n != name] + ([name] if fixed else [])
    home.save_state(state)


def summary(home: Home) -> Dict[str, str]:
    """The installed version of each app that can be updated by itself."""
    env = home.env()
    return {
        name: env.get(SERVICES[name].version_env, "")
        for name in updatable(home.load_state().services())
    }
