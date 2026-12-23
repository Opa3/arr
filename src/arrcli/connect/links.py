"""The links between the services themselves: which service is entered into which other one.

A link reads "``source`` is entered into ``target``": qBittorrent into Radarr (as a download
client), Radarr into Prowlarr (as an application), Radarr into Seerr and Bazarr. Every link
has a handler that checks first whether it is there already, then makes it through the API of
the target (``servarr.py`` for Radarr, Sonarr and Prowlarr). What arr cannot do (a login that
only a person can make) is a *manual* link: it shows the address and where to enter it, so
``arr connect --list`` and the screen can tell a person what to type, such as ``sonarr:8989`` or
``gluetun:8081`` for a service in the VPN.

The same rules as everywhere in ``connect``: nothing that exists is overwritten, a service
without a key is skipped with the reason, ``dry_run`` only reads.
"""

from __future__ import annotations

import secrets
from dataclasses import dataclass
from typing import Callable, Dict, List, Optional, Set, Tuple

from arrcli.catalog import SERVICES
from arrcli.connect import logins
from arrcli.connect.keys import Found
from arrcli.connect.managed import sabnzbd_category
from arrcli.connect.servarr import Servarr, explain, fields_of, fill, norm_url, tag_id
from arrcli.connect.wire import Options, Report, SecretStore, service_url
from arrcli.http import Http, HttpError

MOVIES = ("radarr", "radarr4k")
SERIES = ("sonarr", "sonarr4k")
ARRS = MOVIES + SERIES

ROOT_FOLDERS = {
    "radarr": "/data/movies",
    "radarr4k": "/data/movies-4k",
    "sonarr": "/data/tv",
    "sonarr4k": "/data/tv-4k",
}
CATEGORIES = {
    "radarr": "radarr",
    "radarr4k": "radarr4k",
    "sonarr": "tv-sonarr",
    "sonarr4k": "sonarr4k",
}
CLIENTS = {"qbittorrent": "QBittorrent", "sabnzbd": "Sabnzbd"}
FLARESOLVERR_TAG = "flaresolverr"
LOGIN = "Anmeldung"


@dataclass(frozen=True)
class Link:
    source: str
    """What is entered; empty for a step that only concerns the target (a login, a root folder)."""
    target: str
    """Where it is entered."""
    what: str
    """In words: ``Download-Client``, ``Anwendung`` …"""
    kind: str
    """Which handler does it; ``app`` for AudioARR and Filmarr (``wire.py``), ``manual``."""

    @property
    def ident(self) -> Tuple[str, str, str]:
        return (self.source, self.target, self.what)


def _service_links() -> List[Link]:
    links: List[Link] = [Link("", s, LOGIN, "login") for s in logins.SERVICES_WITH_LOGIN]
    links += [Link("", a, "Stammordner", "root_folder") for a in ARRS]
    links += [
        Link(client, a, "Download-Client", "download_client") for a in ARRS for client in CLIENTS
    ]
    links += [Link(a, "prowlarr", "Anwendung", "prowlarr_app") for a in ARRS]
    links += [Link("flaresolverr", "prowlarr", "Indexer-Proxy", "indexer_proxy")]
    links += [Link(a, "bazarr", "Anbindung", "bazarr") for a in ("radarr", "sonarr")]
    links += [Link(a, "seerr", "Server", "seerr") for a in ARRS]
    return links


APP_SOURCES = {
    "audioarr": ["prowlarr", "sabnzbd", "qbittorrent", "audiobookshelf", "filmarr"],
    "filmarr": [
        "seerr", "radarr", "sonarr", "jellyfin", "bazarr", "prowlarr", "sabnzbd", "qbittorrent",
        "audioarr",
    ],
}  # fmt: skip

MANUAL = [
    Link("qbittorrent", "qui", "Instanz", "manual"),
    Link("jellyfin", "seerr", "Anmeldung", "manual"),
    Link("*", "homarr", "Integrationen", "manual"),
]


def app_links() -> List[Link]:
    return [
        Link(s, app, "Verbindung", "app") for app, sources in APP_SOURCES.items() for s in sources
    ]


def all_links() -> List[Link]:
    """Every link arr knows, in the order it makes them."""
    return _service_links() + app_links() + MANUAL


