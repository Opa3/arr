"""``arr`` without a command: a simple screen in the terminal.

It lists the containers with their state, CPU and RAM, starts, stops and restarts them, shows
their logs and adds or removes packages (a second Radarr and Sonarr for 4K among them). The
screen is drawn with ``curses`` from the standard library, so arr still needs nothing installed.

Everything that decides what is shown is in this file and ``monitor.py``; the only code that
touches curses is ``CursesScreen``. The rest talks to a small ``Screen`` (put text, read a key),
which the tests replace by a grid of characters.
"""

from __future__ import annotations

import argparse
import contextlib
import locale
import os
import re
import sys
import textwrap
import threading
import time
from dataclasses import dataclass
from typing import Callable, Dict, List, Optional, Tuple

from arrcli import (
    backupcli,
    gate,
    gpu,
    gpucli,
    install,
    monitor,
    nas,
    nascli,
    pair,
    paircli,
    pairwatch,
    prepare,
    proxy,
    proxycli,
    vpn,
)
from arrcli import commands as cmd
from arrcli.catalog import DEFAULT_TUNNEL, PACKAGES, SERVICES, service_titles
from arrcli.context import Context
from arrcli.docker import Docker
from arrcli.progress import Question, Run, Step, TuiConsole
from arrcli.ui import CONTROL, Console, UserError, tidy

MIN_WIDTH = 52
MIN_HEIGHT = 10

_ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")


@dataclass(frozen=True)
class Symbols:
    dot: str
    ring: str
    bar: str
    updown: str
    down: str
    ok: str
    fail: str
    box: Tuple[str, str, str, str, str, str]  # top left, top right, bottom left, bottom right, -, |
    shade: str = "░"
    """The empty part of a progress bar."""
    open_: str = "·"  # a link that `arr connect` would still make
    by_hand: str = "✎"  # a link that stays to be done by hand

    def marks(self) -> Dict[str, str]:
        """The symbol per state of a link (see ``connect/overview.py``)."""
        return {
            "done": self.ok, "already": self.ok, "todo": self.open_, "blocked": "!",
            "fail": self.fail, "manual": self.by_hand,
        }  # fmt: skip


UNICODE = Symbols("●", "○", "█", "↑↓", "▼", "✓", "✗", ("┌", "┐", "└", "┘", "─", "│"))
PLAIN = Symbols(
    "*", "o", "#", "Pfeile", "v", "+", "x", ("+", "+", "+", "+", "-", "|"),
    shade="-", open_="-", by_hand="~",
)  # fmt: skip


def unicode_ok() -> bool:
    """Can the terminal show umlauts and the symbols? Asks the C library (after ``setlocale``),
    not Python: Python switches to UTF-8 by itself in the C locale, curses does not."""
    try:
        return "utf" in locale.nl_langinfo(locale.CODESET).lower()
    except (AttributeError, ValueError):
        return False


_ASCII = str.maketrans(
    {
        "ä": "ae", "ö": "oe", "ü": "ue", "Ä": "Ae", "Ö": "Oe", "Ü": "Ue", "ß": "ss",
        "…": "...", "\u2013": "-", "„": '"', "“": '"', "↑": "^", "↓": "v", "●": "*", "○": "o",
    }
)  # fmt: skip


def asciify(text: str) -> str:
    """For a terminal that is not UTF-8: umlauts spelled out, everything else odd as ``?``."""
    return text.translate(_ASCII).encode("ascii", "replace").decode("ascii")


# --- the screen, in two flavours --------------------------------------------------------------

STYLES = ("normal", "bold", "dim", "sel", "ok", "bad", "wait")


class CursesScreen:
    """The real one. Keys come back as names: ``UP``, ``ENTER``, ``ESC``, ``BACKSPACE``, … or the
    character (``" "`` for the space bar)."""

    def __init__(self, stdscr) -> None:
        import curses

        self.curses = curses
        self.win = stdscr
        self.utf8 = unicode_ok()
        self.symbols = UNICODE if self.utf8 else PLAIN
        with contextlib.suppress(curses.error):
            curses.curs_set(0)
        self.win.keypad(True)
        self.attrs = {name: 0 for name in STYLES}
        self.attrs.update(bold=curses.A_BOLD, dim=curses.A_DIM, sel=curses.A_REVERSE)
        self.attrs["bad"] = curses.A_BOLD
        if curses.has_colors() and not os.environ.get("NO_COLOR"):
            curses.start_color()
            try:
                curses.use_default_colors()
                background = -1
            except curses.error:
                background = curses.COLOR_BLACK
            for number, (name, color) in enumerate(
                [("ok", curses.COLOR_GREEN), ("bad", curses.COLOR_RED),
                 ("wait", curses.COLOR_YELLOW)], start=1
            ):  # fmt: skip
                curses.init_pair(number, color, background)
                self.attrs[name] = curses.color_pair(number) | (
                    curses.A_BOLD if name == "bad" else 0
                )
        self.names = {
            curses.KEY_UP: "UP", curses.KEY_DOWN: "DOWN", curses.KEY_LEFT: "LEFT",
            curses.KEY_RIGHT: "RIGHT", curses.KEY_PPAGE: "PGUP", curses.KEY_NPAGE: "PGDN",
            curses.KEY_HOME: "HOME", curses.KEY_END: "END", curses.KEY_ENTER: "ENTER",
            curses.KEY_RESIZE: "RESIZE", curses.KEY_BACKSPACE: "BACKSPACE",
            curses.KEY_DC: "BACKSPACE",
        }  # fmt: skip

    def size(self) -> Tuple[int, int]:
        return self.win.getmaxyx()

    def clear(self) -> None:
        self.win.erase()

    def put(self, y: int, x: int, text: str, style: str = "normal") -> None:
        height, width = self.size()
        if y < 0 or y >= height or x >= width or not text:
            return
        # The last cell of the screen: curses writes it and then complains.
        with contextlib.suppress(self.curses.error):
            text = tidy(text) if self.utf8 else asciify(tidy(text))
            text = text[: width - x]
            self.win.addstr(y, x, text, self.attrs[style])

    def refresh(self) -> None:
        self.win.refresh()

    def key(self, timeout_ms: int) -> Optional[str]:
        self.win.timeout(timeout_ms)
        try:
            pressed = self.win.get_wch()
        except self.curses.error:
            return None
        if isinstance(pressed, int):
            return self.names.get(pressed, "")
        if pressed in ("\n", "\r"):
            return "ENTER"
        if pressed == "\x1b":
            return "ESC"
        if pressed in ("\x7f", "\b"):
            return "BACKSPACE"
        return pressed

    def outside(self, func: Callable[[], None]) -> None:
        """Give the terminal back to the person for ``func`` (output, questions), then return."""
        self.curses.def_prog_mode()
        self.curses.endwin()
        try:
            func()
        finally:
            self.curses.reset_prog_mode()
            self.win.clear()
            self.win.refresh()


