"""``arr nas``: the assistant that mounts a NAS share as the media folder, and the commands around
it (status, check, mount again, remove). ``arr install`` asks the same questions when the media
are on a NAS.

What the assistant does, in this order: ask (protocol, address, share, login, folder), show what
it will change and ask once more, install the helper program if it is missing, mount as a test,
and only after that write ``/etc/fstab``, the login file and, if wanted, a drop-in that makes
Docker wait for the NAS. Then it checks that the services' user can write there.
"""

from __future__ import annotations

import argparse
import contextlib
import os
import shutil
import tempfile
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from arrcli import gate, install, nas, prepare
from arrcli.config import State
from arrcli.context import Context
from arrcli.nas import EXTERN, NFS, SMB, Plan, System
from arrcli.ui import Console, UserError

ACTIONS = ["setup", "status", "check", "mount", "remove"]
DEFAULT_MOUNT = "/srv/media"

DROPIN_TEXT = """\
# Von arr verwaltet (arr nas). Docker startet erst, wenn das NAS eingebunden ist: ohne dieses
# Stück würden die Dienste bei einem Neustart in einen leeren Ordner schreiben, wenn das NAS
# später als der Server hochkommt. Weg damit: arr nas remove
[Unit]
RequiresMountsFor={mount}
"""


def system_for() -> System:
    """The host this runs on; tests replace this function."""
    return System()


def add_arguments(parser: argparse.ArgumentParser) -> None:
    """The flags for the questions of the assistant, for ``arr nas`` and ``arr install``. The
    password is never a flag: ``ARR_NAS_PASSWORD``."""
    parser.add_argument(
        "--nas",
        metavar="ADRESSE",
        help="das NAS: nfs://192.168.1.10/volume1/media oder smb://nas/medien "
        "(Passwort: Umgebungsvariable ARR_NAS_PASSWORD)",
    )
    parser.add_argument("--nas-user", metavar="NAME", help="SMB: Benutzer am NAS (ohne: Gast)")
    parser.add_argument("--nas-domain", metavar="DOMÄNE", help="SMB: Domäne oder Arbeitsgruppe")
    parser.add_argument(
        "--nas-options",
        metavar="OPTIONEN",
        help="weitere Mount-Optionen, getrennt mit Komma (zum Beispiel vers=3.0)",
    )
    parser.add_argument(
        "--nas-docker-wait",
        choices=["yes", "no"],
        help="Docker erst starten, wenn das NAS eingebunden ist (Vorgabe: yes)",
    )


def args(**values: object) -> argparse.Namespace:
    """The arguments of ``arr nas`` with everything unset (for the screen, which calls it)."""
    base = dict(
        action=None, nas=None, nas_user=None, nas_domain=None, nas_options=None,
        nas_docker_wait=None, mount=None, puid=None, pgid=None,
    )  # fmt: skip
    base.update(values)
    return argparse.Namespace(**base)


# --- the questions -----------------------------------------------------------------------------


def _owner(ctx: Context, a: argparse.Namespace) -> Tuple[int, int]:
    """Who runs the services: from ``.env`` if arr is set up, else the flags, else the person
    who ran sudo."""
    env = ctx.home.env() if ctx.home.installed() else {}
    puid, pgid = getattr(a, "puid", None), getattr(a, "pgid", None)
    if puid is None and env.get("PUID", "").isdigit():
        puid = int(env["PUID"])
    if pgid is None and env.get("PGID", "").isdigit():
        pgid = int(env["PGID"])
    if puid is None or pgid is None:
        _, found_uid, found_gid = prepare.detect_owner("")
        puid = found_uid if puid is None else puid
        pgid = found_gid if pgid is None else pgid
    return int(puid), int(pgid)


def _ask_protocol(c: Console) -> str:
    c.say("Wie ist das NAS erreichbar?")
    c.say("  1) NFS: Linux-Freigabe (Synology, TrueNAS, Unraid …); schnell, Hardlinks gehen")
    c.say("  2) SMB: Windows-Freigabe, kann fast jedes NAS (auch Fritz!Box); Hardlinks meist nicht")
    c.say("  3) Ist schon eingebunden (zum Beispiel vom Proxmox-Host durchgereicht): nur prüfen")
    while True:
        answer = c.ask("Nummer", "1")
        if answer in ("1", "2", "3"):
            return {"1": NFS, "2": SMB, "3": EXTERN}[answer]
        c.warn("Bitte 1, 2 oder 3 schreiben.")


