"""``arr proxy``: look after the domain and the reverse proxy (Caddy from arr, or your own).

Everything is read from ``arr.json`` and ``.env``. What is offered under which name is decided
in ``proxy.py``; this module only changes the choice and writes the files again.
"""

from __future__ import annotations

import argparse
import socket
from typing import Any, Dict, List, Tuple

from arrcli import firstrun, install, newt, prepare, proxy
from arrcli.catalog import CADDY, PACKAGES, SERVICES
from arrcli.config import State
from arrcli.context import Context
from arrcli.ui import UserError

ACTIONS = ["status", "setup", "set", "add", "remove", "snippet", "check"]
SNIPPETS = ["table", "nginx", "caddy"]


def _load(ctx: Context) -> Tuple[State, Dict[str, str]]:
    ctx.home.require_installed()
    return ctx.home.load_state(), ctx.home.env()


def resolve(host: str) -> List[str]:
    """The addresses a name points to; empty if it does not resolve."""
    try:
        return sorted({str(info[4][0]) for info in socket.getaddrinfo(host, None, socket.AF_INET)})
    except OSError:
        return []


def _hosts(values: List[str]) -> Dict[str, str]:
    out: Dict[str, str] = {}
    for item in values or []:
        name, _, host = item.partition("=")
        if not host or name not in SERVICES:
            raise UserError(f"--host: „{item}“ ist nicht von der Form dienst=name.")
        out[name] = proxy.normalize_host(host, f"--host {name}")
    return out


def _scheme(env: Dict[str, str]) -> str:
    return "http" if proxy.tls_mode(env) == "off" else "https"


def _apply(
    ctx: Context,
    state: State,
    env: Dict[str, str],
    no_apply: bool,
    remove_orphans: bool = False,
    reload: bool = True,
) -> None:
    """Write the files again and let Docker pick up the change. ``reload``: a Caddy that runs
    already has to read its Caddyfile again (False if it is only just being started)."""
    c = ctx.console
    env = prepare.default_env(
        state, ctx.home, env, env["MEDIA_ROOT"], int(env["PUID"]), int(env["PGID"]), env["TZ"]
    )
    changed = install.write_all(ctx, state, env)
    install.ensure_folders(ctx, state, env)
    install.check_compose(ctx)
    if no_apply:
        c.say("Geschrieben, aber noch nicht übernommen. Übernehmen: arr config apply")
        return
    ctx.docker.compose("up", "-d", *(["--remove-orphans"] if remove_orphans else []))
    install.reload_proxy(ctx, state, changed and reload)
    c.ok("Übernommen.")
    for text in firstrun.notes(state):
        c.warn(text)


# --- status ----------------------------------------------------------------------------------


def status(ctx: Context, a: argparse.Namespace) -> int:
    c = ctx.console
    state, env = _load(ctx)
    domain = env.get("ARR_DOMAIN", "")
    c.head("Domain und Reverse Proxy")
    c.say(f"  Domain:      {domain or '-'}")
    c.say(f"  Reverse Proxy: {proxy.title(state, env)}")
    if state.proxy == proxy.CADDY_MODE:
        email = env.get("ARR_PROXY_EMAIL", "")
        c.say(f"  Zertifikate: {proxy.tls_mode(env)}" + (f"  (E-Mail: {email})" if email else ""))
    if state.proxy != proxy.NONE and {"audioarr", "filmarr"} & set(state.services()):
        believed = proxy.trusted(state, env).replace(",", ", ")
        c.say(f"  AudioARR und Filmarr glauben als Proxy nur: {believed or 'noch niemandem'}")
    found = proxy.entries(state, env)
    if state.proxy == proxy.NEWT_MODE:
        c.say("")
        c.say("Newt erreicht (ändern: arr newt allow | deny):")
        names = {entry.name: f"{_scheme(env)}://{entry.host}" for entry in found}
        for target in newt.targets(state):
            c.say(f"  {target.title:<16} {target.url:<32} {names.get(target.name, '')}".rstrip())
        if not newt.targets(state):
            c.say("  noch nichts")
    elif found:
        c.say("")
        c.say("Angeboten unter:")
        for entry in found:
            mark = "" if entry.public else "   (Verwaltungswerkzeug)"
            mark += "   (noch nicht eingerichtet)" if entry.waiting else ""
            c.say(f"  {_scheme(env)}://{entry.host:<40} {entry.title}{mark}")
    elif state.proxy == proxy.NONE:
        c.say("")
        c.say("Einrichten: arr proxy setup (fragt), oder zum Beispiel")
        c.say("  arr proxy set --domain media.example.com --mode caddy")
        c.say("  arr proxy set --ip 192.168.1.5        ein Proxy auf einem anderen Rechner")
        c.say("  arr proxy set --mode newt             nur Newt (Pangolin)")
    elif not env.get("ARR_DOMAIN"):
        c.say("")
        c.say("Ohne Domain nennt arr keine Namen. Dazu: arr proxy set --domain media.example.com")
    else:
        c.say("")
        c.say("Noch nichts angeboten. Dazunehmen: arr proxy add NAME")
    offered = set(state.exposed())
    rest = [n for n in state.services() if proxy.exposable(n) and n not in offered]
    if state.proxy in (proxy.CADDY_MODE, proxy.EXTERNAL) and rest:
        c.dim(f"Nicht angeboten (arr proxy add NAME): {', '.join(rest)}")
    for text in proxy.warnings(state, env):
        c.warn(text)
    for text in proxy.hints(state, env):
        c.say(f"  - {text}")
    return 0


