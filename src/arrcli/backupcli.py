"""``arr backup`` and ``arr restore``: save an installation, bring it back, move it elsewhere.

What is in an archive and how it gets into place is ``backup.py``; here are the questions, docker,
and what is different on another server: its address, its folders, the NAS that is not mounted yet,
the media that did not come along, and the old server that must not run at the same time.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import os
import pwd
import shlex
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from arrcli import (
    __version__,
    backrest,
    backup,
    foreign,
    gate,
    gpu,
    install,
    nascli,
    prepare,
    proxy,
    restic,
    safeupdate,
    updater,
)
from arrcli import commands as cmd
from arrcli.backup import Backup, Exchange, Manifest
from arrcli.catalog import NEWT, service_titles
from arrcli.config import Home, State, owner_of
from arrcli.context import Context
from arrcli.docker import Docker
from arrcli.nas import EXTERN, NFS, Plan, size_text
from arrcli.ui import Console, UserError

GET = "curl -fsSL https://raw.githubusercontent.com/Opa3/arr/main/get.sh"


def args(**values: object) -> argparse.Namespace:
    """The arguments of ``arr backup`` and ``arr restore`` with everything unset (for the screen,
    which calls them and lets them ask)."""
    unset = {
        "destination": None, "hot": False, "move": False,
        "file": None, "dry_run": False, "no_start": False, "home": None, "config_dir": None,
        "media_dir": None, "user": None, "snapshot": None, "sha256": None,
    }  # fmt: skip
    return nascli.args(**{**unset, **values})


# --- backup ----------------------------------------------------------------------------------


def _person() -> Optional[pwd.struct_passwd]:
    """Who called ``sudo``."""
    with contextlib.suppress(KeyError):
        name = os.environ.get("SUDO_USER", "")
        return pwd.getpwnam(name) if name and name != "root" else None
    return None


def _destination(ctx: Context, given: Optional[str]) -> Path:
    if not given:
        if not ctx.console.interactive:
            raise UserError("Wohin mit der Sicherung? arr backup ORDNER")
        person = _person()
        given = ctx.console.ask(
            "Ordner für die Sicherung", person.pw_dir if person else str(Path.home())
        )
    target = Path(given).expanduser().resolve()
    if not target.is_dir():
        raise UserError(f"{target} ist kein Ordner.")
    return target


_OF_THE_SYSTEM = ("/proc", "/sys", "/dev", "/run", "/var/run", "/etc/localtime", "/etc/timezone")


def _left_out(ctx: Context, env: Dict[str, str]) -> List[str]:
    """Where the person's own services keep something that the backup does not have: folders
    outside of arr, and volumes of docker."""
    names = ctx.home.custom_services()
    if not names:
        return []
    known = [ctx.home.path, ctx.home.config_root, Path(env.get("MEDIA_ROOT") or "/srv/media")]
    found = []
    for kind, source in ctx.docker.mounts(names):
        if kind == "volume":
            found.append(f"Volume {source}")
            continue
        path = Path(source)
        system = path == Path("/") or any(backup.inside(path, Path(p)) for p in _OF_THE_SYSTEM)
        if not system and not any(backup.inside(path, folder) for folder in known):
            found.append(source)
    return found


def _addresses(docker: Docker) -> List[str]:
    """The addresses of this server, the main one first. Not the ones in docker's networks: another
    server with arr has the same."""
    inner = docker.gateways()
    others = [address for address in prepare.own_addresses() if address not in inner]
    return list(dict.fromkeys([prepare.host_ip(), *others]))


def _media_folders(state: State, media: Path) -> List[str]:
    """The folders of the installed services below the media folder that have something in them."""
    names = [sub for service in state.services() for sub in prepare.MEDIA_DIRS.get(service, [])]
    return [sub for sub in dict.fromkeys(names) if "usenet" not in sub and _filled(media / sub)]


def _filled(folder: Path) -> bool:
    try:
        return any(not entry.name.startswith(".") for entry in os.scandir(folder))
    except OSError:
        return False


def manifest_of(
    ctx: Context, state: State, env: Dict[str, str], moved: bool, size: int
) -> Tuple[Manifest, str]:
    """What the backup says about itself, and the login of the NAS."""
    home = ctx.home
    more, login = nascli.for_backup(state)
    inside = backup.inside(home.config_root, home.path)
    config = os.path.relpath(home.config_root.resolve(), home.path.resolve()) if inside else ""
    return (
        Manifest(
            arr=__version__,
            created=datetime.now().astimezone().isoformat(timespec="seconds"),
            moved=moved,
            home=str(home.path),
            config=config,
            size=size,
            addresses=_addresses(ctx.docker),
            media=_media_folders(state, Path(env.get("MEDIA_ROOT") or "/srv/media")),
            nas=more,
            left_out=_left_out(ctx, env),
        ),
        login,
    )


def cmd_backup(ctx: Context, a: argparse.Namespace) -> int:
    c, home = ctx.console, ctx.home
    state, env = cmd._load(ctx)
    if a.move and a.hot:
        raise UserError("--move und --hot passen nicht zusammen: beim Umzug müssen alle stehen.")
    target = _destination(ctx, a.destination)
    file = target / f"arr-backup-{datetime.now():%Y-%m-%d-%H%M%S}.tar.gz"
    parts = backup.sources(home)
    if a.move:
        gate.require_single(home.path, "ein Umzug")
        c.warn("Für den Umzug bleiben die Dienste auf diesem Server danach gestoppt.")
        if not c.confirm("Weiter?", default=True):
            c.say("Abgebrochen.")
            return 1
    manifest, login = manifest_of(ctx, state, env, a.move, backup.measure(parts))
    with safeupdate.undisturbed(home):  # an update stops, starts and changes an app
        total = hashlib.sha256()
        private = _pack(ctx, a, file, parts, manifest, login, total)
    c.ok(f"Fertig: {file} ({size_text(file.stat().st_size)})")
    c.dim(f"Prüfsumme (SHA-256): {total.hexdigest()}")
    c.warn("Die Sicherung enthält Passwörter und Schlüssel (.env, Konfiguration). Gut verwahren.")
    if not private:
        c.warn(
            f"In {target} gelten keine Dateirechte (eine SMB-Freigabe?): die Sicherung können dort "
            "auch andere lesen. Besser an einen Ort legen, an den nur du kommst."
        )
    media = Path(env.get("MEDIA_ROOT") or "/srv/media")
    if any(backup.inside(target, folder) for folder in (media, home.config_root)):
        c.warn(
            f"In {target} schreiben auch die Dienste, sie könnten die Datei austauschen. Besser an "
            "einen anderen Ort legen, oder die Prüfsumme aufheben und bei arr restore angeben."
        )
    if manifest.nas.get("login") and not login:
        c.warn("Die Zugangsdaten des NAS sind nicht dabei: nur root darf sie lesen (mit sudo).")
    if manifest.left_out:
        c.warn(
            "Nicht dabei ist, was deine eigenen Dienste woanders ablegen: "
            f"{', '.join(manifest.left_out)}."
        )
    if a.move:
        _next_steps(ctx, file, state, env, manifest, total.hexdigest())
    return 0


def _pack(
    ctx: Context, a: argparse.Namespace, file: Path, parts: List[Tuple[Path, str]],
    manifest: Manifest, login: str, total: hashlib._Hash,
) -> bool:  # fmt: skip
    """Stop, write, start. False if others can read the file."""
    c = ctx.console
    # What ran before runs again afterwards, the person's own services too, and nothing else.
    running = [] if a.hot else ctx.docker.running_services()
    packed = False
    try:
        if running:
            c.say("Stoppe die Dienste, damit die Datenbanken ruhig sind …")
            ctx.docker.compose("stop")
        size = size_text(manifest.size)
        c.say(f"Sichere {' und '.join(str(path) for path, _ in parts)} ({size}) nach {file} …")
        private = backup.write(file, parts, manifest, login, total)
        packed = True
    finally:
        if running and not (a.move and packed):
            ctx.docker.compose("start", *running)
    return private


def _next_steps(
    ctx: Context,
    file: Path,
    state: State,
    env: Dict[str, str],
    manifest: Manifest,
    checksum: str,
) -> None:
    """The commands for the new server, ready to copy."""
    c = ctx.console
    person = _person()
    if person and os.geteuid() == 0:
        # They are root here with sudo anyway, and without this scp could not fetch the file.
        with contextlib.suppress(OSError):
            os.chown(file, person.pw_uid, person.pw_gid, follow_symlinks=False)
    here = f"{person.pw_name if person else 'root'}@{manifest.addresses[0]}"
    media = env.get("MEDIA_ROOT", "")
    protocol = state.nas.get("protocol")
    steps = [
        ("Die Sicherung holen:", f"scp {here}:{shlex.quote(str(file))} ."),
        (
            "arr holen und alles wiederherstellen:",
            f"{GET} | sudo bash -s -- --restore {shlex.quote(file.name)} --sha256 {checksum}",
        ),
    ]
    if manifest.media and not state.nas:
        folder = shlex.quote(media.rstrip("/") + "/")
        steps.insert(1, (
            "Die Medien kopieren, wenn nicht die Festplatte selbst umzieht (-H erhält Hardlinks):",
            f"sudo rsync -aH --numeric-ids --info=progress2 {here}:{folder} {folder}",
        ))  # fmt: skip
    c.head("Weiter auf dem neuen Server")
    if protocol == EXTERN:
        c.say(f"  Zuerst das NAS dort einbinden wie hier, auf {media}.")
    elif protocol == NFS:
        c.say("  Zuerst am NAS die Adresse des neuen Servers zulassen.")
    for number, (text, command) in enumerate(steps, start=1):
        c.say(f"  {number}. {text}")
        c.say(f"     {command}")
    c.say("")
    c.say(
        "Hier bleibt alles gestoppt, auch nach einem Neustart. Beide zugleich laufen zu lassen, "
        "bringt Downloads und Zugänge durcheinander. Doch hier bleiben: arr start"
    )


# --- restore ---------------------------------------------------------------------------------


@dataclass
class Target:
    """Where a backup goes on this server."""

    ctx: Context
    """With the folder it goes to."""
    config: Path
    media: str
    puid: int
    pgid: int
    replaces: bool = False
    """There is an installation, and the backup takes its place."""
    share: Dict[str, str] = field(default_factory=dict)
    """The NAS that is mounted already (only if ``replaces``)."""
    own: Dict[str, str] = field(default_factory=dict)
    """What this server of a pair has for itself in ``.env``. The backup may be from the other."""
    plan: Optional[Plan] = None
    """The NAS that has to be mounted."""

    @property
    def home(self) -> Home:
        return self.ctx.home


def cmd_restore(ctx: Context, a: argparse.Namespace) -> int:
    c = ctx.console
    given = a.file or (c.ask("Die Sicherung (Datei oder Ordner)") if c.interactive else "")
    if not given:
        raise UserError("Welche Sicherung? arr restore DATEI oder ORDNER")
    if not a.dry_run:
        gate.require_open(ctx.home.path)
    path = Path(given).expanduser().resolve()
    if path.is_file():
        checksum = (a.sha256 or "").strip().lower()
        if checksum and backup.sum_of(path) != checksum:
            raise backup.other_file(path)
        return _restore(ctx, a, path)
    if a.sha256:
        raise UserError("--sha256 gibt es nur für die Datei, die `arr backup` geschrieben hat.")
    if not path.is_dir():
        raise UserError(f"Die Sicherung {path} gibt es nicht.")
    repos = restic.repository(path)
    if not repos:
        return _restore(ctx, a, backup.find(path))
    if len(repos) > 1:
        names = ", ".join(map(str, repos))
        raise UserError(f"In {path} liegen Sicherungen mehrerer Server, eine nennen: {names}")
    _check_docker(ctx)
    with restic.brought_back(ctx, repos[0], _key(ctx, repos[0]), a.snapshot or "") as folder:
        return _restore(ctx, a, backup.find(folder), repos[0])


def _key(ctx: Context, repo: Path) -> str:
    """The key of the backups that Backrest made: arr knows its own, else it asks."""
    given = os.environ.get(restic.KEY_ENV, "")
    if given:
        return given
    with contextlib.suppress(
        UserError, OSError, KeyError
    ):  # no installation, or none with Backrest
        home = ctx.home
        if (backrest.root(home.env()) / backrest.repo(home)).resolve() == repo:
            return str(home.secrets()[backrest.BACKREST]["key"])
    if ctx.console.interactive:
        given = ctx.console.ask("Schlüssel der Sicherungen (wird nicht angezeigt)", secret=True)
    if not given:
        raise UserError(
            f"Diese Sicherungen sind verschlüsselt. Den Schlüssel übergibt {restic.KEY_ENV} (er "
            "stand auf dem Server, von dem sie sind, in `arr credentials`)."
        )
    return given


def _check_docker(ctx: Context) -> None:
    problems = Docker.problems()
    if problems:
        for problem in problems:
            ctx.console.fail(problem)
        raise UserError("Docker ist nicht bereit (siehe oben).")


def _restore(ctx: Context, a: argparse.Namespace, file: Path, source: Optional[Path] = None) -> int:
    """``source``: where the person knows the backup from, if ``file`` is only a copy."""
    c = ctx.console
    saved = backup.read(file)
    saved.checksum = (a.sha256 or "").strip().lower()
    target = _target(ctx, a, saved)
    _show(ctx, saved, target, source or file)
    if a.dry_run:
        c.say("")
        c.say("Trockenlauf: nichts wurde geändert.")
        return 0
    _check_docker(ctx)
    if os.geteuid() != 0:
        c.warn(
            "Ohne root gehören danach alle Dateien dem aktuellen Benutzer. Besser: sudo arr "
            "restore …"
        )
    if not c.confirm("So wiederherstellen?", default=not target.replaces):
        c.say("Abgebrochen.")
        return 1
    start = not a.no_start
    if not target.replaces:
        start = start and _old_server_is_off(ctx, saved)
        busy = cmd._ports_in_use(cmd._published_ports(saved.state)) if start else []
        if busy:
            raise UserError(
                f"Diese Ports sind schon belegt: {', '.join(map(str, busy))}. Läuft hier noch YAMS "
                "oder ein anderer Dienst? Erst stoppen, dann noch einmal (oder mit --no-start "
                "nur auspacken)."
            )
    if target.plan:
        if target.plan.protocol != EXTERN:
            c.head("NAS einbinden")
        _mount(target, saved.state)
    if not target.replaces:
        return _bring_back(target, saved, start)
    # Not ``undisturbed``: an update that was cut off may be why the backup is needed. What is left
    # of it is put aside with the rest.
    with safeupdate.alone(target.home, wait=False):
        return _bring_back(target, saved, start)


def _target(ctx: Context, a: argparse.Namespace, saved: Backup) -> Target:
    """Work out (and ask) where everything goes. An installation that is here already keeps what
    belongs to this server: its folders, its user, its NAS."""
    c, manifest, env = ctx.console, saved.manifest, dict(saved.env)
    home = ctx.home
    replaces = home.installed()
    now: Dict[str, str] = {}
    share: Dict[str, str] = {}
    if replaces:
        with contextlib.suppress(UserError, OSError, TypeError, ValueError):  # broken: that is why
            now, share = home.env(), home.load_state().nas
    elif not (a.home or os.environ.get("ARR_HOME")):
        home = Home(cmd._absolute(c.ask("Ordner für arr", manifest.home), "Ordner für arr"))
        if home.installed():
            raise UserError(
                f"In {home.path} ist arr schon eingerichtet. Soll die Sicherung an seine Stelle: "
                f"noch einmal mit --home {home.path}"
            )
    config = _config_folder(a, saved, home, now)
    if not replaces:
        _check_place(home.path, "arr", "--home", given=bool(a.home or os.environ.get("ARR_HOME")))
    if not (now.get("CONFIG_ROOT") or backup.inside(config, home.path)):
        _check_place(config, "die Einstellungen", "--config-dir", given=bool(a.config_dir))
    puid, pgid = _owner(a, {**env, **{k: v for k, v in now.items() if v}})
    new_ctx = Context(home, c, Docker(home))
    target = Target(new_ctx, config, "", puid, pgid, replaces)
    if a.nas:
        mount = a.media_dir or env.get("MEDIA_ROOT") or cmd.DEFAULT_MEDIA
        target.plan = nascli.ask_plan(ctx, nascli.system_for(), a, mount)
    elif a.media_dir:
        target.media = str(cmd._absolute(a.media_dir, "--media-dir"))
    elif now.get("MEDIA_ROOT"):
        target.media, target.share = now["MEDIA_ROOT"], share
    elif saved.state.nas:
        target.plan = nascli.plan_from_backup(ctx, a, saved.state.nas, manifest.nas, saved.login)
    else:
        default = env.get("MEDIA_ROOT") or cmd.DEFAULT_MEDIA
        target.media = str(cmd._absolute(c.ask("Medienordner", default), "Medienordner"))
    if target.plan:
        target.media = target.plan.mount
    if not now.get("MEDIA_ROOT"):
        given = bool(a.media_dir)
        _check_place(Path(target.media), "die Medien", "--media-dir", given, empty=False)
    if gate.paired(home.path):
        target.own = {key: now[key] for key in gate.OWN if key in now}
    return target


_NOT_FOR_US = (
    "/bin", "/boot", "/dev", "/etc", "/lib", "/lib32", "/lib64", "/libx32", "/proc", "/run",
    "/sbin", "/sys", "/usr", "/var/cache", "/var/lib/cloud", "/var/lib/docker", "/var/lib/systemd",
    "/var/log", "/var/run", "/var/spool", "/var/tmp",
)  # fmt: skip
_TOO_WIDE = ("/", "/home", "/opt", "/root", "/srv", "/var", "/var/lib")


def _check_place(path: Path, what: str, option: str, given: bool, empty: bool = True) -> None:
    """Where things go may come from the backup, and root is about to write there. If the person
    has not named the folder (``given``), it must not be a hidden one like ``.ssh`` either, and
    with ``empty`` there must not be anything in it yet."""
    for way in (path, path.resolve()):
        system = any(way.is_relative_to(p) for p in _NOT_FOR_US) or str(way) in _TOO_WIDE
        hidden = not given and any(part.startswith(".") for part in way.parts)
        if system or hidden or not path.is_absolute() or ".." in path.parts:
            raise UserError(
                f"{path} nehme ich nicht als Ordner für {what}: er gehört zum System oder ist "
                f"versteckt. Einen anderen nennt {option}."
            )
    if given or not empty:
        return
    with contextlib.suppress(FileNotFoundError, NotADirectoryError):
        there = [name for name in sorted(os.listdir(path)) if not backup.is_ours(name)]
        if there:
            raise UserError(
                f"In {path} ist schon etwas ({', '.join(there[:3])}). Soll {what} trotzdem "
                f"dorthin: noch einmal mit {option} {path}"
            )


def _config_folder(a: argparse.Namespace, saved: Backup, home: Home, now: Dict[str, str]) -> Path:
    if a.config_dir:
        config = cmd._absolute(a.config_dir, "--config-dir")
        if backup.inside(home.path, config):
            raise UserError(
                f"--config-dir: {config} ist der Ordner von arr selbst. Es braucht einen eigenen, "
                f"zum Beispiel {home.path / 'config'}."
            )
        return config
    if now.get("CONFIG_ROOT"):
        return Path(now["CONFIG_ROOT"])
    if saved.manifest.config:
        return home.path / saved.manifest.config
    return Path(saved.env.get("CONFIG_ROOT") or home.path / "config")


def _owner(a: argparse.Namespace, env: Dict[str, str]) -> Tuple[int, int]:
    if a.user:
        _name, puid, pgid = prepare.detect_owner(a.user)
        return puid, pgid
    return owner_of(env)


def _show(ctx: Context, saved: Backup, target: Target, source: Path) -> None:
    c, manifest = ctx.console, saved.manifest
    c.head("Das wird wiederhergestellt")
    made = [manifest.created[:16].replace("T", " "), f"arr {manifest.arr}" if manifest.arr else ""]
    size = size_text(manifest.size) if manifest.size else ""
    about = ", ".join(part for part in [*made, size] if part)
    c.say(f"  Sicherung:     {source}" + (f"  ({about})" if about else ""))
    c.say(f"  Dienste:       {service_titles(saved.state.services())}")
    c.say(f"  arr:           {target.home.path}")
    if not backup.inside(target.config, target.home.path):
        c.say(f"  Einstellungen: {target.config}")
    c.say(f"  Medien:        {target.media}")
    if target.plan and target.plan.source:
        c.say(f"  NAS:           {target.plan.source}, wird dort eingebunden")
    elif target.plan:
        c.say("  NAS:           muss dort schon eingebunden sein (arr prüft es)")
    c.say(f"  Dateien von:   {target.puid}:{target.pgid}")
    if target.replaces:
        c.warn(
            f"In {target.home.path} ist arr schon eingerichtet. Die Sicherung kommt an seine "
            f"Stelle; was jetzt dort ist, bleibt daneben liegen ({backup.KEPT}…)."
        )


def _old_server_is_off(ctx: Context, saved: Backup) -> bool:
    """Two servers with the same downloads, the same tunnel and the same accounts get in each
    other's way. A backup made with ``--move`` says that the old one is stopped."""
    if saved.manifest.moved:
        return True
    c = ctx.console
    c.warn(
        "Diese Sicherung ist nicht mit `arr backup --move` gemacht: läuft arr auf dem alten Server "
        "noch, kommen sich beide in die Quere (dieselben Torrents, derselbe VPN- und "
        "Pangolin-Zugang)."
    )
    if c.confirm("Ist arr dort gestoppt, oder gibt es den Server nicht mehr?", default=False):
        return True
    c.say("Dann packe ich nur aus und starte nichts.")
    return False


