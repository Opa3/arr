"""``arr install``, and the writing of the installation that ``add``, ``remove`` and
``config regenerate`` share."""

from __future__ import annotations

import argparse
import os
import time
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from arrcli import (
    backrest,
    compose,
    files,
    firstrun,
    gpu,
    prepare,
    providers,
    proxy,
    updater,
    versions,
)
from arrcli.catalog import (
    BACKREST,
    CADDY,
    DEFAULT_TUNNEL,
    GLUETUN,
    NEWT,
    PACKAGES,
    SERVICES,
    SOCKET_PROXY,
    Setting,
    all_settings,
    resolve_package_names,
    service_titles,
    settings_of,
    tunnel_capable,
    updatable,
)
from arrcli.config import Home, State, owner_of
from arrcli.connect import written
from arrcli.context import Context
from arrcli.ui import Console, UserError


def write_all(ctx: Context, state: State, env: Dict[str, str]) -> bool:
    """Write ``arr.json``, ``.env``, ``compose.yaml`` and, with Caddy, its Caddyfile;
    ``compose.custom.yaml`` only if it is not there yet (it is the person's file). Returns True
    if the Caddyfile changed (a running Caddy has to read it again: ``reload_proxy``)."""
    home = ctx.home
    firstrun.review(state, firstrun.offered(home.load_state()) if home.installed() else [])
    proxy.sync_addresses(state, env)
    if env.get("VPN_PORT_FORWARDING") == "on":  # switched on in .env by hand, or a new user name
        sync_port_forwarding(state, env)
    home.save_state(state)
    home.save_env(env)
    home.compose_file.write_text(compose.render(state), encoding="utf-8")
    changed = proxy.write_caddyfile(home, state, env)
    if not home.custom_file.exists():
        home.custom_file.write_text(compose.CUSTOM_TEMPLATE, encoding="utf-8")
    return changed


def reload_proxy(ctx: Context, state: State, changed: bool, say: bool = True) -> None:
    """Caddy reads its Caddyfile when it starts: after a change tell the running one to read it
    again (without a break), or restart it if that does not work. ``say`` False: print nothing
    (the screen calls this from a job)."""
    if not changed or CADDY not in state.services():
        return
    try:
        ctx.docker.compose(
            "exec", "-T", CADDY, "caddy", "reload", "--config", "/etc/caddy/Caddyfile",
            capture=not say,
        )  # fmt: skip
    except UserError:
        try:
            ctx.docker.compose("restart", CADDY, capture=not say)
        except UserError:
            if say:
                ctx.console.warn("Caddy ließ sich nicht neu laden. Prüfen: arr logs caddy")
            return
    if say:
        ctx.console.ok("Caddy hat die neuen Namen geladen.")


def open_names(ctx: Context, state: State, env: Dict[str, str]) -> None:
    """Look again at the services whose public name waits for their first setup, and open those
    that have it now."""
    before = list(state.proxy_waiting)
    if not before:
        return
    firstrun.review(state, firstrun.offered(state))
    ready = [n for n in before if n not in state.proxy_waiting]
    if not ready:
        return
    ctx.home.save_state(state)
    if state.proxy == proxy.CADDY_MODE:
        ctx.console.ok(f"Eingerichtet, jetzt auch unter dem Namen offen: {service_titles(ready)}")
        reload_proxy(ctx, state, proxy.write_caddyfile(ctx.home, state, env))


def check_compose(ctx: Context) -> None:
    error = ctx.docker.validate()
    if error:
        raise UserError(
            "Docker Compose lehnt die erzeugte compose.yaml ab. Das ist ein Fehler in arr oder "
            f"in .env:\n{error}"
        )


def ensure_folders(ctx: Context, state: State, env: Dict[str, str]) -> None:
    root = proxy.config_root(ctx.home, env)
    media, config = prepare.folders(state, Path(env["MEDIA_ROOT"]), root)
    created, warning = prepare.create_folders(media, config, *owner_of(env))
    updater.ensure_folders(ctx.home, state, env)
    notes = backrest.ensure_folders(ctx.home, state, env)
    if "unpackerr" in state.services():
        written.start_unpackerr(root / "unpackerr")
    if created:
        ctx.console.ok(f"{len(created)} Ordner angelegt.")
    for text in [warning, *notes]:
        if text:
            ctx.console.warn(text)


