"""Services whose first visitor becomes the admin: Jellyfin, Audiobookshelf and Seerr.

``arr connect`` is that visitor (``connect/setup.py``), or the person in the home network. Under a
public name it can be anybody, so such a name has to wait until the service is set up
(``State.proxy_waiting``): arr's
Caddy answers with a short note instead, and for Newt or a proxy of the person's own arr says to
wait with it. ``review`` runs with every ``install.write_all``, and ``arr connect`` looks again.
"""

from __future__ import annotations

from typing import Dict, List, Optional, Tuple

from arrcli.catalog import SERVICES, service_titles
from arrcli.config import State
from arrcli.http import Http, HttpError

PROBES: Dict[str, Tuple[str, str]] = {
    "jellyfin": ("/System/Info/Public", "StartupWizardCompleted"),
    "audiobookshelf": ("/status", "isInit"),
    "seerr": ("/api/v1/settings/public", "initialized"),
}
"""Where a service says to everybody that it is set up, and the name of the value."""


def is_set_up(name: str, url: str = "") -> Optional[bool]:
    """Has somebody been through the first setup? ``None``: the service does not answer (yet)."""
    path, key = PROBES[name]
    try:
        answer = Http(url or f"http://127.0.0.1:{SERVICES[name].published_port}", timeout=5).get(
            path
        )
    except HttpError as error:
        # Refused or still starting. Any other status is not what a fresh service says: somebody
        # has been at its settings (another base path).
        return None if error.status == 0 or error.status >= 500 else True
    if not isinstance(answer, dict):
        return True
    # While Jellyfin starts, a small server answers in its place, and that one writes the names
    # with a small first letter: `startupWizardCompleted`.
    said = {str(name).lower(): value for name, value in answer.items()}
    return bool(said.get(key.lower(), True))


def answers(name: str, url: str = "") -> bool:
    """Is the service itself there? (While Jellyfin starts, another server stands in for it.)"""
    path, key = PROBES[name]
    try:
        answer = Http(url or f"http://127.0.0.1:{SERVICES[name].published_port}", timeout=5).get(
            path
        )
    except HttpError as error:
        return 0 < error.status < 500
    if not isinstance(answer, dict) or key in answer:
        return True
    return key.lower() not in {str(said).lower() for said in answer}


def offered(state: State) -> List[str]:
    """What visitors from outside can reach, or will: over the proxy or over Newt."""
    return list(dict.fromkeys([*state.exposed(), *state.newt_reach()]))


def review(state: State, before: List[str]) -> None:
    """Work out which of the offered services have to wait. ``before`` is what was offered until
    now: that stays open if its service just does not answer; a new one waits until it does."""
    waiting = []
    for name in offered(state):
        if name not in PROBES:
            continue
        ready = is_set_up(name)
        unknown = ready is None and (name not in before or name in state.proxy_waiting)
        if ready is False or unknown:
            waiting.append(name)
    state.proxy_waiting = waiting


def notes(state: State) -> List[str]:
    """What the person has to know about the services that wait."""
    if not state.proxy_waiting:
        return []
    first = "Wer so einen Dienst zuerst öffnet, wird dort Admin: `arr connect` legt ihn an"
    found = []
    closed = [n for n in state.proxy_waiting if state.proxy == "caddy" and n in state.exposed()]
    if closed:
        found.append(
            f"Unter dem öffentlichen Namen noch zu: {service_titles(closed)}. {first} "
            "und öffnet die Namen."
        )
    through_newt = state.newt_reach()
    by_hand = [n for n in state.proxy_waiting if n not in closed or n in through_newt]
    if by_hand:
        where = "in Pangolin" if set(by_hand) & set(through_newt) else "in deinem Proxy"
        found.append(
            f"Noch nicht eingerichtet: {service_titles(by_hand)}. {first}. Erst "
            f"danach {where} eintragen."
        )
    return found
