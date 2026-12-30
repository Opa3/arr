"""``arr pair``: two servers with the same services, one takes over when the other fails.

    setup    on the server that has everything: from now on it is one of a pair
    join     on the second one, which has nothing yet
    status   who runs the services, and whether the other one is ready
    switch   change over now, for example before an update
    code     show the code for the second server again
    leave    no pair any more

Here are the questions and the first steps. Who has the services after that is decided by the
watcher (``pairwatch.py``), and what it has done is in ``pairjobs.py``.
"""

from __future__ import annotations

import argparse
import contextlib
import os
import platform
import re
import secrets
import shlex
import shutil
import time
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Tuple

from arrcli import (
    __version__,
    backrest,
    backupcli,
    gate,
    install,
    monitor,
    nas,
    nascli,
    pair,
    paircopy,
    pairjobs,
    systemd,
    updater,
)
from arrcli import commands as cmd
from arrcli import pairservice as service
from arrcli.catalog import NEWT
from arrcli.config import State, owner_of
from arrcli.context import Context
from arrcli.pair import HELD, LEASE, WISH, BoxError, Local, Member, NoBox, Seal
from arrcli.paircopy import Index, Shelf
from arrcli.pairjobs import MORE, Job, when
from arrcli.pairwatch import (
    ACTIVE,
    BRINGING,
    FEW,
    FRESH,
    HANDING,
    LEAD_FILE,
    OFF,
    RUNNING,
    STANDBY,
    STARTING,
    begin,
)
from arrcli.ui import Console, UserError

ACTIONS = ("setup", "join", "status", "switch", "code", "leave")
HIDDEN = ("watch", "job")
"""For systemd and the watcher."""

NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,39}$")
GET = backupcli.GET
QUIET = 120
"""When nothing moves for so long (seconds) after ``switch``, it did not work."""


def add_arguments(p: argparse.ArgumentParser) -> None:
    p.add_argument(
        "action", choices=[*ACTIONS, *HIDDEN], metavar="Aktion", nargs="?", default=None,
        help="setup (auf dem Server, der schon alles hat) | join (auf dem zweiten, leeren) | "
        "status (Vorgabe, wenn eingerichtet) | switch (jetzt wechseln) | code | leave",
    )  # fmt: skip
    p.add_argument("rest", nargs="*", help=argparse.SUPPRESS)
    p.add_argument("--name", help="bei setup und join: so heißt dieser Server in den Anzeigen")
    p.add_argument(
        "--shared", action="store_true",
        help="bei setup und join: der Medienordner ist gemeinsam, auch wenn arr das nicht sieht",
    )  # fmt: skip
    nascli.add_arguments(p)
    p.add_argument("--media-dir", metavar="ORDNER", help="bei join: der gemeinsame Medienordner")
    p.add_argument("--puid", type=int, help="bei join: wie auf dem ersten Server")
    p.add_argument("--pgid", type=int, help="bei join: wie auf dem ersten Server")
    p.add_argument("--newt-id", metavar="ID", help="bei join: die eigene Site dieses Servers")


def args(**values: object) -> argparse.Namespace:
    """The arguments with everything unset (for the screen, which calls these commands)."""
    unset = {"rest": [], "name": None, "shared": False, "media_dir": None, "newt_id": None}
    return nascli.args(**{**unset, **values})


def cmd_pair(ctx: Context, a: argparse.Namespace) -> int:
    paired = gate.paired(ctx.home.path)
    action = a.action or ("status" if paired else "")
    if not action:
        _explain(ctx.console)
        return 0
    if a.rest and action != "job":
        raise UserError(f"`arr pair {action}` nimmt keine weiteren Angaben: {' '.join(a.rest)}")
    return _COMMANDS[action](ctx, a)


def _explain(c: Console) -> None:
    c.head("Zwei Server, einer springt ein")
    c.say("  Beide haben dieselben Dienste und Einstellungen, die Medien liegen auf einem NAS.")
    c.say("  Nur auf einem laufen die Dienste. Fällt er aus, übernimmt der andere von selbst,")
    c.say("  nach etwa vier Minuten.")
    c.say("")
    c.say("  Auf dem Server, der schon alles hat:   sudo arr pair setup")
    c.say("  Danach auf dem zweiten:                sudo arr pair join")


# --- what has to be there ------------------------------------------------------------------------


def _need_root() -> None:
    if os.geteuid() != 0:
        raise UserError("Das darf nur root: sudo arr pair …")


