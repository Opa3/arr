"""``arr vpn``: look after the tunnel (gluetun) and the services that run inside it.

Everything is read from ``arr.json`` and ``.env`` and from Docker; the tunnel's credentials are
never printed, and they are never taken from a command line (``arr config set`` asks for them
without echo).
"""

from __future__ import annotations

import argparse
import re
import urllib.error
import urllib.request
from typing import Dict, List

from arrcli import install, prepare, providers
from arrcli.catalog import DEFAULT_TUNNEL, GLUETUN, SERVICES, service_titles
from arrcli.config import State, is_secret
from arrcli.context import Context
from arrcli.ui import UserError

IP_ENDPOINTS = ["https://ipinfo.io/ip", "https://api.ipify.org", "https://checkip.amazonaws.com"]
IPV4 = re.compile(r"\d+\.\d+\.\d+\.\d+")
FORWARDED_PORT_FILE = "/tmp/gluetun/forwarded_port"
ACTIONS = [
    "status", "check", "start", "stop", "restart", "logs", "config", "set", "add", "remove",
    "providers",
]  # fmt: skip


# --- helpers ---------------------------------------------------------------------------------


def _load(ctx: Context) -> tuple:
    ctx.home.require_installed()
    state, env = ctx.home.load_state(), ctx.home.env()
    if not state.vpn_enabled:
        raise UserError(
            "Das VPN ist nicht eingerichtet. Dazunehmen: `arr add vpn` (Anleitung: "
            "docs/anleitung.md, „VPN“)."
        )
    return state, env


def host_public_ip() -> str:
    """The address the server itself shows to the internet."""
    for url in IP_ENDPOINTS:
        try:
            with urllib.request.urlopen(url, timeout=6) as response:
                text = response.read().decode("utf-8", "replace").strip()
        except (urllib.error.URLError, TimeoutError, OSError):
            continue
        if IPV4.fullmatch(text):
            return text
    return ""


def container_public_ip(ctx: Context, name: str) -> str:
    """The address a container shows to the internet (curl, or wget in images without curl)."""
    for url in IP_ENDPOINTS:
        out = ctx.docker.exec(
            name, "sh", "-c", f"curl -s --connect-timeout 5 {url} || wget -qO- -T 5 {url}"
        )
        if IPV4.fullmatch(out.strip()):
            return out.strip()
    return ""


def _describe(ctx: Context, name: str) -> str:
    found = ctx.docker.container_state(name)
    if found is None:
        return "nicht angelegt"
    state, health = found
    text = "läuft" if state == "running" else state
    return f"{text}, {health}" if health else text


# --- status, check ---------------------------------------------------------------------------


def status(ctx: Context, a: argparse.Namespace) -> int:
    c = ctx.console
    state, env = _load(ctx)
    c.head("VPN")
    c.say(f"gluetun:       {_describe(ctx, GLUETUN)}")
    for name in state.tunnelled():
        c.say(f"{name + ':':<14} {_describe(ctx, name)}")
    running = (ctx.docker.container_state(GLUETUN) or ("", ""))[0] == "running"
    if not running:
        c.warn("gluetun läuft nicht. Starten: arr vpn start")
        return 1
    ip = container_public_ip(ctx, GLUETUN)
    c.say(f"Adresse im Tunnel: {ip or 'nicht zu ermitteln (Tunnel steht noch nicht?)'}")
    if env.get("VPN_PORT_FORWARDING", "off") == "on":
        port = ctx.docker.exec(GLUETUN, "cat", FORWARDED_PORT_FILE)
        c.say(f"Weitergeleiteter Port: {port or 'noch keiner'}")
    return 0 if ip else 1


