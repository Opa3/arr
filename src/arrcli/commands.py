"""The commands of ``arr``. Each takes the context and the parsed arguments."""

from __future__ import annotations

import argparse
import os
import re
import socket
import subprocess
import tarfile
import time
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional

from arrcli import __version__, install, prepare
from arrcli.catalog import GLUETUN, PACKAGES, SERVICE_ORDER, SERVICES, service_titles
from arrcli.config import State
from arrcli.connect import wire
from arrcli.connect.managed import qbittorrent_bootstrap, sabnzbd_allow_hosts
from arrcli.context import Context
from arrcli.docker import Docker
from arrcli.ui import UserError

IP_ENDPOINTS = ["https://ipinfo.io/ip", "https://api.ipify.org", "https://checkip.amazonaws.com"]
VERSION_PATTERN = re.compile(r"^\d+\.\d+\.\d+(?:-[0-9A-Za-z.]+)?$")


def _load(ctx: Context):
    ctx.home.require_installed()
    return ctx.home.load_state(), ctx.home.env()


def _published_ports(state: State) -> List[int]:
    ports: List[int] = []
    for name in state.services():
        svc = SERVICES[name]
        if name in state.tunnelled() or name in (GLUETUN, "searxng"):
            continue
        if svc.port:
            ports.append(svc.published_port)
        ports += [int(p.split(":")[0]) for p in svc.extra_ports if "/udp" not in p]
    for name in state.tunnelled():
        svc = SERVICES[name]
        ports.append(svc.published_port)
        ports += [int(p.split(":")[0]) for p in svc.extra_ports if "/udp" not in p]
    return ports


def _ports_in_use(ports: List[int]) -> List[int]:
    busy: List[int] = []
    for port in ports:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            try:
                sock.bind(("0.0.0.0", port))
            except OSError:
                busy.append(port)
    return busy


# --- install ---------------------------------------------------------------------------------


def cmd_install(ctx: Context, a: argparse.Namespace) -> int:
    c, home = ctx.console, ctx.home
    problems = Docker.problems()
    if problems:
        for problem in problems:
            c.fail(problem)
        raise UserError("Docker ist nicht bereit (siehe oben).")
    if home.installed():
        raise UserError(
            f"arr ist in {home.path} schon eingerichtet. Pakete ändern: `arr add` und "
            "`arr remove`; Dateien neu schreiben: `arr config regenerate`."
        )

    c.head("arr einrichten")
    packages = install.pick_packages(ctx, a.packages)
    state = State(packages=packages)
    if a.vpn and "vpn" not in state.packages:
        state.packages.append("vpn")
    for name in a.without or []:
        if name not in SERVICES:
            raise UserError(f"Einen Dienst „{name}“ gibt es nicht. Dienste: {', '.join(SERVICES)}")
        state.services_off.append(name)
    if (
        c.interactive  # with --yes or without a terminal the VPN needs --vpn: it needs secrets
        and "qbittorrent" in state.services()
        and "vpn" not in state.packages
        and c.confirm("qBittorrent und Prowlarr durch ein VPN (gluetun) schicken?", default=False)
    ):
        state.packages.append("vpn")
    state.packages = [p for p in PACKAGES if p in state.packages]
    if a.vpn_type:
        state.vpn_type = a.vpn_type
    problems = state.selection().problems()
    if problems:
        raise UserError(" ".join(problems))

    media = a.media_dir or c.ask(
        "Medienordner (Filme, Serien, Hörbücher und Downloads liegen darin)", "/srv/media"
    )
    username, puid, pgid = prepare.detect_owner(a.user or "")
    if a.puid is not None:
        puid = a.puid
    if a.pgid is not None:
        pgid = a.pgid
    owner = f"{username} ({puid}:{pgid})" if username else f"der Benutzer-ID {puid}:{pgid}"
    c.say(f"Die Dateien gehören {owner}. Ändern mit --user NAME.")
    tz = a.tz or prepare.detect_timezone()

    env = prepare.default_env(state, home, home.env(), str(Path(media).resolve()), puid, pgid, tz)
    if state.vpn_enabled:
        install.ask_vpn(ctx, state, env, a.vpn_provider or "", a.vpn_type or "")
    install.write_all(ctx, state, env)
    install.ensure_folders(ctx, state, env)
    install.check_compose(ctx)
    c.ok(f"Dateien geschrieben: {home.compose_file}, {home.env_file}, {home.state_file}")
    c.say(f"Installiert werden: {service_titles(state.services())}.")

    if a.no_start:
        c.say("Gestartet wird nicht (--no-start). Danach: arr start")
        return 0

    busy = _ports_in_use(_published_ports(state))
    if busy:
        raise UserError(
            f"Diese Ports sind schon belegt: {', '.join(map(str, busy))}. Läuft noch YAMS oder "
            "ein anderer Dienst? Erst stoppen, dann `arr start`."
        )
    install.login_for_private_images(ctx, state, env)
    c.head("Images laden und starten")
    ctx.docker.compose("pull", "--ignore-pull-failures")
    ctx.docker.compose("up", "-d")
    late = install.wait_for_containers(ctx, state.services())
    if late:
        c.warn(f"Noch nicht gestartet: {', '.join(late)}. `arr status` und `arr logs <Dienst>`.")
    if not a.no_connect and {"audioarr", "filmarr"} & set(state.services()):
        c.head("Dienste verbinden")
        time.sleep(15)  # the services write their config files and keys right after the start
        _connect_managed(ctx, state, env, argparse.Namespace(**_connect_defaults()))
    _final(ctx, state)
    return 0


