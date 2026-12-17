"""Domain and reverse proxy: under which name each service is reachable, the Caddyfile that arr
writes for its own Caddy, and what to enter in a proxy of the person's own.

Names are ``<service>.<domain>`` (``jellyfin.example.com``); single services can have another
name (``arr.json``: ``proxy_hosts``). The domain, the kind of certificate and the e-mail address
for Let's Encrypt are settings in ``.env`` (``ARR_DOMAIN``, ``ARR_PROXY_TLS``,
``ARR_PROXY_EMAIL``); which services are offered, and the names that differ, are in ``arr.json``.

Only what people use is offered by default (Jellyfin, Seerr, Audiobookshelf, AudioARR, Filmarr).
The admin tools (Radarr, Sonarr, Prowlarr, qBittorrent, …) only on an explicit ``arr proxy add``:
many of them let everyone from "the local network" in without a login, and through a proxy every
visitor arrives from the local network.

This module is pure (no Docker, no questions to the terminal except ``ask_proxy``), so tests can
call it directly.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional

from arrcli.catalog import CADDY, SERVICES
from arrcli.config import Home, State
from arrcli.context import Context
from arrcli.ui import UserError

NONE, CADDY_MODE, EXTERNAL = "none", "caddy", "external"
MODES = (NONE, CADDY_MODE, EXTERNAL)
MODE_TITLES = {NONE: "keiner", CADDY_MODE: "Caddy von arr", EXTERNAL: "ein eigener Proxy"}
TLS_MODES = ("auto", "internal", "off")
"""``auto``: certificates from Let's Encrypt. ``internal``: Caddy's own certificate authority
(for a network that is not on the internet; browsers warn until the root certificate is
installed). ``off``: plain http."""

CADDYFILE = "Caddyfile"
CUSTOM_DIR = "custom"
"""Folder next to the Caddyfile: its ``*.caddy`` files are imported (the person's own sites)."""

_LABEL = re.compile(r"^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$")
_EMAIL = re.compile(r"""^[^\s@{}"'`]+@[^\s@{}"'`]+\.[^\s@{}"'`]+$""")


# --- names -----------------------------------------------------------------------------------


def normalize_host(text: str, what: str = "Domain") -> str:
    """A domain name from what a person typed: ``https://Media.Example.com/start`` becomes
    ``media.example.com``. Empty stays empty. Raises ``UserError`` for what cannot be a name for
    a certificate: an address, a port, a wildcard, a single word."""
    raw = text.strip()
    if not raw:
        return ""
    raw = re.sub(r"^[A-Za-z][A-Za-z0-9+.-]*://", "", raw)
    raw = re.split(r"[/?#]", raw, maxsplit=1)[0]
    ip_error = (
        f"{what}: „{text}“ ist eine IP-Adresse. Es braucht einen Namen wie media.example.com."
    )
    if "@" in raw:
        raise UserError(f"{what}: „{text}“ hat einen Benutzernamen davor. Nur der Name, bitte.")
    if raw.startswith("[") or raw.count(":") > 1:
        raise UserError(ip_error)
    if ":" in raw:
        raise UserError(f"{what}: „{text}“ bitte ohne Port, nur der Name (media.example.com).")
    host = raw.rstrip(".").lower()
    if host.startswith("*."):
        raise UserError(f"{what}: „{text}“ ohne Stern. arr bildet die Namen selbst (jellyfin.…).")
    try:
        host = host.encode("idna").decode("ascii")
    except UnicodeError:
        raise UserError(f"{what}: „{text}“ ist kein gültiger Name.") from None
    labels = host.split(".")
    if all(label.isdigit() for label in labels):
        raise UserError(ip_error)
    if len(labels) < 2 or len(host) > 253 or not all(_LABEL.match(label) for label in labels):
        raise UserError(
            f"{what}: „{text}“ ist kein gültiger Name (zum Beispiel media.example.com)."
        )
    return host


def check_email(text: str) -> str:
    email = text.strip()
    if email and not _EMAIL.match(email):
        raise UserError(f"„{text}“ ist keine E-Mail-Adresse.")
    return email


def tls_mode(env: Dict[str, str]) -> str:
    value = env.get("ARR_PROXY_TLS", "") or "auto"
    return value if value in TLS_MODES else "auto"


def hostname(state: State, env: Dict[str, str], name: str) -> str:
    """The name under which ``name`` is offered; empty if there is no domain."""
    override = state.proxy_hosts.get(name, "")
    if override:
        return override
    domain = env.get("ARR_DOMAIN", "")
    return f"{name}.{domain}" if domain else ""


def default_services(state: State) -> List[str]:
    """What is offered unless the person says otherwise: the installed services made for
    people."""
    return [n for n in state.services() if SERVICES[n].public]


def offer_new(state: State, names: List[str]) -> List[str]:
    """After ``arr add``: the services made for people that came with it are offered too (if
    there is a proxy). Returns what was added."""
    if state.proxy == NONE:
        return []
    added = [n for n in names if SERVICES[n].public and n not in state.proxy_services]
    state.proxy_services += added
    return added


def exposable(name: str) -> bool:
    """Has a web interface that a proxy can reach."""
    return name in SERVICES and SERVICES[name].port > 0


# --- entries ---------------------------------------------------------------------------------


@dataclass(frozen=True)
class Entry:
    name: str
    title: str
    host: str
    """The public name."""
    upstream: str
    """``host:port`` as Caddy in the network of arr reaches it."""
    published: int
    """The port on the server itself (for a proxy of your own)."""
    public: bool
    """Made for people; False for an admin tool."""


def entries(state: State, env: Dict[str, str]) -> List[Entry]:
    found = []
    for name in state.exposed():
        host = hostname(state, env, name)
        if not host:
            continue
        svc = SERVICES[name]
        upstream_host = "gluetun" if name in state.tunnelled() else name
        found.append(
            Entry(
                name, svc.title, host, f"{upstream_host}:{svc.port}", svc.published_port, svc.public
            )
        )
    return found


# --- the Caddyfile ---------------------------------------------------------------------------

CADDYFILE_HEADER = (
    "# Written by arr from arr.json and .env. Do not edit: the next `arr` run overwrites it.\n"
    f"# Your own sites: files named *.caddy in the folder {CUSTOM_DIR}/ next to this one.\n"
)


def render_caddyfile(state: State, env: Dict[str, str]) -> str:
    """The same choice always gives the same text."""
    tls = tls_mode(env)
    options = []
    email = env.get("ARR_PROXY_EMAIL", "")
    if tls == "auto" and email:
        options.append(f"email {email}")
    if tls == "internal":
        options.append("local_certs")
    if tls == "off":
        options.append("auto_https off")
    lines = [CADDYFILE_HEADER]
    if options:
        lines += ["{", *[f"\t{option}" for option in options], "}", ""]
    for entry in entries(state, env):
        address = f"http://{entry.host}" if tls == "off" else entry.host
        note = "" if entry.public else " (Admin-Werkzeug, nur auf ausdrücklichen Wunsch)"
        lines += [
            f"# {entry.title}{note}",
            f"{address} {{",
            f"\treverse_proxy {entry.upstream}",
            "}",
            "",
        ]
    lines.append(f"import {CUSTOM_DIR}/*.caddy")
    return "\n".join(lines) + "\n"


def config_root(home: Home, env: Dict[str, str]) -> Path:
    return Path(env.get("CONFIG_ROOT") or home.path / "config")


def caddy_folders(root: Path) -> List[Path]:
    """The folders of Caddy below ``CONFIG_ROOT``: its Caddyfile, certificates and own state."""
    base = root / CADDY
    return [base / "etc", base / "etc" / CUSTOM_DIR, base / "data", base / "state"]


def write_caddyfile(home: Home, state: State, env: Dict[str, str]) -> bool:
    """Write the Caddyfile for the Caddy of arr. Returns True if its content changed (the
    running Caddy then has to read it again). Does nothing without that Caddy."""
    if state.proxy != CADDY_MODE:
        return False
    target = config_root(home, env) / CADDY / "etc" / CADDYFILE
    text = render_caddyfile(state, env)
    try:
        before = target.read_text(encoding="utf-8")
    except OSError:
        before = None
    if before == text:
        return False
    try:
        (target.parent / CUSTOM_DIR).mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
    except OSError as error:
        raise UserError(f"Die Caddyfile {target} lässt sich nicht schreiben: {error}") from None
    return True


# --- for a proxy of your own -----------------------------------------------------------------

NGINX_HEAD = """\
# One block per name. HTTPS on top: for example `certbot --nginx -d <name>`.
map $http_upgrade $connection_upgrade {
    default upgrade;
    ''      close;
}
"""

NGINX_SERVER = """\
server {{
    listen 80;
    server_name {host};
    client_max_body_size 100m;
    location / {{
        proxy_pass http://{target}:{port};
        proxy_http_version 1.1;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection $connection_upgrade;
    }}
}}
"""


def snippet(state: State, env: Dict[str, str], kind: str, target: str) -> str:
    """What to enter in a proxy of your own. ``target`` is the address at which that proxy
    reaches this server (``127.0.0.1`` if it runs on the same machine); every service is
    published on its port there."""
    found = entries(state, env)
    if kind == "nginx":
        text = NGINX_HEAD
        for entry in found:
            text += "\n" + NGINX_SERVER.format(host=entry.host, target=target, port=entry.published)
        return text
    if kind == "caddy":
        text = ""
        for entry in found:
            text += f"{entry.host} {{\n\treverse_proxy {target}:{entry.published}\n}}\n\n"
        return text.rstrip("\n") + "\n" if text else ""
    rows = [
        f"{entry.host:<40} -> http://{target}:{entry.published}  ({entry.title})" for entry in found
    ]
    return "\n".join(rows) + "\n" if rows else ""


# --- advice ----------------------------------------------------------------------------------

_APP_NOTES = {
    "jellyfin": (
        "Jellyfin: im Dashboard unter Netzwerk den Proxy bei „Bekannte Proxys“ eintragen, sonst "
        "sieht Jellyfin nur dessen Adresse und nicht die der Besucher."
    ),
    "seerr": (
        "Seerr: in den Einstellungen unter Allgemein die Anwendungs-URL eintragen und die "
        "Proxy-Unterstützung einschalten."
    ),
    "audiobookshelf": (
        "Audiobookshelf: bei Anmeldung über OpenID (Keycloak) steht die neue Adresse in der "
        "Rückkehr-Adresse des Clients."
    ),
    "audioarr": "AudioARR: in Keycloak die neue Adresse als gültige Rückkehr-Adresse eintragen.",
    "filmarr": "Filmarr: in Keycloak die neue Adresse als gültige Rückkehr-Adresse eintragen.",
}


def warnings(state: State, env: Dict[str, str]) -> List[str]:
    """What is risky about the current choice, in words for the person."""
    found = []
    admin = [SERVICES[n].title for n in state.exposed() if not SERVICES[n].public]
    if admin:
        what = "ist ein Verwaltungswerkzeug" if len(admin) == 1 else "sind Verwaltungswerkzeuge"
        found.append(
            f"{', '.join(admin)} {what} und von außen erreichbar. Viele lassen Zugriffe aus dem "
            "„lokalen Netz“ ohne Anmeldung zu, und über den Proxy kommt jeder Besucher von dort. "
            "Dort die Anmeldung für alle einschalten („Authentication Required“ auf „Enabled“), "
            "sonst kann jeder alles."
        )
    if state.proxy != NONE and state.exposed() and tls_mode(env) == "off":
        found.append(
            "Ohne TLS gehen Passwörter im Klartext über die Leitung. Nur im eigenen Netz oder "
            "hinter einem anderen Proxy, der HTTPS macht."
        )
    return found


def hints(state: State, env: Dict[str, str]) -> List[str]:
    """What the person still has to do outside arr, for the chosen proxy."""
    domain = env.get("ARR_DOMAIN", "")
    found = []
    if state.proxy == CADDY_MODE:
        tls = tls_mode(env)
        sample = domain or "example.com"
        found.append(
            f"DNS: jeder Name (zum Beispiel jellyfin.{sample}) muss auf diesen Server zeigen: "
            f"je ein A- oder AAAA-Eintrag, oder ein Eintrag *.{sample}."
        )
        if tls == "auto":
            found.append(
                "Router: die Ports 80 und 443 (443 auch als UDP) aus dem Internet auf diesen "
                "Server weiterleiten. Let's Encrypt prüft darüber, dass der Name dir gehört."
            )
        elif tls == "internal":
            found.append(
                "Die Zertifikate stammen von Caddys eigener Stelle. Browser warnen, bis dessen "
                "Stammzertifikat installiert ist: <Config>/caddy/data/caddy/pki/authorities/"
                "local/root.crt"
            )
    elif state.proxy == EXTERNAL:
        found.append(
            "Die Einträge für deinen Proxy: `arr proxy snippet nginx` oder `arr proxy snippet "
            "caddy`; `arr proxy snippet` zeigt die Tabelle."
        )
    found += [_APP_NOTES[n] for n in state.exposed() if n in _APP_NOTES]
    return found


def mousehole_hosts(state: State, env: Dict[str, str], current: str) -> str:
    """Mousehole answers only to the names listed: its public name joins the list if it is
    offered."""
    if "mousehole" not in state.exposed():
        return current
    host = hostname(state, env, "mousehole")
    names = [n for n in current.split(",") if n]
    if host and host not in names:
        names.append(host)
    return ",".join(names)


# --- the questions of ``arr install`` --------------------------------------------------------


def ask_proxy(
    ctx: Context,
    state: State,
    env: Dict[str, str],
    domain: str = "",
    mode: str = "",
    tls: str = "",
    email: str = "",
    busy_ports: Optional[List[int]] = None,
) -> None:
    """Domain, proxy, certificates and the services to offer, into ``state`` and ``env``.

    What was handed over (flags, ``ARR_DOMAIN`` and ``ARR_PROXY`` in the environment, an earlier
    ``.env``) is not asked again. Without a domain there is no proxy. ``busy_ports``: ports that
    are in use already (80 and 443 tell that a proxy runs here)."""
    c = ctx.console
    busy = [p for p in (busy_ports or []) if p in (80, 443)]
    mode = mode or os.environ.get("ARR_PROXY", "")
    if mode and mode not in MODES:
        raise UserError(f"Den Proxy „{mode}“ gibt es nicht. Möglich: {', '.join(MODES)}.")
    domain = domain or env.get("ARR_DOMAIN", "") or os.environ.get("ARR_DOMAIN", "")
    if domain:
        domain = normalize_host(domain)
    elif c.interactive and mode != NONE:
        c.say("")
        c.say("Sollen die Apps auch über eine Domain erreichbar sein (zum Beispiel mit HTTPS)?")
        c.dim(
            "  Ja: den Namen oder die Adresse nennen, zum Beispiel media.example.com. arr bildet "
            "daraus jellyfin.media.example.com usw. Nein: Enter (nur im eigenen Netz)."
        )
        while not domain:
            answer = c.ask("Domain (Enter: keine)")
            if not answer:
                break
            try:
                domain = normalize_host(answer)
            except UserError as error:
                c.warn(str(error))
    if not domain:
        if mode in (CADDY_MODE, EXTERNAL):
            raise UserError(
                f"Der Proxy ({mode}) braucht eine Domain: bei `arr install` --domain "
                "media.example.com (oder ARR_DOMAIN), sonst `arr config set ARR_DOMAIN "
                "media.example.com`."
            )
        return
    env["ARR_DOMAIN"] = domain
    if not mode:
        mode = _ask_mode(ctx, busy) if c.interactive else CADDY_MODE
    if mode == NONE:
        c.say(f"Die Domain {domain} ist gemerkt; ohne Proxy wird noch nichts darunter angeboten.")
        return
    if mode == CADDY_MODE:
        if CADDY not in state.services():
            state.packages.append("proxy")
        tls = tls or os.environ.get("ARR_PROXY_TLS", "") or env.get("ARR_PROXY_TLS", "")
        if not tls and c.interactive:
            tls = _ask_tls(ctx)
        if tls and tls not in TLS_MODES:
            raise UserError(f"Zertifikate „{tls}“ gibt es nicht. Möglich: {', '.join(TLS_MODES)}.")
        if tls:
            env["ARR_PROXY_TLS"] = tls
        email = email or os.environ.get("ARR_PROXY_EMAIL", "") or env.get("ARR_PROXY_EMAIL", "")
        if not email and c.interactive and tls_mode(env) == "auto":
            c.dim("  Let's Encrypt schreibt an diese Adresse, wenn ein Zertifikat ausläuft.")
            while True:
                try:
                    email = check_email(c.ask("E-Mail-Adresse (Enter: ohne)"))
                    break
                except UserError as error:
                    c.warn(str(error))
        if email:
            env["ARR_PROXY_EMAIL"] = check_email(email)
    else:
        state.proxy_external = True
    if not state.proxy_services:
        state.proxy_services = default_services(state)
    if c.interactive and state.proxy_services:
        _ask_services(ctx, state, domain)


def _ask_mode(ctx: Context, busy: List[int]) -> str:
    c = ctx.console
    c.say("")
    c.say("Wer macht den Zugriff von außen (Reverse Proxy)?")
    c.say("  1) Caddy von arr (Zertifikate von Let's Encrypt, alles automatisch)")
    c.say("  2) Ein Proxy, den es schon gibt (nginx, Traefik, Nginx Proxy Manager …):")
    c.say("     arr sagt, was dort einzutragen ist")
    c.say("  3) Keiner. Die Domain wird nur gemerkt")
    default = "2" if busy else "1"
    if busy:
        c.warn(
            f"Auf diesem Server sind die Ports {' und '.join(map(str, busy))} schon belegt, "
            "wahrscheinlich läuft schon ein Proxy. Caddy von arr bräuchte diese Ports."
        )
    while True:
        answer = c.ask("Nummer", default)
        if answer in ("1", "2", "3"):
            return (CADDY_MODE, EXTERNAL, NONE)[int(answer) - 1]
        c.warn("Bitte 1, 2 oder 3.")


def _ask_tls(ctx: Context) -> str:
    c = ctx.console
    c.say("")
    c.say("Zertifikate für HTTPS:")
    c.say("  auto      Let's Encrypt: Browser vertrauen sofort. Der Server muss aus dem Internet")
    c.say("            auf den Ports 80 und 443 erreichbar sein, die Namen müssen auf ihn zeigen")
    c.say("  internal  Caddys eigene Stelle: für ein Netz ohne Internet, Browser warnen zuerst")
    c.say("  off       kein HTTPS (nur hinter einem anderen Proxy oder im eigenen Netz)")
    while True:
        answer = c.ask("Zertifikate", "auto")
        if answer in TLS_MODES:
            return answer
        c.warn(f"Bitte {', '.join(TLS_MODES)}.")


def _ask_services(ctx: Context, state: State, domain: str) -> None:
    c = ctx.console
    c.say("")
    c.say("Diese Apps werden unter eigenem Namen angeboten:")
    for name in state.proxy_services:
        c.say(f"  {name}.{domain}  ({SERVICES[name].title})")
    c.dim(
        "  Verwaltungswerkzeuge wie Radarr, Sonarr oder qBittorrent bleiben absichtlich "
        "draußen (später: arr proxy add NAME)."
    )
    if c.confirm("So anbieten?", default=True):
        return
    answer = c.ask("Welche (Namen mit Komma, Enter: keine)")
    wanted = [n.strip() for n in answer.split(",") if n.strip()]
    unknown = [n for n in wanted if n not in state.services() or not exposable(n)]
    if unknown:
        raise UserError(f"Das gibt es hier nicht: {', '.join(unknown)}.")
    state.proxy_services = wanted