def _need_the_system() -> None:
    _need_root()
    if not service.available():
        raise UserError("arr pair braucht systemd: der Wächter muss immer laufen.")
    if not Seal.available():
        raise UserError("Das Programm openssl fehlt: sudo apt install openssl")
    run = nas.mount_of(str(gate.run_folder()), nascli.system_for().mounts())
    if run is None or run.fstype != "tmpfs":
        raise UserError(
            "/run ist auf diesem Server kein Arbeitsspeicher (tmpfs). Dort liegt, ob die Dienste "
            "starten dürfen, und das muss nach einem Neustart weg sein."
        )


def _need_docker(ctx: Context) -> None:
    problems = ctx.docker.problems()
    if problems:
        raise UserError("\n".join(problems))


def _is_shared(media: str, share: Dict[str, str], shared: bool) -> Dict[str, str]:
    """The media have to survive this server. Returns what is mounted there (``State.nas``)."""
    here = nas.mount_of(media, nascli.system_for().mounts())
    if share and nas.is_mounted(nascli.system_for(), share.get("mount", "")):
        return dict(share)  # `arr nas` did it, or the person said there that it is shared
    if here and (here.network or (shared and os.path.normpath(here.mountpoint) != "/")):
        return {"protocol": nas.EXTERN, "source": here.source, "mount": here.mountpoint}
    if shared:
        return {}
    raise UserError(
        f"{media} liegt auf diesem Server selbst ({here.describe() if here else 'lokal'}). Fällt "
        "er aus, sind die Medien für den zweiten auch weg. Sie müssen auf einem dritten Gerät "
        "liegen, das beide erreichen: `sudo arr nas setup`. Ist der Ordner doch gemeinsam und "
        "arr sieht es nur nicht: --shared"
    )


def _name(given: Optional[str], taken: str = "") -> str:
    name = given or platform.node().split(".")[0] or "server"
    if not NAME.match(name):
        raise UserError(f"„{name}“ geht nicht als Name: Buchstaben, Ziffern, Punkt und Strich.")
    if name == taken:
        if given:
            raise UserError(f"{name} heißt schon der andere Server.")
        name += "-2"
    return name


# --- the first server ----------------------------------------------------------------------------


def _setup(ctx: Context, a: argparse.Namespace) -> int:
    c, home = ctx.console, ctx.home
    home.require_installed()
    if gate.paired(home.path) and service.unit_file().exists():
        raise UserError("Dieser Server gehört schon zu einem Paar: `arr pair status`")
    _need_the_system()
    _need_docker(ctx)
    state, env = home.load_state(), home.env()
    owner = owner_of(env)
    media = env.get("MEDIA_ROOT", "")
    nas.require_mounted(nascli.system_for(), state.nas)
    share = _is_shared(media, state.nas, a.shared)
    member = Member(
        id=pair.new_id(), name=_name(a.name), key=pair.code_of(secrets.token_bytes(32)),
        own={key: env[key] for key in gate.OWN if env.get(key)}, owner=list(owner),
        nas=share, gpu=state.gpu or None,
    )  # fmt: skip
    c.head("Dieser Server wird der erste von zweien")
    c.say(f"  - {member.name} bleibt erst einmal der Server, auf dem alles läuft.")
    c.say("  - Alle 5 Minuten kommt eine verschlüsselte Kopie der Einstellungen aufs NAS, nach")
    c.say(f"    {Path(media) / gate.FOLDER}. Übertragen wird nur, was sich ändert.")
    c.say("  - Ein Wächter (systemd) startet die Dienste, nicht mehr Docker. Erreicht dieser")
    c.say("    Server das NAS 90 Sekunden lang nicht, hält er sie an.")
    c.say("  - Dafür starten die Dienste jetzt einmal neu.")
    _warn_about(ctx, env)
    _warn_about_the_folder(c, media)
    if not c.confirm("So einrichten?", default=True):
        c.say("Abgebrochen.")
        return 1
    box = pairjobs.box_of(member)
    _clear_the_nas(c, box)
    box.make()
    _first_lease(member, box)
    local = Local(home)
    try:
        local.save_member(member)
        local.save(LEAD_FILE, {"term": 1, "behind": False})
        off = pairjobs.exited_ones(monitor.parse_ps(ctx.docker.ps_text()))
        Shelf(local).save(Index(about={"exited": off, "resting": off}), {})
        begin(1)
        service.switch_on(home)
    except BaseException:
        with contextlib.suppress(UserError):
            service.switch_off()
        _forget(ctx, local)
        raise
    c.ok("Der Wächter läuft.")
    _wait(c, lambda s: s.get("phase") == RUNNING, "Warte, bis die Dienste wieder laufen", 600)
    c.ok("Die Dienste laufen.")
    _show_code(c, member, state)
    return 0