def check(ctx: Context, a: argparse.Namespace) -> int:
    """Does every service in the tunnel show another address than the server itself?"""
    c = ctx.console
    state, _ = _load(ctx)
    mine = host_public_ip()
    c.say(f"Adresse des Servers: {mine or 'nicht zu ermitteln'}")
    problems = 0
    inside = container_public_ip(ctx, GLUETUN) if state.tunnelled() else ""
    for name in state.tunnelled():
        if (ctx.docker.container_state(name) or ("", ""))[0] != "running":
            c.warn(f"{name} läuft nicht (arr vpn start).")
            problems += 1
            continue
        theirs = container_public_ip(ctx, name)
        c.say(f"{SERVICES[name].title}: {theirs or 'nicht zu ermitteln'}")
        if not theirs and inside:
            # It shares the network of gluetun, which does reach the internet: the image just has
            # neither curl nor wget (many apps do not), so there is nothing to ask it.
            c.dim(f"  {name} hat weder curl noch wget, teilt sich aber das Netz mit gluetun.")
        elif not theirs:
            c.warn(f"{name} erreicht das Netz nicht (gluetun verbunden? `arr vpn logs`).")
            problems += 1
        elif theirs == mine:
            c.fail(f"{name} geht mit der echten Adresse des Servers ins Netz!")
            problems += 1
        elif mine:
            c.ok(f"{name} geht über das VPN.")
    if not mine:
        c.warn(
            "Nicht prüfbar: ohne die Adresse des Servers fehlt der Vergleich. Erreicht er eine "
            "dieser Seiten nicht (DNS-Filter, Firewall)? " + ", ".join(IP_ENDPOINTS)
        )
        problems += 1
    return 1 if problems else 0


# --- start, stop, restart, logs --------------------------------------------------------------


def start(ctx: Context, a: argparse.Namespace) -> int:
    state, env = _load(ctx)
    install.check_vpn(state, env)
    ctx.docker.compose("up", "-d", *install.hang_on_gluetun(ctx, state))
    ctx.console.ok("VPN und die Dienste im Tunnel laufen.")
    return 0


def stop(ctx: Context, a: argparse.Namespace) -> int:
    """The services first: without gluetun they have no network, and stopping gluetun alone
    leaves them running with nothing to connect to."""
    state, _ = _load(ctx)
    ctx.docker.compose("stop", *install.hang_on_gluetun(ctx, state))
    ctx.console.ok("VPN und die Dienste im Tunnel sind gestoppt.")
    return 0


def restart(ctx: Context, a: argparse.Namespace) -> int:
    stop(ctx, a)
    return start(ctx, a)


def logs(ctx: Context, a: argparse.Namespace) -> int:
    _load(ctx)
    args = ["logs", "--tail", str(a.tail)]
    if a.follow:
        args.append("--follow")
    ctx.docker.compose(*args, GLUETUN)
    return 0


# --- config, set -----------------------------------------------------------------------------


def _expected(state: State, env: Dict[str, str]) -> Dict[str, str]:
    """What gluetun should run with, as far as it can be compared with the running container."""
    return {
        "VPN_SERVICE_PROVIDER": env.get("VPN_SERVICE_PROVIDER", ""),
        "VPN_TYPE": state.vpn_type,
        "SERVER_COUNTRIES": env.get("SERVER_COUNTRIES", ""),
        "VPN_PORT_FORWARDING": env.get("VPN_PORT_FORWARDING", "off"),
        "FIREWALL_OUTBOUND_SUBNETS": env.get("ARR_SUBNET", ""),
    }