def _from_environment(field: providers.Field) -> str:
    """The value that was handed over as an environment variable (``ARR_VPN_<NAME>``, or the
    older name). Secrets never come from the command line."""
    for name in field.argument_envs:
        value = os.environ.get(name, "")
        if value:
            return value
    return ""


def list_providers(console: Console) -> None:
    """Print the providers arr knows, with what they offer."""
    for index, provider in enumerate(providers.PROVIDERS.values(), start=1):
        types = ", ".join(
            "WireGuard" if t == providers.WIREGUARD else "OpenVPN" for t in provider.types()
        )
        extra = ", Port-Weiterleitung" if provider.port_forwarding else ""
        console.say(f"  {index:>2}) {provider.title:<44} {types}{extra}")


def pick_provider(ctx: Context) -> str:
    """Ask which provider; a number or a name. Returns the gluetun name."""
    console = ctx.console
    if not console.interactive:
        raise UserError(
            "Welcher VPN-Anbieter? `--vpn-provider NAME` oder die Umgebungsvariable "
            "ARR_VPN_PROVIDER (die Liste: `arr vpn providers`)."
        )
    console.say("Welcher VPN-Anbieter?")
    list_providers(console)
    console.dim(
        "  Ein anderer, den gluetun kennt: den Namen eintippen (gluetun-wiki, setup/providers)."
    )
    known = list(providers.PROVIDERS.values())
    while True:
        answer = console.ask("Nummer oder Name")
        if not answer:
            continue
        if answer.isdigit():
            if 1 <= int(answer) <= len(known):
                return known[int(answer) - 1].key
            console.warn("Diese Nummer gibt es nicht.")
            continue
        found = providers.find(answer)
        if found:
            return found.key
        if console.confirm(
            f"„{answer}“ steht nicht in der Liste von arr. Trotzdem so an gluetun geben?",
            default=False,
        ):
            return answer.strip()


def pick_type(ctx: Context, state: State, provider_key: str, kind: str, ask: bool = True) -> str:
    """WireGuard or OpenVPN, as far as the provider offers them. Asked for only with ``ask``
    (a new provider); otherwise the earlier choice stays."""
    console = ctx.console
    provider = providers.find(provider_key)
    offered = providers.types_for(provider_key)
    name = provider.title if provider else provider_key
    if kind:
        if kind not in offered:
            raise UserError(
                f"{name} kennt kein {kind}. Möglich: {', '.join(offered)}."
                + (f" {provider.note}" if provider and provider.note else "")
            )
        return kind
    current = state.vpn_type if state.vpn_type in offered else offered[0]
    if len(offered) == 1:
        if ask and provider and provider.note:
            console.say(f"  {provider.note}")
        return offered[0]
    while ask and console.interactive:
        answer = console.ask(
            "Verbindungsart (wireguard ist schneller, openvpn läuft überall)", current
        )
        if answer in offered:
            return answer
        console.warn(f"Bitte {' oder '.join(offered)} schreiben.")
    return current


def place_vpn_config(home: Home, env: Dict[str, str], source: str) -> None:
    """Copy the OpenVPN file of a provider of your own into the folder of gluetun (mode 0600: such
    a file often carries keys) and point ``.env`` at it."""
    path = Path(source).expanduser()
    if not path.is_file():
        raise UserError(f"Die Datei {source} gibt es nicht.")
    target = proxy.config_root(home, env) / GLUETUN / providers.CUSTOM_OVPN_NAME
    try:
        files.make_folder(target.parent)
        files.replace(target, path.read_bytes(), 0o600)
    except OSError as error:
        raise UserError(f"{target} lässt sich nicht schreiben: {error}") from None
    env["OPENVPN_CUSTOM_CONFIG"] = providers.CUSTOM_OVPN_IN_CONTAINER