def _ask_host(c: Console, system: System, protocol: str) -> str:
    port = nas.PORTS[protocol]
    while True:
        text = c.ask("Adresse des NAS (Name oder IP, zum Beispiel 192.168.1.10)")
        if not nas.HOST.match(text):
            c.warn("Das ist kein Name und keine IPv4-Adresse (IPv6 bitte über einen Namen).")
            continue
        problem = system.connect(text, port)
        if not problem:
            c.ok(f"{text} antwortet (Port {port}).")
            return text
        c.warn(problem)
        if c.confirm("Trotzdem mit dieser Adresse weitermachen?", default=False):
            return text


def _ask_share(c: Console, system: System, plan: Plan) -> None:
    """The share (SMB) or export (NFS): listed if the NAS tells, else typed."""
    if plan.protocol == NFS:
        found = nas.list_nfs_exports(system, plan.host)
        hint = "Pfad wie am NAS, zum Beispiel /volume1/media (Synology) oder /mnt/tank/media"
    else:
        found = nas.list_smb_shares(system, plan.host, plan.user, plan.password)
        hint = "Name der Freigabe, zum Beispiel medien (ein Ordner darin: medien/filme)"
    if found:
        c.say("Das NAS bietet an:")
        for number, name in enumerate(found, start=1):
            c.say(f"  {number}) {name}")
    else:
        c.dim(
            "  Die Freigaben ließen sich nicht auflisten (das NAS sagt sie nicht, oder showmount "
            "beziehungsweise smbclient fehlt): bitte von Hand eintragen."
        )
    c.dim(f"  {hint}")
    while True:
        answer = c.ask("Nummer oder Name der Freigabe")
        if answer.isdigit() and found and 1 <= int(answer) <= len(found):
            answer = found[int(answer) - 1]
        try:
            text = f"{plan.host}:{answer}" if plan.protocol == NFS else f"//{plan.host}/{answer}"
            plan.path = nas.parse_address(text).path
            return
        except UserError as error:
            c.warn(str(error))


def _docker_wait(ctx: Context, system: System, a: argparse.Namespace) -> bool:
    c = ctx.console
    if not system.which("systemctl"):
        return False
    given = getattr(a, "nas_docker_wait", None)
    if given:
        return given == "yes"
    if not c.interactive:
        return True
    c.say("")
    c.say(
        "Startet der Server schneller als das NAS, sehen die Dienste einen leeren Ordner und "
        "schreiben dort hinein. arr kann Docker deshalb erst starten lassen, wenn das NAS da ist."
    )
    c.dim("  Ist das NAS beim Hochfahren nicht da, bleibt Docker dann aus, bis es eingebunden ist.")
    return c.confirm("Docker erst nach dem NAS starten?", default=True)


def ask_plan(ctx: Context, system: System, a: argparse.Namespace, default_mount: str) -> Plan:
    """What to mount: from the flags (``--nas …``), else asked. Raises ``UserError`` if it cannot
    be asked (no terminal) and the flags are not enough."""
    c = ctx.console
    given = getattr(a, "nas", None) or ""
    if given:
        address = nas.parse_address(given)
        plan = Plan(
            address.protocol, address.host, address.path, nas.check_mount_path(default_mount)
        )
        plan.user = getattr(a, "nas_user", None) or ""
        plan.domain = getattr(a, "nas_domain", None) or ""
        plan.options = getattr(a, "nas_options", None) or ""
        plan.password = os.environ.get("ARR_NAS_PASSWORD", "")
        if plan.protocol == SMB and plan.user and not plan.password:
            if not c.interactive:
                raise UserError(
                    "Für SMB mit Benutzer fehlt das Passwort: Umgebungsvariable ARR_NAS_PASSWORD "
                    "(nie als Befehlszeilen-Option)."
                )
            plan.password = c.ask("Passwort am NAS", secret=True)
        problem = system.connect(plan.host, nas.PORTS[plan.protocol])
        if problem:
            raise UserError(problem)
    elif c.interactive:
        plan = _ask_everything(ctx, system, a, default_mount)
    else:
        raise UserError(
            "Welches NAS? Mit --nas ADRESSE sagen (ohne Terminal fragt arr nicht). "
            + nas.ADDRESS_HELP
        )
    nas.extra_options(plan.options)
    plan.docker_wait = plan.protocol != EXTERN and _docker_wait(ctx, system, a)
    return plan


