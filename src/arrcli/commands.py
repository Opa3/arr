"""The commands of ``arr``. Each takes the context and the parsed arguments."""

from __future__ import annotations

import argparse
import base64
import ipaddress
import os
import re
import shlex
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from arrcli import (
    __version__,
    backrest,
    dockercli,
    firstrun,
    gate,
    gpu,
    install,
    nascli,
    newt,
    notify,
    prepare,
    proxy,
    safeupdate,
    vpn,
)
from arrcli.catalog import (
    BACKREST,
    CADDY,
    GLUETUN,
    NEWT,
    PACKAGES,
    SERVICE_ORDER,
    SERVICES,
    service_titles,
    updatable,
)
from arrcli.config import ENV_SECTIONS, Home, State, is_secret
from arrcli.connect import hwaccel, links, logins, overview, setup, wire
from arrcli.connect.keys import discover
from arrcli.connect.managed import (
    SAB_COMPLETE,
    SAB_INCOMPLETE,
    qbittorrent_bootstrap,
    sabnzbd_allow_hosts,
    sabnzbd_folders,
)
from arrcli.context import Context
from arrcli.docker import Docker
from arrcli.http import Http
from arrcli.ui import UserError

VERSION_PATTERN = re.compile(r"^\d+\.\d+\.\d+(?:-[0-9A-Za-z.]+)?$")


def _load(ctx: Context):
    ctx.home.require_installed()
    return ctx.home.load_state(), ctx.home.env()


BESZEL_PORT = 45876
"""Where the Beszel agent listens on the server (the hub connects here, unless the agent calls
the hub)."""


def _published_ports(state: State) -> List[int]:
    ports: List[int] = []
    for name in state.services():
        svc = SERVICES[name]
        if name in state.tunnelled() or name in (GLUETUN, "searxng"):
            continue
        if svc.published_port:
            ports.append(svc.published_port)
        ports += [int(p.split(":")[0]) for p in svc.extra_ports if "/udp" not in p]
    for name in state.tunnelled():
        svc = SERVICES[name]
        if svc.published_port:
            ports.append(svc.published_port)
        ports += [int(p.split(":")[0]) for p in svc.extra_ports if "/udp" not in p]
    if CADDY in state.services():
        ports += [80, 443]  # Let's Encrypt and the browsers come to these
    if "beszel-agent" in state.services():
        ports.append(BESZEL_PORT)  # it runs in the network of the host
    return ports


def _ports_in_use(ports: List[int]) -> List[int]:
    """The ports somebody listens on. After a service stopped (``arr destroy``, or YAMS a moment
    ago) its last connections keep winding down for a minute: the port is free all the same."""
    busy: List[int] = []
    for port in ports:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                sock.bind(("0.0.0.0", port))
            except PermissionError:  # 80 and 443 are not for this user, but for Docker they are
                if sock.connect_ex(("127.0.0.1", port)) == 0:
                    busy.append(port)
            except OSError:
                busy.append(port)
    return busy


# --- install ---------------------------------------------------------------------------------

DEFAULT_MEDIA = "/srv/media"


def _free_space(path: Path) -> int:
    """Free bytes on the file system that holds ``path`` (or the nearest folder that exists)."""
    node = path
    while not node.exists() and node != node.parent:
        node = node.parent
    return shutil.disk_usage(node).free


def _size(number: int) -> str:
    value = float(number)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1000 or unit == "TB":
            return f"{value:.0f} {unit}" if unit in ("B", "KB", "MB") else f"{value:.1f} {unit}"
        value /= 1000
    return str(number)  # pragma: no cover


def _absolute(text: str, what: str) -> Path:
    path = Path(text).expanduser()
    if not path.is_absolute():
        raise UserError(f"{what}: bitte einen vollständigen Pfad angeben (mit / am Anfang).")
    return path


def _ask_folder(
    ctx: Context, question: str, default: str, advice: str, least_gb: int, what: str
) -> Path:
    """Ask for a folder, with the suggestion and the reason for it, and say how much room there
    is. Only asked when there is a terminal."""
    c = ctx.console
    c.say("")
    c.say(question)
    c.dim(f"  {advice}")
    path = _absolute(c.ask(what, default), what)
    free = _free_space(path)
    c.dim(f"  Frei auf dem Laufwerk: {_size(free)}")
    if free < least_gb * 1000**3:
        c.warn(f"Das ist wenig (empfohlen: mindestens {least_gb} GB). Anderen Ordner nehmen?")
    return path


def _choose_folders(ctx: Context, a: argparse.Namespace) -> Tuple[Context, Path]:
    """The folder of arr and the media folder: flags first, else asked (with a suggestion and
    the reason for it), else the suggestion."""
    c = ctx.console
    home_given = bool(a.home or os.environ.get("ARR_HOME"))
    media = a.media_dir
    if c.interactive and not home_given:
        folder = _ask_folder(
            ctx,
            "Wohin sollen arr und die Einstellungen der Dienste?",
            str(ctx.home.path),
            "Vorschlag: /opt/arr. Braucht wenig Platz; am besten auf der schnellen Systemplatte. "
            "`arr backup` sichert genau diesen Ordner.",
            5,
            "Ordner für arr",
        )
        if folder != ctx.home.path:
            home = Home(folder)
            ctx = Context(home, c, Docker(home))
    nas_plan = None
    if getattr(a, "nas", None):
        nas_plan = nascli.install_plan(ctx, a)
        media_path = Path(nas_plan.mount)
    elif media:
        media_path = _absolute(media, "--media-dir")
    elif c.interactive:
        nas_plan = nascli.install_plan(ctx, a)  # asks if they are on a NAS
        media_path = (
            Path(nas_plan.mount)
            if nas_plan
            else _ask_folder(
                ctx,
                "Wo liegen die Medien?",
                DEFAULT_MEDIA,
                "Vorschlag: /srv/media, ein Ordner auf einem großen Laufwerk für Filme, Serien, "
                "Hörbücher und Downloads zusammen. Nur auf einem Laufwerk gehen Hardlinks beim "
                "Import: nichts braucht doppelt Platz.",
                100,
                "Medienordner",
            )
        )
    else:
        media_path = Path(DEFAULT_MEDIA)
    a.nas_plan = nas_plan  # what ``cmd_install`` mounts once the person has confirmed
    return ctx, media_path.resolve()


