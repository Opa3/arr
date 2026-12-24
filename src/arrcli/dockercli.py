"""``arr docker``: which services may ask Docker what.

Nobody but the socket proxy has the Docker socket (``catalog.SOCKET_PROXY``). What it lets through
for each service is in the catalogue; ``full`` lifts that for one of them, because a person wants
to do more with it (stacks and new containers in Dockhand).
"""

from __future__ import annotations

import argparse
from typing import Dict, List, Tuple

from arrcli import install, prepare
from arrcli.catalog import SERVICES, docker_access
from arrcli.config import State
from arrcli.context import Context
from arrcli.ui import UserError

ACTIONS = ["status", "full", "limited"]
OWNS = "kann Container anlegen und damit den ganzen Server übernehmen"


def words(state: State, name: str) -> str:
    """What a service may do with Docker."""
    access = state.docker_access_of(name)
    if access is None:
        return "nichts"
    return f"{access.words} ({OWNS})" if access.owns_server else access.words


def lines(state: State) -> List[str]:
    """One line for each installed service that works with Docker."""
    names = docker_access(state.services())
    return [f"{SERVICES[name].title}: {words(state, name)}" for name in names]


def _load(ctx: Context) -> Tuple[State, Dict[str, str]]:
    ctx.home.require_installed()
    state = ctx.home.load_state()
    if not docker_access(state.services()):
        raise UserError(
            "Keiner deiner Dienste arbeitet mit Docker. Das tun Dockhand, Beszel-Agent, Autoheal "
            "und Watchtower."
        )
    return state, ctx.home.env()


def status(ctx: Context, a: argparse.Namespace) -> int:
    c = ctx.console
    state, _ = _load(ctx)
    c.head("Docker-Zugang (über den Socket-Proxy)")
    for name in docker_access(state.services()):
        c.say(f"  {SERVICES[name].title:<14} {words(state, name)}")
    c.dim("Alles andere lehnt der Socket-Proxy ab. Was er ablehnt, zeigt `arr logs socket-proxy`.")
    return 0


def _change(ctx: Context, a: argparse.Namespace, full: bool) -> int:
    c = ctx.console
    state, env = _load(ctx)
    able = docker_access(state.services())
    if not a.names:
        raise UserError(f"Welcher Dienst? Zum Beispiel: arr docker {a.action} {able[0]}")
    for name in a.names:
        if name not in able:
            raise UserError(f"„{name}“ arbeitet hier nicht mit Docker. Möglich: {', '.join(able)}")
    before = list(state.docker_full)
    if full:
        state.docker_full += [n for n in dict.fromkeys(a.names) if n not in before]
    else:
        state.docker_full = [n for n in before if n not in a.names]
    if state.docker_full == before:
        c.say("Das ist schon so eingestellt.")
        return 0
    if full:
        c.warn(
            f"{', '.join(SERVICES[n].title for n in a.names)}: {OWNS}. Wer dort hineinkommt, hat "
            "dann alles, was auf dem Server liegt."
        )
        if not c.confirm("Trotzdem alles erlauben?", default=False):
            c.say("Abgebrochen. (Ohne Terminal bestätigt -y.)")
            return 1
    env = prepare.refresh_env(state, ctx.home, env)
    install.write_all(ctx, state, env)
    install.check_compose(ctx)
    if a.no_apply:
        c.say("Geschrieben, aber noch nicht übernommen. Übernehmen: arr config apply")
        return 0
    ctx.docker.compose("up", "-d")
    for name in a.names:
        c.ok(f"{SERVICES[name].title}: {words(state, name)}")
    return 0


def cmd_docker(ctx: Context, a: argparse.Namespace) -> int:
    if a.action == "status":
        return status(ctx, a)
    return _change(ctx, a, full=a.action == "full")
