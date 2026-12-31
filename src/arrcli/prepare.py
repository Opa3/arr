"""Getting a host ready: folders, owners, the values in ``.env``."""

from __future__ import annotations

import os
import secrets
import socket
import subprocess
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

from arrcli import files, providers, proxy, safeupdate, versions
from arrcli.catalog import CADDY, GLUETUN, SERVICES, settings_of, updatable
from arrcli.config import DEFAULT_SUBNET, Home, State, config_folders, owner_of
from arrcli.ui import UserError

# Folders inside the media folder that a service brings along (everything is mounted as /data).
MEDIA_DIRS = {
    "radarr": ["movies"],
    "jellyfin": ["movies", "tv"],
    "sonarr": ["tv"],
    "radarr4k": ["movies-4k"],
    "sonarr4k": ["tv-4k"],
    "bazarr": ["movies", "tv"],
    "tdarr": ["transcode"],
    "audiobookshelf": ["books"],
    "audioarr": ["books", "ebooks"],
    "qbittorrent": ["downloads/torrents"],
    "sabnzbd": ["downloads/usenet/complete", "downloads/usenet/incomplete"],
}


def own_addresses() -> List[str]:
    """The addresses of this host, as ``hostname -I`` lists them."""
    try:
        out = subprocess.run(["hostname", "-I"], capture_output=True, text=True, check=False)
    except OSError:
        return []
    return out.stdout.split()


def host_ip() -> str:
    """The first address of this host (like YAMS does)."""
    found = own_addresses()
    if found:
        return found[0]
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(("192.0.2.1", 9))  # no packet is sent
            return str(sock.getsockname()[0])
    except OSError:
        return "127.0.0.1"


def detect_timezone() -> str:
    env = os.environ.get("TZ")
    if env:
        return env
    try:
        text = Path("/etc/timezone").read_text(encoding="utf-8").strip()
        if text:
            return text
    except OSError:
        pass
    try:
        link = os.readlink("/etc/localtime")
        if "zoneinfo/" in link:
            return link.split("zoneinfo/", 1)[1]
    except OSError:
        pass
    return "UTC"


def detect_owner(username: str = "") -> Tuple[str, int, int]:
    """The user that owns the files: the one named, else the person who ran sudo, else the
    current user (as root: the first normal user, 1000)."""
    import pwd

    candidates = [username, os.environ.get("SUDO_USER", ""), ""]
    for name in candidates:
        if name:
            try:
                entry = pwd.getpwnam(name)
            except KeyError:
                if name == username:
                    raise UserError(f"Den Benutzer „{name}“ gibt es nicht.") from None
                continue
            return entry.pw_name, entry.pw_uid, entry.pw_gid
    uid = os.getuid()
    if uid != 0:
        entry = pwd.getpwuid(uid)
        return entry.pw_name, entry.pw_uid, entry.pw_gid
    return "", 1000, 1000


def newest_version(name: str, absent: Callable[[str], bool] = lambda image: False) -> str:
    """The newest release of an app; "" if GitHub does not say. Right after a release its image is
    still being built: ``absent`` says so, and the release before it is taken."""
    try:
        published = safeupdate.releases(name)
    except safeupdate.Stop:
        return ""
    svc = SERVICES[name]
    return next((v for v in published[:3] if not absent(svc.image_at(v))), "")