def _mount(target: Target, state: State) -> None:
    """Before anything is unpacked: without the NAS the services could not start anyway."""
    plan = target.plan
    assert plan is not None
    try:
        nascli.apply_for_install(
            target.ctx, plan, target.puid, target.pgid, state, str(target.config)
        )
    except UserError as error:
        raise UserError(
            f"{error}\nAusgepackt ist noch nichts. Lässt das NAS diesen Server herein (bei NFS "
            "steht am NAS, welche Adressen dürfen)? Dann noch einmal. Ein anderes NAS nennt --nas, "
            "einen Ordner auf diesem Server --media-dir."
        ) from None


def _exchanges(target: Target, saved: Backup) -> Tuple[Exchange, Optional[Exchange]]:
    """The folder of arr, and one for the settings of the services if they are elsewhere or on a
    drive of their own."""
    home, config, packed = target.home.path, target.config, saved.manifest.config
    stamp = f"{datetime.now():%Y-%m-%d-%H%M%S}"
    own_drive = os.path.ismount(config.resolve()) or not backup.inside(config, home)
    if packed and home / packed == config and not own_drive:
        return Exchange(home, stamp, target.replaces), None
    return (
        Exchange(home, stamp, target.replaces, apart=_inner(target)),
        Exchange(config, stamp, target.replaces),
    )


