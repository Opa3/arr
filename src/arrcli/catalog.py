"""What arr can install: services and the packages that bundle them.

A *service* is one container. A *package* is what a person wants ("audiobooks", "movies"): a
list of services. The compose file is generated from the services that the chosen packages need,
so nothing else has to know the list (``compose.py`` reads only this module).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Tuple

# Services that may run behind the VPN container (network_mode: service:gluetun).
GLUETUN = "gluetun"
# The reverse proxy that arr can install (the package ``proxy``); see ``proxy.py``.
CADDY = "caddy"


@dataclass(frozen=True)
class Service:
    name: str
    """Also the name of the container and the compose service, so ``http://radarr:7878`` works."""
    title: str
    description: str
    image: str
    """May use ``${VARIABLE}`` from ``.env`` (the versions of AudioARR and Filmarr)."""
    port: int = 0
    """Port of the web interface inside the container; 0: none."""
    host_port: int = 0
    """Port published on the host; 0: the same as ``port``. Only differs for Audiobookshelf."""
    extra_ports: Tuple[str, ...] = ()
    """More published ports, as compose writes them (``6881:6881/udp``)."""
    config_path: str = "/config"
    """Where the config folder is mounted inside the container; empty: no config folder."""
    config_host: str = ""
    """Folder below ``CONFIG_ROOT`` on the host; empty: the name of the service."""
    media: bool = False
    """Mounts the media folder as ``/data`` (one file system for everything: hardlinks work)."""
    env: Tuple[Tuple[str, str], ...] = ()
    """Environment besides PUID, PGID and TZ."""
    drop_ids: bool = False
    """The image has no PUID/PGID support: run it with ``user: PUID:PGID`` instead."""
    init: bool = False
    healthcheck: str = ""
    """Shell command for a compose healthcheck; empty: the image's own."""
    extra_volumes: Tuple[str, ...] = ()
    vpn_capable: bool = False
    """May run inside the network of the VPN container."""
    private_image: bool = False
    """The image sits in a private registry: ``docker login ghcr.io`` is needed once."""
    config_file: str = ""
    """File in the config folder that holds the API key (read by ``arr connect``)."""
    public: bool = False
    """Made for people (not an admin tool): the reverse proxy offers it by default."""

    @property
    def published_port(self) -> int:
        return self.host_port or self.port