def _ask_everything(
    ctx: Context, system: System, a: argparse.Namespace, default_mount: str
) -> Plan:
    c = ctx.console
    c.head("NAS einbinden")
    c.say(
        "arr hängt eine Freigabe deines NAS als Medienordner ein (die Filme, Serien und "
        "Hörbücher liegen dann dort). Die Einstellungen der Dienste bleiben auf diesem Server."
    )
    c.dim("  Downloads und Medien gehören auf dieselbe Freigabe: nur dann gehen Hardlinks.")
    c.say("")
    protocol = _ask_protocol(c)
    plan = Plan(protocol)
    if protocol != EXTERN:
        plan.host = _ask_host(c, system, protocol)
        if protocol == SMB:
            plan.user = c.ask("Benutzer am NAS (Enter: als Gast, ohne Anmeldung)")
            if plan.user:
                plan.password = c.ask("Passwort", secret=True)
        _ask_share(c, system, plan)
    while True:
        try:
            plan.mount = nas.check_mount_path(
                c.ask("Wohin einbinden? Das wird der Medienordner", default_mount)
            )
            break
        except UserError as error:
            c.warn(str(error))
    plan.domain = getattr(a, "nas_domain", None) or ""
    plan.options = getattr(a, "nas_options", None) or ""
    return plan


def install_plan(ctx: Context, a: argparse.Namespace) -> Optional[Plan]:
    """``arr install``: does this installation have its media on a NAS? From ``--nas``, else
    asked (with a terminal, and only if ``--media-dir`` did not already say where the media
    are). None: no."""
    c = ctx.console
    media = getattr(a, "media_dir", None)
    if not getattr(a, "nas", None) and (
        media
        or not c.interactive
        or not c.confirm("Liegen die Medien auf einem NAS (Netzwerkfreigabe)?", default=False)
    ):
        return None
    return ask_plan(ctx, system_for(), a, media or DEFAULT_MOUNT)


# --- the same NAS on another server (arr backup, arr restore) -------------------------------------


def for_backup(state: State) -> Tuple[Dict[str, object], str]:
    """How the NAS is mounted here, for a server that is to do the same: what ``arr.json`` does not
    say, and the login (empty without one, or if only root can read it)."""
    if not state.nas or state.nas.get("protocol") == EXTERN:
        return {}, ""
    system = system_for()
    line = nas.fstab_block_of(_read_fstab(system)) or ""
    fields = line.split()
    more = {
        "options": nas.own_options(fields[3]) if len(fields) > 3 else "",
        "docker_wait": system.dropin.exists(),
        "login": system.credentials.exists(),
    }
    return more, _read_credentials(system) or ""


def plan_from_backup(
    ctx: Context, a: argparse.Namespace, share: Dict[str, str], more: Dict[str, object], login: str
) -> Plan:
    """The NAS of the old server for this one. The login comes with the backup; where it does not
    (an older one), it is asked for like in ``arr nas setup``."""
    if share.get("protocol") == EXTERN:
        return Plan(EXTERN, mount=share.get("mount", ""))
    known = nas.read_login(login)
    if share.get("protocol") == SMB and not known and more.get("login", True):
        c = ctx.console
        if not getattr(a, "nas_user", None) and c.interactive:
            a.nas_user = c.ask("Benutzer am NAS (Enter: als Gast, ohne Anmeldung)")
        a.nas = share.get("source", "")
        return ask_plan(ctx, system_for(), a, share.get("mount", ""))
    address = nas.parse_address(share.get("source", ""))
    return Plan(
        address.protocol, address.host, address.path, nas.check_mount_path(share.get("mount", "")),
        user=known.get("username", ""), password=known.get("password", ""),
        domain=known.get("domain", ""), options=str(more.get("options") or ""),
        docker_wait=bool(more.get("docker_wait", True)) and bool(system_for().which("systemctl")),
    )  # fmt: skip


# --- doing it ----------------------------------------------------------------------------------


def _need_root(system: System, what: str) -> None:
    if not system.is_root():
        raise UserError(f"{what} geht nur als root: mit `sudo arr nas …` noch einmal.")


