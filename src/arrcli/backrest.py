"""Backrest (the package ``backup``): backups of the settings by itself, every night.

Backrest gets no Docker access and does not run as root, and it does not read the settings where
the services write them: a database that is copied while a service writes to it is broken in the
backup. It reads ``backrest/settings``, a copy that arr keeps (``mirror.py``). Before each backup it
asks for a fresh one, with two small folders:

- ``/arr/inbox`` (may write): ``copy.sh`` puts a file ``request`` there, with a number in it.
- ``/arr/status`` (may only read): in ``answer`` arr says to which number, and how it went.

A systemd unit sees the request and runs ``arr backrest run`` as root (``backrestcli.py``). The
most that Backrest in the wrong hands can do here is to have the copy made once more.

What Backrest is told to do stands in its own ``config.json``. arr writes that once, with a login, a
place for the backups and a plan; after that it is the person's, who changes it on the web page.
"""

from __future__ import annotations

import json
import os
import re
import secrets
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from arrcli import bcrypt, files, prepare, proxy, systemd
from arrcli.catalog import BACKREST
from arrcli.config import Home, State, owner_of
from arrcli.safeupdate import ensure_folder
from arrcli.ui import UserError

USER = "arr"
REPO = "arr"
"""The name of the repository in Backrest, and its folder below ``BACKUP_ROOT``."""
SETTINGS = "/arr/settings"
"""Where Backrest sees the copy: under this path it is in every backup."""

REQUEST, ANSWER, PROBLEMS, DISK = "request", "answer", "problems", "disk"
REQUEST_ID = re.compile(r"^[0-9A-Za-z-]{8,64}$")

_SCHEMA = 7
"""The version of ``config.json`` that arr writes. A newer Backrest brings it up to date itself."""


# --- the folders ---------------------------------------------------------------------------------


def folder(home: Home) -> Path:
    return home.path / "backrest"


def settings(home: Home) -> Path:
    return folder(home) / "settings"


def index(home: Home) -> Path:
    """What the files looked like that are in the copy."""
    return folder(home) / "copied.json"


def inbox(home: Home) -> Path:
    return folder(home) / "inbox"


def status(home: Home) -> Path:
    return folder(home) / "status"


def root(env: Dict[str, str]) -> Path:
    """Where the backups are."""
    return Path(env["BACKUP_ROOT"])


def ensure_folders(home: Home, state: State, env: Dict[str, str]) -> List[str]:
    """Everything that has to be there before Docker starts Backrest. Returns what the person
    should know."""
    if BACKREST not in state.services():
        return []
    check_root(home, env)
    owner = owner_of(env)
    for path, mode in ((folder(home), 0o700), (settings(home), 0o700), (inbox(home), 0o700)):
        ensure_folder(path, mode)
    ensure_folder(status(home), 0o755)
    if os.geteuid() == 0:
        os.chown(settings(home), *owner)
        os.chown(inbox(home), *owner)
    for name, text in (("copy.sh", COPY), ("check.sh", CHECK)):
        files.replace(status(home) / name, text.encode("utf-8"))
    files.replace(folder(home) / "passwd", _passwd(owner).encode("utf-8"))
    if disk_missing(home, env):
        found = [NOT_THE_DISK.format(env["BACKUP_ROOT"])]
        _seed(home, env)
    else:
        found = _choose_repo(home, env)
        _seed(home, env)
        found += _new_place(home, env)
        found += _ensure_disk(home, env)
    return found + _switch_on(home)


def check_root(home: Home, env: Dict[str, str]) -> None:
    where = root(env).resolve()
    for name, other in (("arr", home.path), ("CONFIG_ROOT", proxy.config_root(home, env))):
        inner = other.resolve()
        if where == inner or inner in where.parents:
            raise UserError(
                f"BACKUP_ROOT: {where} liegt in dem Ordner, der gesichert wird ({name}: {inner}). "
                "Besser eine andere Platte oder das NAS: arr config set BACKUP_ROOT /…"
            )


def _passwd(owner: files.Owner) -> str:
    """Backrest runs as a number, and ``ssh`` (a backup to another server) refuses to work for a
    user without a name."""
    lines = ["root:x:0:0:root:/root:/bin/sh"]
    if owner[0] != 0:
        lines.append(f"arr:x:{owner[0]}:{owner[1]}:arr:/config:/bin/sh")
    return "\n".join(lines) + "\n"