def cmd_install(ctx: Context, a: argparse.Namespace) -> int:
    c = ctx.console
    problems = Docker.problems()
    if problems:
        for problem in problems:
            c.fail(problem)
        raise UserError("Docker ist nicht bereit (siehe oben).")
    already = (
        "arr ist in {} schon eingerichtet. Pakete ändern: `arr add` und `arr remove`; "
        "Dateien neu schreiben: `arr config regenerate`."
    )
    if ctx.home.installed():
        raise UserError(already.format(ctx.home.path))

    c.head("arr einrichten")
    packages = install.pick_packages(ctx, a.packages)
    state = State(packages=packages)
    if (a.vpn or a.vpn_provider or a.vpn_services) and "vpn" not in state.packages:
        state.packages.append("vpn")
    for name in a.without or []:
        if name not in SERVICES:
            raise UserError(f"Einen Dienst „{name}“ gibt es nicht. Dienste: {', '.join(SERVICES)}")
        state.services_off.append(name)
    if (
        c.interactive  # with --yes or without a terminal the VPN needs --vpn: it needs secrets
        and any(SERVICES[n].vpn_capable for n in state.services())
        and "vpn" not in state.packages
        and c.confirm(
            "Dienste durch ein VPN (gluetun) schicken (qBittorrent, Prowlarr, auf Wunsch alles)?",
            default=False,
        )
    ):
        state.packages.append("vpn")
    if (a.proxy or os.environ.get("ARR_PROXY")) == proxy.NEWT_MODE and not state.newt:
        state.packages.append("newt")
    state.packages = [p for p in PACKAGES if p in state.packages]
    if a.vpn_type:
        state.vpn_type = a.vpn_type
    problems = state.selection().problems()
    if not state.services():
        problems = ["Damit bliebe kein Dienst übrig (--without)."]
    if problems:
        raise UserError(" ".join(problems))
    if state.vpn_enabled:
        install.pick_tunnel(ctx, state, a.vpn_services or "")
    elif a.vpn_services:
        raise UserError("--vpn-services gehört zum VPN: mit --vpn oder --packages …,vpn.")
    if state.newt:
        newt.choose_services(c, state, getattr(a, "newt_services", None) or "")
    elif getattr(a, "newt_services", None):
        raise UserError("--newt-services gehört zu Newt: mit --packages …,newt.")
    install.pick_gpu(ctx, state, getattr(a, "gpu", None) or "")

    ctx, media = _choose_folders(ctx, a)
    nas_plan = getattr(a, "nas_plan", None)  # set when the media are on a NAS
    home = ctx.home
    if home.installed():
        raise UserError(already.format(home.path))
    username, puid, pgid = prepare.detect_owner(a.user or "")
    if a.puid is not None:
        puid = a.puid
    if a.pgid is not None:
        pgid = a.pgid
    owner = f"{username} ({puid}:{pgid})" if username else f"der Benutzer-ID {puid}:{pgid}"
    tz = a.tz or prepare.detect_timezone()
    settings = dict(home.env())  # what is asked for next goes in here, and then into .env
    proxy.ask_proxy(
        ctx,
        state,
        settings,
        a.domain or "",
        a.proxy or "",
        a.proxy_tls or "",
        a.proxy_email or "",
        _ports_in_use([80, 443]) if c.interactive else [],
        a.proxy_ip or "",
        prepare.own_addresses(),
    )
    state.packages = [p for p in PACKAGES if p in state.packages]

    c.head("Das wird eingerichtet")
    c.say(f"  Pakete:      {', '.join(state.packages)}")
    c.say(f"  Dienste:     {service_titles(state.services())}")
    c.say(f"  arr:         {home.path}")
    c.say(f"  Medien:      {media}")
    if nas_plan and nas_plan.source:
        how = nas_plan.protocol.upper()
        c.say(f"  NAS:         {nas_plan.source} ({how}), auf {media} eingebunden")
    elif nas_plan:
        c.say(f"  NAS:         schon eingebunden auf {media} (arr prüft es nur)")
    c.say(f"  Dateien von: {owner}  (ändern mit --user NAME)")
    c.say(f"  Zeitzone:    {tz}")
    if state.vpn_enabled:
        c.say(f"  Im VPN:      {install.tunnel_words(state)}")
    if state.gpu:
        c.say(f"  Grafikkarte: {gpu.TITLES[state.gpu]}")
    if state.newt:
        reach = service_titles([t.name for t in newt.targets(state)])
        c.say(f"  Newt kann:   {reach or 'noch nichts erreichen'}")
    access = dockercli.lines(state)
    if access:
        c.say("  Docker-Zugang (über den Socket-Proxy):")
        for line in access:
            c.say(f"    {line}")
    if settings.get("ARR_DOMAIN"):
        c.say(f"  Domain:      {settings['ARR_DOMAIN']}  (Proxy: {proxy.title(state, settings)})")
    elif state.proxy != proxy.NONE:
        c.say(f"  Proxy:       {proxy.title(state, settings)}")
    if c.interactive and not c.confirm("So einrichten?", default=True):
        c.say("Abgebrochen.")
        return 1

    install.pick_versions(ctx, state, settings)
    env = prepare.default_env(state, home, settings, str(media), puid, pgid, tz)
    if state.vpn_enabled:
        install.ask_vpn(
            ctx,
            state,
            env,
            a.vpn_provider or "",
            a.vpn_type or "",
            a.vpn_port_forwarding or "",
            a.vpn_ovpn or "",
        )
    install.ask_settings(ctx, state, env, install.given_settings(a))
    if nas_plan:
        if nas_plan.protocol != "extern":
            c.head("NAS einbinden")
        nascli.apply_for_install(ctx, nas_plan, puid, pgid, state, env["CONFIG_ROOT"])
    install.write_all(ctx, state, env)
    warning = home.remember()
    if warning:
        c.warn(warning)
    install.ensure_folders(ctx, state, env)
    install.check_compose(ctx)
    c.ok(f"Dateien geschrieben: {home.compose_file}, {home.env_file}, {home.state_file}")

    if a.no_start:
        c.say("Gestartet wird nicht (--no-start). Danach: arr start")
        return 0

    busy = _ports_in_use(_published_ports(state))
    if busy:
        hint = (
            " Caddy (der Proxy von arr) braucht 80 und 443. Läuft hier schon ein Proxy: "
            "`arr remove proxy` und stattdessen `arr proxy set --mode external`."
            if CADDY in state.services() and {80, 443} & set(busy)
            else ""
        )
        raise UserError(
            f"Diese Ports sind schon belegt: {', '.join(map(str, busy))}. Läuft noch YAMS oder "
            f"ein anderer Dienst? Erst stoppen, dann `arr start`.{hint}"
        )
    install.check_app_images(ctx, state, env)
    c.head("Images laden und starten")
    ctx.docker.compose("pull", "--ignore-pull-failures")
    ctx.docker.compose("up", "-d")
    late = install.wait_for_containers(ctx, state.services())
    if late:
        c.warn(f"Noch nicht gestartet: {', '.join(late)}. `arr status` und `arr logs <Dienst>`.")
    report: Optional[wire.Report] = None
    if not a.no_connect and _connectable(state):
        c.head("Dienste verbinden")
        everything = argparse.Namespace(**_connect_defaults())
        _wait_for_services(_managed_setup(ctx, state, env, everything, save=False)[0])
        report = _connect(ctx, state, env, everything)[1]
        if report is not None:
            _report(ctx, report)
    install.open_names(ctx, state, env)
    _final(ctx, state, env, report)
    return 0


def _connectable(state: State) -> bool:
    """Is there something for ``arr connect`` to do: two services that belong together, or one
    that needs a login?"""
    options = wire.Options(config_root=Path("."), installed=state.services(), logins=True)
    return any(link.kind != "manual" for link in links.selected(options))


def _wait_for_services(options: wire.Options, tries: int = 25) -> None:
    """Right after the first start the services write their config files and keys, and answer a
    moment later. One that takes longer is left out this time, and the next ``arr connect`` does
    it."""
    ready = (*logins.SERVICES_WITH_LOGIN, "qbittorrent", "audioarr", "filmarr")
    names = [n for n in ready if n in options.installed]
    fresh = [n for n in firstrun.PROBES if n in options.installed]
    for _ in range(tries):
        time.sleep(3)
        found = discover(options.config_root, names, options.dirs)  # those that have a key file
        if (
            all(item.ok for item in found.values())
            and all(Http(_own_address(options, n), timeout=5).answers() for n in names)
            and all(firstrun.answers(n, _own_address(options, n)) for n in fresh)
        ):
            return


def _shut_doors(ctx: Context, state: State, env: Dict[str, str], added: List[str]) -> None:
    """A new service that lets everybody do everything until it has a login (Dockhand) gets one
    right away: nobody should have to think of ``arr connect`` for that."""
    names = [n for n in added if n in logins.KEYLESS]
    if not names:
        return
    a = argparse.Namespace(**{**_connect_defaults(), "services": names})
    options = _managed_setup(ctx, state, env, a, save=False)[0]
    for _ in range(20):
        if all(Http(_own_address(options, n), timeout=5).answers() for n in names):
            break
        time.sleep(3)
    report = _connect(ctx, state, env, a)[1]
    if report is not None:
        _report(ctx, report)


def notes_4k(services: List[str]) -> List[str]:
    """What stays to do by hand for a second Radarr or Sonarr (``radarr4k``, ``sonarr4k``)."""
    notes = []
    for name, folder, other in (
        ("radarr4k", "/data/movies-4k", "Radarr"),
        ("sonarr4k", "/data/tv-4k", "Sonarr"),
    ):
        if name not in services:
            continue
        title = SERVICES[name].title
        notes.append(
            f"{title} (Port {SERVICES[name].published_port}): dort das Qualitätsprofil für 4K "
            f"einstellen. `arr connect` legt in Jellyfin eine Bibliothek für {folder} an und "
            f"trägt den Stammordner, den Download-Client (Kategorie {name}), Prowlarr und Seerr "
            f"(als 4K-Server) ein; Filmarr und Bazarr kennen nur das normale {other}."
        )
    return notes


def peer_url(state: State, source: str, target: str) -> str:
    """How ``source`` reaches the web interface of ``target`` (both installed): two in the tunnel
    on ``localhost``, one outside reaches one in the tunnel on ``gluetun``, and everything outside
    is found by its name (from the tunnel too: gluetun knows the names since 3.41)."""
    tunnel = state.tunnelled()
    svc = SERVICES[target]
    if target not in tunnel:
        return f"http://{target}:{svc.port}"
    return f"http://{'localhost' if source in tunnel else GLUETUN}:{svc.port_in(True)}"


