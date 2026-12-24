"""arr runs as root, and a service in the wrong hands decides what it finds in its files and what
it answers: arr must neither hang nor crash nor pass something on."""

from __future__ import annotations

import os
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Callable, Iterator, List

import pytest

from arrcli import http, safeupdate, systemd, ui
from arrcli.catalog import SERVICES
from arrcli.config import Home
from arrcli.connect import keys
from arrcli.http import Http, HttpError
from arrcli.safeupdate import Stop
from arrcli.ui import Console

from fakes import FakeServer, RouteServer

# --- the terminal --------------------------------------------------------------------------------


def test_nothing_reaches_the_terminal_as_a_command(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    bad = "a\x1b]52;c;ZXZpbA==\x07b\x1b[2Kc\r\x9bd\u202ee"
    c = Console()
    for say in (c.say, c.head, c.ok, c.warn, c.fail, c.dim):
        say(bad)
    asked: List[str] = []
    monkeypatch.setattr("builtins.input", lambda prompt="": asked.append(prompt) or "")
    c = Console(interactive=True)
    c.ask(bad, bad)
    c.confirm(bad)
    seen = capsys.readouterr()
    for text in (seen.out, seen.err, *asked):
        assert not ui.CONTROL.search(text) and "]52;c;ZXZpbA==" in text
    c.say("one\n\ttwo")
    assert capsys.readouterr().out == "one\n\ttwo\n"


# --- answers -------------------------------------------------------------------------------------


@pytest.fixture
def slow(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(http, "LARGEST", 100_000)
    monkeypatch.setattr(http, "LONGEST", 1)


def raw_server(answer: Callable[[Any], None]) -> Iterator[str]:
    """Somebody who does not keep to HTTP."""
    import socket

    with socket.create_server(("127.0.0.1", 0)) as listening:

        def serve() -> None:
            try:
                connection, _ = listening.accept()
                with connection:
                    connection.recv(65536)
                    answer(connection)
            except OSError:
                pass

        threading.Thread(target=serve, daemon=True).start()
        yield f"http://127.0.0.1:{listening.getsockname()[1]}"


HEAD = b"HTTP/1.1 200 OK\r\nConnection: close\r\n\r\n"


def _endless(connection: Any) -> None:
    connection.sendall(HEAD)
    while True:
        connection.sendall(b"x" * 65536)


def _dripping(connection: Any) -> None:
    connection.sendall(HEAD)
    while True:
        connection.sendall(b"x")
        time.sleep(0.05)


def _no_http(connection: Any) -> None:
    connection.sendall(b"hello\r\n\r\n")


def _cut_off(connection: Any) -> None:
    connection.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 100\r\n\r\nshort")


@pytest.mark.parametrize(
    "answer, says",
    [
        (_endless, "größer als"),
        (_dripping, "nicht fertig"),
        (_no_http, "nicht erreichbar"),
        (_cut_off, "nicht erreichbar"),
    ],
    ids=lambda value: getattr(value, "__name__", ""),
)
def test_an_answer_that_is_none(slow: None, answer: Callable[[Any], None], says: str) -> None:
    for url in raw_server(answer):
        with pytest.raises(HttpError, match=says):
            Http(url).get("/")


def test_a_service_cannot_send_arr_somewhere_else() -> None:
    """arr reaches what only listens on the server itself; the service in its container does not."""
    inner_asked: List[str] = []

    def secret(_body: Any) -> Any:
        inner_asked.append("x")
        return 200, {"id": 1}, {}

    with RouteServer({("GET", "/secret"): secret}) as inner:

        class Sending(FakeServer):
            def handle(self, method: str, path: str, headers: Any, body: Any) -> Any:
                if path == "/there":
                    return 200, {"id": 2}, {}
                where = "/there" if path == "/near" else f"{inner.url}/secret"
                return 302, "", {"Location": where}

        with Sending() as server:
            assert Http(server.url).get("/near") == {"id": 2}
            with pytest.raises(HttpError, match="leitet weiter nach") as caught:
                Http(server.url).get("/far")
    assert caught.value.status == 302 and inner_asked == []


def test_a_key_that_cannot_be_sent() -> None:
    with FakeServer() as server, pytest.raises(HttpError):
        Http(server.url, headers={"X-Api-Key": "a\r\nX-More: b"}).get("/")
    with pytest.raises(HttpError):
        Http("http://127.0.0.1:1").get("/with a\nline")


# --- files ---------------------------------------------------------------------------------------

XML = "<Config><ApiKey>{key}</ApiKey><Port>7878</Port><UrlBase>{base}</UrlBase></Config>"


def _folder_of(tmp_path: Path, name: str) -> Path:
    file = tmp_path / name / keys.READERS[name][0]
    file.parent.mkdir(parents=True)
    return file


@pytest.mark.parametrize("name", [n for n in keys.READERS if n != "jellyfin"])
@pytest.mark.parametrize("kind", ["pipe", "link", "zero", "large", "folder"])
def test_a_file_that_is_none(tmp_path: Path, name: str, kind: str) -> None:
    file = _folder_of(tmp_path, name)
    if kind == "pipe":
        os.mkfifo(file)
    elif kind == "link":
        (tmp_path / "other").write_text(XML.format(key="somebody-elses", base=""))
        file.symlink_to(tmp_path / "other")
    elif kind == "zero":
        file.symlink_to("/dev/zero")
    elif kind == "large":
        file.write_bytes(b" " * (keys.LARGEST + 1))
    else:
        file.mkdir()
    found = keys.discover(tmp_path, [name])[name]
    assert not found.ok and found.problem


@pytest.mark.parametrize("key", ["a\nb", "a b", "ä", "x" * 600, "a\x1b[2K"])
def test_a_key_that_is_none(tmp_path: Path, key: str) -> None:
    file = _folder_of(tmp_path, "sabnzbd")
    file.write_text(f"[misc]\napi_key = {key}\n" if "\n" not in key else "")
    assert not keys.discover(tmp_path, ["sabnzbd"])["sabnzbd"].ok
    file = _folder_of(tmp_path, "radarr")
    file.write_text(XML.format(key=key.replace("\x1b", "?\n"), base=""), encoding="utf-8")
    found = keys.discover(tmp_path, ["radarr"])["radarr"]
    assert not found.ok and "ist keiner" in found.problem and key not in found.problem


def test_a_path_prefix_that_is_none(tmp_path: Path) -> None:
    file = _folder_of(tmp_path, "radarr")
    file.write_text(XML.format(key="good-key", base="/x y@evil"), encoding="utf-8")
    found = keys.discover(tmp_path, ["radarr"])["radarr"]
    assert found.ok and found.url_base == ""


def test_a_database_that_never_answers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(keys, "PATIENCE", 0.5)
    file = _folder_of(tmp_path, "jellyfin")
    with sqlite3.connect(file) as db:
        db.execute(
            "CREATE VIEW ApiKeys AS WITH RECURSIVE n(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM n)"
            " SELECT x AS Name, x AS AccessToken, x AS DateCreated FROM n"
        )
    db.close()
    start = time.monotonic()
    found = keys.discover(tmp_path, ["jellyfin"])["jellyfin"]
    assert not found.ok and "nicht lesbar" in found.problem and time.monotonic() - start < 10


# --- the request of an app -----------------------------------------------------------------------


def test_folders_in_one_another_in_the_inbox(tmp_path: Path) -> None:
    """Older versions of Python give up on that many, and the other app would never get its turn."""
    deep = "/".join(["a"] * 1500)
    here = os.getcwd()
    (tmp_path / "request.json").mkdir()
    try:
        os.chdir(tmp_path / "request.json")
        for part in deep.split("/"):
            os.mkdir(part)
            os.chdir(part)
    finally:
        os.chdir(here)
    assert systemd.take(tmp_path, "request.json") == b""
    assert list(tmp_path.iterdir()) == []


def test_github_is_not_asked_without_end(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home, asked = Home(tmp_path), []
    published = ["0.17.0", "0.16.0"]

    def releases(name: str) -> List[str]:
        asked.append(name)
        return list(published)

    monkeypatch.setattr(safeupdate, "releases", releases)
    known = safeupdate.known_releases
    for _ in range(30):
        assert known(home, "audioarr", "9.9.9") == published
    assert len(asked) == safeupdate.ASKED_PER_HOUR
    assert known(home, "filmarr", "0.17.0") == published  # the other app has its own count
    assert known(home, "filmarr", "0.17.0") == published
    assert asked[-1] == "filmarr" and len(asked) == safeupdate.ASKED_PER_HOUR + 1
    published.insert(0, "0.18.0")
    assert known(home, "filmarr", "0.18.0")[0] == "0.18.0"  # a new one is found at once

    later = time.time() + 3700
    monkeypatch.setattr(safeupdate.time, "time", lambda: later)
    assert known(home, "audioarr", "0.18.0")[0] == "0.18.0"


def test_github_does_not_answer(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def releases(name: str) -> List[str]:
        raise Stop("github_unreachable", "no")

    monkeypatch.setattr(safeupdate, "releases", releases)
    for _ in range(safeupdate.ASKED_PER_HOUR):
        with pytest.raises(Stop, match="github_unreachable"):
            safeupdate.known_releases(Home(tmp_path), "audioarr", "0.17.0")
    monkeypatch.setattr(safeupdate, "releases", lambda name: pytest.fail("asked again"))
    with pytest.raises(Stop) as caught:
        safeupdate.known_releases(Home(tmp_path), "audioarr", "0.17.0")
    assert "zu oft gefragt" in caught.value.detail


# --- who may change what root runs ---------------------------------------------------------------


@pytest.mark.skipif(os.geteuid() != 0, reason="only root can give files away")
def test_where_others_may_write(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    code, home = tmp_path / "code", Home(tmp_path / "srv" / "arr")
    for folder in (code / "bin", code / "src" / "arrcli", home.path):
        folder.mkdir(parents=True)
    for file in (code / "bin" / "arr", code / "src" / "arrcli" / "cli.py", home.custom_file):
        file.write_text("x")
    monkeypatch.setattr(systemd, "program", lambda: code / "bin" / "arr")
    assert systemd.writable_by_others(home) == [] and systemd.others_may_write(home) == []

    os.chown(code / "src" / "arrcli" / "cli.py", 1000, 1000)
    os.chown(home.custom_file, 1000, 1000)
    os.chown(tmp_path / "srv", 1000, 1000)
    assert systemd.writable_by_others(home) == [
        tmp_path / "srv", home.custom_file, code / "src" / "arrcli" / "cli.py",
    ]  # fmt: skip
    (text,) = systemd.others_may_write(home)
    assert str(home.custom_file) in text and "chown root:root" in text


def test_the_services_are_there() -> None:
    assert set(keys.READERS) <= set(SERVICES)