def default_env(
    state: State, home: Home, current: Dict[str, str], media_dir: str, puid: int, pgid: int, tz: str
) -> Dict[str, str]:
    """``.env`` with every value the compose file needs; what is there already stays."""
    values = dict(current)
    defaults = {
        "PUID": str(puid),
        "PGID": str(pgid),
        "TZ": tz,
        "MEDIA_ROOT": media_dir,
        "CONFIG_ROOT": str(home.path / "config"),
        "ARR_SUBNET": DEFAULT_SUBNET,
    }
    for name in updatable(state.services()):
        key = SERVICES[name].version_env
        if not values.get(key):
            defaults[key] = newest_version(name) or versions.FALLBACK[name]
    for key, value in defaults.items():
        if not values.get(key):
            values[key] = value
    if "searxng" in state.services():
        values.setdefault("SEARXNG_SECRET", secrets.token_hex(32))
    if GLUETUN in state.services():
        values.setdefault("VPN_PORT_FORWARDING", "on" if state.vpn_port_forwarding else "off")
        if not values.get("VPN_PROXY_PASSWORD"):
            values["VPN_PROXY_PASSWORD"] = secrets.token_urlsafe(18)
    if "homarr" in state.services():
        values.setdefault("HOMARR_SECRET_KEY", secrets.token_hex(32))  # 64 hex characters
    if "watchtower" in state.services():
        values.setdefault("WATCHTOWER_SCHEDULE", "0 17 4 * * *")  # every night at 04:17
    if "tdarr" in state.services():
        values.setdefault("TDARR_PASSWORD", secrets.token_urlsafe(18))
        values.setdefault("TDARR_API_KEY", "tapi_" + secrets.token_hex(16))
    if "recyclarr" in state.services():
        values.setdefault("RECYCLARR_PASSWORD", secrets.token_urlsafe(18))
        values.setdefault("RECYCLARR_KEY", secrets.token_hex(32))  # it wants 32 characters or more
    if "mousehole" in state.services():
        # Its web page only answers to the names listed here: the server's own address must be in.
        values.setdefault("MOUSEHOLE_ALLOWED_HOSTS", f"localhost,127.0.0.1,[::1],{host_ip()}")
        values.setdefault("MOUSEHOLE_AUTH_PASSWORD", secrets.token_urlsafe(18))
        # Offered under its own name: that name must be on the list too.
        values["MOUSEHOLE_ALLOWED_HOSTS"] = proxy.mousehole_hosts(
            state, values, values["MOUSEHOLE_ALLOWED_HOSTS"]
        )
    return values


NEEDED = ("MEDIA_ROOT", "PUID", "PGID")
"""What only the person knows (where the media are, and whose): arr has no default for it."""


def refresh_env(state: State, home: Home, env: Dict[str, str]) -> Dict[str, str]:
    """``.env`` of an installation with everything its services need now. A line that was taken
    out comes back with its default, where there is one."""
    puid, pgid = owner_of(env)
    if not env.get("MEDIA_ROOT"):
        raise UserError("In .env fehlt MEDIA_ROOT, der Medienordner: arr config set MEDIA_ROOT /…")
    tz = env.get("TZ") or detect_timezone()
    return default_env(state, home, env, env["MEDIA_ROOT"], puid, pgid, tz)


def settings_missing(state: State, env: Dict[str, str]) -> List[str]:
    """Settings of the installed services that they cannot start without and that are still
    empty (the Pangolin secret, the key of a Beszel hub)."""
    return [s.env for s in settings_of(state.services()) if s.required and not env.get(s.env)]


def vpn_missing(state: State, env: Dict[str, str]) -> List[str]:
    """Variables gluetun needs for this provider and VPN type that are still empty."""
    if not state.vpn_enabled:
        return []
    needed = ["VPN_SERVICE_PROVIDER"]
    wanted = providers.fields_for(env.get("VPN_SERVICE_PROVIDER", ""), state.vpn_type)
    needed += [field.env for field in wanted if field.required]
    return [key for key in needed if not env.get(key)]