def notes_extras(state: State, ip: str, names: Optional[List[str]] = None) -> List[str]:
    """What stays to do by hand for the add-on services (``names``: only for these)."""
    services = state.services()
    names = services if names is None else [n for n in names if n in services]
    notes: List[str] = []
    if "flaresolverr" in names and "prowlarr" in services:
        url = peer_url(state, "prowlarr", "flaresolverr")
        notes.append(
            f"FlareSolverr: `arr connect` legt in Prowlarr den Proxy an (Adresse {url}, Tag "
            "„flaresolverr“); den Tag gibst du in Prowlarr den Indexern, die ihn brauchen."
        )
        pair = ["flaresolverr", "prowlarr"]
        inside = [n for n in pair if n in state.tunnelled()]
        if len(inside) == 1:
            outside = next(n for n in pair if n not in inside)
            notes.append(
                "FlareSolverr und Prowlarr gehen mit verschiedenen Adressen ins Internet (das eine "
                "im VPN, das andere nicht): was FlareSolverr bei Cloudflare löst, gilt für "
                f"Prowlarr dann nicht. Beide zusammen: `arr vpn add {outside}` oder "
                f"`arr vpn remove {inside[0]}`."
            )
    if "qui" in names and "qbittorrent" in services:
        url = peer_url(state, "qui", "qbittorrent")
        notes.append(
            f"qui (http://{ip}:{SERVICES['qui'].published_port}): gleich ein Konto anlegen (bis "
            f"dahin kann es jeder im Netz tun) und qBittorrent als Instanz eintragen: {url}"
        )
    if "tdarr" in names:
        login = (
            f"Tdarr (http://{ip}:{SERVICES['tdarr'].published_port}, Benutzer admin, Passwort: "
            "arr credentials)"
        )
        if "filmarr" in services:
            notes.append(
                f"{login}: Filmarr steuert es, ab Version 0.9.0 (ein älteres: `arr update "
                "filmarr`, dann `arr connect filmarr`). Einschalten in Filmarr unter "
                "Einstellungen → Verkleinern; eigene Bibliotheken auf dieselben Ordner legst du "
                "in Tdarr nicht an."
            )
        else:
            notes.append(
                f"{login} tut nichts, bis du dort Bibliotheken und Abläufe anlegst: Filme liegen "
                "unter /data/movies, Serien unter /data/tv, Zwischendateien unter /temp."
            )
    if "unpackerr" in names:
        notes.append(
            "Unpackerr entpackt, was Radarr und Sonarr als RAR-Archiv aus einem Torrent bekommen; "
            "`arr connect` trägt die beiden ein. Danach ist nichts zu tun. (SABnzbd entpackt "
            "selbst, Hörbücher brauchen es nicht.)"
        )
    if "recyclarr" in names:
        notes.append(
            f"Recyclarr (http://{ip}:{SERVICES['recyclarr'].published_port}, Zugang: arr "
            "credentials): `arr connect` trägt Radarr und Sonarr ein, mit einem deutschen Profil "
            "der TRaSH-Guides. Das Profil gibt es dann nach dem ersten Abgleich (nachts, sofort: "
            "`docker exec recyclarr recyclarr sync`); den Filmen und Serien gibst du es selbst."
            + (
                " Regelt Filmarr die Qualität (Einstellungen → Qualität), nimm nur eines von "
                "beiden: das Profil „Filmarr“ fasst Recyclarr nicht an."
                if "filmarr" in services
                else ""
            )
        )
    if BACKREST in names:
        notes.append(
            f"Backrest (http://{ip}:{SERVICES[BACKREST].published_port}, Zugang: arr credentials) "
            "sichert die Einstellungen jede Nacht um 03:30. Den Schlüssel der Sicherungen (`arr "
            "credentials`) woanders aufheben, etwa im Passwort-Manager: ohne ihn liest sie "
            "niemand. Wie es steht: `sudo arr backrest`."
        )
    if "homarr" in names:
        notes.append(
            f"Homarr (http://{ip}:{SERVICES['homarr'].published_port}): Konto anlegen und die "
            "Dienste als Kacheln eintragen (die Adressen: `arr urls`, und `arr connect --list` "
            "für die im Docker-Netz)."
        )
    if "dockhand" in names:
        notes.append(
            f"Dockhand (http://{ip}:{SERVICES['dockhand'].published_port}): Benutzer und Passwort "
            "zeigt `arr credentials`. Es darf ansehen, starten und stoppen; für Stacks und neue "
            "Container `arr docker full dockhand`, dann hat aber jeder den Server, der "
            "hineinkommt."
        )
    if "beszel-agent" in names:
        notes.append(
            f"Beszel: im Hub das System anlegen (Adresse {ip}, Port {BESZEL_PORT}; der Hub muss "
            "diesen Port erreichen), oder BESZEL_HUB_URL und BESZEL_TOKEN eintragen, dann meldet "
            "sich der Agent selbst beim Hub."
        )
    if "watchtower" in names:
        notes.append(
            "Watchtower sucht jede Nacht um 04:17 nach neuen Images (WATCHTOWER_SCHEDULE) und "
            "startet die Container damit neu, außer AudioARR, Filmarr, gluetun und denen mit "
            "Docker-Zugang (die holt `arr update`). Das kann auch etwas kaputt machen: vorher "
            "`arr backup`."
        )
    if "autoheal" in names:
        notes.append(
            "Autoheal startet nur Container neu, deren Healthcheck fehlschlägt. Das haben "
            "AudioARR, Filmarr, Seerr und SearXNG; bei Images ohne Healthcheck ist es wirkungslos."
        )
    if NEWT in names:
        notes.append("Pangolin: die Ressourcen für Newt anlegen; die Ziele zeigt `arr newt`.")
    return notes


def _without(state: State, report: Optional[wire.Report], what: str, names: List[str]) -> List[str]:
    """Those of the ``names`` that ``arr connect`` did not give a login or an account (all of them
    if it did not run)."""
    safe = [
        line.link[1]
        for line in (report.lines if report else [])
        if line.link and line.link[2] == what and line.state in ("done", "already")
    ]
    return [n for n in names if n in state.services() and n not in safe]


def _without_login(state: State, report: Optional[wire.Report]) -> List[str]:
    return _without(state, report, links.LOGIN, logins.SERVICES_WITH_LOGIN)


def _final(
    ctx: Context, state: State, env: Dict[str, str], report: Optional[wire.Report] = None
) -> None:
    c = ctx.console
    ip = prepare.host_ip()
    c.head("Fertig. So erreichst du alles")
    for line in _url_lines(state, ip, env):
        c.say("  " + line)
    notes = proxy.warnings(state, env) + proxy.hints(state, env)
    if notes:
        c.say("")
        c.say("Von außen (Domain und Proxy):")
        for text in notes:
            c.say(f"  - {text}")
    c.say("")
    c.say("Was von Hand bleibt (Einzelheiten: docs/anleitung.md, „Nach der Installation“):")
    services = state.services()
    todo = []
    unlocked = _without_login(state, report)
    if unlocked:
        todo.append(
            f"{service_titles(unlocked)}: `arr connect` richtet dort eine Anmeldung ein, wo noch "
            "keine ist; bis dahin kommt jeder im Netz hinein"
        )
    no_admin = _without(state, report, links.ACCOUNT, list(setup.LIBRARIES))
    if no_admin:
        todo.append(
            f"{service_titles(no_admin)}: `arr connect` legt dort Konto und Bibliotheken an; bis "
            "dahin wird Admin, wer es zuerst öffnet"
        )
    todo.append("Indexer in Prowlarr eintragen")
    if _without(state, report, links.LOGIN, ["seerr"]):
        todo.append("Seerr: `arr connect seerr` richtet es mit dem Konto von Jellyfin ein")
    todo += notes_4k(services)
    todo += notes_extras(state, ip)
    apps = [SERVICES[n].title for n in ("audioarr", "filmarr") if n in services]
    if apps:
        todo.append(f"in {' und '.join(apps)} die Anmeldung (zum Beispiel Keycloak) einrichten")
        todo.append(
            f"{' und '.join(apps)} per Knopf aktualisieren (freiwillig): `sudo arr updater on`"
        )
    if "mousehole" in state.services():
        todo.append(
            f"Mousehole öffnen (http://{ip}:5010, Passwort: arr credentials) und den "
            "MAM-Cookie eintragen"
        )
    for text in todo:
        c.say(f"  - {text}")
    c.say("Die Admin-Zugänge, die arr angelegt hat, zeigt `arr credentials`.")


# --- start, stop and friends -----------------------------------------------------------------


def _services_arg(ctx: Context, names: List[str]) -> List[str]:
    """Service names from the command line: those arr installed, and those the person put into
    ``compose.custom.yaml``."""
    state, _ = _load(ctx)
    known = state.services() + [n for n in ctx.home.custom_services() if n not in state.services()]
    for name in names:
        if name not in known:
            raise UserError(f"„{name}“ ist nicht installiert. Installiert: {', '.join(known)}")
    return names


def _with_tunnel(ctx: Context, names: List[str]) -> List[str]:
    """The services of a command; with gluetun come those in its tunnel, and arr says so."""
    names = _services_arg(ctx, names)
    found = install.with_tunnel(ctx, names)
    more = [n for n in found if n not in names]
    if more:
        titles = ", ".join(SERVICES[n].title if n in SERVICES else n for n in more)
        ctx.console.say(f"Mit gluetun auch, was in seinem Netz läuft: {titles}.")
    return found


def cmd_start(ctx: Context, a: argparse.Namespace) -> int:
    names = _with_tunnel(ctx, a.services)
    state, env = _load(ctx)
    if state.vpn_enabled:
        install.check_vpn(state, env)  # better to say what is missing than to let gluetun fail
    install.check_settings(state, env)
    ctx.docker.compose("up", "-d", *names)
    if not names:
        late = install.wait_for_containers(ctx, ctx.home.load_state().services(), seconds=60)
        if late:
            ctx.console.warn(f"Noch nicht gestartet: {', '.join(late)}")
            return 1
        ctx.console.ok("Alles läuft.")
    return 0


def cmd_stop(ctx: Context, a: argparse.Namespace) -> int:
    ctx.docker.compose("stop", *_with_tunnel(ctx, a.services))
    ctx.console.ok("Gestoppt.")
    return 0


