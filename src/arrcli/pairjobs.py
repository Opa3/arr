"""What the watcher of a pair has done, each in a process of its own (``arr pair job …``).

The watcher (``pairwatch.py``) must sign its lead on time, whatever a slow disk, docker or the NAS
do. So everything that takes time happens here, and the watcher can end it at any moment: each job
can be cut off and done again.

- ``stop``: no service runs any more.
- ``start``: the services run.
- ``copy``: the settings go to the NAS. ``final``: the same after everything was stopped.
- ``bring``: the newest copy becomes the settings of this server.
- ``practice``: the same long before it is needed, with the images. It also looks at what would
  stop a takeover: a port in use, a device that this server does not have.
- ``mount``: the NAS is not there after a reboot. Try again.
- ``tell``: a message to the person.

A job returns notes: what the person should know although it went well.
"""

from __future__ import annotations

import contextlib
import fcntl
import ipaddress
import os
import re
import signal
import subprocess
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List

from arrcli import (
    backrest,
    backup,
    backupcli,
    files,
    gate,
    gpu,
    install,
    monitor,
    nas,
    nascli,
    notify,
    paircopy,
    prepare,
    safeupdate,
    snapshot,
    systemd,
    updater,
)
from arrcli import commands as cmd
from arrcli.catalog import BACKREST, GLUETUN, NEWT, SOCKET_PROXY
from arrcli.config import State, owner_of
from arrcli.context import Context
from arrcli.pair import Box, Local, Member
from arrcli.paircopy import Index, Report, Shelf
from arrcli.pairwatch import NO_DOCKER
from arrcli.ui import UserError

COPY_FILE = "copy.json"
"""The newest copy this server made or brought in."""
DIRTY_FILE = "dirty.json"
"""The services ran here since the last copy that is known to be complete: what a copy of the other
server replaces may exist nowhere else, so it is kept."""
HALF_FILE = "bringing.json"
"""A copy is just being brought in: ``.env`` may be the one of the other server."""
RECENT_FILE = "recent.json"
IMAGES_FILE = "images.json"
"""``now``: the images of the services (as in a copy). ``old``: those that have a newer one."""
ASIDE = "before-"
MISSING = "fehlt"
MORE = "Näheres: `journalctl -u arr-pair`"
"""Where the names of files are. They may say too much for a message."""
TRIES = 3
"""So many of the last copies are tried if one is broken."""
NOT_FOUND = 5
"""What ``systemctl`` says about a unit it does not know."""

DOWNLOADS = {
    "qbittorrent": "downloads/torrents",
    "sabnzbd": "downloads/usenet/complete",
}


@dataclass
class Job:
    ctx: Context
    local: Local
    member: Member
    box: Box
    notes: List[str] = field(default_factory=list)

    @classmethod
    def of(cls, ctx: Context) -> Job:
        local = Local(ctx.home)
        member = local.member()
        return cls(ctx, local, member, box_of(member))

    def note(self, text: str) -> None:
        self.notes.append(text)
        self.ctx.console.warn(text)


def box_of(member: Member) -> Box:
    puid, pgid = member.owner
    return Box.of(Path(member.own["MEDIA_ROOT"]), (puid, pgid), member.nas.get("mount", ""))


@contextlib.contextmanager
def _alone(job: Job) -> Iterator[None]:
    """A job that was ended may hang on for a while (in the NAS). The next one waits for it."""
    with open(job.local.folder / "lock", "w", encoding="ascii") as lock:
        for _ in range(60):
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                time.sleep(1)
        else:
            raise UserError("Die vorige Arbeit an den Kopien hängt noch.")
        yield


def _remember_own(job: Job) -> None:
    """What the person changed in ``.env`` for this server alone (``arr config set NEWT_ID``)."""
    if not job.ctx.home.env_file.exists() or (job.local.folder / HALF_FILE).exists():
        return
    env = job.ctx.home.env()
    own = {key: env[key] for key in gate.OWN if env.get(key, MISSING) != MISSING}
    owner = list(owner_of(env))
    if (own, owner) != (job.member.own, job.member.owner) and own.get("MEDIA_ROOT"):
        job.member.own, job.member.owner = own, owner
        job.local.save_member(job.member)


