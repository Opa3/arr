"""Entering what ``keys.py`` found into AudioARR and Filmarr, and linking the two apps.

Rules that hold everywhere in here:

* Nothing that is already set up is overwritten unless ``force`` is on: a person may have
  changed it in the web UI on purpose, and the apps do not tell their secrets back.
* A service that arr cannot find a key for is skipped with the reason, never guessed.
* ``dry_run`` reads and plans, but creates no account and changes no setting.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from arrcli.catalog import SERVICES
from arrcli.connect.apps import App, new_admin_password, wait_for_setup_code
from arrcli.connect.keys import Found, discover
from arrcli.http import Http, HttpError
from arrcli.ui import UserError

FILMARR_KINDS = ["seerr", "radarr", "sonarr", "jellyfin", "bazarr", "prowlarr", "sabnzbd"]
"""Connections of Filmarr that need only an address and an API key. qBittorrent follows
separately: it needs a login."""
AUDIOARR_KEYED = ["prowlarr", "sabnzbd"]
EBOOK_FOLDER = "/data/ebooks"


@dataclass
class Options:
    config_root: Path
    installed: List[str]
    """Services to consider. For an install by arr: the installed ones; otherwise every service
    that has a config folder."""
    tunnelled: List[str] = field(default_factory=list)
    address_mode: str = "container"
    """``container``: ``http://radarr:7878`` (apps and services in one Docker network);
    ``host``: ``http://<host ip>:<published port>`` (works for any setup, e.g. YAMS)."""
    host_ip: str = ""
    audioarr_url: str = "http://127.0.0.1:8585"
    filmarr_url: str = "http://127.0.0.1:8586"
    audioarr_inner: str = "http://audioarr:8585"
    filmarr_inner: str = "http://filmarr:8586"
    keys: Dict[str, str] = field(default_factory=dict)
    qbittorrent_user: str = ""
    qbittorrent_password: str = ""
    abs_token: str = ""
    abs_url: str = ""
    urls: Dict[str, str] = field(default_factory=dict)
    dirs: Dict[str, Path] = field(default_factory=dict)
    force: bool = False
    dry_run: bool = False
    rotate_keys: bool = False
    gateway: str = ""
    """The address of the server in arr's Docker network (the first one of ``ARR_SUBNET``): how a
    service inside the VPN tunnel reaches a published port of one outside, which it cannot find by
    its name."""
    reach: Dict[str, str] = field(default_factory=dict)
    """How arr itself reaches a service, where that is not its published port on this server
    (the tests point it at stand-ins)."""
    names: List[str] = field(default_factory=list)
    """Only links of these services: one name = every link it is part of; several = only the
    links between them."""
    into: List[str] = field(default_factory=list)
    """Only links that enter something *into* these services (with ``names``: only those
    names, entered into these)."""
    logins: bool = False
    """Set a login where a service lets everybody in (``logins.py``) and go through the first setup
    of those that want one (``setup.py``). Only for an installation by arr: in a system that
    somebody else set up it is not arr's business."""
    planned: List[str] = field(default_factory=list)
    """Services whose first setup this dry run left out: they have no API key yet, but will."""
    tdarr_api_key: str = ""
    """The key arr gave Tdarr (``.env``): Tdarr keeps none in a file arr could read."""
    gpu: str = ""
    """The graphics card that Jellyfin's container has (``intel``, ``amd``, ``nvidia``)."""
    gpu_device: str = ""
    vainfo: Optional[Callable[[str], str]] = None
    """What the card at this device can do, asked in Jellyfin's container."""
    ebook_library: bool = False
    """Audiobookshelf shows ``EBOOK_FOLDER``, as this run saw or made it."""
    browser: Dict[str, str] = field(default_factory=dict)
    """Where a browser finds a service, if it has a public name; else the port on the server."""

    def wants(self, source: str, target: str) -> bool:
        """Is the link "``source`` is entered into ``target``" chosen? ``source`` is empty for
        a step that only concerns the target (a root folder)."""
        if self.into:
            return target in self.into and (not self.names or source in self.names)
        if not self.names:
            return True
        if len(self.names) == 1:
            return self.names[0] in (source, target)
        return source in self.names and target in self.names

    @property
    def filtered(self) -> bool:
        return bool(self.names or self.into)


