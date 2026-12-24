"""The logins `arr connect` sets where a service lets everybody in: Radarr, Sonarr, Prowlarr,
Bazarr and SABnzbd (Radarr and the others show their API key to whoever opens their page)."""

# ruff: noqa: F811  (the fixtures of the other test files are used here by their names)
from __future__ import annotations

from pathlib import Path
from typing import Any, Dict

import pytest

from arrcli import commands
from arrcli.config import State
from arrcli.connect import links, logins, wire
from arrcli.connect.servarr import Servarr
from arrcli.http import Http, HttpError
from test_cli import COMMON, Calls, calls, home, install, run  # noqa: F401  (fixtures)
from test_connect_cli import Fresh, fresh  # noqa: F401  (fixture)

from fakes import FakeDockhand, FakeServarr

LOCKED = ("radarr", "sonarr", "prowlarr", "bazarr", "sabnzbd")


def login_of(fresh: Fresh, name: str) -> Dict[str, Any]:
    """User and password as the service got them."""
    if name == "sabnzbd":
        return {k: fresh.sabnzbd.misc[v] for k, v in (("user", "username"), ("password",) * 2)}
    if name == "bazarr":
        auth = fresh.bazarr.settings["auth"]
        return {"user": auth["username"], "password": auth["password"]}
    server = fresh.servarr(name)
    return {"user": server.host["username"], "password": (server.passwords or [""])[-1]}


def test_connect_gives_a_new_installation_its_logins(
    fresh: Fresh, capsys: pytest.CaptureFixture[str]
) -> None:
    assert fresh.connect() == 0, capsys.readouterr()
    for name in LOCKED:
        saved = fresh.secrets()[name]
        assert saved["user"] == "arr" and len(saved["password"]) >= 20, name
        assert login_of(fresh, name) == {"user": "arr", "password": saved["password"]}, name
    assert len({fresh.secrets()[name]["password"] for name in LOCKED}) == len(LOCKED)
    for name in ("radarr", "sonarr", "prowlarr"):
        assert fresh.servarr(name).host["authenticationMethod"] == "forms"
        assert fresh.servarr(name).host["port"] == 7878, "the other settings stay as they are"
    assert fresh.bazarr.settings["auth"]["type"] == "form"
    text = "".join(capsys.readouterr())
    assert "Radarr (Anmeldung): Benutzer „arr“ eingerichtet" in text
    for name in LOCKED:  # the passwords are only shown when asked for
        assert fresh.secrets()[name]["password"] not in text, name
    assert run(fresh.home, "credentials") == 0
    shown = capsys.readouterr().out
    for name in LOCKED:
        assert f"{name}: Benutzer arr  Passwort {fresh.secrets()[name]['password']}" in shown


def test_the_second_run_leaves_the_logins_alone(
    fresh: Fresh, capsys: pytest.CaptureFixture[str]
) -> None:
    assert fresh.connect() == 0
    before = fresh.secrets()
    capsys.readouterr()
    assert fresh.connect() == 0
    assert "Radarr (Anmeldung): ist schon eingestellt." in capsys.readouterr().out
    assert fresh.secrets() == before
    assert [len(fresh.servarr(n).passwords) for n in ("radarr", "sonarr", "prowlarr")] == [1, 1, 1]


def test_a_login_somebody_else_set_stays(fresh: Fresh, capsys: pytest.CaptureFixture[str]) -> None:
    fresh.servarr("radarr").host.update(
        authenticationMethod="forms", username="alex", password="a-hash"
    )
    fresh.servarr("sonarr").host["authenticationMethod"] = "external"  # the proxy asks
    fresh.bazarr.settings["auth"].update(type="basic", username="alex", password="a-hash")
    fresh.sabnzbd.misc.update(username="alex", password="alex-password")
    assert fresh.connect("--force") == 0, capsys.readouterr()
    assert login_of(fresh, "radarr") == {"user": "alex", "password": ""}
    assert fresh.servarr("sonarr").host["authenticationMethod"] == "external"
    assert fresh.bazarr.settings["auth"]["type"] == "basic"
    assert login_of(fresh, "sabnzbd") == {"user": "alex", "password": "alex-password"}
    assert set(fresh.secrets()) & set(LOCKED) == {"prowlarr"}  # the only one without