# --- setup and set ---------------------------------------------------------------------------


def args(**values: Any) -> argparse.Namespace:
    """The arguments of ``arr proxy`` for a call from inside arr."""
    empty: Dict[str, Any] = {
        "action": "status", "names": [], "domain": None, "mode": None, "ip": None, "tls": None,
        "email": None, "host": None, "target": None, "no_apply": False,
    }  # fmt: skip
    return argparse.Namespace(**{**empty, **values})


def setup(ctx: Context, a: argparse.Namespace) -> int:
    """The questions of ``arr install`` about the proxy, for an installation that is there."""
    c = ctx.console
    state, env = _load(ctx)
    if not c.interactive:
        raise UserError("arr proxy setup fragt und braucht ein Terminal. Ohne: arr proxy set …")
    c.say(f"Bisher: {proxy.title(state, env)}")
    current = None if state.proxy == proxy.NONE else state.proxy
    mode = proxy.ask_mode(ctx, state, current=current)
    chosen: Dict[str, Any] = {"mode": mode, "no_apply": a.no_apply}
    if mode == proxy.EXTERNAL:
        known = env.get("ARR_PROXY_IP", "")
        chosen["ip"] = proxy.ask_address(ctx, known, prepare.own_addresses())
    if mode in (proxy.CADDY_MODE, proxy.EXTERNAL) and not env.get("ARR_DOMAIN"):
        chosen["domain"] = proxy.ask_domain(ctx) or None
    return set_config(ctx, args(**chosen))


def set_config(ctx: Context, a: argparse.Namespace) -> int:
    c = ctx.console
    state, env = _load(ctx)
    changed: List[str] = []
    mode = a.mode
    if a.ip is not None:
        address = proxy.normalize_addresses(a.ip, prepare.own_addresses())
        if address and not mode and state.proxy == proxy.NONE:
            mode = proxy.EXTERNAL
        if address and (mode or state.proxy) != proxy.EXTERNAL:
            raise UserError(
                f"Der Proxy ist {proxy.MODE_TITLES[mode or state.proxy]}. Eine Adresse hat nur "
                f"ein eigener: arr proxy set --mode external --ip {address}"
            )
        if address:
            env["ARR_PROXY_IP"] = address
        else:
            env.pop("ARR_PROXY_IP", None)
        changed.append("Adresse des Proxys")
    if a.domain is not None:
        env["ARR_DOMAIN"] = proxy.normalize_host(a.domain)
        if not env["ARR_DOMAIN"]:
            del env["ARR_DOMAIN"]
        changed.append("Domain")
    if a.tls:
        env["ARR_PROXY_TLS"] = a.tls
        changed.append("Zertifikate")
    if a.email is not None:
        email = proxy.check_email(a.email)
        if email:
            env["ARR_PROXY_EMAIL"] = email
        else:
            env.pop("ARR_PROXY_EMAIL", None)
        changed.append("E-Mail")
    hosts = _hosts(a.host)
    for name, host in hosts.items():
        if name not in state.services() or not proxy.exposable(name):
            raise UserError(f"„{name}“ ist nicht installiert oder hat keine Weboberfläche.")
        state.proxy_hosts[name] = host
        changed.append(f"Name von {name}")
    remove_orphans = False
    caddy_runs = CADDY in state.services()
    if mode:
        remove_orphans = _change_mode(ctx, state, env, mode)
        changed.append("Reverse Proxy")
    if not changed:
        raise UserError(
            "Nichts zu ändern. Optionen: --domain, --mode none|caddy|newt|external, --ip ADRESSE, "
            "--tls auto|internal|off, --email, --host DIENST=NAME. Mit Fragen: arr proxy setup. "
            "Ansehen: arr proxy"
        )
    if proxy.needs_domain(state, env):
        own = " oder die Adresse deines Proxys: --ip 192.168.1.5" if state.proxy_external else ""
        raise UserError(f"Es fehlt die Domain: --domain media.example.com{own}")
    if state.proxy in (proxy.CADDY_MODE, proxy.EXTERNAL) and not state.proxy_services:
        state.proxy_services = proxy.default_services(state)
    c.ok(f"Geändert: {', '.join(changed)}.")
    _apply(ctx, state, env, a.no_apply, remove_orphans, reload=caddy_runs)
    return 0