# --- docker ------------------------------------------------------------------------------------


def _shims() -> bool:
    """Is there a container on this server, whatever docker says? Each one has such a process."""
    for file in Path("/proc").glob("[0-9]*/comm"):
        with contextlib.suppress(OSError):
            if file.read_text(encoding="utf-8").startswith("containerd-shim"):
                return True
    return False


def _wake_docker(hangs: bool = False) -> None:
    """Docker waits for the NAS when the server starts (``arr nas``) and may have given up.
    ``hangs``: it gives no answer, but its containers have to stop now. Only a docker that starts
    anew can do that, and ``systemctl restart`` would wait for the old one to end by itself."""
    if not systemd.Watch.available():
        return
    if hangs:
        show = ["systemctl", "show", "--property=ActiveState,MainPID", "docker"]
        out = subprocess.run(show, capture_output=True, text=True, check=False).stdout
        about = dict(line.split("=", 1) for line in out.splitlines() if "=" in line)
        if about.get("ActiveState") == "active":  # it is neither starting nor ending just now
            _kill(int(about.get("MainPID") or 0))
    with contextlib.suppress(subprocess.TimeoutExpired):
        subprocess.run(["systemctl", "start", "docker"], capture_output=True, check=False,
                       timeout=150)  # fmt: skip


def _kill(pid: int) -> None:
    """And wait until it is gone, or ``systemctl start`` thinks that it runs."""
    for _ in range(50 if pid else 0):
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            return
        time.sleep(0.1)


def _docker_answers(job: Job) -> bool:
    try:
        job.ctx.docker.project_containers()
    except UserError:
        return False
    return True


def _need_docker(job: Job) -> None:
    if not _docker_answers(job):
        _wake_docker()
        if not _docker_answers(job):
            raise UserError(NO_DOCKER)


def stop(job: Job) -> None:
    if not _docker_answers(job):
        if not _shims():
            return
        _wake_docker(hangs=True)  # its containers go on without it, and only docker can end them
    job.ctx.docker.halt()


def wanted(job: Job, state: State) -> List[str]:
    """The services that are to run here: not the ones the person stopped, and Newt only with a
    login of its own (with that of the other server, both would be the same site)."""
    resting = set(Shelf(job.local).index().about.get("resting", []))
    own: List[str] = []
    if job.ctx.home.custom_file.exists():  # without those that wait for the person (``profiles``)
        own = job.ctx.docker.compose("config", "--services", capture=True).split()
    names = [n for n in dict.fromkeys([*state.services(), *own]) if n not in resting]
    if NEWT in names and not has_newt(job.member):
        names.remove(NEWT)
        job.note(
            "Newt startet hier nicht: diesem Server fehlt die eigene Site in Pangolin. "
            "Eintragen: `sudo arr config set NEWT_ID` und `sudo arr config set NEWT_SECRET`."
        )
    return names


def has_newt(member: Member) -> bool:
    return bool(member.own.get("NEWT_ID") and member.own.get("NEWT_SECRET"))


def start(job: Job, taken: str = "") -> None:
    _remember_own(job)
    _need_docker(job)
    job.local.save(DIRTY_FILE, {"since": time.time()})
    state = job.ctx.home.load_state()
    names = wanted(job, state)
    if not names:
        return
    if taken:  # an update since the last practice: the old image cannot read the new database
        bring_images(job, Shelf(job.local).index())
    try:
        _up(job, names)
        late = install.wait_for_containers(job.ctx, [n for n in names if n in state.services()])
        if late:
            job.note(f"Noch nicht gestartet: {', '.join(late)}.")
    finally:
        if taken:
            _say_what_is_missing(job, state)