def _warn_about(ctx: Context, env: Dict[str, str]) -> None:
    outside = backupcli._left_out(ctx, env)
    if outside:
        ctx.console.warn(
            f"Eigene Dienste haben Daten außerhalb von arr: {', '.join(outside)}. Die kommen "
            f"nicht mit. Unter {ctx.home.config_root} kämen sie mit."
        )
    for text in systemd.others_may_write(ctx.home):
        ctx.console.warn(text)


def _warn_about_the_folder(c: Console, media: str) -> None:
    if not gate.may_look(media):
        c.warn(
            f"Das NAS lässt root nicht in {media}. Deshalb kann arr den Ordner {gate.FOLDER} dort "
            "nicht vor den Diensten verstecken: einer, der gekapert ist, könnte die Übernahme "
            "stören."
        )


def _clear_the_nas(c: Console, box: pair.Box) -> None:
    try:
        there = box.exchange(list=True)["list"]
    except NoBox:
        return
    if there:
        c.warn(f"Auf dem NAS liegt schon ein Paar: {box.folder}")
        c.say("  Gehört es noch zu zwei Servern, brich hier ab. Sonst ist es ein alter Rest.")
        if not c.confirm("Den alten Rest löschen?", default=False):
            raise UserError("Abgebrochen, es ist nichts geändert.")
    box.drop()


def _first_lease(member: Member, box: pair.Box) -> None:
    lease = member.seal.sign(LEASE, {
        "term": 1, "server": member.id, "name": member.name, "state": HELD, "to": "", "why": "",
        "copy": "", "run": 0, "beat": 0,
    })  # fmt: skip
    claim = member.seal.sign(pair.claim_file(1), {"server": member.id})
    step = {"name": pair.claim_file(1), "data": claim, "then": {LEASE: lease}}
    if not box.exchange(create=step)["created"]:
        raise UserError("Ein anderer Server war schneller. Noch einmal versuchen.")


def _show_code(c: Console, member: Member, state: State) -> None:
    c.head("Weiter auf dem zweiten Server")
    c.say("  Dort darf arr noch nicht eingerichtet sein. Docker kommt mit, wenn es fehlt:")
    c.say(f"  {GET} | sudo bash -s -- --no-install")
    c.say(f"  sudo arr pair join {_join_options(member, state)}")
    c.say("")
    c.say("  Kopplungscode (danach fragt er):")
    c.say(f"  {member.key}")
    c.dim("  Der Code entschlüsselt die Kopien, auch die Zugangsdaten darin. Noch einmal zeigen:")
    c.dim("  sudo arr pair code")


def _join_options(member: Member, state: State) -> str:
    puid, pgid = member.owner
    options = [f"--puid {puid}", f"--pgid {pgid}"]
    protocol, source = state.nas.get("protocol"), state.nas.get("source", "")
    more, login = nascli.for_backup(state)
    if protocol == nas.NFS:
        host, _, path = source.partition(":")
        options.append(f"--nas {shlex.quote(f'nfs://{host}{path}')}")
    elif protocol == nas.SMB:
        options.append(f"--nas {shlex.quote('smb:' + source)}")
    known = nas.read_login(login)
    for flag, value in (
        ("--nas-user", known.get("username")), ("--nas-domain", known.get("domain")),
        ("--nas-options", more.get("options")),
    ):  # fmt: skip
        if value:
            options.append(f"{flag} {shlex.quote(str(value))}")
    options.append(f"--media-dir {shlex.quote(member.own['MEDIA_ROOT'])}")
    return " ".join(options)


def _code(ctx: Context, a: argparse.Namespace) -> int:
    _need_root()
    member = Local(ctx.home).member()
    _show_code(ctx.console, member, ctx.home.load_state())
    return 0


# --- the second server ---------------------------------------------------------------------------


