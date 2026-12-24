"""``arr updater``: the update button in AudioARR and Filmarr, on, off, and how it goes.

How a request gets from the app to arr is in ``updater.py``, how an update goes in
``safeupdate.py``.
"""

from __future__ import annotations

import argparse
import os
from typing import Dict, List, Tuple

from arrcli import gate, install, prepare, safeupdate, updater
from arrcli.catalog import SERVICES, service_titles, updatable
from arrcli.config import State
from arrcli.connect.apps import App
from arrcli.context import Context
from arrcli.http import HttpError
from arrcli.ui import UserError

ACTIONS = ["status", "on", "off", "run"]


def _load(ctx: Context) -> Tuple[State, Dict[str, str]]:
    ctx.home.require_installed()
    return ctx.home.load_state(), ctx.home.env()


def _need_root(action: str) -> None:
    if os.geteuid() != 0:
        raise UserError(f"Das geht nur als root (systemd-Dienst): sudo arr updater {action}")


def _apply(ctx: Context, state: State, env: Dict[str, str]) -> None:
    """Write the files again and create the apps anew, with or without the two folders."""
    env = prepare.refresh_env(state, ctx.home, env)
    install.write_all(ctx, state, env)
    install.ensure_folders(ctx, state, env)
    install.check_compose(ctx)
    names = updatable(state.services())
    running = [n for n in ctx.docker.running_services() if n in names]
    if running:
        ctx.docker.compose("up", "-d", "--no-deps", *running)


def switch_on(ctx: Context) -> int:
    c = ctx.console
    _need_root("on")
    state, env = _load(ctx)
    names = updatable(state.services())
    if not names:
        raise UserError("Weder AudioARR noch Filmarr ist installiert: arr add audioarr")
    titles = service_titles(names)
    c.say(
        f"Danach kann ein Admin in {titles} auf „Jetzt aktualisieren“ klicken. Die App bekommt "
        "keinen Docker-Zugang: sie legt nur einen Auftrag in einen Ordner, und arr prüft ihn auf "
        "diesem Server und führt ihn aus. Es geht nur um ihre eigene nächste Version."
    )
    c.say(f"Dafür legt arr einen systemd-Dienst an und startet {titles} einmal neu.")
    if not c.confirm("Einschalten?", default=c.interactive):
        c.say("Abgebrochen.")
        return 1
    for path in updater.writable_by_others(ctx.home):
        c.warn(
            f"In {path} darf nicht nur root schreiben. Der Dienst läuft als root: wer dort etwas "
            "ändert, bestimmt mit, was root tut."
        )
    _switch_hint_on(ctx, names)  # before the apps start anew: now they answer
    state.updater = True
    with safeupdate.undisturbed(ctx.home):
        _apply(ctx, state, env)
    systemd = updater.Systemd()
    if systemd.available():
        problem = systemd.switch_on(ctx.home)
        if problem:
            raise UserError(f"systemd nimmt den Dienst nicht an: {problem}")
        c.ok("Eingeschaltet, arr wartet auf Aufträge.")
    else:
        c.warn(
            "Hier läuft kein systemd. Damit Aufträge ankommen, diesen Befehl jede Minute als root "
            f"starten lassen (cron): {updater.program()} --home {ctx.home.path} updater run"
        )
    c.say(f"Der Knopf steht in {titles} unter System → Updates, sobald es eine neue Version gibt.")
    for name, version in safeupdate.summary(ctx.home).items():
        if (safeupdate.parse(version) or (0, 0, 0)) <= updater.LAST_WITHOUT[name]:
            c.say(
                f"{SERVICES[name].title} {version} kennt den Knopf noch nicht. Gibt es eine neuere "
                f"Version, holt sie: sudo arr update {name}"
            )
    return 0


def _switch_hint_on(ctx: Context, names: List[str]) -> None:
    """The apps only look for new versions if they are told to; without that there is no button.
    arr does it where it has the API key."""
    by_hand = []
    for name in names:
        key = (ctx.home.secrets().get(name) or {}).get("api_key", "")
        address = f"http://127.0.0.1:{SERVICES[name].published_port}"
        try:
            if not key:
                raise HttpError(0, "no key")
            App(name, address).with_key(key).patch("/api/v1/settings/updates", {"enabled": True})
        except HttpError:
            by_hand.append(name)
    if by_hand:
        ctx.console.say(
            f"In {service_titles(by_hand)} noch den Update-Hinweis einschalten: Einstellungen → "
            "Verbindungen → Update-Hinweis."
        )


def switch_off(ctx: Context) -> int:
    c = ctx.console
    _need_root("off")
    state, env = _load(ctx)
    updater.Systemd().switch_off()
    if not state.updater:
        c.say("Der Update-Knopf ist nicht eingeschaltet.")
        return 0
    state.updater = False
    with safeupdate.undisturbed(ctx.home):
        _apply(ctx, state, env)
    c.ok("Ausgeschaltet. Die Apps zeigen wieder nur, dass es eine neue Version gibt.")
    return 0


def status(ctx: Context) -> int:
    c = ctx.console
    state, _env = _load(ctx)
    versions = safeupdate.summary(ctx.home)
    c.head("Update-Knopf in AudioARR und Filmarr")
    if not state.updater:
        c.say("  Aus. Einschalten: sudo arr updater on")
    elif updater.Systemd().serves(ctx.home):
        c.say("  Ein, arr wartet auf Aufträge.")
    else:
        c.warn(
            "Eingeschaltet, aber der systemd-Dienst läuft nicht: Aufträge bleiben liegen. "
            "Neu anlegen: sudo arr updater on. Was er sagt: journalctl -u arr-updater"
        )
    for name, version in versions.items():
        c.say("")
        c.say(f"{SERVICES[name].title} {version}")
        job = updater.last_job(ctx.home, name)
        if job:
            when = (job.finished_at or job.started_at).replace("T", " ").replace("Z", " UTC")
            words = job.words() if job.state != "running" else safeupdate.STEP_WORDS[job.step]
            c.say(f"  Letzter Auftrag ({when}): {job.old} → {job.new}. {words}")
        copies = safeupdate.backups(ctx.home, name)
        if copies:
            c.say(f"  Sicherungen: {', '.join(p.name for p in copies)}  (in {copies[0].parent})")
    c.say("")
    c.dim("Von Hand, mit derselben Sicherung: sudo arr update audioarr")
    return 0


def run(ctx: Context) -> int:
    _load(ctx)
    jobs = updater.run(ctx)
    for job in jobs:
        say = ctx.console.ok if job.state == "done" else ctx.console.warn
        say(f"{job.title}: {job.words()}" + (f"\n{job.detail}" if job.detail else ""))
    return 0  # a failed update is told in the app; the service itself has done its work


def cmd_updater(ctx: Context, a: argparse.Namespace) -> int:
    if a.action != "status":
        gate.require_open(ctx.home.path)  # of two servers only the one that runs the apps
    return {"on": switch_on, "off": switch_off, "status": status, "run": run}[a.action](ctx)