def test_a_login_that_was_taken_out_is_only_set_again_when_asked(
    fresh: Fresh, capsys: pytest.CaptureFixture[str]
) -> None:
    assert fresh.connect() == 0
    password = fresh.secrets()["radarr"]["password"]
    fresh.servarr("radarr").host["authenticationMethod"] = "none"
    capsys.readouterr()
    assert fresh.connect() == 0
    text = "".join(capsys.readouterr())
    assert "ausgeschaltet" in text and "arr connect radarr --force" in text
    assert fresh.servarr("radarr").host["authenticationMethod"] == "none"
    assert fresh.connect("radarr", "--force") == 0
    assert fresh.servarr("radarr").host["authenticationMethod"] == "forms"
    assert fresh.secrets()["radarr"]["password"] == password


@pytest.mark.parametrize("option", ["--list", "--dry-run"])
def test_looking_sets_no_login(
    fresh: Fresh, capsys: pytest.CaptureFixture[str], option: str
) -> None:
    assert fresh.connect(option) == 0
    text = capsys.readouterr().out
    assert "Anmeldung" in text and "jeder im Netz kommt hinein" in text
    assert fresh.servarr("radarr").host["authenticationMethod"] == "none"
    assert fresh.secrets() == {}


def test_a_refused_login_is_not_kept(fresh: Fresh, capsys: pytest.CaptureFixture[str]) -> None:
    radarr = fresh.servarr("radarr")
    radarr._host = lambda method, rest, body: (  # type: ignore[method-assign]
        (200, radarr.host, {}) if method == "GET" else (400, [{"errorMessage": "nein"}], {})
    )
    assert fresh.connect() == 1
    text = "".join(capsys.readouterr())
    assert "Radarr (Anmeldung)" in text and "nein" in text
    assert "radarr" not in fresh.secrets() and "sonarr" in fresh.secrets()