@dataclass
class Line:
    level: str
    """``ok``, ``skip``, ``warn`` or ``fail``."""
    text: str
    link: Optional[Tuple[str, str, str]] = None
    """``(source, target, what)`` if the line is about one link (see ``links.py``)."""
    state: str = ""
    """``done``, ``already``, ``todo`` (would be done), ``blocked`` (cannot, with the reason in
    the text), ``fail`` or ``manual``."""


@dataclass
class Report:
    lines: List[Line] = field(default_factory=list)

    def add(
        self,
        level: str,
        text: str,
        link: Optional[Tuple[str, str, str]] = None,
        state: str = "",
    ) -> None:
        self.lines.append(Line(level, text, link, state))

    @property
    def failed(self) -> bool:
        return any(line.level == "fail" for line in self.lines)


class SecretStore:
    """``.arr-secrets.json``: what arr made up itself (admin passwords, API keys)."""

    def __init__(self, load: Callable[[], Dict[str, Any]], save: Callable[[Dict[str, Any]], None]):
        self._load, self._save = load, save

    def get(self, name: str) -> Dict[str, Any]:
        return dict(self._load().get(name, {}))

    def put(self, name: str, **values: Any) -> None:
        data = self._load()
        data[name] = {**data.get(name, {}), **values}
        self._save(data)

    def drop(self, name: str) -> None:
        data = self._load()
        if data.pop(name, None) is not None:
            self._save(data)


# --- addresses -----------------------------------------------------------------------------


def service_url(name: str, found: Found, options: Options) -> str:
    """How the apps reach a service."""
    if name in options.urls:
        return options.urls[name].rstrip("/")
    svc = SERVICES.get(name)
    if options.address_mode == "host":
        port = (svc.published_port if svc else 0) or found.port
        return f"http://{options.host_ip}:{port}{found.url_base}"
    tunnel = name in options.tunnelled
    # In the tunnel a service that shares its port with another listens on another one.
    port = svc.tunnel_port if tunnel and svc and svc.tunnel_port else (found.port or 0)
    host = "gluetun" if tunnel else name
    return f"http://{host}:{port}{found.url_base}"


# --- access to the two apps ----------------------------------------------------------------


def ensure_access(
    app: App,
    options: Options,
    store: SecretStore,
    get_logs: Callable[[str], str],
    report: Report,
) -> Optional[str]:
    """An API key for the app: the one given, the one arr saved, or a new account's."""
    saved = store.get(app.name)
    for source, key in (
        ("angegeben", options.keys.get(app.name)),
        ("gespeichert", saved.get("api_key")),
    ):
        if key and app.key_works(key):
            return key
        if key:
            report.add("warn", f"{app.title}: der {source}e API-Key gilt nicht (mehr).")

    if app.waiting_for_setup():
        if options.dry_run:
            report.add("skip", f"{app.title}: würde den Admin-Zugang anlegen (Trockenlauf).")
            return None
        code = wait_for_setup_code(get_logs, app.name)
        if not code:
            raise UserError(
                f"Im Log von {app.name} steht kein „setup code“. Läuft der Container, und ist "
                f"das Log nicht schon voll? `docker logs {app.name} | grep 'setup code'`"
            )
        password = new_admin_password()
        key = app.set_up(code, "admin", password)
        store.put(app.name, api_key=key, admin_user="admin", admin_password=password)
        report.add(
            "ok",
            f"{app.title}: Admin-Zugang „admin“ angelegt (Passwort: `arr credentials`) "
            "und API-Key erzeugt.",
        )
        return key

    if options.rotate_keys and saved.get("admin_password"):
        if options.dry_run:
            report.add("skip", f"{app.title}: würde einen neuen API-Key erzeugen (Trockenlauf).")
            return None
        key = app.log_in_and_new_key(saved["admin_user"], saved["admin_password"])
        store.put(app.name, api_key=key)
        report.add("warn", f"{app.title}: neuer API-Key erzeugt, der alte gilt nicht mehr.")
        return key

    raise UserError(
        f"{app.title} hat schon einen Admin, und arr kennt keinen gültigen API-Key. In "
        f"{app.title} unter Einstellungen → Anmeldung → „API-Key erzeugen“ einen holen, dann "
        f"`arr connect --{app.name}-key`: es fragt danach (Skripte: ARR_{app.name.upper()}_KEY). "
        "Mit --rotate-keys macht arr das selbst, wenn es den Admin angelegt hat."
    )