# --- the drive with the backups ------------------------------------------------------------------


def _disk(home: Home) -> Tuple[str, str]:
    """The number of the drive, and where it was mounted. Empty: none known yet."""
    try:
        lines = (status(home) / DISK).read_text(encoding="utf-8").splitlines()
        return lines[0], lines[1]
    except (OSError, IndexError):
        return "", ""


def _mark(where: Path, number: str) -> Path:
    return where / f".arr-disk-{number}"


def drive(home: Home) -> str:
    """The number of the drive with the backups; empty if arr knows none yet."""
    return _disk(home)[0]


def is_here(env: Dict[str, str], number: str) -> bool:
    """Is ``BACKUP_ROOT`` the drive with this number?"""
    return _mark(root(env), number).is_dir()


def disk_missing(home: Home, env: Dict[str, str]) -> bool:
    """A drive that is not mounted leaves an empty folder, and the backups would go in there: so
    arr has put a mark on it. A folder and not a file: that can be made on a NAS too, which does
    not let root write (``prepare.create_folders``)."""
    number, where = _disk(home)
    return bool(number) and where == env["BACKUP_ROOT"] and not is_here(env, number)


def forget_disk(home: Home) -> None:
    """Take the drive that is there now for the right one."""
    (status(home) / DISK).unlink(missing_ok=True)


NOT_THE_DISK = (
    "{} ist nicht die Platte, auf der die Sicherungen liegen. Ist sie nicht eingehängt? Bis dahin "
    "sichert Backrest nichts. Ist das eine neue Platte: `sudo arr backrest accept`"
)


def _ensure_disk(home: Home, env: Dict[str, str]) -> List[str]:
    number, where = _disk(home)
    if where != env["BACKUP_ROOT"]:
        number = secrets.token_hex(8)
    owner = owner_of(env)
    new = [root(env) / repo(home), root(env) / "restored", _mark(root(env), number)]
    _created, warning = prepare.create_folders(new, [], *owner)
    text = f"{number}\n{env['BACKUP_ROOT']}\n"
    files.replace(status(home) / DISK, text.encode("utf-8"))
    if os.geteuid() == 0:
        for path in new[:2]:  # after another PUID
            if files.wrong_owner(path, owner):
                files.hand_over(path, owner)
    return [warning] if warning else []


def same_drive(home: Home, env: Dict[str, str]) -> bool:
    """A broken drive would take the settings and their backups with it."""
    try:
        here = proxy.config_root(home, env).stat().st_dev
        return root(env).stat().st_dev == here
    except OSError:
        return False


# --- what Backrest starts with -------------------------------------------------------------------


def repo(home: Home) -> str:
    """The folder of the repository below ``BACKUP_ROOT``."""
    return str((home.secrets().get(BACKREST) or {}).get("repo") or REPO)


def is_repo(path: Path) -> bool:
    """Does restic keep backups in this folder?"""
    try:
        return (path / "config").is_file() and (path / "keys").is_dir() and (path / "data").is_dir()
    except PermissionError:
        return True  # somebody's, and closed


def _choose_repo(home: Home, env: Dict[str, str]) -> List[str]:
    """Make up the login, and the key of the backups. A place with backups that this key does not
    open belongs to another installation, or to an earlier one: it stays as it is."""
    known = home.secrets()
    if (known.get(BACKREST) or {}).get("key"):
        return []
    name = next(n for n in _names() if not is_repo(root(env) / n))
    home.save_secrets({**known, BACKREST: {
        "user": USER, "password": secrets.token_urlsafe(18), "repo": name,
        "key": secrets.token_urlsafe(32),
    }})  # fmt: skip
    if name == REPO:
        return []
    return [
        f"In {root(env)} liegen schon Sicherungen einer anderen Installation. Sie bleiben, die "
        f"neuen kommen nach {root(env) / name}. Eine von dort zurückspielen: "
        f"`sudo arr restore {root(env) / REPO}`"
    ]


def _seed(home: Home, env: Dict[str, str]) -> None:
    """Write ``config.json``, if there is none: a login from the first start on, and the plan."""
    file = proxy.config_root(home, env) / BACKREST / "config.json"
    mine = home.secrets().get(BACKREST)
    if not mine or os.path.lexists(file):
        return
    text = json.dumps(config(mine), indent=2) + "\n"
    owner = owner_of(env) if os.geteuid() == 0 else None
    files.replace(file, text.encode("utf-8"), 0o600, owner)


