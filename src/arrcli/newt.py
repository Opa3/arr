"""Pangolin's Newt: which services it may reach, and the words for it.

Newt is the connector on the server that Pangolin (on a VPS or in the cloud) talks to: Pangolin
sends it "open a connection to ``jellyfin:8096``", and Newt does. Whatever Newt can reach is
therefore what a Pangolin account (or a stolen Newt secret) can reach too, so arr keeps it small:

- Newt runs in its own network, ``arr_newt``, and in no other.
- Only the services that were let in (``arr newt allow``) join that network. By default these are
  the ones made for people: Jellyfin, Seerr, Audiobookshelf, AudioARR, Filmarr.
- Newt gets no Docker socket, no host network, no privileges and no published ports.

What this cannot stop: Newt is a container that may open connections to the internet, to the
other machines of the home network and to the ports that the host publishes (through the
address of the Docker host). A firewall rule on the server is the way to close those; arr does not
write one. The rest of this module is pure (state in, text out); ``newtcli.py`` is the command.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import List

from arrcli import firstrun
from arrcli.catalog import NEWT, SERVICES
from arrcli.config import State
from arrcli.ui import Console, UserError


def reachable(name: str) -> bool:
    """Has a web interface (a port) that Newt could be pointed at."""
    return name in SERVICES and name != NEWT and SERVICES[name].published_port > 0


def default_services(state: State) -> List[str]:
    """What Newt may reach unless the person says otherwise: the installed services made for
    people."""
    return [n for n in state.services() if SERVICES[n].public and reachable(n)]


def offer_new(state: State, names: List[str]) -> List[str]:
    """After ``arr add``: the services made for people that came with it are let in too (if
    Newt is installed). Returns what was added."""
    if not state.newt:
        return []
    added = [
        n for n in names if SERVICES[n].public and reachable(n) and n not in state.newt_services
    ]
    state.newt_services += added
    return added


def check_names(state: State, names: List[str]) -> List[str]:
    """The names as they are, or ``UserError`` if one cannot be let in."""
    installed = state.services()
    for name in names:
        if name not in SERVICES:
            raise UserError(
                f"Einen Dienst „{name}“ gibt es nicht. Installiert: {', '.join(installed)}"
            )
        if name not in installed:
            raise UserError(f"„{name}“ ist nicht installiert. Installiert: {', '.join(installed)}")
        if not reachable(name):
            raise UserError(f"„{name}“ hat keine Weboberfläche, auf die Newt zeigen könnte.")
    return names


@dataclass(frozen=True)
class Target:
    name: str
    title: str
    host: str
    """What goes into Pangolin as the address: the container name, or ``gluetun`` in the tunnel."""
    port: int
    """The port inside the container (Newt is in the same Docker network: not the one published
    on the server)."""
    public: bool
    tunnel: bool

    @property
    def url(self) -> str:
        return f"http://{self.host}:{self.port}"


def targets(state: State) -> List[Target]:
    """The services Newt reaches now, with the address to enter in Pangolin."""
    found = []
    for name in state.newt_reach():
        svc = SERVICES[name]
        tunnel = name in state.tunnelled()
        found.append(
            Target(
                name,
                svc.title,
                "gluetun" if tunnel else name,
                svc.port_in(tunnel),
                svc.public,
                tunnel,
            )
        )
    return found


def not_reached(state: State) -> List[str]:
    """Installed services with a web interface that Newt cannot reach."""
    inside = set(state.newt_reach())
    return [n for n in state.services() if reachable(n) and n not in inside]


def admin_warning(titles: List[str]) -> str:
    what = "ist ein Verwaltungswerkzeug" if len(titles) == 1 else "sind Verwaltungswerkzeuge"
    return (
        f"{', '.join(titles)} {what} und für Newt erreichbar. Viele lassen Zugriffe aus dem "
        "„lokalen Netz“ ohne Anmeldung zu, und für sie kommt Newt aus dem lokalen Netz. Legst "
        "du in Pangolin eine Ressource dafür an, dort die Anmeldung für die Ressource "
        "einschalten und im Dienst selbst die Anmeldung für alle."
    )


def tunnel_warning(titles: List[str]) -> str:
    verb = "läuft" if len(titles) == 1 else "laufen"
    return (
        f"{', '.join(titles)} {verb} im VPN-Tunnel. Newt erreicht das über gluetun, und die "
        "Dienste im Tunnel teilen sich eine Adresse: damit erreicht Newt alles, was im Tunnel "
        "läuft, nicht nur dies (`arr vpn status`). Lieber den Dienst aus dem Tunnel nehmen "
        "(`arr vpn remove NAME`)."
    )


def warnings(state: State) -> List[str]:
    """What is risky about the current choice, in words for the person."""
    found = firstrun.notes(state)
    admin = [t.title for t in targets(state) if not t.public]
    if admin:
        found.append(admin_warning(admin))
    tunnelled = [t.title for t in targets(state) if t.tunnel]
    if tunnelled:
        found.append(tunnel_warning(tunnelled))
    return found


def hints(state: State) -> List[str]:
    """What the person still does in Pangolin."""
    if not targets(state):
        return ["Newt erreicht noch nichts. Dazunehmen: arr newt allow NAME"]
    return [
        "In Pangolin: Ressource anlegen, als Ziel die Site mit diesem Newt wählen, Methode http, "
        "als Adresse und Port die Zeile aus der Liste.",
        "Newt meldet sich erst, wenn ID und Secret stimmen: `arr logs newt` zeigt, ob die "
        "Verbindung steht.",
    ]


# --- the questions of ``arr install`` and ``arr add`` ----------------------------------------


def parse_names(text: str) -> List[str]:
    return [part.strip().lower() for part in text.split(",") if part.strip()]


def choose_services(console: Console, state: State, given: str = "") -> None:
    """Choose what Newt may reach: ``given`` (``--newt-services``) if there is one, else ask
    (with a terminal), else the services made for people."""
    if given:
        state.newt_services = check_names(state, parse_names(given))
        return
    default = default_services(state)
    if not console.interactive:
        state.newt_services = default
        return
    options = [
        (n, SERVICES[n].title, SERVICES[n].description) for n in state.services() if reachable(n)
    ]
    console.say("")
    console.say(
        "Was darf Newt erreichen? Nur was hier steht, kann Pangolin von dir aus ansprechen; "
        "später änderst du es mit `arr newt allow` und `arr newt deny`."
    )
    state.newt_services = console.choose_many("Welche Dienste?", options, default)