def _no_key(report: Report, app: str, name: str, reason: str, options: Options) -> None:
    """The line for a service whose key is missing: it comes with the first setup that this dry
    run only announces, or something is in the way."""
    label = f"{SERVICES[app].title} ← {SERVICES[name].title}"
    link = (name, app, "Verbindung")
    if name in options.planned:
        report.add("skip", f"{label}: {AFTER_SETUP}", link, "todo")
    else:
        report.add("skip", f"{label}: {reason}", link, "blocked")


AFTER_SETUP = "kommt nach der Ersteinrichtung (Trockenlauf)."


# --- Filmarr -------------------------------------------------------------------------------


TDARR_SERVER_PORT = 8266


def wire_filmarr(http: Http, found: Dict[str, Found], options: Options, report: Report) -> None:
    existing: Dict[str, Dict[str, Any]] = {}
    for row in http.get("/api/v1/connections") or []:
        existing[row["kind"]] = row

    plan: List[Dict[str, Any]] = []
    for kind in FILMARR_KINDS:
        item = found.get(kind)
        if item is None or kind not in options.installed or not options.wants(kind, "filmarr"):
            continue
        if not item.ok:
            _no_key(report, "filmarr", kind, f"{item.problem}.", options)
            continue
        plan.append(
            {"kind": kind, "base_url": service_url(kind, item, options), "api_key": item.api_key}
        )
    if "qbittorrent" in options.installed and options.wants("qbittorrent", "filmarr"):
        if options.qbittorrent_user and options.qbittorrent_password:
            qb = Found("qbittorrent", port=SERVICES["qbittorrent"].port)
            plan.append(
                {
                    "kind": "qbittorrent",
                    "base_url": service_url("qbittorrent", qb, options),
                    "username": options.qbittorrent_user,
                    "password": options.qbittorrent_password,
                }
            )
        else:
            report.add(
                "skip", "Filmarr ← qBittorrent: Benutzer und Passwort fehlen.",
                ("qbittorrent", "filmarr", "Verbindung"), "blocked",
            )  # fmt: skip

    if "tdarr" in options.installed and options.wants("tdarr", "filmarr") and options.tdarr_api_key:
        server = Found("tdarr", port=TDARR_SERVER_PORT)  # not the web page: the API of its server
        plan.append(
            {
                "kind": "tdarr",
                "base_url": service_url("tdarr", server, options),
                "api_key": options.tdarr_api_key,
            }
        )

    for entry in plan:
        _apply_connection(http, existing.get(entry["kind"]), entry, options, report)


def _apply_connection(
    http: Http,
    current: Optional[Dict[str, Any]],
    entry: Dict[str, Any],
    options: Options,
    report: Report,
) -> None:
    title = SERVICES[entry["kind"]].title
    label = f"Filmarr ← {title}"
    link = (entry["kind"], "filmarr", "Verbindung")
    if current and not options.force:
        report.add(
            "skip", f"{label}: schon eingetragen (mit --force überschreiben).", link, "already"
        )
        return
    if options.dry_run:
        report.add(
            "skip", f"{label}: würde {entry['base_url']} eintragen (Trockenlauf).", link, "todo"
        )
        return
    try:
        if current:
            changes = {k: v for k, v in entry.items() if k != "kind"}
            row = http.patch(f"/api/v1/connections/{current['id']}", changes)
        else:
            row = http.post("/api/v1/connections", entry)
        result = http.post(f"/api/v1/connections/{row['id']}/test") or {}
    except HttpError as error:
        if entry["kind"] == "tdarr" and error.status == 422 and not current:
            report.add(
                "skip", f"{label}: diese Version von Filmarr kennt Tdarr noch nicht. Nach "
                "`arr update filmarr`: `arr connect filmarr`.", link, "blocked",
            )  # fmt: skip
            return
        report.add("fail", f"{label}: {error.message}", link, "fail")
        return
    verb = "aktualisiert" if current else "eingetragen"
    if result.get("ok"):
        version = f" (Version {result['version']})" if result.get("version") else ""
        report.add("ok", f"{label}: {verb}, Verbindung geht{version}.", link, "done")
    else:
        report.add(
            "warn", f"{label}: {verb}, aber der Test sagt: {result.get('message', '?')}",
            link, "done",
        )  # fmt: skip


# --- AudioARR ------------------------------------------------------------------------------