def selected(options: Options) -> List[Link]:
    """The links that are chosen and whose services are installed."""
    out = []
    for link in all_links():
        if link.source == "*":
            if link.target in options.installed and options.wants(link.target, link.target):
                out.append(link)
            continue
        if not options.wants(link.source, link.target):
            continue
        if link.target not in options.installed:
            continue
        if link.kind == "login" and not options.logins:
            continue
        if link.source and link.source not in options.installed:
            continue
        out.append(link)
    return out


def involved(options: Options) -> Set[str]:
    """The services that the chosen links have something to do with. With nothing chosen in
    particular the download clients count too, even if there is nothing to enter them into: their
    login and their folders are arr's to set."""
    names = {n for link in selected(options) for n in (link.source, link.target)}
    if not options.filtered:
        names |= {n for n in CLIENTS if n in options.installed}
    return names - {"", "*"}


def apps_needed(options: Options, wanted: List[str]) -> List[str]:
    """Of the apps asked for, those that some chosen link enters something into (or from)."""
    if not options.filtered:
        return list(wanted)
    chosen = {(link.source, link.target) for link in selected(options) if link.kind == "app"}
    return [a for a in wanted if any(a in pair for pair in chosen)]


# --- what a handler works with ---------------------------------------------------------------


class Net:
    """The addresses, keys and the report for one run."""

    def __init__(
        self,
        options: Options,
        found: Dict[str, Found],
        report: Report,
        store: Optional[SecretStore] = None,
    ) -> None:
        self.options, self.found, self.report = options, found, report
        self.store = store
        """Where the logins go that arr sets; without it arr sets none."""

    def title(self, name: str) -> str:
        return SERVICES[name].title if name in SERVICES else name

    def item(self, name: str) -> Found:
        """What was found of a service; a service without a reader has no key, only a port."""
        return self.found.get(name) or Found(name, port=SERVICES[name].port)

    def inner(self, name: str, caller: str = "") -> str:
        """How ``caller`` (empty: any other container) reaches it: ``http://radarr:7878``, in the
        VPN ``http://gluetun:8081`` for those outside. Two services in the tunnel share one
        network and find each other on ``localhost``. For one outside, a service in the tunnel
        gets the address of the server in the Docker network, which works with every gluetun
        (names only since 3.41), or its name if it has no port there."""
        options = self.options
        if (
            caller
            and caller in options.tunnelled
            and name not in options.urls
            and options.address_mode == "container"
        ):
            svc, item = SERVICES[name], self.item(name)
            if name in options.tunnelled:
                port = svc.tunnel_port or item.port or svc.port
                return f"http://localhost:{port}{item.url_base}"
            if options.gateway and svc.published_port:
                return f"http://{options.gateway}:{svc.published_port}{item.url_base}"
        return service_url(name, self.item(name), options)

    def hostport(self, name: str, caller: str = "") -> Tuple[str, int, str]:
        """``(host, port, url base)`` of ``inner``."""
        rest = self.inner(name, caller).split("://", 1)[1]
        host_port, _, base = rest.partition("/")
        host, _, port = host_port.rpartition(":")
        return host, int(port or 0), f"/{base}" if base else ""

    def control(self, name: str) -> str:
        """How arr itself reaches it: the port the server publishes."""
        if name in self.options.reach:
            return self.options.reach[name].rstrip("/")
        svc = SERVICES[name]
        host = self.options.host_ip if self.options.address_mode == "host" else "127.0.0.1"
        return f"http://{host}:{svc.published_port}{self.item(name).url_base}"

    def server(self, name: str) -> str:
        """Where a browser reaches it."""
        return f"http://{self.options.host_ip or '<Server>'}:{SERVICES[name].published_port}"

    def servarr(self, name: str, version: str) -> Optional[Servarr]:
        item = self.item(name)
        if not item.ok:
            return None
        http = Http(self.control(name), {"X-Api-Key": item.api_key}, secrets=[item.api_key])
        return Servarr(http, version)

    def say(self, link: Link, state: str, text: str, level: str = "") -> None:
        """Report one link. ``state``: done, already, todo, blocked, fail, manual."""
        label = (
            f"{self.title(link.source)} → {self.title(link.target)}"
            if link.source
            else (f"{self.title(link.target)}")
        )
        default = {"done": "ok", "fail": "fail"}.get(state, "skip")
        self.report.add(level or default, f"{label} ({link.what}): {text}", link.ident, state)

    def error(self, link: Link, error: HttpError) -> None:
        """A refused request is a failure; a service that does not answer at all is not (it
        may not have started yet): the link stays open for the next run."""
        if error.status == 0:
            self.say(link, "blocked", f"{error.message}. Läuft der Dienst? (`arr status`)")
        else:
            self.say(link, "fail", explain(error) + self.tunnel_hint(link))

    def tunnel_hint(self, link: Link) -> str:
        """What else to try when a service in the VPN does not get through to one outside."""
        source, target, tunnel = link.source, link.target, self.options.tunnelled
        if not source or target not in tunnel or source in tunnel:
            return ""
        used = self.inner(source, target)
        named = service_url(source, self.item(source), self.options)
        if used == named:
            return ""
        return (
            f" ({self.title(target)} läuft im VPN und bekam für {self.title(source)} die Adresse "
            f"des Servers im Docker-Netz, {used}. Sperrt sie eine Firewall auf dem Server, geht "
            f"es mit dem Namen: `arr connect {source} {target} --url {source}={named}`.)"
        )

    def blocked(self, link: Link, name: str) -> None:
        item = self.item(name)
        self.say(link, "blocked", f"{self.title(name)}: {item.problem or 'kein API-Key'}.")


