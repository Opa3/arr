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

Behind a proxy an app only sees the proxy, so the proxy tells it who the visitor is
(``X-Forwarded-For``) and that they came over https. Anyone could write that, so AudioARR and
Filmarr believe it from one side only: Caddy from arr, the container of Newt, or the address of a
proxy of the person's own (``ARR_PROXY_IP``). ``trusted`` works out these addresses.

This module is pure (no Docker, no questions to the terminal except ``ask_proxy``), so tests can
call it directly.
"""

from __future__ import annotations

import ipaddress
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Sequence

from arrcli import files, firstrun, newt
from arrcli.catalog import CADDY, SERVICES, SOCKET_PROXY
from arrcli.config import DEFAULT_SUBNET, Home, State
from arrcli.context import Context
from arrcli.ui import UserError

NONE, CADDY_MODE, NEWT_MODE, EXTERNAL = "none", "caddy", "newt", "external"
MODES = (NONE, CADDY_MODE, NEWT_MODE, EXTERNAL)
MODE_TITLES = {
    NONE: "keiner",
    CADDY_MODE: "Caddy von arr",
    NEWT_MODE: "nur Newt (Pangolin)",
    EXTERNAL: "ein eigener Proxy",
}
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


def title(state: State, env: Dict[str, str]) -> str:
    """Who the proxy is, in words; with its address if it is the person's own."""
    address = env.get("ARR_PROXY_IP", "") if state.proxy == EXTERNAL else ""
    return MODE_TITLES[state.proxy] + (f", {address.replace(',', ', ')}" if address else "")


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
    if state.proxy in (NONE, NEWT_MODE):  # behind Newt, ``newt.offer_new`` lets them in
        return []
    added = [n for n in names if SERVICES[n].public and n not in state.proxy_services]
    state.proxy_services += added
    return added


def exposable(name: str) -> bool:
    """Has a web interface that a proxy can reach."""
    return name in SERVICES and SERVICES[name].published_port > 0


# --- whom the apps believe -------------------------------------------------------------------

LOOPBACK = "127.0.0.1"
"""In ``ARR_PROXY_IP``: the proxy runs on this server, as a program or in another container."""
WIDEST = 8
"""The largest network that may be the proxy (``10.0.0.0/8``); wider would be "everyone"."""


def check_subnet(text: str, name: str = "ARR_SUBNET") -> ipaddress.IPv4Network:
    """The Docker network behind ``text``, or ``UserError``."""
    try:
        network = ipaddress.IPv4Network(text.strip(), strict=False)
    except ValueError:
        network = None
    if network is None or network.prefixlen > 28:
        raise UserError(f"{name}: „{text}“ ist kein Netz wie {DEFAULT_SUBNET} (höchstens /28).")
    return network


def normalize_addresses(text: str, own: Sequence[str] = ()) -> str:
    """The addresses of a proxy as they are kept: IPv4 addresses or networks, with a comma between.
    ``own`` are the addresses of this server: a proxy that runs here is ``127.0.0.1`` as well,
    because the containers may see it under the address that Docker has for the server."""
    found: List[str] = []
    for part in re.split(r"[\s,;]+", text.strip()):
        if not part:
            continue
        if part.lower() == "localhost":
            part = LOOPBACK
        try:
            network = ipaddress.IPv4Network(part, strict=False)
        except ValueError:
            raise UserError(
                f"„{part}“ ist keine IPv4-Adresse. Gemeint ist die Adresse des Proxys, zum "
                "Beispiel 192.168.1.5 (oder ein Netz wie 192.168.1.0/24)."
            ) from None
        if network.prefixlen < WIDEST:
            raise UserError(f"„{part}“ ist fast jeder. Es braucht die Adresse des Proxys selbst.")
        single = network.prefixlen == 32
        address = str(network.network_address) if single else str(network)
        if network.is_loopback:
            address = LOOPBACK
        elif single and address in own:
            found.append(LOOPBACK)
        found.append(address)
    return ",".join(dict.fromkeys(found))


def trusted(state: State, env: Dict[str, str]) -> str:
    """The addresses that AudioARR and Filmarr believe, with a comma between: exactly the proxy
    that was chosen. Empty: nobody (no proxy, or its address is not known)."""
    if state.proxy == CADDY_MODE:
        return env.get("ARR_CADDY_IP", "")
    if state.proxy == NEWT_MODE:
        return env.get("ARR_NEWT_IP", "")
    if state.proxy != EXTERNAL:
        return ""
    # What runs on this server, other containers included, comes through a published port and
    # reaches a container from the first address of its network.
    server = str(check_subnet(env.get("ARR_SUBNET") or DEFAULT_SUBNET).network_address + 1)
    known = [a for a in env.get("ARR_PROXY_IP", "").split(",") if a]
    return ",".join(dict.fromkeys(server if a == LOOPBACK else a for a in known))