def _join(ctx: Context, a: argparse.Namespace) -> int:
    c, home = ctx.console, ctx.home
    local = Local(home)
    if service.unit_file().exists():
        raise UserError("Dieser Server gehört schon zu einem Paar: `arr pair status`")
    if home.installed() and not gate.paired(home.path):  # else: a join that broke off
        raise UserError(
            f"In {home.path} ist arr schon eingerichtet. Der zweite Server bekommt alles vom "
            "ersten und darf vorher nichts haben. Hat dieser hier alles, gehört das "
            "`sudo arr pair setup` auf ihn."
        )
    _need_the_system()
    _need_docker(ctx)
    c.head("Dieser Server wird der zweite")
    key = pair.key_of(_ask_code(ctx))
    owner = _owner(c, a)
    share, media = _media(ctx, a, owner)
    share = _is_shared(media, share, a.shared)
    member = Member(
        id=pair.new_id(), name="", key=pair.code_of(key), own={"MEDIA_ROOT": media},
        owner=list(owner), nas=share,
    )  # fmt: skip
    box = pairjobs.box_of(member)
    lease = _lease(member, box, media)
    _warn_about_the_folder(c, media)
    _make_room(c, member, box, lease["server"])
    index = _first_copy(c, member, box)
    about = index.about
    if list(about["owner"]) != list(owner):
        raise UserError(
            "Beide Server brauchen dieselbe Benutzer- und Gruppen-ID, sonst passen die Rechte "
            "nicht: --puid {} --pgid {}".format(*about["owner"])
        )
    member.name = _name(a.name, index.server)
    member.own["CONFIG_ROOT"] = _config_folder(ctx, about)
    if NEWT in about["services"]:
        _ask_newt(ctx, a, member)
    gate.close_gate()
    if pair.load_json(local.member_file).get("key") != member.key:
        local.drop()  # a join that broke off, for another pair: so are the copies known there
    local.save_member(member)
    c.say("")
    c.say(f"Einstellungen von {index.server} holen, danach die Images. Das kann dauern.")
    job = Job(ctx, local, member, box)
    pairjobs.practice(job, index.name)
    warning = home.remember()
    if warning:
        c.warn(warning)
    service.switch_on(home)

    def met(status: Dict[str, Any]) -> bool:
        return (status.get("peer") or {}).get("sees") == member.id

    text = f"Warte, bis {index.server} und {member.name} sich sehen"
    status = _wait(c, lambda s: met(s) or s.get("up", 0) > 60, text, 90)
    c.head("Fertig")
    if not met(status):
        c.warn(f"{index.server} meldet sich gerade nicht. Bleibt es so, übernimmt {member.name}.")
    c.say(f"  Die Dienste laufen weiter auf {index.server}. Fällt er aus, übernimmt {member.name}")
    c.say("  nach etwa vier Minuten. Ausprobieren: sudo arr pair switch")
    if about["services"] and "ARR_NOTIFY_URL" not in home.env():
        c.dim(
            f"  Eine Nachricht aufs Handy dabei: auf {index.server} arr config set ARR_NOTIFY_URL"
        )
    return 0


def _ask_code(ctx: Context) -> str:
    code = os.environ.get("ARR_PAIR_CODE", "")
    if not code:
        code = cmd._secret_value(ctx, "ARR_PAIR_CODE", "Kopplungscode vom ersten Server", True)
    if not code:
        raise UserError("Ohne den Code geht es nicht. Auf dem ersten Server: sudo arr pair code")
    return code


def _owner(c: Console, a: argparse.Namespace) -> Tuple[int, int]:
    found = []
    for name in ("puid", "pgid"):
        value = getattr(a, name)
        text = str(value) if value is not None else c.ask(f"{name.upper()} (wie dort)", "1000")
        if not text.isdigit():
            raise UserError(f"{name.upper()} ist eine Zahl.")
        found.append(int(text))
    return found[0], found[1]


def _media(ctx: Context, a: argparse.Namespace, owner: Tuple[int, int]) -> Tuple[Dict, str]:
    """Mount the NAS, unless ``--media-dir`` alone says that it is there already."""
    folder = a.media_dir or nascli.DEFAULT_MOUNT
    system = nascli.system_for()
    if not a.nas and a.media_dir:
        return {}, folder  # mounted already
    plan = nascli.ask_plan(ctx, system, a, folder)
    plan.docker_wait = False  # the watcher waits, and it does not give up
    state = State()
    config = str(ctx.home.path / "config")
    nascli.apply_for_install(ctx, plan, owner[0], owner[1], state, config)
    return state.nas, plan.mount


def _lease(member: Member, box: pair.Box, media: str) -> Dict[str, Any]:
    try:
        raw = box.exchange(read=[LEASE])["read"][LEASE]
    except NoBox:
        raw = None
    if raw is None:
        raise UserError(
            f"In {media} liegt kein Paar. Ist es dieselbe Freigabe wie auf dem ersten Server, und "
            "lief dort schon `sudo arr pair setup`?"
        )
    lease = member.seal.read(LEASE, raw)
    if lease is None:
        raise UserError("Der Code gehört nicht zu dem Paar auf diesem NAS.")
    return lease


