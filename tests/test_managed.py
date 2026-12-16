from __future__ import annotations

import json
from typing import Any, Dict, List, Tuple

from arrcli.connect import managed
from arrcli.http import Http, HttpError

from fakes import RouteServer

QBIT_LOG = """
******** Information ********
To control qBittorrent, access the WebUI at: http://localhost:8081
The WebUI administrator username is: admin
The WebUI administrator password was not set. A temporary password is provided for this
session: Tmp-Pass-123
You should set your own password in program preferences.
"""


def test_qbittorrent_bootstrap_sets_login_and_folder() -> None:
    seen: List[Tuple[str, Any]] = []

    def login(body: Any) -> Tuple[int, Any, Dict[str, str]]:
        seen.append(("login", body))
        return 200, "Ok.", {}

    def prefs(body: Any) -> Tuple[int, Any, Dict[str, str]]:
        seen.append(("prefs", body))
        return 200, None, {}

    routes = {
        ("POST", "/api/v2/auth/login"): login,
        ("POST", "/api/v2/app/setPreferences"): prefs,
    }
    with RouteServer(routes) as server:
        problem = managed.qbittorrent_bootstrap(
            server.url, QBIT_LOG, "arr", "new-pw", "/data/downloads/torrents"
        )
    assert problem == ""
    assert seen[0] == ("login", {"username": "admin", "password": "Tmp-Pass-123"})
    sent = json.loads(seen[1][1]["json"])
    assert sent == {
        "web_ui_username": "arr",
        "web_ui_password": "new-pw",
        "save_path": "/data/downloads/torrents",
    }


def test_qbittorrent_without_a_temporary_password_changes_nothing() -> None:
    with RouteServer({}) as server:
        problem = managed.qbittorrent_bootstrap(server.url, "no password here", "a", "b", "/x")
        assert server.requests == []
    assert "vorläufiges Passwort" in problem and "--qbittorrent-user" in problem


def test_qbittorrent_rejected_password_is_reported_without_the_secret() -> None:
    routes = {("POST", "/api/v2/auth/login"): lambda body: (200, "Fails.", {})}
    with RouteServer(routes) as server:
        problem = managed.qbittorrent_bootstrap(server.url, QBIT_LOG, "arr", "new-pw", "/x")
        assert [r[1] for r in server.requests] == ["/api/v2/auth/login"]  # no preferences sent
    assert "nicht angenommen" in problem
    assert "Tmp-Pass-123" not in problem


def test_qbittorrent_not_reachable() -> None:
    problem = managed.qbittorrent_bootstrap(
        "http://127.0.0.1:9", QBIT_LOG, "arr", "new-long-password", "/x"
    )
    assert "nicht erreichbar" in problem and "Tmp-Pass-123" not in problem


def _sab(current: Any, writes: List[str]):
    def handler(body: Any) -> Tuple[int, Any, Dict[str, str]]:
        return 200, {"config": {"misc": {"host_whitelist": current}}}, {}

    return handler


def test_sabnzbd_adds_the_container_names() -> None:
    with RouteServer({("GET", "/api"): _sab(["hostname-1"], [])}) as server:
        assert managed.sabnzbd_allow_hosts(server.url, "sab-key", ["sabnzbd", "gluetun"]) == ""
        paths = [r[1] for r in server.requests]
    assert "mode=get_config" in paths[0]
    assert "mode=set_config" in paths[1]
    assert "value=hostname-1,sabnzbd,gluetun" in paths[1]


def test_sabnzbd_leaves_a_complete_whitelist_alone() -> None:
    with RouteServer({("GET", "/api"): _sab("Sabnzbd, other", [])}) as server:
        assert managed.sabnzbd_allow_hosts(server.url, "sab-key", ["sabnzbd"]) == ""
        assert len(server.requests) == 1  # only the read


def test_sabnzbd_error_hides_the_key() -> None:
    problem = managed.sabnzbd_allow_hosts("http://127.0.0.1:9", "sab-key-secret", ["sabnzbd"])
    assert problem and "sab-key-secret" not in problem


def test_whitelist_shapes() -> None:
    assert managed._whitelist({"config": {"misc": {"host_whitelist": "a, b"}}}) == ["a", "b"]
    assert managed._whitelist({"config": {"misc": {"host_whitelist": ["a", " "]}}}) == ["a"]
    assert managed._whitelist({"nothing": 1}) == []
    assert managed._whitelist("text") == []


# --- the HTTP client ---------------------------------------------------------------------------


def test_http_errors_carry_status_and_mask_secrets() -> None:
    routes = {("GET", "/x"): lambda body: (401, {"detail": "bad key abc123"}, {})}
    with RouteServer(routes) as server:
        client = Http(server.url, secrets=["abc123"])
        try:
            client.get("/x")
        except HttpError as error:
            assert error.status == 401
            assert "abc123" not in error.message and "***" in error.message
        else:  # pragma: no cover
            raise AssertionError("expected HttpError")


def test_http_unreachable_is_status_zero() -> None:
    try:
        Http("http://127.0.0.1:9", timeout=2).get("/")
    except HttpError as error:
        assert error.status == 0
    else:  # pragma: no cover
        raise AssertionError("expected HttpError")


def test_http_post_without_a_body_still_sends_a_length() -> None:
    seen: List[Dict[str, str]] = []
    server = RouteServer({("POST", "/empty"): lambda body: (200, {"ok": True}, {})})
    original = server.handle

    def handle(method: str, path: str, headers: Any, body: Any):
        seen.append({"length": headers.get("Content-Length", "")})
        return original(method, path, headers, body)

    server.handle = handle  # type: ignore[method-assign]
    with server:
        assert Http(server.url).post("/empty") == {"ok": True}
    assert seen == [{"length": "0"}]