def _up(job: Job, names: List[str]) -> None:
    """All at once. If one of them does not start, compose may leave out others, too. At night
    nobody sees to that, so then each one is tried by itself: only what is broken stays off."""
    docker = job.ctx.docker
    try:
        docker.compose("up", "-d", "--remove-orphans", *names)
        return
    except UserError as error:
        job.ctx.console.warn(str(error))
    failed: Dict[str, List[str]] = {}
    first = (GLUETUN, SOCKET_PROXY)  # others live in the network of the one or ask the other
    for name in sorted(names, key=lambda name: name not in first):
        try:
            docker.compose("up", "-d", "--no-deps", name, capture=True)
        except UserError as error:
            failed.setdefault(_reason(error), []).append(name)
    if failed:
        _need_docker(job)
        why = [f"{', '.join(who)}: {what}" for what, who in failed.items()]
        raise UserError(f"Das startet nicht: {'; '.join(why)}")


def _reason(error: UserError) -> str:
    """The end of what docker says. The rest is about its inner life."""
    line = str(error).splitlines()[-1]
    return re.sub(r"^(Error response from daemon: )?(.*\([0-9a-f]{64}\): )?", "", line)


def _say_what_is_missing(job: Job, state: State) -> None:
    """After a takeover: what came in since the last copy. The programs here do not know it."""
    index = Shelf(job.local).index()
    found: List[str] = []
    if not index.settled:
        subs = [folder for name, folder in DOWNLOADS.items() if name in state.services()]
        with contextlib.suppress(UserError):
            found = job.box.recent(index.made - 60, subs) if subs else []
    job.local.save(RECENT_FILE, {"at": time.time(), "made": index.made, "found": found[:50]})
    if found:  # no titles: this may travel through somebody else's server to the phone
        came = "kam 1 Download" if len(found) == 1 else f"kamen {len(found)} Downloads"
        job.note(
            f"Seit der letzten Kopie ({when(index.made)}) {came} dazu, die Liste zeigt "
            "`sudo arr pair status`. Was Radarr oder Sonarr davon nicht kennen, holt dort "
            "„Manueller Import“."
        )


def count(number: int, what: str) -> str:
    """``1 Datei``, ``2 Dateien``"""
    return f"{number} {what}{'' if number == 1 else 'en'}"


def when(moment: float) -> str:
    """A time of this server, with the day if it was not today."""
    then = datetime.fromtimestamp(moment)
    today = then.date() == datetime.now().date()
    return then.strftime("%H:%M" if today else "%d.%m. %H:%M")


# --- copies ------------------------------------------------------------------------------------


def _places(job: Job) -> Dict[str, Path]:
    config = job.member.own.get("CONFIG_ROOT") or str(job.ctx.home.path / "config")
    return snapshot.tops(job.ctx.home.path, Path(config))


def exited_ones(live: Dict[str, monitor.Live]) -> List[str]:
    """What the person stopped. If everything is off, it is a backup or an update that did it."""
    found = [name for name, one in live.items() if one.state == "exited"]
    return found if len(found) < len(live) else []


def _about(job: Job, state: State) -> Dict[str, Any]:
    """What the other server has to know besides the files. (The services must still run.)"""
    docker = job.ctx.docker
    before = Shelf(job.local).index().about
    if not _docker_answers(job):  # ``final``: this server hands over because of that
        return before
    live = monitor.parse_ps(docker.ps_text())
    exited = exited_ones(live)
    return {
        "addresses": backupcli._addresses(docker),
        "images": docker.images(),
        "services": state.services(),
        "exited": exited,
        "resting": [name for name in exited if name in before.get("exited", [])],
        "owner": job.member.owner,
        "home": str(job.ctx.home.path),
        "config": str(_places(job)[snapshot.CONFIG]),
        "backups": backrest.drive(job.ctx.home) if BACKREST in state.services() else "",
    }


def copy(job: Job, settled: bool = False) -> None:
    # Not in the middle of an update of AudioARR or Filmarr: its version and its settings change
    # one after the other, and only both together are worth something. Somebody waits for the last
    # copy, and may hear at once that it does not go now.
    with safeupdate.undisturbed(job.ctx.home, wait=not settled):
        _copy(job, settled)


