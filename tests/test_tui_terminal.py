"""The screen on a real (pseudo) terminal, with a stand-in for docker: the only test that runs
the curses calls themselves. The rest of the screen is tested on a grid of characters
(test_tui.py)."""

from __future__ import annotations

import os
import select
import subprocess
import sys
import time
from pathlib import Path

import pytest

from arrcli.config import Home, State

pty = pytest.importorskip("pty")
termios = pytest.importorskip("termios")
fcntl = pytest.importorskip("fcntl")
curses = pytest.importorskip("curses")

FAKE_DOCKER = """\
#!/bin/sh
# What the screen asks docker for, answered with a few made-up containers.
case "$1" in
  compose)
    [ "$2" = version ] && echo "Docker Compose version v2.40.0"
    echo "$@" >> "$FAKE_LOG"
    case " $* " in
      *" pull "*)
        echo " Image lscr.io/linuxserver/sonarr:latest Pulling"
        echo " Image lscr.io/linuxserver/sonarr:latest Pulled" ;;
      *" up "*) echo " Container sonarr Started" ;;
    esac
    exit 0 ;;
  info) exit 0 ;;
  ps)
    printf 'audiobookshelf|exited|Exited (0) 1 hour ago\\n'
    printf 'radarr|running|Up 1 hour (healthy)\\n'
    exit 0 ;;
  stats)
    printf 'radarr|1.50%%|123.0MiB / 15.6GiB\\n'
    exit 0 ;;
  logs) echo "log line"; exit 0 ;;
esac
exit 0
"""


def read_until(master: int, needle: bytes, seen: bytearray, seconds: float = 15.0) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if needle in seen:
            return True
        ready, _, _ = select.select([master], [], [], 0.2)
        if ready:
            try:
                chunk = os.read(master, 65536)
            except OSError:
                return needle in seen
            if not chunk:
                return needle in seen
            seen.extend(chunk)
    return needle in seen


def wait_for_file(path: Path, text: str, seconds: float = 10.0) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if path.exists() and text in path.read_text(encoding="utf-8"):
            return True
        time.sleep(0.1)
    return False


class Session:
    """The screen running in a pseudo terminal against the made-up docker."""

    def __init__(self, tmp_path: Path) -> None:
        try:
            curses.setupterm("xterm")
        except curses.error:
            pytest.skip("no terminfo entry for xterm here")
        try:
            self.master, slave = pty.openpty()
        except OSError:
            pytest.skip("no pseudo terminals here")
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()
        docker = bin_dir / "docker"
        docker.write_text(FAKE_DOCKER, encoding="utf-8")
        docker.chmod(0o755)
        self.log = tmp_path / "docker.log"
        self.home = Home(tmp_path / "arr")
        self.home.save_state(State(packages=["audiobooks", "movies"]))
        self.home.save_env(
            {"PUID": "1000", "PGID": "1000", "TZ": "UTC", "MEDIA_ROOT": str(tmp_path)}
        )
        fcntl.ioctl(slave, termios.TIOCSWINSZ, b"\x1e\x00\x64\x00\x00\x00\x00\x00")  # 30 x 100
        env = {
            **os.environ,
            "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
            "PYTHONPATH": str(Path(__file__).resolve().parent.parent / "src"),
            "TERM": "xterm",
            "LC_ALL": "C.UTF-8",
            "FAKE_LOG": str(self.log),
            "ARR_HOME_FILE": str(tmp_path / "pointer"),
        }
        env.pop("NO_COLOR", None)
        self.seen = bytearray()
        self.process = subprocess.Popen(
            [sys.executable, "-m", "arrcli", "--home", str(self.home.path), "tui"],
            stdin=slave, stdout=slave, stderr=slave, env=env, start_new_session=True,
            close_fds=True,
        )  # fmt: skip
        os.close(slave)

    def wait_for(self, needle: bytes) -> bool:
        return read_until(self.master, needle, self.seen)

    def send(self, keys: bytes) -> None:
        os.write(self.master, keys)

    def output(self) -> str:
        return self.seen.decode("utf-8", "replace")

    def close(self) -> None:
        if self.process.poll() is None:
            self.process.kill()
            self.process.wait()
        os.close(self.master)


def test_the_screen_runs_on_a_terminal_and_stops_a_container(tmp_path: Path) -> None:
    session = Session(tmp_path)
    try:
        assert session.wait_for(b"Diensten laufen"), session.output()
        assert session.wait_for(b"123 MB"), "the RAM of Radarr never showed up"
        session.send(b"s")  # the first row is Audiobookshelf, which is stopped
        assert wait_for_file(session.log, "up -d audiobookshelf"), (
            session.log.read_text() if session.log.exists() else ""
        )
        session.send(b"q")
        assert session.process.wait(timeout=10) == 0, session.output()
    finally:
        session.close()


def test_a_package_is_ticked_with_the_space_bar_and_added_without_leaving_the_screen(
    tmp_path: Path,
) -> None:
    from arrcli.catalog import PACKAGES

    session = Session(tmp_path)
    try:
        assert session.wait_for(b"Diensten laufen"), session.output()
        session.send(b"p")
        assert session.wait_for(b"Leertaste"), session.output()
        session.send(b"j" * list(PACKAGES).index("series"))  # down to "Serien"
        session.send(b" ")  # tick it; nothing runs yet
        assert session.wait_for(b"kommt dazu"), session.output()
        time.sleep(0.5)
        assert not session.log.exists() or "pull" not in session.log.read_text()
        session.send(b"\r")  # Enter applies it
        assert wait_for_file(session.log, "up -d"), session.output()
        assert "pull sonarr" in session.log.read_text()
        assert session.wait_for(b"Pakete angepasst"), session.output()
        session.send(b"\r")  # back to the list; the new service is there
        assert session.wait_for(b"Sonarr"), session.output()
        session.send(b"q")
        assert session.process.wait(timeout=10) == 0, session.output()
    finally:
        session.close()
    assert "sonarr" in (tmp_path / "arr" / "compose.yaml").read_text(encoding="utf-8")