def _new_place(home: Home, env: Dict[str, str]) -> List[str]:
    """Look whether the backups start anew here: another folder, another drive, another server.
    Backrest makes a repository only for an entry that has no ``guid`` yet (that of the repository
    it knows), and would fail every night. Backups that are here already have to be its own."""
    _number, before = _disk(home)
    where = root(env) / repo(home)
    if is_repo(where):
        if before in ("", env["BACKUP_ROOT"]):
            return []
        return [
            f"In {where} liegen schon Sicherungen, dort geht es weiter. Sind sie nicht von dieser "
            "Installation, kann Backrest sie nicht öffnen: dann BACKUP_ROOT auf einen anderen "
            "Ordner setzen."
        ]
    file = proxy.config_root(home, env) / BACKREST / "config.json"
    try:
        settings = json.loads(files.read(file, 4 * 1024 * 1024) or b"{}")
        known = [r for r in settings["repos"] if r["uri"] == f"/backups/{repo(home)}"]
        if not any([entry.pop("guid", None) for entry in known]):
            return []
    except (OSError, ValueError, KeyError, TypeError) as error:
        return [f"Die Einstellungen von Backrest ({file}) ließen sich nicht lesen: {error!r}"]
    text = json.dumps(settings, indent=2, ensure_ascii=False) + "\n"
    owner = owner_of(env) if os.geteuid() == 0 else None
    files.replace(file, text.encode("utf-8"), 0o600, owner)
    if before != env["BACKUP_ROOT"]:
        return []  # it is started again for the new folder
    return [
        f"In {root(env)} sind keine Sicherungen mehr. Backrest fängt dort neu an: "
        f"`sudo arr restart {BACKREST}`"
    ]


def _names() -> List[str]:
    return [REPO, *(f"{REPO}-{number}" for number in range(2, 100))]


def _at(cron: str) -> Dict[str, str]:
    return {"cron": cron, "clock": "CLOCK_LOCAL"}


def config(mine: Dict[str, Any]) -> Dict[str, Any]:
    """The settings of Backrest for a new installation."""
    return {
        "modno": 1,
        "version": _SCHEMA,
        "instance": "arr",
        "repos": [{
            "id": REPO,
            "uri": f"/backups/{mine['repo']}",
            "password": mine["key"],
            "autoInitialize": True,
            "autoUnlock": True,
            "prunePolicy": {"schedule": _at("0 5 1 * *"), "maxUnusedPercent": 10},
            "checkPolicy": {"schedule": _at("0 5 8 * *"), "readDataSubsetPercent": 5},
        }],
        "plans": [{
            "id": REPO,
            "repo": REPO,
            "paths": [SETTINGS],
            "schedule": _at("30 3 * * *"),
            "retention": {"policyTimeBucketed": {"daily": 7, "weekly": 4, "monthly": 6}},
            "hooks": [
                _hook("CONDITION_SNAPSHOT_START", "ON_ERROR_FATAL", "copy.sh"),
                _hook("CONDITION_SNAPSHOT_SUCCESS", "ON_ERROR_IGNORE", "check.sh"),
            ],
        }],
        "auth": {
            "disabled": False,
            "users": [{"name": mine["user"], "passwordBcrypt": bcrypt.hashed(mine["password"])}],
        },
    }  # fmt: skip


def _hook(when: str, on_error: str, script: str) -> Dict[str, Any]:
    return {
        "conditions": [when],
        "onError": on_error,
        "actionCommand": {"command": f"sh /arr/status/{script}"},
    }


