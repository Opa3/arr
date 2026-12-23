"""What ``arr connect --list`` and the screen show: every link with its state, and the
addresses a person types by hand."""

from __future__ import annotations

from typing import Dict, List, Optional, Tuple

from arrcli.catalog import SERVICES
from arrcli.connect import links
from arrcli.connect.wire import Line, Options, Report

SYMBOLS = {
    "done": "✓",
    "already": "✓",
    "todo": "·",
    "blocked": "!",
    "fail": "✗",
    "manual": "✎",
}
LEGEND = "✓ eingetragen   · offen (`arr connect` macht es)   ! geht noch nicht   ✎ von Hand"


def legend(marks: Dict[str, str]) -> str:
    """What the symbols mean, with the ones this terminal can show."""
    return (
        f"{marks['done']} eingetragen   {marks['todo']} offen (`arr connect` macht es)   "
        f"{marks['blocked']} geht noch nicht   {marks['manual']} von Hand"
    )


def link_lines(report: Report) -> List[Line]:
    """The lines of a run that are about one link, in the order of the table."""
    return [line for line in report.lines if line.link]


def label(source: str, target: str, what: str) -> str:
    left = (SERVICES[source].title if source in SERVICES else source) if source else ""
    right = SERVICES[target].title if target in SERVICES else target
    if source == "*":
        left = "alle Dienste"
    return f"{left} → {right}" if left else f"{right}"


def table(report: Report, symbols: Optional[dict] = None) -> List[str]:
    """One line per link: ``✓ qBittorrent → Radarr   Download-Client``; the text of the run
    (why it is open, what is to do by hand) indented below."""
    marks = symbols or SYMBOLS
    out: List[str] = []
    for line in link_lines(report):
        source, target, what = line.link or ("", "", "")
        out.append(f"{marks.get(line.state, '?')} {label(source, target, what):<30} {what}")
        detail = (
            line.text.split(": ", 1)[1]
            if line.state != "manual" and ": " in line.text
            else (line.text)
        )
        if line.state in ("blocked", "fail", "todo") or line.state == "manual":
            out += [f"    {row}" for row in detail.splitlines()]
    return out


INSIDE = "(nur im Docker-Netz)"
"""Instead of the address at the server, for a service whose port is not published."""


def address_rows(options: Options, found: dict) -> List[Tuple[str, str, str]]:
    """``(service, address in the Docker network, address at the server)`` per installed
    service with a web interface. A service in the VPN is reached as ``gluetun:<port>``."""
    net = links.Net(options, found, Report())
    rows = []
    for name in options.installed:
        svc = SERVICES.get(name)
        if svc is None or not svc.port:
            continue
        host, port, base = net.hostport(name)
        inner = f"{host}:{port}{base}"
        if name in options.tunnelled:
            inner += "  (im VPN)"
        rows.append((svc.title, inner, net.server(name) if svc.published_port else INSIDE))
    return rows


def address_table(rows: List[Tuple[str, str, str]]) -> List[str]:
    width = max([len(r[0]) for r in rows] + [7])
    inner = max([len(r[1]) for r in rows] + [20])
    out = [f"{'Dienst':<{width}}  {'Von anderen Containern':<{inner}}  Vom Server aus"]
    out += [f"{a:<{width}}  {b:<{inner}}  {c}" for a, b, c in rows]
    return out


STATE_STYLES = {
    "done": "ok", "already": "ok", "todo": "normal", "blocked": "wait", "fail": "bad",
    "manual": "normal",
}  # fmt: skip


def screen_lines(
    report: Report,
    rows: List[Tuple[str, str, str]],
    pangolin: Optional[List[str]],
    marks: Dict[str, str],
    notes: Optional[List[str]] = None,
) -> List[Tuple[str, str]]:
    """The same as ``arr connect --list`` for the screen, as ``(line, style)`` pairs: the links
    with their state, then the addresses to type by hand, then the targets for Pangolin. The
    screen wraps long lines itself. ``marks`` are the symbols per state."""
    out: List[Tuple[str, str]] = [(legend(marks), "dim"), ("", "normal")]
    if not link_lines(report):
        out.append(("Hier gibt es nichts zu verbinden.", "dim"))
    for line in link_lines(report):
        source, target, what = line.link or ("", "", "")
        mark = marks.get(line.state, "?")
        out.append(
            (
                f"{mark} {label(source, target, what)}  ({what})",
                STATE_STYLES.get(line.state, "normal"),
            )
        )
        if line.state in ("blocked", "fail", "todo", "manual"):
            detail = (
                line.text.split(": ", 1)[1]
                if line.state != "manual" and ": " in line.text
                else line.text
            )
            out += [(f"    {row}", "dim") for row in detail.splitlines()]
    for line in report.lines:
        if line.level in ("warn", "fail") and not line.link:
            out.append((line.text, "bad" if line.level == "fail" else "wait"))
    out += [("", "normal"), ("Adressen für das Eintragen von Hand", "bold")]
    out.append(("Wie andere Container einen Dienst erreichen, und wie du vom Server aus.", "dim"))
    width = max([len(title) for title, _inner, _server in rows] + [8]) + 2
    for title, inner, server in rows:
        out.append((f"{title:<{width}}{inner}", "normal"))
        out.append((f"{'':<{width}}vom Server: {server}", "dim"))
    out += [(note, "dim") for note in notes or []]
    if pangolin is not None:  # Newt is installed
        out += [("", "normal"), ("Ziele für Pangolin (Newt)", "bold")]
        out += [(line, "normal") for line in pangolin] or [
            ("Newt darf noch keinen Dienst erreichen (`arr newt add DIENST`).", "dim")
        ]
    return out


def address_notes(options: Options) -> List[str]:
    """What else to know about the addresses when something runs in the VPN."""
    if not options.tunnelled:
        return []
    notes = [
        "Im VPN (gluetun) heißt ein Dienst für die anderen gluetun:<Port>; zwei Dienste im VPN "
        "erreichen sich als localhost:<Port>."
    ]
    if options.gateway:
        notes.append(
            "Ein Dienst im VPN erreicht einen außerhalb über den Server im Docker-Netz, "
            f"{options.gateway}:<Port des Servers>, mit gluetun ab 3.41 auch beim Namen."
        )
    return notes