def vpn_problem(state: State, env: Dict[str, str]) -> str:
    """Why the VPN settings cannot work, in words for the person; empty if they can."""
    if not state.vpn_enabled:
        return ""
    key = env.get("VPN_SERVICE_PROVIDER", "")
    provider = providers.find(key) if key else None
    if provider and state.vpn_type not in provider.types():
        possible = ", ".join(provider.types())
        return (
            f"{provider.title} kennt kein {state.vpn_type}. Möglich: {possible}. "
            f"Umstellen: arr vpn set --type {provider.types()[0]}"
        )
    missing = vpn_missing(state, env)
    if missing:
        return (
            f"Für das VPN fehlt: {', '.join(missing)}. Eintragen mit `arr config set NAME` "
            "(Geheimnisse fragt es ohne Echo) oder `arr vpn set --provider …`."
        )
    return ""


def folders(state: State, media_dir: Path, config_root: Path) -> Tuple[List[Path], List[Path]]:
    """``(media folders, config folders)`` the chosen services need."""
    media: List[Path] = []
    config: List[Path] = []
    for name in state.services():
        for sub in MEDIA_DIRS.get(name, []):
            path = media_dir / sub
            if path not in media:
                media.append(path)
        config += config_folders(name, config_root)
    if state.vpn_enabled:
        config.append(config_root / GLUETUN)
    if CADDY in state.services():
        config += [p for p in proxy.caddy_folders(config_root) if p not in config]
    return media, config


def _make_as(path: Path, puid: int, pgid: int) -> List[Path]:
    """``mkdir -p`` as ``puid:pgid``, where root may not: a NAS usually does not let root write (it
    maps root to nobody), and the services are the ones who have to write there. A link of that
    user counts here, as it leads no further than the user gets anyway."""
    missing: List[Path] = []
    node = path
    while not node.exists():
        missing.append(node)
        node = node.parent
    done = subprocess.run(
        ["mkdir", "-p", "-m", "775", str(path)],
        capture_output=True, text=True, check=False,
        user=puid, group=pgid, extra_groups=[],
    )  # fmt: skip
    if done.returncode != 0:
        raise PermissionError((done.stderr or "").strip() or f"mkdir Code {done.returncode}")
    return list(reversed(missing))


def _belongs(path: Path, owner: files.Owner) -> bool:
    try:
        info = path.lstat()
    except OSError:
        return False
    return (info.st_uid, info.st_gid) == owner


def create_folders(
    media: List[Path], config: List[Path], puid: int, pgid: int
) -> Tuple[List[Path], Optional[str]]:
    """Create the folders and give the new ones to ``puid:pgid`` (only possible as root). What has
    to be made above a folder with settings stays with root: nobody else can swap that folder for
    another one before docker mounts it. A folder that exists already, its parents and what is
    inside it are never touched. Returns the created folders and a warning if their owner could
    not be set."""
    owner = (puid, pgid) if os.geteuid() == 0 else None
    created: List[Path] = []
    theirs: List[Path] = []
    for path in media + config:
        try:
            try:
                new = files.make_folder(path, owner, above=path in media)
            except PermissionError as why:
                if owner is None:
                    raise
                try:
                    new = _make_as(path, puid, pgid)
                except PermissionError as error:
                    raise PermissionError(f"{why}; als {puid}:{pgid}: {error}") from None
        except OSError as error:
            raise UserError(f"Der Ordner {path} lässt sich nicht anlegen: {error}") from None
        created += new
        theirs += new if path in media else new[-1:]
    if owner is not None:
        failed = [path for path in theirs if not _belongs(path, owner)]
        if failed:
            return created, (
                f"Bei {len(failed)} Ordnern ließ sich der Besitzer nicht auf {puid}:{pgid} setzen "
                "(zum Beispiel auf einem NAS, das root nicht gelten lässt). Dann entscheiden "
                "die Rechte am NAS; die Dienste müssen dort als diese Benutzer-ID schreiben "
                "dürfen (`arr nas check`)."
            )
        return created, None
    if created:
        return created, (
            "arr läuft nicht als root, die neuen Ordner gehören dem aktuellen Benutzer. "
            "Gehören die Dateien PUID/PGID, ggf. `sudo chown` nachholen."
        )
    return created, None