Handler = Callable[[Net, Link], None]


def moved(have: str, now: str) -> str:
    """A note for an entry that exists with another address than the one arr would use now (the
    service moved into the VPN or out of it). arr does not change what exists."""
    if have == now:
        return ""
    return f" (dort steht {have}, jetzt wäre es {now}: bei Bedarf dort ändern)"


# --- a login where there is none -------------------------------------------------------------


def login(net: Net, link: Link) -> None:
    """Set a login where everybody gets in. One that is there stays. If arr set one before and it
    is gone, a person took it out: arr only says so (``force`` sets it again)."""
    name, store = link.target, net.store
    item = net.item(name)
    if not item.ok:
        return net.blocked(link, name)
    if store is None:
        return None
    saved = store.get(name)
    password = saved.get("password") or secrets.token_urlsafe(18)
    door = logins.door(name, net.control(name), item.api_key, [password])
    try:
        if door.locked():
            return net.say(link, "already", "ist schon eingestellt.")
        if saved.get("locked") and not net.options.force:
            return net.say(
                link,
                "blocked",
                "die von arr ist dort wieder ausgeschaltet, jeder im Netz kommt hinein. Neu "
                f"einrichten: `arr connect {name} --force`.",
                level="warn",
            )
        if net.options.dry_run:
            return net.say(
                link, "todo", "fehlt, jeder im Netz kommt hinein; würde eine einrichten "
                "(Trockenlauf).",
            )  # fmt: skip
        # Keep the password first, then set it: the other way round a full disk locks people out.
        store.put(name, user=logins.USER, password=password)
        try:
            door.lock(logins.USER, password)
        except HttpError as error:
            if error.status and not saved:  # refused for sure, not just no answer in time
                store.drop(name)
            raise
        if not door.locked():
            return net.say(link, "fail", "hat der Dienst angenommen, verlangt aber keine.")
        store.put(name, locked=True)
    except HttpError as error:
        return net.error(link, error)
    net.say(
        link, "done",
        f"Benutzer „{logins.USER}“ eingerichtet (Passwort: `arr credentials`).",
    )  # fmt: skip


# --- Radarr, Sonarr: root folder, download client -------------------------------------------


def root_folder(net: Net, link: Link) -> None:
    arr = net.servarr(link.target, "v3")
    if arr is None:
        return net.blocked(link, link.target)
    wanted = ROOT_FOLDERS[link.target]
    try:
        folders = [str(f.get("path", "")).rstrip("/") for f in arr.list("rootfolder")]
        if wanted in folders:
            return net.say(link, "already", f"{wanted} ist schon eingetragen.")
        if folders and not net.options.force:
            return net.say(
                link, "already", f"hat schon {', '.join(folders)}; {wanted} bleibt dir überlassen."
            )
        if net.options.dry_run:
            return net.say(link, "todo", f"würde {wanted} eintragen (Trockenlauf).")
        arr.create("rootfolder", {"path": wanted})
    except HttpError as error:
        return net.error(link, error)
    net.say(link, "done", f"{wanted} eingetragen.")