def _inner(target: Target) -> str:
    """The name of the folder with the settings of the services inside the folder of arr, empty if
    they are elsewhere."""
    home, config = target.home.path, target.config
    return config.relative_to(home).parts[0] if config.is_relative_to(home) else ""


def _bring_back(target: Target, saved: Backup, start: bool) -> int:
    ctx, home, c = target.ctx, target.home, target.ctx.console
    main, settings = _exchanges(target, saved)
    both = [main, *([settings] if settings else [])]
    running: List[str] = []
    if target.replaces:
        with contextlib.suppress(UserError):  # a broken installation cannot say
            running = ctx.docker.running_services()
    stopped = False
    try:
        for exchange in both:
            exchange.open()
        _room(both, saved.manifest.size)
        c.head("Auspacken")
        old = owner_of(saved.env)
        failed, tops = backup.unpack(
            saved.file, saved.manifest, main.stage, settings.stage if settings else None,
            users={old[0]: target.puid}, groups={old[1]: target.pgid}, checksum=saved.checksum,
        )  # fmt: skip
        _ask_about_links(target, saved, main, settings)
        for exchange in both:
            if exchange.new:
                exchange.rights = tops.get(exchange.stage, exchange.rights)
        if target.replaces:
            c.say("Halte die Dienste an und tausche aus …")
            stopped = True
            ctx.docker.down()
        for exchange in both:
            exchange.swap()
        _adapt(target, saved)
        _ask_about_own_services(target, main)
        if target.replaces and start:
            ctx.docker.compose("up", "-d")
    except BaseException as error:
        _back_out(target, both, running if stopped else [], error)
        raise
    finally:
        for exchange in reversed(both):
            exchange.close()
    c.ok(f"Ausgepackt nach {home.path}.")
    if failed:
        c.warn(
            f"Bei {failed} Dateien ließ sich der Besitzer nicht setzen (ohne root, oder das "
            "Laufwerk kennt keine Besitzer). Schreibt ein Dienst nicht mehr, liegt es daran."
        )
    if old != (target.puid, target.pgid) and not home.load_state().nas:
        c.warn(
            "Die Medien fasst arr nicht an. Gehören sie noch der alten Benutzer-ID "
            f"{old[0]}:{old[1]}: "
            f"sudo chown -R {target.puid}:{target.pgid} {shlex.quote(target.media)}"
        )
    warning = home.remember()
    if warning:
        c.warn(warning)
    if target.replaces:
        main.keep_archives(_inner(target))
        return _replaced(target, both, start)
    return _moved_in(target, saved, start)