def cmd_restart(ctx: Context, a: argparse.Namespace) -> int:
    gate.require_open(ctx.home.path)  # before anything is stopped
    names = _with_tunnel(ctx, a.services)
    ctx.docker.compose("stop", *names)
    ctx.docker.compose("up", "-d", *names)
    return 0


def cmd_status(ctx: Context, a: argparse.Namespace) -> int:
    _load(ctx)
    ctx.docker.compose("ps", "--all")
    return 0


def cmd_logs(ctx: Context, a: argparse.Namespace) -> int:
    args = ["logs", "--tail", str(a.tail)]
    if a.follow:
        args.append("--follow")
    ctx.docker.compose(*args, *_services_arg(ctx, a.services))
    return 0


def cmd_pull(ctx: Context, a: argparse.Namespace) -> int:
    names = _services_arg(ctx, a.services)
    ctx.docker.compose("pull", *names)
    ctx.console.say("Geladen. Zum Umstellen: arr update (zieht noch einmal nach und startet neu).")
    return 0


def _update_apps(ctx: Context, a: argparse.Namespace) -> int:
    """``arr update audioarr``: only this app, with a copy of its settings and a way back."""
    c = ctx.console
    gate.require_open(ctx.home.path)
    for name in a.services:
        if name not in updatable(list(SERVICES)):
            raise UserError(
                "Einzeln aktualisiert arr AudioARR und Filmarr (arr update audioarr). Die anderen "
                f"Dienste kommen alle zusammen: arr update, oder `arr pull {name}` und "
                f"`arr start {name}`."
            )
    names = _services_arg(ctx, list(dict.fromkeys(a.services)))
    wanted = {"audioarr": a.audioarr or "", "filmarr": a.filmarr or ""}
    c.say(
        f"arr lädt die neue Version, stoppt {service_titles(names)}, sichert die Einstellungen "
        "und startet neu. Läuft die neue Version nicht, kommt die alte zurück."
    )
    if not c.confirm("Jetzt aktualisieren?", default=c.interactive):
        c.say("Abgebrochen.")
        return 1
    return _update_safely(ctx, names, wanted)


def _update_safely(
    ctx: Context, names: List[str], wanted: Dict[str, str], named: bool = True
) -> int:
    """One app after the other: copy of its settings, the new version, and back if it does not
    run. ``wanted``: the version the person named, else the newest. ``named`` False: the person
    did not name the apps (plain ``arr update``). Then it is no failure if there is nothing to be
    had right now, or if an app has an image of its own."""
    c = ctx.console
    seen: List[Tuple[str, str]] = []

    def report(job: safeupdate.Job) -> None:
        if job.state == "running" and (job.app, job.step) not in seen:
            seen.append((job.app, job.step))
            c.say(f"  {job.title}: {safeupdate.STEP_WORDS[job.step]} …")

    failed = False
    with safeupdate.alone(ctx.home, wait=False):
        cut_off = safeupdate.recover(ctx, report)
        if cut_off:
            c.warn(f"Ein früheres Update von {cut_off.title}: {cut_off.words()}")
        for name in names:
            asked = wanted.get(name, "").lstrip("v")
            try:
                job = safeupdate.update(ctx, name, asked, report=report)
            except KeyboardInterrupt:
                c.warn("Unterbrochen. arr stellt den Stand von vorher wieder her …")
                stopped = safeupdate.recover(ctx, report)
                c.say(stopped.words() if stopped else "Geändert wurde nichts.")
                return 130
            if job.state == "done":
                c.ok(job.words())
                safeupdate.hold(ctx.home, name, bool(asked))
            elif job.code == "not_newer" and not asked:
                c.ok(f"{job.title} {job.old} ist schon die neueste Version, die du haben kannst.")
                safeupdate.hold(ctx.home, name, False)
            elif job.code == "custom_image" and not named:
                c.say(f"{job.title} bleibt, wie es ist: sein Image steht fest ({job.detail}).")
            elif job.code in ("github_unreachable", "image_missing") and not named:
                c.warn(
                    f"{job.title} bleibt auf {job.old}. {safeupdate.WORDS[job.code]} Später noch "
                    f"einmal: arr update {name}"
                )
            else:
                failed = True
                c.fail(f"{job.title}: {job.words()}")
                if job.detail:
                    c.dim(job.detail)
    return 1 if failed else 0


def cmd_update(ctx: Context, a: argparse.Namespace) -> int:
    if a.services:
        return _update_apps(ctx, a)
    c = ctx.console
    gate.require_open(ctx.home.path)
    state, env = _load(ctx)
    apps = updatable(state.services())
    for name, value in (("audioarr", a.audioarr), ("filmarr", a.filmarr)):
        if value:
            if not VERSION_PATTERN.match(value):
                raise UserError(f"„{value}“ ist keine Version wie 1.2.3.")
            env[SERVICES[name].version_env] = value
            if name in apps and name not in state.fixed:
                state.fixed.append(name)  # the person wants this one: it stays
    newest = [n for n in apps if n not in state.fixed]
    for name in apps:
        title, version = SERVICES[name].title, env.get(SERVICES[name].version_env)
        if name in newest:
            c.say(f"{title}: {version}, danach die neueste Version (mit Sicherung und Rückweg)")
        else:
            c.say(f"{title}: bleibt auf {version} (feste Version). Neueste: arr update {name}")
    titles = [SERVICES[n].title for n in apps]
    c.warn(
        "Neue Versionen können Daten umbauen. Vorher sichern: arr backup <Ordner>."
        + (
            f" Die Hinweise zu den Versionen stehen im CHANGELOG von {' und '.join(titles)}."
            if titles
            else ""
        )
    )
    if not c.confirm("Jetzt alle Container aktualisieren?", default=False):
        c.say("Abgebrochen.")
        return 1
    with safeupdate.undisturbed(ctx.home):  # not in the middle of one from the button
        changed = install.write_all(ctx, state, env)
        install.check_compose(ctx)
        install.check_app_images(ctx, state, env)
        ctx.docker.compose("pull")
        ctx.docker.compose("up", "-d")
        install.wait_for_containers(ctx, state.services(), seconds=90)
    install.reload_proxy(ctx, state, changed)
    code = _update_safely(ctx, newest, {}, named=False) if newest else 0
    if not code:
        c.ok("Aktualisiert.")
    for text in firstrun.notes(state):
        c.warn(text)
    return code


def cmd_destroy(ctx: Context, a: argparse.Namespace) -> int:
    c = ctx.console
    names = _with_tunnel(ctx, a.services)
    if not names:
        gate.require_single(ctx.home.path, "alles zu entfernen")
    target = ", ".join(names) if names else "alle Container und das Netz von arr"
    c.warn(f"Das entfernt: {target}. Ordner mit Einstellungen und Medien bleiben.")
    if not c.confirm("Wirklich?", default=False):
        c.say("Abgebrochen.")
        return 1
    if names:
        ctx.docker.compose("stop", *names)
        ctx.docker.compose("rm", "--force", *names)
    else:
        ctx.docker.compose("down")
    c.ok("Entfernt. Neu starten: arr start")
    return 0


# --- vpn check ------------------------------------------------------------------------------


def cmd_check_vpn(ctx: Context, a: argparse.Namespace) -> int:
    """The old name of ``arr vpn check``."""
    return vpn.check(ctx, a)


# --- lists -----------------------------------------------------------------------------------


def _url_lines(state: State, ip: str, env: Optional[Dict[str, str]] = None) -> List[str]:
    lines = []
    for name in state.services():
        svc = SERVICES[name]
        if svc.published_port:
            lines.append(f"{svc.title:<15} http://{ip}:{svc.published_port}")
    offered = proxy.entries(state, env or {})
    if offered:
        scheme = "http" if proxy.tls_mode(env or {}) == "off" else "https"
        lines.append("")
        lines.append("Unter den Namen:")
        lines += [
            f"{entry.title:<15} {scheme}://{entry.host}"
            + ("   (noch nicht eingerichtet)" if entry.waiting else "")
            for entry in offered
        ]
    return lines


def cmd_urls(ctx: Context, a: argparse.Namespace) -> int:
    state, env = _load(ctx)
    for line in _url_lines(state, a.host or prepare.host_ip(), env):
        ctx.console.say(line)
    return 0


def cmd_services(ctx: Context, a: argparse.Namespace) -> int:
    installed = ctx.home.load_state().services() if ctx.home.installed() else []
    for name in SERVICE_ORDER:
        svc = SERVICES[name]
        mark = "✓" if name in installed else " "
        port = f":{svc.published_port}" if svc.published_port else ""
        ctx.console.say(f"[{mark}] {name:<15}{port:<7} {svc.description}")
    return 0


def cmd_packages(ctx: Context, a: argparse.Namespace) -> int:
    state = ctx.home.load_state() if ctx.home.installed() else State()
    for name, package in PACKAGES.items():
        mark = "✓" if name in state.packages else " "
        ctx.console.say(f"[{mark}] {name:<10} {package.description}")
    ctx.console.say("")
    ctx.console.say("Hinzufügen: arr add <Paket|Dienst>   Entfernen: arr remove <Paket|Dienst>")
    return 0