def _copy(job: Job, settled: bool) -> None:
    _remember_own(job)
    state = job.ctx.home.load_state()
    if not settled:
        _need_docker(job)
    about = _about(job, state)
    if settled:
        stop(job)
    term = int(job.local.load("lead.json").get("term", 0))
    index = Index(server=job.member.name, settled=settled, about=about)
    report = paircopy.write(_places(job), job.local, job.box, job.member.seal, term, index)
    _keep(job, report)
    _remember_images(job, about.get("images", {}))
    if settled:
        (job.local.folder / DIRTY_FILE).unlink(missing_ok=True)
    else:
        _look_at_services(job, state)


def _look_at_services(job: Job, state: State) -> None:
    live = monitor.parse_ps(job.ctx.docker.ps_text())
    ill = [
        name for name in wanted(job, state)
        if name not in live or live[name].state not in ("running", "exited")
    ]  # fmt: skip
    if ill:
        job.note(f"Läuft nicht: {', '.join(ill)} (`arr logs {ill[0]}`).")


def final(job: Job) -> None:
    copy(job, settled=True)


def _keep(job: Job, report: Report) -> None:
    index = report.index
    job.local.save(COPY_FILE, {
        "name": index.name, "made": index.made, "server": index.server, "settled": index.settled,
        "changed": report.changed, "sent": report.sent, "seconds": round(report.seconds, 1),
        "at": time.time(),
    })  # fmt: skip
    whose: Dict[str, int] = {}
    for path, problem in report.notes:
        job.ctx.console.warn(f"{path}: {problem}")
        whose[paircopy.owner_of(path)] = whose.get(paircopy.owner_of(path), 0) + 1
    if whose:  # a note goes to the other server and to the phone: no names of files in there
        text = ", ".join(f"{name} ({count(number, 'Datei')})" for name, number in whose.items())
        job.note(f"Nicht alles ließ sich kopieren: {text} ({MORE}).")
    job.ctx.console.ok(
        f"Kopie von {when(index.made)}: {count(report.changed, 'Datei')}, "
        f"{report.sent / 1e6:.1f} MB, {report.seconds:.1f} s."
    )


def bring(job: Job, newest: str = "") -> None:
    _bring_newest(job, newest)


def _bring_newest(job: Job, newest: str, repair: bool = False) -> Index:
    """``newest``: the copy that the marker told of. ``repair``: the active server is there and can
    make again what is damaged on the NAS."""
    if gate.is_open():
        raise UserError("Hier laufen die Dienste: eine Kopie kommt nicht darüber.")
    _remember_own(job)
    here, half = Shelf(job.local).index(), job.local.folder / HALF_FILE
    newer = bool(job.local.load(DIRTY_FILE)) and not half.exists()
    """The services went on here with the copy that is here."""
    if newer and here.name and here.name == newest:
        return here
    names = paircopy.newest(job.box.exchange(list=True)["list"])
    newest = newest or next(iter(names), "")
    problems: Dict[str, UserError] = {}
    for name in _candidates(names, newest, here.name):
        if newer and name == here.name:
            break
        try:
            index = paircopy.load(job.box, job.member.seal, name)
            _bring(job, index)
        except UserError as error:
            problems[name] = error
            job.ctx.console.warn(f"{name}: {error}")
            if repair:
                paircopy.drop_damaged(job.box, error)
            continue
        if paircopy.number(name) < paircopy.number(newest):
            _not_the_newest(job, problems, newest, f"Genommen ist die von {when(index.made)}.")
        return index
    if not here.name or half.exists():
        missing = UserError("Auf dem NAS fehlt die neueste Kopie der Einstellungen.")
        raise problems.get(newest) or next(iter(problems.values()), missing)
    _not_the_newest(job, problems, newest, f"Hier bleibt es bei der von {when(here.made)}.")
    return here


def _not_the_newest(job: Job, problems: Dict[str, UserError], newest: str, text: str) -> None:
    why = problems.get(newest, "Sie fehlt auf dem NAS.")
    job.note(f"Die neueste Kopie ließ sich nicht nehmen. {why} {text}")


