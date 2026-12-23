"""Finding the API key, port and URL base of a service in its own config folder.

The services write their key into a file in their config folder (``config.xml`` of Radarr,
Sonarr and Prowlarr, ``sabnzbd.ini``, Bazarr's ``config.yaml``, Seerr's ``settings.json``);
Jellyfin keeps its API keys in a SQLite database. Only reading happens here, a file is never
changed. Nothing in this module logs or prints a key.
"""

from __future__ import annotations

import configparser
import json
import re
import sqlite3
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Dict, Iterable, Optional

from arrcli.catalog import SERVICES


@dataclass
class Found:
    name: str
    api_key: str = ""
    port: int = 0
    url_base: str = ""
    """Path prefix the service runs under (``/radarr``), without a slash at the end."""
    path: str = ""
    problem: str = ""
    """Why there is no key: the file is missing, has no key, cannot be read."""

    @property
    def ok(self) -> bool:
        return bool(self.api_key)


def _base(value: Optional[str]) -> str:
    value = (value or "").strip().strip("/")
    return f"/{value}" if value else ""


def _int(value: Optional[str]) -> int:
    try:
        return int((value or "").strip())
    except ValueError:
        return 0


def unreadable(path: Path, error: Exception) -> str:
    """Why a config file cannot be read; a missing one usually means "never started"."""
    if isinstance(error, FileNotFoundError):
        return f"{path.name} nicht lesbar: gibt es noch nicht (der Dienst lief noch nie?)"
    return f"{path.name} nicht lesbar: {error}"


def read_arr_xml(name: str, path: Path) -> Found:
    """Radarr, Sonarr, Prowlarr: ``<Config><ApiKey>…</ApiKey><Port>…</Port>``."""
    try:
        root = ET.parse(path).getroot()
    except (OSError, ET.ParseError) as error:
        return Found(name, path=str(path), problem=unreadable(path, error))
    key = (root.findtext("ApiKey") or "").strip()
    if not key:
        return Found(name, path=str(path), problem=f"kein <ApiKey> in {path.name}")
    return Found(
        name,
        api_key=key,
        port=_int(root.findtext("Port")),
        url_base=_base(root.findtext("UrlBase")),
        path=str(path),
    )


def _ini_misc(text: str) -> Dict[str, str]:
    """The ``[misc]`` section of ``sabnzbd.ini``. configparser cannot read the file (it has
    nested ``[[…]]`` sections), so the section is cut out by hand."""
    values: Dict[str, str] = {}
    inside = False
    for line in text.splitlines():
        stripped = line.strip()
        if re.match(r"^\[[^\[]", stripped):
            inside = stripped.lower() == "[misc]"
            continue
        if inside and "=" in stripped and not stripped.startswith(("#", ";")):
            key, _, value = stripped.partition("=")
            values[key.strip().lower()] = value.strip().strip("\"'")
    return values


def read_sabnzbd(name: str, path: Path) -> Found:
    try:
        misc = _ini_misc(path.read_text(encoding="utf-8", errors="replace"))
    except OSError as error:
        return Found(name, path=str(path), problem=unreadable(path, error))
    if not misc.get("api_key"):
        return Found(name, path=str(path), problem=f"kein api_key in {path.name}")
    return Found(
        name,
        api_key=misc["api_key"],
        port=_int(misc.get("port")),
        url_base=_base(misc.get("url_base")),
        path=str(path),
    )


def read_bazarr(name: str, path: Path) -> Found:
    """``config/config.yaml`` (``auth: apikey:``); older versions have ``config.ini``."""
    candidates = [path, path.with_name("config.ini")]
    for candidate in candidates:
        if not candidate.exists():
            continue
        try:
            text = candidate.read_text(encoding="utf-8", errors="replace")
        except OSError as error:
            return Found(name, path=str(candidate), problem=f"{candidate.name}: {error}")
        values = _bazarr_ini(text) if candidate.suffix == ".ini" else _bazarr_yaml(text)
        if values.get("apikey"):
            return Found(
                name,
                api_key=values["apikey"],
                port=_int(values.get("port")),
                url_base=_base(values.get("base_url")),
                path=str(candidate),
            )
        return Found(name, path=str(candidate), problem=f"kein apikey in {candidate.name}")
    return Found(name, path=str(path), problem=f"{path.name} nicht gefunden")