SERVICES: Dict[str, Service] = {
    s.name: s
    for s in (
        Service(
            "audioarr",
            "AudioARR",
            "Hörbücher suchen, laden und in Audiobookshelf einsortieren",
            "ghcr.io/opa3/audioarr:${AUDIOARR_VERSION}",
            port=8585,
            media=True,
            private_image=True,
            public=True,
        ),
        Service(
            "filmarr",
            "Filmarr",
            "Schaltzentrale für Filme und Serien vor Radarr, Sonarr, Seerr und Jellyfin",
            "ghcr.io/opa3/filmarr:${FILMARR_VERSION}",
            port=8586,
            private_image=True,
            public=True,
        ),
        Service(
            "audiobookshelf",
            "Audiobookshelf",
            "Bibliothek und Player für Hörbücher",
            "ghcr.io/advplyr/audiobookshelf:latest",
            port=80,
            host_port=13378,
            config_host="audiobookshelf/config",
            media=True,
            drop_ids=True,
            extra_volumes=("${CONFIG_ROOT}/audiobookshelf/metadata:/metadata",),
            public=True,
        ),
        Service(
            "radarr",
            "Radarr",
            "Filme verwalten und laden",
            "lscr.io/linuxserver/radarr:latest",
            port=7878,
            media=True,
            config_file="config.xml",
        ),
        Service(
            "sonarr",
            "Sonarr",
            "Serien verwalten und laden",
            "lscr.io/linuxserver/sonarr:latest",
            port=8989,
            media=True,
            config_file="config.xml",
        ),
        # A second Radarr and Sonarr for 4K (packages ``movies4k`` and ``series4k``): the same image
        # with its own config folder, its own port and its own media folders (``prepare.py``). Not
        # wired by ``arr connect``: Filmarr and Bazarr know one Radarr and one Sonarr. Seerr
        # takes them as its "4K server".
        Service(
            "radarr4k",
            "Radarr 4K",
            "Zweites Radarr nur für Filme in 4K (eigener Ordner, eigene Qualitätsprofile)",
            "lscr.io/linuxserver/radarr:latest",
            port=7878,
            host_port=7879,
            media=True,
        ),
        Service(
            "sonarr4k",
            "Sonarr 4K",
            "Zweites Sonarr nur für Serien in 4K (eigener Ordner, eigene Qualitätsprofile)",
            "lscr.io/linuxserver/sonarr:latest",
            port=8989,
            host_port=8990,
            media=True,
        ),
        Service(
            "bazarr",
            "Bazarr",
            "Untertitel für Filme und Serien",
            "lscr.io/linuxserver/bazarr:latest",
            port=6767,
            media=True,
            config_file="config/config.yaml",
        ),
        Service(
            "jellyfin",
            "Jellyfin",
            "Filme und Serien ansehen",
            "lscr.io/linuxserver/jellyfin:latest",
            port=8096,
            media=True,
            public=True,
        ),
        Service(
            "seerr",
            "Seerr",
            "Filme und Serien anfragen",
            "ghcr.io/seerr-team/seerr:latest",
            port=5055,
            config_path="/app/config",
            drop_ids=True,
            init=True,
            healthcheck="wget --no-verbose --tries=1 --spider "
            "http://localhost:5055/api/v1/settings/public || exit 1",
            config_file="settings.json",
            public=True,
        ),
        Service(
            "prowlarr",
            "Prowlarr",
            "Indexer für Radarr, Sonarr und AudioARR",
            "lscr.io/linuxserver/prowlarr:latest",
            port=9696,
            vpn_capable=True,
            config_file="config.xml",
        ),
        Service(
            "qbittorrent",
            "qBittorrent",
            "Torrents laden",
            "lscr.io/linuxserver/qbittorrent:latest",
            port=8081,
            extra_ports=("6881:6881", "6881:6881/udp"),
            media=True,
            env=(("WEBUI_PORT", "8081"), ("TORRENTING_PORT", "6881")),
            vpn_capable=True,
        ),
        Service(
            "sabnzbd",
            "SABnzbd",
            "Usenet laden",
            "lscr.io/linuxserver/sabnzbd:latest",
            port=8080,
            media=True,
            vpn_capable=True,
            config_file="sabnzbd.ini",
        ),
        Service(
            "mousehole",
            "Mousehole",
            "Hält die IP bei MyAnonamouse (MAM) aktuell; läuft mit VPN im selben Tunnel",
            "docker.io/tmmrtn/mousehole:latest",
            port=5010,
            config_path="/var/lib/mousehole",
            drop_ids=True,
            env=(
                ("MOUSEHOLE_STATE_DIR_PATH", "/var/lib/mousehole"),
                ("MOUSEHOLE_ALLOWED_HOSTS", "${MOUSEHOLE_ALLOWED_HOSTS}"),
                (
                    "MOUSEHOLE_AUTH_PASSWORD",
                    "${MOUSEHOLE_AUTH_PASSWORD:?MOUSEHOLE_AUTH_PASSWORD fehlt in .env}",
                ),
            ),
            vpn_capable=True,
        ),
        Service(
            "searxng",
            "SearXNG",
            "Websuche für die KI-Hilfen von AudioARR (ohne eigenen Port)",
            "docker.io/searxng/searxng:latest",
            port=0,
            config_path="",
        ),
        Service(
            GLUETUN,
            "gluetun",
            "VPN für qBittorrent und Prowlarr",
            "qmcgaw/gluetun:v3",
            port=0,
            config_path="/gluetun",
        ),
        Service(
            CADDY,
            "Caddy",
            "Reverse Proxy: die Apps unter eigenen Namen mit HTTPS (Ports 80 und 443)",
            "docker.io/library/caddy:2",
            port=0,
            config_path="",
        ),
    )
}


@dataclass(frozen=True)
class Package:
    name: str
    title: str
    description: str
    services: Tuple[str, ...]
    needs_one_of: Tuple[str, ...] = ()
    """The package only works with at least one of these packages."""
    kind: str = "media"
    """``media`` for what a person wants, ``extra`` for add-ons."""