# --- add, remove, config ---------------------------------------------------------------------


def _classify(ctx: Context, name: str) -> str:
    if name in PACKAGES:
        return "package"
    if name in SERVICES:
        return "service"
    if name in ctx.home.custom_services():
        raise UserError(
            f"„{name}“ steht in compose.custom.yaml und gehört dir: `arr start {name}`, "
            "`arr stop`, `arr logs` gehen, entfernt wird er dort (arr custom edit)."
        )
    raise UserError(
        f"„{name}“ ist weder ein Paket noch ein Dienst. Pakete: {', '.join(PACKAGES)}. "
        f"Dienste: {', '.join(SERVICES)}. Eigene Dienste: arr custom."
    )


def cmd_add(ctx: Context, a: argparse.Namespace) -> int:
    c = ctx.console
    state, env = _load(ctx)
    before = state.services()
    tunnel_before = state.tunnelled()
    for name in a.names:
        if _classify(ctx, name) == "package":
            if name not in state.packages:
                state.packages.append(name)
            for svc in PACKAGES[name].services:
                if svc in state.services_off:
                    state.services_off.remove(svc)
        else:
            if name in state.services_off:
                state.services_off.remove(name)
            if name not in before and name not in state.services_on:
                state.services_on.append(name)
    state.packages = [p for p in PACKAGES if p in state.packages]
    problems = state.selection().problems()
    if problems:
        raise UserError(" ".join(problems))
    added = [n for n in state.services() if n not in before]
    if not added:
        c.say("Nichts Neues: das ist schon alles installiert. Läuft etwas nicht: `arr start`.")
        return 0
    c.say(f"Kommt dazu: {service_titles(added)}")
    if GLUETUN in added:  # a new VPN: what goes through it?
        install.pick_tunnel(ctx, state)
    if "mousehole" in added:
        # Mousehole must show MAM the same address as qBittorrent, so it goes into the tunnel too.
        state.tunnel_add(["mousehole"])
    if "flaresolverr" in added and state.vpn_enabled and "prowlarr" in state.services():
        # A Cloudflare cookie only works for the address it was won from: Prowlarr's. So
        # FlareSolverr goes where Prowlarr is, in the tunnel or outside.
        if "prowlarr" in state.tunnelled():
            state.tunnel_add(["flaresolverr"])
        else:
            state.tunnel_remove(["flaresolverr"])
    owners = state.can_take_server(added)
    if owners:
        c.warn(f"{service_titles(owners)}: {dockercli.OWNS}.")
    if NEWT in added:
        state.newt_services = []
        newt.choose_services(c, state)
        if state.proxy == proxy.NONE:
            state.proxy_newt = True
            c.say("Der Proxy ist damit Newt: nur ihm glauben die Apps, wer der Besucher ist.")
    else:
        offered_newt = newt.offer_new(state, added)
        if offered_newt:
            c.say(f"Newt kann auch erreichen: {service_titles(offered_newt)}")
    if CADDY in added:
        busy = _ports_in_use([80, 443])
        if busy:
            raise UserError(
                f"Caddy braucht die Ports 80 und 443, belegt sind schon: "
                f"{', '.join(map(str, busy))}. Läuft hier schon ein Proxy? Dann "
                "`arr proxy set --mode external`."
            )
        proxy.ask_proxy(ctx, state, env, mode=proxy.CADDY_MODE)
    else:
        offered = proxy.offer_new(state, added)
        if offered:
            c.say(f"Wird auch unter eigenem Namen angeboten: {service_titles(offered)}")
    install.pick_versions(ctx, state, env)
    env = prepare.refresh_env(state, ctx.home, env)
    if state.vpn_enabled and prepare.vpn_missing(state, env):
        install.ask_vpn(ctx, state, env, "", "")
    install.ask_settings(ctx, state, env)
    changed = install.write_all(ctx, state, env)
    install.ensure_folders(ctx, state, env)
    install.check_compose(ctx)
    install.check_app_images(ctx, state, env, added)
    ctx.docker.compose("pull", *added)
    install.apply_tunnel(ctx, tunnel_before, state)
    install.reload_proxy(ctx, state, changed and CADDY not in added)
    _shut_doors(ctx, state, env, added)
    in_tunnel = [n for n in added if n in state.tunnelled()]
    if in_tunnel:
        c.say(f"Läuft im VPN: {service_titles(in_tunnel)} (erreichbar als gluetun:<Port>)")
    c.ok(
        "Eingerichtet und gestartet. `arr connect` verbindet die Dienste miteinander"
        + (
            " und richtet eine Anmeldung ein, wo noch keine ist."
            if set(added) & {*logins.SERVICES_WITH_LOGIN, *firstrun.PROBES}
            else "."
        )
    )
    if set(state.tunnelled()) - set(tunnel_before) - set(added):
        c.say(install.NEW_ADDRESSES)
    waiting = firstrun.notes(state) if set(added) & set(state.proxy_waiting) else []
    for note in waiting + notes_4k(added) + notes_extras(state, prepare.host_ip(), added):
        c.say(f"  - {note}")
    if not state.gpu and any(SERVICES[n].gpu for n in added):
        kind = gpu.best(gpu.detect())
        if kind and not gpu.problem(kind):
            c.say(f"  - Grafikkarte gefunden ({gpu.TITLES[kind]}): arr gpu on rechnet damit um.")
    return 0


def cmd_remove(ctx: Context, a: argparse.Namespace) -> int:
    c = ctx.console
    state, env = _load(ctx)
    before = state.services()
    tunnel_before = state.tunnelled()
    for name in a.names:
        if _classify(ctx, name) == "package":
            if name in state.packages:
                state.packages.remove(name)
        else:
            if name in state.services_on:
                state.services_on.remove(name)
            if name in before and name not in state.services_off:
                state.services_off.append(name)
    problems = state.selection().problems()
    if problems:
        left_over = [
            p
            for p in state.packages
            if PACKAGES[p].needs_one_of
            and not any(n in state.packages for n in PACKAGES[p].needs_one_of)
        ]
        hint = (
            f" Zusammen entfernen: arr remove {' '.join(a.names + left_over)}" if left_over else ""
        )
        raise UserError(" ".join(problems) + hint)
    gone = [n for n in before if n not in state.services()]
    if not gone:
        c.say("Nichts zu entfernen (die Dienste gehören noch zu anderen Paketen).")
        return 0
    if not state.services():
        raise UserError(
            "Damit bliebe kein Dienst übrig. Alle Container entfernen: `arr destroy` "
            "(Einstellungen und Medien bleiben). Etwas anderes an seiner Stelle: erst "
            "`arr add …`, dann `arr remove …`."
        )
    install.check_own_services(ctx, gone)
    c.warn(f"Wird entfernt: {service_titles(gone)}. Ihre Einstellungen in config/ bleiben liegen.")
    leaving = install.leaving_torrents(tunnel_before, state)
    if leaving:
        c.warn(install.real_address_warning(leaving))
    if not c.confirm("Wirklich ohne VPN?" if leaving else "Weiter?", default=False):
        c.say("Abgebrochen.")
        return 1
    if GLUETUN in gone:
        state.vpn_all = False  # "everything in the VPN" does not come back by itself with a new one
    # What Newt may reach is a decision about these services: it does not come back with them.
    state.newt_services = [n for n in state.newt_services if n not in gone]
    if NEWT in gone:
        state.newt_services = []
        state.proxy_newt = False
    install.take_down(ctx, tunnel_before, gone)
    changed = install.write_all(ctx, state, env)
    install.apply_tunnel(ctx, tunnel_before, state, remove_orphans=True)
    install.reload_proxy(ctx, state, changed)
    if BACKREST in gone:
        backrest.Systemd().switch_off()
        c.say(f"Die Sicherungen in {env.get('BACKUP_ROOT')} bleiben, ihr Schlüssel auch.")
    c.ok("Entfernt.")
    if set(tunnel_before) - set(state.tunnelled()) - set(gone):
        c.say(install.NEW_ADDRESSES)
    return 0


CONFIG_ACTIONS = ["show", "list", "get", "set", "unset", "regenerate", "apply"]
KEY_NAME = re.compile(r"^[A-Z][A-Z0-9_]*$")