def _final(ctx: Context, state: State) -> None:
    c = ctx.console
    ip = prepare.host_ip()
    c.head("Fertig. So erreichst du alles")
    for line in _url_lines(state, ip):
        c.say("  " + line)
    c.say("")
    c.say("Was von Hand bleibt (Einzelheiten: docs/anleitung.md, „Nach der Installation“):")
    for text in (
        "Jellyfin und Audiobookshelf beim ersten Öffnen einrichten (Benutzer, Bibliotheken)",
        "Indexer in Prowlarr eintragen, Radarr und Sonarr mit Prowlarr und qBittorrent verbinden",
        "Seerr mit Jellyfin verbinden, in AudioARR und Filmarr die Anmeldung (Keycloak) einrichten",
    ):
        c.say(f"  - {text}")
    c.say("Die Admin-Zugänge, die arr angelegt hat, zeigt `arr credentials`.")


# --- start, stop and friends -----------------------------------------------------------------


def _services_arg(ctx: Context, names: List[str]) -> List[str]:
    state, _ = _load(ctx)
    known = state.services()
    for name in names:
        if name not in known:
            raise UserError(f"„{name}“ ist nicht installiert. Installiert: {', '.join(known)}")
    return names


def cmd_start(ctx: Context, a: argparse.Namespace) -> int:
    names = _services_arg(ctx, a.services)
    ctx.docker.compose("up", "-d", *names)
    if not names:
        late = install.wait_for_containers(ctx, ctx.home.load_state().services(), seconds=60)
        if late:
            ctx.console.warn(f"Noch nicht gestartet: {', '.join(late)}")
            return 1
        ctx.console.ok("Alles läuft.")
    return 0


def cmd_stop(ctx: Context, a: argparse.Namespace) -> int:
    ctx.docker.compose("stop", *_services_arg(ctx, a.services))
    ctx.console.ok("Gestoppt.")
    return 0


def cmd_restart(ctx: Context, a: argparse.Namespace) -> int:
    names = _services_arg(ctx, a.services)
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