def _ask_about_links(
    target: Target, saved: Backup, main: Exchange, settings: Optional[Exchange]
) -> None:
    """arr makes no links in these folders. A person may have (a service with much data on another
    drive), or somebody who changed the backup."""
    c, packed = target.ctx.console, saved.manifest.config
    config = settings.stage if settings else main.stage / packed
    found = foreign.strange_links(main.stage, config)
    if not found:
        return
    c.warn("In der Sicherung sind Links, die aus ihr hinaus führen:")
    for line in found:
        c.say(f"  {line}")
    if not _surely(c, "Hast du sie selbst angelegt, und führen sie auch hier an den Ort?"):
        raise UserError(
            "Mit diesen Links stelle ich nichts wieder her: Was die Dienste dort ablegen, landete "
            "an diesen Orten. Sind sie von dir, dann noch einmal ohne -y und mit „j“ antworten."
        )


def _ask_about_own_services(target: Target, main: Exchange) -> None:
    """``compose.custom.yaml`` belongs to the person, so it comes along. But a service in there
    can be given the whole server, and the backup may have been in other hands."""
    ctx, home, c = target.ctx, target.home, target.ctx.console
    if not home.custom_services() and not _more_than_the_template(home):
        return
    with contextlib.suppress(OSError):
        if home.custom_file.read_bytes() == (main.kept / home.custom_file.name).read_bytes():
            return  # as it was here before
    found = foreign.strange(
        *ctx.docker.without_and_with_own(), config=target.config, media=Path(target.media)
    )
    c.say(f"Eigene Dienste in der Sicherung: {', '.join(home.custom_services()) or 'keine'}.")
    if not found:
        return
    c.warn("Davon bekommt mehr als ein gewöhnlicher Container:")
    for line in found:
        c.say(f"  {line}")
    if _surely(c, "Hast du das so eingerichtet, und soll es wieder gelten?"):
        return
    aside = home.custom_file.with_name(f"{home.custom_file.name}.aus-sicherung")
    aside.unlink(missing_ok=True)
    home.custom_file.rename(aside)
    install.write_all(ctx, home.load_state(), home.env())
    c.warn(
        f"Deine eigenen Dienste starten deshalb noch nicht, sie liegen in {aside}. Nach einem "
        f"Blick hinein: sudo mv {shlex.quote(str(aside))} {shlex.quote(str(home.custom_file))} "
        "und sudo arr start"
    )