def _change_mode(ctx: Context, state: State, env: Dict[str, str], mode: str) -> bool:
    """Switch between no proxy, Caddy from arr, Newt and a proxy of your own. Returns True if a
    container goes away (Caddy)."""
    c = ctx.console
    had_caddy = CADDY in state.services()
    if mode == proxy.NEWT_MODE and not state.newt:
        raise UserError("Newt ist nicht installiert. Dazunehmen: arr add newt")
    if mode == proxy.CADDY_MODE:
        if not env.get("ARR_DOMAIN"):
            raise UserError("Caddy braucht eine Domain: arr proxy set --domain media.example.com")
        if not had_caddy:
            state.packages += [] if "proxy" in state.packages else ["proxy"]
            state.services_off = [n for n in state.services_off if n != CADDY]
    else:
        if had_caddy:
            c.warn("Caddy wird entfernt: die Apps sind danach nicht mehr unter ihren Namen da.")
            if not c.confirm("Weiter?", default=False):
                raise UserError("Abgebrochen.")
            # It came with its package or on its own (`arr add caddy`).
            state.packages = [p for p in state.packages if p != "proxy"]
            state.services_on = [n for n in state.services_on if n != CADDY]
    state.proxy_external = mode == proxy.EXTERNAL
    state.proxy_newt = mode == proxy.NEWT_MODE
    state.packages = [p for p in PACKAGES if p in state.packages]
    problems = state.selection().problems()
    if problems:
        raise UserError(" ".join(problems))
    return had_caddy and CADDY not in state.services()


# --- add and remove --------------------------------------------------------------------------


def _not_behind_newt(state: State, instead: str) -> None:
    if state.proxy == proxy.NEWT_MODE:
        raise UserError(f"Der Proxy ist Newt (Pangolin). {instead}")


def _need_proxy(state: State, env: Dict[str, str]) -> None:
    if state.proxy == proxy.NONE:
        raise UserError(
            "Es gibt keinen Reverse Proxy. Einrichten: "
            "arr proxy set --domain media.example.com --mode caddy"
        )
    if not env.get("ARR_DOMAIN"):
        raise UserError("Es fehlt die Domain: arr proxy set --domain media.example.com")


def _names(state: State, a: argparse.Namespace) -> List[str]:
    if not a.names:
        raise UserError("Welcher Dienst? Zum Beispiel: arr proxy add radarr")
    for name in a.names:
        if name not in state.services():
            raise UserError(
                f"„{name}“ ist nicht installiert. Installiert: {', '.join(state.services())}"
            )
        if not proxy.exposable(name):
            raise UserError(f"„{name}“ hat keine Weboberfläche, die ein Proxy anbieten könnte.")
    return a.names