def _subnet_after(arr: ipaddress.IPv4Network, place: int) -> ipaddress.IPv4Network:
    """The network ``place`` steps after the one of arr (``172.29.61.0/24``), as many before it if
    that would leave the private addresses."""
    size = max(24, arr.prefixlen)
    step = 2 ** (32 - size)
    after = int(arr.broadcast_address) + 1 + (place - 1) * step
    if after <= 0xFFFFFFFF and ipaddress.IPv4Network((after, size), strict=False).is_private:
        return ipaddress.IPv4Network((after, size), strict=False)
    return ipaddress.IPv4Network((int(arr.network_address) - place * step, size), strict=False)


def _own_subnet(
    env: Dict[str, str], name: str, taken: List[ipaddress.IPv4Network]
) -> ipaddress.IPv4Network:
    """The network under ``name`` in ``.env``; a new one if there is none or it overlaps one of the
    others."""
    if env.get(name):
        network = check_subnet(env[name], name)
        if not any(network.overlaps(other) for other in taken):
            return network
    place = 1 if name == "ARR_NEWT_SUBNET" else 2
    while True:
        network = _subnet_after(taken[0], place)
        if not any(network.overlaps(other) for other in taken):
            env[name] = str(network)
            return network
        place += 1


def sync_addresses(state: State, env: Dict[str, str]) -> None:
    """Work out the addresses in ``.env`` that follow from the choice. Caddy, Newt and the socket
    proxy get the last address of their network (Docker hands them out from the front), so it stays
    theirs."""
    arr = check_subnet(env.get("ARR_SUBNET") or DEFAULT_SUBNET)
    found = {"ARR_CADDY_IP": "", "ARR_NEWT_IP": "", "ARR_PROXY_TRUSTED": "", "ARR_SOCKET_IP": "",
             "ARR_SOCKET_GATEWAY": ""}  # fmt: skip
    taken = [arr]
    if CADDY in state.services():
        found["ARR_CADDY_IP"] = str(arr.broadcast_address - 1)
    if state.newt:
        network = _own_subnet(env, "ARR_NEWT_SUBNET", taken)
        found["ARR_NEWT_IP"] = str(network.broadcast_address - 1)
        taken.append(network)
    if SOCKET_PROXY in state.services():
        network = _own_subnet(env, "ARR_SOCKET_SUBNET", taken)
        found["ARR_SOCKET_IP"] = str(network.broadcast_address - 1)
        found["ARR_SOCKET_GATEWAY"] = str(network.network_address + 1)
    env.update(found)
    env["ARR_PROXY_TRUSTED"] = trusted(state, env)
    for name in found:
        if not env[name]:
            del env[name]


def needs_domain(state: State, env: Dict[str, str]) -> bool:
    """Is a domain missing? Caddy cannot work without one. For a proxy of the person's own either
    the domain or its address is enough, and the names behind Newt are chosen in Pangolin."""
    if env.get("ARR_DOMAIN"):
        return False
    return state.proxy == CADDY_MODE or (state.proxy == EXTERNAL and not env.get("ARR_PROXY_IP"))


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
    waiting: bool = False
    """Nobody has set it up yet (``firstrun.py``)."""


def entries(state: State, env: Dict[str, str]) -> List[Entry]:
    found = []
    for name in state.exposed():
        host = hostname(state, env, name)
        if not host:
            continue
        svc = SERVICES[name]
        tunnel = name in state.tunnelled()
        upstream = f"gluetun:{svc.port_in(True)}" if tunnel else f"{name}:{svc.port}"
        waiting = name in state.proxy_waiting
        found.append(
            Entry(name, svc.title, host, upstream, svc.published_port, svc.public, waiting)
        )
    return found


# --- the Caddyfile ---------------------------------------------------------------------------

CADDYFILE_HEADER = (
    "# Written by arr from arr.json and .env. Do not edit: the next `arr` run overwrites it.\n"
    f"# Your own sites: files named *.caddy in the folder {CUSTOM_DIR}/ next to this one.\n"
)