def test_a_password_is_kept_when_the_answer_got_lost(
    fresh: Fresh, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The service may have taken it: better a password too many than nobody who knows it."""
    real = Servarr.update

    def update(self: Servarr, resource: str, body: Dict[str, Any]) -> None:
        real(self, resource, body)
        raise HttpError(0, "PUT: nicht erreichbar (timed out)")

    monkeypatch.setattr(Servarr, "update", update)
    assert fresh.connect() == 0  # not reachable is not a failure
    saved = fresh.secrets()["radarr"]
    assert login_of(fresh, "radarr") == {"user": saved["user"], "password": saved["password"]}


def test_a_system_somebody_else_set_up_gets_no_logins(
    fresh: Fresh, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    other = tmp_path / "other"
    urls = [f"--url={n}={fresh.servers[n].url}" for n in ("radarr", "sonarr", "prowlarr")]
    assert run(
        other, "connect", "--config-root", str(fresh.home / "config"), "--host-ip", "192.168.1.20",
        "--audioarr-url", fresh.audioarr.url, "--filmarr-url", fresh.filmarr.url, *urls,
    ) in (0, 1)  # fmt: skip
    assert "(Anmeldung)" not in capsys.readouterr().out
    for name in ("radarr", "sonarr", "prowlarr"):
        assert fresh.servarr(name).host["authenticationMethod"] == "none"


@pytest.mark.parametrize(
    "method, user, locked",
    [
        ("none", "", False),
        ("none", "alex", False),  # the user stays behind when the login is switched off
        ("forms", "", False),
        ("forms", "alex", True),
        ("basic", "alex", True),
        ("external", "", True),
        ("oidc", "", True),
    ],
)
def test_who_lets_everybody_in(method: str, user: str, locked: bool) -> None:
    with FakeServarr("radarr", "key") as server:
        server.host.update(authenticationMethod=method, username=user)
        door = logins.ServarrDoor(Servarr(Http(server.url, {"X-Api-Key": "key"}), "v3"))
        assert door.locked() is locked


# --- Dockhand: no key, no login, and it works with Docker ---------------------------------------


def _reached(monkeypatch: pytest.MonkeyPatch, server: FakeDockhand) -> None:
    real = commands._managed_setup

    def managed_setup(*args: Any, **kwargs: Any) -> Any:
        options, store = real(*args, **kwargs)
        options.reach = {"dockhand": server.url}
        return options, store

    monkeypatch.setattr(commands, "_managed_setup", managed_setup)


def test_dockhand_gets_its_docker_and_a_login_as_soon_as_it_is_added(
    home: Path, tmp_path: Path, calls: Calls, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:  # fmt: skip
    assert install(home, tmp_path, "audiobooks") == 0
    with FakeDockhand() as server:
        _reached(monkeypatch, server)
        assert run(home, "-y", "add", "dockhand") == 0
        assert server.locked
        account, environment = server.users[0], server.environments[0]
        assert account["username"] == "arr" and len(account["password"]) > 20
        assert (environment["host"], environment["port"]) == ("socket-proxy", 2375)
        text = "".join(capsys.readouterr())
        assert "Dockhand (Anmeldung)" in text and account["password"] not in text
        assert run(home, "credentials") == 0
        assert account["password"] in capsys.readouterr().out
        assert run(home, "connect", "dockhand") == 0  # and once is enough
        assert "schon eingestellt" in capsys.readouterr().out
        assert len(server.users) == len(server.environments) == 1


def test_dockhand_keeps_the_accounts_and_the_environments_of_a_person() -> None:
    with FakeDockhand() as server:
        server.users.append({"id": 1, "username": "arr", "password": "old"})
        server.environments.append({"id": 1, "name": "arr", "host": "192.168.1.9"})
        door = logins.door("dockhand", server.url, "", ["new-password"])
        assert not door.locked()  # an account alone locks nothing
        door.lock("arr", "new-password")
        assert door.locked()
        assert [u["password"] for u in server.users] == ["new-password"]
        assert [e["name"] for e in server.environments] == ["arr", "socket-proxy"]


# --- what the installer says about it ----------------------------------------------------------


def test_the_installer_names_the_services_that_still_let_everybody_in(
    home: Path, tmp_path: Path, calls: Calls, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:  # fmt: skip
    monkeypatch.setattr(commands, "_ports_in_use", lambda ports: [])
    assert run(
        home, "-y", "install", "--packages", "audiobooks,movies", "--no-connect",
        "--media-dir", str(tmp_path / "media"), *COMMON,
    ) == 0  # fmt: skip
    todo = capsys.readouterr().out.split("Was von Hand bleibt")[1]
    line = next(row for row in todo.splitlines() if "Anmeldung" in row)
    assert "Radarr" in line and "Prowlarr" in line and "Bazarr" in line and "arr connect" in line


def test_a_login_that_is_set_is_no_longer_named() -> None:
    state = State(packages=["audiobooks", "movies", "usenet"])
    report = wire.Report()
    report.add("ok", "…", ("", "radarr", links.LOGIN), "done")
    report.add("skip", "…", ("", "prowlarr", links.LOGIN), "already")
    report.add("warn", "…", ("", "bazarr", links.LOGIN), "blocked")
    assert commands._without_login(state, report) == ["bazarr", "sabnzbd"]
    assert commands._without_login(state, None) == ["radarr", "prowlarr", "bazarr", "sabnzbd"]


def test_adding_a_service_says_that_connect_gives_it_a_login(
    home: Path, tmp_path: Path, calls: Calls, capsys: pytest.CaptureFixture[str]
) -> None:
    assert install(home, tmp_path, "audiobooks") == 0
    capsys.readouterr()
    assert run(home, "-y", "add", "usenet") == 0
    assert "richtet eine Anmeldung ein" in capsys.readouterr().out
    assert run(home, "-y", "add", "watchtower") == 0
    assert "Anmeldung" not in capsys.readouterr().out