def _make_room(c: Console, member: Member, box: pair.Box, active: str) -> None:
    """A pair has two. The active one would wait for ever for a second one that broke."""
    files = pair.server_files(box.exchange(list=True)["list"])
    old: Dict[str, str] = {}
    for start in range(0, len(files), FEW):
        for file, raw in box.exchange(read=files[start : start + FEW])["read"].items():
            record = member.seal.read(file, raw)
            if record and file != pair.server_file(active):
                old[file] = record["name"]
    if not old:
        return
    c.warn(f"Das Paar hat schon einen zweiten Server: {', '.join(old.values())}")
    c.say("  Gibt es ihn noch, dann dort zuerst: sudo arr pair leave. Ist er kaputt oder neu")
    c.say("  aufgesetzt, kommt dieser hier an seine Stelle.")
    if not c.confirm("Ersetzen?", default=False):
        raise UserError("Abgebrochen, es ist nichts geändert.")
    box.exchange(delete=list(old))


def _first_copy(c: Console, member: Member, box: pair.Box) -> paircopy.Index:
    told = False
    for _ in range(360):
        lease = member.seal.read(LEASE, box.exchange(read=[LEASE])["read"][LEASE]) or {}
        if lease.get("copy"):
            index = paircopy.load(box, member.seal, lease["copy"])
            files = pairjobs.count(len(index.files), "Datei")
            c.ok(f"Kopie von {index.server}, {when(index.made)}: {files}.")
            if index.arr != __version__:
                c.warn(f"Dort läuft arr {index.arr}, hier {__version__}: `arr self-update`.")
            return index
        if not told:
            c.say("Der erste Server macht noch seine erste Kopie. Warte …")
            told = True
        time.sleep(5)
    raise UserError("Es kommt keine Kopie. Auf dem ersten Server nachsehen: arr pair status")


def _config_folder(ctx: Context, about: Dict[str, Any]) -> str:
    """The same as on the other server, seen from the folder of arr if it is in there."""
    there, home = Path(about["config"]), Path(about["home"])
    with contextlib.suppress(ValueError):
        return str(ctx.home.path / there.relative_to(home))
    return str(there)


def _ask_newt(ctx: Context, a: argparse.Namespace, member: Member) -> None:
    c = ctx.console
    c.head("Pangolin")
    c.say("  Dieser Server braucht in Pangolin eine eigene Site. Mit dem Zugang des ersten würden")
    c.say("  sich beide gegenseitig hinauswerfen. Anlegen: Pangolin, Sites, Add Site, Newt.")
    name = a.newt_id or os.environ.get("ARR_NEWT_ID") or c.ask("Newt-ID (Enter: später)")
    secret = os.environ.get("ARR_NEWT_SECRET") or ""
    if name and not secret:
        secret = c.ask("Newt-Secret (wird nicht angezeigt)", secret=True)
    if name and secret:
        member.own.update(NEWT_ID=name, NEWT_SECRET=secret)
        return
    c.warn(
        "Ohne eigene Site startet Newt hier nicht. Nachtragen: sudo arr config set NEWT_ID, dann "
        "sudo arr config set NEWT_SECRET"
    )


# --- how it is --------------------------------------------------------------------------------


def _wait(
    c: Console, done: Callable[[Dict[str, Any]], bool], text: str, seconds: float
) -> Dict[str, Any]:  # fmt: skip
    """Until the watcher says so. Problems it has on the way are shown once."""
    c.say(f"{text} …")
    deadline = time.monotonic() + seconds
    shown = {""}
    status: Dict[str, Any] = {}
    while time.monotonic() < deadline:
        status = pair.load_status()
        if done(status):
            return status
        for problem in (status.get("trouble", ""), status.get("problem", "")):
            if problem not in shown:
                shown.add(problem)
                c.warn(problem)
        time.sleep(1)
    raise UserError(
        "Das dauert zu lange. Was der Wächter tut: `arr pair status` und "
        f"`journalctl -u {service.UNIT}`"
    )


def ago(seconds: float) -> str:
    if seconds < 90:
        return f"vor {max(0, round(seconds))} s"
    if seconds < 5400:
        return f"vor {round(seconds / 60)} min"
    return f"vor {round(seconds / 3600)} h"


_PHASES = {
    BRINGING: "übernimmt, holt die letzte Kopie", STARTING: "übernimmt, startet die Dienste",
    HANDING: "gibt ab, macht die letzte Kopie", RUNNING: "aktiv, hier laufen die Dienste",
}  # fmt: skip


