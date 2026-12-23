"""What the terminal interface shows: one row per container with its state, CPU and RAM.

The first half is plain functions (reading what ``docker`` prints, making numbers readable,
sorting), the second half the small thread that asks docker again and again. There is no curses
in here, so the tests can use all of it.
"""

from __future__ import annotations

import re
import threading
import time
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

from arrcli.ui import UserError

# --- reading what docker prints --------------------------------------------------------------

_UNITS = {
    "b": 1,
    "kb": 1000, "mb": 1000**2, "gb": 1000**3, "tb": 1000**4,
    "kib": 1024, "mib": 1024**2, "gib": 1024**3, "tib": 1024**4,
}  # fmt: skip
_SIZE = re.compile(r"^\s*([0-9]+(?:[.,][0-9]+)?)\s*([A-Za-z]*)\s*$")
_HEALTH = re.compile(r"\((healthy|unhealthy|health: starting)\)")


def parse_size(text: str) -> Optional[int]:
    """``"184.3MiB"`` -> bytes; ``None`` for anything that is not a size."""
    found = _SIZE.match(text)
    if not found:
        return None
    unit = _UNITS.get(found.group(2).lower() or "b")
    if unit is None:
        return None
    return int(float(found.group(1).replace(",", ".")) * unit)


def parse_percent(text: str) -> Optional[float]:
    """``"0.31%"`` -> 0.31; ``"--"`` and the like -> ``None``."""
    try:
        return float(text.strip().rstrip("%").replace(",", "."))
    except ValueError:
        return None


@dataclass(frozen=True)
class Live:
    """A container as ``docker ps`` shows it."""

    state: str
    """``running``, ``exited``, ``created``, ``paused``, ``restarting``, ``dead``."""
    status: str
    """The human text: ``Up 3 hours (healthy)``."""
    container: str = ""
    """The name of the container, if it is another than that of the service."""

    @property
    def health(self) -> str:
        """``healthy``, ``unhealthy``, ``starting`` or "" (the image has no check)."""
        found = _HEALTH.search(self.status)
        if not found:
            return ""
        return "starting" if found.group(1) == "health: starting" else found.group(1)


def parse_ps(text: str) -> Dict[str, Live]:
    """``Docker.ps_text`` by service."""
    live: Dict[str, Live] = {}
    for line in text.splitlines():
        name, state, status, container = ([p.strip() for p in line.split("|")] + [""] * 4)[:4]
        if name:
            live[name] = Live(state.lower(), status, "" if container == name else container)
    return live


@dataclass(frozen=True)
class Usage:
    cpu: Optional[float]
    """Percent of one core, as docker counts it: a busy container on four cores can show 400."""
    mem: Optional[int]
    """Bytes in use."""


def parse_stats(text: str) -> Dict[str, Usage]:
    usage: Dict[str, Usage] = {}
    for line in text.splitlines():
        parts = line.split("|")
        if len(parts) < 3 or not parts[0].strip():
            continue
        used = parts[2].split("/")[0]
        usage[parts[0].strip()] = Usage(parse_percent(parts[1]), parse_size(used))
    return usage


def parse_meminfo(text: str) -> int:
    """``MemTotal`` of ``/proc/meminfo`` in bytes; 0 if it is not there."""
    for line in text.splitlines():
        if line.startswith("MemTotal:"):
            numbers = re.findall(r"[0-9]+", line)
            if numbers:
                return int(numbers[0]) * 1024
    return 0


def host_memory() -> int:
    try:
        with open("/proc/meminfo", encoding="utf-8") as handle:
            return parse_meminfo(handle.read())
    except OSError:
        return 0


# --- what a person reads -------------------------------------------------------------------


NO_VALUE = "–"  # noqa: RUF001  (an en dash: "no value", for a container that is not running)


def _decimal(value: float, digits: int) -> str:
    return f"{value:.{digits}f}".replace(".", ",")


def fmt_size(size: Optional[int]) -> str:
    """``184 MB``, ``1,2 GB`` (powers of 1024, as ``free -h`` counts)."""
    if size is None:
        return NO_VALUE
    if size >= 1024**3:
        return f"{_decimal(size / 1024**3, 1)} GB"
    if size >= 1024**2:
        megabytes = size / 1024**2
        return f"{_decimal(megabytes, 1 if megabytes < 10 else 0)} MB"
    return f"{round(size / 1024)} KB"


def fmt_cpu(cpu: Optional[float]) -> str:
    if cpu is None:
        return NO_VALUE
    return f"{_decimal(cpu, 1 if cpu < 10 else 0)} %"


