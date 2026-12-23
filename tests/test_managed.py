from __future__ import annotations

from typing import Any, Dict, List, Tuple

import pytest

from arrcli.connect import managed
from arrcli.http import Http, HttpError

from fakes import FakeQbittorrent, FakeSabnzbd, RouteServer

QBIT_LOG = """
******** Information ********
To control qBittorrent, access the WebUI at: http://localhost:8081
The WebUI administrator username is: admin
The WebUI administrator password was not set. A temporary password is provided for this
session: Tmp-Pass-123
You should set your own password in program preferences.
"""


@pytest.mark.parametrize("old", [False, True], ids=["ab 5.2 (204)", "bis 5.1 (Ok.)"])
def test_qbittorrent_bootstrap_sets_login_and_folder(old: bool) -> None:
    with FakeQbittorrent(old=old) as server:
        problem = managed.qbittorrent_bootstrap(
            server.url, QBIT_LOG, "arr", "new-pw", "/data/downloads/torrents"
        )
        assert problem == ""
        assert server.requests[0][2] == {"username": "admin", "password": "Tmp-Pass-123"}
        assert server.preferences == {
            "web_ui_username": "arr",
            "web_ui_password": "new-pw",
            "save_path": "/data/downloads/torrents",
        }


def test_qbittorrent_without_a_temporary_password_changes_nothing() -> None:
    with RouteServer({}) as server:
        problem = managed.qbittorrent_bootstrap(server.url, "no password here", "a", "b", "/x")
        assert server.requests == []
    assert "vorläufiges Passwort" in problem and "ARR_QBITTORRENT_USER" in problem


@pytest.mark.parametrize("old", [False, True], ids=["ab 5.2 (401)", "bis 5.1 (Fails.)"])
def test_qbittorrent_rejected_password_is_reported_without_the_secret(old: bool) -> None:
    with FakeQbittorrent(temporary="set-by-the-person", old=old) as server:
        problem = managed.qbittorrent_bootstrap(server.url, QBIT_LOG, "arr", "new-pw", "/x")
        assert [r[1] for r in server.requests] == ["/api/v2/auth/login"]  # no preferences sent
    assert "gilt nicht (mehr)" in problem and "ARR_QBITTORRENT_PASSWORD" in problem
    assert "Tmp-Pass-123" not in problem


def test_qbittorrent_not_reachable() -> None:
    problem = managed.qbittorrent_bootstrap(
        "http://127.0.0.1:9", QBIT_LOG, "arr", "new-long-password", "/x"
    )
    assert "nicht erreichbar" in problem and "Tmp-Pass-123" not in problem


def test_sabnzbd_adds_the_container_names() -> None:
    with FakeSabnzbd("sab-key") as server:
        assert managed.sabnzbd_allow_hosts(server.url, "sab-key", ["sabnzbd", "gluetun"]) == ""
        assert server.misc["host_whitelist"] == ["f00dcafe1234", "sabnzbd", "gluetun"]


def test_sabnzbd_leaves_a_complete_whitelist_alone() -> None:
    with FakeSabnzbd("sab-key") as server:
        server.misc["host_whitelist"] = "Sabnzbd, other"
        assert managed.sabnzbd_allow_hosts(server.url, "sab-key", ["sabnzbd"]) == ""
        assert len(server.requests) == 1  # only the read


def test_sabnzbd_error_hides_the_key() -> None:
    problem = managed.sabnzbd_allow_hosts("http://127.0.0.1:9", "sab-key-secret", ["sabnzbd"])
    assert "nicht erreichbar" in problem and "sab-key-secret" not in problem
    with FakeSabnzbd("another-key") as server:
        problem = managed.sabnzbd_allow_hosts(server.url, "sab-key-secret", ["sabnzbd"])
    assert "API Key Incorrect" in problem and "sab-key-secret" not in problem


def _folders(server: FakeSabnzbd) -> Tuple[bool, str]:
    return managed.sabnzbd_folders(
        server.url, "sab-key", managed.SAB_INCOMPLETE, managed.SAB_COMPLETE
    )


def test_sabnzbd_downloads_into_the_media_folder_instead_of_its_config_folder() -> None:
    with FakeSabnzbd("sab-key") as server:
        assert _folders(server) == (True, "")
        assert server.misc["download_dir"] == "/data/downloads/usenet/incomplete"
        assert server.misc["complete_dir"] == "/data/downloads/usenet/complete"
        server.requests.clear()
        assert _folders(server) == (False, "")  # a second run changes nothing
        assert not [r for r in server.requests if "set_config" in r[1]]


def test_sabnzbd_keeps_folders_a_person_chose() -> None:
    with FakeSabnzbd("sab-key") as server:
        server.misc.update(download_dir="/data/usenet/tmp", complete_dir="/srv/fertig")
        changed, problem = _folders(server)
        assert not changed and "/srv/fertig" in problem and "/data/usenet/tmp" not in problem
        assert server.misc["complete_dir"] == "/srv/fertig"


def test_sabnzbd_with_downloads_in_the_queue_says_when_to_try_again() -> None:
    with FakeSabnzbd("sab-key") as server:
        server.queue_busy = True
        changed, problem = _folders(server)
        assert changed and "arr connect sabnzbd" in problem
        assert server.misc["download_dir"] == "Downloads/incomplete"
        assert server.misc["complete_dir"] == "/data/downloads/usenet/complete"


def test_whitelist_shapes() -> None:
    assert managed._whitelist("a, b") == ["a", "b"]
    assert managed._whitelist(["a", " "]) == ["a"]
    assert managed._whitelist(None) == []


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