COPY = """\
# Written by arr. Backrest runs this before each backup of the settings: it asks arr for a fresh
# copy and waits for it. If it fails there is no backup, and Backrest shows why.
fail() {
  echo "arr: $1"
  exit 1
}

read -r disk < /arr/status/disk || fail "arr hat hier noch nichts eingerichtet: sudo arr backrest"
[ -d "/backups/.arr-disk-$disk" ] ||
  fail "Die Platte mit den Sicherungen fehlt. Einhängen, dann: sudo arr restart backrest"

id="$(date +%s)-$$"
umask 077
echo "$id" > "/arr/inbox/.$id" && mv "/arr/inbox/.$id" /arr/inbox/request ||
  fail "/arr/inbox ist nicht beschreibbar."

waited=0
while [ "$waited" -lt 3600 ]; do
  sleep 2
  waited=$((waited + 2))
  who="" state="" text=""
  [ -r /arr/status/answer ] && read -r who state text < /arr/status/answer
  if [ "$who" = "$id" ]; then
    [ "$state" = "done" ] && exit 0
    [ "$state" = "failed" ] && fail "$text"
  elif [ "$waited" -ge 180 ] && [ -e /arr/inbox/request ]; then
    rm -f /arr/inbox/request
    fail "arr antwortet auf dem Server nicht. Nachsehen: sudo arr backrest"
  fi
done
fail "Die Kopie der Einstellungen dauert zu lange. Nachsehen: sudo arr backrest"
"""

CHECK = """\
# Written by arr. Backrest runs this after each backup of the settings: what arr could not copy
# properly shows up as an error next to it.
[ -s /arr/status/problems ] || exit 0
cat /arr/status/problems
exit 1
"""


# --- the request ---------------------------------------------------------------------------------


def take_request(home: Home) -> Optional[str]:
    """The number of the request. ``None``: there is none. Empty: what lies there is not one."""
    data = systemd.take(inbox(home), REQUEST, limit=100)
    if data is None:
        return None
    number = data.decode("ascii", "replace").strip()
    return number if REQUEST_ID.match(number) else ""


def answer(home: Home, number: str, state: str, text: str = "") -> None:
    """``running``, ``done`` or ``failed``, in one line."""
    line = " ".join(f"{number} {state} {text}".split()) + "\n"
    files.replace(status(home) / ANSWER, line.encode("utf-8"))


def last_answer(home: Home) -> Tuple[str, str, float]:
    """``(state, text, when)`` of the last copy; the state is empty if there was none."""
    file = status(home) / ANSWER
    try:
        parts = file.read_text(encoding="utf-8").strip().split(" ", 2)
        return parts[1], parts[2] if len(parts) > 2 else "", file.stat().st_mtime
    except (OSError, IndexError):
        return "", "", 0.0


def tell_problems(home: Home, problems: List[str]) -> None:
    text = "".join(f"arr: {line}\n" for line in problems)
    files.replace(status(home) / PROBLEMS, text.encode("utf-8"))


def last_problems(home: Home) -> List[str]:
    try:
        return (status(home) / PROBLEMS).read_text(encoding="utf-8").splitlines()
    except OSError:
        return []


def last_backup(home: Home, env: Dict[str, str]) -> float:
    """When the last backup on the drive was made (0: there is none, or arr cannot look)."""
    try:
        found = (root(env) / repo(home) / "snapshots").iterdir()
        return max((path.stat().st_mtime for path in found), default=0.0)
    except OSError:
        return 0.0


# --- systemd -------------------------------------------------------------------------------------


class Systemd(systemd.Watch):
    """The unit that waits for a request, and the one that makes the copy."""

    unit = "arr-backrest"
    note = "Backrest; `arr remove backup` removes it"

    def path_unit(self, home: Home) -> str:
        about = "Backrest asks for a copy of the settings"
        return systemd.path_text(about, self.note, [inbox(home) / REQUEST])

    def service_unit(self, home: Home) -> str:
        about = "copy the settings for Backrest"
        return systemd.service_text(about, self.note, home, "backrest run")


def _switch_on(home: Home) -> List[str]:
    """Nothing to say where there is no systemd: ``arr backrest`` does."""
    units = Systemd()
    if os.geteuid() != 0:
        return ["Ohne root hört niemand auf Backrest. Noch einmal mit sudo: sudo arr config apply"]
    if not units.available() or units.serves(home):
        return []
    problem = units.switch_on(home)
    if problem:
        return [f"systemd nimmt den Dienst für Backrest nicht an: {problem}"]
    return systemd.others_may_write(home)


def by_cron(home: Home) -> str:
    """The way without systemd."""
    return (
        "Hier läuft kein systemd. Damit Backrest eine Kopie der Einstellungen bekommt, diesen "
        "Befehl jede Minute als root starten lassen (cron): "
        f"{systemd.program()} --home {home.path} backrest run"
    )