def wire_audioarr(http: Http, found: Dict[str, Found], options: Options, report: Report) -> None:
    for name in AUDIOARR_KEYED:
        item = found.get(name)
        if item is None or name not in options.installed or not options.wants(name, "audioarr"):
            continue
        if not item.ok:
            report.add(
                "skip", f"AudioARR ← {SERVICES[name].title}: {item.problem}.",
                (name, "audioarr", "Verbindung"), "blocked",
            )  # fmt: skip
            continue
        values = {"url": service_url(name, item, options), "api_key": item.api_key}
        _apply_section(http, name, values, "api_key_set", options, report)

    if "qbittorrent" in options.installed and options.wants("qbittorrent", "audioarr"):
        if options.qbittorrent_user and options.qbittorrent_password:
            qb = Found("qbittorrent", port=SERVICES["qbittorrent"].port)
            values = {
                "url": service_url("qbittorrent", qb, options),
                "username": options.qbittorrent_user,
                "password": options.qbittorrent_password,
            }
            _apply_section(http, "qbittorrent", values, "password_set", options, report)
        else:
            report.add(
                "skip", "AudioARR ← qBittorrent: Benutzer und Passwort fehlen.",
                ("qbittorrent", "audioarr", "Verbindung"), "blocked",
            )  # fmt: skip

    if "audiobookshelf" in options.installed and options.wants("audiobookshelf", "audioarr"):
        if options.abs_token:
            abs_host = "gluetun" if "audiobookshelf" in options.tunnelled else "audiobookshelf"
            url = options.abs_url or (
                f"http://{options.host_ip}:13378"
                if options.address_mode == "host"
                else f"http://{abs_host}:80"
            )
            _apply_section(
                http, "audiobookshelf", {"url": url, "token": options.abs_token},
                "token_set", options, report,
            )  # fmt: skip
            _choose_library(http, options, report)
            if options.ebook_library:
                _ebook_folder(http, options, report)
        else:
            _no_key(
                report, "audioarr", "audiobookshelf",
                "API-Schlüssel fehlt. In Audiobookshelf unter Einstellungen → API-Schlüssel einen "
                "holen (ältere Versionen: das Token beim Benutzer), dann `arr connect "
                "--abs-token`.",
                options,
            )  # fmt: skip


def _apply_section(
    http: Http,
    section: str,
    values: Dict[str, str],
    secret_flag: str,
    options: Options,
    report: Report,
) -> None:
    title = section if section not in SERVICES else SERVICES[section].title
    label = f"AudioARR ← {title}"
    link = (section, "audioarr", "Verbindung")
    try:
        current = http.get(f"/api/v1/settings/{section}") or {}
        if current.get("url") and current.get(secret_flag) and not options.force:
            report.add(
                "skip", f"{label}: schon eingetragen (mit --force überschreiben).", link, "already"
            )
            return
        if options.dry_run:
            report.add(
                "skip", f"{label}: würde {values['url']} eintragen (Trockenlauf).", link, "todo"
            )
            return
        http.patch(f"/api/v1/settings/{section}", values)
        result = http.post(f"/api/v1/settings/{section}/test", {}) or {}
    except HttpError as error:
        report.add("fail", f"{label}: {error.message}", link, "fail")
        return
    if result.get("ok"):
        report.add("ok", f"{label}: eingetragen, Verbindung geht.", link, "done")
    else:
        report.add(
            "warn", f"{label}: eingetragen, aber der Test sagt: {result.get('message', '?')}",
            link, "done",
        )  # fmt: skip


def _choose_library(http: Http, options: Options, report: Report) -> None:
    """Point AudioARR at the Audiobookshelf library that shows ``/data/books``."""
    if options.dry_run:
        return
    try:
        current = http.get("/api/v1/settings/audiobookshelf") or {}
        if current.get("library_id") and not options.force:
            return
        answer = http.post("/api/v1/settings/audiobookshelf/libraries", {}) or {}
        books = [lib for lib in answer.get("libraries", []) if lib.get("media_type") == "book"]
        root = (http.get("/api/v1/settings/library") or {}).get("root", "/data/books")
        match = [lib for lib in books if root in lib.get("folders", [])] or (
            books if len(books) == 1 else []
        )
        if len(match) == 1:
            http.patch("/api/v1/settings/audiobookshelf", {"library_id": match[0]["id"]})
            report.add("ok", f"AudioARR ← Audiobookshelf: Bibliothek „{match[0]['name']}“ gewählt.")
        else:
            report.add(
                "warn",
                "AudioARR ← Audiobookshelf: keine eindeutige Bibliothek für "
                f"{root}. In AudioARR unter Einstellungen → Verbindungen wählen.",
            )
    except HttpError as error:
        report.add("fail", f"AudioARR ← Audiobookshelf (Bibliothek): {error.message}")