def _candidates(names: List[str], newest: str, here: str) -> List[str]:
    """Which copies to try, one after the other. A name says nothing: anybody can make a file that
    looks like a newer one. A real one that the marker does not know yet has the next number.

    Never back to an older one than was here already. Somebody could put one there again that he
    has kept: with an account in it that is long gone, or with the images of that time."""
    known, mine = paircopy.number(newest), paircopy.number(here)
    names = [name for name in names if paircopy.number(name) >= mine]
    above = [name for name in names if paircopy.number(name) > known]
    return [*above[-2:], *names[len(above) :][:TRIES]]


def _bring(job: Job, index: Index) -> None:
    dirty = job.local.load(DIRTY_FILE)
    aside = None
    if dirty:
        dirty.setdefault("aside", ASIDE + time.strftime("%Y-%m-%d-%H%M%S"))
        job.local.save(DIRTY_FILE, dirty)  # if this run is cut off, the next one goes on in there
        aside = job.local.folder / dirty["aside"]

    def begin() -> None:
        job.local.save(HALF_FILE, {"name": index.name})
        # An update that was cut off here: there is nothing left of it to put right.
        safeupdate.journal_file(job.ctx.home).unlink(missing_ok=True)

    places, seal = _places(job), job.member.seal
    report = paircopy.bring_in(index, places, job.local, job.box, seal, aside, begin)
    _adapt(job, index)
    (job.local.folder / HALF_FILE).unlink(missing_ok=True)
    if aside:
        _only_the_newest(job, aside)
        (job.local.folder / DIRTY_FILE).unlink()
    _keep(job, report)


def _only_the_newest(job: Job, aside: Path) -> None:
    if not any(aside.iterdir()):
        aside.rmdir()  # nothing was replaced: what was kept before is still the newest
        return
    for old in job.local.folder.glob(ASIDE + "*"):
        if old != aside:
            with contextlib.suppress(OSError):
                files.remove_folder(old)


def _adapt(job: Job, index: Index) -> None:
    """The files of arr again, with what is different on this server."""
    ctx, home, member = job.ctx, job.ctx.home, job.member
    state, env = home.load_state(), home.env()
    state.nas = dict(member.nas)
    _adapt_card(job, state)
    for key in gate.OWN:
        env.pop(key, None)
    env.update(member.own)
    env.setdefault("CONFIG_ROOT", str(home.path / "config"))
    if NEWT in state.services() and not has_newt(member):
        env.update(NEWT_ID=MISSING, NEWT_SECRET=MISSING)  # compose wants something there
    here = backupcli._addresses(ctx.docker) if _docker_answers(job) else prepare.own_addresses()
    old = [address for address in index.about.get("addresses", []) if address not in here]
    if old and env.get("MOUSEHOLE_ALLOWED_HOSTS"):
        env["MOUSEHOLE_ALLOWED_HOSTS"] = backup.exchange_addresses(
            env["MOUSEHOLE_ALLOWED_HOSTS"], old, prepare.host_ip()
        )
    env = prepare.refresh_env(state, home, env)
    home.bringing_in = True
    try:
        install.write_all(ctx, state, env)
    finally:
        home.bringing_in = False
    install.ensure_folders(ctx, state, env)
    install.check_compose(ctx)
    _listeners(job, state)


def _adapt_card(job: Job, state: State) -> None:
    """``state`` comes from the other server, and so do Jellyfin's settings. The graphics card is
    this server's own: say what Jellyfin has to be switched to if that differs."""
    theirs, member = state.gpu, job.member
    wanted = theirs if member.gpu is None else member.gpu
    card = gpu.for_this_server(wanted)
    state.gpu = card
    if card != wanted:  # a device that is not there would keep Jellyfin from starting
        instead = f"nimmt hier die {gpu.TITLES[card]}-Grafik" if card else "startet hier ohne"
        why = (
            f"Die {gpu.TITLES[wanted]}-Grafik des anderen Servers gibt es hier nicht: "
            f"Jellyfin {instead}."
        )
    elif card != theirs:
        why = "Jellyfin bringt die Einstellung zur Grafikkarte vom anderen Server mit."
    else:
        return
    how = f"on {card}" if card else "off"
    job.note(f"{why} Nach einer Übernahme Jellyfin umstellen: sudo arr gpu {how}")


