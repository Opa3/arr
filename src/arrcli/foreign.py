"""What a backup brings along that arr did not write: the person's own services, and links among
the settings.

A backup can lie for months on a NAS or a drive that others may write to. Whoever changes it there
could have ``arr restore`` start a container that owns the server. arr writes its own part anew
(``compose.yaml``), so what is left is ``compose.custom.yaml`` and a link in the place of a folder
that a container gets. Docker Compose itself reads the files here: a small reader of our own would
miss a trick of the format that compose knows.

``strange`` names everything a container could use to get out of its box. It lists what is harmless
and reports the rest, also what it has never heard of. No questions here: that is ``backupcli``.
"""

from __future__ import annotations

import contextlib
import os
from pathlib import Path
from typing import Any, Dict, List

from arrcli import backup
from arrcli.catalog import GLUETUN, SERVICES, SOCKET_NETWORK, SOCKET_PROXY

Config = Dict[str, Any]
"""``docker compose config --format json``."""

HARMLESS = {
    "attach", "command", "container_name", "cpu_count", "cpu_percent", "cpu_quota", "cpu_shares",
    "cpus", "cpuset", "depends_on", "dns", "dns_opt", "dns_search", "domainname", "entrypoint",
    "environment", "expose", "extra_hosts", "healthcheck", "hostname", "image", "init", "labels",
    "links", "logging", "mac_address", "mem_limit", "mem_reservation", "mem_swappiness",
    "memswap_limit", "platform", "ports", "profiles", "pull_policy", "read_only", "restart",
    "scale", "shm_size", "stdin_open", "stop_grace_period", "stop_signal", "tmpfs", "tty",
    "ulimits", "user", "working_dir", "cap_drop",
}  # fmt: skip
"""What a service may say about itself without getting more than any other container."""
_CLOCK = ("/etc/localtime", "/etc/timezone")


def strange(base: Config, full: Config, config: Path, media: Path) -> List[str]:
    """What ``full`` (with ``compose.custom.yaml``) has beyond ``base`` (without it) that gives a
    container more than arr gives its own ones, one line per service."""
    found = []
    before = base.get("services") or {}
    for name, service in sorted((full.get("services") or {}).items()):
        mine = before.get(name) or {}
        powerful = name == SOCKET_PROXY or bool(name in SERVICES and SERVICES[name].docker)
        notes = []
        for key, value in service.items():
            if value in (None, "", [], {}, False) or value == mine.get(key):
                continue
            if name in before and powerful:
                notes.append(f"{key} ist geändert, und der Dienst hat Docker-Zugang")
            else:
                notes += _notes(key, value, mine.get(key), full, config, media)
        if notes:
            title = "" if name in before else f" ({service.get('image') or 'eigenes Image'})"
            found.append(f"{name}{title}: {', '.join(dict.fromkeys(notes))}")
    return found


def _notes(key: str, value: Any, mine: Any, full: Config, config: Path, media: Path) -> List[str]:
    if key in HARMLESS:
        return []
    if key == "volumes":
        new = [mount for mount in value if mount not in (mine or [])]
        return [note for mount in new for note in _mount(mount, full, config, media)]
    if key == "networks":
        known = {str(net): (full.get("networks") or {}).get(net) or {} for net in value}
        names = {str(about.get("name") or net) for net, about in known.items()}
        drivers = {str(about.get("driver") or "bridge") for about in known.values()}
        special = sorted(names & {SOCKET_NETWORK, "host"}) + sorted(drivers - {"bridge"})
        return [f"kommt an das Netz {', '.join(special)}"] if special else []
    if key == "network_mode" and value in (f"service:{GLUETUN}", "none", "bridge"):
        return []
    if key == "security_opt" and all(str(v).startswith("no-new-privileges") for v in value):
        return []
    if key == "privileged":
        return ["darf alles auf diesem Server (privileged)"]
    shown = value if isinstance(value, (str, int)) else ", ".join(map(str, value))
    return [f"{key}: {str(shown)[:100]}"]


def _mount(mount: Dict[str, Any], full: Config, config: Path, media: Path) -> List[str]:
    kind, source = mount.get("type"), str(mount.get("source") or "")
    if kind == "volume":
        about = (full.get("volumes") or {}).get(source) or {}
        options = about.get("driver_opts") or {}
        if options or about.get("driver") not in (None, "local"):
            return [f"bekommt {options.get('device') or about.get('driver')}"]
        return []
    if kind == "tmpfs":
        return []
    if kind != "bind":
        return [f"bekommt {source or kind}"]
    path = Path(source)
    if any(path != folder and backup.inside(path, folder) for folder in (config, media)):
        return []
    if path == media or (source in _CLOCK and mount.get("read_only")):
        return []
    return [f"bekommt {source}"]


def strange_links(home: Path, config: Path) -> List[str]:
    """Links where a container or arr itself expects a folder or a file of its own, and that lead
    out of the backup: root would write to what they lead to. ``home`` and ``config`` are the two
    halves of what was just unpacked."""
    places = [home, *_between(home, config), config]
    with contextlib.suppress(OSError):
        places += [entry for entry in config.iterdir() if entry.is_dir() and not entry.is_symlink()]
    found = []
    for folder in dict.fromkeys(places):
        with contextlib.suppress(OSError):
            for entry in sorted(folder.iterdir()):
                real = Path(os.path.realpath(entry))
                inside = any(real.is_relative_to(os.path.realpath(top)) for top in (home, config))
                if entry.is_symlink() and not inside:
                    top = config if entry.is_relative_to(config) else home
                    found.append(f"{entry.relative_to(top)} führt nach {os.readlink(entry)}")
    return found


def _between(home: Path, config: Path) -> List[Path]:
    """The folders on the way from ``home`` to ``config``, if it is in there."""
    if not config.is_relative_to(home):
        return []
    return [folder for folder in config.parents if folder != home and folder.is_relative_to(home)]
