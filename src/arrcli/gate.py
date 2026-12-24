"""Two servers, one of them runs the services: may this one start them?

Docker starts containers again by itself, after a crash and after a reboot. For a pair (``arr
pair``) that would be wrong: after a power cut the other server may have taken over long ago. So
every container of a paired server mounts an empty folder, the gate, and Docker refuses to start a
container whose folder is missing. It lies in ``/run``, which is empty after every reboot, and only
the watcher (``pairwatch.py``) makes it, while this server has the lead.

This file knows nothing of the rest of arr, so that everybody can ask it.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Iterable, List

from arrcli.ui import UserError

FOLDER = ".arr-pair"
"""In the folder of arr: the key of the pair, what is known of the copies. Never in a backup and
never in a copy: it says who this server is."""
OVERRIDE = "compose.pair.yaml"
INSIDE = "/run/arr-pair"
"""Where the containers see the gate. There is nothing in it."""

OWN = ("MEDIA_ROOT", "CONFIG_ROOT", "NEWT_ID", "NEWT_SECRET")
"""What each server of a pair has for itself in ``.env``."""


def run_folder() -> Path:
    """What is only true until the next reboot (``ARR_PAIR_RUN`` for tests)."""
    return Path(os.environ.get("ARR_PAIR_RUN") or "/run/arr-pair")


def gate() -> Path:
    return run_folder() / "active"


def paired(home: Path) -> bool:
    return (home / FOLDER).is_dir()


def is_open() -> bool:
    return gate().is_dir()


def open_gate() -> None:
    for folder in (run_folder(), gate()):
        folder.mkdir(parents=True, exist_ok=True)
        folder.chmod(0o755)  # whatever the umask is: nobody else may open it


def close_gate() -> None:
    if gate().is_dir():
        gate().rmdir()


def require_open(home: Path) -> None:
    """Refuse on a paired server that does not have the lead."""
    if paired(home) and not is_open():
        raise UserError(
            "Dieser Server gehört zu einem Paar und ist gerade nicht dran: hier startet und ändert "
            "arr nichts, sonst liefe alles doppelt. Wer dran ist: `arr pair status`. "
            "Hierher holen: `sudo arr pair switch`"
        )


def require_single(home: Path, what: str) -> None:
    """Refuse what would pull the ground from under a pair."""
    if paired(home):
        raise UserError(
            f"Dieser Server gehört zu einem Paar, und {what} passt nicht dazu. Erst auflösen: "
            "`sudo arr pair leave`"
        )


def override(services: Iterable[str]) -> str:
    """A compose file that adds the gate to these services. ``create_host_path: false`` is what
    makes Docker refuse instead of making the folder itself."""
    lines: List[str] = [
        "# Written by arr for a pair of servers (arr pair). Do not edit.",
        "# Without the folder below Docker starts none of these containers.",
        "services:",
    ]
    for name in services:
        lines += [
            f"  {name}:",
            "    volumes:",
            "      - type: bind",
            f'        source: "{gate()}"',
            f'        target: "{INSIDE}"',
            "        read_only: true",
            "        bind:",
            "          create_host_path: false",
        ]
    return "\n".join(lines) + "\n"
