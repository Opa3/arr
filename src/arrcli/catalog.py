"""What arr can install: services and the packages that bundle them.

A *service* is one container. A *package* is what a person wants ("audiobooks", "movies"): a
list of services. The compose file is generated from the services that the chosen packages need,
so nothing else has to know the list (``compose.py`` reads only this module).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Tuple

# The VPN container; services may run inside its network (``network_mode: service:gluetun``).
GLUETUN = "gluetun"
DEFAULT_TUNNEL = ("qbittorrent", "prowlarr", "mousehole", "flaresolverr")
"""What goes through the VPN when nothing else is chosen: the services that download, and
FlareSolverr, which fetches pages for Prowlarr (a Cloudflare cookie only works for the address
it was won from, so it has to leave through the same tunnel as Prowlarr)."""
GLUETUN_PORTS = (8000, 8888, 8388)
"""Ports that gluetun itself listens on (control server, HTTP proxy, Shadowsocks). A service in
its network shares them, so none may use one of them."""
# The reverse proxy that arr can install (the package ``proxy``); see ``proxy.py``.
CADDY = "caddy"
# The Pangolin connector (the package ``newt``) and the network it lives in: it sees the services
# that were let into that network and nothing else; see ``newt.py``.
NEWT = "newt"
EDGE_NETWORK = "arr_newt"
"""Sorts after ``arr_network`` on purpose: of the networks of a container Docker takes the first
by name as its way out, and that is also where visitors of a published port come in."""
# Backups by themselves (the package ``backup``); see ``backrest.py``.
BACKREST = "backrest"
DOCKER_SOCKET = "/var/run/docker.sock"
"""Where the Docker socket is on the host (and inside the containers that get it)."""
TRUSTED_PROXY = ("FORWARDED_ALLOW_IPS", "${ARR_PROXY_TRUSTED:-127.0.0.1}")
"""AudioARR and Filmarr believe only these addresses when they say who the visitor is and that they
came over https (``X-Forwarded-For``, ``X-Forwarded-Proto``); see ``proxy.trusted``."""


@dataclass(frozen=True)
class Setting:
    """A value a service cannot start without (or may take): asked for at install, kept in
    ``.env``, handed to the compose file as ``${NAME}``."""

    env: str
    """Name in ``.env``."""
    label: str
    """The question."""
    hint: str = ""
    hidden: bool = False
    """A secret: asked for without echo, never taken from the command line."""
    required: bool = True
    default: str = ""
    """Offered as the answer to the question; never taken without asking."""
    kind: str = "text"
    """``url`` is checked to be a web address, ``folder`` to be a whole path."""
    option: str = ""
    """Name of an ``arr install`` option that hands the value over (``newt-endpoint``); empty:
    only the prompt and the variable ``ARR_<NAME>`` (always the way for a secret)."""

    @property
    def argument_env(self) -> str:
        return f"ARR_{self.env}"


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
    internal: bool = False
    """Only the other services talk to it: ``port`` is not published on the server. For one that
    does what anybody asks of it, without a login."""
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
    keeps_owner: bool = False
    """The image knows PUID and PGID, but after a change some of its files stay with the old user
    and it cannot write them. As with ``drop_ids``, arr hands them over before it starts."""
    init: bool = False
    healthcheck: str = ""
    """Shell command for a compose healthcheck; empty: the image's own."""
    extra_volumes: Tuple[str, ...] = ()
    vpn_capable: bool = True
    """May run inside the network of the VPN container. Only the VPN container itself and the
    reverse proxy (which has to take the ports 80 and 443 of the server) cannot."""
    tunnel_port: int = 0
    """Port inside the container while it shares the network of gluetun, if it has to differ
    from ``port``: the services of one tunnel share one address, so two cannot listen on the same
    port (a second Radarr and the first, SearXNG and SABnzbd). 0: the same as ``port``."""
    tunnel_env: Tuple[Tuple[str, str], ...] = ()
    """Environment that moves the service to ``tunnel_port`` (only while it is in the tunnel)."""
    config_file: str = ""
    """File in the config folder that holds the API key (read by ``arr connect``)."""
    public: bool = False
    """Made for people (not an admin tool): the reverse proxy offers it by default."""
    docker_socket: str = ""
    """``rw`` or ``ro``: the container gets the Docker socket, which is full control over the
    server. Listed in the summary of an installation so nobody is surprised."""
    network_mode: str = ""
    """``host`` or ``none`` instead of the network of arr (no ports, no address)."""
    auto_update: bool = True
    """Watchtower (if installed) updates it. Not the apps (their version is pinned: an update is
    ``arr update``), not gluetun (a new gluetun cuts the tunnel of everything inside it) and not
    what has the ``docker_socket``: a bad image would own the server the next night."""
    autoheal: bool = True
    """Autoheal (if installed) restarts it when its healthcheck fails. Not gluetun: it mends its
    own connection, and a restarted gluetun leaves the services in its tunnel without a network."""
    settings: Tuple[Setting, ...] = ()
    releases: str = ""
    """The repository on GitHub whose releases are the versions of the image. Such a service has a
    fixed version in ``.env`` (``version_env``) and can be updated by itself, with a copy of its
    settings and a way back (``safeupdate.py``), from its own web page too (``updater.py``)."""

    @property
    def version_env(self) -> str:
        """The name in ``.env`` that holds the version (only with ``releases``)."""
        return f"{self.name.upper()}_VERSION"

    def image_at(self, version: str) -> str:
        """The image with this version filled in."""
        return self.image.replace("${" + self.version_env + "}", version)

    @property
    def published_port(self) -> int:
        """The port on the server; 0: it has none there."""
        return 0 if self.internal else self.host_port or self.port

    def port_in(self, tunnel: bool) -> int:
        """The port the service listens on inside its container, in the tunnel or not."""
        return (self.tunnel_port or self.port) if tunnel else self.port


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
            env=(TRUSTED_PROXY,),
            public=True,
            auto_update=False,
            releases="Opa3/AudioARR",
        ),
        Service(
            "filmarr",
            "Filmarr",
            "Schaltzentrale für Filme und Serien vor Radarr, Sonarr, Seerr und Jellyfin",
            "ghcr.io/opa3/filmarr:${FILMARR_VERSION}",
            port=8586,
            env=(TRUSTED_PROXY,),
            public=True,
            auto_update=False,
            releases="Opa3/Filmarr",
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
            tunnel_port=7879,
            tunnel_env=(("RADARR__SERVER__PORT", "7879"),),
        ),
        Service(
            "sonarr4k",
            "Sonarr 4K",
            "Zweites Sonarr nur für Serien in 4K (eigener Ordner, eigene Qualitätsprofile)",
            "lscr.io/linuxserver/sonarr:latest",
            port=8989,
            host_port=8990,
            media=True,
            tunnel_port=8990,
            tunnel_env=(("SONARR__SERVER__PORT", "8990"),),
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
            keeps_owner=True,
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
            config_file="config.xml",
        ),
        Service(
            "flaresolverr",
            "FlareSolverr",
            "Löst Cloudflare-Prüfungen für Indexer in Prowlarr (im VPN, wenn Prowlarr dort läuft)",
            "ghcr.io/flaresolverr/flaresolverr:latest",
            port=8191,
            internal=True,
            config_path="",
            env=(("LOG_LEVEL", "info"),),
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
        ),
        Service(
            "qui",
            "qui",
            "Eine zweite Oberfläche für qBittorrent (qBittorrent selbst bleibt, wie es ist)",
            "ghcr.io/autobrr/qui:latest",
            port=7476,
        ),
        Service(
            "sabnzbd",
            "SABnzbd",
            "Usenet laden",
            "lscr.io/linuxserver/sabnzbd:latest",
            port=8080,
            media=True,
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
        ),
        Service(
            "searxng",
            "SearXNG",
            "Websuche für die KI-Hilfen von AudioARR (ohne eigenen Port)",
            "docker.io/searxng/searxng:latest",
            port=0,
            config_path="",
            tunnel_port=8082,
            tunnel_env=(("GRANIAN_PORT", "8082"),),
        ),
        # The three below only talk to the services of arr (or, Backrest and Recyclarr, to the place
        # of the backups and to GitHub): there is nothing for them in the tunnel.
        Service(
            "unpackerr",
            "Unpackerr",
            "Entpackt Filme und Serien, die als RAR-Archiv im Torrent stecken, für Radarr und "
            "Sonarr",
            "docker.io/golift/unpackerr:latest",
            port=0,
            media=True,
            drop_ids=True,
            vpn_capable=False,
        ),
        Service(
            "recyclarr",
            "Recyclarr",
            "Trägt die Qualitätsprofile der TRaSH-Guides in Radarr und Sonarr ein und hält sie "
            "aktuell",
            "docker.io/recyclarr/recyclarr:9",
            port=7982,
            drop_ids=True,
            vpn_capable=False,
            env=(
                ("RECYCLARR_API_KEY", "${RECYCLARR_KEY:?RECYCLARR_KEY fehlt in .env}"),
                ("RECYCLARR_AUTH_USERNAME", "arr"),
                (
                    "RECYCLARR_AUTH_PASSWORD",
                    "${RECYCLARR_PASSWORD:?RECYCLARR_PASSWORD fehlt in .env}",
                ),
            ),
        ),
        Service(
            BACKREST,
            "Backrest",
            "Sichert die Einstellungen aller Dienste jede Nacht, im laufenden Betrieb, auf eine "
            "andere Platte, ein NAS oder in die Cloud",
            "docker.io/garethgeorge/backrest:latest",
            port=9898,
            drop_ids=True,
            vpn_capable=False,
            healthcheck="curl -fsS http://localhost:9898/healthz || exit 1",
            env=(
                ("BACKREST_PORT", "0.0.0.0:9898"),
                ("BACKREST_CONFIG", "/config/config.json"),
                ("BACKREST_DATA", "/config/data"),
                ("XDG_CACHE_HOME", "/config/cache"),
                ("HOME", "/config"),
            ),
            extra_volumes=(
                "${BACKUP_ROOT:?BACKUP_ROOT fehlt in .env}:/backups",
                "${MEDIA_ROOT}:/media:ro",
                "./backrest/settings:/arr/settings:ro",
                "./backrest/inbox:/arr/inbox",
                "./backrest/status:/arr/status:ro",
                "./backrest/passwd:/etc/passwd:ro",
            ),
            settings=(
                Setting(
                    "BACKUP_ROOT",
                    "Ordner für die Sicherungen",
                    hint="Am besten auf einer anderen Platte oder dem NAS: geht die Platte mit den "
                    "Einstellungen kaputt, sind die Sicherungen sonst mit weg.",
                    default="/srv/backup",
                    kind="folder",
                    option="backup-dir",
                ),
            ),
        ),
        Service(
            "homarr",
            "Homarr",
            "Startseite mit Kacheln für alle Dienste",
            "ghcr.io/homarr-labs/homarr:latest",
            port=7575,
            config_path="/appdata",
            env=(
                (
                    "SECRET_ENCRYPTION_KEY",
                    "${HOMARR_SECRET_KEY:?HOMARR_SECRET_KEY fehlt in .env}",
                ),
            ),
        ),
        # The tools below get the Docker socket (or the host's network): none of them runs in the
        # tunnel, where there would be nothing for them to do.
        Service(
            "dockhand",
            "Dockhand",
            "Container, Images und Stacks im Browser verwalten (bekommt den Docker-Zugang)",
            "fnsys/dockhand:latest",
            port=3000,
            config_path="/app/data",
            docker_socket="rw",
            auto_update=False,
            vpn_capable=False,
        ),
        Service(
            "beszel-agent",
            "Beszel Agent",
            "Meldet CPU, RAM, Platten und Container dieses Servers an einen Beszel-Hub "
            "(der Hub läuft woanders)",
            "henrygd/beszel-agent:latest",
            port=0,
            config_path="/var/lib/beszel-agent",
            docker_socket="ro",
            auto_update=False,
            network_mode="host",
            vpn_capable=False,
            env=(
                ("LISTEN", "45876"),
                ("KEY", "${BESZEL_KEY:?BESZEL_KEY fehlt in .env}"),
                ("HUB_URL", "${BESZEL_HUB_URL:-}"),
                ("TOKEN", "${BESZEL_TOKEN:-}"),
            ),
            settings=(
                Setting(
                    "BESZEL_KEY",
                    "Öffentlicher Schlüssel des Beszel-Hubs",
                    hint="Der Hub zeigt ihn beim Hinzufügen eines Systems (Add System).",
                    option="beszel-key",
                ),
                Setting(
                    "BESZEL_HUB_URL",
                    "Adresse des Beszel-Hubs (Enter: der Hub holt sich die Daten selbst)",
                    hint="Nur nötig, wenn der Agent sich beim Hub meldet statt umgekehrt.",
                    required=False,
                    kind="url",
                    option="beszel-hub-url",
                ),
                Setting(
                    "BESZEL_TOKEN",
                    "Token des Beszel-Hubs (Enter: keins)",
                    hint="Hub, Einstellungen, Tokens. Gehört zur Adresse oben.",
                    hidden=True,
                    required=False,
                ),
            ),
        ),
        Service(
            "autoheal",
            "Autoheal",
            "Startet Container neu, deren Healthcheck fehlschlägt (bekommt den Docker-Zugang)",
            "willfarrell/autoheal:latest",
            port=0,
            config_path="",
            docker_socket="rw",
            auto_update=False,
            network_mode="none",
            vpn_capable=False,
            autoheal=False,
            env=(
                ("AUTOHEAL_CONTAINER_LABEL", "autoheal"),
                ("AUTOHEAL_INTERVAL", "30"),
                ("AUTOHEAL_START_PERIOD", "60"),
            ),
        ),
        Service(
            "watchtower",
            "Watchtower",
            "Lädt neue Images und startet die Container damit neu (bekommt den Docker-Zugang)",
            "ghcr.io/nicholas-fedor/watchtower:latest",
            port=0,
            config_path="",
            docker_socket="rw",
            auto_update=False,
            vpn_capable=False,
            env=(
                ("WATCHTOWER_LABEL_ENABLE", "true"),
                ("WATCHTOWER_CLEANUP", "true"),
                ("WATCHTOWER_SCHEDULE", "${WATCHTOWER_SCHEDULE:-0 17 4 * * *}"),
            ),
        ),
        Service(
            NEWT,
            "Newt",
            "Verbindet den Server mit deinem Pangolin, ohne offene Ports; sieht nur die "
            "Dienste, die du freigibst",
            "fosrl/newt:latest",
            port=0,
            config_path="",
            vpn_capable=False,
            settings=(
                Setting(
                    "PANGOLIN_ENDPOINT",
                    "Adresse deines Pangolin (https://…)",
                    hint="Die Adresse, unter der du Pangolin öffnest (bei Pangolin Cloud: "
                    "https://app.pangolin.net).",
                    default="https://app.pangolin.net",
                    kind="url",
                    option="newt-endpoint",
                ),
                Setting(
                    "NEWT_ID",
                    "Newt-ID der Site",
                    hint="In Pangolin eine Site mit Newt anlegen: sie zeigt ID und Secret.",
                    option="newt-id",
                ),
                Setting("NEWT_SECRET", "Newt-Secret der Site", hidden=True),
            ),
        ),
        Service(
            GLUETUN,
            "gluetun",
            "VPN für qBittorrent und Prowlarr",
            "qmcgaw/gluetun:v3",
            port=0,
            config_path="/gluetun",
            vpn_capable=False,
            auto_update=False,
            autoheal=False,
        ),
        Service(
            CADDY,
            "Caddy",
            "Reverse Proxy: die Apps unter eigenen Namen mit HTTPS (Ports 80 und 443)",
            "docker.io/library/caddy:2",
            port=0,
            config_path="",
            vpn_capable=False,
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
            "AudioARR, die App für Hörbücher (braucht Hörbücher)",
            ("audioarr",),
            needs_one_of=("audiobooks",),
            kind="extra",
        ),
        Package(
            "filmarr",
            "Filmarr",
            "Filmarr, die App für Filme und Serien (braucht Filme oder Serien)",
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
        Package(
            "newt",
            "Pangolin (Newt)",
            "Newt verbindet den Server mit deinem Pangolin: Jellyfin & Co. von außen, ohne offene "
            "Ports. Newt erreicht nur, was du freigibst (arr newt)",
            (NEWT,),
            kind="extra",
        ),
        Package(
            "flaresolverr",
            "FlareSolverr",
            "Löst Cloudflare-Prüfungen für Indexer in Prowlarr (braucht Hörbücher, Filme oder "
            "Serien)",
            ("flaresolverr",),
            needs_one_of=("audiobooks", "movies", "series"),
            kind="extra",
        ),
        Package(
            "qui",
            "qui",
            "Eine zweite Oberfläche für qBittorrent (braucht Hörbücher, Filme oder Serien)",
            ("qui",),
            needs_one_of=("audiobooks", "movies", "series"),
            kind="extra",
        ),
        Package(
            "unpackerr",
            "Unpackerr",
            "Entpackt Filme und Serien, die als RAR-Archiv im Torrent stecken (braucht Filme oder "
            "Serien)",
            ("unpackerr",),
            needs_one_of=("movies", "series"),
            kind="extra",
        ),
        Package(
            "recyclarr",
            "Recyclarr",
            "Qualitätsprofile der TRaSH-Guides für Radarr und Sonarr; unnötig, wenn Filmarr die "
            "Qualität regelt (braucht Filme oder Serien)",
            ("recyclarr",),
            needs_one_of=("movies", "series"),
            kind="extra",
        ),
        Package(
            "backup",
            "Sicherungen",
            "Backrest sichert alle Einstellungen jede Nacht von selbst, ohne etwas zu stoppen",
            (BACKREST,),
            kind="extra",
        ),
        Package(
            "homarr",
            "Homarr",
            "Startseite mit Kacheln für alle Dienste",
            ("homarr",),
            kind="extra",
        ),
        Package(
            "dockhand",
            "Dockhand",
            "Container im Browser verwalten (bekommt den Docker-Zugang)",
            ("dockhand",),
            kind="extra",
        ),
        Package(
            "beszel",
            "Beszel Agent",
            "Meldet den Server an einen Beszel-Hub (der Hub läuft woanders)",
            ("beszel-agent",),
            kind="extra",
        ),
        Package(
            "autoheal",
            "Autoheal",
            "Startet Container neu, deren Healthcheck fehlschlägt (bekommt den Docker-Zugang)",
            ("autoheal",),
            kind="extra",
        ),
        Package(
            "watchtower",
            "Watchtower",
            "Aktualisiert die Container nachts selbst, außer AudioARR, Filmarr, gluetun und "
            "denen mit Docker-Zugang (es bekommt ihn auch)",
            ("watchtower",),
            kind="extra",
        ),
    )
}

# Startup order does not matter for compose, but a stable order keeps the generated file and
# the output of ``arr status`` the same from run to run.
SERVICE_ORDER: List[str] = list(SERVICES)


def tunnel_capable() -> List[str]:
    """The services that may run in the tunnel, in the order of the catalog."""
    return [name for name in SERVICE_ORDER if SERVICES[name].vpn_capable]


def settings_of(names: List[str]) -> List[Setting]:
    """The settings of these services, in the order of the catalog."""
    return [s for name in SERVICE_ORDER if name in names for s in SERVICES[name].settings]


def all_settings() -> Dict[str, Setting]:
    """Every setting of every service, by its name in ``.env``."""
    return {s.env: s for svc in SERVICES.values() for s in svc.settings}


def docker_access(names: List[str]) -> List[str]:
    """The services among ``names`` that get the Docker socket (full control of the server)."""
    return [n for n in SERVICE_ORDER if n in names and SERVICES[n].docker_socket]


def updatable(names: List[str]) -> List[str]:
    """The services among ``names`` that can be updated by themselves (AudioARR and Filmarr)."""
    return [n for n in SERVICE_ORDER if n in names and SERVICES[n].releases]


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
