"""Getting the settings out of a restic repository, for ``arr restore``.

Backrest keeps its backups with restic, and any restic can read them. On a new server there is
neither, but there is Docker, and the image of Backrest has restic in it. Only reading happens here:
the repository is mounted read-only and the container has no network.
"""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Dict, Iterator, List

from arrcli import backrest
from arrcli.catalog import BACKREST, SERVICES
from arrcli.context import Context
from arrcli.ui import UserError

KEY_ENV = "ARR_BACKUP_KEY"
SHOWN = 10
"""So many backups are offered."""


def repository(path: Path) -> List[Path]:
    """The repositories in this folder: itself, or those one further down."""
    if backrest.is_repo(path):
        return [path]
    with contextlib.suppress(OSError):
        return sorted(p for p in path.iterdir() if p.is_dir() and backrest.is_repo(p))
    return []


@contextlib.contextmanager
def brought_back(ctx: Context, repo: Path, key: str, snapshot: str = "") -> Iterator[Path]:
    """The settings from one backup, in a folder that is gone afterwards."""
    found = _snapshots(repo, key)
    if not found:
        raise UserError(f"In {repo} ist keine Sicherung der Einstellungen von arr.")
    chosen = _choose(ctx, found, snapshot)
    ctx.console.say(f"Hole die Sicherung von {_when(chosen)} aus {repo} …")
    where = os.environ.get("TMPDIR") or "/var/tmp"
    folder = Path(tempfile.mkdtemp(prefix="arr-restore-", dir=where))
    try:
        if os.geteuid() == 0:
            os.chown(folder, *_owner(repo))
        _run(
            repo, key, "restore", str(chosen["id"]), "--path", backrest.SETTINGS,
            "--target", "/out", volumes=[f"{folder}:/out"],
        )  # fmt: skip
        yield folder
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def _snapshots(repo: Path, key: str) -> List[Dict[str, Any]]:
    """Only the backups of the settings, the newest first: the person may have plans of their own
    in the same repository."""
    text = _run(repo, key, "snapshots", "--json", "--path", backrest.SETTINGS)
    try:
        found = [dict(entry) for entry in json.loads(text) or []]
    except (ValueError, TypeError):
        raise UserError(f"restic antwortet nicht verständlich: {text[:200]}") from None
    return sorted(found, key=lambda entry: str(entry.get("time")), reverse=True)


def _choose(ctx: Context, found: List[Dict[str, Any]], wanted: str) -> Dict[str, Any]:
    c = ctx.console
    if wanted and wanted != "latest":
        fitting = [entry for entry in found if str(entry["id"]).startswith(wanted)]
        if len(fitting) != 1:
            raise UserError(f"Eine Sicherung {wanted} gibt es nicht. Da sind: {_ids(found)}")
        return fitting[0]
    if wanted or not c.interactive or len(found) == 1:
        return found[0]
    c.say("Welche Sicherung?")
    for number, entry in enumerate(found[:SHOWN], start=1):
        c.say(f"  {number:>2}) {_when(entry)}  ({str(entry['id'])[:8]})")
    if len(found) > SHOWN:
        c.dim(f"  Noch {len(found) - SHOWN} ältere: --snapshot KENNUNG (Backrest zeigt sie)")
    while True:
        answer = c.ask("Nummer", "1")
        if answer.isdigit() and 1 <= int(answer) <= min(SHOWN, len(found)):
            return found[int(answer) - 1]
        c.warn("Diese Nummer gibt es nicht.")


def _ids(found: List[Dict[str, Any]]) -> str:
    return ", ".join(f"{str(e['id'])[:8]} ({_when(e)})" for e in found[:SHOWN])


def _when(entry: Dict[str, Any]) -> str:
    return str(entry.get("time", ""))[:16].replace("T", " ")


def _owner(repo: Path) -> List[int]:
    """Whose the backups are: on a NAS root may not even read what belongs to somebody else."""
    info = (repo / "config").stat()
    return [info.st_uid, info.st_gid]


def _run(repo: Path, key: str, *args: str, volumes: List[str] = []) -> str:  # noqa: B006
    """restic in a container. The key goes by the environment: a command line is for everybody."""
    if any(ch in str(repo) for ch in ":"):
        raise UserError(f"{repo}: mit einem Doppelpunkt im Pfad kommt Docker nicht zurecht.")
    command = [
        "docker", "run", "--rm", "--network", "none", "--cap-drop", "ALL",
        "--security-opt", "no-new-privileges", "--env", "RESTIC_PASSWORD",
    ]  # fmt: skip
    if os.geteuid() == 0:
        command += ["--user", ":".join(map(str, _owner(repo)))]
    for volume in [f"{repo}:/repo:ro", *volumes]:
        command += ["--volume", volume]
    command += [
        "--entrypoint", "restic", SERVICES[BACKREST].image,
        "--repo", "/repo", "--no-lock", "--no-cache", "--quiet", *args,
    ]  # fmt: skip
    try:
        done = subprocess.run(
            command, capture_output=True, text=True, check=False,
            env={**os.environ, "RESTIC_PASSWORD": key},
        )  # fmt: skip
    except OSError as error:
        raise UserError(f"Docker ließ sich nicht starten: {error}") from None
    if done.returncode == 0:
        return done.stdout
    detail = (done.stderr or "").strip()
    if "wrong password" in detail or done.returncode == 12:
        raise UserError(
            f"Der Schlüssel passt nicht zu den Sicherungen in {repo}. Er stand auf dem Server, von "
            "dem sie sind, in `arr credentials` (Backrest)."
        )
    raise UserError(f"restic konnte {repo} nicht lesen: {detail or done.returncode}")
