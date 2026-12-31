"""``arr gpu``: whether Jellyfin and Tdarr convert video on the graphics card.

Which card the server has is found by ``gpu.py``, the containers get it through ``compose.py``,
and Jellyfin is switched over through its API (``connect/hwaccel.py``).
"""

from __future__ import annotations

import argparse
import time
from typing import Dict, List, Tuple

from arrcli import gate, gpu, install, prepare, proxy
from arrcli.catalog import SERVICES, service_titles
from arrcli.config import State
from arrcli.connect import hwaccel, setup
from arrcli.connect.keys import discover
from arrcli.context import Context
from arrcli.firstrun import answers
from arrcli.http import HttpError
from arrcli.pair import Local
from arrcli.ui import UserError

ACTIONS = ["status", "on", "off"]
WHERE = "Jellyfin: Dashboard → Wiedergabe → Transkodierung → Hardwarebeschleunigung"


def args(**values: object) -> argparse.Namespace:
    """The arguments of ``arr gpu`` for a call from inside arr."""
    base: Dict[str, object] = {"action": "status", "kind": None, "no_apply": False}
    return argparse.Namespace(**{**base, **values})


def jellyfin_url() -> str:
    """How arr reaches Jellyfin: the port the server publishes."""
    return f"http://127.0.0.1:{SERVICES['jellyfin'].published_port}"


def _load(ctx: Context) -> Tuple[State, Dict[str, str]]:
    ctx.home.require_installed()
    return ctx.home.load_state(), ctx.home.env()


def _users(state: State) -> List[str]:
    """The installed services that convert video."""
    return [n for n in state.services() if SERVICES[n].gpu]


def _remember(ctx: Context, card: str) -> None:
    """With two servers each keeps its own choice (``pair.json``): the other one's settings come
    over with every copy."""
    if not gate.paired(ctx.home.path):
        return
    local = Local(ctx.home)
    member = local.member()
    member.gpu = card
    local.save_member(member)


def _load_to_change(ctx: Context) -> Tuple[State, Dict[str, str]]:
    state, env = _load(ctx)
    gate.require_open(ctx.home.path)  # before the choice is noted and Jellyfin is asked
    return state, env


def status(ctx: Context, a: argparse.Namespace) -> int:
    c = ctx.console
    state, _env = _load(ctx)
    found, users = gpu.detect(), _users(state)
    c.head("Grafikkarte")
    c.say(f"  Im Server:     {', '.join(gpu.TITLES[k] for k in found) or 'keine gefunden'}")
    c.say(f"  arr nutzt:     {gpu.TITLES[state.gpu] if state.gpu else 'aus'}")
    if state.gpu:
        c.say(f"  Bekommen sie:  {service_titles(users) or '-'}")
        problem = gpu.problem(state.gpu)
        if problem:
            c.warn(problem)
    elif found and users:
        c.say(f"Einschalten (für {service_titles(users)}): arr gpu on")
    elif not found:
        c.dim(f"In Proxmox, LXC oder VM muss die Karte durchgereicht werden: {gpu.MANUAL}")
    return 0


def _apply(
    ctx: Context, state: State, env: Dict[str, str], services: List[str], no_apply: bool
) -> bool:
    """Write the files again and let those containers be made anew. ``False``: only written."""
    env = prepare.refresh_env(state, ctx.home, env)
    install.write_all(ctx, state, env)
    install.check_compose(ctx)
    if no_apply:
        ctx.console.say("Geschrieben, aber noch nicht übernommen. Übernehmen: arr config apply")
        return False
    try:
        ctx.docker.compose("up", "-d", *services)
    except UserError as error:
        if not state.gpu:
            raise
        raise UserError(f"{error}\nWieder ohne Grafikkarte: arr gpu off") from None
    return True


def _jellyfin(
    ctx: Context, state: State, env: Dict[str, str], card: str, say_how: bool = True
) -> None:
    """Switch Jellyfin to ``card`` (empty: back to the processor). Without a key of its API (its
    account is the person's own) say where to click (``say_how``)."""
    c = ctx.console
    wanted = hwaccel.NAMES[hwaccel.TYPES[card] if card else "none"]
    by_hand = f"{WHERE}: „{wanted}“ wählen."
    item = discover(proxy.config_root(ctx.home, env), ["jellyfin"]).get("jellyfin")
    if item is None or not item.api_key:
        if say_how:
            c.say(by_hand)
        return
    url = jellyfin_url()
    for _ in range(30):  # it was just started again
        if answers("jellyfin", url):
            break
        time.sleep(2)
    jellyfin = setup.Jellyfin(url, item.api_key)
    try:
        if not card:
            if hwaccel.switch_off(jellyfin):
                c.ok("Jellyfin rechnet wieder auf dem Prozessor um.")
            return
        if hwaccel.current(jellyfin) == hwaccel.TYPES[card]:
            c.ok(f"Jellyfin nutzt schon {wanted}.")
            return
        device = "" if card == "nvidia" else gpu.device(card)
        hwaccel.switch_on(jellyfin, card, device, hwaccel.ask_card(ctx.docker, card, device))
        c.ok(f"Jellyfin rechnet jetzt mit {wanted} um.")
    except HttpError as error:
        c.warn(f"Jellyfin ließ sich nicht umstellen ({error.message}). {by_hand}")


def on(ctx: Context, a: argparse.Namespace) -> int:
    state, env = _load_to_change(ctx)
    users = _users(state)
    if not users:
        raise UserError(
            "Weder Jellyfin noch Tdarr ist eingerichtet. Zuerst: arr add movies (oder series)."
        )
    kind = a.kind or gpu.best(gpu.detect())
    if not kind:
        raise UserError(
            "In diesem Server ist keine Grafikkarte zu sehen. In einem Proxmox-LXC oder einer VM "
            f"muss sie erst durchgereicht werden: {gpu.MANUAL}"
        )
    problem = gpu.problem(kind)
    if problem:
        raise UserError(problem)
    state.gpu = kind
    _remember(ctx, kind)
    ctx.console.say(f"{gpu.TITLES[kind]}-Grafik für {service_titles(users)} (startet neu).")
    if _apply(ctx, state, env, users, a.no_apply) and "jellyfin" in users:
        _jellyfin(ctx, state, env, kind)
    return 0


def off(ctx: Context, a: argparse.Namespace) -> int:
    c = ctx.console
    state, env = _load_to_change(ctx)
    users = _users(state)
    if not state.gpu:
        c.say("Die Grafikkarte ist schon aus.")
        # Jellyfin may still name one, after a move to a server without it.
        if "jellyfin" in users and not a.no_apply:
            _jellyfin(ctx, state, env, "", say_how=False)
        return 0
    state.gpu = ""
    _remember(ctx, "")
    # Jellyfin first, while it still has the card: nothing that starts to play in between breaks.
    if "jellyfin" in users and not a.no_apply:
        _jellyfin(ctx, state, env, "")
    if _apply(ctx, state, env, users, a.no_apply):
        c.ok(f"{service_titles(users)}: wieder ohne Grafikkarte.")
    return 0


HANDLERS = {"status": status, "on": on, "off": off}


def cmd_gpu(ctx: Context, a: argparse.Namespace) -> int:
    if a.kind and a.action != "on":
        raise UserError("Eine Karte nennt man nur beim Einschalten: arr gpu on intel")
    return HANDLERS[a.action](ctx, a)
