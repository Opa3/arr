from __future__ import annotations

import argparse
import re
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

import pytest

from arrcli import commands, monitor, tui
from arrcli.cli import main
from arrcli.config import Home, State
from arrcli.context import Context
from arrcli.ui import Console, UserError

from fakes import unknown_services

PS = """\
audioarr|running|Up 3 hours (healthy)
radarr|running|Up 3 hours
radarr4k|running|Up 3 hours
audiobookshelf|exited|Exited (0) 2 hours ago
"""
STATS = """\
audioarr|0.31%|184.0MiB / 15.6GiB
radarr|12.50%|1.2GiB / 15.6GiB
radarr4k|0.10%|90.0MiB / 15.6GiB
"""


class FakeScreen:
    """A grid of characters instead of a terminal; the keys are given in advance."""

    symbols = tui.UNICODE

    def __init__(self, keys: Optional[List[str]] = None, width: int = 100, height: int = 30):
        self.keys = list(keys or [])
        self.width, self.height = width, height
        self.rows: List[List[str]] = []
        self.styles: List[List[str]] = []
        self.refreshed = 0
        self.outside_runs = 0
        self.app: Optional[tui.App] = None
        self.clear()

    def size(self) -> Tuple[int, int]:
        return self.height, self.width

    def clear(self) -> None:
        self.rows = [[" "] * self.width for _ in range(self.height)]
        self.styles = [["normal"] * self.width for _ in range(self.height)]

    def put(self, y: int, x: int, text: str, style: str = "normal") -> None:
        assert style in tui.STYLES, style
        for offset, char in enumerate(text):
            if 0 <= y < self.height and 0 <= x + offset < self.width:
                self.rows[y][x + offset] = char
                self.styles[y][x + offset] = style

    def refresh(self) -> None:
        self.refreshed += 1

    def key(self, timeout_ms: int) -> Optional[str]:
        # A change in the background: until it is over or asks something, nobody presses a key.
        job = self.app.job if self.app is not None else None
        run = getattr(job, "run", None)
        if job is not None and run is not None and not job.done and run.waiting() is None:
            time.sleep(0.005)
            return None  # nobody presses a key while there is nothing to look at but a bar
        assert self.keys, "the test gave no more keys, but the program asked for one"
        return self.keys.pop(0)

    def outside(self, func: Callable[[], None]) -> None:
        self.outside_runs += 1
        func()

    def line(self, y: int) -> str:
        return "".join(self.rows[y]).rstrip()

    def text(self) -> str:
        return "\n".join(self.line(y) for y in range(self.height))

    def style_of(self, y: int, x: int) -> str:
        return self.styles[y][x]


class StubDocker:
    """What the screen asks docker for: lists, stats, logs and compose."""

    def __init__(self) -> None:
        self.ps = PS
        self.stats = STATS
        self.compose_calls: List[Tuple[Tuple[str, ...], bool]] = []
        self.compose_error = ""
        self.log_text = ""
        self.gate: Optional[threading.Event] = None  # while it is closed, compose waits
        self.sink: Optional[Any] = None
        self.output: Dict[str, List[str]] = {}  # compose command -> the lines it prints
        self.home: Optional[Home] = None  # its compose.yaml decides which names exist

    def ps_text(self) -> str:
        return self.ps

    def stats_text(self) -> str:
        return self.stats

    def compose(self, *args: str, capture: bool = False, check: bool = True) -> str:
        if self.gate is not None:
            assert self.gate.wait(5), "the test never opened the gate"
        self.compose_calls.append((args, capture))
        if self.sink is not None and not capture:
            self.sink.begin(list(args))
            for text in self.output.get(args[0], []):
                self.sink.line(text)
            self.sink.end(not self.compose_error)
        if self.compose_error:
            raise UserError(self.compose_error)
        unknown = unknown_services(self.home, args) if self.home else []
        if unknown:
            raise UserError(f"no such service: {unknown[0]}")
        return ""

    def with_sink(self, sink: Any) -> StubDocker:
        self.sink = sink
        return self

    def login_needed(self, image: str) -> bool:
        return False

    def logs(self, container: str, tail: int = 400) -> str:
        return self.log_text

    def validate(self) -> Optional[str]:
        return None


@pytest.fixture
def docker() -> StubDocker:
    return StubDocker()


