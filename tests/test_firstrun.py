"""Whoever opens Jellyfin, Audiobookshelf or Seerr first becomes its admin: their public names wait
until somebody has set them up."""

# ruff: noqa: F811  (the fixtures of test_cli.py are used here by their names)
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, List, Optional

import pytest

from arrcli import firstrun
from arrcli.config import State
from test_cli import (  # noqa: F401  (fixtures)
    PROXY_PACKAGES,
    Calls,
    caddyfile,
    calls,
    home,
    install,
    reloaded,
    run,
    state,
)

from fakes import RouteServer

real_is_set_up = firstrun.is_set_up

# --- asking the services -----------------------------------------------------------------------

# What fresh ones say, and what the same ones say after their setup (Jellyfin 12.4, Audiobookshelf
# 3.0, Seerr 3).
ANSWERS = [
    ("jellyfin", "/System/Info/Public", "StartupWizardCompleted"),
    ("audiobookshelf", "/status", "isInit"),
    ("seerr", "/api/v1/settings/public", "initialized"),
]


@pytest.mark.parametrize("name, path, key", ANSWERS)
@pytest.mark.parametrize("done", [True, False])
def test_a_service_says_whether_it_is_set_up(name: str, path: str, key: str, done: bool) -> None:
    with RouteServer(
        {("GET", path): lambda _body: (200, {"version": "1", key: done}, {})}
    ) as server:
        assert real_is_set_up(name, server.url) is done


@pytest.mark.parametrize("done", [True, False])
def test_jellyfin_while_it_starts_writes_the_name_differently(done: bool) -> None:
    """Seen with 12.4: for a moment another server answers, with a small first letter. A fresh
    Jellyfin counted as set up then, and its public name opened for the first visitor."""
    answer = {"version": "12.4.0", "startupWizardCompleted": done}
    with RouteServer({("GET", "/System/Info/Public"): lambda _b: (200, answer, {})}) as server:
        assert real_is_set_up("jellyfin", server.url) is done


@pytest.mark.parametrize(
    "status, answer, expected",
    [
        (503, "Jellyfin is starting up", None),
        (404, "somebody gave it another base path", True),
        (200, "<html>", True),
    ],
)
def test_other_answers_do_not_keep_a_name_closed_for_good(
    status: int, answer: str, expected: Optional[bool]
) -> None:
    with RouteServer({("GET", "/System/Info/Public"): lambda _b: (status, answer, {})}) as server:
        assert real_is_set_up("jellyfin", server.url) is expected


def test_a_service_that_is_not_there_says_nothing() -> None:
    assert real_is_set_up("seerr", "http://127.0.0.1:9") is None


@pytest.mark.parametrize(
    "status, answer, expected",
    [
        (200, {"StartupWizardCompleted": False}, True),
        (200, {"startupWizardCompleted": False}, False),  # the server that stands in for it
        (503, "Jellyfin is starting up", False),
        (401, "a proxy with a login", True),
        (200, {"Version": "99"}, True),  # a later one that says it in another way
    ],
)
def test_whether_a_service_is_there(status: int, answer: Any, expected: bool) -> None:
    with RouteServer({("GET", "/System/Info/Public"): lambda _b: (status, answer, {})}) as server:
        assert firstrun.answers("jellyfin", server.url) is expected
    assert firstrun.answers("jellyfin", "http://127.0.0.1:9") is False


# --- who has to wait ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "offered_before, waited_before, ready, waits",
    [
        (False, False, None, True),  # new, and not started yet
        (False, False, False, True),
        (False, False, True, False),  # a domain for a service that is in use already
        (True, False, None, False),  # it is just switched off: do not take it off the net
        (True, False, False, True),  # open since an older arr, and nobody has set it up
        (True, True, None, True),
        (True, True, True, False),
    ],
)
def test_who_waits(
    monkeypatch: pytest.MonkeyPatch,
    offered_before: bool,
    waited_before: bool,
    ready: Optional[bool],
    waits: bool,
) -> None:
    monkeypatch.setattr(firstrun, "is_set_up", lambda name, url="": ready)
    current = State(
        packages=["movies", "proxy"], proxy_services=["jellyfin", "radarr"],
        proxy_waiting=["jellyfin"] if waited_before else [],
    )  # fmt: skip
    firstrun.review(current, ["jellyfin"] if offered_before else [])
    assert current.proxy_waiting == (["jellyfin"] if waits else [])


# --- the whole way -----------------------------------------------------------------------------


@pytest.fixture
def proxied(home: Path, tmp_path: Path, calls: Calls) -> Path:
    assert install(home, tmp_path, PROXY_PACKAGES, "--domain", "media.example.com") == 0
    calls.compose.clear()
    return home