def show_config(ctx: Context, a: argparse.Namespace) -> int:
    c = ctx.console
    state, env = _load(ctx)
    c.head("VPN: eingestellt (arr.json und .env)")
    provider = providers.find(env.get("VPN_SERVICE_PROVIDER", ""))
    ports: List[str] = []
    for name in state.tunnelled():
        svc = SERVICES[name]
        if svc.published_port:
            ports.append(f"{svc.published_port} ({svc.title})")
    rows = [
        ("Anbieter", env.get("VPN_SERVICE_PROVIDER") or "-"),
        ("Art", state.vpn_type),
        (
            "Port-Weiterleitung möglich",
            "ja" if provider and provider.port_forwarding else "nein (gluetun kann es hier nicht)",
        ),
        ("Länder", env.get("SERVER_COUNTRIES") or "alle"),
        ("Port-Weiterleitung", env.get("VPN_PORT_FORWARDING", "off")),
        ("Im Tunnel", install.tunnel_words(state)),
        ("Ports (über gluetun)", ", ".join(ports) or "-"),
        ("HTTP-Proxy im Netz", f"http://{GLUETUN}:8888 (Anmeldung: arr credentials)"),
        ("Netz von arr", env.get("ARR_SUBNET", "-")),
    ]
    for field in providers.fields_for(env.get("VPN_SERVICE_PROVIDER", ""), state.vpn_type):
        have = env.get(field.env, "")
        if not have:
            rows.append((field.env, "FEHLT" if field.required else "-"))
        else:
            rows.append((field.env, "gesetzt" if is_secret(field.env) else have))
    for label, value in rows:
        c.say(f"  {label + ':':<24} {value}")
    problem = prepare.vpn_problem(state, env)
    if problem:
        c.warn(problem)
    elif provider and provider.note:
        c.dim(f"  {provider.note}")

    running = ctx.docker.container_env(GLUETUN)
    c.head("VPN: so läuft gluetun gerade")
    if not running:
        c.say("  gluetun ist nicht angelegt. Starten: arr vpn start")
        return 0
    c.say(f"  Zustand:                 {_describe(ctx, GLUETUN)}")
    differences = []
    for key, wanted in _expected(state, env).items():
        have = running.get(key, "")
        shown = "gesetzt" if is_secret(key) else have
        c.say(f"  {key + ':':<26} {shown or '-'}")
        if have != wanted and not is_secret(key):
            differences.append(f"{key}: läuft mit „{have}“, eingestellt ist „{wanted}“")
    if differences:
        c.warn("Das laufende gluetun weicht ab: " + "; ".join(differences))
        c.say("  Übernehmen: arr config apply")
    return 0


def set_config(ctx: Context, a: argparse.Namespace) -> int:
    """Change the tunnel's settings in one place and apply them."""
    c = ctx.console
    state, env = _load(ctx)
    before = state.tunnelled()
    changed: List[str] = []
    if a.provider:
        changed.append("Anbieter")
    if a.countries is not None:
        env["SERVER_COUNTRIES"] = a.countries
        changed.append("Länder")
    if a.port_forwarding:
        changed.append("Port-Weiterleitung")
    if a.services is not None:
        everything, names = install.parse_tunnel(a.services)
        state.set_tunnel(names, everything)
        changed.append("Dienste im Tunnel")
        install.confirm_real_address(ctx, before, state)
    if a.ovpn:
        changed.append("OpenVPN-Datei")
    if not changed:
        raise UserError(
            "Nichts zu ändern. Optionen: --provider, --type, --countries, --port-forwarding, "
            "--ovpn, --services. Zugangsdaten setzt `arr config set WIREGUARD_PRIVATE_KEY` "
            "(ohne Wert: fragt ohne Echo). Welche Anbieter es gibt: arr vpn providers"
        )
    if a.type:
        changed.append("Art")
    if a.provider or a.type or a.port_forwarding or a.ovpn:
        install.ask_vpn(
            ctx, state, env, a.provider or "", a.type or "", a.port_forwarding or "", a.ovpn or ""
        )
    env = prepare.refresh_env(state, ctx.home, env)
    caddyfile_changed = install.write_all(ctx, state, env)
    install.check_compose(ctx)
    c.ok(f"Geändert: {', '.join(changed)}.")
    if a.no_apply:
        c.say("Übernehmen: arr config apply")
        return 0
    install.apply_tunnel(ctx, before, state)
    install.reload_proxy(ctx, state, caddyfile_changed)  # who is in the tunnel decides the address
    c.ok("Übernommen. Prüfen: arr vpn status und arr vpn check")
    if state.tunnelled() != before:
        c.say(install.NEW_ADDRESSES)
    return 0


UNCHANGED = "Am VPN hat sich nichts geändert."


def _sentence(state: State, before: List[str]) -> str:
    """What changed in the tunnel, in one sentence."""
    after = state.tunnelled()
    entered = [n for n in after if n not in before]
    left = [n for n in before if n not in after]
    parts = []
    if state.vpn_all and len(entered) > 1:
        parts.append("Alles, was es kann, läuft jetzt im VPN")
    elif entered:
        verb = "läuft" if len(entered) == 1 else "laufen"
        parts.append(f"{service_titles(entered)} {verb} jetzt im VPN")
    if left:
        verb = "läuft" if len(left) == 1 else "laufen"
        parts.append(f"{service_titles(left)} {verb} nicht mehr im VPN")
    return "; ".join(parts) + "." if parts else UNCHANGED