# kind: ok (runs), wait (on its way), bad (needs a look), off (stopped), missing (never created)
def describe(live: Optional[Live]) -> Tuple[str, str]:
    """``(kind, words)`` for a container; ``None`` is a service without a container."""
    if live is None:
        return "missing", "nicht angelegt"
    if live.state == "running":
        if live.health == "unhealthy":
            return "bad", "nicht gesund"
        if live.health == "starting":
            return "wait", "startet"
        return "ok", "läuft"
    if live.state == "restarting":
        return "bad", "startet neu"
    if live.state == "paused":
        return "off", "pausiert"
    return "off", "gestoppt"


@dataclass(frozen=True)
class Row:
    name: str
    title: str
    kind: str
    label: str
    cpu: Optional[float]
    mem: Optional[int]
    url: str
    description: str = ""
    tunnel: str = ""
    """``yes`` runs in the VPN tunnel, ``no`` could but does not, empty: not an option (no VPN, or
    a service that cannot)."""

    @property
    def active(self) -> bool:
        """The container exists and is running (or about to)."""
        return self.kind in ("ok", "wait", "bad")


def build_rows(
    names: List[str],
    titles: Dict[str, str],
    urls: Dict[str, str],
    descriptions: Dict[str, str],
    live: Dict[str, Live],
    usage: Dict[str, Usage],
    known: bool = True,
    tunnel: Optional[Dict[str, str]] = None,
) -> List[Row]:
    """``known`` is False before docker has answered once: nothing is claimed about the state.
    ``tunnel`` maps a name to ``yes`` or ``no`` (see ``Row.tunnel``)."""
    rows: List[Row] = []
    for name in names:
        kind, label = describe(live.get(name)) if known else ("off", "…")
        used = usage.get(name) if kind in ("ok", "wait", "bad") else None
        rows.append(
            Row(
                name,
                titles.get(name, name),
                kind,
                label,
                used.cpu if used else None,
                used.mem if used else None,
                urls.get(name, ""),
                descriptions.get(name, ""),
                (tunnel or {}).get(name, ""),
            )
        )
    return rows


SORTS = ["order", "mem", "cpu"]
SORT_WORDS = {"order": "Reihenfolge", "mem": "RAM", "cpu": "CPU"}


def sort_rows(rows: List[Row], how: str) -> List[Row]:
    """The most hungry first; what is not running goes last, in the old order."""
    if how not in ("mem", "cpu"):
        return list(rows)

    def key(row: Row) -> Tuple[int, float]:
        value = row.mem if how == "mem" else row.cpu
        return (0, -float(value)) if value is not None else (1, 0.0)

    return sorted(rows, key=key)  # sorted() is stable: ties and the stopped keep their order


@dataclass(frozen=True)
class Totals:
    running: int
    total: int
    cpu: float
    mem: int


def totals(rows: List[Row]) -> Totals:
    return Totals(
        sum(1 for r in rows if r.kind in ("ok", "wait")),
        len(rows),
        sum(r.cpu or 0.0 for r in rows),
        sum(r.mem or 0 for r in rows),
    )


# --- asking docker, again and again ------------------------------------------------------------


class Monitor:
    """Asks docker for the containers and their load in a thread, so the screen never waits for
    ``docker stats`` (which takes a second or more). ``snapshot()`` gives what is known."""

    def __init__(self, docker, pause: float = 1.0) -> None:
        self.docker = docker
        self.pause = pause
        self._lock = threading.Lock()
        self._live: Dict[str, Live] = {}
        self._usage: Dict[str, Usage] = {}
        self._error = ""
        self._seen = 0.0
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="arr-monitor", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()

    def refresh_soon(self) -> None:
        """After an action: look again now instead of after the pause."""
        self._wake.set()

    def snapshot(self) -> Tuple[Dict[str, Live], Dict[str, Usage], str, float]:
        """``(containers, load, error, time of the last answer)``."""
        with self._lock:
            return dict(self._live), dict(self._usage), self._error, self._seen

    def poll_once(self) -> None:
        try:
            live = parse_ps(self.docker.ps_text())
            usage = (
                parse_stats(self.docker.stats_text())
                if any(item.state == "running" for item in live.values())
                else {}
            )
            for name, item in live.items():  # docker stats knows only the names of containers
                if item.container in usage:
                    usage[name] = usage.pop(item.container)
        except UserError as error:
            with self._lock:
                self._error = str(error)
            return
        with self._lock:
            self._live, self._usage, self._error, self._seen = live, usage, "", time.monotonic()

    def _run(self) -> None:
        while not self._stop.is_set():
            self.poll_once()
            self._wake.wait(self.pause)
            self._wake.clear()