def words(role: str, phase: str, newest: bool = False) -> str:
    if role == ACTIVE:
        return _PHASES.get(phase, "aktiv")
    return "wartet" if role == OFF else "bereit"


def silence(status: Dict[str, Any]) -> str:
    """Empty if the other server is there."""
    peer = status["peer"]
    if peer.get("fresh"):
        return ""
    if peer.get("age") is not None:
        return f"meldet sich nicht (zuletzt {ago(peer['age'])})"
    if status["up"] < FRESH:
        return "noch nicht gesehen, der Wächter läuft hier erst kurz"
    return "meldet sich nicht"


def one_line(status: Dict[str, Any]) -> Tuple[str, str]:
    """For the screen: who has the services, and is there somebody who could take over? And how that
    is: ``dim`` (well), ``wait`` or ``bad``."""
    if not status:
        return "der Wächter läuft nicht (sudo systemctl status arr-pair)", "bad"
    if status["trouble"]:
        return status["trouble"], "bad"
    if status["role"] != ACTIVE:
        return f"hier bereit, die Dienste laufen auf {status['holder'] or '?'}", "dim"
    if status["phase"] != RUNNING:
        return f"{status['name']} {_PHASES[status['phase']]}", "wait"
    made = status["copy"].get("made")
    copy = f"Kopie {ago(time.time() - made)}" if made else "noch keine Kopie"
    if not status["peer"]:
        return f"hier aktiv, der zweite fehlt noch, {copy}", "wait"
    other = silence(status)
    kind = "wait" if other else "dim"
    return f"hier aktiv, {status['peer']['name']} {other or 'bereit'}, {copy}", kind


def _status(ctx: Context, a: argparse.Namespace) -> int:
    c = ctx.console
    if not gate.paired(ctx.home.path):
        _explain(c)
        return 0
    status = pair.load_status()
    c.head("Zwei Server")
    if not status:
        c.fail("Der Wächter läuft nicht. Ohne ihn starten hier keine Dienste.")
        c.say(f"  sudo systemctl status {service.UNIT}")
        return 1
    peer = status.get("peer") or {}
    waits = "wartet auf das NAS" if status["trouble"] and status["role"] != ACTIVE else ""
    good = _show_member(c, status["name"] + " (dieser)", status["role"], status["phase"], waits)
    if peer:
        good = _show_member(c, peer["name"], *_peer_role(status), silence(status)) and good
        if peer.get("arr") != __version__:
            c.warn(f"Dort läuft arr {peer.get('arr')}, hier {__version__}: `arr self-update`.")
    elif status["role"] == ACTIVE:
        c.warn("Der zweite Server fehlt noch. Was dort zu tun ist: sudo arr pair code")
        good = False
    _show_copy(c, status, peer)
    for text in dict.fromkeys(
        t for t in (status["trouble"], status["problem"], peer.get("problem", "")) if t
    ):
        c.warn(text)
        good = False
    _show_recent(ctx, c)
    return 0 if good else 1


def _peer_role(status: Dict[str, Any]) -> Tuple[str, str]:
    """What the other server wrote about itself can be older than the lead that is seen here."""
    peer = status["peer"]
    if status["role"] == ACTIVE:
        return (peer["role"] if peer["role"] != ACTIVE else STANDBY), ""
    if status["holder"] == peer["name"]:
        return ACTIVE, peer["phase"] or RUNNING
    return peer["role"], peer["phase"]


def _show_member(c: Console, name: str, role: str, phase: str, problem: str) -> bool:
    (c.warn if problem or role == OFF else c.ok)(f"{name:<24} {problem or words(role, phase)}")
    return not problem and role != OFF


def _show_copy(c: Console, status: Dict[str, Any], peer: Dict[str, Any]) -> None:
    copy = status.get("copy") or {}
    if status["role"] == ACTIVE and copy.get("made"):
        c.say(
            f"  Letzte Kopie {ago(time.time() - copy['made'])}: "
            f"{pairjobs.count(copy['changed'], 'geänderte Datei')}, "
            f"{copy['sent'] / 1e6:.1f} MB übertragen"
        )
        if peer.get("made"):
            c.say(f"  Bei {peer['name']} liegt schon die Kopie von {when(peer['made'])}, der Rest")
            c.say("  kommt stündlich und bei einer Übernahme.")
    elif copy.get("made"):
        c.say(
            f"  Hier liegt schon die Kopie von {when(copy['made'])}, der Rest kommt stündlich und"
        )
        c.say("  bei einer Übernahme.")
    elif status["role"] == ACTIVE:
        c.say("  Die erste Kopie läuft noch.")