def _bazarr_yaml(text: str) -> Dict[str, str]:
    """Only the three values needed, found without a YAML library: top-level section names are
    lines without indentation, values sit one level below."""
    out: Dict[str, str] = {}
    section = ""
    for line in text.splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if not line.startswith((" ", "\t")):
            section = line.split(":", 1)[0].strip()
            continue
        key, _, value = line.strip().partition(":")
        value = value.strip().strip("\"'")
        if section == "auth" and key == "apikey":
            out["apikey"] = value
        elif section == "general" and key in ("port", "base_url"):
            out[key] = value
    return out


def _bazarr_ini(text: str) -> Dict[str, str]:
    parser = configparser.ConfigParser(interpolation=None)
    try:
        parser.read_string(text)
    except configparser.Error:
        return {}
    return {
        "apikey": parser.get("auth", "apikey", fallback=""),
        "port": parser.get("general", "port", fallback=""),
        "base_url": parser.get("general", "base_url", fallback=""),
    }


def read_seerr(name: str, path: Path) -> Found:
    try:
        settings = json.loads(path.read_text(encoding="utf-8"))
        main = settings.get("main", {})
    except (OSError, ValueError) as error:
        return Found(name, path=str(path), problem=unreadable(path, error))
    key = str(main.get("apiKey") or "").strip()
    # The key is there from the first start, but Seerr refuses it until a person has gone through
    # its setup (they become its first user).
    if not key or settings.get("public", {}).get("initialized") is False:
        todo = "dort zuerst Jellyfin wählen, dann `arr connect seerr`"
        return Found(name, path=str(path), problem=f"noch nicht eingerichtet ({todo})")
    return Found(name, api_key=key, path=str(path))


def read_jellyfin(name: str, path: Path) -> Found:
    """Jellyfin's own database. A key made for arr or Filmarr wins, else the newest one. The image
    that arr uses (linuxserver) keeps it in ``data/data/``, Jellyfin's own image in ``data/``."""
    if not path.exists():
        path = path.parent.parent / path.name
    if not path.exists():
        return Found(name, path=str(path), problem=f"{path.name} nicht gefunden")
    rows = None
    error: Optional[Exception] = None
    for query in ("mode=ro", "immutable=1"):
        try:
            with sqlite3.connect(f"file:{path}?{query}", uri=True, timeout=5) as db:
                rows = db.execute(
                    "SELECT Name, AccessToken FROM ApiKeys ORDER BY DateCreated DESC"
                ).fetchall()
            break
        except sqlite3.Error as exc:
            error = exc
    if rows is None:
        return Found(name, path=str(path), problem=f"Datenbank nicht lesbar: {error}")
    if not rows:
        return Found(name, path=str(path), problem="Jellyfin hat noch keinen API-Key")
    for key_name, token in rows:
        if str(key_name).lower() in ("arr", "filmarr"):
            return Found(name, api_key=token, path=str(path))
    return Found(name, api_key=rows[0][1], path=str(path))


# name -> (relative file in the config folder, reader)
READERS: Dict[str, tuple[str, Callable[[str, Path], Found]]] = {
    "radarr": ("config.xml", read_arr_xml),
    "sonarr": ("config.xml", read_arr_xml),
    "radarr4k": ("config.xml", read_arr_xml),
    "sonarr4k": ("config.xml", read_arr_xml),
    "prowlarr": ("config.xml", read_arr_xml),
    "sabnzbd": ("sabnzbd.ini", read_sabnzbd),
    "bazarr": ("config/config.yaml", read_bazarr),
    "seerr": ("settings.json", read_seerr),
    "jellyfin": ("data/data/jellyfin.db", read_jellyfin),
}


def discover(
    config_root: Path, names: Iterable[str], dirs: Optional[Dict[str, Path]] = None
) -> Dict[str, Found]:
    """Read every service in ``names`` that has a reader. ``dirs`` overrides the folder of a
    service (default ``<config_root>/<name>``)."""
    dirs = dirs or {}
    found: Dict[str, Found] = {}
    for name in names:
        if name not in READERS:
            continue
        relative, reader = READERS[name]
        folder = dirs.get(name, config_root / name)
        result = reader(name, folder / relative)
        if not result.port and name in SERVICES:
            result.port = SERVICES[name].port
        found[name] = result
    return found