CLOSED = "Dieser Dienst ist noch nicht eingerichtet. Auf dem Server einmal ausführen: arr connect"
"""What Caddy answers for a service that nobody has set up yet."""


def render_caddyfile(state: State, env: Dict[str, str]) -> str:
    """The same choice always gives the same text."""
    tls = tls_mode(env)
    options = []
    email = env.get("ARR_PROXY_EMAIL", "")
    if tls == "auto" and email:
        options.append(f"email {email}")
    if tls == "internal":
        options += ["local_certs", "skip_install_trust"]  # nobody browses from the container
    if tls == "off":
        options.append("auto_https off")
    lines = [CADDYFILE_HEADER]
    if options:
        lines += ["{", *[f"\t{option}" for option in options], "}", ""]
    for entry in entries(state, env):
        address = f"http://{entry.host}" if tls == "off" else entry.host
        note = "" if entry.public else " (Admin-Werkzeug, nur auf ausdrücklichen Wunsch)"
        site = [f"\treverse_proxy {entry.upstream}"]
        if entry.waiting:
            note = " (noch nicht eingerichtet: zu, bis `arr connect` es eingerichtet hat)"
            site = [
                '\theader Content-Type "text/plain; charset=utf-8"',
                f'\trespond "{CLOSED}" 503',
            ]
        lines += [f"# {entry.title}{note}", f"{address} {{", *site, "}", ""]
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
        files.make_folder(target.parent / CUSTOM_DIR)
        files.replace(target, text.encode("utf-8"))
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
        "Jellyfin: im Dashboard unter Netzwerk bei „Bekannte Proxys“ {proxy} eintragen, sonst "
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
    if state.proxy == NEWT_MODE:
        return newt.warnings(state)
    found = firstrun.notes(state)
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
    networks = [a for a in trusted(state, env).split(",") if "/" in a]
    if networks:
        found.append(
            f"Jeder Rechner in {' und '.join(networks)} gilt als der Proxy und kann sich bei "
            "AudioARR und Filmarr als ein anderer Besucher ausgeben. Besser: nur die Adresse des "
            "Proxys (`arr proxy set --ip ADRESSE`)."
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
    elif state.proxy == NEWT_MODE and domain and state.exposed():
        found.append(
            "In Pangolin die Ressourcen unter diesen Namen anlegen (zum Beispiel "
            f"{hostname(state, env, state.exposed()[0])}); die Ziele zeigt `arr newt`."
        )
    elif state.proxy == EXTERNAL:
        if domain:
            found.append(
                "Die Einträge für deinen Proxy: `arr proxy snippet nginx` oder `arr proxy snippet "
                "caddy`; `arr proxy snippet` zeigt die Tabelle."
            )
        if not env.get("ARR_PROXY_IP"):
            found.append(
                "arr kennt die Adresse deines Proxys nicht. Bis dahin sehen die Apps statt der "
                "Besucher nur ihn: `arr proxy set --ip ADRESSE` (127.0.0.1, wenn er auf diesem "
                "Server läuft)."
            )
    proxy = trusted(state, env).replace(",", ", ") or "die Adresse des Proxys"
    found += [_APP_NOTES[n].format(proxy=proxy) for n in state.exposed() if n in _APP_NOTES]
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
    address: str = "",
    own: Sequence[str] = (),
) -> None:
    """Domain, proxy, certificates and the services to offer, into ``state`` and ``env``.

    What was handed over (flags, ``ARR_DOMAIN`` and ``ARR_PROXY`` in the environment, an earlier
    ``.env``) is not asked again. Without a domain there is no Caddy. ``busy_ports``: ports that
    are in use already (80 and 443 tell that a proxy runs here). ``address``: where a proxy of the
    person's own runs; ``own``: the addresses of this server."""
    c = ctx.console
    busy = [p for p in (busy_ports or []) if p in (80, 443)]
    mode = mode or os.environ.get("ARR_PROXY", "")
    if mode and mode not in MODES:
        raise UserError(f"Den Proxy „{mode}“ gibt es nicht. Möglich: {', '.join(MODES)}.")
    if address and mode not in ("", EXTERNAL):
        raise UserError("Eine Adresse hat nur ein eigener Proxy: --proxy external --proxy-ip …")
    if mode in ("", EXTERNAL):
        address = address or env.get("ARR_PROXY_IP", "") or os.environ.get("ARR_PROXY_IP", "")
        address = normalize_addresses(address, own)
        if address:
            mode = EXTERNAL
            env["ARR_PROXY_IP"] = address
    if mode == NEWT_MODE and not state.newt:
        raise UserError("Newt ist nicht dabei: --packages …,newt (später: arr add newt).")
    domain = domain or env.get("ARR_DOMAIN", "") or os.environ.get("ARR_DOMAIN", "")
    if domain:
        domain = normalize_host(domain)
    elif c.interactive and mode not in (NONE, NEWT_MODE):
        domain = ask_domain(ctx)
    if domain:
        env["ARR_DOMAIN"] = domain
        if not mode and c.interactive:
            mode = ask_mode(ctx, state, busy)
    if not mode:  # Newt is there so that visitors come through it
        mode = NEWT_MODE if state.newt else CADDY_MODE if domain else NONE
    if mode == NONE:
        if domain:
            c.say(
                f"Die Domain {domain} ist gemerkt; ohne Proxy wird noch nichts darunter angeboten."
            )
        return
    if mode == NEWT_MODE:
        state.proxy_newt = True
        return
    if mode == EXTERNAL and not address and c.interactive:
        address = ask_address(ctx, LOOPBACK if busy else "", own)
        if address:
            env["ARR_PROXY_IP"] = address
    if not domain and not address:
        raise UserError(
            f"Der Proxy ({mode}) braucht eine Domain: bei `arr install` --domain "
            "media.example.com (oder ARR_DOMAIN), sonst `arr config set ARR_DOMAIN "
            "media.example.com`."
        )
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
    if c.interactive and domain and state.proxy_services:
        _ask_services(ctx, state, domain)