def sync_port_forwarding(state: State, env: Dict[str, str]) -> None:
    """What the provider needs around port forwarding, kept in line with ``VPN_PORT_FORWARDING``:
    the servers that offer it (``PORT_FORWARD_ONLY``) and, for Proton VPN with OpenVPN, ``+pmp``
    behind the user name."""
    provider = providers.find(env.get("VPN_SERVICE_PROVIDER", ""))
    wanted = env.get("VPN_PORT_FORWARDING", "off") == "on"
    if provider and provider.port_forward_only:
        if wanted:
            env["PORT_FORWARD_ONLY"] = "on"
        else:
            env.pop("PORT_FORWARD_ONLY", None)
    if provider and provider.key == "protonvpn" and state.vpn_type == providers.OPENVPN:
        user = env.get("OPENVPN_USER", "")
        if user:
            plain = user[: -len("+pmp")] if user.endswith("+pmp") else user
            env["OPENVPN_USER"] = plain + "+pmp" if wanted else plain


def ask_vpn(
    ctx: Context,
    state: State,
    env: Dict[str, str],
    provider: str,
    kind: str,
    port_forwarding: str = "",
    ovpn_file: str = "",
) -> None:
    """Fill in what gluetun needs for this provider. The provider is asked for (a list), then the
    connection type, then exactly the values that provider wants. Secrets come from the
    environment (``ARR_VPN_<NAME>``) or are asked for without echo; never from the command line."""
    console = ctx.console
    chosen = (
        provider or env.get("VPN_SERVICE_PROVIDER", "") or os.environ.get("ARR_VPN_PROVIDER", "")
    )
    if not chosen:
        chosen = pick_provider(ctx)
    found = providers.find(chosen)
    key = found.key if found else chosen.strip()
    new_provider = env.get("VPN_SERVICE_PROVIDER") != key
    if env.get("VPN_SERVICE_PROVIDER") and new_provider:
        # Another provider: the login of the old one is no use, and must not be sent to the new.
        for name in providers.all_field_names():
            env.pop(name, None)
        env.pop("PORT_FORWARD_ONLY", None)
        console.say("Die Zugangsdaten des bisherigen Anbieters habe ich entfernt.")
    env["VPN_SERVICE_PROVIDER"] = key
    if not found:
        console.warn(
            f"{key} steht nicht in der Liste von arr. Gefragt wird nach dem Üblichen "
            "(WireGuard-Schlüssel oder Benutzer und Passwort); was der Anbieter sonst noch "
            "braucht, steht im gluetun-Wiki und kommt mit `arr config set NAME` in .env."
        )
    wanted_type = kind or (os.environ.get("ARR_VPN_TYPE", "") if new_provider else "")
    state.vpn_type = pick_type(ctx, state, key, wanted_type, ask=new_provider)

    for field in providers.fields_for(key, state.vpn_type):
        if env.get(field.env):
            continue
        if field.kind == "file":
            source = ovpn_file or os.environ.get("ARR_VPN_OVPN", "")
            if not source and console.interactive:
                console.say(f"  {field.hint}")
                source = console.ask(field.label)
            if source:
                place_vpn_config(ctx.home, env, source)
            continue
        value = _from_environment(field)
        if not value and console.interactive:
            if field.hint:
                console.dim(f"  {field.hint}")
            value = console.ask(field.label, field.default, secret=field.hidden)
        if not value and field.default and field.required:
            value = field.default
        if value:
            env[field.env] = value

    if found and found.port_forwarding:
        if port_forwarding:
            env["VPN_PORT_FORWARDING"] = port_forwarding
        elif "VPN_PORT_FORWARDING" not in env and console.interactive:
            wanted = console.confirm(
                "Port-Weiterleitung beim Anbieter einschalten (für Torrents von außen erreichbar)?",
                default=False,
            )
            env["VPN_PORT_FORWARDING"] = "on" if wanted else "off"
    elif port_forwarding == "on":
        console.warn(f"gluetun leitet bei {key} keine Ports weiter; „on“ bleibt ohne Wirkung.")
        env["VPN_PORT_FORWARDING"] = port_forwarding
    elif port_forwarding:
        env["VPN_PORT_FORWARDING"] = port_forwarding
    env.setdefault("VPN_PORT_FORWARDING", "off")
    sync_port_forwarding(state, env)

    missing = prepare.vpn_missing(state, env)
    if missing:
        hand_over = []
        for name in missing:
            if name == "VPN_SERVICE_PROVIDER":
                continue
            field = next(
                (f for f in providers.fields_for(key, state.vpn_type) if f.env == name), None
            )
            if field:
                hand_over.append(field.argument_env)
        raise UserError(
            f"Für das VPN fehlt: {', '.join(missing)}. Im Terminal wird danach gefragt; ohne "
            f"Terminal als Umgebungsvariable übergeben ({', '.join(hand_over)}) oder in .env "
            "eintragen."
        )