def _show_recent(ctx: Context, c: Console) -> None:
    """Only root can read the folder."""
    local = Local(ctx.home)
    events = service.events(local)
    if events:
        c.say("")
        c.say("  Zuletzt:")
        for at, title, text in events[-3:]:
            c.say(f"  {when(at)}  {title}. {text}")
    recent = local.load(pairjobs.RECENT_FILE)
    if recent.get("found") and time.time() - recent["at"] < 2 * 86400:
        c.say("")
        c.say(f"  Nach der letzten Kopie ({when(recent['made'])}) kam vor der Übernahme noch dazu:")
        for path in recent["found"][:10]:
            c.say(f"    {path}")


# --- changing over -------------------------------------------------------------------------------


def _switch(ctx: Context, a: argparse.Namespace) -> int:
    c = ctx.console
    _need_root()
    member = Local(ctx.home).member()
    status = _status_with_the_other(c)
    if not status:
        raise UserError(f"Der Wächter läuft nicht: sudo systemctl status {service.UNIT}")
    peer = status.get("peer") or {}
    if status["trouble"]:
        raise UserError(f"Das geht gerade nicht. {status['trouble']}")
    if not peer:
        raise UserError("Es gibt noch keinen zweiten Server. Was dort zu tun ist: arr pair code")
    if not peer.get("fresh"):
        rest = "" if status["role"] == ACTIVE else " Dieser hier übernimmt dann von selbst."
        raise UserError(f"{peer['name']} {silence(status)}.{rest}")
    here = status["role"] == ACTIVE
    active = status if here else peer
    to_id, to_name = (peer["id"], peer["name"]) if here else (member.id, member.name)
    if active["role"] != ACTIVE or active["phase"] != RUNNING:
        raise UserError("Da ist gerade schon etwas im Gang: `arr pair status`")
    c.say(f"Die Dienste ziehen von {active['name']} nach {to_name}. Sie sind dabei ein bis zwei")
    c.say(f"Minuten weg. Vorher macht {active['name']} eine letzte Kopie, es geht nichts verloren.")
    if not c.confirm("Jetzt wechseln?", default=True):
        c.say("Abgebrochen.")
        return 1
    term, box = status["term"], pairjobs.box_of(member)
    wish = {"to": to_id, "term": term, "id": secrets.token_hex(8)}
    box.exchange(write={WISH: member.seal.sign(WISH, wish)})

    def there(now: Dict[str, Any]) -> bool:
        return now.get("role") == ACTIVE and now.get("phase") == RUNNING and now["term"] > term

    def gone(now: Dict[str, Any]) -> bool:
        other = now.get("peer") or {}
        return now.get("role") not in (ACTIVE, None) and other.get("phase") == RUNNING

    try:
        _follow(c, gone if here else there)
    except BaseException:
        with contextlib.suppress(BoxError):  # not some time later, when nobody expects it
            box.exchange(delete=[WISH])
        raise
    c.ok(f"Die Dienste laufen jetzt auf {to_name}.")
    return 0


def _status_with_the_other(c: Console) -> Dict[str, Any]:
    """A watcher that has only just started does not know yet if the other server is there."""

    def knows(status: Dict[str, Any]) -> bool:
        seen = (status.get("peer") or {}).get("age") is not None
        return not status or bool(seen or status["trouble"] or status["up"] >= FRESH)

    status = pair.load_status()
    if knows(status):
        return status
    return _wait(c, knows, "Warte auf ein Lebenszeichen des anderen Servers", FRESH + 30)


def _follow(c: Console, done: Callable[[Dict[str, Any]], bool]) -> None:
    """Show what both servers do until it is done."""
    said, still = set(), time.monotonic()

    def look(status: Dict[str, Any]) -> bool:
        nonlocal still
        for one in (status.get("peer") or {}, status):  # what the other one said is older
            if one.get("role") == ACTIVE and one.get("phase") != RUNNING:
                text = f"  {one['name']} {_PHASES[one['phase']]}"
                if text not in said:
                    said.add(text)
                    still = time.monotonic()
                    c.say(text)
        if done(status):
            return True
        if time.monotonic() - still > QUIET:
            raise UserError("Der Wechsel kam nicht zustande: `arr pair status`")
        return False

    _wait(c, look, "Warte auf den Wechsel", 900)


# --- no pair any more ----------------------------------------------------------------------------