def _listeners(job: Job, state: State) -> None:
    """What containers ask arr for (``systemd.py``) needs somebody who listens on this server, too:
    the update button of AudioARR and Filmarr, and Backrest. The one for Backrest came with its
    folders."""
    button = updater.Systemd()
    if not state.updater:
        button.switch_off()
    elif button.available() and not button.serves(job.ctx.home):
        problem = button.switch_on(job.ctx.home)
        if problem:
            job.note(f"Der Update-Knopf ist hier noch nicht bereit: {problem}")
    if BACKREST not in state.services():
        backrest.Systemd().switch_off()


def practice(job: Job, newest: str = "") -> None:
    with safeupdate.alone(job.ctx.home, wait=True):  # an update from when this one had the lead
        index = _bring_newest(job, newest, repair=True)
    _need_docker(job)
    bring_images(job, index)
    _drop_old_images(job)
    state = job.ctx.home.load_state()
    if NEWT in state.services() and not has_newt(job.member):
        job.note("Newt hat hier keine eigene Site und startet bei einer Übernahme nicht.")
    look_at_server(job, state)
    _look_at_backups(job, state, index)


def bring_images(job: Job, index: Index) -> None:
    """The very images of the other server: with newer ones, a service could change its database so
    that the other server cannot read it any more."""
    docker, images = job.ctx.docker, index.about.get("images", {})
    complete = True
    for name, address in images.items():
        here = docker.digest_of(name)
        if address and here == address:
            continue
        if not address and here is not None:
            continue
        if not address:
            job.note(f"Das Image {name} gibt es nur auf {index.server}, es wurde dort gebaut.")
            continue
        job.ctx.console.say(f"Image {name} …")
        try:
            docker.bring_image(name, address)
        except UserError as error:
            job.note(str(error))
            complete = False
    if complete:
        _remember_images(job, images)


def _remember_images(job: Job, now: Dict[str, str]) -> None:
    """Keep in mind which images have a newer one by now. One that is only missing may belong to a
    service that was away while the copy was made."""

    def bare(name: str) -> str:
        return re.sub(r":[^:/]*$", "", name)

    known = job.local.load(IMAGES_FILE)
    before, newer = known.get("now", {}), {bare(name) for name in now}
    old = {address for name, address in before.items() if now.get(name, address) != address}
    old |= {name for name in before if name not in now and bare(name) in newer}
    old = {*old, *known.get("old", [])} - {"", *now, *now.values()}
    names = {name: address for name, address in {**before, **now}.items() if name not in old}
    job.local.save(IMAGES_FILE, {"now": names, "old": sorted(old)})


def _drop_old_images(job: Job) -> None:
    """Nobody works on a server that waits: with every update its disk would get fuller."""
    known = job.local.load(IMAGES_FILE)
    left = [image for image in known.get("old", []) if not job.ctx.docker.drop_image(image)]
    job.local.save(IMAGES_FILE, {**known, "old": left})


def look_at_server(job: Job, state: State) -> None:
    """What would stop the services from starting here."""
    busy = cmd._ports_in_use(cmd._published_ports(state))
    if busy:
        job.note(
            f"Auf diesem Server benutzt schon etwas anderes: Port {', '.join(map(str, busy))}. "
            "Bei einer Übernahme startet der Dienst dann nicht."
        )
    _look_at_networks(job, state)
    for service, device in job.ctx.docker.devices():
        if not Path(device).exists():
            job.note(f"{service} braucht {device}, das gibt es auf diesem Server nicht.")