def check_vpn(state: State, env: Dict[str, str]) -> None:
    """Stop before the start if the VPN settings cannot work."""
    problem = prepare.vpn_problem(state, env)
    if problem:
        raise UserError(problem)


# --- values the services ask for -------------------------------------------------------------


def check_setting(setting: Setting, value: str) -> str:
    """The value as it is kept, or ``UserError`` if it cannot be right for this setting."""
    if any(ch in value for ch in "\n\r\0"):
        raise UserError(f"{setting.env}: in einem Wert darf kein Zeilenumbruch stehen.")
    if setting.kind == "url":
        scheme, _, rest = value.partition("://")
        if scheme.lower() not in ("http", "https") or not rest or " " in value:
            raise UserError(
                f"{setting.env}: „{value}“ ist keine Adresse wie https://pangolin.example.com."
            )
        return value.rstrip("/")
    if setting.kind == "folder":
        folder = Path(value.strip()).expanduser()
        if not folder.is_absolute() or folder == Path("/") or any(ch in value for ch in ":$"):
            raise UserError(
                f"{setting.env}: „{value}“ ist kein Ordner wie /srv/backup (vollständiger Pfad, "
                "ohne : und $)."
            )
        return os.path.normpath(folder)
    return value.strip()


def check_known_setting(name: str, value: str) -> str:
    """``check_setting`` for a name from ``.env``; other names pass unchanged."""
    setting = all_settings().get(name)
    return check_setting(setting, value) if setting else value


def given_settings(args: argparse.Namespace) -> Dict[str, str]:
    """The values handed over as options of ``arr install`` (``--newt-id``), by name in ``.env``."""
    found: Dict[str, str] = {}
    for setting in all_settings().values():
        if setting.option:
            value = getattr(args, "opt_" + setting.option.replace("-", "_"), None)
            if value:
                found[setting.env] = value
    return found


def ask_settings(
    ctx: Context, state: State, env: Dict[str, str], given: Optional[Dict[str, str]] = None
) -> None:
    """Fill in what the installed services need: a value handed over (option, or the variable
    ``ARR_<NAME>``; a secret only the variable), else asked for with a terminal (a secret without
    echo). What is in ``.env`` already stays. Raises ``UserError`` naming what is still missing."""
    console = ctx.console
    given = given or {}
    for setting in settings_of(state.services()):
        if env.get(setting.env):
            continue
        value = given.get(setting.env) or os.environ.get(setting.argument_env, "")
        if not value and console.interactive:
            if setting.hint:
                console.dim(f"  {setting.hint}")
            value = console.ask(setting.label, setting.default, secret=setting.hidden)
        if value:
            env[setting.env] = check_setting(setting, value)
    missing = prepare.settings_missing(state, env)
    if missing:
        options = {s.env: s for s in settings_of(state.services())}
        hand_over = [
            (f"--{options[n].option} oder " if options[n].option else "") + options[n].argument_env
            for n in missing
        ]
        raise UserError(
            f"Es fehlt: {', '.join(missing)}. Im Terminal wird danach gefragt; ohne Terminal "
            f"übergeben ({'; '.join(hand_over)}) oder später `arr config set NAME` und "
            "`arr config apply`."
        )


def check_settings(state: State, env: Dict[str, str]) -> None:
    """Stop before the start if a service lacks a value it cannot start without."""
    missing = prepare.settings_missing(state, env)
    if missing:
        raise UserError(
            f"Es fehlt: {', '.join(missing)}. Eintragen mit `arr config set NAME` (Geheimnisse "
            "fragt es ohne Echo), danach `arr config apply`."
        )


# --- what goes through the VPN ---------------------------------------------------------------