def change_tunnel(
    ctx: Context,
    add: List[str],
    remove: List[str],
    everything: bool = False,
    downloaders: bool = False,
    apply: bool = True,
    capture: bool = False,
    real_address: bool = False,
) -> str:
    """Move services into or out of the tunnel, write the files and (with ``apply``) put the
    containers in line. ``everything`` / ``downloaders`` first set the whole choice. With
    ``capture`` nothing is printed (the screen calls this from a job); returns a sentence. A
    torrent client only leaves the tunnel once the person said yes to its real address: asked
    here, or before by the screen (``real_address``)."""
    state, env = _load(ctx)
    before = state.tunnelled()
    for name in [*add, *remove]:
        install.check_tunnel_name(name)
    missing = [n for n in add if n not in state.services()]
    if missing:
        raise UserError(
            f"„{missing[0]}“ ist nicht eingerichtet (Dazunehmen: arr add {missing[0]})."
        )
    if everything:
        state.set_tunnel([], True)
    elif downloaders:
        state.set_tunnel(list(DEFAULT_TUNNEL))
    state.tunnel_add(add)
    state.tunnel_remove(remove)
    if capture and not real_address:
        leaving = install.leaving_torrents(before, state)
        if leaving:
            raise UserError(install.real_address_warning(leaving))
    elif not capture:
        install.confirm_real_address(ctx, before, state)
    install.check_vpn(state, env)  # say what is missing before gluetun fails on it
    env = prepare.refresh_env(state, ctx.home, env)
    caddyfile_changed = install.write_all(ctx, state, env)
    install.check_compose(ctx)
    sentence = _sentence(state, before)
    if apply:
        install.apply_tunnel(ctx, before, state, capture=capture)
        install.reload_proxy(ctx, state, caddyfile_changed, say=not capture)
    return sentence


def tunnel_add(ctx: Context, a: argparse.Namespace) -> int:
    """``arr vpn add radarr sonarr``: these services go through the VPN."""
    if not a.names:
        raise UserError("Welche Dienste? Zum Beispiel: arr vpn add radarr sonarr")
    return _report(ctx, change_tunnel(ctx, a.names, [], apply=not a.no_apply), a)


def tunnel_remove(ctx: Context, a: argparse.Namespace) -> int:
    """``arr vpn remove radarr``: these services leave the VPN."""
    if not a.names:
        raise UserError("Welche Dienste? Zum Beispiel: arr vpn remove radarr")
    return _report(ctx, change_tunnel(ctx, [], a.names, apply=not a.no_apply), a)


def _report(ctx: Context, sentence: str, a: argparse.Namespace) -> int:
    c = ctx.console
    c.ok(sentence)
    if a.no_apply:
        c.say("Übernehmen: arr config apply")
    elif sentence != UNCHANGED:
        c.say(install.NEW_ADDRESSES)
    return 0


def show_providers(ctx: Context, a: argparse.Namespace) -> int:
    """The providers arr knows and what each one needs. Works before anything is installed."""
    c = ctx.console
    c.head("VPN-Anbieter, die arr kennt")
    install.list_providers(c)
    c.say("")
    c.say("Was ein Anbieter braucht, fragt `arr install` (oder `arr vpn set --provider NAME`).")
    c.say("Ein anderer Anbieter, den gluetun kennt, geht auch: Name angeben, arr fragt dann nach")
    c.say("dem Üblichen (WireGuard-Schlüssel oder Benutzer und Passwort).")
    c.say("Mehr zu den einzelnen Anbietern: https://github.com/qdm12/gluetun-wiki")
    return 0


HANDLERS = {
    "status": status,
    "check": check,
    "start": start,
    "stop": stop,
    "restart": restart,
    "logs": logs,
    "config": show_config,
    "set": set_config,
    "add": tunnel_add,
    "remove": tunnel_remove,
    "providers": show_providers,
}


def cmd_vpn(ctx: Context, a: argparse.Namespace) -> int:
    return HANDLERS[a.action](ctx, a)