def _look_at_networks(job: Job, state: State) -> None:
    """Does Docker have another network here with addresses of arr's? Then it cannot make those of
    arr, and without them nothing at all starts."""
    services, env = state.services(), job.ctx.home.env()
    ours = {"ARR_SUBNET": True, "ARR_NEWT_SUBNET": NEWT in services,
            "ARR_SOCKET_SUBNET": SOCKET_PROXY in services}  # fmt: skip
    others = job.ctx.docker.other_networks()
    for key in [key for key, used in ours.items() if used and env.get(key)]:
        net = ipaddress.ip_network(env[key], strict=False)
        for name, text in others:
            if net.overlaps(ipaddress.ip_network(text, strict=False)):
                job.note(
                    f"Die Adressen {net} hat auf diesem Server schon das Docker-Netz „{name}“. Bei "
                    "einer Übernahme startet hier dann nichts. Andere wählen, auf dem Server mit "
                    f"den Diensten: `sudo arr config set {key} …`, dann `sudo arr config apply`."
                )


def _look_at_backups(job: Job, state: State, index: Index) -> None:
    """Do the backups of Backrest go on here, or would they begin anew?"""
    number, env = index.about.get("backups"), job.ctx.home.env()
    if BACKREST not in state.services() or not number:
        return
    try:
        there = backrest.is_here(env, number)
    except OSError:  # a NAS that does not let root look
        return
    if not there:
        job.note(
            f"Backrest sichert nach {env['BACKUP_ROOT']}, und das ist hier ein anderer Ordner als "
            f"auf {index.server}: nach einer Übernahme beginnen die Sicherungen hier von vorn. "
            "Sie gehen weiter, wenn BACKUP_ROOT auf dem NAS liegt."
        )


# --- the NAS -----------------------------------------------------------------------------------


def mount(job: Job) -> None:
    """After a power cut the servers are often back before the NAS. Then its folder was not mounted
    and docker, which waits for it, did not start."""
    system = nascli.system_for()
    where = job.member.nas.get("mount", "")
    if where and not nas.is_mounted(system, where) and _in_fstab(system, job.member):
        result = _mount(system, where)
        if result.rc != 0:
            raise UserError(f"{where} lässt sich nicht einbinden: {result.text}")
        job.ctx.console.ok(f"{where} eingebunden.")
    if (not where or nas.is_mounted(system, where)) and not _docker_answers(job):
        _wake_docker()


def _mount(system: nas.System, where: str) -> nas.Result:
    """systemd does it. What we start ourselves is a part of the watcher, also the program behind a
    mount like sshfs: whenever the watcher starts anew it would end, and the NAS would be gone."""
    unit = system.run(["systemd-escape", "--path", "--suffix=mount", where]).stdout.strip()
    result = system.run(["systemctl", "start", unit], timeout=100)
    if result.rc == NOT_FOUND:  # the line came into /etc/fstab later
        system.run(["systemctl", "daemon-reload"])
        result = system.run(["systemctl", "start", unit], timeout=100)
    return result if result.rc != NOT_FOUND else system.run(["mount", where], timeout=60)


def _in_fstab(system: nas.System, member: Member) -> bool:
    if member.nas.get("protocol") != nas.EXTERN:
        return True
    with contextlib.suppress(OSError):
        text = system.fstab.read_text(encoding="utf-8")
        return nas.other_entry_for(text, member.nas["mount"]) is not None
    return False


# --- running one -------------------------------------------------------------------------------

JOBS: Dict[str, Callable[..., Any]] = {
    "stop": stop, "start": start, "copy": copy, "final": final, "bring": bring,
    "practice": practice, "mount": mount,
}  # fmt: skip
WAITING = ("copy", "final", "bring", "practice")
"""They change what is known of the copies, so one waits for the other."""


def run(ctx: Context, name: str, args: List[str]) -> List[str]:
    """Do it and return the notes. ``UserError``: it did not work."""
    if name == "tell":
        url = ctx.home.env().get("ARR_NOTIFY_URL", "")
        if url:
            notify.send(url, *args)
        return []
    job = Job.of(ctx)
    with _alone(job) if name in WAITING else contextlib.nullcontext():
        JOBS[name](job, *args)
    return job.notes
