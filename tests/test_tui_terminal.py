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
from typing import Optional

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


def test_the_screen_runs_on_a_terminal_and_stops_a_container(tmp_path: Path) -> None:
    try:
        curses.setupterm("xterm")
    except curses.error:
        pytest.skip("no terminfo entry for xterm here")
    try:
        master, slave = pty.openpty()
    except OSError:
        pytest.skip("no pseudo terminals here")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    docker = bin_dir / "docker"
    docker.write_text(FAKE_DOCKER, encoding="utf-8")
    docker.chmod(0o755)
    log = tmp_path / "docker.log"
    home = Home(tmp_path / "arr")
    home.save_state(State(packages=["audiobooks", "movies"]))
    home.save_env({"PUID": "1000", "PGID": "1000", "TZ": "UTC", "MEDIA_ROOT": str(tmp_path)})
    fcntl.ioctl(slave, termios.TIOCSWINSZ, b"\x1e\x00\x64\x00\x00\x00\x00\x00")  # 30 x 100
    env = {
        **os.environ,
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        "PYTHONPATH": str(Path(__file__).resolve().parent.parent / "src"),
        "TERM": "xterm",
        "LC_ALL": "C.UTF-8",
        "FAKE_LOG": str(log),
        "ARR_HOME_FILE": str(tmp_path / "pointer"),
    }
    env.pop("NO_COLOR", None)
    process: Optional[subprocess.Popen] = None
    seen = bytearray()
    try:
        process = subprocess.Popen(
            [sys.executable, "-m", "arrcli", "--home", str(home.path), "tui"],
            stdin=slave, stdout=slave, stderr=slave, env=env, start_new_session=True,
            close_fds=True,
        )  # fmt: skip
        os.close(slave)
        assert read_until(master, b"Diensten laufen", seen), seen.decode("utf-8", "replace")
        assert read_until(master, b"123 MB", seen), "the RAM of Radarr never showed up"
        os.write(master, b"s")  # the first row is Audiobookshelf, which is stopped
        assert wait_for_file(log, "up -d audiobookshelf"), log.read_text() if log.exists() else ""
        os.write(master, b"q")
        assert process.wait(timeout=10) == 0, seen.decode("utf-8", "replace")
    finally:
        if process is not None and process.poll() is None:
            process.kill()
            process.wait()
        os.close(master)