def _leave(ctx: Context, a: argparse.Namespace) -> int:
    c = ctx.console
    _need_root()
    local = Local(ctx.home)
    member = local.member()
    status = _status_with_the_other(c)
    peer = status.get("peer") or {}
    if _has_the_services(member, status):
        if peer and _has_left(member, peer):
            peer = {}
        if peer.get("fresh"):
            raise UserError(f"Erst auf {peer['name']}: sudo arr pair leave. Dann hier noch einmal.")
        c.say("Das Paar wird aufgelöst. Die Dienste bleiben hier und starten einmal neu, die")
        c.say("Kopien auf dem NAS werden gelöscht.")
        if peer:
            c.warn(
                f"{peer['name']} meldet sich nicht. Kommt er wieder, dürfen dort keine Dienste "
                "laufen: dann dort auch `sudo arr pair leave`."
            )
        if not c.confirm("Auflösen?", default=False):
            c.say("Abgebrochen.")
            return 1
        names = pairjobs.wanted(Job.of(ctx), ctx.home.load_state())
        service.switch_off()
        with contextlib.suppress(BoxError):
            pairjobs.box_of(member).drop()
        _forget(ctx, local)
        if names:
            ctx.docker.compose("up", "-d", *names)
            install.wait_for_containers(ctx, names)
        c.ok("Aufgelöst. Dieser Server läuft wieder allein.")
        return 0
    c.say("Dieser Server gehört dann nicht mehr zum Paar und übernimmt nichts mehr.")
    c.say(
        f"Seine Kopie der Einstellungen bleibt in {ctx.home.path} liegen, die Dienste bleiben aus."
    )
    if not c.confirm("Austreten?", default=False):
        c.say("Abgebrochen.")
        return 1
    service.switch_off()
    for listener in (updater.Systemd(), backrest.Systemd()):  # they came with the settings
        listener.switch_off()
    with contextlib.suppress(BoxError):
        pairjobs.box_of(member).exchange(delete=[pair.server_file(member.id)])
    with contextlib.suppress(UserError):
        ctx.docker.compose("down", capture=True)
    _forget(ctx, local)
    c.ok("Ausgetreten.")
    c.warn(
        "`arr start` würde hier dieselben Dienste noch einmal starten, neben denen auf dem "
        "anderen Server. Wird der Ordner nicht mehr gebraucht: "
        f"sudo rm -r {shlex.quote(str(ctx.home.path))}"
    )
    return 0


def _has_left(member: Member, peer: Dict[str, Any]) -> bool:
    """Our watcher looks only every half minute, and people are faster. (Reads the file: a list of
    the folder may be as old, network file systems remember it for a while.)"""
    file = pair.server_file(peer["id"])
    try:
        return pairjobs.box_of(member).exchange(read=[file])["read"][file] is None
    except BoxError:
        return False


def _has_the_services(member: Member, status: Dict[str, Any]) -> bool:
    if status:
        return bool(status["role"] == ACTIVE)
    try:  # the watcher does not run
        raw = pairjobs.box_of(member).exchange(read=[LEASE])["read"][LEASE]
    except BoxError:
        return True  # no NAS any more: whoever is here wants to go on alone
    return (member.seal.read(LEASE, raw) or {}).get("server", member.id) == member.id


def _forget(ctx: Context, local: Local) -> None:
    local.drop()
    (ctx.home.path / gate.OVERRIDE).unlink(missing_ok=True)
    shutil.rmtree(gate.run_folder(), ignore_errors=True)


# --- for systemd and the watcher -----------------------------------------------------------------


def _watch(ctx: Context, a: argparse.Namespace) -> int:
    _need_root()
    service.Loop(ctx.home).run()
    return 0


def _job(ctx: Context, a: argparse.Namespace) -> int:
    name, *rest = a.rest or [""]
    if name == "tell":
        pairjobs.run(ctx, name, rest)
        return 0
    if name not in pairjobs.JOBS:
        raise UserError(f"Aufgabe {name!r} gibt es nicht.")
    try:
        notes = pairjobs.run(ctx, name, rest)
    except UserError as error:
        service.answer(False, str(error))
        raise
    except OSError as error:  # the name of the file may say too much for a message to the phone
        service.answer(False, f"{error.strerror or error.__class__.__name__} ({MORE}).")
        raise UserError(str(error)) from None
    service.answer(True, " ".join(notes))
    return 0


_COMMANDS: Dict[str, Callable[[Context, argparse.Namespace], int]] = {
    "setup": _setup, "join": _join, "status": _status, "switch": _switch, "code": _code,
    "leave": _leave, "watch": _watch, "job": _job,
}  # fmt: skip