def site(home: Path, name: str) -> str:
    """The lines of one name in the Caddyfile."""
    return caddyfile(home).split(f"{name}.media.example.com {{\n")[1].split("}\n")[0]


def test_a_new_installation_keeps_the_names_closed_until_somebody_is_the_admin(
    proxied: Path, calls: Calls, capsys: pytest.CaptureFixture[str]
) -> None:
    assert state(proxied)["proxy_waiting"] == ["audiobookshelf", "jellyfin", "seerr"]
    for name in ("jellyfin", "audiobookshelf", "seerr"):
        assert "reverse_proxy" not in site(proxied, name) and "503" in site(proxied, name)
    assert "reverse_proxy audioarr:8585" in site(proxied, "audioarr")  # it asks for a setup code
    capsys.readouterr()
    assert run(proxied, "proxy") == 0
    text = "".join(capsys.readouterr())
    assert "Jellyfin   (noch nicht eingerichtet)" in text and "wird dort Admin" in text
    assert run(proxied, "urls") == 0
    assert "https://seerr.media.example.com   (noch nicht eingerichtet)" in capsys.readouterr().out


def test_connect_opens_the_names_of_what_is_set_up(
    proxied: Path, calls: Calls, capsys: pytest.CaptureFixture[str]
) -> None:
    calls.set_up = {"jellyfin": True, "seerr": False}
    assert run(proxied, "connect", "--dry-run") == 0
    assert "reverse_proxy" not in site(proxied, "jellyfin")  # a dry run only looks
    capsys.readouterr()
    run(proxied, "connect")
    assert "jetzt auch unter dem Namen offen: Jellyfin" in capsys.readouterr().out
    assert "reverse_proxy jellyfin:8096" in site(proxied, "jellyfin") and reloaded(calls)
    assert "reverse_proxy" not in site(proxied, "seerr")
    assert state(proxied)["proxy_waiting"] == ["audiobookshelf", "seerr"]
    calls.compose.clear()
    run(proxied, "connect")
    assert not reloaded(calls)  # nothing new


def test_an_installation_from_before_stays_open_while_a_service_is_off(
    proxied: Path, calls: Calls
) -> None:
    raw = state(proxied)
    del raw["proxy_waiting"]  # an arr.json that an older arr wrote
    (proxied / "arr.json").write_text(json.dumps(raw))
    calls.set_up = {"seerr": False}  # this one runs, and nobody has set it up
    assert run(proxied, "-y", "update") == 0
    assert "reverse_proxy jellyfin:8096" in site(proxied, "jellyfin")
    assert "reverse_proxy" not in site(proxied, "seerr") and reloaded(calls)


def test_a_service_that_comes_later_waits_too(
    home: Path, tmp_path: Path, calls: Calls, capsys: pytest.CaptureFixture[str]
) -> None:
    calls.set_up = {"jellyfin": True}
    assert install(home, tmp_path, "movies", "--domain", "media.example.com") == 0
    assert state(home)["proxy_waiting"] == []
    capsys.readouterr()
    assert run(home, "-y", "add", "requests") == 0
    assert "noch zu: Seerr" in capsys.readouterr().out
    assert "reverse_proxy" not in site(home, "seerr")


@pytest.mark.parametrize(
    "more, where",
    [
        (["--domain", "media.example.com", "--proxy", "external"], "in deinem Proxy eintragen"),
        (["--proxy", "newt", "--newt-id", "abc", "--newt-services", "jellyfin", "--newt-endpoint",
          "https://pangolin.example.com"], "in Pangolin eintragen"),
    ],
)  # fmt: skip
def test_with_another_proxy_arr_says_to_wait(
    home: Path, tmp_path: Path, calls: Calls, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str], more: List[str], where: str,
) -> None:  # fmt: skip
    monkeypatch.setenv("ARR_NEWT_SECRET", "newt-secret-1")
    assert install(home, tmp_path, "movies", *more) == 0, capsys.readouterr()
    capsys.readouterr()
    assert run(home, "proxy") == 0
    text = "".join(capsys.readouterr())
    assert "Noch nicht eingerichtet: Jellyfin." in text and where in text
    calls.set_up = {"jellyfin": True}
    run(home, "connect")
    capsys.readouterr()
    assert run(home, "proxy") == 0
    assert "Noch nicht eingerichtet" not in "".join(capsys.readouterr())


def test_every_first_visitor_service_is_one_that_people_use() -> None:
    from arrcli.catalog import SERVICES

    for name in firstrun.PROBES:
        assert SERVICES[name].public, name