def _ebook_folder(http: Http, options: Options, report: Report) -> None:
    """The folder of the library that arr makes for e-books (``setup.LIBRARIES``). Whether people
    may ask for e-books stays off: that is the person's choice."""
    if options.dry_run:
        return
    try:
        if (http.get("/api/v1/settings/ebooks") or {}).get("folder"):
            return
        http.patch("/api/v1/settings/ebooks", {"folder": EBOOK_FOLDER})
    except HttpError as error:
        if error.status not in (404, 405):  # AudioARR before 0.16 knows no e-books
            report.add("fail", f"AudioARR (E-Book-Ordner): {error.message}")
        return
    report.add(
        "ok",
        f"AudioARR: E-Book-Ordner {EBOOK_FOLDER} eingetragen. Erlauben musst du E-Books selbst: "
        "Einstellungen → Wunsch-Portal.",
    )


# --- the two apps know each other ----------------------------------------------------------


def link_apps(
    audioarr: Optional[Http], filmarr: Optional[Http],
    keys: Dict[str, str], options: Options, report: Report,
) -> None:  # fmt: skip
    """AudioARR gets Filmarr's address and key, Filmarr gets AudioARR's. Each only reads from
    the other. The shared overview stays off: switching it on is the person's choice."""
    if audioarr is None or filmarr is None:
        return
    pairs = (
        ("AudioARR ← Filmarr", audioarr, "filmarr", options.filmarr_inner, keys["filmarr"],
         "/api/v1/settings/filmarr/test", ("filmarr", "audioarr", "Verbindung")),
        ("Filmarr ← AudioARR", filmarr, "audioarr", options.audioarr_inner, keys["audioarr"],
         "/api/v1/companions/audioarr/test", ("audioarr", "filmarr", "Verbindung")),
    )  # fmt: skip
    for label, http, section, url, key, test, link in pairs:
        if not options.wants(link[0], link[1]):
            continue
        try:
            current = http.get(f"/api/v1/settings/{section}") or {}
            if current.get("url") and current.get("api_key_set") and not options.force:
                report.add(
                    "skip", f"{label}: schon eingetragen (mit --force überschreiben).",
                    link, "already",
                )  # fmt: skip
                continue
            if options.dry_run:
                report.add("skip", f"{label}: würde {url} eintragen (Trockenlauf).", link, "todo")
                continue
            http.patch(f"/api/v1/settings/{section}", {"url": url, "api_key": key})
            result = http.post(test, {}) or {}
        except HttpError as error:
            report.add("fail", f"{label}: {error.message}", link, "fail")
            continue
        if result.get("ok"):
            report.add("ok", f"{label}: verbunden.", link, "done")
        else:
            report.add(
                "warn", f"{label}: eingetragen, aber der Test sagt: {result.get('message', '?')}",
                link, "done",
            )  # fmt: skip


# --- the whole run -------------------------------------------------------------------------


def run(
    options: Options,
    store: SecretStore,
    get_logs: Callable[[str], str],
    wanted_apps: List[str],
) -> Report:
    report = Report()
    names = [n for n in options.installed if n not in ("audioarr", "filmarr")]
    found = discover(options.config_root, names, options.dirs)
    for name, item in found.items():
        if item.ok:
            report.add("ok", f"{SERVICES[name].title}: API-Key gefunden ({item.path}).")

    from arrcli.connect import links  # links.py needs this module: import it late

    links.run(options, found, report, store)

    apps: Dict[str, App] = {}
    https: Dict[str, Http] = {}
    keys: Dict[str, str] = {}
    urls = {"audioarr": options.audioarr_url, "filmarr": options.filmarr_url}
    for name in links.apps_needed(options, wanted_apps):
        app = App(name, urls[name])
        if not app.reachable():
            report.add("warn", f"{app.title} antwortet unter {app.base_url} nicht, übersprungen.")
            continue
        try:
            key = ensure_access(app, options, store, get_logs, report)
        except (UserError, HttpError) as error:
            report.add("fail", f"{app.title}: {getattr(error, 'message', None) or error}")
            continue
        if key is None:
            continue
        apps[name], keys[name], https[name] = app, key, app.with_key(key)

    if "audioarr" in https:
        wire_audioarr(https["audioarr"], found, options, report)
    if "filmarr" in https:
        wire_filmarr(https["filmarr"], found, options, report)
    if len(https) == 2:
        link_apps(https["audioarr"], https["filmarr"], keys, options, report)
    return report