def cmd_update(ctx: Context, a: argparse.Namespace) -> int:
    c = ctx.console
    state, env = _load(ctx)
    changes = {"AUDIOARR_VERSION": a.audioarr, "FILMARR_VERSION": a.filmarr}
    for key, value in changes.items():
        if value:
            if not VERSION_PATTERN.match(value):
                raise UserError(f"„{value}“ ist keine Version wie 1.2.3.")
            env[key] = value
    for name, key in (("audioarr", "AUDIOARR_VERSION"), ("filmarr", "FILMARR_VERSION")):
        if name in state.services():
            c.say(f"{SERVICES[name].title}: {env.get(key)}")
    c.warn(
        "Neue Versionen können Daten umbauen. Vorher sichern: arr backup <Ordner>. "
        "Die Hinweise zu den Versionen stehen im CHANGELOG von AudioARR und Filmarr."
    )
    if not c.confirm("Jetzt alle Container aktualisieren?", default=False):
        c.say("Abgebrochen.")
        return 1
    install.write_all(ctx, state, env)
    install.check_compose(ctx)
    ctx.docker.compose("pull")
    ctx.docker.compose("up", "-d")
    install.wait_for_containers(ctx, state.services(), seconds=90)
    c.ok("Aktualisiert.")
    return 0


def cmd_destroy(ctx: Context, a: argparse.Namespace) -> int:
    c = ctx.console
    names = _services_arg(ctx, a.services)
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


# --- backup ----------------------------------------------------------------------------------

_BACKUP_SKIP = ("config/jellyfin/cache", "config/jellyfin/transcodes", "config/jellyfin/log")


def cmd_backup(ctx: Context, a: argparse.Namespace) -> int:
    c, home = ctx.console, ctx.home
    state, _ = _load(ctx)
    target = Path(a.destination).resolve()
    if not target.is_dir():
        raise UserError(f"{target} ist kein Ordner.")
    file = target / f"arr-backup-{datetime.now():%Y-%m-%d-%H%M%S}.tar.gz"
    stopped = not a.hot
    if stopped:
        c.say("Stoppe die Dienste, damit die Datenbanken ruhig sind …")
        ctx.docker.compose("stop")
    try:
        c.say(f"Sichere {home.path} nach {file} …")
        fd = os.open(file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)  # holds secrets
        with os.fdopen(fd, "wb") as raw, tarfile.open(fileobj=raw, mode="w:gz") as archive:
            archive.add(
                home.path,
                arcname="arr",
                filter=lambda info: (
                    None if any(skip in info.name for skip in _BACKUP_SKIP) else info
                ),
            )
    finally:
        if stopped:
            ctx.docker.compose("up", "-d", *state.services())
    c.ok(f"Fertig: {file}")
    c.warn("Die Sicherung enthält Passwörter und Schlüssel (.env, Konfiguration). Gut verwahren.")
    return 0


# --- vpn check -------------------------------------------------------------------------------


def _ip(prefix: List[str]) -> str:
    for url in IP_ENDPOINTS:
        result = subprocess.run(
            [*prefix, "curl", "-s", "--connect-timeout", "5", url],
            capture_output=True, text=True, check=False,
        )  # fmt: skip
        out = result.stdout.strip()
        if re.fullmatch(r"\d+\.\d+\.\d+\.\d+", out):
            return out
    return ""


def cmd_check_vpn(ctx: Context, a: argparse.Namespace) -> int:
    c = ctx.console
    state, _ = _load(ctx)
    if not state.vpn_enabled:
        c.say("Das VPN ist nicht eingerichtet (Paket „vpn“).")
        return 0
    mine = _ip([])
    c.say(f"Deine Adresse: {mine or 'nicht zu ermitteln'}")
    status = 0
    for name in state.tunnelled():
        theirs = _ip(["docker", "exec", name])
        c.say(f"{SERVICES[name].title}: {theirs or 'nicht zu ermitteln'}")
        if not theirs:
            c.warn(f"{name} erreicht das Netz nicht (gluetun verbunden? `arr logs gluetun`).")
            status = 1
        elif theirs == mine:
            c.fail(f"{name} geht mit deiner echten Adresse ins Netz!")
            status = 1
        else:
            c.ok(f"{name} geht über das VPN.")
    return status


# --- lists -----------------------------------------------------------------------------------