def _more_than_the_template(home: Home) -> bool:
    """Something is in the file that the small reader of names has not seen."""
    try:
        lines = home.custom_file.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return False
    return any(line.strip() and not line.lstrip().startswith("#") for line in lines)


def _surely(c: Console, question: str) -> bool:
    """Only a person who reads it can say yes: ``-y`` does not count."""
    return c.interactive and c.confirm(question, default=False)


def _room(both: List[Exchange], size: int) -> None:
    free = min(cmd._free_space(exchange.stage) for exchange in both)
    if size > free:
        raise UserError(
            f"Zu wenig Platz: ausgepackt sind es {size_text(size)}, frei sind {size_text(free)}. "
            "Mit --home und --config-dir gehen andere Laufwerke."
        )


def _back_out(
    target: Target, both: List[Exchange], running: List[str], error: BaseException
) -> None:
    """Something went wrong before the backup was in place: everything as it was."""
    c = target.ctx.console
    if target.replaces and running and isinstance(error, UserError):
        c.warn("Das ging nicht. Ich stelle den alten Stand wieder her …")
        with contextlib.suppress(UserError):
            target.ctx.docker.down()  # what the backup may have started already
    for exchange in reversed(both):
        exchange.undo()
    if running and all(not exchange.moved for exchange in both):
        try:
            target.ctx.docker.compose("up", "-d", *running)
            c.ok("Der alte Stand ist wieder da und läuft.")
        except UserError as problem:
            c.fail(f"Der alte Stand liegt wieder da, startet aber nicht: {problem}")