ALL_WORDS = ("all", "alle", "alles")
NOT_IN_TUNNEL = {
    GLUETUN: "er ist der Tunnel selbst",
    CADDY: "er braucht die Ports 80 und 443 des Servers",
    NEWT: "er muss Pangolin direkt erreichen und lebt in seinem eigenen Netz",
    "autoheal": "er spricht nur mit Docker, er geht nirgends hin",
    SOCKET_PROXY: "er steht zwischen Docker und den Diensten, die damit arbeiten",
    "beszel-agent": "er braucht das Netz des Servers selbst",
    "watchtower": "es holt die Images direkt aus den Registern",
    "dockhand": "er verwaltet Docker auf dem Server, er lädt nichts",
    "unpackerr": "es spricht nur mit Radarr und Sonarr",
    "recyclarr": "es holt nur die Guides von GitHub",
    BACKREST: "es sichert auf eine Platte, das NAS oder deinen Speicher in der Cloud",
}


def parse_tunnel(text: str) -> Tuple[bool, List[str]]:
    """The value of ``--vpn-services`` and ``arr vpn set --services``: ``all`` (everything that
    can) or a list of service names. Returns ``(everything, names)``."""
    names = [part.strip().lower() for part in text.split(",") if part.strip()]
    if not names:
        raise UserError("Welche Dienste? Eine Liste wie qbittorrent,prowlarr, oder `all` für alle.")
    if any(name in ALL_WORDS for name in names):
        if len(names) > 1:
            raise UserError("„all“ steht allein: entweder alle Dienste oder eine Liste.")
        return True, []
    for name in names:
        check_tunnel_name(name)
    return False, names


def check_tunnel_name(name: str) -> None:
    """Raises ``UserError`` unless the service exists and may run in the tunnel."""
    able = ", ".join(tunnel_capable())
    if name not in SERVICES:
        raise UserError(f"Einen Dienst „{name}“ gibt es nicht. Im Tunnel können: {able}.")
    if not SERVICES[name].vpn_capable:
        why = NOT_IN_TUNNEL.get(name, "")
        raise UserError(
            f"„{name}“ kann nicht im Tunnel laufen"
            + (f" ({why})" if why else "")
            + f". Möglich: {able}."
        )


def tunnel_words(state: State) -> str:
    """What runs in the tunnel, for a summary line."""
    inside = state.tunnelled()
    if state.vpn_all:
        return f"alles, was es kann ({len(inside)} Dienste: {service_titles(inside)})"
    return service_titles(inside) or "nichts"


def pick_gpu(ctx: Context, state: State, given: str = "") -> None:
    """Shall Jellyfin and Tdarr convert video on the graphics card? ``given`` (``--gpu``: auto,
    none or a maker) decides; without it arr asks (with a terminal), else leaves it off and says
    how to switch it on."""
    console = ctx.console
    state.gpu = ""
    if given == "none":
        return
    if not any(SERVICES[name].gpu for name in state.services()):
        if given:
            raise UserError("--gpu gehört zu Jellyfin oder Tdarr: mit --packages …,movies.")
        return
    found = gpu.detect()
    kind = gpu.best(found) if given in ("", "auto") else given
    if not kind:
        if given:
            raise UserError(
                f"--gpu {given}: in diesem Server ist keine Grafikkarte zu sehen ({gpu.MANUAL})."
            )
        return
    problem = gpu.problem(kind)
    if problem:
        if given:
            raise UserError(problem)
        console.warn(problem)
    elif given:
        state.gpu = kind
    elif not console.interactive:
        console.say(
            f"Grafikkarte gefunden ({gpu.TITLES[kind]}), noch nicht benutzt. Einschalten: "
            "arr gpu on"
        )
    elif console.confirm(
        f"Die Grafikkarte ({gpu.TITLES[kind]}) zum Umrechnen von Videos nutzen?", default=True
    ):
        state.gpu = kind