def _url_lines(state: State, ip: str) -> List[str]:
    lines = []
    for name in state.services():
        svc = SERVICES[name]
        if svc.port:
            lines.append(f"{svc.title:<15} http://{ip}:{svc.published_port}")
    return lines


def cmd_urls(ctx: Context, a: argparse.Namespace) -> int:
    state, _ = _load(ctx)
    for line in _url_lines(state, a.host or prepare.host_ip()):
        ctx.console.say(line)
    return 0


def cmd_services(ctx: Context, a: argparse.Namespace) -> int:
    installed = ctx.home.load_state().services() if ctx.home.installed() else []
    for name in SERVICE_ORDER:
        svc = SERVICES[name]
        mark = "✓" if name in installed else " "
        port = f":{svc.published_port}" if svc.port else ""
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


def _classify(name: str) -> str:
    if name in PACKAGES:
        return "package"
    if name in SERVICES:
        return "service"
    raise UserError(
        f"„{name}“ ist weder ein Paket noch ein Dienst. Pakete: {', '.join(PACKAGES)}. "
        f"Dienste: {', '.join(SERVICES)}."
    )


def cmd_add(ctx: Context, a: argparse.Namespace) -> int:
    c = ctx.console
    state, env = _load(ctx)
    before = state.services()
    for name in a.names:
        if _classify(name) == "package":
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
        c.say("Nichts Neues: das ist schon alles installiert.")
        return 0
    c.say(f"Kommt dazu: {service_titles(added)}")
    env = prepare.default_env(
        state, ctx.home, env, env["MEDIA_ROOT"], int(env["PUID"]), int(env["PGID"]), env["TZ"]
    )
    if state.vpn_enabled and prepare.vpn_missing(state, env):
        install.ask_vpn(ctx, state, env, "", "")
    install.write_all(ctx, state, env)
    install.ensure_folders(ctx, state, env)
    install.check_compose(ctx)
    install.login_for_private_images(ctx, state, env)
    ctx.docker.compose("pull", *added)
    ctx.docker.compose("up", "-d")
    c.ok("Eingerichtet und gestartet. `arr connect` trägt die Schlüssel in die Apps ein.")
    return 0


def cmd_remove(ctx: Context, a: argparse.Namespace) -> int:
    c = ctx.console
    state, env = _load(ctx)
    before = state.services()
    for name in a.names:
        if _classify(name) == "package":
            if name in state.packages:
                state.packages.remove(name)
        else:
            if name in state.services_on:
                state.services_on.remove(name)
            if name in before and name not in state.services_off:
                state.services_off.append(name)
    problems = state.selection().problems()
    if problems:
        raise UserError(" ".join(problems))
    gone = [n for n in before if n not in state.services()]
    if not gone:
        c.say("Nichts zu entfernen (die Dienste gehören noch zu anderen Paketen).")
        return 0
    c.warn(f"Wird entfernt: {service_titles(gone)}. Ihre Einstellungen in config/ bleiben liegen.")
    if not c.confirm("Weiter?", default=False):
        c.say("Abgebrochen.")
        return 1
    install.write_all(ctx, state, env)
    ctx.docker.compose("up", "-d", "--remove-orphans")
    c.ok("Entfernt.")
    return 0


def cmd_config(ctx: Context, a: argparse.Namespace) -> int:
    c = ctx.console
    state, env = _load(ctx)
    if a.action == "show":
        c.say(f"Ordner:      {ctx.home.path}")
        c.say(f"Pakete:      {', '.join(state.packages) or '-'}")
        c.say(f"Dienste:     {', '.join(state.services())}")
        c.say(f"Medien:      {env.get('MEDIA_ROOT')}")
        c.say(f"Benutzer:    {env.get('PUID')}:{env.get('PGID')}  Zeitzone: {env.get('TZ')}")
        if state.vpn_enabled:
            c.say(
                f"VPN:         {env.get('VPN_SERVICE_PROVIDER')} ({state.vpn_type}), "
                f"im Tunnel: {', '.join(state.tunnelled())}"
            )
        return 0
    env = prepare.default_env(
        state, ctx.home, env, env["MEDIA_ROOT"], int(env["PUID"]), int(env["PGID"]), env["TZ"]
    )
    install.write_all(ctx, state, env)
    install.check_compose(ctx)
    c.ok("compose.yaml neu geschrieben und geprüft.")
    return 0