def _adapt(target: Target, saved: Backup) -> None:
    """Write the files of arr again, with what is different here."""
    ctx, home = target.ctx, target.home
    state, env = home.load_state(), home.env()
    if target.plan:
        state.nas = dict(saved.state.nas)  # ``apply_for_install`` has put it there
    else:
        state.nas = dict(target.share)
    env.update(target.own)
    env.update(
        CONFIG_ROOT=str(target.config),
        MEDIA_ROOT=target.media,
        PUID=str(target.puid),
        PGID=str(target.pgid),
    )
    old, new = _gone(target, saved), prepare.host_ip()
    if old:
        if env.get("MOUSEHOLE_ALLOWED_HOSTS"):
            env["MOUSEHOLE_ALLOWED_HOSTS"] = backup.exchange_addresses(
                env["MOUSEHOLE_ALLOWED_HOSTS"], old, new
            )
        if proxy.LOOPBACK in env.get("ARR_PROXY_IP", "").split(","):
            # The proxy ran on the old server itself: this one must not believe that any longer.
            env["ARR_PROXY_IP"] = backup.exchange_addresses(env["ARR_PROXY_IP"], old, new)
    card = gpu.for_this_server(state.gpu)
    if card != state.gpu:  # a device that is not there would keep Jellyfin from starting
        ctx.console.warn(
            f"Die {gpu.TITLES[state.gpu]}-Grafik des alten Servers gibt es hier nicht. "
            + (
                f"Jellyfin und Tdarr nehmen die {gpu.TITLES[card]}-Grafik; Jellyfin danach "
                "umstellen: arr gpu on"
                if card
                else "Jellyfin und Tdarr starten ohne. Jellyfin danach umstellen: arr gpu off"
            )
        )
        state.gpu = card
    env = prepare.refresh_env(state, home, env)
    install.write_all(ctx, state, env)
    install.ensure_folders(ctx, state, env)
    install.check_compose(ctx)