def pick_tunnel(ctx: Context, state: State, given: str = "") -> None:
    """Choose what runs through the VPN: ``given`` (``--vpn-services``) if there is one, else ask
    (with a terminal), else keep what ``state`` has (the services that download)."""
    console = ctx.console
    if given:
        everything, names = parse_tunnel(given)
        state.set_tunnel(names, everything)
        missing = [n for n in names if n not in state.services()]
        if missing:
            console.warn(
                f"Nicht eingerichtet: {', '.join(missing)}. Sie gehen ins VPN, sobald sie "
                "dazukommen."
            )
        return
    if not console.interactive:
        return
    able = [n for n in state.services() if SERVICES[n].vpn_capable]
    downloaders = [n for n in DEFAULT_TUNNEL if n in able]
    console.say("")
    console.say("Was soll durchs VPN? Was drin ist, geht nur über den Tunnel ins Netz.")
    console.say(f"  1) Die Downloader: {service_titles(downloaders)} (Vorschlag)")
    console.say(f"  2) Alles: alle {len(able)} Dienste, die es können")
    console.say("  3) Selbst auswählen")
    while True:
        answer = console.ask("Nummer", "1")
        if answer in ("1", "2", "3"):
            break
        console.warn("Bitte 1, 2 oder 3 schreiben.")
    if answer == "1":
        state.set_tunnel(list(DEFAULT_TUNNEL))
    elif answer == "2":
        state.set_tunnel([], everything=True)
    else:
        options = [(n, SERVICES[n].title, SERVICES[n].description) for n in able]
        picked = console.choose_many("Welche Dienste durchs VPN?", options, downloaders)
        state.set_tunnel(picked or list(DEFAULT_TUNNEL))
        if not picked:
            console.warn("Nichts gewählt: es bleibt bei den Downloadern.")


TORRENT_CLIENTS = ("qbittorrent",)
"""Who loads and shares with strangers: their address is what a VPN is for."""


def leaving_torrents(before: List[str], state: State) -> List[str]:
    """The torrent clients that were in the tunnel (``before``) and go on outside of it."""
    now = state.tunnelled()
    return [n for n in TORRENT_CLIENTS if n in before and n not in now and n in state.services()]


def real_address_warning(names: List[str]) -> str:
    return (
        f"{service_titles(names)} läuft danach ohne VPN und lädt und verteilt Torrents sofort mit "
        "deiner eigenen IP-Adresse weiter, sichtbar für alle, die mitladen."
    )


def confirm_real_address(ctx: Context, before: List[str], state: State) -> None:
    """Ask before a torrent client goes on without the VPN; no is a ``UserError``."""
    leaving = leaving_torrents(before, state)
    if not leaving:
        return
    ctx.console.warn(real_address_warning(leaving))
    if not ctx.console.confirm("Wirklich ohne VPN?", default=False):
        raise UserError("Abgebrochen, es bleibt, wie es war.")


def own_in_tunnel(ctx: Context) -> List[str]:
    """The person's own services (``compose.custom.yaml``) that live in the network of gluetun."""
    if not ctx.home.custom_services():
        return []
    installed = ctx.home.load_state().services()
    return [n for n in ctx.docker.sharing_network(GLUETUN) if n not in installed]


def hang_on_gluetun(ctx: Context, state: State) -> List[str]:
    """What stops and starts together with gluetun: the services in its tunnel, the person's own
    ones too, then gluetun itself. Without it they have no network, and if only gluetun starts
    again they stay on the old one, which is dead."""
    return [*state.tunnelled(), *own_in_tunnel(ctx), GLUETUN]


def with_tunnel(ctx: Context, names: List[str]) -> List[str]:
    """The services a command was given; if gluetun is one of them, with all that hang on it."""
    if GLUETUN not in names:
        return names
    together = hang_on_gluetun(ctx, ctx.home.load_state())
    return [n for n in names if n not in together] + together


def check_own_services(ctx: Context, gone: List[str]) -> None:
    """``UserError`` if ``compose.custom.yaml`` builds on a service that is to go: compose would
    refuse the two files together, and nothing would start any more."""
    needed = [n for n in ctx.home.custom_services() if n in gone]
    if GLUETUN in gone:
        needed += own_in_tunnel(ctx)
    if needed:
        raise UserError(
            f"In {ctx.home.custom_file} steht noch etwas, das davon abhängt: {', '.join(needed)}. "
            "Erst dort herausnehmen: arr custom edit"
        )


def take_down(ctx: Context, before: List[str], gone: List[str], capture: bool = False) -> None:
    """Stop and remove the containers of services that leave the installation. Call it before
    ``write_all``: compose refuses names that compose.yaml does not have any more. If gluetun is
    one of them, what runs in its tunnel stops first (without gluetun it has no network)."""
    if GLUETUN in gone:
        staying = [n for n in before if n not in gone]
        if staying:
            ctx.docker.compose("stop", *staying, capture=capture)
    ctx.docker.compose("rm", "--stop", "--force", *gone, capture=capture)