# --- connect ---------------------------------------------------------------------------------


def _connect_defaults() -> Dict[str, object]:
    return {
        "config_root": None, "address": None, "host_ip": None, "audioarr_url": None,
        "filmarr_url": None, "audioarr_key": None, "filmarr_key": None,
        "qbittorrent_user": None, "qbittorrent_password": None, "abs_token": None,
        "abs_url": None, "url": [], "dir": [], "only": None, "force": False,
        "dry_run": False, "rotate_keys": False,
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
        state, env = ctx.home.load_state(), ctx.home.env()
        return _connect_managed(ctx, state, env, a)
    if not a.config_root:
        raise UserError(
            "arr ist hier nicht eingerichtet. Für ein vorhandenes System (zum Beispiel YAMS) "
            "den Ordner mit den Konfigurationen der Dienste nennen: "
            "arr connect --config-root /opt/yams/config"
        )
    return _connect_adopt(ctx, a)


def _options(a: argparse.Namespace, base: wire.Options) -> wire.Options:
    base.keys = {
        "audioarr": a.audioarr_key or os.environ.get("ARR_AUDIOARR_KEY", ""),
        "filmarr": a.filmarr_key or os.environ.get("ARR_FILMARR_KEY", ""),
    }
    base.qbittorrent_user = a.qbittorrent_user or os.environ.get("ARR_QBITTORRENT_USER", "")
    base.qbittorrent_password = a.qbittorrent_password or os.environ.get(
        "ARR_QBITTORRENT_PASSWORD", ""
    )
    base.abs_token = a.abs_token or os.environ.get("ARR_ABS_TOKEN", "")
    base.abs_url = a.abs_url or ""
    base.urls = _pairs(a.url, "--url")
    base.dirs = {k: Path(v) for k, v in _pairs(a.dir, "--dir").items()}
    base.force, base.dry_run, base.rotate_keys = a.force, a.dry_run, a.rotate_keys
    if a.audioarr_url:
        base.audioarr_url = a.audioarr_url
    if a.filmarr_url:
        base.filmarr_url = a.filmarr_url
    if a.address:
        base.address_mode = a.address
    base.host_ip = a.host_ip or base.host_ip or prepare.host_ip()
    return base


def _connect_managed(ctx: Context, state: State, env: Dict[str, str], a: argparse.Namespace) -> int:
    store = wire.SecretStore(ctx.home.secrets, ctx.home.save_secrets)
    config_root = Path(a.config_root or env.get("CONFIG_ROOT") or ctx.home.path / "config")
    options = _options(
        a,
        wire.Options(
            config_root=config_root,
            installed=state.services(),
            tunnelled=state.tunnelled(),
        ),
    )
    saved_qb = store.get("qbittorrent")
    if not options.qbittorrent_password and saved_qb:
        options.qbittorrent_user = saved_qb.get("user", "")
        options.qbittorrent_password = saved_qb.get("password", "")
    if "qbittorrent" in state.services() and not options.qbittorrent_password and not a.dry_run:
        _bootstrap_qbittorrent(ctx, state, options, store)
    if "sabnzbd" in state.services() and not a.dry_run:
        _allow_sabnzbd_hosts(ctx, state, config_root, options)
    return _report(
        ctx, wire.run(options, store, ctx.docker.logs, _wanted_apps(state.services(), a))
    )


def _connect_adopt(ctx: Context, a: argparse.Namespace) -> int:
    root = Path(a.config_root)
    if not root.is_dir():
        raise UserError(f"{root} ist kein Ordner.")
    names = [n for n in wire_service_names() if (root / n).is_dir() or n in _pairs(a.dir, "--dir")]
    options = _options(
        a,
        wire.Options(config_root=root, installed=names + ["audioarr", "filmarr"],
                     address_mode="host"),
    )  # fmt: skip
    store = wire.SecretStore(ctx.home.secrets, _save_adopt_secrets(ctx))
    if "qbittorrent" in names and not options.qbittorrent_password:
        user = ctx.console.ask("qBittorrent-Benutzer (leer: überspringen)")
        if user:
            options.qbittorrent_user = user
            options.qbittorrent_password = ctx.console.ask("qBittorrent-Passwort", secret=True)
    ctx.console.say(
        f"Gefunden in {root}: {', '.join(names) or 'nichts'}. Adressen für die Apps: "
        f"http://{options.host_ip}:<Port>"
    )
    return _report(ctx, wire.run(options, store, ctx.docker.logs, _wanted_apps(names, a, True)))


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


def _bootstrap_qbittorrent(
    ctx: Context, state: State, options: wire.Options, store: wire.SecretStore
) -> None:
    import secrets as token_source

    c = ctx.console
    user, password = "arr", token_source.token_urlsafe(18)
    url = f"http://127.0.0.1:{SERVICES['qbittorrent'].published_port}"
    problem = qbittorrent_bootstrap(
        url, ctx.docker.logs("qbittorrent"), user, password, "/data/downloads/torrents"
    )
    if problem:
        c.warn(f"qBittorrent: {problem}.")
        return
    store.put("qbittorrent", user=user, password=password)
    options.qbittorrent_user, options.qbittorrent_password = user, password
    c.ok("qBittorrent: Zugang „arr“ eingerichtet, Download-Ordner /data/downloads/torrents.")


def _allow_sabnzbd_hosts(
    ctx: Context, state: State, config_root: Path, options: wire.Options
) -> None:
    from arrcli.connect.keys import discover

    found = discover(config_root, ["sabnzbd"]).get("sabnzbd")
    if not found or not found.ok:
        return
    problem = sabnzbd_allow_hosts(
        f"http://127.0.0.1:{SERVICES['sabnzbd'].published_port}",
        found.api_key,
        ["sabnzbd", "gluetun"] if "sabnzbd" in state.tunnelled() else ["sabnzbd"],
    )
    if problem:
        ctx.console.warn(
            f"SABnzbd: Hostnamen nicht freigegeben ({problem}). In SABnzbd unter Config → "
            "Special → host_whitelist „sabnzbd“ eintragen."
        )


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


def cmd_credentials(ctx: Context, a: argparse.Namespace) -> int:
    secrets = ctx.home.secrets()
    if not secrets:
        ctx.console.say("arr hat keine Zugänge angelegt.")
        return 0
    for name, values in secrets.items():
        user = values.get("admin_user") or values.get("user")
        password = values.get("admin_password") or values.get("password")
        if user and password:
            ctx.console.say(f"{name}: Benutzer {user}  Passwort {password}")
        if a.show_keys and values.get("api_key"):
            ctx.console.say(f"{name}: API-Key {values['api_key']}")
    return 0


# --- arr itself ------------------------------------------------------------------------------


def cmd_self_update(ctx: Context, a: argparse.Namespace) -> int:
    root = Path(__file__).resolve().parents[2]
    if not (root / ".git").exists():
        raise UserError(f"{root} ist kein Git-Ordner. arr wurde nicht mit install.sh eingerichtet.")
    result = subprocess.run(["git", "-C", str(root), "pull", "--ff-only"], check=False)
    if result.returncode != 0:
        raise UserError("`git pull` ist fehlgeschlagen (lokale Änderungen oder kein Zugriff).")
    ctx.console.ok("arr ist aktuell. Die Versionen der Dienste ändert das nicht (arr update).")
    return 0


def cmd_version(ctx: Context, a: argparse.Namespace) -> int:
    ctx.console.say(f"arr {__version__}")
    return 0