@pytest.fixture(autouse=True)
def sixteen_gigabytes(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(monitor, "host_memory", lambda: 16 * 1024**3)


@pytest.fixture
def installed(home: Home, docker: StubDocker) -> Context:
    docker.home = home
    home.save_state(State(packages=["audiobooks", "audioarr", "movies", "movies4k"]))
    home.save_env({"PUID": "1000", "PGID": "1000", "TZ": "UTC", "MEDIA_ROOT": "/m"})
    return Context(home, Console(assume_yes=True), docker)  # type: ignore[arg-type]


def make(ctx: Context, keys: Optional[List[str]] = None, **size: int) -> Tuple[tui.App, FakeScreen]:
    screen = FakeScreen(keys, **size)
    mon = monitor.Monitor(ctx.docker)
    mon.poll_once()
    app = tui.App(ctx, screen, mon, shell_ctx=ctx, host_ip="192.0.2.5")
    screen.app = app
    return app, screen


def finish(app: tui.App) -> None:
    """Wait for the docker action in the background and take over what it says."""
    assert app.job is not None
    app.job.thread.join(5)
    app.tick()


# --- the list ---------------------------------------------------------------------------------


def test_list_shows_state_cpu_ram_and_the_total(installed: Context) -> None:
    app, screen = make(installed)
    app.draw()
    text = screen.text()
    assert "3 von 8 Diensten laufen" in text
    assert "CPU 13 % von" in text and "RAM 1,5 GB von 16,0 GB" in text
    radarr = next(line for line in text.splitlines() if "Radarr  " in line and "http" in line)
    assert "läuft" in radarr and "12 %" in radarr and "1,2 GB" in radarr
    assert "http://192.0.2.5:7878" in radarr
    assert "Radarr 4K" in text and "http://192.0.2.5:7879" in text
    stopped = next(
        line for line in text.splitlines() if "Audiobookshelf" in line and "http" in line
    )
    assert "gestoppt" in stopped and monitor.NO_VALUE in stopped


def test_services_without_a_container_say_so_and_are_not_confused_with_stopped(
    installed: Context,
) -> None:
    app, screen = make(installed)
    app.draw()
    line = next(x for x in screen.text().splitlines() if "Prowlarr" in x and "http" in x)
    assert "nicht angelegt" in line


def test_nothing_is_claimed_before_docker_has_answered(installed: Context) -> None:
    screen = FakeScreen()
    app = tui.App(installed, screen, monitor.Monitor(installed.docker), host_ip="192.0.2.5")
    app.draw()
    assert "Lade …" in screen.text() and "nicht angelegt" not in screen.text()


def test_the_first_service_is_selected_and_described(installed: Context) -> None:
    app, screen = make(installed)
    app.draw()
    assert app.selected == "audioarr"  # the order of the catalog
    assert screen.style_of(3, 5) == "sel"
    assert "AudioARR: Hörbücher suchen" in screen.text()


def test_keys_move_the_selection_and_it_stays_on_the_same_service_when_sorted(
    installed: Context,
) -> None:
    app, screen = make(installed)
    assert app.handle("DOWN") and app.selected == "audiobookshelf"
    assert app.handle("j") and app.selected == "radarr"
    assert app.handle("o")  # sort by RAM: Radarr (1,2 GB) comes first
    app.draw()
    assert app.selected == "radarr"
    assert "RAM ▼" in screen.line(2)
    assert [r.name for r in app.view()][:3] == ["radarr", "audioarr", "radarr4k"]
    assert app.handle("END") and app.selected == "qbittorrent"
    assert app.handle("HOME") and app.selected == "radarr"
    assert app.handle("o") and app.handle("o") and app.sort == "order"


def test_q_ends_and_other_keys_do_not(installed: Context) -> None:
    app, _ = make(installed)
    assert app.handle("RESIZE") and app.handle("y") and app.handle("")
    assert not app.handle("q")


def test_a_window_that_is_too_small_says_so(installed: Context) -> None:
    app, screen = make(installed, width=40, height=8)
    app.draw()
    assert "zu klein" in screen.text()


def test_narrow_windows_drop_the_address_first(installed: Context) -> None:
    app, screen = make(installed, width=64)
    app.draw()
    assert "http" not in screen.text()
    assert "CPU" in screen.line(2) and "RAM" in screen.line(2)
    # nothing may be written beyond the edge
    assert all(len(screen.line(y)) <= 64 for y in range(screen.height))


def test_at_the_smallest_size_every_row_still_shows_its_numbers(installed: Context) -> None:
    app, screen = make(installed, width=tui.MIN_WIDTH, height=tui.MIN_HEIGHT + 4)
    app.selected = "radarr"
    app.draw()
    assert "zu klein" not in screen.text()
    radarr = next(line for line in screen.text().splitlines() if "Radarr" in line and "GB" in line)
    assert radarr.rstrip().endswith("1,2 GB") and "12 %" in radarr
    assert len(radarr) <= tui.MIN_WIDTH
    app, screen = make(installed, width=tui.MIN_WIDTH - 1)
    app.draw()
    assert "zu klein" in screen.text()


def test_many_services_scroll_with_the_selection(installed: Context) -> None:
    app, screen = make(installed, height=13)  # room for five rows of eight
    app.draw()
    assert "▼ 3 weitere" in screen.text() and "qBittorrent" not in screen.text()
    app.handle("END")
    app.draw()
    assert "qBittorrent" in screen.text() and "weitere" not in screen.text()
    assert (
        screen.style_of(next(y for y in range(13) if "qBittorrent" in screen.line(y)), 5) == "sel"
    )


# --- start, stop, restart ----------------------------------------------------------------------


def test_stop_runs_docker_quietly_and_reports(installed: Context, docker: StubDocker) -> None:
    app, screen = make(installed)
    app.selected = "radarr"
    app.handle("x")
    assert app.job is not None and app.job.label == "Stoppe Radarr"
    finish(app)
    # capture=True: output printed by compose would land in the middle of the screen
    assert docker.compose_calls == [(("stop", "radarr"), True)]
    app.draw()
    assert "Radarr gestoppt." in screen.text()


def test_start_and_restart(installed: Context, docker: StubDocker) -> None:
    app, _ = make(installed)
    app.selected = "audiobookshelf"
    app.handle("s")
    finish(app)
    app.selected = "radarr"
    app.handle("r")
    finish(app)
    assert docker.compose_calls == [
        (("up", "-d", "audiobookshelf"), True),
        (("stop", "radarr"), True),
        (("up", "-d", "radarr"), True),
    ]
    assert app.message[0] == "Radarr neu gestartet." and app.message[1] == "ok"


def test_a_failure_is_shown_in_one_line_and_in_red(installed: Context, docker: StubDocker) -> None:
    docker.compose_error = "`docker compose stop radarr` ist fehlgeschlagen (Code 1).\nboom\n"
    app, screen = make(installed)
    app.selected = "radarr"
    app.handle("x")
    finish(app)
    app.draw()
    line = next(x for x in screen.text().splitlines() if "fehlgeschlagen" in x)
    assert "boom" in line and "✗" in line
    assert app.message[1] == "bad"


def test_a_second_action_waits_for_the_first(installed: Context, docker: StubDocker) -> None:
    docker.gate = threading.Event()
    app, screen = make(installed)
    app.handle("x")
    first = app.job
    app.handle("s")
    assert app.message[0].startswith("Es läuft noch") and app.job is first  # not replaced
    app.draw()
    assert "Stoppe AudioARR" in screen.text()  # the running job is what the line shows
    docker.gate.set()
    finish(app)
    assert len(docker.compose_calls) == 1


def test_gluetun_takes_the_services_in_its_tunnel_with_it(home: Home, docker: StubDocker) -> None:
    home.save_state(State(packages=["audiobooks", "vpn"]))
    home.save_env({"PUID": "1", "PGID": "1", "TZ": "UTC", "MEDIA_ROOT": "/m"})
    ctx = Context(home, Console(assume_yes=True), docker)  # type: ignore[arg-type]
    assert tui.members(ctx, "gluetun") == ["qbittorrent", "prowlarr", "gluetun"]
    assert tui.members(ctx, "radarr") == ["radarr"]
    app, _ = make(ctx)
    app.selected = "gluetun"
    app.handle("x")
    finish(app)
    assert docker.compose_calls == [(("stop", "qbittorrent", "prowlarr", "gluetun"), True)]
    assert "gluetun gestoppt." in app.message[0]


def test_starting_with_a_vpn_that_lacks_its_login_says_what_is_missing(
    home: Home, docker: StubDocker
) -> None:
    home.save_state(State(packages=["audiobooks", "vpn"]))
    home.save_env({"PUID": "1", "PGID": "1", "TZ": "UTC", "MEDIA_ROOT": "/m"})
    ctx = Context(home, Console(assume_yes=True), docker)  # type: ignore[arg-type]
    app, _ = make(ctx)
    app.selected = "qbittorrent"
    app.handle("s")
    finish(app)
    assert "VPN" in app.message[0] and app.message[1] == "bad"
    assert docker.compose_calls == []  # nothing was started


def test_enter_opens_a_menu_that_fits_the_state(installed: Context, docker: StubDocker) -> None:
    app, screen = make(installed)
    app.selected = "audiobookshelf"  # stopped: Starten, Logs ansehen
    screen.keys = ["ESC"]  # Esc closes the menu without doing anything
    app.menu_service()
    assert docker.compose_calls == [] and app.job is None
    screen.keys = ["ENTER"]
    app.menu_service()
    finish(app)
    assert docker.compose_calls == [(("up", "-d", "audiobookshelf"), True)]
    app.selected = "radarr"  # runs: Neu starten, Stoppen, Logs ansehen
    screen.keys = ["2"]  # the number picks "Stoppen"
    app.menu_service()
    finish(app)
    assert docker.compose_calls[-1] == (("stop", "radarr"), True)


def test_the_menu_is_drawn_over_the_list(installed: Context) -> None:
    app, screen = make(installed, keys=["ESC"])
    app.selected = "audiobookshelf"
    shown: List[str] = []
    original = screen.refresh
    screen.refresh = lambda: (shown.append(screen.text()), original())[1]  # type: ignore[method-assign]
    app.menu_service()
    assert "1  Starten" in shown[-1] and "┌" in shown[-1] and "gestoppt" in shown[-1]
    assert "Radarr 4K" in shown[-1]  # the list is still there around it


def test_all_services_ask_before_they_stop(installed: Context, docker: StubDocker) -> None:
    app, _ = make(installed, keys=["DOWN", "DOWN", "ENTER", "ENTER"])  # "Alle stoppen", then "Nein"
    app.menu_all()
    assert app.job is None and docker.compose_calls == []
    app.screen.keys = ["DOWN", "DOWN", "ENTER", "DOWN", "ENTER"]  # "Ja, alle stoppen"
    app.menu_all()
    finish(app)
    assert docker.compose_calls == [(("stop",), True)]
    assert app.message[0] == "Alles gestoppt."


def test_starting_everything_does_not_ask(installed: Context, docker: StubDocker) -> None:
    app, _ = make(installed, keys=["ENTER"])
    app.menu_all()
    finish(app)
    assert docker.compose_calls == [(("up", "-d"), True)]


# --- logs ---------------------------------------------------------------------------------------


def test_logs_lose_their_colour_codes_and_follow_the_end(
    installed: Context, docker: StubDocker
) -> None:
    docker.log_text = (
        "\n".join(f"line {i} \x1b[32mgreen\x1b[0m\tend" for i in range(100)) + "\r\nlast line\n"
    )
    app, screen = make(installed, keys=["q"])
    shown: List[str] = []
    original = screen.refresh
    screen.refresh = lambda: (shown.append(screen.text()), original())[1]  # type: ignore[method-assign]
    app.logs("radarr")
    text = shown[-1]
    assert "\x1b" not in text and "green" in text
    assert "last line" in text and "line 0 " not in text  # the end, not the start
    assert "Radarr: Logs (folgt)" in text


def test_logs_can_be_paused_and_scrolled(installed: Context, docker: StubDocker) -> None:
    docker.log_text = "\n".join(f"line {i}" for i in range(100))
    app, screen = make(installed, keys=["UP", "HOME", "q"])
    seen: List[str] = []
    original = screen.refresh
    screen.refresh = lambda: (seen.append(screen.text()), original())[1]  # type: ignore[method-assign]
    app.logs("radarr")
    assert "angehalten" in seen[-1] and "line 0" in seen[-1]


def test_a_service_without_container_has_no_logs(installed: Context) -> None:
    app, _ = make(installed)
    app.selected = "prowlarr"
    app.handle("l")
    assert "keinen Container" in app.message[0] and app.message[1] == "bad"


# --- packages: tick with the space bar, apply with Enter ------------------------------------


def move(start: str, name: str) -> List[str]:
    """The keys that move the cursor of the package list from ``start`` to ``name``."""
    from arrcli.catalog import PACKAGES

    step = list(PACKAGES).index(name) - list(PACKAGES).index(start)
    return ["DOWN"] * step if step >= 0 else ["UP"] * -step


def go_to(name: str) -> List[str]:
    """The same from the top of the list."""
    return move("audiobooks", name)


class Commands:
    """Stand-ins for ``arr add`` and ``arr remove``: they write down what they were asked for and
    change the installation like the real ones."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, docker: Optional[StubDocker] = None):
        self.added: List[List[str]] = []
        self.removed: List[List[str]] = []
        self.docker = docker
        monkeypatch.setattr(commands, "cmd_add", self.add)
        monkeypatch.setattr(commands, "cmd_remove", self.remove)

    def add(self, context: Context, a: argparse.Namespace) -> int:
        self.added.append(a.names)
        state = context.home.load_state()
        state.packages += a.names
        context.home.save_state(state)
        if self.docker is not None and "movies4k" in a.names:
            self.docker.ps += "radarr4k|running|Up 2 seconds\n"
        return 0

    def remove(self, context: Context, a: argparse.Namespace) -> int:
        self.removed.append(a.names)
        state = context.home.load_state()
        state.packages = [p for p in state.packages if p not in a.names]
        context.home.save_state(state)
        return 0


def frames(screen: FakeScreen) -> List[str]:
    """Every picture the screen is asked to show from now on."""
    seen: List[str] = []
    original = screen.refresh
    screen.refresh = lambda: (seen.append(screen.text()), original())[1]  # type: ignore[method-assign]
    return seen


def test_a_package_that_needs_another_cannot_be_ticked(
    installed: Context, monkeypatch: pytest.MonkeyPatch
) -> None:
    done = Commands(monkeypatch)
    # series4k needs series, which is not installed
    app, screen = make(installed, keys=[*go_to("series4k"), " ", "q"])
    seen = frames(screen)
    app.packages()
    assert done.added == [] and done.removed == [] and app.job is None
    assert app.message[0] == "„Serien in 4K“ braucht Serien." and app.message[1] == "bad"
    assert "[ ] Serien in 4K" in seen[-1]  # still not ticked


def test_a_package_another_one_needs_cannot_be_unticked(
    installed: Context, monkeypatch: pytest.MonkeyPatch
) -> None:
    done = Commands(monkeypatch)
    app, screen = make(installed, keys=[*go_to("movies"), " ", "q"])  # movies4k needs movies
    seen = frames(screen)
    app.packages()
    assert done.removed == []
    assert app.message[0] == "Filme in 4K braucht Filme. Zuerst dort abwählen."
    assert "[x] Filme " in seen[-1]


def test_series4k_can_be_ticked_together_with_series(
    installed: Context, monkeypatch: pytest.MonkeyPatch
) -> None:
    done = Commands(monkeypatch)
    keys = [*go_to("series"), " ", *move("series", "series4k"), " ", "ENTER", "ENTER"]
    app, _ = make(installed, keys=keys)
    app.packages()
    assert done.added == [["series", "series4k"]]


def test_the_space_bar_marks_and_the_list_says_what_will_happen(
    installed: Context, monkeypatch: pytest.MonkeyPatch
) -> None:
    done = Commands(monkeypatch)
    keys = [*go_to("series"), " ", *move("series", "movies4k"), " ", "q"]  # one on, one off
    app, screen = make(installed, keys=keys)
    seen = frames(screen)
    app.packages()
    assert done.added == [] and done.removed == []  # nothing runs until Enter
    text = seen[-1]
    assert "[x] Serien" in text and "kommt dazu" in text
    assert "[ ] Filme in 4K" in text and "wird entfernt" in text


def test_enter_without_a_change_says_so_and_runs_nothing(
    installed: Context, monkeypatch: pytest.MonkeyPatch
) -> None:
    done = Commands(monkeypatch)
    app, _ = make(installed, keys=[*go_to("series"), " ", " ", "ENTER"])  # on, off again
    app.packages()
    assert done.added == [] and done.removed == [] and app.job is None
    assert app.message[0] == "Nichts geändert."


def test_enter_adds_the_ticked_package_in_the_background_and_goes_back(
    home: Home, docker: StubDocker, monkeypatch: pytest.MonkeyPatch
) -> None:
    home.save_state(State(packages=["audiobooks", "movies", "series"]))
    home.save_env({"PUID": "1", "PGID": "1", "TZ": "UTC", "MEDIA_ROOT": "/m"})
    ctx = Context(home, Console(assume_yes=True), docker)  # type: ignore[arg-type]
    done = Commands(monkeypatch, docker)
    app, screen = make(ctx, keys=[*go_to("movies4k"), " ", "ENTER", "ENTER"])
    seen = frames(screen)
    app.packages()
    assert done.added == [["movies4k"]] and done.removed == []
    assert "radarr4k" in app.names and app.selected == "radarr4k"  # the new one is selected
    assert app.message == ("Pakete angepasst: dazu Filme in 4K.", "ok", app.message[2])
    assert any("Pakete anpassen: dazu Filme in 4K" in frame for frame in seen)
    assert app.job is None


def test_several_changes_are_one_add_and_one_remove(
    installed: Context, monkeypatch: pytest.MonkeyPatch
) -> None:
    done = Commands(monkeypatch)
    keys = [
        *go_to("series"), " ", *move("series", "movies4k"), " ",
        *move("movies4k", "usenet"), " ", "ENTER", "ENTER",
    ]  # fmt: skip
    app, _ = make(installed, keys=keys)
    app.packages()
    assert done.added == [["series", "usenet"]] and done.removed == [["movies4k"]]
    assert app.message[0] == "Pakete angepasst: dazu Serien, Usenet; weg Filme in 4K."


def test_the_package_list_marks_installed_ones_and_what_is_missing(installed: Context) -> None:
    app, screen = make(installed, keys=["q"])
    seen = frames(screen)
    app.packages()
    text = seen[-1]
    assert "[x] Filme in 4K" in text and "Radarr 4K" in text
    assert "[ ] Serien in 4K" in text and "(braucht Serien)" in text
    assert "Leertaste" in text and "Enter übernehmen" in text


def test_the_screen_stays_and_shows_how_far_the_change_is(
    installed: Context, docker: StubDocker, monkeypatch: pytest.MonkeyPatch
) -> None:
    docker.output = {
        "pull": [
            " Image lscr.io/linuxserver/sonarr:latest Pulling",
            " Image ghcr.io/seerr-team/seerr:latest Pulling",
            " Image lscr.io/linuxserver/sonarr:latest Pulled",
        ],
        "up": [" Container sonarr Started", " Container seerr Starting"],
    }

    def add(context: Context, a: argparse.Namespace) -> int:
        context.console.say("Kommt dazu: Sonarr, Seerr")
        context.docker.compose("pull", "sonarr", "seerr")
        context.docker.compose("up", "-d")
        context.console.ok("Eingerichtet und gestartet.")
        return 0

    monkeypatch.setattr(commands, "cmd_add", add)
    app, screen = make(installed, keys=[*go_to("series"), " ", "ENTER", "ENTER"])
    seen = frames(screen)
    app.packages()
    last = [frame for frame in seen if "Eingerichtet und gestartet." in frame][-1]
    assert "Pakete anpassen: dazu Serien" in last
    lines = last.splitlines()
    assert any(x.startswith(" ✓ Images laden") and x.endswith("2 von 2") for x in lines)
    assert any(x.startswith(" ✓ Dienste starten") and x.endswith("2 von 2") for x in lines)
    assert "Kommt dazu: Sonarr, Seerr" in last and "Image lscr.io/linuxserver/sonarr" in last
    assert "✓ Pakete angepasst: dazu Serien." in last and "Enter zurück" in last
    # docker output went to the screen, not to the terminal: the compose calls are not captured
    assert docker.compose_calls == [(("pull", "sonarr", "seerr"), False), (("up", "-d"), False)]


def test_a_question_of_the_command_is_asked_on_the_screen(
    installed: Context, monkeypatch: pytest.MonkeyPatch
) -> None:
    answers: Dict[str, Any] = {}

    def add(context: Context, a: argparse.Namespace) -> int:
        console = context.console
        console.say("Welcher VPN-Anbieter?")
        answers["provider"] = console.ask("Nummer oder Name", "proton")
        answers["token"] = console.ask("Token", secret=True)
        answers["sure"] = console.confirm("Sicher?", default=False)
        answers["many"] = console.choose_many(
            "Welche Dienste durchs VPN?",
            [("a", "Alpha", "der erste"), ("b", "Beta", "der zweite"), ("c", "Gamma", "dritte")],
            ["a"],
        )
        return 0

    monkeypatch.setattr(commands, "cmd_add", add)
    keys = [
        *go_to("series"), " ", "ENTER",           # apply
        "n", "o", "r", "d", "BACKSPACE", "ENTER",   # the provider: "nor"
        "s", "3", "ENTER",                          # the token, shown as stars
        "j",                                        # sure: yes
        "DOWN", " ", "ENTER",                       # the list: Beta as well
        "ENTER",                                    # back to the list
    ]  # fmt: skip
    app, screen = make(installed, keys=keys)
    seen = frames(screen)
    app.packages()
    assert answers == {"provider": "nor", "token": "s3", "sure": True, "many": ["a", "b"]}
    assert any("Nummer oder Name [proton]: nor_" in frame for frame in seen)
    assert any("Token: **_" in frame and "s3" not in frame.split("Token:")[1] for frame in seen)
    assert any("Sicher? [j/N]" in frame for frame in seen)
    assert any("Welche Dienste durchs VPN?" in frame and "[x] Alpha" in frame for frame in seen)
    assert any("Welcher VPN-Anbieter?" in frame for frame in seen)  # said before it asked


def test_enter_on_a_question_takes_the_suggestion(
    installed: Context, monkeypatch: pytest.MonkeyPatch
) -> None:
    answers: List[Any] = []

    def add(context: Context, a: argparse.Namespace) -> int:
        answers.append(context.console.ask("Zertifikate", "auto"))
        answers.append(context.console.confirm("So anbieten?", default=True))
        return 0

    monkeypatch.setattr(commands, "cmd_add", add)
    app, _ = make(installed, keys=[*go_to("series"), " ", "ENTER", "ENTER", "ENTER", "ENTER"])
    app.packages()
    assert answers == ["auto", True]


def test_esc_on_a_question_stops_the_change(
    installed: Context, monkeypatch: pytest.MonkeyPatch
) -> None:
    after: List[str] = []

    def add(context: Context, a: argparse.Namespace) -> int:
        context.console.ask("Domain")
        after.append("went on")
        return 0

    monkeypatch.setattr(commands, "cmd_add", add)
    app, screen = make(installed, keys=[*go_to("series"), " ", "ENTER", "ESC", "ENTER"])
    seen = frames(screen)
    app.packages()
    assert after == []
    assert app.message[0] == "Abgebrochen." and app.message[1] == "bad"
    assert any("✗ Abgebrochen." in frame for frame in seen)


def test_an_error_of_the_command_stays_on_the_screen_until_enter(
    installed: Context, monkeypatch: pytest.MonkeyPatch
) -> None:
    def add(context: Context, a: argparse.Namespace) -> int:
        context.console.say("Kommt dazu: Sonarr")
        raise UserError("Port 80 ist belegt")

    monkeypatch.setattr(commands, "cmd_add", add)
    app, screen = make(installed, keys=[*go_to("series"), " ", "ENTER", "ENTER"])
    seen = frames(screen)
    app.packages()
    last = seen[-1]  # the last picture before Enter took the person back
    assert "✗ Port 80 ist belegt" in last and "Kommt dazu: Sonarr" in last
    assert "Enter zurück" in last
    assert app.message[0] == "Port 80 ist belegt" and app.message[1] == "bad"


def test_a_removal_that_the_person_declines_is_not_a_failure_of_the_screen(
    installed: Context, monkeypatch: pytest.MonkeyPatch
) -> None:
    def remove(context: Context, a: argparse.Namespace) -> int:
        context.console.warn("Wird entfernt: Radarr 4K.")
        if not context.console.confirm("Weiter?", default=False):
            context.console.say("Abgebrochen.")
            return 1
        return 0

    monkeypatch.setattr(commands, "cmd_remove", remove)
    app, screen = make(installed, keys=[*go_to("movies4k"), " ", "ENTER", "ENTER", "ENTER"])
    seen = frames(screen)
    app.packages()
    assert any("Weiter? [j/N]" in frame and "Wird entfernt: Radarr 4K." in frame for frame in seen)
    assert app.message[0] == "Abgebrochen."


def test_leaving_while_a_question_waits_does_not_hang(
    installed: Context, monkeypatch: pytest.MonkeyPatch
) -> None:
    def add(context: Context, a: argparse.Namespace) -> int:
        context.console.ask("Domain")
        return 0

    monkeypatch.setattr(commands, "cmd_add", add)
    app, screen = make(installed, keys=[*go_to("series"), " ", "ENTER"])
    original = screen.key

    def interrupted(timeout_ms: int) -> Optional[str]:
        if not screen.keys:
            raise KeyboardInterrupt
        return original(timeout_ms)

    screen.key = interrupted  # type: ignore[method-assign]
    with pytest.raises(KeyboardInterrupt):  # Ctrl+C while the question is open
        app.packages()
    app.finish()  # gives the question up, then waits for the thread
    assert app.job is not None and app.job.done and not app.job.ok


def test_the_progress_screen_has_nothing_a_plain_terminal_cannot_show(
    installed: Context, docker: StubDocker, monkeypatch: pytest.MonkeyPatch
) -> None:
    docker.output = {"pull": [" Image a Pulling", " Image a Pulled"]}

    def add(context: Context, a: argparse.Namespace) -> int:
        context.docker.compose("pull", "a")
        context.console.ok("Eingerichtet.")
        context.console.ask("Frage")
        return 0

    monkeypatch.setattr(commands, "cmd_add", add)
    app, screen = make(installed, keys=[*go_to("series"), " ", "ENTER", "x", "ENTER", "ENTER"])
    screen.symbols = tui.PLAIN  # type: ignore[misc]
    app.sym = tui.PLAIN
    seen = frames(screen)
    app.packages()
    allowed = {chr(code) for code in tui._ASCII}  # what the real screen spells out: ä, …
    for frame in seen:
        odd = {c for c in frame if ord(c) > 127 and c not in allowed}
        assert not odd, odd
    assert any("+ Images laden" in frame and "####" in frame for frame in seen)


def test_a_second_change_waits_for_the_first(
    installed: Context, docker: StubDocker, monkeypatch: pytest.MonkeyPatch
) -> None:
    done = Commands(monkeypatch)
    app, _ = make(installed)
    gate = threading.Event()
    app.run_job("Starte alles", lambda: "ok" if gate.wait(5) else "zu spät")
    app.change_packages(["series"], [])
    assert done.added == [] and app.message[0] == "Es läuft noch: Starte alles"
    gate.set()
    finish(app)


# --- starting it --------------------------------------------------------------------


def test_without_a_terminal_the_screen_says_what_to_use_instead(
    installed: Context, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    assert main(["--home", str(installed.home.path), "tui"]) == 1
    assert "arr status" in capsys.readouterr().err


def test_the_screen_needs_an_installation(home: Home, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["--home", str(home.path), "tui"]) == 1
    assert "arr install" in capsys.readouterr().err


def test_arr_without_a_command_opens_the_screen_on_a_terminal_with_an_installation(
    installed: Context, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    opened: List[Dict[str, Any]] = []
    monkeypatch.setattr(tui, "cmd_tui", lambda ctx, a: opened.append({"home": ctx.home.path}) or 0)
    monkeypatch.setattr("sys.stdin.isatty", lambda: True, raising=False)
    monkeypatch.setattr("sys.stdout.isatty", lambda: True, raising=False)
    # the parser keeps its own reference to the function: build it fresh through main()
    assert main(["--home", str(installed.home.path)]) == 0
    assert opened == [{"home": installed.home.path}]
    # without an installation (or a terminal) it is the help, as before
    other = installed.home.path.parent / "nothing"
    assert main(["--home", str(other)]) == 0
    assert "Befehl" in capsys.readouterr().out


def test_the_package_name_of_the_4k_services() -> None:
    from arrcli.catalog import PACKAGES, SERVICES

    assert PACKAGES["movies4k"].services == ("radarr4k",)
    assert PACKAGES["series4k"].services == ("sonarr4k",)
    assert SERVICES["radarr4k"].image == SERVICES["radarr"].image


def test_a_terminal_that_is_not_utf8_gets_plain_letters() -> None:
    assert tui.asciify("läuft nicht gesund \u2013 Größe …") == "laeuft nicht gesund - Groesse ..."
    assert tui.asciify("↑↓ ● ○ „Ja“") == '^v * o "Ja"'
    assert tui.asciify("日本") == "??"


# --- the VPN ------------------------------------------------------------------------------------

VPN_ENV = {
    "PUID": "1000", "PGID": "1000", "TZ": "UTC", "MEDIA_ROOT": "/m", "ARR_SUBNET": "172.29.60.0/24",
    "VPN_SERVICE_PROVIDER": "protonvpn", "WIREGUARD_PRIVATE_KEY": "not-a-real-key",
}  # fmt: skip


@pytest.fixture
def with_vpn(home: Home, docker: StubDocker) -> Context:
    home.save_state(State(packages=["audiobooks", "movies", "audioarr", "vpn"]))
    home.save_env(dict(VPN_ENV))
    docker.ps = PS + "gluetun|running|Up 1 hour (healthy)\nqbittorrent|running|Up 1 hour\n"
    return Context(home, Console(assume_yes=True), docker)  # type: ignore[arg-type]


def row_of(screen: FakeScreen, title: str) -> str:
    return next(line for line in screen.text().splitlines() if f" {title} " in f" {line} ")


def test_the_list_marks_who_is_in_the_vpn(with_vpn: Context) -> None:
    app, screen = make(with_vpn)
    app.draw()
    assert "VPN" in screen.line(2)
    assert " ja " in row_of(screen, "qBittorrent") + " "
    assert " nein " in row_of(screen, "Radarr") + " "
    # gluetun itself and what cannot go through it get no mark
    assert "ja" not in row_of(screen, "gluetun") and "nein" not in row_of(screen, "gluetun")


def test_without_a_vpn_there_is_no_column_for_it(installed: Context) -> None:
    app, screen = make(installed)
    app.draw()
    assert "VPN" not in screen.line(2)
    assert " ja " not in screen.text() and " nein " not in screen.text()


def test_the_selected_service_says_it_runs_in_the_vpn(with_vpn: Context) -> None:
    app, screen = make(with_vpn)
    app.selected = "qbittorrent"
    app.draw()
    assert "(läuft im VPN)" in screen.text()
    app.selected = "radarr"
    app.draw()
    assert "(läuft im VPN)" not in screen.text()


def test_the_vpn_column_gives_way_before_the_numbers_do(with_vpn: Context) -> None:
    app, screen = make(with_vpn, width=tui.MIN_WIDTH, height=tui.MIN_HEIGHT + 8)
    app.selected = "radarr"
    app.draw()
    radarr = row_of(screen, "Radarr")
    assert radarr.rstrip().endswith("1,2 GB") and "12 %" in radarr
    assert all(len(screen.line(y)) <= tui.MIN_WIDTH for y in range(screen.height))
    wide, screen = make(with_vpn, width=110)
    wide.draw()
    assert "VPN" in screen.line(2) and "http://" in row_of(screen, "Radarr")


def test_v_puts_the_selected_service_into_the_vpn(with_vpn: Context, docker: StubDocker) -> None:
    app, screen = make(with_vpn)
    app.selected = "radarr"
    screen.keys = ["ENTER"]  # the first item: Radarr ins VPN nehmen
    app.handle("v")
    finish(app)
    assert app.message[0] == "Radarr läuft jetzt im VPN." and app.message[1] == "ok"
    # everything in the tunnel and gluetun stop first, so the port can move; all captured
    assert docker.compose_calls[0][0][0] == "stop" and docker.compose_calls[0][1] is True
    assert {"radarr", "qbittorrent", "gluetun"} <= set(docker.compose_calls[0][0])
    assert docker.compose_calls[-1] == (("up", "-d"), True)
    assert with_vpn.home.load_state().vpn_services[-1] == "radarr"
    assert app.tunnel["radarr"] == "yes"  # the list was read again
    assert "radarr" in (with_vpn.home.path / "compose.yaml").read_text()
    app.draw()
    assert " ja " in row_of(screen, "Radarr") + " "


def test_the_service_menu_takes_a_service_out_of_the_vpn(
    with_vpn: Context, docker: StubDocker
) -> None:
    app, screen = make(with_vpn)
    app.selected = "qbittorrent"  # running: Neu starten, Stoppen, Logs ansehen, Aus dem VPN nehmen
    screen.keys = ["4", "ENTER"]  # and "Ohne VPN weiter?" starts at "Nein"
    app.menu_service()
    assert "deiner eigenen IP-Adresse" in screen.text()
    assert app.job is None and docker.compose_calls == []
    screen.keys = ["4", "2"]
    app.menu_service()
    finish(app)
    assert app.message[0] == "qBittorrent läuft nicht mehr im VPN."
    assert "qbittorrent" not in with_vpn.home.load_state().tunnelled()
    assert app.tunnel["qbittorrent"] == "no"
    text = (with_vpn.home.path / "compose.yaml").read_text()
    assert '"8081:8081"' in text.split("\n  qbittorrent:\n")[1]  # publishes its own port again


def test_the_service_menu_offers_the_vpn_only_where_it_makes_sense(
    with_vpn: Context, installed: Context
) -> None:
    app, screen = make(with_vpn)
    app.selected = "gluetun"  # the VPN itself cannot go through the VPN
    app.draw()
    screen.keys = ["ESC"]
    app.menu_service()
    assert "VPN nehmen" not in screen.text()
    app, screen = make(installed)  # no VPN installed: no item
    app.selected = "radarr"
    screen.keys = ["ESC"]
    app.menu_service()
    assert "VPN nehmen" not in screen.text()


def test_the_vpn_menu_can_send_everything_through_it_after_asking(
    with_vpn: Context, docker: StubDocker
) -> None:
    app, screen = make(with_vpn)
    app.selected = "radarr"
    screen.keys = ["2", "1"]  # Alles ins VPN, then "Nein"
    app.handle("v")
    assert app.job is None and docker.compose_calls == []
    assert with_vpn.home.load_state().vpn_all is False
    screen.keys = ["2", "2"]  # Alles ins VPN, then "Ja"
    app.handle("v")
    finish(app)
    assert with_vpn.home.load_state().vpn_all is True
    assert app.message[0].startswith("Alles, was es kann, läuft jetzt im VPN")
    assert app.tunnel["jellyfin"] == "yes" and app.tunnel["audioarr"] == "yes"
    assert "gluetun" not in app.tunnel and "caddy" not in app.tunnel


def test_the_vpn_menu_can_go_back_to_the_downloaders(with_vpn: Context, docker: StubDocker) -> None:
    state = with_vpn.home.load_state()
    state.set_tunnel([], everything=True)
    with_vpn.home.save_state(state)
    app, screen = make(with_vpn)
    app.selected = "gluetun"  # no "one" item for the VPN itself: all, downloaders
    screen.keys = ["2", "2"]
    app.handle("v")
    finish(app)
    state = with_vpn.home.load_state()
    assert state.vpn_all is False and state.tunnelled() == ["qbittorrent", "prowlarr"]
    assert app.tunnel["radarr"] == "no" and app.tunnel["qbittorrent"] == "yes"


def test_a_vpn_without_its_login_says_what_is_missing_and_changes_nothing(
    with_vpn: Context, docker: StubDocker
) -> None:
    env = with_vpn.home.env()
    del env["WIREGUARD_PRIVATE_KEY"]
    with_vpn.home.save_env(env)
    app, screen = make(with_vpn)
    app.selected = "radarr"
    screen.keys = ["ENTER"]
    app.handle("v")
    finish(app)
    assert app.message[1] == "bad" and "WIREGUARD_PRIVATE_KEY" in app.message[0]
    assert docker.compose_calls == []
    assert "radarr" not in with_vpn.home.load_state().vpn_services


def test_v_without_a_vpn_offers_to_set_it_up(
    installed: Context, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, screen = make(installed)
    screen.keys = ["ESC"]
    app.handle("v")
    assert app.job is None
    asked: List[Any] = []
    monkeypatch.setattr(app, "change_packages", lambda add, remove: asked.append((add, remove)))
    screen.keys = ["ENTER"]
    app.handle("v")
    assert asked == [(["vpn"], [])]


def test_the_vpn_key_is_in_the_hints(with_vpn: Context) -> None:
    app, screen = make(with_vpn)
    app.draw()
    assert "v VPN" in screen.text()


# --- the links between the services and the addresses to type by hand ---------------------------

LINES = [
    ("Verbindungen", "bold"),
    ("✓ qBittorrent → Radarr  (Download-Client)", "ok"),
    ("! Radarr → Prowlarr  (Anwendung)", "wait"),
    (
        "    Prowlarr: config.xml nicht lesbar: gibt es noch nicht (der Dienst lief noch nie?)",
        "dim",
    ),
    ("", "normal"),
    ("Adressen für das Eintragen von Hand", "bold"),
    ("qBittorrent    gluetun:8081  (im VPN)", "normal"),
    ("                vom Server: http://192.0.2.5:8081", "dim"),
]


@pytest.fixture
def looked(monkeypatch: pytest.MonkeyPatch) -> List[Any]:
    """The screen reads the links (here: ``LINES``) and waits for it, so a test sees the result."""
    asked: List[Any] = []

    def fake(ctx: Context, marks: Dict[str, str]) -> List[Tuple[str, str]]:
        asked.append(marks)
        return LINES

    monkeypatch.setattr(commands, "connection_screen", fake)
    original = tui.App.look_at_connections

    def joined(self: tui.App) -> tui.ViewJob:
        job = original(self)
        job.thread.join(5)
        return job

    monkeypatch.setattr(tui.App, "look_at_connections", joined)
    return asked


def test_c_shows_the_links_and_the_addresses(installed: Context, looked: List[Any]) -> None:
    app, screen = make(installed, ["q"])
    assert app.handle("c")
    text = screen.text()
    assert "Verbindungen zwischen den Diensten" in text
    assert "✓ qBittorrent → Radarr" in text and "! Radarr → Prowlarr" in text
    assert "gluetun:8081  (im VPN)" in text and "vom Server: http://192.0.2.5:8081" in text
    line = next(y for y in range(screen.height) if "qBittorrent → Radarr" in screen.line(y))
    assert screen.style_of(line, 2) == "ok"
    line = next(y for y in range(screen.height) if "Radarr → Prowlarr" in screen.line(y))
    assert screen.style_of(line, 2) == "wait"
    assert looked[0]["done"] == "✓" and looked[0]["blocked"] == "!"


def test_the_connections_key_is_in_the_hints(installed: Context) -> None:
    app, screen = make(installed)
    app.draw()
    assert "c Verbindungen" in screen.text()


def test_the_screen_stays_alive_while_the_services_are_asked(
    installed: Context, monkeypatch: pytest.MonkeyPatch
) -> None:
    gate = threading.Event()
    monkeypatch.setattr(
        commands, "connection_screen", lambda ctx, marks: gate.wait(5) and LINES
    )  # waits until the test lets go
    seen: List[str] = []

    class Peek(FakeScreen):
        def key(self, timeout_ms: int) -> Optional[str]:
            if not seen:
                seen.append(self.text())
                gate.set()
                return None  # nothing pressed, the loop goes round again
            if "Adressen für das Eintragen" not in self.text():
                self.job_wait()
                return None
            return "q"

        def job_wait(self) -> None:
            time.sleep(0.05)

    screen = Peek()
    mon = monitor.Monitor(installed.docker)
    mon.poll_once()
    app = tui.App(installed, screen, mon, shell_ctx=installed, host_ip="192.0.2.5")
    app.handle("c")
    assert "Frage die Dienste" in seen[0] and "gluetun:8081" not in seen[0]
    assert "gluetun:8081  (im VPN)" in screen.text()


def test_r_asks_again_and_enter_runs_arr_connect_outside_the_screen(
    installed: Context, looked: List[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    ran: List[argparse.Namespace] = []
    monkeypatch.setattr("builtins.input", lambda prompt="": "")
    monkeypatch.setattr(commands, "cmd_connect", lambda ctx, a: ran.append(a) or 0)
    app, screen = make(installed, ["r", "ENTER", "q"])
    app.handle("c")
    assert len(looked) == 3  # at the start, after r, after the connecting
    assert screen.outside_runs == 1 and len(ran) == 1
    assert ran[0].services == [] and ran[0].into == [] and ran[0].list is False


def test_long_lines_are_broken_and_the_text_scrolls(
    installed: Context, monkeypatch: pytest.MonkeyPatch
) -> None:
    many = [("Adresse " + "x" * 90, "normal")] + [(f"Zeile {n}", "normal") for n in range(40)]
    monkeypatch.setattr(commands, "connection_screen", lambda ctx, marks: many)
    original = tui.App.look_at_connections

    def joined(self: tui.App) -> tui.ViewJob:
        job = original(self)
        job.thread.join(5)
        return job

    monkeypatch.setattr(tui.App, "look_at_connections", joined)
    app, screen = make(installed, ["END"], width=52, height=12)
    screen.keys += ["q"]
    app.handle("c")
    assert all(len(screen.line(y)) <= 52 for y in range(screen.height))
    assert "Zeile 39" in screen.text() and "Zeile 0" not in screen.text()  # scrolled to the end
    assert " von " in screen.text()  # where in the text


def test_wrapped_lines_keep_their_indent() -> None:
    out = tui.wrap_lines([("    " + "wort " * 20, "dim"), ("kurz", "ok")], 30)
    assert all(len(text) <= 30 for text, _ in out)
    assert out[0][0].startswith("    wort") and out[1][0].startswith("      wort")
    assert out[-1] == ("kurz", "ok")


def test_the_marks_are_plain_letters_on_a_terminal_without_utf8() -> None:
    assert all(ord(c) < 128 for mark in tui.PLAIN.marks().values() for c in mark)
    from arrcli.connect import overview

    assert overview.legend(tui.PLAIN.marks()).isascii()
    assert tui.UNICODE.marks()["manual"] == "✎" and tui.UNICODE.marks()["todo"] == "·"


def test_the_real_screen_shows_addresses_and_what_is_not_ready_yet(with_vpn: Context) -> None:
    """Nothing runs here: the links are open (`!`), the addresses are known all the same."""
    lines = commands.connection_screen(with_vpn, tui.UNICODE.marks())
    text = "\n".join(t for t, _ in lines)
    assert lines[0][0].startswith("✓ eingetragen") and "✎ von Hand" in lines[0][0]  # the legend
    assert "! qBittorrent → Radarr" in text and "gibt es noch nicht" in text
    assert re.search(r"qBittorrent +gluetun:8081  \(im VPN\)", text)
    assert re.search(r"Radarr +radarr:7878", text)
    assert "Ziele für Pangolin" not in text  # Newt is not installed
    assert {style for _t, style in lines} <= set(tui.STYLES)
    assert not with_vpn.home.secrets_file.exists()  # looking writes nothing


def test_the_screen_lists_what_newt_may_reach(home: Home, docker: StubDocker) -> None:
    home.save_state(State(packages=["audiobooks", "movies", "newt"], newt_services=["radarr"]))
    home.save_env(
        {
            "PUID": "1", "PGID": "1", "TZ": "UTC", "MEDIA_ROOT": "/m",
            "PANGOLIN_ENDPOINT": "https://pangolin.example.org", "NEWT_ID": "i", "NEWT_SECRET": "s",
        }
    )  # fmt: skip
    ctx = Context(home, Console(assume_yes=True), docker)  # type: ignore[arg-type]
    text = "\n".join(t for t, _ in commands.connection_screen(ctx, tui.UNICODE.marks()))
    assert "Ziele für Pangolin (Newt)" in text and "radarr:7878" in text
    state = home.load_state()
    state.newt_services = []
    home.save_state(state)
    text = "\n".join(t for t, _ in commands.connection_screen(ctx, tui.UNICODE.marks()))
    assert "Newt darf noch keinen Dienst erreichen" in text


def test_starting_a_service_that_lacks_its_settings_says_what_is_missing(
    home: Home, docker: StubDocker
) -> None:
    home.save_state(State(packages=["audiobooks", "newt"]))
    home.save_env({"PUID": "1", "PGID": "1", "TZ": "UTC", "MEDIA_ROOT": "/m"})
    ctx = Context(home, Console(assume_yes=True), docker)  # type: ignore[arg-type]
    app, _ = make(ctx)
    app.selected = "newt"
    app.handle("s")
    finish(app)
    assert app.message[1] == "bad" and "PANGOLIN_ENDPOINT" in app.message[0]
    assert docker.compose_calls == []


# --- domain and proxy (key d) -------------------------------------------------------------------


def test_d_shows_the_proxy_and_hands_over_to_arr_proxy(
    installed: Context, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = installed.home.load_state()
    state.proxy_external = True
    installed.home.save_state(state)
    installed.home.save_env({**installed.home.env(), "ARR_PROXY_IP": "192.168.1.5"})
    actions: List[str] = []
    monkeypatch.setattr(tui.proxycli, "cmd_proxy", lambda ctx, a: actions.append(a.action) or 0)
    monkeypatch.setattr("builtins.input", lambda prompt="": "")
    app, screen = make(installed, ["DOWN", "ENTER"])
    app.draw()
    assert "d Domain und Proxy" in screen.text()
    app.handle("d")
    assert "Proxy: ein eigener Proxy, 192.168.1.5" in screen.text()
    assert actions == ["setup"] and screen.outside_runs == 1


# --- backup, move, restore (key b) ---------------------------------------------------------------


def test_b_packs_and_brings_back(installed: Context, monkeypatch: pytest.MonkeyPatch) -> None:
    done: List[str] = []

    def backup(ctx: Context, a) -> int:
        done.append(f"backup {a.destination} move={a.move} hot={a.hot}")
        return 0

    def restore(ctx: Context, a) -> int:
        done.append(f"restore {a.file} dry={a.dry_run} home={a.home} nas={a.nas}")
        return 0

    monkeypatch.setattr(tui.backupcli, "cmd_backup", backup)
    monkeypatch.setattr(tui.backupcli, "cmd_restore", restore)
    monkeypatch.setattr("builtins.input", lambda prompt="": "")
    app, screen = make(installed, ["ENTER", "2", "3", "ESC"])
    app.draw()
    assert "b Sichern" in screen.text()
    for _ in range(4):
        app.handle("b")
    assert done == [
        "backup None move=False hot=False",
        "backup None move=True hot=False",
        "restore None dry=False home=None nas=None",
    ]
    assert screen.outside_runs == 3


# --- two servers (key z) --------------------------------------------------------------------------


def test_z_for_two_servers(installed: Context, monkeypatch: pytest.MonkeyPatch) -> None:
    actions: List[str] = []
    monkeypatch.setattr(tui.paircli, "cmd_pair", lambda ctx, a: actions.append(a.action))
    monkeypatch.setattr("builtins.input", lambda *a: "")
    app, screen = make(installed, ["ENTER", "ESC", "2", "2", "ESC"])
    app.handle("z")  # one server so far
    assert actions == ["setup"] and "übernimmt der andere" in screen.text()

    status: Dict[str, Any] = {
        "name": "nas1", "role": "active", "phase": "running", "trouble": "", "holder": "",
        "copy": {}, "peer": {"name": "nas2", "age": 4, "fresh": True},
    }  # fmt: skip
    monkeypatch.setattr(tui.pair, "load_status", lambda: status)
    (installed.home.path / tui.gate.FOLDER).mkdir()
    app.draw()
    assert "z Zwei Server" in screen.text()
    assert screen.line(1) == " Zwei Server: hier aktiv, nas2 bereit, noch keine Kopie"
    app.handle("z")
    assert "Die Dienste dem anderen Server geben" in screen.text()
    app.handle("z")
    status.update(role="standby", holder="nas2")
    app.handle("z")
    assert "Die Dienste hierher holen" in screen.text()
    assert actions == ["setup", "switch", "switch"] and screen.outside_runs == 3
    status.clear()
    app.draw()
    assert "der Wächter läuft nicht" in screen.line(1) and screen.styles[1][5] == "bad"
    app.handle("z")


# --- the NAS (key n) ----------------------------------------------------------------------------


def nas_calls(monkeypatch: pytest.MonkeyPatch, code: int = 0, mounted: bool = True) -> List[str]:
    """``arr nas`` replaced: which actions the screen runs. ``input`` answers the "Enter" after."""
    actions: List[str] = []

    def fake(ctx: Context, a) -> int:
        actions.append(a.action)
        return code

    monkeypatch.setattr(tui.nascli, "cmd_nas", fake)
    monkeypatch.setattr(tui.nas, "is_mounted", lambda system, mount: mounted)
    monkeypatch.setattr("builtins.input", lambda *a: "")
    return actions


def share(ctx: Context, protocol: str = "nfs") -> None:
    state = ctx.home.load_state()
    state.nas = {"protocol": protocol, "source": "nas:/media", "mount": "/srv/media"}
    ctx.home.save_state(state)


def test_n_without_a_nas_offers_the_assistant(
    installed: Context, monkeypatch: pytest.MonkeyPatch
) -> None:
    actions = nas_calls(monkeypatch)
    app, screen = make(installed, ["ENTER"])
    app.handle("n")
    assert actions == ["setup"] and screen.outside_runs == 1


def test_n_shows_the_state_and_checks_the_share(
    installed: Context, monkeypatch: pytest.MonkeyPatch
) -> None:
    share(installed)
    actions = nas_calls(monkeypatch)
    app, screen = make(installed, ["ENTER"])
    app.handle("n")
    assert actions == ["status", "check"] and screen.outside_runs == 1


def test_n_does_not_check_a_share_that_is_missing_and_offers_to_mount_it(
    installed: Context, monkeypatch: pytest.MonkeyPatch
) -> None:
    share(installed)
    actions = nas_calls(monkeypatch, code=1, mounted=False)
    app, _screen = make(installed, ["ENTER", "2"])
    app.handle("n")
    app.handle("n")
    assert actions == ["status", "mount"]


def test_n_cannot_mount_what_the_host_mounts(
    installed: Context, monkeypatch: pytest.MonkeyPatch
) -> None:
    share(installed, "extern")
    actions = nas_calls(monkeypatch, mounted=False)
    app, _screen = make(installed, ["2"])
    app.handle("n")
    assert actions == ["setup"]


def test_n_can_be_left_without_doing_anything(
    installed: Context, monkeypatch: pytest.MonkeyPatch
) -> None:
    actions = nas_calls(monkeypatch)
    app, screen = make(installed, ["ESC"])
    app.handle("n")
    assert actions == [] and screen.outside_runs == 0


# --- the graphics card (key t) ------------------------------------------------------------------


def test_t_switches_the_graphics_card_on_and_off(
    installed: Context, monkeypatch: pytest.MonkeyPatch
) -> None:
    actions: List[str] = []
    monkeypatch.setattr(tui.gpucli, "cmd_gpu", lambda ctx, a: actions.append(a.action))
    monkeypatch.setattr("builtins.input", lambda *a: "")
    app, screen = make(installed, ["2", "2", "ESC"])
    app.draw()
    assert "t Grafikkarte" in screen.text()
    app.handle("t")
    state = installed.home.load_state()
    state.gpu = "intel"
    installed.home.save_state(state)
    app.handle("t")
    app.handle("t")
    assert actions == ["on", "off"] and screen.outside_runs == 2
