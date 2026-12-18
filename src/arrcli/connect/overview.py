"""What ``arr connect --list`` and the screen show: every link with its state, and the
addresses a person types by hand."""

from __future__ import annotations

from typing import List, Optional, Tuple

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
        rows.append((svc.title, inner, net.server(name)))
    return rows


def address_table(rows: List[Tuple[str, str, str]]) -> List[str]:
    width = max([len(r[0]) for r in rows] + [7])
    inner = max([len(r[1]) for r in rows] + [20])
    out = [f"{'Dienst':<{width}}  {'Von anderen Containern':<{inner}}  Vom Server aus"]
    out += [f"{a:<{width}}  {b:<{inner}}  {c}" for a, b, c in rows]
    return out