def _check_value(key: str, value: str) -> None:
    """Values that would break the compose file or an app are refused here, not at the start."""
    if key in ("PUID", "PGID") and not value.isdigit():
        raise UserError(f"{key} ist eine Zahl (Benutzer- oder Gruppen-ID).")
    if key == "VPN_PORT_FORWARDING" and value not in ("on", "off"):
        raise UserError("VPN_PORT_FORWARDING ist on oder off.")
    if key == "ARR_DOMAIN":
        proxy.normalize_host(value)
    if key == "ARR_PROXY_TLS" and value not in proxy.TLS_MODES:
        raise UserError(f"ARR_PROXY_TLS ist {', '.join(proxy.TLS_MODES)}.")
    if key == "ARR_PROXY_EMAIL":
        proxy.check_email(value)
    if key in ("AUDIOARR_VERSION", "FILMARR_VERSION") and not VERSION_PATTERN.match(value):
        raise UserError(f"„{value}“ ist keine Version wie 1.2.3.")
    if key in ("ARR_SUBNET", "ARR_NEWT_SUBNET", "ARR_SOCKET_SUBNET"):
        proxy.check_subnet(value, key)
    if key == "ARR_NOTIFY_URL":
        notify.check(value)
    if key in ("ARR_PROXY_TRUSTED", "ARR_CADDY_IP", "ARR_NEWT_IP"):
        raise UserError(f"{key} rechnet arr selbst aus. Wer der Proxy ist: arr proxy set")
    if key in ("ARR_SOCKET_IP", "ARR_SOCKET_GATEWAY"):
        raise UserError(f"{key} rechnet arr selbst aus (aus ARR_SOCKET_SUBNET).")


def _secret_value(ctx: Context, key: str, question: str = "", one_line: bool = False) -> str:
    """A secret from the terminal (no echo) or from standard input, never from the command
    line: that would show it in the process list and the shell history."""
    c = ctx.console
    if c.interactive:
        return c.ask(f"{question or f'Wert für {key}'} (wird nicht angezeigt)", secret=True)
    if sys.stdin.isatty():
        raise UserError(f"{key} ist ein Geheimnis und braucht ein Terminal oder `echo … | arr …`.")
    return (sys.stdin.readline() if one_line else sys.stdin.read()).strip()


def _config_set(ctx: Context, env: Dict[str, str], a: argparse.Namespace) -> None:
    key = a.key or ""
    if not KEY_NAME.match(key):
        raise UserError("Welcher Wert? `arr config set NAME [WERT]`, der Name in Großbuchstaben.")
    if is_secret(key):
        if a.value not in (None, "-"):
            raise UserError(
                f"{key} ist ein Geheimnis: nicht auf die Befehlszeile (sie stünde in der "
                f"Prozessliste und im Verlauf der Shell). `arr config set {key}` fragt ohne "
                f"Echo, oder `echo … | arr config set {key} -`."
            )
        value = _secret_value(ctx, key)
        if not value:
            raise UserError("Leere Geheimnisse setzt arr nicht. Entfernen: arr config unset NAME")
    elif a.value == "-":
        value = sys.stdin.read().strip()
    elif a.value is None:
        raise UserError(f"Welcher Wert? `arr config set {key} WERT`.")
    else:
        value = a.value
    _check_value(key, value)
    if key in ("PUID", "PGID", "MEDIA_ROOT"):
        gate.require_single(ctx.home.path, f"ein anderer Wert für {key}")
    value = install.check_known_setting(key, value)
    for name in updatable(list(SERVICES)):
        if key == SERVICES[name].version_env:
            safeupdate.hold(ctx.home, name, True)
    if key == "ARR_DOMAIN":
        value = proxy.normalize_host(value)  # a pasted address becomes the name
    if key == "ARR_PROXY_IP":
        value = proxy.normalize_addresses(value, prepare.own_addresses())
    if env.get(key) == value:
        ctx.console.say(f"{key} hat diesen Wert schon.")
        return
    env[key] = value
    if key == "VPN_PORT_FORWARDING":
        install.sync_port_forwarding(ctx.home.load_state(), env)
    ctx.home.save_env(env)
    ctx.console.ok(f"{key} gesetzt. Übernehmen: arr config apply")
    if key in ("PUID", "PGID"):
        media = shlex.quote(env.get("MEDIA_ROOT", ""))
        ctx.console.say(
            "Die Einstellungen der Dienste gehen dabei mit. Was schon im Medienordner liegt, "
            "behält seinen Besitzer. Damit die Dienste es weiter ändern können, vorher: "
            f"sudo chown -R {env.get('PUID')}:{env.get('PGID')} {media}"
        )


def _config_list(ctx: Context, env: Dict[str, str], show_secrets: bool) -> None:
    ordered = [k for _heading, keys in ENV_SECTIONS for k in keys if k in env]
    ordered += [k for k in env if k not in ordered]
    for key in ordered:
        value = env[key]
        if is_secret(key) and not show_secrets:
            value = "<gesetzt>" if value else "<leer>"
        ctx.console.say(f"{key}={value}")


def cmd_config(ctx: Context, a: argparse.Namespace) -> int:
    c = ctx.console
    state, env = _load(ctx)
    if a.action == "show":
        c.say(f"Ordner:      {ctx.home.path}")
        c.say(f"Pakete:      {', '.join(state.packages) or '-'}")
        c.say(f"Dienste:     {', '.join(state.services())}")
        custom = ctx.home.custom_services()
        if custom:
            c.say(f"Eigene:      {', '.join(custom)}")
        c.say(f"Medien:      {env.get('MEDIA_ROOT')}")
        c.say(f"Benutzer:    {env.get('PUID')}:{env.get('PGID')}  Zeitzone: {env.get('TZ')}")
        if state.vpn_enabled:
            c.say(
                f"VPN:         {env.get('VPN_SERVICE_PROVIDER')} ({state.vpn_type}), "
                f"im Tunnel: {install.tunnel_words(state)}"
            )
        if env.get("ARR_DOMAIN"):
            offered = ", angeboten: " + ", ".join(state.exposed()) if state.exposed() else ""
            mode = proxy.title(state, env)
            c.say(f"Domain:      {env['ARR_DOMAIN']}  (Proxy: {mode}{offered})")
        elif state.proxy != proxy.NONE:
            c.say(f"Proxy:       {proxy.title(state, env)}")
        c.dim(
            "Alle Werte: arr config list. Ändern: arr config set NAME WERT, dann: arr config apply"
        )
        return 0
    if a.action == "list":
        _config_list(ctx, env, a.show_secrets)
        return 0
    if a.action == "get":
        if not a.key or a.key not in env:
            raise UserError(f"{a.key or 'Dieser Name'} steht nicht in .env (arr config list).")
        c.say(env[a.key])
        return 0
    if a.action == "set":
        _config_set(ctx, env, a)
        return 0
    if a.action == "unset":
        if not a.key or a.key not in env:
            raise UserError(f"{a.key or 'Dieser Name'} steht nicht in .env (arr config list).")
        if a.key in prepare.NEEDED:
            raise UserError(f"Ohne {a.key} geht es nicht. Ändern: arr config set {a.key} WERT")
        del env[a.key]
        ctx.home.save_env(env)
        for name in updatable(list(SERVICES)):
            if a.key == SERVICES[name].version_env:
                safeupdate.hold(ctx.home, name, False)
        c.ok(f"{a.key} entfernt. Übernehmen: arr config apply")
        return 0
    # regenerate, apply: write the files again from arr.json and .env; apply also restarts
    install.check_vpn(state, env)
    env = prepare.refresh_env(state, ctx.home, env)
    install.check_settings(state, env)
    changed = install.write_all(ctx, state, env)
    install.ensure_folders(ctx, state, env)
    install.check_compose(ctx)
    c.ok("compose.yaml neu geschrieben und geprüft.")
    if a.action == "apply":
        ctx.docker.compose("up", "-d")
        install.reload_proxy(ctx, state, changed)
        c.ok("Übernommen: geänderte Container wurden neu erstellt.")
    return 0


# --- connect ---------------------------------------------------------------------------------


def _connect_defaults() -> Dict[str, object]:
    return {
        "config_root": None, "address": None, "host_ip": None, "audioarr_url": None,
        "filmarr_url": None, "audioarr_key": None, "filmarr_key": None,
        "qbittorrent_user": None, "qbittorrent_password": None, "abs_token": None,
        "abs_url": None, "url": [], "dir": [], "only": None, "force": False,
        "dry_run": False, "rotate_keys": False, "services": [], "into": [], "list": False,
    }  # fmt: skip


def _pairs(values: Optional[List[str]], what: str) -> Dict[str, str]:
    out: Dict[str, str] = {}
    for item in values or []:
        name, _, value = item.partition("=")
        if not value or name not in SERVICES:
            raise UserError(f"{what}: „{item}“ ist nicht von der Form dienst=wert.")
        out[name] = value
    return out


def cmd_connect(ctx: Context, a: argparse.Namespace) -> int:
    if ctx.home.installed():
        if not (a.list or a.dry_run):
            gate.require_open(ctx.home.path)
        state, env = ctx.home.load_state(), ctx.home.env()
        return _connect_managed(ctx, state, env, a)
    if not a.config_root:
        raise UserError(
            "arr ist hier nicht eingerichtet. Für ein vorhandenes System (zum Beispiel YAMS) "
            "den Ordner mit den Konfigurationen der Dienste nennen: "
            "arr connect --config-root /opt/yams/config"
        )
    return _connect_adopt(ctx, a)


def _service_names(names: Optional[List[str]], what: str) -> List[str]:
    out: List[str] = []
    for name in names or []:
        name = name.strip().lower()
        if name not in SERVICES:
            raise UserError(
                f"{what}: einen Dienst „{name}“ gibt es nicht. Dienste: {', '.join(SERVICES)}"
            )
        if name not in out:
            out.append(name)
    return out


