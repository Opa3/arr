"""``arr backrest``: how the backups by themselves go, and the copy that Backrest asks for.

What the two say to each other is in ``backrest.py``, how the copy is made in ``mirror.py``.
"""

from __future__ import annotations

import argparse
import os
from datetime import datetime
from pathlib import Path
from typing import Dict, Tuple

from arrcli import backrest, backupcli, install, mirror, prepare, proxy, safeupdate
from arrcli.catalog import BACKREST, SERVICES
from arrcli.config import State, owner_of
from arrcli.context import Context
from arrcli.nas import size_text
from arrcli.ui import UserError

ACTIONS = ["status", "copy", "accept", "run"]


def _load(ctx: Context) -> Tuple[State, Dict[str, str]]:
    ctx.home.require_installed()
    state = ctx.home.load_state()
    if BACKREST not in state.services():
        raise UserError("Backrest ist nicht installiert: sudo arr add backup")
    return state, ctx.home.env()


def _need_root(action: str) -> None:
    if os.geteuid() != 0:
        raise UserError(f"Das geht nur als root: sudo arr backrest {action}")


def make_copy(ctx: Context) -> mirror.Result:
    """Bring the copy of the settings up to date."""
    home = ctx.home
    state, env = _load(ctx)
    mine = proxy.config_root(home, env)
    if not (mine / BACKREST / "config.json").is_file():
        raise UserError(  # it would make an empty copy, and Backrest a backup of that
            f"In {mine} fehlen die Einstellungen, sogar die von Backrest. Ist die Platte mit dem "
            "Ordner nicht eingehängt?"
        )
    with safeupdate.undisturbed(home, wait=True):
        manifest, login = backupcli.manifest_of(ctx, state, env, moved=False, size=0)
        result = mirror.refresh(
            home, backrest.settings(home), backrest.index(home), manifest, login, owner_of(env)
        )
    backrest.tell_problems(home, result.problems)
    return result


def run(ctx: Context) -> int:
    """What the systemd unit calls: Backrest is about to make a backup and waits for the copy."""
    home = ctx.home
    _load(ctx)
    number = backrest.take_request(home)
    if not number:
        return 0
    backrest.answer(home, number, "running")
    try:
        result = make_copy(ctx)
    except BaseException as error:  # Backrest has to hear it, whatever it was
        backrest.answer(home, number, "failed", str(error) or error.__class__.__name__)
        raise
    backrest.answer(home, number, "done")
    _say(ctx, result)
    return 0


def copy(ctx: Context) -> int:
    _need_root("copy")
    _say(ctx, make_copy(ctx))
    return 0


def _say(ctx: Context, result: mirror.Result) -> None:
    changed = f"{result.copied} Dateien waren neu oder geändert"
    ctx.console.ok(f"Kopie der Einstellungen: {size_text(result.size)}, {changed}.")
    for text in result.problems:
        ctx.console.warn(text)


def accept(ctx: Context) -> int:
    """Another drive is in the place of the one with the backups, and that is meant to be so."""
    _need_root("accept")
    state, env = _load(ctx)
    where = env["BACKUP_ROOT"]
    if not backrest.disk_missing(ctx.home, env):
        ctx.console.say(f"{where} ist schon die richtige Platte.")
        return 0
    if not ctx.console.confirm(
        f"Ab jetzt nach {where} sichern, so wie es gerade eingehängt ist?", default=False
    ):
        ctx.console.say("Abgebrochen.")
        return 1
    backrest.forget_disk(ctx.home)
    install.ensure_folders(ctx, state, env)
    ctx.docker.compose("up", "-d", "--force-recreate", "--no-deps", BACKREST)
    ctx.console.ok("Übernommen. Die nächste Sicherung geht dorthin.")
    return 0


def _date(when: float) -> str:
    return f"{datetime.fromtimestamp(when):%Y-%m-%d %H:%M}"


def status(ctx: Context) -> int:
    c, home = ctx.console, ctx.home
    _state, env = _load(ctx)
    c.head("Sicherungen mit Backrest")
    c.say(f"  Oberfläche:  http://{prepare.host_ip()}:{SERVICES[BACKREST].published_port}")
    c.say("  Zugang:      arr credentials")
    where = backrest.root(env) / backrest.repo(home)
    last = backrest.last_backup(home, env)
    c.say(f"  Ziel:        {where}")
    c.say(f"  Zuletzt:     {_date(last) if last else 'noch keine Sicherung'}")
    good = _drive(ctx, env, where, last)
    good = _copy_state(ctx) and good
    units = backrest.Systemd()
    if not units.available():
        c.say("")
        c.say(backrest.by_cron(home))
    elif not units.serves(home):
        good = False
        c.warn(
            "Niemand hört auf Backrest, es kann nichts sichern. Neu anlegen: sudo arr config "
            "apply. Was der Dienst sagt: journalctl -u arr-backrest"
        )
    c.say("")
    c.dim("Zeitplan, weitere Ziele, Meldungen und das Zurückholen einzelner Dateien: in Backrest.")
    c.dim(f"Alles zurückspielen: sudo arr restore {where}")
    return 0 if good else 1


OLD = 3 * 24 * 3600
"""So long after the last backup something is wrong, if there is one every night."""


def _drive(ctx: Context, env: Dict[str, str], where: Path, last: float) -> bool:
    c = ctx.console
    if backrest.disk_missing(ctx.home, env):
        c.warn(backrest.NOT_THE_DISK.format(env["BACKUP_ROOT"]))
        return False
    if backrest.same_drive(ctx.home, env):
        c.warn(
            "Die Sicherungen liegen auf derselben Platte wie die Einstellungen. Das hilft, wenn "
            "etwas gelöscht oder kaputt konfiguriert ist, aber nicht, wenn die Platte stirbt. "
            "Besser: eine andere Platte oder ein NAS (arr config set BACKUP_ROOT /…, dann arr "
            "config apply), oder in Backrest ein zweites Ziel."
        )
    if last and datetime.now().timestamp() - last > OLD:
        c.warn("Die letzte Sicherung ist mehrere Tage alt. Backrest zeigt, woran es liegt.")
        return False
    return True


def _copy_state(ctx: Context) -> bool:
    c, home = ctx.console, ctx.home
    state, text, when = backrest.last_answer(home)
    if state == "failed":
        c.warn(f"Die letzte Kopie der Einstellungen ({_date(when)}) ging nicht: {text}")
        return False
    problems = backrest.last_problems(home)
    for line in problems:
        c.warn(line)
    return not problems


def cmd_backrest(ctx: Context, a: argparse.Namespace) -> int:
    return {"status": status, "copy": copy, "accept": accept, "run": run}[a.action](ctx)
