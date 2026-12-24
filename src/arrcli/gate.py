"""Two servers, one of them runs the services: may this one start them?

Docker starts containers again by itself, after a crash and after a reboot. For a pair (``arr
pair``) that would be wrong: after a power cut the other server may have taken over long ago. So
every container of a paired server mounts an empty folder, the gate, and Docker refuses to start a
container whose folder is missing. It lies in ``/run``, which is empty after every reboot, and only
the watcher (``pairwatch.py``) makes it, while this server has the lead.

The same empty folder hides the one that the two servers share on the NAS. It is in the media
folder, and whoever may write in there can make a mess of the pair: so no service gets to see it.

This file knows nothing of the rest of arr, so that everybody can ask it.
"""

from __future__ import annotations

import contextlib
import json
import os
from pathlib import Path, PurePosixPath
from typing import Dict, Iterable, List, Sequence, Tuple

from arrcli.ui import UserError

FOLDER = ".arr-pair"
"""In the folder of arr: the key of the pair, what is known of the copies. Never in a backup and
never in a copy: it says who this server is. In the media folder: what the two servers share."""
OVERRIDE = "compose.pair.yaml"
INSIDE = "/run/arr-pair"
"""Where the containers see the gate. There is nothing in it."""

HIDDEN_FILE = "hidden.json"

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


# --- the folder on the NAS ------------------------------------------------------------------------


def may_look(media: str) -> bool:
    """Can root see what is in the media folder? Not every NAS lets root in."""
    try:
        os.lstat(Path(media) / FOLDER)
    except FileNotFoundError:
        pass
    except OSError:
        return False
    return True


def hide(media: str, sources: Iterable[str]) -> None:
    """Remember under which of these folders of the server somebody would find the folder of the
    pair: ``override`` puts something over it there. Only if it is there and root can see it, or
    Docker could not start the container, or would make a new folder on the NAS."""
    folder = os.path.realpath(Path(media) / FOLDER)
    found: Dict[str, str] = {}
    if media and os.path.isdir(folder):
        for source in sources:
            with contextlib.suppress(ValueError):
                inner = PurePosixPath(folder).relative_to(os.path.realpath(source))
                found[source] = str(inner)
    if found == hidden():
        return
    run_folder().mkdir(parents=True, exist_ok=True)
    temporary = run_folder() / (HIDDEN_FILE + ".new")
    temporary.write_text(json.dumps(found), encoding="utf-8")
    temporary.chmod(0o644)  # whoever may work with Docker needs the same file for compose
    os.replace(temporary, run_folder() / HIDDEN_FILE)


def hidden() -> Dict[str, str]:
    """``{"/mnt/nas": ".arr-pair", "/mnt": "nas/.arr-pair"}``"""
    try:
        return dict(json.loads((run_folder() / HIDDEN_FILE).read_text(encoding="utf-8")))
    except (OSError, ValueError):
        return {}


# --- for compose ----------------------------------------------------------------------------------


def override(services: Dict[str, Sequence[Tuple[str, str]]]) -> str:
    """A compose file that adds the gate to these services. For each there is what it mounts of
    this server: ``("/mnt/nas", "/data")``. ``create_host_path: false`` is what makes Docker refuse
    instead of making the folder itself."""
    lines: List[str] = [
        "# Written by arr for a pair of servers (arr pair). Do not edit.",
        "# Without the folder below Docker starts none of these containers. It is empty, and also",
        "# hides the folder that both servers share on the NAS.",
        "services:",
    ]
    inside = hidden()
    for name, mounts in services.items():
        over = [
            str(PurePosixPath(at) / inside[source]) for source, at in mounts if source in inside
        ]
        taken = [at for _source, at in mounts]
        lines += [f"  {name}:", "    volumes:"]
        for target in dict.fromkeys([INSIDE, *(path for path in over if path not in taken)]):
            lines += [
                "      - type: bind",
                f"        source: {_quoted(str(gate()))}",
                f"        target: {_quoted(target)}",
                "        read_only: true",
                "        bind:",
                "          create_host_path: false",
            ]
    return "\n".join(lines) + "\n"


def _quoted(text: str) -> str:
    """For YAML, and compose must not see a variable in it."""
    return json.dumps(text).replace("$", "$$")