# --- a job in the background -----------------------------------------------------------------


class Job:
    """One docker action. It runs in a thread so the screen stays alive while it takes its time."""

    def __init__(self, label: str, func: Callable[[], str], reload: bool = False) -> None:
        self.label = label
        self.func = func
        self.reload = reload
        """The installation changed: the list has to be read again when the job is done."""
        self.before: Optional[List[str]] = None
        """With ``reload``: the services there were before; a new one gets selected afterwards."""
        self.done = False
        self.ok = True
        self.text = ""
        self.thread = threading.Thread(target=self._run, name="arr-job", daemon=True)

    def start(self) -> None:
        self.thread.start()

    def _run(self) -> None:
        try:
            self.text = self.func()
        except UserError as error:
            self.ok, self.text = False, str(error)
        except Exception as error:  # a bug must show up on screen, not kill the thread silently
            self.ok, self.text = False, f"{error.__class__.__name__}: {error}"
        self.finished()
        self.done = True

    def finished(self) -> None:
        """The work is over (``ok`` and ``text`` say how it went); ``done`` is set right after."""

    def cancel(self) -> None:
        """The person leaves while it runs: give up whatever waits for them."""


class Change(Job):
    """Packages added and removed: ``arr add`` and ``arr remove`` inside the screen. ``run`` has
    what they say, how far they are and what they ask."""

    def __init__(self, label: str, func: Callable[[], str], run: Run, before: List[str]) -> None:
        super().__init__(label, func, reload=True)
        self.run = run
        self.before = before

    def finished(self) -> None:
        self.run.finish(self.ok, self.text)

    def cancel(self) -> None:
        self.run.stop()


class ViewJob(Job):
    """A job whose result is the lines of a screen of its own (``(text, style)`` pairs)."""

    def __init__(self, label: str, func: Callable[[], List[Tuple[str, str]]]) -> None:
        self.lines: List[Tuple[str, str]] = []
        super().__init__(label, lambda: self._collect(func))

    def _collect(self, func: Callable[[], List[Tuple[str, str]]]) -> str:
        self.lines = func()
        return ""


def wrap_lines(lines: List[Tuple[str, str]], width: int) -> List[Tuple[str, str]]:
    """Lines that are too long broken at a space, the rest indented two cells further."""
    out: List[Tuple[str, str]] = []
    for text, style in lines:
        if len(text) <= width:
            out.append((text, style))
            continue
        pad = " " * (len(text) - len(text.lstrip()) + 2)
        for part in textwrap.wrap(text, width, subsequent_indent=pad, break_on_hyphens=False):
            out.append((part, style))
    return out


def one_line(text: str) -> str:
    return " ".join(part.strip() for part in text.splitlines() if part.strip())


# --- what the buttons do ------------------------------------------------------------------------


def members(ctx: Context, name: str) -> List[str]:
    """What an action on ``name`` touches: for gluetun the services in its tunnel too."""
    return install.with_tunnel(ctx, [name])


def act(ctx: Context, action: str, names: List[str]) -> str:
    """``start``, ``stop`` or ``restart`` for these containers (nothing for ``[]``: all of them).
    Output is captured: anything printed would land in the middle of the screen. Returns the
    sentence for the person; raises ``UserError`` with the reason if it fails."""
    docker = ctx.docker
    if action in ("start", "restart"):
        state, env = ctx.home.load_state(), ctx.home.env()
        if state.vpn_enabled:
            install.check_vpn(state, env)
        install.check_settings(state, env)
    if action in ("stop", "restart"):
        docker.compose("stop", *names, capture=True)
    if action in ("start", "restart"):
        docker.compose("up", "-d", *names, capture=True)
    return {"start": "gestartet", "stop": "gestoppt", "restart": "neu gestartet"}[action]


# --- the application ----------------------------------------------------------------------------

HINTS = [
    ("↑↓", "wählen"), ("Enter", "Menü"), ("s", "Start"), ("x", "Stopp"), ("r", "Neustart"),
    ("l", "Logs"), ("v", "VPN"), ("c", "Verbindungen"), ("p", "Pakete und 4K"), ("n", "NAS"),
    ("t", "Grafikkarte"), ("d", "Domain und Proxy"), ("b", "Sichern"), ("z", "Zwei Server"),
    ("a", "Alle"), ("o", "Sortieren"), ("q", "Ende"),
]  # fmt: skip


def wrap_hints(
    hints: List[Tuple[str, str]], width: int, symbols: Symbols
) -> List[List[Tuple[str, str]]]:
    """The key hints in as many lines as they need."""
    lines: List[List[Tuple[str, str]]] = [[]]
    used = 1
    for key, words in hints:
        key = symbols.updown if key == "↑↓" else key
        size = len(key) + len(words) + 4
        if used + size > width and lines[-1]:
            lines.append([])
            used = 1
        lines[-1].append((key, words))
        used += size
    return lines


def window(index: int, count: int, height: int, top: int) -> int:
    """The first visible row so that ``index`` is visible in ``height`` rows."""
    if count <= height:
        return 0
    top = min(top, index)
    if index >= top + height:
        top = index - height + 1
    return max(0, min(top, count - height))


LOG_STYLES = {
    "say": "normal", "head": "bold", "ok": "ok", "warn": "wait", "fail": "bad", "dim": "dim",
    "docker": "dim",
}  # fmt: skip


@dataclass(frozen=True)
class Check:
    """One row of a list to tick."""

    key: str
    title: str
    text: str
    about: str = ""
    """The line at the bottom while the row is under the cursor."""


def wrap(text: str, width: int) -> List[str]:
    """``text`` cut into lines of at most ``width`` characters (at least 10); never empty."""
    size = max(10, width)
    return [text[i : i + size] for i in range(0, len(text), size)] or [""]


def missing_for(name: str, installed: List[str]) -> str:
    """What a package needs that is not installed ("Filme oder Serien"); "" if nothing."""
    needed = PACKAGES[name].needs_one_of
    if not needed or any(p in installed for p in needed):
        return ""
    return " oder ".join(PACKAGES[p].title for p in needed)