CONNECT_SECRETS = {
    "audioarr_key": "API-Key von AudioARR",
    "filmarr_key": "API-Key von Filmarr",
    "qbittorrent_password": "Passwort von qBittorrent",
    "abs_token": "API-Schlüssel von Audiobookshelf",
}
"""The options of ``arr connect`` that name a secret. ``ARR_ABS_TOKEN`` and so on in the
environment do the same without a question."""


def _connect_secret(ctx: Context, a: argparse.Namespace, name: str) -> str:
    """``--abs-token`` says which secret comes, not the secret itself: on the command line
    everybody on the server could read it."""
    option, variable = f"--{name.replace('_', '-')}", f"ARR_{name.upper()}"
    given = getattr(a, name)
    if given is None:
        return os.environ.get(variable, "")
    if given != "-":
        raise UserError(
            f"{option}: das Geheimnis nicht auf die Befehlszeile (es stünde in der Prozessliste "
            f"und im Verlauf der Shell). `arr connect {option}` fragt ohne Echo danach, ein "
            f"Skript übergibt es als {variable} in der Umgebung."
        )
    value = _secret_value(ctx, option, CONNECT_SECRETS[name], one_line=True)
    if not value:
        raise UserError(f"{option}: ohne Eingabe ändert arr nichts.")
    return value


def _options(ctx: Context, a: argparse.Namespace, base: wire.Options) -> wire.Options:
    base.abs_url = a.abs_url or ""
    base.urls = _pairs(a.url, "--url")
    base.dirs = {k: Path(v) for k, v in _pairs(a.dir, "--dir").items()}
    base.force, base.rotate_keys = a.force, a.rotate_keys
    base.dry_run = a.dry_run or a.list  # --list only looks
    base.names = _service_names(a.services, "Dienst")
    base.into = _service_names(a.into, "--in")
    if a.audioarr_url:
        base.audioarr_url = a.audioarr_url
    if a.filmarr_url:
        base.filmarr_url = a.filmarr_url
    if a.address:
        base.address_mode = a.address
    base.host_ip = a.host_ip or base.host_ip or prepare.host_ip()
    given = {name: _connect_secret(ctx, a, name) for name in CONNECT_SECRETS}
    base.keys = {"audioarr": given["audioarr_key"], "filmarr": given["filmarr_key"]}
    base.qbittorrent_user = a.qbittorrent_user or os.environ.get("ARR_QBITTORRENT_USER", "")
    base.qbittorrent_password, base.abs_token = given["qbittorrent_password"], given["abs_token"]
    return base


NOTHING_TO_CONNECT = (
    "Hier gibt es nichts zu verbinden: dazu braucht es zwei Dienste, die zusammengehören "
    "(zum Beispiel Radarr und Prowlarr). `arr connect --list` zeigt, was möglich ist."
)


def _gateway(subnet: str) -> str:
    """The first address of arr's Docker network, where Docker puts the server."""
    try:
        return str(next(ipaddress.ip_network(subnet, strict=False).hosts()))
    except (ValueError, StopIteration):
        return ""


def _managed_setup(
    ctx: Context, state: State, env: Dict[str, str], a: argparse.Namespace, save: bool = True
) -> Tuple[wire.Options, wire.SecretStore]:
    """The options for an installation by arr, and the file it keeps its own secrets in (with
    ``save=False`` nothing is written to it: the screen only looks)."""
    store = wire.SecretStore(ctx.home.secrets, ctx.home.save_secrets if save else lambda _d: None)
    config_root = Path(a.config_root or env.get("CONFIG_ROOT") or ctx.home.path / "config")
    options = _options(
        ctx,
        a,
        wire.Options(
            config_root=config_root,
            installed=state.services(),
            tunnelled=state.tunnelled(),
            logins=True,
        ),
    )
    for app in ("audioarr", "filmarr"):  # how the other app reaches it
        if app in state.tunnelled():
            setattr(options, f"{app}_inner", f"http://{GLUETUN}:{SERVICES[app].port}")
    options.gateway = _gateway(env.get("ARR_SUBNET", ""))
    options.tdarr_api_key = env.get("TDARR_API_KEY", "")
    if state.gpu:  # Jellyfin's container has the card: it may be switched on in there
        options.gpu = state.gpu
        options.gpu_device = "" if state.gpu == "nvidia" else gpu.device(state.gpu)
        options.vainfo = lambda device: hwaccel.ask_card(ctx.docker, state.gpu, device)
    scheme = "http" if proxy.tls_mode(env) == "off" else "https"
    options.browser = {e.name: f"{scheme}://{e.host}" for e in proxy.entries(state, env)}
    options.abs_token = options.abs_token or store.get("audiobookshelf").get("api_key", "")
    saved_qb = store.get("qbittorrent")
    if not options.qbittorrent_password and saved_qb:
        options.qbittorrent_user = saved_qb.get("user", "")
        options.qbittorrent_password = saved_qb.get("password", "")
    return options, store


def _connect(
    ctx: Context, state: State, env: Dict[str, str], a: argparse.Namespace
) -> Tuple[wire.Options, Optional[wire.Report]]:
    """Everything that ``arr connect`` does in an installation by arr. No report: there is nothing
    to do for this choice."""
    options, store = _managed_setup(ctx, state, env, a)
    names = links.involved(options)
    if not names:
        return options, None
    if "qbittorrent" in names and not options.qbittorrent_password and not options.dry_run:
        _bootstrap_qbittorrent(ctx, state, options, store)
    if "sabnzbd" in names and not options.dry_run:
        _prepare_sabnzbd(ctx, state, options)
    report = wire.run(options, store, ctx.docker.logs, _wanted_apps(state.services(), a))
    _restart_readers(ctx, report)
    return options, report


def _restart_readers(ctx: Context, report: wire.Report) -> None:
    """Some read only when they start what arr has just written into their files."""
    changed = {line.link[1] for line in report.lines if line.link and line.state == "done"}
    names = [name for name in links.READ_AT_START if name in changed]
    try:
        names = [name for name in names if name in ctx.docker.running_services()]
        if names:
            ctx.docker.compose("restart", *names)
    except UserError:
        ctx.console.warn(f"{service_titles(names)} neu starten: arr restart {' '.join(names)}")


def _connect_managed(ctx: Context, state: State, env: Dict[str, str], a: argparse.Namespace) -> int:
    options, report = _connect(ctx, state, env, a)
    code = 0
    if report is None:
        ctx.console.say(NOTHING_TO_CONNECT if not options.filtered else NOTHING_CHOSEN)
    else:
        code = _finish(ctx, options, report, a)
    if not options.dry_run:
        install.open_names(ctx, state, env)
    return code


def connection_screen(ctx: Context, marks: Dict[str, str]) -> List[Tuple[str, str]]:
    """What the screen shows for ``arr connect --list``: ``(line, style)`` pairs. It only looks
    (nothing is entered, nothing saved), and it may take a while: services are asked."""
    state, env = ctx.home.load_state(), ctx.home.env()
    a = argparse.Namespace(**{**_connect_defaults(), "list": True})
    options, store = _managed_setup(ctx, state, env, a, save=False)
    report = wire.run(options, store, ctx.docker.logs, _wanted_apps(state.services(), a))
    rows = overview.address_rows(options, _found(options))
    pangolin = [f"{t.title:<16} {t.url}" for t in newt.targets(state)] if state.newt else None
    return overview.screen_lines(report, rows, pangolin, marks, overview.address_notes(options))


NOTHING_CHOSEN = (
    "Zu dieser Auswahl gibt es keine Verbindung. `arr connect --list` zeigt alle, die es gibt "
    "(`arr connect radarr`: alles, was Radarr betrifft; `arr connect qbittorrent radarr`: nur "
    "diese zwei; `arr connect qbittorrent --in radarr`: qBittorrent nur in Radarr)."
)


def _finish(ctx: Context, options: wire.Options, report: wire.Report, a: argparse.Namespace) -> int:
    """Print the result: the lines of the run, or with ``--list`` the table and the addresses."""
    if not a.list:
        return _report(ctx, report)
    c = ctx.console
    c.head("Verbindungen")
    for line in overview.table(report):
        c.say(line)
    c.say("")
    c.dim(overview.LEGEND)
    for line in report.lines:
        if line.level in ("warn", "fail") and not line.link:
            c.warn(line.text)
    c.head("Adressen, wenn du etwas von Hand eintragen willst")
    for line in overview.address_table(overview.address_rows(options, _found(options))):
        c.say(line)
    for note in overview.address_notes(options):
        c.dim(note)
    return 1 if report.failed else 0


def _found(options: wire.Options) -> Dict[str, Any]:
    names = [n for n in options.installed if n not in ("audioarr", "filmarr")]
    return discover(options.config_root, names, options.dirs)


