"""Radarr and Sonarr in the files of Unpackerr and Recyclarr.

The two have no API for their settings, only files. They belong to the person: arr adds what is
missing and leaves the rest as it is. The files are in a folder where the services write too, and
arr is root: no link is followed (``files.py``).
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from arrcli import files

THERE = "there"
"""It is entered, as arr would enter it now."""
OTHER = "other"
"""It is entered with another address or key."""
DONE = "done"
"""arr entered it (or would, in a dry run)."""

Written = str
"""One of the three."""

MAX_SIZE = 4 * 1024 * 1024


def _read(path: Path) -> Optional[str]:
    data = files.read(path, MAX_SIZE)
    return None if data is None else data.decode("utf-8")


def _write(path: Path, text: str) -> None:
    """For the one the folder belongs to, who is the only one to read it: there are keys in it."""
    info = path.parent.stat()
    owner = (info.st_uid, info.st_gid) if os.geteuid() == 0 else None
    files.replace(path, text.encode("utf-8"), 0o600, owner)


# --- Unpackerr -------------------------------------------------------------------------------

UNPACKERR_FILE = "unpackerr.conf"
UNPACKERR_START = """\
# Unpackerr. arr has written this file once; `arr connect` adds Radarr and Sonarr at the end if they
# are missing. Everything else is yours: https://unpackerr.zip/docs/install/configuration
# After a change: arr restart unpackerr

[webserver]
## Its web page is off. To see it, listen on "0.0.0.0:5656", set a password and publish the port in
## compose.custom.yaml.
listen_addr = ""
"""
DOWNLOADS = "/data/downloads/torrents"
_TABLE = re.compile(r"^[ \t]*\[+[ \t]*([^\]\n]+?)[ \t]*\]+[ \t]*(?:#.*)?$", re.MULTILINE)


def start_unpackerr(folder: Path) -> None:
    """The file for the first start: without one Unpackerr makes its own, with a web page on."""
    if not os.path.lexists(folder / UNPACKERR_FILE):
        _write(folder / UNPACKERR_FILE, UNPACKERR_START)


def _tables(text: str) -> List[Tuple[str, int, int]]:
    """``(name, start, end)`` of every table in the file, without its header."""
    heads = list(_TABLE.finditer(text))
    ends = [head.start() for head in heads[1:]] + [len(text)]
    return [(head[1].replace('"', ""), head.end(), end) for head, end in zip(heads, ends)]


def _value(body: str, name: str) -> str:
    found = re.search(rf"""^[ \t]*{name}[ \t]*=[ \t]*["']([^"'\n]*)["']""", body, re.MULTILINE)
    return found[1] if found else ""


def unpackerr(folder: Path, name: str, url: str, key: str, force: bool, dry: bool) -> Written:
    text = _read(folder / UNPACKERR_FILE)
    if text is None:
        text = UNPACKERR_START
    kind = "radarr" if name.startswith("radarr") else "sonarr"
    for table, start, end in _tables(text):
        if not table.startswith(f"{kind}."):
            continue
        body = text[start:end]
        have = _value(body, "url").rstrip("/"), _value(body, "api_key")
        if table != f"{kind}.{name}" and have[0] != url:
            continue  # another Radarr of the person
        if have == (url, key):
            return THERE
        if not force:
            return OTHER
        for field, value in (("url", url), ("api_key", key)):
            body = re.sub(rf"^[ \t]*{field}[ \t]*=.*\n?", "", body, flags=re.MULTILINE)
            body = f'\n{field} = "{value}"' + body
        text = text[:start] + body + text[end:]
        break
    else:
        text = text.rstrip("\n") + (
            f'\n\n[{kind}.{name}]\nurl = "{url}"\napi_key = "{key}"\npaths = ["{DOWNLOADS}"]\n'
        )
    if not dry:
        _write(folder / UNPACKERR_FILE, text)
    return DONE


# --- Recyclarr -------------------------------------------------------------------------------

SECRETS_FILE = "secrets.yml"
PROFILES: Dict[str, List[Tuple[str, str]]] = {
    "radarr": [
        ("2b90e905c99490edc7c7a5787443748b", "[German] HD Bluray + WEB"),
        ("27cc3d153c0a799fd139ef1ff4c4cc42", "[German] UHD Bluray + WEB"),
        ("d1d67249d3890e49bc12e275d989a7e9", "HD Bluray + WEB"),
    ],
    "sonarr": [
        ("dca7e5e9e99c703bcbdaaa471dd40e98", "[German] HD Bluray + WEB"),
        ("3b0fa37fddaaefc931b75f2889d4b4f5", "[German] UHD Bluray + WEB"),
        ("72dae194fc92bf828f32cde7744e51a1", "WEB-1080p"),
    ],
    "radarr4k": [
        ("27cc3d153c0a799fd139ef1ff4c4cc42", "[German] UHD Bluray + WEB"),
        ("64fb5f9858489bdac2af690e27c8f42f", "UHD Bluray + WEB"),
    ],
    "sonarr4k": [("3b0fa37fddaaefc931b75f2889d4b4f5", "[German] UHD Bluray + WEB")],
}
"""Profiles of the TRaSH guides: the first one is on, the others are there to choose from."""


def _config(name: str) -> str:
    kind = "radarr" if name.startswith("radarr") else "sonarr"
    first, *others = [f"- trash_id: {ident}  # {title}" for ident, title in PROFILES[name]]
    return "\n".join([
        "# Recyclarr. arr has written this file once, from here on it is yours. Every night the",
        "# profiles below are brought into line with the TRaSH guides (https://trash-guides.info).",
        f"# All there are: docker exec recyclarr recyclarr list quality-profiles {kind}",
        "# What else is possible: https://recyclarr.dev/reference/configuration/",
        "# The profile „Filmarr“ belongs to Filmarr: do not name it here.",
        f"{kind}:",
        f"  {name}:  # address and API key are in secrets.yml (arr connect)",
        "    quality_profiles:",
        f"      {first}",
        *(f"      # {line}" for line in others),
        "",
    ])  # fmt: skip


def recyclarr(folder: Path, name: str, url: str, key: str, force: bool, dry: bool) -> Written:
    """The address and the key go into ``secrets.yml``, under names by which Recyclarr finds them
    for the instance ``name``. The first time that instance gets its file too."""
    text = _read(folder / SECRETS_FILE) or ""
    wanted = {f"{name}_base_url": url, f"{name}_api_key": key}
    have = {field: _line(text, field) for field in wanted}
    if have == wanted:
        return THERE
    known = any(value is not None for value in have.values())
    if known and not force:
        return OTHER
    if dry:
        return DONE
    for field, value in wanted.items():
        text = re.sub(rf"^{field}[ \t]*:.*\n?", "", text, flags=re.MULTILINE)
        text = (text.rstrip("\n") + f'\n{field}: "{value}"\n').lstrip("\n")
    own = folder / "configs" / f"{name}.yml"
    if not known and not os.path.lexists(own) and not os.path.lexists(folder / "recyclarr.yml"):
        info = folder.stat()
        files.make_folder(own.parent, (info.st_uid, info.st_gid) if os.geteuid() == 0 else None)
        _write(own, _config(name))
    _write(folder / SECRETS_FILE, text)
    return DONE


def _line(text: str, field: str) -> Optional[str]:
    found = re.search(rf"^{field}[ \t]*:[ \t]*(.*?)[ \t]*$", text, re.MULTILINE)
    return found[1].strip("\"'").rstrip("/") if found else None