def ask_domain(ctx: Context) -> str:
    """The domain, or nothing."""
    c = ctx.console
    c.say("")
    c.say("Sollen die Apps auch über eine Domain erreichbar sein (zum Beispiel mit HTTPS)?")
    c.dim(
        "  Ja: den Namen oder die Adresse nennen, zum Beispiel media.example.com. arr bildet "
        "daraus jellyfin.media.example.com usw. Nein: Enter (nur im eigenen Netz)."
    )
    while True:
        answer = c.ask("Domain (Enter: keine)")
        try:
            return normalize_host(answer)
        except UserError as error:
            c.warn(str(error))


def ask_mode(
    ctx: Context, state: State, busy: Sequence[int] = (), current: Optional[str] = None
) -> str:
    """Who the proxy is. ``current``: the choice so far, which Enter keeps."""
    c = ctx.console
    choices = [
        (CADDY_MODE, "Caddy von arr (Zertifikate von Let's Encrypt, alles automatisch)"),
        (EXTERNAL, "Ein Proxy, den es schon gibt (nginx, Traefik, Nginx Proxy Manager …), unter\n"
                   "     seiner IP-Adresse: arr sagt, was dort einzutragen ist"),
    ]  # fmt: skip
    if state.newt:
        choices.append((NEWT_MODE, "Nur Newt (Pangolin), kein anderer Proxy"))
    choices.append((NONE, "Keiner. Die Domain wird nur gemerkt"))
    modes = [mode for mode, _text in choices]
    default = current or (NEWT_MODE if state.newt else EXTERNAL if busy else CADDY_MODE)
    c.say("")
    c.say("Wer macht den Zugriff von außen (Reverse Proxy)?")
    for number, (_mode, text) in enumerate(choices, start=1):
        c.say(f"  {number}) {text}")
    if busy:
        c.warn(
            f"Auf diesem Server sind die Ports {' und '.join(map(str, busy))} schon belegt, "
            "wahrscheinlich läuft schon ein Proxy. Caddy von arr bräuchte diese Ports."
        )
    while True:
        answer = c.ask("Nummer", str(modes.index(default) + 1))
        if answer.isdigit() and 1 <= int(answer) <= len(modes):
            return modes[int(answer) - 1]
        c.warn(f"Bitte eine Zahl von 1 bis {len(modes)}.")


def ask_address(ctx: Context, default: str = "", own: Sequence[str] = ()) -> str:
    """Where a proxy of the person's own runs, or nothing if they do not know."""
    c = ctx.console
    c.dim(
        "  Nur diesem Proxy glauben AudioARR und Filmarr, wer der Besucher ist. Läuft er auf "
        "diesem Server (auch in einem Container): 127.0.0.1."
    )
    while True:
        answer = c.ask("IP-Adresse des Proxys" + ("" if default else " (Enter: später)"), default)
        try:
            return normalize_addresses(answer, own)
        except UserError as error:
            c.warn(str(error))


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