def add(ctx: Context, a: argparse.Namespace) -> int:
    c = ctx.console
    state, env = _load(ctx)
    _not_behind_newt(state, "Was er erreicht: arr newt allow NAME")
    _need_proxy(state, env)
    names = _names(state, a)
    hosts = _hosts(a.host)
    admin = [SERVICES[n].title for n in names if not SERVICES[n].public]
    if admin:
        c.warn(
            f"{', '.join(admin)}: Verwaltungswerkzeug. Wer die Adresse kennt, kommt an die "
            "Oberfläche. Viele dieser Dienste lassen Zugriffe aus dem „lokalen Netz“ ohne "
            "Anmeldung zu, und über den Proxy kommt jeder von dort. Vorher in dem Dienst die "
            "Anmeldung für alle einschalten."
        )
        if not c.confirm("Trotzdem von außen anbieten?", default=False):
            c.say("Abgebrochen. (Ohne Terminal bestätigt -y.)")
            return 1
    for name in names:
        if name not in state.proxy_services:
            state.proxy_services.append(name)
    state.proxy_hosts.update(hosts)
    c.ok(f"Wird angeboten: {', '.join(names)}")
    _apply(ctx, state, env, a.no_apply)
    return 0


def remove(ctx: Context, a: argparse.Namespace) -> int:
    c = ctx.console
    state, env = _load(ctx)
    _not_behind_newt(state, "Was er erreicht: arr newt deny NAME")
    _need_proxy(state, env)
    names = [n for n in a.names if n in state.proxy_services]
    if not a.names:
        raise UserError("Welcher Dienst? Zum Beispiel: arr proxy remove radarr")
    if not names:
        c.say("Das wird nicht angeboten, es gibt nichts wegzunehmen.")
        return 0
    for name in names:
        state.proxy_services.remove(name)
        state.proxy_hosts.pop(name, None)
    c.ok(f"Wird nicht mehr angeboten: {', '.join(names)}")
    _apply(ctx, state, env, a.no_apply)
    return 0


# --- snippet and check -----------------------------------------------------------------------


def snippet(ctx: Context, a: argparse.Namespace) -> int:
    c = ctx.console
    state, env = _load(ctx)
    _not_behind_newt(state, "Die Ziele für Pangolin zeigt: arr newt")
    _need_proxy(state, env)
    kind = a.names[0] if a.names else "table"
    if kind not in SNIPPETS:
        raise UserError(f"„{kind}“ kenne ich nicht. Möglich: {', '.join(SNIPPETS)}.")
    text = proxy.snippet(state, env, kind, a.target or "127.0.0.1")
    if not text:
        raise UserError("Es wird noch nichts angeboten. Dazunehmen: arr proxy add NAME")
    c.say(text.rstrip("\n"))
    for warning in firstrun.notes(state):
        c.warn(warning)
    c.dim(
        f"Der Proxy erreicht arr hier unter {a.target or '127.0.0.1'} "
        "(--target ADRESSE, wenn er auf einem anderen Rechner läuft)."
    )
    return 0


def check(ctx: Context, a: argparse.Namespace) -> int:
    """Do the names point to this server? Only looks at DNS; nothing is changed."""
    from arrcli import vpn

    c = ctx.console
    state, env = _load(ctx)
    _need_proxy(state, env)
    found = proxy.entries(state, env)
    if not found:
        raise UserError("Es wird noch nichts angeboten. Dazunehmen: arr proxy add NAME")
    behind_newt = state.proxy == proxy.NEWT_MODE
    mine = "" if behind_newt else vpn.host_public_ip()
    if behind_newt:
        c.say("Die Namen müssen auf den Server zeigen, auf dem Pangolin läuft:")
    else:
        c.say(f"Dieser Server zeigt dem Internet die Adresse: {mine or 'unbekannt'}")
    bad = 0
    for entry in found:
        addresses = resolve(entry.host)
        if not addresses:
            c.fail(f"{entry.host}: kein DNS-Eintrag")
            bad += 1
        elif mine and mine in addresses:
            c.ok(f"{entry.host}: {', '.join(addresses)}")
        else:
            c.warn(
                f"{entry.host}: {', '.join(addresses)}"
                + ("  (nicht diese Adresse)" if mine else "")
            )
    if bad:
        where = "den Server mit Pangolin" if behind_newt else "die Adresse oben"
        c.say(f"Fehlende Namen beim DNS-Anbieter eintragen (A-Eintrag auf {where}).")
    return 1 if bad else 0


HANDLERS = {
    "status": status,
    "setup": setup,
    "set": set_config,
    "add": add,
    "remove": remove,
    "snippet": snippet,
    "check": check,
}


def cmd_proxy(ctx: Context, a: argparse.Namespace) -> int:
    return HANDLERS[a.action](ctx, a)