PACKAGES: Dict[str, Package] = {
    p.name: p
    for p in (
        Package(
            "audiobooks",
            "Hörbücher",
            "Audiobookshelf, dazu Prowlarr und qBittorrent",
            ("audiobookshelf", "prowlarr", "qbittorrent"),
        ),
        Package(
            "movies",
            "Filme",
            "Radarr, Jellyfin und Bazarr, dazu Prowlarr und qBittorrent",
            ("radarr", "jellyfin", "bazarr", "prowlarr", "qbittorrent"),
        ),
        Package(
            "series",
            "Serien",
            "Sonarr, Jellyfin und Bazarr, dazu Prowlarr und qBittorrent",
            ("sonarr", "jellyfin", "bazarr", "prowlarr", "qbittorrent"),
        ),
        Package(
            "movies4k",
            "Filme in 4K",
            "Radarr 4K: ein zweites Radarr nur für 4K, neben dem normalen (braucht Filme)",
            ("radarr4k",),
            needs_one_of=("movies",),
            kind="extra",
        ),
        Package(
            "series4k",
            "Serien in 4K",
            "Sonarr 4K: ein zweites Sonarr nur für 4K, neben dem normalen (braucht Serien)",
            ("sonarr4k",),
            needs_one_of=("series",),
            kind="extra",
        ),
        Package(
            "audioarr",
            "AudioARR",
            "AudioARR, die App für Hörbücher (privates Image; braucht Hörbücher)",
            ("audioarr",),
            needs_one_of=("audiobooks",),
            kind="extra",
        ),
        Package(
            "filmarr",
            "Filmarr",
            "Filmarr, die App für Filme und Serien (privates Image; braucht Filme oder Serien)",
            ("filmarr",),
            needs_one_of=("movies", "series"),
            kind="extra",
        ),
        Package(
            "requests",
            "Anfragen",
            "Seerr, damit Leute Filme und Serien anfragen können (braucht Filme oder Serien)",
            ("seerr",),
            needs_one_of=("movies", "series"),
        ),
        Package(
            "usenet",
            "Usenet",
            "SABnzbd als zweiter Weg zum Laden, neben Torrents",
            ("sabnzbd",),
            kind="extra",
        ),
        Package(
            "vpn",
            "VPN",
            "gluetun: qBittorrent und Prowlarr laufen im VPN",
            (GLUETUN,),
            kind="extra",
        ),
        Package(
            "mam",
            "MAM",
            "Mousehole hält die IP bei MyAnonamouse aktuell (braucht Hörbücher)",
            ("mousehole",),
            needs_one_of=("audiobooks",),
            kind="extra",
        ),
        Package(
            "proxy",
            "Reverse Proxy",
            "Caddy macht die Apps unter eigenen Namen mit HTTPS erreichbar (braucht eine Domain)",
            (CADDY,),
            kind="extra",
        ),
        Package(
            "websearch",
            "Websuche",
            "SearXNG für die KI-Hilfen von AudioARR (braucht AudioARR)",
            ("searxng",),
            needs_one_of=("audioarr",),
            kind="extra",
        ),
    )
}

# Startup order does not matter for compose, but a stable order keeps the generated file and
# the output of ``arr status`` the same from run to run.
SERVICE_ORDER: List[str] = list(SERVICES)


def service_titles(names: List[str]) -> str:
    return ", ".join(SERVICES[n].title for n in names)


@dataclass
class Selection:
    """What a person chose: packages, plus single services on top or taken away."""

    packages: List[str] = field(default_factory=list)
    services_on: List[str] = field(default_factory=list)
    services_off: List[str] = field(default_factory=list)

    def services(self) -> List[str]:
        wanted = set(self.services_on)
        for package in self.packages:
            wanted.update(PACKAGES[package].services)
        wanted.difference_update(self.services_off)
        return [name for name in SERVICE_ORDER if name in wanted]

    def problems(self) -> List[str]:
        """Why this selection cannot work, in words for the person; empty if it can."""
        problems: List[str] = []
        for name in self.packages:
            package = PACKAGES[name]
            if package.needs_one_of and not any(p in self.packages for p in package.needs_one_of):
                needed = " oder ".join(PACKAGES[p].title for p in package.needs_one_of)
                problems.append(f"„{package.title}“ braucht {needed}.")
        return problems


def resolve_package_names(raw: List[str]) -> List[str]:
    """Check and order package names. Raises ``KeyError`` with the unknown name."""
    wanted: List[str] = []
    for name in raw:
        name = name.strip().lower()
        if not name:
            continue
        if name not in PACKAGES:
            raise KeyError(name)
        if name not in wanted:
            wanted.append(name)
    return [name for name in PACKAGES if name in wanted]