def _gone(target: Target, saved: Backup) -> List[str]:
    """The addresses of the old server that this one does not have."""
    here = _addresses(target.ctx.docker)
    return [address for address in saved.manifest.addresses if address not in here]


def _replaced(target: Target, both: List[Exchange], start: bool) -> int:
    ctx, c = target.ctx, target.ctx.console
    kept = [str(exchange.kept) for exchange in both if exchange.kept.exists()]
    late = install.wait_for_containers(ctx, ctx.home.load_state().services()) if start else []
    if late:
        c.warn(f"Noch nicht gestartet: {', '.join(late)}. `arr status` und `arr logs <Dienst>`.")
    c.ok("Zurückgespielt." if start else "Zurückgespielt. Starten: arr start")
    if kept:
        c.say("Der Stand von vorher liegt noch da. Wenn alles läuft, kann er weg:")
        c.say(f"  sudo rm -r {' '.join(shlex.quote(path) for path in kept)}")
    _say_button(ctx)
    return 1 if late else 0


def _say_button(ctx: Context) -> None:
    """The systemd unit that waits for the update button is not in a backup."""
    if ctx.home.load_state().updater and not updater.Systemd().serves(ctx.home):
        ctx.console.warn(
            "Auf den Update-Knopf in AudioARR und Filmarr hört hier noch niemand. Einschalten: "
            "sudo arr updater on"
        )


def _moved_in(target: Target, saved: Backup, start: bool) -> int:
    """The first start on this server, unless something is missing for it."""
    ctx, c = target.ctx, target.ctx.console
    state, env = ctx.home.load_state(), ctx.home.env()
    missing = _missing_media(saved, target.media)
    if missing:
        start = False
        c.warn(
            f"Die Medien sind noch nicht da: {', '.join(missing)}. Deshalb startet noch nichts: "
            "Jellyfin, Radarr und die anderen hielten sonst alles für gelöscht."
        )
    running = start and _first_start(ctx, state, env)
    if running:
        c.head("Fertig. So erreichst du alles")
        for line in cmd._url_lines(state, prepare.host_ip(), env):
            c.say("  " + line)
    else:
        c.head("Ausgepackt, aber nicht gestartet")
        if missing:
            source = (saved.manifest.addresses or ["ALTER-SERVER"])[0]
            old = shlex.quote((saved.env.get("MEDIA_ROOT") or target.media).rstrip("/") + "/")
            new = shlex.quote(target.media.rstrip("/") + "/")
            c.say("  Medien kopieren (oder die Festplatte dort einhängen):")
            c.say(f"  sudo rsync -aH --numeric-ids --info=progress2 BENUTZER@{source}:{old} {new}")
        c.say("  Dann: sudo arr start")
    todo = _todo(target, saved, state, env)
    if todo:
        c.say("")
        c.say("Was außerhalb von arr noch auf den alten Server zeigt:")
        for text in todo:
            c.say(f"  - {text}")
    _say_button(ctx)
    c.say("")
    c.say(
        "Läuft hier alles, auf dem alten Server `arr destroy` (entfernt nur die Container). Die "
        "Sicherung enthält Passwörter: löschen oder gut verwahren."
    )
    return 0 if running or not start else 1