def download_client(net: Net, link: Link) -> None:
    client, target = link.source, link.target
    arr = net.servarr(target, "v3")
    if arr is None:
        return net.blocked(link, target)
    implementation = CLIENTS[client]
    host, port, base = net.hostport(client, target)
    values: Dict[str, object] = {"host": host, "port": port, "useSsl": False, "urlBase": base}
    category = "movieCategory" if target in MOVIES else "tvCategory"
    values[category] = CATEGORIES[target]
    if client == "qbittorrent":
        if not (net.options.qbittorrent_user and net.options.qbittorrent_password):
            return net.say(link, "blocked", "Benutzer und Passwort von qBittorrent fehlen.")
        values["username"] = net.options.qbittorrent_user
        values["password"] = net.options.qbittorrent_password
    else:
        item = net.item(client)
        if not item.ok:
            return net.blocked(link, client)
        values["apiKey"] = item.api_key
    try:
        for entry in arr.list("downloadclient"):
            if entry.get("implementation") == implementation:
                have = fields_of(entry)
                where = moved(f"{have.get('host')}:{have.get('port')}", f"{host}:{port}")
                return net.say(
                    link, "already", f"{net.title(client)} ist schon eingetragen{where}."
                )
        if net.options.dry_run:
            return net.say(link, "todo", f"würde {host}:{port} eintragen (Trockenlauf).")
        if client == "sabnzbd":  # qBittorrent gets the category from Radarr and Sonarr
            try:
                key = net.item(client).api_key
                sabnzbd_category(net.control(client), key, CATEGORIES[target])
            except HttpError as error:
                state = "blocked" if error.status == 0 else "fail"
                return net.say(
                    link, state, f"Kategorie „{CATEGORIES[target]}“ in SABnzbd: {error.message}."
                )
        template = arr.template("downloadclient", implementation)
        unknown = fill(template, values)
        template.update(name=net.title(client), enable=True)
        arr.create("downloadclient", template)
    except LookupError:
        return net.say(link, "fail", f"{target} kennt „{implementation}“ nicht (Version?).")
    except HttpError as error:
        return net.error(link, error)
    note = f" (Felder, die es nicht gibt: {', '.join(unknown)})" if unknown else ""
    net.say(link, "done", f"{host}:{port} eingetragen, Kategorie {CATEGORIES[target]}{note}.")


# --- Prowlarr: applications and the FlareSolverr proxy --------------------------------------


def prowlarr_app(net: Net, link: Link) -> None:
    source, target = link.source, link.target
    prowlarr = net.servarr(target, "v1")
    if prowlarr is None:
        return net.blocked(link, target)
    item = net.item(source)
    if not item.ok:
        return net.blocked(link, source)
    implementation = "Radarr" if source in MOVIES else "Sonarr"
    url = net.inner(source, target)  # how Prowlarr reaches it
    try:
        entries = [
            e for e in prowlarr.list("applications") if e.get("implementation") == implementation
        ]
        for entry in entries:
            if norm_url(fields_of(entry).get("baseUrl")) == norm_url(url):
                return net.say(link, "already", f"{url} ist schon eingetragen.")
        for entry in entries:  # the same one under another address: do not add it twice
            if entry.get("name") == net.title(source):
                where = moved(str(fields_of(entry).get("baseUrl")), url)
                return net.say(
                    link, "already", f"{net.title(source)} ist schon eingetragen{where}."
                )
        if net.options.dry_run:
            return net.say(link, "todo", f"würde {url} eintragen (Trockenlauf).")
        template = prowlarr.template("applications", implementation)
        unknown = fill(
            template,
            {"prowlarrUrl": net.inner(target, source), "baseUrl": url, "apiKey": item.api_key},
        )
        template.update(name=net.title(source), syncLevel="fullSync")
        prowlarr.create("applications", template)
    except LookupError:
        return net.say(link, "fail", f"Prowlarr kennt „{implementation}“ nicht (Version?).")
    except HttpError as error:
        return net.error(link, error)
    note = f" (Felder, die es nicht gibt: {', '.join(unknown)})" if unknown else ""
    net.say(link, "done", f"{url} eingetragen; Prowlarr gibt seine Indexer weiter{note}.")