def _read_fstab(system: System) -> str:
    try:
        return system.fstab.read_text(encoding="utf-8")
    except FileNotFoundError:
        return ""
    except OSError as error:
        raise UserError(f"{system.fstab} ist nicht lesbar: {error}") from None


def _write_fstab(system: System, text: str) -> None:
    """Replace ``/etc/fstab`` in one step (same owner and mode), after saving a copy next to it."""
    path = system.fstab
    try:
        if path.exists():
            shutil.copy2(path, str(path) + ".arr-backup")
        tmp = path.with_name(path.name + ".arr-new")
        tmp.write_text(text, encoding="utf-8")
        if path.exists():
            shutil.copymode(path, tmp)
            info = path.stat()
            with contextlib.suppress(OSError):
                os.chown(tmp, info.st_uid, info.st_gid)
        else:
            tmp.chmod(0o644)
        os.replace(tmp, path)
    except OSError as error:
        raise UserError(f"{path} ließ sich nicht schreiben: {error}") from None


def _write_credentials(system: System, plan: Plan) -> None:
    for value in (plan.user, plan.password, plan.domain):
        if "\n" in value or "\r" in value:
            raise UserError("Benutzer, Passwort und Domäne dürfen keinen Zeilenumbruch enthalten.")
    text = nas.login_text(plan)
    system.etc.mkdir(parents=True, exist_ok=True)
    path = system.credentials
    handle = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)  # 0600 from byte one
    with os.fdopen(handle, "w", encoding="utf-8") as out:
        out.write(text)
    path.chmod(0o600)


def _read_credentials(system: System) -> Optional[str]:
    try:
        return system.credentials.read_text(encoding="utf-8")
    except OSError:
        return None


