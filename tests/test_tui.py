from __future__ import annotations

import argparse
import threading
from typing import Any, Callable, Dict, List, Optional, Tuple

import pytest

from arrcli import commands, monitor, tui
from arrcli.cli import main
from arrcli.config import Home, State
from arrcli.context import Context
from arrcli.ui import Console, UserError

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

    def ps_text(self) -> str:
        return self.ps

    def stats_text(self) -> str:
        return self.stats

    def compose(self, *args: str, capture: bool = False, check: bool = True) -> str:
        if self.gate is not None:
            assert self.gate.wait(5), "the test never opened the gate"
        self.compose_calls.append((args, capture))
        if self.compose_error:
            raise UserError(self.compose_error)
        return ""

    def logs(self, container: str, tail: int = 400) -> str:
        return self.log_text


@pytest.fixture
def docker() -> StubDocker:
    return StubDocker()


@pytest.fixture(autouse=True)
def sixteen_gigabytes(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(monitor, "host_memory", lambda: 16 * 1024**3)


@pytest.fixture
def installed(home: Home, docker: StubDocker) -> Context:
    home.save_state(State(packages=["audiobooks", "audioarr", "movies", "movies4k"]))
    home.save_env({"PUID": "1000", "PGID": "1000", "TZ": "UTC", "MEDIA_ROOT": "/m"})
    return Context(home, Console(assume_yes=True), docker)  # type: ignore[arg-type]


def make(ctx: Context, keys: Optional[List[str]] = None, **size: int) -> Tuple[tui.App, FakeScreen]:
    screen = FakeScreen(keys, **size)
    mon = monitor.Monitor(ctx.docker)
    mon.poll_once()
    app = tui.App(ctx, screen, mon, shell_ctx=ctx, host_ip="192.0.2.5")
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
    assert app.handle("RESIZE") and app.handle("z") and app.handle("")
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
    app, screen = make(installed, height=12)  # room for five rows of eight
    app.draw()
    assert "▼ 3 weitere" in screen.text() and "qBittorrent" not in screen.text()
    app.handle("END")
    app.draw()
    assert "qBittorrent" in screen.text() and "weitere" not in screen.text()
    assert (
        screen.style_of(next(y for y in range(12) if "qBittorrent" in screen.line(y)), 5) == "sel"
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


# --- packages: the second Radarr and Sonarr for 4K -----------------------------------


def packages_keys_to(name: str) -> List[str]:
    from arrcli.catalog import PACKAGES

    return ["DOWN"] * list(PACKAGES).index(name) + ["ENTER"]


def test_a_package_that_needs_another_says_so_and_runs_nothing(
    installed: Context, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: List[Any] = []
    monkeypatch.setattr(commands, "cmd_add", lambda ctx, a: seen.append(a.names) or 0)
    # series4k needs series, which is not installed
    app, screen = make(installed, keys=[*packages_keys_to("series4k"), "q"])
    app.packages()
    assert seen == [] and screen.outside_runs == 0
    assert app.message[0] == "„Serien in 4K“ braucht Serien." and app.message[1] == "bad"


def test_the_4k_package_of_installed_media_is_offered_and_added(
    home: Home, docker: StubDocker, monkeypatch: pytest.MonkeyPatch
) -> None:
    home.save_state(State(packages=["audiobooks", "movies", "series"]))
    home.save_env({"PUID": "1", "PGID": "1", "TZ": "UTC", "MEDIA_ROOT": "/m"})
    ctx = Context(home, Console(assume_yes=True), docker)  # type: ignore[arg-type]
    seen: List[Any] = []

    def add(context: Context, a: argparse.Namespace) -> int:
        seen.append(a.names)
        state = context.home.load_state()
        state.packages.append(a.names[0])
        context.home.save_state(state)
        docker.ps += "radarr4k|running|Up 2 seconds\n"
        return 0

    monkeypatch.setattr(commands, "cmd_add", add)
    monkeypatch.setattr("builtins.input", lambda prompt="": "")
    app, screen = make(ctx, keys=packages_keys_to("movies4k"))
    app.packages()
    assert seen == [["movies4k"]] and screen.outside_runs == 1
    assert "radarr4k" in app.names and app.selected == "radarr4k"  # the new one is selected


def test_an_installed_package_is_removed_with_arr_remove(
    installed: Context, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: List[Any] = []
    monkeypatch.setattr(commands, "cmd_remove", lambda ctx, a: seen.append(a.names) or 0)
    monkeypatch.setattr("builtins.input", lambda prompt="": "")
    app, _ = make(installed, keys=packages_keys_to("movies4k"))
    app.packages()
    assert seen == [["movies4k"]]


def test_the_package_list_marks_installed_ones_and_what_is_missing(installed: Context) -> None:
    app, screen = make(installed, keys=["q"])
    seen: List[str] = []
    original = screen.refresh
    screen.refresh = lambda: (seen.append(screen.text()), original())[1]  # type: ignore[method-assign]
    app.packages()
    text = seen[-1]
    assert "[x] Filme in 4K" in text and "Radarr 4K" in text
    assert "[ ] Serien in 4K" in text and "(braucht Serien)" in text


def test_errors_of_add_are_shown_in_the_plain_terminal_and_wait_for_enter(
    installed: Context, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def add(context: Context, a: argparse.Namespace) -> int:
        raise UserError("Port 80 ist belegt")

    asked: List[str] = []
    monkeypatch.setattr(commands, "cmd_add", add)
    monkeypatch.setattr("builtins.input", lambda prompt="": asked.append(prompt) or "")
    app, _ = make(installed, keys=packages_keys_to("series"))
    app.packages()
    assert "Port 80 ist belegt" in capsys.readouterr().err
    assert asked and "Enter" in asked[0]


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