NEW_ADDRESSES = (
    "Wer ins VPN wechselt oder es verlässt, hat für die anderen Dienste eine andere Adresse: "
    "`arr connect --force` trägt sie in AudioARR und Filmarr ein und sagt, was du in den übrigen "
    "selbst änderst."
)


def apply_tunnel(
    ctx: Context,
    before: List[str],
    state: State,
    capture: bool = False,
    remove_orphans: bool = False,
) -> None:
    """Put the containers into line with ``state`` after services moved into or out of the
    tunnel (``before`` is who was in). A published port moves between the service and gluetun,
    and docker refuses a port that the old container still holds: so everything that is or was in
    the tunnel, and gluetun, stops first, and ``up`` creates them again. What is not in the new
    compose.yaml any more is gone already (``take_down``)."""
    after = state.tunnelled()
    if sorted(before) != sorted(after):
        own = own_in_tunnel(ctx)
        installed = [*state.services(), *own]
        names = [n for n in dict.fromkeys([*before, *after, *own, GLUETUN]) if n in installed]
        if names:
            ctx.docker.compose("stop", *names, capture=capture)
    args = ["up", "-d"] + (["--remove-orphans"] if remove_orphans else [])
    ctx.docker.compose(*args, capture=capture)


def pick_packages(ctx: Context, raw: Optional[str]) -> List[str]:
    console = ctx.console
    if raw:
        try:
            return resolve_package_names(raw.split(","))
        except KeyError as error:
            known = ", ".join(PACKAGES)
            raise UserError(f"Ein Paket „{error.args[0]}“ gibt es nicht. Pakete: {known}") from None
    options = [(p.name, p.title, p.description) for p in PACKAGES.values()]
    picked = console.choose_many("Was soll installiert werden?", options, [])
    if not picked:
        raise UserError(
            "Kein Paket gewählt. Zum Beispiel: arr install --packages audiobooks,movies "
            f"(Pakete: {', '.join(PACKAGES)})"
        )
    return resolve_package_names(picked)


def wait_for_containers(ctx: Context, names: List[str], seconds: int = 120) -> List[str]:
    """Wait until the containers run; returns the ones that still do not."""
    console = ctx.console
    console.say("Warte, bis alles läuft …")
    deadline = time.monotonic() + seconds
    missing = list(names)
    while time.monotonic() < deadline:
        running = set(ctx.docker.running())
        missing = [n for n in names if n not in running]
        if not missing:
            return []
        time.sleep(3)
    return missing


def pick_versions(ctx: Context, state: State, env: Dict[str, str]) -> None:
    """The version each app starts with that has none in ``env`` yet: its newest release."""
    for name in updatable(state.services()):
        svc = SERVICES[name]
        if env.get(svc.version_env):
            continue
        version = prepare.newest_version(name, ctx.docker.image_absent)
        if version:
            ctx.console.say(f"{svc.title}: neueste Version ist {version}")
        else:
            version = versions.FALLBACK[name]
            ctx.console.warn(
                f"GitHub sagt gerade nicht, was die neueste Version von {svc.title} ist: arr "
                f"nimmt {version}. Die neueste holt später: sudo arr update {name}"
            )
        env[svc.version_env] = version


def check_app_images(
    ctx: Context, state: State, env: Dict[str, str], names: Optional[List[str]] = None
) -> None:
    """AudioARR and Filmarr come from ghcr.io and need no login. If it refuses one all the same
    (an old login on this server, or an image that is not public), say what helps instead of
    leaving the person with a bare "denied" from docker compose. ``names``: only these."""
    for name in ("audioarr", "filmarr"):
        if name not in state.services() or (names is not None and name not in names):
            continue
        key = f"{name.upper()}_VERSION"
        image = SERVICES[name].image.replace("${" + key + "}", env.get(key, ""))
        if ctx.docker.pull_denied(image):
            raise UserError(
                f"ghcr.io verweigert den Zugriff auf {image}. Eine Anmeldung ist normalerweise "
                "nicht nötig: eine alte, abgelaufene entfernt `docker logout ghcr.io`. Ist das "
                "Image nicht öffentlich und du hast Zugang: `docker login ghcr.io`. "
                "Danach: arr start"
            )