def indexer_proxy(net: Net, link: Link) -> None:
    prowlarr = net.servarr(link.target, "v1")
    if prowlarr is None:
        return net.blocked(link, link.target)
    host, port, _ = net.hostport(link.source, link.target)
    url = f"http://{host}:{port}/"
    try:
        for entry in prowlarr.list("indexerproxy"):
            if entry.get("implementation") == "FlareSolverr":
                where = moved(norm_url(fields_of(entry).get("host")), norm_url(url))
                return net.say(link, "already", f"FlareSolverr ist schon eingetragen{where}.")
        if net.options.dry_run:
            return net.say(link, "todo", f"würde {url} eintragen (Trockenlauf).")
        template = prowlarr.template("indexerproxy", "FlareSolverr")
        unknown = fill(template, {"host": url})
        tag = tag_id(prowlarr, FLARESOLVERR_TAG, create=True)
        template.update(name="FlareSolverr", tags=[tag])
        prowlarr.create("indexerproxy", template)
    except LookupError:
        return net.say(link, "fail", "Prowlarr kennt „FlareSolverr“ nicht (Version?).")
    except HttpError as error:
        return net.error(link, error)
    note = f" (Felder, die es nicht gibt: {', '.join(unknown)})" if unknown else ""
    net.say(
        link,
        "done",
        f"{url} eingetragen. Nur Indexer mit dem Tag „{FLARESOLVERR_TAG}“ gehen darüber: "
        f"den Tag den Indexern geben, die Cloudflare davor haben{note}.",
    )


# --- Bazarr and Seerr ------------------------------------------------------------------------


def bazarr(net: Net, link: Link) -> None:
    source, target = link.source, link.target
    item, mine = net.item(source), net.item(target)
    if not item.ok:
        return net.blocked(link, source)
    if not mine.ok:
        return net.blocked(link, target)
    section = "radarr" if source in MOVIES else "sonarr"
    host, port, base = net.hostport(source, target)
    http = Http(
        net.control(target), {"X-API-KEY": mine.api_key}, secrets=[mine.api_key, item.api_key]
    )
    try:
        current = http.get("/api/system/settings") or {}
        have = current.get(section) or {}
        used = (current.get("general") or {}).get(f"use_{section}")
        if used and have.get("apikey") and have.get("ip") not in ("", "127.0.0.1", None):
            where = moved(f"{have.get('ip')}:{have.get('port')}", f"{host}:{port}")
            return net.say(link, "already", f"{net.title(source)} ist schon eingetragen{where}.")
        if net.options.dry_run:
            return net.say(link, "todo", f"würde {host}:{port} eintragen (Trockenlauf).")
        http.post_form(
            "/api/system/settings",
            {
                f"settings-general-use_{section}": "true",
                f"settings-{section}-ip": host,
                f"settings-{section}-port": str(port),
                f"settings-{section}-base_url": base or "/",
                f"settings-{section}-ssl": "false",
                f"settings-{section}-apikey": item.api_key,
            },
        )
    except HttpError as error:
        return net.error(link, error)
    net.say(link, "done", f"{host}:{port} eingetragen und eingeschaltet.")


def _pick_profile(profiles: List[Dict[str, object]], four_k: bool) -> Optional[Dict[str, object]]:
    """A quality profile for Seerr's default: by name (2160/4K or 1080), else the first."""
    words = ("2160", "4k", "uhd", "ultra") if four_k else ("1080",)
    for profile in profiles:
        if any(w in str(profile.get("name", "")).lower() for w in words):
            return profile
    return profiles[0] if profiles else None


