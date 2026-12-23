"""``arr newt``: what Pangolin's Newt may reach.

The rules (which services, which network) are in ``newt.py``; this module reads the choice,
changes it and writes the files again. Newt itself is installed like any package
(``arr add newt``); its ID and secret come from the site page in Pangolin.
"""

from __future__ import annotations

import argparse
from typing import Dict, List, Tuple

from arrcli import firstrun, install, newt, prepare
from arrcli.catalog import GLUETUN, NEWT, SERVICES
from arrcli.config import State
from arrcli.context import Context
from arrcli.ui import UserError

ACTIONS = ["status", "allow", "deny"]


def _load(ctx: Context) -> Tuple[State, Dict[str, str]]:
    ctx.home.require_installed()
    state = ctx.home.load_state()
    if not state.newt:
        raise UserError("Newt ist nicht installiert. Dazunehmen: arr add newt")
    return state, ctx.home.env()


def _apply(
    ctx: Context, state: State, env: Dict[str, str], stop_first: List[str], no_apply: bool
) -> None:
    """Write the files again and let Docker pick up the change: a service whose networks changed
    is created again by ``up``. ``stop_first``: gluetun joining or leaving ``arr_newt`` cuts the
    services in its tunnel off, so they stop before and are created again."""
    c = ctx.console
    env = prepare.default_env(
        state, ctx.home, env, env["MEDIA_ROOT"], int(env["PUID"]), int(env["PGID"]), env["TZ"]
    )
    install.write_all(ctx, state, env)
    install.check_compose(ctx)
    if no_apply:
        c.say("Geschrieben, aber noch nicht übernommen. Übernehmen: arr config apply")
        return
    if stop_first:
        ctx.docker.compose("stop", *stop_first)
    ctx.docker.compose("up", "-d")
    c.ok("Übernommen. Newt sieht jetzt genau diese Dienste.")
    for text in firstrun.notes(state):
        c.warn(text)


def status(ctx: Context, a: argparse.Namespace) -> int:
    c = ctx.console
    state, env = _load(ctx)
    c.head("Pangolin (Newt)")
    c.say(f"  Pangolin:   {env.get('PANGOLIN_ENDPOINT') or '-'}")
    c.say(f"  Site-ID:    {env.get('NEWT_ID') or '-'}")
    try:
        running = NEWT in ctx.docker.running()
    except UserError:
        running = False
    c.say(f"  Newt:       {'läuft' if running else 'läuft nicht (arr logs newt)'}")
    found = newt.targets(state)
    c.say("")
    if found:
        c.say("Newt erreicht (das als Ziel in Pangolin eintragen):")
        for target in found:
            mark = "" if target.public else "   (Verwaltungswerkzeug)"
            c.say(f"  {target.title:<16} {target.url}{mark}")
    else:
        c.say("Newt erreicht nichts.")
    rest = newt.not_reached(state)
    if rest:
        c.dim(f"Nicht erreichbar für Newt (arr newt allow NAME): {', '.join(rest)}")
    if state.proxy == "none":
        c.say(
            "Die Apps glauben Newt noch nicht, wer der Besucher ist. Ist Newt der einzige Weg "
            "von außen: arr proxy set --mode newt"
        )
    for text in newt.warnings(state):
        c.warn(text)
    for text in newt.hints(state):
        c.say(f"  - {text}")
    return 0


def _names(state: State, a: argparse.Namespace, example: str) -> List[str]:
    if not a.names:
        raise UserError(f"Welcher Dienst? Zum Beispiel: arr newt {a.action} {example}")
    return newt.check_names(state, list(dict.fromkeys(a.names)))


def allow(ctx: Context, a: argparse.Namespace) -> int:
    c = ctx.console
    state, env = _load(ctx)
    names = _names(state, a, "jellyfin")
    admin = [SERVICES[n].title for n in names if not SERVICES[n].public]
    if admin:
        c.warn(
            f"{', '.join(admin)}: Verwaltungswerkzeug. Newt kommt aus dem lokalen Netz, und viele "
            "dieser Dienste lassen Zugriffe von dort ohne Anmeldung zu. Legst du in Pangolin "
            "eine Ressource dafür an, dort die Anmeldung einschalten."
        )
        if not c.confirm("Newt trotzdem darauf zugreifen lassen?", default=False):
            c.say("Abgebrochen. (Ohne Terminal bestätigt -y.)")
            return 1
    through_before = state.edge_through_gluetun()
    new = [n for n in names if n not in state.newt_services]
    state.newt_services += new
    if not new:
        c.say("Newt darf das schon.")
        return 0
    c.ok(f"Newt darf jetzt auch: {', '.join(names)}")
    inside = [SERVICES[n].title for n in new if n in state.tunnelled()]
    if inside:
        c.warn(newt.tunnel_warning(inside))
    changes_gluetun = state.edge_through_gluetun() and not through_before
    _apply(ctx, state, env, [GLUETUN, *state.tunnelled()] if changes_gluetun else [], a.no_apply)
    return 0


def deny(ctx: Context, a: argparse.Namespace) -> int:
    c = ctx.console
    state, env = _load(ctx)
    names = _names(state, a, "qbittorrent")
    gone = [n for n in names if n in state.newt_services]
    if not gone:
        c.say("Newt darf das nicht, es gibt nichts wegzunehmen.")
        return 0
    through_before = state.edge_through_gluetun()
    state.newt_services = [n for n in state.newt_services if n not in gone]
    c.ok(f"Newt darf nicht mehr: {', '.join(gone)}")
    changes_gluetun = through_before and not state.edge_through_gluetun()
    _apply(ctx, state, env, [GLUETUN, *state.tunnelled()] if changes_gluetun else [], a.no_apply)
    return 0


HANDLERS = {"status": status, "allow": allow, "deny": deny}


def cmd_newt(ctx: Context, a: argparse.Namespace) -> int:
    return HANDLERS[a.action](ctx, a)