class App:
    def __init__(
        self,
        ctx: Context,
        screen,
        mon: monitor.Monitor,
        shell_ctx: Optional[Context] = None,
        host_ip: str = "",
    ) -> None:
        self.ctx = ctx
        self.screen = screen
        self.monitor = mon
        self.shell_ctx = shell_ctx or Context(ctx.home, Console(), ctx.docker)
        self.sym: Symbols = getattr(screen, "symbols", UNICODE)
        self.host_ip = host_ip or "127.0.0.1"
        self.host_mem = monitor.host_memory()
        self.cores = os.cpu_count() or 1
        self.names: List[str] = []
        self.vpn_on = False
        self.tunnel: dict = {}
        self.titles: dict = {}
        self.urls: dict = {}
        self.descriptions: dict = {}
        self.selected = ""
        self.top = 0
        self.sort = "order"
        self.job: Optional[Job] = None
        self.message: Tuple[str, str, float] = ("", "ok", 0.0)
        self.reload()

    # --- what there is ------------------------------------------------------------------------

    def reload(self) -> None:
        """Read the installation again (after packages came or went)."""
        home = self.ctx.home
        state = home.load_state()
        installed = state.services()
        custom = [n for n in home.custom_services() if n not in installed]
        self.names = installed + custom
        self.vpn_on = state.vpn_enabled
        tunnelled = state.tunnelled()
        self.tunnel = {
            n: "yes" if n in tunnelled else "no"
            for n in installed
            if self.vpn_on and SERVICES[n].vpn_capable
        }
        self.titles, self.urls, self.descriptions = {}, {}, {}
        for name in self.names:
            svc = SERVICES.get(name)
            self.titles[name] = svc.title if svc else name
            self.descriptions[name] = (
                svc.description if svc else "eigener Dienst (compose.custom.yaml)"
            )
            if svc and svc.published_port:
                self.urls[name] = f"http://{self.host_ip}:{svc.published_port}"
        if self.selected not in self.names:
            self.selected = self.names[0] if self.names else ""

    def view(self) -> List[monitor.Row]:
        live, usage, _error, seen = self.monitor.snapshot()
        rows = monitor.build_rows(
            self.names, self.titles, self.urls, self.descriptions, live, usage,
            known=bool(seen), tunnel=self.tunnel,
        )  # fmt: skip
        return monitor.sort_rows(rows, self.sort)

    def say(self, text: str, kind: str = "ok") -> None:
        self.message = (text, kind, time.monotonic() + (8 if kind == "ok" else 20))

    # --- drawing ------------------------------------------------------------------------------

    def put_parts(self, y: int, parts: List[Tuple[str, str]], width: int) -> None:
        x = 0
        for text, style in parts:
            self.screen.put(y, x, text[: max(0, width - x)], style)
            x += len(text)

    def draw(self, refresh: bool = True) -> None:
        screen = self.screen
        height, width = screen.size()
        screen.clear()
        if width < MIN_WIDTH or height < MIN_HEIGHT:
            screen.put(0, 0, f"Fenster zu klein (mindestens {MIN_WIDTH} x {MIN_HEIGHT}).", "bad")
            if refresh:
                screen.refresh()
            return
        rows = self.view()
        _live, _usage, error, seen = self.monitor.snapshot()
        self.draw_header(rows, width)
        if error:
            screen.put(1, 1, error[: width - 2], "bad")
        elif not seen:
            screen.put(1, 1, "Lade …", "dim")
        elif gate.paired(self.ctx.home.path):
            text, style = paircli.one_line(pair.load_status())
            screen.put(1, 1, f"Zwei Server: {text}"[: width - 2], style)
        hints = wrap_hints(HINTS, width, self.sym)
        bottom = height - len(hints) - 1  # the line for the message or the selected service
        area = max(1, bottom - 4)
        cols = self.columns(rows, width)
        screen.put(2, 0, self.header_line(cols), "dim")
        index = next((i for i, r in enumerate(rows) if r.name == self.selected), 0)
        self.top = window(index, len(rows), area, self.top)
        widest = max([r.mem or 0 for r in rows] + [1])
        for offset, row in enumerate(rows[self.top : self.top + area]):
            self.draw_row(3 + offset, row, row.name == self.selected, widest, cols, width)
        hidden = len(rows) - self.top - area
        if hidden > 0:
            screen.put(3 + area, 1, f"{self.sym.down} {hidden} weitere", "dim")
        row = next((r for r in rows if r.name == self.selected), None)
        about = f"{row.title}: {row.description}" if row else ""
        if row and row.tunnel == "yes":
            about += " (läuft im VPN)"
        self.draw_bottom(bottom, width, about)
        for number, line in enumerate(hints):
            parts: List[Tuple[str, str]] = [(" ", "normal")]
            for key, words in line:
                parts += [(key, "bold"), (f" {words}   ", "dim")]
            self.put_parts(bottom + 1 + number, parts, width)
        if refresh:
            screen.refresh()

    def draw_header(self, rows: List[monitor.Row], width: int) -> None:
        total = monitor.totals(rows)
        parts = [
            (" arr ", "bold"),
            (f" {total.running} von {total.total} Diensten laufen", "normal"),
            (f"   CPU {monitor.fmt_cpu(total.cpu)} von {self.cores * 100} %", "normal"),
            (f"   RAM {monitor.fmt_size(total.mem)}", "normal"),
        ]
        if self.host_mem:
            parts.append((f" von {monitor.fmt_size(self.host_mem)}", "normal"))
        self.put_parts(0, parts, width)

    def columns(self, rows: List[monitor.Row], width: int) -> List[Tuple[str, int]]:
        """Which columns fit, with their widths. The address goes first when it gets tight."""
        name = max(10, min(20, max([len(r.title) for r in rows] + [10])))
        url = max([len(r.url) for r in rows] + [0])
        wanted = [("name", name), ("state", 14), ("cpu", 7), ("ram", 9), ("bar", 8)]
        if self.vpn_on:  # goes before the address, which narrow windows drop first
            wanted.append(("vpn", 4))
        wanted.append(("url", url))

        def needed() -> int:
            # Three cells in front of the first column (space, dot, space), two behind each one.
            return 3 + sum(w + 2 for _n, w in wanted)

        while len(wanted) > 4 and needed() > width:
            wanted.pop()
        if needed() > width:  # the names give way before the numbers do
            wanted[0] = ("name", max(10, name - (needed() - width)))
        return [(n, w) for n, w in wanted if w > 0]

    def header_line(self, cols: List[Tuple[str, int]]) -> str:
        arrow = f" {self.sym.down}"
        titles = {
            "name": "Dienst", "state": "Zustand", "bar": "",
            "cpu": "CPU" + (arrow if self.sort == "cpu" else ""),
            "ram": "RAM" + (arrow if self.sort == "mem" else ""),
            "url": "Adresse", "vpn": "VPN",
        }  # fmt: skip
        out = "   "
        for name, size in cols:
            text = titles[name]
            out += (text.rjust(size) if name in ("cpu", "ram") else text.ljust(size)) + "  "
        return out

    def draw_row(
        self, y: int, row: monitor.Row, chosen: bool, widest: int, cols: List[Tuple[str, int]],
        width: int,
    ) -> None:  # fmt: skip
        dot = self.sym.dot if row.active else self.sym.ring
        style = {"ok": "ok", "wait": "wait", "bad": "bad"}.get(row.kind, "dim")
        parts: List[Tuple[str, str]] = [(" ", "normal"), (dot, style), (" ", "normal")]
        for name, size in cols:
            if name == "name":
                parts.append((row.title[:size].ljust(size), "normal" if row.active else "dim"))
            elif name == "state":
                parts.append((row.label.ljust(size), style))
            elif name == "cpu":
                parts.append((monitor.fmt_cpu(row.cpu).rjust(size), "normal"))
            elif name == "ram":
                parts.append((monitor.fmt_size(row.mem).rjust(size), "normal"))
            elif name == "bar":
                filled = 0 if not row.mem else max(1, round(size * row.mem / widest))
                parts += [(self.sym.bar * filled, "dim"), (" " * (size - filled), "normal")]
            elif name == "vpn":
                word = {"yes": "ja", "no": "nein"}.get(row.tunnel, "")
                parts.append((word.ljust(size), "ok" if row.tunnel == "yes" else "dim"))
            else:
                parts.append((row.url.ljust(size), "dim"))
            parts.append(("  ", "normal"))
        if chosen:
            self.screen.put(y, 0, "".join(text for text, _style in parts).ljust(width), "sel")
        else:
            self.put_parts(y, parts, width)

    def draw_bottom(self, y: int, width: int, about: str) -> None:
        """The line above the key hints: the running job, the last message, else ``about``."""
        text, kind, until = self.message
        if self.job and not self.job.done:
            spinner = "|/-\\"[int(time.monotonic() * 6) % 4]
            self.screen.put(y, 1, f"{spinner} {self.job.label} …"[: width - 2], "wait")
        elif text and time.monotonic() < until:
            mark = self.sym.ok if kind == "ok" else self.sym.fail
            self.screen.put(y, 1, f"{mark} {text}"[: width - 2], kind)
        elif about:
            self.screen.put(y, 1, about[: width - 2], "dim")

    # --- boxes: a menu and a question ---------------------------------------------------------

    def choose(self, title: str, items: List[Tuple[str, str]], note: str = "") -> Optional[str]:
        """A menu over the list; returns the key of the chosen item or ``None`` (Esc)."""
        index = 0
        while True:
            self.tick()
            self.draw(refresh=False)
            self.draw_box(title, [label for _key, label in items], index, note)
            self.screen.refresh()
            pressed = self.screen.key(400)
            if pressed in ("UP", "k"):
                index = (index - 1) % len(items)
            elif pressed in ("DOWN", "j"):
                index = (index + 1) % len(items)
            elif pressed == "ENTER":
                return items[index][0]
            elif pressed in ("ESC", "q", "LEFT"):
                return None
            elif pressed and pressed.isdigit() and 1 <= int(pressed) <= len(items):
                return items[int(pressed) - 1][0]

    def draw_box(self, title: str, labels: List[str], index: int, note: str) -> None:
        height, width = self.screen.size()
        tl, tr, bl, br, horizontal, vertical = self.sym.box
        lines = [f"{n}  {label}" for n, label in enumerate(labels, start=1)]
        inner = min(width - 4, max([len(title) + 2, len(note), *[len(x) + 4 for x in lines]]) + 2)
        top = max(1, (height - len(lines) - 4) // 2)
        left = max(0, (width - inner - 2) // 2)
        self.screen.put(top, left, tl + horizontal * inner + tr)
        self.screen.put(top + 1, left, vertical + f" {title}".ljust(inner) + vertical, "bold")
        self.screen.put(
            top + 2, left, vertical + (f" {note}"[:inner].ljust(inner)) + vertical, "dim"
        )
        for number, text in enumerate(lines):
            style = "sel" if number == index else "normal"
            self.screen.put(top + 3 + number, left, vertical, "normal")
            self.screen.put(top + 3 + number, left + 1, f" {text}".ljust(inner)[:inner], style)
            self.screen.put(top + 3 + number, left + inner + 1, vertical, "normal")
        self.screen.put(top + 3 + len(lines), left, bl + horizontal * inner + br)

    # --- a job, and the end of one --------------------------------------------------------------

    def tick(self) -> None:
        """Called every turn of the loops: pick up what a finished job has to say."""
        job = self.job
        if job and job.done:
            self.job = None
            self.say(one_line(job.text), "ok" if job.ok else "bad")
            if job.reload:
                self.reload()
                if job.before is not None:
                    new = [n for n in self.names if n not in job.before]
                    if new:
                        self.selected = new[0]
            self.monitor.refresh_soon()

    def run_job(self, label: str, func: Callable[[], str], reload: bool = False) -> None:
        if self.job and not self.job.done:
            self.say(f"Es läuft noch: {self.job.label}", "bad")
            return
        self.job = Job(label, func, reload)
        self.job.start()

    def service_job(self, action: str, name: str) -> None:
        title = self.titles.get(name, name)
        names = members(self.ctx, name)
        verbs = {"start": "Starte", "stop": "Stoppe", "restart": "Starte neu"}
        label = f"{verbs[action]} {title}"
        if len(names) > 1:  # gluetun: the services in its tunnel go with it
            label += f" (mit {', '.join(self.titles.get(n, n) for n in names[:-1])})"
        self.run_job(label, lambda: f"{title} {act(self.ctx, action, names)}.")

    def all_job(self, action: str) -> None:
        verbs = {"start": "Starte alles", "stop": "Stoppe alles", "restart": "Starte alles neu"}
        self.run_job(verbs[action], lambda: f"Alles {act(self.ctx, action, [])}.")

    # --- the loop --------------------------------------------------------------------------------

    def row(self) -> Optional[monitor.Row]:
        return next((r for r in self.view() if r.name == self.selected), None)

    def move(self, step: int) -> None:
        rows = self.view()
        if not rows:
            return
        index = next((i for i, r in enumerate(rows) if r.name == self.selected), 0)
        self.selected = rows[max(0, min(len(rows) - 1, index + step))].name

    def run(self) -> None:
        try:
            while True:
                self.tick()
                self.draw()
                pressed = self.screen.key(400)
                if pressed is not None and not self.handle(pressed):
                    break
        except KeyboardInterrupt:
            pass
        self.finish()

    def finish(self) -> None:
        job = self.job
        if job and not job.done:  # let the docker command end, or it is cut off half way
            job.cancel()
            self.say(f"Warte, bis „{job.label}“ fertig ist …", "ok")
            self.draw()
            job.thread.join()

    def handle(self, key: str) -> bool:
        """One key on the list. ``False`` ends the program."""
        if key in ("q", "Q"):
            return False
        if key in ("UP", "k"):
            self.move(-1)
        elif key in ("DOWN", "j"):
            self.move(1)
        elif key == "PGUP":
            self.move(-8)
        elif key == "PGDN":
            self.move(8)
        elif key in ("HOME", "g"):
            self.move(-(10**6))
        elif key in ("END", "G"):
            self.move(10**6)
        elif key == "o":
            self.sort = monitor.SORTS[(monitor.SORTS.index(self.sort) + 1) % len(monitor.SORTS)]
            self.say(f"Sortiert nach {monitor.SORT_WORDS[self.sort]}.", "ok")
        elif key == "a":
            self.menu_all()
        elif key == "p":
            self.packages()
        elif key == "v":
            self.menu_vpn()
        elif key == "c":
            self.connections()
        elif key == "n":
            self.menu_nas()
        elif key == "d":
            self.menu_proxy()
        elif key == "t":
            self.menu_gpu()
        elif key == "b":
            self.menu_backup()
        elif key == "z":
            self.menu_pair()
        elif self.selected:
            row = self.row()
            if key == "ENTER":
                self.menu_service()
            elif key == "s":
                self.service_job("start", self.selected)
            elif key == "x":
                self.service_job("stop", self.selected)
            elif key == "r":
                self.service_job("restart", self.selected)
            elif key == "l" and row and row.kind != "missing":
                self.logs(self.selected)
            elif key == "l":
                self.say("Dieser Dienst hat noch keinen Container, es gibt keine Logs.", "bad")
        return True

    # --- menus ---------------------------------------------------------------------------------

    def menu_service(self) -> None:
        row = self.row()
        if row is None:
            return
        if row.active:
            items = [("restart", "Neu starten"), ("stop", "Stoppen"), ("logs", "Logs ansehen")]
        elif row.kind == "missing":
            items = [("start", "Starten (legt den Container an)")]
        else:
            items = [("start", "Starten"), ("logs", "Logs ansehen")]
        if row.tunnel:  # the VPN is on and this service can go through it
            items.append(("vpn", "Aus dem VPN nehmen" if row.tunnel == "yes" else "Ins VPN nehmen"))
        choice = self.choose(row.title, items, row.label)
        if choice in ("start", "stop", "restart"):
            self.service_job(choice, row.name)
        elif choice == "logs":
            self.logs(row.name)
        elif choice == "vpn":
            self.tunnel_toggle(row)

    def confirm(self, yes: str) -> bool:
        return self.choose("Wirklich?", [("no", "Nein"), ("yes", yes)]) == "yes"

    def menu_vpn(self) -> None:
        """What goes through the VPN: the selected service, everything, or only the downloaders."""
        if not self.vpn_on:
            choice = self.choose(
                "VPN",
                [("add", "VPN einrichten (arr add vpn)")],
                "Das VPN (gluetun) ist nicht eingerichtet.",
            )
            if choice == "add":
                self.change_packages(["vpn"], [])
            return
        row = self.row()
        items: List[Tuple[str, str]] = []
        if row and row.tunnel:
            where = "aus dem VPN" if row.tunnel == "yes" else "ins VPN"
            items.append(("one", f"{row.title} {where} nehmen"))
        items += [
            ("all", "Alles ins VPN (jeden Dienst, der es kann)"),
            ("downloaders", "Nur die Downloader ins VPN"),
        ]
        note = f"Im VPN: {', '.join(self.titles[n] for n, w in self.tunnel.items() if w == 'yes')}"
        choice = self.choose("VPN", items, note)
        if choice == "one" and row:
            self.tunnel_toggle(row)
        elif choice == "all" and self.confirm("Ja, alles ins VPN (startet die Dienste neu)"):
            self.run_job(
                "Schicke alles durchs VPN",
                lambda: vpn.change_tunnel(self.ctx, [], [], everything=True, capture=True),
                reload=True,
            )
        elif choice == "downloaders" and self.confirm("Ja, nur die Downloader (startet neu)"):
            titles = service_titles(list(DEFAULT_TUNNEL))
            self.run_job(
                f"Schicke nur {titles} durchs VPN",
                lambda: vpn.change_tunnel(self.ctx, [], [], downloaders=True, capture=True),
                reload=True,
            )

    def tunnel_toggle(self, row: monitor.Row) -> None:
        """One service in or out of the tunnel. It and everything in the tunnel start again."""
        inside = row.tunnel == "yes"
        if inside and row.name in install.TORRENT_CLIENTS:
            answer = self.choose(
                "Ohne VPN weiter?",
                [("no", "Nein"), ("yes", "Ja, mit meiner eigenen IP-Adresse")],
                f"{row.title} lädt und verteilt dann mit deiner eigenen IP-Adresse.",
            )
            if answer != "yes":
                return
        add, remove = ([], [row.name]) if inside else ([row.name], [])
        label = f"{row.title} {'aus dem VPN' if inside else 'ins VPN'}"
        self.run_job(
            label,
            lambda: vpn.change_tunnel(self.ctx, add, remove, capture=True, real_address=True),
            reload=True,
        )

    def menu_nas(self) -> None:
        """The media folder on a NAS: ``arr nas`` in the plain terminal, where its assistant can
        ask its questions and root messages are readable."""
        if self.job and not self.job.done:
            self.say(f"Es läuft noch: {self.job.label}", "bad")
            return
        share = self.ctx.home.load_state().nas
        items = [("setup", "NAS einbinden (Assistent)")]
        note = "Die Medien liegen auf diesem Server."
        if share:
            mount = share.get("mount", "")
            mounted = nas.is_mounted(nascli.system_for(), mount)
            note = f"{mount}: {'eingebunden' if mounted else 'NICHT eingebunden'}"
            items = [("check", "Zustand ansehen und prüfen")]
            if not mounted and share.get("protocol") != nas.EXTERN:
                items.append(("mount", "Jetzt einbinden"))
            items += [("setup", "Ändern (Assistent)"), ("remove", "Aus arr entfernen")]
        choice = self.choose("NAS", items, note)
        if choice is None:
            return
        # "check": first what is mounted where, and only on a mounted share the write test
        actions = ["status", "check"] if choice == "check" else [choice]

        def run() -> None:
            for action in actions:
                if nascli.cmd_nas(self.shell_ctx, nascli.args(action=action)) != 0:
                    break

        self.shell_out(run)
        self.reload()
        self.monitor.refresh_soon()

    def menu_gpu(self) -> None:
        """Converting video on the graphics card: ``arr gpu`` in the plain terminal."""
        if self.job and not self.job.done:
            self.say(f"Es läuft noch: {self.job.label}", "bad")
            return
        card = self.ctx.home.load_state().gpu
        note = "Videos werden auf dem Prozessor umgerechnet."
        change = ("on", "Grafikkarte einschalten (Jellyfin und Tdarr starten neu)")
        if card:
            note = f"Jellyfin und Tdarr rechnen mit der {gpu.TITLES[card]}-Grafik um."
            change = ("off", "Wieder ohne Grafikkarte (startet neu)")
        choice = self.choose("Grafikkarte", [("status", "Ansehen"), change], note)
        if choice is None:
            return
        self.shell_out(lambda: gpucli.cmd_gpu(self.shell_ctx, gpucli.args(action=choice)))
        self.reload()
        self.monitor.refresh_soon()

    def menu_proxy(self) -> None:
        """Domain and reverse proxy: ``arr proxy`` in the plain terminal, where it can ask."""
        if self.job and not self.job.done:
            self.say(f"Es läuft noch: {self.job.label}", "bad")
            return
        home = self.ctx.home
        choice = self.choose(
            "Domain und Proxy",
            [
                ("status", "Ansehen"),
                ("setup", "Einstellen: Caddy, nur Newt oder ein Proxy unter seiner IP"),
            ],
            f"Proxy: {proxy.title(home.load_state(), home.env())}",
        )
        if choice is None:
            return
        self.shell_out(lambda: proxycli.cmd_proxy(self.shell_ctx, proxycli.args(action=choice)))
        self.reload()
        self.monitor.refresh_soon()

    def menu_backup(self) -> None:
        """``arr backup`` and ``arr restore`` in the plain terminal: they ask where to and what to
        do, and what they say in the end is to be copied."""
        if self.job and not self.job.done:
            self.say(f"Es läuft noch: {self.job.label}", "bad")
            return
        choice = self.choose(
            "Sichern und Umzug",
            [
                ("backup", "Jetzt sichern"),
                ("move", "Für den Umzug einpacken: danach bleibt hier alles gestoppt"),
                ("restore", "Eine Sicherung zurückspielen"),
            ],
            "Einstellungen und Konfigurationen, ohne die Medien",
        )
        if choice is None:
            return
        run = backupcli.cmd_restore if choice == "restore" else backupcli.cmd_backup
        self.shell_out(lambda: run(self.shell_ctx, backupcli.args(move=choice == "move")))
        self.reload()
        self.monitor.refresh_soon()

    def menu_pair(self) -> None:
        """Two servers, one takes over: ``arr pair`` in the plain terminal, where it can ask."""
        if self.job and not self.job.done:
            self.say(f"Es läuft noch: {self.job.label}", "bad")
            return
        items = [("setup", "Diesen Server zum ersten von zweien machen")]
        note = "Fällt einer aus, übernimmt der andere. Die Medien liegen dafür auf einem NAS."
        if gate.paired(self.ctx.home.path):
            status = pair.load_status()
            here = status.get("role") == pairwatch.ACTIVE
            where = "dem anderen Server geben" if here else "hierher holen"
            items = [
                ("status", "Ansehen"),
                ("switch", f"Die Dienste {where}"),
                ("code", "Was auf dem zweiten Server zu tun ist, mit dem Kopplungscode"),
                ("leave", "Auflösen"),
            ]
            note = paircli.one_line(status)[0]
        choice = self.choose("Zwei Server", items, note)
        if choice is None:
            return
        self.shell_out(lambda: paircli.cmd_pair(self.shell_ctx, paircli.args(action=choice)))
        self.reload()
        self.monitor.refresh_soon()

    def menu_all(self) -> None:
        choice = self.choose(
            "Alle Dienste",
            [("start", "Alle starten"), ("restart", "Alle neu starten"), ("stop", "Alle stoppen")],
        )
        if choice is None:
            return
        if (
            choice != "start"
            and self.choose(
                "Wirklich?",
                [
                    ("no", "Nein"),
                    (
                        "yes",
                        "Ja, " + {"stop": "alle stoppen", "restart": "alle neu starten"}[choice],
                    ),
                ],
            )
            != "yes"
        ):
            return
        self.all_job(choice)

    # --- logs -----------------------------------------------------------------------------------

    def logs(self, name: str) -> None:
        title = self.titles.get(name, name)
        live = self.monitor.snapshot()[0].get(name)
        container = (live.container if live else "") or name
        top = 0
        follow = True
        fetched: Optional[float] = None
        lines: List[str] = []
        while True:
            height, width = self.screen.size()
            area = max(1, height - 3)
            if fetched is None or (time.monotonic() - fetched > 2 and follow):
                text = self.ctx.docker.logs(container, 300)
                text = CONTROL.sub("", _ANSI.sub("", text.replace("\r", "\n").expandtabs(4)))
                lines = []
                for raw in text.splitlines():
                    lines += wrap(raw, width - 2)
                fetched = time.monotonic()
            last = max(0, len(lines) - area)
            if follow:
                top = last
            top = max(0, min(top, last))
            self.screen.clear()
            mode = "folgt" if follow else "angehalten"
            self.screen.put(0, 0, f" {title}: Logs ({mode})", "bold")
            for number, line in enumerate(lines[top : top + area]):
                self.screen.put(2 + number, 1, line)
            if not lines:
                self.screen.put(2, 1, "(noch nichts im Log)", "dim")
            hint = f" {self.sym.updown} blättern   f mitlesen an/aus   q zurück"
            self.screen.put(height - 1, 0, hint, "dim")
            self.screen.refresh()
            pressed = self.screen.key(500)
            if pressed in ("q", "ESC", "LEFT"):
                return
            if pressed in ("UP", "k"):
                follow, top = False, top - 1
            elif pressed in ("DOWN", "j"):
                top += 1
                follow = top >= last
            elif pressed == "PGUP":
                follow, top = False, top - area
            elif pressed == "PGDN":
                top += area
                follow = top >= last
            elif pressed in ("HOME", "g"):
                follow, top = False, 0
            elif pressed in ("END", "G"):
                follow = True
            elif pressed == "f":
                follow = not follow

    # --- the links between the services, and the addresses to type by hand ----------------------

    def connections(self) -> None:
        """What ``arr connect`` has entered where and what it still would, and under it the
        addresses (``radarr:7878``, ``gluetun:8081`` for a service in the VPN) to type by hand.
        The services are asked in a thread, so the screen stays alive while it takes its time."""
        lines: List[Tuple[str, str]] = []
        failure = ""
        job: Optional[ViewJob] = self.look_at_connections()
        top = 0
        while True:
            if job and job.done:
                lines, failure = job.lines, ("" if job.ok else job.text)
                job = None
            height, width = self.screen.size()
            area = max(1, height - 4)  # the header, a gap, the position and the hint
            shown = wrap_lines(lines, max(10, width - 2))
            last = max(0, len(shown) - area)
            top = max(0, min(top, last))
            self.screen.clear()
            self.screen.put(0, 0, " Verbindungen zwischen den Diensten", "bold")
            if job:
                spinner = "|/-\\"[int(time.monotonic() * 6) % 4]
                self.screen.put(2, 1, f"{spinner} Frage die Dienste …", "wait")
            elif failure:
                self.screen.put(2, 1, failure[: width - 2], "bad")
            for number, (text, style) in enumerate(shown[top : top + area]):
                self.screen.put(2 + number, 1, text, style)
            hint = f" {self.sym.updown} blättern   Enter verbinden   r neu lesen   q zurück"
            self.screen.put(height - 1, 0, hint, "dim")
            if last and not job:
                self.screen.put(
                    height - 2,
                    1,
                    f"{top + 1}-{min(len(shown), top + area)} von {len(shown)}",
                    "dim",
                )
            self.screen.refresh()
            pressed = self.screen.key(300)
            if pressed in ("q", "ESC", "LEFT", "c"):
                return
            if pressed in ("UP", "k"):
                top -= 1
            elif pressed in ("DOWN", "j"):
                top += 1
            elif pressed == "PGUP":
                top -= area
            elif pressed == "PGDN":
                top += area
            elif pressed in ("HOME", "g"):
                top = 0
            elif pressed in ("END", "G"):
                top = last
            elif pressed == "r" and not job:
                job = self.look_at_connections()
            elif pressed == "ENTER" and not job:
                self.connect_now()
                job = self.look_at_connections()

    def look_at_connections(self) -> ViewJob:
        """Ask the services (as ``arr connect --list`` does) in a thread."""
        marks = self.sym.marks()
        job = ViewJob("Verbindungen lesen", lambda: cmd.connection_screen(self.ctx, marks))
        job.start()
        return job

    def connect_now(self) -> None:
        """``arr connect`` in the plain terminal (it may ask a question and prints what it did)."""
        args = argparse.Namespace(**cmd._connect_defaults())
        self.shell_out(lambda: cmd.cmd_connect(self.shell_ctx, args))
        self.monitor.refresh_soon()

    def shell_out(self, func: Callable[[], object]) -> None:
        def run() -> None:
            try:
                func()
            except UserError as error:
                self.shell_ctx.console.fail(str(error))
            except KeyboardInterrupt:
                print("\nAbgebrochen.")
            with contextlib.suppress(EOFError, KeyboardInterrupt):
                input("\nEnter drücken, um zur Übersicht zurückzukehren … ")

        self.screen.outside(run)

    # --- packages (4K among them) -----------------------------------------------------------------

    def packages(self) -> None:
        """Mark what should be installed (space bar), apply it with Enter."""
        installed = self.ctx.home.load_state().packages
        items = [
            Check(name, package.title, service_titles(list(package.services)), package.description)
            for name, package in PACKAGES.items()
        ]

        def refuse(key: str, on: bool, chosen: List[str]) -> str:
            if on:
                needs = missing_for(key, chosen)
                return f"„{PACKAGES[key].title}“ braucht {needs}." if needs else ""
            users = [
                PACKAGES[p].title
                for p in chosen
                if key in PACKAGES[p].needs_one_of
                and not any(n in chosen for n in PACKAGES[p].needs_one_of if n != key)
            ]
            if users:
                return f"{', '.join(users)} braucht {PACKAGES[key].title}. Zuerst dort abwählen."
            return ""

        def note(key: str, chosen: List[str]) -> Tuple[str, str]:
            have, want = key in installed, key in chosen
            if want and not have:
                return "kommt dazu", "ok"
            if have and not want:
                return "wird entfernt", "wait"
            needs = "" if have else missing_for(key, chosen)
            return (f"(braucht {needs})", "dim") if needs else ("", "normal")

        chosen = self.checklist(
            "Pakete: Leertaste wählt an oder ab, Enter übernimmt", items, installed, refuse, note
        )
        if chosen is None:
            return
        add = [n for n in PACKAGES if n in chosen and n not in installed]
        remove = [n for n in PACKAGES if n in installed and n not in chosen]
        if add or remove:
            self.change_packages(add, remove)
        else:
            self.say("Nichts geändert.", "ok")

    def checklist(
        self,
        title: str,
        items: List[Check],
        marks: List[str],
        refuse: Optional[Callable[[str, bool, List[str]], str]] = None,
        note: Optional[Callable[[str, List[str]], Tuple[str, str]]] = None,
    ) -> Optional[List[str]]:
        """A list to tick: arrows move, the space bar ticks or unticks, Enter takes the result
        (the keys that are ticked), Esc gives up (``None``). ``refuse(key, on, ticked)`` may say
        why a tick is not allowed; ``note(key, ticked)`` is a word and its style behind a row."""
        ticked = list(marks)
        index = 0
        top = 0
        while True:
            self.tick()
            height, width = self.screen.size()
            area = max(1, height - 5)
            top = window(index, len(items), area, top)
            self.screen.clear()
            self.screen.put(0, 0, f" {title}"[:width], "bold")
            for number, item in enumerate(items[top : top + area]):
                extra, style = note(item.key, ticked) if note else ("", "normal")
                text = f" [{'x' if item.key in ticked else ' '}] {item.title:<16} {item.text}"
                if extra:
                    text += f"   {extra}"
                if top + number == index:
                    self.screen.put(2 + number, 0, text.ljust(width), "sel")
                    continue
                self.screen.put(2 + number, 0, text, "dim" if style == "dim" else "normal")
                if extra and style != "dim":  # the word in its own colour
                    self.screen.put(2 + number, len(text) - len(extra), extra, style)
            self.draw_bottom(height - 2, width, items[index].about)
            hint = f" {self.sym.updown} wählen   Leertaste an/ab   Enter übernehmen   q zurück"
            self.screen.put(height - 1, 0, hint, "dim")
            self.screen.refresh()
            pressed = self.screen.key(400)
            if pressed in ("q", "ESC", "LEFT", "p"):
                return None
            if pressed in ("UP", "k"):
                index = max(0, index - 1)
            elif pressed in ("DOWN", "j"):
                index = min(len(items) - 1, index + 1)
            elif pressed == "ENTER":
                return ticked
            elif pressed == " ":
                key = items[index].key
                reason = refuse(key, key not in ticked, ticked) if refuse else ""
                if reason:
                    self.say(reason, "bad")
                elif key in ticked:
                    ticked.remove(key)
                else:
                    ticked.append(key)

    def pick_many(self, question: Question) -> Optional[List[str]]:
        """A question of a command in the background that wants several of a list."""
        items = [Check(key, title, text) for key, title, text in question.options]
        return self.checklist(question.text, items, list(question.default))

    def change_packages(self, add: List[str], remove: List[str]) -> None:
        """``arr add`` and ``arr remove`` for these packages, in the background; the screen shows
        how far they are and asks what they ask."""
        if self.job and not self.job.done:
            self.say(f"Es läuft noch: {self.job.label}", "bad")
            return
        run = Run()
        docker = self.ctx.docker
        with_sink = getattr(docker, "with_sink", None)
        ctx = Context(self.ctx.home, TuiConsole(run), with_sink(run) if with_sink else docker)
        what = "; ".join(
            f"{word} {', '.join(PACKAGES[n].title for n in names)}"
            for word, names in (("dazu", add), ("weg", remove))
            if names
        )

        def work() -> str:
            for func, names in ((cmd.cmd_add, add), (cmd.cmd_remove, remove)):
                if names and func(ctx, argparse.Namespace(names=names)) != 0:
                    raise UserError("Abgebrochen.")
            return f"Pakete angepasst: {what}."

        change = Change(f"Pakete anpassen: {what}", work, run, self.names[:])
        self.job = change
        change.start()
        self.watch(change)

    # --- a change in the background, on screen --------------------------------------------------

    def watch(self, change: Change) -> None:
        """Show the change until it is over and the person goes back with Enter. The arrow keys
        scroll the log; what the command asks is asked here."""
        run = change.run
        top, follow, typed = 0, True, ""
        current: Optional[Question] = None
        while True:
            question = run.waiting()
            if question is not current:
                current, typed = question, ""
            if question is not None and question.kind == "many":
                picked = self.pick_many(question)
                if picked is None:
                    run.cancel(question)
                else:
                    run.answer(question, picked)
                continue
            top, last = self.draw_change(change, top, follow, typed, question)
            pressed = self.screen.key(200)
            if pressed is None:
                continue
            if pressed == "UP":
                follow, top = False, top - 1
            elif pressed == "DOWN":
                top += 1
                follow = top >= last
            elif pressed == "PGUP":
                follow, top = False, top - 8
            elif pressed == "PGDN":
                top += 8
                follow = top >= last
            elif pressed == "HOME":
                follow, top = False, 0
            elif pressed == "END":
                follow = True
            elif question is not None:
                typed = self.answer(run, question, pressed, typed)
            elif change.done and pressed in ("ENTER", "q", "Q", "ESC", "LEFT"):
                break
        self.tick()

    @staticmethod
    def answer(run: Run, question: Question, key: str, typed: str) -> str:
        """One key for an open question; returns what has been typed so far."""
        if key == "ESC":
            run.cancel(question)
        elif question.kind == "confirm":
            if key in ("j", "J", "y", "Y"):
                run.answer(question, True)
            elif key in ("n", "N"):
                run.answer(question, False)
            elif key == "ENTER":
                run.answer(question, bool(question.default))
        elif key == "ENTER":
            run.answer(question, typed)
        elif key == "BACKSPACE":
            return typed[:-1]
        elif len(key) == 1 and key.isprintable():
            return typed + key
        return typed

    def spinner(self) -> str:
        return "|/-\\"[int(time.monotonic() * 6) % 4]

    def log_lines(self, run: Run, width: int) -> List[Tuple[str, str]]:
        marks = {"ok": f"{self.sym.ok} ", "warn": "! ", "fail": f"{self.sym.fail} "}
        lines: List[Tuple[str, str]] = []
        for kind, text in list(run.lines):
            style = LOG_STYLES.get(kind, "normal")
            lines += [(style, line) for line in wrap(marks.get(kind, "") + text, width - 2)]
        return lines

    def draw_change(
        self, change: Change, top: int, follow: bool, typed: str, question: Optional[Question]
    ) -> Tuple[int, int]:
        """The change: title, its steps with how far they are, the log, then the question or the
        result. Returns the first visible log line and the last one that makes sense."""
        screen = self.screen
        height, width = screen.size()
        screen.clear()
        if width < MIN_WIDTH or height < MIN_HEIGHT:
            screen.put(0, 0, f"Fenster zu klein (mindestens {MIN_WIDTH} x {MIN_HEIGHT}).", "bad")
            screen.refresh()
            return top, 0
        screen.put(0, 0, f" {change.label}"[: width - 1], "bold")
        y = 2
        for step in change.run.steps[-6:]:
            self.draw_step(y, step, width)
            y += 1
        first = y + 1
        area = max(1, height - 2 - first)
        lines = self.log_lines(change.run, width)
        last = max(0, len(lines) - area)
        top = last if follow else max(0, min(top, last))
        for number, (style, text) in enumerate(lines[top : top + area]):
            screen.put(first + number, 1, text, style)
        if not lines:
            screen.put(first, 1, "(noch keine Meldungen)", "dim")
        arrows = f"{self.sym.updown} blättern"
        if question is not None:
            if question.kind == "confirm":
                text = f" {question.text} [{'J/n' if question.default else 'j/N'}]"
                hint = f" j Ja   n Nein   Enter wie vorgeschlagen   Esc abbrechen   {arrows}"
            else:
                shown = "*" * len(typed) if question.secret else typed
                default = question.default if question.default and not question.secret else ""
                text = f" {question.text}{f' [{default}]' if default else ''}: {shown}_"
                hint = f" Enter bestätigen   Esc abbrechen   {arrows}"
            screen.put(height - 2, 0, text[-(width - 1) :], "bold")
        elif change.done:
            mark, style = (self.sym.ok, "ok") if change.ok else (self.sym.fail, "bad")
            screen.put(height - 2, 1, f"{mark} {one_line(change.text)}"[: width - 2], style)
            hint = f" Enter zurück zur Übersicht   {arrows}"
        else:
            step = change.run.steps[-1]
            title = step.title if step.state == "running" else "Schließe ab"
            screen.put(height - 2, 1, f"{self.spinner()} {title} …"[: width - 2], "wait")
            hint = f" {arrows}   End mitlesen"
        screen.put(height - 1, 0, hint[:width], "dim")
        screen.refresh()
        return top, last

    def draw_step(self, y: int, step: Step, width: int) -> None:
        mark, style = {
            "done": (self.sym.ok, "ok"),
            "failed": (self.sym.fail, "bad"),
        }.get(step.state, (self.spinner(), "wait"))
        parts: List[Tuple[str, str]] = [
            (" ", "normal"), (mark, style), (" ", "normal"), (f"{step.title:<22}", "normal"),
        ]  # fmt: skip
        if step.total:
            size = max(6, min(20, width - 40))
            filled = round(size * step.done / step.total)
            parts += [
                (self.sym.bar * filled, "ok"), (self.sym.shade * (size - filled), "dim"),
                (f"  {step.done} von {step.total}", "normal"),
            ]  # fmt: skip
        elif step.state == "running":
            parts.append(("…", "dim"))
        self.put_parts(y, parts, width)


# --- starting it ---------------------------------------------------------------------------------


def cmd_tui(ctx: Context, a: argparse.Namespace) -> int:
    ctx.home.require_installed()
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        raise UserError("Die Oberfläche braucht ein Terminal. Ohne: `arr status`.")
    problems = Docker.problems()
    if problems:
        for problem in problems:
            ctx.console.fail(problem)
        raise UserError("Docker ist nicht bereit (siehe oben).")
    try:
        import curses
    except ImportError:
        raise UserError(
            "Dieses Python hat kein curses (bei Debian und Ubuntu das Paket libpython3-stdlib, "
            "bei Fedora python3-libs). Ohne Oberfläche: `arr status`."
        ) from None
    with contextlib.suppress(locale.Error):
        locale.setlocale(locale.LC_ALL, "")
    os.environ.setdefault("ESCDELAY", "25")  # otherwise Esc waits a second for a longer key code
    host_ip = prepare.host_ip()

    def main(stdscr) -> None:
        mon = monitor.Monitor(ctx.docker)
        mon.start()
        try:
            App(ctx, CursesScreen(stdscr), mon, host_ip=host_ip).run()
        finally:
            mon.stop()

    curses.wrapper(main)
    return 0