def seerr(net: Net, link: Link) -> None:
    source, target = link.source, link.target
    item, mine = net.item(source), net.item(target)
    if not item.ok:
        return net.blocked(link, source)
    if not mine.ok:
        return net.blocked(link, target)
    kind = "radarr" if source in MOVIES else "sonarr"
    four_k = source.endswith("4k")
    host, port, base = net.hostport(source, target)
    http = Http(
        net.control(target), {"X-Api-Key": mine.api_key}, secrets=[mine.api_key, item.api_key]
    )
    try:
        entries = http.get(f"/api/v1/settings/{kind}") or []
        for entry in entries:
            if entry.get("hostname") == host and int(entry.get("port") or 0) == port:
                return net.say(link, "already", f"{host}:{port} ist schon eingetragen.")
        for entry in entries:  # the same one under another address: do not add it twice
            if entry.get("name") == net.title(source) and bool(entry.get("is4k")) == four_k:
                where = moved(f"{entry.get('hostname')}:{entry.get('port')}", f"{host}:{port}")
                return net.say(
                    link, "already", f"{net.title(source)} ist schon eingetragen{where}."
                )
        if net.options.dry_run:
            return net.say(link, "todo", f"würde {host}:{port} eintragen (Trockenlauf).")
        probe = {"hostname": host, "port": port, "apiKey": item.api_key, "useSsl": False,
                 "baseUrl": base}  # fmt: skip
        found = http.post(f"/api/v1/settings/{kind}/test", probe) or {}
        profile = _pick_profile(found.get("profiles") or [], four_k)
        folders = [f.get("path") for f in found.get("rootFolders") or []]
        if profile is None or not folders:
            return net.say(
                link,
                "blocked",
                f"{net.title(source)} hat noch kein Qualitätsprofil oder keinen Stammordner.",
            )
        wanted = ROOT_FOLDERS[source]
        body: Dict[str, object] = {
            **probe,
            "name": net.title(source),
            "activeProfileId": profile.get("id"),
            "activeProfileName": profile.get("name"),
            "activeDirectory": wanted if wanted in folders else folders[0],
            "is4k": four_k,
            "isDefault": True,
            "tags": [],
            "overrideRule": [],
            "syncEnabled": False,
            "preventSearch": False,
            "tagRequests": False,
        }
        if kind == "radarr":
            body["minimumAvailability"] = "announced"
        else:
            body.update(seriesType="standard", animeSeriesType="standard",
                        enableSeasonFolders=True, monitorNewItems="all")  # fmt: skip
        http.post(f"/api/v1/settings/{kind}", body)
    except HttpError as error:
        return net.error(link, error)
    kind_note = " als 4K-Server" if four_k else ""
    net.say(link, "done", f"{host}:{port} eingetragen{kind_note}, Profil „{profile.get('name')}“.")


# --- what only a person can do ---------------------------------------------------------------


def manual_lines(net: Net, link: Link) -> List[str]:
    """What to type by hand, with the address as the target sees the source."""
    if link.target == "qui":
        user = net.options.qbittorrent_user or "arr"
        return [
            f"qui ({net.server('qui')}): beim ersten Öffnen ein Konto anlegen, dann „Instanz "
            f"hinzufügen“.",
            f"  Host: {net.inner('qbittorrent', 'qui')}   Benutzer: {user}"
            "   Passwort: `arr credentials`",
        ]
    if link.target == "seerr":
        return [
            f"Seerr ({net.server('seerr')}): in der Einrichtung Jellyfin wählen.",
            f"  Jellyfin-Adresse: {net.inner('jellyfin', 'seerr')}   danach: arr connect seerr",
        ]
    names = [n for n in net.options.installed if n in SERVICES and SERVICES[n].port]
    lines = [
        f"Homarr ({net.server('homarr')}): unter Verwaltung → Integrationen die Dienste mit "
        "Adresse und API-Key eintragen:"
    ]
    for name in names:
        if name != "homarr":
            lines.append(f"  {net.title(name):<15} {net.inner(name, 'homarr')}")
    return lines


def _jellyfin_moved(net: Net) -> str:
    """Seerr keeps the address of Jellyfin that was typed in at its first setup."""
    key = net.item("seerr").api_key
    try:
        have = Http(net.control("seerr"), {"X-Api-Key": key}, secrets=[key]).get(
            "/api/v1/settings/jellyfin"
        )
    except HttpError:
        return ""
    if not (have or {}).get("ip"):
        return ""
    host, port, _base = net.hostport("jellyfin", "seerr")
    return moved(f"{have['ip']}:{have.get('port')}", f"{host}:{port}")


def manual(net: Net, link: Link) -> None:
    if link.target == "seerr" and net.item("seerr").ok:  # its key counts once it is set up
        return net.say(link, "already", f"ist eingerichtet{_jellyfin_moved(net)}.")
    lines = manual_lines(net, link)
    net.report.add("skip", "\n".join(lines), link.ident, "manual")


HANDLERS: Dict[str, Handler] = {
    "login": login,
    "root_folder": root_folder,
    "download_client": download_client,
    "prowlarr_app": prowlarr_app,
    "indexer_proxy": indexer_proxy,
    "bazarr": bazarr,
    "seerr": seerr,
    "manual": manual,
}


def run(
    options: Options,
    found: Dict[str, Found],
    report: Report,
    store: Optional[SecretStore] = None,
) -> None:
    """Make the chosen service links. The apps (``kind == "app"``) are done by ``wire.run``."""
    net = Net(options, found, report, store)
    for link in selected(options):
        handler = HANDLERS.get(link.kind)
        if handler is None:
            continue
        # Manual steps are shown when asked for (--list) or when nothing narrower was chosen.
        handler(net, link)