def _connect_adopt(ctx: Context, a: argparse.Namespace) -> int:
    root = Path(a.config_root)
    if not root.is_dir():
        raise UserError(f"{root} ist kein Ordner.")
    names = [n for n in wire_service_names() if (root / n).is_dir() or n in _pairs(a.dir, "--dir")]
    options = _options(
        ctx,
        a,
        wire.Options(config_root=root, installed=names + ["audioarr", "filmarr"],
                     address_mode="host"),
    )  # fmt: skip
    store = wire.SecretStore(ctx.home.secrets, _save_adopt_secrets(ctx))
    if "qbittorrent" in names and not options.qbittorrent_password and not a.list:
        user = ctx.console.ask("qBittorrent-Benutzer (leer: überspringen)")
        if user:
            options.qbittorrent_user = user
            options.qbittorrent_password = ctx.console.ask("qBittorrent-Passwort", secret=True)
    if not a.list:
        ctx.console.say(
            f"Gefunden in {root}: {', '.join(names) or 'nichts'}. Adressen für die Apps: "
            f"http://{options.host_ip}:<Port>"
        )
    report = wire.run(options, store, ctx.docker.logs, _wanted_apps(names, a, True))
    return _finish(ctx, options, report, a)


def wire_service_names() -> List[str]:
    from arrcli.connect.keys import READERS

    return ["qbittorrent", "audiobookshelf", *READERS]


def _save_adopt_secrets(ctx: Context):
    def save(data: Dict[str, object]) -> None:
        try:
            ctx.home.path.mkdir(parents=True, exist_ok=True)
            ctx.home.save_secrets(data)
        except OSError as error:
            raise UserError(
                f"arr kann {ctx.home.secrets_file} nicht schreiben ({error}). Mit --home einen "
                "Ordner nennen, in den es schreiben darf."
            ) from None

    return save


def _wanted_apps(services: List[str], a: argparse.Namespace, adopt: bool = False) -> List[str]:
    apps = [n for n in ("audioarr", "filmarr") if adopt or n in services]
    return [a.only] if a.only else apps


def _own_address(options: wire.Options, name: str) -> str:
    """How arr itself reaches a service of its own installation: the port on this server."""
    apps = {"audioarr": options.audioarr_url, "filmarr": options.filmarr_url}
    if name in apps:
        return apps[name]
    return options.reach.get(name, f"http://127.0.0.1:{SERVICES[name].published_port}")


def _bootstrap_qbittorrent(
    ctx: Context, state: State, options: wire.Options, store: wire.SecretStore
) -> None:
    import secrets as token_source

    c = ctx.console
    user, password = "arr", token_source.token_urlsafe(18)
    problem = qbittorrent_bootstrap(
        _own_address(options, "qbittorrent"), ctx.docker.logs("qbittorrent"), user, password,
        "/data/downloads/torrents",
    )  # fmt: skip
    if problem:
        c.warn(f"qBittorrent: {problem}.")
        return
    store.put("qbittorrent", user=user, password=password)
    options.qbittorrent_user, options.qbittorrent_password = user, password
    c.ok("qBittorrent: Zugang „arr“ eingerichtet, Download-Ordner /data/downloads/torrents.")


def _prepare_sabnzbd(ctx: Context, state: State, options: wire.Options) -> None:
    """SABnzbd must know the names the other containers call it by, and download into the media
    folder: by itself it uses its config folder, which Radarr, Sonarr and AudioARR do not see."""
    c = ctx.console
    found = discover(options.config_root, ["sabnzbd"], options.dirs).get("sabnzbd")
    if not found or not found.ok:
        return
    url = _own_address(options, "sabnzbd")
    names = ["sabnzbd", GLUETUN] if "sabnzbd" in state.tunnelled() else ["sabnzbd"]
    refused = sabnzbd_allow_hosts(url, found.api_key, names)
    if refused:
        c.warn(
            f"SABnzbd: Hostnamen nicht freigegeben ({refused}). In SABnzbd unter Config → "
            "Special → host_whitelist „sabnzbd“ eintragen."
        )
    changed, problem = sabnzbd_folders(url, found.api_key, SAB_INCOMPLETE, SAB_COMPLETE)
    if changed:
        c.ok(f"SABnzbd: Download-Ordner {SAB_INCOMPLETE} und {SAB_COMPLETE} eingestellt.")
    if problem and problem != refused:
        c.warn(f"SABnzbd: {problem}.")


_SYMBOLS = {"ok": "ok", "skip": "warn", "warn": "warn", "fail": "fail"}


def _report(ctx: Context, report: wire.Report) -> int:
    c = ctx.console
    for line in report.lines:
        if line.level == "ok":
            c.ok(line.text)
        elif line.level == "fail":
            c.fail(line.text)
        elif line.level == "warn":
            c.warn(line.text)
        else:
            c.dim(f"- {line.text}")
    return 1 if report.failed else 0


ENV_PASSWORDS = {
    "mousehole": "MOUSEHOLE_AUTH_PASSWORD",
    "recyclarr": "RECYCLARR_PASSWORD",
    "tdarr": "TDARR_PASSWORD",
}
"""Services that get the password of their web page from ``.env``."""
ENV_USERS = {"recyclarr": "arr", "tdarr": "admin"}


def cmd_credentials(ctx: Context, a: argparse.Namespace) -> int:
    # Without the accounts that are not finished: ``arr connect`` goes on with those.
    secrets = {n: values for n, values in ctx.home.secrets().items() if not values.get("pending")}
    env = ctx.home.env()
    in_env = [*ENV_PASSWORDS.values(), "VPN_PROXY_PASSWORD"]
    if not secrets and not any(env.get(name) for name in in_env):
        ctx.console.say("arr hat keine Zugänge angelegt.")
        return 0
    for name, values in secrets.items():
        user = values.get("admin_user") or values.get("user")
        password = values.get("admin_password") or values.get("password")
        if user and password:
            ctx.console.say(f"{name}: Benutzer {user}  Passwort {password}")
        if a.show_keys and values.get("api_key"):
            ctx.console.say(f"{name}: API-Key {values['api_key']}")
        if name == BACKREST and values.get("key"):
            ctx.console.say(
                f"{name}: Schlüssel der Sicherungen {values['key']}  (auch woanders aufheben: ohne "
                "ihn liest sie niemand)"
            )
    for name, key in ENV_PASSWORDS.items():
        if env.get(key):
            user = f"Benutzer {ENV_USERS[name]}  " if name in ENV_USERS else ""
            ctx.console.say(f"{name}: {user}Passwort {env[key]}  (steht in .env)")
    if a.show_keys and env.get("TDARR_API_KEY"):
        ctx.console.say(f"tdarr: API-Key {env['TDARR_API_KEY']}")
    if env.get("VPN_PROXY_PASSWORD") and GLUETUN in ctx.home.load_state().services():
        address = f"http://arr:{env['VPN_PROXY_PASSWORD']}@{GLUETUN}:8888"
        ctx.console.say(f"{GLUETUN}: HTTP-Proxy {address}  (für MyAnonamouse in AudioARR)")
    return 0


# --- arr itself ------------------------------------------------------------------------------


def github_token_env() -> Dict[str, str]:
    """Only for a private copy of arr (``arr`` itself is public and needs no token): the
    environment for git so that it logs in to github.com with ``ARR_GITHUB_TOKEN`` (or
    ``GITHUB_TOKEN``) without the token ever being on a command line or in ``.git/config``.
    Settings that git already gets this way (``GIT_CONFIG_COUNT``) are kept."""
    token = os.environ.get("ARR_GITHUB_TOKEN") or os.environ.get("GITHUB_TOKEN")
    if not token:
        return {}
    try:
        index = int(os.environ.get("GIT_CONFIG_COUNT", "0"))
    except ValueError:
        index = 0
    basic = base64.b64encode(f"x-access-token:{token}".encode()).decode()
    return {
        "GIT_CONFIG_COUNT": str(index + 1),
        f"GIT_CONFIG_KEY_{index}": "http.https://github.com/.extraheader",
        f"GIT_CONFIG_VALUE_{index}": f"Authorization: Basic {basic}",
    }


def cmd_self_update(ctx: Context, a: argparse.Namespace) -> int:
    root = Path(__file__).resolve().parents[2]
    if not (root / ".git").exists():
        raise UserError(f"{root} ist kein Git-Ordner. arr wurde nicht mit install.sh eingerichtet.")
    result = subprocess.run(
        ["git", "-C", str(root), "pull", "--ff-only"],
        check=False,
        env={**os.environ, **github_token_env()},
    )
    if result.returncode != 0:
        raise UserError(
            "`git pull` ist fehlgeschlagen (lokale Änderungen oder kein Netz; die Meldung von "
            "git steht darüber). Nur eine eigene private Kopie von arr braucht GITHUB_TOKEN."
        )
    ctx.console.ok("arr ist aktuell. Die Versionen der Dienste ändert das nicht (arr update).")
    if gate.paired(ctx.home.path):
        from arrcli import pairservice  # it uses this file

        pairservice.new_code()
        ctx.console.say("Zwei Server brauchen dasselbe arr: `arr self-update` auch auf dem andern.")
    return 0


def cmd_version(ctx: Context, a: argparse.Namespace) -> int:
    ctx.console.say(f"arr {__version__}")
    return 0