def _restore_credentials(system: System, previous: Optional[str]) -> None:
    """Put the login file back as it was before this try (or remove it if there was none)."""
    with contextlib.suppress(OSError):
        if previous is None:
            system.credentials.unlink()
        else:
            handle = os.open(system.credentials, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(handle, "w", encoding="utf-8") as out:
                out.write(previous)


def ensure_helper(ctx: Context, system: System, protocol: str) -> None:
    """``mount.nfs`` / ``mount.cifs`` must exist; offer to install the package that has it."""
    c = ctx.console
    if system.which(nas.HELPERS[protocol]):
        return
    package = nas.helper_package(system, protocol)
    c.warn(
        f"Es fehlt das Programm {nas.HELPERS[protocol]}"
        + (f" (Paket {package})." if package else ".")
    )
    if not package or not c.confirm(f"Paket {package} jetzt installieren?", default=True):
        raise UserError(
            f"Ohne {nas.HELPERS[protocol]} lässt sich das NAS nicht einbinden. "
            + (f"Installieren: das Paket {package}." if package else "")
        )
    problem = nas.install_helper(system, protocol)
    if problem:
        raise UserError(f"Die Installation von {package} ist fehlgeschlagen:\n{problem}")
    if not system.which(nas.HELPERS[protocol]):
        raise UserError(f"{package} ist installiert, aber {nas.HELPERS[protocol]} fehlt weiter.")
    c.ok(f"{package} installiert.")


def show_plan(ctx: Context, system: System, plan: Plan, puid: int, pgid: int) -> None:
    c = ctx.console
    c.head("Das passiert")
    if plan.protocol == EXTERN:
        c.say(f"  {plan.mount} ist schon eingebunden: arr prüft es und merkt es sich.")
        c.say("  Eingebunden wird nichts, und /etc/fstab bleibt, wie es ist.")
        return
    options = nas.mount_options(plan, system.credentials, puid, pgid)
    c.say(f"  NAS:          {plan.source}  ({nas.PROTOCOL_TITLES[plan.protocol]})")
    c.say(f"  Eingebunden:  {plan.mount}  (das ist der Medienordner)")
    c.say(f"  /etc/fstab:   ein Block von arr: {nas.fstab_line(plan, options)}")
    if plan.protocol == SMB and plan.user:
        c.say(f"  Passwort:     in {system.credentials} (nur root darf es lesen), nicht in fstab")
    if plan.docker_wait:
        c.say(f"  Docker:       wartet auf {plan.mount} ({system.dropin})")
    c.say(f"  Dateien:      erscheinen für die Dienste als {puid}:{pgid}")


def apply(ctx: Context, system: System, plan: Plan, puid: int, pgid: int) -> None:
    """Mount, then write the files. Raises ``UserError`` and changes nothing that stays behind
    if the mount does not work."""
    c = ctx.console
    if plan.protocol == EXTERN:
        _adopt(ctx, system, plan)
        return
    _need_root(system, "Das Einbinden")
    ensure_helper(ctx, system, plan.protocol)
    mount = plan.mount
    old = _read_fstab(system)
    other = nas.other_entry_for(old, mount)
    if other:
        raise UserError(
            f"In {system.fstab} steht schon ein Eintrag für {mount}:\n    {other}\nEntweder ihn "
            "entfernen und arr das Einbinden überlassen, oder im Assistenten „Ist schon "
            "eingebunden“ wählen (dann beobachtet arr ihn nur)."
        )
    options = nas.mount_options(plan, system.credentials, puid, pgid)
    line = nas.fstab_line(plan, options)

    previous = _read_credentials(system)
    login = plan.protocol == SMB and bool(plan.user)
    mounted_now = False
    try:
        if login:
            _write_credentials(system, plan)
        here = next((m for m in system.mounts() if os.path.normpath(m.mountpoint) == mount), None)
        if here is not None:
            if here.source.rstrip("/") != plan.source.rstrip("/") or not (
                here.fstype.startswith(nas.FSTYPES[plan.protocol])
                or here.fstype in ("nfs4", "smb3", "cifs")
            ):
                raise UserError(
                    f"Auf {mount} ist schon etwas anderes eingebunden: {here.describe()}. Erst "
                    f"aushängen (`sudo umount {mount}`) oder einen anderen Ordner wählen."
                )
            c.ok(f"{plan.source} ist schon auf {mount} eingebunden.")
        else:
            _test_mount(ctx, system, plan, line, mount)
            mounted_now = True
    except UserError:
        if login:  # the login of a try that failed is not kept; an older one comes back
            _restore_credentials(system, previous)
        raise
    if not login and previous is not None:
        with contextlib.suppress(OSError):
            system.credentials.unlink()  # a guest share or NFS: an old login would only linger

    try:
        _write_fstab(system, nas.fstab_with_block(old, line))
        _write_dropin(system, plan)
    except UserError:
        if mounted_now:
            c.warn(f"{plan.source} bleibt bis zum Neustart auf {mount} eingebunden.")
        raise
    if system.which("systemctl"):
        result = system.run(["systemctl", "daemon-reload"], timeout=30)
        if result.rc != 0:
            c.warn("`systemctl daemon-reload` schlug fehl: " + (result.text or str(result.rc)))
    c.ok(f"Eingetragen: {system.fstab} (Sicherung: {system.fstab}.arr-backup).")


def _write_dropin(system: System, plan: Plan) -> None:
    dropin = system.dropin
    try:
        if plan.docker_wait:
            dropin.parent.mkdir(parents=True, exist_ok=True)
            dropin.write_text(DROPIN_TEXT.format(mount=plan.mount), encoding="utf-8")
        elif dropin.exists():
            dropin.unlink()
    except OSError as error:
        raise UserError(f"{dropin} ließ sich nicht schreiben: {error}") from None


def _test_mount(ctx: Context, system: System, plan: Plan, line: str, mount: str) -> None:
    """Mount with exactly the options the fstab line has, using the line from a file of its own
    (``mount -T``): /etc/fstab is not touched until this worked."""
    c = ctx.console
    path = Path(mount)
    if path.is_dir() and any(path.iterdir()):
        c.warn(
            f"In {mount} liegen schon Dateien auf diesem Server. Nach dem Einbinden sind sie "
            "nicht zu sehen (sie bleiben auf der Platte, werden aber verdeckt)."
        )
        if not c.confirm("Trotzdem dort einbinden?", default=False):
            raise UserError(f"Abgebrochen. Anderen Ordner wählen oder {mount} erst leeren.")
    try:
        path.mkdir(parents=True, exist_ok=True)
    except OSError as error:
        raise UserError(f"Der Ordner {mount} lässt sich nicht anlegen: {error}") from None
    c.say(f"Binde {plan.source} ein …")
    with tempfile.TemporaryDirectory(prefix="arr-nas-") as folder:
        table = Path(folder) / "fstab"
        table.write_text(line + "\n", encoding="utf-8")
        result = system.run(["mount", "-T", str(table), mount], timeout=90)
    if result.rc != 0:
        c.fail(result.text or f"mount schlug fehl (Code {result.rc})")
        for hint in nas.explain_mount_error(result.text, plan.protocol, system.container()):
            c.say(f"  → {hint}")
        raise UserError("Das NAS ließ sich nicht einbinden. In /etc/fstab wurde nichts geändert.")
    c.ok(f"Eingebunden: {plan.source} auf {mount}.")


def _adopt(ctx: Context, system: System, plan: Plan) -> None:
    mount = plan.mount
    here = next((m for m in system.mounts() if os.path.normpath(m.mountpoint) == mount), None)
    if here is None:
        raise UserError(
            f"Auf {mount} ist nichts eingebunden. Erst das NAS (oder den Ordner) dort einbinden, "
            "zum Beispiel auf dem Proxmox-Host, dann `arr nas` noch einmal."
        )
    plan.host, plan.path = "", ""
    ctx.console.ok(f"{mount} ist eingebunden: {here.describe()}.")
    if not here.network:
        ctx.console.warn(
            "Das sieht nicht nach einem Netzlaufwerk aus. Für arr ist das in Ordnung; es sorgt "
            "nur dafür, dass die Dienste nicht starten, solange dort nichts eingebunden ist."
        )


def report(ctx: Context, checks: List[nas.Check]) -> bool:
    """Print the checks; True if none is a problem."""
    c = ctx.console
    good = True
    for check in checks:
        if check.ok is True:
            c.ok(check.text)
        elif check.ok is False:
            good = False
            c.fail(check.text)
        else:
            c.warn(check.text)
    return good


def apply_for_install(
    ctx: Context, plan: Plan, puid: int, pgid: int, state: State, config_root: str
) -> None:
    """Mount (or adopt) for ``arr install``, check that the services can write there, and put it
    in ``state`` so that ``arr`` refuses to start containers while the NAS is missing."""
    system = system_for()
    apply(ctx, system, plan, puid, pgid)
    if not report(ctx, nas.run_checks(system, plan.mount, config_root, puid, pgid)):
        raise UserError(
            "Das NAS ist eingebunden, aber so geht es noch nicht. Das Problem am NAS beheben und "
            "denselben Befehl noch einmal starten (das Einbinden ist erledigt)."
        )
    state.nas = plan.state_entry(_source_of(system, plan.mount))


def _source_of(system: System, mount: str) -> str:
    here = next((m for m in system.mounts() if os.path.normpath(m.mountpoint) == mount), None)
    return here.source if here else ""


# --- the commands ------------------------------------------------------------------------------


def cmd_nas(ctx: Context, a: argparse.Namespace) -> int:
    system = system_for()
    action = a.action
    if action is None:
        action = "status" if _configured(ctx, system) else "setup"
    if action == "setup":
        return _setup(ctx, system, a)
    if action == "status":
        return _status(ctx, system)
    if action == "check":
        return _check(ctx, system, a)
    if action == "mount":
        return _mount_again(ctx, system)
    return _remove(ctx, system)


def _configured(ctx: Context, system: System) -> bool:
    if ctx.home.installed() and ctx.home.load_state().nas:
        return True
    return nas.fstab_block_of(_read_fstab(system)) is not None


def _setup(ctx: Context, system: System, a: argparse.Namespace) -> int:
    c = ctx.console
    gate.require_single(ctx.home.path, "ein anderer Medienordner")
    installed = ctx.home.installed()
    state = ctx.home.load_state() if installed else State()
    env = ctx.home.env() if installed else {}
    old_media = env.get("MEDIA_ROOT", "")
    default_mount = getattr(a, "mount", None) or old_media or DEFAULT_MOUNT
    plan = ask_plan(ctx, system, a, default_mount)
    puid, pgid = _owner(ctx, a)
    show_plan(ctx, system, plan, puid, pgid)
    if c.interactive and not c.confirm("So einrichten?", default=True):
        c.say("Abgebrochen.")
        return 1
    apply(ctx, system, plan, puid, pgid)
    config_root = env.get("CONFIG_ROOT") or str(ctx.home.path / "config")
    c.head("Prüfung")
    good = report(ctx, nas.run_checks(system, plan.mount, config_root, puid, pgid))
    if not good:
        c.say("")
        c.say("Eingebunden ist es. arr merkt es sich erst, wenn die Prüfung nichts mehr bemängelt.")
        return 1
    if not installed:
        c.say("")
        c.say(f"Weiter mit: arr install --media-dir {plan.mount}")
        return 0
    state.nas = plan.state_entry(_source_of(system, plan.mount))
    ctx.home.save_state(state)
    moved = bool(old_media) and old_media != plan.mount
    env["MEDIA_ROOT"] = plan.mount
    if moved:
        c.warn(
            f"Der Medienordner ist jetzt {plan.mount} (vorher {old_media}). Was dort lag, ist "
            f"nicht mitgekommen: kopieren mit `rsync -a {old_media}/ {plan.mount}/`."
        )
    env = prepare.refresh_env(state, ctx.home, env)
    install.write_all(ctx, state, env)
    install.ensure_folders(ctx, state, env)
    install.check_compose(ctx)
    _restart_offer(ctx, state, moved)
    return 0


def _restart_offer(ctx: Context, state: State, moved: bool) -> None:
    """Containers keep the folder they saw when they started: after the NAS came in they have to
    start again to see it."""
    c = ctx.console
    try:
        running = ctx.docker.running()
    except UserError:
        running = []
    if not running:
        c.say("Die Dienste laufen nicht: `arr start` startet sie mit dem NAS.")
        return
    c.say("Die laufenden Dienste sehen das NAS erst, wenn sie neu starten.")
    if c.confirm("Jetzt alle Dienste neu starten?", default=True):
        ctx.docker.compose("stop")
        ctx.docker.compose("up", "-d")
        c.ok("Neu gestartet.")
    else:
        c.say(
            "Später: arr restart" + (" (die Container werden dabei neu erstellt)" if moved else "")
        )


def _target(ctx: Context, system: System) -> Tuple[State, dict, str]:
    """State, ``.env`` and the folder of the NAS (from arr.json, else arr's fstab block, else the
    media folder)."""
    installed = ctx.home.installed()
    state = ctx.home.load_state() if installed else State()
    env = ctx.home.env() if installed else {}
    mount = state.nas.get("mount", "") if state.nas else ""
    if not mount:
        line = nas.fstab_block_of(_read_fstab(system)) or ""
        fields = line.split()
        mount = nas.fstab_unescape(fields[1]) if len(fields) >= 2 else ""
    return state, env, mount or env.get("MEDIA_ROOT", "")


def _yes(flag: bool) -> str:
    return "ja" if flag else "nein"


def _status(ctx: Context, system: System) -> int:
    c = ctx.console
    state, _env, mount = _target(ctx, system)
    if not mount:
        c.say("arr hat noch kein NAS eingebunden. Der Assistent: arr nas setup")
        return 0
    mounts = system.mounts()
    here = nas.mount_of(mount, mounts)
    exact = next((m for m in mounts if os.path.normpath(m.mountpoint) == mount), None)
    c.say(f"Medienordner:   {mount}")
    c.say(f"Liegt auf:      {here.describe() if here else 'unbekannt'}")
    if state.nas:
        c.say(f"Von arr:        {nas.PROTOCOL_TITLES.get(state.nas.get('protocol', ''), '?')}"
              f" {state.nas.get('source', '')}")  # fmt: skip
    block = nas.fstab_block_of(_read_fstab(system))
    c.say(f"In fstab:       {_yes(block is not None)}" + (" (Block von arr)" if block else ""))
    c.say(f"Docker wartet:  {_yes(system.dropin.exists())}")
    if exact is not None:
        c.ok("Eingebunden.")
    elif state.nas or block is not None:
        c.fail(
            "NICHT eingebunden. Einbinden: `sudo arr nas mount`. Solange startet arr keine Dienste."
        )
    else:
        c.warn(f"Auf {mount} ist nichts eingebunden.")
    try:
        usage = shutil.disk_usage(mount)
        c.say(f"Frei:           {nas.size_text(usage.free)} von {nas.size_text(usage.total)}")
    except OSError:
        pass
    c.dim("Genauer prüfen (schreiben, Hardlinks): arr nas check")
    return 0 if exact is not None or not (state.nas or block) else 1


def _check(ctx: Context, system: System, a: argparse.Namespace) -> int:
    c = ctx.console
    _state, env, mount = _target(ctx, system)
    if not mount:
        raise UserError(
            "Welcher Ordner? arr ist nicht eingerichtet: `arr nas setup` oder `arr install`."
        )
    puid, pgid = _owner(ctx, a)
    config_root = env.get("CONFIG_ROOT") or str(ctx.home.path / "config")
    c.head(f"Prüfung von {mount}")
    return 0 if report(ctx, nas.run_checks(system, mount, config_root, puid, pgid)) else 1


def _mount_again(ctx: Context, system: System) -> int:
    c = ctx.console
    state, _env, mount = _target(ctx, system)
    if state.nas.get("protocol") == EXTERN:
        raise UserError(
            f"{mount} bindet bei dir der Host oder etwas Eigenes ein; arr kann das nicht."
        )
    if not mount or (not state.nas and nas.fstab_block_of(_read_fstab(system)) is None):
        raise UserError("arr hat kein NAS eingerichtet: `arr nas setup`.")
    _need_root(system, "Das Einbinden")
    if nas.is_mounted(system, mount):
        c.ok(f"{mount} ist schon eingebunden.")
    else:
        result = system.run(["mount", mount], timeout=90)
        if result.rc != 0:
            c.fail(result.text or f"mount schlug fehl (Code {result.rc})")
            protocol = state.nas.get("protocol", NFS) if state.nas else NFS
            for hint in nas.explain_mount_error(result.text, protocol, system.container()):
                c.say(f"  → {hint}")
            return 1
        c.ok(f"{mount} eingebunden.")
    if system.dropin.exists() and system.which("systemctl"):
        active = system.run(["systemctl", "is-active", "docker"], timeout=15)
        if active.stdout.strip() != "active":
            started = system.run(["systemctl", "start", "docker"], timeout=120)
            if started.rc == 0:
                c.ok("Docker gestartet (er hatte auf das NAS gewartet).")
            else:
                c.warn("Docker ließ sich nicht starten: " + started.text)
    c.say("Dienste, die schon liefen, sehen das NAS erst nach `arr restart`.")
    return 0


def _remove(ctx: Context, system: System) -> int:
    c = ctx.console
    gate.require_single(ctx.home.path, "das NAS zu entfernen")
    state, _env, mount = _target(ctx, system)
    text = _read_fstab(system)
    block = nas.fstab_block_of(text)
    if not state.nas and block is None and not system.dropin.exists():
        raise UserError("Es gibt nichts zu entfernen: arr hat hier kein NAS eingerichtet.")
    if state.nas.get("protocol") != EXTERN:
        _need_root(system, "Das Entfernen")
    if ctx.home.installed():
        try:
            running = ctx.docker.running()
        except UserError:
            running = []
        if running:
            raise UserError(
                "Es laufen noch Dienste. Erst `arr stop`, sie würden sonst ins Leere schreiben."
            )
    c.say(f"Entfernt wird die Einrichtung des NAS für {mount}: der Block in {system.fstab}, die")
    c.say("Zugangsdaten und Dockers Warten. Die Dateien auf dem NAS bleiben unberührt.")
    if not c.confirm("Entfernen?", default=False):
        c.say("Abgebrochen.")
        return 1
    if block is not None:
        _write_fstab(system, nas.fstab_without_block(text))
    for path in (system.credentials, system.dropin):
        with contextlib.suppress(OSError):
            path.unlink()
    with contextlib.suppress(OSError):
        system.dropin.parent.rmdir()  # the folder of the drop-in, if nothing else is in it
    if system.which("systemctl"):
        system.run(["systemctl", "daemon-reload"], timeout=30)
    own_mount = state.nas.get("protocol") != EXTERN and mount and nas.is_mounted(system, mount)
    if own_mount and c.confirm(f"{mount} jetzt auch aushängen?", default=True):
        result = system.run(["umount", mount], timeout=60)
        if result.rc == 0:
            c.ok(f"{mount} ausgehängt.")
        else:
            c.warn(f"Aushängen ging nicht ({result.text}). Später: sudo umount {mount}")
    if ctx.home.installed():
        state.nas = {}
        ctx.home.save_state(state)
    c.ok("NAS-Einrichtung entfernt.")
    c.say(f"Der Medienordner {mount} ist wieder ein Ordner auf diesem Server (leer, wenn die")
    c.say("Medien auf dem NAS lagen). Neu einrichten: arr nas setup")
    return 0