def _first_start(ctx: Context, state: State, env: Dict[str, str]) -> bool:
    """False if it did not work: what is unpacked stays, only the start is to be done again."""
    c = ctx.console
    try:
        install.check_vpn(state, env)
        install.check_settings(state, env)
        install.check_app_images(ctx, state, env)
        c.head("Images laden und starten")
        ctx.docker.compose("pull", "--ignore-pull-failures")
        ctx.docker.compose("up", "-d")
    except UserError as error:
        c.fail(str(error))
        return False
    late = install.wait_for_containers(ctx, state.services())
    if late:
        c.warn(f"Noch nicht gestartet: {', '.join(late)}. `arr status`, `arr logs <Dienst>`.")
    return True


def _missing_media(saved: Backup, media: str) -> List[str]:
    """What the old server had in its media folder and this one does not (a backup without a
    manifest cannot say: then something has to be there at all)."""
    if saved.manifest.format:
        return [sub for sub in saved.manifest.media if not _filled(Path(media) / sub)]
    names = [sub for n in saved.state.services() for sub in prepare.MEDIA_DIRS.get(n, [])]
    wanted = [sub for sub in names if not sub.startswith("downloads")]
    return [media] if wanted and not any(_filled(Path(media) / sub) for sub in wanted) else []


def _todo(target: Target, saved: Backup, state: State, env: Dict[str, str]) -> List[str]:
    """What arr cannot change, because it is not on this server or belongs to the person."""
    old, new = _gone(target, saved), prepare.host_ip()
    found = []
    if state.proxy == proxy.CADDY_MODE and old:
        found.append(
            f"DNS und Router: die Namen unter {env.get('ARR_DOMAIN') or 'deiner Domain'} und die "
            f"Ports 80 und 443 gehören jetzt zu {new}."
        )
    elif state.proxy == proxy.EXTERNAL and old:
        if proxy.LOOPBACK in env.get("ARR_PROXY_IP", "").split(","):
            found.append(
                "Dein Proxy lief auf dem alten Server selbst. Zieht er mit um, passt alles; bleibt "
                f"er dort, sag es arr: `arr proxy set --ip {old[0]}`."
            )
        found.append(f"In deinem Proxy steht als Ziel noch {old[0]}: dort {new} eintragen.")
    if NEWT in state.services():
        found.append(
            "Pangolin: nichts zu tun, Newt meldet sich von hier. Nur wenn er auf dem alten Server "
            "noch läuft, wechseln sich beide ab."
        )
    if "beszel-agent" in state.services() and old:
        found.append(f"Beszel: im Hub die Adresse des Systems auf {new} ändern.")
    found += _still_old(target, saved, old, env)
    if saved.manifest.left_out:
        found.append(
            "Deine eigenen Dienste: nicht in der Sicherung waren "
            f"{', '.join(saved.manifest.left_out)}. Vom alten Server kopieren."
        )
    return found


def _still_old(target: Target, saved: Backup, old: List[str], env: Dict[str, str]) -> List[str]:
    """Addresses and folders of the old server in settings that are not arr's to change."""
    found = []
    where = backup.mentions(target.config, old)
    if where:
        shown = ", ".join(where[:6]) + (f" und {len(where) - 6} weitere" if len(where) > 6 else "")
        found.append(f"In den Einstellungen der Dienste steht noch {', '.join(old)}: {shown}.")
    before = saved.env
    changed = [
        (path, now)
        for path, now in (
            (before.get("MEDIA_ROOT", ""), target.media),
            (before.get("CONFIG_ROOT", ""), str(target.config)),
            (saved.manifest.home, str(target.home.path)),
        )
        if path and path != now
    ]
    texts = {target.home.custom_file.name: ""}
    with contextlib.suppress(OSError):
        texts[target.home.custom_file.name] = target.home.custom_file.read_text(encoding="utf-8")
    texts[".env"] = "\n".join(
        value for key, value in env.items() if key not in ("MEDIA_ROOT", "CONFIG_ROOT")
    )
    for name, text in texts.items():
        paths = []
        for path, _now in sorted(changed, key=lambda pair: -len(pair[0])):
            if path in text:  # /opt/arr/config, and /opt/arr only if it stands there by itself
                paths.append(path)
                text = text.replace(path, "")
        addresses = [a for a in old if backup.address_pattern([a]).search(text.encode())]
        if paths or addresses:
            found.append(f"In {target.home.path / name} steht noch {', '.join(paths + addresses)}.")
    return found
